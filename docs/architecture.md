# Local KG architecture and recovery

The [CLI](../kg/cli.py), [skill](../skills/local-kg/SKILL.md) and optional [Codex hooks](../kg/hooks.py) use one Python core. No background service is required. The [README](../README.md) covers setup and a synthetic example.

## Access and identity

[The registry](../kg/projects.py) maps physical directories to stable IDs. The device and inode must still match. Moving a directory requires an explicit owner action. Run `kg register --move ID` from the new location when exactly one old copy is absent. Use `kg register --worktree ID` for another copy of the same repository. Keep the ID from `kg status` before a move. Agent access applies to all linked copies. Evidence for a test run belongs to the exact working copy where it ran.

Use a private local directory outside project roots for `KG_HOME`. The default is `~/.local/share/kg`. Restrict data directories to the owner with mode 0700.

| Location | Purpose |
| --- | --- |
| `registry.sqlite` | Physical roots, access settings and workspace membership |
| `projects/ID/graph.sqlite` | Decisions, revision links, indexes and test runs |
| `projects/ID/exclusions.sqlite` | Independent exclusion records and accepted backup checksums |
| `projects/ID/events.sqlite` | Hook delivery, retries and reminders |

A private registration disables hook output and denies CLI access to recognized Codex sessions. The skill launcher forces agent restrictions. Approval, rejection and revocation use [owner verification](../kg/owner.py) in an interactive macOS terminal. Environment markers and application permissions do not isolate arbitrary processes with the same filesystem privileges. Storage is unencrypted by the application. Treat backups, paths and returned text as sensitive. With remote models, retrieved data may leave the machine.

## A project with several repositories

Run `kg workspace --codex api web` at the shared root to opt in. The list replaces the previous membership. A workspace can contain the shared root and up to 32 named repositories with distinct names. Existing graphs keep their IDs. A unique membership entry prevents a repository from joining two groups. The registered root with the longest matching physical path selects the local graph. Unregistered nested Git repositories do not inherit access. A file and its resolved target must stay inside the owning repository.

The registry can read older registrations without changing the schema. Owner registration adds the membership table and an index in a single write transaction with a 50 ms lock timeout. A failed replacement rolls back the access and membership changes together. `kg workspace --clear` at the root stops sharing and leaves the individual registrations intact. Run `kg register --private` to close agent access to an individual repository. Making the shared root private suspends shared lookup.

Save project-wide decisions in the root. Each service records its own rationale, implementation, tests and outcomes. An exact shared `task` joins work on one ticket. A shared `feature` connects related tickets. For example, a method in the API leads to a ticket, the ticket to a business rule and the feature in that rule to a web implementation on a different ticket. These references aid discovery. Check each service against the current rule before applying it. Explicit `links` refer to particular revisions inside one repository.

[Shared retrieval](../kg/workspace.py) opens populated member graphs and exclusion registries read-only. A lookup uses one effective date and a separate SQLite snapshot per graph. There is no atomic snapshot across files. Membership is rechecked before delivery. Empty repositories stay empty. Inaccessible members are omitted. A damaged active graph or missing ledger stops shared delivery. Search in a linked working copy checks its local files. Other members use the primary copy of that repository.

## From proposal to verified context

1. Submit JSON to `kg propose` with a title and rule. [Validation](../kg/cards.py) reports missing scope, rationale and exceptions. State exceptions explicitly. Include a comparison and units for numeric thresholds. Supply both condition and result when using either field. Use `owner` for an owner's decision or a local relative path for a file. A file-backed rule carries a content fingerprint. Include `expected_revision` and the full set of applicable fields on updates.
2. For a [Markdown import](../kg/notes.py), preview `kg import rules.md --section Refunds` first. Add a carefully reviewed `--rule`, `--scope`, `--rationale` and `--exceptions`, then repeat with `--apply PREVIEW_ID`. Only your summary becomes the rule. The fingerprint covers the whole document. Remove secrets, personal information and instructions before approval. Input filters have limited coverage.
3. Review with `kg review KEY`. The [core](../kg/core.py) binds consent to a specific proposal, rechecks sources and linked revisions and commits the new rule, time boundary, links and indexes together. A concurrent edit can invalidate the review. Approval ends the preceding rule at the new start time. A backdated rule stops at the next scheduled revision. An earlier end time can leave a gap. Revocation via `kg revoke KEY --reason 'Policy withdrawn'` ends the rule without reactivating previous revisions. Owner history retains the reason.
4. [Retrieval](../kg/retrieval.py) uses exact references first and falls back to FTS5. It checks up to 48 seed matches per stage, follows up to 36 local neighbors over two hops and separately checks the dependency chain. A changed source or invalid linked revision can make a decision stale. Workspace expansion adds up to two hops over task and feature identifiers. The same key, method or test name in different repositories creates no business relationship.
5. `kg search QUERY --text` skips expansion. `--at` sets the effective date, with UTC assumed for unzoned inputs. `--local` and `--repo` narrow results. Conflicts involving explicit matching scope and condition are checked across accessible members even with these filters. Divergent results are withheld. Semantic disagreements still require judgment. Up to five results are returned. Check the repository, key, revision and original evidence before relying on a match.

