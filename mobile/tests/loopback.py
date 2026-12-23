"""Exercise the mobile JavaScript sync engine over two real Syncthing profiles.

Run with Python 3, Node.js and Syncthing 1.19.2, 1.29.5 or 2.2.0 on PATH (or set
POMERA_TEST_SYNCTHING to its executable path):
    python3 tests/loopback.py /path/to/pomera-outliner-0.7.88

The right node simulates adding the desktop's scanned ID. The desktop must
approve its request before sharing. For a daemon without the pending-devices
API, set POMERA_TEST_MANUAL_PAIR=1 to exercise manual pairing instead.
Desktop 0.7.87 uses manual pairing automatically.

All documents, state, keys and exchange folders are temporary. The two
processes communicate by direct TCP on 127.0.0.1. This does not exercise
LAN discovery, Android storage permissions, or an Android Syncthing client.
With Debian Syncthing 1.19.2 the desktop completion indicator stays pending.
For that version, this test separately checks the bytes and transfer counts.
"""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
import time
from unittest.mock import patch

sys.dont_write_bytecode = True
from compat import sample  # also selects the desktop tree passed on the command line
from pomera import __version__
from pomera.storage import AtomicStore
from pomera.sync import SyncEngine
from pomera.sync_transport import FOLDER_ID, SyncthingManager, TransportError


class Loopback(SyncthingManager):
    """Keep the desktop manager's startup and pairing, restricting network I/O."""

    def _environment(self):
        return {"HOME": str(self.profile_dir.parent), "PATH": os.environ["PATH"]}

    def start(self):
        # Even during initial key generation, avoid probing wildcard addresses.
        run = subprocess.run

        def generate(args, **kwargs):
            if args[1] != "generate":
                raise RuntimeError("Unexpected Syncthing command")
            # 2.x renamed the probe switch and removed --no-default-folder.
            help_text = run([*args[:2], "--help"], env=kwargs["env"], capture_output=True,
                            check=True, timeout=5).stdout
            flags = (["--no-port-probing"] if b"--no-port-probing" in help_text
                     else ["--skip-port-probing", "--no-default-folder"])
            return run([*args, *flags], **kwargs)

        with patch("pomera.sync_transport.subprocess.run", generate):
            return super().start()

    def _configure(self, tree):
        # This hook finishes before the manager launches the server.
        super()._configure(tree)
        options = tree.find("options")
        for key in ("localAnnounceEnabled", "globalAnnounceEnabled", "relaysEnabled",
                    "natEnabled", "crashReportingEnabled", "upgradeToPreReleases",
                    "announceLANAddresses"):
            self._set(options, key, "false")
        self._set(options, "urAccepted", -1)
        self._set(options, "autoUpgradeIntervalH", 0)
        listen, = options.findall("listenAddress")
        self.endpoint = listen.text = "tcp://127.0.0.1:" + listen.text.rsplit(":", 1)[1]
        for device in tree.findall("device"):
            device.set("name", "loopback-" + self.profile_dir.parent.name)
            for entry in device.findall("allowedNetwork"):
                device.remove(entry)
            self._set(device, "allowedNetwork", "127.0.0.1/32")
        tree.write(self.profile_dir / "config.xml", encoding="utf-8", xml_declaration=True)

    def pair_local(self, other):
        self.peer_endpoint = other.endpoint
        self.pair(other.own_device_id, "loopback")

    def _api(self, method, path, payload=None, timeout=1.0):
        if method == "PUT" and path == "/rest/config":
            for device in payload["devices"]:
                device["allowedNetworks"] = ["127.0.0.1/32"]
                if device["deviceID"] != self.own_device_id:
                    device["addresses"] = [self.peer_endpoint]
        return super()._api(method, path, payload, timeout)

    def check_config(self):
        self.version = self._api("GET", "/rest/system/version")["version"]
        config = self._api("GET", "/rest/config")
        options = config["options"]
        assert options["listenAddresses"] == [self.endpoint]
        assert not any(options[key] for key in (
            "globalAnnounceEnabled", "localAnnounceEnabled", "relaysEnabled", "natEnabled",
            "crashReportingEnabled", "autoUpgradeIntervalH", "upgradeToPreReleases"))
        assert options["urAccepted"] == -1
        folder, = config["folders"]
        assert folder["id"] == FOLDER_ID and Path(folder["path"]) == self.exchange_dir
        peer, = (d for d in config["devices"] if d["deviceID"] != self.own_device_id)
        assert peer["addresses"] == [self.peer_endpoint]
        assert peer["allowedNetworks"] == ["127.0.0.1/32"]
        assert not peer["introducer"] and not peer["autoAcceptFolders"]
        assert {d["deviceID"] for d in folder["devices"]} == {self.own_device_id, peer["deviceID"]}

    def delivered(self, other):
        status = self.status()
        if not self.version.startswith("v1.19.2-"):
            return status["synced"]
        # Debian 1.19.2 lacks the remoteState field checked by the desktop.
        # This exception is for the transport test only. Both folders must
        # already have a byte-for-byte copy of the full revision history.
        if status["error"] or other.own_device_id not in status["connected_peers"]:
            return False
        reply = self._api("GET", f"/rest/db/completion?folder={FOLDER_ID}&device={other.own_device_id}")
        assert "remoteState" not in reply and status["pending"] and not status["synced"]
        return reply["completion"] == 100 and not any(
            reply[key] for key in ("needBytes", "needItems", "needDeletes"))


