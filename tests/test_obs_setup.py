"""Setting OBS up by itself. Nothing here talks to a real OBS or reads its real settings."""
import json
from types import SimpleNamespace as NS

import pytest

from clipper import obs_setup as O, recorder as R, settings as S


def conf(where):
    return where / "plugin_config" / "obs-websocket" / "config.json"


def write(where, **d):
    conf(where).parent.mkdir(parents=True, exist_ok=True)
    conf(where).write_text(json.dumps(d), encoding="utf-8")


def test_switches_the_connection_on_and_keeps_the_rest(tmp_path):
    write(tmp_path, server_enabled=False, server_port=4460, server_password="mine", something_else=5)
    assert O.connection(tmp_path, False) == (4460, "mine")
    d = json.loads(conf(tmp_path).read_text(encoding="utf-8"))
    assert d["server_enabled"] is True and d["auth_required"] is True and d["something_else"] == 5


def test_a_new_obs_gets_a_password_of_its_own(tmp_path):
    port, pw = O.connection(tmp_path / "a", False)
    assert port == 4455 and len(pw) >= 20 and pw != O.connection(tmp_path / "b", False)[1]


def test_an_open_obs_is_asked_to_close_and_nothing_is_written(tmp_path):
    write(tmp_path, server_enabled=False)
    before = conf(tmp_path).read_bytes()
    with pytest.raises(O.CantSetUp, match="Close OBS"):
        O.connection(tmp_path, True)
    assert conf(tmp_path).read_bytes() == before


def test_a_connection_that_is_on_is_only_read(tmp_path):
    write(tmp_path, server_enabled=True, auth_required=False, server_password="old", server_port=4455)
    before = conf(tmp_path).read_bytes()
    assert O.connection(tmp_path, True) == (4455, "") and conf(tmp_path).read_bytes() == before


def test_the_wizard_is_skipped_only_in_a_new_obs(tmp_path):
    O.skip_first_questions(tmp_path / "new")
    assert b"FirstRun=true" in (tmp_path / "new" / "user.ini").read_bytes()
    (tmp_path / "global.ini").write_text("x")
    O.skip_first_questions(tmp_path)
    assert not (tmp_path / "user.ini").exists()


class FakeOBS:
    """Enough of OBS to be set up. late: it makes the scene but answers too late, as a real one did."""
    def __init__(self, late=False, busy=False, card=True, **params):
        self.scenes, self.now, self.inputs = {"Scene": [{"sourceName": "Mine", "sceneItemId": 1}]}, "Scene", ["Mine"]
        self.late, self.rec, self.card, self.live, self.calls = late, busy, card, False, []
        self.params = {("Output", "Mode"): "Simple", ("SimpleOutput", "RecRB"): "false", ("SimpleOutput", "RecRBTime"): "20",
                       ("SimpleOutput", "RecEncoder"): "x264", ("SimpleOutput", "RecQuality"): "Stream"}
        self.params.update({("SimpleOutput", k): v for k, v in params.items()})
        self.loaded = dict(self.params)

    def __getattr__(self, name):
        raise AssertionError(f"unexpected request {name}")

    def disconnect(self): pass
    def get_current_program_scene(self): return NS(current_program_scene_name=self.now)
    def set_current_program_scene(self, n): self.now = n
    def get_record_status(self): return NS(output_active=self.rec)
    def get_stream_status(self): return NS(output_active=False)
    def get_scene_list(self): return NS(scenes=[{"sceneName": n} for n in self.scenes])
    def get_scene_item_list(self, s): return NS(scene_items=self.scenes[s])
    def get_input_list(self): return NS(inputs=[{"inputName": n} for n in self.inputs])
    def get_video_settings(self): return NS(base_width=2560, base_height=1440)

    def create_scene(self, n):
        self.scenes[n] = []
        if self.late:
            raise RuntimeError("Request CreateScene returned code 601. With message: A source already exists")

    def create_input(self, scene, name, kind, settings, on):
        assert kind == "game_capture"
        self.inputs.append(name)
        self.scenes[scene].append({"sourceName": name, "sceneItemId": 7})
        return NS(scene_item_id=7)

    def set_scene_item_transform(self, scene, item, t):
        assert (scene, item) == ("CLUTCH", 7)
        self.fit = t["boundsWidth"], t["boundsHeight"]

    def get_profile_parameter(self, s, k): return NS(parameter_value=self.params.get((s, k)))
    def set_profile_parameter(self, s, k, v): self.params[s, k] = v; self.calls.append(k)

    def get_replay_buffer_status(self):
        if self.loaded["SimpleOutput", "RecRB"] != "true":
            raise RuntimeError("Request GetReplayBufferStatus returned code 604. With message: Replay buffer is not available.")
        return NS(output_active=self.live)

    def start_replay_buffer(self):
        self.get_replay_buffer_status()
        if self.loaded["SimpleOutput", "RecEncoder"] == "nvenc" and not self.card:
            raise RuntimeError("Request StartReplayBuffer returned code 500. With message: no")
        self.live = True

    def stop_replay_buffer(self): self.live = False


