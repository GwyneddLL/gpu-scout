# Prompt 1 verification

Date: 2026-11-29. Local platform: Windows, CPython 3.12.13. This is an offline foundation milestone,
not a completed product or live-provider certification.

| Check | Observed result |
| --- | --- |
| `pytest -q --cov=gpu_scout --cov-report=term` | 77 passed; 89% statement coverage |
| `ruff check src tests` | Passed |
| `ruff format --check src tests` | Passed |
| `mypy src` | Passed; strict mode, 14 source files |
| `uv build --offline` | Wheel and source distribution built |
| Archive inspection | License included; no cache, virtual environment or ledger packaged |
| Isolated wheel entry point through `uvx --from <wheel> gpu-scout-mcp demo` | Passed; all leases terminated; USD 0 actual spend |
| Independent safety review follow-up | All 3 reproduced bugs fixed; focused 33-test rerun passed |
| Cross-platform Python 3.11–3.14 CI | Workflow defined; not executed remotely |
| Provider API calls, paid GPUs, endpoint prompts | None |
| Comprehensive cybersecurity assessment | Preliminary review completed; full adversarial phase pending |

Machine-readable evidence: [JUnit results](pytest.xml) and [isolated demo JSON](demo.json).
The demo artifact/ledger itself is intentionally temporary and is deleted after the run.

The mock demo shows why hourly price is insufficient: the USD 1/hour 50 Mbps offer takes over two
hours for cold start plus the sample job, whereas the USD 1.60/hour 2 Gbps offer is estimated at
about USD 0.36. Its full 30-minute permitted lease reserves about USD 0.83 including shutdown grace.
These are synthetic fixtures, not live market prices or runtime benchmarks.

Modern and legacy MCP stdio subprocesses were exercised, as well as structured output/error handling
and a complete tool-level quote/rent/execute/terminate flow. Fault cases include lost create response,
cross-process create/terminate races, malformed receipts, cancellation, expiry/restart recovery,
failed deletion, conflicting idempotency keys, simultaneous budget claims and secret-path aliases.

The local default uv cache directory was outside the write sandbox, so a workspace cache was used.
Dependency acquisition and isolated wheel dependency resolution required permitted PyPI access;
the test suite and workload demo themselves do not use a provider network or keys.
