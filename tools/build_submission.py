"""Bundle the portable judge demo, release artifacts and conversation records."""

from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

ROOT = Path(__file__).resolve().parents[1]


def main() -> None:
    artifacts = {
        "index.html": ROOT / "demo/index.html",
        "START_HERE.md": ROOT / "submission/README.md",
        "TRANSCRIPT.md": ROOT / "submission/transcript.md",
        "PROMPT_SUMMARY.md": ROOT / "submission/prompt-summary.md",
        "pytest-turn-03.xml": ROOT / "docs/qa/pytest-turn-03.xml",
        "dependency-audit-turn-02.json": ROOT / "docs/qa/dependency-audit-turn-02.json",
    }
    dist = ROOT / "dist"
    wheel = dist / "gpu_scout_mcp-0.1.0-py3-none-any.whl"
    source = dist / "gpu_scout_mcp-0.1.0.tar.gz"
    artifacts.update({f"dist/{file.name}": file for file in (wheel, source)})
    with ZipFile(dist / "gpu-scout-judge-bundle.zip", "w", ZIP_DEFLATED) as archive:
        for name, path in artifacts.items():
            archive.write(path, name)
        qa = (ROOT / "docs/qa/TURN_03.md").read_text(encoding="utf-8")
        qa = qa.replace("../SECURITY.md", "SECURITY.md")
        qa = qa.replace("../../demo/index.html", "index.html")
        archive.writestr("QA.md", qa)
        security = (ROOT / "docs/SECURITY.md").read_text(encoding="utf-8")
        archive.writestr("SECURITY.md", security.replace("qa/dependency-", "dependency-"))


if __name__ == "__main__":
    main()
