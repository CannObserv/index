"""``qdrant-backup.service`` under this host's systemd (#93).

The script's tests hand it the directories systemd would. This runs the
shipped unit itself, every line of it, sandbox included, against
``backup_world.py``. On 2026-12-24 the first real run uploaded a good backup,
and then ``finish`` couldn't read its credentials: systemd 255 hides them from
``ExecStopPost=`` in any unit with a mount namespace, and no test had put the
two together.

Only names and paths are swapped, so it touches nothing of the installed unit.
It needs systemd and passwordless ``sudo``, and skips without them, except in
CI and on co-index.
"""

import re
import subprocess
import time
import uuid
from collections.abc import Iterator
from pathlib import Path

import pytest
from backup_world import BUCKET, MONITOR, UNIT, Host, World, make_rsa, serving
from collector import _must_run, _sudo, _works

SOMEONE_ELSES = ["full-snapshot-someone-elses.snapshot"]


class Unit:
    """The shipped unit, renamed, on files of its own in /run: PrivateTmp=
    and ProtectHome= hide pytest's."""

    def __init__(self, host: Host) -> None:
        self.name = f"qdrant-backup-test-{uuid.uuid4().hex[:8]}"
        self.files = Path("/run", f"{self.name}-files")
        self.path = Path("/run/systemd/system", f"{self.name}.service")
        host.constants |= {"STORE": f"{self.files}/store", "OPENSSL": "/usr/bin/openssl"}
        env = host.tmp / "unit.env"
        env.write_text(f"BACKUP_BUCKET={BUCKET}\nBACKUP_MONITOR_ID={MONITOR}\n")
        swaps = {
            "/usr/local/bin/qdrant-backup.py": f"/usr/bin/python3 -I {self.files}/script.py",
            "/etc/socraticode/qdrant-backup.env": f"{self.files}/env",
            "/etc/socraticode/qdrant.key": f"{self.files}/qdrant",
            "/etc/socraticode/gcs-backup.json": f"{self.files}/gcs",
            "/etc/patching-hosts/status-checkin.key": f"{self.files}/status",
        }
        text = UNIT.read_text()
        for shipped, ours in swaps.items():
            assert shipped in text, f"{shipped} isn't in the unit"
            text = text.replace(shipped, ours)
        # The user is made by hand, on co-index only.
        text = re.sub(r"(?m)^User=.*$", "User=nobody", text)
        text = re.sub(r"(?m)^Group=.*$", "Group=nogroup", text)
        lines = [
            line if line.startswith("#") else re.sub(r"\bqdrant-backup\b(?!-test)", self.name, line)
            for line in text.splitlines()
        ]
        unit = host.tmp / "unit.service"
        unit.write_text("\n".join(lines) + "\n")
        _sudo("install", "-d", "-m", "755", f"{self.files}/store")
        _sudo("install", "-m", "644", str(host.script()), f"{self.files}/script.py")
        for name in ("qdrant", "gcs", "status"):
            _sudo(
                "install",
                "-m",
                "600",
                str(host.tmp / "runtime/credentials" / name),
                f"{self.files}/{name}",
            )
        _sudo("install", "-m", "600", str(env), f"{self.files}/env")
        _sudo("install", "-m", "644", str(unit), str(self.path))
        _sudo("systemctl", "daemon-reload")

    def limit(self, seconds: int) -> None:
        """A shorter TimeoutStartSec=, as a drop-in."""
        drop_in = f"[Service]\nTimeoutStartSec={seconds}\n"
        _sudo("install", "-d", "-m", "755", f"{self.path}.d")
        _sudo("sh", "-c", 'printf %s "$1" >"$2"', "sh", drop_in, f"{self.path}.d/limit.conf")
        _sudo("systemctl", "daemon-reload")

    def start(self) -> subprocess.Popen[str]:
        return subprocess.Popen(["sudo", "-n", "systemctl", "start", self.name])

    def log(self) -> str:
        return _sudo("journalctl", "-u", self.name, "-o", "cat", "--no-pager").stdout

    def remove(self) -> None:
        _sudo("systemctl", "kill", "-s", "KILL", self.name, check=False)
        _sudo("systemctl", "stop", self.name, check=False)
        made = (self.path, f"{self.path}.d", self.files, f"/var/lib/{self.name}")
        _sudo("rm", "-rf", *map(str, made), check=False)
        _sudo("systemctl", "daemon-reload", check=False)
        _sudo("systemctl", "reset-failed", self.name, check=False)


@pytest.fixture
def world() -> World:
    return World()


@pytest.fixture
def unit(tmp_path: Path, world: World) -> Iterator[Unit]:
    if not (Path("/run/systemd/system").is_dir() and _works(["sudo", "-n", "true"])):
        if _must_run():
            pytest.fail("no systemd, or no passwordless sudo, where the unit must be proven")
        pytest.skip("no systemd, or no passwordless sudo, on this host")
    with serving(world) as url:
        made = Unit(Host(tmp_path, url, make_rsa(tmp_path)[0]))
        try:
            yield made
        finally:
            made.remove()


def test_a_good_run_cleans_up_and_checks_in(unit: Unit, world: World) -> None:
    code = unit.start().wait(timeout=60)
    assert code == 0, unit.log()
    assert len(world.objects) == 1
    assert world.snapshots == SOMEONE_ELSES
    assert [sent["status"] for _, sent in world.checkins] == ["ok"]
    assert not Path("/run", unit.name).exists(), "a view of the credentials outlived the unit"


def test_a_failed_run_cleans_up_and_alerts(unit: Unit, world: World) -> None:
    """As the forced failure does: the bucket refuses the upload."""
    world.session_status = 404
    assert unit.start().wait(timeout=60) != 0
    assert world.snapshots == SOMEONE_ELSES, unit.log()
    assert [sent["variables"]["kind"] for _, sent in world.checkins] == ["upload"]


def test_a_timed_out_run_cleans_up_and_alerts(unit: Unit, world: World) -> None:
    world.lands_after = [3.0]  # after the timeout
    unit.limit(2)
    assert unit.start().wait(timeout=60) != 0
    assert world.snapshots == SOMEONE_ELSES, unit.log()
    assert [sent["variables"]["kind"] for _, sent in world.checkins] == ["timeout"]


def test_a_killed_run_cleans_up_and_alerts(unit: Unit, world: World) -> None:
    world.lands_after = [1.0]
    started = unit.start()
    deadline = time.monotonic() + 20
    while "POST /snapshots?wait=true" not in world.log and time.monotonic() < deadline:
        time.sleep(0.05)
    _sudo("systemctl", "kill", "-s", "KILL", unit.name)
    assert started.wait(timeout=60) != 0
    assert world.snapshots == SOMEONE_ELSES, unit.log()
    assert [sent["variables"]["kind"] for _, sent in world.checkins] == ["signal"]
