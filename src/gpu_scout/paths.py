"""Explicit workspace-only artifact access; no recursive implicit uploads."""

import stat
from pathlib import Path, PurePosixPath

from gpu_scout.errors import ToolError

BLOCKED_PARTS = {".git", ".aws", ".ssh", ".codex", ".agents", ".gpu-scout", ".venv"}
BLOCKED_SUFFIXES = {".pem", ".key", ".p12", ".pfx", ".sqlite3", ".db"}
DEVICE_NAMES = {"con", "prn", "aux", "nul", "conin$", "conout$"} | {
    f"{prefix}{number}" for prefix in ("com", "lpt") for number in range(1, 10)
}


def local_artifact(root: Path, relative: str, *, download: bool) -> Path:
    path = Path(relative)
    if path.is_absolute() or ".." in path.parts or ":" in relative:
        raise ToolError("Artifact path must be relative to the configured workspace")
    if any(
        part.endswith((".", " "))
        or part.split(".")[0].lower() in DEVICE_NAMES
        or "~" in part
        or any(ord(char) < 32 for char in part)
        for part in path.parts
    ):
        raise ToolError("Ambiguous filesystem aliases and device paths are not allowed")
    if any(
        part.lower() in BLOCKED_PARTS or part.lower().startswith(".env") for part in path.parts
    ) or blocked_file(path):
        raise ToolError("Sensitive artifact path denied")
    root = root.resolve(strict=True)
    candidate = root / path
    if not candidate.resolve().is_relative_to(root):
        raise ToolError("Artifact path escapes workspace")
    canonical = candidate.resolve().relative_to(root)
    if any(
        part.lower() in BLOCKED_PARTS or part.lower().startswith(".env") for part in canonical.parts
    ) or blocked_file(canonical):
        raise ToolError("Sensitive canonical artifact path denied")
    current = candidate
    while current != root:
        attributes = getattr(current.lstat(), "st_file_attributes", 0) if current.exists() else 0
        if current.is_symlink() or attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            raise ToolError("Artifact symlinks/junctions are not allowed")
        current = current.parent
    if download:
        if candidate.exists() or not candidate.parent.is_dir():
            raise ToolError("Download needs a new file in an existing workspace directory")
    else:
        if not candidate.is_file():
            raise ToolError("Upload must name one existing regular file")
        if candidate.stat().st_nlink != 1:
            raise ToolError("Hard-linked inputs are not allowed")
    return candidate


def blocked_file(path: Path) -> bool:
    name = path.name.lower()
    return path.suffix.lower() in BLOCKED_SUFFIXES or name.endswith(
        (".sqlite3-wal", ".sqlite3-shm", ".sqlite3-journal", ".db-wal", ".db-shm", ".db-journal")
    )


def remote_artifact(value: str) -> str:
    path = PurePosixPath(value)
    base = PurePosixPath("/workspace/gpu-scout")
    if (
        ".." in path.parts
        or not path.is_relative_to(base)
        or path == base
        or "\x00" in value
        or "\\" in value
        or ":" in value
    ):
        raise ToolError("Remote artifacts must stay below /workspace/gpu-scout")
    return str(path)
