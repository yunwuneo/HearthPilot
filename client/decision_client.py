"""Exchange one JSON object per line with an external decision provider."""

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
from pathlib import Path


def _resolve_executable(exe, platform=None, cwd=None):
    """Resolve provider executables relative to their working directory."""
    plat = platform or sys.platform
    normalized = exe.replace("\\", "/")
    name = normalized.rsplit("/", 1)[-1].lower()
    if re.fullmatch(r"python(?:\d+(?:\.\d+)*)?(?:\.exe)?", name):
        candidate = Path(exe if plat == "win32" else normalized)
        if cwd is not None:
            candidate = Path(cwd) / candidate
        # Preserve a venv's Python symlink so Python can locate pyvenv.cfg.
        return os.path.abspath(candidate) if candidate.is_file() else sys.executable
    if cwd is not None and "/" in normalized:
        candidate = Path(cwd) / (exe if plat == "win32" else normalized)
        # A Windows dotnet shim should still resolve to native dotnet on Unix.
        if candidate.is_file() and (plat == "win32" or name != "dotnet.exe"):
            return str(candidate.resolve())
    if plat == "win32":
        if Path(exe).exists():
            return exe
        if name in ("dotnet", "dotnet.exe") or normalized.startswith("%") or "/" in normalized:
            roots = [Path.home() / ".dotnet"]
            if root := os.environ.get("DOTNET_ROOT"):
                roots.insert(0, Path(root))
            for root in roots:
                candidate = root / "dotnet.exe"
                if candidate.exists():
                    return str(candidate)
            found = shutil.which("dotnet")
            if found:
                return str(found)
        return exe
    if name == "dotnet.exe" or (name == "dotnet" and not Path(normalized).exists()):
        found = shutil.which("dotnet")
        if found:
            return found
        for candidate in (
            Path("/usr/local/share/dotnet/dotnet"),
            Path("/opt/homebrew/bin/dotnet"),
            Path("/opt/homebrew/opt/dotnet/libexec/dotnet"),
            Path.home() / ".dotnet" / "dotnet",
        ):
            if candidate.exists():
                return str(candidate)
        return "dotnet"
    return normalized


def extract_winrate(resp):
    resp = resp or {}
    return {
        "winProb": resp.get("winProb"),
        "neuralWinProb": resp.get("neuralWinProb"),
        "logit": resp.get("logit") if "logit" in resp else resp.get("neuralLogit"),
        "source": resp.get("source") or resp.get("type"),
        "candidates": [
            {
                "step": c.get("step"),
                "score": c.get("score"),
                "delta": c.get("delta"),
                "winProb": c.get("winProb"),
                "winrateDelta": c.get("winrateDelta"),
            }
            for c in (resp.get("candidates") or [])
        ],
    }


