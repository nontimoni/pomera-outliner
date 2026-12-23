"""Device-local editor integration for immutable document synchronization."""
from pathlib import Path
import shutil
import sys
from uuid import uuid4

from PyQt5.QtCore import QObject, Qt, QThread, QTimer, pyqtSignal
from PyQt5.QtGui import QColor, QFontDatabase, QPalette
from PyQt5.QtWidgets import (QApplication, QDialog, QFormLayout, QHBoxLayout,
                             QLabel, QLineEdit, QListWidget, QListWidgetItem,
                             QMessageBox, QPushButton, QTabWidget, QVBoxLayout, QWidget)

from .session import store_for_path
from .file_dialog import AppFileDialog as QFileDialog


class _NetworkTask(QThread):
    def __init__(self, parent, operation):
        super().__init__(parent)
        self.operation = operation
        self.result = {}

    def run(self):
        try:
            self.result = self.operation()
        except (OSError, ValueError, RuntimeError) as error:
            self.result = {"running": False, "error": str(error)}


class SyncController(QObject):
    changed = pyqtSignal()

    def __init__(self, window):
        super().__init__(window)
        self.window = window
        self.directory = window.session.directory
        self.exchange = self.directory / "sync-exchange"
        self.engine = None
        self.transport = None
        self.dialog = None
        self.result = None
        self.message = "同期はまだ設定されていません"
        self.network = {}
        self._busy = False
        self._closed = False
        self._network_task = None
        self._scan_pending = False
        self._stop_requested = False
        self._pending_reloads = set()
        self.enabled = str(window.settings.value("sync/enabled", "false")).lower() == "true"
        self.device_name = window.settings.value("sync/device_name", "Mac" if sys.platform == "darwin" else "DM200")
        self.timer = QTimer(self)
        self.timer.setInterval(15000)
        self.timer.timeout.connect(self._auto_sync)
        self._deferred = QTimer(self)
        self._deferred.setSingleShot(True)
        self._deferred.timeout.connect(self._auto_sync)
        if self.enabled:
            QTimer.singleShot(0, self.start)

    def _announce(self, message):
        self.message = message
        self.changed.emit()

    def _prepare(self):
        if self.engine is None or self.engine.device_name != self.device_name:
            from .sync import SyncEngine
            self.engine = SyncEngine(self.directory, self.exchange, self.device_name)
        if self.transport is None:
            from .sync_transport import SyncthingManager
            executable = self.window.settings.value("sync/executable", "") or None
            self.transport = SyncthingManager(self.directory, self.exchange, executable=executable)

    def start(self):
        if self._closed or self._busy:
            return False
        if self._network_task is not None:
            self._announce("現在の通信処理が終わってから、同期を開始してください")
            return False
        self._busy = True
        try:
            self._prepare()
            self.enabled = True
            self.window.settings.setValue("sync/enabled", True)
            self.window.settings.setValue("sync/device_name", self.device_name)
            self.window.settings.sync()
            self._announce("Wi-Fi同期を準備しています…")
            if self._network_task is None:
                self._start_network(self.transport.start, sync_after=True)
        except (OSError, ValueError, RuntimeError) as error:
            self.network = {"running": False, "error": str(error)}
        finally:
            self._busy = False
        if self.engine is not None:
            self.timer.start()
            return self.run_once(request_network=False)
        self._announce(str(self.network.get("error") or "同期を開始できませんでした"))
        return False

    def stop(self):
        self.timer.stop()
        self._deferred.stop()
        self.enabled = False
        self.window.settings.setValue("sync/enabled", False)
        self.window.settings.sync()
        if self._network_task is not None:
            self._stop_requested = True
        elif self.transport is not None:
            self._start_network(lambda: (self.transport.stop(), {})[1])
        self.network = {}
        self._announce("同期を停止しました。原稿と同期用の保存済みデータは保持しています")

    def _start_network(self, operation, sync_after=False):
        if self._network_task is not None or self._closed:
            return
        task = _NetworkTask(self, operation)
        self._network_task = task
        task.finished.connect(lambda: self._network_finished(task, sync_after))
        task.start()
        self.changed.emit()

    def _network_finished(self, task, sync_after):
        self._network_task = None
        self.network = task.result
        task.deleteLater()
        if self._closed:
            return
        if self._stop_requested:
            self._stop_requested = False
            self._start_network(lambda: (self.transport.stop(), {})[1])
            return
        if self.enabled:
            if sync_after:
                self.run_once(request_network=False)
            else:
                self._announce(self._summary())
        else:
            self.changed.emit()

    def _poll_network(self):
        if self.transport is None or self._network_task is not None:
            return
        scan = self._scan_pending
        self._scan_pending = False
        def operation():
            if scan:
                self.transport.request_scan()
            return self.transport.status()
        self._start_network(operation)

    def register_path(self, path, title=None):
        if not self.enabled or self.engine is None:
            return None
        path = Path(path).resolve()
        if self.engine.is_conflict_path(path):
            return None
        try:
            return self.engine.register(path, title)
        except (OSError, ValueError) as error:
            self._announce("同期への登録を保留しています：" + str(error))
            return None

    def _flush_open_documents(self):
        window = self.window
        if self._pending_reloads:
            self._reload_paths(self._pending_reloads)
            if self._pending_reloads:
                self._announce("受信した原稿を読み直せるまで、同期と上書き保存を保留しています")
                return False
        window._capture_tab()
        if any(state.view is not None and state.view.composing for state in window._tab_states):
            self._announce("日本語の変換確定後に同期します")
            return False
        if any(state.view is not None and (
                getattr(state.view, "_keyboard_move_group", None) is not None or
                getattr(state.view, "_gesture", None)) for state in window._tab_states):
            self._announce("項目の移動が終わってから同期します")
            return False
        if window.dirty and not window.save():
            self._announce("原稿を保存できないため、同期を保留しています")
            return False
        window._capture_tab()
        for state in window._tab_states:
            if state.dirty:
                try:
                    state.store.save(state.outline)
                    state.dirty, state.last_error = False, None
                except (OSError, ValueError) as error:
                    state.last_error = error
                    self._announce("原稿を保存できないため、同期を保留しています：" + str(error))
                    return False
        return True

    def _track_open_documents(self):
        for state in self.window._tab_states:
            self.register_path(state.store.path, self.window.document_name(state.store, state.session))

    def _reload_paths(self, paths):
        window = self.window
        self._pending_reloads.update(Path(path).resolve() for path in paths)
        self._pending_reloads.intersection_update(state.store.path.resolve() for state in window._tab_states)
        if not self._pending_reloads:
            return
        window._capture_tab()
        prepared = []
        for index, state in enumerate(window._tab_states):
            if state.store.path.resolve() not in self._pending_reloads:
                continue
            try:
                store = store_for_path(state.store.path)
                prepared.append((index, state, store, store.load()))
            except (OSError, ValueError) as error:
                state.last_error = error
                if state.view is not None:
                    state.view.setEnabled(False)
                if index == window._active_index:
                    window.last_error = error
                    window.notice = "受信した原稿を読み直すまで編集を保留しています"
                    window.update_status()
        reload_active = False
        for index, state, store, document in prepared:
            if getattr(document, "kind", None) != "thinkdraw":
                old = state.outline
                if old.selected_id in document.nodes:
                    document.selected_id = old.selected_id
                if old.focus_id in document.nodes:
                    document.focus_id = old.focus_id
            if document.appearance is None:
                document.appearance = dict(window.legacy_appearance)
            old_view = state.view
            state.outline, state.store = document, store
            state.session.store = store
            window.workspace.outlines[index] = document
            state.dirty, state.last_error = False, None
            state.notice = "別の端末での編集を受信しました"
            state.font_size = document.appearance["font_size"]
            state.writing_mode = document.appearance["writing_mode"]
            state.view = None
            window.tabs.setTabText(index, window.document_name(store, state.session))
            if old_view is not None:
                window.stack.removeWidget(old_view)
                old_view.hide()
                old_view.deleteLater()
            if index == window._active_index:
                reload_active = True
            self._pending_reloads.discard(store.path.resolve())
        if reload_active:
            window._show_tab(window._active_index)

    def ensure_current_ready(self):
        path = self.window.store.path.resolve()
        if path in self._pending_reloads:
            self._reload_paths(self._pending_reloads)
        return path not in self._pending_reloads

    def _auto_sync(self):
        # A periodic tick must not turn an in-progress keystroke into a
        # blocking SD save. Let the editor's own autosave timer finish first.
        if not self.enabled or self._closed:
            return
        if self.window.dirty and self.window.timer.isActive():
            self._deferred.start(1000)
            return
        self.run_once(automatic=True)

    def run_once(self, checked=False, request_network=True, *, automatic=False):
        if not self.enabled or self.engine is None or self._busy or self._closed:
            return False
        self._deferred.stop()
        self._busy = True
        try:
            if not self._flush_open_documents():
                return False
            self._track_open_documents()
            self.result = self.engine.sync()
            self._reload_paths(self.result.updated_paths)
            for index, state in enumerate(self.window._tab_states):
                title = self.window.document_name(state.store, state.session)
                self.window.tabs.setTabText(index, ("● " if state.dirty else "") + title)
            self.window.update_status()
            self._scan_pending = self._scan_pending or bool(self.result.published)
            # Syncthing transfers files independently. Its REST status is
            # only displayed in the sync dialog; never suppress a new scan.
            visible = self.dialog is not None and self.dialog.isVisible()
            if (request_network and self.network.get("running")
                    and (not automatic or self._scan_pending or visible)):
                self._poll_network()
            self._announce(self._summary())
            return not self.result.errors and not self._pending_reloads
        except (OSError, ValueError, RuntimeError) as error:
            self._announce("同期を保留しています：" + str(error))
            return False
        finally:
            self._busy = False

    def _summary(self):
        if self._pending_reloads:
            return "受信した原稿を読み直せるまで、編集と上書き保存を保留しています"
        if self.result is not None and self.result.errors:
            return "一部の原稿を同期できません：" + "\n".join(self.result.errors)
        if self.result is not None and self.result.conflicts:
            return f"同時編集が{len(self.result.conflicts)}件あります。両方の版を保存しています"
        if self.network.get("error"):
            return "原稿はこの端末に保存済みです。Wi-Fi同期：" + self.network["error"]
        if not self.network.get("running"):
            return "原稿はこの端末に保存済みです。Wi-Fi同期は停止しています"
        if not self.network.get("paired_peers"):
            return "準備ができました。「スマホ接続」を開くか、相手のIDを入力してください"
        if not self.network.get("connected_peers"):
            return "相手の端末への接続を待っています。この間も編集できます"
        if self.network.get("synced"):
            return "同期用データの転送が完了しました。相手のアプリで順次反映されます"
        return "相手の端末と同期しています…"

    def pair(self, device_id):
        if not self.enabled:
            self.start()
        if self.transport is None or self._network_task is not None:
            self._announce("同期の起動を待ってから、相手のIDを登録してください")
            return False
        def operation():
            self.transport.pair(device_id.strip(), "もう一方の端末")
            return self.transport.status()
        self._start_network(operation, sync_after=True)
        self._announce("相手の端末を登録しています…")
        return True

    def accept_pending(self, device_id):
        """Approve one confirmed ID. A disappeared request must never fall back to manual pairing."""
        if (not self.enabled or self._closed or self.transport is None or self._network_task is not None
                or not self.network.get("running")
                or not any(p["device_id"] == device_id for p in self.network.get("pending_devices", []))):
            return False

        def operation():
            try:
                return self.transport.accept_pending(device_id)
            except (OSError, ValueError, RuntimeError) as error:
                # A stale request should not shut down an otherwise healthy sync session.
                return {**self.transport.status(), "approval_error": str(error)}

        self._start_network(operation, sync_after=True)
        self._announce("スマホを登録しています…")
        return True

    def resolve(self, document_id, revision_id):
        if self._busy or self.engine is None:
            return False
        self._busy = True
        try:
            if not self._flush_open_documents():
                return False
            self._track_open_documents()
            # Publish any editing done after the version list was displayed.
            before = self.engine.sync()
            self._reload_paths(before.updated_paths)
            result = self.engine.resolve(document_id, revision_id)
            self._reload_paths(result.updated_paths)
            self.result = result
        except (OSError, ValueError, RuntimeError) as error:
            self._announce("この版を採用できません：" + str(error))
            return False
        finally:
            self._busy = False
        return self.run_once()

    def show_dialog(self):
        if self.dialog is None:
            self.dialog = SyncDialog(self)
        self.dialog.refresh()
        self.dialog.show()
        self.dialog.raise_()
        self.dialog.activateWindow()
        if self.enabled and self.network.get("running"):
            self._poll_network()

    def open_conflict_copy(self, path, title):
        """Inspect an editable copy without changing the retained revision."""
        if self.engine is None or not self.engine.is_conflict_path(path):
            return False
        source = Path(path)
        drafts = self.directory / "drafts"
        drafts.mkdir(parents=True, exist_ok=True)
        target = drafts / (uuid4().hex + (".thinkdraw" if source.name == "root.md" else ".json"))
        try:
            if source.name == "root.md":
                shutil.copytree(source.parent, target)
                target = target / "root.md"
            else:
                shutil.copyfile(source, target)
            self.register_path(target, title + "（比較用コピー）")
            return self.window.open_path(target)
        except (OSError, ValueError) as error:
            self._announce("比較用のコピーを開けません：" + str(error))
            return False

    def close(self):
        self.timer.stop()
        self._deferred.stop()
        if self.enabled and self.engine is not None:
            self.run_once(request_network=False)
        self._closed = True
        if self._network_task is not None:
            self._network_task.wait()
        if self.transport is not None:
            self.transport.stop()


