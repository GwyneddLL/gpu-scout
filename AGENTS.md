# GPU Scout project instructions

This product is being delivered within ten user prompts. Read docs/DELIVERY.md at the beginning of
each continuation and update its prompt count, implemented scope and observed QA. Preserve the
original product objective; do not mistake the current offline milestone for the final deliverable.
Group milestones in larger passes where possible. Maintain submission/prompt-summary.md and keep
the transcript ready for the final handoff. The judge demo must open offline and be assessable
within two minutes. See submission/README.md.

Use Python 3.11+, src layout, uv/uv.lock, official MCP SDK v2 MCPServer, strict Pydantic contracts and
async provider interfaces. No print calls in src/gpu_scout. Diagnostic logging goes only to stderr.
Provider errors, credentials, prompts and raw artifact contents must not enter diagnostic/audit logs.

Tests are offline and use fake providers or mocked HTTP. Do not create paid cloud resources, transmit
project data externally or publish packages without explicit bounded user authorization. Read
docs/ARCHITECTURE.md and docs/SECURITY.md before enabling any live capability. A local TTL loop and a
boolean capability flag do not establish a hard USD cap or crash-independent teardown guarantee.

Validate provider data at persistence boundaries. Keep ambiguous outcomes visible and reserved.
Never retry a create blindly or treat temporarily absent resources as final without creation fencing.
Use local SQLite atomic transactions; do not hold them across provider network calls.

Before reporting a phase done: run Ruff, strict mypy, relevant tests and package build; record what
actually ran and any unverified surfaces. CI configured is not CI executed. Mock execution is not
live execution. Keep examples and user-facing docs accurate to current behavior.

On this Windows sandbox, use a workspace-local UV_CACHE_DIR if the default cache is inaccessible.
An isolated uvx smoke test also needs workspace-local UV_TOOL_DIR and UV_TOOL_BIN_DIR. Python 3.12
is the locally verified interpreter; the CI matrix covers 3.11–3.14 once run remotely.
