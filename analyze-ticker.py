"""Detailed analysis of a single ticker: shows every number and why it passes or is
discarded at each filter of ema-channel.py (does not query Gemini).

Usage: python3 analyze-ticker.py AAPL [--candles 5]
"""
import argparse

import pandas as pd
import yfinance as yf

import lib

ok = lambda b: "OK  " if b else "FAIL"

VERDICT_LEGEND = """=== LEGEND: verdicts ===
  FILTERED     The close is not below the EMA20 of highs (close >= EMA High): no pattern is searched.
  DISCARDED    Passes the technical filter but there is no bullish pattern (engulfing, hammer, outside bar, HH/HL).
  SIGNAL       Passes the filter and has a bullish pattern: buy stop, stop loss and S/R are computed.
  INSUFFICIENT DATA  Fewer than 20 valid candles.
===========================

=== LEGEND: trend context (informational, does not change the verdict) ===
  reversal-confirmed  Drop >= 10% from the 52w high, close > EMA20, low higher than the drop's low.
  uptrend             Within 5% of the 52w high and close > SMA50.
  pullback            5-25% retracement with SMA200 still rising (long-term trend intact).
  downtrend           Close < SMA200 with SMA200 falling and no reversal.
  mixed               None of the above.
  Volume: capitulation = recent down day with volume >= 2x its 20d average.
============================================================================
"""


def check_patterns(prev, last):
    o, h, l, c = (float(last[k]) for k in ('Open', 'High', 'Low', 'Close'))
    po, ph, pl, pc = (float(prev[k]) for k in ('Open', 'High', 'Low', 'Close'))
    green, prev_red = c > o, pc < po

    print("\n--- Patterns (the first one that matches is returned, in this order) ---")
    print("1) Bullish Engulfing")
    conds = [("current candle green", green, f"close {c:.2f} > open {o:.2f}"),
             ("previous candle red", prev_red, f"prev close {pc:.2f} < prev open {po:.2f}"),
             ("close >= previous open", c >= po, f"{c:.2f} >= {po:.2f}"),
             ("open <= previous close", o <= pc, f"{o:.2f} <= {pc:.2f}")]
    for n, b, d in conds:
        print(f"   [{ok(b)}] {n}: {d}")

    print("2) Hammer")
    rng = h - l
    body, lower, upper = abs(c - o), min(o, c) - l, h - max(o, c)
    print(f"   range={rng:.4f} body={body:.4f} lower_wick={lower:.4f} upper_wick={upper:.4f}")
    if rng <= 0:
        print("   [FAIL] range <= 0")
    else:
        conds = [("lower_wick >= 2x body", lower >= 2 * body, f"{lower:.4f} >= {2 * body:.4f} (ratio {lower / body:.2f})" if body else f"{lower:.4f} >= 0"),
                 ("upper_wick <= 10% range", upper <= 0.1 * rng, f"{upper:.4f} <= {0.1 * rng:.4f} ({upper / rng * 100:.1f}% of range)"),
                 ("body in upper third", min(o, c) >= l + 0.6 * rng, f"{min(o, c):.2f} >= {l + 0.6 * rng:.2f}"),
                 ("body > 2% of range", body > 0.02 * rng, f"{body:.4f} > {0.02 * rng:.4f} ({body / rng * 100:.1f}% of range)")]
        for n, b, d in conds:
            print(f"   [{ok(b)}] {n}: {d}")

    print("3) Bullish Outside Bar")
    conds = [("current candle green", green, f"close {c:.2f} > open {o:.2f}"),
             ("low < previous low", l < pl, f"{l:.2f} < {pl:.2f}"),
             ("close > previous high", c > ph, f"{c:.2f} > {ph:.2f}")]
    for n, b, d in conds:
        print(f"   [{ok(b)}] {n}: {d}")

    print("4) Higher High / Higher Low")
    conds = [("current candle green", green, f"close {c:.2f} > open {o:.2f}"),
             ("high > previous high", h > ph, f"{h:.2f} > {ph:.2f}"),
             ("low > previous low", l > pl, f"{l:.2f} > {pl:.2f}")]
    for n, b, d in conds:
        print(f"   [{ok(b)}] {n}: {d}")

    pattern = lib.detect_pattern(prev, last)
    print(f"\n=> Pattern detected: {pattern or 'NONE (DISCARDED)'}")
    return pattern


