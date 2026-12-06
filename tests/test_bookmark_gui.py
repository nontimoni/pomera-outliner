import os
os.environ.setdefault('QT_QPA_PLATFORM','offscreen')
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from PyQt5.QtCore import Qt,QEvent,QRect
from PyQt5.QtGui import QColor,QPalette
from PyQt5.QtTest import QTest
from PyQt5.QtWidgets import QApplication
from pomera.app import MainWindow,OutlineView
from pomera.bookmark_ui import BookmarkDialog
from pomera.model import Outline
from pomera.storage import AtomicStore

class BookmarkGuiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):cls.app=QApplication.instance() or QApplication([])
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.root=Path(self.temp.name)
        self.dialogs=[]
        doc=Outline();self.first=doc.selected_id;doc.nodes[self.first].text='First'
        self.second=doc.add_after(self.first,'Second');doc.selected_id=self.first
        doc.appearance={'font_size':14,'writing_mode':'vertical','wrap_lines':False}
        self.store=AtomicStore(self.root/'original.json');self.store.save(doc)
        self.w=MainWindow(doc,self.store);self.w.show();self.w.activateWindow()
        self.app.processEvents();self.w.view.begin_edit(self.first,cursor=0)
    def tearDown(self):
        for dialog in self.dialogs:
            dialog.close();dialog.deleteLater()
        self.w.close();self.w.deleteLater();self.app.sendPostedEvents(None,QEvent.DeferredDelete);self.temp.cleanup()
    def test_alt_b_toggles_highlight_and_leaves_text_intact(self):
        w=self.w;before=w.outline.nodes[self.first].text
        QTest.keyClick(w.view.title_edit,Qt.Key_B,Qt.AltModifier);self.app.processEvents()
        self.assertEqual(w.bookmarks.index.ids_for(w.store.path),{self.first})
        self.assertEqual(w.view.title_edit.palette().color(QPalette.Base),QColor('#504328'))
        w.view.begin_edit(self.second,cursor=0)
        self.assertEqual(w.view.item_background(self.first),'#3b3420')
        self.assertEqual(w.view.title_edit.palette().color(QPalette.Base),QColor(w.colors['active']))
        w.view.begin_edit(self.first,cursor=0)
        QTest.keyClick(w.view.title_edit,Qt.Key_B,Qt.AltModifier);self.app.processEvents()
        self.assertEqual(w.bookmarks.index.ids_for(w.store.path),set())
        self.assertEqual(w.outline.nodes[self.first].text,before)
    def test_only_open_copies_append_and_closed_copy_catches_up(self):
        w=self.w;w.bookmarks.toggle();self.assertTrue(w.bookmarks.open_collection())
        copy_path=w.store.path;copy_first=w.outline.roots[0]
        self.assertTrue(copy_path.name.startswith('bookmark_'))
        w.view.title_edit.setText('Edited copy');w.outline.set_text(copy_first,'Edited copy');w.changed();w.save()
        self.assertTrue(w._activate_tab(0));w.view.begin_edit(self.second,cursor=0);w.bookmarks.toggle()
        self.assertEqual([w._tab_states[1].outline.nodes[i].text for i in w._tab_states[1].outline.roots],['Edited copy','Second'])
        w.close_tab(1)
        before=copy_path.read_bytes()
        third=w.outline.add_after(self.second,'Third');w.view.rebuild(third);w.changed();w.bookmarks.toggle()
        self.assertEqual(copy_path.read_bytes(),before)
        self.assertTrue(w.open_path(copy_path))
        self.assertEqual([w.outline.nodes[i].text for i in w.outline.roots],['Edited copy','Second','Third'])
        after=copy_path.read_bytes();w.bookmarks.sync_open();self.assertEqual(copy_path.read_bytes(),after)
        self.assertEqual(w.bookmarks.index.newest()[-1]['text'],'First')
    def test_list_includes_closed_files_newest_first_and_jumps_to_item(self):
        w=self.w;w.bookmarks.toggle();other=Outline();other.nodes[other.selected_id].text='Other file'
        path=self.root/'other.json';AtomicStore(path).save(other);w.open_path(path);w.bookmarks.toggle();w.close_tab(1)
        dialog=BookmarkDialog(w.bookmarks)
        try:
            self.assertEqual(dialog.tree.topLevelItem(0).text(0),'Other file')
            self.assertEqual(dialog.tree.topLevelItem(1).text(0),'First')
            self.assertTrue(w.bookmarks.open_source(w.bookmarks.index.newest()[0]))
            self.assertEqual(w.store.path,path);self.assertEqual(w.view.edit_id,other.selected_id)
        finally:dialog.deleteLater();self.app.sendPostedEvents(None,QEvent.DeferredDelete)
    def test_vertical_slope_is_two_thirds_and_horizontal_is_unchanged(self):
        w=self.w
        for size in (8,14,28,72):
            w.set_font_size(size)
            normal=max(28,w.view.metrics.height()+6)
            self.assertEqual(w.view.indent,max(18,round(normal*2/3)))
        w.set_writing_mode('horizontal')
        self.assertEqual(w.view.indent,max(28,w.view.metrics.height()+6))
    def test_new_collection_never_overwrites_same_day_file(self):
        w=self.w;w.bookmarks.toggle();w.bookmarks.open_collection();first=w.store.path;before=first.read_bytes()
        w.bookmarks.open_collection();second=w.store.path
        self.assertNotEqual(first,second);self.assertEqual(first.read_bytes(),before)
        self.assertTrue(second.stem.endswith('_2'))
    def test_named_save_moves_bookmark_from_draft_to_named_file(self):
        w=self.w;w.bookmarks.toggle();target=self.root/'named.json'
        with patch('pomera.app.QFileDialog.getSaveFileName',return_value=(str(target),'')):
            self.assertTrue(w._save_named(start_fresh=False))
        self.assertEqual(w.bookmarks.index.ids_for(target),{self.first})
        self.assertIn(self.first,w.view.bookmark_ids)
        self.assertEqual(w.bookmarks.index.ids_for(self.store.path),set())
    def test_failed_append_preserves_open_copy_and_retries(self):
        w=self.w;w.bookmarks.toggle();w.bookmarks.open_collection();state=w._tab_states[1]
        w._activate_tab(0);w.view.begin_edit(self.second,cursor=0)
        w.bookmarks.index.toggle(w.store.path,w.outline.nodes[self.second])
        before=state.outline.to_dict()
        with patch.object(state.store,'save',side_effect=OSError('full')):
            with patch('pomera.bookmark_ui.QMessageBox.warning') as warning:
                self.assertTrue(w.bookmarks.sync_open(report_errors=True))
                warning.assert_called_once()
        self.assertEqual(state.outline.to_dict(),before)
        self.assertEqual(w.bookmarks.sync_open(),[])
        self.assertEqual(len(state.outline.roots),2)

    def test_highlight_survives_all_themes_writing_modes_and_wrapping(self):
        w=self.w;w.bookmarks.toggle()
        for theme in ('dark','black','green'):
            w.set_theme(theme)
            for mode in ('horizontal','vertical'):
                w.set_writing_mode(mode)
                for wrap in (False,True):
                    w.set_wrap_lines(wrap)
                    w.view.begin_edit(self.first,cursor=0)
                    self.assertIn(self.first,w.view.bookmark_ids)
                    self.assertEqual(w.view.title_edit.palette().color(QPalette.Base),QColor('#504328'))
                    w.view.begin_edit(self.second,cursor=0)
                    self.assertEqual(w.view.item_background(self.first),'#3b3420')
                    self.assertEqual(w.view.title_edit.palette().color(QPalette.Base),QColor(w.colors['active']))

    def test_append_preserves_cursor_and_undo_does_not_restore_deleted_copy(self):
        w=self.w;w.bookmarks.toggle();w.bookmarks.open_collection()
        selected=w.view.edit_id;w.view.title_edit.setCursorPosition(3)
        w._activate_tab(0);w.view.begin_edit(self.second,cursor=0);w.bookmarks.toggle()
        w._activate_tab(1)
        self.assertEqual(w.view.edit_id,selected)
        self.assertEqual(w.view.title_edit.cursorPosition(),3)
        self.assertEqual(len(w.outline.roots),2)
        w.mutate(w.outline.undo)
        self.assertEqual(len(w.outline.roots),1)
        w.bookmarks.sync_open()
        self.assertEqual(len(w.outline.roots),1)
        w.mutate(w.outline.redo)
        self.assertEqual(len(w.outline.roots),2)

    def show_dialog(self):
        dialog=BookmarkDialog(self.w.bookmarks)
        dialog.setModal(True);dialog.show();dialog.activateWindow()
        self.app.processEvents();dialog.tree.setFocus()
        self.dialogs.append(dialog)
        return dialog

    def test_dialog_tab_once_reaches_copy_and_enter_creates_file(self):
        self.w.bookmarks.toggle();dialog=self.show_dialog()
        QTest.keyClick(dialog.tree,Qt.Key_Tab)
        self.assertIs(self.app.focusWidget(),dialog.copy_button)
        QTest.keyClick(dialog.copy_button,Qt.Key_Return)
        self.assertFalse(dialog.isVisible())
        self.assertTrue(self.w.store.path.name.startswith('bookmark_'))
        self.assertEqual(self.w.outline.nodes[self.w.outline.roots[0]].text,'First')

    def test_dialog_direct_copy_shortcut_from_preview_and_keypad(self):
        self.w.bookmarks.toggle();dialog=self.show_dialog()
        dialog.preview.setFocus()
        QTest.keyClick(dialog.preview,Qt.Key_Enter,Qt.ControlModifier | Qt.KeypadModifier)
        self.assertFalse(dialog.isVisible())
        self.assertTrue(self.w.store.path.name.startswith('bookmark_'))

    def test_dialog_arrow_navigation_enter_original_and_escape(self):
        self.w.bookmarks.toggle();dialog=self.show_dialog()
        QTest.keyClick(dialog.tree,Qt.Key_Down)
        self.assertIs(self.app.focusWidget(),dialog.copy_button)
        QTest.keyClick(dialog.copy_button,Qt.Key_Right)
        self.assertIs(self.app.focusWidget(),dialog.close_button)
        QTest.keyClick(dialog.close_button,Qt.Key_Left)
        self.assertIs(self.app.focusWidget(),dialog.copy_button)
        QTest.keyClick(dialog.copy_button,Qt.Key_Up)
        self.assertIs(self.app.focusWidget(),dialog.tree)
        with patch.object(self.w.bookmarks,'open_source',return_value=True) as opened:
            QTest.keyClick(dialog.tree,Qt.Key_Return)
            opened.assert_called_once()
        self.assertFalse(dialog.isVisible())
        dialog=self.show_dialog();QTest.keyClick(dialog.tree,Qt.Key_Escape)
        self.assertFalse(dialog.isVisible())

    def test_dialog_remove_keeps_adjacent_selection_and_handles_empty_list(self):
        w=self.w;w.bookmarks.toggle();w.view.begin_edit(self.second,cursor=0);w.bookmarks.toggle()
        dialog=self.show_dialog()
        QTest.keyClick(dialog.tree,Qt.Key_B,Qt.AltModifier)
        self.assertEqual(dialog.tree.topLevelItemCount(),1)
        self.assertEqual(dialog.tree.currentItem().text(0),'First')
        QTest.keyClick(dialog.tree,Qt.Key_B,Qt.AltModifier)
        self.assertEqual(dialog.tree.topLevelItemCount(),0)
        QTest.keyClick(dialog.tree,Qt.Key_Down)
        self.assertIs(self.app.focusWidget(),dialog.copy_button)
        QTest.keyClick(dialog.copy_button,Qt.Key_Return)
        self.assertTrue(w.store.path.name.startswith('bookmark_'))

    def test_dialog_single_column_fits_screen_and_previews_full_text(self):
        long_text='長い文章を省略せず確認する。'*50
        self.w.outline.nodes[self.first].text=long_text
        long_path=self.root/('LongName'*25+'.json')
        self.w.bookmarks.index.toggle(long_path,self.w.outline.nodes[self.first])
        for width,height in ((1024,600),(800,480),(640,360)):
            with patch.object(self.w,'screen') as screen:
                screen.return_value.availableGeometry.return_value=QRect(0,0,width,height)
                dialog=self.show_dialog()
            self.assertLessEqual(dialog.width(),width)
            self.assertLessEqual(dialog.height(),height)
            self.assertEqual(dialog.tree.columnCount(),1)
            self.assertTrue(dialog.tree.isHeaderHidden())
            self.assertEqual(dialog.preview.toPlainText(),long_text)
            self.assertGreaterEqual(dialog.tree.viewport().height(),30)
            for widget in (dialog.tree,dialog.preview,dialog.copy_button,dialog.close_button):
                self.assertTrue(dialog.rect().contains(widget.geometry()))
            dialog.close()

    def test_alt_tab_does_not_switch_manuscripts_while_dialog_is_open(self):
        self.w.new_document();dialog=self.show_dialog();before=self.w._active_index
        QTest.keyClick(dialog.tree,Qt.Key_Tab,Qt.AltModifier)
        self.assertEqual(self.w._active_index,before)

    def test_ctrl_alt_b_opens_list_without_toggling_bookmark_or_editing_text(self):
        before = self.w.outline.to_dict()
        with patch('pomera.bookmark_ui.BookmarkDialog.exec_', return_value=0) as show:
            QTest.keyClick(self.w.view.title_edit, Qt.Key_B, Qt.ControlModifier | Qt.AltModifier)
            self.app.processEvents()
            show.assert_called_once()
        self.assertEqual(self.w.outline.to_dict(), before)
        self.assertFalse(self.w.view.bookmark_ids)
        QTest.keyClick(self.w.view.title_edit, Qt.Key_B, Qt.AltModifier)
        self.app.processEvents()
        self.assertIn(self.first, self.w.view.bookmark_ids)

    def test_linux_control_warning_does_not_interrupt_bookmark_dialog(self):
        self.w.bookmarks.toggle()
        dialog = self.show_dialog()
        with patch('pomera.app.QMessageBox.warning') as warning:
            self.w._desktop_failed('test keyboard control error')
            warning.assert_not_called()
        self.assertIs(QApplication.activeModalWidget(), dialog)
        self.assertTrue(dialog.isVisible())
        self.w._desktop_recovered()

if __name__=='__main__':unittest.main()
