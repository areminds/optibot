from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import json
import os
import re
import threading
import urllib.error
import urllib.parse
import urllib.request

DEFAULT_WATCHLIST = ["SOFI", "NU", "AAL", "F", "RIOT", "SNAP", "HIMS"]
MIN_DTE = 5
MAX_DTE = 16
MIN_DELTA = 0.18
MAX_DELTA = 0.35
MAX_SPREAD = 0.05
IBKR_COMMISSION = 0.15  # per contract
ALPACA_BASE = "https://" + "data.alpaca.markets"
TELEGRAM_BASE = "https://" + "api.telegram.org"

REQUIRED_VARS = ("ALPACA_API_KEY", "ALPACA_SECRET_KEY")
PLACEHOLDER_PREFIXES = ("your_", "replace_with_")
TICKER_PATTERN = re.compile(r"^[A-Z]{1,5}(\.[A-Z])?$")


def validate_env():
    missing = []
    placeholders = []

    for var in REQUIRED_VARS:
        val = os.environ.get(var, "").strip()
        if not val:
            missing.append(var)
        elif val.lower().startswith(PLACEHOLDER_PREFIXES):
            placeholders.append(var)

    if missing or placeholders:
        problems = []
        if missing:
            problems.append(f"Missing required env vars: {', '.join(missing)}")
        if placeholders:
            problems.append(f"Placeholder values still set for: {', '.join(placeholders)}")
        raise RuntimeError(" | ".join(problems))

    tg_token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
    tg_chat = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
    if bool(tg_token) ^ bool(tg_chat):
        raise RuntimeError(
            "Partial Telegram config: set both TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID, or leave both empty."
        )


def parse_event_params(event):
    """Supports both CloudFront/Function URL queryStringParameters and direct Lambda JSON events."""
    event = event or {}
    qs = event.get("queryStringParameters") or {}

    raw_symbols = qs.get("symbols") or event.get("symbols")
    if isinstance(raw_symbols, list):
        symbols = [str(s).strip().upper() for s in raw_symbols if str(s).strip()]
    elif isinstance(raw_symbols, str) and raw_symbols.strip():
        symbols = [s.strip().upper() for s in raw_symbols.split(",") if s.strip()]
    else:
        symbols = list(DEFAULT_WATCHLIST)

    cleaned = []
    for sym in symbols:
        if TICKER_PATTERN.match(sym) and sym not in cleaned:
            cleaned.append(sym)
    if not cleaned:
        cleaned = list(DEFAULT_WATCHLIST)
    cleaned = cleaned[:20]

    raw_notify = qs.get("notify") if "notify" in qs else event.get("notify", True)
    if isinstance(raw_notify, bool):
        notify = raw_notify
    else:
        notify = str(raw_notify).strip().lower() not in ("false", "0", "no", "off")

    return cleaned, notify


def alpaca_get(url):
    req = urllib.request.Request(
        url,
        headers={
            "APCA-API-KEY-ID": os.environ["ALPACA_API_KEY"].strip(),
            "APCA-API-SECRET-KEY": os.environ["ALPACA_SECRET_KEY"].strip(),
            "Accept": "application/json",
            "User-Agent": "alpaca-options-scanner/1.0",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=8) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"Alpaca API error ({exc.code} {exc.reason}) on {url}: {body}") from exc


def get_latest_prices(symbols):
    joined = ",".join(symbols)
    url = f"{ALPACA_BASE}/v2/stocks/trades/latest?symbols={joined}&feed=iex"
    data = alpaca_get(url)
    return {sym: info["p"] for sym, info in data.get("trades", {}).items()}


def scan_symbol(symbol, spot_price, today):
    url = f"{ALPACA_BASE}/v1beta1/options/snapshots/{symbol}?feed=indicative&type=call&limit=100"
    data = alpaca_get(url)
    matches = []

    for contract_sym, snap in data.get("snapshots", {}).items():
        quote = snap.get("latestQuote") or {}
        greeks = snap.get("greeks") or {}
        bid = quote.get("bp", 0) or 0
        ask = quote.get("ap", 0) or 0
        delta = greeks.get("delta")

        if bid <= 0 or ask <= 0 or delta is None:
            continue

        spread = round(ask - bid, 4)
        if spread > MAX_SPREAD or not (MIN_DELTA <= delta <= MAX_DELTA):
            continue

        exp_str = contract_sym[-15:-9]
        strike = int(contract_sym[-8:]) / 1000.0
        if strike <= spot_price:
            continue

        exp_date = datetime.strptime(exp_str, "%y%m%d").date()
        dte = (exp_date - today).days
        if not (MIN_DTE <= dte <= MAX_DTE):
            continue

        mid = round((bid + ask) / 2, 2)
        net_credit = (mid * 100) - IBKR_COMMISSION
        capital_req = spot_price * 100
        cycle_ret = round((net_credit / capital_req) * 100, 2)
        ann_ret = round(cycle_ret * (365 / dte), 1)
        win_prob = round((1.0 - delta) * 100, 1)

        matches.append({
            "symbol": symbol,
            "spot": spot_price,
            "exp": exp_date.strftime("%b %d"),
            "dte": dte,
            "strike": strike,
            "bid": bid,
            "ask": ask,
            "mid": mid,
            "delta": round(delta, 4),
            "cycle_ret": cycle_ret,
            "ann_ret": ann_ret,
            "win_prob": win_prob,
        })

    return matches


