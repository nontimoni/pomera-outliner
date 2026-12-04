"""Reanchoring one branch must not flatten the hierarchy of other branches."""
import copy
from contextlib import contextmanager
import itertools
import os
from pathlib import Path
import tempfile
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PyQt5.QtCore import QEvent, Qt
from PyQt5.QtGui import QColor, QInputMethodEvent
from PyQt5.QtTest import QTest
from PyQt5.QtWidgets import QApplication

from pomera.app import MainWindow
from pomera.model import Node, Outline
from pomera.storage import AtomicStore


class StairGroupTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    @contextmanager
    def fixture(self, mode, wrapped=False, same_root=False, chain_length=4, size=(1000, 800)):
        outline = Outline()
        outline.nodes = {}
        for index in range(chain_length):
            name = "P" + str(index)
            outline.nodes[name] = Node(name, "段" + str(index),
                                       parent="P" + str(index - 1) if index else ("R" if same_root else None),
                                       children=["P" + str(index + 1)] if index + 1 < chain_length else [])
        for index in range(1, 4):
            name = "A" + str(index)
            outline.nodes[name] = Node(name, "別" + str(index),
                                       parent="A" + str(index - 1) if index > 1 else ("R" if same_root else None),
                                       children=["A" + str(index + 1)] if index < 3 else [])
        if same_root:
            outline.nodes["R"] = Node("R", "共通親", children=["P0", "A1"])
            outline.roots = ["R"]
        else:
            outline.roots = ["P0", "A1"]
        outline.selected_id = "P0"
        outline.appearance = {"font_size": 16, "writing_mode": mode, "wrap_lines": wrapped}
        with tempfile.TemporaryDirectory() as directory:
            window = MainWindow(outline, AtomicStore(Path(directory) / "outline.json"))
            window.theme = "black"
            window.apply_theme()
            window.resize(*size)
            window.show()
            window.activateWindow()
            self.app.processEvents()
            window.view.begin_edit("P0", cursor=0)
            self.app.processEvents()
            try:
                yield window
            finally:
                for editor in (window.view.title_edit, window.view.note_edit):
                    self.app.sendEvent(editor, QInputMethodEvent())
                window.timer.stop()
                window.dirty = False
                window.close()
                window.deleteLater()
                self.app.sendPostedEvents(None, QEvent.DeferredDelete)

    def key(self, window, key, modifiers=Qt.NoModifier):
        QTest.keyClick(window.view.title_edit, key, modifiers)
        self.app.processEvents()

    def step(self, window, mode, forward=True):
        key = (Qt.Key_Left if forward else Qt.Key_Right) if mode == "vertical" else (
            Qt.Key_Down if forward else Qt.Key_Up)
        QTest.keyPress(window.view.title_edit, Qt.Key_Tab)
        self.key(window, key)
        QTest.keyRelease(window.view.title_edit, Qt.Key_Tab)
        self.app.processEvents()

    def hierarchy_snapshot(self, outline):
        data = outline.to_dict()
        return (data["nodes"], data["roots"], data["focus_id"],
                copy.deepcopy(outline._undo), copy.deepcopy(outline._redo))

    def positions(self, window, mode, names):
        view = window.view
        if mode == "vertical":
            return [view.field_rects(view.row_lookup[name])[0].top() for name in names]
        # Inspect the actual painted markers, without selecting these rows:
        # changing selection could itself trigger a rebase and hide the bug.
        image = view.viewport().grab().toImage()
        positions = []
        for name in names:
            row = view.row_lookup[name]
            cy = view.offsets[row] - view.verticalScrollBar().value() + view.title_height // 2
            self.assertGreaterEqual(cy, 0)
            self.assertLess(cy, image.height())
            kind = "triangle" if window.outline.nodes[name].children else "bullet"
            color = QColor(window.colors[kind])
            pixels = [x for x in range(image.width()) if image.pixelColor(x, cy) == color]
            self.assertTrue(pixels, (name, cy, kind))
            # The marker is the leftmost component; text antialiasing can
            # happen to contain the same gray farther to its right.
            left, right = pixels[0], pixels[0]
            for x in pixels[1:]:
                if x != right + 1:
                    break
                right = x
            positions.append((left + right) / 2 + 12)
        return positions

    def assert_group(self, window, mode):
        positions = self.positions(window, mode, ("A1", "A2", "A3"))
        self.assertAlmostEqual(positions[1] - positions[0], window.view.indent, delta=1)
        self.assertAlmostEqual(positions[2] - positions[1], window.view.indent, delta=1)
        if mode == "vertical":
            sizes = [window.view.field_rects(window.view.row_lookup[name])[0].height()
                     for name in ("A1", "A2", "A3")]
        elif window.wrap_lines:
            sizes = [window.view.field_document(name, "text").textWidth()
                     for name in ("A1", "A2", "A3")]
        else:
            return
        # Wrapping/clipping must use the same branch indentation as painting,
        # otherwise child text can extend beyond its allocated editing frame.
        self.assertAlmostEqual(sizes[0] - sizes[1], window.view.indent, delta=1)
        self.assertAlmostEqual(sizes[1] - sizes[2], window.view.indent, delta=1)

    def reveal_group_without_reanchoring(self, window, mode):
        view = window.view
        bar = view.horizontalScrollBar() if mode == "vertical" else view.verticalScrollBar()
        bar.setValue(view.offsets[view.row_lookup["A1"]] - 16)
        self.app.processEvents()

    def test_tab_reanchor_preserves_other_root_and_same_root_sibling_branches(self):
        for mode, wrapped, same_root in itertools.product(("vertical", "horizontal"), (False, True), (False, True)):
            with self.subTest(mode=mode, wrapped=wrapped, same_root=same_root), self.fixture(mode, wrapped, same_root) as window:
                before = self.hierarchy_snapshot(window.outline)
                for _ in range(3):
                    self.step(window, mode)
                self.assertEqual(window.view.edit_id, "P3")
                anchor = self.positions(window, mode, ("P3",))[0]
                self.assertAlmostEqual(anchor, 48, delta=1)
                self.assert_group(window, mode)
                self.step(window, mode, forward=False)
                self.assertEqual(window.view.edit_id, "P2")
                self.assert_group(window, mode)
                self.assertEqual(self.hierarchy_snapshot(window.outline), before)

    def test_tail_arrow_hides_one_leader_without_flattening_other_group(self):
        for mode, wrapped, same_root in itertools.product(("vertical", "horizontal"), (False, True), (False, True)):
            with self.subTest(mode=mode, wrapped=wrapped, same_root=same_root), self.fixture(mode, wrapped, same_root) as window:
                view = window.view
                view.begin_edit("A3", cursor=2)
                before = window.outline.to_dict()
                caret = view.title_edit.cursorPosition()
                key = Qt.Key_Left if mode == "vertical" else Qt.Key_Down
                for leader in range(1, view.row_lookup["P3"] + 1):
                    self.key(window, key)
                    bar = view.horizontalScrollBar() if mode == "vertical" else view.verticalScrollBar()
                    self.assertEqual(bar.value(), view.offsets[leader] - 16)
                    self.assertEqual(view.edit_id, "A3")
                    self.assertEqual(view.title_edit.cursorPosition(), caret)
                    self.assert_group(window, mode)
                    self.assertEqual(window.outline.to_dict(), before)

    def test_page_and_ordinary_following_keep_unrelated_subtree_steps(self):
        for mode, movement in itertools.product(("vertical", "horizontal"), ("page", "ordinary")):
            with self.subTest(mode=mode, movement=movement), self.fixture(mode, same_root=True, chain_length=12, size=(340, 240)) as window:
                before = self.hierarchy_snapshot(window.outline)
                key = Qt.Key_Left if mode == "vertical" else Qt.Key_Down
                if movement == "page":
                    self.key(window, key, Qt.ShiftModifier)
                else:
                    for _ in range(7):
                        self.key(window, key)
                self.assertGreater(window.view._stair_base_depth, 0)
                selected = window.view.edit_id
                self.reveal_group_without_reanchoring(window, mode)
                self.assert_group(window, mode)
                self.assertEqual(window.view.edit_id, selected)
                self.assertEqual(self.hierarchy_snapshot(window.outline), before)

    def test_folded_anchor_and_zoom_do_not_leave_other_groups_flat(self):
        for mode in ("vertical", "horizontal"):
            with self.subTest(mode=mode), self.fixture(mode, same_root=True) as window:
                for _ in range(3):
                    self.step(window, mode)
                self.assert_group(window, mode)
                window.mutate(lambda: window.outline.toggle_collapse("P0"), "P0")
                self.app.processEvents()
                self.assertNotIn("P3", window.view.row_lookup)
                self.assert_group(window, mode)
                window.zoom("A1")
                self.app.processEvents()
                self.assert_group(window, mode)
                window.zoom(None)
                self.app.processEvents()
                self.assert_group(window, mode)

    def test_same_depth_anchor_change_indent_outdent_and_delete_refresh_group_layout(self):
        for mode, wrapped in itertools.product(("vertical", "horizontal"), (False, True)):
            with self.subTest(mode=mode, wrapped=wrapped), self.fixture(mode, wrapped, same_root=True) as window:
                outline, view = window.outline, window.view
                outline.nodes["Q3"] = Node("Q3", "同深", parent="P2")
                outline.nodes["P2"].children.append("Q3")
                view.rebuild("P0", cursor=0)
                self.app.processEvents()
                group = {name: copy.deepcopy(outline.to_dict()["nodes"][name]) for name in ("A1", "A2", "A3")}
                for _ in range(3):
                    self.step(window, mode)
                base = view._stair_base_depth
                self.assertEqual(view.edit_id, "P3")
                self.step(window, mode)
                self.assertEqual(view.edit_id, "Q3")
                self.assertEqual(view._stair_base_depth, base)
                # The anchor ID changed even though its depth did not. Inspect
                # the preceding item without changing the editing selection.
                bar = view.horizontalScrollBar() if mode == "vertical" else view.verticalScrollBar()
                bar.setValue(view.offsets[view.row_lookup["P3"]] - 16)
                self.app.processEvents()
                prior, active = self.positions(window, mode, ("P3", "Q3"))
                raw_depth = view.rows[view.row_lookup["P3"]][1]
                self.assertAlmostEqual(prior, 48 + raw_depth * view.indent, delta=1)
                self.assertAlmostEqual(active, 48, delta=1)
                self.assert_group(window, mode)
                # This checks staircase invalidation after an indent. Tab
                # now toggles whole-manuscript root level for child items.
                window.mutate(lambda: outline.indent("Q3"), "Q3")
                self.app.processEvents()
                self.assertEqual(outline.nodes["Q3"].parent, "P3")
                self.assertAlmostEqual(self.positions(window, mode, ("Q3",))[0], 48 + view.indent, delta=1)
                self.assert_group(window, mode)
                self.key(window, Qt.Key_Backtab, Qt.ShiftModifier)
                self.assertEqual(outline.nodes["Q3"].parent, "P2")
                self.assertAlmostEqual(self.positions(window, mode, ("Q3",))[0], 48, delta=1)
                self.assert_group(window, mode)
                self.key(window, Qt.Key_Backspace, Qt.ControlModifier | Qt.ShiftModifier)
                self.assertNotIn("Q3", outline.nodes)
                self.assert_group(window, mode)
                self.assertEqual({name: outline.to_dict()["nodes"][name] for name in group}, group)


if __name__ == "__main__":
    unittest.main()
