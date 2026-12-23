"""The outside world ``qdrant-backup.py`` talks to, played by one server (#93).

It plays Qdrant, Google's token endpoint, Cloud Storage and co-status, and
misbehaves on request (``World``). ``Host`` is the script's copy, its
constants pointed here, with the directories systemd would hand it.
"""

import base64
import hashlib
import io
import itertools
import json
import os
import re
import subprocess
import tarfile
import threading
import time
import urllib.parse
from collections.abc import Iterator
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
DEPLOY = REPO_ROOT / "deploy"
SCRIPT = DEPLOY / "qdrant-backup.py"
UNIT = DEPLOY / "qdrant-backup.service"
TIMER = DEPLOY / "qdrant-backup.timer"
QDRANT_KEY, STATUS_KEY = "qdrant-admin-key", "csk_status-key"
BUCKET, MONITOR = "a-bucket", "01MONITOR"
COUNTS = {"codebase_a": 5, "context_a": 2, "a_symgraph_meta": 0}
# The knob's object= pattern, as CannObserv/index#93 gives it.
KNOB = r"backup[[:space:]]uploaded:[[:space:]]gs://[^/]+/([^[:space:]]+\.snapshot)"
CHUNK = 256 * 1024


def archive(collections: list[str], filler: int = 300_000) -> bytes:
    """A full snapshot as v1.20.0 writes one: a member a collection, then
    ``config.json`` with the mapping."""
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode="w") as tar:
        mapping = {}
        for i, c in enumerate(collections):
            mapping[c] = f"{c}-7-2026-12-27-06-30-00-{i}.snapshot"
            info = tarfile.TarInfo(mapping[c])
            info.size = filler
            tar.addfile(info, io.BytesIO(os.urandom(filler)))
        config = json.dumps({"collections_mapping": mapping, "collections_aliases": {}}).encode()
        info = tarfile.TarInfo("config.json")
        info.size = len(config)
        tar.addfile(info, io.BytesIO(config))
    return out.getvalue()


class World:
    """What the fake server holds, and how it misbehaves."""

    def __init__(self) -> None:
        self.counts = dict(COUNTS)
        self.archive = archive(sorted(COUNTS))
        self.checksum: str | None = None  # None: the true one
        self.snapshots = ["full-snapshot-someone-elses.snapshot"]
        self.create_status = 200
        self.lands_after: list[float] = [0]  # one snapshot each; >0: after the answer is lost
        self.delete_status = 200
        self.starting = 0  # the first N answers are 503, as before Qdrant is ready
        self.hung = False  # Qdrant takes a request and never answers
        self.token_status = 200
        self.session_status = 200
        self.put_failures = 0  # the first N chunk PUTs answer 503
        self.ignored = 0  # the first N chunk PUTs answer 308, and keep nothing
        self.keep = 1.0  # the share of a failed chunk that was kept
        self.md5: str | None = None
        self.checkin_status = 202
        self.objects: dict[str, dict] = {}
        self.sessions: dict[str, dict] = {}
        self.checkins: list[tuple[str, dict]] = []
        self.log: list[str] = []
        self.assertion = ""
        self.serial = itertools.count()

    def land(self) -> str:
        name = f"full-snapshot-2026-12-27-06-30-{next(self.serial)}.snapshot"
        self.snapshots.append(name)
        return name


