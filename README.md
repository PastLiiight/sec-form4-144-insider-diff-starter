# SEC Form 4 Insider Cluster Buys & Form 144 Sales Starter (CLI + n8n + Daily Index)

Zero-dependency Python 3 CLI, auto-updated daily [LIVE-INSIDER-SIGNALS.md](LIVE-INSIDER-SIGNALS.md) index, and ready-to-import 5-node n8n workflow template tracking **U.S. SEC EDGAR Form 4 open-market executive/director cash purchases (Code `P`) & non-10b5-1 discretionary sales (Code `S`)** alongside **Form 144 planned insider sale early warnings**.

## What Is Included
- **`fetch_insiders.py`**: Pure Python 3 standard-library CLI (zero `pip install` needed, HTTP/1.1 keep-alive connection reuse) querying official SEC Form 4 & Form 144 XML filings—stripping RSU awards (`A`), option exercises (`M`), and tax withholdings (`F`) by default, detecting Rule 10b5-1 trading plans, computing multi-insider **cluster buys (`cluster_insider_count >= 2`)**, and attaching deterministic `snapshot_sha256` hashes.
- **`LIVE-INSIDER-SIGNALS.md` + `update_index.py`**: Daily GitHub Actions live executive buy/sell index refreshed automatically at `08:15 UTC` via `.github/workflows/daily-snapshot.yml`.
- **`n8n-sec-insider-alert.json`**: 5-node n8n workflow template (`Daily Check -> Apify SEC Form 4 & 144 Monitor -> IF signal_priority == "HIGH" -> Format Alert Code Node -> Slack / Webhook POST`) ready for one-click import.
- **Hosted Cloud Actor**: Run scheduled CEO/CFO cluster-buy alerts, MCP AI agent queries, or n8n pipelines on Apify (`128 MB` RAM, zero proxy cost) at [apify.com/zhengheee/sec-form4-144-insider-diff](https://apify.com/zhengheee/sec-form4-144-insider-diff).

## Quickstart (CLI)

Requires Python 3.10+ with no third-party dependencies:

```bash
python fetch_insiders.py --days 5 --limit 20
```

Filter pure open-market Form 4 cash purchases (`>= $50,000`) in structured JSON:

```bash
python fetch_insiders.py --streams FORM_4 --direction BUY --min-usd 50000 --days 7 --json
```

Track unscheduled non-10b5-1 discretionary sales and Form 144 planned insider sale overhangs (`>= $500,000`):

```bash
python fetch_insiders.py --direction SELL --exclude-10b5-1 --min-usd 500000 --out INSIDER_BRIEF.md
```

### CLI Options
| Flag | Default | Description |
| --- | --- | --- |
| `--streams` | `FORM_4,FORM_144` | Comma-separated SEC streams (`FORM_4`, `FORM_144`). |
| `--query` | `""` | Optional EDGAR full-text, ticker, company, or insider search query. |
| `--days` | `5` | Calendar day lookback window (`1` to `90`). |
| `--direction` | `ALL` | Filter by `ALL`, `BUY` (Form 4 Code `P`), or `SELL` (Form 4 `S` + Form 144). |
| `--include-grants` | `false` | Include non-open-market Form 4 grants/exercises/tax withholdings (`A`/`M`/`F`/`G`). |
| `--exclude-10b5-1` | `false` | Exclude Rule 10b5-1 pre-scheduled trading plans on Form 4. |
| `--min-usd` | `0` | Minimum transaction or proposed sale USD value. |
| `--only-clusters` | `false` | Return only issuers with `>= 2` distinct insiders buying on the open market. |
| `--limit` | `24` | Maximum deduplicated filings returned (`1` to `200`). |
| `--json` | `false` | Output structured JSON instead of a Markdown brief. |
| `--out` | `""` | Write output to a file path instead of stdout. |

## Sample JSON Output (Live SEC Structured XML)

```json
{
  "accession_number": "0002136935-26-000010",
  "source_stream": "FORM_4",
  "form_type": "4",
  "filed_date": "2026-12-17",
  "transaction_date": "2026-12-15",
  "ticker": "ASYS",
  "issuer_name": "AMTECH SYSTEMS INC",
  "insider_name": "Shechter Guy",
  "insider_role": "President & CEO",
  "is_c_suite": true,
  "transaction_direction": "BUY",
  "transaction_codes": ["P"],
  "shares": 15000,
  "price_per_share_usd": 6.45,
  "total_value_usd": 96750,
  "is_10b5_1_plan": false,
  "cluster_insider_count": 2,
  "signal_tags": ["OPEN_MARKET_BUY", "CLUSTER_BUY", "C_SUITE_BUY"],
  "signal_priority": "HIGH",
  "filing_index_url": "https://www.sec.gov/Archives/edgar/data/2136935/000213693526000010/0002136935-26-000010-index.htm",
  "snapshot_sha256": "c2f8a1..."
}
```

## n8n Workflow Import Guide

1. Open your n8n workspace and click **Workflows -> Import from File**, then select `n8n-sec-insider-alert.json`.
2. Configure two n8n environment variables:
   - `APIFY_API_TOKEN`: Your Apify API token for calling the hosted [SEC Form 4 Insider Cluster Buys & Form 144 Sales Monitor](https://apify.com/zhengheee/sec-form4-144-insider-diff).
   - `ALERT_WEBHOOK_URL`: Your Slack Incoming Webhook, Discord, Microsoft Teams, or trading-desk webhook endpoint.
3. Optional: adjust the JSON request body inside **Run Apify SEC Form 4 & 144 Monitor** (`tradeDirection: "BUY"`, `onlyClusterBuys: true`, or `minValueUsd`).
4. Click **Test Workflow** to verify live `HIGH` priority signals arrive cleanly, then toggle the workflow **Active**.

## Data Sources & Compliance
- Queries exclusively public U.S. SEC EDGAR filings (`efts.sec.gov` and `www.sec.gov/Archives/edgar/data/`) with a declared `User-Agent` and polite request pacing below SEC Fair Access limits.
- Not affiliated with or endorsed by the U.S. SEC. Verify original filings before making investment decisions.

## Hosted Cloud Feed & Wall Street Intelligence Suite
- **Hosted Apify Actor (`128 MB`, zero proxy cost, MCP-ready)**: [apify.com/zhengheee/sec-form4-144-insider-diff](https://apify.com/zhengheee/sec-form4-144-insider-diff)
- **Custom Cross-Linked SEC Event-Driven Briefings**: [pastlight.dev](https://pastlight.dev/)