class DecisionClient:
    _STOP_TIMEOUT = 3

    def __init__(self, config, app_dir):
        self.model = config["model"]
        cwd_raw = os.path.expandvars(config["backend_cwd"])
        if sys.platform != "win32":
            cwd_raw = cwd_raw.replace("\\", "/")
        self.cwd = (app_dir / cwd_raw).resolve()
        args = config["backend_command"]
        if not isinstance(args, list) or not all(isinstance(arg, str) for arg in args):
            raise ValueError("backend_command must be an array of strings")
        self.command = []
        for idx, arg in enumerate(args):
            for key in ("decks", "model", "blend", "floor", "wild_overlay", "hsdata_dir", "llm_model"):
                if key in config and config[key] is not None:
                    arg = arg.replace("{" + key + "}", str(config[key]))
            expanded = os.path.expandvars(arg)
            if idx == 0:
                expanded = _resolve_executable(expanded, cwd=self.cwd)
            self.command.append(expanded)
        self.ready_info = {}
        self.proc = None
        self.lock = threading.Lock()
        self._process_lock = threading.Lock()
        self._write_lock = threading.Lock()
        self._stop_lock = threading.Lock()
        self._stream_lock = threading.Lock()
        self._stopping = threading.Event()
        self._pending_requests = {}
        self._active_req_id = None
        self._internal_seq = 0
        self._reader_thread = None
        self.stderr = None

    @property
    def supports_winrate(self):
        return bool(self.ready_info.get("supportsWinrate"))

    @property
    def supports_streaming(self):
        return bool(self.ready_info.get("supportsStreaming"))

    @property
    def supports_cancel(self):
        return bool(self.ready_info.get("supportsCancel") or self.ready_info.get("supportsStreaming"))

    def advise(self, payload):
        return self.request({**payload, "type": "advise"})

    def choose(self, payload):
        return self.request({**payload, "type": "choose"})

    def mulligan(self, payload):
        return self.request({**payload, "type": "mulligan"})

    def predict_winrate(self, payload):
        return self.request({**payload, "type": "winrate"})

    def start(self):
        with self.lock:
            self._start()

    def _start(self):
        self._close_process()
        self.ready_info = {}
        if not self.command:
            raise RuntimeError("backend_command is missing from config.json")
        self.stderr = tempfile.TemporaryFile(mode="w+b")
        try:
            with self._process_lock:
                if self._stopping.is_set():
                    raise RuntimeError("Decision provider is stopping")
                child_env = os.environ.copy()
                child_env.setdefault("PYTHONUTF8", "1")
                child_env.setdefault("PYTHONIOENCODING", "utf-8")
                self.proc = subprocess.Popen(
                    self.command, cwd=self.cwd, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                    stderr=self.stderr, text=True, encoding="utf-8", bufsize=1,
                    env=child_env,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
            line = self.proc.stdout.readline()
            if not line:
                self.stderr.seek(0, os.SEEK_END)
                self.stderr.seek(max(0, self.stderr.tell() - 4096))
                message = self.stderr.read().decode("utf-8", errors="replace")
                raise RuntimeError(f"Decision provider did not start: {message.strip()}")
            info = json.loads(line)
            if not isinstance(info, dict) or info.get("status") != "ready":
                raise RuntimeError("Decision provider did not send its ready message")
            self.ready_info = info
            if self.supports_streaming:
                self._reader_thread = threading.Thread(
                    target=self._reader_loop, args=(self.proc,), daemon=True
                )
                self._reader_thread.start()
        except Exception:
            self._close_process()
            raise

    def _reader_loop(self, proc):
        while True:
            try:
                line = proc.stdout.readline()
            except (OSError, ValueError):
                line = ""
            if not line:
                break
            try:
                resp = json.loads(line)
            except ValueError:
                continue
            if isinstance(resp, dict):
                self._dispatch_stream_response(resp)
        pending = []
        with self._stream_lock:
            if self.proc is proc:
                pending = list(self._pending_requests.values())
                self._pending_requests.clear()
                self._active_req_id = None
        for entry in pending:
            entry["error"] = RuntimeError("Decision provider exited without a response")
            entry["done"].set()

    def _dispatch_stream_response(self, resp):
        req_id = resp.get("reqId")
        callback = None
        with self._stream_lock:
            if req_id is None and len(self._pending_requests) == 1:
                req_id = next(iter(self._pending_requests))
            entry = self._pending_requests.get(req_id)
            if entry is None:
                return
            if resp.get("type") == "cancelled" or resp.get("cancelled"):
                self._pending_requests.pop(req_id, None)
                if self._active_req_id == req_id:
                    self._active_req_id = None
                entry["done"].set()
                return
            phase = resp.get("phase")
            if "final" in resp:
                is_final = bool(resp["final"])
            elif phase == "local_fast":
                is_final = False
            else:
                is_final = True
            entry["result"] = resp
            callback = entry["on_update"]
            if is_final:
                self._pending_requests.pop(req_id, None)
                if self._active_req_id == req_id:
                    self._active_req_id = None
        if callback is not None:
            try:
                callback(resp)
            except Exception:
                pass
        if is_final:
            entry["done"].set()

    def _write_json_line_locked(self, payload):
        if self._stopping.is_set() or self.proc is None or self.proc.poll() is not None:
            raise RuntimeError("Decision provider is stopping")
        self.proc.stdin.write(json.dumps(payload, ensure_ascii=False) + "\n")
        self.proc.stdin.flush()

    def _write_json_line(self, payload):
        with self._write_lock:
            self._write_json_line_locked(payload)

    def cancel(self, req_id):
        if req_id is None:
            return False
        if not self.supports_cancel:
            with self._stream_lock:
                entry = self._pending_requests.pop(req_id, None)
                if self._active_req_id == req_id:
                    self._active_req_id = None
            if entry is not None:
                entry["done"].set()
            return entry is not None
        with self._write_lock:
            with self._stream_lock:
                entry = self._pending_requests.pop(req_id, None)
                if self._active_req_id == req_id:
                    self._active_req_id = None
            if entry is not None:
                entry["done"].set()
            proc = self.proc
            if not self._stopping.is_set() and proc is not None and proc.poll() is None:
                try:
                    proc.stdin.write(json.dumps({"type": "cancel", "reqId": req_id}, ensure_ascii=False) + "\n")
                    proc.stdin.flush()
                except (OSError, ValueError):
                    return False
        return True

    def _send_staged(self, payload, req_id, on_update=None, *, preempt=True):
        with self.lock:
            if self.proc is None or self.proc.poll() is not None:
                self._start()
        if not self.supports_streaming:
            resp = self.request(payload)
            if on_update is not None:
                on_update(resp)
            done = threading.Event()
            done.set()
            return {"on_update": on_update, "done": done, "result": resp, "error": None}
        prev_id = None
        entry = {"on_update": on_update, "done": threading.Event(), "result": None, "error": None}
        with self._write_lock:
            if self._stopping.is_set() or self.proc is None or self.proc.poll() is not None:
                entry["error"] = RuntimeError("Decision provider is stopping")
                entry["done"].set()
                raise entry["error"]
            with self._stream_lock:
                if preempt and self._active_req_id is not None and self._active_req_id != req_id:
                    prev_id = self._active_req_id
                    old_entry = self._pending_requests.pop(prev_id, None)
                    if old_entry is not None:
                        old_entry["done"].set()
                self._pending_requests[req_id] = entry
                if preempt:
                    self._active_req_id = req_id
            if prev_id is not None and self.supports_cancel:
                try:
                    self._write_json_line_locked({"type": "cancel", "reqId": prev_id})
                except (OSError, ValueError, RuntimeError):
                    pass
            try:
                self._write_json_line_locked({**payload, "reqId": req_id})
            except Exception as exc:
                with self._stream_lock:
                    self._pending_requests.pop(req_id, None)
                    if self._active_req_id == req_id:
                        self._active_req_id = None
                entry["error"] = exc
                entry["done"].set()
                raise
        return entry

    def request_staged(self, payload, req_id, on_update=None):
        entry = self._send_staged(payload, req_id, on_update=on_update, preempt=True)
        return entry["done"]

    def request(self, payload):
        with self.lock:
            if self.proc is None or self.proc.poll() is not None:
                self._start()
            if not self.supports_streaming:
                with self._write_lock:
                    if self._stopping.is_set():
                        raise RuntimeError("Decision provider is stopping")
                    self.proc.stdin.write(json.dumps(payload, ensure_ascii=False) + "\n")
                    self.proc.stdin.flush()
                line = self.proc.stdout.readline()
                if not line:
                    raise RuntimeError("Decision provider exited without a response")
                return json.loads(line)
        req_id = payload.get("reqId")
        if req_id is None:
            with self._stream_lock:
                self._internal_seq += 1
                req_id = f"_sync_{self._internal_seq}"
        entry = self._send_staged(payload, req_id, on_update=None, preempt=False)
        entry["done"].wait()
        if entry["error"] is not None:
            raise entry["error"]
        if entry["result"] is None:
            raise RuntimeError("Decision provider exited without a response")
        return entry["result"]

    def stop(self):
        with self._stop_lock:
            with self._process_lock:
                self._stopping.set()
                proc = self.proc
            try:
                # Closing stdin and, if needed, killing the process must happen
                # before taking the request lock: readline may be waiting on us.
                if proc is not None and proc.poll() is None:
                    if self._write_lock.acquire(timeout=self._STOP_TIMEOUT):
                        try:
                            proc.stdin.close()
                        except OSError:
                            pass
                        finally:
                            self._write_lock.release()
                        try:
                            proc.wait(timeout=self._STOP_TIMEOUT)
                        except subprocess.TimeoutExpired:
                            pass
                    if proc.poll() is None:
                        proc.kill()
                with self.lock:
                    self._close_process()
            finally:
                self._stopping.clear()

    def _close_process(self):
        with self._stream_lock:
            pending = list(self._pending_requests.values())
            self._pending_requests.clear()
            self._active_req_id = None
        for entry in pending:
            if entry["error"] is None and entry["result"] is None:
                entry["error"] = RuntimeError("Decision provider exited without a response")
            entry["done"].set()
        reader = self._reader_thread
        self._reader_thread = None
        if self.proc is not None:
            if self.proc.poll() is None:
                self.proc.kill()
            self.proc.wait()
            self.proc.stdin.close()
            self.proc.stdout.close()
            self.proc = None
        if reader is not None and reader is not threading.current_thread():
            reader.join(timeout=1.0)
        if self.stderr is not None:
            self.stderr.close()
            self.stderr = None
