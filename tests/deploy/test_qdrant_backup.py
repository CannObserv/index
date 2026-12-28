"""Behaviour tests for deploy/qdrant-backup.py, the store's weekly backup (#93, D23).

``run`` counts the collections, has Qdrant take a full snapshot, and streams
it to a bucket, create only. ``finish`` is the unit's ``ExecStopPost=``: it
deletes this run's snapshot, whatever ended the run, and checks in to
co-status. ``list``, ``fetch`` and ``verify`` are the restore's.

The script runs from a copy whose constants point at one fake server here,
which plays Qdrant, Google's token endpoint, Cloud Storage and co-status.
Nothing reaches the live store or Google. The real Qdrant is
``test_qdrant_backup_restore.py``'s.
"""

import base64
import hashlib
import json
import os
import pwd
import re
import shutil
import socket
import subprocess
import time
from collections.abc import Iterator
from pathlib import Path

import pytest
from backup_world import (
    COUNTS,
    KNOB,
    MONITOR,
    QDRANT_KEY,
    REPO_ROOT,
    SCRIPT,
    STATUS_KEY,
    TIMER,
    UNIT,
    Host,
    World,
    archive,
    make_rsa,
    serving,
)
from runbook import STORE_OPERATIONS


@pytest.fixture(scope="session")
def rsa(tmp_path_factory: pytest.TempPathFactory) -> tuple[str, Path]:
    return make_rsa(tmp_path_factory.mktemp("rsa"))


@pytest.fixture
def world() -> World:
    return World()


@pytest.fixture
def host(tmp_path: Path, world: World, rsa: tuple[str, Path]) -> Iterator[Host]:
    with serving(world) as url:
        yield Host(tmp_path, url, rsa[0])


def the_object(world: World) -> dict:
    [found] = world.objects.values()
    return found


def the_alert(world: World, kind: str) -> str:
    """The one check-in, an alert of ``kind``; its body."""
    [(monitor, sent)] = world.checkins
    assert monitor == MONITOR
    assert (sent["status"], sent["variables"]["kind"]) == ("alert", kind)
    assert sent["metadata"] == {"fault": kind}
    return sent["variables"]["body"]


# --- a good run


def test_a_run_ships_the_snapshot_and_its_metadata(host: Host, world: World) -> None:
    ran, finished, out = host.cycle()
    assert (ran, finished) == (0, 0), out
    found = the_object(world)
    assert re.fullmatch(
        rf"{re.escape(os.uname().nodename)}/\d{{8}}T\d{{6}}Z\.snapshot", found["name"]
    )
    assert found["data"] == world.archive
    meta = found["metadata"]
    assert all(isinstance(v, str) for v in meta.values()), "Cloud Storage takes strings only"
    assert meta["sha256"] == hashlib.sha256(world.archive).hexdigest()
    assert json.loads(meta["counts"]) == COUNTS
    assert (meta["collections"], meta["points"]) == ("3", "7")
    assert (meta["qdrant_version"], meta["in_flight"]) == ("1.20.0", "3")


def test_the_name_is_logged_once_as_the_knob_reads_it(host: Host, world: World) -> None:
    _, _, out = host.cycle()
    script = """n=0
    while IFS= read -r l; do
      if [[ $l =~ $1 ]]; then n=$((n + 1)); echo "${BASH_REMATCH[1]}"; fi
    done
    echo $n"""
    got = subprocess.run(
        ["bash", "-c", script, "_", KNOB], input=out, capture_output=True, text=True
    )
    assert got.stdout.split() == [the_object(world)["name"], "1"]
    # recovery-point.sh names no object from a log of over 200 entries.
    assert len(out.splitlines()) < 30


def test_only_this_runs_snapshot_is_deleted(host: Host, world: World) -> None:
    host.cycle()
    assert world.snapshots == ["full-snapshot-someone-elses.snapshot"]


