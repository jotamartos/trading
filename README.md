# EMA Channel Scanner

A swing-trading scanner for large-cap stocks (market cap > $200B) worldwide. It looks for
stocks trading **below their 20-period EMA channel** that just printed a **bullish reversal
candle**, computes a buy stop / stop loss and nearby support/resistance, confirms the setup
against today's live price, and (optionally) asks Google Gemini to rank the candidates.

> **Disclaimer:** this is a personal research tool, not financial advice. Signals are
> indicative only; do your own analysis before trading.

## How it works

1. **Universe** – `update.py` builds `tickers_200b.json`: every company above $200B market cap
   across ~25 exchanges (via the Yahoo Finance screener), converted to USD, with duplicate
   listings (ADRs, secondary lines) collapsed to the company's home exchange.
2. **Technical filter** – the last closed daily candle must close **below the EMA20 of highs**
   (`ema_high`). `ema_low` (EMA20 of lows) is reported as context.
3. **Pattern detection** (deterministic, no AI), first match wins:
   - **Bullish Engulfing**
   - **Hammer** (a red-body hammer is accepted but flagged as weaker)
   - **Bullish Outside Bar** (green, low below the previous low, close above the previous high)
   - **Higher High / Higher Low**
4. **Levels** – `buy_stop = high + 0.02`, `stop_loss = low - 0.02` of the signal candle.
5. **Support / resistance** – swing-pivot levels clustered within 3% (≥ 3 touches, plus the
   period high/low) and Finviz-style trendlines (≥ 50 bars apart) projected to today. Per side
   the nearest and the most-touched level within 20% of price are kept, together with the
   reward/risk ratio to each resistance.
6. **Live confirmation** – today's pre-market / market / post-market price is compared against
   the signal:

   | Status        | Meaning                                                                 |
   |---------------|-------------------------------------------------------------------------|
   | `confirmed`   | Broke the buy stop and is still below `ema_high` (entry triggered, room to run) |
   | `recovered`   | Broke the buy stop and already back above `ema_high` (late entry, worse R/R)    |
   | `in_favor`    | Above yesterday's close but hasn't broken the buy stop                  |
   | `against`     | Below yesterday's close                                                 |
   | `invalidated` | Fell below the stop loss                                                |
   | `unconfirmed` | No price available (market closed / no data)                            |

7. **AI ranking (optional)** – signals are sent to Gemini, which returns a verdict
   (`buy | watch | discard`), a 1–10 score and a short reason per ticker, plus a top 3.
   With `--news` it also uses Google Search for news, earnings and sector context.
   If a model is rate-limited (429) or overloaded (503) it falls back to the next one in
   `GEMINI_MODEL`.

If the market is open, the incomplete candle of the day is dropped so the pattern is always
evaluated on the last **closed** candle; today's price is used only for confirmation.

## Files

| File                | Purpose                                                              |
|---------------------|----------------------------------------------------------------------|
| `ema-channel.py`    | The scanner (filter → pattern → levels → confirmation → Gemini)      |
| `analyze-ticker.py` | Step-by-step breakdown of why a single ticker passes or fails        |
| `portfolio.py`      | Analysis of the stocks you hold (P/L vs. average price, add/trim hints) |
| `lib.py`            | Shared helpers: patterns, support/resistance, live price, FX, confirmation |
| `portfolio.example.json` | Template for your own `portfolio.json` (gitignored)             |
| `etfs.example.json` | Template for your own `etfs.json` ETF watchlist (gitignored)         |
| `update.py`         | Rebuilds `tickers_200b.json` (the >$200B universe)                   |
| `tickers_200b.json` | Generated ticker list with market caps in $B                         |

## Portfolio

`portfolio.py` looks at the stocks you already own and tells you whether it may be a good time
to add more or take profits. Copy `portfolio.example.json` to `portfolio.json` (it is gitignored
because it is personal data) and list your positions:

