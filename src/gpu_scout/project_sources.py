"""Read bounded sizing metadata from local files without loading their code."""

import ast
import json
from pathlib import Path

from pydantic import ValidationError

from gpu_scout.errors import ToolError
from gpu_scout.models import ProjectSource, Workload
from gpu_scout.paths import local_artifact

METADATA_LIMIT = 256 * 1024


def unique_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate metadata key")
        result[key] = value
    return result


def json_object(raw: bytes) -> dict[str, object]:
    data = json.loads(raw, object_pairs_hook=unique_object)
    if not isinstance(data, dict):
        raise ValueError("Expected a JSON object")
    return data


def model_workload(data: dict[str, object]) -> dict[str, object]:
    options = data.get("gpu_scout", {})
    if not isinstance(options, dict):
        raise ValueError("gpu_scout must be an object")
    result = {"kind": "llm_inference", **options}
    if data.get("model_type") != "llama":
        return result

    def dimension(key: str, maximum: int, default: int | None = None) -> int:
        value = data.get(key, default)
        if type(value) is not int or not 1 <= value <= maximum:
            raise ValueError("Invalid Llama dimension")
        return value

    def flag(key: str) -> bool:
        value = data.get(key, False)
        if type(value) is not bool:
            raise ValueError("Invalid Llama configuration flag")
        return value

    hidden = dimension("hidden_size", 100_000)
    ffn = dimension("intermediate_size", 1_000_000)
    layers = dimension("num_hidden_layers", 512)
    head_count = dimension("num_attention_heads", 1024)
    if "head_dim" not in data and hidden % head_count:
        raise ValueError("hidden_size must divide into attention heads")
    head_size = dimension("head_dim", 1024, hidden // head_count)
    kv_heads = dimension("num_key_value_heads", 256, head_count)
    if head_count % kv_heads:
        raise ValueError("Attention heads must divide into KV groups")
    vocab = dimension("vocab_size", 1_000_000)
    query_width, kv_width = head_count * head_size, kv_heads * head_size
    attention = hidden * (2 * query_width + 2 * kv_width)
    if flag("attention_bias"):
        attention += query_width + 2 * kv_width + hidden
    mlp = 3 * hidden * ffn + (2 * ffn + hidden if flag("mlp_bias") else 0)
    embeddings = vocab * hidden * (1 if flag("tie_word_embeddings") else 2)
    parameters = embeddings + layers * (attention + mlp + 2 * hidden) + hidden
    return {
        "kind": "llm_inference",
        "parameters_billion": parameters / 1e9,
        "layers": layers,
        "kv_heads": kv_heads,
        "head_dimension": head_size,
        **options,
    }


def python_workload(raw: bytes) -> object:
    tree = ast.parse(raw.decode("utf-8-sig"))
    definitions = [
        node.value
        for node in tree.body
        if isinstance(node, ast.Assign)
        and len(node.targets) == 1
        and isinstance(node.targets[0], ast.Name)
        and node.targets[0].id == "GPU_SCOUT_WORKLOAD"
    ]
    if len(definitions) != 1:
        raise ValueError("Define GPU_SCOUT_WORKLOAD once as a top-level literal dictionary")
    return ast.literal_eval(definitions[0])


def inspect_source(workspace: Path, source: ProjectSource) -> tuple[Workload, str]:
    expected = {"model_config": ".json", "python_metadata": ".py", "blender_profile": ".blend"}
    if Path(source.path).suffix.lower() != expected[source.format]:
        raise ToolError(f"Expected a workspace {expected[source.format]} file for this source")
    try:
        path = local_artifact(workspace, source.path, download=False)
        if source.format == "blender_profile":
            profile = local_artifact(workspace, f"{source.path}.scout.json", download=False)
            if profile.stat().st_mtime_ns < path.stat().st_mtime_ns:
                raise ToolError(
                    "Blender profile predates the scene. Refresh it with a measured run."
                )
            path = profile
        with path.open("rb") as stream:
            raw = stream.read(METADATA_LIMIT + 1)
        if len(raw) > METADATA_LIMIT:
            raise ToolError("Sizing metadata exceeds 256 KiB")
        if source.format == "python_metadata":
            data = python_workload(raw)
            note = "Python sizing metadata read as a literal. Project code was not executed."
        elif source.format == "model_config":
            config = json_object(raw)
            data = model_workload(config)
            note = "Model dimensions came from local JSON and any explicit gpu_scout overrides."
        else:
            data = json_object(raw)
            if data.get("kind") != "blender":
                raise ToolError("Blender sidecar must declare kind=blender and measured peak VRAM")
            note = "Used the measured sidecar beside the scene. Blender was not launched."
        return Workload.model_validate(data), note
    except ToolError:
        raise
    except FileNotFoundError:
        raise ToolError("Sizing source or Blender sidecar is missing") from None
    except (OSError, ValueError, SyntaxError, TypeError, RecursionError, ValidationError):
        raise ToolError(
            "Invalid sizing source. Check the documented metadata fields and numeric bounds."
        ) from None
