from __future__ import annotations

import argparse
import datetime
import hashlib
import html
import http.client
import json
import pathlib
import re
import sys
import time
import urllib.parse

EFTS_ENDPOINT = "https://efts.sec.gov/LATEST/search-index"
ARCHIVES_BASE = "https://www.sec.gov/Archives/edgar/data"
SEC_USER_AGENT = "PastLightData/1.0 (he2619522@gmail.com)"
APIFY_ACTOR_URL = "https://apify.com/zhengheee/sec-form4-144-insider-diff"
PASTLIGHT_URL = "https://pastlight.dev/"
MIN_REQUEST_GAP_SEC = 0.165

STREAM_TO_EFTS_FORM = {
    "FORM_4": "4",
    "FORM_144": "144",
}

STREAM_ALIASES = {
    "FORM4": "FORM_4",
    "4": "FORM_4",
    "F4": "FORM_4",
    "FORM144": "FORM_144",
    "144": "FORM_144",
    "F144": "FORM_144",
}

PRIORITY_RANK = {
    "HIGH": 3,
    "MEDIUM": 2,
    "LOW": 1,
}

_LAST_FETCH_TS = 0.0
_CONN_POOL: dict[str, http.client.HTTPSConnection] = {}


def clean_text(val: object) -> str:
    if val is None:
        return ""
    return re.sub(r"\s+", " ", str(val)).strip()


def pad_cik(raw: object) -> str:
    digits = re.sub(r"\D", "", str(raw or ""))
    return digits.zfill(10) if digits else ""


def parse_bool_flag(raw: object) -> bool:
    return clean_text(raw).lower() in {"1", "true", "y", "yes"}


def parse_finite_number(raw: object) -> float | None:
    if raw is None or raw == "":
        return None
    cleaned = re.sub(r"[$,%\s,]", "", str(raw)).strip()
    if not cleaned:
        return None
    try:
        val = float(cleaned)
    except ValueError:
        return None
    return val if val == val and abs(val) != float("inf") else None


def js_num(val: float, digits: int = 2) -> int | float:
    rounded = round(val, digits)
    if rounded == int(rounded):
        return int(rounded)
    return rounded


def normalize_sec_date(raw: object) -> str | None:
    s = clean_text(raw)
    if not s:
        return None
    if re.match(r"^\d{4}-\d{2}-\d{2}$", s):
        return s
    m = re.match(r"^(\d{2})[/-](\d{2})[/-](\d{4})$", s)
    if m:
        return f"{m.group(3)}-{m.group(1)}-{m.group(2)}"
    return None


def extract_tag_text(xml_text: str, tag_name: str) -> str:
    pattern = re.compile(
        rf"<(?:[a-zA-Z0-9_-]+:)?{tag_name}(?:\s[^>]*)?>([\s\S]*?)</(?:[a-zA-Z0-9_-]+:)?{tag_name}>",
        re.IGNORECASE,
    )
    m = pattern.search(xml_text)
    if not m:
        return ""
    inner = m.group(1)
    vm = re.search(r"<value(?:\s[^>]*)?>([\s\S]*?)</value>", inner, re.IGNORECASE)
    raw = vm.group(1) if vm else re.sub(r"<[^>]+>", " ", inner)
    return clean_text(html.unescape(raw))


def extract_all_blocks(xml_text: str, tag_name: str) -> list[str]:
    pattern = re.compile(
        rf"<(?:[a-zA-Z0-9_-]+:)?{tag_name}(?:\s[^>]*)?>([\s\S]*?)</(?:[a-zA-Z0-9_-]+:)?{tag_name}>",
        re.IGNORECASE,
    )
    return [m.group(1) for m in pattern.finditer(xml_text)]


def extract_ticker_from_display_names(display_names: list[str]) -> str | None:
    for raw in display_names:
        s = clean_text(raw)
        for m in re.finditer(r"\(([A-Z0-9.,\s-]{1,36})\)\s*\(CIK", s, re.IGNORECASE):
            for part in m.group(1).split(","):
                tk = part.strip().upper()
                if re.match(r"^[A-Z]{1,6}(?:-[A-Z]{1,2})?$", tk):
                    return tk
    return None