def test_a_good_run_checks_in_ok(host: Host, world: World) -> None:
    host.cycle()
    [(monitor, sent)] = world.checkins
    assert monitor == MONITOR
    assert sent["status"] == "ok" and "metadata" not in sent
    assert {"kind", "host", "body"} <= sent["variables"].keys()
    assert the_object(world)["name"] in sent["variables"]["body"]


def test_the_counts_stay_on_the_host_in_the_recovery_scripts_format(host: Host) -> None:
    host.cycle()
    [kept] = (host.tmp / "state").iterdir()
    assert re.fullmatch(r"qdrant-counts-\d{8}T\d{6}Z\.txt", kept.name)
    assert kept.read_text() == "a_symgraph_meta 0\ncodebase_a 5\ncontext_a 2\n"


def test_old_counts_go_with_the_bucket_copies(host: Host) -> None:
    state = host.tmp / "state"
    for name, days in (("20261201T063000Z", 15), ("20261220T063000Z", 7)):
        path = state / f"qdrant-counts-{name}.txt"
        path.write_text("x 1\n")
        os.utime(path, (time.time() - days * 86400,) * 2)
    host.cycle()
    names = {p.name for p in state.iterdir()}
    assert "qdrant-counts-20261201T063000Z.txt" not in names
    assert "qdrant-counts-20261220T063000Z.txt" in names and len(names) == 2


def test_no_key_or_token_is_logged_or_on_a_command_line(
    host: Host, world: World, rsa: tuple[str, Path]
) -> None:
    _, _, out = host.cycle()
    seen = out + (host.tmp / "argv").read_text()
    pem = rsa[0].splitlines()[1]
    for secret in (QDRANT_KEY, STATUS_KEY, "ya29", "secret-", pem, world.assertion):
        assert secret and secret not in seen


def test_the_token_request_is_signed(
    host: Host, world: World, rsa: tuple[str, Path], tmp_path: Path
) -> None:
    host.cycle()
    head, claims, signature = world.assertion.split(".")

    def raw(part: str) -> bytes:
        return base64.urlsafe_b64decode(part + "=" * (-len(part) % 4))

    (tmp_path / "sig").write_bytes(raw(signature))
    verified = subprocess.run(
        ["openssl", "dgst", "-sha256", "-verify", rsa[1], "-signature", tmp_path / "sig"],
        input=f"{head}.{claims}".encode(),
        capture_output=True,
    )
    assert verified.returncode == 0, verified.stdout
    said = json.loads(raw(claims))
    assert said["iss"] == "b@p.iam" and said["aud"].endswith("/token")
    assert 0 < said["exp"] - said["iat"] <= 3600


def test_an_unknown_in_flight_count_is_recorded_not_fatal(host: Host, world: World) -> None:
    host.inflight("echo why >&2; exit 1")
    ran, _, out = host.cycle()
    assert ran == 0, out
    assert the_object(world)["metadata"]["in_flight"] == "unknown"


# --- an upload that is interrupted


@pytest.mark.parametrize("keep", [0.0, 0.5, 1.0])
def test_a_refused_chunk_is_resumed_from_what_was_kept(
    host: Host, world: World, keep: float
) -> None:
    world.put_failures, world.keep = 2, keep
    ran, _, out = host.cycle()
    assert ran == 0, out
    assert the_object(world)["data"] == world.archive


def test_a_chunk_kept_not_at_all_is_sent_again(host: Host, world: World) -> None:
    """A 308 with no Range: nothing failed, and nothing was kept."""
    world.ignored = 2
    ran, _, out = host.cycle()
    assert ran == 0, out
    assert the_object(world)["data"] == world.archive


def test_an_upload_that_never_succeeds_fails_the_run(host: Host, world: World) -> None:
    world.put_failures, world.keep = 10_000, 0.0
    ran, _, out = host.cycle()
    assert ran != 0 and "backup uploaded:" not in out
    the_alert(world, "upload")
    assert world.objects == {}


# --- nothing bad becomes a backup


def _lacks_a_collection(world: World) -> None:
    world.archive = archive(["codebase_a", "context_a"])


def _isnt_a_tar(world: World) -> None:
    world.archive = os.urandom(700_000)


