#!/usr/bin/env python3
"""
Daily updater for the Market Tracker.

  python scripts/update.py            # incremental update (first run = full history backfill)
  python scripts/update.py --full     # re-download full history for everything
  python scripts/update.py --check    # test every ticker, write nothing
  python scripts/update.py --only nifty50,gold

Source: Yahoo Finance (via yfinance). Nifty indices fall back to niftyindices.com
if none of the Yahoo tickers return data.
"""
import argparse, datetime as dt, json, math, pathlib, re, sys, time

import pandas as pd
import requests
import yfinance as yf

ROOT = pathlib.Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
SERIES = DATA / "series"
NOW = dt.datetime.now(dt.timezone.utc)
TODAY = NOW.strftime("%Y-%m-%d")


BUF = []


def log(*a):
    msg = " ".join(str(x) for x in a)
    BUF.append(msg.strip())
    print(msg, flush=True)


# ---------------------------------------------------------------- fetchers
def fetch_yahoo(ticker, period):
    for attempt in range(3):
        try:
            df = yf.Ticker(ticker).history(period=period, interval="1d", auto_adjust=False, actions=False)
            if df is not None and not df.empty:
                s = df["Close"].dropna()
                return {d.strftime("%Y-%m-%d"): float(v) for d, v in s.items() if v and v > 0}
        except Exception as e:  # network hiccup, delisted symbol, etc.
            log(f"    yahoo {ticker} attempt {attempt + 1}: {type(e).__name__}: {e}")
        time.sleep(2 * (attempt + 1))
    return {}


def fetch_niftyindices(name, start):
    """Fallback for NSE indices. Pulls daily closes from niftyindices.com in <=1-year chunks."""
    url = "https://www.niftyindices.com/Backpage.aspx/getHistoricaldatatabletoString"
    s = requests.Session()
    hdr = {
        "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 Chrome/124 Safari/537.36",
        "Content-Type": "application/json; charset=UTF-8",
        "X-Requested-With": "XMLHttpRequest",
        "Origin": "https://www.niftyindices.com",
        "Referer": "https://www.niftyindices.com/reports/historical-data",
    }
    try:
        s.get("https://www.niftyindices.com/reports/historical-data", headers=hdr, timeout=20)
    except Exception:
        pass
    out, a, end = {}, start, NOW.date()
    while a <= end:
        b = min(a + dt.timedelta(days=360), end)
        info = "{'name':'%s','startDate':'%s','endDate':'%s','indexName':'%s'}" % (
            name, a.strftime("%d-%b-%Y"), b.strftime("%d-%b-%Y"), name)
        try:
            r = s.post(url, headers=hdr, data=json.dumps({"cinfo": info}), timeout=30)
            if r.status_code != 200:
                log(f"    niftyindices HTTP {r.status_code}: {r.text[:100]!r}")
            rows = json.loads(r.json()["d"])
            for row in rows:
                d = dt.datetime.strptime(row["HistoricalDate"], "%d %b %Y").strftime("%Y-%m-%d")
                v = float(str(row["CLOSE"]).replace(",", ""))
                if v > 0:
                    out[d] = v
        except Exception as e:
            log(f"    niftyindices chunk {a}: {type(e).__name__}: {e}")
        a = b + dt.timedelta(days=1)
        time.sleep(0.5)
    return out


# ---------------------------------------------------------------- helpers

def _norm(n):
    return re.sub(r"[^A-Z0-9]", "", str(n).upper().replace("&", "AND"))


