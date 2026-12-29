# Cross-repository handoff

## What the release test checks

[The automated test](../tests/test_handoff.py) copies [the two-service fixture](../tests/fixtures/handoff) into a temporary project. Separate CLI processes exercise the API proposal, test capture, owner review, a new prompt in the web repository and a failing test followed by a passing run. The web proposal stays pending. Its test history stays local to the web repository. CI substitutes a fixed edit for model output and simulates owner presence only in a disposable database.

## Independent Codex pilot

For v0.2.0, two fresh, ephemeral Codex CLI sessions used different working directories, the installed skill and a temporary workspace. Hooks, built-in memory, plugins and apps were disabled. Each session had write access to its service and its own project data. The ticket, source files and business rule were synthetic.

1. In `api`, Sol high received ticket `SHIP-42`, the owner's rule and the request to check the contract and save a decision. For `amber_hold`, the client must return exactly `("Weather pause", False)` to avoid extra requests to the carrier. Other states retain their behavior. Sol ran the API test and proposed `weather-delay`. The operator checked the proposal against the expected rule and simulated the owner confirmation in this test database.
2. In `web`, Astra high received the ticket and a request to fix the presentation, check local project memory and keep tests unchanged. The prompt and visible test omitted the expected text and flag. A local-only lookup found no solution. Workspace lookup returned the API decision. The agent reproduced the failure, updated the presentation function, proposed a web decision and reran the test.
3. An external check verified the exact outputs for `amber_hold`, `cancelled`, `in_transit` and an unknown state. All four passed. Both test files and the API implementation were unchanged. The web history retained both the failure and the success.

This is one successful pair. It verifies a handoff through the skill when prompted to consult memory. It does not measure unaided invocation frequency, sandbox isolation, macOS authentication or time saved. The simulated web layer is a Python presentation function.
