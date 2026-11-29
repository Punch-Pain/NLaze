"""TDD for the Rust `nlaze-hook` thin client (design §9.2).

The client replaces the 88-90 ms Python path with a ~1 ms socket client that
emits five newline-separated fields for the fish hook. It must be SILENT when
the daemon is down, on a malformed reply, or on a passthrough decision
(design decision 9: no harness, no autocorrect, terminal unchanged).
"""
from __future__ import annotations

import json
import os
import socket
import subprocess
import threading
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
HOOK_DIR = ROOT / "rust" / "nlaze-hook"
BINARY = HOOK_DIR / "target" / "release" / "nlaze-hook"


@pytest.fixture(scope="module")
def hook_bin():
    if not BINARY.exists():
        r = subprocess.run(
            ["cargo", "build", "--release", "--offline"],
            cwd=HOOK_DIR, capture_output=True, text=True, timeout=240,
        )
        assert r.returncode == 0, f"cargo build failed:\n{r.stdout}\n{r.stderr}"
    assert BINARY.exists(), f"binary not built at {BINARY}"
    return str(BINARY)


class StubDaemon:
    """Minimal newline-delimited-JSON Unix socket server."""

    def __init__(self, reply: str):
        self.reply = reply
        self.requests: list[dict] = []
        self.dir = None
        self.path = None
        self._thread = None
        self._srv = None

    def __enter__(self):
        import tempfile
        self.dir = tempfile.TemporaryDirectory(prefix="nlaze-hook-test-")
        self.path = os.path.join(self.dir.name, "daemon.sock")
        self._srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self._srv.bind(self.path)
        self._srv.listen(1)
        self._srv.settimeout(2.0)

        def serve():
            try:
                conn, _ = self._srv.accept()
            except OSError:
                return
            with conn:
                data = b""
                while not data.endswith(b"\n"):
                    chunk = conn.recv(4096)
                    if not chunk:
                        break
                    data += chunk
                try:
                    self.requests.append(json.loads(data.decode()))
                except Exception:
                    pass
                conn.sendall((self.reply + "\n").encode())

        self._thread = threading.Thread(target=serve, daemon=True)
        self._thread.start()
        return self

    def __exit__(self, *a):
        if self._srv:
            self._srv.close()
        if self._thread:
            self._thread.join(timeout=1.0)
        if self.dir:
            self.dir.cleanup()


def run_hook(binary: str, sock: str | None, *args: str) -> subprocess.CompletedProcess:
    env = dict(os.environ)
    if sock is not None:
        env["NLAZE_SOCKET_PATH"] = sock
    else:
        env["NLAZE_SOCKET_PATH"] = "/tmp/nlaze-nonexistent-socket-for-test.sock"
    return subprocess.run(
        [binary, *args], env=env, capture_output=True, text=True, timeout=5,
    )


def test_emits_five_fields_for_auto(hook_bin):
    reply = json.dumps({
        "action": "auto", "lane": "auto", "input": "echoo hi",
        "correction": "echo hi", "confidence": 0.99, "source": "direct_serve",
        "offered": ["echo hi"],
    })
    with StubDaemon(reply) as d:
        r = run_hook(hook_bin, d.path, "--status", "127", "--cwd", "/tmp", "--", "echoo hi")
    assert r.returncode == 0
    assert r.stdout.splitlines() == ["auto", "echo hi", "99", "", ""]


def test_certify_flag_fields(hook_bin):
    reply = json.dumps({
        "action": "certify_flag", "lane": "confirm", "input": "x",
        "correction": "opencode --remove-database", "confidence": 0.87,
        "head": "opencode", "flag": "--remove-database", "offered": ["x"],
    })
    with StubDaemon(reply) as d:
        r = run_hook(hook_bin, d.path, "--status", "1", "--cwd", "/tmp", "--", "x")
    assert r.stdout.splitlines() == [
        "certify_flag", "opencode --remove-database", "87",
        "opencode", "--remove-database",
    ]


def test_silent_when_daemon_down(hook_bin):
    r = run_hook(hook_bin, None, "--status", "127", "--cwd", "/tmp", "--", "echoo hi")
    assert r.returncode == 0
    assert r.stdout == ""


def test_silent_on_malformed_json(hook_bin):
    with StubDaemon("not json at all") as d:
        r = run_hook(hook_bin, d.path, "--status", "127", "--cwd", "/tmp", "--", "x")
    assert r.returncode == 0
    assert r.stdout == ""


def test_silent_on_passthrough(hook_bin):
    with StubDaemon(json.dumps({"action": "passthrough", "reason": "no valid candidates"})) as d:
        r = run_hook(hook_bin, d.path, "--status", "127", "--cwd", "/tmp", "--", "kubectl log")
    assert r.returncode == 0
    assert r.stdout == ""


def test_request_is_valid_json_with_escaping(hook_bin):
    reply = json.dumps({"action": "passthrough"})
    tricky = 'echo "hi" \\ and $HOME `id`'
    with StubDaemon(reply) as d:
        run_hook(hook_bin, d.path, "--status", "1", "--cwd", "/tmp/x y", "--", tricky)
    assert d.requests, "no request reached the stub daemon"
    req = d.requests[0]
    assert req["op"] == "postexec"
    assert req["cmd"] == tricky
    assert req["status"] == 1
    assert req["cwd"] == "/tmp/x y"


def test_missing_status_defaults_to_one(hook_bin):
    reply = json.dumps({"action": "passthrough"})
    with StubDaemon(reply) as d:
        run_hook(hook_bin, d.path, "--cwd", "/tmp", "--", "x")
    assert d.requests[0]["status"] == 1
