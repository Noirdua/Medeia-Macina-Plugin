"""REPL-less one-shot `file -add | metadata -add -tag` against a fake Hydrus.

Runs the real base CLI (scripts/cli_entry.py) in a throw-away copy of the base
checkout with the plugins installed, a fake Hydrus HTTP API and a fake mpv IPC
socket, and checks the overlay-facing contract: exactly one `completed` event
on success, on a Hydrus 500 and on a hang (watchdog), plus a log + status file.

Set MEDEIA_MACINA_ROOT to the base checkout (default: ../Medeia-Macina).
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import pytest

PLUGIN_REPO = Path(__file__).resolve().parents[1]
BASE = Path(os.environ.get("MEDEIA_MACINA_ROOT", str(PLUGIN_REPO.parent / "Medeia-Macina")))


def _find_api_root() -> Path:
    env_api = os.environ.get("MEDEIA_API_ROOT", "").strip()
    if env_api:
        return Path(env_api)
    if (BASE / "SYS").is_dir():
        return BASE
    for name in ("medeia-macina-api", "Medeia-Macina-API", "Medeia-Macina-Api"):
        cand = PLUGIN_REPO.parent / name
        if (cand / "SYS").is_dir():
            return cand
    return BASE


API_ROOT = _find_api_root()

pytestmark = pytest.mark.skipif(
    not (BASE / "scripts" / "cli_entry.py").exists() or not (API_ROOT / "SYS").is_dir() or sys.platform == "win32",
    reason="base CLI/API checkout not available (set MEDEIA_MACINA_ROOT / MEDEIA_API_ROOT) or not POSIX",
)

PNG = bytes.fromhex(
    "89504e470d0a1a0a0000000d4948445200000001000000010806000000"
    "1f15c4890000000d49444154789c6360000002000001e221bc330000000049454e44ae426082"
)


class FakeHydrus:
    def __init__(self, mode: str) -> None:
        self.mode = mode
        self.requests: list[str] = []
        self.release = threading.Event()
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _send(self, obj, code=200):
                body = json.dumps(obj).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                u = urlparse(self.path)
                q = parse_qs(u.query)
                outer.requests.append("GET " + u.path)
                if u.path == "/api_version":
                    return self._send({"version": 80, "hydrus_version": 600})
                if u.path == "/verify_access_key":
                    return self._send({"basic_permissions": list(range(14)), "human_description": "ok"})
                if u.path == "/get_services":
                    return self._send({
                        "local_tags": [{"name": "my tags", "service_key": "6c6f63616c2074616773"}],
                        "services": {"6c6f63616c2074616773": {"name": "my tags", "type": 5, "type_pretty": "local tag service"}},
                    })
                if u.path == "/get_files/file_metadata":
                    hashes = json.loads(q.get("hashes", ["[]"])[0])
                    return self._send({"metadata": [
                        {"hash": h, "file_id": 1, "size": len(PNG), "mime": "image/png", "known_urls": [], "tags": {}}
                        if h == hashlib.sha256(PNG).hexdigest() and "/add_files/add_file" in outer.requests
                        else {"hash": h, "file_id": None}
                        for h in hashes
                    ]})
                if u.path == "/add_urls/get_url_files":
                    return self._send({"normalised_url": q.get("url", [""])[0], "url_file_statuses": []})
                return self._send({}, 200)

            def do_POST(self):
                n = int(self.headers.get("Content-Length") or 0)
                body = self.rfile.read(n) if n else b""
                p = urlparse(self.path).path
                outer.requests.append("POST " + p)
                if p == "/add_files/add_file":
                    return self._send({"status": 1, "hash": hashlib.sha256(PNG).hexdigest(), "note": ""})
                if p == "/add_tags/add_tags":
                    if outer.mode == "500":
                        return self._send({"error": "boom"}, 500)
                    if outer.mode == "hang":
                        outer.release.wait(120)
                return self._send({})

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self) -> None:
        self.release.set()
        self.server.shutdown()
        self.server.server_close()


class FakeIpc:
    def __init__(self, path: str) -> None:
        self.path = path
        self.commands: list[list] = []
        self.sock = socket.socket(socket.AF_UNIX)
        self.sock.bind(path)
        self.sock.listen(8)
        threading.Thread(target=self._accept, daemon=True).start()

    def _accept(self) -> None:
        while True:
            try:
                conn, _ = self.sock.accept()
            except OSError:
                return
            threading.Thread(target=self._serve, args=(conn,), daemon=True).start()

    def _serve(self, conn) -> None:
        buf = b""
        while True:
            try:
                data = conn.recv(4096)
            except OSError:
                return
            if not data:
                return
            buf += data
            while b"\n" in buf:
                line, buf = buf.split(b"\n", 1)
                try:
                    self.commands.append(json.loads(line)["command"])
                    conn.sendall(b'{"error":"success","request_id":0}\n')
                except Exception:
                    pass

    def completed_events(self) -> list[dict]:
        out = []
        for cmd in self.commands:
            if cmd and cmd[0] == "script-message-to":
                payload = json.loads(cmd[3])
                if payload.get("phase") == "completed":
                    out.append(payload)
        return out


@pytest.fixture(scope="module")
def root():
    tmp = Path(tempfile.mkdtemp(prefix="mm-e2e-"))
    dest = tmp / "base"
    ignore = shutil.ignore_patterns(
        ".git", "Log", "medios.db*", "logs*", "__pycache__", ".venv", "venv", "tests", ".config_key", "plugins"
    )
    if API_ROOT.resolve() != BASE.resolve():
        shutil.copytree(API_ROOT, dest, ignore=ignore)
        shutil.copytree(BASE, dest, ignore=ignore, dirs_exist_ok=True)
    else:
        shutil.copytree(BASE, dest, ignore=ignore)
    (dest / "plugins").mkdir(exist_ok=True)
    for source in (API_ROOT, BASE):
        init_py = source / "plugins" / "__init__.py"
        if init_py.exists():
            shutil.copy2(init_py, dest / "plugins" / "__init__.py")
            break
    for child in PLUGIN_REPO.iterdir():
        if child.is_dir() and (child / "__init__.py").exists():
            shutil.copytree(child, dest / "plugins" / child.name, ignore=shutil.ignore_patterns("__pycache__"))
    yield dest
    shutil.rmtree(tmp, ignore_errors=True)


def _unused_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _configure(root: Path, port: int, api_port: int) -> None:
    code = (
        "from SYS.config import load_config, save_config\n"
        "c = load_config()\n"
        "c.setdefault('plugin', {}).setdefault('hydrusnetwork', {})['rpi'] = "
        "{'NAME': 'rpi', 'URL': 'http://127.0.0.1:%d', 'API': 'a' * 64}\n"
        "c.setdefault('plugin', {}).setdefault('api', {})['port'] = %d\n"
        "save_config(c)\n"
    ) % (port, api_port)
    subprocess.run([sys.executable, "-c", code], cwd=str(root), check=True, capture_output=True,
                   env={**os.environ, "MM_ROOT": str(root), "PYTHONPATH": str(root)})


def _run(root: Path, tmp_path: Path, mode: str, extra_env=None):
    hydrus = FakeHydrus(mode)
    sock_dir = tempfile.mkdtemp(prefix="mmipc-")
    ipc = FakeIpc(os.path.join(sock_dir, "mpv.sock"))
    try:
        unused_api_port = _unused_port()
        _configure(root, hydrus.port, unused_api_port)
        png = tmp_path / "shot.png"
        png.write_bytes(PNG)
        pipeline = (
            'file -add -plugin hydrusnetwork -instance "rpi" -path "%s" -url "https://example.com/v" '
            '| metadata -add -tag "test"' % png
        )
        meta = {
            "kind": "mpv-screenshot",
            "mpv_notify": {"success_text": "saved", "failure_text": "Screenshot upload failed", "duration_ms": 1000, "ipc_path": ipc.path},
            "mpv_callback": {"ipc_path": ipc.path, "script": "main", "message": "medeia-pipeline-event"},
        }
        before = set((root / "Log").glob("medeia-oneshot-*.log")) if (root / "Log").exists() else set()
        started = time.time()
        proc = subprocess.run(
            [sys.executable, str(root / "scripts" / "cli_entry.py"), "pipeline", "--pipeline", pipeline,
             "--metadata-json", json.dumps(meta)],
            cwd=str(tmp_path), capture_output=True, text=True, timeout=90,
            env={**os.environ, "PYTHONPATH": "", "MEDEIA_API_URL": "", "MEDEIA_API_PORT": str(unused_api_port), **(extra_env or {})},
        )
        elapsed = time.time() - started
        time.sleep(0.3)
        logs = sorted(set((root / "Log").glob("medeia-oneshot-*.log")) - before)
        assert len(logs) == 1, (proc.stdout, proc.stderr)
        status = json.loads(logs[0].with_suffix(".status.json").read_text(encoding="utf-8"))
        return proc, hydrus, ipc, logs[0], status, elapsed
    finally:
        hydrus.close()
        shutil.rmtree(sock_dir, ignore_errors=True)


def test_full_screenshot_pipeline_completes_without_repl(root, tmp_path):
    proc, hydrus, ipc, log, status, _ = _run(root, tmp_path, "ok")
    assert proc.returncode == 0, log.read_text(encoding="utf-8")
    assert "POST /add_files/add_file" in hydrus.requests
    assert "POST /add_tags/add_tags" in hydrus.requests
    done = ipc.completed_events()
    assert len(done) == 1 and done[0]["success"] is True
    assert any(c[0] == "show-text" and c[1] == "saved" for c in ipc.commands)
    assert status["state"] == "completed"
    assert "python: " in log.read_text(encoding="utf-8")


def test_hydrus_500_still_clears_overlay_and_points_to_log(root, tmp_path):
    proc, hydrus, ipc, log, status, _ = _run(root, tmp_path, "500")
    done = ipc.completed_events()
    assert len(done) == 1, log.read_text(encoding="utf-8")
    assert (proc.returncode == 0) == bool(done[0]["success"])
    assert status["state"] == ("completed" if proc.returncode == 0 else "failed")
    if proc.returncode:
        assert "Log/medeia-oneshot-" in done[0]["error"]


def test_hung_hydrus_is_aborted_by_watchdog(root, tmp_path):
    proc, hydrus, ipc, log, status, elapsed = _run(root, tmp_path, "hang", {"MM_ONESHOT_TIMEOUT": "3"})
    assert proc.returncode == 124
    assert elapsed < 30
    done = ipc.completed_events()
    assert len(done) == 1 and done[0]["success"] is False
    assert "timed out" in done[0]["error"] and "Log/medeia-oneshot-" in done[0]["error"]
    assert status["state"] == "failed" and status["exit_code"] == 124
    assert "exceeded" in log.read_text(encoding="utf-8")
