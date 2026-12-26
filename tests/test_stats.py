import json
import sys
from datetime import date, timedelta
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from clipper.stats import FIELDS, Stats, combine, tidy  # noqa: E402


def test_stats_roundtrip(tmp_path):
    p = tmp_path / "stats.json"
    s = Stats(p)
    for _ in range(5):
        s.add("kills", "Tracer")
    s.add("headshots", "Tracer", 2)
    s.add("kills", "Ana", 3, day=date.today() - timedelta(days=2))
    s.clip("Tracer", 3, 1, "Triple")
    s.clip("Ana", 2, 2, "Double")
    s.add("kept")
    s.add("deleted")
    s.add("deleted")
    s.flush()
    t = Stats(p)
    assert t.total("kills") == 8 and t.total("headshots") == 2
    assert t.top_heroes()[0] == ("Tracer", 5)
    assert t.d["best"]["hero"] == "Tracer" and t.d["best"]["kills"] == 3
    assert abs(t.keep_rate() - 1 / 3) < 1e-9
    days = t.last_days("kills", 14)
    assert len(days) == 14 and days[-1][1] == 5 and days[-3][1] == 3


def test_stats_survives_bad_file(tmp_path):
    p = tmp_path / "stats.json"
    p.write_text("{not json", encoding="utf-8")
    s = Stats(p)
    assert s.total("kills") == 0 and s.keep_rate() is None


# ---------------------------------------------------------------- a clip whose hero is found later
def _req(start, end, marks=True):
    return SimpleNamespace(start=start, end=end, marks=[(start, False)] if marks else [])


def _unnamed(s, key="2026-12-26T20:00:00", at=100.0):
    """Two kills, a headshot, an ultimate and a death around a clip, and one kill long before it."""
    s.add("kills", "Unknown", t=at - 40)
    s.add("kills", "Unknown", t=at)
    s.add("headshots", "Unknown", t=at + .2)
    s.add("kills", "Ana", t=at + 1)  # the hero was known for a moment: hers already
    s.add("kills", "Unknown", t=at + 2)
    s.add("ult_kills", "Unknown", t=at + 2.4)
    s.death("Unknown", 4, t=at + 3.5)
    s.clip("Unknown", 3, 1, "Triple")
    s.unnamed_clip(key, "C:/Review/a.mp4", _req(at, at + 2))
    return key


def test_hero_found_later_gets_what_the_clip_counted(tmp_path):
    p = tmp_path / "stats.json"
    s = Stats(p)
    key = _unnamed(s)
    totals = {f: s.total(f) for f in FIELDS}
    assert s.d["heroes"] == {"Ana": {"kills": 1}} and s.d["best"]["hero"] == "Unknown"
    s.flush()
    s = Stats(p)  # CLUTCH was closed in between
    assert not s.name(key, "Unknown") and not s.name("another clip", "Mei") and not s.name(None, "Mei")
    assert s.name(key, "Ana") and not s.name(key, "Ana") and not s.name(key, "Mei")  # once
    s.flush()
    s = Stats(p)
    assert s.d["heroes"] == {"Ana": {"kills": 3, "headshots": 1, "ult_kills": 1, "deaths": 1, "clips": 1}}
    assert {f: s.total(f) for f in FIELDS} == totals and "unnamed" not in s.d
    assert s.d["best"]["hero"] == s.d["best_life"]["hero"] == "Ana"
    assert "clip" not in s.d["best"] and "clip" not in s.d["best_life"]


def test_each_play_goes_with_one_clip(tmp_path):
    s = Stats(tmp_path / "stats.json")
    a = _unnamed(s, "a", 100.0)
    s.clip("Unknown", 2, 0, "Double")  # the same plays again, then a clip you asked for yourself
    s.unnamed_clip("b", "b.mp4", _req(100.0, 102.0))
    s.clip("Unknown", 0, 0, "Manual")
    s.unnamed_clip("c", "c.mp4", _req(102.0, 102.0, marks=False))
    for k, hero in ((a, "Mei"), ("b", "Ana"), ("c", "Ana")):
        assert s.name(k, hero)
    assert s.d["heroes"]["Mei"]["kills"] == 2 and s.d["heroes"]["Ana"] == {"kills": 1, "clips": 2}
    assert s.d["best"]["hero"] == "Mei"  # not taken over by the smaller clips


def test_a_newer_best_keeps_its_own_hero(tmp_path):
    s = Stats(tmp_path / "stats.json")
    key = _unnamed(s)
    s.clip("Hanzo", 5, 0, "Penta")
    s.death("Hanzo", 9, t=300.0)
    s.name(key, "Mei")
    assert s.d["best"]["hero"] == s.d["best_life"]["hero"] == "Hanzo"


def test_waiting_clips_in_a_damaged_file_a_busy_file_and_a_backup(tmp_path, monkeypatch):
    p = tmp_path / "stats.json"
    s = Stats(p)
    key = _unnamed(s)
    s.flush()
    old = json.loads(p.read_text(encoding="utf-8"))
    real = Stats._read
    monkeypatch.setattr(Stats, "_read", lambda self: (_ for _ in ()).throw(PermissionError()))
    busy = Stats(p)
    monkeypatch.setattr(Stats, "_read", real)
    _unnamed(busy, "later", 500.0)
    busy.flush()
    assert set(busy.d["unnamed"]) == {key, "later"} and busy.total("kills") == 8
    s.name(key, "Mei")
    assert "unnamed" not in combine(s.d, old, max)  # Mei has them: not a second time from the backup
    old["unnamed"] = {"x": {"path": "x", "counts": {"kills": -3}}, "y": 5, "z": {"counts": {"kills": 1}}}
    good, odd = tidy(old)
    assert odd and list(good["unnamed"]) == ["z"]


def test_finding_a_waiting_clip(tmp_path):
    s = Stats(tmp_path / "stats.json")
    s.clip("Unknown", 1, 0, "Kill")
    s.unnamed_clip("t1", "Review/a.mp4", _req(1, 1))
    s.unnamed_clip("t2", "Review/a.mp4", _req(2, 2))
    assert s.waiting_for("Saved/Mei/new name.mp4", "t1") == "t1" and s.waiting_for("Review/a.mp4", "t9") is None
    assert s.waiting_for("Review/a.mp4") == "t2" and s.waiting_for("Review/b.mp4") is None
