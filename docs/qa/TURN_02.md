# Prompt 2 verification

Windows, CPython 3.12.13, 2026-11-29.

| Check | Observed result |
| --- | --- |
| Offline suite | 95 tests passed with 89% statement coverage |
| Ruff and strict mypy | Passed |
| Local package build | Wheel and source distribution built |
| Isolated wheel CLI | `uvx --offline --from <wheel> gpu-scout-mcp demo` reproduced the guardrail outcomes with zero spend |
| MCP and lifecycle | Modern and legacy stdio tests, structured errors, restart/TTL recovery, idempotency and budget reservations |
| Misuse checks | Runtime input validation, one persisted cap per ledger, secret-path aliases, suppressed malformed request contents, and command failure cleanup |
| Runtime dependency advisory scan | 32 dependency versions checked. Zero known findings and zero skipped. |
| Judge demo | Standalone local HTML validated in headless Chrome with external hostname resolution disabled. Captured from a real broker run with a simulated provider. |

The example compares a 2 Gbps GPU at $1.60/hour with a 50 Mbps GPU at $1.00/hour. Their estimated
job costs are $0.36 and $2.18. The broker rejects a $0.10 cap before creating a GPU, reuses the
lease on retry, verifies the retrieved artifact and cleans up a separate expired lease. The
recorded actual spend is $0.00. Judge usability will be timed again on the release candidate.

Evidence: [JUnit](pytest-turn-02.xml), [dependency advisory JSON](dependency-audit-turn-02.json)
and [standalone HTML](../../demo/index.html).
