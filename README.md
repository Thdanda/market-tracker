# Market Tracker

Static page + GitHub Action. The Action downloads daily closes after each market closes and commits them
to `data/`; the page (`index.html`) just reads those JSON files. No server, no API key.

Covers: 19 Indian indices, 5 developed + 9 emerging market indices, Gold / Silver / Copper / Brent (USD, INR, both),
Crude WTI (USD), and 12 currencies against INR.

## Set up (10 minutes)

1. Create a GitHub repo and push this folder to it.
2. **Settings → Actions → General → Workflow permissions →** "Read and write permissions".
3. **Actions → Update market data → Run workflow → mode: `check`.** It prints OK/FAIL for every ticker
   without writing anything. Fix any FAIL by editing the `tickers` list for that item in `data/instruments.json`
   (first working ticker wins). Nifty indices that fail on Yahoo automatically fall back to niftyindices.com.
4. Run the workflow again with mode **`full`**. This backfills the entire history (a few minutes) and commits it.
5. **Settings → Pages → Deploy from branch → `main` / root.** Your page is live at `https://<user>.github.io/<repo>/`.

After that it runs by itself (UTC, Mon–Fri plus one Tue–Sat catch-up):

| Cron (UTC) | IST | Finishes after the close of |
|---|---|---|
| 10:45 | 16:15 | India, Japan, China, Korea, Taiwan, UAE |
| 17:30 | 23:00 | Saudi Arabia, South Africa, UK, Switzerland, Poland |
| 22:30 | 04:00 | US, Canada, Brazil, Mexico, gold/silver/oil/copper futures |
| 00:20 | 05:50 | FX daily close, anything missed |

A bar is only stored once its market has closed (`close` field per instrument), so you never get a half-finished day.
Each run re-fetches the last month, so late corrections are picked up. Holidays simply produce no new bar.

## Notes

- Source is Yahoo Finance via `yfinance` (unofficial; occasionally rate-limits or renames symbols).
  Values can differ slightly from official exchange closes.
- Gold, silver, copper, Brent are front-month futures. INR = USD price × same-day USD/INR, in Indian units
  (gold ₹/10 g, silver ₹/kg, copper ₹/kg, Brent ₹/barrel). Import duty, GST and local premium are **not** included.
- Currencies are ₹ per 1 unit. If Yahoo has no direct pair, it is computed from the USD cross × USD/INR.
- GitHub pauses scheduled workflows after 60 days without repo activity; the data commits normally keep it active.
- `scripts/make_sample_data.py` writes synthetic data for a layout preview only. Do not publish it.
- Preview locally: `python -m http.server` in this folder, open http://localhost:8000.

## Adding an instrument

Add an entry to `data/instruments.json` (copy a similar one), run the workflow. The page picks it up automatically.