def wait_for(test, message):
    deadline = time.monotonic() + 60
    while time.monotonic() < deadline:
        if test():
            return
        time.sleep(0.25)
    raise TimeoutError(message)


def pair_devices(left, right):
    if __version__ == "0.7.87" or os.environ.get("POMERA_TEST_MANUAL_PAIR") == "1":
        left.pair_local(right)
        right.pair_local(left)
        print("Manual pairing used, pending request checks skipped", flush=True)
        return

    left.peer_endpoint = right.endpoint
    initial = left.status()
    assert not initial["pending_error"], initial["pending_error"]
    assert not initial["pending_devices"]
    try:
        left.accept_pending(right.own_device_id)
    except TransportError:
        pass
    else:
        raise AssertionError("An ID alone must not count as a pending request")

    right.pair_local(left)
    wait_for(lambda: left.status()["pending_devices"], "Waiting for a device request")
    status = left.status()
    request, = status["pending_devices"]
    assert request["device_id"] == right.own_device_id and request["name"] == "loopback-right"
    assert request["address"].startswith("127.0.0.1:")
    assert not status["paired_peers"] and not status["connected_peers"] and not status["synced"]
    config = left._api("GET", "/rest/config")
    folder, = config["folders"]
    assert folder["id"] == FOLDER_ID
    for devices in (config["devices"], folder["devices"]):
        assert [d["deviceID"] for d in devices] == [left.own_device_id]

    approved = left.accept_pending(request["device_id"])
    assert not approved["pending_error"] and not approved["pending_devices"]
    peer, = approved["paired_peers"]
    assert peer["device_id"] == right.own_device_id and peer["name"] == request["name"]
    print("Pending device ID, no sharing before approval and explicit pairing passed", flush=True)


def exchange(left, right, count):
    def packages(peer):
        return {p.relative_to(peer.exchange_dir): p.read_bytes()
                for p in peer.exchange_dir.glob("*/*.pmsync")}

    expected = {**packages(left), **packages(right)}
    assert len(expected) == count, (len(expected), count)
    left.request_scan()
    right.request_scan()
    wait_for(lambda: packages(left) == packages(right) == expected
             and left.delivered(right) and right.delivered(left),
             f"Waiting for {count} identical revisions and two synced peers")
    for peer, other in ((left, right), (right, left)):
        connections = peer._api("GET", "/rest/system/connections")["connections"]
        connection = connections[other.own_device_id]
        assert connection["connected"] and connection["address"].startswith("127.0.0.1:")


def selected(doc):
    return doc.nodes[doc.selected_id].text


