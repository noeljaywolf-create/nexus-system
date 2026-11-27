"""Optional synchronous upload scanner; operator-owned argv, never a shell command."""
import json
import math
import os
from pathlib import Path
import shutil
import signal
import subprocess
import tempfile

MAX_TIMEOUT = 20.0
CLEANUP_TIMEOUT = 1.0


class ScanError(Exception):
    def __init__(self, message='Upload security scan is unavailable. Try again later.', status=503):
        super().__init__(message)
        self.status = status


def _configuration():
    raw = os.environ.get('NEXUS_UPLOAD_SCAN_ARGV', '').strip()
    # Never silently ignore a legacy shell configuration, even alongside argv.
    if os.environ.get('NEXUS_UPLOAD_SCAN_CMD', '').strip():
        raise ScanError()
    if not raw:
        if os.environ.get('NEXUS_UPLOAD_SCAN_REQUIRED', '0') != '0':
            raise ScanError()
        return None
    try:
        if len(raw) > 65536:
            raise ValueError()
        argv = json.loads(raw)
        if (not isinstance(argv, list) or not 2 <= len(argv) <= 64
                or not all(isinstance(arg, str) and arg and len(arg) <= 8192 and '\x00' not in arg for arg in argv)
                or argv.count('{file}') != 1 or '{file}' in argv[0]
                or any('{file}' in arg and arg != '{file}' for arg in argv)):
            raise ValueError()
        timeout = float(os.environ.get('NEXUS_UPLOAD_SCAN_TIMEOUT', '20'))
        if not math.isfinite(timeout) or not 0.1 <= timeout <= MAX_TIMEOUT:
            raise ValueError()
        executable = shutil.which(argv[0])
        if not executable:
            raise ValueError()
        # Windows may implicitly shell-execute batch files even with shell=False.
        if os.name == 'nt' and Path(executable).suffix.lower() not in ('.exe', '.com'):
            raise ValueError()
        return [executable, *argv[1:]], timeout
    except (ValueError, TypeError, OSError, RecursionError):
        raise ScanError() from None


def _stop(process):
    """Bounded best-effort tree cleanup, without waiting on inherited output pipes."""
    if os.name == 'posix':
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
    elif process.poll() is None:
        taskkill = Path(os.environ.get('SystemRoot', r'C:\Windows')) / 'System32' / 'taskkill.exe'
        try:
            subprocess.run([str(taskkill), '/PID', str(process.pid), '/T', '/F'],
                           shell=False, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                           stderr=subprocess.DEVNULL, timeout=CLEANUP_TIMEOUT)
        except (OSError, subprocess.SubprocessError):
            pass
    if process.poll() is None:
        process.kill()
    process.wait(timeout=CLEANUP_TIMEOUT)


def scan_upload(content, filename='upload.bin'):
    # filename is intentionally ignored: not an argument, suffix or executable input.
    config = _configuration()
    if config is None:
        return  # Explicit optional default: no malware scanning is performed.
    argv, timeout = config
    try:
        with tempfile.TemporaryDirectory(prefix='nexus-scan-') as directory:
            path = Path(directory) / 'upload.bin'
            path.write_bytes(content)
            args = [str(path) if arg == '{file}' else arg for arg in argv]
            process = subprocess.Popen(args, shell=False, stdin=subprocess.DEVNULL,
                                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                       start_new_session=os.name == 'posix')
            try:
                code = process.wait(timeout=timeout)
            except subprocess.TimeoutExpired:
                _stop(process)
                raise ScanError() from None
            finally:
                # POSIX scanners may leave children behind even after a successful exit.
                if os.name == 'posix':
                    _stop(process)
            if code != 0:
                raise ScanError('Upload blocked by security scan.', 400)
    except ScanError:
        raise
    except (OSError, subprocess.SubprocessError):
        raise ScanError() from None
