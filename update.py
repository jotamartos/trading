import json
import re
import datetime
import yfinance as yf
from yfinance import EquityQuery as EQ

THRESHOLD_USD = 200_000_000_000

# Main exchanges (Yahoo code) -> (quote currency, countries for which it is the "home" exchange)
EXCHANGES = {
    "NMS": ("USD", ["United States"]), "NYQ": ("USD", ["United States"]),
    "LSE": ("GBp", ["United Kingdom", "Ireland"]),
    "PAR": ("EUR", ["France"]), "GER": ("EUR", ["Germany"]), "AMS": ("EUR", ["Netherlands"]),
    "MCE": ("EUR", ["Spain"]), "MIL": ("EUR", ["Italy"]), "BRU": ("EUR", ["Belgium"]),
    "HEL": ("EUR", ["Finland"]), "ISE": ("EUR", ["Ireland"]),
    "EBS": ("CHF", ["Switzerland"]), "CPH": ("DKK", ["Denmark"]),
    "STO": ("SEK", ["Sweden"]), "OSL": ("NOK", ["Norway"]),
    "JPX": ("JPY", ["Japan"]), "HKG": ("HKD", ["Hong Kong", "China"]),
    "SHH": ("CNY", ["China"]), "SHZ": ("CNY", ["China"]),
    "TAI": ("TWD", ["Taiwan"]), "KSC": ("KRW", ["South Korea"]),
    "TOR": ("CAD", ["Canada"]), "ASX": ("AUD", ["Australia"]),
    "SAU": ("SAR", ["Saudi Arabia"]), "NSI": ("INR", ["India"]),
    "SES": ("SGD", ["Singapore"]),
}

_fx_cache = {}

def usd_rate(currency):
    """Value of 1 unit of `currency` in USD, from Yahoo Finance."""
    if currency == "USD":
        return 1.0
    if currency == "GBp":
        # Yahoo reports marketCap in pounds even though the quote currency is GBp
        return usd_rate("GBP")
    if currency not in _fx_cache:
        hist = yf.Ticker(f"{currency}USD=X").history(period="5d")
        _fx_cache[currency] = float(hist["Close"].iloc[-1])
    return _fx_cache[currency]

def screener(exchange):
    """All companies on an exchange whose market cap (in local currency) exceeds the threshold."""
    minimum = THRESHOLD_USD / usd_rate(EXCHANGES[exchange][0]) * 0.9  # margin in case FX moves
    query = EQ("and", [EQ("eq", ["exchange", exchange]),
                       EQ("gt", ["intradaymarketcap", minimum])])
    quotes, offset = [], 0
    while True:
        r = yf.screen(query, size=250, offset=offset,
                      sortField="intradaymarketcap", sortAsc=False)
        quotes += r["quotes"]
        offset += 250
        if offset >= r["total"] or not r["quotes"]:
            return quotes

def normalize_name(q):
    n = (q.get("longName") or q.get("shortName") or q["symbol"]).lower()
    n = re.sub(r"[^a-z0-9 ]", " ", n)
    n = re.sub(r"\b(inc|corp|corporation|plc|ag|se|sa|nv|ltd|co|company|holding|holdings|group|class [a-c]|adr|spa|ab|asa|a s)\b", " ", n)
    return " ".join(n.split())

def update_universe():
    print("Updating the worldwide universe with market cap > $200B...")

    # 1) Yahoo screener per exchange, converted to USD
    candidates = {}
    for exchange in EXCHANGES:
        for q in screener(exchange):
            if re.match(r"0[0-9A-Z]{3}\.L$", q["symbol"]):
                continue  # London IOB lines (duplicate quotes of foreign companies)
            mcap, cur = q.get("marketCap"), q.get("currency")
            if not mcap or not cur:
                continue
            try:
                mcap_usd = mcap * usd_rate(cur)
            except Exception:
                continue
            if mcap_usd >= THRESHOLD_USD:
                candidates[q["symbol"]] = (q, mcap_usd)

    # 2) Group duplicate listings of the same company
    groups = {}
    for sym, (q, mcap_usd) in candidates.items():
        groups.setdefault(normalize_name(q), []).append((q, mcap_usd))

    # 3) Per company: if there are several listings, pick the one on its home exchange
    valid_tickers = {}
    for name, listings in groups.items():
        chosen = listings[0]
        if len(listings) > 1 or chosen[0]["exchange"] not in ("NMS", "NYQ"):
            country = None
            for q, _ in listings:
                try:
                    country = yf.Ticker(q["symbol"]).info.get("country")
                    break
                except Exception:
                    continue
            home = [l for l in listings if country in EXCHANGES[l[0]["exchange"]][1]]
            if home:
                chosen = home[0]
            elif len(listings) == 1:
                # secondary quote whose primary listing has a different name (e.g. GCP.DE)
                print(f"  [DISCARDED] {listings[0][0]['symbol']}: secondary listing of a {country} company")
                continue
            else:
                # no home exchange in the list: prefer the US one, otherwise the largest market cap
                chosen = max(listings, key=lambda l: (l[0]["exchange"] in ("NMS", "NYQ"), l[1]))
        q, mcap_usd = chosen
        valid_tickers[q["symbol"]] = round(mcap_usd / 1e9, 2)
        print(f"  [ACCEPTED] {q['symbol']}: ~${mcap_usd/1e9:.1f}B")

    valid_tickers = dict(sorted(valid_tickers.items(), key=lambda kv: -kv[1]))
    data = {
        "updated_at": datetime.date.today().isoformat(),
        "total": len(valid_tickers),
        "tickers": valid_tickers,
    }
    with open("tickers_200b.json", "w", encoding="utf-8") as f:
        json.dump(data, f, indent=4, ensure_ascii=False)
    print(f"\nSaved {len(valid_tickers)} tickers to 'tickers_200b.json'.")

if __name__ == "__main__":
    update_universe()
