"""Start the private, bounded wake recorder with the DM200 desktop session."""
import os
from datetime import datetime, timezone
import json
from pathlib import Path
import subprocess
import sys

from .autostart import atomic_write, desktop_argument, regular_bytes, SetupError


def log_directory():
    return Path.home() / 'pomera-wake-logs'


def desktop_file():
    base = Path(os.environ.get('XDG_CONFIG_HOME') or Path.home() / '.config')
    if not base.is_absolute():
        raise SetupError('XDG_CONFIG_HOME must be absolute')
    return base / 'autostart/pomera-wake-recorder.desktop'


def supported():
    if sys.platform != 'linux' or not os.environ.get('DISPLAY'):
        return False
    try:
        model = Path('/sys/firmware/devicetree/base/model').read_text().lower()
        return 'pomera' in model and 'dm200' in model
    except OSError:
        return False


def enabled():
    return not (log_directory() / 'disabled').exists()


def command():
    return [sys.executable, str(Path(__file__).with_name('wake_diagnostics.py').resolve()), '--automatic']


def set_enabled(value):
    directory = log_directory()
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    marker = directory / 'disabled'
    regular_bytes(marker)
    if value:
        marker.unlink(missing_ok=True)
    else:
        atomic_write(marker, b'disabled\n')
    configure(value)


def configure(value):
    path = desktop_file()
    before = regular_bytes(path)
    signature = '# Managed by Pomera wake recorder\n'
    if before is not None and not before.startswith(signature.encode()):
        raise SetupError('既存の復帰記録の起動設定は上書きしません。')
    content = (signature + '[Desktop Entry]\nType=Application\nName=Pomera Wake Recorder\n'
               + 'Exec=' + ' '.join(desktop_argument(arg) for arg in command())
               + '\nTerminal=false\nStartupNotify=false\n'
               + ('Hidden=true\n' if not value else ''))
    if before != content.encode():
        atomic_write(path, content.encode(), mode=0o600)


def ensure_running():
    """Call once after the editor appears. Failures never block writing."""
    if not supported():
        return False
    try:
        if not enabled():
            return False
        configure(True)
        subprocess.Popen(command(), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL, close_fds=True, start_new_session=True)
        # Use current code even when the detached recorder still runs an older release.
        for module in ('pomera.kernel_config', 'pomera.kernel_trial_readiness'):
            try:
                subprocess.Popen([sys.executable, '-m', module],
                                 cwd=str(Path(__file__).resolve().parent.parent),
                                 stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                 stderr=subprocess.DEVNULL, close_fds=True, start_new_session=True)
            except OSError:
                pass  # A feature report must not stop the normal recorder.
        return True
    except (OSError, SetupError):
        return False


def request_marker():
    if not supported() or not enabled():
        raise SetupError('Linuxメニューの「復帰の自動記録」を有効にしてください。')
    ensure_running()
    atomic_write(log_directory() / 'marker-request.json', json.dumps({
        'utc': datetime.now(timezone.utc).isoformat(timespec='milliseconds')}).encode())