def run(base, left, right):
    desktop = SyncEngine(base / "desktop", left.exchange_dir, "デスクトップ")
    state = base / "mobile"
    state.mkdir()

    def mobile(*args):
        output = subprocess.check_output(
            ["node", Path(__file__).with_name("peer.js").resolve(), right.exchange_dir, state, *args],
            cwd=state, timeout=20)
        rows = json.loads(output)
        assert len(rows) == len({row["id"] for row in rows})
        return {row["id"]: row for row in rows}

    def sync():
        result = desktop.sync()
        assert not result.errors, result.errors
        return result

    docs = {}
    for kind, mode, title in (("plain", "vertical", "縦書きの原稿"), ("outline", "horizontal", "構成案")):
        doc = sample(kind, mode)
        path = desktop.state_dir / (kind + ".json")
        AtomicStore(path).save(doc)
        docs[desktop.register(path, title)] = (doc, path, title)
    assert sync().published == 2
    exchange(left, right, 2)
    received = mobile()
    assert received.keys() == docs.keys()
    for key, (doc, path, title) in docs.items():
        row = received[key]
        assert (row["kind"], row["title"], row["text"]) == (doc.kind, title, selected(doc))
        addition = "\n端末側の追記🌱"
        doc.set_text(doc.selected_id, selected(doc) + addition)
        assert mobile(key, addition)[key]["text"] == selected(doc)
    exchange(left, right, 4)
    result = sync()
    assert not result.conflicts and set(result.updated_paths) == {p for _, p, _ in docs.values()}
    for doc, path, _ in docs.values():
        assert AtomicStore(path).load().to_dict() == doc.to_dict()
    print("Plain and outline revision round trips passed", flush=True)

    # Simulate a disconnected mobile client. Each writer advances the same base.
    right._api("POST", "/rest/system/pause?device=" + left.own_device_id)
    wait_for(lambda: not left.status()["connected_peers"] and not right.status()["connected_peers"],
             "Peers did not disconnect")
    key = next(iter(docs))
    doc, path, _ = docs[key]
    local, remote = selected(doc) + "\n机で追記", selected(doc) + "\n外で追記"
    doc.set_text(doc.selected_id, local)
    AtomicStore(path).save(doc)
    assert sync().published == 1
    assert mobile(key, "\n外で追記")[key]["text"] == remote
    right._api("POST", "/rest/system/resume?device=" + left.own_device_id)
    exchange(left, right, 6)
    pending = mobile()[key]
    assert pending["text"] == remote and pending["conflicts"] == 2
    conflict, = sync().conflicts
    assert conflict["document_id"] == key and selected(AtomicStore(path).load()) == local
    heads = {selected(AtomicStore(h["path"]).load()): h["revision_id"] for h in conflict["heads"]}
    assert set(heads) == {local, remote}
    resolved = desktop.resolve(key, heads[local])
    assert not resolved.errors and not resolved.conflicts and resolved.published == 1
    exchange(left, right, 7)
    final = mobile()[key]
    assert final["text"] == local and final["conflicts"] == 0
    assert selected(AtomicStore(path).load()) == local
    result = sync()
    assert not result.published and not result.updated_paths and not result.conflicts
    assert len(list(right.exchange_dir.glob("*/*.pmsync"))) == 7
    print("Disconnected edits, preserved conflict copies and explicit resolution passed")


def main(base):
    if not __debug__:
        raise RuntimeError("Run without -O so assertions are enabled")
    assert tuple(map(int, __version__.split("."))) >= (0, 7, 87), __version__
    executable = os.environ.get("POMERA_TEST_SYNCTHING") or shutil.which("syncthing")
    if not executable:
        raise SystemExit("Set POMERA_TEST_SYNCTHING to a Syncthing executable")
    left = Loopback(base / "left", base / "left-exchange", executable)
    right = Loopback(base / "right", base / "right-exchange", executable)
    try:
        left.start()
        right.start()
        pair_devices(left, right)
        left.check_config()
        right.check_config()
        print("Pomera", __version__, "Syncthing", left.version, "on loopback", flush=True)
        if left.version.startswith("v1.19.2-"):
            print("Warning: 1.19.2 omits remoteState. Desktop status stays pending. "
                  "Checking transfer counts and exact file contents.", flush=True)
        run(base, left, right)
    finally:
        left.stop()
        right.stop()


if __name__ == "__main__":
    with TemporaryDirectory(prefix="pomera-loopback-") as folder:
        main(Path(folder))
