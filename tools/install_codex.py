"""Prepare and register the local GPU Scout Codex marketplace in one command."""

import argparse
import json
import shutil
import subprocess  # noqa: S404 - fixed argv for the Codex CLI
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MARKETPLACE = "gpu-scout-local"
ENV_VARS = [
    "RUNPOD_API_KEY",
    "VAST_API_KEY",
    "OPENROUTER_API_KEY",
    "GPU_SCOUT_OPENROUTER_PUBLIC",
    "GPU_SCOUT_DOCKER_PROFILE",
]
NO_PROMPT = ["estimate_resources", "list_leases"]


def write_json(path: Path, data: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")


def prepare(root: Path, marketplace: Path) -> None:
    plugin = marketplace / "plugins" / "gpu-scout"
    for rel in [".codex-plugin/plugin.json", "skills/gpu-scout/SKILL.md"]:
        dest = plugin / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(root / "plugins" / "gpu-scout" / rel, dest)
    write_json(
        plugin / ".mcp.json",
        {
            "mcpServers": {
                "gpu_scout": {
                    "command": "uv",
                    "args": [
                        "run",
                        "--frozen",
                        "--no-dev",
                        "--project",
                        str(root),
                        "gpu-scout-mcp",
                    ],
                    "env_vars": ENV_VARS,
                    "startup_timeout_sec": 45,
                    "tool_timeout_sec": 3900,
                    "default_tools_approval_mode": "prompt",
                    "tools": {name: {"approval_mode": "approve"} for name in NO_PROMPT},
                }
            },
        },
    )
    write_json(
        marketplace / ".agents" / "plugins" / "marketplace.json",
        {
            "name": MARKETPLACE,
            "interface": {"displayName": "GPU Scout local"},
            "plugins": [
                {
                    "name": "gpu-scout",
                    "source": {"source": "local", "path": "./plugins/gpu-scout"},
                    "policy": {"installation": "AVAILABLE", "authentication": "ON_INSTALL"},
                    "category": "Developer Tools",
                }
            ],
        },
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--prepare-only", action="store_true", help="Generate files without installing"
    )
    parser.add_argument(
        "--marketplace-dir", type=Path, default=ROOT / ".cache" / "codex-marketplace"
    )
    args = parser.parse_args()
    marketplace = args.marketplace_dir.resolve()
    prepare(ROOT, marketplace)
    if args.prepare_only:
        return
    codex = shutil.which("codex")
    if codex is None:
        parser.error("The Codex CLI must be installed and on PATH")
    subprocess.run(  # noqa: S603 - known binary, no shell, local paths are single arguments
        [codex, "plugin", "marketplace", "add", str(marketplace)],
        check=True,
    )
    subprocess.run(  # noqa: S603 - known binary and constant arguments
        [codex, "plugin", "add", f"gpu-scout@{MARKETPLACE}"],
        check=True,
    )


if __name__ == "__main__":
    main()
