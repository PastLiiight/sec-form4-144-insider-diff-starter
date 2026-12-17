from __future__ import annotations

import argparse
import json
import pathlib
import subprocess
import sys
import time

APIFY_ACTOR_URL = "https://apify.com/zhengheee/sec-form4-144-insider-diff"
PASTLIGHT_URL = "https://pastlight.dev/"
FETCHER_PATH = pathlib.Path(__file__).resolve().parent / "fetch_insiders.py"


def escape_cell(value: object, max_len: int = 48) -> str:
    text = str(value or "").replace("|", "\\|").replace("\r", " ").replace("\n", " ").strip()
    text = " ".join(text.split())
    if len(text) > max_len:
        return text[: max_len - 1].rstrip() + "…"
    return text or "-"


def format_usd(val: object) -> str:
    if not isinstance(val, (int, float)):
        return "-"
    if val >= 1_000_000_000:
        return f"${val / 1_000_000_000:.2f}B"
    if val >= 1_000_000:
        return f"${val / 1_000_000:.2f}M"
    if val >= 1_000:
        return f"${val / 1_000:.1f}K"
    return f"${round(val)}"


def fetch_records(days: int, limit: int, timeout: float, retries: int = 3, retry_delay: float = 3.0) -> list[dict]:
    cmd = [
        sys.executable,
        "-B",
        str(FETCHER_PATH),
        "--days",
        str(days),
        "--limit",
        str(limit),
        "--timeout",
        str(timeout),
        "--json",
    ]
    last_err = ""
    for attempt in range(retries):
        proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
        if proc.returncode == 0 and proc.stdout.strip():
            data = json.loads(proc.stdout)
            if isinstance(data, list) and len(data) > 0:
                return [row for row in data if isinstance(row, dict)]
            last_err = "empty insider payload from fetch_insiders.py"
        else:
            last_err = (proc.stderr or proc.stdout).strip()[:300]
        if attempt + 1 < retries:
            time.sleep(retry_delay)
    raise RuntimeError(f"failed to fetch SEC Form 4 / 144 signals: {last_err}")


def render_markdown(records: list[dict], days: int) -> str:
    latest_date = max((str(r.get("filed_date") or "") for r in records), default="n/a")
    buys = sum(1 for r in records if r.get("transaction_direction") == "BUY")
    sells = sum(1 for r in records if r.get("transaction_direction") == "SELL")
    planned = sum(1 for r in records if r.get("source_stream") == "FORM_144")
    high_cnt = sum(1 for r in records if r.get("signal_priority") == "HIGH")

    lines = [
        "# Live SEC EDGAR Form 4 Insider Cluster Buys & Form 144 Sales Index",
        "",
        "Auto-updated daily snapshot parsed directly from official **U.S. SEC EDGAR structured XML** (`Form 4` open-market cash buys/discretionary sales + `Form 144` planned insider sales early warnings).",
        "",
        f"- **Featured Signals:** `{len(records)}` (`Open-Market Buys`: `{buys}`, `Form 4 Sales`: `{sells}`, `Form 144 Planned Sales`: `{planned}`, `HIGH Priority`: `{high_cnt}`)",
        f"- **Latest SEC Filing Date:** `{latest_date}` (Lookback window: `{days}d`)",
        f"- **Hosted Apify Actor (128 MB, Zero Proxy Cost, MCP & n8n Ready):** [apify.com/zhengheee/sec-form4-144-insider-diff]({APIFY_ACTOR_URL})",
        f"- **Managed Wall Street Event-Driven Feeds (Form 4/144 + 13D/13F + 8-K):** [pastlight.dev]({PASTLIGHT_URL})",
        "",
        "## Latest High-Signal Executive Buys & Insider Sales",
        "",
        "| Priority | Stream | Action | Ticker | Issuer | Insider & Role | Value (USD) | Signals | SHA-256 |",
        "| --- | --- | --- | --- | --- | --- | --- | --- | --- |",
    ]

    for r in records:
        prio = str(r.get("signal_priority") or "LOW")
        stream = escape_cell(r.get("source_stream"), 12)
        action = escape_cell(r.get("transaction_direction"), 14)
        tk = escape_cell(r.get("ticker") or "-", 10)
        url = str(r.get("filing_index_url") or "").strip()
        tk_cell = f"[**{tk}**]({url})" if url else f"**{tk}**"
        issuer = escape_cell(r.get("issuer_name"), 28)
        who = escape_cell(f"{r.get('insider_name')} ({r.get('insider_role')})", 36)
        val_str = format_usd(r.get("total_value_usd"))
        sigs = escape_cell(", ".join(r.get("signal_tags") or []), 34)
        sha = str(r.get("snapshot_sha256") or "")[:12] or "-"
        lines.append(
            f"| **{prio}** | `{stream}` | `{action}` | {tk_cell} | {issuer} | {who} | `{val_str}` | `{sigs}` | `{sha}` |"
        )

    lines.extend(
        [
            "",
            "---",
            "",
            f"Run automated CEO/CFO cluster-buy alerts and Form 144 planned-sale overhang monitors via the hosted Apify Actor at [{APIFY_ACTOR_URL}]({APIFY_ACTOR_URL}), or request custom institutional feeds at [{PASTLIGHT_URL}]({PASTLIGHT_URL}).",
            "",
        ]
    )
    return "\n".join(lines)


def parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="update_index.py")
    parser.add_argument("--days", type=int, default=5)
    parser.add_argument("--limit", type=int, default=18)
    parser.add_argument("--timeout", type=float, default=20.0)
    parser.add_argument("--output", default="LIVE-INSIDER-SIGNALS.md")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv if argv is not None else sys.argv[1:])
    try:
        records = fetch_records(args.days, args.limit, args.timeout)
    except (RuntimeError, ValueError, json.JSONDecodeError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1

    rendered = render_markdown(records, args.days)
    output_path = pathlib.Path(args.output)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    previous = output_path.read_text(encoding="utf-8") if output_path.exists() else ""
    if rendered != previous:
        output_path.write_text(rendered, encoding="utf-8", newline="\n")
        print(f"updated {output_path} ({len(records)} signals)")
    else:
        print(f"unchanged {output_path} ({len(records)} signals)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
