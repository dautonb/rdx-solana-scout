# Rug-Scout: a Solana rug-risk agent grounded in CoinGecko onchain data

Paste a Solana token mint. Rug-Scout pulls the token's security facts, holder spread and pools from the CoinGecko onchain API, scores eight rug signals, and writes a short due-diligence memo in which **every number links to the GeckoTerminal page it came from**. It also scouts the newest Solana pools on its own, posts a twice-daily Telegram brief, and sells single scans for **0.02 USDC paid on Solana**, verified on-chain.

Built for the long tail: the thousands of fresh Solana tokens with no CEX listing, no audit and no track record, where a buyer has minutes to decide.

> **Built during Long Tail (CoinGecko API × Solana), 1–15 December 2026.** All code in this repository was written from scratch during the hackathon. AI tools assisted (as the rules allow); the team named in the submission owns and maintains it.

## Try it as a judge (2 minutes)

Judge Mode is **on by default**: every scan is free, no wallet needed.

```bash
git clone <this repo> && cd rug-scout
python -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env          # put your CoinGecko key in COINGECKO_API_KEY
set -a && . ./.env && set +a
uvicorn api.index:app --port 8000
```

Open http://localhost:8000, then:

1. Click **Scout new pools**: Rug-Scout lists the newest Solana pools, scored, riskiest first.
2. Open one: each of the eight checks shows its value, its points and a **source** link.
3. Compare with **USDC**: its mint and freeze authority are shown as issuer context, not as rug risk (see *Grounding rules*).

Or from the terminal:

```bash
curl "http://localhost:8000/v1/scan?token=DezXAZ8z7PnrnRJjz3wXBoRgixCa6xjnB7YaB1pPB263"
```

## What it does

| | |
|---|---|
| **Scan** | `GET /v1/scan?token=<mint>`: eight checks, a 0–100 score, a tier, a memo, the deepest pool, and the current Solana priority-fee level for that pool. |
| **Scout** | `GET /v1/new-pools?limit=5`: newest Solana pools (megafilter, falling back to `new_pools`), quote assets skipped, each base token scanned, riskiest first. |
| **Brief** | A GitHub Actions cron runs `scripts/brief.py` twice a day and posts the scouted tokens to Telegram, each with its top reasons and a GeckoTerminal link. Tokens already reported in the last 48 h are skipped. |
| **Pay** | Without Judge Mode, a scan costs 0.02 USDC on Solana: the API answers `402` with payment instructions, the buyer pays (the web page does it with Phantom), then retries with the transaction signature. |

## Track record: does the score predict rugs?

A score is only worth something if it predicts what happens next. Every hour, `.github/workflows/track.yml`:

1. scores the 10 newest Solana tokens from CoinGecko (megafilter, else `new_pools`) and records score, tier, liquidity and price;
2. looks again at every token first scored 24 hours earlier (`/tokens/{address}/pools`) and records the change;
3. counts, per tier, how many tokens were **rugged**: total liquidity or price down 90% or more;
4. commits the data to the **`track-record` branch** (`track/observations.jsonl`, `track/outcomes.jsonl`, `track/summary.json`).

The files are append-only and every hourly commit is in the branch history, so anyone can audit the numbers. The web page shows the summary (`GET /v1/track-record`) with the sample size next to every rate; tiers with fewer than 10 follow-ups are marked as a small sample. On Vercel the summary URL is derived from the repository automatically; elsewhere set `TRACK_RECORD_URL`.

Setup: add the `COINGECKO_API_KEY` repository secret, then run *Rug-Scout track record* once from the Actions tab. The `track-record` branch is created on the first run; `vercel.json` stops Vercel from deploying it.

## Scoring

Each check adds points only when CoinGecko data shows the risk. The score is the sum, capped at 100.

| Check | Risk when | Points | CoinGecko source |
|---|---|---:|---|
| Honeypot | `is_honeypot` is true | 40 | token info |
| Mint authority | still enabled | 35 | token info |
| Freeze authority | still enabled | 25 | token info |
| Creator wallet | still holds over 10% of supply | 25 | token info `developer_holding_percentage` |
| Holder concentration | top 10 holders own over 60% | 20 | token info `holders.distribution_percentage` |
| Thin liquidity | under $20k across all pools | 15 | token pools `reserve_in_usd` |
| Young pool | oldest pool under 48 h old | 10 | token pools `pool_created_at` |
| Volume anomaly | 24 h volume over 30× the top pool's liquidity | 10 | token pools `volume_usd.h24` |
| *Liquidity lock* | under 50% of the top pool's liquidity locked or burned | 25 | pool data, **only when CoinGecko reports it** (it does not for Solana pools today, so the check is left out rather than shown as missing) |

