"""A backup taken from a real Qdrant, and restored into another (#93, D23).

The image is ``qdrant-run.sh``'s own pin, so an upgrade that changes the
snapshot API, the archive or ``--storage-snapshot`` fails here first. The
bucket is ``backup_world.py``'s. Both Qdrants are throwaways on loopback, with
a memory cap and no mount of the host's store.

Docker is reached as ``collector.py`` reaches it, and with none the tests
skip, except in CI and on co-index.
"""

import json
import random
import subprocess
import time
import urllib.error
import urllib.request
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import pytest
from backup_world import DEPLOY, QDRANT_KEY, Host, World, make_rsa, serving
from collector import docker, docker_run_words

IMAGE = next(w for w in docker_run_words(DEPLOY / "qdrant-run.sh") if w.startswith("qdrant/"))
SIZES = {"codebase_big": 60, "codebase_small": 7, "context_a": 12, "a_symgraph_meta": 0}


def ask(url: str, method: str, path: str, body: dict | None = None) -> dict:
    request = urllib.request.Request(
        url + path,
        method=method,
        data=None if body is None else json.dumps(body).encode(),
        headers={"api-key": QDRANT_KEY, "Content-Type": "application/json"},
    )
    with urllib.request.urlopen(request, timeout=30) as answer:
        return json.loads(answer.read())


@contextmanager
def qdrant(*options: str, args: tuple[str, ...] = ()) -> Iterator[tuple[str, str]]:
    """A throwaway Qdrant's URL and container name."""
    cmd, name = docker(), f"qdrant-test-{uuid.uuid4().hex[:8]}"
    run = [*cmd, "run", "-d", "--name", name, "--memory", "512m", "-p", "127.0.0.1::6333"]
    run += ["-e", "QDRANT__TELEMETRY_DISABLED=true", *options, IMAGE, *args]
    subprocess.run(run, check=True, capture_output=True, text=True)
    try:
        port = subprocess.run(
            [*cmd, "port", name, "6333"], check=True, capture_output=True, text=True
        ).stdout.rsplit(":", 1)[1]
        url = f"http://127.0.0.1:{int(port)}"
        deadline = time.monotonic() + 40
        while True:
            try:
                urllib.request.urlopen(url + "/readyz", timeout=1).close()
                break
            except (OSError, urllib.error.URLError):
                if time.monotonic() > deadline:
                    logs = subprocess.run([*cmd, "logs", name], capture_output=True, text=True)
                    pytest.fail(f"Qdrant never became ready: {logs.stdout[-2000:]}")
                time.sleep(0.1)
        yield url, name
    finally:
        subprocess.run([*cmd, "rm", "-f", name], capture_output=True)


def fill(url: str) -> None:
    """Collections shaped as SocratiCode's: a named dense vector and a sparse one."""
    rng = random.Random(93)
    for name, size in SIZES.items():
        vectors = {"dense": {"size": 32, "distance": "Cosine"}}
        ask(
            url, "PUT", f"/collections/{name}", {"vectors": vectors, "sparse_vectors": {"bm25": {}}}
        )
        points = [
            {
                "id": i + 1,
                "vector": {
                    "dense": [rng.uniform(-1, 1) for _ in range(32)],
                    "bm25": {"indices": [i, i + 9], "values": [1.0, 0.5]},
                },
                "payload": {"relativePath": f"src/{i}.py"},
            }
            for i in range(size)
        ]
        if points:
            ask(url, "PUT", f"/collections/{name}/points?wait=true", {"points": points})


def test_a_backup_restores_into_a_second_qdrant(tmp_path: Path) -> None:
    world = World()
    with serving(world) as fake:
        host = Host(tmp_path, fake, make_rsa(tmp_path)[0])
        with qdrant("-e", f"QDRANT__SERVICE__API_KEY={QDRANT_KEY}") as (url, name):
            fill(url)
            host.constants["QDRANT"] = url
            ran, finished, out = host.cycle()
            assert (ran, finished) == (0, 0), out
            assert ask(url, "GET", "/snapshots")["result"] == []
            left = subprocess.run(
                [*docker(), "exec", name, "find", "/qdrant/snapshots", "-name", "*.snapshot"],
                check=True,
                capture_output=True,
                text=True,
            )
            assert left.stdout == ""
        [found] = world.objects.values()
        assert json.loads(found["metadata"]["counts"]) == SIZES
        assert IMAGE.split("@")[0].endswith(f":v{found['metadata']['qdrant_version']}")

        copy = tmp_path / "restore.snapshot"
        rc, out = host.call("fetch", found["name"], str(copy), unit=False)
        assert rc == 0, out
        counts = f"{copy}.counts"
        # The runbook's restore: deploy/README.md, "Backup".
        restore = ("./entrypoint.sh", "--storage-snapshot", "/snap/full.snapshot")
        with qdrant("-v", f"{copy}:/snap/full.snapshot:ro", args=restore) as (url, _):
            rc, out = host.call("verify", url, counts, unit=False)
            assert rc == 0, out
            assert "4 collections, 79 points" in out and "codebase_big" in out

            ask(url, "POST", "/collections/codebase_small/points/delete?wait=true", {"points": [1]})
            rc, out = host.call("verify", url, counts, unit=False)
            assert rc != 0 and "codebase_small: 7, now 6" in out
