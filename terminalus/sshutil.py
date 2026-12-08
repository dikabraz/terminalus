import hashlib
import os
import subprocess
import sys
import tempfile

from PySide6.QtCore import QThread, Signal

from .config import Connection

_IS_WINDOWS = sys.platform == "win32"

_BASE_OPTS = [
    "-o", "StrictHostKeyChecking=accept-new",
    "-o", "ConnectTimeout=8",
    "-o", "ServerAliveInterval=15",
    "-o", "ServerAliveCountMax=3",
]


def use_password(conn: Connection) -> bool:
    return conn.auth == "password" and bool(conn.password)


def _win_askpass(conn: Connection) -> str:
    """Per-connection SSH_ASKPASS script (Windows has no sshpass)."""
    digest = hashlib.sha256(
        f"{conn.target()}|{conn.port}|{conn.password}".encode("utf-8")
    ).hexdigest()[:16]
    directory = tempfile.gettempdir()
    script = os.path.join(directory, f"terminalus-askpass-{digest}.cmd")
    secret = os.path.join(directory, f"terminalus-passwd-{digest}.txt")
    if not os.path.exists(secret):
        with open(secret, "w", encoding="utf-8") as fh:
            fh.write(conn.password)
    if not os.path.exists(script):
        with open(script, "w", encoding="utf-8") as fh:
            fh.write(f'@type "{secret}"\n')
    return script


def ssh_argv(conn: Connection, *, tty: bool = False, batch: bool | None = None) -> list[str]:
    argv: list[str] = []
    if use_password(conn) and not _IS_WINDOWS:
        argv += ["sshpass", "-e"]
    argv += ["ssh"] + _BASE_OPTS
    if batch is None:
        batch = not use_password(conn)
    if batch:
        argv += ["-o", "BatchMode=yes"]
    if conn.auth == "key" and conn.key:
        argv += ["-i", os.path.expanduser(conn.key), "-o", "IdentitiesOnly=yes"]
    if tty:
        argv.append("-tt")
    if conn.port != 22:
        argv += ["-p", str(conn.port)]
    argv.append(conn.target())
    return argv


def scp_argv(conn: Connection) -> list[str]:
    argv: list[str] = []
    if use_password(conn) and not _IS_WINDOWS:
        argv += ["sshpass", "-e"]
    argv += ["scp", "-o", "StrictHostKeyChecking=accept-new", "-o", "ConnectTimeout=8"]
    if conn.auth == "key" and conn.key:
        argv += ["-i", os.path.expanduser(conn.key), "-o", "IdentitiesOnly=yes"]
    if conn.port != 22:
        argv += ["-P", str(conn.port)]
    return argv


def ssh_env(conn: Connection) -> dict:
    env = dict(os.environ)
    if use_password(conn):
        if _IS_WINDOWS:
            env["SSH_ASKPASS"] = _win_askpass(conn)
            env["SSH_ASKPASS_REQUIRE"] = "force"
        else:
            env["SSHPASS"] = conn.password
    return env


def exec_script(conn: Connection, script: str, timeout: float = 20.0):
    proc = subprocess.run(
        ssh_argv(conn) + ["sh", "-s"],
        input=script.encode("utf-8"),
        capture_output=True,
        timeout=timeout,
        env=ssh_env(conn),
    )
    return proc.returncode, proc.stdout, proc.stderr


def exec_scp(conn: Connection, args: list[str], timeout: float = 300.0):
    proc = subprocess.run(
        scp_argv(conn) + args, capture_output=True, timeout=timeout, env=ssh_env(conn)
    )
    return proc.returncode, proc.stdout, proc.stderr


class _FuncThread(QThread):
    result = Signal(object)
    error = Signal(object)

    def __init__(self, fn):
        super().__init__()
        self._fn = fn

    def run(self):
        try:
            self.result.emit(self._fn())
        except BaseException as exc:  # noqa: BLE001
            self.error.emit(exc)


_active_threads: set = set()


def shutdown_threads(timeout_ms: int = 4000):
    for thread in list(_active_threads):
        thread.wait(timeout_ms)


def async_call(fn, on_result=None, on_error=None) -> QThread:
    thread = _FuncThread(fn)
    _active_threads.add(thread)
    thread.finished.connect(lambda: _active_threads.discard(thread))
    if on_result is not None:
        thread.result.connect(on_result)
    if on_error is not None:
        thread.error.connect(on_error)
    thread.start()
    return thread