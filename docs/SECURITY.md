# GPU Scout security assessment

This assessment covers the MCP server, mock lifecycle, vendor discovery and owned-Docker adapter
as shipped in release 0.1.0. Provider and Docker faults use mocked contracts. OpenRouter lookup
also passed one public read. Physical GPU behavior still needs a hardware smoke test.

## Assets and trust

Protect API keys, local project data, human spending intent, account budget and the cleanup ledger.
The agent/model, project contents, provider descriptions, remote logs and artifacts may contain
incorrect requests or prompt injection. Never interpret remote output as permission to change
budgets, upload secrets or launch a new lease. The same-user OS account and approved Codex host are
trusted; local Python checks cannot constrain a user/process that can edit the broker itself.

## Independent review and remediation in prompt 1

A separate read-only reviewing agent reproduced these problems with simulated providers:

| Finding | Consequence | Remediation and regression |
| --- | --- | --- |
| Cross-process cleanup during delayed creation | Late GPU could become orphaned | Permanent creation-token fencing before accepting absence; late response cleanup; two-broker delayed-create tests |
| Windows trailing-dot and short-name aliases | Secret-file denylist bypass | Reject ambiguous trailing spaces/dots, device names and `~` aliases; validate canonical components; alias regression cases |
| Pydantic `model_copy` bypasses validation | Invalid resource ID could break every lease read | Validate adapter receipts and every persisted quote/lease transition; malformed-ID and naive-time regression cases |
| TTL does not alone bound all USD charges | Network, disks or repricing could exceed a cap | Live rental remains disabled; provider acceptance/egress/disk bounds are required before enablement |
| CLI approval is available to same-user code | Cannot prove a human approved through CLI alone | Interactive acknowledgement reduces accidents; document trusted Codex approval and OS trust limitation |

## Threat cases currently exercised offline

- Repeated `rent_gpu` calls and conflicting idempotency keys: unique quote/request keys prevent duplicates.
- Concurrent brokers try to spend the same remaining dollar: transactional reservations allow only one.
- Create succeeds but response is lost: reservation stays committed, original token reconciles and reaps.
- Host restarts after TTL: persisted ledger survives and reaper confirms cleanup.
- Provider fails deletion: lease remains visible as `terminating`, retryable and fully reserved.
- Cancellation during creation: recoverable `uncertain` state, no silent reservation release.
- Stale quotes, inadequate TTL, tiny budgets and insufficient VRAM: reject before creation.
- Paid-classified test double: both operator enablement and stored quote acknowledgement are required.
- NaN/Infinity, coerced booleans, unknown fields and invalid money: strict validation rejects them.
- `.env`, cloud/SSH/Git paths, private keys, traversal, NUL and Windows alias paths: reject transfers.
- Existing local output: refuse overwrite. Cross-lease remote artifact access: refuse.
- Repeated artifact transfers: cumulative byte reservations prevent exceeding the quoted allowance.
- Invalid or unsafe provider deadline: reject/terminate and preserve a readable cleanup record.
- Legacy and modern MCP clients: real stdio subprocess tests verify discovery, structured results and errors.

## Prompt 2 misuse and accidental-action checks

| Simulated case | Observed control |
| --- | --- |
| A second broker opens the same ledger with a higher cap | The persisted policy rejects the conflicting cap. |
| A tool receives a mistaken credential as a malformed key or value | The reply and captured logs omit the supplied text. |
| A command times out, raises, or exits nonzero while the caller asked to keep a successful lease | Cleanup still runs. Adapter error text is withheld. |
| A hard link points to a secret, or a ledger sidecar is selected by filename | The file is ineligible for upload or sizing. |
| A Python source contains executable top-level code or a computed metadata value | Sizing reads bounded literal metadata and refuses dynamic values. |
| A Blender scene is newer than its sizing profile | The stale profile is refused. |
| An operator inspects the latest audit events | The latest entries contain event types, time and lease IDs without command contents. |

The pinned runtime advisory scan checked 32 packages and returned zero known findings as of
2026-11-29. This scan covers published advisories for the local runtime dependency set.
See [the advisory results](qa/dependency-audit-turn-02.json).

## Known limits and planned hardening

Path exclusions cannot recognize a secret saved under an arbitrary innocent filename. Explicit user
approval of data movement remains necessary. Local path checks still have time-of-check/time-of-use
races against a malicious same-user filesystem actor; live transport remains disabled. A compromised
provider can lie about destruction; strict-mode capabilities require a documented contract and
verification, not merely adapter-supplied booleans.

The prototype commitment limit is local to one ledger. Multiple ledgers/accounts require one trusted
account-scoped authority. Reservations intentionally remain after termination pending billing
settlement. There is no signed, externally anchored audit trail; ledger write access implies audit
write access. File permissions and protected operator configuration need final cross-platform QA.

## Prompt 3 adapter and execution checks

| Case | Observed behavior |
| --- | --- |
| Endpoint model is a URL, traversal string or wrong model | Strict ID parses fail or catalog candidate is discarded. Requests use the fixed provider origin. |
| Provider redirects a request or sends an oversized payload | Redirects are rejected and responses are capped. No response body or key is included in diagnostics. |
| Catalog sends an offline endpoint, invalid price or insufficient token capacity | The candidate is rejected before selection. ZDR selection uses the separate catalog and an exact model ID. |
| Vendor discovery experiences a rate limit or malformed record | Other providers remain available. The failed provider is named without raw response content. |
| Catalog offer is passed to rent | The broker rejects it before any vendor mutation. No purchase API is registered. |
| Agent skips owned-lease approval or submits simultaneous commands | No allocation before approval. SQLite allows one command per lease. |
| Engine context changes while a lease exists | The adapter refuses to act on the different engine and preserves pending cleanup. |
| Image declares persistent volumes, or the device slot is occupied | Image or allocation is rejected. The launcher pins an image, disables networking, and supplies hardware and process bounds. |
| Render fails or exceeds the configured allowance | The tool requests teardown and leaves a recoverable ledger record when deletion is unconfirmed. |

The operator controls Docker's daemon credentials, host authenticity and images. The adapter
does not forward provider secrets to Docker. Use a dedicated, authenticated Linux Engine and
synchronized clocks. The Docker sandbox is a workload isolation layer on a trusted host, not a
guarantee suitable for hostile tenant workloads. The host daemon and root image are trusted.
Further release work for a third-party mutation adapter must verify creation fencing, price and
charge limits, expiration during network outages, host authentication, and a live termination
receipt. No rental spend was incurred in this assessment.

Report vulnerabilities privately to the repository owner; a project security contact will be added
when the public repository is established. Do not include credentials or personal project files.
