# Contributing to gflow-cli

Thanks for considering a contribution! The repo is public and PRs are welcome. Pre-1.0 means APIs may shift between minor versions; check [PLAN.md](PLAN.md) for the active phase before starting a non-trivial change.

## The development lifecycle — how a PR gets in without back-and-forth

This project is developed through a fixed pipeline, and every PR is reviewed against it.
The pipeline is written down once, in [AGENTS.md](AGENTS.md) — the **Skill Routing**
table (which skill to load for which situation) and the **Standard Workflow Sequence**
(the ten phases, their artifacts, and the gates between them). The skills themselves are
plain Markdown under [`skills/<name>/SKILL.md`](skills/): agent-agnostic by design, so
Claude Code (`/gflow:<name>`), Codex (`$gflow:<name>`), Cursor, Aider, Antigravity, or a
human reading the file all follow the same protocol.

One rule governs every phase: **not measured means not done.** A change is done when its
behaviour has been run and the command and result are recorded in the PR; reasoning about
how it should behave is not a substitute. See the *Statement of done* in
[AGENTS.md](AGENTS.md#statement-of-done--measured-and-verified-or-not-done).

**If you use a coding agent, point it at [AGENTS.md](AGENTS.md) first.** Most tools
auto-discover it; if yours does not, paste the Skill Routing table into its context. A PR
whose agent skipped the pipeline is the single biggest source of review churn here.

What a contributor PR is expected to have gone through, phase by phase:

| Phase | Skill (`skills/<name>/SKILL.md`) | What it leaves behind for the reviewer |
|---|---|---|
| Touching a GitHub issue | [`issue-assessment`](skills/issue-assessment/SKILL.md) | A verdict (CONFIRMED / LIKELY / NEEDS-INFO …) and which surfaces reproduce it — CLI, MCP, or both |
| Transport / auth / selector / schema change | [`predict`](skills/predict/SKILL.md) | A GO / CAUTION / STOP verdict **before** code exists; STOP means open an issue instead |
| Any feature | [`scenario`](skills/scenario/SKILL.md) → [`plan`](skills/plan/SKILL.md) | `.local/plans/<date>-<slug>/SCENARIO.md` + `PLAN.md` — the edge-case table and the task list. They are working material and stay out of the repository (see AGENTS.md § Standard Workflow Sequence); the PR body states the scenarios and tasks it covers |
| Every commit | [`check`](skills/check/SKILL.md) | The Impeccable Routine green (it is the exact CI gate), plus the **step 1b** CLI↔MCP mirror sweep no CI gate can see |
| Any behavior change | [`tests/e2e/`](tests/e2e/) | The e2e test you ran, or the new one you wrote. E2E is the layer that proves the change works against real Flow — unit + integration + BDD green is never the whole story here. Name the test and paste its result |
| Anything on a generation path | [`live-verify`](skills/live-verify/SKILL.md) | Evidence against real Flow **on top of** the e2e run — the 5-layer ledger; say plainly what you could **not** verify |
| Opening the PR | [`pr-council-review`](skills/pr-council-review/SKILL.md) / [`branch-review`](.claude/commands/gflow/branch-review.md) | The multi-dimension council (correctness, quality, security, tests, memory, YAGNI, parity …); maintainers run it on every PR, so running it yourself first removes a round trip |
| Red SonarCloud check | [`sonar`](skills/sonar/SKILL.md) | Zero new issues — the gate measures *new* code |
| Auth or reCAPTCHA | [`known-issues`](skills/known-issues/SKILL.md) | Known-broken surfaces have documented workarounds; rediscovering them costs days |

Four rules the pipeline enforces that catch first-time contributors most often:

1. **Ship each capability twice, or say why not.** Every CLI command has an MCP twin or a
   reasoned exemption in `tests/mcp/test_cli_parity.py` — and options, payload keys and tool
   docstrings must stay mirrored (AGENTS.md § *MCP & CLI Schema Symmetry*).
2. **Locale-invariant selectors only.** No `has-text(...)` on Flow's DOM, ever
   (AGENTS.md § *Locale-Invariance Discipline*).
3. **Verified beats claimed.** If a fix cannot be verified on the affected surface in your
   environment, the PR says so and uses `Refs #N`, not a green checkbox.
4. **E2E is the evidence layer.** A behavior change **that touches a Flow surface** needs an
   e2e test — the one you ran, or the one you wrote. `tests/e2e/` already covers auth,
   session, image, video, scene, data and batch; if nothing there represents your use case,
   add a test that does. Read-only and inspection paths belong under `e2e_auth` and cost zero
   credits, so "it's expensive" is almost never the reason. If you cannot run it, say why in
   the PR and a maintainer will — a silently unticked box is what stalls a review. Changes
   that touch no Flow surface at all (docs, help text, exit-code plumbing) are out of scope;
   say that instead of leaving it blank.

The PR template's *Lifecycle* checklist mirrors this table. Tick what applies, strike what
does not, and say why — a reviewer can then start from your evidence instead of re-deriving it.

### Reporting that something is broken? Spike it first

File it with the [issue forms](https://github.com/ffroliva/gflow-cli/issues/new/choose): *Bug report*, *Feature request*, or *Flow surface change* when Flow itself seems to have moved. They ask for exactly what triage needs.

An e2e test proves a **fix**. A spike proves a **diagnosis** — and it is what turns "this
does not work for me" into something a maintainer can act on without owning your account.

gflow drives a product we do not control, so the single most useful thing in a bug report is
what Flow actually rendered or called on your machine. Two harnesses exist, and both are `$0`
(navigation and DOM reads spend no credits and no quota):

| | where | who drives | use when |
|---|---|---|---|
| **In-process probe** | `scripts/dev/spike_*.py` | the script, through gflow's own transport | you can reach the surface and want to see what gflow sees |
| **HAR + DOM capture** | [`scripts/dev/har-spike/`](scripts/dev/har-spike/README.md) | **you**, by hand, in real Chrome over CDP | gflow cannot get far enough to observe anything |

The protocol is [`skills/spike/SKILL.md`](skills/spike/SKILL.md) (`/gflow:spike` in Claude
Code). The rule it exists to enforce:

> **A selector that does not match is evidence about the selector. It is never evidence
> about the feature.**

A timeout, an exception or an exit code tells us an anchor missed — not that the thing is
gone. Saying "X is not supported on this host" without a DOM or network observation behind it
is how a *working* feature gets documented as impossible, which has happened here and cost a
day to undo.

**Redact before you attach.** Raw captures carry cookies, Bearer tokens and prompts, and
`*.har` is gitignored repo-wide for that reason. Run
`python scripts/dev/har-spike/extract_har_summary.py <capture>.har` (keep its default API host) and attach
the **summary**, after reading it: it is redacted by design and is what a maintainer needs anyway. Never paste
a raw HAR or an unredacted incident bundle into an issue.

> **Windows-only today.** The CDP harness is nine PowerShell scripts; a portable Python twin
> is being ported one script at a time (`probe_agent_mode.py` is the pattern). On macOS or
> Linux, use the in-process probes, or attach an **incident bundle** — gflow writes one
> automatically on operational failures under `<GFLOW_CLI_HOME>/incidents/`; see
> [DEBUGGING § Automatic incident bundles](docs/DEBUGGING.md#automatic-incident-bundles) for
> the layout. Redact account ids and any cookie or token value first.

## Development setup

```bash
git clone git@github.com:ffroliva/gflow-cli.git
cd gflow-cli
uv sync --extra dev
uv run playwright install chromium
```

### Codex project skills

Codex CLI and the Codex desktop app can install the repository's canonical `skills/`
workflows as the `gflow` plugin. From the repository root, run:

```bash
codex plugin marketplace add .
codex plugin add gflow@gflow-cli
```

Start a new Codex session after installation, then invoke a workflow with `$gflow:<skill>`
(for example, `$gflow:status`, `$gflow:check`, or `$gflow:pr-council-review`). Claude Code
continues to use the equivalent `/gflow:*` commands. The Codex IDE extension does not
currently load plugins; include the relevant `skills/<name>/SKILL.md` directly when using
that surface.

## Test-driven development (mandatory)

`gflow-cli` is built test-first. Every change must include tests, and CI rejects PRs that lower coverage.

The cycle:

1. **Red** — Write the failing test that captures the new behaviour. Run `pytest` to confirm it fails for the *right* reason.
2. **Green** — Write the minimum production code to make the test pass. Don't add anything you don't need yet.
3. **Refactor** — Clean up the implementation, keep tests green.
4. **Commit** — Small, atomic commit. Conventional Commits style preferred:
   - `feat(provider): wire upload_image route`
   - `fix(cli): handle missing profile gracefully`
   - `test(flow): add live integration test for i2v`
   - `docs: clarify uvx install`
   - `chore(deps): bump httpx to 0.28`

### Test categories

```python
import pytest

@pytest.mark.unit              # Pure logic, no I/O. Default.
def test_parse_uuid_from_url(): ...

@pytest.mark.integration       # Mocked HTTP, real Provider plumbing.
async def test_upload_returns_asset(): ...

@pytest.mark.e2e               # Hits the real Flow API. Requires GFLOW_CLI_E2E_PROFILE env var.
@pytest.mark.e2e_image         # Cost sub-marker: zero credits; draws on the daily image cap.
async def test_full_t2i_roundtrip(): ...

@pytest.mark.e2e
@pytest.mark.e2e_video         # Cost sub-marker: spends ~1 Veo credit (most expensive).
async def test_full_i2v_roundtrip(): ...

@pytest.mark.engine_contract   # Real browser engine vs system Chrome, no Flow account.
async def test_last_and_nth_minus_one_count_a_single_match(): ...
```

`engine_contract` tests check gflow against each installed browser engine
(`playwright`, and `patchright` when the extra is installed): a locator check on system
Chrome (#1319) and a parse of the patchright driver bundle's disabled-feature list
(#1324). They catch driver regressions that the unit suite's fake pages cannot see. They
are excluded from the default run; run them with `uv sync --extra dev --extra patchright`,
then `uv run pytest -m engine_contract`. The `engine-contract` CI job does exactly that
and fails if fewer than three of them execute, so a skipped case fails the build.

**E2E is required, not optional.** CI cannot run these — they need a live authenticated
profile — so the e2e layer is the one gate that only a human, or an agent with credentials,
can close. That makes it the contributor's job, not the maintainer's. A PR that changes
behavior **on a Flow surface** must either:

- **run an existing test** that already covers the use case — browse `tests/e2e/` — and
  paste the result (redact account identifiers, emails and any token or cookie value); or
- **add a new one** when nothing covers it, marked `e2e` plus the cost sub-marker that fits.

Pick the cost sub-marker honestly — most inspection and auth paths are `e2e_auth` and spend
zero credits. Use the `e2e_profile_dir` / `e2e_env` fixtures in `tests/e2e/conftest.py`.
If you genuinely cannot run e2e (no Flow account, no credits for a video path), say so
explicitly in the PR and a maintainer will run it — but do not leave the box silently unticked.

CI runs `unit` + `integration` on every push. `e2e` tests require a live authenticated profile
and are excluded from the default run — select them with `-m e2e`:

```bash
export GFLOW_CLI_E2E_PROFILE=<profile-name>   # name of a logged-in profile

# Zero-credit sanity check (auth + health)
uv run pytest -m e2e_auth -v

# Single image (zero credits; daily image cap)
uv run pytest -m "e2e_image and not e2e_batch" -v

# Full regression (all credits)
GFLOW_CLI_E2E_RUN_VIDEO=1 uv run pytest -m e2e -v
```

E2e video tests spend real Veo credits (image tests are free, daily-capped). Video tests default to opt-out — set
`GFLOW_CLI_E2E_RUN_VIDEO=1` to include them. Run the full suite on `develop`
before opening a release PR to `main`.

See [docs/E2E_TESTING.md](docs/E2E_TESTING.md) for the complete layer reference,
cost table, and run commands.

### Coverage targets

- **`src/gflow_cli/cli.py`, `src/gflow_cli/cli_image.py`, `src/gflow_cli/cli_video.py`**: 70%+ (CLI plumbing — some Click branches are hard to unit-test)
- **`src/gflow_cli/api/`**: 90%+ (target 95% — every captured route has a contract test)
- **`src/gflow_cli/auth.py`, `config.py`, `paths.py`, `profile_store.py`**: 90%+
- **Overall and new code**: 90%+ (target 95%)

`uv run pytest --cov=gflow_cli --cov-fail-under=90` enforces the floor locally, and CI enforces `--fail-under=90` on combined shard coverage. Don't merge below it.

## Quality gates (run before commit)

Prefer the skill — [`skills/check/SKILL.md`](skills/check/SKILL.md) (`/gflow:check` in
Claude Code, `$gflow:check` in Codex) — because it also carries the step 1b CLI↔MCP mirror
sweep that no command below can check. The mechanical subset it runs, in order:

```bash
uv run python scripts/ci/check_repo_hygiene.py        # artefact + path hygiene
uv run python scripts/ci/check_size.py                # file/class size + complexity ratchet
uv run python scripts/ci/check_doc_links.py           # internal Markdown links
uv run python scripts/ci/check_website_docs_pii.py    # no private identifiers in website/docs
uv run python scripts/ci/generate_website_docs.py --check  # website mirror in sync
uv run python scripts/ci/check_council_memory.py      # council memory slugs resolve both ways
uv run python scripts/ci/generate_plugin_skills.py --check  # shipped plugin skills match skills/
uv run python scripts/ci/check_commit_trailers.py  # no AI attribution in branch commits
uv run ruff check src tests          # lint
uv run ruff format --check src tests # formatting
uv run pyright src                   # type-check (strict on src/gflow_cli/)
uv run pytest -q --cov=gflow_cli      # tests + coverage
```

CI runs all of them (the commit-trailer check on pull requests only; this list is kept identical to AGENTS.md's; a shorter
copy once shipped a stale website mirror to a green local run and a red CI). Documentation is part of the merge gate: update
the relevant docs for behavior, workflow, configuration, architecture, or
operator-facing changes. If no documentation change is needed, state that in
the PR validation checklist.

Install local pre-commit hooks (recommended):

```bash
pip install pre-commit && pre-commit install
```

The `.pre-commit-config.yaml` already ships ruff and the hygiene gate.

### Review lenses (over-engineering matters)

`gflow-cli` values **YAGNI / least-code** (see [AGENTS.md § Code style](AGENTS.md)):
the smallest change that works, no speculative abstractions, no dead code. This is a
first-class review dimension — **D14 over-engineering** in
[`pr-council-review`](skills/pr-council-review/SKILL.md), which always runs and carries
its own portable rubric.

Optionally, the `ponytail` Claude Code plugin (from the plugin marketplace) encodes
exactly this review taste — `/ponytail-review` audits a diff for over-engineering. It's a
**recommended, not required** accelerant: the D14 rubric applies with or without it, so no
contributor is blocked for lacking the plugin.

### SonarCloud quality gate

On top of the twelve gates, CI runs a **SonarCloud** analysis whose quality gate must be
**green** before a PR is merge-ready — the target is **zero new issues** on changed code
(new and overall bugs, vulnerabilities, and code smells = rating A; new-code and overall
coverage ≥ 90%, **target 95%**; duplicated lines ≤ 3%; security hotspots reviewed = 100%).
The local `--cov-fail-under=90` gate already pre-empts the coverage floor, so if your
tests are green locally you have usually cleared the part of the gate you can run yourself.

SonarCloud is **server-side and maintainer-run**: it needs a repo secret (`SONAR_TOKEN`)
that, for security, GitHub does **not** share with pull requests from forks. So **on a
fork PR the SonarCloud check is skipped** — you cannot run it, and that is expected. A
maintainer checks the gate before merging (and, for fork PRs, may re-run the branch
internally to produce an analysis). Don't worry if you see the SonarCloud check absent or
skipped on your PR; focus on keeping the six local gates green and your diff free of new
smells. Full policy: [`docs/GITHUB.md`](docs/GITHUB.md) § SonarCloud Quality Gate.

### Script output convention

All runtime output — smoke runs, debug dumps, generated images — **must** go
to `tmp/` (already gitignored). `test_assets/` is for committed test
*fixtures* only (static input files for unit tests). Never write to
`test_assets/smoke_*/` or `test_assets/debug_*/` from scripts; the hygiene
gate blocks this.

## Adding a new API route

1. **Capture the live request** — add a sanitised JSON sample under `samples/captured/` (numbered, e.g. `08_<route>.json`; scrub project IDs, asset UUIDs, bearer tokens, and reCAPTCHA tokens).
2. **Write the contract test first** — under `tests/api/`:
   ```python
   async def test_new_route_returns_expected_dto(mock_client):
       result = await mock_client.new_route(...)
       assert result.some_field
   ```
3. **Implement** in the `FlowApiClient` surface the route belongs to (`src/gflow_cli/api/_flow_workspace.py`, `_flow_generation.py`, `_flow_media_edit.py` or `_flow_characters.py`; see docs/ARCHITECTURE.md) until green. The size gate stops any of them growing past its limit.
4. **Add a `live` test** that runs the real flow end-to-end (skipped in CI by default).
5. **Update `CHANGELOG.md`** under `[Unreleased] → Added`.
6. **Document** the route in the README's Architecture section if it's a new capability.

## Documentation language

The repository is public, so everything committed is project documentation: docs,
specs, plans, scenarios, changelog entries, issue and PR text, and commit messages are
written formally and neutrally, in the third person and present tense, for a reader
with no access to the conversation that produced them. New plans, scenarios, specs and spike
records are not committed at all: they stay in `.local/plans/`. A design decision is recorded as
decision, rationale and consequences, not as who decided it. Working notes, review
trails and private research stay out of the tree (`.local/` is git-ignored for them).

## Commit messages

Follow [Conventional Commits 1.0](https://www.conventionalcommits.org/):

```text
<type>(<scope>): <short summary>

<optional body explaining the why>

<optional footer for BREAKING CHANGE: or refs>
```

`type`: `feat`, `fix`, `refactor`, `docs`, `test`, `chore`, `perf`, `ci`, `build`.

## Contribution provenance

External contributions must have clear provenance. By opening a pull request,
you agree that your contribution is submitted under this project's MIT license
and that you have the right to contribute it.

For external contributors, commits should include a Developer Certificate of
Origin sign-off:

```bash
git commit -s -m "fix(auth): handle rejected browser login"
```

This adds a `Signed-off-by:` trailer using your configured Git name and email.
If you already committed, use `git commit --amend -s` and force-push the branch.

Please use a real Git identity or a GitHub noreply email. Avoid placeholder or
machine-local author addresses such as `user@hostname.local`; maintainers may
ask you to amend those before merging.

AI-assisted contributions are welcome when reviewed by the contributor, but do
not submit copied proprietary code, private Google/Flow internals, account
tokens, cookies, signed URLs, or other secrets.

## Releasing (maintainer only)

See the [Releases section in README](README.md#releases).

## Code of conduct

Be excellent to each other. Bug reports are welcome, blame is not. Unresolvable disagreements are decided by the maintainer.
