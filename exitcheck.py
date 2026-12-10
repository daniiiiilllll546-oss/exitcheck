#!/usr/bin/env python3
"""exitcheck: what is a Solana wallet's bag marked at, and what would selling it actually pay?

  python3 exitcheck.py wallet ADDRESS [--max 15] [--dust 1]   check every holding once, write an HTML report
  python3 exitcheck.py watch add ADDRESS                       add a wallet to the watch list
  python3 exitcheck.py watch [--every MIN --passes N]          re-check watched wallets and fixed graduated pools
  python3 exitcheck.py grade                                   score logged alerts (and misses) against what happened
  python3 exitcheck.py mcp                                     serve the wallet check as an MCP tool over stdio

Mark value: CoinGecko onchain price (COINGECKO_API_KEY, or keyless GeckoTerminal).
Executable value: a Jupiter quote for the whole position into USDC, then the unsigned sell
transaction simulated on Solana RPC (sigVerify false). Read-only: no keys, no signing, no sending.
"""
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone

import page

ADDRESS = re.compile(r"[1-9A-HJ-NP-Za-km-z]{32,44}")
HERE = os.path.dirname(os.path.abspath(__file__))
LOGS = os.path.join(HERE, "logs")
REPORTS = os.path.join(HERE, "reports")
PRO = "https://pro-api.coingecko.com/api/v3/onchain"
GT = "https://api.geckoterminal.com/api/v2"
JUP = "https://lite-api.jup.ag/swap/v1"
RPCS = ["https://api.mainnet-beta.solana.com", "https://solana-rpc.publicnode.com"]
USDC = "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v"
WSOL = "So11111111111111111111111111111111111111112"
TOKEN = "TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA"
TOKEN22 = "TokenzQdBNbLqP5VEhdkAS6EPFLC1PHnBqCXEpPxuEb"
# CoinGecko records liquidity add/remove events only for these Solana DEXes (docs, checked 2026-12-10).
LIQUIDITY_EVENT_DEXES = ("pumpswap", "meteora-damm-v2")
# Full-range constant-product pools, where a reserve-based estimate is meaningful.
CONSTANT_PRODUCT_DEXES = ("pumpswap", "raydium")

DUST_USD = 1.0          # holdings marked under this are counted, not checked
MAX_HOLDINGS = 15       # the largest N holdings get a quote and a simulation
SLIPPAGE_BPS = 300
CLEAN, COSTLY = 0.02, 0.10          # gap thresholds: under 2% clean, under 10% costly, else wide
# watch / grade rules, fixed before any outcome was seen
ALERT_GAP_JUMP = 0.05   # gap widened by 5 points or more ...
ALERT_GAP_MIN = 0.05    # ... and is now at least 5%
ALERT_RESERVE_DROP = 0.25
PROBE_USD = 500         # hypothetical position size for watched pools
GRADE_HORIZON_MIN = 60
GRADE_DROP = 0.10       # an alert is right if the price fell 10% or more within the horizon
WATCH_POOLS = 8

KEYLESS = {"on": False, "why": ""}  # set when the CoinGecko key is missing or refused


def now_utc():
    return datetime.now(timezone.utc)


def short(address):
    a = str(address or "")
    return a if len(a) <= 10 else a[:4] + "..." + a[-4:]


def clean(text):
    """Token names are written by whoever made the token. Strip anything that could pose as
    markup, a link or an instruction block before it reaches a memo or another AI agent."""
    return re.sub(r"[^\w .$+-]", "", str(text or ""))[:32].strip() or "?"


def number(value):
    try:
        out = float(value)
    except (TypeError, ValueError):
        return None
    return out if out == out else None  # NaN is not a number here


# ---------- HTTP ----------
def request(url, headers=None, body=None, tries=4):
    head = {"User-Agent": "exitcheck/1", "Accept": "application/json"}
    head.update(headers or {})
    if body is not None:
        head["Content-Type"] = "application/json"
        body = json.dumps(body).encode()
    for attempt in range(tries):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, body, head), timeout=30) as r:
                return json.load(r)
        except (urllib.error.URLError, TimeoutError, ConnectionError) as e:
            code = getattr(e, "code", None)  # None: dropped connection, no HTTP answer
            if code not in (None, 429, 500, 502, 503, 504) or attempt == tries - 1:
                raise
            time.sleep(3 * (attempt + 1))


def provider():
    if os.environ.get("COINGECKO_API_KEY") and not KEYLESS["on"]:
        return "CoinGecko Pro API (Analyst)"
    return "GeckoTerminal public API (no key)" + (" - " + KEYLESS["why"] if KEYLESS["why"] else "")


def keyed():
    return bool(os.environ.get("COINGECKO_API_KEY")) and not KEYLESS["on"]


def market(path, pro_only=False):
    """CoinGecko onchain API. The key header goes only to the Pro host. If the key is refused,
    switch to keyless GeckoTerminal for the rest of the run instead of failing."""
    if keyed():
        time.sleep(0.15)
        try:
            return request(PRO + path, {"x-cg-pro-api-key": os.environ["COINGECKO_API_KEY"]})
        except urllib.error.HTTPError as e:
            if e.code not in (401, 403):
                raise
            KEYLESS.update(on=True, why="key refused (HTTP %d)" % e.code)
    if pro_only:
        raise LookupError("needs a CoinGecko paid key")
    time.sleep(float(os.environ.get("EXITCHECK_DELAY", "2.1")))  # keyless: about 30 calls a minute
    return request(GT + path)


def batch_size():
    return 50 if keyed() else 30  # documented: 50 (Analyst multi), keyless answers 400 above 30


