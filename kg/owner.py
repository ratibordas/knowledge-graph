"""Independent local user presence for human decisions. No headless approvals."""
import json
import os
from pathlib import Path
import subprocess
import sys


def agent():
    return any(os.environ.get(key) for key in (
        'CODEX_THREAD_ID', 'CODEX_SESSION_ID', 'CODEX_SANDBOX', 'CODEX_TOOL_CALL_ID'))


def require_owner():
    if agent():
        raise ValueError('owner operation, unavailable from Codex')


def supported():
    return sys.platform == 'darwin' and Path('/usr/bin/swift').is_file()


# The reason is passed as data. Never interpolate project input into program text.
_AUTH = """
import Foundation
import LocalAuthentication
let context = LAContext()
let done = DispatchSemaphore(value: 0)
context.evaluatePolicy(.deviceOwnerAuthentication, localizedReason: CommandLine.arguments[1]) {
    success, _ in
    if success { done.signal() } else { exit(1) }
}
if done.wait(timeout: .now() + 60) != .success { exit(1) }
"""


def confirm(reason, changes):
    require_owner()
    if not (supported() and sys.stdin.isatty() and sys.stderr.isatty()):
        raise ValueError('requires an owner terminal on macOS with Swift and LocalAuthentication')
    print(json.dumps(changes, indent=2, ensure_ascii=False), file=sys.stderr)
    print(reason + ' — type YES to request macOS authentication', file=sys.stderr, flush=True)
    if sys.stdin.readline().strip() != 'YES':
        raise ValueError('cancelled')
    try:
        subprocess.run(['/usr/bin/swift', '-', reason], input=_AUTH, text=True, timeout=90,
                       env={'PATH': '/usr/bin:/bin', 'HOME': str(Path.home())}, cwd='/',
                       capture_output=True, check=True)
    except (OSError, subprocess.SubprocessError):
        raise ValueError('owner verification failed or unavailable') from None
