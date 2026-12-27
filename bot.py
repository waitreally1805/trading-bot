"""Paper trading: 200 EUR al mese (virtuali), meta' SPY e meta' BTC, regola media 50 giorni."""
import json, math, os, sys, time
from datetime import datetime, timedelta, timezone
from pathlib import Path
import requests

MONTHLY_EUR = 200
ASSETS = {"SPY": False, "BTC/USD": True}   # True = crypto
FEE = 0.0025                               # commissione crypto
TRADE = "https://paper-api.alpaca.markets/v2"  # solo conto di prova
DATA = "https://data.alpaca.markets"
STATE = Path("state.json")

def api(method, url, **kw):
    h = {"APCA-API-KEY-ID": os.environ["ALPACA_KEY"], "APCA-API-SECRET-KEY": os.environ["ALPACA_SECRET"]}
    r = requests.request(method, url, headers=h, timeout=30, **kw)
    r.raise_for_status()
    return r.json() if r.content else None

def market(symbol, crypto, today):
    """Ultimo prezzo e media delle 50 chiusure precedenti."""
    base = f"{DATA}/v1beta3/crypto/us" if crypto else f"{DATA}/v2/stocks"
    p = {"symbols": symbol, "timeframe": "1Day", "limit": 1000,
         "start": str(today - timedelta(days=150))}
    q = {"symbols": symbol}
    if not crypto:
        p.update(feed="iex", adjustment="all"); q["feed"] = "iex"
    bars = api("GET", f"{base}/bars", params=p)["bars"][symbol]
    closes = [b["c"] for b in bars if b["t"][:10] < str(today)][-50:]
    if len(closes) < 50:
        raise RuntimeError(f"Dati insufficienti per {symbol}")
    path = "latest/trades" if crypto else "trades/latest"
    return api("GET", f"{base}/{path}", params=q)["trades"][symbol]["p"], sum(closes) / 50

def signal(price, sma):
    # margine dell'1% per non comprare/vendere di continuo
    return "buy" if price > sma * 1.01 else "sell" if price < sma * 0.99 else None

def order(symbol, crypto, side, **size):
    o = api("POST", f"{TRADE}/orders", json={"symbol": symbol, "side": side, "type": "market",
            "time_in_force": "gtc" if crypto else "day", **size})
    url = f"{TRADE}/orders/{o['id']}"
    for _ in range(15):
        o = api("GET", url)
        if o["status"] in ("filled", "canceled", "expired", "rejected"):
            break
        time.sleep(2)
    else:
        try: api("DELETE", url)
        except requests.HTTPError: pass
        time.sleep(2)
        o = api("GET", url)
    return float(o["filled_qty"] or 0), float(o["filled_avg_price"] or 0)

def floor(x, d):
    return math.floor(x * 10**d) / 10**d

def main():
    now = datetime.now(timezone.utc)
    s = json.loads(STATE.read_text()) if STATE.exists() else {
        "month": "", "eur": 0, "usd": 0, "log": [],
        "assets": {a: {"cash": 0, "qty": 0, "hold": 0} for a in ASSETS}}
    data = {a: market(a, c, now.date()) for a, c in ASSETS.items()}
    save = lambda: STATE.write_text(json.dumps(s, indent=1))

    if s["month"] != now.strftime("%Y-%m"):
        rate = requests.get("https://api.frankfurter.dev/v1/latest?base=EUR&symbols=USD",
                            timeout=30).json()["rates"]["USD"]
        usd = MONTHLY_EUR * rate
        for a, crypto in ASSETS.items():
            x = s["assets"][a]
            x["cash"] += usd / 2
            x["hold"] += usd / 2 * (1 - FEE * crypto) / data[a][0]  # confronto: compra e tieni
        s.update(month=now.strftime("%Y-%m"), eur=s["eur"] + MONTHLY_EUR, usd=s["usd"] + usd)
        save()

    stocks_open = api("GET", f"{TRADE}/clock")["is_open"]
    for a, crypto in ASSETS.items():
        x, (price, sma) = s["assets"][a], data[a]
        side = signal(price, sma)
        if not (crypto or stocks_open):
            continue
        if side == "buy" and x["cash"] >= 10:
            qty, px = order(a, crypto, "buy", notional=str(floor(x["cash"], 2)))
            x["cash"] -= qty * px
            x["qty"] += qty * (1 - FEE * crypto)
        elif side == "sell" and x["qty"] * price >= 10:
            held = {p["symbol"]: float(p["qty_available"]) for p in api("GET", f"{TRADE}/positions")}
            amount = floor(min(x["qty"], held.get(a.replace("/", ""), 0)), 9)
            if amount <= 0:
                continue
            qty, px = order(a, crypto, "sell", qty=f"{amount:.9f}")
            x["cash"] += qty * px * (1 - FEE * crypto)
            x["qty"] = max(x["qty"] - qty, 0)
        else:
            continue
        if qty:
            s["log"].append(f"{now:%Y-%m-%d %H:%M} {side} {a} {qty:.6f} a {px:.2f}$")
            save()

    value = sum(x["cash"] + x["qty"] * data[a][0] for a, x in s["assets"].items())
    hold = sum(x["hold"] * data[a][0] for a, x in s["assets"].items())
    pct = lambda v: (v / s["usd"] - 1) * 100
    report = (f"# Risultati ({now:%d/%m/%Y %H:%M} UTC)\n\n"
              f"Versato: {s['eur']} EUR = {s['usd']:.2f} $\n\n"
              f"- Bot: {value:.2f} $ ({pct(value):+.2f}%)\n"
              f"- Compra e tieni: {hold:.2f} $ ({pct(hold):+.2f}%)\n\n"
              "## Cosa possiede ora\n\n" +
              "".join(f"- {a}: {x['qty']:.6f} (valore {x['qty'] * data[a][0]:.2f} $), "
                      f"liquidi {x['cash']:.2f} $\n" for a, x in s["assets"].items()) +
              "\n## Ultime operazioni\n\n" + "".join(f"- {l}\n" for l in s["log"][-20:]))
    # un punto al giorno per i grafici, piu' la situazione attuale
    s["history"] = [h for h in s.get("history", []) if h[0] != str(now.date())]
    s["history"].append([str(now.date()), round(s["usd"], 2), round(value, 2), round(hold, 2)])
    s["updated"] = f"{now:%d/%m/%Y %H:%M} UTC"
    s["prices"] = {a: data[a][0] for a in ASSETS}
    Path("REPORT.md").write_text(report)
    save()
    print(report)

def check():
    assert signal(102, 100) == "buy" and signal(98, 100) == "sell" and signal(100.5, 100) is None
    assert floor(1.239, 2) == 1.23
    print("ok")

if __name__ == "__main__":
    check() if "--check" in sys.argv else main()
