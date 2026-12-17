"""The exported XML imports into Premiere sorted into bins, under the project's own name."""
import xml.etree.ElementTree as ET
from types import SimpleNamespace

import pytest

from src.core.xml_exporter import project_title, with_project_bins


def _file(fid, name, kinds):
    media = "".join(f"<{k}/>" for k in kinds)
    return (f'<file id="{fid}"><name>{name}</name><pathurl>file://localhost/C:/m/{name}</pathurl>'
            f"<rate><timebase>30</timebase><ntsc>FALSE</ntsc></rate><duration>900</duration><media>{media}</media></file>")


def _clip(cid, file_xml):
    return f'<clipitem id="{cid}"><name>{cid}</name>{file_xml}</clipitem>'


SRC = ('<xmeml version="4"><sequence><name>Jane</name><media><video><track>'
       + _clip("v1-aroll-1", _file("f1", "a.mp4", ["video", "audio"])) + "</track><track>"
       + _clip("v2-still-1", _file("f3", "photo.JPG", ["video"]))
       + "</track></video><audio><track>" + _clip("vo-clipitem-1", _file("f2", "vo.wav", ["audio"]))
       + _clip("vo-clipitem-2", '<file id="f2"/>') + "</track><track>"
       + _clip("a2-aroll-1", '<file id="f1"/>') + "</track></audio></media></sequence></xmeml>")


def test_media_is_sorted_into_bins_ahead_of_the_sequence():
    project = ET.fromstring(with_project_bins(SRC, "Jane").encode()).find("project")
    children = list(project.find("children"))
    assert [c.tag for c in children] == ["bin", "bin", "bin", "sequence"]
    got = {b.findtext("name"): [c.findtext("name") for c in b.find("children")] for b in children[:3]}
    assert got == {"A-Roll": ["a.mp4"], "VO": ["vo.wav"], "Stills": ["photo.JPG"]}


def test_each_file_is_defined_once_in_its_bin_and_only_referenced_by_the_sequence():
    root = ET.fromstring(with_project_bins(SRC, "Jane").encode())
    seq = root.find("project/children/sequence")
    assert all(len(f) == 0 for f in seq.iter("file"))
    full = [f.get("id") for f in root.iter("file") if len(f)]
    assert sorted(full) == ["f1", "f2", "f3"]
    masters = {c.get("id") for c in root.iter("clip")}
    clips = list(seq.iter("clipitem"))
    assert len(clips) == 5 and all(c.findtext("masterclipid") in masters for c in clips)


@pytest.mark.parametrize("name,expected", [
    ("Jane Doe.docx", "Jane Doe"), ("Jane Doe", "Jane Doe"), ("Dr. Smith", "Dr. Smith"), ("", "Rainy Timeline"),
])
def test_project_title(name, expected):
    assert project_title(SimpleNamespace(name=name)) == expected
