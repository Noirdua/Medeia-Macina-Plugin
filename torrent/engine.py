from __future__ import annotations

import atexit
import base64
import hashlib
import json
import os
import re
import shutil
import socket
import subprocess
import tempfile
import threading
import time
import uuid
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import parse_qs, quote, urlparse

import requests

from SYS.utils import format_bytes, sanitize_filename, unique_path


_DEFAULT_TRACKERS = (
    "udp://tracker.opentrackr.org:1337/announce",
    "udp://open.stealth.si:80/announce",
    "udp://tracker.torrent.eu.org:451/announce",
    "udp://exodus.desync.com:6969/announce",
    "udp://tracker.openbittorrent.com:6969/announce",
    "udp://tracker.cyberia.is:6969/announce",
    "udp://explodie.org:6969/announce",
    "udp://opentracker.io:6969/announce",
    "udp://tracker.dler.org:6969/announce",
    "udp://tracker.tiny-vps.com:6969/announce",
    "udp://tracker.qu.ax:6969/announce",
    "udp://open.demonii.com:1337/announce",
    "http://tracker.openbittorrent.com:80/announce",
)

_ARIA2_WIN_VERSION = "3.1.5"
_ARIA2_WIN_TAG = "v3.1.5"
_ARIA2_WIN_URL = (
    "https://github.com/AnInsomniacy/aria2-next/releases/download/"
    "v3.1.5/aria2-next-3.1.5-windows-x86_64.exe"
)
_ARIA2_WIN_SHA256 = "d75ad2c0df54f55bfbbac368b891328e4d5cedafce2b7f78ce58663474b5b9ca"
_ARIA2_WIN_MARKER = f"aria2-next {_ARIA2_WIN_VERSION}"


def _fmt_rate(bps: Any) -> str:
    try:
        n = float(bps or 0)
    except Exception:
        return "0 B/s"
    if n >= 1024 * 1024:
        return f"{n / (1024 * 1024):.1f} MB/s"
    if n >= 1024:
        return f"{n / 1024:.1f} KB/s"
    return f"{n:.0f} B/s"


def _fmt_eta(seconds: Any) -> str:
    try:
        n = int(float(seconds or 0))
    except Exception:
        return ""
    if n <= 0:
        return ""
    if n >= 3600:
        return f"{n // 3600}h {(n % 3600) // 60}m"
    if n >= 60:
        return f"{n // 60}m {n % 60}s"
    return f"{n}s"


def _to_int(value: Any) -> int:
    try:
        return max(0, int(float(value)))
    except Exception:
        return 0


def _with_trackers(magnet: str) -> str:
    text = str(magnet or "").strip()
    if not text.lower().startswith("magnet:"):
        return text
    existing: set[str] = set()
    try:
        for value in parse_qs(urlparse(text).query).get("tr") or []:
            existing.add(str(value or "").strip().lower().rstrip("/"))
    except Exception:
        pass
    missing = [
        tracker for tracker in _DEFAULT_TRACKERS
        if tracker.lower().rstrip("/") not in existing
    ]
    if not missing:
        return text
    extra = "&".join(f"tr={quote(tr, safe='')}" for tr in missing)
    sep = "&" if "?" in text else "?"
    return f"{text}{sep}{extra}"


def _magnet_title(magnet: str) -> str:
    try:
        values = parse_qs(urlparse(magnet).query)
        for key in ("dn", "name"):
            if values.get(key):
                title = str(values[key][0] or "").strip()
                if title:
                    return title
    except Exception:
        pass
    return ""


def _magnet_info_hash(magnet: str) -> str:
    try:
        values = parse_qs(urlparse(magnet).query)
        for xt in values.get("xt") or []:
            match = re.search(r"urn:btih:([0-9a-fA-F]{40}|[A-Za-z2-7]{32})", str(xt))
            if match:
                return match.group(1).lower()
    except Exception:
        pass
    return ""


