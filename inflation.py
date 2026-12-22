"""Inflation outlook for the dashboard's Inflation outlook page -> docs/inflation.js (window.INFL)

Phase 1, United States, public data only:
  Kalshi         open CPI markets (public market data, no key): headline and core, y/y and m/m.
                 Each month is a ladder of "above K%" contracts. From the ladder:
                   p50        the market's median outcome, p25/p75 the middle half
                   oi, tight  open interest and how many strikes have a two-sided quote 10c wide or less
                 A contract "above 3.3%" pays on a published 3.4% or more, i.e. an unrounded 3.35% or
                 more, so each strike sits at K + 0.05.
  Cleveland Fed  daily inflation nowcast (CPI, core CPI, PCE, core PCE; m/m, y/y, quarterly annualised),
                 read from the tables on its public page.
TIPS breakevens already come from curves.py. Inflation swaps are licensed (LSEG) data: they reach the
dashboard only through the person's own Eikon board and must never be written here.

One snapshot a day is kept in data/inflation.json so the page can show how expectations moved.
A source that fails keeps its last good data (marked stale). Paces itself: at most every hour.

python inflation.py [--full]
"""
import html, json, os, re, sys, time, urllib.request
from datetime import datetime, timedelta, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
STORE = os.path.join(HERE, "data", "inflation.json")
OUT = os.path.join(HERE, "docs", "inflation.js")
UA = "Mozilla/5.0 (stir-news inflation page)"
VERSION = 1
EVERY_MIN = 55
KEEP_DAYS = 800
KALSHI = "https://api.elections.kalshi.com/trade-api/v2/markets?status=open&limit=1000&series_ticker="
SERIES = {"yoy": "KXCPIYOY", "mom": "KXCPI", "core_yoy": "KXCPICOREYOY", "core_mom": "KXCPICORE"}
CLEV = "https://www.clevelandfed.org/indicators-and-data/inflation-nowcasting"
MON = ["JAN", "FEB", "MAR", "APR", "MAY", "JUN", "JUL", "AUG", "SEP", "OCT", "NOV", "DEC"]
LONG = ["january", "february", "march", "april", "may", "june", "july", "august", "september", "october",
        "november", "december"]


def get(url):
    err = None
    for i in range(3):
        try:
            rq = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "application/json, text/html, */*"})
            with urllib.request.urlopen(rq, timeout=45) as r:
                return r.read().decode("utf-8", "replace")
        except Exception as e:  # noqa: BLE001
            err = e
            time.sleep(3 * (i + 1))
    raise err


def num(x):
    try:
        v = float(x)
        return v if v == v else None
    except Exception:  # noqa: BLE001
        return None


# ------------------------------------------------------------------ Kalshi
def ladder(markets):
    """[strike, bid, ask, open interest] sorted by strike, from one month's market objects"""
    out = []
    for m in markets:
        k = num(m.get("floor_strike"))
        if k is None or m.get("strike_type") not in ("greater", None):
            continue
        out.append([round(k, 2), num(m.get("yes_bid_dollars")), num(m.get("yes_ask_dollars")),
                    round(num(m.get("open_interest_fp")) or 0)])
    return sorted(out)


def implied(lad):
    """median and quartiles of the published figure from a ladder; None where the ladder doesn't reach"""
    pts = []
    for k, b, a, oi in lad:
        if b is None or a is None or a < b or a - b > 0.25:     # no usable two-sided quote
            continue
        w = 1.0 / max(a - b, 0.01)                              # tighter quotes count for more
        pts.append([k + 0.05, (a + b) / 2, w])
    if len(pts) < 3:
        return None
    # P(above) can only fall as the strike rises: pool any neighbours that disagree
    blk = []
    for x, p, w in pts:
        blk.append([p, w, [x]])
        while len(blk) > 1 and blk[-2][0] < blk[-1][0]:
            p2, w2, x2 = blk.pop()
            p1, w1, x1 = blk.pop()
            blk.append([(p1 * w1 + p2 * w2) / (w1 + w2), w1 + w2, x1 + x2])
    fit = [(x, p) for p, w, xs in blk for x in xs]

    def at(q):
        """the level with probability q of being exceeded"""
        eq = [x for x, p in fit if abs(p - q) < 1e-9]
        if eq:
            return round((eq[0] + eq[-1]) / 2, 3)
        for (x0, p0), (x1, p1) in zip(fit, fit[1:]):
            if p0 > q > p1:
                return round(x0 + (p0 - q) / (p0 - p1) * (x1 - x0), 3)
        return None
    return {"p50": at(0.5), "p25": at(0.75), "p75": at(0.25),
            "oi": sum(r[3] for r in lad),
            "tight": sum(1 for k, b, a, oi in lad if b is not None and a is not None and b > 0 and 0 <= a - b <= 0.1001)}


