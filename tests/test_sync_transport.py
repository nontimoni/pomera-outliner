import copy
import os
from pathlib import Path
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from unittest.mock import patch
import xml.etree.ElementTree as ET

from pomera.sync_transport import FOLDER_ID, LAN_NETWORKS, SyncthingManager, TransportError, normalize_device_id


def example_id(character):
    alphabet = "ABCDEFGHIJKLMNOPQRSTUVWXYZ234567"
    block = character * 13
    total = sum((alphabet.index(c) * (1 if i % 2 == 0 else 2)) // 32 +
                (alphabet.index(c) * (1 if i % 2 == 0 else 2)) % 32 for i, c in enumerate(block))
    compact = (block + alphabet[(-total) % 32]) * 4
    return "-".join(compact[i:i + 7] for i in range(0, 56, 7))


OWN_ID = example_id("B")
PEER_ID = example_id("C")


def config_fixture():
    return ET.ElementTree(ET.fromstring(f"""<configuration version="37">
      <folder id="default" path="/must/not/be/shared" type="sendreceive" />
      <device id="{OWN_ID}" name="this device"><address>dynamic</address></device>
      <gui enabled="true" tls="false"><address>127.0.0.1:8384</address>
        <apikey>private-test-api-key</apikey><user>pomera</user><password>hashed-password</password></gui>
      <options><globalAnnounceEnabled>true</globalAnnounceEnabled><listenAddress>default</listenAddress>
        <relaysEnabled>true</relaysEnabled><natEnabled>true</natEnabled></options>
      <defaults><folder type="sendreceive"><minDiskFree unit="%">1</minDiskFree></folder></defaults>
    </configuration>"""))


class ManagerTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.base = Path(self.temporary.name)
        self.manager = SyncthingManager(self.base / "state", self.base / "exchange")
        self.addCleanup(self.manager.stop)

    def prepare(self):
        self.manager._prepare_owner()
        self.manager._device_id = OWN_ID
        config_fixture().write(self.manager.profile_dir / "config.xml")
        self.manager._read_config()

    def test_construction_and_missing_executable_have_no_side_effects(self):
        self.assertEqual(list(self.base.iterdir()), [])
        self.assertFalse(self.manager.status()["running"])
        with patch("pomera.sync_transport.shutil.which", return_value=None), \
                patch("pomera.sync_transport.Path.is_file", return_value=False):
            with self.assertRaisesRegex(TransportError, "brew install syncthing"):
                self.manager.start()
        self.assertEqual(list(self.base.iterdir()), [])

    def test_executable_discovery_prefers_explicit_then_app_runtime_then_path(self):
        runtime = self.base / "runtime" / "syncthing"
        package = self.base / "pomera" / "sync_transport.py"
        path_binary = self.base / "path-syncthing"
        explicit = self.base / "explicit-syncthing"
        runtime.parent.mkdir()
        for binary in (runtime, path_binary, explicit):
            binary.write_text("test executable")
            binary.chmod(0o700)
        with patch("pomera.sync_transport.__file__", str(package)), \
                patch("pomera.sync_transport.shutil.which", return_value=str(path_binary)):
            self.assertEqual(self.manager._find_executable(), str(runtime.resolve()))
            runtime.unlink()
            self.assertEqual(self.manager._find_executable(), str(path_binary.resolve()))
            self.manager.executable = str(explicit)
            self.assertEqual(self.manager._find_executable(), str(explicit.resolve()))

    def test_does_not_adopt_other_syncthing_configuration(self):
        self.manager.profile_dir.mkdir(parents=True)
        existing = self.manager.profile_dir / "config.xml"
        existing.write_text("do not touch")
        with self.assertRaisesRegex(TransportError, "別の設定"):
            self.manager._prepare_owner()
        self.assertEqual(existing.read_text(), "do not touch")

    def test_only_one_manager_can_own_same_profile(self):
        self.prepare()
        other = SyncthingManager(self.base / "state", self.base / "exchange")
        with self.assertRaisesRegex(TransportError, "使用中"):
            other._prepare_owner()
        self.manager.stop()
        other._prepare_owner()
        other.stop()

    def test_configuration_is_lan_only_and_removes_default_folder(self):
        self.prepare()
        with patch.object(self.manager, "_free_port", side_effect=[18384, 22001]):
            self.manager._configure(config_fixture())
        root = ET.parse(self.manager.profile_dir / "config.xml").getroot()
        self.assertEqual([f.get("id") for f in root.findall("folder")], [FOLDER_ID])
        self.assertEqual(root.find("folder").get("path"), str(self.manager.exchange_dir))
        self.assertTrue(self.manager.exchange_dir.is_dir())
        self.assertRegex(root.findtext("gui/address"), r"^127\.0\.0\.1:\d+$")
        for key in ("globalAnnounceEnabled", "relaysEnabled", "natEnabled", "startBrowser",
                    "crashReportingEnabled", "upgradeToPreReleases"):
            self.assertEqual(root.findtext("options/" + key), "false")
        self.assertEqual(root.findtext("options/localAnnounceEnabled"), "true")
        self.assertEqual(root.findtext("options/urAccepted"), "-1")
        self.assertEqual(root.findtext("options/autoUpgradeIntervalH"), "0")
        self.assertEqual(len(root.findall("options/listenAddress")), 1)
        self.assertRegex(root.findtext("options/listenAddress"), r"^tcp://0\.0\.0\.0:\d+$")
        self.assertEqual([n.text for n in root.findall("device/allowedNetwork")], LAN_NETWORKS)
        self.assertEqual(root.find("device").get("introducer"), "false")
        self.assertEqual(root.findtext("device/autoAcceptFolders"), "false")

    def test_public_gui_address_is_rejected(self):
        self.prepare()
        tree = config_fixture()
        tree.getroot().find("gui/address").text = "0.0.0.0:8384"
        tree.write(self.manager.profile_dir / "config.xml")
        with self.assertRaises(TransportError):
            self.manager._read_config()

    def test_missing_gui_credentials_is_rejected(self):
        self.prepare()
        tree = config_fixture()
        tree.getroot().find("gui/password").text = ""
        with self.assertRaisesRegex(TransportError, "認証設定"):
            self.manager._configure(tree)

    def test_device_id_validation(self):
        self.assertEqual(normalize_device_id(PEER_ID.lower().replace("-", "\n")), PEER_ID)
        with self.assertRaises(TransportError):
            normalize_device_id("not a device id")
        with self.assertRaises(TransportError):
            normalize_device_id("D" + PEER_ID[1:])

    def test_pair_uses_explicit_peer_and_only_sync_folder(self):
        self.manager._active = True
        self.manager._device_id = OWN_ID
        config = {"devices": [{"deviceID": OWN_ID}], "folders": [
            {"id": FOLDER_ID, "devices": [{"deviceID": OWN_ID}]},
            {"id": "unrelated", "devices": [{"deviceID": OWN_ID}]}]}
        calls = []

        def api(method, path, payload=None, **kwargs):
            calls.append((method, path, copy.deepcopy(payload)))
            if path == "/rest/config" and method == "GET":
                return copy.deepcopy(config)
            if path == "/rest/config/defaults/device":
                return {"compression": "metadata", "introducer": True, "autoAcceptFolders": True}
            return {}

        with patch.object(self.manager, "_api", side_effect=api), \
                patch.object(self.manager, "status", return_value={}):
            self.manager.pair(PEER_ID, "DM200")
        submitted = next(body for method, path, body in calls if method == "PUT")
        peer = submitted["devices"][1]
        self.assertEqual(peer["deviceID"], PEER_ID)
        self.assertEqual(peer["addresses"], ["dynamic"])
        self.assertEqual(peer["allowedNetworks"], LAN_NETWORKS)
        self.assertFalse(peer["introducer"])
        self.assertFalse(peer["autoAcceptFolders"])
        self.assertEqual(submitted["folders"][0]["devices"][-1]["deviceID"], PEER_ID)
        self.assertEqual(submitted["folders"][1], config["folders"][1])
        self.assertEqual(self.manager._paired, [{"device_id": PEER_ID, "name": "DM200"}])

    def test_pair_rejects_own_device_before_api(self):
        self.manager._device_id = OWN_ID
        with patch.object(self.manager, "_api") as api:
            with self.assertRaisesRegex(TransportError, "自身"):
                self.manager.pair(OWN_ID)
            api.assert_not_called()

    def transport_status(self, *, paired=True, connected=True, state="idle", remote="valid",
                         needs=0, completion=100, errors=0, requests=None):
        self.manager._active = True
        self.manager._device_id = OWN_ID
        self.manager._paired = [{"device_id": PEER_ID, "name": "DM200"}] if paired else []

        def api(method, path, *args, **kwargs):
            self.assertEqual(method, "GET")
            if path == "/rest/cluster/pending/devices":
                self.assertGreater(kwargs["timeout"], 0)
                self.assertLessEqual(kwargs["timeout"], 1)
                if isinstance(requests, TransportError):
                    raise requests
                return requests if requests is not None else {}
            if path == "/rest/system/status":
                return {"myID": OWN_ID}
            if path == "/rest/system/connections":
                return {"connections": {PEER_ID: {"connected": connected}}}
            if path.startswith("/rest/db/status?"):
                return {"state": state, "needBytes": 0, "needTotalItems": 0, "pullErrors": errors}
            if path.startswith("/rest/db/completion?"):
                return {"remoteState": remote, "needItems": needs, "completion": completion}
            return {}

        with patch.object(self.manager, "_api", side_effect=api):
            return self.manager.status()

    def test_pending_devices_are_sanitized_and_exclude_known_and_duplicate_ids(self):
        new_id = example_id("D")
        nameless_id = example_id("E")
        requests = {
            OWN_ID: {}, PEER_ID: {}, "bad": {}, example_id("F"): None,
            new_id.lower().replace("-", ""): {"name": "  私の\n端末\u202e<>&", "address": "192.168.1.2:22000\r\n"},
            new_id: {"name": "duplicate"},
            nameless_id: {"name": None, "address": ["bad"]},
        }
        current = self.transport_status(requests=requests)
        self.assertEqual(current["pending_devices"], [
            {"device_id": new_id, "name": "私の 端末", "address": "192.168.1.2:22000"},
            {"device_id": nameless_id, "name": "相手の端末", "address": ""},
        ])
        self.assertEqual(current["pending_error"], "")
        self.assertTrue(current["synced"])
        self.assertFalse(current["pending"])

    def test_unavailable_pending_endpoint_does_not_change_sync_status(self):
        for response in (TransportError("HTTP 404"), ["unexpected format"]):
            with self.subTest(response=response):
                current = self.transport_status(requests=response)
                self.assertEqual(current["pending_devices"], [])
                self.assertIn("手入力", current["pending_error"])
                self.assertEqual(current["error"], "")
                self.assertTrue(current["synced"])
                self.assertFalse(current["pending"])
        self.assertEqual(self.transport_status()["pending_error"], "")

    def test_accept_pending_never_starts_sync_or_writes_on_invalid_or_stale_request(self):
        self.manager._device_id = OWN_ID
        with patch.object(self.manager, "_api") as api, patch.object(self.manager, "start") as start:
            with self.assertRaises(TransportError):
                self.manager.accept_pending(PEER_ID)
            start.assert_not_called()
            self.manager._active = True
            with self.assertRaises(TransportError):
                self.manager.accept_pending("invalid")
            api.assert_not_called()
        with patch.object(self.manager, "_api", return_value={"myID": PEER_ID}) as api:
            with self.assertRaisesRegex(TransportError, "一致しません"):
                self.manager.accept_pending(PEER_ID)
            api.assert_called_once_with("GET", "/rest/system/status")
        self.transport_status(paired=False, requests={PEER_ID: {}})
        for live in ({example_id("D"): {}}, TransportError("HTTP 404")):
            with patch.object(self.manager, "_api", side_effect=[{"myID": OWN_ID}, live]) as api, \
                    patch.object(self.manager, "pair") as pair:
                with self.assertRaisesRegex(TransportError, "接続申請"):
                    self.manager.accept_pending(PEER_ID)
                self.assertEqual(api.call_args.args[:2], ("GET", "/rest/cluster/pending/devices"))
                pair.assert_not_called()

    def test_accept_pending_shares_only_selected_device_and_rejects_repeat(self):
        self.manager._active = True
        self.manager._device_id = OWN_ID
        other_id = example_id("D")
        writes = []

        def api(method, path, payload=None, **kwargs):
            if method == "PUT":
                self.assertEqual(path, "/rest/config")
                writes.append(payload)
                return {}
            self.assertEqual(method, "GET")
            if path == "/rest/system/status":
                return {"myID": OWN_ID}
            if path == "/rest/cluster/pending/devices":
                return {other_id: {}, PEER_ID: {"name": "Android\n本機\u202e", "address": "192.168.1.2:22000"}}
            if path == "/rest/config":
                return {"devices": [{"deviceID": OWN_ID}], "folders": [{"id": FOLDER_ID}]}
            return {}

        with patch.object(self.manager, "_api", side_effect=api):
            self.assertEqual(len(self.manager.status()["pending_devices"]), 2)
            self.assertEqual(writes, [])
            current = self.manager.accept_pending(PEER_ID.lower())
            self.assertEqual(current["paired_peers"], [{"device_id": PEER_ID, "name": "Android 本機"}])
            self.assertEqual([p["device_id"] for p in current["pending_devices"]], [other_id])
            with self.assertRaises(TransportError):
                self.manager.accept_pending(PEER_ID)
        self.assertEqual(len(writes), 1)
        self.assertEqual(writes[0]["folders"][0]["devices"], [{"deviceID": PEER_ID}])
        self.assertEqual(writes[0]["devices"][-1]["addresses"], ["dynamic"])
        self.assertFalse(writes[0]["devices"][-1]["autoAcceptFolders"])

    def test_status_needs_connected_shared_fully_synced_peers(self):
        for kwargs in ({"paired": False}, {"connected": False}, {"state": "scanning"},
                       {"remote": "unknown"}, {"remote": "notSharing"}, {"needs": 1},
                       {"completion": 99}, {"errors": 1}):
            with self.subTest(kwargs=kwargs):
                self.assertFalse(self.transport_status(**kwargs)["synced"])
        current = self.transport_status()
        self.assertTrue(current["running"])
        self.assertTrue(current["synced"])
        self.assertFalse(current["pending"])
        self.assertEqual(current["connected_peers"], [PEER_ID])

    def test_status_api_error_never_claims_delivered(self):
        self.manager._active = True
        self.manager._paired = [{"device_id": PEER_ID}]
        with patch.object(self.manager, "_api", side_effect=TransportError("offline")):
            current = self.manager.status()
        self.assertFalse(current["running"])
        self.assertFalse(current["synced"])
        self.assertTrue(current["pending"])

    def test_stop_only_shuts_down_matching_identity(self):
        self.manager._active = True
        self.manager._device_id = OWN_ID
        with patch.object(self.manager, "_api", return_value={"myID": PEER_ID}) as api:
            self.manager.stop()
        self.assertEqual(api.call_count, 1)
        self.assertFalse(self.manager._active)

    def test_environment_ignores_global_syncthing_overrides_and_proxies(self):
        with patch.dict(os.environ, {"STHOMEDIR": "elsewhere", "STGUIAPIKEY": "secret",
                                     "ALL_PROXY": "remote", "HOME": "/normal/home"}):
            env = self.manager._environment()
        self.assertNotIn("STHOMEDIR", env)
        self.assertNotIn("STGUIAPIKEY", env)
        self.assertNotIn("ALL_PROXY", env)
        self.assertEqual(env["HOME"], "/normal/home")


