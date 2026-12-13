"""Exercise the packaged local adapter with real CRI traffic in a disposable job."""

import http.client
import json
import os
from pathlib import Path
import secrets
import signal
import subprocess
import sys
import time

import runtime_probe


def exercise(directory):
    # The runner's temporary root contains its own crictl and isolated socket.
    client = directory / "bin"
    client.mkdir()
    wrapper = client / "crictl"
    wrapper.write_text(
        '#!/bin/sh\nexec sudo "$COLD_DIR/crictl" --runtime-endpoint "unix://$COLD_DIR/cri.sock" --timeout 600s "$@"\n'
    )
    wrapper.chmod(0o700)
    token = secrets.token_hex(32)
    env = dict(
        os.environ,
        STORAGE_PROBE_AUTH=token,
        COLD_DIR=str(directory),
        PATH=str(client) + os.pathsep + os.environ["PATH"],
    )
    server = subprocess.Popen(
        [
            sys.executable,
            "operations/interfaces/storagectl.py",
            "images",
            "serve",
            "--target",
            "isolated",
        ],
        env=env,
    )
    try:
        req = runtime_probe.challenge("isolated", os.environ["GITHUB_SHA"])
        for _ in range(50):
            if server.poll() is not None:
                raise RuntimeError("adapter exited")
            try:
                connection = http.client.HTTPConnection("127.0.0.1", 9270, timeout=900)
                connection.connect()
                break
            except ConnectionRefusedError:
                time.sleep(0.1)
        else:
            raise RuntimeError("adapter unavailable")
        connection.request(
            "POST",
            "/v1/storage/images/pull",
            json.dumps(req),
            {"Authorization": "Bearer " + token},
        )
        response = connection.getresponse()
        if response.status != 200:
            raise RuntimeError("probe request rejected")
        result = runtime_probe.check(json.loads(response.read()), req)
        if set(result.values()) != {"passed"}:
            raise RuntimeError("live adapter failed")
        print("Fresh CRI challenge verified", len(result))
    finally:
        server.send_signal(signal.SIGTERM)
        server.wait(timeout=10)


if __name__ == "__main__":
    exercise(Path(sys.argv[1]))
