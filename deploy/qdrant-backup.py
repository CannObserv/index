#!/usr/bin/python3 -I
"""#93: the Qdrant store's weekly backup, off the VM (D23), and its restore.

qdrant-backup.service (user qdrant-backup, no Docker access) calls:

  qdrant-backup.py run      counts, a full snapshot, a create-only upload
  qdrant-backup.py finish   ExecStopPost=: delete this run's snapshot, check in

By hand, as root (deploy/README.md, "Backup"):

  qdrant-backup.py list                  the bucket's backups
  qdrant-backup.py fetch OBJECT DEST     DEST, verified, and DEST.counts
  qdrant-backup.py verify URL COUNTS     a restored Qdrant: counts, and a search

run streams the snapshot from Qdrant's API to Cloud Storage, so there is
never a second copy on this disk. It holds the last chunk back until every
byte has passed and matches: Qdrant's own sha256, and a tar that holds a
snapshot of every collection counted. So a bad archive never becomes an
object. The key can't delete or overwrite one (ifGenerationMatch=0, and IAM).

finish is the only cleanup, after a good run too, so it's never untried. A
snapshot goes on in Qdrant after its client is gone (#93, measured), so when
run died waiting for one, finish watches for LAND_WAIT and deletes the one
that landed. If two did, one is somebody else's: it deletes neither, and
fails. A failed cleanup fails the unit. A failed check-in doesn't: co-status
hears the silence.

No key, token or upload URL is printed, or put on a command line. Stdlib and
openssl only: this host has no Google tooling.
"""

import base64
import contextlib
import hashlib
import http.client
import json
import os
import shutil
import ssl
import subprocess
import sys
import tarfile
import threading
import time
import urllib.parse

# The name, not the address: the certificate covers only it (D14).
QDRANT = "https://index.taild0fb76.ts.net:6333"
GCS = "https://storage.googleapis.com"
STATUS = "http://status:9000"
SCOPE = "https://www.googleapis.com/auth/devstorage.read_write"
STORE = "/var/lib/qdrant"
ETC = "/etc/socraticode"
INFLIGHT = "/usr/local/bin/index-inflight.sh"
OPENSSL = "/usr/bin/openssl"

# Free space left after the snapshot at its largest. Qdrant writes every
# collection's, then bundles them, and the disk is slow to give a bundled one
# back: 1.8 times the snapshot's size on 2026-12-24. Two copies is the most.
PEAK = 2
RESERVE = 2 * 1024**3
# Cloud Storage takes multiples of 256 KiB. Two are in memory at a time.
CHUNK = 32 * 1024**2
TRIES = 7
RETRY_WAIT = 1  # seconds, doubled each try
# A run due at boot starts with Qdrant's unit, which answered 21 s later on
# 2026-12-22.
READY_WAIT = 120
# finish's budget, inside the unit's TimeoutStopSec= with its check-in: the
# window a killed run's snapshot has to land in (2026-12-22's took 44 s), the
# time to delete one, and the most one call may take.
LAND_WAIT = 240
DELETE_WAIT = 60
CLEANUP_CALL = 20
POLL = 2
KEEP_COUNTS_DAYS = 14  # the bucket's own retention (D23)


class Fail(Exception):
    """A run's failure: ``kind`` is stable, and co-status's fault key."""

    def __init__(self, kind: str, why: str) -> None:
        super().__init__(why)
        self.kind = kind


class Refused(Exception):
    """An HTTP answer that isn't a success."""

    def __init__(self, status: int, body: bytes) -> None:
        self.status = status
        said = ""
        with contextlib.suppress(ValueError, AttributeError, TypeError, LookupError):
            error = json.loads(body).get("error") or json.loads(body)["status"]["error"]
            said = error["message"] if isinstance(error, dict) else str(error)
        super().__init__(f"HTTP {status}" + (f": {said[:200]}" if said else ""))


NETWORK = (OSError, http.client.HTTPException)


@contextlib.contextmanager
def opened(method, url, headers=None, body=None, timeout=60):
    parts = urllib.parse.urlsplit(url)
    if parts.scheme == "https":
        context = ssl.create_default_context()
        conn = http.client.HTTPSConnection(parts.netloc, timeout=timeout, context=context)
    else:
        conn = http.client.HTTPConnection(parts.netloc, timeout=timeout)
    try:
        target = parts.path or "/"
        conn.request(
            method, target + (f"?{parts.query}" if parts.query else ""), body, headers or {}
        )
        yield conn.getresponse()
    finally:
        conn.close()