@dataclass
class TorrentJob:
    job_id: str
    title: str
    magnet: str
    save_path: Path
    gid: str = ""
    gids: List[str] = field(default_factory=list)
    paused: bool = False
    status: str = "queued"
    progress: float = 0.0
    download_rate: int = 0
    upload_rate: int = 0
    peers: int = 0
    seeds: int = 0
    leechers: int = 0
    total_wanted: int = 0
    completed_bytes: int = 0
    eta: int = 0
    info_hash: str = ""
    source_kind: str = "magnet"
    metadata_only: bool = False
    custom_destination: bool = False
    error: str = ""
    created_at: float = field(default_factory=time.time)
    updated_at: float = field(default_factory=time.time)

    def is_complete(self) -> bool:
        if self.metadata_only:
            return False
        return str(self.status or "").strip().lower() in {"done", "finished", "seeding", "complete"}

    def snapshot(self) -> Dict[str, Any]:
        complete = self.is_complete()
        pct = 100.0 if complete else max(0.0, min(100.0, float(self.progress) * 100.0))
        status = "done" if complete else ("paused" if self.paused else (self.status or "queued"))
        progress = f"{pct:.1f}%"
        down = _fmt_rate(self.download_rate) if not complete and not self.paused else "0 B/s"
        up = _fmt_rate(self.upload_rate)
        size_text = format_bytes(self.total_wanted) if self.total_wanted else ""
        eta_text = _fmt_eta(self.eta) if not complete and not self.paused else ""
        extras = [
            ("Status", status, "Title"),
            ("Progress", progress, "Title"),
            ("Down", down, "Title"),
            ("Up", up, "Title"),
            ("Seeds", str(self.seeds), "Title"),
            ("Leechers", str(self.leechers), "Title"),
            ("Peers", str(self.peers), "Title"),
            ("Size", size_text or "—", "Title"),
        ]
        if eta_text:
            extras.append(("ETA", eta_text, "Title"))
        if self.error:
            extras.append(("Error", self.error, "Title"))
        return {
            "id": self.job_id,
            "job_id": self.job_id,
            "gid": self.gid,
            "title": self.title,
            "status": status,
            "progress": progress,
            "percent": round(pct, 1),
            "down": down,
            "up": up,
            "down_bps": int(self.download_rate or 0) if not complete and not self.paused else 0,
            "up_bps": int(self.upload_rate or 0),
            "peers": str(self.peers),
            "seeds": str(self.seeds),
            "leechers": str(self.leechers),
            "peers_count": self.peers,
            "seeds_count": self.seeds,
            "leechers_count": self.leechers,
            "size": size_text,
            "size_bytes": int(self.total_wanted or 0),
            "completed_bytes": int(self.completed_bytes or 0),
            "eta": eta_text,
            "path": str(self.save_path),
            "save_path": str(self.save_path),
            "custom_destination": bool(self.custom_destination),
            "magnet": self.magnet,
            "error": self.error,
            "paused": bool(self.paused),
            "completed": complete,
            "can_pause": not complete and not self.paused and self.status not in {"error", "removed"},
            "can_resume": not complete and self.paused,
            "can_stop": self.status != "removed",
            "plugin": "torrent",
            "instance": "jobs",
            "table": "torrent.jobs",
            "_detail_extras": extras,
            "_selection_action": None if complete else [".jobs"],
            "_selection_args": ["-id", self.job_id],
        }


def plugin_root() -> Path:
    return Path(__file__).resolve().parent


def default_dirs() -> Tuple[Path, Path, Path]:
    root = plugin_root()
    incomplete = root / "incomplete"
    complete = root / "complete"
    state = root / "state"
    for path in (incomplete, complete, state):
        path.mkdir(parents=True, exist_ok=True)
    return incomplete, complete, state


class _Aria2Rpc:
    def __init__(self, port: int, secret: str) -> None:
        self.url = f"http://127.0.0.1:{int(port)}/jsonrpc"
        self.secret = str(secret or "")
        self.session = requests.Session()
        self._lock = threading.Lock()
        self._seq = 0

    def call(self, method: str, params: Optional[List[Any]] = None, timeout: float = 15.0) -> Any:
        with self._lock:
            self._seq += 1
            request_id = self._seq
        payload = {
            "jsonrpc": "2.0",
            "id": request_id,
            "method": str(method),
            "params": [f"token:{self.secret}"] + list(params or []),
        }
        response = self.session.post(self.url, json=payload, timeout=timeout)
        response.raise_for_status()
        data = response.json()
        if isinstance(data, dict) and data.get("error"):
            error = data.get("error") or {}
            message = error.get("message") if isinstance(error, dict) else str(error)
            raise RuntimeError(str(message or "aria2 RPC error"))
        return data.get("result") if isinstance(data, dict) else None


