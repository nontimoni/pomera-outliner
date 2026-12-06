"""Bookmarks across open and closed manuscripts, with editable collection tabs."""
from datetime import datetime
from pathlib import Path

from PyQt5.QtCore import QEvent, Qt
from PyQt5.QtWidgets import (QDialog, QHBoxLayout, QLabel, QMessageBox,
                            QPlainTextEdit, QPushButton, QSizePolicy, QTreeWidget,
                            QTreeWidgetItem, QVBoxLayout)

from .bookmarks import BookmarkIndex, append_bookmarks, new_collection
from .model import Outline
from .session import DocumentSession, default_save_name
from .storage import AtomicStore


class BookmarkController:
    def __init__(self, window):
        self.window = window
        self.dialog = None
        self.error = None
        try:
            self.index = BookmarkIndex(window.session.directory)
        except (OSError, ValueError) as error:
            self.index = None
            self.error = str(error)

    def available(self):
        if self.index is None:
            QMessageBox.warning(self.window, 'ブックマークを開けません', self.error)
            return False
        return True

    def refresh_highlights(self):
        if self.index is None:
            return
        for state in self.window._tab_states:
            if state.view is not None and isinstance(state.outline, Outline):
                state.view.bookmark_ids = self.index.ids_for(state.store.path)
                state.view.apply_bookmark_style()
                state.view.viewport().update()

    def saved(self, path, outline):
        if self.index is None:
            return
        try:
            self.index.refresh_source(path, outline)
        except (OSError, ValueError) as error:
            self.error = str(error)

    def relocated(self, before, after):
        if self.index is None:
            return
        try:
            self.index.relocate(before, after)
            self.refresh_highlights()
        except (OSError, ValueError) as error:
            self.error = str(error)
            QMessageBox.warning(self.window, '原稿は保存しました', 'ブックマークの参照先を更新できません。\n' + str(error))

    def toggle(self):
        w = self.window
        if w.is_canvas() or not self.available() or not w._finish_input_for_file_action():
            return
        if w.dirty and not w.save(show_error=True):
            return
        try:
            added = self.index.toggle(w.store.path, w.outline.nodes[w.view.edit_id])
            self.refresh_highlights()
            errors = self.sync_open() if added else []
            w.notice = 'ブックマークを追加しました' if added else 'ブックマークを解除しました'
            w.update_status()
            if errors:
                QMessageBox.warning(w, 'ブックマークは登録しました', '一部の編集用原稿へ追記できません。次に開いたときに再試行します。\n\n' + '\n'.join(errors))
        except (OSError, ValueError) as error:
            QMessageBox.warning(w, 'ブックマークを変更できません', str(error))
        finally:
            if w.dirty:
                w.timer.start()

    def refresh_sources(self):
        """Read only bookmarked files; open tabs are authoritative over disk."""
        w = self.window
        w._capture_tab()
        opened = {str(s.store.path.resolve()): s.outline for s in w._tab_states}
        for source in {i['source'] for i in self.index.data['items']}:
            try:
                if source in opened:
                    document = opened[source]
                elif Path(source).is_file():
                    document = AtomicStore(source).load()
                else:
                    continue
                self.index.refresh_source(source, document)
            except (OSError, ValueError):
                # Retain the last good content when its original is unavailable.
                continue

    def sync_open(self, report_errors=False):
        """Append to open tabs only. Closed files catch up on their next open."""
        w = self.window
        if self.index is None or not w._tab_states:
            return []
        w._capture_tab()
        errors = []
        for number, state in enumerate(w._tab_states):
            outline = state.outline
            if not isinstance(outline, Outline) or outline.bookmark_export is None:
                continue
            sync = getattr(w, 'sync_controller', None)
            if sync is not None and state.store.path.resolve() in sync._pending_reloads:
                continue
            if state.view is not None and state.view.composing:
                continue
            try:
                staged = append_bookmarks(outline, self.index.data['items'])
                if staged is None:
                    continue
                state.store.save(staged)
                outline._record()
                outline.nodes, outline.roots = staged.nodes, staged.roots
                outline.selected_id, outline.focus_id = staged.selected_id, staged.focus_id
                outline.bookmark_export = staged.bookmark_export
                state.dirty = False
                state.last_error = None
                if number == w._active_index:
                    w.dirty = False
                    w.last_error = None
                    self.rebuild_view(state)
                else:
                    state.bookmark_refresh = True
            except (OSError, ValueError) as error:
                errors.append(state.store.path.name + ': ' + str(error))
        self.refresh_highlights()
        if errors and report_errors:
            QMessageBox.warning(w, 'ブックマークを追記できません',
                '編集用原稿の内容は保持しています。次に開いたときに再試行します。\n\n' + '\n'.join(errors))
        return errors

    @staticmethod
    def rebuild_view(state):
        view = state.view
        if view is None:
            return
        from .app import python_position
        field = view.edit_field
        editor = view.title_edit if field == 'text' else view.note_edit
        if hasattr(editor, 'cursorPosition'):
            cursor = python_position(editor.text(), editor.cursorPosition())
        else:
            cursor = python_position(editor.toPlainText(), editor.textCursor().position())
        sx, sy = view.horizontalScrollBar().value(), view.verticalScrollBar().value()
        view.rebuild(state.outline.selected_id, cursor=cursor, field=field)
        view.horizontalScrollBar().setValue(sx)
        view.verticalScrollBar().setValue(sy)
        state.bookmark_refresh = False

    def show(self):
        w = self.window
        if not self.available() or not w._finish_input_for_file_action():
            return
        if w.dirty and not w.save(show_error=True):
            return
        self.refresh_sources()
        self.dialog = BookmarkDialog(self)
        self.dialog.exec_()
        self.dialog.deleteLater()
        self.dialog = None
        w.view.focus_editor()

    def open_source(self, item):
        w = self.window
        if not w.open_path(item['source']):
            return False
        if not isinstance(w.outline, Outline) or item['node_id'] not in w.outline.nodes:
            QMessageBox.information(w, '元の項目がありません', '項目が削除された可能性があります。一覧には最後に確認した文章を残しています。')
            return False
        w.outline.focus_id = None
        node_id = item['node_id']
        parent = w.outline.nodes[node_id].parent
        while parent is not None:
            w.outline.nodes[parent].collapsed = False
            parent = w.outline.nodes[parent].parent
        w.view.rebuild(node_id, cursor=0)
        w.changed()
        return True

    def open_collection(self):
        w = self.window
        if not w._finish_input_for_file_action() or (w.dirty and not w.save(show_error=True)):
            return False
        self.refresh_sources()
        directory = w.session.directory
        stem = 'bookmark_' + default_save_name().removesuffix('.json')
        serial = 1
        path = directory / (stem + '.json')
        while path.exists() or Path(str(path) + '.lock').exists():
            serial += 1
            path = directory / (stem + '_' + str(serial) + '.json')
        lock = None
        try:
            lock = DocumentSession._acquire_lock(path)
            document = new_collection(self.index.data['items'], w.outline.appearance)
            AtomicStore(path).save(document)
            self.index.register_export(path, document.bookmark_export['id'])
        except (OSError, ValueError) as error:
            QMessageBox.warning(w, '編集用原稿を作成できません', str(error))
            return False
        finally:
            if lock is not None:
                lock.unlock()
        return w.open_path(path)


