"""Run with python3 tests/compat.py /path/to/pomera-outliner-0.7.87 and Node.js."""
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory


MOBILE = Path(__file__).resolve().parents[1]
sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(sys.argv[1]).resolve() if len(sys.argv) > 1 else MOBILE.parent))
from pomera import __version__
from pomera.model import Outline
from pomera.storage import AtomicStore


NODE = r"""
if (!globalThis.crypto) globalThis.crypto = require('node:crypto').webcrypto;
require('./src/model.js');
const M = globalThis.Manuscript;
const received = JSON.parse(require('node:fs').readFileSync(0, 'utf8'));
const replies = received.map(raw => {
  const doc = M.parse(raw);
  doc.nodes[doc.selected_id].text += '\n追記🌱';
  return M.stringify(doc);
});
for (const kind of ['plain', 'outline']) {
  for (const vertical of [false, true]) {
    const doc = M.create(kind, '作例', vertical);
    const root = doc.nodes[doc.selected_id];
    root.text = '新規原稿\n';
    if (kind === 'outline') {
      const item = M.newNode('子項目');
      item.parent = root.id;
      item.note = 'メモ';
      doc.nodes[item.id] = item;
      root.children.push(item.id);
    }
    replies.push(M.stringify(doc));
  }
}
process.stdout.write(JSON.stringify(replies));
"""


def sample(kind, direction):
    doc = Outline(kind)
    doc.appearance = {"font_size": 23, "writing_mode": direction, "wrap_lines": False}
    root = doc.selected_id
    doc.set_text(root, "　書き出し\n\n日本語𠮷\n")
    if kind == "outline":
        child = doc.add_after(root, "第二項")
        doc.indent(child)
        doc.set_note(child, "備忘録\n次の行")
        doc.toggle_completed(child)
        promoted = doc.add_after(child, "移動した項目")
        doc.toggle_root_level(promoted)
        doc.set_collapsed(root, True)
        doc.zoom(root)
        doc.bookmark_export = {"version": 1, "id": "demo", "copied_ids": [child, "removed"]}
    return doc


def main(directory):
    assert tuple(map(int, __version__.split("."))) >= (0, 7, 87), __version__
    cases = [(k, d) for k in ("plain", "outline") for d in ("horizontal", "vertical")]
    originals = [sample(*case) for case in cases]
    payload = []
    for index, original in enumerate(originals):
        src = directory / f"desktop-{index}.json"
        AtomicStore(src).save(original)
        payload.append(src.read_text(encoding="utf-8"))
    replies = json.loads(subprocess.check_output(
        ["node", "-e", NODE], cwd=MOBILE, input=json.dumps(payload).encode("utf-8")
    ))
    assert len(replies) == 2 * len(cases)
    for index, raw in enumerate(replies):
        path = directory / f"mobile-{index}.json"
        path.write_text(raw, encoding="utf-8")
        store = AtomicStore(path)
        restored = store.load()
        if index < len(cases):
            original = originals[index]
            original.nodes[original.selected_id].text += "\n追記🌱"
            assert restored.to_dict() == original.to_dict()
        else:
            kind, direction = cases[index - len(cases)]
            assert restored.kind == kind and restored.appearance["writing_mode"] == direction
            root = restored.nodes[restored.roots[0]]
            assert root.text == "新規原稿\n"
            if kind == "outline":
                child = restored.nodes[root.children[0]]
                assert child.text == "子項目" and child.note == "メモ"
        store.save(restored)
        assert store.load().to_dict() == restored.to_dict()
    print(f"Pomera Outliner {__version__} — 4 desktop round trips and 4 new mobile files passed")


if __name__ == "__main__":
    with TemporaryDirectory() as tmp:
        main(Path(tmp))