def call(method, url, headers=None, body=None, timeout=60):
    """The answer's (status, headers, body); an error status is Refused."""
    with opened(method, url, headers, body, timeout) as answer:
        data = answer.read()
        if answer.status >= 400:
            raise Refused(answer.status, data)
        return answer.status, answer.headers, data


def transient(error):
    if isinstance(error, Refused):
        return error.status in (408, 429) or error.status >= 500
    return not isinstance(error, ssl.SSLCertVerificationError)


def patiently(attempt):
    """attempt(), again after a failure that may pass."""
    for n in range(TRIES):
        try:
            return attempt()
        except (Refused, *NETWORK) as error:
            if n == TRIES - 1 or not transient(error):
                raise
            time.sleep(RETRY_WAIT * 2**n)


def credential(name, by_hand):
    """The unit's, where BindReadOnlyPaths= puts it, or root's own file by hand."""
    unit = os.environ.get("RUNTIME_DIRECTORY")
    with open(f"{unit}/credentials/{name}" if unit else by_hand) as f:
        return f.read().strip()


def setting(name):
    """From the unit's EnvironmentFile=, or that file read by hand."""
    value = os.environ.get(name)
    if not value:
        with contextlib.suppress(OSError), open(f"{ETC}/qdrant-backup.env") as f:
            for line in f:
                key, _, said = line.strip().partition("=")
                value = said if key == name else value
    if not value:
        raise Fail("config", f"{name} isn't set in {ETC}/qdrant-backup.env")
    return value


# --- Qdrant


class Qdrant:
    def __init__(self, url, key=None):
        self.url = url
        self.headers = {"api-key": key} if key else {}

    def ask(self, method, path, body=None, timeout=60):
        headers = dict(self.headers)
        if body is not None:
            headers["Content-Type"] = "application/json"
            body = json.dumps(body)
        return json.loads(call(method, self.url + path, headers, body, timeout)[2])

    def counts(self):
        names = sorted(c["name"] for c in self.ask("GET", "/collections")["result"]["collections"])
        return {
            n: self.ask("POST", f"/collections/{n}/points/count", {"exact": True})["result"][
                "count"
            ]
            for n in names
        }

    def snapshots(self, timeout=60):
        return [s["name"] for s in self.ask("GET", "/snapshots", timeout=timeout)["result"]]

    def wait_ready(self):
        deadline = time.monotonic() + READY_WAIT
        while True:
            try:
                call("GET", self.url + "/readyz", timeout=10)
                return
            except (Refused, *NETWORK) as error:
                if time.monotonic() > deadline or not transient(error):
                    raise
                time.sleep(POLL)


def counts_text(counts):
    """qdrant-recovery.sh's BEFORE format."""
    return "".join(f"{name} {n}\n" for name, n in sorted(counts.items()))


# --- Google


def b64url(data):
    return base64.urlsafe_b64encode(data).rstrip(b"=")


def google_token(account):
    """An access token for the service account. openssl reads the key from a
    pipe: never an argument, never a file."""
    now = int(time.time())
    claims = {
        "iss": account["client_email"],
        "scope": SCOPE,
        "aud": account["token_uri"],
        "iat": now,
        "exp": now + 3600,
    }
    header = {"alg": "RS256", "typ": "JWT"}
    message = b".".join(b64url(json.dumps(part).encode()) for part in (header, claims))
    read, write = os.pipe()
    try:
        with os.fdopen(write, "wb") as pipe:
            pipe.write(account["private_key"].encode())
        signed = subprocess.run(
            [OPENSSL, "dgst", "-sha256", "-sign", f"/dev/fd/{read}"],
            input=message,
            capture_output=True,
            pass_fds=[read],
        )
    finally:
        os.close(read)
    if signed.returncode != 0:
        raise Fail("token", "openssl couldn't sign with the service account's key")
    body = urllib.parse.urlencode(
        {
            "grant_type": "urn:ietf:params:oauth:grant-type:jwt-bearer",
            "assertion": (message + b"." + b64url(signed.stdout)).decode(),
        }
    )
    form = {"Content-Type": "application/x-www-form-urlencoded"}
    answer = patiently(lambda: call("POST", account["token_uri"], form, body))
    return json.loads(answer[2])["access_token"]