class Handler(BaseHTTPRequestHandler):
    world: World
    protocol_version = "HTTP/1.1"

    def log_message(self, *_: object) -> None:
        pass

    def answer(self, status: int, body: object = b"", **headers: str) -> None:
        data = body if isinstance(body, bytes) else json.dumps(body).encode()
        self.send_response(status)
        for k, v in headers.items():
            self.send_header(k.replace("_", "-"), v)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def route(self) -> None:
        w = self.world
        body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        url = urllib.parse.urlsplit(self.path)
        query = dict(urllib.parse.parse_qsl(url.query))
        path, method = url.path, self.command
        w.log.append(f"{method} {self.path}")
        if path == "/token":
            w.assertion = dict(urllib.parse.parse_qsl(body.decode()))["assertion"]
            self.answer(w.token_status, {"access_token": "ya29.token", "error": "invalid_grant"})
        elif path.startswith("/api/v1/monitors/"):
            assert self.headers["X-API-Key"] == STATUS_KEY
            w.checkins.append((path.split("/")[4], json.loads(body)))
            self.answer(w.checkin_status, {})
        elif path.startswith(("/upload/", "/storage/", "/session/")):
            self.gcs(method, path, query, body)
        elif w.starting:
            w.starting -= 1
            self.answer(503)
        elif path == "/readyz":
            self.answer(200, b"all shards are ready")
        elif self.headers.get("api-key") != QDRANT_KEY:
            self.answer(401, {})
        else:
            self.qdrant(method, path)

    def qdrant(self, method: str, path: str) -> None:
        w = self.world
        if w.hung:
            time.sleep(30)
        elif path == "/":
            self.answer(200, {"title": "qdrant", "version": "1.20.0"})
        elif path == "/collections":
            names = [{"name": n} for n in reversed(w.counts)]
            self.answer(200, {"result": {"collections": names}})
        elif path.endswith("/points/count"):
            self.answer(200, {"result": {"count": w.counts[path.split("/")[2]]}})
        elif (method, path) == ("GET", "/snapshots"):
            self.answer(200, {"result": [{"name": n} for n in w.snapshots]})
        elif (method, path) == ("POST", "/snapshots"):
            if w.create_status != 200:
                self.answer(w.create_status, {"status": {"error": "no space"}})
                return
            if any(w.lands_after):
                for delay in w.lands_after:
                    threading.Timer(delay, w.land).start()
                time.sleep(30)
                return
            result = {
                "name": w.land(),
                "size": len(w.archive),
                "checksum": w.checksum or hashlib.sha256(w.archive).hexdigest(),
            }
            self.answer(200, {"result": result})
        elif method == "GET":
            self.answer(200, w.archive)
        elif method == "DELETE":
            if w.delete_status == 200:
                w.snapshots.remove(path.split("/")[-1])
            self.answer(w.delete_status, {"result": w.delete_status == 200})

    def gcs(self, method: str, path: str, query: dict, body: bytes) -> None:
        w = self.world
        if path.startswith("/session/"):
            self.chunk(method, w.sessions[path], body)
            return
        assert self.headers["Authorization"] == "Bearer ya29.token"
        if method == "POST":
            assert path == f"/upload/storage/v1/b/{BUCKET}/o"
            assert query["uploadType"] == "resumable"
            assert query["ifGenerationMatch"] == "0"
            if w.session_status != 200:
                self.answer(w.session_status, {"error": {"message": "refused by the bucket"}})
                return
            session = f"/session/secret-{len(w.sessions)}"
            size = int(self.headers["X-Upload-Content-Length"])
            w.sessions[session] = {**json.loads(body), "data": b"", "size": size}
            host = self.headers["Host"]
            self.answer(200, Location=f"http://{host}{session}")
        elif path == f"/storage/v1/b/{BUCKET}/o":
            self.answer(200, {"items": [self.resource(o) for o in w.objects.values()]})
        else:
            found = w.objects.get(urllib.parse.unquote(path.split("/o/")[1]))
            if found is None:
                self.answer(404, {"error": {"message": "No such object"}})
            elif query.get("alt") == "media":
                self.answer(200, found["data"])
            else:
                self.answer(200, self.resource(found))

    def resource(self, o: dict) -> dict:
        md5 = base64.b64encode(hashlib.md5(o["data"]).digest()).decode()
        return {
            "name": o["name"],
            "size": str(len(o["data"])),
            "md5Hash": self.world.md5 or md5,
            "timeCreated": "2026-12-27T06:33:00Z",
            "metadata": o["metadata"],
        }

    def chunk(self, method: str, s: dict, body: bytes) -> None:
        w = self.world
        if method == "DELETE":
            s["aborted"] = True
            self.answer(499)
            return
        first, total = _range(self.headers["Content-Range"])
        assert total == s["size"]
        if first is not None:
            assert first == len(s["data"]), "a gap, or bytes sent twice"
            assert len(body) % CHUNK == 0 or first + len(body) == total
            if w.ignored:
                w.ignored -= 1
                kept = {"Range": f"bytes=0-{len(s['data']) - 1}"} if s["data"] else {}
                self.answer(308, **kept)
                return
            if w.put_failures:
                w.put_failures -= 1
                kept = int(len(body) * w.keep) // CHUNK * CHUNK
                s["data"] += body[:kept]
                self.answer(503)
                return
            s["data"] += body
        if len(s["data"]) == total:
            w.objects[s["name"]] = s
            self.answer(200, self.resource(s))
        elif s["data"]:
            self.answer(308, Range=f"bytes=0-{len(s['data']) - 1}")
        else:
            self.answer(308)

    do_GET = do_POST = do_PUT = do_DELETE = route