def is_c_suite_title(role_text: str) -> bool:
    return bool(
        re.search(
            r"\b(ceo|cfo|coo|chief executive|chief financial|chief operating|president|chairman|chairwoman|founder)\b",
            str(role_text or ""),
            re.IGNORECASE,
        )
    )


def format_usd_compact(val: object) -> str:
    if not isinstance(val, (int, float)):
        return "$0"
    if val >= 1_000_000_000:
        return f"${val / 1_000_000_000:.2f}B"
    if val >= 1_000_000:
        return f"${val / 1_000_000:.2f}M"
    if val >= 1_000:
        return f"${val / 1_000:.1f}K"
    return f"${round(val)}"


def _get_https_conn(host: str, timeout: float) -> http.client.HTTPSConnection:
    conn = _CONN_POOL.get(host)
    if conn is None:
        conn = http.client.HTTPSConnection(host, timeout=timeout)
        _CONN_POOL[host] = conn
    return conn


def _reset_https_conn(host: str) -> None:
    conn = _CONN_POOL.pop(host, None)
    if conn is not None:
        try:
            conn.close()
        except Exception:
            pass


def sec_fetch(url: str, accept: str = "application/json", timeout: float = 20.0, max_attempts: int = 3) -> str:
    global _LAST_FETCH_TS
    current_url = url
    last_err: Exception | None = None
    for attempt in range(1, max_attempts + 1):
        wait_sec = MIN_REQUEST_GAP_SEC - (time.monotonic() - _LAST_FETCH_TS)
        if wait_sec > 0:
            time.sleep(wait_sec)
        _LAST_FETCH_TS = time.monotonic()
        parsed = urllib.parse.urlparse(current_url)
        host = parsed.netloc
        path = parsed.path or "/"
        if parsed.query:
            path = f"{path}?{parsed.query}"
        headers = {
            "User-Agent": SEC_USER_AGENT,
            "Accept": accept,
            "Connection": "keep-alive",
        }
        try:
            conn = _get_https_conn(host, timeout)
            conn.request("GET", path, headers=headers)
            resp = conn.getresponse()
            raw_bytes = resp.read()
            status = resp.status
            if status in {301, 302, 303, 307, 308}:
                loc = resp.getheader("Location")
                if loc:
                    current_url = urllib.parse.urljoin(current_url, loc)
                    continue
            if 200 <= status < 300:
                return raw_bytes.decode("utf-8", errors="replace")
            if status not in {429, 500, 502, 503, 504} or attempt == max_attempts:
                err = RuntimeError(f"SEC HTTP {status}")
                err.status = status
                raise err
            _reset_https_conn(host)
            time.sleep(0.9 * attempt)
        except RuntimeError:
            raise
        except Exception as exc:
            _reset_https_conn(host)
            last_err = exc
            if attempt < max_attempts:
                time.sleep(0.9 * attempt)
                continue
            raise RuntimeError(f"SEC network error: {exc}") from None
    raise RuntimeError(f"SEC fetch failed: {last_err}")


