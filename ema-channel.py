import argparse
import json
import os
import re
import time
import yfinance as yf
import pandas as pd

from lib import (confirm_with_current_price, detect_pattern, get_current_price,
                 get_eurusd_rate, support_resistance, today_bar_incomplete,
                 trend_state)

# Comma-separated list; if one model runs out of quota (429) the next one is used
MODELS = [m.strip() for m in os.environ.get(
    "GEMINI_MODEL", "gemini-3.6-flash,gemini-3.5-flash-lite").split(",") if m.strip()]
MODEL = MODELS[0]
CHUNK = 50  # max signals per Gemini request


def load_tickers():
    try:
        with open("tickers_200b.json", "r", encoding="utf-8") as f:
            data = json.load(f)
            tickers = list(data.get("tickers", {}).keys())
            print(f"Loaded {len(tickers)} tickers from 'tickers_200b.json' (updated: {data.get('updated_at')})")
            return tickers
    except FileNotFoundError:
        print("Error: 'tickers_200b.json' not found. Run 'python3 update.py' first.")
        return []


LEGEND = """=== LEGEND: confirmation with today's price ===
  RECOVERED     Broke the buy stop and already recovered ema_high: late entry, worse risk/reward.
  CONFIRMED     Broke the buy stop and is still below ema_high: the entry triggered with room to run.
  IN_FAVOR      Above yesterday's close, but hasn't broken the buy stop yet.
  AGAINST       Below yesterday's close.
  INVALIDATED   Fell below the stop loss: the setup is no longer valid.
  UNCONFIRMED   No price for today (market closed or no data).
=================================================
"""


ETF_FILE = "etfs.json"


def load_etfs():
    try:
        with open(ETF_FILE, "r", encoding="utf-8") as f:
            return json.load(f).get("etfs", {})
    except FileNotFoundError:
        return {}


def format_prices(symbol, buy_stop, stop_loss, eurusd_rate):
    currency = yf.Ticker(symbol).fast_info.get('currency', 'USD')
    if currency == "USD":
        return (f"Buy Stop: ${buy_stop:.2f} (~{buy_stop / eurusd_rate:.2f}€) | "
                f"Stop Loss: ${stop_loss:.2f} (~{stop_loss / eurusd_rate:.2f}€)")
    if currency == "EUR":
        return f"Buy Stop: {buy_stop:.2f}€ | Stop Loss: {stop_loss:.2f}€"
    return f"Buy Stop: {buy_stop:.2f} {currency} | Stop Loss: {stop_loss:.2f} {currency}"


