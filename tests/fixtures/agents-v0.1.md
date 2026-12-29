## Local project memory

For coding, debugging, testing and requests to remember a decision, run
`"${CODEX_HOME:-$HOME/.codex}/skills/local-kg/scripts/kg" probe` in the target project
before editing. Do this separately for each project. If disabled or unavailable, continue
normally without KG. Never register projects or change access on the user's behalf.

When enabled, follow the installed `local-kg` skill automatically. Search before edits,
check relevant code and tests, record test results, and propose new or changed decisions
with their rationale and solution. Keep each project's context separate. Never approve
your own proposals. Mention pending reviews briefly. Skip duplicate lookups when a
trusted KG hook already supplied the relevant context.