class Bucket:
    def __init__(self):
        self.name = setting("BACKUP_BUCKET")
        try:
            token = google_token(json.loads(credential("gcs", f"{ETC}/gcs-backup.json")))
        except (Refused, ValueError, KeyError, *NETWORK) as error:
            raise Fail("token", f"no token from Google: {error}") from error
        self.headers = {"Authorization": f"Bearer {token}"}

    def object_url(self, name):
        return f"{GCS}/storage/v1/b/{self.name}/o/{urllib.parse.quote(name, safe='')}"

    def begin(self, name, size, metadata):
        """A resumable upload's URL. Whoever holds it can write: not logged."""
        query = urllib.parse.urlencode(
            {"uploadType": "resumable", "ifGenerationMatch": "0", "name": name}
        )
        headers = {
            **self.headers,
            "Content-Type": "application/json",
            "X-Upload-Content-Type": "application/x-tar",
            "X-Upload-Content-Length": str(size),
        }
        body = json.dumps({"name": name, "metadata": metadata})
        url = f"{GCS}/upload/storage/v1/b/{self.name}/o?{query}"
        return patiently(lambda: call("POST", url, headers, body))[1]["Location"]


def put(session, data, start, total):
    """data at offset start. After a failure, asks how much was kept and
    sends the rest. The object's description once it's whole, else None."""
    end = start + len(data)
    at, asking = start, False

    def attempt():
        nonlocal at, asking
        while True:
            span = f"bytes */{total}" if asking else f"bytes {at}-{end - 1}/{total}"
            body = b"" if asking else data[at - start :]
            sending, asking = not asking, True
            status, headers, said = call("PUT", session, {"Content-Range": span}, body, 300)
            if status != 308:
                return json.loads(said)
            kept = int(headers["Range"].rpartition("-")[2]) + 1 if headers.get("Range") else 0
            if not start <= kept <= end:
                raise Fail("upload", f"Cloud Storage kept {kept} of {end} bytes: can't resume")
            if sending and kept == at:
                raise Refused(503, b"")  # kept nothing: wait, then ask again
            if kept == end:
                return None
            at, asking = kept, False

    return patiently(attempt)


class Contents(threading.Thread):
    """Reads the tar as it passes: its members, and config.json's map of each
    collection to its member."""

    def __init__(self):
        super().__init__(daemon=True)
        self.names, self.mapping, self.why = set(), None, ""
        read, write = os.pipe()
        self.source, self.sink = os.fdopen(read, "rb"), os.fdopen(write, "wb")
        self.start()

    def run(self):
        with self.source:
            try:
                with tarfile.open(fileobj=self.source, mode="r|", bufsize=1024**2) as tar:
                    for member in tar:
                        self.names.add(member.name)
                        if member.name == "config.json":
                            self.mapping = json.load(tar.extractfile(member))["collections_mapping"]
            except (tarfile.TarError, ValueError, KeyError, OSError) as error:
                self.why = f"it doesn't read as a snapshot: {error}"
            while self.source.read(1024**2):  # never block the upload
                pass

    def missing(self, counts):
        """Why the archive isn't a backup of these collections, or ''."""
        self.sink.close()
        self.join()
        if self.why or self.mapping is None:
            return self.why or "it holds no config.json"
        lost = sorted(c for c in counts if self.mapping.get(c) not in self.names)
        return f"it lacks {', '.join(lost)}" if lost else ""


def ship(source, session, size, checksum, counts):
    """The snapshot, from Qdrant's answer to the upload; its description."""
    sha, md5, contents = hashlib.sha256(), hashlib.md5(usedforsecurity=False), Contents()
    sent, chunk = 0, source.read(CHUNK)
    while True:
        ahead = source.read(CHUNK) if chunk else b""
        for reader in (sha.update, md5.update, contents.sink.write):
            reader(chunk)
        if not ahead:
            why = contents.missing(counts)
            if sent + len(chunk) != size or sha.hexdigest() != checksum:
                why = "the bytes Qdrant served aren't the ones it hashed"
            if why:
                raise Fail("verify", f"the snapshot isn't a backup: {why}")
        done = put(session, chunk, sent, size)
        sent += len(chunk)
        if not ahead:
            break
        chunk = ahead
    ours = (str(size), base64.b64encode(md5.digest()).decode())
    if done is None or (done.get("size"), done.get("md5Hash")) != ours:
        raise Fail("upload", "Cloud Storage's size and hash don't match what was sent")


