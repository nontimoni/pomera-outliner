"""Canvas input semantics and rendering checks against the ThinkDraw model."""
import os
import unittest
from types import SimpleNamespace
from unittest.mock import patch
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
try:
    from PyQt5.QtCore import Qt, QPoint, QPointF, QEvent
    from PyQt5.QtGui import QInputMethodEvent, QMouseEvent
    from PyQt5.QtWidgets import QApplication
    from PyQt5.QtTest import QTest
    QT_AVAILABLE = True
except ImportError:
    QT_AVAILABLE = False

if QT_AVAILABLE:
    from pomera.app import THEMES
    from pomera.canvas_model import CanvasDocument
    from pomera.canvas_view import CanvasView


@unittest.skipUnless(QT_AVAILABLE, "PyQt5 is required for canvas GUI tests")
class CanvasGuiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.document = CanvasDocument()
        self.changes = 0
        self.host = SimpleNamespace(outline=self.document, font_size=18, colors=THEMES['dark'],
                                    changed=self.changed, update_status=lambda: None,
                                    update_breadcrumbs=lambda: None, store=None)
        self.view = CanvasView(self.host)
        self.view.resize(1000, 650)
        self.view.show()
        self.app.processEvents()

    def tearDown(self):
        self.view.finish_input()
        self.view.close()
        self.view.deleteLater()
        self.app.processEvents()

    def changed(self):
        self.changes += 1

    def drag(self, start, end, button):
        self.app.sendEvent(self.view.viewport(), QMouseEvent(QEvent.MouseButtonPress, QPointF(start), button, button, Qt.NoModifier))
        self.app.sendEvent(self.view.viewport(), QMouseEvent(QEvent.MouseMove, QPointF(end), Qt.NoButton, button, Qt.NoModifier))
        self.app.sendEvent(self.view.viewport(), QMouseEvent(QEvent.MouseButtonRelease, QPointF(end), button, Qt.NoButton, Qt.NoModifier))

    def type(self, text):
        self.view.editor.insertPlainText(text)
        self.app.processEvents()

    def test_enter_creates_sibling_and_tab_creates_linked_child(self):
        self.view._start_edit(20, 20)
        self.type('親')
        parent = self.view._draft['id']
        QTest.keyClick(self.view.editor, Qt.Key_Tab)
        self.type('子一')
        first = self.view._draft['id']
        QTest.keyClick(self.view.editor, Qt.Key_Return)
        self.type('子二')
        second = self.view._draft['id']
        self.view.finish_input()
        self.assertEqual({x['to'] for x in self.document.nodes[parent]['links']}, {first, second})
        positions = {x['id']: x for x in self.document.visible_items()}
        self.assertGreater(positions[first]['x'], positions[parent]['x'])
        self.assertGreater(positions[second]['y'], positions[first]['y'])

    def test_shift_enter_is_newline_and_esc_keeps_committed_text(self):
        self.view._start_edit(0, 0)
        self.type('一行')
        QTest.keyClick(self.view.editor, Qt.Key_Return, Qt.ShiftModifier)
        self.type('二行')
        QTest.keyClick(self.view.editor, Qt.Key_Escape)
        items = self.document.visible_items()
        self.assertEqual(len(items), 1)
        self.assertEqual(self.document.nodes[items[0]['id']]['title'], '一行\n二行')
        self.assertFalse(self.view.editor.isVisible())

    def test_ime_preedit_is_not_a_node_until_commit(self):
        self.view._start_edit(0, 0)
        preedit = QInputMethodEvent('へんかん', [])
        self.app.sendEvent(self.view.editor, preedit)
        self.assertTrue(self.view.composing)
        self.assertEqual(len(self.document.nodes), 1)
        commit = QInputMethodEvent()
        commit.setCommitString('変換')
        self.app.sendEvent(self.view.editor, commit)
        self.assertFalse(self.view.composing)
        node_id = self.view._draft['id']
        self.assertEqual(self.document.nodes[node_id]['title'], '変換')
        self.view.finish_input()

    def test_left_drag_toggles_connection_without_moving_nodes(self):
        first = self.document.create_text('A', 0, 0)
        second = self.document.create_text('B', 350, 0)
        self.view.rebuild()
        start = self.view.viewport_point(self.view._rects[first].center()).toPoint()
        end = self.view.viewport_point(self.view._rects[second].center()).toPoint()
        positions = self.document.visible_items()
        for expected in (1, 0):
            self.drag(start, end, Qt.LeftButton)
            self.assertEqual(len(self.document.nodes[first]['links']), expected)
            self.assertEqual(self.document.visible_items(), positions)

    def test_right_drag_moves_nodes_and_empty_space_pans(self):
        node_id = self.document.create_text('A', 0, 0)
        self.view.rebuild()
        start = self.view.viewport_point(self.view._rects[node_id].center()).toPoint()
        self.drag(start, start + QPoint(120, 70), Qt.RightButton)
        item = self.document.visible_items()[0]
        self.assertEqual((item['x'], item['y']), (120, 70))
        before = QPointF(self.view.offset)
        self.drag(QPoint(700, 500), QPoint(750, 550), Qt.RightButton)
        self.assertEqual(self.view.offset, before + QPointF(50, 50))

    def test_group_drilldown_parent_and_undo_preserve_children(self):
        first = self.document.create_text('A', 0, 0)
        second = self.document.create_text('B', 250, 0)
        self.view.rebuild()
        self.view.selection = {first, second}
        with patch('pomera.canvas_view.QInputDialog.getText', return_value=('まとめ', True)):
            self.view.group_selection()
        group = next(iter(self.view.selection))
        self.view.open_group(group)
        self.assertEqual(set(self.view._items), {first, second})
        self.view.go_parent()
        self.assertEqual(self.document.focus_id, 'root')
        self.assertEqual(set(self.view._items), {group})
        self.view.undo()
        self.assertEqual(set(self.view._items), {first, second})

    def test_unbounded_coordinates_fit_and_render(self):
        self.document.create_text('遠い左', -1_000_000, -2_000_000)
        self.document.create_text('遠い右', 1_000_000, 2_000_000)
        self.view.rebuild()
        self.view.fit_all()
        self.assertEqual(len(self.view._items), 2)
        self.assertFalse(self.view.grab().isNull())

    def test_original_string_strokes_and_malformed_strokes_render_safely(self):
        self.document.nodes['root']['strokes'] = [
            {'p': '0,0 10,10 50,5', 'w': 3}, {'p': 'bad,stroke'},
            {'p': [0, 0, 5, 5], 'w': 'invalid'}, {'p': [float('nan'), 2]}, None]
        self.view.rebuild()
        self.assertFalse(self.view.grab().isNull())

    def test_frame_geometry_and_group_alias_open_without_losing_original_fields(self):
        frame = self.document.create_text('囲み', 0, 0, node_type='frame')
        self.document.nodes[frame]['size'] = {'w': 520, 'h': 300}
        group = self.document.create_text('中のグループ', 100, 60, node_type='group')
        alias = self.document.create_text('', 700, 0, node_type='alias')
        self.document.nodes[alias]['target'] = group
        self.view.rebuild()
        self.assertEqual(self.view._rects[frame].width(), 520)
        self.assertIsNone(self.view._hit(QPointF(480, 260)))
        self.assertFalse(self.view.grab().isNull())
        self.view.open_group(alias)
        self.assertEqual(self.document.focus_id, group)
        self.assertEqual(self.document.nodes[alias]['target'], group)

    def test_text_change_is_saved_in_model_before_editor_closes(self):
        self.view.add_text()
        self.type('編集中の本文')
        node_id = self.view._draft['id']
        self.assertTrue(self.view.editor.isVisible())
        self.assertEqual(self.document.to_dict()['nodes'][node_id]['title'], '編集中の本文')
        self.assertGreater(self.changes, 0)


if __name__ == '__main__':
    unittest.main()