def _isnt_what_qdrant_wrote(world: World) -> None:
    world.checksum = "0" * 64


@pytest.mark.parametrize("spoil", [_lacks_a_collection, _isnt_a_tar, _isnt_what_qdrant_wrote])
def test_a_bad_archive_never_becomes_an_object(host: Host, world: World, spoil) -> None:
    spoil(world)
    ran, _, out = host.cycle()
    assert ran != 0 and "backup uploaded:" not in out
    assert world.objects == {}
    assert all(s.get("aborted") for s in world.sessions.values())
    the_alert(world, "verify")
    assert world.snapshots == ["full-snapshot-someone-elses.snapshot"]


def test_an_object_cloud_storage_hashed_differently_isnt_called_uploaded(
    host: Host, world: World
) -> None:
    world.md5 = "AAAA"
    ran, _, out = host.cycle()
    assert ran != 0 and "backup uploaded:" not in out
    assert the_object(world)["name"] in the_alert(world, "upload")


# --- a failure: heard, and nothing left behind


def test_a_refused_upload_alerts_and_leaves_no_snapshot(host: Host, world: World) -> None:
    world.session_status = 403
    ran, finished, out = host.cycle()
    assert ran != 0 and "backup uploaded:" not in out
    assert finished == 0
    assert "refused by the bucket" in the_alert(world, "upload")
    assert world.snapshots == ["full-snapshot-someone-elses.snapshot"]


def test_a_refused_credential_fails_before_the_snapshot(host: Host, world: World) -> None:
    world.token_status = 400
    ran, _, _ = host.cycle()
    assert ran != 0 and "POST /snapshots?wait=true" not in world.log
    the_alert(world, "token")


def test_too_little_space_is_refused_before_the_snapshot(host: Host, world: World) -> None:
    host.constants["RESERVE"] = 1 << 60
    ran, _, _ = host.cycle()
    assert ran != 0 and "POST /snapshots?wait=true" not in world.log
    the_alert(world, "space")


def test_the_space_check_allows_for_two_copies(host: Host, world: World) -> None:
    """Every collection's snapshot and the bundle of them, at worst. The first
    real run came to 1.8 (2026-12-24)."""
    store = host.tmp / "store/collections/segment"
    with store.open("wb") as f:  # big enough that the host's own writes don't matter
        os.posix_fallocate(f.fileno(), 0, 256 * 1024**2)
    free = shutil.disk_usage(store).free
    host.constants["RESERVE"] = free - int(1.6 * 256 * 1024**2)
    ran, _, _ = host.cycle()
    assert ran != 0 and "a snapshot needs" in the_alert(world, "space")


def test_a_snapshot_qdrant_refused_isnt_waited_for(host: Host, world: World) -> None:
    world.create_status = 500
    host.constants["LAND_WAIT"] = 20
    began = time.monotonic()
    ran, finished, _ = host.cycle()
    assert ran != 0 and finished == 0 and time.monotonic() - began < 10
    assert "no space" in the_alert(world, "snapshot")


def _killed_mid_snapshot(host: Host, world: World) -> tuple[int, str]:
    """``run`` killed while Qdrant works, then ``finish`` as systemd starts it."""
    proc = host.start("run")
    deadline = time.monotonic() + 10
    while "POST /snapshots?wait=true" not in world.log and time.monotonic() < deadline:
        time.sleep(0.02)
    proc.kill()
    proc.communicate()
    return host.call("finish", result="timeout")


def test_a_killed_runs_snapshot_is_deleted_when_it_lands(host: Host, world: World) -> None:
    """Qdrant finishes a snapshot whose client went away (measured, #93)."""
    world.lands_after = [1.0]
    finished, out = _killed_mid_snapshot(host, world)
    assert finished == 0, out
    assert world.snapshots == ["full-snapshot-someone-elses.snapshot"]
    the_alert(world, "timeout")


