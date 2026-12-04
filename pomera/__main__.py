import argparse
from contextlib import contextmanager
import fcntl
import os
import sys
from pathlib import Path

from PyQt5.QtCore import QEvent
from PyQt5.QtWidgets import QApplication, QMessageBox

@contextmanager
def application_update_lock(directory):
    """Keep the updater from replacing modules while this app is running."""
    path = directory / ".app-update.lock"
    if path.is_symlink():
        raise OSError("更新ロックが不正です。")
    with path.open("a+b") as stream:
        fcntl.flock(stream, fcntl.LOCK_SH | fcntl.LOCK_NB)
        try:
            yield
        finally:
            fcntl.flock(stream, fcntl.LOCK_UN)


def main():
    parser = argparse.ArgumentParser(description="Pomera Outliner")
    parser.add_argument("--file", type=Path, help="この原稿を指定して開く（前回の原稿より優先）")
    parser.add_argument("--state-dir", type=Path, help="下書き・設定・前回の原稿を記録するフォルダー")
    parser.add_argument("--fullscreen", action="store_true", help="タブも隠して本文だけを全画面表示（F11で解除）")
    args = parser.parse_args()
    app = QApplication(sys.argv[:1])
    app.setApplicationName("Pomera Outliner")
    app_directory = Path(__file__).resolve().parent.parent
    return run_application(args, app, app_directory)


def run_application(args, app, app_directory):
    while True:
        # Load the application's modules only after taking the update guard.
        try:
            with application_update_lock(app_directory):
                result = run_window(args, app)
                if isinstance(result, dict):
                    from .relaunch import build_helper_command
                    command = build_helper_command(app_directory, **result)
        except BlockingIOError:
            QMessageBox.warning(None, "アプリを更新しています", "更新が完了してから、もう一度起動してください。")
            return 1
        except OSError as error:
            QMessageBox.critical(None, "アプリを起動できません", str(error))
            return 1
        if not isinstance(result, dict):
            return result
        # All file locks and the shared update guard are released. Replace this
        # process (including its '-m pomera' argv) before invoking the updater.
        try:
            from .startup import exec_with_cover
            exec_with_cover(command)
        except OSError as error:
            from .startup import finish_cover
            finish_cover()
            QMessageBox.critical(None, "再起動できません", "保存した原稿を開き直します。\n\n" + str(error))
            args.file = None
            args.state_dir = Path(result["state_dir"])
            args.fullscreen = result["fullscreen"]


def run_window(args, app):
    from .startup import StartupScreen, phase_message, set_cover_message, start_cover
    screen = StartupScreen(args.fullscreen)
    # A visible top-level Tool can keep Qt's event loop alive after the last
    # editor closes, preventing run_application from ever executing the helper.
    app.lastWindowClosed.connect(screen.dismiss)
    screen.present()
    set_cover_message("起動中…")
    workspace = window = None
    try:
        from .app import MainWindow
        from .session import WorkspaceSession
        supplied_path = args.file.expanduser().resolve() if args.file else None
        directory = (args.state_dir.expanduser().resolve() if args.state_dir else
                     supplied_path.parent if supplied_path else Path(__file__).resolve().parent.parent / "data")
        workspace = WorkspaceSession.restore(directory, supplied_path)
        session = workspace.sessions[workspace.active_index]
        outline = workspace.outlines[workspace.active_index]
        window = MainWindow(outline, session.store, session=session, workspace=workspace)
        window.prepare_relaunch = lambda: start_cover(window.relaunch_request["fullscreen"],
                                                     phase_message(window.relaunch_request))
        screen.finish_when_ready(window)
        window.showFullScreen() if args.fullscreen else window.show()
        result = app.exec_()
        return window.relaunch_request or result
    except Exception as error:
        screen.fail("アプリを起動できません", str(error))
        return 1
    finally:
        app.lastWindowClosed.disconnect(screen.dismiss)
        screen.dismiss()
        if workspace is not None:
            workspace.close()
        if window is not None:
            window.deleteLater()
        app.sendPostedEvents(None, QEvent.DeferredDelete)


if __name__ == "__main__":
    raise SystemExit(main())
