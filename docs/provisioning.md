# `co-index` runbook: provisioning and TLS

Part of the host runbook, [deploy/README.md](../deploy/README.md).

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
