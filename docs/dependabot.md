# Dependabot

What the bot proposes here, and how one of its PRs lands (#23). Config:
[.github/dependabot.yml](../.github/dependabot.yml). Guards:
[tests/ci/test_dependabot.py](../tests/ci/test_dependabot.py) (the
`adopting-dependabot` skill's asset, edited only in its ADAPT block) and
[test_dependabot_local.py](../tests/ci/test_dependabot_local.py).

## What's on

| Ecosystem | Moves | PR shape |
|---|---|---|
| `github-actions` | `uses:` tags in `.github/workflows/` | one PR per action, weekly, 7-day cooldown |
| `uv` | the `dev` group in `pyproject.toml` / `uv.lock` | one `dev-tools` PR, weekly, 7-day cooldown |
| security updates | any locked package with an advisory | one PR per vulnerable dependency, **no cooldown** |

**Off, on purpose:** `docker`, because `deploy/ollama-slim`'s digest pin is an
engine change (#11, D19); and `pre-commit`, which has local hooks only. No
block moves the uv *binary*: `pyproject.toml`'s `required-version` is a floor
(`>=0.13.5`), and CI's `setup-uv` installs the newest uv that meets it (#25).
`setup-uv` is pinned to an immutable `vX.Y.Z` tag: from v8 on upstream floats
no major, so a major-form pin would freeze where Dependabot can't see it (#26).

**Never raise that floor past the uv Dependabot runs.** Its `uv` updater
enforces `required-version` too, and on 2026-11-01 runs 0.13.5
(dependabot-core's `uv/Dockerfile`). Past it, every `dev-tools` PR fails, and
says so only in Dependabot's tab. `tests/ci/test_uv_source.py` holds both
bounds.

Nothing either ecosystem moves is installed on `co-index`. **No landing ever
restarts a service.**

## Landing a PR

`main` moves only by PRs merged on GitHub, by merge commit (#65). A ruleset
refuses any push to `main` and requires `lint`, `attest` and `test` on the PR's
head, with strict off (below). A Dependabot PR merges like any other. Its
commit carries no `gate/local`, so its PR run runs `test` on a runner (#50),
and `main`'s push run runs it again on the merge commit. **The operator
merges**, never an agent. A Dependabot PR isn't a `shipping-work` ship, so
`.skills/pr_merge`, which lets an agent merge its own ship on green (#72),
doesn't reach it.

**Nothing goes into the deploy checkout's `main`.** It moves only by
`git pull --ff-only` after a merge, and `bash .skills/doctor.sh` follows it
(AGENTS.md, "Landing", step 5). A commit made there can't be pushed, and
it makes the next pull refuse. So check the bot's commit from a detached
worktree. Paste it a step at a time; a `STOP` line means don't go on:

```bash
set -a; . ./.env; set +a
N=<pr>
B=$(gh pr view "$N" --json headRefName -q .headRefName)
pr_head() { gh pr view "$N" --json headRefOid -q .headRefOid; }
git fetch -q origin main "$B"
H=$(pr_head)

# 1. A conflict with main? Only then rebase on GitHub: with strict off, a PR
#    that's merely behind merges as it is. GitHub reads UNKNOWN while it
#    computes, just after main moves, so read until it doesn't. WAIT FOR THE
#    NEW HEAD: checks read straight after `@dependabot rebase` are the old
#    commit's green.
for _ in $(seq 30); do
  MS=$(gh pr view "$N" --json mergeable,mergeStateStatus -q '"\(.mergeable):\(.mergeStateStatus)"')
  case $MS in *UNKNOWN*) sleep 10 ;; *) break ;; esac
done
case $MS in
  *UNKNOWN*) echo "STOP: GitHub never computed the merge state ($MS); read again in a minute" ;;
  CONFLICTING:* | *:DIRTY)
    gh pr comment "$N" --body "@dependabot rebase"
    for _ in $(seq 60); do sleep 10; [ "$(pr_head)" != "$H" ] && break; done
    [ "$(pr_head)" != "$H" ] || echo "STOP: head never moved; see 'Stuck PRs'"
    H=$(pr_head); git fetch -q origin main "$B" ;;
esac

# 2. CI on that head: lint, attest, test. Then make sure it's still that head.
gh pr checks "$N" --watch || echo "STOP: red, or no checks on the new head yet; read again in a minute"
[ "$(pr_head)" = "$H" ] || echo "STOP: head moved under the watch; start again"

# 3. Read the release notes for every version in between, not the diff.

# 4. The ship gate, on the exact commit, with the host's own tests. Cleanup
#    needs --force: a CR initializes the worktree's submodules, and git then
#    refuses a plain remove, even after `submodule deinit` (#28). The tree is
#    clean here, so --force can't discard anything (ignored .venv and caches
#    don't count).
git worktree add -q --detach ".worktrees/dependabot-$N" "$H"
if ! ( cd ".worktrees/dependabot-$N" && scripts/pre-ship.sh ); then
  echo "STOP: gate red; read it, then git worktree remove --force .worktrees/dependabot-$N"
elif ! git worktree remove --force ".worktrees/dependabot-$N"; then
  echo "STOP: gate green, but the worktree remove failed; read why"
fi

# 5. The operator merges, by merge commit, only at the head steps 2 and 4 read.
#    The button, or: gh pr merge "$N" --merge --match-head-commit "$H"
```

Then read CI on `main` for the merge commit, by job, and pull the deploy
checkout: `git switch main && git pull --ff-only && bash .skills/doctor.sh`,
then `uv sync --locked`.
Nothing else will.

- **No rebase for being behind.** Each merge leaves the other open Dependabot
  PRs behind, and with strict off they merge as they are. Ask
  `@dependabot rebase` only on a conflict (step 1), and never press *Update
  branch* on a bot's PR: the bot stops maintaining it.
- **A bump that needs a code change** (a ruff release with a new rule, say):
  take the hand route below, and commit the fix after its step 2, under its
  own message. Pushing to the bot's branch instead stops it rebasing that PR.
- **A major action bump:** compare it with upstream's newest release
  (`inventory.sh --upstream`). A gap is a frozen tag or a fresh major. File the
  gap, and don't hold the PR for it.

### Required checks, strict off (#80)

The ruleset (`29394609`) requires `lint`, `attest` and `test` on a PR's head,
with `strict_required_status_checks_policy` false: a PR doesn't have to be up
to date with `main` to merge. Turned off by #80, as CannObserv/broker#182 and
CannObserv/status#195 did before it, and as upstream `shipping-work` recommends
([pr-mode.md](../skills/shipping-work/references/pr-mode.md), "Merge on
green").

**Why.** With strict on, every merge put every other open PR behind `main`, and
`pr-merge.sh` refuses a PR in that state (exit 5, `BEHIND`), so each on-green
ship after another merge needed an update, another gate and another CI run.
Dependabot doesn't rebase a PR for being behind, so a batch needed one
`@dependabot rebase` per PR.

**What still holds.** Each PR's head must pass all three checks: only strict's
up-to-date requirement went. Every merge commit gets a full run, because
`ci.yml` runs on a push to `main` and a merge commit carries no `gate/local`. A
conflict still blocks: GitHub reports `DIRTY`, and `pr-merge.sh` refuses it.

**What it costs: the test of the combined tree before the merge,** and here
more than in most repos. Under strict, an attested head was up to date with
`main`, so `push.sh`'s gate had tested exactly the tree the merge commit took.
Now it hasn't, and the PR run skips `test` on an attested head (#50). So the
merged tree's first test is `main`'s push run. A ship's post-merge pass waits
for it (`pr-merge.sh wait-main`) before the pull, and after an operator merge
you read it by job, as above. A red `main` is fixed forward by a PR: nothing
deploys on merge, and the push run's `test` names the break.

**Change the ruleset by API, never the UI checkbox.** On broker, unticking
strict's box (*Require branches to be up to date*) in Settings → Rules removed
the whole `required_status_checks` rule, and `main` had no required checks for
about 4 minutes (CannObserv/broker#182). The route that held: someone with
Administration on the repo reads the live ruleset, sets the one parameter and
`PUT`s back only `rules`, with every file outside the checkout. A diff of the
reads from before and after must show only that parameter and `updated_at`
moving. If anything else moved, `main` may be ungated: `PUT` back the `rules`
of the read from before, before anything merges.

```bash
D=$(mktemp -d); R=repos/CannObserv/index/rulesets/29394609
gh api "$R" | jq -S . > "$D/before.json"
jq '{rules: (.rules | map(if .type == "required_status_checks"
  then .parameters.strict_required_status_checks_policy = false else . end))}' \
  "$D/before.json" > "$D/rules-put.json"
gh api -X PUT "$R" --input "$D/rules-put.json" > /dev/null
gh api "$R" | jq -S . > "$D/after.json"; diff "$D/before.json" "$D/after.json"
# Only if the diff shows more: restore.
# jq '{rules}' "$D/before.json" | gh api -X PUT "$R" --input - > /dev/null
```

## Stuck PRs

Two causes, one way out: the hand route below.

- **A rebase that never answers.** Step 1 stops when `@dependabot rebase`
  hasn't moved the head in 10 minutes. Wait until 30 minutes after the first
  request, then run step 1 again: it asks once more. If the head still doesn't
  move, take the hand route. Don't ask a third time. On #63, a security update
  with 30 alerts, two requests about 30 minutes apart got neither an answer nor
  a reaction.
- **A PR older than the config's first commit** can't be rebased: the bot
  answers that its `dependabot.yml` entry was deleted. None was open when the
  config landed (#14 and #15 were closed).

Either way, **don't close it to get it re-created**: closing records an ignore
for that version, and no replacement opens
(CannObserv/address-validator#357).

### The hand route

**The version is the PR's, not the newest.** A bare
`uv lock --upgrade-package <pkg>` resolves the newest release, and the
cooldown covers version updates only, so nothing holds a hand bump back. On
#63 it resolved 4.3.3, uploaded 4 days earlier, where the advisories required
4.3.0. So name the version. For a security update, that's the highest
`first_patched_version` across the package's open alerts. A package's alerts
can name different versions, and that highest one is what the PR proposes. For
a version update, it's the version in the PR's title, which has already sat
out the cooldown. Anything newer needs its reason in the commit body.

**The route is attested.** The commit is yours, not the bot's, so it lands like
any change here up to the PR (AGENTS.md, "Landing", steps 1–2): a topic
branch in a worktree, `push.sh`, then a PR of its own, which the operator
merges. It's a hand route, not a `shipping-work` ship, so `.skills/pr_merge`
doesn't reach it either. Paste it a step at a time; a `STOP` line means don't go on:

```bash
cd /home/exedev/index                       # the deploy checkout; never its branch
set -a; . ./.env; set +a                    # the worktree below has no .env
N=<pr>; P=<package>; T=security   # or T="version update"

# 1. The version: the highest fixed version across P's open alerts. Compare it
#    with the PR's title. A version update has no alerts: skip to the title,
#    and set V=<its version> by hand.
V=$(gh api "repos/CannObserv/index/dependabot/alerts?state=open&per_page=100" --paginate \
  --jq ".[] | select(.dependency.package.name == \"$P\")
        | .security_vulnerability.first_patched_version.identifier // empty" |
  sort -V | tail -1)
[ -n "$V" ] || echo "STOP: no open alert on $P names a fixed version"
echo "$V"; gh pr view "$N" --json title -q .title

# 2. P alone, to V, on a topic branch off origin/main. The diff is uv.lock
#    only, and only P's entries.
git fetch -q origin main
git worktree add -q -b "$N-$P" ".worktrees/$N-$P" origin/main
cd ".worktrees/$N-$P"
O=$(sed -n "/^name = \"$P\"\$/{n;s/^version = \"\(.*\)\"\$/\1/p;}" uv.lock)
uv lock --upgrade-package "$P==$V"
git diff --stat
git commit -qam "#$N chore: bump $P $O → $V ($T), by hand"

# 3. The gate, the topic branch's push, gate/local on the SHA. Go on only
#    after "Attestation: gate/local = success posted".
bash /home/exedev/index/skills/shipping-work/scripts/push.sh

# 4. The PR. Its body names the bot's PR without a closing keyword: the bot
#    closes its own (below).
M=$(gh pr create --base main --head "$N-$P" --title "#$N chore: bump $P $O → $V ($T), by hand" \
  --body "Hand route for Dependabot PR #$N." | sed -n 's#.*/pull/##p')
echo "$M"

# 5. The operator merges #M, by merge commit. Then clean up, and pull the
#    deploy checkout. GitHub deletes the topic branch at the merge.
[ "$(gh pr view "$M" --json state -q .state)" = MERGED ] || echo "STOP: #$M not merged yet"
cd /home/exedev/index
if [ -z "$(git -C ".worktrees/$N-$P" status --porcelain)" ]; then
  git worktree remove --force ".worktrees/$N-$P" && git branch -D "$N-$P"
else
  echo "STOP: uncommitted work in the worktree; read it before removing"
fi
git switch main && git pull --ff-only && bash .skills/doctor.sh && uv sync --locked
```

**Then the PR.** Once `main` holds a fixed version, the bot closes a security
PR itself, as it closed #63, when it marks the package's alerts fixed. Not at
the push: read the PR only once no alert on `$P` is open, or `open` sends you
to close it by hand.

```bash
for _ in $(seq 60); do
  [ -z "$(gh api "repos/CannObserv/index/dependabot/alerts?state=open&per_page=100" --paginate \
    --jq ".[] | select(.dependency.package.name == \"$P\") | .number")" ] && break
  sleep 10
done
gh api "repos/CannObserv/index/issues/$N" --jq '"\(.state) \(.closed_by.login // "-")"'
```

`closed dependabot[bot]`: leave it closed, and comment with the PR,
`gh pr comment "$N" --body "Landed by hand in #$M"`. Still `open`: close it by
hand, with the same comment, via `gh pr close "$N" --comment …`.

**Then a runner `test`.** `push.sh` attested the PR's head, so its PR run
skipped `test` (#50). The merge commit carries no `gate/local`, so `main`'s
push run runs `test`: read it, by job, on the merge's SHA.

## Is it working?

```bash
bash skills/adopting-dependabot/scripts/check-dependabot.sh --repo CannObserv/index
```

The check reads the config, PR-limit headroom, the latest update runs, the
dependency graph against `uv.lock`, alerts, and security updates. With this
repo's `GH_TOKEN`, `security-updates` reads `unread`, because the token lacks
Administration: read. Confirm that one in Settings → Code security.
