# Provider setup

| Provider | Enable it | Supported |
| --- | --- | --- |
| Mock | Default with no GPU provider profile or credentials | Fully offline lifecycle and simulated costs |
| Runpod | `RUNPOD_API_KEY`, with `catalog:read` | Secure Pod catalog and availability. Set `allow_unrated` because the API lacks a historical reliability figure. |
| Vast.ai | `VAST_API_KEY`, scoped to market search | Verified on-demand offers, disk and bandwidth pricing inputs |
| OpenRouter | `GPU_SCOUT_OPENROUTER_PUBLIC=1` or `OPENROUTER_API_KEY` | Exact-model text endpoint plan. ZDR discovery requires a key. |
| Owned Docker | `GPU_SCOUT_DOCKER_PROFILE` with an absolute path to the operator's TOML | Actual NVIDIA containers on existing capacity. Explicit approval is required. |

Set the environment in the shell or operating system that starts Codex. For desktop sessions,
configure the launch environment before restarting the app. Use the least-privilege provider
key and keep it out of TOML, prompts, checked-in files, and container environments. The server
allows a separate endpoint catalog alongside whichever GPU providers you enable.

## Market and endpoint routes

Vast and Runpod support country filtering with lower-case two-letter codes such as `gb` and `us`.
Unknown compliance claims never satisfy a required flag. Runpod quotes are indicative and use
assumed network throughput where the catalog does not report it. The Vast API documentation
has inconsistent bandwidth unit descriptions. The adapter conservatively treats the returned
speed numbers as Mbps. All costs are estimates until the actual provider accepts the allocation.

GPU Scout has no paid vendor mutation adapter in this release. Enabling those surfaces would
require a verified maximum price, nonrenewing deadline, bounded extra charges, and safe
reconciliation of ambiguous creation.

`route_llm_endpoint` returns a base URL, model, upstream tag, limit, and a per-request cost
estimate based on input/output token counts and any flat request price. To call the endpoint with
your own approved client, pin `provider.only` to the returned upstream tag, set
`allow_fallbacks: false`, enforce the output limit, and use account and provider rate limits.
The broker does not send user prompts or hold an inference budget for a client outside it.
If policy requires ZDR, enforce it in the calling client's request and account policy.

[Runpod GPU catalog](https://docs.runpod.io/api-reference-v2/catalog/list-gpu-types) ·
[Vast offer search](https://docs.vast.ai/api-reference/search/search-offers) ·
[OpenRouter endpoint catalog](https://openrouter.ai/docs/api/api-reference/endpoints/list-all-endpoints-for-a-model)

## Connect an owned NVIDIA GPU

1. Use an existing Linux Docker Engine with an NVIDIA container runtime, synchronized clock,
   dedicated GPU slot and a trusted Docker context. Use a local Engine or a context with
   authenticated SSH/TLS. GPU Scout inherits the existing context and does not provision a host.
2. Preload a trusted image by immutable local image ID. It needs `/usr/bin/python3`,
   `/usr/bin/test`, and GNU `/usr/bin/timeout`. For example, build
   [the CUDA image recipe](../containers/Dockerfile.cuda) against your pinned NVIDIA Ubuntu base
   and install your workload's dependencies into the image. The Blender recipe uses a verified
   prebuilt Blender archive as described below.
3. Copy [the profile example](../examples/owned-gpu.toml), replace the context, GPU details and
   image IDs, and export `GPU_SCOUT_DOCKER_PROFILE` to that absolute path. Use
   `docker --context scout-gpu image inspect --format '{{.Id}}' gpu-scout-cuda` to find an image
   ID. Keep the profile, engine connection and approval ledger under the operator's control.
4. In Codex, survey with `allow_unrated: true`. Choose the owned offer, create a quote, and run
   `uv run --project /path/to/gpu-scout gpu-scout --state-dir /path/to/project/.gpu-scout approve QUOTE_ID`
   in your own terminal. Confirm the exact quote printed there, then approve the Codex tool call.

The owned lane charges $0 in provider fees through GPU Scout. Electricity and any standing host
bill remain with the operator. It creates an isolated container on capacity that already exists.
It uses a root read-only image, a bounded tmpfs, no persistent mounts and no container network.
Preload models or bundles into the image, or transfer one workspace file at a time up to 64 MiB
per file and within the quote's total byte allowance. Paths below
`/workspace/gpu-scout/<lease_id>/` are available to unprivileged job commands.

Terminate after retrieving files. The host-side supervisor independently exits at the deadline
and Docker removes the running container. A created-but-never-started container cannot execute.
The local reaper reconciles that slot and any other ambiguous outcomes after reconnecting.
After a host change, restore the original context to confirm cleanup.

## Headless Blender

Use [the Blender image recipe](../containers/Dockerfile.blender) with an NVIDIA CUDA Ubuntu base
pinned by digest and an official Linux archive renamed `containers/blender.tar.xz`. Set
`BASE_IMAGE` and the publisher-verified `BLENDER_SHA256` at build time. Set `blender_image` in
the owned profile to the resulting image ID. Validate your image with your host driver and scene
before running valuable work.

Quote a `blender` workload, upload the approved `.blend` and any relative assets, then call
`render_blender_frame`. It defaults to OptiX and PNG. CUDA and OpenEXR are also supported.
The tool disables automatic Blender scripts, renders one frame, retrieves the approved output,
and closes the lease on success or after a failed render/download. Rendering a large frame sequence,
large-file transport and hardware interoperability are outside this release's verified scope.

[Blender Cycles command line reference](https://docs.blender.org/manual/en/4.2/advanced/command_line/arguments.html)
