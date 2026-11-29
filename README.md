# GPU Scout

GPU Scout is an Apache 2.0 Codex plugin and MCP server for estimating GPU workloads, comparing
total job costs, finding token endpoints, and running time-boxed jobs on an operator-owned GPU.

[Open the offline judge demo](demo/index.html) in any browser. It opens as a single local HTML
file and shows a real broker run with a mock provider. A $1.60/hour offer worked out to $0.36 for
the sample job, while the $1.00/hour offer worked out to $2.18 after checkpoint download time.
The run also demonstrates spend rejection, artifact verification and TTL recovery. Spend was $0.

## Install in Codex

From an extracted source release or checkout, with Python 3.11+, `uv` and `codex` installed:

```console
uv run --frozen --no-dev python tools/install_codex.py
```

Start a new Codex chat in the project to be sized and invoke `$gpu-scout`. The installer registers a
local marketplace and installs its skill and MCP server. Keep the checkout at the same path.
Use `--prepare-only` to review the generated marketplace. The generated server uses approvals
for mutations and passes secrets through an environment allowlist. A
[manual MCP configuration](examples/codex.config.toml) is available for a fixed workspace.

The package entry point runs over stdio. From a release wheel, use
`uvx --from /absolute/path/to/gpu_scout_mcp-0.1.0-py3-none-any.whl gpu-scout-mcp`.

## What it can do

| Work | Tool |
| --- | --- |
| Estimate VRAM and runtime from workload inputs, Llama JSON, literal Python metadata or a measured Blender profile | `estimate_resources` |
| Rank available compute by job cost including cold start and transfers | `survey_compute` |
| Find a text endpoint for an exact model and token budget | `route_llm_endpoint` |
| Review a quote and rent an approved allocation | `quote_gpu`, `rent_gpu` |
| Transfer an explicit file or execute bounded argv with optional streamed logs | `sync_artifacts`, `run_remote_cmd` |
| Render a Cycles frame, retrieve it and tear down the lease | `render_blender_frame` |
| Inspect leases and confirm cleanup | `list_leases`, `terminate_gpu`, `reap_expired_leases` |

The default is offline. Add credentials to enable live Runpod and Vast surveys, or turn on public
OpenRouter discovery. Cloud offers are previews. This release cannot purchase Runpod or Vast GPUs.
For actual GPU execution, configure an existing NVIDIA Docker host with a preloaded image. GPU Scout
uses the host's container deadline and reserves one device slot. See
[provider setup and limitations](docs/PROVIDERS.md) and [sizing examples](docs/SIZING.md).

```console
uv run --frozen gpu-scout demo
uv run --frozen gpu-scout --state-dir /path/to/state leases
uv run --frozen gpu-scout --state-dir /path/to/state audit --limit 20
uv run --frozen gpu-scout --state-dir /path/to/state reap
```

MCP tools accept a strict `request` object and USD decimal strings such as `"2.50"`.
SQLite records the quote, reservation, lease status and audit events. Full-TTL reservations
include termination grace and transfers. Terminal states are only recorded after confirmed
cleanup. A simulated ledger has a $10 cumulative envelope and retains historical reservations.

```console
uv sync --frozen
uv run --frozen ruff check src tests tools
uv run --frozen mypy src
uv run --frozen pytest
uv build
```

[Architecture](docs/ARCHITECTURE.md) · [Security assessment](docs/SECURITY.md) ·
[Release QA](docs/qa/TURN_03.md) · [Challenge delivery ledger](docs/DELIVERY.md)
