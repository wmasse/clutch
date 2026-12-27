"""What the coach saw in your clips (coach/play.py), by when they were captured, and the weights your answers gave.
data/plays.json: everything in it can be made again, from the coach's reviews and from your answers in stats.json."""
from __future__ import annotations

import logging
import threading
from pathlib import Path

from . import score, settings

log = logging.getLogger("clutch.rank")
MOST = 1500        # clips to remember, about 300 bytes each
MATCH, REPLAY, ELSEWHERE = "match", "replay", "elsewhere"


def _good(look) -> bool:
    try:
        return (isinstance(look, dict) and isinstance(look["kind"], str) and look["size"] >= 0 and all(
            k["t"] >= 0 and isinstance(k["head"], bool) and k["flick"] >= 0
            and all(k[n] is None or k[n] >= 0 for n in ("us", "them", "health")) for k in look["kills"]))
    except (KeyError, TypeError):
        return False


class Looks:
    def __init__(self, path: Path):
        self.path, self._lock, self._stamp = path, threading.RLock(), None
        self.looks: dict[str, dict] = {}
        self.weights = dict(score.WEIGHTS)

    def read(self) -> "Looks":
        """The file, again if it changed."""
        with self._lock:
            try:
                st = self.path.stat()
                if (stamp := (st.st_mtime_ns, st.st_size)) == self._stamp:
                    return self
                d = settings.read_json(self.path)
            except (OSError, settings.Damaged) as e:
                if isinstance(e, settings.Damaged):
                    log.warning("%s: starting a new one", e)
                return self
            self._stamp = stamp
            looks, w = d.get("looks"), d.get("weights")
            self.looks = {k: v for k, v in looks.items() if _good(v)} if isinstance(looks, dict) else {}
            ok = isinstance(w, dict) and all(isinstance(w.get(k), (int, float)) and abs(w[k]) < 10 for k in score.FEATURES)
            self.weights = {k: float(w[k]) for k in score.FEATURES} if ok else dict(score.WEIGHTS)
            return self

    def _write(self) -> None:
        if len(self.looks) > MOST:
            self.looks = {k: self.looks[k] for k in sorted(self.looks)[-MOST:]}
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            settings.write_json(self.path, {"looks": self.looks, "weights": self.weights}, indent=None)
            st = self.path.stat()
            self._stamp = st.st_mtime_ns, st.st_size
        except OSError as e:  # the coach still has it
            log.warning("couldn't write %s: %s", self.path.name, e)

    def of(self, at) -> dict | None:
        return self.looks.get(at) if isinstance(at, str) else None

    def add(self, reports) -> bool:
        """From the coach's reviews of clips. True if there was something new."""
        with self._lock:
            new = {r["captured_at"]: r["look"] for r in reports if r.get("captured_at") and _good(r.get("look"))}
            if all(self.looks.get(k) == v for k, v in new.items()):
                return False
            self.looks = {**self.looks, **new}
            self._write()
            return True

    def learn(self, answers: list) -> None:
        """answers: pairs of features, the better clip first."""
        with self._lock:
            w = score.learn(answers)
            if any(abs(w[k] - self.weights[k]) > 1e-6 for k in w):
                self.weights = w
                self._write()


_shared: Looks | None = None


def shared() -> Looks:
    global _shared
    path = Path(settings.DATA_DIR) / "plays.json"
    if _shared is None or _shared.path != path:
        _shared = Looks(path)
    return _shared.read()


def value(meta: dict, known: Looks | None = None) -> float:
    """How good this clip is, for sorting clips and choosing some: about 1 for a kill, 12 and more for a team kill."""
    known = known or shared()
    look = known.of(meta.get("captured_at"))
    try:
        kills = int(meta.get("kills") or 0)
        # no timing saved, or for a clip you asked for yourself: neither fast nor slow
        f = score.features(str(meta.get("hero") or ""), kills, int(meta.get("headshots") or 0),
                           float(meta.get("combo_seconds") or 0), int(meta.get("ult_kills") or 0), look,
                           int(meta.get("env_kills") or 0), int(meta.get("ult_eats") or 0))
    except (TypeError, ValueError, OverflowError):
        return 0.0
    if not (look or {}).get("kills"):
        if meta.get("combo_seconds") is None:
            f.pop("fast")
        if look and look.get("ghosts"):  # none of its kills was yours
            return .1
    v = score.value(f, known.weights)
    if meta.get("bots") or (look or {}).get("bots"):
        return v * .1
    return v * {ELSEWHERE: .1, REPLAY: .5}.get((look or {}).get("kind"), 1.0)
