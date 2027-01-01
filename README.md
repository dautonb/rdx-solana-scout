# Rug-Scout: check a Solana token before you buy it

Rug-Scout is an AI agent that scores Solana tokens for rug-pull risk from CoinGecko onchain data. Every number links to the GeckoTerminal page it came from. It watches new pools every 6 hours, alerts on Telegram when liquidity is pulled, sells a paid Deep scan for **0.02 USDC on Solana** (or via x402 on Solana or Base), and works as a **remote MCP server** that any AI agent can call.

| | |
|---|---|
| **Live app** | https://rug-scout.rdxdata.xyz |
| **Demo video (3 min)** | [VIDEO_URL](https://youtu.be/badsmYUz-ho) |
| **MCP endpoint** | `https://rug-scout.rdxdata.xyz/mcp` (see [Remote MCP endpoint](#remote-mcp-endpoint)) |
| **Telegram bot** | [@rug_scout_bot](https://t.me/rug_scout_bot) |
| **Track AI Agents** | Long Tail: a CoinGecko API Hackathon on Solana |

> **Built during Long Tail, 1–15 December 2026.** Everything in this repository was written from scratch during the hackathon, starting 1 December: there is no earlier project. AI tools assisted (as the rules allow); the person named in the submission owns and maintains it.

## Screenshots

| | |
|---|---|
| ![Home page with the live ticker of the agent's latest calls](docs/screenshots/home.png) | ![A free scan: score, nine checks with source links, holders, price chart](docs/screenshots/scan.png) |
| Home: the agent's latest calls and rug alerts run along the top | Free scan: every check links to its GeckoTerminal source |
| ![A paid Deep scan with the on-chain receipt and the creator flagged among sellers](docs/screenshots/deep-scan.png) | ![An AI agent using Rug-Scout through MCP](docs/screenshots/agent.png) |
| Deep scan, paid in USDC on Solana: who is selling, top sellers, every pool | An AI agent calling Rug-Scout's MCP tools |

## What it does

| | |
|---|---|
| **Scan** (free) | `GET /v1/scan?token=<mint>`: nine checks, a 0–100 score, a tier, a memo, holder distribution, a price chart, the deepest pool, and the current Solana priority-fee level for that pool. |
| **Deep scan** (0.02 USDC) | `GET /v1/deep-scan?token=<mint>`: the scan plus **who is selling right now** (buy/sell pressure and the top sellers in the top pool's recent trades, creator wallet flagged) and **every pool** with its liquidity, volume and age. On a paid CoinGecko plan it also lists the top 10 holder wallets. |
| **Scout** | `GET /v1/new-pools?limit=5`: newest Solana pools (megafilter, falling back to `new_pools`), quote assets skipped, each base token scanned, riskiest first. |
| **Brief** | A GitHub Actions cron runs `scripts/brief.py` twice a day and posts the scouted tokens to Telegram, each with its top reasons and a GeckoTerminal link. Tokens already reported in the last 48 h are skipped. |
| **Wallet** | **Connect wallet** (Phantom, Solflare or Backpack) lists the wallet's SPL tokens with CoinGecko names and USD values, each with a one-click rug scan: a check of what you already hold. |
| **Pay** | Without Judge Mode, a Deep scan costs 0.02 USDC on Solana: the API answers `402` with payment instructions, the buyer pays (the page's **Deep scan** button does it with the connected wallet), then retries with the transaction signature. Judge Mode never makes Deep scan free. |

## How CoinGecko API is used

CoinGecko's onchain (GeckoTerminal) API is the source of every risk signal. Rug-Scout reads a token's security facts, holders, pools, trades and candles, scores them, and links each figure back to its page. The page shows CoinGecko attribution next to each data set, as the attribution guide asks.

Built to run on a **Demo key**: `COINGECKO_BASE_URL=https://api.coingecko.com/api/v3` with the `x-cg-demo-api-key` header. On the pro host (`https://pro-api.coingecko.com/api/v3`, the default) it sends `x-cg-pro-api-key` and also uses the two Analyst endpoints below; on a Demo key it skips them without calling.

| Endpoint | Used for | Plan |
|---|---|---|
| `/onchain/networks/solana/tokens/{address}/info` | mint/freeze authority, honeypot, holders, creator holding, verification, categories | Demo+ |
| `/onchain/networks/solana/tokens/{address}/pools` | liquidity, volume, traders, pool age, top pool (first 20 pools) | Demo+ |
| `/onchain/networks/solana/tokens/{address}/top_holders` | top-holder list shown with a scan (not scored) | Analyst+ |
| `/onchain/pools/megafilter` | newest Solana pools for the scout | Analyst+ |
| `/onchain/networks/solana/new_pools` | fallback for the scout | Demo+ |
| `/onchain/networks/solana/pools/{pool}/trades` | the sell test (honeypot), creator-wallet sales, Deep scan sell pressure and top sellers | Demo+ |
| `/onchain/networks/solana/pools/{pool}/ohlcv/{timeframe}` | price and volume chart (7 days of 4h candles, or 24h of 15m candles for young pools) | Demo+ |
| `/onchain/networks/solana/tokens/multi/{addresses}` | names and USD prices of a connected wallet's tokens | Demo+ |

Scans are cached for 5 minutes per instance to spare the rate limit.

## How Solana is used

Solana is where the tokens live and where Rug-Scout gets paid.

- **Paid scans in SPL-USDC, verified on-chain.** The server reads the transaction with `getTransaction` and accepts it only if it succeeded, is at most 15 minutes old, raised the receiver's USDC balance by at least the price (`postTokenBalances − preTokenBalances`, mint `EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v`), and carries the memo `rugscout:<token>`. The memo binds a payment to one token, so a payment for token A cannot unlock token B.
- **One payment, one scan.** The signature is claimed with `SET NX` in Upstash Redis (in memory without it). If the scan then fails on our side, the claim is released and the same payment can be retried.
- **Priority-fee context.** Each scan includes the current fee level for the token's deepest pool from `getRecentPrioritizationFees` (p50/p75 in micro-lamports per compute unit), what a ~200k-compute-unit swap would pay at p75 in SOL, the 5,000-lamport base fee, and plain advice on whether to raise the priority fee before swapping.
- **Wallet holdings.** A connected wallet's token accounts are read with `getTokenAccountsByOwner` for the SPL Token and Token-2022 programs, so users can scan what they hold.
- **Wallet checkout on the page.** The page builds one transaction: create the receiver's USDC account if needed (idempotent), `transferChecked` the price, add the memo. The recent blockhash comes from the server, so a keyed RPC URL never reaches the browser.

- **x402 on Solana.** Agents can pay for a Deep scan with an x402 v2 payment in USDC on Solana (or Base), settled by the Coinbase CDP facilitator; see [x402](#x402-any-agent-can-pay-on-solana-or-base).
- **Agent wallet.** The local MCP server signs its own USDC `transferChecked` + memo transaction (pure Python Ed25519, no SDK) and pays within a budget.

### Paying from any client

```text
GET /v1/deep-scan?token=<mint>
→ 402 {"error":"payment_required","payment":{"mint":"EPjF…","amount_atomic":"20000","receiver":"<wallet>","memo":"rugscout:<mint>", …}}

Send amount_atomic USDC (6 decimals) to receiver, with the memo, from any Solana wallet.

GET /v1/deep-scan?token=<mint>   with header   X-Payment-Signature: <transaction signature>
→ 200 {… "access":{"mode":"paid","payment":{"verified":true,"explorer":"https://solscan.io/tx/…"}}}
```

While the transaction is not visible yet, the API answers `402` with `"retryable": true`: retry every couple of seconds.

## Run it yourself (setup)

**Scan** is free for everyone, no wallet needed. **Deep scan** always costs 0.02 USDC on Solana (Judge Mode does not unlock it); to try it, connect a wallet holding a little USDC, or ask us for a judge token (see `JUDGE_TOKEN`).

```bash
git clone https://github.com/dautonb/rdx-solana-scout && cd rdx-solana-scout
python -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env          # put your CoinGecko key in COINGECKO_API_KEY
set -a && . ./.env && set +a          # Windows PowerShell: $env:COINGECKO_API_KEY="..."
uvicorn api.index:app --port 8000
```

Everything else is optional and listed in `.env.example`: payments (`RECEIVER_WALLET`, CDP keys for x402), Upstash Redis, Telegram. Without them the free scan, chart and MCP `scan_token` still work.

Open http://localhost:8000, then:

1. Click **Scout new pools**: Rug-Scout lists the newest Solana pools, scored, riskiest first.
2. Open one: each check shows its value, its points and a **source** link.
3. Compare with **USDC**: its mint and freeze authority are shown as issuer context, not as rug risk (see *Grounding rules*).

Or from the terminal:

```bash
curl "http://localhost:8000/v1/scan?token=DezXAZ8z7PnrnRJjz3wXBoRgixCa6xjnB7YaB1pPB263"
```

## Track record: does the score predict rugs?

A score is only worth something if it predicts what happens next. Every 6 hours (every hour during December 2026), `.github/workflows/track.yml`:

1. scores the 10 newest Solana tokens from CoinGecko (megafilter, else `new_pools`) and records score, tier, liquidity and price;
2. looks again at every token first scored at least 24 hours earlier (`/tokens/{address}/pools`) and records the change;
3. counts, per tier, how many tokens were **rugged**: total liquidity or price down 90% or more;
4. commits the data to the **`track-record` branch** (`track/observations.jsonl`, `track/outcomes.jsonl`, `track/summary.json`).

The files are append-only and every run's commit is in the branch history, so anyone can audit the numbers. The web page shows the summary (`GET /v1/track-record`) with the sample size next to every rate; tiers with fewer than 10 follow-ups are marked as a small sample. On Vercel the summary URL is derived from the repository automatically; elsewhere set `TRACK_RECORD_URL`.

Setup: add the `COINGECKO_API_KEY` repository secret, then run *Rug-Scout track record* once from the Actions tab (its `new_tokens` input scores up to 25 tokens in one run). Until the first 24-hour checks come in, the page says the data is still being collected; it never shows sample numbers. The `track-record` branch is created on the first run; `vercel.json` stops Vercel from deploying it.

## Live rug watch

Inside the same run, the newest tokens scored in the last 24 hours (with at least $1,000 of liquidity; 10 per run on the Demo key, set by `TRACK_MAX_WATCH`) are checked again. When its liquidity has fallen 50% or more since Rug-Scout first saw it, the tracker:

- posts **🚨 Rug in progress** to the Telegram channel (repository secrets `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID`), with the drop, the hours since detection and the score it had at detection;
- appends the alert, with its timestamp, to `track/alerts.jsonl` on the `track-record` branch, so anyone can check that the alert came before the token was fully drained;
- shows it on the page under *Rug-in-progress alerts*.

Each token is alerted once. Scans also read the top pool's recent trades: a creator wallet dumping into the pool is a scored risk (see *Scoring*).

## Telegram: personal rug alerts

Every scan result has **🔔 Alert me on Telegram**. It opens the Rug-Scout bot with the token pre-filled; from then on, for 7 days, the bot messages that user when:

- the token's liquidity falls **50% or more** since they started watching (the watch then ends), or
- the **creator wallet sells $1,000+** into the top pool after they started watching.

The header's **Telegram alerts** button opens the bot; with a wallet connected it offers **Watch every token in my wallet**, which watches the wallet's largest priced holdings in one tap. The bot also answers `/scan <mint>` (free scan), `/watch <mint>`, `/watchwallet <wallet>`, `/unwatch <mint>` and `/list` (up to 10 watches per user). Watches are stored in Upstash Redis and checked by the same run (every 6 hours), alongside the public *Rug in progress* channel alerts.

Setup (once): create a bot with @BotFather, then

```bash
python scripts/telegram_setup.py https://<your-app>.vercel.app   # asks for the bot token, creates the webhook secret
```

and set `TELEGRAM_BOT_TOKEN`, `TELEGRAM_WEBHOOK_SECRET`, `TELEGRAM_BOT_USERNAME`, `UPSTASH_REDIS_REST_URL` and `UPSTASH_REDIS_REST_TOKEN` on Vercel and as repository secrets. The webhook rejects calls without the secret header Telegram sends.

## x402: any agent can pay, on Solana or Base

`/v1/deep-scan` speaks **x402 v2**, settled by the **Coinbase CDP facilitator**. Without payment it answers `402` with a base64 `PAYMENT-REQUIRED` header (the same object is in the body under `x402`) offering:

| Network | Asset | Notes |
|---|---|---|
| Solana mainnet (`solana:5eykt4UsFv8P8NJdTREpY1vzqKqZKvdp`) | USDC | `extra.feePayer` from the facilitator (the payer needs no SOL); `extra.memo` = `rugscout:<token>`, so a payment only unlocks that token |
| Base (`eip155:8453`) | USDC `0x833589fCD6eDb6E08f4c7C32D4f71b54bdA02913` | EIP-3009 transfer authorization |

An x402 client picks one, signs, and retries with `PAYMENT-SIGNATURE`. The server checks the choice against its own requirements, calls the facilitator's `/verify`, runs the Deep scan, then calls `/settle`, and answers `200` with a `PAYMENT-RESPONSE` header. The scan runs before settlement, so a failed scan never charges anyone. The older memo flow (used by the web page's wallet button and the bundled MCP server) keeps working beside it.

Setup: create a CDP **Secret API Key** (Ed25519) at portal.cdp.coinbase.com and set on Vercel:

| Variable | |
|---|---|
| `CDP_API_KEY_ID`, `CDP_API_KEY_SECRET` | authenticate to the facilitator (JWT per call) |
| `RECEIVER_WALLET` | Solana address that receives USDC (needs a USDC account) |
| `X402_EVM_PAY_TO` | Base address that receives USDC |
| `X402_NETWORKS` | default `solana,base` |
| `X402_FACILITATOR_URL` | default `https://api.cdp.coinbase.com/platform/v2/x402` |
| `X402_BASE_USDC_NAME` / `_VERSION` | EIP-712 domain of Base USDC, default `USD Coin` / `2` |

Check what is offered: `curl -si "https://<app>/v1/deep-scan?token=<mint>" | grep -i payment-required | cut -d' ' -f2 | base64 -d`.

## Remote MCP endpoint

Any MCP client can use Rug-Scout by URL, nothing to install:

```bash
claude mcp add --transport http rug-scout https://<your-app>.vercel.app/mcp
```

It is a stateless Streamable HTTP endpoint (`POST /mcp`, JSON responses), so it runs on serverless hosting. Tools:

| Tool | |
|---|---|
| `scan_token(token)` | free scan: score, tier, each risk with its CoinGecko source link |
| `deep_scan_token(token, payment?)` | without `payment`: the x402 options (USDC on Solana or Base) and the Solana memo option. With `payment` = a base64 x402 `PAYMENT-SIGNATURE` value or a Solana transaction signature: the Deep scan |
| `scout_new_pools(limit?)` | newest Solana pools, riskiest first (free in Judge Mode) |
| `track_record()` | how past calls turned out, and live rug alerts |
| `solana_priority_fee(pool?)` | current priority-fee level and what a swap would pay in SOL |

The server holds no wallet: the calling agent pays with its own x402 client. The endpoint was tested with the official MCP Python SDK client (initialize, tools/list, tools/call).

## For AI agents: local MCP server that pays for you

`python -m rugscout.mcp_server` exposes Rug-Scout to Claude and any MCP client:

| Tool | |
|---|---|
| `scan_token(token)` | free: score, tier, each risk with its CoinGecko source link |
| `deep_scan_token(token, payment_signature?)` | paid: plus who is selling, top sellers, every pool |
| `scout_new_pools(limit?, payment_signature?)` | newest Solana pools, riskiest first |
| `track_record()` | how past calls turned out, and live alerts |
| `spending()` | payer wallet, USDC spent, budget, payments with explorer links |

When the API answers `402`, the server can **pay 0.02 USDC on Solana from its own wallet and retry**: agent pays agent, per call. It signs the USDC `transferChecked` + memo transaction itself (pure Python + `cryptography`, no Solana SDK), and refuses to pay unless the asset is USDC, the memo is a Rug-Scout memo, the price is under `RUGSCOUT_MAX_PRICE_USDC` and the session stays within `RUGSCOUT_BUDGET_USDC`. Without a key it returns the payment instructions instead.

```bash
pip install -r requirements-mcp.txt
RUGSCOUT_API_URL=https://<your-app>.vercel.app python -m rugscout.mcp_server --check
claude mcp add rug-scout \
  -e RUGSCOUT_API_URL=https://<your-app>.vercel.app \
  -e RUGSCOUT_PAYER_KEY=/path/to/agent-wallet.json \
  -e PYTHONPATH=/path/to/rug-scout \
  -- python -m rugscout.mcp_server
```

Use a **dedicated wallet** holding a few USDC and a little SOL for fees. The key stays on your machine and is only used to sign USDC payments to the API's receiver.

## Scoring

Each check adds points only when CoinGecko data shows the risk. The score is the sum, capped at 100.

| Check | Risk when | Points | CoinGecko source |
|---|---|---:|---|
| Honeypot / sell test | CoinGecko flags `is_honeypot`, or, when it says `unknown` (usual on Solana), the top pool's recent trades show 8+ buys and no sells | 40 | token info; pool trades |
| Mint authority | still enabled | 35 | token info |
| Freeze authority | still enabled | 25 | token info |
| Creator wallet | still holds over 10% of supply | 25 | token info `developer_holding_percentage` |
| Creator selling | the creator wallet (`developer_address`) sold $1,000+ or 3+ times in the top pool's recent trades | 30 | pool trades `tx_from_address`, `from_token_address`, `volume_in_usd` |
| Holder concentration | top 10 holders own over 60% | 20 | token info `holders.distribution_percentage` |
| Thin liquidity | under $20k across all pools | 15 | token pools `reserve_in_usd` |
| Young pool | oldest pool under 48 h old | 10 | token pools `pool_created_at` |
| Volume anomaly | 24 h volume over 30× the top pool's liquidity | 10 | token pools `volume_usd.h24` |
| *Liquidity lock* | under 50% of the top pool's liquidity locked or burned | 25 | pool data, **only when CoinGecko reports it** (it does not for Solana pools today, so the check is left out rather than shown as missing) |

Context, never scored: when all pools together traded under $1,000 in 24 h, the scan says the token is barely traded (with the top pool's unique traders). A dead token is not a rug signal, but it is not "safe" either.

On Solana, CoinGecko usually reports `is_honeypot` as `unknown`, so Rug-Scout runs a **sell test** on the top pool's recent trades instead: 3+ distinct wallets selling passes, 8+ buys with no sell at all is flagged as a possible honeypot, and anything in between is reported as too few trades to tell. A live freeze authority (checked separately) is the other common way a Solana token blocks selling.

Tiers: **0–30 low**, **31–60 caution**, **61+ high**. Thresholds are heuristics, kept in one place (`rugscout/scoring.py`) so they are easy to tune.

### Grounding rules

- **No data is never "safe".** A check CoinGecko has no data for is shown as *no data* and scores 0; a low score with three or more such checks is reported as **unverified**, not low risk. Responses carry `coverage` (checks with data) and `data_errors` (calls that failed).
- **Every figure has a source link**, to the token or pool page on GeckoTerminal (CoinGecko's onchain explorer).
- **Issuer-controlled assets are context, not rug risk.** When CoinGecko marks a token as verified *and* lists it in a stablecoin or tokenized-asset category, live mint and freeze authority are shown as `info` with 0 points (USDC, tokenized stocks and treasuries keep these by design).
- The memo is generated from the flags, not written by a language model, so it cannot state anything the data does not.

## API

| Route | Access | Notes |
|---|---|---|
| `GET /` | free | the web page |
| `GET /health` | free | version, Judge Mode, payment config (no secrets) |
| `GET /v1/scan?token=&congestion=1` | free (30/min per client) | `congestion=0` skips the priority-fee lookup |
| `GET /v1/deep-scan?token=` | paid (or `X-Judge-Token`) | sell pressure, top sellers, every pool |
| `GET /v1/new-pools?limit=5` | free in Judge Mode, else paid | `limit` 1–10; memo `rugscout:new-pools` |
| `GET /v1/pay/info?token=` | free | payment instructions + a recent blockhash (`resource=new-pools` for the scout) |
| `GET /v1/congestion?pool=` | free | priority-fee level, optionally scoped to a pool account |
| `GET /v1/track-record` | free | track-record summary |
| `POST /mcp` | free (Deep scan paid) | remote MCP endpoint |
| `GET /v1/chart?pool=&token=` | free | price and volume candles for the chart |
| `GET /v1/wallet?owner=` | free | a wallet's USDC balance and SPL tokens (Solana RPC `getTokenAccountsByOwner`, both token programs), named and valued with CoinGecko |

Errors are JSON `{"error", "message"}`: `422` bad input, `404` token unknown to CoinGecko, `402` payment required, `429` rate limit on free routes, `502`/`503` upstream unavailable (`"retryable": true`).

## Deploy

**Vercel**: import the repo; `vercel.json` routes everything to `api/index.py` (an ASGI app). Set the environment variables below in the project settings.

**Telegram brief**: create a bot with @BotFather, add it to your channel, then set the repository secrets `COINGECKO_API_KEY`, `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID` and, for de-duplication across runs, `UPSTASH_REDIS_REST_URL` / `UPSTASH_REDIS_REST_TOKEN`. Run it once by hand from the Actions tab, or locally with `python scripts/brief.py --dry-run`.

| Variable | Default | |
|---|---|---|
| `COINGECKO_API_KEY` | – | required |
| `COINGECKO_BASE_URL` | pro host | Demo keys: `https://api.coingecko.com/api/v3`. For GitHub Actions, add it as a repository **variable**, not a secret |
| `CG_MAX_CALLS_PER_MIN` | `0` (off); `25` in GitHub Actions | spaces out CoinGecko calls. Leave it off on Vercel, where requests must finish in 30 s |
| `TRACK_EVERY_HOURS` | `6` | hours between tracker runs; earlier calls exit without using credits |
| `TRACK_MAX_WATCH` | `150`; `10` in GitHub Actions | tokens re-checked for the live rug watch per run |
| `SOLANA_RPC_URL` | public mainnet RPC | use a keyed RPC in production |
| `JUDGE_MODE` | `1` | makes *Scout new pools* free; `0` to charge for it. Never unlocks Deep scan |
| `JUDGE_TOKEN` | – | a secret you can hand to judges: header `X-Judge-Token` gets free access to paid routes, Deep scan included |
| `RECEIVER_WALLET` | – | your wallet's public address; enables paid mode |
| `PRICE_USDC` | `0.02` | |
| `UPSTASH_REDIS_REST_URL` / `_TOKEN` | – | single-use payments across instances; brief de-duplication |
| `TELEGRAM_BOT_TOKEN` / `TELEGRAM_CHAT_ID` | – | brief |
| `BRIEF_MAX_POOLS` | `8` | |
| `TRACK_RECORD_URL` | derived on Vercel | `summary.json` on the `track-record` branch |
| `REPO_URL` | derived on Vercel | GitHub link in the page footer |
| `TELEGRAM_BOT_USERNAME` | – | shows **Alert me on Telegram** on scan results |
| `TELEGRAM_WEBHOOK_SECRET` | – | required for the bot webhook (`/v1/telegram/webhook`) |

## Security notes

- No keys in the repository: everything comes from environment variables; `.env` is git-ignored.
- Token and pool addresses are checked as base58 before they reach any URL path.
- Outbound HTTP does not follow redirects. Error responses are generic; details go to the server log only.
- A request carrying `X-Payment-Signature` is always treated as paid, even in Judge Mode, so a bad payment is never silently accepted.
- Free routes are rate-limited per client (30 requests a minute per instance).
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
rugscout/scoring.py     the checks, tiers and memo
rugscout/solana_pay.py  on-chain USDC payment verification
rugscout/congestion.py  priority-fee levels
rugscout/wallet.py      a wallet's SPL holdings from Solana RPC
rugscout/claims.py      single-use claims (Upstash Redis REST or memory)
rugscout/service.py     orchestration used by the API and the brief
rugscout/app.py         HTTP layer (Starlette)
rugscout/brief.py       Telegram brief logic; scripts/brief.py runs it
rugscout/track.py       track record: observe, follow up, summarize; scripts/track.py runs it
rugscout/solana_tx.py   base58, keypair, signed USDC + memo transaction
rugscout/agent_client.py  API client that pays 402s within a budget
rugscout/mcp_server.py  MCP tools for AI agents
rugscout/static/        the web page
```

## Attribution

Token, pool, trade, holder and candle data come from the CoinGecko onchain API (GeckoTerminal). Following the [CoinGecko attribution guide](https://brand.coingecko.com/resources/attribution-guide), the page shows a linked "On-chain data provided by GeckoTerminal" or "Powered by CoinGecko API" next to each data set (scan result, holder bar, price chart, Deep scan, wallet, track record, ticker), the API responses carry an `attribution` field, and Telegram messages end with "Powered by CoinGecko API". Priority fees, balances and payments come from Solana RPC and are labelled as such. Rug-Scout is not affiliated with or endorsed by CoinGecko.

Rug-Scout is a risk screen, not financial advice: a low score means none of these checks found a problem in the data available, not that a token is safe.
