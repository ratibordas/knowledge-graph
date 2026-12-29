## Local project memory

For project questions, including read-only questions about business rules, UI behavior,
API responses, exceptions or tests, as well as coding, debugging, testing and requests
to remember a decision, start by running
`"${CODEX_HOME:-$HOME/.codex}/skills/local-kg/scripts/kg" probe` in the target project
before searching the source. Do this separately for each project. If disabled or unavailable, continue
normally without KG. Never register projects or change access on the user's behalf.

When enabled, use the installed `local-kg` skill automatically. Before reading project
code, run the same script with `search` and a few relevant terms, unless a trusted KG
hook already supplied the relevant context. Verify the result against source and tests.
For read-only questions, cite the matching decision if useful and make no updates.
For implementation work, record test results and propose new or changed decisions with
their rationale and solution. Keep each project's context separate. Never approve your
own proposals. Mention pending reviews briefly.