@pytest.mark.parametrize("lands", [[0.5, 0.5], [0.3, 1.5]])
def test_two_new_snapshots_are_left_alone_and_heard(
    host: Host, world: World, lands: list[float]
) -> None:
    """One is the killed run's and one is someone else's, with no way to tell."""
    world.lands_after = lands
    finished, _ = _killed_mid_snapshot(host, world)
    assert finished != 0 and len(world.snapshots) == 3
    the_alert(world, "cleanup")


def test_a_hung_qdrant_cant_keep_finish_from_its_check_in(host: Host, world: World) -> None:
    """systemd kills finish at TimeoutStopSec=, and the alert would go with it."""
    world.lands_after = [60]
    proc = host.start("run")
    while "POST /snapshots?wait=true" not in world.log and proc.poll() is None:
        time.sleep(0.02)
    proc.kill()
    proc.communicate()
    world.hung = True
    began = time.monotonic()
    assert host.call("finish", result="timeout")[0] != 0
    assert time.monotonic() - began < 6
    the_alert(world, "cleanup")


def test_a_run_waits_for_qdrant_to_be_ready(host: Host, world: World) -> None:
    """A Sunday missed is due at boot, and Qdrant answers some 20 s after its
    unit has started (2026-12-22)."""
    world.starting = 3
    ran, _, out = host.cycle()
    assert ran == 0, out


def test_a_qdrant_that_never_is_ready_fails_the_run(host: Host, world: World) -> None:
    world.starting, host.constants["READY_WAIT"] = 10_000, 0.3
    assert host.call("run")[0] != 0
    world.starting = 0
    host.call("finish", result="exit-code")
    the_alert(world, "snapshot")


def test_a_failed_cleanup_fails_the_unit_after_a_good_upload(host: Host, world: World) -> None:
    world.delete_status = 500
    ran, finished, _ = host.cycle()
    assert ran == 0 and finished != 0
    assert the_object(world)["name"] in the_alert(world, "cleanup")


def test_a_cleanup_that_breaks_still_checks_in(host: Host, world: World) -> None:
    assert host.call("run")[0] == 0
    (host.tmp / "runtime/snapshot.json").write_text("[]")
    assert host.call("finish", result="success")[0] != 0
    the_alert(world, "cleanup")


def test_a_snapshot_already_gone_is_a_clean_one(host: Host, world: World) -> None:
    world.delete_status = 404
    assert host.cycle()[:2] == (0, 0)


def test_an_undelivered_check_in_doesnt_fail_a_good_backup(host: Host, world: World) -> None:
    """co-status hears the silence itself."""
    world.checkin_status = 503
    ran, finished, out = host.cycle()
    assert (ran, finished) == (0, 0) and "503" in out


# --- the restore's side


def test_fetch_writes_a_verified_copy_and_its_counts(host: Host, world: World) -> None:
    host.cycle()
    name = the_object(world)["name"]
    dest = host.tmp / "restore.snapshot"
    rc, out = host.call("fetch", name, str(dest), unit=False)
    assert rc == 0, out
    assert dest.read_bytes() == world.archive
    assert dest.stat().st_mode & 0o777 == 0o600
    counts = host.tmp / "restore.snapshot.counts"
    assert counts.read_text() == "a_symgraph_meta 0\ncodebase_a 5\ncontext_a 2\n"
    assert host.call("fetch", name, str(dest), unit=False)[0] != 0, "never overwrites"


def test_fetch_refuses_a_copy_that_isnt_the_one_shipped(host: Host, world: World) -> None:
    host.cycle()
    found = the_object(world)
    found["data"] = found["data"][:-1] + b"x"
    dest = host.tmp / "restore.snapshot"
    rc, out = host.call("fetch", found["name"], str(dest), unit=False)
    assert rc != 0 and "sha256" in out
    assert not list(host.tmp.glob("restore.snapshot*"))


def test_list_names_each_backup(host: Host, world: World) -> None:
    host.cycle()
    rc, out = host.call("list", unit=False)
    assert rc == 0 and the_object(world)["name"] in out and "3 collections, 7 points" in out


# --- the units