def _range(value: str) -> tuple[int | None, int]:
    sent, total = value.removeprefix("bytes ").split("/")
    return (None if sent == "*" else int(sent.split("-")[0])), int(total)


class Host:
    """The script's copy, and the directories systemd would hand it."""

    def __init__(self, tmp: Path, url: str, pem: str) -> None:
        self.tmp = tmp
        for d in ("creds", "state", "runtime", "store/collections", "etc", "bin"):
            (tmp / d).mkdir(parents=True)
        (tmp / "store/collections/segment").write_bytes(b"x" * 100_000)
        sa = {"client_email": "b@p.iam", "private_key": pem, "token_uri": f"{url}/token"}
        for d, gcs in (("creds", "gcs"), ("etc", "gcs-backup.json")):
            (tmp / d / gcs).write_text(json.dumps(sa))
        (tmp / "creds/qdrant").write_text(QDRANT_KEY + "\n")
        (tmp / "creds/status").write_text(STATUS_KEY + "\n")
        (tmp / "etc/qdrant-backup.env").write_text(
            f"# comment\nBACKUP_BUCKET={BUCKET}\nBACKUP_MONITOR_ID={MONITOR}\n"
        )
        self.inflight("echo 3")
        self.shim = tmp / "bin/openssl"
        self.shim.write_text(f'#!/bin/sh\necho "$@" >>{tmp}/argv\nexec /usr/bin/openssl "$@"\n')
        self.shim.chmod(0o755)
        self.constants = {
            "QDRANT": url,
            "GCS": url,
            "STATUS": url,
            "STORE": str(tmp / "store"),
            "ETC": str(tmp / "etc"),
            "INFLIGHT": str(tmp / "bin/inflight"),
            "OPENSSL": str(self.shim),
            "RESERVE": 0,
            "CHUNK": CHUNK,
            "RETRY_WAIT": 0.01,
            "READY_WAIT": 5,
            "LAND_WAIT": 2,
            "DELETE_WAIT": 1,
            "CLEANUP_CALL": 0.5,
            "POLL": 0.05,
        }

    def inflight(self, body: str) -> None:
        path = self.tmp / "bin/inflight"
        path.write_text(f"#!/bin/sh\n{body}\n")
        path.chmod(0o755)

    def script(self) -> Path:
        text = SCRIPT.read_text()
        for name, value in self.constants.items():
            text, n = re.subn(rf"(?m)^{name} = .*$", f"{name} = {value!r}", text)
            assert n == 1, f"{name} isn't one constant of the script"
        copy = self.tmp / "bin/qdrant-backup.py"
        copy.write_text(text)
        return copy

    def start(self, *args: str, unit: bool = True, result: str = "") -> subprocess.Popen[str]:
        env = {"PATH": "/usr/bin:/bin"}
        if unit:
            env |= {
                "BACKUP_BUCKET": BUCKET,
                "BACKUP_MONITOR_ID": MONITOR,
                "CREDENTIALS_DIRECTORY": str(self.tmp / "creds"),
                "STATE_DIRECTORY": str(self.tmp / "state"),
                "RUNTIME_DIRECTORY": str(self.tmp / "runtime"),
                "SERVICE_RESULT": result,
            }
        return subprocess.Popen(
            ["/usr/bin/python3", "-I", self.script(), *args],
            env=env,
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
        )

    def call(self, *args: str, unit: bool = True, result: str = "") -> tuple[int, str]:
        proc = self.start(*args, unit=unit, result=result)
        out, _ = proc.communicate(timeout=30)
        return proc.returncode, out

    def cycle(self) -> tuple[int, int, str]:
        """``run`` then ``finish``, as systemd starts them: both exits, and
        the whole log."""
        ran, out = self.call("run")
        finished, more = self.call("finish", result="success" if ran == 0 else "exit-code")
        return ran, finished, out + more


def make_rsa(d: Path) -> tuple[str, Path]:
    """A service account's private key, and the public one's file."""
    for args in (["genrsa", "-out", "key.pem", "2048"], ["rsa", "-in", "key.pem", "-pubout"]):
        out = [] if args[0] == "genrsa" else ["-out", "pub.pem"]
        subprocess.run(["openssl", *args, *out], cwd=d, check=True, capture_output=True)
    return (d / "key.pem").read_text(), d / "pub.pem"


@contextmanager
def serving(world: World) -> Iterator[str]:
    handler = type("Bound", (Handler,), {"world": world})
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, args=(0.02,), daemon=True).start()
    yield f"http://127.0.0.1:{server.server_port}"
    server.shutdown()
    server.server_close()