# --- the unit's two commands


def runtime(name):
    return os.path.join(os.environ["RUNTIME_DIRECTORY"], name)


def save(name, value):
    with open(runtime(name) + ".new", "w") as f:
        json.dump(value, f)
    os.replace(runtime(name) + ".new", runtime(name))


def load(name):
    try:
        with open(runtime(name)) as f:
            return json.load(f)
    except (FileNotFoundError, ValueError):
        return None


def say(line):
    print(line, flush=True)


def check_space():
    """What the store takes on disk now is its snapshot's size, near enough
    (2,715 MiB against 2.82 GB, 2026-12-23)."""
    used = 0
    for top, _, files in os.walk(STORE):
        for name in files:
            with contextlib.suppress(FileNotFoundError):
                used += os.lstat(os.path.join(top, name)).st_blocks * 512
    need, free = int(used * PEAK) + RESERVE, shutil.disk_usage(STORE).free
    if free < need:
        raise Fail("space", f"{free / 1e9:.1f} GB free, and a snapshot needs {need / 1e9:.1f}")


def in_flight():
    """index-inflight.sh's count. Recorded, not waited for: a snapshot during
    an index run is valid, and a patching run waits on this one."""
    try:
        env = {"PATH": "/usr/bin:/bin"}
        ran = subprocess.run([INFLIGHT], capture_output=True, text=True, timeout=60, env=env)
    except (OSError, subprocess.TimeoutExpired):
        return "unknown"
    return ran.stdout.strip() if ran.returncode == 0 else "unknown"


def keep_counts(stamp, counts):
    state = os.environ["STATE_DIRECTORY"]
    path = f"{state}/qdrant-counts-{stamp}.txt"
    with open(path, "w") as f:
        f.write(counts_text(counts))
    for name in os.listdir(state):
        old = os.path.join(state, name)
        if os.stat(old).st_mtime < time.time() - KEEP_COUNTS_DAYS * 86400:
            os.remove(old)
    return path


def take_snapshot(qdrant):
    """Qdrant's description of a new full snapshot. snapshot.json says what
    finish has to clean up, from before the request."""
    save("snapshot.json", {"before": qdrant.snapshots()})
    try:
        taken = qdrant.ask("POST", "/snapshots?wait=true", timeout=1800)["result"]
    except Refused as error:
        os.remove(runtime("snapshot.json"))  # answered: none is coming
        raise Fail("snapshot", f"Qdrant took no snapshot: {error}") from error
    save("snapshot.json", {"name": taken["name"]})
    if not taken.get("checksum"):
        raise Fail("snapshot", "Qdrant gave the snapshot no checksum")
    return taken


def back_up():
    began, stamp = time.time(), time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
    check_space()
    bucket = Bucket()
    qdrant = Qdrant(QDRANT, credential("qdrant", f"{ETC}/qdrant.key"))
    try:
        qdrant.wait_ready()
        flying = in_flight()
        version = qdrant.ask("GET", "/")["version"]
        counts = qdrant.counts()
        points = sum(counts.values())
        kept = keep_counts(stamp, counts)
        say(f"counts: {kept} ({len(counts)} collections, {points} points; in flight: {flying})")
        taken = take_snapshot(qdrant)
    except (Refused, *NETWORK) as error:
        raise Fail("snapshot", f"Qdrant: {error}") from error
    size, checksum = taken["size"], taken["checksum"]
    say(f"snapshot: {taken['name']}, {size} bytes, sha256 {checksum}")

    name = f"{os.uname().nodename}/{stamp}.snapshot"
    metadata = {
        "sha256": checksum,
        "qdrant_version": version,
        "taken_at": stamp,
        "collections": str(len(counts)),
        "points": str(points),
        "in_flight": flying,
        "counts": json.dumps(counts, separators=(",", ":")),
    }
    try:
        session = bucket.begin(name, size, metadata)
        try:
            path = f"{QDRANT}/snapshots/{taken['name']}"
            with opened("GET", path, qdrant.headers, timeout=300) as source:
                if source.status != 200:
                    raise Fail("verify", f"Qdrant served no snapshot: HTTP {source.status}")
                ship(source, session, size, checksum, counts)
        except Fail:
            with contextlib.suppress(Refused, *NETWORK):
                call("DELETE", session)
            raise
    except Fail as error:
        raise Fail(error.kind, f"{name}: {error}") from error
    except (Refused, *NETWORK) as error:
        raise Fail("upload", f"{name}: {error}") from error
    say(f"backup uploaded: gs://{bucket.name}/{name}")
    return (
        f"{name}: {size / 1e9:.2f} GB, {len(counts)} collections, {points} points, "
        f"in {time.time() - began:.0f} s"
    )