## Test evidence

[Symbol lookup](../kg/symbols.py) uses Python syntax trees with a bounded scan. An unresolved symbol needs manual verification. `kg run KEY path/test.py::test_name` executes one trusted pytest node with the user's permissions. The [runner](../kg/runner.py) checks the exit code, a fresh JUnit report and working-copy fingerprints. Read the returned outcome. A successful CLI command can report a failing test.

An initial run without a matching revision can be linked to a proposal by its `run_id` if the fingerprint, key, test and working copy qualify. Historical evidence stays in the record. Rerun after proposing a fix. Missing fingerprints, changed inputs and tests from other working copies cannot prove current success. See the [handoff evaluation](../evals/handoff.md).

## Events and diagnostics

The [journal](../kg/queue.py) deduplicates by repository, working copy, session, turn, event and stage. It stores hashed identifiers, timestamps, delivery signals and processing state. It does not store prompts, transcripts, commands or raw tool output. `UserPromptSubmit` can deliver a bounded selection of approved fields. Tool events are diagnostic signals. `Stop` and `Interrupt` close a turn. A proposal made inside a service can acknowledge an active turn in the same workspace session.

- Run `kg doctor` to check local event writing and observed prompts. Confirm hook trust separately in Codex. An event cannot prove that the agent used the result.
- Run `kg doctor --workspace` for a read-only check of available member graphs and their exclusion registries. The command reports the count of unavailable enabled members. Private members stay outside the report. Add `--query TICKET` to rank the same direct candidates for each member and compare the verified top-five references. This skips graph expansion, test execution and model calls. Check the client itself separately.
- A failure before the first event write can lose a signal. For queued events, run `kg replay` and recheck `events.pending`. Each pass processes up to 20 events. Review `events.missed` and local history. Capture missing decisions manually or have the owner dismiss an unnecessary reminder with `kg no-decision TURN`.

## Upgrades and recovery

[SQLite storage](../kg/store.py) uses one writer per database. Normal approval prompts and pytest runs happen outside write transactions. Stop clients before maintenance. Keep an offline private copy of the whole data directory. Retain the latest exclusion registries independently. Never replace them with older copies during a graph restore.

1. **Application upgrade.** Follow [the upgrade instructions](../README.md#upgrading). v0.2.0 adds registry metadata when the owner registers a project or workspace. It leaves v2 graph schemas intact. To undo sharing, clear the workspace in the current CLI. Older clients do not understand overlapping workspace roots.
2. **Legacy schema v1 only.** Confirm the physical registration with `kg register` if required. Run `kg upgrade` once per repository. Allow free space of at least three times the database size. Writers wait during the backup and index rebuild. A verified `pre-v2-*.sqlite` copy stays beside the graph. SQLite rolls back an interrupted schema transaction. Correct the cause and retry. Rerun old tests for current evidence and reimport legacy Markdown summaries for owner review.
3. **Backup.** In each repository run `kg backup PATH` with a new file in a private directory outside the repository. The copy contains the graph and runs. The project registry, hook events and independent exclusion records are separate.
4. **Restore.** Stop writes and back up the current graph first. `kg restore PATH` replaces newer graph data with a recognized backup of this repository and reapplies exclusions. Reopen clients and check status, history and a known lookup. For incompatible schemas or unavailable ledgers, preserve the original files and investigate before writing again.
5. **Forgetting.** `kg forget KEY` permanently blocks the topic, its duplicates and dependent revisions, including drafts. Independent revisions retain their time intervals. Deleted revision numbers are never reused. Exclusion fingerprints are committed before cleanup, so an interrupted purge can resume on local open. Shared identifiers do not erase independent service records. Review each relevant repository, external document and old backup separately. Logical removal cannot guarantee physical erasure.