def trend_context(symbol, df_ref):
    """Context label (no filtering): drawdown, SMA200 slope, reversal and volume."""
    print("\n--- Trend context (informational) ---")
    d = yf.download(symbol, period="2y", interval="1d", progress=False)
    if isinstance(d.columns, pd.MultiIndex):
        d.columns = d.columns.get_level_values(0)
    d = d.dropna(subset=['Open', 'High', 'Low', 'Close'])
    d = d[d.index <= df_ref.index[-1]]  # same last candle as the main analysis
    if len(d) < 60:
        print("Insufficient data for context (<60 candles)")
        return
    c = d['Close']
    close = float(c.iloc[-1])
    max52 = float(d['High'].tail(252).max())
    dd = close / max52 - 1
    ema20 = float(c.ewm(span=20, adjust=False).mean().iloc[-1])
    sma50 = float(c.rolling(50).mean().iloc[-1])
    slope = None
    if len(d) >= 220:
        s200 = c.rolling(200).mean()
        slope = float(s200.iloc[-1] / s200.iloc[-21] - 1)
        print(f"SMA200={float(s200.iloc[-1]):.2f} 20d slope={slope * 100:+.2f}%")
    else:
        print("SMA200 not available (<220 candles)")
    print(f"52w high={max52:.2f} -> distance {dd * 100:+.1f}% | EMA20={ema20:.2f} SMA50={sma50:.2f}")

    # Volume
    v = d['Volume'].astype(float)
    ratio = float(v.iloc[-1] / v.iloc[-21:-1].mean()) if v.iloc[-21:-1].mean() > 0 else float('nan')
    print(f"Last day volume / 20d average = {ratio:.2f}x")
    capit = None
    for i in range(1, 11):  # last 10 days
        j = -i
        avg = v.iloc[j - 20:j].mean()
        if len(v.iloc[j - 20:j]) == 20 and avg > 0 and c.iloc[j] < c.iloc[j - 1] and v.iloc[j] >= 2 * avg:
            capit = (d.index[j].date(), float(v.iloc[j] / avg))
            break
    print("Capitulation (last 10d): " + (f"{capit[0]} at {capit[1]:.1f}x" if capit else "no"))
    recent = d.tail(10)
    up = recent[recent['Close'] > recent['Close'].shift(1)]['Volume'].mean()
    dn = recent[recent['Close'] < recent['Close'].shift(1)]['Volume'].mean()
    flow = bool(pd.notna(up) and pd.notna(dn) and up > dn)
    print(f"Average volume 10d: up days={up:,.0f} down days={dn:,.0f} -> "
          f"{'buyers dominate' if flow else 'sellers dominate'}")

    # Reversal: the drop's low (20d) is already behind us and later lows are higher
    low20 = d['Low'].tail(20)
    washout = float(low20.min())
    days_since = len(low20) - 1 - list(low20.index).index(low20.idxmin())
    higher_low = days_since >= 3 and float(d['Low'].tail(3).min()) > washout
    reversal = dd <= -0.10 and close > ema20 and higher_low
    print(f"Reversal: drop>=10% [{ok(dd <= -0.10)}] close>EMA20 [{ok(close > ema20)}] "
          f"higher low [{ok(higher_low)}] (drop low {washout:.2f}, {days_since}d ago)")

    if reversal:
        label = "reversal-confirmed"
    elif dd > -0.05 and close > sma50:
        label = "uptrend"
    elif -0.25 <= dd <= -0.05 and slope is not None and slope > 0:
        label = "pullback"
    elif slope is not None and slope < 0 and close < float(c.rolling(200).mean().iloc[-1]):
        label = "downtrend"
    else:
        label = "mixed"
    if reversal and capit:
        label += " (+ capitulation on volume)"
    print(f"=> Context: {label}")


