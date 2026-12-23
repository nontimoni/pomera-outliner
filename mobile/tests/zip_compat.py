"""Desktop SyncEngine ↔ production Java ZIP codec ↔ production JavaScript, no device required.

Run python3 -B tests/zip_compat.py /path/to/pomera-outliner-0.7.87 with Node.js and
a JDK, or set ECJ_JAR to the absolute path to the Eclipse compiler for a JRE.
"""
import io
import json
import os
from pathlib import Path
import random
import stat
import subprocess
import sys
from tempfile import TemporaryDirectory
import warnings
from zipfile import ZipFile, ZipInfo, ZIP_DEFLATED, ZIP_STORED

sys.dont_write_bytecode = True
from compat import MOBILE, sample
from pomera.storage import AtomicStore
from pomera.sync import SyncEngine, _json, _sha


NODE = r"""
if (!globalThis.crypto) globalThis.crypto = require('node:crypto').webcrypto;
require('./src/model.js'); require('./src/exchange.js');
const fs = require('node:fs'), [dir, id, rev] = process.argv.slice(1);
async function edit() {
  const packet = {manifest:fs.readFileSync(dir+'/manifest.json','utf8'),
                  payload:fs.readFileSync(dir+'/document.json','utf8')};
  const {meta, doc} = await Exchange.verify(id,rev,packet);
  doc.nodes[doc.selected_id].text += '\n端末で追記🌱';
  const result = await Exchange.create(id, {id:Manuscript.uid(),name:'Android'},
                                       meta.title, await Exchange.snapshot(doc), [rev]);
  fs.writeFileSync(dir+'/manifest.json',result.packet.manifest);
  fs.writeFileSync(dir+'/document.json',result.packet.payload);
  console.log(result.meta.rev);
}
edit().catch(e => {console.error(e); process.exitCode=1;});
"""


def pack(header, payload, name="payload/document.json", method=ZIP_DEFLATED, extra=None):
    stream = io.BytesIO()
    with ZipFile(stream, "w", method) as zf:
        zf.writestr("manifest.json", header)
        zf.writestr(name, payload)
        if extra is not None:
            with warnings.catch_warnings():
                warnings.simplefilter("ignore", UserWarning)
                zf.writestr(extra, b"")
    return stream.getvalue()


