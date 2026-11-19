"""Analysis of the stocks you hold (portfolio.json): P/L vs. your average buy price, trend,
RSI, support/resistance, position weight and rule-based add / trim hints.
Uses the shared helpers in lib.py. Not financial advice.

portfolio.json: {"AAPL": {"shares": 10, "avg_buy": 172.4, "currency": "EUR"}}
  avg_buy is in "currency" (USD or EUR); if omitted, in the ticker's own trading currency.
  A different currency is converted at today's EUR/USD rate. Optional per-ticker overrides:
  add_below_pct (default 10), take_profit_pct (default 25), max_weight_pct (default 25).

Usage: python3 portfolio.py [--file portfolio.json]
"""
import argparse
import json

import pandas as pd
import yfinance as yf

import lib


ADD_BELOW_PCT = 10
TAKE_PROFIT_PCT = 25
MAX_WEIGHT_PCT = 25

LEGEND = """=== LEGEND: hints ===
  ADD?    Down >= add_below_pct vs. your average, long-term trend not broken, a reversal pattern
          or oversold RSI, and the position is below max_weight_pct of the portfolio.
  WATCH   Down >= add_below_pct but the conditions to add are not met (reason shown).
  TRIM?   Up >= take_profit_pct and (RSI > 70, near resistance or near the 52w high).
  HOLD    Nothing special.
  Weight is computed only from positions with "shares" in USD/EUR (EUR converted to USD).
=====================
"""


def load_portfolio(path):
    try:
        with open(path, "r", encoding="utf-8") as f:
            raw = json.load(f)
    except FileNotFoundError:
        print(f"Error: '{path}' not found. Copy portfolio.example.json to {path} and edit it.")
        return {}
    out = {}
    for sym, pos in raw.items():
        if sym.startswith("_"):
            continue
        if not isinstance(pos, dict) or not pos.get("avg_buy", 0) > 0:
            print(f"  [WARNING] ignoring '{sym}' (needs avg_buy > 0)")
            continue
        cur = pos.get("currency")
        if cur is not None and str(cur).upper() not in ("USD", "EUR"):
            print(f"  [WARNING] ignoring '{sym}' (currency must be USD or EUR, got '{cur}')")
            continue
        out[sym] = pos
    return out


def to_ticker_currency(amount, from_cur, to_cur, eurusd):
    """Convert between USD and EUR (EUR/USD = USD per 1 EUR). Same currency: unchanged."""
    if from_cur == to_cur:
        return amount
    if (from_cur, to_cur) == ("EUR", "USD"):
        return amount * eurusd
    if (from_cur, to_cur) == ("USD", "EUR"):
        return amount / eurusd
    raise ValueError(f"cannot convert avg_buy from {from_cur} to {to_cur} (only USD/EUR supported)")


def rsi(close, n=14):
    d = close.diff()
    up = d.clip(lower=0).ewm(alpha=1 / n, adjust=False).mean()
    down = (-d.clip(upper=0)).ewm(alpha=1 / n, adjust=False).mean()
    return float(100 - 100 / (1 + up.iloc[-1] / down.iloc[-1])) if down.iloc[-1] else 100.0


def analyze_position(sym, pos, df, eurusd):
    df = df.dropna(subset=['Open', 'High', 'Low', 'Close'])
    if len(df) and lib.today_bar_incomplete(sym, df):
        df = df.iloc[:-1]
    if len(df) < 50:
        return None
    close_s = df['Close']
    close = float(close_s.iloc[-1])
    price_today, phase = lib.get_current_price(sym)
    price = price_today or close

    sma50 = float(close_s.rolling(50).mean().iloc[-1])
    sma200 = float(close_s.rolling(200).mean().iloc[-1]) if len(df) >= 200 else None
    sma200_prev = float(close_s.rolling(200).mean().iloc[-21]) if len(df) >= 220 else None
    ema_high = float(df['High'].ewm(span=20, adjust=False).mean().iloc[-1])
    high52 = float(df['High'].tail(252).max())
    r = rsi(close_s)
    pattern = lib.detect_pattern(df.iloc[-2], df.iloc[-1])
    resistance, support = lib.support_resistance(df.tail(126), price, price)

    if sma200 and price < sma200 and sma200_prev and sma200 < sma200_prev:
        trend = "downtrend"
    elif sma200 and price < sma200:
        trend = "below SMA200"
    elif price > sma50:
        trend = "uptrend"
    else:
        trend = "pullback"

    currency = yf.Ticker(sym).fast_info.get('currency', 'USD')
    paid_cur = str(pos.get("currency") or currency).upper()
    avg = to_ticker_currency(pos["avg_buy"], paid_cur, currency, eurusd)  # in the ticker's currency
    value_usd = None
    if pos.get("shares"):
        v = price * pos["shares"]
        value_usd = v if currency == "USD" else v * eurusd if currency == "EUR" else None

    return {"price": price, "phase": phase if price_today else "close", "currency": currency,
            "avg": avg, "paid_cur": paid_cur,
            "pnl_pct": (price / avg - 1) * 100,
            "pnl_amount": (price - avg) * pos["shares"] if pos.get("shares") else None,
            "rsi": r, "trend": trend, "sma50": sma50, "sma200": sma200, "ema_high": ema_high,
            "high52": high52, "from_high_pct": (price / high52 - 1) * 100,
            "pattern": pattern, "resistance": resistance, "support": support,
            "value_usd": value_usd}


