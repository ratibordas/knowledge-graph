# Local project memory for Codex

Give each project its own memory of business rules, implementation decisions and test runs. Ask Codex to fix a bug in a new chat. It can look up the rule, check the relevant code, reproduce the failure and record the fix. The agent can save a proposal on its own. Only the owner can publish it as a verified decision.

## Quick start

**Once per machine**, run this from the Local KG checkout in a regular macOS terminal outside Codex.

```sh
make install
```

This needs Python 3.14 with SQLite 3.51.3 or later and FTS5. Owner confirmation uses Swift and macOS LocalAuthentication. Keep this checkout in place. The installer creates a local virtual environment, links `~/.local/bin/kg` and the [local-kg skill](skills/local-kg/SKILL.md), and appends a marked section to your personal Codex `AGENTS.md`. It leaves projects, hooks and `config.toml` alone. If your shell cannot find `kg`, use `"$HOME/.local/bin/kg"` in its place.

**Once per project**, go to the root you trust and run this in your own terminal.

```sh
kg register --codex
```

Open a **new Codex chat** in that project. Ask for the change as usual, for example “Fix the discount after a partial refund and verify it.” The installed instructions ask Codex to check for local memory before editing. No service, MCP server or per-repository setup file is required. You can also invoke `$local-kg` explicitly.

For a shared repository, you can copy [the portable AGENTS.md section](examples/AGENTS.md) into its existing instructions. The installer already adds this section to your personal instructions. Each teammate installs the skill and chooses their own projects. No project data or access permissions travel with the file. The [root AGENTS.md](AGENTS.md) shows how this repository uses it.

Only enable projects whose context may be shared with your model provider. The database stays on disk. Retrieved facts, paths and tool output can enter model context. Separate project databases protect against accidental cross-project lookup. Processes with your filesystem permissions can still read your files.

## Work and personal projects

Register each root separately with the same command. Use a separate chat in each root to keep chat history separate too.

| Current directory | Registration | What a search returns |
| --- | --- | --- |
| Work application | `kg register --codex` | Only this application's verified rules |
| Personal application | `kg register --codex` | Only the personal application's verified rules |
| Private or unknown project | `kg register --private` or no registration | No agent access |

Each registration gets a stable ID and a database in `~/.local/share/kg/projects/<id>/`. The current physical directory selects the project. Identical folder names, ticket numbers and method names are safe. In a monorepo, choose one shared root or register non-overlapping applications separately. Nested Git repositories do not inherit access. Use `kg register --worktree ID` only to **share** a project's decisions with another working copy. Test evidence remains specific to the working copy. Changing access affects all linked copies.

## Daily use

1. Codex checks for relevant verified rules and their sources, then checks the code. It can record a real pytest run with `kg run`.
2. When a decision or implementation changes, Codex proposes an update with the reason, rejected approach, method and test. Rerunning a test alone needs no new proposal. Test outcomes describe observed behavior. They cannot establish a business requirement.
3. Review pending decisions when convenient. Run `kg status` in the project and use the displayed key, for example `kg approve eligibility`. The command shows both versions. If the source, dates, exceptions and rule are correct, type `YES` and authenticate through macOS. The next lookup can now use that revision.

Until approval, drafts stay out of search and the previous applicable rule remains in use. To inspect without approving, use `kg review KEY`. To reject a change, run `kg reject KEY --reason 'Clarify the exception'`. To turn off agent access, run `kg register --private`. To remove the integration, remove only the two installed links and the section between `<!-- local-kg:start -->` and `<!-- local-kg:end -->` in the personal `AGENTS.md`. The project data stays on disk.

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

Use `make check` for tests and [retrieval evaluations](evals/README.md). Automated checks use disposable data. They do not prove owner authentication or a particular client's behavior. See [pilot results](evals/pilot-results.md), [architecture and recovery](docs/architecture.md), [the specification](docs/specs/local-kg.md) and [domain terms](DOMAIN.md).