def analyze(symbol, df, eurusd_rate):
    df = df.dropna(subset=['Open', 'High', 'Low', 'Close'])
    if len(df) and today_bar_incomplete(symbol, df):
        df = df.iloc[:-1]  # last = yesterday's close, prev = day before; today only confirms
    if len(df) < 20:
        print(f"  [-] {symbol}: Insufficient data ({len(df)} rows)")
        return "insufficient_data", None

    ema_high = df['High'].ewm(span=20, adjust=False).mean().iloc[-1]
    ema_low = df['Low'].ewm(span=20, adjust=False).mean().iloc[-1]
    last, prev = df.iloc[-1], df.iloc[-2]

    if not float(last['Close']) < float(ema_high):
        return "filtered_out", None

    pattern = detect_pattern(prev, last)
    if pattern is None:
        print(f"  [{symbol}] DISCARDED")
        return "discarded", None

    buy_stop = float(last['High']) + 0.02
    stop_loss = float(last['Low']) - 0.02
    info = format_prices(symbol, buy_stop, stop_loss, eurusd_rate)
    close = float(last['Close'])
    price_today, phase = get_current_price(symbol)
    ref = price_today if price_today else close  # today's price; close only as fallback
    entry = max(buy_stop, ref)  # if the buy stop already broke, entry is at the current price
    resistance, support = support_resistance(df, entry, ref)
    risk = entry - stop_loss
    rrs = [round((r[0] - entry) / risk, 2) for r in resistance]
    confirmation = confirm_with_current_price(price_today, buy_stop, stop_loss, close, float(ema_high))
    # hammer whose low sits on a support (±3%) = contextual confirmation
    hammer_at_support = pattern.startswith("Hammer") and any(
        abs(float(last['Low']) - p) / p <= 0.03 for p, _, _ in support)
    today = f" | Today ({phase}): {price_today:.2f} -> {confirmation.upper()}" if price_today else f" | Today: {phase}"
    fmt = lambda ns: " / ".join(f"{p:.2f}x{k}{'(T)' if t == 'trendline' else ''}" for p, k, t in ns) or "-"
    sr = (f" | Res: {fmt(resistance)} (R/R {' / '.join(map(str, rrs)) or '-'})"
          f" | Sup: {fmt(support)}")
    print(f"  [{symbol}] SIGNAL ({pattern}{' at support' if hammer_at_support else ''}) | {info}{today}{sr}")

    signal = {
        "ticker": symbol,
        "pattern": pattern,
        "hammer_at_support": hammer_at_support,
        "close": round(close, 2),
        "ema_high": round(float(ema_high), 2),
        "ema_low": round(float(ema_low), 2),
        "buy_stop": round(buy_stop, 2),
        "stop_loss": round(stop_loss, 2),
        "risk_pct": round((buy_stop - stop_loss) / buy_stop * 100, 2),
        "below_ema_high_pct": round((float(ema_high) - close) / float(ema_high) * 100, 2),
        "change_5d_pct": round((close / float(df['Close'].iloc[-6]) - 1) * 100, 2),
        "change_20d_pct": round((close / float(df['Close'].iloc[-21]) - 1) * 100, 2)
        if len(df) > 20 else None,
        "resistances": [{"price": round(p, 2), "touches": k, "kind": t, "rr_ratio": r}
                        for (p, k, t), r in zip(resistance, rrs)],  # ratio = (level - entry) / (entry - stop_loss), entry = max(buy_stop, today's price)
        "supports": [{"price": round(p, 2), "touches": k, "kind": t} for p, k, t in support],
        "price_today": round(price_today, 2) if price_today else None,
        "phase_today": phase,
        "confirmation_today": confirmation,
        "price_info": info,
    }
    # Deterministic sanity check of the levels (does not depend on the AI)
    assert signal["buy_stop"] > float(last['High']) and signal["stop_loss"] < float(last['Low']), \
        f"{symbol}: inconsistent levels"
    return "signal", signal


def _parse_json(text):
    text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text.strip())
    return json.loads(text)


def query_gemini(signals, news):
    from google import genai
    from google.genai import types
    client = genai.Client()

    results, top = [], []
    for i in range(0, len(signals), CHUNK):
        batch = [{k: v for k, v in s.items() if k != "price_info"} for s in signals[i:i + CHUNK]]
        prompt = f"""Act as an expert technical analyst. These are swing-trading signals
(20-period EMA channel of highs/lows; close below the channel with a bullish pattern detected):

{json.dumps(batch, ensure_ascii=False)}

For each ticker, assess the setup quality (support/resistance from 6-month pivots and trendlines with their number of touches;
"kind" = horizontal | trendline (trendline projected to today, marked (T) in the console); "resistances" (high to low) / "supports" (low to high) = the nearest and the most-touched level, within 20% of the price (only one if they coincide; the limit lies between both); "rr_ratio" = profit to each resistance / risk, measured from entry = max(buy stop, today's price); penalize <1.5 on the nearest (lowest) resistance and reward the highest one if it leaves room to run; risk %, depth below the channel, 5d/20d change,
risk/reward, and "confirmation_today": confirmed = today's price already above the buy stop but still below ema_high,
recovered = above the buy stop and already above ema_high (price recovered the channel; late entry, worse risk/reward, do not treat it as a buy),
in_favor = above the close without breaking the buy stop, against = below the close, invalidated = below the stop loss,
unconfirmed = no price for today; penalize against/invalidated){" and look up recent news, upcoming earnings and sector context" if news else ""}.
"pattern": Bullish Engulfing | Hammer | Hammer (red body, weaker) | Bullish Outside Bar | Higher High / Higher Low.
A hammer is a single-candle reversal pattern: its low is the stop loss. With "hammer_at_support" = true
its low touches a support (±3%), which strengthens the setup; without a nearby support, treat it with caution.
A hammer with a high risk % (long wick) must be penalized if the resulting rr_ratio is low.
Reply ONLY with valid JSON, no extra text, in this format:
{{"analysis": [{{"ticker": "X", "verdict": "buy|watch|discard", "score": 1-10, "reason": "max 25 words"}}],
  "top": ["TICKER", ...]}}
"top" holds at most 3 tickers, ordered from best to worst."""
        if news:
            config = types.GenerateContentConfig(
                temperature=0.0, tools=[types.Tool(google_search=types.GoogleSearch())])
        else:  # forced JSON only without grounding (the two cannot be combined)
            config = types.GenerateContentConfig(
                temperature=0.0, response_mime_type="application/json")
        resp = None
        for model in MODELS:
            try:
                for attempt in range(4):  # retry with backoff on 503 (model overloaded)
                    try:
                        resp = client.models.generate_content(model=model, contents=prompt, config=config)
                        break
                    except Exception as e:
                        if "503" not in str(e) or attempt == 3:
                            raise
                        time.sleep(5 * 2 ** attempt)
                break
            except Exception as e:
                if not any(c in str(e) for c in ("429", "503", "404")) or model == MODELS[-1]:
                    raise
                print(f"  [WARNING] {model} failed ({str(e)[:60]}...); trying next model")
        data = _parse_json(resp.text)
        results += data.get("analysis", [])
        top += data.get("top", [])
    return results, top


