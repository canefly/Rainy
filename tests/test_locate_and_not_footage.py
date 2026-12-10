from PySide6.QtGui import QTextDocument
from PySide6.QtWidgets import QApplication, QWidget

from src.core.models import DocumentState
from src.core.project_manager import ProjectData, project_manager
from src.ui.components.drawers import LinksDrawer
from src.ui.components.find_bar import FindBar
from src.ui.components.footage_relink_dialog import FootageRelinkDialog

app = QApplication.instance() or QApplication([])

ARTICLE = "https://www.example.com/opinion/story.html"
CLIP = "https://drive.google.com/file/d/abc123/view"


class Host(QWidget):
    def __init__(self, html):
        super().__init__()
        self.doc = QTextDocument()
        self.doc.setHtml(html)
        self.revealed = []

    def document(self):
        return self.doc

    def set_find_matches(self, cursors, current):
        pass

    def reveal_find_match(self, cursor):
        self.revealed.append(cursor.selectedText())

    def position_find_bar(self):
        pass

    def focus_content(self):
        pass

    def view_anchor_position(self):
        return 0


def test_locate_finds_link_hidden_behind_words():
    host = Host(f'<p>graphic <a href="{ARTICLE}">kind of <b>like this</b></a>.</p>'
                f'<p><a href="{CLIP}">clip</a></p><p>again <a href="{ARTICLE}">here</a></p>')
    bar = FindBar(host, parent=host)
    bar.open_link(ARTICLE)
    assert bar.count_lbl.text() == "1 of 2"
    assert host.revealed[-1] == "kind of like this"
    bar.next_match()
    assert host.revealed[-1] == "here"
    assert not bar.input.isVisibleTo(bar) and bar.link_tag.isVisibleTo(bar)
    bar.open_bar("clip")  # Ctrl+F goes back to plain text search
    assert bar.input.isVisibleTo(bar) and not bar.link_tag.isVisibleTo(bar)
    assert bar.count_lbl.text() == "1 of 1"


def test_not_footage_leaves_counts_and_can_come_back():
    dlg = FootageRelinkDialog(links=[ARTICLE, CLIP])
    changed = []
    dlg.not_footage_changed.connect(changed.append)
    dlg._populate_unscanned_list()
    article = next(it for it in dlg.match_items if it.url == ARTICLE)

    dlg._set_not_footage([article], True)
    assert [it.url for it in dlg.match_items] == [CLIP]
    assert [it.url for it in dlg.excluded_items] == [ARTICLE]
    assert dlg.copy_missing_btn.text() == "Copy missing links (1)"
    assert dlg.filter_combo.itemText(4) == "Not footage (1)"
    assert len(changed[-1]) == 1

    dlg._set_not_footage(list(dlg.excluded_items), False)
    assert {it.url for it in dlg.match_items} == {ARTICLE, CLIP}
    assert changed[-1] == []


def test_saved_marks_apply_on_open():
    dlg = FootageRelinkDialog(links=[ARTICLE, CLIP], non_footage_links=[ARTICLE])
    dlg._populate_unscanned_list()
    assert [it.url for it in dlg.match_items] == [CLIP]


def test_marks_survive_project_save(tmp_path):
    path = str(tmp_path / "p.rainyproj")
    project_manager.save_project(path, ProjectData(links=[ARTICLE, CLIP], non_footage_links=[ARTICLE]))
    doc = project_manager.load_project(path).to_document_state()
    assert isinstance(doc, DocumentState)
    assert doc.footage_links() == [CLIP]


def test_source_link_right_click_asks_to_locate():
    host = QWidget()
    drawer = LinksDrawer(host)
    drawer.load_links([ARTICLE])
    asked = []
    drawer.locate_requested.connect(asked.append)
    menu = drawer._build_link_menu(ARTICLE)
    menu.menuActions()[0].trigger()
    assert asked == [ARTICLE]
