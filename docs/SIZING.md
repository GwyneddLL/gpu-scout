# Size a workload from project files

Call `estimate_resources` with either `request.workload` or `request.source`.
The server reads files relative to its configured workspace. The estimate returns the normalized
`workload` object so Codex can pass it directly to `survey_compute` and `quote_gpu`.

| Source format | File | Evidence |
| --- | --- | --- |
| `model_config` | `config.json` | Standard Llama causal language model dimensions plus an optional `gpu_scout` object. For other models, supply `gpu_scout.parameters_billion` or a measured peak, and set KV dimensions explicitly when estimating analytically. |
| `python_metadata` | `train.py` | Declare a single top-level literal dictionary named `GPU_SCOUT_WORKLOAD`. GPU Scout parses the syntax tree and reads the dictionary. |
| `blender_profile` | `shot.blend` | Put workload JSON beside it at `shot.blend.scout.json`. Record peak VRAM and representative frame throughput with matching resolution, samples and assets. GPU Scout rejects a sidecar older than the scene. |

```json
{"request":{"source":{"format":"blender_profile","path":"shots/shot.blend"}}}
```

A sidecar for 240 frames at 12 seconds per frame can use this configuration.

```json
{
  "kind": "blender",
  "measured_peak_vram_gib": 18.5,
  "runtime_profile": {"unit": "frames", "work_units": 240, "units_per_second": 0.0833333333},
  "checkpoint_gb": 12.0,
  "output_gb": 6.0
}
```

The estimator recommends 23.2 GiB and estimates 48 minutes on the reference GPU. Market ranking
adds container startup, image and checkpoint downloads, output transfer, and provider billing
increments. Use a measured sample that includes representative heavy frames. File timestamps
provide a freshness check. Asset changes outside the scene file can still require a fresh profile.

Python metadata can describe a CUDA or ComfyUI job using a measured peak, or an LLM workload using
model and KV dimensions. Runtime profiles accept `tokens`, `steps`, `frames` and `items`.
Without a profile the runtime comes from `reference_runtime_minutes`, which defaults to 20.
The analytical Llama count models the embedding tables, grouped-query attention, MLP and norms
from the Transformers implementation. Other architectures need explicit data. GPU Scout applies a
25% VRAM margin, which can be insufficient for heavier activations or changes in backend.

[Transformers Llama implementation](https://github.com/huggingface/transformers/blob/main/src/transformers/models/llama/modeling_llama.py)
