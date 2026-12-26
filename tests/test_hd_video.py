"""CLUTCH raises OBS to 1080p60, and never lowers quality or interrupts a recording or stream."""
from types import SimpleNamespace as NS

import pytest

from clipper import recorder as R


class FakeOBS:
    def __init__(self, base=(1920, 1080), out=(1280, 720), fps=(30, 1), recording=False, streaming=False, fail=False):
        self.v = NS(base_width=base[0], base_height=base[1], output_width=out[0], output_height=out[1],
                    fps_numerator=fps[0], fps_denominator=fps[1])
        self.recording, self.streaming, self.fail, self.buffer = recording, streaming, fail, True
        self.params = {("Output", "Mode"): "Simple", ("SimpleOutput", "RecRBSize"): "512"}
        self.sets = 0

    def get_record_status(self): return NS(output_active=self.recording)
    def get_stream_status(self): return NS(output_active=self.streaming)
    def get_replay_buffer_status(self): return NS(output_active=self.buffer)
    def stop_replay_buffer(self): self.buffer = False
    def start_replay_buffer(self): self.buffer = True
    def get_video_settings(self): return self.v
    def get_profile_parameter(self, s, k): return NS(parameter_value=self.params.get((s, k)))
    def set_profile_parameter(self, s, k, v): self.params[s, k] = v

    def set_video_settings(self, numerator, denominator, base_width, base_height, out_width, out_height):
        assert not self.buffer, "OBS rejects video changes while the replay buffer runs"
        if self.fail:
            raise RuntimeError("Request SetVideoSettings returned code 700. With message: no")
        self.sets += 1
        self.v = NS(base_width=base_width, base_height=base_height, output_width=out_width,
                    output_height=out_height, fps_numerator=numerator, fps_denominator=denominator)


@pytest.fixture
def rec(monkeypatch):
    monkeypatch.setattr(R.time, "sleep", lambda _s: None)

    def make(obs, **cfg):
        r = R.OBSRecorder.__new__(R.OBSRecorder)
        r.cfg, r.cl = cfg, obs
        return r
    return make


def out(o):
    return o.v.output_width, o.v.output_height, o.v.fps_numerator / o.v.fps_denominator


def test_raises_720p30_and_restarts_buffer(rec):
    o = FakeOBS()
    assert rec(o).prepare_video() == "1080p60"
    assert out(o) == (1920, 1080, 60) and o.buffer
    assert o.params["SimpleOutput", "RecRBSize"] == "1024"
    assert rec(o).prepare_video() == "" and o.sets == 1  # second start changes nothing


@pytest.mark.parametrize("kw", [{"recording": True}, {"streaming": True}])
def test_never_interrupts(rec, kw):
    o = FakeOBS(**kw)
    assert rec(o).prepare_video() == "" and o.sets == 0 and o.buffer


def test_option_off(rec):
    o = FakeOBS()
    assert rec(o, hd_video=False).prepare_video() == "" and o.sets == 0


def test_never_lowers(rec):
    o = FakeOBS(base=(2560, 1440), out=(2560, 1440), fps=(120, 1))
    assert rec(o).prepare_video() == "" and o.sets == 0
    o = FakeOBS(base=(2560, 1440), out=(2560, 1440))  # keeps 1440p, only raises the frame rate
    rec(o).prepare_video()
    assert out(o) == (2560, 1440, 60)


def test_ntsc_60_is_fine_and_small_screens_are_not_stretched(rec):
    o = FakeOBS(out=(1920, 1080), fps=(60000, 1001))
    assert rec(o).prepare_video() == ""
    o = FakeOBS(base=(1366, 768), out=(1280, 720))
    rec(o).prepare_video()
    assert out(o) == (1366, 768, 60)


def test_buffer_comes_back_after_a_failure(rec):
    o = FakeOBS(fail=True)
    with pytest.raises(R.RecorderError):
        rec(o).prepare_video()
    assert o.buffer
