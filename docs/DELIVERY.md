# GPU Scout delivery ledger

The challenge had at most ten user prompts. Three were used. Slots 4–10 are available for review
or revisions. The handoff contains the portable demo, transcript, release builds and QA evidence.

| Prompt | Delivered | Evidence |
| --- | --- | --- |
| 1 | Core broker, atomic lease ledger, sizing and cost models, budget reservation, TTL recovery, structured MCP and mock lifecycle | [QA](qa/TURN_01.md) |
| 2 | File-based sizing and profiled runtime, misuse checks, audit CLI and standalone judge demo | [QA](qa/TURN_02.md) |
| 3 | Runpod and Vast market adapters, OpenRouter routing, approved owned-GPU Docker execution, Blender workflow, Codex installation and final handoff | [QA](qa/TURN_03.md) |

Runpod and Vast are survey-only. The executable GPU lane uses an operator's existing Docker host.
The public OpenRouter catalog and Codex installation were exercised against their real interfaces.
The Docker and Blender workflows were verified against simulated engine contracts in this workspace.
See [provider setup](PROVIDERS.md) and [security assessment](SECURITY.md).
