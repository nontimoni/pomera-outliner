import argparse
from contextlib import contextmanager
import fcntl
import sys
from pathlib import Path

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
    parser.add_argument("--fullscreen", action="store_true", help="タブや操作欄を隠し、執筆領域だけを全画面表示（F11で解除）")
    args = parser.parse_args()
    app = QApplication(sys.argv[:1])
    app.setApplicationName("Pomera Outliner")
    app_directory = Path(__file__).resolve().parent.parent
    # Load the application's modules only after taking the update guard.
    try:
        with application_update_lock(app_directory):
            return run_window(args, app)
    except BlockingIOError:
        QMessageBox.warning(None, "アプリを更新しています", "更新が完了してから、もう一度起動してください。")
        return 1
    except OSError as error:
        QMessageBox.critical(None, "アプリを起動できません", str(error))
        return 1


def run_window(args, app):
    from .app import MainWindow
    from .session import WorkspaceSession

    supplied_path = args.file.expanduser().resolve() if args.file else None
    directory = (args.state_dir.expanduser().resolve() if args.state_dir else
                 supplied_path.parent if supplied_path else Path(__file__).resolve().parent.parent / "data")
    try:
        workspace = WorkspaceSession.restore(directory, supplied_path)
    except (OSError, ValueError) as error:
        QMessageBox.critical(None, "保存先を開けません", str(error))
        return 1
    session = workspace.sessions[workspace.active_index]
    outline = workspace.outlines[workspace.active_index]
    window = MainWindow(outline, session.store, session=session, workspace=workspace)
    window.showFullScreen() if args.fullscreen else window.show()
    try:
        return app.exec_()
    finally:
        workspace.close()


if __name__ == "__main__":
    raise SystemExit(main())