class BookmarkDialog(QDialog):
    def __init__(self, controller):
        super().__init__(controller.window)
        self.controller = controller
        self.setObjectName('bookmarkDialog')
        self.setWindowTitle('ブックマーク一覧 — 全ファイル・新しい順')
        available = controller.window.screen().availableGeometry()
        self.resize(min(900, available.width() - 24), min(520, available.height() - 48))
        c = controller.window.colors
        self.setStyleSheet(f'''
            QDialog#bookmarkDialog, QDialog#bookmarkDialog QWidget {{ font-size: 16px; }}
            QDialog#bookmarkDialog QTreeWidget {{ border: none; background: {c['background']}; padding: 0; }}
            QDialog#bookmarkDialog QTreeWidget::item {{ padding: 5px 2px; }}
            QDialog#bookmarkDialog QTreeWidget::item:selected {{ background: {c['selection']}; color: {c['selection_text']}; }}
            QDialog#bookmarkDialog QPlainTextEdit {{ border: none; border-top: 1px solid {c['border']}; background: {c['background']}; padding: 4px 0; }}
            QDialog#bookmarkDialog QLabel {{ color: {c['muted']}; }}
            QDialog#bookmarkDialog QPushButton {{ background: {c['background']}; border: 2px solid {c['border']}; padding: 6px 10px; }}
            QDialog#bookmarkDialog QPushButton:focus {{ background: {c['selection']}; color: {c['selection_text']}; border-color: {c['accent']}; }}
        ''')
        layout = QVBoxLayout(self)
        self.tree = QTreeWidget()
        self.tree.setColumnCount(1)
        self.tree.setHeaderHidden(True)
        self.tree.setRootIsDecorated(False)
        self.tree.setUniformRowHeights(True)
        self.tree.setTabKeyNavigation(False)
        self.tree.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.tree.setTextElideMode(Qt.ElideRight)
        self.tree.setMinimumHeight(80)
        self.tree.itemSelectionChanged.connect(self.selection_changed)
        self.tree.itemDoubleClicked.connect(lambda *_: self.open_original())
        layout.addWidget(self.tree, 3)
        self.preview = QPlainTextEdit()
        self.preview.setReadOnly(True)
        self.preview.setTabChangesFocus(True)
        self.preview.setMinimumHeight(60)
        self.preview.setMaximumHeight(120)
        layout.addWidget(self.preview, 1)
        self.source_label = QLabel()
        self.source_label.setTextFormat(Qt.PlainText)
        self.source_label.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.source_label.setMinimumWidth(0)
        self._source_text = ''
        layout.addWidget(self.source_label)
        self.key_hint = QLabel('↑↓ 選択　Enter 元の項目　Tab 操作へ　Alt＋B 解除')
        self.key_hint.setWordWrap(True)
        layout.addWidget(self.key_hint)
        actions = QHBoxLayout()
        self.copy_button = QPushButton('編集用ファイルを開く（Ctrl＋Enter）')
        self.copy_button.clicked.connect(self.open_copy)
        actions.addWidget(self.copy_button, 1)
        self.close_button = QPushButton('閉じる（Esc）')
        self.close_button.clicked.connect(self.reject)
        actions.addWidget(self.close_button)
        layout.addLayout(actions)
        for button in (self.copy_button, self.close_button):
            button.setAutoDefault(False)
            button.setDefault(False)
        # The first Tab goes straight to the main action, not through cells or
        # the read-only preview. Focus remains visibly distinct from selection.
        self.setTabOrder(self.tree, self.copy_button)
        self.setTabOrder(self.copy_button, self.close_button)
        self.setTabOrder(self.close_button, self.preview)
        self.setTabOrder(self.preview, self.tree)
        for widget in (self.tree, self.copy_button, self.close_button, self.preview):
            widget.installEventFilter(self)
        self.refresh()
        self.tree.setFocus(Qt.OtherFocusReason)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.update_source_label()

    def update_source_label(self):
        if hasattr(self, 'source_label'):
            self.source_label.setText(self.source_label.fontMetrics().elidedText(
                self._source_text, Qt.ElideMiddle, max(0, self.width() - 24)))

    def eventFilter(self, watched, event):
        if event.type() in (QEvent.ShortcutOverride, QEvent.KeyPress, QEvent.KeyRelease):
            key, mods = event.key(), event.modifiers() & ~Qt.KeypadModifier
            action = None
            if key in (Qt.Key_Return, Qt.Key_Enter) and mods == Qt.ControlModifier:
                action = self.open_copy
            elif key == Qt.Key_B and mods == Qt.AltModifier:
                action = self.remove
            elif key in (Qt.Key_Return, Qt.Key_Enter) and mods == Qt.NoModifier:
                if watched is self.tree:
                    action = self.open_original
                elif watched in (self.copy_button, self.close_button):
                    action = watched.click
            if action is not None:
                if event.type() == QEvent.KeyPress and not event.isAutoRepeat():
                    action()
                event.accept()
                return True
            if event.type() == QEvent.KeyPress and mods == Qt.NoModifier:
                target = None
                if watched is self.tree and key == Qt.Key_Down:
                    row = self.tree.indexOfTopLevelItem(self.tree.currentItem())
                    if row >= self.tree.topLevelItemCount() - 1:
                        target = self.copy_button
                elif watched is self.copy_button:
                    if key == Qt.Key_Up:
                        target = self.tree
                    elif key in (Qt.Key_Right, Qt.Key_Down):
                        target = self.close_button
                elif watched is self.close_button:
                    if key == Qt.Key_Up:
                        target = self.tree
                    elif key == Qt.Key_Left:
                        target = self.copy_button
                if target is not None:
                    target.setFocus(Qt.TabFocusReason)
                    event.accept()
                    return True
        return super().eventFilter(watched, event)

    def current(self):
        selected = self.tree.currentItem()
        if selected is None:
            return None
        return next((i for i in self.controller.index.data['items'] if i['id'] == selected.data(0, Qt.UserRole)), None)

    def refresh(self):
        previous = self.tree.indexOfTopLevelItem(self.tree.currentItem())
        self.tree.clear()
        for item in self.controller.index.newest():
            label = item['text'].replace('\n', ' ')[:120] or '（空の項目）'
            row = QTreeWidgetItem([label])
            row.setData(0, Qt.UserRole, item['id'])
            self.tree.addTopLevelItem(row)
        if self.tree.topLevelItemCount():
            index = max(0, min(previous, self.tree.topLevelItemCount() - 1))
            self.tree.setCurrentItem(self.tree.topLevelItem(index))
            self.tree.scrollToItem(self.tree.currentItem())
        self.selection_changed()

    def selection_changed(self):
        item = self.current()
        self.preview.setPlainText(item['text'] + ('\n\n' + item['note'] if item['note'] else '') if item else 'ブックマークはまだありません。Alt＋Bで追加できます。')
        if item:
            when = datetime.fromisoformat(item['created_at']).astimezone().strftime('%Y/%m/%d %H:%M')
            self._source_text = Path(item['source']).name + ' · ' + when
            self.source_label.setToolTip(item['source'])
        else:
            self._source_text = ''
            self.source_label.setToolTip('')
        self.update_source_label()

    def remove(self):
        item = self.current()
        if item:
            try:
                self.controller.index.remove(item['id'])
                self.controller.refresh_highlights()
                self.refresh()
            except (OSError, ValueError) as error:
                QMessageBox.warning(self, '解除できません', str(error))

    def open_original(self):
        item = self.current()
        if item and self.controller.open_source(item):
            self.accept()

    def open_copy(self):
        if self.controller.open_collection():
            self.accept()
