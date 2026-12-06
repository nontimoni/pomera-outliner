"""Backspace at title start joins the immediately preceding visible item."""
import os
from pathlib import Path
import tempfile
import unittest

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from PyQt5.QtCore import QEvent, Qt
from PyQt5.QtGui import QInputMethodEvent
from PyQt5.QtTest import QTest
from PyQt5.QtWidgets import QApplication

from pomera.app import MainWindow, utf16_position
from pomera.model import Node, Outline
from pomera.storage import AtomicStore


PREFIX = '前😀か\u3099'


def example(kind):
    outline = Outline()
    nodes = [Node('b', '続き', '後のノート', children=['c'], completed=True),
             Node('c', '残す子', parent='b'), Node('d', '次の項目')]
    if kind == 'parent':
        nodes += [Node('a', PREFIX, '前のノート', children=['b', 'd'])]
        nodes[0].parent = nodes[2].parent = 'a'
        roots, target = ['a'], 'a'
    elif kind == 'deep':
        nodes += [Node('a', '先祖', children=['p']),
                  Node('p', '途中', parent='a', children=['q']),
                  Node('q', PREFIX, '前のノート', parent='p')]
        roots, target = ['a', 'b', 'd'], 'q'
    else:
        nodes += [Node('a', PREFIX, '前のノート', children=['hidden'], collapsed=True),
                  Node('hidden', '隠れた子', parent='a')]
        roots, target = ['a', 'b', 'd'], 'a'
    outline.nodes = {node.id: node for node in nodes}
    outline.roots, outline.selected_id = roots, 'b'
    Outline.from_dict(outline.to_dict())
    return outline, target


class JoinPreviousModelTests(unittest.TestCase):
    def test_parent_deep_predecessor_and_folded_branch_preserve_data_and_undo(self):
        for kind in ('parent', 'deep', 'folded'):
            with self.subTest(kind=kind):
                outline, target = example(kind)
                before = outline.to_dict()
                self.assertEqual(outline.merge_previous('b'), (target, len(PREFIX)))
                self.assertNotIn('b', outline.nodes)
                self.assertEqual(outline.nodes[target].text, PREFIX + '続き')
                self.assertEqual(outline.nodes[target].note, '前のノート\n後のノート')
                self.assertEqual(outline.nodes['c'].parent, target)
                self.assertEqual(outline.nodes['c'].text, '残す子')
                self.assertTrue(outline.nodes[target].completed)
                self.assertFalse(outline.nodes[target].collapsed)
                self.assertEqual(outline.nodes['d'].text, '次の項目')
                if kind == 'parent':
                    self.assertEqual(outline.nodes[target].children, ['c', 'd'])
                elif kind == 'deep':
                    self.assertEqual(outline.nodes['a'].text, '先祖')
                    self.assertEqual(outline.nodes[target].children, ['c'])
                else:
                    self.assertEqual(outline.nodes[target].children, ['hidden', 'c'])
                    self.assertEqual(outline.nodes['hidden'].text, '隠れた子')
                after = outline.to_dict()
                self.assertEqual(Outline.from_dict(after).to_dict(), after)
                self.assertTrue(outline.undo())
                self.assertEqual(outline.to_dict(), before)
                self.assertTrue(outline.redo())
                self.assertEqual(outline.to_dict(), after)

    def test_first_item_zoom_root_and_hidden_items_have_no_merge_target(self):
        outline, _ = example('parent')
        before = outline.to_dict()
        self.assertIsNone(outline.merge_previous('a'))
        self.assertEqual(outline.to_dict(), before)
        outline.zoom('b')
        before = outline.to_dict()
        self.assertIsNone(outline.merge_previous('b'))
        self.assertEqual(outline.to_dict(), before)
        outline.zoom(None)
        outline.set_collapsed('a', True)
        before = outline.to_dict()
        self.assertIsNone(outline.merge_previous('b'))
        self.assertEqual(outline.to_dict(), before)

    def test_child_can_merge_into_nonempty_zoom_root(self):
        outline, target = example('parent')
        outline.zoom('a')
        self.assertEqual(outline.merge_previous('b'), (target, len(PREFIX)))
        self.assertEqual(outline.focus_id, 'a')
        self.assertEqual(outline.nodes['a'].text, PREFIX + '続き')


class BackspaceJoinGuiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.window = None

    def close(self):
        if self.window is not None:
            for editor in (self.window.view.title_edit, self.window.view.note_edit):
                self.app.sendEvent(editor, QInputMethodEvent())
            self.window.close()
            self.window.deleteLater()
            self.app.sendPostedEvents(None, QEvent.DeferredDelete)
            self.window = None

    def tearDown(self):
        self.close()
        self.temp.cleanup()

    def open(self, kind, mode, wrap):
        self.close()
        outline, self.target = example(kind)
        outline.appearance = {'writing_mode': mode, 'wrap_lines': wrap, 'font_size': 16}
        self.window = MainWindow(outline, AtomicStore(Path(self.temp.name) / 'join.json'))
        self.window.show()
        self.app.processEvents()
        self.window.view.begin_edit('b', cursor=0)
        return outline

    def key(self, key, mods=Qt.NoModifier):
        QTest.keyClick(self.app.focusWidget(), key, mods)
        self.app.processEvents()

    def test_join_in_all_layouts_caret_boundary_undo_redo_and_save(self):
        for mode in ('horizontal', 'vertical'):
            for wrap in (False, True):
                for kind in ('parent', 'deep', 'folded'):
                    with self.subTest(mode=mode, wrap=wrap, kind=kind):
                        outline = self.open(kind, mode, wrap)
                        before = outline.to_dict()
                        self.key(Qt.Key_Backspace)
                        self.assertNotIn('b', outline.nodes)
                        self.assertEqual(outline.nodes[self.target].text, PREFIX + '続き')
                        self.assertEqual(self.window.view.edit_id, self.target)
                        editor = self.window.view.title_edit
                        self.assertIs(self.app.focusWidget(), editor)
                        self.assertEqual(editor.cursorPosition(), utf16_position(PREFIX, len(PREFIX)))
                        after = outline.to_dict()
                        self.key(Qt.Key_Z, Qt.ControlModifier)
                        self.assertEqual(outline.to_dict(), before)
                        self.key(Qt.Key_Z, Qt.ControlModifier | Qt.ShiftModifier)
                        self.assertEqual(outline.to_dict(), after)
                        self.assertTrue(self.window.save())
                        self.assertEqual(self.window.store.load().to_dict(), after)

    def test_input_after_join_goes_between_the_two_texts(self):
        for mode in ('horizontal', 'vertical'):
            with self.subTest(mode=mode):
                outline = self.open('parent', mode, True)
                self.key(Qt.Key_Backspace)
                self.key(Qt.Key_X)
                self.assertEqual(outline.nodes[self.target].text, PREFIX + 'x続き')

    def test_selection_mid_text_note_and_ime_keep_normal_deletion(self):
        for mode in ('horizontal', 'vertical'):
            for wrap in (False, True):
                for action in ('selection', 'middle', 'note', 'ime', 'delete'):
                    with self.subTest(mode=mode, wrap=wrap, action=action):
                        outline = self.open('parent', mode, wrap)
                        editor = self.window.view.title_edit
                        if action == 'selection':
                            editor.setSelection(0, 2)
                        elif action == 'middle':
                            editor.setCursorPosition(1)
                        elif action == 'note':
                            self.window.view.begin_edit('b', field='note', cursor=0)
                        elif action == 'ime':
                            self.app.sendEvent(editor, QInputMethodEvent('変換中', []))
                        self.key(Qt.Key_Delete if action == 'delete' else Qt.Key_Backspace)
                        self.assertIn('b', outline.nodes)
                        self.assertEqual(outline.nodes['a'].text, PREFIX)
                        self.assertEqual(outline.nodes['c'].parent, 'b')
                        if action == 'selection':
                            self.assertEqual(outline.nodes['b'].text, '')
                        elif action in ('middle', 'delete'):
                            self.assertEqual(outline.nodes['b'].text, 'き')
                        else:
                            self.assertEqual(outline.nodes['b'].text, '続き')

    def test_long_previous_item_keeps_caret_at_join_in_all_layouts(self):
        for mode in ('horizontal', 'vertical'):
            for wrap in (False, True):
                with self.subTest(mode=mode, wrap=wrap):
                    outline = self.open('parent', mode, wrap)
                    long_text = '長い文章😀' * 120
                    outline.set_text('a', long_text)
                    self.window.view.rebuild('b', cursor=0)
                    self.key(Qt.Key_Backspace)
                    self.assertEqual(outline.nodes['a'].text, long_text + '続き')
                    self.assertEqual(self.window.view.edit_id, 'a')
                    self.assertEqual(self.window.view.title_edit.cursorPosition(),
                                     utf16_position(long_text, len(long_text)))
