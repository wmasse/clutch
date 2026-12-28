"""CLUTCH reopens OBS (hidden in the tray) when it's been closed, instead of just complaining."""
import copy

from clipper import engine, winutil
from clipper import recorder as R
from clipper.settings import DEFAULTS


class FakeRec:
    def ensure_buffer(self):
        return False


def _runner(monkeypatch, obs_running, connect_ok_after=0):
    events, state = [], {"running": obs_running, "launches": 0, "tries": 0}
    s = copy.deepcopy(DEFAULTS)
    s["recorder"].update(backend="obs", obs_host="localhost", launch_obs=True)
    s["general"]["setup_done"] = True

    def launch():
        state["launches"] += 1
        state["running"] = True
        return ""

    def make(_cfg):
        state["tries"] += 1
        if not state["running"] or state["tries"] <= connect_ok_after:
            raise R.RecorderError("Can't reach OBS.")
        return FakeRec()

    monkeypatch.setattr(winutil, "process_running", lambda _n: state["running"])
    monkeypatch.setattr(winutil, "launch_obs_hidden", launch)
    monkeypatch.setattr(R, "make_recorder", make)
    monkeypatch.setattr(engine.time, "sleep", lambda _s: None)
    lr = engine.LiveRunner(s, lambda k, d: events.append((k, d)))
    return lr, events, state


def test_health_reopens_closed_obs(monkeypatch):
    lr, events, state = _runner(monkeypatch, obs_running=False, connect_ok_after=2)
    lr.recorder = FakeRec()  # was connected, then you closed OBS
    assert lr._obs_health("") == ""
    assert state["launches"] == 1
    assert isinstance(lr.recorder, FakeRec)
    assert ("recorder", {"ok": True, "backend": "obs"}) in events
    assert any(k == "warn" and "Opened OBS" in d["msg"] for k, d in events)


def test_health_leaves_running_obs_alone(monkeypatch):
    lr, events, state = _runner(monkeypatch, obs_running=True)
    lr.recorder = FakeRec()
    assert lr._obs_health("") == ""
    assert state["launches"] == 0 and state["tries"] == 0


def test_no_relaunch_when_option_off(monkeypatch):
    lr, events, state = _runner(monkeypatch, obs_running=False)
    lr.s["recorder"]["launch_obs"] = False
    lr.recorder = None
    msg = lr._obs_health("")
    assert "Can't reach OBS" in msg and state["launches"] == 0
    assert lr._obs_health(msg) == msg  # same problem isn't reported twice
    assert sum(k == "recorder" for k, _ in events) == 1


def test_setup_gets_to_open_obs_the_first_time(monkeypatch):
    """Its connection can only be switched on while it's closed."""
    lr, events, state = _runner(monkeypatch, obs_running=False)
    lr.s["general"]["setup_done"] = False
    lr.recorder = None
    lr._obs_health("")
    assert state["launches"] == 0
    lr.s["recorder"]["obs_password"] = "made-up"  # set up before there was a Setup
    lr._obs_health("")
    assert state["launches"] == 1
