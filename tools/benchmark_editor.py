"""Repeatable synthetic editor benchmark; never opens personal manuscripts.

Run from the repository: python tools/benchmark_editor.py [--profile PATH]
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

from PyQt5.QtCore import QEvent
from PyQt5.QtWidgets import QApplication
from pomera.app import MainWindow
from pomera.model import Node, Outline
from pomera.storage import AtomicStore


def measure(app, mode, rows, length, edits, profile):
    outline = Outline()
    outline.nodes = {str(i): Node(str(i), "文章あいうえお" * (length // 7) + "文" * (length % 7))
                     for i in range(rows)}
    outline.roots = list(outline.nodes)
    outline.selected_id = "0"
    outline.appearance = {"font_size": 16, "writing_mode": mode}
    with tempfile.TemporaryDirectory() as directory:
        store = AtomicStore(Path(directory) / "outline.json")
        started = time.perf_counter()
        window = MainWindow(outline, store)
        window.show()
        app.processEvents()
        window.timer.stop()
        startup = time.perf_counter() - started
        # Warm up native text/font caches and start a typing transaction.
        window.view.title_edit.insert("文")
        app.processEvents()
        window.timer.stop()
        times = []
        profile.enable()
        for _ in range(edits):
            started = time.perf_counter()
            window.view.title_edit.insert("あ")
            app.processEvents()
            times.append((time.perf_counter() - started) * 1000)
            window.timer.stop()
        profile.disable()
        saves = []
        for _ in range(3):
            started = time.perf_counter()
            window.save()
            saves.append((time.perf_counter() - started) * 1000)
        result = {"mode": mode, "rows": rows, "characters_per_row": length,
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
    args = parser.parse_args()
    app = QApplication([])
    profiler = cProfile.Profile() if args.profile else _NoProfile()
    results = [measure(app, mode, rows, length, args.edits, profiler)
               for mode in ("horizontal", "vertical")
               for rows, length in ((1, 3000), (1000, 21))]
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