def _keys(path: Path) -> dict[str, list[str]]:
    keys: dict[str, list[str]] = {}
    for line in path.read_text().splitlines():
        if line and line[0] not in "#[":
            key, _, value = line.partition("=")
            keys.setdefault(key, []).append(value)
    return keys


def test_the_unit_runs_as_its_own_user_with_keys_as_credentials() -> None:
    unit = _keys(UNIT)
    assert unit["User"] == ["qdrant-backup"]
    # test_qdrant_backup_unit.py proves ExecStopPost= can read them there.
    assert unit["BindReadOnlyPaths"] == ["-%d:/run/qdrant-backup/credentials"]
    assert "DynamicUser" not in unit
    sources = dict(c.split(":") for c in unit["LoadCredential"])
    assert sources == {
        "qdrant": "/etc/socraticode/qdrant.key",
        "gcs": "/etc/socraticode/gcs-backup.json",
        "status": "/etc/patching-hosts/status-checkin.key",
    }
    assert unit["EnvironmentFile"] == ["/etc/socraticode/qdrant-backup.env"]
    assert "Environment" not in unit
    assert unit["ProtectSystem"] == ["strict"] and unit["NoNewPrivileges"] == ["yes"]


def test_the_cleanup_runs_however_the_run_ends() -> None:
    unit = _keys(UNIT)
    assert unit["ExecStart"] == ["/usr/local/bin/qdrant-backup.py run"]
    assert unit["ExecStopPost"] == ["/usr/local/bin/qdrant-backup.py finish"]
    text = SCRIPT.read_text()
    waits = ("LAND_WAIT", "DELETE_WAIT", "CLEANUP_CALL", "CLEANUP_CALL")
    spent = sum(int(re.search(rf"(?m)^{name} = (\d+)", text).group(1)) for name in waits)
    # Then the check-in: its own 20 s, and room for a slow name lookup.
    assert int(unit["TimeoutStopSec"][0].removesuffix("min")) * 60 >= spent + 60
    assert unit["TimeoutStartSec"] == ["1h"], "a oneshot's default is no limit"


def test_the_timer_is_weekly_in_the_quiet_hours() -> None:
    timer = _keys(TIMER)
    assert timer["OnCalendar"] == ["Sun *-*-* 06:30:00 UTC"]
    assert timer["Persistent"] == ["true"]


def test_the_units_user_and_files_are_in_place() -> None:
    """What no install line of ``deploy/`` makes: without them the unit fails
    before its first line, and nothing checks in."""
    if socket.gethostname() != "co-index":
        pytest.skip("not co-index")
    user = pwd.getpwnam("qdrant-backup")
    assert user.pw_uid < 1000 and user.pw_shell.endswith("nologin")
    for name in ("qdrant-backup.env", "gcs-backup.json"):
        found = Path("/etc/socraticode", name).stat()
        assert (found.st_uid, found.st_mode & 0o777) == (0, 0o600), name


# --- the runbook


def _section() -> str:
    text = STORE_OPERATIONS.read_text()
    return text.split("\n## Backup\n")[1].split("\n## ")[0]


def test_the_runbook_names_what_the_unit_needs() -> None:
    section = _section()
    unit = _keys(UNIT)
    for path in (unit["EnvironmentFile"][0], "/etc/socraticode/gcs-backup.json"):
        assert path in section
    assert "useradd --system" in section and "BACKUP_MONITOR_ID" in section


def test_the_runbooks_restore_is_the_one_the_suite_runs() -> None:
    section = _section()
    assert "--storage-snapshot /snap/full.snapshot" in section
    for command in ("list", "fetch", "verify"):
        assert f"qdrant-backup.py {command}" in section


def test_the_runbook_says_a_patching_run_starts_this_unit_and_counts_first() -> None:
    """The skill counts a Qdrant its ``backup`` line covers before it starts
    the unit (gregoryfoster/skills#848), so no check is left to do by hand."""
    section = " ".join(_section().split())
    assert "count check is yours" not in section
    assert "the knob's `backup` line" in section and "counts every collection first" in section