def fetch_nse_archive(name, start):
    """NSE publishes one CSV per trading day with the closing value of EVERY index. Static files, no cookies needed."""
    from concurrent.futures import ThreadPoolExecutor
    hdr = {"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 Chrome/124 Safari/537.36", "Accept": "text/csv,*/*"}
    want = _norm(name)

    def one(day):
        url = f"https://archives.nseindia.com/content/indices/ind_close_all_{day.strftime('%d%m%Y')}.csv"
        try:
            r = requests.get(url, headers=hdr, timeout=15)
        except Exception as e:
            return day, "err", f"{type(e).__name__}: {e}"
        if r.status_code != 200:
            return day, "no", r.status_code
        lines = r.text.strip().splitlines()
        if len(lines) < 2:
            return day, "no", "empty"
        hdrs = [h.strip().lower() for h in lines[0].split(",")]
        try:
            ni = hdrs.index("index name"); ci = next(i for i, h in enumerate(hdrs) if h.startswith("closing"))
        except Exception:
            return day, "err", "unexpected columns: " + lines[0][:80]
        for ln in lines[1:]:
            f = [x.strip().strip('"') for x in ln.split(",")]
            if len(f) > ci and _norm(f[ni]) == want:
                try:
                    return day, "ok", float(f[ci])
                except ValueError:
                    return day, "no", "bad number"
        return day, "none", None          # file exists but the index is not in it

    today = NOW.date()
    days = [start + dt.timedelta(days=i) for i in range((today - start).days + 1)]
    days = [d for d in days if d.weekday() < 5]
    # probe the most recent week first so we fail fast if the host is unreachable
    probe = [one(d) for d in days[-6:]]
    if not any(r[1] in ("ok", "none") for r in probe):
        log("    nse archive unreachable: " + "; ".join(f"{r[0]}:{r[2]}" for r in probe[:3]))
        return {}
    if not any(r[1] == "ok" for r in probe):
        log(f"    nse archive reachable but index name {name!r} not found in recent files")
        return {}
    res = probe + list(ThreadPoolExecutor(max_workers=8).map(one, days[:-6]))
    return {r[0].strftime("%Y-%m-%d"): r[2] for r in res if r[1] == "ok" and r[2] > 0}


def fetch_frankfurter(code, start):
    """ECB reference rates via frankfurter.dev (free, no key). Used only if Yahoo has no usable pair."""
    from concurrent.futures import ThreadPoolExecutor
    end = NOW.date()
    spans, a = [], start
    while a <= end:
        b = min(a + dt.timedelta(days=80), end); spans.append((a, b)); a = b + dt.timedelta(days=1)

    def one(sp):
        url = f"https://api.frankfurter.dev/v1/{sp[0]}..{sp[1]}"
        for attempt in range(4):
            try:
                r = requests.get(url, params={"base": code, "symbols": "INR"}, timeout=20,
                                 headers={"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) Chrome/124 Safari/537.36", "Accept": "application/json"})
                if r.status_code == 200:
                    return {d: float(v["INR"]) for d, v in r.json().get("rates", {}).items() if "INR" in v}
                log(f"    frankfurter HTTP {r.status_code}: {r.text[:80]!r}")
            except Exception as e:
                log(f"    frankfurter {sp[0]}: {type(e).__name__}: {e}")
            time.sleep(2 * (attempt + 1))
        return {}
    out = {}
    for part in ThreadPoolExecutor(max_workers=2).map(one, spans):
        out.update(part)
    return out


def fetch_stooq(sym):
    """Fallback CSV source (daily closes, full history)."""
    try:
        r = requests.get("https://stooq.com/q/d/l/", params={"s": sym, "i": "d"}, timeout=30,
                         headers={"User-Agent": "Mozilla/5.0"})
        lines = r.text.strip().splitlines()
        if not lines or not lines[0].lower().startswith("date"):
            log(f"    stooq {sym}: unexpected reply: {r.text[:80]!r}")
            return {}
        hdr = lines[0].lower().split(","); ci = hdr.index("close")
        out = {}
        for ln in lines[1:]:
            f = ln.split(",")
            try:
                v = float(f[ci])
                if v > 0: out[f[0]] = v
            except Exception:
                pass
        return out
    except Exception as e:
        log(f"    stooq {sym}: {type(e).__name__}: {e}")
        return {}