```json
{
    "AAPL": {"shares": 10, "avg_buy": 172.40},
    "MSFT": {"shares": 5, "avg_buy": 290.00, "currency": "EUR", "add_below_pct": 8, "take_profit_pct": 30}
}
```

- `avg_buy` is in `currency` (`"USD"` or `"EUR"`). If `currency` is omitted it is assumed to be the
  ticker's own trading currency. If you paid in a different currency than the stock trades in
  (e.g. euros for a US stock), it is converted at today's EUR/USD rate, so P/L is approximate: it
  ignores the exchange rate you actually got when buying.
- `shares` is optional; without it there is no money P/L and no portfolio weight.
- Optional per-ticker overrides: `add_below_pct` (default 10), `take_profit_pct` (default 25),
  `max_weight_pct` (default 25).

For each position it prints the current price (live if the market is open, else the last close),
P/L vs. your average, portfolio weight (only for USD/EUR positions with `shares`), trend
(uptrend / pullback / below SMA200 / downtrend), RSI(14), distance to the 52-week high, the latest
candle pattern, support/resistance, and a rule-based hint:

| Hint    | When                                                                                     |
|---------|------------------------------------------------------------------------------------------|
| `ADD?`  | Down ≥ `add_below_pct`, trend not broken, reversal pattern or RSI < 35, weight < max     |
| `WATCH` | Down ≥ `add_below_pct` but a condition fails (the reason is shown)                       |
| `TRIM?` | Up ≥ `take_profit_pct` and RSI > 70, within 3% of resistance, or near the 52-week high   |
| `HOLD`  | Anything else                                                                            |

It is independent from the scanner: `ema-channel.py` does not read `portfolio.json`.

## ETF watchlist

`ema-channel.py` also scans a personal ETF watchlist after the stock scan. Copy
`etfs.example.json` to `etfs.json` (gitignored) and list the ETFs as `"<Yahoo ticker>": "<label>"`:

```json
{"etfs": {"SPYL.DE": "SPDR S&P 500 UCITS (Xetra, EUR)"}}
```

Use the Yahoo Finance symbol including the exchange suffix (e.g. `SPYL.DE` for Xetra); bare
tickers like `SPYL` usually don't resolve. Per ETF it:

- they are merged into the stock list and analyzed exactly like stocks: a bullish pattern
  (Hammer, Bullish Engulfing, Bullish Outside Bar, HHHL) below the EMA channel produces a signal that is printed and
  included in the Gemini ranking.

Notes: no state file is kept. Notifications are only printed when you run the script; schedule it
with cron if you want a daily check.

## Setup

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
export GEMINI_API_KEY=...        # only needed for the AI ranking
```

## Usage

```bash
python3 update.py                    # refresh the ticker universe (run occasionally)
python3 ema-channel.py               # scan + Gemini ranking
python3 ema-channel.py --no-ai       # scan only, no API key needed
python3 ema-channel.py --news        # Gemini also searches news/earnings (slower, costlier)
python3 analyze-ticker.py AAPL       # explain the verdict for one ticker
python3 analyze-ticker.py AAPL --candles 10
python3 portfolio.py                 # analyse the stocks you hold (reads portfolio.json)
# ema-channel.py also reads etfs.json (if present) and analyzes those ETFs like stocks
```

Run the scripts from this directory: they read/write `tickers_200b.json`, `portfolio.json`,
`etfs.json` in the current working directory. Shared code lives in `lib.py`; the scripts
import it, so keep it next to them.

### Configuration

| Variable       | Default                                   | Description                                   |
|----------------|-------------------------------------------|-----------------------------------------------|
| `GEMINI_MODEL` | `gemini-3.6-flash,gemini-3.5-flash-lite`  | Comma-separated models, tried in order        |
| `GEMINI_API_KEY` | –                                       | API key used by the `google-genai` client     |

## Notes

- Market data comes from Yahoo Finance via `yfinance` (unofficial, can break or rate-limit).
- Prices for USD stocks are also shown in EUR using the live EUR/USD rate.
