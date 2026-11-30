"""The top bar's "Est. Total" is the A-roll sum until a voiceover is imported. With a VO it is the real length of the
voiceover timeline: every part added up, silence and dropped takes removed (what the silence engine keeps)."""
import json
import os
import sys
import time

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtWidgets import QApplication

from sample_script import sample_docx_path
from src.core import project_manager as pm
from src.core import vo_assembly as A
from src.ui.window import MainWindow
from tests.test_vo_assembly import _manifest, _save


@pytest.fixture(scope="module")
def qapp():
    return QApplication.instance() or QApplication(sys.argv)


@pytest.fixture
def window(qapp, tmp_path, monkeypatch):
    monkeypatch.setattr(pm, "PROJECTS_DIR", str(tmp_path / "Projects"))
    monkeypatch.setattr(pm, "AUTOSAVE_DIR", str(tmp_path / "Projects" / ".autosave"))
    pm.project_manager.ensure_directories()
    w = MainWindow()
    w._gated = False
    yield w
    w.workspace_view.close()


def _wait_until(qapp, condition, seconds=25.0):
    end = time.time() + seconds
    while time.time() < end:
        qapp.processEvents()
        if condition():
            return True
        time.sleep(0.02)
    qapp.processEvents()
    return condition()


# -- the number itself ------------------------------------------------------------------------------------------------
def test_the_trimmed_length_adds_up_every_part_with_the_silence_removed(tmp_path):
    m = _manifest(tmp_path)
    seconds = A.trimmed_vo_seconds(_save(tmp_path, m))
    model = A.build_cut_model(m)
    assert seconds == round(sum(c["global_out"] - c["global_in"] for c in model.clips), 3)
    assert 10.0 < seconds < m["total_duration_sec"]        # far shorter than the 30 s of raw audio
    part1_only = sum(c["global_out"] - c["global_in"] for c in model.clips if c["global_in"] < 20.0)
    assert seconds > part1_only + 4.0                      # part 2 is in the total too


def test_no_usable_transcript_means_no_number(tmp_path):
    assert A.trimmed_vo_seconds("") is None
    assert A.trimmed_vo_seconds(str(tmp_path / "missing.json")) is None
    old = _manifest(tmp_path, version=1)                   # an older transcript without speech islands
    assert A.trimmed_vo_seconds(_save(tmp_path, old)) is None


def test_takes_and_breaths_the_editor_drops_in_the_review_tab_shorten_it(tmp_path):
    from tests.test_vo_review import _sample
    m, flags = _sample()
    assert A.trimmed_vo_seconds(_save(tmp_path, m)) == pytest.approx(6.28)       # four clips, silence deleted
    dup = next(f for f in flags if f["type"] == A.R.DUPLICATE_TAKE)
    breath = next(f for f in flags if f["type"] == A.R.BREATH)
    m["review"] = {"decisions": {dup["id"]: "pick:1", breath["id"]: A.R.DROP}}
    assert A.trimmed_vo_seconds(_save(tmp_path, m)) == pytest.approx(3.74)       # first take and the breath are gone


# -- the top bar ------------------------------------------------------------------------------------------------------
def _open_sample(window, qapp):
    assert window.load_docx_file(sample_docx_path()) is True
    assert _wait_until(qapp, lambda: not window._parsing)
    return window.current_doc


def test_importing_a_vo_switches_the_estimate_from_the_aroll_sum_to_the_trimmed_vo(window, qapp, tmp_path):
    doc = _open_sample(window, qapp)
    wv = window.workspace_view
    aroll_sum = sum(i.duration_seconds for i in doc.items)
    seen, sources = [], []
    wv.stats_updated.connect(lambda t, c, s: seen.append(s))
    wv.est_total_source_changed.connect(sources.append)

    wv._recompute_stats()
    assert seen[-1] == pytest.approx(aroll_sum) and sources[-1] is False      # no VO yet: A-roll sum

    path = _save(tmp_path, _manifest(tmp_path))
    wv.set_vo_data(str(tmp_path / "Part 1.wav"), [], vo_transcript_path=path)  # the VO is imported
    expected = A.trimmed_vo_seconds(path)
    assert _wait_until(qapp, lambda: sources and sources[-1] is True)
    assert seen[-1] == pytest.approx(expected + aroll_sum)     # trimmed VO + the A-roll clips rippled in
    assert "voiceover" in window.title_stats.est_total_pill.toolTip().lower()
    assert window.title_stats.est_total_pill.text().startswith("Est. Total:")


def test_changing_what_the_review_keeps_updates_it_and_removing_the_vo_restores_the_aroll_sum(window, qapp, tmp_path):
    doc = _open_sample(window, qapp)
    wv = window.workspace_view
    aroll_sum = sum(i.duration_seconds for i in doc.items)
    seen = []
    wv.stats_updated.connect(lambda t, c, s: seen.append(s))

    m = _manifest(tmp_path)
    path = _save(tmp_path, m)
    wv.set_vo_data(str(tmp_path / "Part 1.wav"), [], vo_transcript_path=path)
    first = A.trimmed_vo_seconds(path)
    assert _wait_until(qapp, lambda: seen and seen[-1] == pytest.approx(first + aroll_sum))

    # the Review tab saved a different cut (here: a wider padding keeps more audio around every phrase)
    m["detection"] = {"pre_roll_s": 0.5, "post_roll_s": 0.5}
    os.utime(path, None)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(m, f)
    second = A.trimmed_vo_seconds(path)
    assert second != pytest.approx(first)
    wv.refresh_vo_length()
    assert _wait_until(qapp, lambda: seen[-1] == pytest.approx(second + aroll_sum))

    doc.vo_transcript_path = ""                                # the VO is removed
    wv.refresh_vo_length()
    assert seen[-1] == pytest.approx(aroll_sum)


def test_a_stale_measurement_never_overwrites_a_newer_vo(window, qapp, tmp_path):
    _open_sample(window, qapp)
    wv = window.workspace_view
    seen = []
    wv.stats_updated.connect(lambda t, c, s: seen.append(s))
    path = _save(tmp_path, _manifest(tmp_path))
    wv.current_doc.vo_transcript_path = path
    old_key = wv._vo_length_key()
    wv.current_doc.vo_transcript_path = ""                     # VO removed before the measurement came back
    wv._on_vo_length_ready((old_key, 999.0))
    assert 999.0 not in seen
