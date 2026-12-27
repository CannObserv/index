# `co-index` — the cohort's shared index host

Design: [`docs/plans/2026-09-11-shared-qdrant-vm-design.md`](../docs/plans/2026-09-11-shared-qdrant-vm-design.md).
Issue: [CannObserv/notifier#57](https://github.com/CannObserv/notifier/issues/57).

One VM running Qdrant and Ollama for every cohort VM (D17), so the vector
store survives what took the per-VM installs out: everything that vanished
lived under `$HOME` or in Docker's local state, everything that survived is in
git.

**Nothing on a production path depends on this host** (D9). An outage degrades
`codebase_search` on the cohort's VMs and stops no service. The degrade is `grep`.

It also receives the cohort's Claude Code telemetry (D21): an OpenTelemetry
Collector on `:4318`, described under [Collector](#collector). A dead
collector loses data and stops nothing.

## Phase 2 — provisioning

### Operator prerequisites

Neither is present in this repo's `.env` today, and both are operator-only.
Phase 2 cannot start without them.

| | |
|---|---|
| `EXE_API_TOKEN` | scoped to at least `new` and `whoami`. `ssh exe.dev whoami` from this host returns `Permission denied (publickey)` — there is no registered identity here, so the HTTPS `exec` path is the one available to an agent. |
| `TAILSCALE_KEY_INDEX` | **single-tag `tag:index`, pre-approved, non-ephemeral, minted before the first join.** A multi-tag key applies all its tags and cannot be narrowed with `--advertise-tags`. Tags bind at registration: `tailscale up --reset` does not retag (notifier#43 F1). |

Also before `new`: confirm `tag:index` is declared in `tagOwners`, and add
both ACL blocks below. **A peer is visible only through an `acls` rule** — an
`ssh` block alone leaves the node out of the netmap, where the missing rule
presents as a DNS failure rather than a permission denial.

### ACL

Steady state. The store's clients are every cohort VM (D17), and they send
their telemetry to the collector on `:4318` (D21); `tag:index` is a `src` in
one rule, the check-in to co-status (D10, D16). **`:4318` is recorded ahead of
the live policy** (not yet live on 2026-11-20): the live rule gains it at
rollout, after the pilot (#34).

```jsonc
{
  "tagOwners": { "tag:index": ["autogroup:admin"] },
  "acls": [
    { "action": "accept",
      "src": ["tag:notifier", "tag:watcher", "tag:archiver", "tag:replicator",
              "tag:broker", "tag:status", "tag:observo-primary", "tag:power-map",
              "tag:processor", "tag:address-validator", "tag:provisioner",
              "tag:usa-wa", "tag:wslcb"],
      "dst": ["tag:index:6333,11434,4318"] },
    { "action": "accept", "src": ["tag:index"], "dst": ["tag:status:9000"] }
  ]
}
```

Build phase only (D13). Added with the steady state, **removed at the end of
Phase 3**, together with `--ssh` on the node (`sudo tailscale set --ssh=false`).
Edge and `ssh` block removed 2026-09-29, `--ssh` 2026-10-01; a rebuild adds all
three again. Removing the rules does not turn `--ssh` off. Check afterwards:
`tailscale status` prints no health warning, and `tailscale debug prefs` shows
`"RunSSH": false`.

```jsonc
{
  // D13: BUILD PHASE ONLY. Without the acls rule the ssh block is never consulted.
  "acls": [
    { "action": "accept", "src": ["tag:notifier"], "dst": ["tag:index:22"] }
  ],
  "ssh": [
    { "action": "accept", "src": ["tag:notifier", "autogroup:member"],
      "dst": ["tag:index"], "users": ["exedev", "root"] }
  ]
}
```

### Create the VM

Render `setup.sh.template` with the key — **to a 0600 file outside the repo**,
never into a `git add`able path — then:

```
new --name co-index --cpu 2 --memory 8GB --disk 30GB --setup-script <rendered>
```

2 vCPU is a deliberate acceptance (D1): embedding is CPU-bound and shared, so
concurrent *first* indexes queue. 8 GB / 30 GB against the cohort's 4/20
because RAM and disk are where a shared store actually grows.

**If exe.dev refuses the name `co-index`, stop and ask.** Do not improvise one —
archiver burned a provisioning round discovering that every `archiver*` name was
taken, and the name it settled on (`co-registrar`) is now load-bearing in two
repos' docs.

**Never run `set-region`.** `pdx` is not among its values, so any call moves
this node out of the region the rest of the cohort is in.

### Verify before any data lands

- `hostname` is `co-index`; the tailnet name is `index`, `tag:index`, non-expiring
- `CorpDNS: true` in `tailscale debug prefs`
- the path from each service node is **direct**, not DERP
- **no service node can open a connection the ACL does not list** — check the
  negative, not just the positive
- reboot: same node id, same IPs, same tag, `tailscaled` active, `NRestarts=0`
  (no crash loop) and `InactiveEnterTimestamp` unset (no failed first start
  that a start by hand reset to 0, #53)

## TLS is mandatory, not defence in depth (D14)

SocratiCode **refuses** to send `QDRANT_API_KEY` to a non-HTTPS, non-localhost
host:

```
QDRANT_API_KEY is set but http://index:6333 is not HTTPS.
Refusing to send the API key over a non-TLS connection.
```

So an API-key-gated Qdrant on a plaintext tailnet port cannot exist, however
well WireGuard encrypts the hop. The cert is Tailscale's own, for this node's
**full** MagicDNS name:

```bash
sudo tailscale cert --cert-file /etc/socraticode/tls/qdrant.crt \
                    --key-file  /etc/socraticode/tls/qdrant.key \
                    index.taild0fb76.ts.net
```

Requires **DNS → HTTPS Certificates** enabled for the tailnet. With it off the
error is `your Tailscale account does not support getting TLS certs`, which
reads like a plan limit and is not one.

**Every client must use `https://index.taild0fb76.ts.net:6333`.** The short
name is not in the certificate's SAN, so `https://index:6333` fails with
`no alternative certificate subject name matches target host name 'index'`.

### Renewal is ours, and its absence would be silent

Tailscale renews automatically only when it also owns the install location.
Its docs are explicit that a cert written to files by `tailscale cert` is the
operator's to renew, because tailscaled does not know where it was put or how
to reload it. Let's Encrypt means **90 days**.

Unattended, the cohort's search would stop on a date three months out with no
failed unit anywhere: Qdrant keeps serving, and every *client* fails
verification instead. Two defences, because that is the exact failure class
this whole issue exists to remove:

| | |
|---|---|
| `qdrant-cert-renew.timer` | weekly, `Persistent=true`. Calls `tailscale cert --min-validity 720h`, and logs `renewed` or `unchanged` with the file's expiry. **It doesn't restart Qdrant** (#52): Qdrant reloads the pair itself, below. |
| `index-checkin.sh` | reports a cert with less than 22 days left as a finding (`CERT_DAYS_MIN=21`, in whole days, floored): `tls:cert` for the file, so a *stopped renewal timer* becomes an alert rather than a surprise, and `tls:served` for the one Qdrant presents on `index.taild0fb76.ts.net:6333` when it isn't the file's, so does a *reload that never happened*. |

`Persistent=true` here and not on the check-in timer: a missed heartbeat is due
again in ten minutes, a missed renewal window closes for good.

**Reload, not restart (#52).** Qdrant re-reads `qdrant.crt` and `qdrant.key`
on the first TLS handshake after its `cert_ttl`, which `qdrant-run.sh` sets to
3600 s (the image's own default, pinned there). It opens both paths each time,
so it follows `tailscale cert`'s write: a temporary file in the same directory,
renamed over the old, the certificate first and then the key. Measured in a
throwaway container of the pinned image on 2026-11-27, with a 5 s TTL. A pair
replaced by rename, or written in place, was served within the TTL, with no
restart. On an empty, missing or non-PEM file, Qdrant logged `Failed to refresh
server TLS certificate, keeping current` and kept serving the old pair, where a
*start* on an empty key exits. The restart this replaced cost about 19.5 s of
search, unwindowed (measured 2026-11-23). `test_cert_renew.py` holds the TTL
inside the margin above: a renewal is served at most one TTL late, still 22
hours clear of `tls:served`'s line.

**When `tls:served` opens.** Qdrant serves a certificate that isn't the
file's, and it's inside the line.
1. `sudo docker logs qdrant 2>&1 | grep 'Failed to refresh'` names a file
   Qdrant can't load. Compare the expiries: `sudo openssl x509 -in
   /etc/socraticode/tls/qdrant.crt -noout -enddate`, and `openssl s_client
   -connect index.taild0fb76.ts.net:6333 -servername index.taild0fb76.ts.net
   </dev/null 2>/dev/null | openssl x509 -noout -enddate`.
2. Repair the files with `sudo systemctl start qdrant-cert-renew.service`,
   and wait an hour: Qdrant reloads at its next handshake past the TTL.
3. If it still serves the old certificate, `sudo systemctl restart qdrant`,
   in a window or with `index-inflight.sh` at 0. A start on a file it can't
   load exits, so do step 2 first.

Its message `no certificate read from the store` means the read failed while
the store answered 200 over the same URL: the check is broken, not the
certificate.

**Why `--min-validity` (#49).** Without it, `tailscale cert` returns the cached
certificate while it is valid and, once it is due (in ARI's suggested window,
else past two thirds of its life), renews it *in the background*: the call returns before the new certificate exists. The script
saw no change and the renewal waited a week, long enough for `tls:cert` to open
at 21 days (2026-11-16). With the flag, tailscaled renews **synchronously** when
less than that is left, and answers from its cache otherwise. The two numbers
are tied: weekly with an hour's jitter, a renewal lands with between 22 days
23 hours and 30 days left, 23 hours clear of the check-in's alert at 22.
`test_cert_renew.py` reads the timer and both scripts and fails if a change
breaks that, and refuses 29 days. The value must
also stay well under the CA's lifetime (90 days today): a certificate issued
with less left than the flag asks for fails its own test, and every run would
issue another.

**Known limits.**
- After a renewal Qdrant serves the old certificate for up to an hour, until
  the first handshake past its TTL. That certificate still has almost 23 days.
- **A mismatched pair loads.** Qdrant doesn't check that the key matches the
  certificate. If a reload falls in the few milliseconds between `tailscale
  cert`'s two renames (4 ms on 2026-11-23), Qdrant serves the new certificate
  with the old key and every handshake fails, with nothing in its log, until
  the next reload, within the hour. The odds are about one in a million a
  renewal. The check-in hears it as `qdrant:collections` within ten minutes.
  If it ever must end sooner, `sudo systemctl restart qdrant`, in a window or
  with `index-inflight.sh` at 0. The old restart couldn't hit it, but a start
  on such a pair breaks the same way.
- A failed synchronous renewal (ACME, DNS-01, a rate limit) fails the unit,
  which nothing watches. One that hangs is killed at `TimeoutStartSec=10min`,
  so the timer can start the next. The next weekly run tries again. If every one fails,
  the check-in's `tls:cert` opens at 22 days, three weeks before clients fail
  verification.

## Contents

| | |
|---|---|
| `setup.sh.template` | first-boot script; `__TAILSCALE_KEY__` substituted at provision time. Joins the tailnet and nothing else. |
| `ollama-slim/Dockerfile` | CPU-only Ollama, 221 MB against 9.19 GB, embeddings bitwise identical to the stock image (CannObserv/replicator#88). Its base is pinned to a version and a digest (#11): changing it is an [engine change](#engine-change). |
| `qdrant.service`, `ollama.service` | the long-running units. A clean `systemctl stop qdrant` records success (`SuccessExitStatus=143`) and an out-of-band SIGTERM (`docker stop qdrant`) still restarts it (`Restart=always`, #4). Ollama exits 0 on SIGTERM and has `Restart=always` for the same case (#5). Stop either with `systemctl stop`, which never restarts. The start limit sits in `[Unit]`, the only place systemd reads it. |
| `qdrant-run.sh`, `ollama-run.sh` | their `ExecStart=`: `docker run` with the publish bound to the tailnet address only (D3). Qdrant's image is pinned to a version and a digest, with telemetry off (#13): changing it is a [Qdrant upgrade](#qdrant-upgrade). |
| `otelcol.service`, `otelcol-run.sh`, `otelcol.yaml` | the telemetry collector (D21, #33): its unit, its `ExecStart=` and its pipeline. The image is pinned to a version and a digest: changing it is a [collector update](#collector). The config is mounted read-only from `/usr/local/share/co-index/otelcol.yaml`. |
| `otelcol-retention.{sh,service,timer}` | daily at 03:30 UTC, `Persistent=true`: compresses the collector's rotated files with zstd into `archive/`, prunes at 90 days, holds the directory to 1 GiB, sets every file `0600`, and stamps its success for the check-in. See [Collector](#collector). |
| `tailnet-bind.sh` | prints this node's tailnet address, waiting up to 60 s for `tailscaled` to assign one. Called by the three run scripts and the check-in. |
| `qdrant-cert-renew.{sh,service,timer}` | weekly TLS renewal (D14, above). |
| `qdrant-backup.{py,service,timer}` | the store's weekly backup to Cloud Storage, and its restore (D23, #93). See [Backup](#backup). |
| `index-checkin.{sh,service,timer}` | every 10 min, reports to co-status's dead-man's timer (D10). Its credentials are `STATUS_API_KEY` and `STATUS_MONITOR_ID` in `/etc/socraticode/status.env` (`0600 root:root`, never in git); without either it exits 1 before probing anything (#8). co-status reports a run of `alert` check-ins once, and *has cleared* on the next `ok` (CannObserv/status#28). Each check-in sends its findings' `check:subject` list, in the checks' fixed order, as `metadata.fault`, so a change in the set reports at once rather than waiting for the clear (#10). Six findings are the collector's (D21): `otel:collector`, `otel:write`, `otel:memory` and `otel:journal` (#47), `otel:bytes` and `otel:retention`, each under [Collector](#collector). The `links:` findings are `link-check.py`'s (#38), below. **Which finding fired** is on the journal line, in the same order as `metadata.fault`, and it stays there after co-status clears the alert (#59): `journalctl -u index-checkin -n 20` (as `exedev`, through `adm`) shows lines like `index-checkin: 202 sent=alert findings=1 [ollama:engine]`, and `sent=ok findings=0` when nothing fired. The messages, with their ages and counts, go to co-status only. |
| `needrestart.conf.d/index.conf` | needrestart lists restarts and never performs them (#2), so an apt run cannot bounce Docker, and Qdrant, Ollama and the collector with it. Install it before any apt run (Installing a change, below). `sudo needrestart -m u -r l -b` then prints `Disabling Ubuntu mode` and restarts nothing. |
| `engine-fingerprint.{py,json}` | the check-in's engine check (#11). The `.json` holds five probes (code, an artifact label, uppercase XML, a mixed-case and a lowercase query) and the vectors the pinned engine gave them. A probe below cosine 0.99999 is the `ollama:engine` finding. A probe that couldn't be embedded is no finding, because a timeout behind a client's batch isn't drift. Recapture with `python3 -I deploy/engine-fingerprint.py capture http://index.taild0fb76.ts.net:11434 deploy/engine-fingerprint.json`, only as part of an [engine change](#engine-change). |
| `link-check.py`, `cohort.json` | the check-in's link check (#38). `cohort.json` is the cohort's one repo list: each repo with its D17 tag, `index` as `tag:index` (`test_cohort.py` holds it to D17, so a new cohort VM goes in both). For every link a repo's committed `.socraticode.json` declares, the check confirms the sibling's `projectId`, read from the sibling's own file, names a `codebase_<id>` with points (exact count). **Findings:** `links:<repo>/<sibling>` for no such collection, 0 points, a path no listed repo answers to, a sibling that commits no `projectId`, or one whose `projectId` is no collection name; `links:<repo>` for a file that isn't JSON or a JSON object, is over 64 KiB, or whose `linkedProjects` isn't a list of paths. No file, or no links, is no finding. An anonymous 404 can't tell no file from a repo gone private, renamed, or misspelt in the list: that repo's own links go unchecked, and a link into it reads as a sibling with no `projectId`. **The cache:** public repos' files come from `raw.githubusercontent.com`, anonymously, into `/var/cache/co-index/links.json` (`0644`: `fetched_at`, `attempted_at`, the `raw` base, each repo's `projectId` and `linkedProjects`). It's refreshed when 6 h old, or at once when it doesn't hold the list's public repos or base. A failed refresh (an error, a body cut short, 40 s spent, give or take a slow name lookup, which no budget can cut short) is unknown: the old cache stands, all or nothing, retried after 1 h, and a repo it doesn't hold yet is skipped. No good fetch in 24 h is `links:cache`. **observo and provisioner are private and hand-listed** in `cohort.json` with when and where they were read (no token: D18), so a change there goes unseen until someone re-reads it and edits the list. **Exits:** Qdrant refusing the connection, any HTTP error but 401, 403 and 404, an unreadable reply, a handshake cut short, or 30 s spent is exit 2, no finding (the check-in runs it only after its own read returned 200). A 401, a 403 or a certificate that fails verification is exit 3, since the check-in read the same URL and key a moment before: that, any other failure, and the check-in's `timeout 120`, are `links:check`. Read the cache with `jq . /var/cache/co-index/links.json`; delete it to force a refresh. |
| `index-inflight.sh` | the patching knob's `inflight` (#9, #41): prints how many writes Qdrant served and how many batches Ollama embedded in the last 5 min, so a step waits out a client's index run, this host's own included (D20). A batch is an embed request of 10 inputs or more, or of 10 s or more, or 10 inputs since the last request (one still running), or, when none of those counted, 50 inputs in the window from smaller requests (the re-embed gate's `--batch 8` stream); a search is 1 input and the engine fingerprint 5. Ollama's count is #41's: a run can embed for over 5 min between upserts. It reads `qdrant.service`'s and `ollama.service`'s journals, which `exedev` reads through group `adm`, never `docker logs` (#18). It first logs one request in each, Qdrant's unauthenticated with a unique user agent, Ollama's to a unique path nothing serves, and exits 1, printing no count, unless both markers show: a silent log isn't an idle one. It also exits 1 when journald reports dropping either unit's lines in the window, or when Ollama's lines aren't in the format measured. The patching skill records only the exit code: on exit 1, run it by hand, as `exedev`, and its stderr names the cause. |
| `qdrant-recovery.sh` | Qdrant's recovery point and check for the steps `patching-hosts` doesn't run: a Docker restart, a Qdrant upgrade, an engine change (#9, #30). A patching run takes no snapshot here: the knob's `backup` line has `recovery-point.sh` start `qdrant-backup.service` for it ([Backup](#backup)). `sudo qdrant-recovery.sh snapshot` writes the point counts and a full snapshot, copied **out of the container** (`--rm` discards its snapshots directory), mode 600, with the sha256 for the owner's off-node copy. `sudo qdrant-recovery.sh check <counts file>` after a step that stopped Qdrant: fails on a collection gone or emptied, or a real query with no hits. A list or count call that fails stops it there, naming the call, and curl's exit when curl failed, never as a loss (#43). A patching run's counts file, from its recovery point, works too, and adds the real query the skill's check doesn't run. The query's embed waits `EMBED_T` seconds (60), up to 3 tries on a timeout only: Ollama serialises embeds, so a client's index run can queue it. Set it after `sudo` (`sudo EMBED_T=180 qdrant-recovery.sh check …`): `EMBED_T=180 sudo …` loses it to sudo's `env_reset`, and the check runs at 60 s. `qdrant-recovery.sh query`, with no `sudo`, is a search alone (#40), for the knob user, through the [read-only key](#read-only-key). It takes no counts file. It picks the largest `codebase_` collection by its info's `points_count`, scrolls one point with its stored vector, and searches with that vector. It calls no Ollama (#46): a client's index run holds Ollama's one queue for minutes, and the line used to fail on a healthy Qdrant. `ollama.service` has its own `health` line, and `check` still embeds. It keeps to 20 s of limits under a knob command's 60 (`timeout -k 10 60`): the list and the info calls share 10 s, 5 s at most a call, then the scroll has 5 s and the search 5 s. Exit 0 means the scrolled point came back at the top. A tie at the top score counts, because duplicate chunks share a vector. An empty collection, a point with no stored vector, or a search that ranks another point first fails by name. |
| `apt-preferences.d/tailscale` | scopes `pkgs.tailscale.com`, which the knob follows: the site at 100, below Ubuntu, and `tailscale` and its keyring at 600 (#9). |
| `apt-sources.list.d/nodesource.sources`, `apt-preferences.d/nodesource` | Node 26 from NodeSource, for this repo's own SocratiCode client and nothing else (D20, #18): the `node_26.x` source, and pins that hold the site at 100 and `nodejs` at 600. The knob follows `deb.nodesource.com`. Installed and checked by `scripts/nodesource.sh`, never by the lines below: apt can't use the source before the key is in place. See [Node](#node). |

**The disk GC is not in `deploy/`** (#16). It is Provisioner's cohort GC and headroom sensor, pulled and installed by the vendored `maintaining-host-disk` skill, which also updates and removes it. Never edit the installed copy. Its units are `cannobserv-disk-gc.timer` (daily) and `cannobserv-disk-headroom.timer` (every 10 min), and its journald drop-in caps the journal at 512M. This host's own files are in `/etc/cannobserv/disk-gc/`:
- `disk-gc.conf`: the template's tiers plus `worktrees` and `docker`. `docker` is on because `ollama-slim` is built here; it never removes a container, a volume or a tagged image. The lines are 85/80, and patching-hosts reads them as its floor.
- `checkin.key`: the `co-index` tenant's key, copied from `status.env`.

`/`'s headroom pages on `co-index-disk-headroom`, not on the check-in.

**The `co-index` tenant's co-status key is in three files**, each `0600 root:root`, never in git, all holding one value: `STATUS_API_KEY` in `/etc/socraticode/status.env` (the check-in), `/etc/cannobserv/disk-gc/checkin.key` (the headroom sensor) and `/etc/patching-hosts/status-checkin.key` (the knob's patch-due check, #77, and the backup unit, #93: systemd hands each its own copy). **A rotation replaces all three**: once co-status refuses the old key, a copy left on it fails quietly. `index-checkin` still exits 0, and only the missed check-in alerts. Then read each consumer's next check-in for co-status's `202`, not the host's verdict, which may be `alert`: `journalctl -u index-checkin -n 20` shows `index-checkin: 202 …`, `journalctl -u cannobserv-disk-headroom -n 20`, `journalctl -u patching-hosts-due -n 5` and, weekly, `journalctl -u qdrant-backup -n 5` show `checked in … HTTP 202`. A refused key shows a 4xx in the same place.

**The patch-due check is not in `deploy/` either** (#77). `patching-hosts-due.timer` starts `patching-hosts-due.service` hourly at `:00:30`, and 5 min after a boot: a root oneshot that reads the knob's cadence (`probe.sh --cadence-only`, about 0.05 s), plus one full reading, the daily report's (lists refreshed into a temp dir, about 12 s), in the first hour after a window closes with nothing on record since, and checks in to co-status's `co-index-patch-due` monitor (CannObserv/status#207), with the key above through `LoadCredential=`. `ok` and `due` are quiet. `missed` and `no-run` page once a window closes with something owed and no run; `unreadable`, `knob` and `test` page too. It never starts a run: that stays a session's, in a window. The vendored `patching-hosts` skill renders the units: `sudo bash skills/patching-hosts/scripts/install-due.sh --host co-index`, again after a skills bump that moves them (`--check` says what would change). Never edit the installed copy. Run both from the deploy checkout, `/home/exedev/index`, never a worktree: `ExecStart=` keeps the script's and the knob's paths as it ran, so a worktree's install breaks when the worktree is removed, and co-status reads only *missing*. From there, a pull or a skills bump changes the next hour's check. What it would send: `sudo bash skills/patching-hosts/scripts/patch-due.sh --host co-index --print`, which sends nothing. What it sent: `journalctl -u patching-hosts-due -n 5`. **A run's directory is its record**: the check dates the last run by `/var/backups/patching-hosts-<UTC>/`, so when a recovery point's retention ends, delete the files inside it, as `recovery-point.sh`'s NEXT says, and keep the directory: the probe still dates an emptied one, by its name. #31's, gone by 2026-11-27 (its stated retention; `/var/backups` last changed then), left the 2026-10-23 run as the last on record, and the host read seven weeks overdue. Reference: `skills/patching-hosts/references/due.md`.

**On `co-index` the image keeps its own tag, `socraticode/ollama-slim:<version>`**, the version the Dockerfile pins (#11).
replicator#88 records that the `ollama/ollama:latest` tag is load-bearing,
because `ensureOllamaContainerReady` guards on presence alone —

```js
const { stdout } = await run("docker", ["images", "--format", "{{.Repository}}:{{.Tag}}", OLLAMA_IMAGE]);
return stdout.includes("ollama/ollama");
```

— so an untag, or a `docker image prune -a`, silently re-pulls 9.19 GB. That is
true on a host where **SocratiCode** manages the container. It does not apply
here: systemd owns this container and `ollama-run.sh` names the image
explicitly, and every cohort client runs `OLLAMA_MODE=external` and manages no
container at all. Keeping our own tag stops a locally-built image from
impersonating upstream's. Built, from the checkout's root:

```bash
sudo docker build --pull --no-cache -t socraticode/ollama-slim:0.34.0 deploy/ollama-slim
uv run pytest tests/deploy/test_ollama_image.py
```

**`--pull --no-cache`, so the CA bundle is today's (#13).** The `ollama`
stage is pinned by digest, so this never changes `/usr/bin/ollama`, and a
rebuild at the same version is no engine change. `ubuntu:24.04` and its
`ca-certificates` aren't pinned. The image's Go 1.26 trusts its bundle as
given, so a stale base or a cached apt layer keeps a root distrusted since
the build: the 2026-10-17 build kept `emSign ECC Root CA - G3` after the
eMudhra compromise (CannObserv/processor#66). The test parses the built
image's bundle and fails on any root it lists as distrusted. Then restart
`ollama.service`, and `engine-fingerprint.py check` passes: it compares
vectors, not image IDs.

Docker loads its own roots once per process, so after a host store fix,
**restart `docker.service` before any pull**. That restarts `qdrant`,
`ollama` and `otelcol` too (`Requires=docker.service`): take
`qdrant-recovery.sh snapshot` first and run `check` after.

**Measured on this host, 2026-09-11**, reproducing replicator#88 independently:
9.18 GB → **221 MB**, and against the same volume, model and prompt the two
images' embeddings are **bitwise identical** (`max abs diff 0.0`, cosine 1.0).
So the slim image is not a backend change and fragments nothing under D7.
Removing the stock image and pruning reclaimed **8.8 GB** (14 G → 5.2 G used).

## Read-only key

Qdrant has a second key, read-only, for the patching knob's `recovery` line (D22, #40). Knob commands run as the knob user, never root, and the admin key is root-only. The read-only key lists collections, reads their info, queries and counts. Every write gets 403. It lives in `qdrant.env`, beside the admin key, and in `/etc/socraticode/qdrant-ro.key`, `0640 root:qdrant-ro`. `/etc/socraticode` is `0750 root:qdrant-ro`, and `exedev` is the group's member. **It never goes to a client**: they keep the admin key ([installing-the-key.md](../docs/installing-the-key.md)).

**Qdrant reads it only at a start, and any start takes it**: a crash, a Docker restart, a patching step. The cert renewal no longer restarts Qdrant (#52). So mint it in the window you restart in, never ahead of one. Minting and rotating are the same command:

```bash
index-inflight.sh                               # 0, or wait
sudo qdrant-recovery.sh snapshot                # the recovery point (the owner's rule)
sudo bash scripts/qdrant-ro-key.sh mint exedev  # from the checkout
sudo systemctl restart qdrant
```

Then check it, in this order:
- `sudo qdrant-recovery.sh check <the snapshot's counts file>`: the admin key still works, and nothing was lost.
- `time sudo runuser -u exedev -- timeout -k 10 60 sh -c '/usr/local/bin/qdrant-recovery.sh query'`: the knob's own route (`knob.md`, `_probe-lib.sh`'s `knob_cmd`). Exit 0, well under 60 s.
- A write with the read-only key gets 403. This one is a no-op with any key: a collection that doesn't exist. The admin key would answer `200` with `"result":false` (measured on v1.20.0):
  ```bash
  sudo bash -c 'curl -sS -o /dev/null -w "%{http_code}\n" -X DELETE \
    -H @<(printf "api-key: %s\n" "$(cat /etc/socraticode/qdrant-ro.key)") \
    https://index.taild0fb76.ts.net:6333/collections/ro-key-probe'   # 403
  ```
- One client's `codebase_search`.

A rotation takes the same steps, and touches no client.

## Installing a change

Every file in `deploy/` except this README, `setup.sh.template` and
`ollama-slim/Dockerfile` is installed as a file. After any change to `deploy/`,
from the checkout's root:

```bash
sudo install -m 755 deploy/*.sh deploy/*.py /usr/local/bin/
sudo install -D -m 644 deploy/engine-fingerprint.json /usr/local/share/co-index/engine-fingerprint.json
sudo install -D -m 644 deploy/cohort.json /usr/local/share/co-index/cohort.json
sudo install -D -m 644 deploy/otelcol.yaml /usr/local/share/co-index/otelcol.yaml
sudo install -m 644 deploy/*.service deploy/*.timer /etc/systemd/system/
sudo install -D -m 644 deploy/needrestart.conf.d/index.conf /etc/needrestart/conf.d/index.conf
sudo install -D -m 644 deploy/apt-preferences.d/tailscale /etc/apt/preferences.d/tailscale
sudo systemctl daemon-reload
uv run pytest tests/deploy/test_installed.py
```

**`install`, never `cp`.** `install` replaces the file, so a running script
keeps reading the old copy. `cp` overwrites it in place, and bash reads a
script as it runs.

A **new** unit with an `[Install]` section also needs
`sudo systemctl enable --now <unit>`: installed and loaded, a timer never fires.

`daemon-reload` restarts no container and fires no timer. A changed script
takes effect at its next start. A change to how Qdrant, Ollama or the
collector starts, `otelcol.yaml` included, takes effect at the unit's next
restart, which is a separate decision.

`test_installed.py` maps every tracked file in `deploy/` to its install path.
On co-index it fails on any file that differs, is missing, has the wrong mode
or owner, or is not loaded, and on any unit with `[Install]` that is not enabled
and running, and prints the command that fixes it. Everywhere, CI included, it
fails on a new file in `deploy/` until the file is mapped, and on install lines
above that no longer install exactly what is mapped.

## Node

Node is client-side only: SocratiCode for this repo, on this host (D20). No
store unit or deploy script runs `node`, `npx` or `npm`, and
`test_nodesource.py` fails on any that does. The line is pinned in
`deploy/apt-sources.list.d/nodesource.sources` (`node_26.x`); moving it is a
deliberate edit, with `EXPECTED_MAJOR` in the test.

**`exedev` is out of group `docker` first** (D20). That means the database
and every running process: one started before the change keeps the group, and
so does everything it starts. The install refuses while either holds it. On
2026-11-06, after `sudo gpasswd -d exedev docker`, three still did (#18):

- **the VS Code server.** Reloading the window doesn't restart it. Run
  "Remote-SSH: Kill VS Code Server on Host…" from the client, or
  `pkill -u exedev -f '\.vscode-server'` from an ssh shell, then reconnect.
- **an orphaned VS Code CLI** (`code-<hash> … agent host`, parent PID 1),
  from an older build. Stop it with `kill <pid>`.
- **the user manager**, which linger keeps up since boot, with its session
  D-Bus: `sudo systemctl restart user@1000.service`. A session started by
  exe.dev's `guestd` sits in `init.scope`, outside it, and survives.

Then `id -nG` shows no `docker`, and `ps -u exedev -o pid=,supgid=` lists
no process holding its gid (`test_host_access.py`).

```bash
sudo bash scripts/nodesource.sh install   # refuses a key that isn't NodeSource's
bash scripts/nodesource.sh check          # key, source, pins, candidate, /usr/bin/node
```

The key's fingerprint is `6F71 F525 2828 41EE DAF8  51B4 2F59 B5F9 9B1B E0B4`
(CannObserv/watcher#296, and fetched again on 2026-11-06). Updates come in
the knob's maintenance lane, as `origin deb.nodesource.com follow`. Out of
cycle, re-run `install`. To remove it:

```bash
sudo apt-get purge nodejs
sudo rm /etc/apt/sources.list.d/nodesource.sources /etc/apt/preferences.d/nodesource /etc/apt/keyrings/nodesource.gpg
sudo apt-get update
```

Removing it also means removing the knob's `origin` line, in the same change.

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
   Contents, with the new version), and start it on loopback beside the live
   one:

   ```bash
   sudo docker run -d --rm --name ollama-candidate -p 127.0.0.1:11435:11434 \
     -v /var/lib/ollama/models:/root/.ollama/models:ro socraticode/ollama-slim:<new> serve
   sudo cat /etc/socraticode/qdrant.key \
     | python3 -I scripts/reembed.py --ollama http://127.0.0.1:11435 --dry-run --sample 24
   ```

2. **No drift** (every collection `PASS`): set the tag in `ollama-run.sh`,
   install, and restart `ollama.service`. Then recapture the fingerprint (its
   row in Contents), commit, and install it, and run `index-inflight.sh`: it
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

## Collector

`otelcol.service` receives the cohort's Claude Code telemetry (D21, #33):
OTLP/HTTP on `:4318`, on the tailnet address only, with **no ingest auth**
(D4's terms: the ACL bounds who can send, the port only accepts writes).
Clients are turned on per VM, in `~/.claude/settings.json`, never from this
repo: the block is under "Clients" below, confirmed by the pilot (#34).

**What it writes.** `tool_result` and `api_request` events, and the
`claude_code.active_time.total` metric, each through an allowlist of
attributes. `deploy/otelcol.yaml` is the list, and
`tests/deploy/test_otelcol_pipeline.py` runs it in the pinned image. Every
other event, metric and attribute is dropped before the write, traces have no
pipeline (the port answers 404), and known token shapes are masked: shapes,
not secrets, so `user:pass@host` in a URL or a cloud provider's key is written
as sent. A kept value is cut at 4096 bytes, so a long `tool_parameters` or
`tool_input` may not parse as JSON: read it as text.

**An MCP call** is `tool_name` `mcp_tool` whatever its server. The server and
the tool are in `tool_parameters`, as
`{"mcp_server_name":"…","mcp_tool_name":"…"}`, and SocratiCode's server is
`plugin_socraticode_socraticode` (or `socraticode`, standalone). Only
SocratiCode's calls keep `tool_input` (D21). `tool_parameters` in any other
shape goes with `tool_input`, so an `mcp_tool` record without it means the
client changed its shape: the keep rule needs the new one. Records written before #54's
install keep neither field, so no MCP call before then can be identified.
Count index calls by `tool_parameters`, never by grepping for `codebase_`:
that matches Bash command text.

**Where.** `/var/lib/otelcol`, `0700 root:root`:

| File | What |
|---|---|
| `events.jsonl`, `metrics.jsonl` | the active files. One line per export, OTLP/JSON: `{"resourceLogs":[…]}` or `{"resourceMetrics":[…]}` |
| `events-<UTC>-size.jsonl` | rotated at 8 MB, waiting for the retention run. At most 8 per signal: the exporter deletes the oldest past that. One export over 8 MB is refused whole |
| `archive/events-<UTC>-size.jsonl.zst` | compressed by the retention run: a standard zstd stream, with the rotated file's mtime. In a subdirectory because the exporter deletes, as a backup of its own, any such file left beside the rotated ones |
| `.retention-ok` | the retention run's stamp, which the check-in reads |

```bash
sudo ls -la /var/lib/otelcol
sudo sh -c 'zstd -dcq /var/lib/otelcol/archive/events-*.jsonl.zst; cat /var/lib/otelcol/events-*-size.jsonl /var/lib/otelcol/events.jsonl' 2>/dev/null | wc -l
```

**The exporter creates its files `0644`** and has no option for it
(0.165.0). The directory is what keeps other users out, and
`otelcol-run.sh` resets it to `0700 root:root` at every start. The retention
run sets every file `0600`. A copy made elsewhere must not keep `0644`.

**Retention** (`otelcol-retention.timer`, daily 03:30 UTC):

- compresses each rotated file (`zstd -19`) into `archive/`, and removes the original;
- prunes a compressed file 90 days after its last write. A file goes whole,
  so a record can outlive 90 days by one file's span;
- holds the directory to **1 GiB** by deleting the oldest compressed files.
  The pilot puts ten VMs over 90 days at about 140–220 MB on disk ("Sizes",
  #34), so the cap is a backstop of 5–8 times that.

Run it by hand with `sudo systemctl start otelcol-retention.service`, and
read it with `sudo journalctl -u otelcol-retention -n 5`.

**The check-in's findings:**

| Finding | Means | Do |
|---|---|---|
| `otel:collector` | an empty export to `:4318` wasn't answered `200`. It proves the listener, not the write: a collector that refuses real exports still answers an empty one. The three below are the writes | `systemctl status otelcol`, `sudo journalctl -u otelcol -n 50` |
| `otel:write` | in the last 11 minutes the exporter refused exports, and their clients got `503`: the disk full, `/var/lib/otelcol` unwritable, a rotation that couldn't rename, or one export over 8 MB. The message counts them and ends with the last one's error (#47) | the error says which. A full disk is `co-index-disk-headroom`'s too. `sudo ls -la /var/lib/otelcol`; for `exceeds maximum file size`, find the client by `cohort.host` in the newest files. Clients retry a `503`, then drop the batch |
| `otel:memory` | in the last 11 minutes the memory limiter (160 MiB) began refusing data, and clients got `503`. It counts spells, not exports: it logs once when it starts refusing (#47) | a burst of large exports, from several VMs at once. `sudo journalctl -u otelcol --since -15min \| grep -c 'Refusing data'`. A burst far past it can OOM-kill the container, which logs nothing (below) |
| `otel:journal` | the check-in couldn't read `otelcol`'s journal in 30 s, so it can't say whether anything was refused | `sudo journalctl -u index-checkin -n 20`, `journalctl --disk-usage` |
| `otel:bytes` | the directory is over 512 MiB, half the cap | a client is flooding, or "Sizes" is out of date. `sudo du -sh /var/lib/otelcol`, then find the sender by `cohort.host` in the newest files. Past 1 GiB the oldest data goes |
| `otel:retention` | the retention run hasn't succeeded in 36 hours | `systemctl list-timers otelcol-retention.timer`, `sudo journalctl -u otelcol-retention -n 20`. Until it runs, nothing is pruned, and rotated files past the 8th are lost uncompressed |

**How `otel:write` and `otel:memory` hear a refusal** (#47). Each refusal was provoked on the pinned image, and the check-in matches the exact lines it logged. Every `otelcol` journal line is priority 6, whatever its level, because `docker run` runs attached, so the level is matched in the text: `<UTC>\t<level>\t<caller>\t<message>\t{…}`. The match is on the level and the message, `error` `Exporting failed. Rejecting data.` and `warn` `Memory usage is above soft limit. Refusing data.`, never on the caller's line number, which an image update moves. `test_otelcol_pipeline.py` provokes two of them on the image, so an update that rewords one fails there before it runs. **Known limits:**
- **An OOM kill logs nothing from the collector.** 24 exports of 4.8 MB in parallel killed the 256 MiB container (#47). `Restart=always` brings it back in 5 s, and `otel:collector` hears it only if a check-in lands in those seconds. A crash loop ends at `StartLimitBurst`, failed, and is heard.
- **Permissions changed under an open file go unheard until the next rotation.** The exporter keeps writing through its open descriptor, then fails at the rename, which is `otel:write`.
- **It hears only what journald keeps** (inferred from systemd's defaults, not measured). Each refused export writes 65 lines: its header and 64 of stack trace. journald's default rate limit, 10,000 lines per 30 s per unit, suppresses the rest of a burst past about 150 refusals, so the count can be low, though the finding still fires. On a nearly full `/`, journald's `SystemKeepFree` (15%, at most 4 GB) shrinks the persistent journal, so a disk-full line may not be kept: `co-index-disk-headroom` pages at 80% first.
- **It hears only what reaches `:4318`.** A client whose export fails before that (an ACL miss, DNS) logs nothing here.
- **Per-VM silence isn't monitored.** One VM is silent most hours (#34), so a staleness finding would fire on a normal week. The usage report's gaps are where it shows.

**First install.** Outside a patching window, with `index-inflight.sh` at 0
(the pull and the start share the host with a client's index run). Qdrant and
Ollama don't restart: `systemctl show qdrant ollama -p Id -p InvocationID` and
`sudo docker inspect qdrant ollama --format '{{.Name}} {{.State.StartedAt}}'`
read the same before and after. Not `NRestarts`, which counts only
`Restart=`'s restarts: an explicit start, a `systemctl restart` or Docker's,
resets it to 0, so a healthy unit reads 0 before and after whether or not it
restarted (#53).

```bash
sudo docker pull "$(sed -n 's/^  \(otel\/opentelemetry-collector-contrib:.*\)$/\1/p' deploy/otelcol-run.sh)"
# then the lines under "Installing a change", and:
sudo systemctl enable --now otelcol.service otelcol-retention.timer
sudo ss -ltnp 'sport = :4318'                     # the tailnet address only
curl -sf -o /dev/null -w '%{http_code}\n' -H 'Content-Type: application/json' -d '{}' http://index:4318/v1/logs   # 200
sudo systemctl start otelcol-retention.service   # the first stamp
```

The retention run comes after the `200`: `enable --now` returns before the
unit has created `/var/lib/otelcol`, and a run that finds no directory fails.
It needs `zstd`, which the image ships (`initramfs-tools-core` depends on
it): a host built without it fails the run by name.

Install `index-checkin.sh` with the rest: its first run after that expects
the collector up and the stamp written, or it reports both.

**Update.** The image is a version and a digest (`otelcol-run.sh`), and a
patching run never touches it (the knob's `owner` line). Update for a reason:
a fix, or a CVE in the receiver. There is no storage to migrate, so it is one
restart:

1. Pin the new version and its digest in `otelcol-run.sh`. The digest is the
   tag's multi-platform index, from the registry (`sudo docker buildx
   imagetools inspect otel/opentelemetry-collector-contrib:<version>`).
2. `sudo docker pull` it (the line above), then `uv run pytest
   tests/deploy/test_otelcol_pipeline.py tests/deploy/test_otelcol_run.py`.
   The pipeline tests run the **new** image with the tracked config: a
   release that renames an attribute path, a function or the rotated files
   fails here, before it runs. Read the release's changes to the file
   exporter and to OTTL either way.
3. Commit, install, and `sudo systemctl restart otelcol.service`. Clients
   lose what they send in those seconds, and nothing else (D9).
4. `uv run pytest tests/deploy/test_installed.py`, the knob's `health` line,
   and the next check-in.

**Rollback:** the old pin, install, restart. The old image stays on disk
until it is removed by name: pulled by digest it isn't dangling, so neither
`sudo docker image prune` nor the disk GC's `docker` tier takes it. Once the
new one has run for a while, `sudo docker rmi
otel/opentelemetry-collector-contrib@sha256:<old digest>`.

### Clients

**Each VM turns itself on,** in its own `~/.claude/settings.json`, as that
file's `env`. Never in a repo's settings: Claude Code ignores `OTEL_*`
exporters there. This is the block the pilot confirmed on co-index (#34, from
2026-11-23 to 2026-12-03). `<vm>` is the VM's name, as `co-index` is here.
If the file already has an `env`, add these keys to it.

```json
{
  "env": {
    "CLAUDE_CODE_ENABLE_TELEMETRY": "1",
    "OTEL_LOGS_EXPORTER": "otlp",
    "OTEL_METRICS_EXPORTER": "otlp",
    "OTEL_METRIC_EXPORT_INTERVAL": "300000",
    "OTEL_EXPORTER_OTLP_PROTOCOL": "http/protobuf",
    "OTEL_EXPORTER_OTLP_ENDPOINT": "http://index:4318",
    "OTEL_LOG_TOOL_DETAILS": "1",
    "OTEL_METRICS_INCLUDE_REPOSITORY": "true",
    "OTEL_METRICS_INCLUDE_VERSION": "true",
    "OTEL_METRICS_INCLUDE_ACCOUNT_UUID": "false",
    "OTEL_RESOURCE_ATTRIBUTES": "cohort.host=<vm>"
  }
}
```

**What's in it:**
- **The design's list (§ Clients), plus `OTEL_METRICS_INCLUDE_ACCOUNT_UUID=false`,**
  so account IDs never leave the client.
- **No client switch** exists for `user.email`, `organization.id`, `user.id`
  or `terminal.type`. The collector's allowlist drops them.
- **The content gates stay unset:** prompts, responses, tool output and raw
  API bodies. `tests/deploy/test_client_block.py` holds the block to the
  design's list and to `otelcol.yaml`'s port.

**When it takes effect:**
- **Only sessions started after the change export.** Reload the editor window.
- **The VM's records then arrive** with its name in `cohort.host`.
  Check from co-index, by the attribute, not the name anywhere in a command:
  `sudo grep -c '"key":"cohort.host","value":{"stringValue":"<vm>"}' /var/lib/otelcol/events.jsonl`.
- **It needs `:4318` in the live ACL** (above). Until then the client's
  exports fail, and nothing on this host hears about it. By Claude Code's
  monitoring docs (not tried here), `claude --debug-file <path>` on the VM
  shows them as `[3P telemetry]`.

**Which clients are confirmed:**
- **The VS Code extension** (2.1.330 and 2.1.334): every editor session
  exported. The only sessions with no data are four short headless runs on
  2026-11-27 (19:09–19:21Z), from #54's capture work, which sent to a
  loopback capture by design.
  The exports were `http/protobuf`, read by `Content-Type` on the wire on
  2026-12-03.
- **The CLI is not confirmed.** co-index's is 2.1.309, and it exported nothing
  to `:4318`. #54's loopback capture showed it sends the same MCP shape as
  the extension.
- **Claude Code ≥ 2.1.310** is needed for `agent_id`. Subagents share their
  parent's `session.id` and `prompt.id`, and `agent_id` tells them apart. No
  record carries `parent_agent_id` (2.1.330 to 2.1.334).

**What the client does:**
- **It cuts some Bash `tool_input` short** before sending, by a rule its
  documentation doesn't give (it says 512 characters; the data disagrees).
  On co-index (one read, 2026-12-03T18:05Z), 333 of 886 Bash records arrived
  with `tool_input` shorter than their `tool_input_size_bytes`, each cut to at
  most 141 characters of command, at least 233 of them multi-line. Commands of
  up to 509 characters came whole. Read the
  command from `tool_parameters`' `full_command`, which arrives whole up to
  the collector's 4096-byte cut.
- **`CLAUDE_CODE_ENABLE_TELEMETRY=1` reaches Bash subprocesses,** but no
  `OTEL_*` variable does. A subprocess exports nothing on its own.

### Sizes

**Measured by the pilot on co-index** (#34), sized on its two heavy days of
work. The light days, 2026-11-28 and 2026-12-03 (66 records, and 139 by 17:51Z), are
left out.
- A day's bytes are the file's, shared out to each record by its size.
- "Compressed" is `zstd -19 -T1` on a copy, as the retention run does it.

| | 2026-11-26 | 2026-11-27 |
|---|---:|---:|
| `api_request` records | 185 | 707 |
| `tool_result` records | 171 | 683 |
| `events.jsonl` bytes | 610,892 | 2,576,384 |
| compressed | 50,164 (12.2×) | 205,319 (12.5×) |
| `metrics.jsonl` bytes | 5,524 | 18,644 |

**Per event, on disk:**
- `api_request` is about 1.3 KB.
- `tool_result` is about 2.3 KB, most of it the Bash command.
- Metrics compress about 24× (the whole `metrics.jsonl`, all days).

**Ten VMs for 90 days.** Each VM is assumed to work like co-index's heavy days,
every day. "Mean" is the mean of the two days; "peak" is the heavier one.

| | mean | peak |
|---|---:|---:|
| uncompressed, a day | 16 MB | 26 MB |
| compressed, a day | 1.3 MB | 2.1 MB |
| compressed, 90 days | 115 MB | 186 MB |
| on disk, with a day's files waiting for the retention run | ~140 MB | ~220 MB |
| records, 90 days | 786,000 | 1,251,000 |
| memory for a full report read (~3.5 KB a record) | 2.8 GB | 4.4 GB |

**Against the design's estimate** (5–10 MB a day uncompressed, about a tenth
compressed): 1.6–2.6 times its high end uncompressed. Compression did better
than assumed: 12.5×, not 10×.

**Against the limits:**
- **The cap:** 1 GiB holds 90 days with 5–8 times room. `otel:bytes` (512 MiB)
  isn't reached. The cap stays.
- **The disk alert** (80% of `/`, about 10 GB away on 2026-12-03): telemetry
  takes about 2% of that.
- **Rotation:** at ten VMs the 8 MB file rotates every 7–12 hours. If the
  retention run stops, the exporter's 8 rotated files hold 2.5–4 days.
  `otel:retention` fires at 36 hours, before any file is lost.
- **Memory is the limit, not disk.** A full 90-day read needs 2.8–4.4 GB, and
  about 5 GB was available beside Qdrant and Ollama on 2026-12-03. Read with
  `--since` ("Usage report").

**How far to trust it:** the heavy days were one operator burning down an
epic with subagents, and a quieter VM writes less. Measure again in the
rollout's first month.

## Usage report

`scripts/usage_report.py` (#36) reads the collector's records and writes the
telemetry design's report (§ Report) to `data/` in the checkout. **It never
runs as root:** the read happens through `sudo` at the call, and the script
reads stdin. D21 stays as it is: no group, and no change to the directory's
mode.

```bash
sudo sh -c 'zstd -dcq /var/lib/otelcol/archive/events-*.jsonl.zst; cat /var/lib/otelcol/events-*-size.jsonl /var/lib/otelcol/events.jsonl' 2>/dev/null \
  | uv run scripts/usage_report.py -                # add --sample 120 for #37's sample
```

**Memory: about 3.5 KB a record, roughly 2.4 times the input** (measured
2026-11-27 on synthetic input: 80,000 records in 297 MB and 21 s). Ten VMs
over 90 days come to 0.8–1.25 million records ("Sizes", #34), or 2.8–4.4 GB
of memory, on the host Qdrant and Ollama share, with about 5 GB available.
For a routine
read, pass `--since YYYY-MM-DD`: older records are dropped as they load. Run a
full read with `free -m` in hand.

**`data/` is git-ignored, `0700`, and each file is `0600`.** The design
accepts the output in the checkout. The real calls stay there: never commit,
post or quote them. Issue comments carry counts, shapes and timings only.
**The one exception is the labeller** (2026-12-05, #58): it receives each
sampled call's patterns with their flags, and context tags, from every
cohort repo, private ones included. Nothing else goes ("The
sample's labels", below). Each run rewrites every file it writes, refusing
to write through a symlink. It never touches `labels.csv`,
`ambiguous-labels.csv` or the `jev-*` files. `label-sample.csv` stays until
the next `--sample`.

| File | Holds | Text from the calls? |
|---|---|---|
| `report.md` | the summary: counts, classification beside the agreement line, efficiency, with the caveats | no |
| `counts.csv` | per host, repo and period: `measure`, `value`, including `codebase_search_linked_share` | no |
| `classification.csv` | grep-like calls by class, `rules` and `final` passes, `all` and per period | no |
| `efficiency_calls.csv`, `efficiency_requests.csv` | per call, by tool and class; per `prompt.id`, by path (index-only, grep-only, both, neither, and `unidentified` for a request with an `mcp_tool` call of unknown server) | no |
| `ambiguous.csv` | what the rules left ambiguous and no model label resolves, each with its `prompt.id`'s other calls | **yes** |
| `label-sample.csv` | `--sample N`: grep-like calls drawn by `--seed`, unlabelled, for the labeller | **yes** |
| `jev-payload.json` | `label_sample.py --dry-run`, not a run: what may go to the labeller | **yes**: patterns |
| `jev-unsent.csv` | `label_sample.py --dry-run`: calls held back, with why | no |
| `jev-votes.csv` | `label_sample.py --send`: the votes for each class per `tool_use_id`, Jev's label if unanimous, the model | no |
| `labels.csv` | `label_sample.py --send`: `label-sample.csv` labelled, plus `source` | **yes** |

**Read it this way:**
- **Periods** split at `docs/usage-markers.json`'s reach for the host or the
  repo ([convention](../docs/usage-markers.md)). If nothing reached a host and
  repo, that pair has a single period, `unsplit`.
- **An index call** is `mcp_tool` naming SocratiCode's server in
  `tool_parameters`. An `mcp_tool` record without that shape is
  `mcp_unidentified`, and its period's `index_calls_floor` is 1. That's every
  MCP call before #54's install (2026-11-27T19:44:20Z). The boundary is in the
  code, by shape, and is no marker.
- **Bash.** Commands are read from `full_command`, or from `tool_input` when
  the 4096-byte cut breaks it. A `grep` or `rg` reading a pipe filters another
  command's output and counts as `bash_filter`, not as a look-alike.
- **A read sweep** is 3 or more Reads in one `prompt.id` before any search
  (`--sweep-reads`).
- **Look-alikes and follow-ups are split by class.** For example,
  `lookalike:bash_search:exact|semantic|ambiguous` and
  `followup:grep_after_search:<class>`. A total alone is no finding: an
  exact-string grep is correct use.
- **Sibling access is split by route** (`sibling:clone`, `sibling:fetch`,
  `sibling:read`), beside `codebase_search_linked`.
- **Agreement** sits on every `classification.csv` row, and beside each
  classification table in `report.md`. That section's heading reads
  "provisional" until a trend is established.
- **Subagents** share their parent's `prompt.id`, so their calls count
  under `subagent:` measures (`subagent:lookalike:grep_tool`, and so on).
  Sweeps and follow-ups are the main thread's. Paths and classes take
  every call.
- **A prompt that spans a marker** credits each follow-up to its grep's
  period, and a sweep to the period of the Read that completes it.
- **Classes.** Rules decide `exact` and `semantic`; the rest is `ambiguous`.
  The examples are in `tests/report/test_usage_report.py`, all synthetic. A
  plain word that isn't on the common-noun list (`COMMON`) stays ambiguous,
  since it may be the project's own term.

**The model pass is a file out and a file back,** with no API call:
1. The session reads `ambiguous.csv`.
2. It writes `ambiguous-labels.csv` with the columns `tool_use_id` and
   `label` (`exact` or `semantic`; other columns are ignored).
3. The next run folds the labels in.

**The sample's labels** (#37; amended 2026-12-05, #58: the design's
§ Report → Confidence; scripted by #62). TypeSafe Jev, an external service,
labels `label-sample.csv`, as the checkout's user, never as root:

```bash
# first, a report run with --sample N (above)
uv run scripts/label_sample.py --dry-run         # sends nothing
# read data/jev-payload.json and data/jev-unsent.csv
set -a; . ./.env; set +a
uv run scripts/label_sample.py --send            # --force replaces labels.csv
```

1. **The dry run** writes `jev-payload.json`, every call that may leave,
   and `jev-unsent.csv`, the calls held back with why. It needs no key.
   Per call, only this leaves:
   - its patterns, each with its binary and `-F`/`-w` flags (`grep -Fw`);
   - a `find` or `Glob` pattern cut to its last path segment;
   - its context tags, below.

   No command text, search path, prompt text, host or repo name, or
   `tool_use_id` goes. A call goes as `c<row>`. A pattern goes as written,
   whatever term or path fragment it holds.
2. **The send** rebuilds the payload and refuses unless it matches
   `jev-payload.json`, so only what the dry run wrote can leave.
   - It asks Jev, `jev-1.14.0` pinned (`MODEL`), about each call 5 times, in
     shuffled orders (seeded), at most 40 calls a request.
   - A reply naming another model fails the run.
   - A label is kept only where all 5 agree.
   - It writes `jev-votes.csv` and `labels.csv`: the sample's rows, plus
     `source`. That's `jev` for a unanimous label, or `operator` with the
     label blank, for split votes and unsent calls.
   - It won't replace an existing `labels.csv` without `--force`, and it
     checks before sending.
   - Jev or a reply out of shape exits 1, and nothing is written.

**The context tags** are derived on the host, from the call and from the
calls before it in its `prompt.id` (`siblings`):

| Tag | Means |
|---|---|
| `writes first in same command` | a stage before the call's first search writes: a redirection to a file (not `/dev/…`, not `2>&1`), `tee`, `sed -i`/`perl -i`, or a here-document, whose body may write anything. So the pattern may be text the command just wrote |
| `after a file edit` | an earlier call in the prompt is `Edit`, `Write`, `MultiEdit` or `NotebookEdit` |
| `after a semantic search` | an earlier call in the prompt went to the index |

**A call stays home** in `jev-unsent.csv`, labelled by the operator, with
its `why`:
- `does not lex`: Bash that doesn't lex;
- `no search`: only filters;
- `pattern from a file`: `grep -f`;
- `context unreadable`: `siblings` doesn't name `[this call]` once;
- `not a search tool`;
- `names its host or repo`: a pattern holds its row's host or repo name as
  a word, case ignored;
- `credential-shaped`: by key prefix.

The key is `TYPESAFE_API_KEY` in `.env`: never an argument, and never
printed. Private repos' calls go to Jev too (operator, 2026-12-05). Jev
allows 80 requests and 100,000 tokens a second, and its `429` is retried
after `retry-after`. #37's 120 calls took 41,400 input tokens over 5 orders.

**Agreement.** Every run then measures the whole classifier against those
labels:
- with a Wilson 95% interval;
- counting an ambiguous call that no model label has resolved as a
  disagreement.

A trend is established only when the lower bound reaches
`--agreement-threshold`: 0.80, which #37 kept (operator, 2026-12-03). A
session model never labels `labels.csv`. Jev does, so the agreement is
against Jev, not a human. No trend reads as established on it until a human
spot-check of Jev, or a human-labelled sample, is decided (#58).

Exits 0; 1 when no record was read (a refused `sudo` reads as none); 64 on a
usage error: a bad argument; a bad label, markers or cohort file; an input
file it can't read; an `--out` it can't write; or a run as root. A label file names each `tool_use_id` once, as `exact` or
`semantic`. A row with a blank label is skipped, and columns other than
`tool_use_id` and `label` are ignored. A BOM is fine.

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

- **Read `index-inflight.sh` first, and wait for 0.** Only `apply.sh` and
  `reboot-chain.sh` read it themselves (gregoryfoster/skills#900).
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
"Installing a change":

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