def chunks(items, n):
    return [items[i:i + n] for i in range(0, len(items), n)]


def rpc(method, params):
    urls = [os.environ["SOLANA_RPC_URL"]] if os.environ.get("SOLANA_RPC_URL") else RPCS
    for i, url in enumerate(urls):
        try:
            time.sleep(0.3)
            reply = request(url, body={"jsonrpc": "2.0", "id": 1, "method": method, "params": params})
            if "error" in reply:
                raise ValueError("rpc %s: %s" % (method, reply["error"].get("message")))
            return reply["result"]
        except (urllib.error.URLError, TimeoutError, ValueError, KeyError):
            if i == len(urls) - 1:
                raise


def jupiter(path, body=None):
    """Returns (json, None) or (None, error text). Jupiter answers 400 with a reason we want to keep."""
    time.sleep(float(os.environ.get("EXITCHECK_JUP_DELAY", "1.1")))
    try:
        return request(JUP + path, body=body), None
    except urllib.error.HTTPError as e:
        try:
            text = json.loads(e.read().decode("utf8", "replace"))
            text = text.get("errorCode") or text.get("error") or str(text)
        except ValueError:
            text = "HTTP %d" % e.code
        return None, re.sub(r"[^\w .:,-]", "", str(text))[:80]
    except (urllib.error.URLError, TimeoutError, ValueError) as e:
        return None, "network: %s" % type(e).__name__


# ---------- chain ----------
def holdings(owner):
    """Every non-zero SPL and Token-2022 balance, merged per mint."""
    out = {}
    for program in (TOKEN, TOKEN22):
        for acc in rpc("getTokenAccountsByOwner", [owner, {"programId": program}, {"encoding": "jsonParsed"}])["value"]:
            info = acc["account"]["data"]["parsed"]["info"]
            raw = int(info["tokenAmount"]["amount"])
            if raw <= 0:
                continue
            h = out.setdefault(info["mint"], {"mint": info["mint"], "raw": 0, "accounts": 0, "frozen": False,
                                              "decimals": int(info["tokenAmount"]["decimals"]), "program": program})
            h["raw"] += raw
            h["accounts"] += 1
            h["frozen"] = h["frozen"] or info.get("state") == "frozen"
    return list(out.values())


def mint_details(mints):
    """Transfer-fee config and transfer hook per mint, read from the mint accounts."""
    found = {}
    for group in chunks(mints, 100):
        for mint, acc in zip(group, rpc("getMultipleAccounts", [group, {"encoding": "jsonParsed"}])["value"]):
            parsed = ((acc or {}).get("data") or {}).get("parsed") if isinstance((acc or {}).get("data"), dict) else None
            exts = {e.get("extension"): e.get("state") or {} for e in ((parsed or {}).get("info") or {}).get("extensions") or []}
            found[mint] = {"fee": exts.get("transferFeeConfig"), "hook": bool((exts.get("transferHook") or {}).get("programId"))}
    return found


