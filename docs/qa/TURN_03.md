# Release QA

GPU Scout 0.1.0, tested 2026-11-29 on Windows and CPython 3.12.13.

| Check | Result |
| --- | --- |
| Offline tests | 113 passed, 85% statement coverage. Includes modern and legacy MCP subprocesses. |
| Static checks | Ruff and strict mypy passed. |
| Budget and recovery | Approval gate, cumulative reservations, conflicting brokers, timeouts, cancellation, ambiguous creates, changed Docker Engine identity, slot ownership, command fencing and reaping. |
| Catalog and endpoint misuse | Mock HTTP contract tests cover country/VRAM routing, unknown reliability, invalid prices, over-budget results, redirects, malformed addresses and oversized bodies. |
| Public OpenRouter | One unauthenticated request to the public model catalog returned an eligible endpoint. Zero prompts sent and zero spend. |
| Runpod and Vast.ai | Authenticated response shapes and filters exercised with mocks. No provider accounts or purchases used. |
| Docker and Blender | Lifecycle, safe command arguments, upload/download, failure recovery and automatic Blender teardown exercised against an engine double. Physical GPU, image build and OptiX compatibility remain hardware acceptance checks. |
| Codex installation | The actual Codex CLI installed the plugin and recognized its stdio server in an isolated local profile. Skill validation passed. |
| Dependency scan | The same locked runtime set from prompt 2 contains 32 examined versions and zero known advisory matches on the test date. |
| Release artifacts | Source archive and wheel built. The packaged CLI and bundled offline demo were exercised locally. |

[JUnit results](pytest-turn-03.xml) · [Dependency advisory JSON](dependency-audit-turn-02.json) ·
[Security assessment](../SECURITY.md) · [Offline demo](../../demo/index.html)

The Windows and Linux CI matrix is included. This workspace did not execute remote CI or publish to
PyPI. Paid cloud provisioning remains outside this release. No cloud resources were created.