@pytest.fixture
def rec(monkeypatch):
    monkeypatch.setattr(R.time, "sleep", lambda s: None)

    def reload(self):  # OBS only takes new settings when it loads a profile
        self.cl.loaded = dict(self.cl.params)
    monkeypatch.setattr(R.OBSRecorder, "_reload_profile", reload)

    def make(obs):
        r = R.OBSRecorder.__new__(R.OBSRecorder)
        r.cfg, r.cl = {}, obs
        return r
    return make


@pytest.mark.parametrize("late", [False, True])
def test_makes_a_scene_of_its_own_and_leaves_yours(rec, late):
    o = FakeOBS(late=late)
    assert rec(o).own_scene() is True
    assert o.now == "CLUTCH" and o.scenes["Scene"] == [{"sourceName": "Mine", "sceneItemId": 1}]
    assert [i["sourceName"] for i in o.scenes["CLUTCH"]] == ["CLUTCH Overwatch"] and o.fit == (2560, 1440)
    assert rec(o).own_scene() is False and len(o.scenes["CLUTCH"]) == 1


def test_the_buffer_is_switched_on_and_started(rec):
    o = FakeOBS()
    assert rec(o).replay_ready("nvenc") == 30 and o.live
    assert o.params["SimpleOutput", "RecEncoder"] == "nvenc" and o.params["SimpleOutput", "RecQuality"] == "Small"
    o.calls.clear()
    assert rec(o).replay_ready("nvenc") == 30 and not o.calls  # the second time nothing changes


def test_your_own_choices_stay(rec):
    o = FakeOBS(RecRB="true", RecRBTime="60", RecEncoder="qsv", RecQuality="HQ")
    assert rec(o).replay_ready("nvenc") == 60 and o.live and not o.calls


def test_a_card_that_cannot_do_it_goes_back_to_the_processor(rec):
    o = FakeOBS(card=False)
    assert rec(o).replay_ready("nvenc") == 30 and o.live and o.params["SimpleOutput", "RecEncoder"] == "x264"


@pytest.fixture
def pc(monkeypatch, tmp_path, rec):
    """A PC with a closed OBS on it."""
    at = NS(obs=FakeOBS(), running=False, opened=[])
    monkeypatch.setattr(O, "folder", lambda: tmp_path)
    monkeypatch.setattr(O.time, "sleep", lambda s: None)
    monkeypatch.setattr(O, "graphics_encoder", lambda: "nvenc")
    monkeypatch.setattr(O.winutil, "find_obs", lambda: "obs64.exe")
    monkeypatch.setattr(O.winutil, "process_running", lambda n: at.running)
    monkeypatch.setattr(O.winutil, "launch_obs_hidden", lambda buffer=True: at.opened.append(buffer) or "")

    def connect(self, cfg):
        self.cfg, self.cl = cfg, at.obs
    monkeypatch.setattr(R.OBSRecorder, "__init__", connect)
    return at


def test_all_of_it(pc):
    said = []
    new = O.set_up(S.DEFAULTS["recorder"], said.append)
    assert new["backend"] == "obs" and new["obs_password"] and new["replay_buffer_seconds"] == 30
    assert pc.opened == [False] and pc.obs.live and pc.obs.now == "CLUTCH" and len(said) == 4
    assert set(new) <= set(S.DEFAULTS["recorder"])


def test_no_obs_and_a_busy_obs(pc, monkeypatch, tmp_path):
    write(tmp_path, server_enabled=True, server_password="x")
    pc.running, pc.obs = True, FakeOBS(busy=True)
    with pytest.raises(O.CantSetUp, match="recording or streaming"):
        O.set_up(S.DEFAULTS["recorder"])
    assert "CLUTCH" not in pc.obs.scenes and not pc.opened
    monkeypatch.setattr(O.winutil, "find_obs", lambda: "")
    with pytest.raises(O.NoOBS, match="Get OBS"):
        O.set_up(S.DEFAULTS["recorder"])


def test_the_key_nvidia_uses_is_given_up_once(tmp_path, monkeypatch):
    path = tmp_path / "settings.json"
    monkeypatch.setattr(S, "SETTINGS_PATH", path)
    path.write_text(json.dumps({"general": {"record_hotkey": "alt+r"}}))
    raw = S.read_raw()
    assert raw["general"]["record_hotkey"] == S.DEFAULTS["general"]["record_hotkey"] == "alt+o"
    raw["general"]["record_hotkey"] = "alt+r"  # you want it anyway
    path.write_text(json.dumps(raw))
    assert S.read_raw()["general"]["record_hotkey"] == "alt+r"
    path.write_text(json.dumps({"general": {"record_hotkey": "f9"}}))
    assert S.read_raw()["general"]["record_hotkey"] == "f9"
