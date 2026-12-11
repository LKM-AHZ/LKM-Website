"""Supervise the backup loop and expose only its numeric status on port 9790."""

from __future__ import annotations

import os
import signal
import subprocess
import threading
from contextlib import ExitStack
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from backup_state import disk_metrics, metrics, state_path


class Handler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        if self.path != "/metrics":
            self.send_error(404)
            return
        content = (
            metrics(state_path()) + disk_metrics(Path("/home/postgres/pgdata/data"))
        ).encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/plain; version=0.0.4; charset=utf-8")
        self.send_header("Content-Length", str(len(content)))
        self.end_headers()
        self.wfile.write(content)

    def log_message(self, _format: str, *_args: object) -> None:
        pass


def stop_worker(worker: subprocess.Popen, *, grace: float = 90) -> int:
    """Signal the whole backup process group, then bound its shutdown time."""
    result = worker.poll()
    if result is not None:
        return result

    def send(signum: int) -> None:
        try:
            os.killpg(worker.pid, signum)
        except ProcessLookupError:
            pass

    send(signal.SIGTERM)
    try:
        return worker.wait(timeout=grace)
    except subprocess.TimeoutExpired:
        send(signal.SIGKILL)
        return worker.wait(timeout=5)


def main() -> None:
    stopping = threading.Event()

    def stop(_signum: int, _frame: object) -> None:
        # Signal handlers do not wait or manipulate a half-created subprocess.
        stopping.set()

    server = ThreadingHTTPServer(("0.0.0.0", 9790), Handler)
    with ExitStack() as cleanup:
        cleanup.callback(server.server_close)
        for signum in (signal.SIGTERM, signal.SIGINT):
            previous = signal.signal(signum, stop)
            cleanup.callback(signal.signal, signum, previous)
        worker = subprocess.Popen(
            ["bash", str(Path(__file__).with_name("backup.sh"))], start_new_session=True
        )
        # Also covers exporter thread startup failure and unexpected wait errors.
        cleanup.callback(stop_worker, worker)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        cleanup.callback(server.shutdown)
        while not stopping.is_set():
            try:
                result = worker.wait(timeout=0.5)
                break
            except subprocess.TimeoutExpired:
                pass
        else:
            result = stop_worker(worker)
    raise SystemExit(result)


if __name__ == "__main__":
    main()
