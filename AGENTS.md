# Working on Local KG

Follow the [portable instructions](examples/AGENTS.md). Before investigating a
project, run `"${CODEX_HOME:-$HOME/.codex}/skills/local-kg/scripts/kg" probe`
if installed. Continue normally if unavailable or disabled. When enabled, use
[local-kg](skills/local-kg/SKILL.md) for lookup, verification and proposals.
For a workspace, verify each source and run each test in its owning repository.
Leave access changes and approvals to the owner.

## Development

- Start with the [README](README.md) and [domain terms](DOMAIN.md). Consult the
  [specification](docs/specs/local-kg.md) for acceptance criteria and the
  [architecture](docs/architecture.md) for isolation, storage and recovery.
- Use synthetic data and disposable directories. Keep project memory, machine
  paths, personal settings and real transcripts outside the repository.
- Run `make check` for development and `make release-check` for a release.
  Do not run `make install` as a routine check. See the [evaluation guide](evals/README.md)
  and [independent chat scenario](evals/handoff.md) for manual checks.
- For design background see the [research](docs/research/local-kg.md) and
  [comparison of existing solutions](docs/research/solutions-and-studies.md).