def _name_ok(ins, q):
    """Only accept a search hit whose name really matches the instrument (guards against e.g. Midcap vs Smallcap)."""
    hay = " ".join(str(q.get(k, "")) for k in ("shortname", "longname", "symbol")).lower().replace("_", " ")
    need = ins.get("match") or [w for w in re.split(r"[^a-z0-9]+", ins["name"].lower()) if w and w not in ("and", "the", "index")]
    return all(any(alt in hay for alt in n.split("|")) for n in need)


def discover_yahoo(ins, period):
    """Search Yahoo by name; use the first hit that matches and returns data. Logs the symbol so it can be pinned."""
    try:
        quotes = yf.Search(ins.get("q") or ins["name"], max_results=10, news_count=0).quotes
    except Exception as e:
        log(f"    yahoo search failed: {type(e).__name__}: {e}")
        return {}, None
    cand = [q for q in quotes if q.get("symbol")]
    log("    search hits: " + "; ".join(f"{q['symbol']} [{q.get('shortname') or q.get('longname')}]" for q in cand[:8]))
    for q in cand:
        if _name_ok(ins, q):
            bars = fetch_yahoo(q["symbol"], period)
            if bars:
                log(f"    >>> discovered {q['symbol']} for {ins['id']} – add it to tickers in data/instruments.json to pin it")
                return bars, q["symbol"]
    return {}, None

def drop_unfinished(bars, close_hhmm):
    """Never store a bar that is still forming. `close_hhmm` = UTC time after which today's bar is final."""
    now_hm = NOW.strftime("%H:%M")
    return {d: v for d, v in bars.items() if d < TODAY or (d == TODAY and now_hm >= close_hhmm)}


def despike(bars):
    """Remove isolated bad ticks: a point >20% away from both neighbours while the neighbours agree."""
    ds = sorted(bars)
    bad = set()
    for i in range(1, len(ds) - 1):
        p, c, n = bars[ds[i - 1]], bars[ds[i]], bars[ds[i + 1]]
        if abs(p / n - 1) < 0.10 and abs(c / p - 1) > 0.20 and abs(c / n - 1) > 0.20:
            bad.add(ds[i])
    return {d: v for d, v in bars.items() if d not in bad}


def load_existing(iid):
    f = SERIES / f"{iid}.json"
    if f.exists():
        try:
            j = json.loads(f.read_text())
            return dict(zip(j["d"], j["c"]))
        except Exception:
            pass
    return {}


def ffill_lookup(fx_bars):
    ds = sorted(fx_bars)
    def get(d):
        lo, hi = 0, len(ds)
        while lo < hi:
            m = (lo + hi) // 2
            if ds[m] <= d: lo = m + 1
            else: hi = m
        return fx_bars[ds[lo - 1]] if lo else None
    return get


def pct_returns(dates, vals):
    """1D/1W/1M/3M/6M/YTD absolute; 1Y absolute; 3Y/5Y/10Y CAGR. None when history is too short."""
    if len(vals) < 2:
        return {}
    s = pd.Series(vals, index=pd.to_datetime(dates))
    last_t, last = s.index[-1], s.iloc[-1]

    def at(target, tol_days=7):
        i = s.index.searchsorted(target, side="right") - 1
        if i < 0 or s.index[0] > target + pd.Timedelta(days=tol_days):
            return None
        return s.index[i], s.iloc[i]

    def absr(target):
        b = at(target)
        return None if b is None else (last / b[1] - 1) * 100

    def cagr(months):
        b = at(last_t - pd.DateOffset(months=months))
        if b is None: return None
        yrs = (last_t - b[0]).days / 365.25
        return None if yrs <= 0 else ((last / b[1]) ** (1 / yrs) - 1) * 100

    ytd_base = s[s.index < pd.Timestamp(year=last_t.year, month=1, day=1)]
    r = {
        "d1": (last / s.iloc[-2] - 1) * 100,
        "w1": absr(last_t - pd.Timedelta(days=7)),
        "m1": absr(last_t - pd.DateOffset(months=1)),
        "m3": absr(last_t - pd.DateOffset(months=3)),
        "m6": absr(last_t - pd.DateOffset(months=6)),
        "ytd": (last / ytd_base.iloc[-1] - 1) * 100 if len(ytd_base) else None,
        "y1": absr(last_t - pd.DateOffset(years=1)),
        "y3": cagr(36), "y5": cagr(60), "y10": cagr(120),
    }
    return {k: (None if v is None or not math.isfinite(v) else round(float(v), 2)) for k, v in r.items()}