def transfer_fee(config, epoch, raw):
    """Token-2022 fee on sending `raw` units: ceil(raw * bps / 10000), capped at maximumFee,
    using the fee schedule in force for `epoch`. Returns (fee units, bps)."""
    if not config or epoch is None:
        return 0, 0
    newer, older = config.get("newerTransferFee") or {}, config.get("olderTransferFee") or {}
    rule = newer if epoch >= int(newer.get("epoch", 0)) else older
    bps = int(rule.get("transferFeeBasisPoints", 0))
    fee = -(-raw * bps // 10000)
    return min(fee, int(rule.get("maximumFee", fee))), bps


# simulateTransaction failures, decoded by the program that failed. Custom codes mean different things per program.
PROGRAM_NAMES = {"11111111111111111111111111111111": "System", TOKEN: "Token", TOKEN22: "Token-2022",
                 "JUP6LkbZbjS1jKKwapdHNy74zcZ3tLUZoi5QNyVTaV4": "Jupiter",
                 "ATokenGPvbdGVxr1b2hvZbsiqW5xWH25efTNsLJA8knL": "Associated Token"}
KNOWN_ERRORS = {
    ("System", 1): ("wallet", "Not enough SOL in the wallet for rent or fees."),
    ("Token", 1): ("wallet", "Token balance is lower than the amount sold."),
    ("Token-2022", 1): ("wallet", "Token balance is lower than the amount sold."),
    ("Token", 17): ("token", "Token account is frozen by the issuer."),
    ("Token-2022", 17): ("token", "Token account is frozen by the issuer."),
    # Jupiter codes from developers.jup.ag/docs/swap/common-errors (checked 2026-12-10)
    ("Jupiter", 6001): ("route", "Jupiter SlippageToleranceExceeded: price moved past the slippage limit."),
    ("Jupiter", 6014): ("route", "Jupiter IncorrectTokenProgramID: the route used the wrong token program."),
    ("Jupiter", 6024): ("wallet", "Jupiter InsufficientFunds: at simulation time the token account held less than "
                                  "the amount sold (the balance may have changed since it was read)."),
    ("Jupiter", 6025): ("wallet", "Jupiter InvalidTokenAccount: the wallet's token account is not the one expected."),
}


def decode_simulation(err, logs):
    """(side, sentence) for a failed simulation. side: wallet, token, route or unknown."""
    if isinstance(err, str):
        top = {"InsufficientFundsForFee": ("wallet", "Not enough SOL to pay the network fee."),
               "AccountNotFound": ("wallet", "The wallet has no SOL account to pay fees from."),
               "BlockhashNotFound": ("unknown", "RPC could not refresh the blockhash.")}
        return top.get(err, ("unknown", "Simulation error: %s." % clean(err)))
    failed = [l for l in logs or [] if " failed: " in l and l.startswith("Program ")]
    program = failed[-1].split()[1] if failed else None
    name = PROGRAM_NAMES.get(program, "program " + short(program) if program else "a program")
    code = None
    inner = (err or {}).get("InstructionError") if isinstance(err, dict) else None
    if isinstance(inner, list) and len(inner) == 2 and isinstance(inner[1], dict) and "Custom" in inner[1]:
        code = inner[1]["Custom"]
    if (name, code) in KNOWN_ERRORS:
        return KNOWN_ERRORS[(name, code)]
    if any("exceeded CUs meter" in l or "ComputationalBudgetExceeded" in l for l in logs or []):
        return "route", "Swap ran out of compute units."
    detail = clean(failed[-1].split(" failed: ", 1)[1]) if failed else clean(json.dumps(err))
    side = "token" if program not in PROGRAM_NAMES and program else "unknown"
    return side, "%s failed: %s." % (name, detail)


def simulate(base64_tx):
    value = rpc("simulateTransaction", [base64_tx, {"encoding": "base64", "sigVerify": False,
                                                    "replaceRecentBlockhash": True}])["value"]
    return value.get("err"), value.get("logs") or [], value.get("unitsConsumed")


# ---------- market ----------
def prices(mints):
    out = {}
    for group in chunks(mints, batch_size()):
        got = market("/simple/networks/solana/token_price/%s" % ",".join(group))
        for mint, value in (((got.get("data") or {}).get("attributes") or {}).get("token_prices") or {}).items():
            if number(value):
                out[mint] = number(value)
    return out


def pools_for(mints):
    """{mint: (token attributes, deepest pool attributes + dex + address)} via tokens/multi?include=top_pools."""
    out = {}
    for group in chunks(mints, batch_size()):
        got = market("/networks/solana/tokens/multi/%s?include=top_pools&include_composition=true" % ",".join(group))
        pools = {p.get("id"): p for p in got.get("included") or [] if p.get("type") == "pool"}
        for token in got.get("data") or []:
            attrs = token.get("attributes") or {}
            ids = [x.get("id") for x in ((token.get("relationships") or {}).get("top_pools") or {}).get("data") or []]
            listed = [pools[i] for i in ids if i in pools]
            best = max(listed, key=lambda p: number((p.get("attributes") or {}).get("reserve_in_usd")) or 0, default=None)
            pool = None
            if best:
                pool = dict(best.get("attributes") or {})
                pool["dex"] = (((best.get("relationships") or {}).get("dex") or {}).get("data") or {}).get("id")
                pool["base"] = ((((best.get("relationships") or {}).get("base_token") or {}).get("data") or {}).get("id") or "").split("_", 1)[-1]
            out[attrs.get("address")] = (attrs, pool)
    return out


def removals(pool, now):
    """Liquidity removed from the pool in the last 24 hours. None + reason when it cannot be known."""
    if not pool or not pool.get("address"):
        return None, "no pool listed"
    if pool.get("dex") not in LIQUIDITY_EVENT_DEXES:
        return None, "CoinGecko records liquidity events only for PumpSwap and Meteora DAMM v2 pools"
    try:
        got = market("/networks/solana/pools/%s/liquidity_events?kind=remove&per_page=50" % pool["address"], pro_only=True)
    except LookupError as e:
        return None, str(e)
    except (urllib.error.URLError, TimeoutError, ValueError) as e:
        return None, "request failed (%s)" % getattr(e, "code", type(e).__name__)
    events = []
    for item in got.get("data") or []:
        a = item.get("attributes") or {}
        try:
            when = datetime.strptime(a["block_timestamp"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
        except (KeyError, TypeError, ValueError):
            continue
        if (now - when).total_seconds() <= 86400 and a.get("kind") == "remove":
            events.append({"usd": number(a.get("volume_in_usd")) or 0.0, "tx": a.get("tx_hash"), "at": a["block_timestamp"]})
    return {"usd": sum(e["usd"] for e in events), "count": len(events), "events": events[:5],
            "more": bool((got.get("meta") or {}).get("next_cursor")) and len(events) == len(got.get("data") or [])}, None


def pressure(pool):
    """Buy and sell counts from the pool's own transaction tallies."""
    tx = (pool or {}).get("transactions") or {}
    out = {}
    for frame in ("h1", "h24"):
        f = tx.get(frame) or {}
        if "buys" in f and "sells" in f:
            out[frame] = (int(f["buys"]), int(f["sells"]))
    return out


def reserve_estimate(pool, tokens):
    """Constant-product estimate of USD out when no route was quoted. Only for full-range pools whose
    base token is the one held. Before pool fees. Clearly an estimate, never a quote."""
    if not pool or pool.get("dex") not in CONSTANT_PRODUCT_DEXES:
        return None
    base, quote_usd = number(pool.get("base_token_balance")), number(pool.get("quote_token_liquidity_usd"))
    if not base or not quote_usd or tokens <= 0:
        return None
    return quote_usd * tokens / (base + tokens)


# ---------- the check ----------
def grade_gap(gap):
    if gap is None:
        return "UNKNOWN"
    return "CLEAN" if gap < CLEAN else "COSTLY" if gap < COSTLY else "WIDE"


def sell(h, owner, usdc_price):
    """Quote the whole position into USDC, build the unsigned transaction, simulate it."""
    h.update(executable=None, min_out=None, impact=None, small_value=None, route=[], sim="not run",
             sim_side=None, sim_units=None)
    raw = h["raw"]  # the full balance; a Token-2022 fee is reported beside it, never subtracted from the quote
    quote, err = jupiter("/quote?" + urllib.parse.urlencode({"inputMint": h["mint"], "outputMint": USDC, "amount": raw,
                                                               "slippageBps": SLIPPAGE_BPS}))
    h["quote_url"] = JUP + "/quote?inputMint=%s&outputMint=%s&amount=%d&slippageBps=%d" % (h["mint"], USDC, raw, SLIPPAGE_BPS)
    if err:
        h["sim"] = "no quote: " + err
        h["sim_side"] = "route"
        return
    usd = usdc_price or 1.0
    h["executable"] = int(quote["outAmount"]) / 1e6 * usd
    h["min_out"] = int(quote["otherAmountThreshold"]) / 1e6 * usd
    # Jupiter's priceImpactPct reads 0 on routes where size plainly moves the price, so measure it: quote a
    # sale a thousandth as large and compare the price per token.
    probe = max(raw // 1000, 1)
    small, _ = jupiter("/quote?" + urllib.parse.urlencode({"inputMint": h["mint"], "outputMint": USDC, "amount": probe,
                                                             "slippageBps": SLIPPAGE_BPS}))
    if small and int(small["outAmount"]) > 0:
        h["small_value"] = int(small["outAmount"]) / probe * raw / 1e6 * usd  # whole bag at the small-trade price
        h["impact"] = max(0.0, 1 - h["executable"] / h["small_value"])
    h["route"] = [clean((r.get("swapInfo") or {}).get("label")) for r in quote.get("routePlan") or []][:4]
    built, err = jupiter("/swap", {"quoteResponse": quote, "userPublicKey": owner, "dynamicComputeUnitLimit": True,
                                   "wrapAndUnwrapSol": h["mint"] != WSOL})
    if err or not (built or {}).get("swapTransaction"):
        h["sim"] = "could not build the sell: %s" % (err or "no transaction returned")
        h["sim_side"] = "route"
        return
    try:
        sim_err, logs, units = simulate(built["swapTransaction"])
    except (urllib.error.URLError, TimeoutError, ValueError, KeyError) as e:
        h["sim"] = "simulation request failed (%s)" % getattr(e, "code", type(e).__name__)
        h["sim_side"] = "unknown"
        return
    h["sim_units"] = units
    if sim_err is None:
        h["sim"] = "ok"
    else:
        h["sim_side"], h["sim"] = decode_simulation(sim_err, logs)


def explain(h):
    """Short sentences, each tied to one data point, saying where the gap comes from."""
    out = []
    pool, mark = h.get("pool"), h.get("mark")
    reserve = number((pool or {}).get("reserve_in_usd"))
    if reserve and mark:
        out.append("Your position is %.1f%% of the deepest pool ($%s)." % (100 * mark / reserve, format(round(reserve), ",d")))
    elif not pool:
        out.append("CoinGecko lists no pool for this token.")
    if h.get("impact") is not None:
        out.append("Selling it all at once costs %.1f%% against the price a trade a thousandth that size gets."
                   % (100 * h["impact"]) if h["impact"] >= 0.005 else
                   "Size costs almost nothing: a trade a thousandth as large gets about the same price.")
    if h.get("fee_bps"):
        out.append("Token-2022 transfer fee of %.2f%% on every transfer (about $%s here)." % (
            h["fee_bps"] / 100, "%.2f" % h["fee_usd"] if h.get("fee_usd") is not None else "?"))
    if h.get("small_value") is not None and mark:
        off = (mark - h["small_value"]) / mark
        if abs(off) >= 0.01:
            out.append("Even the small trade gets %.1f%% %s CoinGecko's price." % (100 * abs(off), "below" if off > 0 else "above"))
    p = h.get("pressure") or {}
    if "h1" in p:
        buys, sells = p["h1"]
        lean = "more sellers" if sells > 1.5 * max(buys, 1) else "more buyers" if buys > 1.5 * max(sells, 1) else "balanced"
        out.append("Last hour: %d buys, %d sells (%s)." % (buys, sells, lean))
    rem, why = h.get("removals"), h.get("removals_why")
    if rem is not None:
        out.append("Liquidity removed in 24h: $%s in %d event%s%s." % (
            format(round(rem["usd"]), ",d"), rem["count"], "" if rem["count"] == 1 else "s", " (more not shown)" if rem["more"] else ""))
    elif why:
        out.append("Liquidity removals: unknown, %s." % why)
    return out


def check_wallet(owner, max_holdings=MAX_HOLDINGS, dust=DUST_USD, now=None):
    if not ADDRESS.fullmatch(owner or ""):
        raise ValueError("not a Solana address")
    now = now or now_utc()
    errors = []
    held = holdings(owner)
    mints = [h["mint"] for h in held]
    try:
        price = prices(sorted(set(mints + [USDC])))
    except (urllib.error.URLError, TimeoutError, ValueError) as e:
        price = {}
        errors.append("prices: %s" % getattr(e, "code", type(e).__name__))
    for h in held:
        h["price"] = price.get(h["mint"])
        h["tokens"] = h["raw"] / 10 ** h["decimals"]
        h["mark"] = h["tokens"] * h["price"] if h["price"] is not None else None
    cash = [h for h in held if h["mint"] == USDC]
    unpriced = [h for h in held if h["mark"] is None and h["mint"] != USDC]
    priced = sorted((h for h in held if h["mark"] is not None and h["mint"] != USDC), key=lambda h: -h["mark"])
    dusty = [h for h in priced if h["mark"] < dust]
    worth = [h for h in priced if h["mark"] >= dust]
    checked, capped = worth[:max_holdings], worth[max_holdings:]

    pools, details, epoch = {}, {}, None
    targets = [h["mint"] for h in checked]
    if targets:
        try:
            pools = pools_for(targets)
        except (urllib.error.URLError, TimeoutError, ValueError) as e:
            errors.append("pools: %s" % getattr(e, "code", type(e).__name__))
        try:
            details = mint_details(targets)
            epoch = rpc("getEpochInfo", [])["epoch"]
        except (urllib.error.URLError, TimeoutError, ValueError, KeyError) as e:
            errors.append("mint accounts: %s" % getattr(e, "code", type(e).__name__))
    for h in checked:
        attrs, pool = pools.get(h["mint"], ({}, None))
        h["name"], h["symbol"] = clean(attrs.get("name")), clean(attrs.get("symbol"))
        h["pool"] = {k: pool.get(k) for k in ("address", "dex", "name", "reserve_in_usd", "transactions", "base",
                                               "base_token_balance", "quote_token_liquidity_usd", "pool_created_at")} if pool else None
        if h["pool"] and h["pool"].get("base") != h["mint"]:
            h["pool"]["base_token_balance"] = None  # held token is the quote side: no reserve estimate
        h["pressure"] = pressure(pool)
        fee_raw, bps = transfer_fee((details.get(h["mint"]) or {}).get("fee"), epoch, h["raw"])
        h["fee_raw"], h["fee_bps"] = fee_raw, bps
        h["fee_usd"] = fee_raw / 10 ** h["decimals"] * h["price"] if bps else 0.0
        h["hook"] = (details.get(h["mint"]) or {}).get("hook")
        h["removals"], h["removals_why"] = removals(h["pool"], now)
        if h["frozen"]:
            h.update(executable=None, min_out=None, impact=None, small_value=None, route=[], sim_units=None,
                     sim="Your token account is frozen (read on chain).", sim_side="token")
        else:
            sell(h, owner, price.get(USDC))
        h["estimate"] = None
        if h["executable"] is None and not h["frozen"]:
            h["estimate"] = reserve_estimate(h["pool"], h["tokens"])
        if h["executable"] is not None and h["sim"] == "ok":
            h["gap"] = (h["mark"] - h["executable"]) / h["mark"] if h["mark"] else None
            h["status"] = grade_gap(h["gap"])
        else:
            h["gap"] = (h["mark"] - h["executable"]) / h["mark"] if h["executable"] is not None and h["mark"] else None
            h["status"] = "FROZEN" if h["frozen"] else "UNKNOWN"
        h["why"] = explain(h)
        h["links"] = links(h)

    proven = [h for h in checked if h["status"] in ("CLEAN", "COSTLY", "WIDE")]
    return {"wallet": short(owner), "at": now.strftime("%Y-%m-%d %H:%M UTC"), "provider": provider(),
            "holdings": checked, "errors": errors,
            "counts": {"total": len(held), "cash": len(cash), "unpriced": len(unpriced), "dust": len(dusty),
                       "dust_usd": sum(h["mark"] for h in dusty), "capped": len(capped),
                       "capped_usd": sum(h["mark"] for h in capped), "checked": len(checked), "dust_floor": dust},
            "unpriced": [h["mint"] for h in unpriced][:20],
            "mark_total": sum(h["mark"] for h in proven), "exec_total": sum(h["executable"] for h in proven),
            "proven": len(proven), "unknown": len(checked) - len(proven),
            "unknown_mark": sum(h["mark"] for h in checked if h not in proven)}


def links(h):
    """Every link opens without a key: GeckoTerminal public API and pages, Jupiter, Solscan."""
    out = {"CoinGecko price": GT + "/simple/networks/solana/token_price/" + h["mint"],
           "mint on Solscan": "https://solscan.io/token/" + h["mint"], "Jupiter quote": h.get("quote_url")}
    if h.get("pool") and h["pool"].get("address"):
        out["pool data"] = GT + "/networks/solana/pools/" + h["pool"]["address"]
        out["pool chart"] = "https://www.geckoterminal.com/solana/pools/" + h["pool"]["address"]
    for i, e in enumerate(((h.get("removals") or {}).get("events") or [])[:3]):
        out["removal tx %d" % (i + 1)] = "https://solscan.io/tx/" + str(e["tx"])
    return out


# ---------- text ----------
def money(v):
    if v is None:
        return "?"
    return "$" + (format(round(v), ",d") if abs(v) >= 100 else "%.2f" % v)


def memo(r):
    c = r["counts"]
    lines = ["# Wallet %s: exit check, %s" % (r["wallet"], r["at"]), ""]
    if r["proven"]:
        diff = r["mark_total"] - r["exec_total"]
        lines.append("Marked at %s by CoinGecko. Selling %s now would return about %s (%s %s, %.1f%%)."
                     % (money(r["mark_total"]), "that holding" if r["proven"] == 1 else "those %d holdings" % r["proven"], money(r["exec_total"]), money(abs(diff)),
                        "less" if diff >= 0 else "more", 100 * abs(diff) / r["mark_total"] if r["mark_total"] else 0))
    else:
        lines.append("No holding could be fully checked (quote and simulation).")
    if r["unknown"]:
        lines.append("%d more holding%s worth %s at mark: UNKNOWN, see below." % (r["unknown"], "" if r["unknown"] == 1 else "s", money(r["unknown_mark"])))
    lines.append("Not checked: %d under %s dust floor (%s), %d past the holding cap (%s), %d with no CoinGecko price, %d USDC."
                 % (c["dust"], money(c["dust_floor"]), money(c["dust_usd"]), c["capped"], money(c["capped_usd"]), c["unpriced"], c["cash"]))
    lines.append("")
    for h in r["holdings"]:
        gap = "" if h["gap"] is None else " gap %.1f%%" % (100 * h["gap"])
        lines.append("## %s %s: mark %s, sell %s%s" % (h["status"], h["symbol"], money(h["mark"]), money(h["executable"]), gap))
        lines.append("`%s`" % h["mint"])
        if h["sim"] == "ok":
            lines.append("- Sell transaction simulated OK: it would clear the %s minimum (%.0f%% slippage limit)." % (money(h["min_out"]), SLIPPAGE_BPS / 100))
        else:
            lines.append("- Exit not confirmed: %s" % h["sim"])
        if h.get("estimate") is not None:
            lines.append("- ESTIMATE from pool reserves, not a quote: about %s before pool fees." % money(h["estimate"]))
        lines += ["- " + w for w in h["why"]]
        lines.append("- Sources: " + " ".join("<%s>" % u for u in h["links"].values() if u))
        lines.append("")
    lines.append("Mark value: %s. Sell value: Jupiter quote into USDC; sell transaction built unsigned and run through "
                 "Solana simulateTransaction (sigVerify false). Nothing was signed or sent." % r["provider"])
    lines.append("Data provided by CoinGecko (https://www.coingecko.com/en/api).")
    if r["errors"]:
        lines.append("Failed requests: " + ", ".join(r["errors"]))
    lines.append("UNKNOWN means the check could not finish. It does not mean the token cannot be sold. Not advice.")
    return "\n".join(lines) + "\n"


def save(report, name=None):
    os.makedirs(REPORTS, exist_ok=True)
    base = os.path.join(REPORTS, name or report["wallet"].replace(".", ""))
    with open(base + ".md", "w", encoding="utf-8") as f:
        f.write(memo(report))
    with open(base + ".html", "w", encoding="utf-8") as f:
        f.write(page.report_page(report))
    return base + ".html"


# ---------- watch ----------
def load(path, default):
    if os.path.exists(path):
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    return default


def append(path, rows):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "a", encoding="utf-8") as f:
        for row in rows:
            f.write(json.dumps(row) + "\n")


def state_path():
    return os.path.join(LOGS, "state.json")


def save_state(state):
    os.makedirs(LOGS, exist_ok=True)
    with open(state_path(), "w", encoding="utf-8") as f:
        json.dump(state, f, indent=1)


def pick_graduated_pools(now):
    """Pump.fun tokens that graduated to PumpSwap recently. Chosen once, then fixed for the watch."""
    if keyed():
        got = market("/pools/megafilter?networks=solana&dexes=pumpswap&sort=pool_created_at_desc"
                     "&reserve_in_usd_min=10000&pool_created_hour_max=48")
        listed = got.get("data") or []
    else:
        listed = [p for p in market("/networks/solana/new_pools").get("data") or []
                  if ((p.get("relationships") or {}).get("dex") or {}).get("data", {}).get("id") == "pumpswap"
                  and (number((p.get("attributes") or {}).get("reserve_in_usd")) or 0) >= 10000]
    candidates = []
    for p in listed:
        base = (((p.get("relationships") or {}).get("base_token") or {}).get("data") or {}).get("id", "").split("_", 1)[-1]
        if ADDRESS.fullmatch(base):
            candidates.append((base, p["attributes"]["address"]))
    graduated = []
    tokens = pools_for([b for b, _ in candidates][:50]) if candidates else {}
    for base, pool in candidates:
        lp = (tokens.get(base, ({}, None))[0] or {}).get("launchpad_details") or {}
        if lp.get("completed") is True:  # graduation confirmed by CoinGecko, not inferred from the DEX
            graduated.append({"mint": base, "pool": pool, "picked": now.strftime("%Y-%m-%dT%H:%M:%SZ")})
        if len(graduated) >= WATCH_POOLS:
            break
    return graduated


def probe_pool(entry, now):
    """Exit check for a hypothetical $500 holder of a watched pool's token: quote only, no wallet to simulate."""
    attrs = pools_for([entry["mint"]]).get(entry["mint"], ({}, None))[0]
    got = market("/networks/solana/pools/%s" % entry["pool"]).get("data") or {}  # the watched pool itself
    pool = dict(got.get("attributes") or {}, address=entry["pool"],
                dex=(((got.get("relationships") or {}).get("dex") or {}).get("data") or {}).get("id"))
    price = number(attrs.get("price_usd"))
    obs = {"at": now.strftime("%Y-%m-%dT%H:%M:%SZ"), "kind": "pool", "subject": "pool " + short(entry["pool"]),
           "mint": entry["mint"], "pool": entry["pool"], "symbol": clean(attrs.get("symbol")), "price": price,
           "reserve": number((pool or {}).get("reserve_in_usd")), "mark": None, "exec": None, "gap": None, "status": "UNKNOWN"}
    decimals = attrs.get("decimals")
    if not price or decimals is None:
        obs["note"] = "no price or decimals"
        return obs
    raw = int(PROBE_USD / price * 10 ** int(decimals))
    quote, err = jupiter("/quote?" + urllib.parse.urlencode({"inputMint": entry["mint"], "outputMint": USDC,
                                                               "amount": raw, "slippageBps": SLIPPAGE_BPS}))
    obs["mark"] = raw / 10 ** int(decimals) * price
    if err:
        obs["note"] = "no quote: " + err
        return obs
    obs["exec"] = int(quote["outAmount"]) / 1e6
    obs["gap"] = (obs["mark"] - obs["exec"]) / obs["mark"]
    obs["status"] = grade_gap(obs["gap"])
    obs["pressure"] = pressure(pool)
    obs["removals"], obs["removals_why"] = removals(pool, now)
    return obs


def wallet_observations(owner, now):
    r = check_wallet(owner, now=now)
    out = []
    for h in r["holdings"]:
        out.append({"at": now.strftime("%Y-%m-%dT%H:%M:%SZ"), "kind": "wallet", "subject": "wallet " + short(owner),
                    "mint": h["mint"], "pool": (h["pool"] or {}).get("address"), "symbol": h["symbol"], "price": h["price"],
                    "reserve": number((h["pool"] or {}).get("reserve_in_usd")), "mark": h["mark"], "exec": h["executable"],
                    "gap": h["gap"], "status": h["status"], "pressure": h["pressure"],
                    "removals": h["removals"], "removals_why": h["removals_why"]})
    return r, out


def alert_for(before, after):
    """The alert rule. Returns a reason or None. Both observations of the same subject and mint."""
    if not before:
        return None
    reasons = []
    if after["gap"] is not None and before.get("gap") is not None and \
            after["gap"] - before["gap"] >= ALERT_GAP_JUMP and after["gap"] >= ALERT_GAP_MIN:
        reasons.append("gap widened from %.1f%% to %.1f%%" % (100 * before["gap"], 100 * after["gap"]))
    if before.get("status") in ("CLEAN", "COSTLY", "WIDE") and after["status"] == "UNKNOWN":
        reasons.append("exit could no longer be confirmed")
    if before.get("reserve") and after.get("reserve") is not None and \
            after["reserve"] <= before["reserve"] * (1 - ALERT_RESERVE_DROP):
        reasons.append("pool reserve fell from $%s to $%s" % (format(round(before["reserve"]), ",d"), format(round(after["reserve"]), ",d")))
    return "; ".join(reasons) or None


def watch_pass(now=None):
    now = now or now_utc()
    state = load(state_path(), {"wallets": [], "pools": [], "last": {}})
    if not state["pools"]:
        state["pools"] = pick_graduated_pools(now)
    observations, failures = [], []
    for owner in state["wallets"]:
        try:
            observations += wallet_observations(owner, now)[1]
        except (urllib.error.URLError, TimeoutError, ValueError, KeyError) as e:
            failures.append("wallet %s: %s" % (short(owner), getattr(e, "code", type(e).__name__)))
    for entry in state["pools"]:
        try:
            observations.append(probe_pool(entry, now))
        except (urllib.error.URLError, TimeoutError, ValueError, KeyError) as e:
            failures.append("pool %s: %s" % (short(entry["pool"]), getattr(e, "code", type(e).__name__)))
    alerts = []
    for obs in observations:
        key = obs["subject"] + " " + obs["mint"]
        reason = alert_for(state["last"].get(key), obs)
        if reason:
            alerts.append(dict(obs, reason=reason, before=state["last"][key]))
        state["last"][key] = {k: obs[k] for k in ("at", "gap", "status", "reserve", "price")}
    append(os.path.join(LOGS, "observations.jsonl"), observations)
    append(os.path.join(LOGS, "alerts.jsonl"), alerts)
    save_state(state)
    return observations, alerts, failures


# ---------- grade ----------
def parse_time(text):
    return datetime.strptime(text, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)


def ohlcv(pool, cache):
    """5-minute candles for a pool, oldest first: [(unix, open, high, low, close)]."""
    if pool not in cache:
        got = market("/networks/solana/pools/%s/ohlcv/minute?aggregate=5&limit=1000" % pool)
        rows = (((got.get("data") or {}).get("attributes") or {}).get("ohlcv_list")) or []
        cache[pool] = sorted((int(r[0]), r[1], r[2], r[3], r[4]) for r in rows)
    return cache[pool]


def outcome(candles, start, horizon_min=GRADE_HORIZON_MIN):
    """Fractional price change from the candle at `start` to the candle closing at start + horizon.
    None if the candles do not cover both ends."""
    t0, t1 = start.timestamp(), start.timestamp() + horizon_min * 60
    before = [c for c in candles if c[0] <= t0]
    after = [c for c in candles if c[0] <= t1 - 300]
    if not before or not after or after[-1][0] <= before[-1][0] or candles[-1][0] < t1 - 300:
        return None
    return after[-1][4] / before[-1][4] - 1 if before[-1][4] else None


def grade(now=None, fetch=ohlcv):
    """Every logged alert and every logged observation, scored against the pool's later price.
    alert + drop = hit; alert + no drop = false alarm; no alert + drop = missed."""
    now = now or now_utc()
    alerts, obs = [], []
    path_a, path_o = os.path.join(LOGS, "alerts.jsonl"), os.path.join(LOGS, "observations.jsonl")
    for path, into in ((path_a, alerts), (path_o, obs)):
        if os.path.exists(path):
            with open(path, encoding="utf-8") as f:
                into += [json.loads(line) for line in f if line.strip()]
    alerted = {(a["subject"], a["mint"], a["at"]) for a in alerts}
    cache, rows = {}, []
    tally = {"hit": 0, "false alarm": 0, "missed": 0, "quiet": 0, "pending": 0, "no data": 0}
    for o in obs:
        is_alert = (o["subject"], o["mint"], o["at"]) in alerted
        row = {"at": o["at"], "subject": o["subject"], "symbol": o.get("symbol"), "mint": o["mint"], "alert": is_alert}
        if parse_time(o["at"]).timestamp() + GRADE_HORIZON_MIN * 60 > now.timestamp():
            row["result"] = "pending"
        elif not o.get("pool"):
            row["result"] = "no data"
        else:
            try:
                change = outcome(fetch(o["pool"], cache), parse_time(o["at"]))
            except (urllib.error.URLError, TimeoutError, ValueError, KeyError):
                change = None
            row["change"] = change
            if change is None:
                row["result"] = "no data"
            else:
                dropped = change <= -GRADE_DROP
                row["result"] = ("hit" if dropped else "false alarm") if is_alert else ("missed" if dropped else "quiet")
        tally[row["result"]] += 1
        rows.append(row)
    return {"at": now.strftime("%Y-%m-%d %H:%M UTC"), "tally": tally, "rows": rows, "alerts": len(alerts),
            "observations": len(obs), "horizon": GRADE_HORIZON_MIN, "drop": GRADE_DROP,
            "first": min((o["at"] for o in obs), default=None), "last": max((o["at"] for o in obs), default=None)}


# ---------- MCP (JSON-RPC over stdio) ----------
TOOL = {"name": "check_wallet_exits",
        "description": "For each token in a Solana wallet: CoinGecko mark value vs what selling the whole position "
                       "would return (Jupiter quote + simulated unsigned sell), and why they differ. Read-only.",
        "inputSchema": {"type": "object", "properties": {"address": {"type": "string"},
                                                         "max_holdings": {"type": "integer", "minimum": 1, "maximum": 30}},
                        "required": ["address"]}}


def mcp_reply(msg):
    method, ident = msg.get("method"), msg.get("id")
    if ident is None:
        return None  # notification
    result = None
    if method == "initialize":
        result = {"protocolVersion": (msg.get("params") or {}).get("protocolVersion", "2025-06-18"),
                  "capabilities": {"tools": {}}, "serverInfo": {"name": "exitcheck", "version": "1.0"}}
    elif method == "ping":
        result = {}
    elif method == "tools/list":
        result = {"tools": [TOOL]}
    elif method == "tools/call" and (msg.get("params") or {}).get("name") == TOOL["name"]:
        args = msg["params"].get("arguments") or {}
        try:
            cap = max(1, min(30, int(args.get("max_holdings") or MAX_HOLDINGS)))
            result = {"content": [{"type": "text", "text": memo(check_wallet(args.get("address"), cap))}]}
        except Exception as e:  # any failure goes back to the calling agent as a tool error
            result = {"content": [{"type": "text", "text": "check failed: %s" % clean(e)}], "isError": True}
    if result is None:
        return {"jsonrpc": "2.0", "id": ident, "error": {"code": -32601, "message": "unknown method or tool"}}
    return {"jsonrpc": "2.0", "id": ident, "result": result}


def serve():
    for line in sys.stdin:
        try:
            reply = mcp_reply(json.loads(line))
        except (ValueError, AttributeError):
            continue
        if reply:
            print(json.dumps(reply), flush=True)


# ---------- CLI ----------
def option(argv, name, default, kind=float):
    if name in argv:
        i = argv.index(name)
        if i + 1 >= len(argv):
            sys.exit("%s needs a value" % name)
        value = kind(argv[i + 1])
        del argv[i:i + 2]
        return value
    return default


def main(argv):
    argv = list(argv)
    if argv[:1] == ["wallet"]:
        cap = option(argv, "--max", MAX_HOLDINGS, int)
        dust = option(argv, "--dust", DUST_USD)
        if len(argv) != 2:
            sys.exit(__doc__)
        report = check_wallet(argv[1], max(1, cap), max(0.0, dust))
        print(memo(report))
        print("saved:", save(report))
    elif argv[:2] == ["watch", "add"] and len(argv) == 3:
        if not ADDRESS.fullmatch(argv[2]):
            sys.exit("not a Solana address")
        state = load(state_path(), {"wallets": [], "pools": [], "last": {}})
        if argv[2] not in state["wallets"]:
            state["wallets"].append(argv[2])
        save_state(state)
        print("watching %d wallet(s); latest %s" % (len(state["wallets"]), short(argv[2])))
    elif argv[:1] == ["watch"]:
        every = option(argv, "--every", 0.0)
        passes = option(argv, "--passes", 1 if not every else 0, int)
        if len(argv) != 1:
            sys.exit(__doc__)
        n = 0
        while True:
            observations, alerts, failures = watch_pass()
            n += 1
            print("%s pass %d: %d observations, %d alerts%s" % (now_utc().strftime("%H:%M UTC"), n, len(observations),
                                                                len(alerts), "; failed: " + ", ".join(failures) if failures else ""), flush=True)
            for a in alerts:
                print("  ALERT %s %s: %s" % (a["subject"], a["symbol"], a["reason"]), flush=True)
            if (passes and n >= passes) or not every:
                break
            time.sleep(every * 60)
    elif argv == ["grade"]:
        g = grade()
        os.makedirs(REPORTS, exist_ok=True)
        with open(os.path.join(REPORTS, "scorecard.html"), "w", encoding="utf-8") as f:
            f.write(page.scorecard_page(g))
        t = g["tally"]
        print("%d alerts, %d observations logged. Graded at %d min, drop >= %d%%:" % (g["alerts"], g["observations"], g["horizon"], 100 * g["drop"]))
        print("  hits %d, false alarms %d, missed drops %d, quiet %d, pending %d, no data %d"
              % (t["hit"], t["false alarm"], t["missed"], t["quiet"], t["pending"], t["no data"]))
        print("saved:", os.path.join(REPORTS, "scorecard.html"))
    elif argv == ["mcp"]:
        serve()
    else:
        sys.exit(__doc__)


if __name__ == "__main__":
    main(sys.argv[1:])