def _patching_run() -> str:
    """The runbook's part on a patching run, as one line."""
    section = " ".join(_section().split())
    return section.split("**A patching run starts this unit")[1].split("**The alerts**")[0]


def test_the_runbook_says_what_a_patching_run_leaves_to_you() -> None:
    """recovery-point.sh reads ``inflight`` itself, refuses on anything but 0
    (gregoryfoster/skills#900), and exits 2 with no date (#99)."""
    text = _patching_run()
    assert "`index-inflight.sh`" in text and "gregoryfoster/skills#900" in text
    assert "refuses on anything but 0" in text
    assert "Read `index-inflight.sh` first" not in text
    assert "`--retain-until <date>`" in text and "exits 2" in text


def test_the_runbook_says_when_a_patching_run_takes_a_local_snapshot() -> None:
    """The unit stands in only while its last run is good, and the bulk's
    proof differs (recovery-point.sh's ``gate_backup``)."""
    text = _patching_run()
    assert "if its last run succeeded" in text
    assert "backup_regime.backups[].not_used" in text
    assert "`--offnode-object" in text and "`--offnode-sha256" in text
    assert "no run of it is on record" in text
    assert "exits 1" in text, "a unit that fails in the run itself is no fallback"


def test_the_runbook_keeps_a_patching_runs_raw_output_private() -> None:
    """It prints the unit's log, whose ``gs://`` line holds the bucket's name."""
    text = _patching_run()
    assert "Never paste its raw output in public" in text
    assert "`backup[].journal`" in text and "`backup[].object`" in text
    assert "`journalctl -u qdrant-backup`" in text
    assert "failed upload" in text, "its message can quote the name with no gs://"


def test_the_runbook_empties_the_fetched_copy_and_gives_the_measured_times() -> None:
    """Qdrant unpacks the whole archive before it restores a collection, so
    the fetched copy, the unpacked one and the store are on ``/`` together
    unless the first is emptied (measured on the live store, #93)."""
    restore = _section().split("\n### Restore\n")[1]
    ran, emptied, ready = (
        restore.index(words)
        for words in ("--storage-snapshot", "truncate -s 0 $D/full.snapshot", "/readyz")
    )
    assert ran < emptied < ready
    assert "**Measured, 2026-12-24**" in restore
    # A collection left from a first try would end the wait at once.
    again = " ".join(restore.split("To try again,")[1].split("\n\n")[0].split())
    assert "docker rm -f qdrant-restore" in again and "sudo rm -rf $D" in again
    assert "half-restored store" in again


# --- the patching knob


def _knob_lines(directive: str) -> list[str]:
    text = (REPO_ROOT / ".skills" / "patching-hosts").read_text()
    return [ln for ln in text.splitlines() if ln.split()[:1] == [directive]]


def test_a_patching_run_takes_its_recovery_point_from_this_unit() -> None:
    """``KNOB`` is the pattern the log test above matches a run's log against."""
    assert _knob_lines("backup") == [f"backup {UNIT.name} qdrant.service object={KNOB}"]
    [datastore] = _knob_lines("datastore")
    assert datastore.split()[1:3] == ["qdrant", "qdrant.service"]


def test_no_patching_step_overlaps_the_scheduled_run() -> None:
    """From the timer's start through the longest run and its cleanup."""
    [(day, clock)] = re.findall(r"^(\w{3}) \S+ (\d\d:\d\d):00 UTC$", _keys(TIMER)["OnCalendar"][0])
    unit = _keys(UNIT)
    hours = int(unit["TimeoutStartSec"][0].removesuffix("h"))
    longest = hours * 60 + int(unit["TimeoutStopSec"][0].removesuffix("min"))
    [span] = [ln.split()[1] for ln in _knob_lines("quiet") if ln.split()[2:3] == [day]]
    start, end = (int(t[:2]) * 60 + int(t[3:]) for t in span.split("-"))
    begins = int(clock[:2]) * 60 + int(clock[3:])
    assert start <= begins and end >= begins + longest