Context, never scored: when all pools together traded under $1,000 in 24 h, the scan says the token is barely traded (with the top pool's unique traders). A dead token is not a rug signal, but it is not "safe" either.

On Solana, CoinGecko currently reports `is_honeypot` as `unknown`, so the honeypot check usually shows *no data*; the freeze-authority check covers the main way a Solana token blocks selling.

Tiers: **0–30 low**, **31–60 caution**, **61+ high**. Thresholds are heuristics, kept in one place (`rugscout/scoring.py`) so they are easy to tune.

### Grounding rules

- **No data is never "safe".** A check CoinGecko has no data for is shown as *no data* and scores 0; a low score with three or more such checks is reported as **unverified**, not low risk. Responses carry `coverage` (checks with data) and `data_errors` (calls that failed).
- **Every figure has a source link**, to the token or pool page on GeckoTerminal (CoinGecko's onchain explorer).
- **Issuer-controlled assets are context, not rug risk.** When CoinGecko marks a token as verified *and* lists it in a stablecoin or tokenized-asset category, live mint and freeze authority are shown as `info` with 0 points (USDC, tokenized stocks and treasuries keep these by design).
- The memo is generated from the flags, not written by a language model, so it cannot state anything the data does not.

## CoinGecko endpoints used

All under `https://pro-api.coingecko.com/api/v3` with the `x-cg-pro-api-key` header (a Demo key works with `COINGECKO_BASE_URL=https://api.coingecko.com/api/v3`).

| Endpoint | Used for | Plan |
|---|---|---|
| `/onchain/networks/solana/tokens/{address}/info` | mint/freeze authority, honeypot, holders, creator holding, verification, categories | Demo+ |
| `/onchain/networks/solana/tokens/{address}/pools` | liquidity, volume, traders, pool age, top pool (first 20 pools) | Demo+ |
| `/onchain/networks/solana/tokens/{address}/top_holders` | top-holder list shown with a scan (not scored) | Analyst+ |
| `/onchain/pools/megafilter` | newest Solana pools for the scout | Analyst+ |
| `/onchain/networks/solana/new_pools` | fallback for the scout | Demo+ |

Scans are cached for 5 minutes per instance to spare the rate limit.

## Solana integration

- **Paid scans in SPL-USDC, verified on-chain.** The server reads the transaction with `getTransaction` and accepts it only if it succeeded, is at most 15 minutes old, raised the receiver's USDC balance by at least the price (`postTokenBalances − preTokenBalances`, mint `EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v`), and carries the memo `rugscout:<token>`. The memo binds a payment to one token, so a payment for token A cannot unlock token B.
- **One payment, one scan.** The signature is claimed with `SET NX` in Upstash Redis (in memory without it). If the scan then fails on our side, the claim is released and the same payment can be retried.
- **Priority-fee context.** Each scan includes the current fee level for the token's deepest pool from `getRecentPrioritizationFees` (p50/p75 in micro-lamports per compute unit), with plain advice on whether to raise the priority fee before swapping.
- **Phantom checkout on the page.** The page builds one transaction: create the receiver's USDC account if needed (idempotent), `transferChecked` the price, add the memo. The recent blockhash comes from the server, so a keyed RPC URL never reaches the browser.

### Paying from any client

```text
GET /v1/scan?token=<mint>
→ 402 {"error":"payment_required","payment":{"mint":"EPjF…","amount_atomic":"20000","receiver":"<wallet>","memo":"rugscout:<mint>", …}}

Send amount_atomic USDC (6 decimals) to receiver, with the memo, from any Solana wallet.

GET /v1/scan?token=<mint>   with header   X-Payment-Signature: <transaction signature>
→ 200 {… "access":{"mode":"paid","payment":{"verified":true,"explorer":"https://solscan.io/tx/…"}}}
```

While the transaction is not visible yet, the API answers `402` with `"retryable": true`: retry every couple of seconds.

## API

| Route | Access | Notes |
|---|---|---|
| `GET /` | free | the web page |
| `GET /health` | free | version, Judge Mode, payment config (no secrets) |
| `GET /v1/scan?token=&congestion=1` | paid or Judge Mode | `congestion=0` skips the priority-fee lookup |
| `GET /v1/new-pools?limit=5` | paid or Judge Mode | `limit` 1–10; memo `rugscout:new-pools` |
| `GET /v1/pay/info?token=` | free | payment instructions + a recent blockhash (`resource=new-pools` for the scout) |
| `GET /v1/congestion?pool=` | free | priority-fee level, optionally scoped to a pool account |
| `GET /v1/track-record` | free | hourly track-record summary |

Errors are JSON `{"error", "message"}`: `422` bad input, `404` token unknown to CoinGecko, `402` payment required, `429` Judge Mode rate limit, `502`/`503` upstream unavailable (`"retryable": true`).

## Deploy

**Vercel**: import the repo; `vercel.json` routes everything to `api/index.py` (an ASGI app). Set the environment variables below in the project settings.

**Telegram brief**: create a bot with @BotFather, add it to your channel, then set the repository secrets `COINGECKO_API_KEY`, `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID` and, for de-duplication across runs, `UPSTASH_REDIS_REST_URL` / `UPSTASH_REDIS_REST_TOKEN`. Run it once by hand from the Actions tab, or locally with `python scripts/brief.py --dry-run`.

| Variable | Default | |
|---|---|---|
| `COINGECKO_API_KEY` | – | required |
| `COINGECKO_BASE_URL` | pro host | Demo keys: `https://api.coingecko.com/api/v3` |
| `SOLANA_RPC_URL` | public mainnet RPC | use a keyed RPC in production |
| `JUDGE_MODE` | `1` | `0` to require payment |
| `JUDGE_TOKEN` | – | with `JUDGE_MODE=0`, header `X-Judge-Token` still gets free access |
| `RECEIVER_WALLET` | – | your wallet's public address; enables paid mode |
| `PRICE_USDC` | `0.02` | |
| `UPSTASH_REDIS_REST_URL` / `_TOKEN` | – | single-use payments across instances; brief de-duplication |
| `TELEGRAM_BOT_TOKEN` / `TELEGRAM_CHAT_ID` | – | brief |
| `BRIEF_MAX_POOLS` | `8` | |
| `TRACK_RECORD_URL` | derived on Vercel | `summary.json` on the `track-record` branch |

## Security notes

- No keys in the repository: everything comes from environment variables; `.env` is git-ignored.
- Token and pool addresses are checked as base58 before they reach any URL path.
- Outbound HTTP does not follow redirects. Error responses are generic; details go to the server log only.
- A request carrying `X-Payment-Signature` is always treated as paid, even in Judge Mode, so a bad payment is never silently accepted.
- Judge Mode is rate-limited per client (30 requests a minute per instance).
- The page renders all token data as text (token names are attacker-controlled) and only links to GeckoTerminal, CoinGecko and Solscan.

## Tests

```bash
pip install -r requirements-dev.txt
python -m pytest -q
```

The tests use fixtures shaped like the documented CoinGecko and Solana RPC responses and drive the HTTP layer through real ASGI calls. They make no network calls; live behaviour must be checked against the real APIs before the demo.

## Project layout

```
api/index.py            Vercel entry point
rugscout/coingecko.py   CoinGecko onchain client and parsers
rugscout/scoring.py     the eight checks, tiers and memo
rugscout/solana_pay.py  on-chain USDC payment verification
rugscout/congestion.py  priority-fee levels
rugscout/claims.py      single-use claims (Upstash Redis REST or memory)
rugscout/service.py     orchestration used by the API and the brief
rugscout/app.py         HTTP layer (Starlette)
rugscout/brief.py       Telegram brief logic; scripts/brief.py runs it
rugscout/track.py       track record: observe, follow up, summarize; scripts/track.py runs it
rugscout/static/        the web page
```

## Attribution

Data provided by [CoinGecko](https://www.coingecko.com/en/api). Rug-Scout is a risk screen, not financial advice: a low score means none of these eight checks found a problem in the data available, not that a token is safe.
