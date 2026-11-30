"""Script export (.txt / .md / .docx): the script as it reads now, with the editor's refined timestamps.
It is a fresh file, not a copy of the original .docx, and it never changes the project."""
import copy
import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from docx import Document

from sample_script import sample_docx_path
from src.core.database import db
from src.core.parser import GLOBAL_TIME_REGEX, fallback_frame_base, parse_docx_file
from src.core.script_sync import _raw_to_seconds
from src.core.script_export import export_script, synced_blocks, to_markdown, to_text
from src.core.timecode_engine import apply_times_to_item


class _NoFootage:
    conformed = False


def _plain_resolver(item, linked):
    return _NoFootage()


@pytest.fixture
def doc():
    d = parse_docx_file(sample_docx_path(), fresh=True)
    yield d
    db.delete_overrides(d.file_signature)


def _line_of(doc, item, blocks=None):
    return next(b for b in (blocks or doc.blocks) if b["id"] == item.sync_id)


def test_export_carries_a_hand_edited_time_even_if_the_script_line_missed_it(doc):
    item = doc.items[0]
    apply_times_to_item(item, item.start_seconds + 5, item.end_seconds + 7)   # card edited, script line NOT rewritten
    blocks = synced_blocks(doc, resolver=_plain_resolver)
    new_line = _line_of(doc, item, blocks)["text"]
    assert new_line != _line_of(doc, item)["text"]                 # the export differs from the stale script line
    fb = fallback_frame_base()
    m = next(GLOBAL_TIME_REGEX.finditer(new_line))
    g1, g2, g3 = m.groups()
    assert _raw_to_seconds(g1 or g3, fb) == pytest.approx(item.start_seconds, abs=1.0 / fb)
    if g2:
        assert _raw_to_seconds(g2, fb) == pytest.approx(item.end_seconds, abs=1.0 / fb)


def test_export_never_touches_the_project(doc):
    before_blocks = copy.deepcopy(doc.blocks)
    before_raw = [i.raw_timestamp for i in doc.items]
    apply_times_to_item(doc.items[0], doc.items[0].start_seconds + 3, doc.items[0].end_seconds + 3)
    before_raw[0] = doc.items[0].raw_timestamp
    synced_blocks(doc, resolver=_plain_resolver)
    assert doc.blocks == before_blocks
    assert [i.raw_timestamp for i in doc.items] == before_raw


@pytest.mark.parametrize("ext", ["txt", "md", "docx"])
def test_each_format_writes_a_file_with_the_script_text(doc, tmp_path, ext):
    out = tmp_path / f"script.{ext}"
    assert export_script(doc, str(out), resolver=_plain_resolver) == ext
    assert out.stat().st_size > 0
    first_words = next(b["text"] for b in doc.blocks if b["text"].strip()).split()[0]
    if ext == "docx":
        text = "\n".join(p.text for p in Document(str(out)).paragraphs)
    else:
        text = out.read_text(encoding="utf-8")
    assert first_words in text


def test_no_status_or_card_noise_in_the_export(doc):
    doc.items[0].is_checked = True
    txt = to_text(synced_blocks(doc, resolver=_plain_resolver))
    assert "[x]" not in txt and "Pending" not in txt and "Checked" not in txt


def test_markdown_keeps_headings_and_bold():
    blocks = [
        {"id": 0, "text": "Cold Open", "spans": [{"text": "Cold Open", "bold": True}], "isHeader": True, "headerLevel": 2},
        {"id": 1, "text": "Hello world", "spans": [{"text": "Hello ", "bold": False}, {"text": "world", "bold": True}]},
    ]
    md = to_markdown(blocks)
    assert "## Cold Open" in md
    assert "Hello **world**" in md


def test_unknown_extension_is_refused(doc, tmp_path):
    with pytest.raises(ValueError):
        export_script(doc, str(tmp_path / "script.pdf"), resolver=_plain_resolver)