def show_ranking(results, top):
    print("\n" + "=" * 40)
    print("GEMINI ANALYSIS (indicative only, not financial advice):")
    for r in sorted(results, key=lambda r: -r.get("score", 0)):
        print(f"  {r['ticker']:<10} {r.get('score', '?'):>2}/10  {r.get('verdict', '?'):<9} {r.get('reason', '')}")
    if top:
        print(f"\n  Top: {', '.join(top)}")
    print("=" * 40)


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description="EMA channel scanner")
    ap.add_argument("--no-ai", action="store_true", help="Do not query Gemini")
    ap.add_argument("--news", action="store_true",
                    help="Gemini uses Google Search (news/earnings); slower and more expensive")
    args = ap.parse_args()

    print(LEGEND)
    eurusd_rate = get_eurusd_rate()
    print(f"Current EUR/USD rate: {eurusd_rate:.4f}\n")

    stock_list = load_tickers()
    etf_list = [e for e in load_etfs() if e not in stock_list]  # ETFs are analyzed as stocks
    tickers = stock_list + etf_list
    signals = []
    if tickers:
        print(f"\nDownloading data for {len(tickers)} assets in a single request...\n")
        data = yf.download(tickers, period="6mo", interval="1d", group_by="ticker",
                           threads=True, progress=False)
        stats = {"filtered_out": 0, "signal": 0, "discarded": 0,
                 "insufficient_data": 0, "error": 0}
        for ticker in tickers:
            if etf_list and ticker == etf_list[0]:
                print("\n------------ ETFs ------------")
            try:
                result, signal = analyze(ticker, data[ticker], eurusd_rate)
                if signal:
                    signals.append(signal)
            except Exception as e:
                print(f"  [ERROR] {ticker}: {e}")
                result = "error"
            stats[result] += 1

        print("\n" + "=" * 40)
        print("SCAN SUMMARY:")
        print(f"Total tickers processed: {len(tickers)}")
        print(f"  - Fail the technical filter (Close >= EMA High): {stats['filtered_out']}")
        print(f"  - Insufficient data: {stats['insufficient_data']}")
        print(f"  - Errors: {stats['error']}")
        print(f"  - Pass the technical filter: {stats['signal'] + stats['discarded']}")
        print(f"    * No bullish pattern: {stats['discarded']}")
        print(f"    * Valid signals: {stats['signal']}")
        print("=" * 40)

    if tickers or signals:
        if signals and not args.no_ai:
            models_str = ", ".join(MODELS)
            web = ", with web search" if args.news else ""
            print(f"\nQuerying Gemini ({models_str}{web})...")
            try:
                show_ranking(*query_gemini(signals, args.news))
            except Exception as e:
                print(f"  [ERROR] Gemini unavailable, keeping the Python-only signals: {e}")
