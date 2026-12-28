# `co-index` runbook: store operations

Part of the host runbook, [deploy/README.md](../deploy/README.md).

## Engine change

**An Ollama upgrade can change every stored vector, and nothing else
notices** (#11, D19). 0.40.5 case-folds input that 0.21.2 didn't, which
moved every chunk holding an uppercase letter (median cosine 0.97, min 0.68),
with model, prefixes and dimensions unchanged. SocratiCode's index profile
records none of that, and it re-embeds only files whose hash changed. So
after a swap the store is silently mixed, and under D7 one stale collection
mis-orders every cross-repo search. That's why the base image is pinned,
and why the check-in's `ollama:engine` finding exists. A patching run never
touches the image (the knob's `owner` line).

**Upgrade only for a reason** (a fix, speed, a model). When there is one,
inside a knob window:

1. **Measure the candidate, read-only.** Pin the new version and digest in
   `ollama-slim/Dockerfile`, build it under its own tag (the build line in
   [Contents](../deploy/README.md#contents), with the new version), and start it on loopback beside the live
   one:

   ```bash
   sudo docker run -d --rm --name ollama-candidate -p 127.0.0.1:11435:11434 \
     -v /var/lib/ollama/models:/root/.ollama/models:ro socraticode/ollama-slim:<new> serve
   sudo cat /etc/socraticode/qdrant.key \
     | python3 -I scripts/reembed.py --ollama http://127.0.0.1:11435 --dry-run --sample 24
   ```

2. **No drift** (every collection `PASS`): set the tag in `ollama-run.sh`,
   install, and restart `ollama.service`. Then recapture the fingerprint (its
   row in [Contents](../deploy/README.md#contents)), commit, and install it, and run `index-inflight.sh`: it
   must print a number. `format` means the new Ollama logs its requests or
   its inputs differently, and the gate refuses every patch step until it is
   measured again (#41). You're done.
3. **Drift:** the store is re-embedded from its own payloads, with no client
   involved:
   - **A day ahead,** file an issue on each cohort repo with its
     `GH_TOKEN_<REPO>`: search degrades in the window, and no indexing until
     it closes.
   - **The gate, before the window, on the live engine:** `reembed.py
     --dry-run --batch 8 --gate-out <gate.json>`. Every collection must
     `PASS`. A collection that fails gets an issue asking its owner for
     `codebase_remove` + `codebase_index` after the swap. Never run
     `--apply` on it.
   - **In the window:** check `index-inflight.sh` reads 0, then run `sudo
     qdrant-recovery.sh snapshot`. Keep the old image's tag. Set the new tag
     in `ollama-run.sh`, install, restart `ollama.service`, check
     `index-inflight.sh` prints a number, not `format` (as in 2), then run
     `reembed.py --apply --gate <gate.json>`.
   - **Verify:** `reembed.py --dry-run --sample 24` passes on the new engine,
     and `qdrant-recovery.sh check <counts>` passes. Recapture the
     fingerprint, commit, and install it.
   - **Rollback:** the old tag in `ollama-run.sh`, plus the snapshot.

**Throughput, measured** (D6's timed figure, 2026-10-17): the full gate on
0.34.0 ran `--dry-run --batch 8` over the whole store, 42,449 points in 16
collections. It took **28,976 s (8.0 h), about 0.68 s per point**: 0.66 for
code, 0.98 for artifacts, which are longer chunks. Every point read cosine
1.000000. That's more than one 6.5-hour window. Either the window grows, or
`--apply` runs per collection (`--collection`) across windows, and the
cross-repo merge stays mixed in between. #11 measured 0.40.5 at 2.1× faster.
Re-embedding from empty costs the same embeddings, plus each client's
chunking.

`reembed.py` rebuilds each point's text as SocratiCode 1.14.0 did: the
prefix, then `relativePath` (code) or `context:<name>:<path.normalize(path)>`
(artifacts, where Node keeps a directory's trailing `/`), then the content,
cut at `contextLength` UTF-16 code units. A newer SocratiCode that changes
any of that fails the gate. That failure is the gate working, not a bug in
the gate.

## Backup

`qdrant-backup.timer` backs the store up to Cloud Storage every Sunday at
06:30 UTC, and the bucket keeps each copy 14 days (D23, #93). A re-index is
the fallback.

**A run** (`qdrant-backup.py run`, as the system user `qdrant-backup`, with no
Docker access):
1. refuses unless `/` can hold the snapshot twice and keep 2 GiB free: Qdrant
   needs 1.8 times its size for some seconds (2026-12-24);
2. counts every collection, and keeps the counts in
   `/var/lib/qdrant-backup/`, in `qdrant-recovery.sh check`'s format;
3. has Qdrant take a full snapshot, and streams it to
   `gs://<bucket>/<hostname>/<UTC>.snapshot`, with no second copy on this disk.
   It sends the last chunk only once the bytes match Qdrant's sha256 and the
   tar holds every collection counted, so a bad archive never becomes an object;
4. logs `backup uploaded: gs://…` once Cloud Storage's size and hash match.

Then `qdrant-backup.py finish` (`ExecStopPost=`) deletes this run's snapshot
from the container and checks in to co-status, however the run ended. After a
run killed mid-snapshot that takes 4 minutes: Qdrant finishes the snapshot
anyway, and `finish` watches for it to land. The
object's metadata holds its sha256, the counts, the Qdrant version, and what
`index-inflight.sh` read. An index run in flight is recorded, not waited for:
the snapshot is valid, but a later count won't match it.

```bash
sudo systemctl start qdrant-backup.service      # by hand; waits, and fails if the run or its cleanup fails
sudo journalctl -u qdrant-backup -n 20
sudo qdrant-backup.py list                      # what the bucket holds
```

**A patching run starts this unit for its recovery point** (the knob's
`backup` line), if its last run succeeded. The skill counts every collection
first, and checks those counts after a step that restarts Qdrant and after the
reboot. A Qdrant that's down or can't be counted stops the recovery point, and
this unit isn't started. What the skill's `recovery-point.sh` leaves to you:

- **Wait out an index run.** The script reads `index-inflight.sh` itself, last,
  and refuses on anything but 0 (gregoryfoster/skills#900). Once it reads 0,
  run the script again.
- **Pass `--retain-until <date>`,** when the run's files are to be deleted. It
  exits 2 without one, whichever way the snapshot goes.
- **Ask which way that is,** from the deploy checkout. Without `--approve` it
  changes nothing and exits 3:

  ```bash
  sudo bash skills/patching-hosts/scripts/recovery-point.sh --retain-until <date> |
    jq '.gate.backup_regime.backups[].not_used'
  ```

  `null` means this unit, and the bulk then takes `--offnode-object <name>`.
  Anything else is why not: its last run failed or can't be read, or no run of
  it is on record. The script then takes a local snapshot, which needs twice
  its size on `/` for a while, and leaves about 2.9 GB there until that date.
  The owner copies it off the VM, and the bulk takes `--offnode-sha256 <their
  copy's>`. To avoid that, fix the cause, then start this unit by hand first.
  A unit that fails during the recovery point is no fallback: the script exits
  1 and records nothing, and the next attempt goes local.
- **Never paste its raw output in public.** It prints this unit's log, on
  stderr and in `backup[].journal`, whether the run succeeded or not. The
  `gs://` line there holds the bucket's name, and a failed upload's message can
  quote it too. The same goes for `journalctl -u qdrant-backup`. Post only the
  counts and `backup[].object`.

**The alerts** (`co-index-backup`), by `kind`:

| `kind` | Means | Do |
|---|---|---|
| `space` | too little room on `/` for a snapshot | free some, then start the unit |
| `config`, `token` | the env file or the service account's key is missing, wrong or revoked | the files under "Setting it up" |
| `snapshot` | Qdrant refused, or didn't answer | `systemctl status qdrant`, `sudo journalctl -u qdrant -n 50` |
| `verify` | the archive isn't what Qdrant hashed, or lacks a collection. No object was created | start the unit again. If a client removed a collection meanwhile, that was the cause |
| `upload` | the bucket refused it, or its size or hash differ. If the message names a mismatch, that object is bad | the message says which |
| `cleanup` | a snapshot may be left in the container. The message carries the run's own outcome | Qdrant's snapshot list (below), and delete it by name |
| `timeout`, `signal` | the run was stopped: an hour is its limit | the journal, then start the unit |

An alert lasts until the next `ok`, so start the unit once the cause is gone.
**Don't leave it:** the bucket deletes by age alone, so after 14 days with no
good run it is empty. The list, and a delete by name:

```bash
sudo bash -c 'curl -sS -H @<(printf "api-key: %s\n" "$(cat /etc/socraticode/qdrant.key)") https://index.taild0fb76.ts.net:6333/snapshots'
sudo bash -c 'curl -sS -X DELETE -H @<(printf "api-key: %s\n" "$(cat /etc/socraticode/qdrant.key)") https://index.taild0fb76.ts.net:6333/snapshots/<name>'
```

**Setting it up.** The bucket, the service account and the monitor are the
owner's (#93 has the commands). The bucket is private, deletes at 14 days, and
grants the account `objectCreator` and `objectViewer` on it alone, so this host
can't delete or overwrite a backup. On this host, before the lines under
[Installing a change](../deploy/README.md#installing-a-change):

```bash
sudo useradd --system --user-group --no-create-home --home-dir /nonexistent --shell /usr/sbin/nologin qdrant-backup
sudo sh -c 'umask 077; cat >/etc/socraticode/gcs-backup.json'        # the account's JSON key on stdin
sudo sh -c 'umask 077; cat >/etc/socraticode/qdrant-backup.env' <<'EOF'
BACKUP_BUCKET=<bucket>
BACKUP_MONITOR_ID=<co-status monitor id>
EOF
```

Then start the unit by hand, enable the monitor on its first `ok`, and
`sudo systemctl enable --now qdrant-backup.timer` last. The bucket's name
stays out of this public repo.

### Restore

Fetch a backup, start the pinned Qdrant on it, and check it. `D` is a scratch
directory for a rehearsal. **It needs twice the snapshot's size on `/`, and a
little more.** Qdrant unpacks the whole archive before it restores a
collection, so the fetched copy is emptied once that's done. Left in place, it
makes that three times.

```bash
D=/var/tmp/qdrant-restore; sudo install -d -m 700 $D
sudo qdrant-backup.py list
sudo qdrant-backup.py fetch <object> $D/full.snapshot       # checks the sha256; writes $D/full.snapshot.counts
sudo docker run -d --name qdrant-restore --memory 3g -p 127.0.0.1:16333:6333 \
  -e QDRANT__TELEMETRY_DISABLED=true -v $D/storage:/qdrant/storage \
  -v $D/full.snapshot:/snap/full.snapshot:ro \
  "$(grep -o 'qdrant/qdrant:v[^ ]*' deploy/qdrant-run.sh)" ./entrypoint.sh --storage-snapshot /snap/full.snapshot
# the first collection appears once the archive is unpacked
until sudo sh -c "ls $D/storage/collections/*" >/dev/null 2>&1; do sleep 1; done
sudo truncate -s 0 $D/full.snapshot
curl -sf --retry 120 --retry-delay 5 --retry-all-errors http://127.0.0.1:16333/readyz
sudo qdrant-backup.py verify http://127.0.0.1:16333 $D/full.snapshot.counts
sudo docker stop -t 60 qdrant-restore && sudo docker rm qdrant-restore
sudo rm -rf $D                                             # a rehearsal's only: for real, the counts are still needed
```

If the `until` line doesn't end within a minute, read `sudo docker logs
qdrant-restore`. To try again, start from nothing: `sudo docker rm -f
qdrant-restore`, then `sudo rm -rf $D`, and for real the half-restored store as
well. A collection left from the first try would end the `until` line at once,
and empty the new copy before it's unpacked.

**Measured, 2026-12-24** (#93), on this host with the store serving: a 2.85 GB
backup of 66 collections and 91,588 points. The fetch took 31 s, sha256
included. The restore took 23 s to `/readyz`: 4 s to unpack, 19 s to restore.
`verify` took 0.3 s, with every count as shipped. `/` peaked 6.0 GB above
where it began, at 77%.

`verify` needs every count as shipped, and a stored point found by its own
vector. Restore into the version that took the backup (`list` shows it), then
upgrade as below. `test_qdrant_backup_restore.py` runs this path on a small
store.

**For real,** stop `qdrant.service` first, and use `-v
/var/lib/qdrant:/qdrant/storage` with the old directory moved aside. The
`until` line then watches `/var/lib/qdrant/collections`. After `docker rm`,
start `qdrant.service`, and run `sudo qdrant-recovery.sh check
$D/full.snapshot.counts`. Each client's next index run brings its own
collections up to date. On a new VM, `gcs-backup.json` and `qdrant-backup.env`
come first: the owner makes a new key for the same account.

## Qdrant upgrade

**The image is a version and a digest** (`qdrant-run.sh`, #13), because
Qdrant migrates storage on start and only from the previous minor version.
So an upgrade goes **one minor version at a time**, each started on the
store until it is ready. A pull of a newer tag is never an upgrade. Upgrade
for a reason (a fix, or a CA bundle, as in #13). Inside a knob window:

1. **Rehearse offline,** from a fresh `sudo qdrant-recovery.sh snapshot`:
   restore it into a loopback candidate on the current version, then start
   that storage on each minor version's latest patch in turn. At each step,
   compare the collections, exact point counts, `status: green`, and exact
   dense and sparse top-10s against the first step, and check for `WARN` or
   `ERROR` in the log. RRF ties reorder from run to run, so compare hybrid
   results as sets.

   ```bash
   sudo mkdir -p /var/tmp/qdrant-rehearsal
   sudo docker run -d --name qdrant-rehearsal -p 127.0.0.1:16333:6333 \
     -e QDRANT__TELEMETRY_DISABLED=true -v /var/tmp/qdrant-rehearsal:/qdrant/storage \
     -v /var/backups/qdrant-<utc>.snapshot:/snap/full.snapshot:ro \
     qdrant/qdrant:<current> ./entrypoint.sh --storage-snapshot /snap/full.snapshot
   # then, per step: sudo docker rm -f qdrant-rehearsal, and sudo docker run the same
   # storage on the next version, without --storage-snapshot
   ```

2. **In the window:** `index-inflight.sh` reads 0, then take a fresh
   snapshot. `sudo systemctl stop qdrant.service`, then copy the stopped
   store for rollback: `sudo cp -a /var/lib/qdrant /var/lib/qdrant.pre-<new>`.
   Start each intermediate version on the store, on loopback, until
   `/readyz` answers, then stop it:

   ```bash
   sudo docker run -d --rm --name qdrant-step -p 127.0.0.1:16333:6333 \
     --env-file /etc/socraticode/qdrant.env -e QDRANT__TELEMETRY_DISABLED=true \
     -v /var/lib/qdrant:/qdrant/storage qdrant/qdrant:<step>
   ```

   Pin the new version and its digest in `qdrant-run.sh`, install it, then
   `sudo systemctl start qdrant.service`.
3. **Verify:** `qdrant-recovery.sh check <counts>`, `uv run pytest
   tests/deploy/test_qdrant_run.py tests/deploy/test_installed.py`, and the
   next check-in.
4. **Rollback:** stop the unit, put `/var/lib/qdrant.pre-<new>` back as
   `/var/lib/qdrant`, restore the old pin, and start the unit. Delete the copy
   once the next check-ins are clean.

**Measured, 2026-10-23** (#13, v1.17.0 → v1.18.3 → v1.19.2 → v1.20.0): 41
collections, 48,477 points. Each step was ready in 4–6 s with no `WARN` or
`ERROR`, counts and statuses were unchanged, and the exact dense and sparse
top-10s were identical in all 16 collections. SocratiCode's calls (create,
payload index, upsert, retrieve, filtered scroll, delete, hybrid RRF query)
all work on 1.20.0. SocratiCode 1.14 through 1.16 pin `@qdrant/js-client-rest`
`~1.18.0`, two minor versions behind the server, but build it with
`checkCompatibility: false`, so the gap goes unchecked and unlogged. The
upgrade's evidence is the calls above, not the client's version check.
