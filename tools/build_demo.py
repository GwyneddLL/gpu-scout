"""Generate the standalone judge demo from a real offline GPU Scout run."""

import asyncio
import json
from html import escape
from pathlib import Path
from string import Template

from gpu_scout.cli import demo

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "demo"


def money(value: str) -> str:
    return f"${float(value):,.2f}"


def clock(seconds: float) -> str:
    whole = round(seconds)
    minutes, seconds = divmod(whole, 60)
    return f"{minutes}m {seconds:02}s"


def main() -> None:
    data = asyncio.run(demo())
    offers = data["market"]["offers"]
    quote = data["quote"]
    sizing = data["sizing"]
    top = offers[0]
    peak_cost = float(offers[-1]["total_job_usd"])
    rows = []
    for offer in offers:
        fields = offer["offer"]
        percentage = 100 * float(offer["total_job_usd"]) / peak_cost
        rows.append(
            f'<tr><th scope="row">{escape(fields["gpu_name"])}'
            f"<small>{escape(fields['offer_id'])}</small></th>"
            f"<td>{money(fields['hourly_rate_usd'])}</td>"
            f"<td>{fields['download_mbps']:,.0f} Mbps</td>"
            f"<td>{clock(offer['cold_start_seconds'])}</td>"
            f'<td><meter min="0" max="100" value="{percentage:.1f}" aria-label="Relative cost">'
            f"{percentage:.1f}%</meter> {money(offer['total_job_usd'])}</td></tr>"
        )
    values = {
        "rows": "\n".join(rows),
        "estimate": money(top["total_job_usd"]),
        "actual": money(data["actual_spend_usd"]),
        "cap": money(quote["max_spend_usd"]),
        "reserve": money(quote["reserved_usd"]),
        "ttl": str(quote["ttl_minutes"]),
        "tiny_cap": money(data["rejected_budget"]["max_spend_usd"]),
        "rejected_creates": str(data["rejected_budget"]["creates"]),
        "retry": "Same lease ID" if data["retry_reused_lease"] else "Retry failed",
        "reaped": str(len(data["reaper"]["terminated"])),
        "state": escape(data["ledger"]["leases"][0]["state"]),
        "bytes": str(data["artifact"]["bytes_transferred"]),
        "hash": escape(data["artifact"]["sha256"]),
        "vram": str(sizing["recommended_vram_gib"]),
        "runtime": f"{sizing['runtime_minutes']:g}",
        "evidence": escape(json.dumps(data, indent=2)),
    }
    template = Template((ROOT / "tools" / "demo.html").read_text(encoding="utf-8"))
    OUT.mkdir(exist_ok=True)
    (OUT / "index.html").write_text(template.substitute(values), encoding="utf-8", newline="\n")


if __name__ == "__main__":
    main()
