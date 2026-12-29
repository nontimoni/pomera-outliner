"""Repeatable synthetic editor benchmark; never opens personal manuscripts.

Run from the repository: python tools/benchmark_editor.py [--profile PATH]
Use --input ime for simulated Japanese composition, --input key for key
presses, and --wrap for wrapped fields. Timing includes Qt paint processing.
Use the same Python, Qt, font and machine for before/after comparisons.
"""
import argparse
import cProfile
import json
import os
from pathlib import Path
import statistics
import sys
import tempfile
import time

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from PyQt5.QtCore import QEvent, Qt
from PyQt5.QtGui import QInputMethodEvent, QKeyEvent
from PyQt5.QtWidgets import QApplication
from pomera.app import MainWindow
from pomera.model import Node, Outline
from pomera.storage import AtomicStore


PREEDIT = ("k", "か", "かn", "かな", "仮名", "")


def send_input(app, editor, method, step):
    if method == "ime":
        preedit = PREEDIT[step % len(PREEDIT)]
        event = QInputMethodEvent(preedit, [])
        if not preedit:
            event.setCommitString("仮名")
        app.sendEvent(editor, event)
    elif method == "key":
        app.sendEvent(editor, QKeyEvent(QEvent.KeyPress, Qt.Key_A, Qt.NoModifier, "a"))
    else:
        editor.insert("あ")
    app.processEvents()


def measure(app, mode, rows, length, edits, profile, method="insert", wrap=False):
    outline = Outline()
    outline.nodes = {str(i): Node(str(i), "文章あいうえお" * (length // 7) + "文" * (length % 7))
                     for i in range(rows)}
    outline.roots = list(outline.nodes)
    outline.selected_id = "0"
    outline.appearance = {"font_size": 16, "writing_mode": mode, "wrap_lines": wrap}
    with tempfile.TemporaryDirectory() as directory:
        store = AtomicStore(Path(directory) / "outline.json")
        started = time.perf_counter()
        window = MainWindow(outline, store)
        window.resize(1024, 600)
        window.show()
        app.processEvents()
        window.timer.stop()
        startup = time.perf_counter() - started
        # Warm up native text/font caches and start a typing transaction.
        editor = window.view.title_edit
        for i in range(len(PREEDIT) if method == "ime" else 1):
            send_input(app, editor, method, i)
            window.timer.stop()
        times = []
        profile.enable()
        for i in range(edits):
            started = time.perf_counter()
            send_input(app, editor, method, i)
            times.append((time.perf_counter() - started) * 1000)
            window.timer.stop()
        profile.disable()
        suffix = {"ime": "仮名" * (1 + edits // len(PREEDIT)),
                  "key": "a" * (1 + edits), "insert": "あ" * (1 + edits)}[method]
        assert editor.text() == outline.nodes["0"].text
        assert len(editor.text()) == length + len(suffix) and editor.text().endswith(suffix)
        if editor.preedit:
            app.sendEvent(editor, QInputMethodEvent())
        saves = []
        for _ in range(3):
            started = time.perf_counter()
            window.save()
            saves.append((time.perf_counter() - started) * 1000)
        result = {"mode": mode, "input": method, "wrap": wrap, "rows": rows, "characters_per_row": length,
                  "edits": edits, "startup_ms": round(startup * 1000, 2),
                  "edit_median_ms": round(statistics.median(times), 2),
                  "edit_max_ms": round(max(times), 2),
                  "save_median_ms": round(statistics.median(saves), 2),
                  "canvas_modules_loaded": sorted(name for name in sys.modules if name.startswith("pomera.canvas_"))}
        window.close()
        window.deleteLater()
        app.sendPostedEvents(None, QEvent.DeferredDelete)
        return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--profile", type=Path)
    parser.add_argument("--edits", type=int, default=30)
    parser.add_argument("--input", choices=("insert", "key", "ime"), default="insert")
    parser.add_argument("--wrap", action="store_true")
    args = parser.parse_args()
    if args.edits < 1:
        parser.error("--edits must be positive")
    app = QApplication([])
    profiler = cProfile.Profile() if args.profile else _NoProfile()
    results = [measure(app, mode, rows, length, args.edits, profiler, args.input, args.wrap)
               for mode in ("horizontal", "vertical")
               for rows, length in ((1, 3000), (1000, 21), (100, 300))]
    print(json.dumps(results, ensure_ascii=False, indent=2))
    if args.profile:
        profiler.dump_stats(str(args.profile))


class _NoProfile:
    def enable(self):
        pass

    def disable(self):
        pass


if __name__ == "__main__":
    main()
