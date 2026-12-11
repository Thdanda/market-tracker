#!/usr/bin/env python3
"""
Writes SYNTHETIC random-walk data through the real update pipeline so you can preview the
page before the first GitHub Action run. The first real run overwrites it (use mode "full").
Never publish this as real market data.
"""
import json, pathlib, random, sys
import numpy as np
import pandas as pd

sys.path.insert(0, str(pathlib.Path(__file__).parent))
import update as U

START = {"india": "2008-01-01", "developed": "2000-01-03", "emerging": "2005-01-03", "commodities": "2000-08-30", "currencies": "2003-12-01"}
BASE = {"sensex": 85000, "nifty50": 26000, "sp500": 6800, "gold": 4200, "silver": 55, "crude": 62, "brent": 66, "copper": 5.2, "usd": 90,
        "eur": 105, "gbp": 120, "jpy": 0.58, "cny": 12.6, "thb": 2.7, "myr": 21}

def fake(ins, period):
    rnd = np.random.default_rng(abs(hash(ins["id"])) % 2**32)
    days = pd.bdate_range(START[ins["group"]], U.NOW.strftime("%Y-%m-%d"))
    vol = {"fx": 0.0035, "commodity": 0.015}.get(ins["kind"], 0.011)
    drift = 0.0 if ins["kind"] == "fx" else 0.0003
    r = rnd.normal(drift, vol, len(days)); path = np.exp(np.cumsum(r)); path = path / path[-1]
    base = BASE.get(ins["id"]) or float(rnd.uniform(1500, 40000)) if ins["kind"] == "index" else BASE.get(ins["id"], 50)
    vals = path * base
    return {d.strftime("%Y-%m-%d"): float(v) for d, v in zip(days, vals)}

tickmap = {}
def fake_yahoo(ticker, period):
    for ins in INS:
        if ticker in ins["tickers"]:
            b = fake(ins, period)
            return b if period == "max" else dict(list(b.items())[-25:])
    return {}

INS = json.loads((U.DATA / "instruments.json").read_text())
U.fetch_yahoo = fake_yahoo
sys.argv = ["update.py", "--full"]
U.main()
sf = U.DATA / "summary.json"; j = json.loads(sf.read_text()); j["sample"] = True
sf.write_text(json.dumps(j, separators=(",", ":")))
print("sample flag set")