def check_invalid(base, desktop, java):
    doc = desktop.parent.name
    with ZipFile(desktop) as zf:
        header, body = zf.read("manifest.json"), zf.read("payload/document.json")
    raw = pack(header, body, method=ZIP_STORED)
    bad = []

    def reject(label, data, manifest=header, folder=doc):
        target = base / label / folder / (_sha(manifest) + ".pmsync")
        target.parent.mkdir(parents=True)
        target.write_bytes(data)
        bad.append(target)

    reject("wrong-doc", raw, folder="0" * 32)
    reject("wrong-rev", raw, manifest=header + b" ")
    reject("changed-body", pack(header, body + b" "))
    reject("path", pack(header, body, "../document.json"))
    reject("extra", pack(header, body, extra="payload/extra"))
    reject("duplicate", pack(header, body, extra="manifest.json"))
    link = ZipInfo("payload/document.json")
    link.external_attr = (stat.S_IFLNK | 0o777) << 16
    reject("symlink", pack(header, body, link))
    reject("cut-off", raw[:-1])
    reject("missing-directory", raw[:raw.index(b"PK\x01\x02")])
    reject("local-truncation", raw[:raw.index(body) + 2])
    reject("trailing-data", raw + b"junk")
    reject("oversize-wire", raw + bytes(11 * 1024 * 1024))
    forged = bytearray(raw)
    forged[raw.rindex(b"payload/document.json")] = ord("x")
    reject("directory-name", forged)
    forged = bytearray(raw)
    forged[raw.index(body)] ^= 1
    reject("crc", forged)
    invalid = header + b"\xff"
    reject("invalid-header", pack(invalid, body), invalid)
    for case, payload in [("invalid-utf8", b"\xff"), ("oversize-body", bytes(8 * 1024 * 1024 + 1))]:
        meta = json.loads(header)
        meta["files"]["document.json"] = {"size":len(payload), "sha256":_sha(payload)}
        encoded = _json(meta)
        reject(case, pack(encoded, payload), encoded)
    huge = header + bytes(2 * 1024 * 1024)
    reject("oversize-header", pack(huge, body), huge)
    java("reject", *bad)

    stored = base / "stored" / doc / desktop.name
    stored.parent.mkdir(parents=True)
    stored.write_bytes(raw)
    java("read", stored)
    assert (base / "document.json").read_bytes() == body

    # Padding keeps the document's JSON value intact at the inclusive byte limit.
    padded = body.ljust(8 * 1024 * 1024, b" ")
    meta = json.loads(header)
    meta["files"]["document.json"] = {"size": len(padded), "sha256": _sha(padded)}
    encoded = _json(meta)
    largest = stored.with_name(_sha(encoded) + ".pmsync")
    largest.write_bytes(pack(encoded, padded))
    java("read", largest)
    java("write", largest)
    with ZipFile(largest) as zf:
        assert zf.read("payload/document.json") == padded

    meta = json.loads(header)
    meta.update(kind="thinkdraw", files={"root.md":{"size":0,"sha256":_sha(b"")}})
    think = _json(meta)
    packet = stored.with_name(_sha(think) + ".pmsync")
    packet.write_bytes(pack(think, b"", "payload/root.md"))
    java("skip", packet)
    print(f"Stored ZIP, 8 MiB boundary, ThinkDraw skipping and {len(bad)} invalid package cases passed")


def main(base):
    ecj = os.environ.get("ECJ_JAR")
    compiler = ["java", "-jar", ecj, "-1.8"] if ecj else ["javac", "--release", "8"]
    package = "jp.nontimoni.pomera.mobile"
    source = MOBILE / "android/src" / package.replace(".", "/") / "RevisionZip.java"
    subprocess.run([*compiler, "-proc:none", "-encoding", "UTF-8", "-d", base, source,
                    MOBILE / "tests/RevisionZipTest.java"], check=True)

    def java(*args):
        subprocess.run(["java", "-ea", "-Xmx64m", "-cp", base, package + ".RevisionZipTest", *args],
                       cwd=base, check=True, timeout=30)

    engine = SyncEngine(base / "desktop", base / "transfer", "端末 ①")
    for kind, direction in [("plain", "vertical"), ("outline", "horizontal")]:
        path = engine.state_dir / (kind + ".json")
        doc = sample(kind, direction)
        if kind == "outline":
            rng = random.Random(123)
            doc.set_text(doc.selected_id, "".join(chr(rng.randrange(0x4e00, 0x9fff)) for _ in range(32768)))
        AtomicStore(path).save(doc)
        key = engine.register(path, '「原稿」"kind":"thinkdraw",')
        assert engine.sync().published == 1
        archive, = (engine.exchange_dir / key).glob("*.pmsync")
        java("read", archive)
        rev = subprocess.check_output(["node", "-e", NODE, base, key, archive.stem],
                                      cwd=MOBILE, text=True).strip()
        java("write", archive.with_name(rev + ".pmsync"))
        result = engine.sync()
        assert not result.errors and result.updated_paths == [path], result
        doc.set_text(doc.selected_id, doc.nodes[doc.selected_id].text + "\n端末で追記🌱")
        assert AtomicStore(path).load().to_dict() == doc.to_dict()
        if kind == "plain":
            check_invalid(base, archive, java)
    print("Desktop → Java → mobile JS → Java → desktop passed for plain and outline documents")


if __name__ == "__main__":
    if not __debug__:
        raise RuntimeError("Run without -O to enable test assertions")
    with TemporaryDirectory() as tmp:
        main(Path(tmp))
