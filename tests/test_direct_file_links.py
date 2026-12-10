from src.core.footage_matcher import FootageMatcher
from src.core.unfurl_engine import direct_file_name, unfurl_engine

PHOTO = "https://www.example.com/uploads/2017/04/some-photo_ver1.0.jpg?w=683"


def test_direct_file_name():
    assert direct_file_name(PHOTO) == "some-photo_ver1.0.jpg"
    assert direct_file_name("https://example.com/a/My%20Report.pdf") == "My Report.pdf"
    assert direct_file_name("https://example.com/opinion/story.html") == ""
    assert direct_file_name("https://en.wikipedia.org/wiki/File:Photo.jpg") == ""


def test_direct_link_unfurls_as_its_file():
    meta = unfurl_engine.unfurl_sync(PHOTO, fetch_thumbnail=False)
    assert (meta.title, meta.file_type) == ("some-photo_ver1.0.jpg", "IMAGE")


def test_downloaded_photo_auto_links(tmp_path):
    (tmp_path / "some-photo_ver1.0.jpg").write_bytes(b"x")
    item = FootageMatcher(str(tmp_path)).match_links([PHOTO])[0]
    assert item.is_matched and item.match_tier == "EXACT_NAME"
