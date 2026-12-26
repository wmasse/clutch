"""The daily backup: complete, small, without secrets, and restoring never costs you anything newer."""
import json
import os
import sys
import threading
import zipfile
from datetime import date, datetime, timedelta
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from clipper import backup as B  # noqa: E402
from clipper import settings as S  # noqa: E402
from clipper import store, winutil  # noqa: E402
from clipper.recorder import read_sidecar  # noqa: E402
from clipper.stats import Stats  # noqa: E402

PASSWORD, TOKEN = "hunter2-obs", "ya29.google-token"


@pytest.fixture
def env(tmp_path, monkeypatch):
    data = tmp_path / "data"
    (data / "heroes").mkdir(parents=True)
    for name, path in (("DATA_DIR", data), ("SETTINGS_PATH", data / "settings.json"),
                       ("CALIBRATION_PATH", data / "calibration.json")):
        monkeypatch.setattr(S, name, path)
    monkeypatch.setattr(store, "THUMBS", data / "thumbs")
    monkeypatch.setattr(winutil, "process_running", lambda n: False)
    s = S._merge(S.DEFAULTS, {"recorder": {"review_dir": str(tmp_path / "c" / "Review"), "obs_password": PASSWORD,
                                           "save_dir": str(tmp_path / "c" / "Saved")}, "combo": {"min_kills": 5}})
    S.save_settings(s)
    S.save_calibration({"regions": {"hero": [0, 0, 1, 1]}})
    (data / "heroes" / "Lúcio.png").write_bytes(b"png" * 100)
    (data / "youtube_token.json").write_text(json.dumps({"token": TOKEN}), encoding="utf-8")
    (data / "youtube_client_secret.json").write_text(json.dumps({"client_secret": TOKEN}), encoding="utf-8")
    (data / "clutch.log").write_text(PASSWORD, encoding="utf-8")
    st = Stats(data / "stats.json")
    st.add("kills", "Ana", 50, day=date.today() - timedelta(days=3))
    st.flush()
    e = type("Env", (), {})()
    e.s, e.data, e.store = s, data, store.ClipStore(s)
    clip(e.store.review_dir / "r.mp4", hero="Ana", fav=True)
    clip(e.store.save_dir / "Hanzo" / "k.mp4", hero="Hanzo", kills=4, access_token=TOKEN)
    return e


def clip(p, **meta):
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(p.stem.encode() * 9)
    p.with_suffix(".json").write_text(json.dumps(meta), encoding="utf-8")
    return p


def test_backup_has_everything_but_secrets_and_videos(env):
    path = B.make(env.s)
    with zipfile.ZipFile(path) as z:
        everything = {n: z.read(n) for n in z.namelist()}
    assert set(everything) == {"manifest.json", "settings.json", "stats.json", "calibration.json", "clips.json",
                               "heroes/Lúcio.png"}
    for b in (*everything.values(), path.read_bytes()):
        assert PASSWORD.encode() not in b and TOKEN.encode() not in b and b"obs_password" not in b
    b = B.backups()[0]
    assert (b.path, b.clips, b.heroes, b.before_restore) == (path, 2, 1, False)
    assert S.read_raw()["recorder"]["obs_password"] == PASSWORD  # yours is still there


def test_restore_after_losing_everything(env):
    path = B.make(env.s)
    before = {p: read_sidecar(p) for p in (env.store.review_dir / "r.mp4", env.store.save_dir / "Hanzo" / "k.mp4")}
    for p in (*(p.with_suffix(".json") for p in before), S.SETTINGS_PATH, S.CALIBRATION_PATH, env.data / "stats.json",
              env.data / "heroes" / "Lúcio.png"):
        p.unlink()
    r = B.restore(path, S.load_settings())
    assert (r.clips, r.heroes, r.settings, r.stats, r.need_obs_password, r.problems) == (2, 2, True, True, True, [])
    before[env.store.save_dir / "Hanzo" / "k.mp4"].pop("access_token")
    assert {p: read_sidecar(p) for p in before} == before
    assert S.load_settings()["combo"]["min_kills"] == 5 and Stats(env.data / "stats.json").total("kills") == 50