def run():
    try:
        kind, body = "ok", back_up()
    except Fail as error:
        kind, body = error.kind, str(error)
    except Exception as error:  # a bug is heard too, by its name
        kind, body = "error", f"{type(error).__name__}: {error}"
    save("result.json", {"kind": kind, "body": body})
    say(f"{kind}: {body}")
    return 0 if kind == "ok" else 1


def landed(qdrant, before):
    """The snapshots that are new since before, once LAND_WAIT is over. All of
    it, though one shows early: a caller that began first lands first, and a
    lone name then isn't this run's."""
    new, why = set(), None
    deadline = time.monotonic() + LAND_WAIT
    while time.monotonic() < deadline:
        time.sleep(POLL)
        try:
            new, why = set(qdrant.snapshots(CLEANUP_CALL)) - set(before), None
        except (Refused, *NETWORK) as error:
            why = error
    if why:
        raise Fail("cleanup", f"this run's snapshot may be left: {why}")
    return sorted(new)


def delete(qdrant, name):
    deadline = time.monotonic() + DELETE_WAIT
    while True:
        try:
            qdrant.ask("DELETE", f"/snapshots/{name}?wait=true", timeout=CLEANUP_CALL)
            return
        except (Refused, *NETWORK) as error:
            if isinstance(error, Refused) and error.status == 404:
                return  # already gone
            if time.monotonic() > deadline:
                raise Fail("cleanup", f"{name} is left in the container: {error}") from error
            time.sleep(POLL)


def clean_up():
    """Delete this run's snapshot, and only this run's."""
    left = load("snapshot.json")
    if left is None:
        return
    qdrant = Qdrant(QDRANT, credential("qdrant", f"{ETC}/qdrant.key"))
    mine = [left["name"]] if "name" in left else landed(qdrant, left["before"])
    if len(mine) != 1:
        found = f"{', '.join(mine)} are new, and only one is its own" if mine else "none landed"
        raise Fail("cleanup", f"this run's snapshot wasn't deleted: {found}")
    delete(qdrant, mine[0])
    say(f"deleted {mine[0]} from the container")


def check_in(kind, body):
    host = os.uname().nodename
    sent = {
        "status": "ok" if kind == "ok" else "alert",
        "variables": {"source": "qdrant-backup", "kind": kind, "host": host, "body": body},
    }
    if kind != "ok":
        sent["metadata"] = {"fault": kind}
    try:
        headers = {
            "X-API-Key": credential("status", "/etc/patching-hosts/status-checkin.key"),
            "Content-Type": "application/json",
        }
        url = f"{STATUS}/api/v1/monitors/{setting('BACKUP_MONITOR_ID')}/checkin"
        said = f"HTTP {call('POST', url, headers, json.dumps(sent), 20)[0]}"
    except (Fail, Refused, *NETWORK) as error:
        said = f"not delivered: {error}"
    say(f"checked in {sent['status']} ({kind}): {said}")


def finish():
    ended = os.environ.get("SERVICE_RESULT") or "unknown"
    result = load("result.json") or {"kind": ended, "body": f"the run ended by {ended}"}
    kind, body, cleaned = result["kind"], result["body"], True
    try:
        clean_up()
    except Exception as error:  # a bug too: the check-in below must be sent
        why = str(error) if isinstance(error, Fail) else f"{type(error).__name__}: {error}"
        cleaned = False
        kind, body = "cleanup", f"{why}. The run itself: {body}"
        say(f"cleanup: {why}")
    check_in(kind, body)
    return 0 if cleaned else 1


