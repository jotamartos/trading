"""Shared helpers for the trading scripts: FX rate, candle patterns, support/resistance,
market state / live price and signal confirmation."""
import numpy as np
import pandas as pd
import yfinance as yf


def get_eurusd_rate():
    fx = yf.download("EURUSD=X", period="5d", interval="1d", progress=False)
    if isinstance(fx.columns, pd.MultiIndex):
        fx.columns = fx.columns.get_level_values(0)
    return float(fx['Close'].iloc[-1])


def is_hammer(last):
    """Hammer: lower wick >= 2x body, minimal upper wick, body in the upper third of the range."""
    o, h, l, c = (float(last[k]) for k in ('Open', 'High', 'Low', 'Close'))
    rng = h - l
    if rng <= 0:
        return False
    body = abs(c - o)
    lower_wick = min(o, c) - l
    upper_wick = h - max(o, c)
    return (lower_wick >= 2 * body and upper_wick <= 0.1 * rng
            and min(o, c) >= l + 0.6 * rng and body > 0.02 * rng)


def detect_pattern(prev, last):
    """Return the bullish pattern name or None. No AI: deterministic rules."""
    green = float(last['Close']) > float(last['Open'])
    prev_red = float(prev['Close']) < float(prev['Open'])
    if (green and prev_red and float(last['Close']) >= float(prev['Open'])
            and float(last['Open']) <= float(prev['Close'])):
        return "Bullish Engulfing"
    if is_hammer(last):  # also valid with a red body (weaker)
        return "Hammer" if green else "Hammer (red body)"
    # dips below the previous low and closes above the previous high, whatever the previous color
    if green and float(last['Low']) < float(prev['Low']) and float(last['Close']) > float(prev['High']):
        return "Bullish Outside Bar"
    if green and float(last['High']) > float(prev['High']) and float(last['Low']) > float(prev['Low']):
        return "Higher High / Higher Low"
    return None


def sr_levels(df, window=5, tol=0.03, min_touches=3):
    """Support/resistance from pivots (swing highs/lows) clustered by proximity.
    Returns a list of (price, touches, kind) sorted by price. Deterministic, no AI."""
    h, l = df['High'].values, df['Low'].values
    pivots = []
    for i in range(window, len(df) - window):
        if h[i] == max(h[i - window:i + window + 1]):
            pivots.append(float(h[i]))
        if l[i] == min(l[i - window:i + window + 1]):
            pivots.append(float(l[i]))
    groups = []  # each group: [sum, n]; merged if within <tol of the group average
    for p in sorted(pivots):
        if groups and abs(p - groups[-1][0] / groups[-1][1]) / p <= tol:
            groups[-1][0] += p
            groups[-1][1] += 1
        else:
            groups.append([p, 1])
    levels = [(s / n, n, 'horizontal') for s, n in groups if n >= min_touches]  # ignore minor pivots
    # the period high/low is always a level, even with a single touch
    # (otherwise a stock near its highs would have no resistance)
    for extreme in (float(h.max()), float(l.min())):
        if not any(abs(p - extreme) / extreme <= tol for p, _, _ in levels):
            levels.append((extreme, sum(1 for q in pivots if abs(q - extreme) / extreme <= tol), 'horizontal'))
    return sorted(levels)


def trendlines_sr(df, window=5, tol=0.005, min_sep=50):
    """Trendlines (rising, falling or flat) as Finviz draws them:
    resistance = line through 2 pivot highs that keeps all intermediate and later highs
    below it; support = analogous with lows. Only lines spanning >= min_sep bars; picks the
    one closest to the close (tightest envelope).
    Returns (resistance, support), each (price_projected_today, touches, 'trendline') or None."""
    h, l = df['High'].values, df['Low'].values
    n = len(df)
    last_i = n - 1
    close = float(df['Close'].iloc[-1])
    res = []
    for series, sign in ((h, 1), (l, -1)):
        piv = [i for i in range(window, n - window)
               if series[i] == (max if sign == 1 else min)(series[i - window:i + window + 1])]
        best = None
        for a in range(len(piv)):
            for b in range(a + 1, len(piv)):
                i, j = piv[a], piv[b]
                if j - i < min_sep:
                    continue
                m = (series[j] - series[i]) / (j - i)
                line = series[i] + m * (np.arange(i, n) - i)
                # no candle after i crosses the line (resistance: above; support: below)
                if np.any(sign * (series[i:] - line) > tol * line):
                    continue
                touches = sum(1 for k in piv if k >= i and abs(series[k] - (series[i] + m * (k - i))) <= tol * series[k])
                key = -abs(float(line[-1]) - close)  # the one closest to the current price
                if best is None or key > best[0]:
                    best = (key, (float(series[i] + m * (last_i - i)), touches, 'trendline'))
        res.append(best[1] if best else None)
    return res[0], res[1]