def summarise(dates, vals, dec):
    last_t = pd.Timestamp(dates[-1])
    yr = [v for d, v in zip(dates, vals) if pd.Timestamp(d) > last_t - pd.DateOffset(years=1)]
    return {
        "v": round(vals[-1], dec), "prev": round(vals[-2], dec) if len(vals) > 1 else None,
        "r": pct_returns(dates, vals),
        "w52": [round(min(yr), dec), round(max(yr), dec)],
        "spark": [round(v, dec) for v in vals[-45:]],
    }


# ---------------------------------------------------------------- per instrument
def get_bars(ins, full):
    existing = {} if full else load_existing(ins["id"])
    period = "1mo" if existing else "max"
    tried = []
    bars, src = {}, None
    for t in ins["tickers"]:
        tried.append(t)
        bars = fetch_yahoo(t, period)
        if bars:
            src = t
            break
    if not bars and ins.get("cross"):                         # build INR cross from a USD pair
        c = ins["cross"]; code = ins.get("code", "")
        alts = [c["ticker"]] + ([f"{code}=X", f"USD{code}=X"] + (["CNH=X"] if code == "CNY" else []) if c["inv"] else [])
        u = fetch_yahoo("USDINR=X", period)
        for t in dict.fromkeys(alts):
            tried.append(t + "×USDINR")
            x = fetch_yahoo(t, period)
            if x and u:
                g = ffill_lookup(u)
                bars = {d: (1 / v if c["inv"] else v) * g(d) for d, v in x.items() if g(d)}
                src = t + " × USDINR=X"
                break
    if not bars and ins["kind"] == "fx" and ins.get("code") and ins["code"] != "INR":
        tried.append("frankfurter:" + ins["code"])
        f0 = (dt.date.fromisoformat(max(existing)) - dt.timedelta(days=10)) if existing else dt.date(2010, 1, 1)
        bars = fetch_frankfurter(ins["code"], f0)
        if bars:
            src = "frankfurter.dev (ECB)"
    if not bars and ins.get("stooq"):
        tried.append("stooq:" + ins["stooq"])
        bars = fetch_stooq(ins["stooq"])
        if bars:
            src = "stooq.com"
    if not bars and ins.get("nse"):
        tried.append("nse-archive:" + ins["nse"])
        a0 = (dt.date.fromisoformat(max(existing)) - dt.timedelta(days=10)) if existing else dt.date(ins.get("nse_from_year", 2019), 1, 1)
        bars = fetch_nse_archive(ins["nse"], a0)
        if bars:
            src = "nseindia.com archive"
    if not bars and ins.get("nse"):
        tried.append("niftyindices:" + ins["nse"])
        start = (dt.date.fromisoformat(max(existing)) - dt.timedelta(days=10)) if existing else dt.date(2010, 1, 1)
        bars = fetch_niftyindices(ins["nse"], start)
        if bars:
            src = "niftyindices.com"
    if not bars and ins["kind"] != "commodity":
        tried.append("yahoo-search")
        bars, found = discover_yahoo(ins, period)
        if bars:
            src = found + " (auto)"
    return existing, drop_unfinished(bars, ins.get("close", "23:59")), src, tried


