"""App-owned, LAN-only Syncthing process and authenticated localhost API.

Nothing is created or started until ``start`` is called. The caller should run
start/pair/accept_pending/status in its worker thread; every subprocess and HTTP wait is bounded.
The ordinary exchange directory contains immutable application sync bundles.
Syncthing, rather than this module, authenticates peers and encrypts file traffic.
"""

from __future__ import annotations

import copy
import fcntl
from http.client import HTTPException
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import signal
import socket
import subprocess
import threading
import time
from urllib import error, parse, request
import xml.etree.ElementTree as ET


FOLDER_ID = "pomera-outliner-sync-v1"
LAN_NETWORKS = ["10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16",
                "169.254.0.0/16", "127.0.0.0/8", "fc00::/7", "fe80::/10", "::1/128"]
_ALPHABET = "ABCDEFGHIJKLMNOPQRSTUVWXYZ234567"
_OWNER_FILE = ".pomera-owned"
_PENDING_ERROR = "接続申請を取得できません。相手の端末IDを手入力して追加することもできます。"


class TransportError(RuntimeError):
    """An actionable transport failure, without API credentials or HTTP bodies."""


def normalize_device_id(value: str) -> str:
    compact = re.sub(r"[\s-]", "", str(value)).upper()
    compact = compact.translate(str.maketrans({"0": "O", "1": "I", "8": "B"}))
    if len(compact) != 56 or any(c not in _ALPHABET for c in compact):
        raise TransportError("端末IDは、相手の端末に表示された56文字を貼り付けてください。")
    for offset in range(0, 56, 14):
        block = compact[offset:offset + 14]
        total = 0
        for index, char in enumerate(block[:13]):
            number = _ALPHABET.index(char) * (1 if index % 2 == 0 else 2)
            total += number // 32 + number % 32
        if block[13] != _ALPHABET[(-total) % 32]:
            raise TransportError("端末IDが正しくありません。相手の端末からもう一度コピーしてください。")
    return "-".join(compact[i:i + 7] for i in range(0, 56, 7))


def _pending_text(value):
    # Peer-supplied labels must stay on one line and cannot contain Qt rich text
    # or direction overrides that could obscure the ID in the approval prompt.
    if not isinstance(value, str):
        return ""
    text = "".join(c if c.isprintable() and c not in "<>&" else " " for c in value[:128])
    return " ".join(text.split())