class SyncDialog(QDialog):
    def __init__(self, controller):
        super().__init__(controller.window)
        self.controller = controller
        self.setObjectName("syncDialog")
        self._theme = None
        self.setWindowTitle("端末間の同期")
        self.resize(760, 520)
        self.setMinimumSize(420, 360)
        layout = QVBoxLayout(self)
        layout.setSpacing(6)
        self.status = QLabel()
        self.status.setTextFormat(Qt.PlainText)
        self.status.setWordWrap(True)
        self.status.setTextInteractionFlags(Qt.TextSelectableByKeyboard | Qt.TextSelectableByMouse)
        layout.addWidget(self.status)
        controls = QHBoxLayout()
        self.enable_button = QPushButton("同期を開始(&E)")
        self.enable_button.clicked.connect(self.start)
        controls.addWidget(self.enable_button)
        self.phone_button = QPushButton("スマホ接続(&Q)…")
        self.phone_button.clicked.connect(self.show_pairing)
        controls.addWidget(self.phone_button)
        self.stop_button = QPushButton("同期を停止(&T)")
        self.stop_button.clicked.connect(controller.stop)
        controls.addWidget(self.stop_button)
        sync_button = QPushButton("今すぐ同期(&S)")
        sync_button.clicked.connect(controller.run_once)
        controls.addWidget(sync_button)
        layout.addLayout(controls)
        form = QFormLayout()
        form.setFieldGrowthPolicy(QFormLayout.AllNonFixedFieldsGrow)
        form.setFormAlignment(Qt.AlignLeft | Qt.AlignTop)
        form.setLabelAlignment(Qt.AlignLeft | Qt.AlignVCenter)
        self.name = QLineEdit(controller.device_name)
        form.addRow("この端末の名前(&N)", self.name)
        id_row = QHBoxLayout()
        self.local_id = QLineEdit()
        self.local_id.setReadOnly(True)
        id_font = QFontDatabase.systemFont(QFontDatabase.FixedFont)
        id_font.setPointSize(9)
        self.local_id.setFont(id_font)
        self.local_id.setAccessibleName("この端末のID")
        self.local_id.setPlaceholderText("同期を開始すると表示されます")
        id_row.addWidget(self.local_id, 1)
        copy = QPushButton("コピー(&C)")
        copy.clicked.connect(lambda: QApplication.clipboard().setText(self.local_id.text()))
        id_row.addWidget(copy)
        form.addRow("この端末のID", id_row)
        peer_row = QHBoxLayout()
        self.peer_id = QLineEdit()
        self.peer_id.setPlaceholderText("相手の端末で表示されたID")
        peer_row.addWidget(self.peer_id, 1)
        pair = QPushButton("相手を登録(&P)")
        pair.clicked.connect(lambda: controller.pair(self.peer_id.text()))
        peer_row.addWidget(pair)
        peer_label = QLabel("相手のID(&I)")
        peer_label.setBuddy(self.peer_id)
        form.addRow(peer_label, peer_row)
        layout.addLayout(form)
        self.tabs = QTabWidget()
        library = QWidget()
        library_layout = QVBoxLayout(library)
        self.documents = QListWidget()
        self.documents.setAccessibleName("同期する原稿")
        self.documents.itemDoubleClicked.connect(self.open_document)
        library_layout.addWidget(self.documents)
        open_button = QPushButton("選んだ原稿を開く(&O)")
        open_button.clicked.connect(self.open_document)
        library_layout.addWidget(open_button)
        self.tabs.addTab(library, "原稿")
        conflicts = QWidget()
        conflict_layout = QVBoxLayout(conflicts)
        label = QLabel("同時編集された原稿です。コピーを開いて比較し、続ける版を選べます。\n採用しなかった版も、この端末に別ファイルとして残ります。")
        label.setWordWrap(True)
        conflict_layout.addWidget(label)
        self.versions = QListWidget()
        self.versions.setAccessibleName("同時編集された版")
        conflict_layout.addWidget(self.versions)
        choices = QHBoxLayout()
        inspect = QPushButton("この版をコピーして開く(&V)")
        inspect.clicked.connect(self.open_version)
        choices.addWidget(inspect)
        adopt = QPushButton("この版を採用(&A)")
        adopt.clicked.connect(self.adopt_version)
        choices.addWidget(adopt)
        conflict_layout.addLayout(choices)
        self.tabs.addTab(conflicts, "同時編集")
        layout.addWidget(self.tabs, 1)
        bottom = QHBoxLayout()
        help_button = QPushButton("準備・使い方(&H)")
        help_button.clicked.connect(self.help)
        bottom.addWidget(help_button)
        executable = QPushButton("Syncthingを選択…")
        executable.clicked.connect(self.choose_executable)
        bottom.addWidget(executable)
        bottom.addStretch(1)
        close = QPushButton("閉じる（Esc）")
        close.clicked.connect(self.hide)
        bottom.addWidget(close)
        layout.addLayout(bottom)
        keys = QLabel("Tab で移動　Enter で決定　Alt+Q でスマホ接続　Esc で閉じる")
        keys.setWordWrap(True)
        layout.addWidget(keys)
        controller.changed.connect(self.refresh)

    def show_pairing(self):
        if not self.controller.enabled or not self.controller.network.get("running"):
            return
        try:
            from .sync_pairing import SyncPairingDialog
            dialog = SyncPairingDialog(self, self.controller)
        except (ImportError, ValueError, RuntimeError):
            self.controller._announce("QRコードを表示できません。相手のIDを入力して登録できます")
            return
        dialog.setAttribute(Qt.WA_DeleteOnClose)
        dialog.open()

    def start(self):
        name = self.name.text().strip()[:80]
        if name:
            self.controller.device_name = name
        self.controller.start()

    def refresh(self):
        controller = self.controller
        if self._theme != controller.window.theme:
            self._theme = controller.window.theme
            c = controller.window.colors
            self.setPalette(controller.window.palette())
            self.setStyleSheet(f"""
                QDialog#syncDialog, QWidget {{ background: {c['background']}; color: {c['text']}; }}
                QLabel {{ color: {c['text']}; }}
                QLineEdit, QListWidget {{ background: {c['active']}; color: {c['text']};
                    border: 1px solid {c['border']}; padding: 4px;
                    selection-background-color: {c['selection']}; selection-color: {c['selection_text']}; }}
                QLineEdit:focus, QListWidget:focus {{ border: 1px solid {c['accent']}; }}
                QTabWidget::pane {{ background: {c['background']}; border: 1px solid {c['border']}; }}
                QTabBar::tab {{ background: {c['active']}; color: {c['muted']};
                    border: 1px solid {c['border']}; padding: 6px 12px; }}
                QTabBar::tab:selected {{ background: {c['background']}; color: {c['text']}; border-top-color: {c['accent']}; }}
                QTabBar::tab:hover:!selected {{ background: {c['hover']}; }}
                QPushButton {{ color: {c['link']}; background: {c['active']}; border-radius: 4px; padding: 6px 10px; }}
                QPushButton:hover, QPushButton:focus {{ background: {c['hover']}; }}
                QPushButton:disabled {{ color: {c['muted']}; background: {c['background']}; }}
            """)
            for listing in (self.documents, self.versions):
                palette = QPalette(self.palette())
                palette.setColor(QPalette.Base, QColor(c["active"]))
                palette.setColor(QPalette.Text, QColor(c["text"]))
                palette.setColor(QPalette.Highlight, QColor(c["selection"]))
                palette.setColor(QPalette.HighlightedText, QColor(c["selection_text"]))
                listing.setPalette(palette)
                listing.viewport().setPalette(palette)
                listing.viewport().setBackgroundRole(QPalette.Base)
                listing.viewport().setAutoFillBackground(True)
        self.status.setText(controller.message)
        device_id = controller.network.get("device_id", "")
        if self.local_id.text() != device_id:
            self.local_id.setText(device_id)
            self.local_id.setCursorPosition(0)
            self.local_id.setToolTip(device_id)
        self.enable_button.setText("再接続(&E)" if controller.network.get("running") else "同期を開始(&E)")
        self.enable_button.setEnabled(controller._network_task is None)
        self.phone_button.setEnabled(bool(controller.enabled and controller.network.get("running") and device_id))
        pending = len(controller.network.get("pending_devices", []))
        self.phone_button.setText(f"スマホ接続(&Q) {pending}件…" if pending else "スマホ接続(&Q)…")
        self.stop_button.setEnabled(controller.enabled)
        chosen = self.documents.currentItem()
        chosen = chosen.data(Qt.UserRole) if chosen else None
        self.documents.clear()
        if controller.engine is not None:
            for document_id, binding in controller.engine.bindings.items():
                item = QListWidgetItem(binding.get("title") or Path(binding["path"]).name)
                item.setData(Qt.UserRole, binding["path"])
                item.setToolTip(binding["path"])
                self.documents.addItem(item)
                if chosen == binding["path"]:
                    self.documents.setCurrentItem(item)
        if self.documents.currentRow() < 0 and self.documents.count():
            self.documents.setCurrentRow(0)
        current = self.versions.currentItem()
        current = current.data(Qt.UserRole) if current else None
        self.versions.clear()
        for conflict in controller.result.conflicts if controller.result is not None else []:
            for head in conflict["heads"]:
                data = (conflict["document_id"], head["revision_id"], str(head["path"]))
                item = QListWidgetItem(conflict["title"] + " — " + head.get("device_name", "別の端末") + "  " + head.get("created", ""))
                item.setData(Qt.UserRole, data)
                self.versions.addItem(item)
                if current == data:
                    self.versions.setCurrentItem(item)
        if self.versions.currentRow() < 0 and self.versions.count():
            self.versions.setCurrentRow(0)

    def open_document(self, *_args):
        item = self.documents.currentItem()
        if item is not None and self.controller.window.open_path(item.data(Qt.UserRole)):
            self.hide()

    def open_version(self):
        item = self.versions.currentItem()
        if item is not None and self.controller.open_conflict_copy(item.data(Qt.UserRole)[2], item.text()):
            self.hide()

    def choose_executable(self):
        controller = self.controller
        if controller.enabled or controller._network_task is not None:
            controller._announce("同期を停止してからSyncthingを選択してください")
            return
        path, _ = QFileDialog.getOpenFileName(self, "Syncthing実行ファイルを選択")
        if path:
            controller.window.settings.setValue("sync/executable", path)
            controller.window.settings.sync()
            controller.transport = None
            controller._announce("Syncthingを選択しました。『同期を開始』で接続できます")

    def adopt_version(self):
        item = self.versions.currentItem()
        if item is not None:
            document_id, revision_id, path = item.data(Qt.UserRole)
            self.controller.resolve(document_id, revision_id)

    def help(self):
        QMessageBox.information(self, "同期の準備と使い方",
            "同じWi-Fiに接続し、Syncthing を用意します。\n"
            "Mac　brew install syncthing\n"
            "ポメラ Linux　sudo apt install syncthing\n"
            "Android　Syncthing-Fork など\n\n"
            "「同期を開始」→「スマホ接続」でQRを表示します。\n"
            "手入力の場合は両方で相手のIDを登録します。\n\n"
            "受信した原稿は「原稿」から開けます。\n"
            "「同時編集」では両方の版を保持できます。\n"
            "削除は相手に反映しません。閉じると通信が止まります。")