def hint(pos, a, weight):
    add_below = pos.get("add_below_pct", ADD_BELOW_PCT)
    take_profit = pos.get("take_profit_pct", TAKE_PROFIT_PCT)
    max_w = pos.get("max_weight_pct", MAX_WEIGHT_PCT)
    pnl, price = a["pnl_pct"], a["price"]
    if pnl <= -add_below:
        blockers = []
        if a["trend"] == "downtrend":
            blockers.append("long-term downtrend")
        if not (a["pattern"] or a["rsi"] < 35):
            blockers.append("no reversal pattern and RSI not oversold")
        if weight is not None and weight >= max_w:
            blockers.append(f"already {weight:.0f}% of the portfolio (max {max_w}%)")
        if blockers:
            return "WATCH", "; ".join(blockers)
        why = a["pattern"] or f"RSI {a['rsi']:.0f}"
        return "ADD?", f"down {pnl:.1f}% vs. your average, trend not broken, {why}"
    if pnl >= take_profit:
        near_res = any(0 <= (p - price) / price <= 0.03 for p, _, _ in a["resistance"])
        reasons = []
        if a["rsi"] > 70:
            reasons.append(f"RSI {a['rsi']:.0f} overbought")
        if near_res:
            reasons.append("within 3% of resistance")
        if a["from_high_pct"] >= -3:
            reasons.append("near the 52w high")
        if reasons:
            return "TRIM?", f"up {pnl:.1f}%, " + ", ".join(reasons)
        return "HOLD", f"up {pnl:.1f}% but no exhaustion signs; consider a trailing stop"
    return "HOLD", ""


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description="Analyse the stocks you hold")
    ap.add_argument("--file", default="portfolio.json")
    args = ap.parse_args()

    portfolio = load_portfolio(args.file)
    if not portfolio:
        raise SystemExit(1)
    print(LEGEND)
    eurusd = lib.get_eurusd_rate()
    syms = list(portfolio)
    data = yf.download(syms, period="1y", interval="1d", group_by="ticker",
                       threads=True, progress=False)

    results = {}
    for sym in syms:
        try:
            df = data[sym] if len(syms) > 1 else data
            if isinstance(df.columns, pd.MultiIndex):
                df.columns = df.columns.get_level_values(-1)
            a = analyze_position(sym, portfolio[sym], df, eurusd)
            if a is None:
                print(f"  [-] {sym}: insufficient data")
            else:
                results[sym] = a
        except Exception as e:
            print(f"  [ERROR] {sym}: {e}")

    total = sum(a["value_usd"] for a in results.values() if a["value_usd"])
    print("=" * 60)
    for sym, a in results.items():
        pos = portfolio[sym]
        weight = a["value_usd"] / total * 100 if a["value_usd"] and total else None
        action, why = hint(pos, a, weight)
        cur = a["currency"]
        amount = f" ({a['pnl_amount']:+.2f} {cur})" if a["pnl_amount"] is not None else ""
        w = f" | Weight {weight:.0f}%" if weight is not None else ""
        if pos.get("shares"):
            w = (f" | Position {a['price'] * pos['shares']:,.2f} {cur} "
                 f"({pos['shares']:g} sh, cost {a['avg'] * pos['shares']:,.2f} {cur})") + w
        paid = (f" (paid {pos['avg_buy']:.2f} {a['paid_cur']})" if a["paid_cur"] != cur else "")
        print(f"[{sym}] avg {a['avg']:.2f}{paid} -> {a['price']:.2f} {cur} ({a['phase']}) "
              f"| P/L {a['pnl_pct']:+.1f}%{amount}{w}")
        res = " / ".join(f"{p:.2f}" for p, _, _ in sorted(a['resistance'])) or "-"
        sup = " / ".join(f"{p:.2f}" for p, _, _ in sorted(a['support'], reverse=True)) or "-"
        print(f"    Trend: {a['trend']} | RSI {a['rsi']:.0f} | vs 52w high {a['from_high_pct']:+.1f}% "
              f"| Pattern: {a['pattern'] or '-'}")
        print(f"    Res: {res} | Sup: {sup}")
        print(f"    -> {action}{': ' + why if why else ''}")
    print("=" * 60)
    if total:
        print(f"Portfolio value (USD/EUR positions with shares): ~${total:,.0f}")
