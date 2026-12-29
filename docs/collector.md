# `co-index` runbook: the telemetry collector

Part of the host runbook, [deploy/README.md](../deploy/README.md).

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
# then the lines under "Installing a change" in deploy/README.md, and:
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
- **It needs `:4318` in the live ACL** ([ACL](provisioning.md#acl)). Until then the client's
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
- **The CLI exports too** (#108), known by its version. co-index's is 2.1.309,
  and 25 records of that version arrived from co-index on 2026-12-25, after
  none during the pilot (#34). #54's loopback capture showed it sends the same
  MCP shape as the extension.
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
  `--since` ([Usage report](usage-report.md)).

**How far to trust it:** the heavy days were one operator burning down an
epic with subagents, and a quieter VM writes less. Measure again in the
rollout's first month.