def support_resistance(df, buy_stop, close, max_dist=0.20):
    """Per side, the nearest level and the most-touched one (within max_dist of price; a single
    one if they coincide). Each level is (price, touches, kind); kind = 'horizontal' | 'trendline'."""
    levels = sr_levels(df)
    for t in trendlines_sr(df):  # trendlines projected to today, alongside horizontal levels
        if t:  # a trendline replaces a nearly coincident horizontal level
            levels = [x for x in levels if abs(x[0] - t[0]) / t[0] > 0.01 or x[1] > t[1]]
            levels.append(t)

    # per side: nearest level and most-touched (tie-break: nearest), within max_dist
    def pick(cands, ref):
        cands = [x for x in cands if abs(x[0] - ref) / ref <= max_dist]
        if not cands:
            return []
        nearest = min(cands, key=lambda x: abs(x[0] - ref))
        strongest = min(cands, key=lambda x: (-x[1], abs(x[0] - ref)))
        return sorted({nearest, strongest}, reverse=True)
    res = pick([x for x in levels if x[0] > buy_stop], buy_stop)  # high to low
    sup = sorted(pick([x for x in levels if x[0] < close], close))  # low to high
    return res, sup


_market_state = {}  # cache per exchange suffix (".DE", ".L", "" = US...)


def today_bar_incomplete(symbol, df):
    """True if the market is open and the last row is today's partial candle."""
    key = symbol.rsplit(".", 1)[1] if "." in symbol else ""
    if key not in _market_state:
        try:
            t = yf.Ticker(symbol)
            _market_state[key] = (t.info.get("marketState", ""),
                                  t.fast_info.get("timezone"))
        except Exception:
            _market_state[key] = ("", None)
    state, tz = _market_state[key]
    if state != "REGULAR":
        return False
    today = pd.Timestamp.now(tz=tz).date() if tz else pd.Timestamp.now().date()
    return df.index[-1].date() == today


def get_current_price(symbol):
    """Today's pre-market / market price. Returns (price, phase) or (None, state)."""
    try:
        info = yf.Ticker(symbol).info
    except Exception:
        return None, "no_data"
    state = info.get("marketState", "")
    if state.startswith("PRE"):
        price, phase = info.get("preMarketPrice"), "premarket"
    elif state == "REGULAR":
        price, phase = info.get("regularMarketPrice"), "market"
    elif state.startswith("POST"):
        price, phase = info.get("postMarketPrice"), "postmarket"
    else:
        return None, "closed"
    if price is None:
        return None, "no_data"
    return float(price), phase


def confirm_with_current_price(price, buy_stop, stop_loss, close, ema_high):
    """Confirm the signal with today's price (deterministic)."""
    if price is None:
        return "unconfirmed"
    if price < stop_loss:
        return "invalidated"      # already lost the stop
    if price >= buy_stop:
        if price >= ema_high:
            return "recovered"    # broke the buy stop and already recovered the channel: late entry
        return "confirmed"        # broke the buy stop and is still below ema_high
    if price > close:
        return "in_favor"         # above yesterday's close but hasn't broken the buy stop yet
    return "against"              # below yesterday's close


def trend_state(close_s, price=None):
    """Trend label from daily closes: downtrend / below SMA200 / uptrend / pullback.
    price defaults to the last close. Needs >= 50 closes (SMA200 parts need 200/220)."""
    price = float(close_s.iloc[-1]) if price is None else price
    sma50 = float(close_s.rolling(50).mean().iloc[-1])
    sma200 = float(close_s.rolling(200).mean().iloc[-1]) if len(close_s) >= 200 else None
    sma200_prev = float(close_s.rolling(200).mean().iloc[-21]) if len(close_s) >= 220 else None
    if sma200 and price < sma200 and sma200_prev and sma200 < sma200_prev:
        return "downtrend"
    if sma200 and price < sma200:
        return "below SMA200"
    return "uptrend" if price > sma50 else "pullback"