class _NoRedirect(request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class SyncthingManager:
    """Own one private Syncthing profile; never change the user's global service."""

    def __init__(self, state_dir, exchange_dir, executable=None):
        self.profile_dir = Path(state_dir).expanduser().resolve() / "syncthing"
        self.exchange_dir = Path(exchange_dir).expanduser().resolve()
        self.executable = str(executable) if executable is not None else None
        self._process = None
        self._lock_file = None
        self._active = False
        self._device_id = ""
        self._api_key = ""
        self._gui_address = ""
        self._paired = []
        self._error = ""
        self._lock = threading.RLock()
        self._opener = request.build_opener(request.ProxyHandler({}), _NoRedirect())

    @property
    def own_device_id(self):
        with self._lock:
            if not self._device_id and (self.profile_dir / _OWNER_FILE).is_file():
                try:
                    self._device_id = self._read_owner().get("device_id", "")
                except TransportError:
                    pass
            return self._device_id

    def _find_executable(self):
        candidates = ([self.executable] if self.executable else
                      [str(Path(__file__).resolve().parent.parent / "runtime" / "syncthing"),
                       shutil.which("syncthing"), "/opt/homebrew/bin/syncthing",
                       "/usr/local/bin/syncthing"])
        for candidate in candidates:
            if candidate and Path(candidate).is_file() and os.access(candidate, os.X_OK):
                return str(Path(candidate).resolve())
        raise TransportError(
            "Wi-Fi同期にはSyncthingが必要です。MacではHomebrewで「brew install syncthing」、"
            "DM200のDebianでは「sudo apt install syncthing」を実行してから、同期を有効にしてください。"
        )

    @staticmethod
    def _environment():
        # Syncthing-specific overrides and proxies must not redirect this profile.
        return {key: value for key, value in os.environ.items()
                if not key.startswith("ST") and key.lower() not in
                {"http_proxy", "https_proxy", "all_proxy", "no_proxy"}}

    def _read_owner(self):
        try:
            owner = json.loads((self.profile_dir / _OWNER_FILE).read_text(encoding="utf-8"))
            if owner.get("owner") != "pomera-outliner" or owner.get("version") != 1:
                raise ValueError
            if owner.get("device_id"):
                normalize_device_id(owner["device_id"])
            return owner
        except (OSError, ValueError, TypeError, AttributeError) as exc:
            raise TransportError("同期専用設定を確認できません。既存のSyncthing設定には変更を加えていません。") from exc

    def _prepare_owner(self):
        marker = self.profile_dir / _OWNER_FILE
        if self.profile_dir.exists() and not marker.exists() and any(self.profile_dir.iterdir()):
            raise TransportError("同期専用フォルダーに別の設定があります。既存のSyncthing設定は使用できません。")
        self.profile_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        if not marker.exists():
            with marker.open("x", encoding="utf-8") as stream:
                json.dump({"owner": "pomera-outliner", "version": 1, "device_id": ""}, stream)
            marker.chmod(0o600)
        self._device_id = self._read_owner().get("device_id", "")
        self._lock_file = (self.profile_dir / ".manager.lock").open("a+")
        try:
            fcntl.flock(self._lock_file, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            self._release_lock()
            raise TransportError("この同期設定は別のアウトライナーで使用中です。") from exc

    def _release_lock(self):
        if self._lock_file is not None:
            self._lock_file.close()
            self._lock_file = None

    @staticmethod
    def _free_port():
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.bind(("127.0.0.1", 0))
            return sock.getsockname()[1]

    @staticmethod
    def _set(parent, name, value):
        child = parent.find(name)
        if child is None:
            child = ET.SubElement(parent, name)
        child.text = str(value)
        return child

    def _read_config(self):
        try:
            tree = ET.parse(self.profile_dir / "config.xml")
            root = tree.getroot()
            address = root.findtext("gui/address", "")
            if not re.fullmatch(r"127\.0\.0\.1:[0-9]{1,5}", address):
                raise ValueError("GUI is not loopback")
            port = int(address.split(":")[1])
            if not 0 < port < 65536:
                raise ValueError("invalid GUI port")
            key = root.findtext("gui/apikey", "")
            if not key:
                raise ValueError("missing API key")
            self._gui_address, self._api_key = address, key
            self._paired = [{"device_id": d.get("id"), "name": d.get("name", "")}
                            for d in root.findall("device") if d.get("id") != self._device_id]
            return tree
        except (OSError, ET.ParseError, ValueError) as exc:
            raise TransportError("同期専用設定が読み込めません。") from exc

    def _configure(self, tree):
        root = tree.getroot()
        gui = root.find("gui")
        if gui is None:
            raise TransportError("Syncthingの設定にGUI/APIがありません。")
        gui.set("enabled", "true")
        gui.set("tls", "false")  # localhost API only; file transport remains TLS.
        if not root.findtext("gui/user") or not root.findtext("gui/password"):
            raise TransportError("同期専用APIの認証設定がありません。")
        self._gui_address = f"127.0.0.1:{self._free_port()}"
        self._set(gui, "address", self._gui_address)
        self._set(gui, "insecureAdminAccess", "false")
        self._set(gui, "insecureSkipHostcheck", "false")
        self._set(gui, "insecureAllowFrameLoading", "false")
        options = root.find("options")
        if options is None:
            options = ET.SubElement(root, "options")
        for key, value in {"globalAnnounceEnabled": "false", "localAnnounceEnabled": "true",
                           "relaysEnabled": "false", "natEnabled": "false", "startBrowser": "false",
                           "urAccepted": "-1", "autoUpgradeIntervalH": "0",
                           "upgradeToPreReleases": "false", "crashReportingEnabled": "false"}.items():
            self._set(options, key, value)
        for child in options.findall("listenAddress"):
            options.remove(child)
        # Explicit TCP only: no relay, QUIC, NAT traversal, or public discovery.
        data_port = self._free_port()
        while str(data_port) == self._gui_address.split(":")[1]:
            data_port = self._free_port()
        ET.SubElement(options, "listenAddress").text = f"tcp://0.0.0.0:{data_port}"
        devices = root.findall("device")
        for device in devices:
            device.set("introducer", "false")
            self._set(device, "autoAcceptFolders", "false")
            for child in device.findall("allowedNetwork"):
                device.remove(child)
            for network in LAN_NETWORKS:
                ET.SubElement(device, "allowedNetwork").text = network
            # Preserve only dynamic/LAN discovery, never an inherited public endpoint.
            for child in device.findall("address"):
                device.remove(child)
            ET.SubElement(device, "address").text = "dynamic"
        old_folder = next((f for f in root.findall("folder") if f.get("id") == FOLDER_ID), None)
        default_folder = root.find("defaults/folder")
        folder = copy.deepcopy(old_folder if old_folder is not None else default_folder)
        if folder is None:
            folder = ET.Element("folder")
        for old in root.findall("folder"):
            root.remove(old)
        folder.attrib.update({"id": FOLDER_ID, "label": "Pomera Outliner",
                              "path": str(self.exchange_dir), "type": "sendreceive",
                              "rescanIntervalS": "60", "fsWatcherEnabled": "true",
                              "fsWatcherDelayS": "1", "ignorePerms": "true"})
        self._set(folder, "paused", "false")
        self._set(folder, "maxConflicts", "-1")
        self._set(folder, "markerName", ".stfolder")
        for child in folder.findall("device"):
            folder.remove(child)
        for device in devices:
            ET.SubElement(folder, "device", {"id": device.get("id")})
        root.insert(0, folder)
        self.exchange_dir.mkdir(parents=True, exist_ok=True)
        temporary = self.profile_dir / "config.xml.pomera-tmp"
        tree.write(temporary, encoding="utf-8", xml_declaration=True)
        temporary.chmod(0o600)
        os.replace(temporary, self.profile_dir / "config.xml")
        self._read_config()

    def _api(self, method, path, payload=None, timeout=1.0):
        if not self._gui_address or not self._api_key or not path.startswith("/rest/"):
            raise TransportError("同期APIが準備されていません。")
        body = json.dumps(payload).encode("utf-8") if payload is not None else None
        req = request.Request("http://" + self._gui_address + path, data=body, method=method,
                              headers={"X-API-Key": self._api_key, "Content-Type": "application/json"})
        try:
            with self._opener.open(req, timeout=timeout) as response:
                raw = response.read(4 * 1024 * 1024 + 1)
                if len(raw) > 4 * 1024 * 1024:
                    raise ValueError("response too large")
                return json.loads(raw) if raw else {}
        except (error.URLError, HTTPException, OSError, ValueError) as exc:
            code = f" (HTTP {exc.code})" if isinstance(exc, error.HTTPError) else ""
            if isinstance(exc, error.HTTPError):
                exc.close()
            raise TransportError("同期サービスと通信できません。" + code) from exc

    def start(self):
        with self._lock:
            if self._active:
                current = self.status()
                if current["running"]:
                    return current
                self.stop()
            executable = self._find_executable()  # Fail without creating a profile.
            try:
                self._prepare_owner()
                config_path = self.profile_dir / "config.xml"
                if config_path.exists():
                    self._read_config()
                    # Recover only our own previously started daemon after an app crash.
                    try:
                        current = self._api("GET", "/rest/system/status", timeout=0.3)
                    except TransportError:
                        current = None
                    if current:
                        if not self._device_id or current.get("myID") != self._device_id:
                            raise TransportError("同期APIの端末IDが一致しません。既存のサービスには接続しません。")
                        self._active = True
                        self._error = ""
                        return self.status()
                args = [executable, "generate", "--home=" + str(self.profile_dir)]
                if not config_path.exists():
                    args += ["--gui-user=pomera", "--gui-password=-"]
                result = subprocess.run(args, input=secrets.token_urlsafe(32) + "\n", text=True,
                                        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                        timeout=15, env=self._environment(), check=False)
                if result.returncode:
                    raise TransportError("Syncthingの同期専用設定を作成できませんでした。バージョン1.19以降を確認してください。")
                tree = self._read_config()
                if not self._device_id:
                    devices = tree.getroot().findall("device")
                    if len(devices) != 1:
                        raise TransportError("同期専用の端末IDを確認できません。")
                    self._device_id = normalize_device_id(devices[0].get("id", ""))
                    (self.profile_dir / _OWNER_FILE).write_text(json.dumps({
                        "owner": "pomera-outliner", "version": 1, "device_id": self._device_id
                    }), encoding="utf-8")
                self._configure(tree)
                self._process = subprocess.Popen(
                    [executable, "serve", "--home=" + str(self.profile_dir),
                     "--no-browser", "--no-restart", "--no-upgrade"],
                    stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                    env=self._environment(), start_new_session=True,
                )
                deadline = time.monotonic() + 7
                while time.monotonic() < deadline:
                    if self._process.poll() is not None:
                        raise TransportError("Syncthingを起動できませんでした。同期用ポートや実行環境を確認してください。")
                    try:
                        current = self._api("GET", "/rest/system/status", timeout=0.3)
                        if current.get("myID") != self._device_id:
                            raise TransportError("同期APIの端末IDが一致しません。")
                        self._active = True
                        self._error = ""
                        return self.status()
                    except TransportError:
                        time.sleep(0.1)
                raise TransportError("同期サービスの起動が時間内に完了しませんでした。もう一度有効にしてください。")
            except (OSError, subprocess.SubprocessError, TransportError) as exc:
                self._error = str(exc) if isinstance(exc, TransportError) else "同期サービスを起動できませんでした。"
                self._terminate_process()
                self._release_lock()
                raise TransportError(self._error) from exc

    def _terminate_process(self):
        if self._process is not None:
            try:
                if self._process.poll() is None:
                    # Syncthing's monitor and server share our new process group.
                    os.killpg(self._process.pid, signal.SIGTERM)
                    try:
                        self._process.wait(timeout=2)
                    except subprocess.TimeoutExpired:
                        os.killpg(self._process.pid, signal.SIGKILL)
                        self._process.wait(timeout=2)
            except OSError:
                pass
            self._process = None

    def stop(self):
        with self._lock:
            if self._active:
                try:
                    current = self._api("GET", "/rest/system/status", timeout=0.5)
                    if current.get("myID") == self._device_id:
                        self._api("POST", "/rest/system/shutdown", timeout=1)
                except TransportError:
                    pass
            self._active = False
            self._terminate_process()
            self._release_lock()

    def pair(self, device_id, name="相手の端末"):
        device_id = normalize_device_id(device_id)
        with self._lock:
            if device_id == self.own_device_id:
                raise TransportError("この端末自身のIDです。相手の端末IDを入力してください。")
            if not self._active:
                self.start()
            if device_id == self._device_id:
                raise TransportError("この端末自身のIDです。相手の端末IDを入力してください。")
            config = self._api("GET", "/rest/config")
            device = next((d for d in config.get("devices", []) if d.get("deviceID") == device_id), None)
            if device is None:
                device = self._api("GET", "/rest/config/defaults/device")
                config.setdefault("devices", []).append(device)
            device.update({"deviceID": device_id, "name": str(name).strip()[:128] or "相手の端末",
                           "addresses": ["dynamic"], "introducer": False, "autoAcceptFolders": False,
                           "paused": False, "allowedNetworks": list(LAN_NETWORKS)})
            folder = next((f for f in config.get("folders", []) if f.get("id") == FOLDER_ID), None)
            if folder is None:
                raise TransportError("同期用フォルダーの設定が見つかりません。")
            if not any(d.get("deviceID") == device_id for d in folder.get("devices", [])):
                folder.setdefault("devices", []).append({"deviceID": device_id})
            self._api("PUT", "/rest/config", config)
            self._paired = [{"device_id": d.get("deviceID"), "name": d.get("name", "")}
                            for d in config["devices"] if d.get("deviceID") != self._device_id]
            return self.status()

    def _pending_devices(self):
        try:
            pending = self._api("GET", "/rest/cluster/pending/devices", timeout=0.5)
        except TransportError as exc:
            raise TransportError(_PENDING_ERROR) from exc
        if not isinstance(pending, dict):
            raise TransportError(_PENDING_ERROR)
        known = {peer["device_id"] for peer in self._paired}
        known.add(self._device_id)
        result = []
        for raw_id, peer in pending.items():
            if not isinstance(peer, dict):
                continue
            try:
                device_id = normalize_device_id(raw_id)
            except TransportError:
                continue
            if device_id in known:
                continue
            known.add(device_id)
            result.append({"device_id": device_id, "name": _pending_text(peer.get("name")) or "相手の端末",
                           "address": _pending_text(peer.get("address"))})
        return result

    def accept_pending(self, device_id):
        """Only approve a device still listed by our running Syncthing instance."""
        device_id = normalize_device_id(device_id)
        with self._lock:
            if not self._active:
                raise TransportError("Wi-Fi同期が停止しています。同期を有効にしてから接続申請を確認してください。")
            if self._api("GET", "/rest/system/status").get("myID") != self._device_id:
                raise TransportError("同期APIの端末IDが一致しません。")
            for peer in self._pending_devices():
                if peer["device_id"] == device_id:
                    return self.pair(device_id, peer["name"])
            raise TransportError("この端末からの接続申請は見つかりません。申請一覧を更新してください。")

    def request_scan(self):
        with self._lock:
            if self._active:
                self._api("POST", "/rest/db/scan?" + parse.urlencode({"folder": FOLDER_ID}), timeout=2)

    def status(self):
        with self._lock:
            status = {"running": False, "device_id": self.own_device_id,
                      "connected_peers": [], "paired_peers": list(self._paired),
                      "pending_devices": [], "pending_error": "",
                      "pending": None, "synced": False, "error": self._error,
                      "gui_address": self._gui_address}
            if not self._active:
                return status
            try:
                system = self._api("GET", "/rest/system/status")
                if system.get("myID") != self._device_id:
                    raise TransportError("同期APIの端末IDが一致しません。")
                status["running"] = True
                status["error"] = ""
                connections = self._api("GET", "/rest/system/connections").get("connections", {})
                paired_ids = [peer["device_id"] for peer in self._paired]
                connected = [pid for pid in paired_ids if connections.get(pid, {}).get("connected")]
                status["connected_peers"] = connected
                if paired_ids:
                    local = self._api("GET", "/rest/db/status?" + parse.urlencode({"folder": FOLDER_ID}))
                    complete = local.get("state") == "idle" and not any(
                        local.get(key, 0) for key in ("needBytes", "needTotalItems", "pullErrors"))
                    if local.get("pullErrors", 0):
                        status["error"] = "同期フォルダーに処理できないファイルがあります。"
                    # Disconnected or unshared peers never count as delivery confirmation.
                    complete = complete and len(connected) == len(paired_ids)
                    for pid in connected:
                        remote = self._api("GET", "/rest/db/completion?" + parse.urlencode(
                            {"folder": FOLDER_ID, "device": pid}))
                        complete = complete and remote.get("remoteState") == "valid" and not any(
                            remote.get(key, 0) for key in ("needBytes", "needItems", "needDeletes"))
                        complete = complete and remote.get("completion", 0) >= 100
                    status["pending"] = not complete
                    status["synced"] = bool(complete)
                self._error = status["error"]
            except TransportError as exc:
                status["error"] = self._error = str(exc)
                status["synced"] = False
                if self._paired:
                    status["pending"] = True
            if status["running"]:
                # An unavailable pairing endpoint must not invalidate sync progress.
                try:
                    status["pending_devices"] = self._pending_devices()
                except TransportError as exc:
                    status["pending_error"] = str(exc)
            return status