def main():
    ap = argparse.ArgumentParser(description="Detailed analysis of a single ticker")
    ap.add_argument("ticker")
    ap.add_argument("--candles", type=int, default=5, help="Last N candles to show (default 5)")
    args = ap.parse_args()
    symbol = args.ticker.upper()
    print(VERDICT_LEGEND)

    df = yf.download(symbol, period="6mo", interval="1d", progress=False)
    if isinstance(df.columns, pd.MultiIndex):
        df.columns = df.columns.get_level_values(0)
    df = df.dropna(subset=['Open', 'High', 'Low', 'Close'])
    print(f"=== {symbol}: {len(df)} candles downloaded ===")
    if len(df) and lib.today_bar_incomplete(symbol, df):
        print(f"Last candle ({df.index[-1].date()}) is incomplete (market open): dropped.")
        df = df.iloc[:-1]
    if len(df) < 20:
        print(f"INSUFFICIENT DATA ({len(df)} < 20 candles)")
        return

    ema_high = float(df['High'].ewm(span=20, adjust=False).mean().iloc[-1])
    ema_low = float(df['Low'].ewm(span=20, adjust=False).mean().iloc[-1])
    last, prev = df.iloc[-1], df.iloc[-2]
    close = float(last['Close'])

    with pd.option_context("display.float_format", "{:.2f}".format, "display.width", 120):
        print(f"\n--- Last {args.candles} candles ---")
        print(df[['Open', 'High', 'Low', 'Close', 'Volume']].tail(args.candles))

    print("\n--- Technical filter ---")
    print(f"Close={close:.2f} EMA20 High={ema_high:.2f} EMA20 Low={ema_low:.2f}")
    print(f"[{ok(close < ema_high)}] Close < EMA High: {close:.2f} < {ema_high:.2f} "
          f"({(ema_high - close) / ema_high * 100:+.2f}% below the channel)")
    for d in (5, 20):
        if len(df) > d:
            print(f"Change {d}d: {(close / float(df['Close'].iloc[-d - 1]) - 1) * 100:+.2f}%")

    trend_context(symbol, df)

    pattern = check_patterns(prev, last)

    buy_stop = float(last['High']) + 0.02
    stop_loss = float(last['Low']) - 0.02
    print("\n--- Signal levels (valid only if there were a pattern) ---")
    print(f"Buy stop={buy_stop:.2f} Stop loss={stop_loss:.2f} "
          f"Risk={(buy_stop - stop_loss):.2f} ({(buy_stop - stop_loss) / buy_stop * 100:.2f}%)")

    price_today, phase = lib.get_current_price(symbol)
    ref = price_today if price_today else close
    entry = max(buy_stop, ref)
    print(f"Today's price ({phase}): {price_today if price_today else '-'} | entry considered={entry:.2f}")
    print(f"Confirmation: {lib.confirm_with_current_price(price_today, buy_stop, stop_loss, close, ema_high).upper()}")

    print("\n--- Support / Resistance ---")
    print("Horizontal levels (price x touches):")
    for p, k, _ in lib.sr_levels(df):
        print(f"   {p:8.2f} x{k}  ({(p / close - 1) * 100:+.1f}% vs close)")
    res_t, sup_t = lib.trendlines_sr(df)
    for name, t in (("Resistance", res_t), ("Support", sup_t)):
        print(f"Trendline {name}: " + (f"{t[0]:.2f} x{t[1]} ({(t[0] / close - 1) * 100:+.1f}%)" if t else "-"))
    resistance, support = lib.support_resistance(df, entry, ref)
    risk = entry - stop_loss
    fmt = lambda ns: " / ".join(f"{p:.2f}x{k}{'(T)' if t == 'trendline' else ''}" for p, k, t in ns) or "-"
    print(f"Selected (within 20%): Res {fmt(resistance)} | Sup {fmt(support)}")
    for p, k, t in resistance:
        print(f"   R/R to {p:.2f}: {(p - entry) / risk:.2f}  (risk {risk:.2f})")
    if pattern and pattern.startswith("Hammer"):
        at_sup = any(abs(float(last['Low']) - p) / p <= 0.03 for p, _, _ in support)
        print(f"Hammer at support (±3% of low {float(last['Low']):.2f}): {at_sup}")

    print("\n=== RESULT: " + (
        "FILTERED (close >= EMA High)" if not close < ema_high else
        "DISCARDED (no bullish pattern)" if pattern is None else
        f"SIGNAL ({pattern})") + " ===")


if __name__ == "__main__":
    main()
