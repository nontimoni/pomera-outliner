"""Temporary DM200 sleep trial. Invoked in a separate terminal, as the user."""
import fcntl
import hashlib
from http.client import HTTPException
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
from urllib.error import HTTPError
from urllib.request import HTTPRedirectHandler, Request, build_opener

REVISION = "2d3bc2e363a66dcf33fb64603f5b044fecacf3e1"
URL = f"https://raw.githubusercontent.com/nontimoni/pomera-outliner/{REVISION}/dm.pyz"
SIZE = 2907346
SHA256 = "f7ef4612465c35f0d16d23ce63a5661744674a52ff7d51fb4ecb00edd01544ce"
MODEL = Path("/sys/firmware/devicetree/base/model")


class TrialError(Exception):
    pass


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        fp.close()
        raise TrialError("配布先が変わったため、ダウンロードを中止しました。")


def download():
    opener = build_opener(NoRedirect())
    request = Request(URL, headers={"User-Agent": "Pomera-Outliner-DM200-Trial/1"})
    for attempt in range(3):
        try:
            with opener.open(request, timeout=25) as response:
                if response.status != 200 or response.geturl() != URL:
                    raise TrialError("配布先の応答を確認できません。配置を中止しました。")
                data = response.read(SIZE + 1)
            if len(data) < SIZE:
                raise OSError("incomplete download")
            if len(data) != SIZE or hashlib.sha256(data).hexdigest() != SHA256:
                raise TrialError("試験版の照合に失敗しました。ファイルは実行していません。")
            return data
        except HTTPError as error:
            error.close()
            if error.code < 500 or attempt == 2:
                raise TrialError(f"GitHubから試験版を取得できませんでした（HTTP {error.code}）。") from error
        except (OSError, HTTPException) as error:
            if attempt == 2:
                raise TrialError("取得できませんでした。Wi-Fiを確認し、もう一度メニューから実行してください。") from error
        print("通信が途切れました。最初から取り直します。", flush=True)
        time.sleep(attempt + 1)


def prepare():
    if os.geteuid() == 0:
        raise TrialError("通常ユーザーでアウトライナーを開いてください。")
    try:
        model = MODEL.read_bytes().rstrip(b"\0")
    except OSError:
        model = None
    if model != b"King Jim Pomera DM200":
        raise TrialError("この試験版はSD起動のポメラDM200専用です。機種を確認できませんでした。")
    # Holding the read-only script descriptor leaves no lockfile, even on failure.
    with open(__file__, "rb") as guard:
        try:
            fcntl.flock(guard, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as error:
            raise TrialError("別の画面で準備中です。先に開いた画面を確認してください。") from error
        print("DM200 スリープ試験版 01　通常の起動設定は変更しません。")
        print("GitHubから試験版を取得中です（約3 MB）。蓋を開けたままお待ちください。", flush=True)
        data = download()
        with tempfile.TemporaryDirectory(prefix="pomera-ramtest-") as tmp:
            archive = Path(tmp) / "dm.pyz"
            archive.write_bytes(data)
            if hashlib.sha256(archive.read_bytes()).hexdigest() != SHA256:
                raise TrialError("保存後の照合に失敗しました。試験版は実行していません。")
            print("照合OK。原稿のバックアップを確認してから配置してください。", flush=True)
            # Keep the installer's y/n confirmation and sudo on the real terminal.
            # No shell, stdin redirection, password capture, or automatic reboot.
            return subprocess.run([sys.executable, "-I", "-u", str(archive)], cwd=tmp).returncode


def main():
    result = 1
    try:
        result = prepare()
        if result == 0:
            print("準備完了。試験版はまだ起動していません。")
    except TrialError as error:
        print(error)
    except OSError as error:
        print(f"準備を完了できませんでした（エラー {error.errno}）。")
    except KeyboardInterrupt:
        print("中断しました。")
    try:
        input("Enterでアウトライナーに戻ります。")
    except (EOFError, KeyboardInterrupt):
        pass
    return result


if __name__ == "__main__":
    raise SystemExit(main())