def compute_snapshot_sha256(record: dict[str, object]) -> str:
    canonical = {
        "accession_number": record["accession_number"],
        "source_stream": record["source_stream"],
        "form_type": record["form_type"],
        "filed_date": record["filed_date"],
        "transaction_date": record["transaction_date"],
        "ticker": record["ticker"],
        "issuer_name": record["issuer_name"],
        "issuer_cik": record["issuer_cik"],
        "insider_name": record["insider_name"],
        "insider_cik": record["insider_cik"],
        "insider_role": record["insider_role"],
        "transaction_direction": record["transaction_direction"],
        "transaction_codes": record["transaction_codes"],
        "shares": record["shares"],
        "price_per_share_usd": record["price_per_share_usd"],
        "total_value_usd": record["total_value_usd"],
        "shares_owned_after": record["shares_owned_after"],
        "is_10b5_1_plan": record["is_10b5_1_plan"],
        "broker_or_exchange": record["broker_or_exchange"],
    }
    payload = json.dumps(canonical, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def classify_insider_signal(record: dict[str, object]) -> tuple[list[str], str]:
    tags: list[str] = []
    direction = str(record["transaction_direction"])
    val = float(record["total_value_usd"] or 0)
    cluster_cnt = int(record["cluster_insider_count"] or 0)
    is_c_suite = bool(record["is_c_suite"])
    is_ten = bool(record["is_ten_percent_owner"])
    is_10b5 = bool(record["is_10b5_1_plan"])

    if record["source_stream"] == "FORM_144":
        tags.append("FORM_144_PLANNED_SALE")
        if is_c_suite:
            tags.append("C_SUITE_PLANNED_SALE")
        if val >= 5_000_000:
            tags.append("MEGA_OVERHANG_5M")
        elif val >= 1_000_000:
            tags.append("LARGE_OVERHANG_1M")
        priority = "HIGH" if val >= 5_000_000 else "MEDIUM" if val >= 500_000 else "LOW"
        return tags, priority

    if direction == "BUY":
        tags.append("OPEN_MARKET_BUY")
        if cluster_cnt >= 2:
            tags.append("CLUSTER_BUY")
        if is_c_suite:
            tags.append("C_SUITE_BUY")
        if is_ten:
            tags.append("TEN_PCT_OWNER_BUY")
        if val >= 500_000:
            tags.append("WHALE_TRADE_500K")
        priority = (
            "HIGH"
            if (cluster_cnt >= 2 or val >= 250_000 or ((is_c_suite or is_ten) and val >= 50_000))
            else "MEDIUM"
        )
        return tags, priority

    if direction == "SELL":
        tags.append("SCHEDULED_10B5_1_SALE" if is_10b5 else "DISCRETIONARY_SALE")
        if not is_10b5:
            tags.append("NON_10B5_1")
        if is_c_suite:
            tags.append("C_SUITE_SALE")
        if val >= 1_000_000:
            tags.append("LARGE_SALE_1M")
        priority = (
            "HIGH"
            if (not is_10b5 and val >= 1_000_000)
            else "MEDIUM"
            if (not is_10b5 and val >= 100_000)
            else "LOW"
        )
        return tags, priority

    tags.append("NON_OPEN_MARKET")
    return tags, "LOW"


def parse_form4_xml(xml_text: str, meta: dict[str, object], open_market_only: bool = True) -> dict[str, object] | None:
    display_names = meta["display_names"] if isinstance(meta.get("display_names"), list) else []
    ciks = meta["ciks"] if isinstance(meta.get("ciks"), list) else []
    form_type = extract_tag_text(xml_text, "documentType") or str(meta["form_type"]) or "4"
    issuer_blocks = extract_all_blocks(xml_text, "issuer")
    issuer_blk = issuer_blocks[0] if issuer_blocks else ""
    issuer_name = extract_tag_text(issuer_blk, "issuerName") or (clean_text(display_names[1]) if len(display_names) > 1 else "")
    issuer_cik = pad_cik(extract_tag_text(issuer_blk, "issuerCik") or (ciks[1] if len(ciks) > 1 else (ciks[0] if ciks else "")))
    raw_ticker = clean_text(extract_tag_text(issuer_blk, "issuerTradingSymbol")).upper()
    ticker = raw_ticker if raw_ticker and raw_ticker not in {"NONE", "N/A"} else extract_ticker_from_display_names(display_names)

    owner_blocks = extract_all_blocks(xml_text, "reportingOwner")
    owner_blk = owner_blocks[0] if owner_blocks else ""
    insider_name = extract_tag_text(owner_blk, "rptOwnerName") or (clean_text(display_names[0]) if display_names else "")
    insider_cik = pad_cik(extract_tag_text(owner_blk, "rptOwnerCik") or (ciks[0] if ciks else "")) or None
    is_director = parse_bool_flag(extract_tag_text(owner_blk, "isDirector"))
    is_officer = parse_bool_flag(extract_tag_text(owner_blk, "isOfficer"))
    is_ten = parse_bool_flag(extract_tag_text(owner_blk, "isTenPercentOwner"))
    officer_title = extract_tag_text(owner_blk, "officerTitle")

    role_parts: list[str] = []
    if officer_title:
        role_parts.append(officer_title)
    elif is_officer:
        role_parts.append("Officer")
    if is_director:
        role_parts.append("Director")
    if is_ten:
        role_parts.append("10% Owner")
    insider_role = " / ".join(role_parts) if role_parts else "Insider"
    is_c_suite = is_c_suite_title(officer_title) or is_c_suite_title(insider_role)

    footnotes = " ".join(extract_all_blocks(xml_text, "footnote"))
    is_10b5 = parse_bool_flag(extract_tag_text(xml_text, "aff10b5One")) or bool(re.search(r"10b5-1", footnotes, re.IGNORECASE))

    tx_blocks = extract_all_blocks(xml_text, "nonDerivativeTransaction")
    parsed_txs: list[dict[str, object]] = []
    for blk in tx_blocks:
        code = clean_text(extract_tag_text(blk, "transactionCode")).upper()
        if not code:
            continue
        if open_market_only and code not in {"P", "S"}:
            continue
        shares = parse_finite_number(extract_tag_text(blk, "transactionShares")) or 0.0
        price = parse_finite_number(extract_tag_text(blk, "transactionPricePerShare"))
        after_shares = parse_finite_number(extract_tag_text(blk, "sharesOwnedFollowingTransaction"))
        tx_date = normalize_sec_date(extract_tag_text(blk, "transactionDate"))
        if shares <= 0:
            continue
        parsed_txs.append(
            {
                "code": code,
                "shares": shares,
                "price": price,
                "value": shares * price if price is not None else 0.0,
                "after": after_shares,
                "date": tx_date,
            }
        )

    if not parsed_txs:
        return None

    buys = [t for t in parsed_txs if t["code"] == "P"]
    sells = [t for t in parsed_txs if t["code"] == "S"]
    selected = parsed_txs
    direction = "OTHER"

    if buys and not sells:
        selected = buys
        direction = "BUY"
    elif sells and not buys:
        selected = sells
        direction = "SELL"
    elif buys and sells:
        buy_val = sum(float(t["value"]) for t in buys)
        sell_val = sum(float(t["value"]) for t in sells)
        if buy_val >= sell_val:
            selected = buys
            direction = "BUY"
        else:
            selected = sells
            direction = "SELL"

    total_shares = js_num(sum(float(t["shares"]) for t in selected), 2)
    total_value = js_num(sum(float(t["value"]) for t in selected), 2)
    priced_shares = sum(float(t["shares"]) for t in selected if t["price"] is not None)
    vwap = js_num(float(total_value) / priced_shares, 4) if priced_shares > 0 else None
    after_vals = [float(t["after"]) for t in selected if t["after"] is not None]
    shares_after = int(round(after_vals[-1])) if after_vals else None
    tx_dates = sorted([str(t["date"]) for t in selected if t["date"]])
    tx_date = tx_dates[-1] if tx_dates else normalize_sec_date(extract_tag_text(xml_text, "periodOfReport"))
    codes: list[str] = []
    for t in selected:
        c = str(t["code"])
        if c not in codes:
            codes.append(c)

    record: dict[str, object] = {
        "accession_number": str(meta["adsh"]),
        "source_stream": "FORM_4",
        "form_type": form_type,
        "filed_date": str(meta["filed_date"]),
        "transaction_date": tx_date,
        "ticker": ticker,
        "issuer_name": issuer_name,
        "issuer_cik": issuer_cik,
        "insider_name": insider_name,
        "insider_cik": insider_cik,
        "insider_role": insider_role,
        "is_c_suite": is_c_suite,
        "is_director": is_director,
        "is_ten_percent_owner": is_ten,
        "transaction_direction": direction,
        "transaction_codes": codes,
        "shares": total_shares,
        "price_per_share_usd": vwap,
        "total_value_usd": total_value,
        "shares_owned_after": shares_after,
        "is_10b5_1_plan": is_10b5,
        "broker_or_exchange": None,
        "cluster_insider_count": 1 if direction == "BUY" else 0,
        "cluster_total_usd": total_value if direction == "BUY" else 0,
        "filing_index_url": str(meta["filing_index_url"]),
        "primary_xml_url": str(meta["primary_xml_url"]),
    }
    record["snapshot_sha256"] = compute_snapshot_sha256(record)
    return record


def parse_form144_xml(xml_text: str, meta: dict[str, object]) -> dict[str, object] | None:
    display_names = meta["display_names"] if isinstance(meta.get("display_names"), list) else []
    ciks = meta["ciks"] if isinstance(meta.get("ciks"), list) else []
    form_type = extract_tag_text(xml_text, "submissionType") or str(meta["form_type"]) or "144"
    issuer_name = extract_tag_text(xml_text, "issuerName") or (clean_text(display_names[0]) if display_names else "")
    issuer_cik = pad_cik(extract_tag_text(xml_text, "issuerCik") or (ciks[0] if ciks else ""))
    ticker = extract_ticker_from_display_names(display_names)
    insider_name = (
        extract_tag_text(xml_text, "nameOfPersonForWhoseAccountTheSecuritiesAreToBeSold")
        or (clean_text(display_names[1]) if len(display_names) > 1 else "")
    )
    insider_cik = pad_cik(extract_tag_text(xml_text, "cik") or (ciks[1] if len(ciks) > 1 else "")) or None

    rels: list[str] = []
    for blk in extract_all_blocks(xml_text, "relationshipToIssuer"):
        val = clean_text(html.unescape(re.sub(r"<[^>]+>", " ", blk)))
        if val and val not in rels:
            rels.append(val)
    insider_role = " / ".join(rels) if rels else "Affiliate"
    is_director = any(re.search(r"director", r, re.IGNORECASE) for r in rels)
    is_ten = any(re.search(r"10%|ten percent", r, re.IGNORECASE) for r in rels)
    is_c_suite = is_c_suite_title(insider_role) or any(re.match(r"^officer$", r, re.IGNORECASE) for r in rels)

    sec_blocks = extract_all_blocks(xml_text, "securitiesInformation")
    total_shares_f = 0.0
    total_value_f = 0.0
    approx_date: str | None = None
    broker = ""
    exchange = ""

    for blk in sec_blocks:
        total_shares_f += parse_finite_number(extract_tag_text(blk, "noOfUnitsSold")) or 0.0
        total_value_f += parse_finite_number(extract_tag_text(blk, "aggregateMarketValue")) or 0.0
        if not approx_date:
            approx_date = normalize_sec_date(extract_tag_text(blk, "approxSaleDate"))
        if not broker:
            b_blocks = extract_all_blocks(blk, "brokerOrMarketmakerDetails")
            if b_blocks:
                broker = extract_tag_text(b_blocks[0], "name")
        if not exchange:
            exchange = extract_tag_text(blk, "securitiesExchangeName")

    if total_shares_f <= 0 and total_value_f <= 0:
        return None

    total_shares = js_num(total_shares_f, 2)
    total_value = js_num(total_value_f, 2)
    implied_price = js_num(float(total_value) / float(total_shares), 4) if float(total_shares) > 0 and float(total_value) > 0 else None
    broker_or_exchange = f"{broker} ({exchange})" if broker and exchange else (broker or exchange or None)

    record: dict[str, object] = {
        "accession_number": str(meta["adsh"]),
        "source_stream": "FORM_144",
        "form_type": form_type,
        "filed_date": str(meta["filed_date"]),
        "transaction_date": approx_date,
        "ticker": ticker,
        "issuer_name": issuer_name,
        "issuer_cik": issuer_cik,
        "insider_name": insider_name,
        "insider_cik": insider_cik,
        "insider_role": insider_role,
        "is_c_suite": is_c_suite,
        "is_director": is_director,
        "is_ten_percent_owner": is_ten,
        "transaction_direction": "PLANNED_SELL",
        "transaction_codes": ["144"],
        "shares": total_shares,
        "price_per_share_usd": implied_price,
        "total_value_usd": total_value,
        "shares_owned_after": None,
        "is_10b5_1_plan": False,
        "broker_or_exchange": broker_or_exchange,
        "cluster_insider_count": 0,
        "cluster_total_usd": 0,
        "filing_index_url": str(meta["filing_index_url"]),
        "primary_xml_url": str(meta["primary_xml_url"]),
    }
    record["snapshot_sha256"] = compute_snapshot_sha256(record)
    return record


def enrich_cluster_signals(records: list[dict[str, object]]) -> list[dict[str, object]]:
    by_issuer: dict[str, dict[str, object]] = {}
    for r in records:
        if r.get("source_stream") != "FORM_4" or r.get("transaction_direction") != "BUY":
            continue
        key = str(r.get("issuer_cik") or r.get("ticker") or r.get("issuer_name") or "")
        if not key:
            continue
        bucket = by_issuer.setdefault(key, {"insiders": set(), "total_usd": 0.0})
        insiders = bucket["insiders"]
        if isinstance(insiders, set):
            insiders.add(str(r.get("insider_cik") or str(r.get("insider_name") or "").lower()))
        bucket["total_usd"] = float(bucket["total_usd"]) + float(r.get("total_value_usd") or 0.0)

    for r in records:
        if r.get("source_stream") == "FORM_4" and r.get("transaction_direction") == "BUY":
            key = str(r.get("issuer_cik") or r.get("ticker") or r.get("issuer_name") or "")
            bucket = by_issuer.get(key)
            if bucket and isinstance(bucket["insiders"], set):
                r["cluster_insider_count"] = len(bucket["insiders"])
                r["cluster_total_usd"] = js_num(float(bucket["total_usd"]), 2)
        tags, priority = classify_insider_signal(r)
        r["signal_tags"] = tags
        r["signal_priority"] = priority
    return records


def fetch_archive_xml_with_fallback(ciks: list[str], adsh: str, filename: str, timeout: float) -> dict[str, str] | None:
    adsh_nodash = adsh.replace("-", "")
    tried: set[str] = set()
    for cik in ciks:
        digits = re.sub(r"\D", "", str(cik or ""))
        if not digits:
            continue
        num_cik = str(int(digits))
        if num_cik == "0" or num_cik in tried:
            continue
        tried.add(num_cik)
        url = f"{ARCHIVES_BASE}/{num_cik}/{adsh_nodash}/{filename}"
        try:
            xml_text = sec_fetch(url, accept="application/xml, text/xml, text/plain", timeout=timeout)
            return {
                "xml_text": xml_text,
                "primary_xml_url": url,
                "filing_index_url": f"{ARCHIVES_BASE}/{num_cik}/{adsh_nodash}/{adsh}-index.htm",
            }
        except RuntimeError as exc:
            if getattr(exc, "status", None) == 404:
                continue
            raise
    return None


def parse_streams(raw_csv: str) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    for part in raw_csv.split(","):
        key = re.sub(r"[^A-Z0-9]+", "", clean_text(part).upper())
        mapped = STREAM_ALIASES.get(key)
        if mapped and mapped not in seen:
            seen.add(mapped)
            out.append(mapped)
    return out if out else ["FORM_4", "FORM_144"]


def fetch_stream_records(
    stream: str,
    days: int,
    query: str,
    direction: str,
    open_market_only: bool,
    exclude_10b5_1: bool,
    min_usd: int,
    only_clusters: bool,
    target_count: int,
    timeout: float,
) -> list[dict[str, object]]:
    today = datetime.datetime.now(datetime.timezone.utc).date()
    end_date = today.isoformat()
    start_date = (today - datetime.timedelta(days=days)).isoformat()
    params = {
        "forms": STREAM_TO_EFTS_FORM[stream],
        "dateRange": "custom",
        "startdt": start_date,
        "enddt": end_date,
        "from": "0",
    }
    if clean_text(query):
        params["q"] = clean_text(query)

    raw_json = sec_fetch(f"{EFTS_ENDPOINT}?{urllib.parse.urlencode(params)}", accept="application/json", timeout=timeout)
    data = json.loads(raw_json)
    hits = data.get("hits", {}).get("hits", []) if isinstance(data, dict) else []

    deduped: list[dict[str, object]] = []
    seen_adsh: set[str] = set()
    for hit in hits:
        if not isinstance(hit, dict):
            continue
        src = hit.get("_source") if isinstance(hit.get("_source"), dict) else {}
        raw_id = str(hit.get("_id") or "")
        parts = raw_id.split(":", 1)
        adsh = clean_text(src.get("adsh") or parts[0])
        filename = clean_text(parts[1]) if len(parts) > 1 else "primary_doc.xml"
        form_type = clean_text(src.get("form") or STREAM_TO_EFTS_FORM[stream])
        if not adsh or adsh in seen_adsh:
            continue
        if not filename.lower().endswith(".xml"):
            continue
        seen_adsh.add(adsh)
        deduped.append(
            {
                "adsh": adsh,
                "filename": filename,
                "form_type": form_type,
                "filed_date": clean_text(src.get("file_date")) or end_date,
                "ciks": src.get("ciks") if isinstance(src.get("ciks"), list) else [],
                "display_names": src.get("display_names") if isinstance(src.get("display_names"), list) else [],
            }
        )

    scan_cap = min(len(deduped), max(55, target_count * 4)) if stream == "FORM_4" else min(len(deduped), max(20, target_count * 2))
    collect_cap = max(target_count * 3, 40) if (stream == "FORM_4" and only_clusters) else target_count
    records: list[dict[str, object]] = []

    for item in deduped[:scan_cap]:
        if len(records) >= collect_cap:
            break
        fetched = fetch_archive_xml_with_fallback(item["ciks"], str(item["adsh"]), str(item["filename"]), timeout=timeout)
        if fetched is None:
            continue
        meta = {
            **item,
            "filing_index_url": fetched["filing_index_url"],
            "primary_xml_url": fetched["primary_xml_url"],
        }
        rec = (
            parse_form4_xml(fetched["xml_text"], meta, open_market_only=open_market_only)
            if stream == "FORM_4"
            else parse_form144_xml(fetched["xml_text"], meta)
        )
        if rec is None:
            continue
        if exclude_10b5_1 and bool(rec["is_10b5_1_plan"]):
            continue
        if direction == "BUY" and rec["transaction_direction"] != "BUY":
            continue
        if direction == "SELL" and rec["transaction_direction"] not in {"SELL", "PLANNED_SELL"}:
            continue
        if min_usd > 0 and float(rec["total_value_usd"] or 0) < min_usd:
            continue
        records.append(rec)
    return records


def merge_balanced(buckets: list[list[dict[str, object]]], max_items: int) -> list[dict[str, object]]:
    non_empty = [b for b in buckets if b]
    if not non_empty:
        return []
    cursors = [0] * len(non_empty)
    selected: list[dict[str, object]] = []
    while len(selected) < max_items:
        progressed = False
        for idx, bucket in enumerate(non_empty):
            if len(selected) >= max_items:
                break
            if cursors[idx] < len(bucket):
                selected.append(bucket[cursors[idx]])
                cursors[idx] += 1
                progressed = True
        if not progressed:
            break
    selected.sort(
        key=lambda r: (
            -PRIORITY_RANK.get(str(r.get("signal_priority")), 0),
            -int(r.get("cluster_insider_count") or 0),
            -float(r.get("total_value_usd") or 0),
            str(r.get("accession_number") or ""),
        )
    )
    return selected


def fetch_insiders(
    streams_csv: str = "FORM_4,FORM_144",
    query: str = "",
    days: int = 5,
    direction: str = "ALL",
    open_market_only: bool = True,
    exclude_10b5_1: bool = False,
    min_usd: int = 0,
    only_clusters: bool = False,
    limit: int = 24,
    timeout: float = 20.0,
) -> tuple[list[dict[str, object]], dict[str, str]]:
    streams = parse_streams(streams_csv)
    dir_clean = direction.upper() if direction.upper() in {"ALL", "BUY", "SELL"} else "ALL"
    active_streams = [
        s
        for s in streams
        if not (only_clusters and s != "FORM_4") and not (dir_clean == "BUY" and s == "FORM_144")
    ]
    if not active_streams:
        return [], {}

    days_clamped = max(1, min(90, int(days)))
    limit_clamped = max(1, min(200, int(limit)))
    per_stream = max(6, int((limit_clamped * 1.2 + len(active_streams) - 1) // len(active_streams)))

    buckets: list[list[dict[str, object]]] = []
    errors: dict[str, str] = {}
    for stream in active_streams:
        try:
            rows = fetch_stream_records(
                stream=stream,
                days=days_clamped,
                query=query,
                direction=dir_clean,
                open_market_only=open_market_only,
                exclude_10b5_1=exclude_10b5_1,
                min_usd=max(0, int(min_usd)),
                only_clusters=only_clusters,
                target_count=per_stream,
                timeout=timeout,
            )
            buckets.append(rows)
        except Exception as exc:
            errors[stream] = str(exc)

    if not buckets and errors:
        raise RuntimeError(f"all SEC insider streams failed: {json.dumps(errors)}")

    enrich_cluster_signals([r for b in buckets for r in b])
    final_buckets = [
        [r for r in b if int(r.get("cluster_insider_count") or 0) >= 2] if only_clusters else b
        for b in buckets
    ]
    return merge_balanced(final_buckets, limit_clamped), errors


def render_markdown(records: list[dict[str, object]], days: int) -> str:
    now_utc = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    high_cnt = sum(1 for r in records if r.get("signal_priority") == "HIGH")
    buys_cnt = sum(1 for r in records if r.get("transaction_direction") == "BUY")
    lines = [
        "# SEC EDGAR Form 4 Insider Cluster Buys & Form 144 Sales Brief",
        "",
        f"- Generated: `{now_utc}` | Lookback: `{days}d` | Records: `{len(records)}` (`HIGH` Priority: `{high_cnt}` | Open-Market Buys: `{buys_cnt}`)",
        "",
    ]
    if not records:
        lines.append("_No insider filings matched the specified criteria._")
        lines.append("")
    else:
        lines.append("| Priority | Stream | Action | Ticker | Insider (Role) | Value (USD) | Cluster # | Signals | Filing |")
        lines.append("| --- | --- | --- | --- | --- | --- | --- | --- | --- |")
        for r in records:
            tk = str(r.get("ticker") or "-")
            who = clean_text(f"{r.get('insider_name')} ({r.get('insider_role')})").replace("|", "/")[:42]
            val_str = format_usd_compact(r.get("total_value_usd"))
            sigs = ", ".join(r.get("signal_tags") or [])
            lines.append(
                f"| **{r['signal_priority']}** | `{r['source_stream']}` | `{r['transaction_direction']}` | **{tk}** | {who} | `{val_str}` | `{r['cluster_insider_count']}` | `{sigs}` | [SEC]({r['filing_index_url']}) |"
            )
        lines.append("")

    lines.extend(
        [
            "---",
            f"- **Hosted Cloud Actor (128 MB, zero proxy, n8n/MCP ready)**: [apify.com/zhengheee/sec-form4-144-insider-diff]({APIFY_ACTOR_URL})",
            f"- **Custom Wall Street Insider & Activist Briefings**: [pastlight.dev]({PASTLIGHT_URL})",
        ]
    )
    return "\n".join(lines) + "\n"


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="fetch_insiders.py",
        description="Zero-dependency SEC EDGAR Form 4 open-market insider cluster buys & Form 144 planned sales CLI.",
    )
    parser.add_argument("--streams", default="FORM_4,FORM_144", help="Comma-separated streams: FORM_4, FORM_144.")
    parser.add_argument("--query", default="", help="Optional EDGAR full-text, ticker, or insider query.")
    parser.add_argument("--days", type=int, default=5, help="Lookback window in days (1-90).")
    parser.add_argument("--direction", default="ALL", choices=["ALL", "BUY", "SELL"])
    parser.add_argument("--include-grants", action="store_true", help="Include non-open-market A/M/F/G Form 4 codes.")
    parser.add_argument("--exclude-10b5-1", action="store_true", help="Exclude Rule 10b5-1 trading plan sales.")
    parser.add_argument("--min-usd", type=int, default=0, help="Minimum trade or planned sale value in USD.")
    parser.add_argument("--only-clusters", action="store_true", help="Return only >=2 insider cluster buys.")
    parser.add_argument("--limit", type=int, default=24, help="Maximum filings returned (1-200).")
    parser.add_argument("--timeout", type=float, default=20.0, help="HTTP timeout per request in seconds.")
    parser.add_argument("--json", action="store_true", dest="as_json", help="Output structured JSON.")
    parser.add_argument("--out", default="", help="Write output to file instead of stdout.")
    return parser


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    args = build_arg_parser().parse_args(argv if argv is not None else sys.argv[1:])
    try:
        records, _ = fetch_insiders(
            streams_csv=args.streams,
            query=args.query,
            days=args.days,
            direction=args.direction,
            open_market_only=not args.include_grants,
            exclude_10b5_1=args.exclude_10b5_1,
            min_usd=args.min_usd,
            only_clusters=args.only_clusters,
            limit=args.limit,
            timeout=args.timeout,
        )
    except RuntimeError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1

    output = (
        json.dumps(records, indent=2, ensure_ascii=False) + "\n"
        if args.as_json
        else render_markdown(records, args.days)
    )
    if args.out:
        pathlib.Path(args.out).write_text(output, encoding="utf-8")
    else:
        sys.stdout.write(output)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