def process(ins, usdinr_get, full, check):
    iid = ins["id"]
    BUF.clear()
    existing, bars, src, tried = get_bars(ins, full)
    if check:
        if bars:
            d = max(bars); log(f"  OK   {iid:<14} {src:<28} {d}  {bars[d]:.4f}")
        else:
            log(f"  FAIL {iid:<14} tried: {', '.join(tried)}")
        return None
    if not bars and not existing:
        log(f"  FAIL {iid}: no data (tried {', '.join(tried)})")
        return {"id": iid, "failed": True, "tried": tried, "why": [m for m in BUF if m][-10:]}
    merged = despike({**existing, **bars})
    dates = sorted(merged)
    vals = [merged[d] for d in dates]
    dec = ins["dec"]
    out = {"id": iid, "src": src or "cached", "d": dates, "c": [round(v, 4 if dec == 4 or ins.get("dec_usd") == 4 else dec) for v in vals]}
    entry = {"id": iid, "src": src or "cached", "asof": dates[-1], "first": dates[0], "n": len(dates)}
    entry["p"] = summarise(dates, vals, 4 if ins.get("dec_usd") == 4 else dec)
    if ins.get("dual") and usdinr_get:
        inr = []
        for d, v in zip(dates, vals):
            fx = usdinr_get(d)
            inr.append(round(v * fx * ins["inr_mult"], 2) if fx else None)
        keep = [(d, v) for d, v in zip(dates, inr) if v]
        out["i"] = [v for _, v in zip(dates, inr)]           # same length as d (null where no FX yet)
        entry["i"] = summarise([d for d, _ in keep], [v for _, v in keep], 2)
    (SERIES / f"{iid}.json").write_text(json.dumps(out, separators=(",", ":")))
    log(f"  ok   {iid:<14} {entry['src']:<28} {dates[-1]}  {vals[-1]:,.4f}  ({len(dates)} days)")
    return entry


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--full", action="store_true")
    ap.add_argument("--check", action="store_true")
    ap.add_argument("--only", default="")
    a = ap.parse_args()
    SERIES.mkdir(parents=True, exist_ok=True)
    ins_all = json.loads((DATA / "instruments.json").read_text())
    only = set(filter(None, a.only.split(",")))
    todo = [i for i in ins_all if not only or i["id"] in only]
    todo.sort(key=lambda i: i["id"] != "usd")                # USDINR first: commodities need it
    usdinr_get = None
    old = {}
    sf = DATA / "summary.json"
    if sf.exists():
        try:
            j = json.loads(sf.read_text())
            if j.get("sample"):          # synthetic preview data: never merge real bars into it
                a.full = True
            else:
                old = j.get("items", {})
        except Exception:
            pass
    items, failed, why = dict(old), [], {}
    log(f"Updating {len(todo)} instruments at {NOW:%Y-%m-%d %H:%M} UTC")
    for ins in todo:
        e = process(ins, usdinr_get, a.full, a.check)
        if a.check: continue
        if e is None: continue
        if e.get("failed"):
            failed.append(ins["id"]); why[ins["id"]] = {"tried": e["tried"], "log": e["why"]}; continue
        items[ins["id"]] = e
        if ins["id"] == "usd":
            s = json.loads((SERIES / "usd.json").read_text())
            usdinr_get = ffill_lookup(dict(zip(s["d"], s["c"])))
    if a.check:
        return
    # drop summary rows for instruments that no longer exist in the config
    items = {k: v for k, v in items.items() if any(i["id"] == k for i in ins_all)}
    summary = {"updated": NOW.strftime("%Y-%m-%dT%H:%M:%SZ"), "failed": failed, "failed_info": why, "items": items}
    sf.write_text(json.dumps(summary, separators=(",", ":")))
    log(f"Done. {len(items)} ok, {len(failed)} failed: {failed}")
    if len(failed) > len(todo) / 2:
        sys.exit(1)


if __name__ == "__main__":
    main()
