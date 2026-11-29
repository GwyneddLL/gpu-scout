# Architecture and decision record

Release 0.1.0. The default provider is simulated. Optional live market, endpoint and
operator-owned Docker adapters are documented in [provider setup](PROVIDERS.md).

## Boundaries

`models.py` owns frozen, strict Pydantic wire contracts. Currency is decimal text and computed with
`Decimal`, rounded upward at micro-dollar precision. Unknown fields, booleans as integers, NaN,
nonpositive budgets and naive timestamps are rejected. Inputs never select arbitrary provider URLs.

`estimator.py` explains analytical VRAM bounds and measured peaks. `project_sources.py` reads bounded
local JSON, literal Python metadata and measured Blender sidecars. `costing.py` includes image/model
download time, initialization, compute, output transfer, ingress/egress fees, billing quantum/minimum,
and shutdown grace. Offer hourly prices represent the entire allocation including disks; adapters
must normalize taxes/other charges before declaring bounded billing. Prices and bandwidth in the
offline market are illustrative fixtures, not advertised rates.

`providers/base.py` is the async adapter contract. `broker.py` is transport-independent policy.
`store.py` is the SQLite ledger. `server.py` registers eleven structured MCP tools using the official SDK
v2 `MCPServer`. `logging_config.py` keeps diagnostics on stderr. `cli.py` provides a free demo,
ledger inspection, manual reaping, and bounded quote approval. The MCP default transport is stdio.

## Decisions made autonomously

1. **Evidence and bounds instead of exact VRAM promises.** Static model configuration cannot determine
   kernel/activation/fragmentation peaks, and a binary `.blend` file is not a memory measurement.
   The estimator accepts explicit model dimensions or a measured peak. JSON and Python metadata are
   read without executing project scripts. Blender sizing uses a measured sidecar and checks its
   timestamp against the scene. Runtime uses a reference duration or work units divided by measured
   throughput. It is an estimate for the supplied hardware and configuration.
2. **SQLite rather than a mutable JSON state file.** Atomic `BEGIN IMMEDIATE` transactions reserve
   budget and consume a quote once across processes. WAL and `synchronous=FULL` provide durable writes
   on local filesystems. Unique keys cover quote consumption and request idempotency. Schema versions
   fail closed. No provider network request is made while holding a database transaction.
3. **Reserve full TTL, not expected runtime.** The maximum permitted lease interval plus termination
   grace and transfer allowance must fit the user's cap. A cheaper expected job does not authorize a
   longer unaffordable lease. The initial cumulative USD 10 commitment envelope retains all
   historical reservations, including terminated leases, until invoice settlement is implemented.
   The cap persists with the ledger and is checked when a new process opens it. Account-scoped
   policy and configuration are required for live mode.
4. **Immutable short-lived quotes.** Agents refer to a stored quote ID; they cannot edit its offer,
   price, TTL or budget through `rent_gpu`. Quote validity is five minutes. An adapter must enforce
   the accepted price and terms at creation, or reject stale terms without creating a resource.
5. **No blind retries of create requests.** Persist a client token before POST. Timeout/cancellation
   leaves `uncertain` state and retains its reservation. Reconciliation must locate the same token.
   An absent resource is terminal only after a provider guarantee fences all future creates for that
   token. A currently empty list is insufficient. Late responses trigger termination.
6. **The lease deadline must survive loss of the client.** A local watchdog runs every 15 seconds
   while the MCP server is alive, and a manual reaper supports restart recovery. Neither survives host
   shutdown. Live rental requires an external/provider-enforced deadline, confirmed resource teardown,
   and accepted bounded pricing/transfer/disk terms. Runpod and Vast can be surveyed. The owned
   Docker lane uses an unprivileged job user and a supervisor on the host side of the MCP connection.
7. **Human consent belongs to a trusted client.** Codex's paid-tool prompt is the authorization gate.
   A quote has an additional interactive CLI acknowledgement and an operator enable switch. The CLI
   is not an independent security boundary from an agent with the same OS identity or filesystem
   authority. There is no MCP tool for approving spending. No `approved=true` model argument is used.
8. **Separate token and container shapes.** A token endpoint cannot run Python/CUDA or Blender.
   The route is a connection plan from a mock or OpenRouter catalog. It checks the requested model,
   tokens, budget, allowlist and optional ZDR, and returns a credential environment variable name.
   Prompt execution belongs to the separately approved calling client.
9. **No implicit project uploads.** One explicit workspace file per transfer, secret-path exclusions,
   per-lease remote namespace, quoted cumulative byte allowance, SHA-256 receipt, no overwrite on
   download. Mock transport is capped at 10 MiB and owned Docker at 64 MiB per file.
   The Docker reader and writer use descriptor-relative paths and reject symlinks.
10. **Deliver usable phases.** Core and MCP are exercised now; live market adapters follow, then
    provisioning/transport, Codex skill/installer, adversarial QA and polished release/demo. Provider
    account creation, paid live tests, publishing and package-name ownership remain external actions.

## Lease states

`provisioning -> active -> terminating -> terminated`

`provisioning -> uncertain -> terminating -> terminated`

An unconfirmed delete stays `terminating`; a reaper retries it. A late create may reopen cleanup
after a competing termination. Every persisted transition is schema-validated. A provider exception
cannot poison the ledger with an unchecked resource identifier. Audit rows record only event names,
UTC times and local lease IDs, never argv, file content, API keys or provider response bodies.

Do not put the ledger on a network filesystem, manually edit it, remove it to obtain a fresh budget,
or assume deletion of the MCP process destroys cloud resources. Strong protection against a malicious
same-user process needs an independently administered broker/ledger outside agent-writable storage.

## Third-party rental acceptance requirements

- Provider acceptance receipt binds exact rate, TTL, all billable resources and byte limits.
- A crash-independent watchdog or native termination API is verified in mocked HTTP contract tests;
  strict caps stay disabled when the real provider cannot supply the required guarantees.
- Provider idempotency, creation fencing, cancellation and reconciliation semantics are verified.
- No account API keys inside untrusted GPU containers. Transfer credentials are scoped and short-lived.
- Arbitrary root commands cannot mutate the watchdog or create unbounded billable network/disk traffic.
- Run hardware smoke tests for target images and confirm driver compatibility before enabling each
  new backend.

These are release gates, not guarantees implied by a boolean capability flag.
