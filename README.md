# Local project memory for Codex

Give each project its own memory of business rules, implementation decisions and test runs. Ask Codex to fix a bug in a new chat. It can look up the rule, check the relevant code, reproduce the failure and record the fix. The agent can save a proposal on its own. Only the owner can publish it as a verified decision.

[What's new in v0.2.0](docs/releases/v0.2.0.md) · [Upgrading](#upgrading) · [Architecture and recovery](docs/architecture.md) · [MIT license](LICENSE)

## Quick start

**Once per machine**, run this from the Local KG checkout in a regular macOS terminal outside Codex.

```sh
make install
```

Use Python 3.14 or newer with SQLite 3.51.3 or later and FTS5. The Makefile uses `python3.14` to create a missing environment. Owner confirmation uses Swift and macOS LocalAuthentication. Keep this checkout in place. The installer creates a local virtual environment, links `~/.local/bin/kg` and the [local-kg skill](skills/local-kg/SKILL.md), and appends a marked section to your personal Codex `AGENTS.md`. It leaves projects, hooks and `config.toml` alone. If your shell cannot find `kg`, use `"$HOME/.local/bin/kg"` in its place.

**For a single repository**, go to the root you trust and run this once in your own terminal. For an application with multiple repositories, use the [workspace setup](#one-project-with-several-repositories).

```sh
kg register --codex
```

Open a **new Codex chat** in that project. Ask for the change as usual, for example “Fix the discount after a partial refund and verify it.” The installed instructions ask Codex to check for local memory before editing. No service, MCP server or per-repository setup file is required. You can also invoke `$local-kg` explicitly.

For a shared repository, you can copy [the portable AGENTS.md section](examples/AGENTS.md) into its existing instructions. The installer already adds this section to your personal instructions. Each teammate installs the skill and chooses their own projects. No project data or access permissions travel with the file. The [root AGENTS.md](AGENTS.md) shows how this repository uses it.

Only enable projects whose context may be shared with your model provider. The database stays on disk. Retrieved facts, paths and tool output can enter model context. Separate project databases protect against accidental cross-project lookup. Processes with your filesystem permissions can still read your files.

## Work and personal projects

Register unrelated projects separately. Use a separate chat for each project to keep chat history separate too.

| Current directory | Registration | What a search returns |
| --- | --- | --- |
| Work application | `kg register --codex` | Only this application's verified rules |
| Multi-repository application | `kg workspace --codex api web` | The shared root and the two named repositories |
| Personal application | `kg register --codex` | Only the personal application's verified rules |
| Private or unknown project | `kg register --private` or no registration | No agent access |

Each registered repository gets a stable `project_id` and a database in `~/.local/share/kg/projects/<id>/`. The current physical directory selects the local repository. Nested Git repositories do not inherit access. Use `kg register --worktree ID` only to **share** a repository's decisions with another working copy. Test evidence remains specific to the working copy. Changing access affects all linked copies.

## One project with several repositories

From the shared root, name the Git repositories that may exchange context with one another and Codex. For example, a shop may have a shared directory containing two separate checkouts.

```sh
cd ~/Projects/shop
kg workspace --codex api web
kg status
kg doctor --workspace
```

This single owner command enables the root and the named repositories. It accepts 1–32 Git roots with distinct directory names, including paths outside the shared directory. Existing IDs, revisions and test runs stay in place. No repository is discovered or enabled just because it is nearby.

Open Codex in any member. The skill and optional hooks search the whole workspace. `kg status` shows the common `workspace.id`, current `repo`, available repositories and per-repository counts in `workspace.summaries`. The top-level counts and pending keys belong to the current repository.

| Where to save a decision | Example context |
| --- | --- |
| `shop` | The business rule, its reason and exceptions for task `SHOP-42` and feature `partial-refunds` |
| `api` | Task `SHOP-42`, the calculation method, local source and regression test |
| `web` | Task `WEB-8`, feature `partial-refunds`, the displayed amount and its test |

Use the same `task` for one ticket, or the same `feature` for related tickets. A search from the API can follow the ticket to the business rule and then the feature to the UI. A shared identifier helps find context. Each decision still needs its own evidence and owner review. Keep explicit `links` inside one repository.

```sh
kg search SHOP-42
kg search partial-refunds --repo web
kg search SHOP-42 --local
kg history calculation --repo api
kg doctor --workspace --query SHOP-42
```

Search returns up to five results, each labelled by repository. Filter by repository for more detail. Workspace-wide conflict checks still apply to filtered results. Run `propose`, `run`, `review`, `approve`, `forget` and backups in the repository that owns the record. Paths are relative to that repository. The same key can have independent revisions in different repositories.

To change membership, rerun `kg workspace --codex` from the root with the **complete** list. To dissolve the group, run `kg workspace --clear` there. Removed repositories keep their local history and standalone access. To disable Codex access as well, run `kg register --private` in that repository. Making the shared root private suspends sharing for the whole group.

## Daily use

1. Codex checks for relevant verified rules and their sources, then checks the code. It can record a real pytest run with `kg run`.
2. When a decision or implementation changes, Codex proposes an update with the reason, rejected approach, method and test. Rerunning a test alone needs no new proposal. Test outcomes describe observed behavior. They cannot establish a business requirement.
3. Review pending decisions when convenient. Run `kg status` in the project and use the displayed key, for example `kg approve eligibility`. The command shows both versions. If the source, dates, exceptions and rule are correct, type `YES` and authenticate through macOS. The next lookup can now use that revision.

Until approval, drafts stay out of search and the previous applicable rule remains in use. To inspect without approving, use `kg review KEY`. To reject a change, run `kg reject KEY --reason 'Clarify the exception'`. To turn off agent access, run `kg register --private`. To remove the integration, remove only the two installed links and the section between `<!-- local-kg:start -->` and `<!-- local-kg:end -->` in the personal `AGENTS.md`. The project data stays on disk.

## Upgrading

Update the same checkout, then run `make install` and `kg --version` in your own terminal. The installer updates an unchanged v0.1.0 instruction block, preserves the text around it and leaves your project data in place. It stops on edited, incomplete or duplicate markers. In that case, compare the marked section with [the current instructions](examples/AGENTS.md), move personal additions outside the markers and rerun the installer. No workspace is enabled automatically.

The release number and SQLite schema version are independent. Existing v2 graphs need no conversion. Read the [recovery guide](docs/architecture.md#upgrades-and-recovery) before opening legacy v1 graphs.

## Check your setup

From the selected project, run the following commands.

```sh
"${CODEX_HOME:-$HOME/.codex}/skills/local-kg/scripts/kg" probe
kg status
```

Expect `enabled` and the correct project root. If you use a custom `KG_HOME`, give Codex and your terminal the same absolute path. A sandbox may also need write access to the selected project's data directory. Never give it the whole registry just to fix a write error. For a trusted project, you can start Codex CLI with a narrow grant.

```sh
id="$(kg status | python3 -c 'import json,sys; print(json.load(sys.stdin)["project_id"])')" &&
dir="${KG_HOME:-$HOME/.local/share/kg}/projects/$id" &&
test -n "$id" && test -d "$dir" &&
codex --sandbox workspace-write --add-dir "$dir"
```

The agent chooses whether to follow instructions. For automatic lookup on each prompt, see [optional hooks](#optional-hooks). A missing skill, a blocked write or an unavailable test environment may prevent capture. Check `kg status` and `kg history KEY` for evidence.

In a workspace, `kg doctor --workspace` checks available repositories, graph integrity and the exclusion registries without creating databases. An unused repository reports `empty`. Add `--query SHOP-42` for a known approved ticket to check for a common verified direct match in the top five results. A nonzero exit indicates a storage or membership problem, or no common match for the requested query. The diagnostic returns references and counts, omitting rule text. Run plain `kg doctor` separately to check the current event writer and observed hooks.

## Try the Billing example

This optional CLI walkthrough uses synthetic data and a deliberately broken function. Start from this repository in a fresh terminal. Use a separate shell for normal work so the temporary `KG_HOME` stays confined to the demo. Do not seed this example before the [independent two-chat evaluation](docs/specs/local-kg.md#testing-decisions).

```sh
KG_HOME="$(mktemp -d "$HOME/.kg-demo.XXXXXXXX")" &&
export KG_HOME &&
billing="$(mktemp -d "$HOME/kg-billing.XXXXXXXX")" &&
cp -R tests/fixtures/billing/. "$billing/" &&
cd "$billing" &&
kg register --private &&
kg propose <<'JSON'
{
  "key": "eligibility", "task": "BILL-142", "title": "Discount after a refund",
  "scope": "Ordinary Billing orders, UTC",
  "rule": "Subtract confirmed refunds from the amount paid. A discount applies only above 10000. Equality does not qualify.",
  "units": "minor currency units",
  "exceptions": "Other discount programs are outside this policy",
  "rationale": "Returned funds cannot qualify an order for a discount",
  "source": "owner", "valid_from": "2026-01-01",
  "method": "can_discount", "test": "tests/test_billing.py::test_refund",
  "tags": ["refund", "discount"]
}
JSON
kg run eligibility tests/test_billing.py::test_refund
kg review eligibility
```

Expect `outcome=failed` on this version. A successful command records the result even when the test fails. For a trusted test only, the runner executes project code with your permissions. Its dependencies must be available to the KG interpreter. Incomplete file fingerprints and stale test evidence cannot count as current success.

If you agree with the demo rule, run `kg approve eligibility`. Check retrieval from fresh processes with `kg search BILL-142 --at 2026-01-01` and `kg history eligibility`. To try the skill here, run `kg register --codex` and start a new chat from this shell.

## Optional hooks

For clients that support [local Codex hooks](https://learn.chatgpt.com/docs/hooks), run the following from the KG checkout, with the same `KG_HOME` used for the projects. Preview changes to `${CODEX_HOME:-$HOME/.codex}/hooks.json` first.

```sh
codex --version
codex features list
.venv/bin/python -I -m kg.setup_hooks
```

If the proposed commands and paths are correct, close other settings editors and run `.venv/bin/python -I -m kg.setup_hooks --apply`. The installer backs up the previous file and keeps unrelated entries. Open Codex with hooks enabled, inspect `/hooks`, compare the commands and timeouts with `kg hooks-config` and trust only the expected entries. Restart the client. Ask about an approved example without requesting tools. Check the answer, then verify the event with `kg doctor` and `kg status`. An event alone does not prove the model saw the rule.

To remove matching groups, preview `.venv/bin/python -I -m kg.setup_hooks --remove` and add `--apply` after checking the diff. Restart Codex and verify `/hooks`.

## Development

Use `make check` for tests and [retrieval evaluations](evals/README.md). For release checks, install Gitleaks, create a virtual environment with `python3.14 -m venv .venv` if needed and run `make release-check`. This runs Ruff, scans tracked files and Git history, installs the package in a temporary environment, tests a clean install and an upgrade, and runs the full suite. It needs access to the Python package index. Include new files in Git before running the release check. CI uses the same target on a fresh checkout.

Automated checks use disposable data. The [two-chat pilot](evals/handoff.md) documents the separate model test and its limits. See [earlier pilot results](evals/pilot-results.md), [the specification](docs/specs/local-kg.md) and [domain terms](DOMAIN.md) for more detail in Russian.