def test_restore_leaves_what_you_have(env):
    path = B.make(env.s)
    r_side, k_side = env.store.review_dir / "r.json", env.store.save_dir / "Hanzo" / "k.json"
    r_side.write_text(json.dumps({"hero": "Kiriko", "fav": False, "title": "New"}), encoding="utf-8")
    k_side.write_text(json.dumps({"hero": "Hanzo"}), encoding="utf-8")  # lost most of it
    S.save_settings(S._merge(env.s, {"combo": {"min_kills": 2}}))
    (env.data / "heroes" / "Lúcio.png").write_bytes(b"newer")
    st = Stats(env.data / "stats.json")
    st.add("kills", "Ana", 7)
    st.flush()
    r = B.restore(path, env.s)
    assert json.loads(r_side.read_text(encoding="utf-8")) == {"hero": "Kiriko", "fav": False, "title": "New"}
    assert read_sidecar(k_side) == {"hero": "Hanzo", "kills": 4}
    assert (r.clips, r.clips_kept, r.heroes, r.settings) == (1, 1, 0, False)
    assert S.read_raw()["combo"]["min_kills"] == 2 and Stats(env.data / "stats.json").total("kills") == 57
    assert (env.data / "heroes" / "Lúcio.png").read_bytes() == b"newer"


def test_overwrite_when_told_to_and_the_way_back(env):
    path = B.make(env.s)
    side = env.store.review_dir / "r.json"
    side.write_text(json.dumps({"hero": "Kiriko", "montages": ["M"]}), encoding="utf-8")
    S.save_settings(S._merge(env.s, {"combo": {"min_kills": 2}}))
    B.restore(path, env.s, overwrite=True)
    assert read_sidecar(side) == {"hero": "Ana", "fav": True, "montages": ["M"]}
    raw = S.read_raw()
    assert raw["combo"]["min_kills"] == 5 and raw["recorder"]["obs_password"] == PASSWORD
    undo = next(b for b in B.backups() if b.before_restore)
    B.restore(undo.path, env.s, overwrite=True)
    assert read_sidecar(side)["hero"] == "Kiriko" and S.read_raw()["combo"]["min_kills"] == 2


def test_only_the_parts_you_ask_for(env):
    path = B.make(env.s)
    for p in (env.store.review_dir / "r.json", S.SETTINGS_PATH):
        p.unlink()
    r = B.restore(path, env.s, parts=["clips"])
    assert r.clips == 1 and not r.settings and not S.SETTINGS_PATH.exists()


def test_damaged_files_are_set_aside_and_filled(env):
    path = B.make(env.s)
    side = env.store.review_dir / "r.json"
    side.write_text("{", encoding="utf-8")
    (env.data / "stats.json").write_text("\0\0", encoding="utf-8")
    B.restore(path, env.s)
    assert read_sidecar(side)["hero"] == "Ana" and side.with_name("r.broken.json").read_text(encoding="utf-8") == "{"
    assert Stats(env.data / "stats.json").total("kills") == 50 and (env.data / "stats.broken.json").exists()


def test_clip_that_moved_and_clip_that_is_another_one(env):
    path = B.make(env.s)
    moved = env.store.save_dir / "Ana" / "k.mp4"
    moved.parent.mkdir()
    (env.store.save_dir / "Hanzo" / "k.mp4").rename(moved)
    (env.store.save_dir / "Hanzo" / "k.json").unlink()
    (env.store.review_dir / "r.mp4").write_bytes(b"some other clip")
    (env.store.review_dir / "r.json").unlink()
    r = B.restore(path, env.s)
    assert read_sidecar(moved)["kills"] == 4 and (r.clips, r.clips_changed) == (1, 1)
    assert read_sidecar(env.store.review_dir / "r.mp4") == {}


def test_deleted_clip_gets_its_days_again(env):
    it = env.store.discard(env.store.review_clips()[0])
    it.path.with_suffix(".json").write_text(json.dumps({**it.meta, "binned": {**it.meta["binned"],
                                                                              "at": "2020-01-01T00:00:00"}}), encoding="utf-8")
    path = B.make(env.s)
    it.path.with_suffix(".json").unlink()
    B.restore(path, env.s)
    back = env.store.binned_clips()[0]
    assert back.meta["fav"] and datetime.now() - store.binned_at(back) < timedelta(minutes=1)
    env.store.restore(back)
    B.restore(path, env.s)  # and it isn't marked as deleted again
    assert "binned" not in read_sidecar(env.store.review_dir / "r.mp4")


def test_unplugged_drive_stays_in_every_new_backup(env):
    B.make(env.s)
    (env.store.save_dir).rename(env.store.save_dir.with_name("unplugged"))
    for _ in range(3):
        path = B.make(env.s)
    assert B.backups()[0].clips == 2
    (env.store.save_dir.with_name("unplugged")).rename(env.store.save_dir)
    (env.store.save_dir / "Hanzo" / "k.json").unlink()
    assert B.restore(path, env.s).clips == 1


