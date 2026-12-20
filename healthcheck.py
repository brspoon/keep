"""Shell-free Docker health check for Keep's web and digest containers."""

import http.client
import os
from pathlib import Path
import sys
import time


def is_worker(proc=Path("/proc")):
    # Docker's --init can put the worker below PID 1. Match whole arguments
    # in the container's PID namespace, never a heartbeat on the shared volume.
    for cmdline in proc.glob("[0-9]*/cmdline"):
        try:
            args = cmdline.read_bytes().split(b"\0")
        except (FileNotFoundError, ProcessLookupError, PermissionError):
            continue
        if b"--digest-worker" in args and any(os.path.basename(arg) == b"app.py" for arg in args):
            return True
    return False


def worker_healthy():
    database = Path(os.environ.get("KEEP_DB_PATH", "/app/data/keep.sqlite3"))
    heartbeat = Path(os.environ.get(
        "DIGEST_WORKER_HEARTBEAT_PATH", database.absolute().parent / "digest-worker.heartbeat"
    ))
    return heartbeat.is_file() and time.time() - heartbeat.stat().st_mtime < 300


def web_healthy():
    connection = http.client.HTTPConnection("127.0.0.1", 5000, timeout=4)
    try:
        connection.request("GET", "/health")
        return connection.getresponse().status == 200
    finally:
        connection.close()


def main():
    try:
        if is_worker():
            return 0 if worker_healthy() else "Digest heartbeat missing or stale"
        return 0 if web_healthy() else "Web health endpoint did not return 200"
    except (OSError, http.client.HTTPException) as error:
        return f"Health check failed: {type(error).__name__}"


if __name__ == "__main__":
    sys.exit(main())
