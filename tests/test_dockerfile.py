"""The API image's start command: uvicorn's access log prints the path and
query string, which can carry a handle, so it stays off."""

import json
from pathlib import Path

DOCKERFILE = Path(__file__).resolve().parent.parent / "Dockerfile"


def test_uvicorn_runs_without_its_access_log():
    cmd = [line for line in DOCKERFILE.read_text().splitlines() if line.startswith("CMD ")]
    assert len(cmd) == 1
    args = json.loads(cmd[0].removeprefix("CMD "))
    assert args[0] == "uvicorn"
    assert "--no-access-log" in args