def test_damaged_files_do_not_push_out_the_last_good_copy(env):
    B.make(env.s)
    (env.data / "stats.json").write_text("{", encoding="utf-8")
    S.SETTINGS_PATH.write_text("{", encoding="utf-8")
    (env.store.review_dir / "r.json").write_text("{", encoding="utf-8")
    got = B._load(B.make(env.s))
    assert got["stats.json"]["heroes"]["Ana"]["kills"] == 50 and got["settings.json"]["combo"]["min_kills"] == 5
    assert len(got["clips.json"]["clips"]) == 2


def test_deleted_for_good_is_not_kept_forever(env):
    B.make(env.s)
    clip(env.store.review_dir / "other.mp4", hero="Ana")
    for ext in (".mp4", ".json"):
        (env.store.review_dir / f"r{ext}").unlink()
    assert {c["file"] for c in B._load(B.make(env.s))["clips.json"]["clips"]} == {"other.mp4", "Hanzo/k.mp4"}


def test_once_a_day_and_never_during_a_game(env, monkeypatch):
    def run(**k):
        got, ready = [], threading.Event()
        assert B.start_daily(env.s, done=lambda p, e: (got.append((p, e)), ready.set()), **k)
        assert ready.wait(20)
        return got[0]
    monkeypatch.setattr(winutil, "process_running", lambda n: n == "Overwatch.exe")
    assert run() == (None, "") and B.due()
    monkeypatch.setattr(winutil, "process_running", lambda n: False)
    asked = iter([False, True])
    assert run(busy=lambda: next(asked, True)) == (None, "") and B.due()  # a game started halfway
    path, problem = run()
    assert path.exists() and not problem and not B.due() and B.due(date.today() + timedelta(days=1))
    assert run() == (None, "") and len(B.backups()) == 1


def test_only_the_last_14_are_kept(env):
    B.folder().mkdir()
    for i in range(20):
        (B.folder() / f"clutch-2026-01-{i + 1:02}_120000.zip").write_bytes(b"old")
    (B.folder() / "mine.zip").write_bytes(b"not ours")
    path = B.make(env.s)
    left = sorted(p.name for p in B.folder().glob("clutch-*"))
    assert len(left) == 14 and path.name in left and left[0] == "clutch-2026-01-08_120000.zip"
    assert (B.folder() / "mine.zip").exists()


def test_failed_backup_leaves_the_old_ones(env, monkeypatch):
    first = B.make(env.s)
    with monkeypatch.context() as m:
        m.setattr(os, "fsync", lambda *_: (_ for _ in ()).throw(OSError(28, "No space left on device")))
        with pytest.raises(B.BackupError, match="No space left"):
            B.make(env.s)
        with pytest.raises(B.BackupError):  # no way back, so no overwriting
            B.restore(first, env.s, overwrite=True)
    assert [p.name for p in B.folder().iterdir()] == [first.name] and S.read_raw()["combo"]["min_kills"] == 5


@pytest.mark.parametrize("change", ["cut", "outside", "text"])
def test_bad_backup_changes_nothing(env, change):
    path = B.make(env.s)
    if change == "cut":
        path.write_bytes(path.read_bytes()[:-60])
    elif change == "text":
        path.write_text("hello", encoding="utf-8")
    else:
        with zipfile.ZipFile(path) as z:
            data = {n: z.read(n) for n in z.namelist()}
        data["clips.json"] = json.dumps({"clips": [{"in": "saved", "file": "../../x.mp4", "size": 1, "meta": {}}]}).encode()
        with zipfile.ZipFile(path, "w") as z:
            for n, b in data.items():
                z.writestr(n, b)
    S.SETTINGS_PATH.unlink()
    with pytest.raises(B.BackupError):
        B.restore(path, env.s)
    assert not S.SETTINGS_PATH.exists()


def test_small_even_with_thousands_of_clips(env):
    meta = {"hero": "Hanzo", "kills": 4, "label": "Quad", "audio_tracks": ["Game", "Discord", "Mic", "Spotify"],
            "markers": [{"t_from_end": -i / 7, "hs": True} for i in range(5)], "captured_at": "2026-12-24T21:30:05"}
    for i in range(300):
        clip(env.store.save_dir / "Ana" / f"2026-12-24_{i:06}_Quad.mp4", **meta, n=i)
    assert B.make(env.s).stat().st_size < 60_000


def test_who_it_is_stays_settled_after_a_restore(env):
    """The mark for the hero scan comes back with lost details, but not over a hero you've settled since."""
    p = clip(env.store.save_dir / "Unknown" / "u.mp4", hero="Unknown", hero_unsure=True)
    item = lambda: store.ClipItem(p, read_sidecar(p))
    path = B.make(env.s)
    p.with_suffix(".json").unlink()
    B.restore(path, S.load_settings())
    assert env.store.unsure(item())
    env.store.retag(item(), "Unknown")
    B.restore(path, S.load_settings())
    assert not env.store.unsure(item())
