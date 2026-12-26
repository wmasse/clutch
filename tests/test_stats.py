import sys
from datetime import date, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from clipper.stats import Stats  # noqa: E402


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