# --- the restore


def show_list():
    bucket = Bucket()
    url = f"{GCS}/storage/v1/b/{bucket.name}/o"
    items = json.loads(patiently(lambda: call("GET", url, bucket.headers))[2]).get("items", [])
    for item in sorted(items, key=lambda i: i["timeCreated"]):
        meta = item.get("metadata", {})
        say(
            f"{item['name']}  {int(item['size']) / 1e9:.2f} GB  "
            f"{meta.get('collections')} collections, {meta.get('points')} points  "
            f"Qdrant {meta.get('qdrant_version')}"
        )
    return 0


def fetch(name, dest):
    bucket = Bucket()
    url = bucket.object_url(name)
    item = json.loads(patiently(lambda: call("GET", url, bucket.headers))[2])
    size, meta = int(item["size"]), item["metadata"]
    if os.path.exists(dest):
        raise Fail("fetch", f"{dest} exists")
    if shutil.disk_usage(os.path.dirname(os.path.abspath(dest))).free < size + RESERVE:
        raise Fail("fetch", f"too little space beside {dest} for {size / 1e9:.1f} GB")
    part, sha, got = dest + ".partial", hashlib.sha256(), 0
    descriptor = os.open(part, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with (
            os.fdopen(descriptor, "wb") as out,
            opened("GET", url + "?alt=media", bucket.headers, timeout=300) as source,
        ):
            while data := source.read(4 * 1024**2):
                out.write(data)
                sha.update(data)
                got += len(data)
        if got != size or sha.hexdigest() != meta["sha256"]:
            raise Fail("fetch", f"{name}: its sha256 isn't the one it was shipped with")
        os.rename(part, dest)
    except BaseException:
        os.remove(part)
        raise
    with open(dest + ".counts", "w") as f:
        f.write(counts_text(json.loads(meta["counts"])))
    say(f"{dest}: {size} bytes, sha256 {meta['sha256']}, Qdrant {meta['qdrant_version']}")
    return 0


def verify(url, path):
    """A restored Qdrant with no key: every count as shipped, and a stored
    point found by its own vector, as qdrant-recovery.sh's query does."""
    qdrant = Qdrant(url)
    with open(path) as f:
        shipped = {name: int(n) for name, n in (line.split() for line in f)}
    now = qdrant.counts()
    wrong = [f"{c}: {n}, now {now.get(c)}" for c, n in shipped.items() if now.get(c) != n]
    if wrong or not shipped:
        raise Fail("verify", "; ".join(wrong) or "no counts to check against")
    say(f"counts: {len(shipped)} collections, {sum(shipped.values())} points, all as shipped")
    largest = max((c for c in shipped if c.startswith("codebase_")), key=shipped.get)
    ask = {"limit": 1, "with_payload": False, "with_vector": True}
    [point] = qdrant.ask("POST", f"/collections/{largest}/points/scroll", ask)["result"]["points"]
    query = {"query": point["vector"], "limit": 10}
    if isinstance(point["vector"], dict):
        named = {k: v for k, v in point["vector"].items() if isinstance(v, list)}
        query["using"], query["query"] = next(iter(named.items()))
    hits = qdrant.ask("POST", f"/collections/{largest}/points/query", query)["result"]["points"]
    # Duplicate chunks share a vector, so a tie at the top counts.
    top = [h["id"] for h in hits if abs(h["score"] - hits[0]["score"]) < 1e-6]
    if point["id"] not in top:
        raise Fail("verify", f"{largest}: a search by a stored vector doesn't find its point")
    say(f"search: {largest}, {len(hits)} hits, the stored point on top")
    return 0


def main(args):
    commands = {
        ("run", 0): run,
        ("finish", 0): finish,
        ("list", 0): show_list,
        ("fetch", 2): fetch,
        ("verify", 2): verify,
    }
    command = commands.get((args[0], len(args) - 1)) if args else None
    if command is None:
        print("usage: qdrant-backup.py run|finish|list|fetch OBJECT DEST|verify URL COUNTS")
        return 2
    os.umask(0o077)
    try:
        return command(*args[1:])
    except (Fail, Refused, *NETWORK) as error:
        print(f"qdrant-backup: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