def format_telegram_html(top, symbols):
    if not top:
        return (
            f"<b>Alpaca Level 1 Scanner ({', '.join(symbols)}):</b> "
            f"No OTM calls matched 5–16 DTE, 0.18–0.35 Δ, &lt;=$0.05 spread."
        )
    lines = ["<b>Alpaca Level 1 Covered Call / Buy-Write Scan</b>"]
    for r in top:
        lines.append(
            f"• <b>{r['symbol']}</b> (${r['spot']:.2f}) → <b>{r['exp']} ${r['strike']:.2f}C</b> ({r['dte']}d)\n"
            f"  Bid/Ask: ${r['bid']:.2f}/${r['ask']:.2f} | Δ {r['delta']:.2f} | "
            f"Win: <b>{r['win_prob']:.0f}%</b> | Cycle: <b>{r['cycle_ret']:.2f}%</b> | Ann: <b>{r['ann_ret']:.1f}%</b>"
        )
    return "\n".join(lines)


def _send_telegram_worker(text, status_out):
    token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
    chat_id = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
    if not token or not chat_id:
        status_out["status"] = "skipped_unconfigured"
        return

    url = f"{TELEGRAM_BASE}/bot{token}/sendMessage"
    payload = urllib.parse.urlencode({
        "chat_id": chat_id,
        "text": text,
        "parse_mode": "HTML",
    }).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=payload,
        method="POST",
        headers={"User-Agent": "alpaca-options-scanner/1.0"},
    )
    try:
        with urllib.request.urlopen(req, timeout=4) as resp:
            resp.read()
            status_out["status"] = "sent"
    except Exception as exc:
        status_out["status"] = f"error: {exc}"


def dispatch_telegram_async(msg, context):
    """Fire-and-forget Telegram dispatch: non-blocking thread locally, async self-invoke on AWS Lambda."""
    if os.environ.get("AWS_LAMBDA_FUNCTION_NAME") and context is not None:
        import boto3
        client = boto3.client("lambda")
        client.invoke(
            FunctionName=context.invoked_function_arn,
            InvocationType="Event",
            Payload=json.dumps({"_internal_telegram_msg": msg}).encode("utf-8"),
        )
        return "queued_async"

    tg_status = {"status": "queued_local_thread"}
    t = threading.Thread(target=_send_telegram_worker, args=(msg, tg_status), daemon=False)
    t.start()
    return "queued_local_thread"


def lambda_handler(event, context):
    if isinstance(event, dict) and "_internal_telegram_msg" in event:
        st = {"status": "pending"}
        _send_telegram_worker(event["_internal_telegram_msg"], st)
        return {"statusCode": 200, "body": json.dumps(st)}

    validate_env()
    symbols, notify = parse_event_params(event)

    today = datetime.now(timezone.utc).date()
    prices = get_latest_prices(symbols)
    all_hits = []

    with ThreadPoolExecutor(max_workers=len(symbols)) as pool:
        futures = [
            pool.submit(scan_symbol, sym, prices[sym], today)
            for sym in symbols
            if sym in prices
        ]
        for fut in futures:
            all_hits.extend(fut.result())

    all_hits.sort(key=lambda x: x["ann_ret"], reverse=True)
    top = all_hits[:10]

    if notify:
        msg = format_telegram_html(top, symbols)
        tg_result = dispatch_telegram_async(msg, context)
    else:
        tg_result = "skipped_by_param"

    resp_headers = dict([("Content-Type", "application/json")])
    return dict(
        statusCode=200,
        headers=resp_headers,
        body=json.dumps(
            dict(
                symbols_scanned=symbols,
                count=len(all_hits),
                telegram=tg_result,
                top=top,
            )
        ),
    )
