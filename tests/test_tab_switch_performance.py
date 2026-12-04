"""Switching cached documents must not restyle the whole widget tree."""
import os
from contextlib import ExitStack
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PyQt5.QtCore import QEvent
from PyQt5.QtGui import QPalette
from PyQt5.QtWidgets import QApplication

from pomera.app import MainWindow, THEMES
from pomera.model import Outline
from pomera.storage import AtomicStore


class TabSwitchPerformanceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.directory = Path(self.temp.name)
        outline, store = self.make_document("horizontal.json", "horizontal", 14)
        self.window = MainWindow(outline, store)
        self.window.show()
        self.app.processEvents()
        _, second = self.make_document("vertical.json", "vertical", 24)
        self.assertTrue(self.window.open_path(second.path))
        self.select_tab(0)
        self.window.timer.stop()
        self.window.sleep_controller.timer.stop()

    def tearDown(self):
        self.window.close()
        self.window.deleteLater()
        self.app.sendPostedEvents(None, QEvent.DeferredDelete)
        self.temp.cleanup()

    def make_document(self, name, mode, size):
        outline = Outline()
        outline.set_text(outline.selected_id, "それぞれの原稿を保持する")
        outline.set_note(outline.selected_id, "別々の補足")
        outline.appearance = {"font_size": size, "writing_mode": mode}
        store = AtomicStore(self.directory / name)
        store.save(outline)
        return outline, store

    def select_tab(self, index):
        self.window.tabs.setCurrentIndex(index)
        self.app.processEvents()

    def test_cached_clean_switches_do_not_reset_identical_styles_or_palettes(self):
        # Let each newly created editor finish its initial Qt style polish.
        # The measurement below covers repeated use of already shown views.
        self.select_tab(1)
        self.select_tab(0)
        views = [state.view for state in self.window._tab_states]
        documents = [state.outline.to_dict() for state in self.window._tab_states]
        targets = [self.window, self.window.hint]
        targets.extend(editor for view in views for editor in (view.title_edit, view.note_edit))
        with ExitStack() as stack:
            setters = []
            for widget in targets:
                for method in ("setStyleSheet", "setPalette"):
                    setter = stack.enter_context(patch.object(widget, method, wraps=getattr(widget, method)))
                    setters.append((widget, method, setter))
            for index in (1, 0, 1, 0):
                self.select_tab(index)
            for widget, method, setter in setters:
                self.assertEqual(setter.call_count, 0, f"{type(widget).__name__}.{method}")
        self.assertEqual([state.view for state in self.window._tab_states], views)
        self.assertEqual([state.outline.to_dict() for state in self.window._tab_states], documents)

    def test_non_input_menu_events_do_not_search_the_widget_tree(self):
        # A global stylesheet change generates many events on owned menus.
        # None of these events needs keyboard/context-menu ownership checks.
        menu = self.window.command_menu
        with patch.object(self.window, "findChildren", wraps=self.window.findChildren) as search:
            for kind in (QEvent.StyleChange, QEvent.LayoutRequest, QEvent.PolishRequest,
                         QEvent.PaletteChange, QEvent.FontChange):
                self.app.sendEvent(menu, QEvent(kind))
            self.app.processEvents()
            self.assertEqual(search.call_count, 0)

    def assert_active_appearance(self, mode, size, theme):
        self.assertEqual((self.window.writing_mode, self.window.font_size), (mode, size))
        self.assertEqual(self.window.view.font_body.pointSize(), size)
        self.assertEqual(self.window.view.title_edit.font().pointSize(), size)
        colors = THEMES[theme]
        self.assertEqual(self.window.palette().color(QPalette.Window).name(), colors["background"])
        for editor in (self.window.view.title_edit, self.window.view.note_edit):
            for role, key in ((QPalette.Base, "active"), (QPalette.Text, "text"),
                              (QPalette.Highlight, "selection"), (QPalette.HighlightedText, "selection_text")):
                self.assertEqual(editor.palette().color(role).name(), colors[key])

    def test_cached_and_new_views_receive_changed_theme_without_losing_appearance(self):
        views = [state.view for state in self.window._tab_states]
        self.window.set_theme("green")
        self.assert_active_appearance("horizontal", 14, "green")
        self.select_tab(1)
        self.assertIs(self.window.view, views[1])
        self.assert_active_appearance("vertical", 24, "green")
        _, third = self.make_document("new.json", "horizontal", 28)
        self.assertTrue(self.window.open_path(third.path))
        self.app.processEvents()
        self.assert_active_appearance("horizontal", 28, "green")
        self.window.set_theme("black")
        for index, mode, size in ((0, "horizontal", 14), (1, "vertical", 24), (2, "horizontal", 28)):
            self.select_tab(index)
            self.assert_active_appearance(mode, size, "black")
            if index < len(views):
                self.assertIs(self.window.view, views[index])


if __name__ == "__main__":
    unittest.main()
