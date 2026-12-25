"""The server as its own process, the way the container runs it."""

import json
import os
import socket
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def start(data_dir):
    with socket.create_server(("127.0.0.1", 0)) as free:
        port = free.getsockname()[1]
    environment = {**os.environ, "DATA_DIR": str(data_dir), "HTTP_PORT": str(port), "TLS_PORT": "0",
                   "FAKE_IP": "127.0.0.1", "CONFIG_FILE": str(data_dir / "config.json")}
    process = subprocess.Popen([sys.executable, "-m", "fakecloud"], cwd=ROOT, env=environment,
                               stdout=subprocess.DEVNULL)
    deadline = time.monotonic() + 10
    while True:
        try:
            socket.create_connection(("127.0.0.1", port), timeout=1).close()
            return process, f"http://127.0.0.1:{port}"
        except OSError:
            assert process.poll() is None and time.monotonic() < deadline, "the server did not start"
            time.sleep(0.02)


def test_shutdown_always_saves_the_state(tmp_path):
    # several times: a signal that hit a busy moment used to be missed
    for _ in range(10):
        process, address = start(tmp_path)
        try:
            urllib.request.urlopen(address + "/clean/dev/sync", b"version=1.8.9", timeout=5).close()
            (tmp_path / "state.json").unlink()
            socket.create_connection(("127.0.0.1", int(address.rpartition(":")[2]))).close()
            process.terminate()
            assert process.wait(5) == 0
        finally:
            process.kill()
        assert json.loads((tmp_path / "state.json").read_text())["version"] == "1.8.9"