def kalshi(ticker, fetch=get):
    ev, cur = {}, ""
    for _ in range(10):
        j = json.loads(fetch(KALSHI + ticker + ("&cursor=" + cur if cur else "")))
        for m in j.get("markets", []):
            g = re.match(r"^" + ticker + r"-(\d\d)([A-Z]{3})$", m.get("event_ticker") or "")
            if g and g.group(2) in MON:
                ev.setdefault("20%s-%02d" % (g.group(1), MON.index(g.group(2)) + 1), []).append(m)
        cur = j.get("cursor") or ""
        if not cur:
            break
    out = []
    for month in sorted(ev):
        lad = ladder(ev[month])
        imp = implied(lad)
        if imp:
            close = min((m.get("close_time") or "9999") for m in ev[month])[:10]
            out.append(dict(imp, m=month, close=close, k=lad))
    return out


# ------------------------------------------------------------------ Cleveland Fed
def cleveland(page):
    """{"mom": [{"p": "2026-12", "cpi":, "ccpi":, "pce":, "cpce":, "upd": "12/21"}], "yoy": [...], "qtr": [...]}"""
    txt = lambda s: re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", s))).strip()
    out = {}
    for tb in re.findall(r"<table\b.*?</table>", page, re.S | re.I):
        low = txt(tb).lower()
        key = ("mom" if "month-over-month" in low else "yoy" if "year-over-year" in low
               else "qtr" if "quarterly annualized" in low else None)
        if not key or key in out:
            continue
        rows = []
        head = None
        for tr in re.findall(r"<tr\b.*?</tr>", tb, re.S | re.I):
            c = [txt(x) for x in re.findall(r"<t[hd]\b[^>]*>(.*?)</t[hd]>", tr, re.S | re.I)]
            if len(c) < 6:
                continue
            if c[1].upper() == "CPI":
                head = [x.lower() for x in c[1:5]]
                continue
            g = re.match(r"([A-Za-z]+) (\d{4})$", c[0])
            q = re.match(r"(\d{4}):?\s?Q(\d)$", c[0])
            if g and g.group(1).lower() in LONG:
                per = "%s-%02d" % (g.group(2), LONG.index(g.group(1).lower()) + 1)
            elif q:
                per = "%s-Q%s" % (q.group(1), q.group(2))
            else:
                continue
            if head != ["cpi", "core cpi", "pce", "core pce"]:
                raise ValueError("Cleveland Fed table columns changed: %s" % head)
            rows.append({"p": per, "cpi": num(c[1]), "ccpi": num(c[2]), "pce": num(c[3]), "cpce": num(c[4]), "upd": c[5]})
        if rows:
            out[key] = rows
    missing = [k for k in ("mom", "yoy", "qtr") if k not in out]
    if missing:
        raise ValueError("Cleveland Fed tables not found: " + ", ".join(missing))
    return out


# ------------------------------------------------------------------ main
def main(fetch=get, now=None):
    now = now or datetime.now(timezone.utc)
    st = json.load(open(STORE)) if os.path.exists(STORE) else {}
    if ("--full" not in sys.argv and st.get("version") == VERSION and os.path.exists(OUT)
            and time.time() - st.get("ran", 0) < EVERY_MIN * 60):
        print("inflation: paced, skipping")
        return
    errors, us, got = [], st.get("us", {}), st.get("got", {})
    stamp = now.strftime("%Y-%m-%dT%H:%MZ")
    for key, tk in SERIES.items():
        try:
            r = kalshi(tk, fetch)
            if not r:
                raise ValueError("no open markets with prices")
            us[key], got[key] = r, stamp
        except Exception as e:  # noqa: BLE001
            errors.append("Kalshi %s: %s" % (tk, str(e)[:120]))
    try:
        us["clev"], got["clev"] = cleveland(fetch(CLEV)), stamp
    except Exception as e:  # noqa: BLE001
        errors.append("Cleveland Fed: " + str(e)[:140])

    # one snapshot a day (the last run of the UTC day wins), only of what was read in this run
    day, snap = now.strftime("%Y-%m-%d"), {}
    for key in SERIES:
        if got.get(key) == stamp:
            snap[key] = {r["m"]: r["p50"] for r in us[key] if r["p50"] is not None}
    if got.get("clev") == stamp:
        snap["clev"] = {k: {r["p"]: [r["cpi"], r["ccpi"], r["pce"], r["cpce"]] for r in us["clev"][k]} for k in ("mom", "yoy")}
    hist = st.get("hist", {})
    if snap:
        hist[day] = dict(hist.get(day, {}), **snap)
    cut = (now - timedelta(days=KEEP_DAYS)).strftime("%Y-%m-%d")
    hist = {d: v for d, v in hist.items() if d >= cut}

    st = {"version": VERSION, "ran": time.time(), "us": us, "got": got, "hist": hist}
    os.makedirs(os.path.dirname(STORE), exist_ok=True)
    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    json.dump(st, open(STORE, "w"), separators=(",", ":"))
    out = {"built": now.strftime("%Y-%m-%dT%H:%M:%SZ"), "version": VERSION, "got": got, "us": us, "hist": hist,
           "health": {"errors": errors}}
    open(OUT, "w").write("window.INFL = " + json.dumps(out, separators=(",", ":")) + ";\n")
    print("inflation:", {k: len(us.get(k, [])) for k in SERIES}, "cleveland" if got.get("clev") == stamp else "no cleveland", errors)


if __name__ == "__main__":
    main()