class TorrentEngine:
    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._jobs: Dict[str, TorrentJob] = {}
        self._order: List[str] = []
        self._incomplete, self._complete, self._state = default_dirs()
        self._auto_resume = False
        self._aria2_path = ""
        self._process: Optional[subprocess.Popen] = None
        self._rpc: Optional[_Aria2Rpc] = None
        self._thread: Optional[threading.Thread] = None
        self._stop = threading.Event()
        self._seq = 0
        self._last_persist = 0.0
        self._last_error = ""
        self._aria2_version = ""
        self._restored = False

    def set_dirs(self, incomplete: Path, complete: Path) -> None:
        self._incomplete = Path(incomplete)
        self._complete = Path(complete)
        self._incomplete.mkdir(parents=True, exist_ok=True)
        self._complete.mkdir(parents=True, exist_ok=True)

    def set_auto_resume(self, enabled: bool) -> None:
        self._auto_resume = bool(enabled)

    def set_aria2_path(self, path: str) -> None:
        text = str(path or "").strip()
        if text and text != self._aria2_path:
            self._shutdown_process()
            self._aria2_path = text

    @property
    def last_error(self) -> str:
        return self._last_error

    def _state_file(self) -> Path:
        self._state.mkdir(parents=True, exist_ok=True)
        return self._state / "jobs.json"

    def _session_file(self) -> Path:
        self._state.mkdir(parents=True, exist_ok=True)
        path = self._state / "aria2.session"
        if not path.exists():
            try:
                path.write_text("", encoding="utf-8")
            except Exception:
                pass
        return path

    def _log_file(self) -> Path:
        self._state.mkdir(parents=True, exist_ok=True)
        return self._state / "aria2.log"

    def _find_aria2c(self) -> str:
        if self._aria2_path:
            candidate = Path(self._aria2_path).expanduser()
            if candidate.is_file():
                return str(candidate)
        bin_dir = plugin_root() / "bin"
        if os.name == "nt":
            try:
                return self._provision_aria2c_windows()
            except Exception:
                legacy = bin_dir / "aria2c.exe"
                if legacy.is_file():
                    return str(legacy)
                raise
        for candidate in (bin_dir / "aria2c", bin_dir / "aria2c.exe"):
            if candidate.is_file():
                return str(candidate)
        found = shutil.which("aria2c") or shutil.which("aria2c.exe")
        if found:
            return found
        raise RuntimeError(
            "aria2c is not available. Install aria2 (aria2c) or set 'aria2_path' in Torrent plugin settings."
        )

    def _provision_aria2c_windows(self) -> str:
        target_dir = plugin_root() / "bin"
        target_dir.mkdir(parents=True, exist_ok=True)
        target = target_dir / "aria2c.exe"
        marker = target_dir / "aria2c.version"
        try:
            if target.is_file() and marker.read_text(encoding="utf-8").strip() == _ARIA2_WIN_MARKER:
                return str(target)
        except Exception:
            pass
        temp_root = Path(tempfile.mkdtemp(prefix="medeia-aria2-"))
        download_path = temp_root / "aria2c.exe"
        try:
            response = requests.get(_ARIA2_WIN_URL, timeout=120, stream=True)
            response.raise_for_status()
            digest = hashlib.sha256()
            with download_path.open("wb") as handle:
                for chunk in response.iter_content(chunk_size=262144):
                    if chunk:
                        handle.write(chunk)
                        digest.update(chunk)
            if digest.hexdigest().lower() != _ARIA2_WIN_SHA256.lower():
                raise RuntimeError("Downloaded aria2-next executable failed checksum verification.")
            try:
                if target.exists():
                    target.unlink()
            except Exception:
                pass
            shutil.copyfile(download_path, target)
            marker.write_text(_ARIA2_WIN_MARKER + "\n", encoding="utf-8")
            return str(target)
        except Exception as exc:
            raise RuntimeError(
                f"aria2-next is not installed and automatic setup failed: {exc}. "
                "Install aria2-next (aria2c) or set 'aria2_path' in Torrent plugin settings."
            ) from exc
        finally:
            try:
                shutil.rmtree(temp_root, ignore_errors=True)
            except Exception:
                pass

    def _free_port(self) -> int:
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
                sock.bind(("127.0.0.1", 0))
                return int(sock.getsockname()[1])
        except Exception:
            return 6800

    def _start_session(self) -> _Aria2Rpc:
        if self._rpc is not None and self._process is not None and self._process.poll() is None:
            return self._rpc
        aria2c = self._find_aria2c()
        self._incomplete.mkdir(parents=True, exist_ok=True)
        self._complete.mkdir(parents=True, exist_ok=True)
        port = self._free_port()
        secret = uuid.uuid4().hex
        session_file = self._session_file()
        log_file = self._log_file()
        args = [
            aria2c,
            "--enable-rpc=true",
            f"--rpc-listen-port={port}",
            "--rpc-listen-all=false",
            "--rpc-allow-origin-all=false",
            f"--rpc-secret={secret}",
            f"--dir={self._incomplete}",
            "--continue=true",
            "--file-allocation=none",
            "--max-concurrent-downloads=5",
            "--max-connection-per-server=16",
            "--split=16",
            "--min-split-size=1M",
            "--bt-max-peers=200",
            "--bt-request-peer-speed-limit=0",
            "--enable-dht=true",
            "--enable-dht6=true",
            "--bt-enable-lpd=true",
            "--enable-peer-exchange=true",
            "--listen-port=6881-6889",
            "--bt-tracker-connect-timeout=10",
            "--bt-tracker-timeout=20",
            "--seed-time=0",
            "--bt-save-metadata=true",
            "--follow-torrent=true",
            "--summary-interval=0",
            "--console-log-level=warn",
            f"--save-session={session_file}",
            "--save-session-interval=5",
            "--force-save=true",
            "--auto-file-renaming=true",
            "--allow-overwrite=false",
            f"--log={log_file}",
            "--log-level=warn",
        ]
        try:
            if session_file.is_file() and session_file.stat().st_size > 0:
                args.append(f"--input-file={session_file}")
        except Exception:
            pass
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
        try:
            process = subprocess.Popen(
                args,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                stdin=subprocess.DEVNULL,
                creationflags=creationflags,
                close_fds=True,
            )
        except Exception as exc:
            raise RuntimeError(f"Could not start aria2c: {exc}") from exc
        rpc = _Aria2Rpc(port, secret)
        deadline = time.time() + 15.0
        last_exc: Optional[Exception] = None
        while time.time() < deadline:
            if process.poll() is not None:
                break
            try:
                version = rpc.call("aria2.getVersion", timeout=2.0) or {}
                self._aria2_version = str(version.get("version") or "")
                self._process = process
                self._rpc = rpc
                self._last_error = ""
                try:
                    atexit.register(self._shutdown_process)
                except Exception:
                    pass
                return rpc
            except Exception as exc:
                last_exc = exc
                time.sleep(0.2)
        try:
            if process.poll() is None:
                process.terminate()
        except Exception:
            pass
        detail = ""
        try:
            if log_file.is_file():
                detail = log_file.read_text(encoding="utf-8", errors="ignore")[-500:]
        except Exception:
            pass
        raise RuntimeError(
            f"aria2c did not become ready: {last_exc or 'process exited'}{': ' + detail if detail else ''}"
        )

    def _shutdown_process(self) -> None:
        process = self._process
        self._process = None
        self._rpc = None
        if process is None:
            return
        try:
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=3)
                except Exception:
                    process.kill()
        except Exception:
            pass

    def shutdown(self) -> None:
        self._shutdown_process()

    def _rpc_client(self) -> _Aria2Rpc:
        if self._rpc is not None and self._process is not None and self._process.poll() is None:
            return self._rpc
        return self._start_session()

    def _rpc_call(self, method: str, params: Optional[List[Any]] = None, timeout: float = 15.0) -> Any:
        return self._rpc_client().call(method, params, timeout=timeout)

    def _all_statuses(self) -> Dict[str, Dict[str, Any]]:
        statuses: Dict[str, Dict[str, Any]] = {}
        for method, params in (
            ("aria2.tellActive", []),
            ("aria2.tellWaiting", [0, 1000]),
            ("aria2.tellStopped", [0, 1000]),
        ):
            try:
                rows = self._rpc_call(method, params, timeout=10.0) or []
            except Exception:
                continue
            if isinstance(rows, list):
                for row in rows:
                    if isinstance(row, dict) and row.get("gid"):
                        statuses[str(row["gid"])] = row
        return statuses

    def _status_for_gid(self, gid: str) -> Optional[Dict[str, Any]]:
        text = str(gid or "").strip()
        if not text:
            return None
        return self._all_statuses().get(text)

    def _persist(self) -> None:
        rows: List[Dict[str, Any]] = []
        with self._lock:
            for job_id in self._order:
                job = self._jobs.get(job_id)
                if job is None:
                    continue
                rows.append({
                    "job_id": job.job_id,
                    "gid": job.gid,
                    "gids": list(job.gids or ([job.gid] if job.gid else [])),
                    "title": job.title,
                    "magnet": job.magnet,
                    "save_path": str(job.save_path),
                    "paused": job.paused,
                    "status": job.status,
                    "progress": job.progress,
                    "total_wanted": job.total_wanted,
                    "completed_bytes": job.completed_bytes,
                    "seeds": job.seeds,
                    "leechers": job.leechers,
                    "peers": job.peers,
                    "eta": job.eta,
                    "info_hash": job.info_hash,
                    "source_kind": job.source_kind,
                    "metadata_only": job.metadata_only,
                    "custom_destination": job.custom_destination,
                    "error": job.error,
                    "created_at": job.created_at,
                    "updated_at": job.updated_at,
                })
        try:
            path = self._state_file()
            tmp = path.with_suffix(".json.tmp")
            tmp.write_text(json.dumps(rows, indent=2), encoding="utf-8")
            tmp.replace(path)
        except Exception:
            pass

    def _register_job(self, job: TorrentJob) -> None:
        try:
            from SYS import plugin_jobs

            plugin_jobs.submit(
                "torrent",
                job.title,
                job_id=job.job_id,
                pause=lambda jid=job.job_id: self.pause(jid),
                resume=lambda jid=job.job_id: self.resume(jid),
                cancel=lambda jid=job.job_id: self.remove(jid),
                snapshot=job.snapshot,
            )
        except Exception:
            pass

    def _normalize_source(self, source: str, title: str = "") -> Tuple[str, str, str, str]:
        raw = str(source or "").strip()
        if not raw:
            raise ValueError("Paste a magnet link or .torrent URL.")
        low = raw.lower()
        if low.startswith("magnet:"):
            return "magnet", _with_trackers(raw), title or _magnet_title(raw) or "torrent", _magnet_info_hash(raw)
        if re.fullmatch(r"[0-9a-fA-F]{40}|[0-9a-fA-F]{64}", raw):
            return (
                "magnet",
                _with_trackers(f"magnet:?xt=urn:btih:{raw}"),
                title or "torrent",
                raw.lower(),
            )
        parsed = urlparse(raw)
        if parsed.scheme in {"http", "https"}:
            if (parsed.path or "").lower().endswith(".torrent"):
                return "torrent_url", raw, title or (Path(parsed.path).name or "torrent"), ""
            return "uri", raw, title or (Path(parsed.path).name or parsed.netloc or "download"), ""
        candidate = Path(raw).expanduser()
        if candidate.is_file() and candidate.suffix.lower() == ".torrent":
            return "torrent_file", raw, title or candidate.stem, ""
        raise ValueError("Enter a valid magnet link, 40/64-character info hash, or .torrent URL.")

    def _add_to_aria2(self, kind: str, source: str, save_dir: Path) -> str:
        options = {"dir": str(save_dir)}
        if kind == "magnet":
            result = self._rpc_call("aria2.addUri", [[source], options])
        elif kind == "torrent_url":
            try:
                response = requests.get(source, timeout=30, headers={"User-Agent": "Medeia-Macina torrent/1.0"})
                response.raise_for_status()
                data = response.content
            except Exception as exc:
                raise RuntimeError(f"Could not fetch torrent file: {exc}") from exc
            if not data:
                raise RuntimeError("Torrent URL returned an empty file.")
            encoded = base64.b64encode(data).decode("ascii")
            result = self._rpc_call("aria2.addTorrent", [encoded, [], options])
        elif kind == "torrent_file":
            path = Path(source).expanduser()
            encoded = base64.b64encode(path.read_bytes()).decode("ascii")
            result = self._rpc_call("aria2.addTorrent", [encoded, [], options])
        else:
            result = self._rpc_call("aria2.addUri", [[source], options])
        gid = str(result or "").strip()
        if not gid:
            raise RuntimeError("aria2 did not return a download id.")
        return gid

    def _find_duplicate_job(self, magnet: str, info_hash: str = "") -> Optional[TorrentJob]:
        wanted_hash = str(info_hash or "").strip().lower()
        wanted_magnet = str(magnet or "").strip()
        with self._lock:
            jobs = [self._jobs[job_id] for job_id in self._order if job_id in self._jobs]
        for job in jobs:
            if job.status in {"removed"}:
                continue
            if wanted_hash and str(job.info_hash or "").lower() == wanted_hash:
                return job
            if wanted_magnet and str(job.magnet or "").strip() == wanted_magnet:
                return job
        return None

    def add_source(
        self,
        source: str,
        output_dir: Optional[Path] = None,
        title: str = "",
        destination_dir: Optional[str] = None,
    ) -> TorrentJob:
        custom_destination = False
        destination_text = str(destination_dir or "").strip()
        if destination_text:
            base = Path(destination_text).expanduser()
            if base.exists() and base.is_file():
                raise ValueError("Download folder must be a folder, not a file.")
            base.mkdir(parents=True, exist_ok=True)
            custom_destination = True
        else:
            base = Path(output_dir) if output_dir else self._incomplete
            base.mkdir(parents=True, exist_ok=True)
        kind, value, hint_title, info_hash = self._normalize_source(source, title)
        duplicate = self._find_duplicate_job(value, info_hash)
        if duplicate is not None:
            raise ValueError(f"Torrent is already in the list: {duplicate.title} (job {duplicate.job_id}).")
        safe_title = sanitize_filename(hint_title or "torrent") or "torrent"
        save_dir = unique_path(base / safe_title)
        try:
            if save_dir.is_file():
                save_dir.unlink()
        except Exception:
            pass
        save_dir.mkdir(parents=True, exist_ok=True)
        gid = self._add_to_aria2(kind, value, save_dir)
        with self._lock:
            self._seq += 1
            job_id = str(self._seq)
            job = TorrentJob(
                job_id=job_id,
                title=hint_title or "torrent",
                magnet=value,
                save_path=save_dir,
                gid=gid,
                gids=[gid],
                status="metadata" if kind == "magnet" else "queued",
                source_kind=kind,
                metadata_only=(kind == "magnet"),
                custom_destination=custom_destination,
                info_hash=info_hash,
            )
            self._jobs[job_id] = job
            self._order.append(job_id)
        self._persist()
        self._register_job(job)
        return job

    def add(self, magnet: str, output_dir: Path, title: str) -> TorrentJob:
        return self.add_source(magnet, output_dir, title)

    def jobs(self) -> List[TorrentJob]:
        with self._lock:
            return [self._jobs[i] for i in self._order if i in self._jobs]

    def get(self, job_id: str) -> Optional[TorrentJob]:
        with self._lock:
            return self._jobs.get(str(job_id or "").strip())

    def is_complete(self, job_id: str) -> bool:
        job = self.get(job_id)
        return bool(job and job.is_complete())

    def _status_files(self, job: TorrentJob) -> List[Dict[str, Any]]:
        status = None
        if job.gid:
            try:
                status = self._status_for_gid(job.gid)
            except Exception:
                status = None
        files = status.get("files") if isinstance(status, dict) else None
        rows: List[Dict[str, Any]] = []
        if isinstance(files, list):
            for entry in files:
                if not isinstance(entry, dict):
                    continue
                raw_path = str(entry.get("path") or "").strip()
                if not raw_path:
                    continue
                name = Path(raw_path).name or raw_path
                full = Path(raw_path)
                if not full.is_absolute():
                    full = job.save_path / raw_path
                size_int = _to_int(entry.get("length"))
                done_int = _to_int(entry.get("completedLength"))
                pct = ""
                if size_int > 0:
                    pct = f"{min(100.0, float(done_int) / float(size_int) * 100.0):.1f}%"
                rows.append({
                    "title": name,
                    "name": name,
                    "path": str(full),
                    "size_bytes": size_int,
                    "size": format_bytes(size_int),
                    "exists": full.is_file(),
                    "plugin": "torrent",
                    "table": "torrent.files",
                    "job_id": job.job_id,
                    "progress": pct,
                })
        return rows

    def list_files(self, job_id: str) -> List[Dict[str, Any]]:
        job = self.get(job_id)
        if job is None:
            return []
        rows: List[Dict[str, Any]] = []
        seen: set[str] = set()
        root = Path(job.save_path)

        def _add(rel: str, size: int, done: Optional[int] = None) -> None:
            rel_text = str(rel or "").replace("\\", "/").strip("/")
            if not rel_text:
                return
            full = (root / rel_text) if not Path(rel_text).is_absolute() else Path(rel_text)
            key = str(full)
            if key in seen:
                return
            seen.add(key)
            name = Path(rel_text).name
            size_int = int(size or 0)
            pct = ""
            if done is not None and size_int > 0:
                pct = f"{min(100.0, float(done) / float(size_int) * 100.0):.1f}%"
            elif full.is_file():
                pct = "100.0%"
            rows.append({
                "title": rel_text,
                "name": name,
                "path": str(full),
                "size_bytes": size_int,
                "size": format_bytes(size_int),
                "exists": full.is_file(),
                "plugin": "torrent",
                "table": "torrent.files",
                "job_id": job.job_id,
                "progress": pct,
            })

        if not job.is_complete():
            for row in self._status_files(job):
                key = str(row.get("path") or "")
                if key and key not in seen:
                    seen.add(key)
                    rows.append(row)
            if rows:
                return rows

        if root.is_dir():
            for path in sorted(root.rglob("*")):
                if path.is_file() and not path.name.endswith(".aria2"):
                    try:
                        rel = path.relative_to(root).as_posix()
                        _add(rel, path.stat().st_size)
                    except Exception:
                        _add(path.name, 0)
        elif root.is_file():
            _add(root.name, root.stat().st_size)
        return rows

    def _resolve_gids(self, job: TorrentJob) -> Tuple[List[str], Dict[str, Dict[str, Any]]]:
        statuses = self._all_statuses()
        gids: List[str] = []
        for gid in list(job.gids or []) + ([job.gid] if job.gid else []):
            text = str(gid or "").strip()
            if text and text not in gids:
                gids.append(text)
        changed = True
        while changed:
            changed = False
            for sid, status in statuses.items():
                if not isinstance(status, dict):
                    continue
                if sid in gids:
                    for child in status.get("followedBy") or []:
                        child_text = str(child or "").strip()
                        if child_text and child_text not in gids:
                            gids.append(child_text)
                            changed = True
                    continue
                st_dir = str(status.get("dir") or "")
                try:
                    dir_match = bool(st_dir) and Path(st_dir).resolve() == Path(job.save_path).resolve()
                except Exception:
                    dir_match = False
                hash_match = bool(job.info_hash) and str(status.get("infoHash") or "").lower() == job.info_hash.lower()
                if dir_match or hash_match:
                    gids.append(sid)
                    changed = True
        active_gid = ""
        for gid in gids:
            status = statuses.get(gid)
            if isinstance(status, dict) and str(status.get("status") or "") in {"active", "waiting", "paused"}:
                active_gid = gid
                break
        if not active_gid:
            for gid in reversed(gids):
                status = statuses.get(gid)
                if isinstance(status, dict) and str(status.get("status") or "") not in {"complete", "removed"}:
                    active_gid = gid
                    break
        if active_gid:
            job.gid = active_gid
        job.gids = gids
        return gids, statuses

    def pause(self, job_id: str) -> bool:
        job = self.get(job_id)
        if job is None or job.is_complete():
            return False
        try:
            gids, statuses = self._resolve_gids(job)
            target = job.gid
            if not target:
                return False
            status = statuses.get(target)
            if isinstance(status, dict) and str(status.get("status") or "") == "paused":
                job.paused = True
                job.status = "paused"
                return True
            self._rpc_call("aria2.pause", [target])
        except Exception:
            return False
        job.paused = True
        job.status = "paused"
        job.updated_at = time.time()
        self._persist()
        return True

    def resume(self, job_id: str) -> bool:
        job = self.get(job_id)
        if job is None or job.is_complete():
            return False
        try:
            gids, statuses = self._resolve_gids(job)
            target = job.gid
            if not target:
                return False
            self._rpc_call("aria2.unpause", [target])
        except Exception:
            return False
        job.paused = False
        job.status = "downloading"
        job.error = ""
        job.updated_at = time.time()
        self._persist()
        return True

    def _remove_gid(self, gid: str) -> None:
        text = str(gid or "").strip()
        if not text:
            return
        for method in ("aria2.forceRemove", "aria2.remove"):
            try:
                self._rpc_call(method, [text], timeout=10.0)
                break
            except Exception:
                continue
        try:
            self._rpc_call("aria2.removeDownloadResult", [text], timeout=10.0)
        except Exception:
            pass

    def remove(self, job_id: str) -> bool:
        job = self.get(job_id)
        if job is None:
            return False
        try:
            gids, _statuses = self._resolve_gids(job)
            for gid in gids:
                self._remove_gid(gid)
        except Exception:
            try:
                self._remove_gid(job.gid)
            except Exception:
                pass
        with self._lock:
            self._jobs.pop(str(job_id), None)
            self._order = [i for i in self._order if i != str(job_id)]
        self._persist()
        return True

    def clear_completed(self) -> int:
        completed = [job.job_id for job in self.jobs() if job.is_complete()]
        count = 0
        for job_id in completed:
            existed = self.get(job_id) is not None
            try:
                from SYS import plugin_jobs

                plugin_jobs.cancel(job_id)
            except Exception:
                pass
            if self.get(job_id) is not None:
                self.remove(job_id)
            if existed and self.get(job_id) is None:
                count += 1
        if count:
            self._persist()
        return count

    def _maybe_complete(self, job: TorrentJob) -> None:
        if not job.is_complete():
            return
        if job.custom_destination:
            if job.error.startswith("Could not move completed files:"):
                job.error = ""
            return
        try:
            complete_root = self._complete.resolve()
            current = Path(job.save_path).resolve()
            if current == complete_root or complete_root in current.parents:
                if job.error.startswith("Could not move completed files:"):
                    job.error = ""
                return
        except Exception:
            pass
        root = Path(job.save_path)
        if not root.exists():
            return
        dest = unique_path(self._complete / (root.name or sanitize_filename(job.title or "torrent")))
        try:
            if dest.is_file():
                dest.unlink()
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(root), str(dest))
            job.save_path = dest
            job.error = ""
            job.updated_at = time.time()
            self._persist()
        except Exception as exc:
            job.error = f"Could not move completed files: {exc}"

    def _apply_status(self, job: TorrentJob, status: Optional[Dict[str, Any]]) -> None:
        if not isinstance(status, dict):
            return
        followed = status.get("followedBy")
        if isinstance(followed, list) and followed:
            new_gid = str(followed[0] or "").strip()
            if new_gid:
                old_gid = job.gid
                if old_gid and old_gid not in job.gids:
                    job.gids.append(old_gid)
                if new_gid not in job.gids:
                    job.gids.append(new_gid)
            if new_gid and new_gid != job.gid:
                job.gid = new_gid
                try:
                    child = self._status_for_gid(new_gid)
                except Exception:
                    child = None
                if isinstance(child, dict):
                    status = child
                else:
                    job.status = "metadata"
                    job.metadata_only = True
                    return
        info = status.get("bittorrent", {})
        if not isinstance(info, dict):
            info = {}
        info_data = info.get("info") if isinstance(info.get("info"), dict) else {}
        has_torrent_info = bool(info_data)
        if has_torrent_info:
            name = str(info_data.get("name") or "").strip()
            if name:
                job.title = name
            job.metadata_only = False
            info_hash = str(info.get("infoHash") or "").strip().lower()
            if info_hash:
                job.info_hash = info_hash
        elif not job.is_complete():
            job.metadata_only = True
        aria_status = str(status.get("status") or "").strip().lower()
        total = _to_int(status.get("totalLength"))
        completed = _to_int(status.get("completedLength"))
        if total > 0:
            job.total_wanted = total
        job.completed_bytes = completed
        if total > 0:
            job.progress = max(0.0, min(1.0, float(completed) / float(total)))
        job.download_rate = _to_int(status.get("downloadSpeed"))
        job.upload_rate = _to_int(status.get("uploadSpeed"))
        job.peers = _to_int(status.get("connections"))
        seeds_raw = status.get("numSeeders")
        try:
            job.seeds = int(str(seeds_raw)) if seeds_raw not in (None, "") else 0
        except Exception:
            job.seeds = 0
        job.leechers = max(0, job.peers - job.seeds)
        eta_raw = status.get("eta")
        try:
            job.eta = int(str(eta_raw)) if eta_raw not in (None, "", "-") else 0
        except Exception:
            job.eta = 0
        if aria_status == "complete":
            if not has_torrent_info:
                job.status = "metadata"
                job.metadata_only = True
                return
            job.status = "done"
            job.progress = 1.0
            job.paused = False
            job.error = ""
            self._maybe_complete(job)
        elif aria_status == "error":
            job.status = "error"
            message = str(status.get("errorMessage") or "").strip()
            code = str(status.get("errorCode") or "").strip()
            job.error = message or (f"aria2 error {code}" if code and code != "0" else "Download failed")
            job.paused = False
        elif aria_status == "removed":
            job.status = "removed"
        elif aria_status == "paused" or job.paused:
            job.paused = True
            job.status = "paused"
        elif aria_status == "waiting":
            job.paused = False
            job.status = "queued" if has_torrent_info else "metadata"
        elif aria_status == "active":
            job.paused = False
            job.error = ""
            job.status = "downloading" if has_torrent_info else "metadata"
        job.updated_at = time.time()

    def _poll(self) -> None:
        statuses = self._all_statuses()
        with self._lock:
            jobs = list(self._jobs.values())
        for job in jobs:
            if job.is_complete():
                try:
                    self._maybe_complete(job)
                except Exception:
                    pass
                continue
            status = statuses.get(job.gid)
            if status is None:
                continue
            try:
                self._apply_status(job, status)
            except Exception as exc:
                job.error = str(exc)
        now = time.monotonic()
        if now - self._last_persist >= 2.5:
            self._last_persist = now
            self._persist()

    def _loop(self) -> None:
        while not self._stop.wait(0.8):
            try:
                self._poll()
            except Exception as exc:
                self._last_error = str(exc)

    def _find_existing_gid(self, job: TorrentJob, statuses: Dict[str, Dict[str, Any]]) -> Tuple[str, Optional[Dict[str, Any]]]:
        candidates: List[Tuple[int, str, Dict[str, Any]]] = []
        for sid, status in statuses.items():
            if job.gid and sid == job.gid:
                candidates.append((0, sid, status))
                continue
            st_dir = str(status.get("dir") or "")
            try:
                if st_dir and Path(st_dir).resolve() == job.save_path.resolve():
                    candidates.append((1, sid, status))
                    continue
            except Exception:
                pass
            if job.info_hash and str(status.get("infoHash") or "").lower() == job.info_hash.lower():
                candidates.append((2, sid, status))
        if not candidates:
            return "", None
        candidates.sort(key=lambda item: item[0])
        _, gid, status = candidates[0]
        return gid, status

    def _restore(self) -> None:
        if self._restored:
            return
        self._restored = True
        path = self._state_file()
        if not path.is_file():
            return
        try:
            rows = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            return
        if not isinstance(rows, list):
            return
        max_id = 0
        try:
            statuses = self._all_statuses()
        except Exception:
            statuses = {}
        for row in rows:
            if not isinstance(row, dict):
                continue
            job_id = str(row.get("job_id") or "").strip()
            magnet = str(row.get("magnet") or "").strip()
            if not job_id or not magnet:
                continue
            save_text = str(row.get("save_path") or "").strip()
            save_path = Path(save_text) if save_text else self._incomplete / sanitize_filename(str(row.get("title") or "torrent"))
            status = str(row.get("status") or "queued")
            job = TorrentJob(
                job_id=job_id,
                title=str(row.get("title") or "torrent").strip() or "torrent",
                magnet=magnet,
                save_path=save_path,
                gid=str(row.get("gid") or ""),
                gids=[str(g) for g in (row.get("gids") or []) if str(g or "").strip()],
                paused=bool(row.get("paused")),
                status=status,
                progress=float(row.get("progress") or 0),
                total_wanted=int(row.get("total_wanted") or 0),
                completed_bytes=int(row.get("completed_bytes") or 0),
                seeds=int(row.get("seeds") or 0),
                leechers=int(row.get("leechers") or 0),
                peers=int(row.get("peers") or 0),
                eta=int(row.get("eta") or 0),
                info_hash=str(row.get("info_hash") or ""),
                source_kind=str(row.get("source_kind") or "magnet"),
                metadata_only=bool(row.get("metadata_only")),
                custom_destination=bool(row.get("custom_destination")),
                error=str(row.get("error") or ""),
                created_at=float(row.get("created_at") or time.time()),
                updated_at=float(row.get("updated_at") or time.time()),
            )
            if job.is_complete():
                job.status = "done"
                job.progress = 1.0
                job.paused = False
            else:
                try:
                    gid, existing = self._find_existing_gid(job, statuses)
                    if gid and existing is not None:
                        job.gid = gid
                        self._apply_status(job, existing)
                    else:
                        kind, value, hint, info_hash = self._normalize_source(magnet, job.title)
                        job.magnet = value
                        job.info_hash = job.info_hash or info_hash
                        job.save_path.mkdir(parents=True, exist_ok=True)
                        gid = self._add_to_aria2(kind, value, job.save_path)
                        job.gid = gid
                        if job.paused or not self._auto_resume:
                            try:
                                self._rpc_call("aria2.pause", [gid])
                            except Exception:
                                pass
                            job.paused = True
                            job.status = "paused"
                        else:
                            job.status = "queued"
                except Exception as exc:
                    job.error = str(exc)
                    job.status = "error"
            with self._lock:
                self._jobs[job_id] = job
                if job_id not in self._order:
                    self._order.append(job_id)
            self._register_job(job)
            try:
                max_id = max(max_id, int(job_id))
            except Exception:
                pass
        self._seq = max(self._seq, max_id)

    def _configure_from_config(self) -> None:
        try:
            from SYS.config import load_config
            from SYS.utils import coerce_bool

            cfg = load_config() or {}
            torrent_cfg = ((cfg.get("plugin") or {}).get("torrent") or {})
            if isinstance(torrent_cfg.get("default"), dict):
                torrent_cfg = torrent_cfg.get("default") or torrent_cfg
            if not isinstance(torrent_cfg, dict):
                torrent_cfg = {}
            self._auto_resume = coerce_bool(torrent_cfg.get("auto_resume"), False)
            path = str(torrent_cfg.get("aria2_path") or "").strip()
            if path:
                self._aria2_path = path
            inc = str(torrent_cfg.get("incomplete_dir") or "").strip()
            com = str(torrent_cfg.get("complete_dir") or "").strip()
            if inc or com:
                self.set_dirs(
                    Path(inc).expanduser() if inc else self._incomplete,
                    Path(com).expanduser() if com else self._complete,
                )
        except Exception:
            pass

    def ensure(self) -> None:
        self._configure_from_config()
        try:
            self._rpc_client()
            if not self._restored:
                self._restore()
            if self._thread is None or not self._thread.is_alive():
                self._stop.clear()
                self._thread = threading.Thread(target=self._loop, name="torrent-aria2-engine", daemon=True)
                self._thread.start()
        except Exception as exc:
            self._last_error = str(exc)

    def require_ready(self) -> None:
        self.ensure()
        if self._rpc is None or (self._process is not None and self._process.poll() is not None):
            raise RuntimeError(self._last_error or "aria2 is unavailable.")

    def backend_info(self) -> Dict[str, Any]:
        return {
            "engine": "aria2-next",
            "version": self._aria2_version,
            "running": bool(self._process is not None and self._process.poll() is None),
            "path": self._aria2_path,
            "error": self._last_error,
            "incomplete_dir": str(self._incomplete),
            "complete_dir": str(self._complete),
        }


_ENGINE: Optional[TorrentEngine] = None


def get_engine() -> TorrentEngine:
    global _ENGINE
    if _ENGINE is None:
        _ENGINE = TorrentEngine()
    _ENGINE.ensure()
    return _ENGINE
