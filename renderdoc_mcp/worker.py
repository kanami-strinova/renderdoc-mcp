"""Serialize all GPU work in a single isolated qrenderdoc process."""

import json
import os
import shutil
import subprocess
import tempfile
import threading
import time
from pathlib import Path


def find_qrenderdoc(executable=None):
    if not executable:
        executable = shutil.which("qrenderdoc")
    if not executable and os.name == "nt":
        executable = (
            Path(os.environ.get("ProgramFiles", "C:/Program Files")) / "RenderDoc/qrenderdoc.exe"
        )
    if not executable or not Path(executable).is_file():
        raise ValueError("Cannot find qrenderdoc. Specify --qrenderdoc /full/path/to/qrenderdoc")
    return Path(executable).resolve()


class Worker:
    demo = False

    def __init__(self, path, executable=None, timeout=90):
        self.path = Path(path).resolve()
        if self.path.suffix.lower() != ".rdc" or not self.path.is_file():
            raise ValueError("Select an existing .rdc file.")
        self.executable = find_qrenderdoc(executable)
        self.timeout = timeout
        self.lock = threading.Lock()
        self.process = None
        self.temp = None

    def _start(self):
        self.temp = tempfile.TemporaryDirectory(prefix="renderdoc-mcp-")
        self.directory = Path(self.temp.name)
        heartbeat = self.directory / "heartbeat"
        heartbeat.touch()
        self.done = threading.Event()
        env = dict(os.environ, RDMCP_CAPTURE=str(self.path), RDMCP_SCRATCH=str(self.directory))
        startup = None
        if os.name == "nt":
            startup = subprocess.STARTUPINFO()
            startup.dwFlags |= subprocess.STARTF_USESHOWWINDOW
            startup.wShowWindow = subprocess.SW_HIDE
        # The subprocess sees no MCP traffic. Its own log output cannot corrupt stdout.
        self.process = subprocess.Popen(
            [str(self.executable), "--python", str(Path(__file__).with_name("replay.py").resolve())],
            cwd=self.executable.parent,
            env=env,
            startupinfo=startup,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )

        def keep_alive():
            while not self.done.wait(30):
                heartbeat.touch()

        self.thread = threading.Thread(target=keep_alive, daemon=True)
        self.thread.start()

    def _stop(self):
        if self.process is not None:
            self.done.set()
            self.thread.join()
            # The worker also treats a missing directory as EOF. Release scratch
            # data before waiting, since clients can terminate the server soon
            # after closing stdin, while RenderDoc is still shutting down.
            (self.directory / "stop").touch()
            try:
                self.temp.cleanup()
                self.temp = None
            except PermissionError:
                pass  # Windows can hold a file briefly. Retry after process exit.
            try:
                self.process.wait(timeout=3)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait()
            self.process = None
        if self.temp is not None:
            self.temp.cleanup()
            self.temp = None

    def close(self):
        with self.lock:
            self._stop()

    def _exchange(self, method, arguments):
        if self.process is None or self.process.poll() is not None:
            self._stop()
            self._start()
        temporary = self.directory / "request.tmp"
        temporary.write_text(json.dumps({"method": method, "arguments": arguments}), encoding="utf8")
        temporary.replace(self.directory / "request.json")
        response = self.directory / "result.json"
        deadline = time.monotonic() + self.timeout
        while not response.exists():
            if self.process.poll() is not None and not response.exists():
                raise RuntimeError(
                    f"qrenderdoc exited with code {self.process.returncode}. "
                    "Check RenderDoc's diagnostic log."
                )
            if time.monotonic() > deadline:
                raise TimeoutError(
                    "qrenderdoc timed out. Launch it interactively once to handle "
                    "first-run prompts and verify local replay, or raise --timeout."
                )
            time.sleep(0.02)
        data = json.loads(response.read_text(encoding="utf8"))
        response.unlink()
        return data

    def read(self, method, **arguments):
        with self.lock:
            try:
                data = self._exchange(method, arguments)
            except BaseException:
                self._stop()
                raise
            if "error" in data:
                raise ValueError(data["error"])
            return data["result"]
