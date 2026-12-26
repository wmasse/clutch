"""The Stats page: what it says when there's nothing yet, and never a ratio that isn't true."""
import copy
import os
import sys
from datetime import date, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from PySide6.QtWidgets import QApplication  # noqa: E402

from clipper import settings as S, theme as T  # noqa: E402
from clipper.stats import Stats  # noqa: E402
from clipper.statspage import FROM_NOW, StatsPage, kills_per_death  # noqa: E402


@pytest.fixture
def page(tmp_path, monkeypatch):
    app = QApplication.instance() or QApplication([])
    monkeypatch.setattr(S, "DATA_DIR", tmp_path)
    T.Fonts.init()
    app.setStyleSheet(T.stylesheet())
    p = StatsPage(SimpleNamespace(stats=Stats(tmp_path / "stats.json"), s=copy.deepcopy(S.DEFAULTS),
                                  store=SimpleNamespace(hero_counts=dict)))
    p.resize(900, 700)
    p.show()
    yield p
    p.close()


def ago(n):
    return date.today() - timedelta(days=n)


def test_nothing_yet(page):
    for t in (page.t_deaths, page.t_ult, page.t_life):
        assert (t.num.text(), t.sub.text()) == ("–", FROM_NOW)
    assert page.t_keep.num.text() == page.t_best.num.text() == "–"
    assert page.chart.isHidden() and page.bars.isHidden() and page.no_chart.isVisible()


def test_ratio_leaves_out_kills_from_before_deaths_were_counted(page):
    st = page.win.stats
    st.add("kills", "Ana", 900, day=ago(5))
    st.add("kills", "Ana", 50, day=ago(2))  # perhaps partly from before the update
    st.add("deaths", "Ana", 5, day=ago(2))
    assert kills_per_death(st) is None
    page.refresh()
    assert page.t_deaths.num.text() == "5" and "next day" in page.t_deaths.sub.text()
    st.add("kills", "Ana", 9, day=ago(1))
    st.add("deaths", "Ana", 4, day=ago(1))
    st.add("kills", "Ana", 3)
    st.add("deaths", "Ana", 2)
    page.refresh()
    assert kills_per_death(st) == 2 and page.t_deaths.sub.text() == "2.0 kills per death"


def test_new_figures(page):
    st = page.win.stats
    st.death("Genji", 7)
    st.death("Ana", 2)
    st.add("ult_kills", "Genji", 3)
    page.refresh()
    assert page.t_life.num.text() == "7 kills" and page.t_life.sub.text().startswith("Genji · ")
    assert page.t_ult.num.text() == "3"


def test_figures_are_never_cut_and_tiles_reflow(page):
    page.win.stats.add("kills", "Ana", 1234567)
    page.refresh()
    for width, columns in ((900, 3), (600, 2), (1700, 3)):
        page.resize(width, 700)
        QApplication.processEvents()
        assert page.columns == columns
        for t in page.tiles:
            assert t.num.height() >= t.num.fontMetrics().height() and t.num.width() >= t.num.sizeHint().width()


def test_a_wide_window_is_used(page):
    for n, hero in enumerate(("Ana", "Genji", "Hanzo")):
        page.win.stats.add("kills", hero, 5 + n)
    page.refresh()
    under = page.chart.height()
    page.resize(1704, 1080)
    QApplication.processEvents()
    assert page.top.indexOf(page.bars_card) >= 0 and page.bars_card.y() < page.chart_card.y()
    assert page.bars_card.geometry().right() == page.chart_card.geometry().right() == page.width() - T.MARGIN - 1
    assert page.chart.height() > under and not page.scroll.verticalScrollBar().maximum()  # taller, and all in view
    page.resize(900, 700)
    QApplication.processEvents()
    assert page.bars_card.y() > page.chart_card.y() and page.chart.height() == under


def test_chart_tells_the_day(page):
    page.win.stats.add("clips", "Ana")
    page.win.stats.add("kills", "Ana", 4, day=ago(1))
    page.refresh()
    c = page.chart
    assert c.isVisible() and page.no_chart.isHidden()
    assert c.day_at(c.width() - 1) == 13 and c.day_at(c.width()) == -1 == c.day_at(-1)
    assert c.tip(13) == "Today: 1 clip, 0 kills" and c.tip(12).endswith("0 clips, 4 kills")
    page.grab()  # it paints