class AuthenticatedAPITests(unittest.TestCase):
    def test_api_authentication_and_redirect_never_leaks_key(self):
        calls = []

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                calls.append((self.path, self.headers.get("X-API-Key")))
                if self.path.endswith("redirect"):
                    self.send_response(302)
                    self.send_header("Location", "/leaked")
                    self.end_headers()
                    return
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b'{"myID":"example"}')

            def log_message(self, *args):
                pass

        try:
            server = HTTPServer(("127.0.0.1", 0), Handler)
        except PermissionError:
            self.skipTest("network permission is required for the localhost API test")
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            manager = SyncthingManager("unused", "unused")
            manager._gui_address = "127.0.0.1:" + str(server.server_port)
            manager._api_key = "secret-test-key"
            self.assertEqual(manager._api("GET", "/rest/system/status"), {"myID": "example"})
            with self.assertRaises(TransportError) as caught:
                manager._api("GET", "/rest/redirect")
            self.assertNotIn("secret-test-key", str(caught.exception))
            self.assertEqual(calls, [("/rest/system/status", "secret-test-key"),
                                     ("/rest/redirect", "secret-test-key")])
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)


@unittest.skipUnless(os.environ.get("POMERA_TEST_SYNCTHING"), "set POMERA_TEST_SYNCTHING for two real peers")
class RealSyncthingTests(unittest.TestCase):
    def connect_loopback(self, left, right):
        # Separate daemons on one host share discovery ports, so use direct local
        # addresses in the integration fixture. Production pairs use discovery.
        for own, other in ((left, right), (right, left)):
            other_config = other._api("GET", "/rest/config")
            address = other_config["options"]["listenAddresses"][0].replace("0.0.0.0", "127.0.0.1")
            config = own._api("GET", "/rest/config")
            next(d for d in config["devices"] if d["deviceID"] == other.own_device_id)["addresses"] = [address]
            own._api("PUT", "/rest/config", config)

    def test_two_peers_exchange_and_restart_offline_snapshot(self):
        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary)
            executable = os.environ["POMERA_TEST_SYNCTHING"]
            left = SyncthingManager(base / "left-state", base / "left-exchange", executable)
            right = SyncthingManager(base / "right-state", base / "right-exchange", executable)
            try:
                self.assertTrue(left.start()["running"])
                self.assertTrue(right.start()["running"])
                left_id, right_id = left.own_device_id, right.own_device_id
                left.pair(right_id, "right")
                right.pair(left_id, "left")
                self.connect_loopback(left, right)
                (left.exchange_dir / "from-mac.json").write_text('{"text":"Macから"}', encoding="utf-8")
                (right.exchange_dir / "from-pomera.json").write_text('{"text":"ポメラから"}', encoding="utf-8")
                left.request_scan()
                right.request_scan()
                deadline = time.monotonic() + 50
                while time.monotonic() < deadline:
                    if (left.exchange_dir / "from-pomera.json").exists() and (right.exchange_dir / "from-mac.json").exists():
                        break
                    time.sleep(0.4)
                self.assertEqual((left.exchange_dir / "from-pomera.json").read_text(), '{"text":"ポメラから"}')
                self.assertEqual((right.exchange_dir / "from-mac.json").read_text(), '{"text":"Macから"}')
                deadline = time.monotonic() + 10
                while time.monotonic() < deadline and not left.status()["synced"]:
                    time.sleep(0.2)
                self.assertTrue(left.status()["synced"])
                right.stop()
                left.stop()
                (left.exchange_dir / "offline.json").write_text('{"offline":true}')
                left.start()
                self.assertEqual(left.own_device_id, left_id)
                self.assertEqual(left.status()["paired_peers"][0]["device_id"], right_id)
                self.assertFalse(left.status()["synced"])
                self.assertTrue((left.exchange_dir / "offline.json").exists())
                right.start()
                self.assertEqual(right.own_device_id, right_id)
                self.connect_loopback(left, right)
                left.request_scan()
                right.request_scan()
                deadline = time.monotonic() + 50
                while time.monotonic() < deadline and not (right.exchange_dir / "offline.json").exists():
                    time.sleep(0.4)
                self.assertEqual((right.exchange_dir / "offline.json").read_text(), '{"offline":true}')
            finally:
                left.stop()
                right.stop()


if __name__ == "__main__":
    unittest.main()
