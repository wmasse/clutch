"""Keeping a clip that is still open must never leave copies behind."""
import sys

import pytest

from clipper.store import ClipItem, ClipStore


@pytest.mark.skipif(sys.platform != "win32", reason="Windows file locks")
def test_locked_clip_leaves_no_duplicates(tmp_path):
    st = ClipStore({"recorder": {"review_dir": str(tmp_path / "R"), "save_dir": str(tmp_path / "S")}})
    clip = tmp_path / "R" / "a.mp4"
    clip.write_bytes(b"video")
    with open(clip, "rb"):  # a player has it open
        for _ in range(3):
            with pytest.raises(OSError):
                st.keep(ClipItem(clip, {}), "Ana")
    assert clip.exists() and not list((tmp_path / "S").rglob("*.mp4"))
    st.keep(ClipItem(clip, {}), "Ana")
    assert not clip.exists() and len(list((tmp_path / "S").rglob("*.mp4"))) == 1
