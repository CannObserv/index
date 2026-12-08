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

`main` is linear, and moves by fast-forward pushes. This repo merges no PRs on
GitHub. A Dependabot PR lands by pushing its head commit, the exact commit CI
tested, to `main`. GitHub then marks the PR merged.

**By plain `git push`, never `push.sh`.** The bot's commit carries no
`gate/local` status, so its PR run and `main`'s push run both run `test`
(#50). `push.sh` pushes a branch under its own name, and would attest a commit
whose tests the bot's PR already ran on a runner. A commit made by hand in the
bot's place is different: it's attested ("Stuck PRs").

**Never into the deploy checkout's `main`.** The skills `SessionStart` hook
commits on top of that `main` once a UTC day and pushes everything under its
commit. A Dependabot commit fast-forwarded there, and not yet pushed, would go
out with the hook's push without `pre-ship.sh` ever running. So land from a
detached worktree, and push by SHA. Paste it a step at a time; a `STOP` line
means don't go on:

```bash
set -a; . ./.env; set +a
N=<pr>
B=$(gh pr view "$N" --json headRefName -q .headRefName)
pr_head() { gh pr view "$N" --json headRefOid -q .headRefOid; }
git fetch -q origin main "$B"
H=$(pr_head)

# 1. Based on today's main? If not, rebase on GitHub, and WAIT FOR THE NEW HEAD.
#    Reading checks straight after `@dependabot rebase` reads the old commit's green.
if ! git merge-base --is-ancestor origin/main "$H"; then
  gh pr comment "$N" --body "@dependabot rebase"
  for _ in $(seq 60); do sleep 10; [ "$(pr_head)" != "$H" ] && break; done
  [ "$(pr_head)" != "$H" ] || echo "STOP: head never moved; see 'Stuck PRs'"
  H=$(pr_head); git fetch -q origin main "$B"
fi

# 2. CI on that head, both jobs (lint, test). Then make sure it's still that head.
gh pr checks "$N" --watch || echo "STOP: red, or no checks on the new head yet; read again in a minute"
[ "$(pr_head)" = "$H" ] || echo "STOP: head moved under the watch; start again"

# 3. Read the release notes for every version in between, not the diff.

# 4. The ship gate, on the exact commit.
git worktree add -q --detach ".worktrees/dependabot-$N" "$H"
( cd ".worktrees/dependabot-$N" && scripts/pre-ship.sh ) ||
  echo "STOP: gate red; git worktree remove --force .worktrees/dependabot-$N"

# 5. Fast-forward main to it. The remote refuses a non-fast-forward, so if main
#    moved since step 1 (the hook's daily push, say), go back to step 1.
#    Never rebase locally: that lands a commit CI didn't test.
#    Cleanup needs --force: a CR initializes the worktree's submodules, and git
#    then refuses a plain remove, even after `submodule deinit` (#28). So it
#    runs only once the push landed, and only on a clean tree, where --force
#    can't discard anything (ignored .venv and caches don't count). The HEAD
#    check comes first: a fix committed in the worktree isn't $H until you
#    set it, and pushing $H without it, then removing, would lose the fix.
if [ "$(git -C ".worktrees/dependabot-$N" rev-parse HEAD)" != "$H" ]; then
  echo "STOP: the worktree isn't at \$H; see 'A bump that needs a code change'"
elif git push origin "$H:refs/heads/main"; then
  if [ -z "$(git -C ".worktrees/dependabot-$N" status --porcelain)" ]; then
    git worktree remove --force ".worktrees/dependabot-$N"
  else
    echo "STOP: uncommitted work in the worktree; read it before removing"
  fi
else
  echo "STOP: push refused; main moved since step 1, so go back to step 1"
fi
```

Then read CI on `main` for `$H`, by job, and fast-forward the deploy
checkout: `git pull --ff-only` on `main`, then `uv sync --locked`. Nothing
else will. The hook never pulls: behind `origin/main`, its next push is
rejected as non-fast-forward and rolled back, every session, until someone
fast-forwards it.

- **One at a time.** Each landing puts every other open Dependabot PR behind
  `main`, so expect one rebase per PR.
- **A bump that needs a code change** (a ruff release with a new rule, say):
  commit the fix in the detached worktree on top of `$H`, run `pre-ship.sh`,
  then `H=$(git -C ".worktrees/dependabot-$N" rev-parse HEAD)`, and step 5
  pushes that tip by SHA. The fast-forward still marks the PR merged.
  Pushing to the bot's branch instead stops it rebasing that PR.
- **A major action bump:** compare it with upstream's newest release
  (`inventory.sh --upstream`). A gap is a frozen tag or a fresh major. File the
  gap, and don't hold the PR for it.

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
any change here (AGENTS.md, "Landing"): a topic branch in a worktree,
`push.sh`, then a push by SHA. That's not the plain push that "Landing a PR"
gives the bot's commits. Paste it a step at a time; a `STOP` line means don't
go on:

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

# 4. Fast-forward main to it. If main moved, rebase the branch on origin/main
#    and go back to 3: the new SHA needs its own attestation.
H=$(git rev-parse HEAD)
git push origin "$H:refs/heads/main" || echo "STOP: push refused; main moved"

# 5. Clean up, and fast-forward the deploy checkout.
git push origin --delete "$N-$P"
cd /home/exedev/index
if [ -z "$(git -C ".worktrees/$N-$P" status --porcelain)" ]; then
  git worktree remove --force ".worktrees/$N-$P" && git branch -D "$N-$P"
else
  echo "STOP: uncommitted work in the worktree; read it before removing"
fi
git pull --ff-only && uv sync --locked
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

`closed dependabot[bot]`: leave it closed, and comment with the commit,
`gh pr comment "$N" --body "Landed by hand as $H"`. Still `open`, as a PR
older than the config may stay: close it by hand, with the same comment, via
`gh pr close "$N" --comment …`.

**Then a runner `test`.** `push.sh` attested the commit, so `main`'s push run
skips `test` (#50). Read `test`, by job, on the next run of `main`'s tip that
runs it: the daily `schedule`, the skills hook's bump, or
`gh workflow run ci.yml --ref main`.

## Is it working?

```bash
bash skills/adopting-dependabot/scripts/check-dependabot.sh --repo CannObserv/index
```

The check reads the config, PR-limit headroom, the latest update runs, the
dependency graph against `uv.lock`, alerts, and security updates. With this
repo's `GH_TOKEN`, `security-updates` reads `unread`, because the token lacks
Administration: read. Confirm that one in Settings → Code security.
