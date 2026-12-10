# exitcheck

Your Solana wallet says your memecoins are worth $13,729. What would you actually get if you sold them now?

exitcheck answers that for every token in a wallet. For each SPL and Token-2022 holding it shows:

1. **Mark value**: the CoinGecko onchain price times your balance.
2. **Sell value**: what selling the whole position would return, from a Jupiter quote into USDC.
3. **The gap** between the two, explained with CoinGecko data: how big your position is next to the pool, what selling it all at once costs (measured by also quoting a sale a thousandth as large), any Token-2022 transfer fee, recent buys against sells, and liquidity removed from the pool in the last 24 hours.
4. **Proof the exit works**: the real, unsigned sell transaction is run through Solana's `simulateTransaction`. Errors are decoded by the program that failed.

A check that fails or cannot run says **UNKNOWN**, never "cannot sell".

Built from 10 December 2026 for the Long Tail hackathon (AI Agents with CoinGecko Data track), with an AI coding agent. Some helpers (HTTP retry, `clean()`, the MCP server, the page style) were adapted from an earlier prototype of mine, mintcheck; the exit check, watch, grade and every page here are new.

![Mark value against what selling would get](screenshots/1-answer.png)
![Each reason for the gap, with its source](screenshots/2-why.png)

## Run it
Python 3.9 or later, standard library only. Nothing to install.

```bash
python3 exitcheck.py wallet <ADDRESS>              # prints a memo, writes reports/<addr>.html
python3 exitcheck.py wallet <ADDRESS> --max 25 --dust 5
```

It works without a key, using keyless GeckoTerminal (CoinGecko's public DEX API). With a CoinGecko Analyst key it also reads liquidity removals:

```bash
cp .env.example .env        # put your key in .env, never commit it
set -a; . ./.env; set +a
python3 exitcheck.py wallet <ADDRESS>
```

Watch wallets, plus a fixed set of pools that graduated from pump.fun in the last 48 hours:

```bash
python3 exitcheck.py watch add <ADDRESS>
python3 exitcheck.py watch                     # one pass
python3 exitcheck.py watch --every 10 --passes 9
python3 exitcheck.py grade                     # writes reports/scorecard.html
```

Give another AI agent the wallet check as a tool (MCP over stdio):

```bash
claude mcp add exitcheck -- python3 /full/path/to/exitcheck.py mcp
```

Tests (no network): `python3 test_exitcheck.py`

## What the statuses mean
| Status | Meaning |
|---|---|
| CLEAN | Sell simulated OK and returns within 2% of mark |
| COSTLY | Simulated OK, 2% to 10% below mark |
| WIDE | Simulated OK, 10% or more below mark |
| UNKNOWN | No route, the sell could not be built, or the simulation failed. The decoded reason is shown, plus a labelled estimate from pool reserves when there is no quote and the pool is constant-product |
| FROZEN | Your token account is frozen, read on chain |

A passing simulation proves the sell clears the quote's minimum output (3% slippage limit), not the exact quoted amount.

Not checked, but counted on the page: holdings marked under the dust floor ($1 by default), holdings past the cap (the 15 largest are checked), holdings with no CoinGecko price, and USDC itself.

## Watch and grade
Each `watch` pass re-checks the watched wallets and the fixed graduated pools (for pools, a hypothetical $500 sell is quoted; there is no holder to simulate). Every observation goes to `logs/observations.jsonl`. An alert goes to `logs/alerts.jsonl` when, against the previous pass:
- the gap widened by 5 points or more and is now at least 5%, or
- an exit that was confirmed can no longer be confirmed, or
- the pool's reserve fell by 25% or more.

`grade` takes every logged observation that is at least 60 minutes old and looks up the pool's price 60 minutes later in CoinGecko 5-minute OHLCV. An alert followed by a fall of 10% or more is a hit; an alert without one is a false alarm; a fall of 10% or more with no alert is a miss. These rules were fixed in code before any outcome was seen.

## How CoinGecko API is used
CoinGecko data drives the mark value, the explanation of the gap, the pool watch and the grading. Endpoints (Pro: `https://pro-api.coingecko.com/api/v3/onchain`, header `x-cg-pro-api-key`; keyless: `https://api.geckoterminal.com/api/v2`), each checked against docs.coingecko.com and a live call on 10 December 2026:

| Endpoint | Used for | Batch |
|---|---|---|
| `/simple/networks/solana/token_price/{addresses}` | Mark value of every holding, and USDC | 50 keyed, 30 keyless |
| `/networks/solana/tokens/multi/{addresses}?include=top_pools&include_composition=true` | Deepest pool, reserve, buys and sells, pool balances for the estimate, graduation status (`launchpad_details`) | 50 keyed, 30 keyless |
| `/networks/solana/pools/{pool}/liquidity_events?kind=remove` | Liquidity removed in the last 24h (Analyst plan; PumpSwap and Meteora DAMM v2 pools only) | one per pool |
| `/pools/megafilter?networks=solana&dexes=pumpswap&sort=pool_created_at_desc` | Picking recently graduated pools to watch (Analyst plan; keyless falls back to `/networks/solana/new_pools`) | once |
| `/networks/solana/pools/{pool}` | Watched pool's reserve, buys and sells | one per pool |
| `/networks/solana/pools/{pool}/ohlcv/minute?aggregate=5` | Grading: what the price did after each observation | one per pool |

If the key is refused, exitcheck switches to keyless GeckoTerminal for the rest of the run and says so. The key is sent only to the Pro host and never appears in a URL or a saved file. Every link on a report opens without a key (GeckoTerminal public API and pages, Jupiter, Solscan).

Data provided by [CoinGecko](https://www.coingecko.com/en/api).

## How Solana is used
- `getTokenAccountsByOwner` for both the SPL Token and Token-2022 programs: every balance, and whether the account is frozen.
- `getMultipleAccounts` on the mints: Token-2022 transfer fee (the schedule for the current epoch from `getEpochInfo`, rounded up and capped at `maximumFee`, as the token program does) and transfer hooks.
- Jupiter builds the real sell transaction for your wallet, unsigned. `simulateTransaction` (`sigVerify: false`, `replaceRecentBlockhash: true`) runs it against current chain state. Failures are decoded by the failing program: System, Token, Token-2022 and Jupiter error codes (from Jupiter's published list), or the unknown program's own message, and sorted into wallet-side (no SOL for fees, balance changed), token-side (frozen account, transfer hook) or route-side (slippage).

No private key, no signing, nothing is sent.

## Live results
RESULTS_PLACEHOLDER

## Limits
- Read-only: it cannot tell you a sale will land, only that it would have cleared at the moment of simulation.
- Wallets with balances that change every second (trading bots) can fail simulation because the balance moved between reading and simulating; that shows as UNKNOWN with the reason.
- The gap breakdown compares two Jupiter quotes taken seconds apart, so a fast market adds noise. Jupiter's own `priceImpactPct` is not used: on 10 December 2026 it read 0 for a sale that moved the price 17.5%. A Token-2022 transfer fee is reported beside the quote, never subtracted from it, because whether a route already nets the fee was not verified for every DEX.
- Liquidity removals are only known for PumpSwap and Meteora DAMM v2 pools, and only with an Analyst key; elsewhere they show as unknown, not as zero.
- The reserve estimate is used only when there is no quote, only for full-range constant-product pools, and is labelled as an estimate before pool fees.
- Holdings CoinGecko does not price are counted but not checked. Public RPC nodes rate-limit; set `SOLANA_RPC_URL` for a private node.
- Grading uses one horizon (60 minutes) and one threshold (10% fall). A small sample proves little.
