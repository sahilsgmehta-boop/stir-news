"""
Credit spreads collector -> docs/credit.js (the dashboard's Credit page)

Free, public sources only, no keys:

  FRED (Moody's)            Baa and Aaa corporate yields minus the 10y Treasury, daily since the 1980s.
  Federal Reserve           GZ credit spread and excess bond premium, monthly since 1973.
  FRED (ICE BofA indices)   US investment grade + by rating, US high yield + by rating,
                            euro high yield, EM corporates (OAS, daily, about 3 years of history -
                            ICE limits FRED to 3 years since April 2026). US AA financial
                            commercial paper vs 3M bill. FRED drops requests that look like a
                            browser or a bot from cloud machines, but answers a plain curl
                            user agent (tested 4 Dec 2026), so that is what is sent.
  ECB data portal           CISS (Composite Indicator of Systemic Stress, daily) for the euro area,
                            Germany, France, Italy, Spain, the US and the UK; SovCISS (sovereign
                            stress, daily) for Germany, France, Italy, Spain.
  Bank of Canada (Valet)    Canadian financial stress index (monthly).
  SNB data portal           CHF bond spot rates by borrower category vs the Confederation curve
                            (monthly): bank, corporate A and BBB, canton spreads, 5 years.
  RBA (tables F3, F2.1)     Australian non-financial corporate A and BBB 5y yields less the 5y
                            government bond yield (monthly).

Each series keeps its last good data if a source does not answer (for up to 3 days). History goes back
to 1997 where the source has it; credit.js carries daily points for the last ~3 years and weekly before.
The ICE series are only served for 3 years, so every day fetched is kept and their history grows.
The script paces itself: a full refresh every 3 hours, otherwise it exits.

    python credit.py           # normal (paced) run
    python credit.py --full    # ignore the pacing
"""

import csv
import io
import json
import os
import re
import sys
import time
import urllib.request
from datetime import datetime, timedelta, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(HERE, "docs", "credit.js")
STORE = os.path.join(HERE, "data", "credit_store.json")
VERSION = 2
EVERY_HOURS = 3
NOW = datetime.now(timezone.utc)
HIST = "1997-01-01"                                                       # history fetched where the source has it
START = HIST
START_M = HIST
DAILY_FULL = (NOW - timedelta(days=3 * 365 + 40)).strftime("%Y-%m-%d")    # daily points kept daily; older ones weekly in credit.js
UA_FRED = "curl/8.5"
UA = "Mozilla/5.0 (compatible; stir-news/1.0; +https://github.com)"
health = {"requests": 0, "errors": []}


def get(url, ua=UA, timeout=60):
    health["requests"] += 1
    for attempt in (1, 2):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": ua, "Accept": "*/*"})
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return r.read().decode("utf-8-sig", "replace")
        except Exception:
            if attempt == 1:
                time.sleep(4)
                continue
            raise


def num(x):
    try:
        v = float(str(x).replace(",", "").strip())
        return v if v == v else None
    except Exception:
        return None


# ---------------------------------------------------------------- sources
def fred(sid):
    t = get("https://fred.stlouisfed.org/graph/fredgraph.csv?id=" + sid, ua=UA_FRED, timeout=60)
    out = []
    for line in t.splitlines()[1:]:
        p = line.split(",")
        if len(p) >= 2 and re.match(r"\d{4}-\d\d-\d\d$", p[0]) and p[0] >= START:
            v = num(p[1])
            if v is not None:
                out.append((p[0], v))
    if not out:
        raise ValueError("no data")
    return out


def ecb(key, start=START):
    flow, rest = key.split("/", 1)
    t = get("https://data-api.ecb.europa.eu/service/data/%s/%s?format=csvdata&startPeriod=%s" % (flow, rest, start), timeout=90)
    rows = list(csv.reader(io.StringIO(t)))
    h = rows[0]
    it, iv = h.index("TIME_PERIOD"), h.index("OBS_VALUE")
    out = [(r[it], round(num(r[iv]), 4)) for r in rows[1:] if len(r) > iv and num(r[iv]) is not None]
    if not out:
        raise ValueError("no data")
    return sorted(out)


def boc(series):
    j = json.loads(get("https://www.bankofcanada.ca/valet/observations/%s/json?start_date=%s" % (series, START_M), timeout=60))
    out = []
    for o in j.get("observations", []):
        v = num((o.get(series) or {}).get("v"))
        if v is not None:
            out.append((o["d"][:7], v))
    if not out:
        raise ValueError("no data")
    return sorted(out)


_snb = {}
def snb_spot(cat, mat):
    """SNB cube rendeiduebm: monthly spot rates of CHF bonds by borrower category ('CHF' = Confederation)."""
    if "rows" not in _snb:
        t = get("https://data.snb.ch/api/cube/rendeiduebm/data/csv/en", timeout=90)
        rows = {}
        for line in t.splitlines():
            p = [x.strip('"') for x in line.split(";")]
            if len(p) == 4 and re.match(r"\d{4}-\d\d$", p[0]):
                v = num(p[3])
                if v is not None:
                    rows[(p[1], p[2], p[0])] = v
        _snb["rows"] = rows
    rows = _snb["rows"]
    return sorted((d, v) for (c, m, d), v in rows.items() if c == cat and m == mat and d >= START_M[:7])


def snb_spread(cat, mat="5J"):
    a = dict(snb_spot(cat, mat))
    b = dict(snb_spot("CHF", mat))
    out = [(d, round((a[d] - b[d]) * 100, 1)) for d in sorted(a) if d in b]
    if not out:
        raise ValueError("no data for " + cat)
    return out


_rba = {}
def _rba_table(name):
    if name not in _rba:
        t = get("https://www.rba.gov.au/statistics/tables/csv/%s-data.csv" % name, timeout=60)
        rows = list(csv.reader(io.StringIO(t)))
        title = next(r for r in rows if r and r[0].strip() == "Title")
        _rba[name] = (rows, [c.replace("\u2013", "-") for c in title])
    return _rba[name]


def _rba_col(name, pattern):
    rows, title = _rba_table(name)
    pick = next((i for i, c in enumerate(title) if re.search(pattern, c)), None)
    if pick is None:
        raise ValueError("%s column not found (%s): %s" % (name, pattern, " | ".join(title[:14])))
    out = {}
    for r in rows:
        if len(r) <= pick or not r[0].strip() or not r[0].strip()[0].isdigit() and not r[0].strip()[:3].isalpha():
            continue
        d = None
        for fmt in ("%d-%b-%Y", "%d/%m/%Y", "%b-%Y", "%Y-%m-%d", "%d-%b-%y", "%b %Y"):
            try:
                d = datetime.strptime(r[0].strip(), fmt).strftime("%Y-%m")
                break
            except ValueError:
                pass
        v = num(r[pick])
        if d and v is not None:
            out[d] = v
    return out


def rba_f3(rating):
    """RBA F3 non-financial corporate 5-year yield (A or BBB) minus the 5-year Australian Government
    bond yield (F2.1), both monthly, in bp. F3 itself carries yields, not spreads."""
    y = _rba_col("f3", r"\b%s-rated bonds - Yield - 5 year" % rating)
    g = _rba_col("f2.1", r"(Australian|Commonwealth) Government.*\b5 year")
    out = [(d, round((y[d] - g[d]) * 100, 1)) for d in sorted(y) if d in g and d >= START_M[:7]]
    if not out:
        raise ValueError("no overlapping data")
    return out


_ebp = {}
def fed_ebp(col):
    """Federal Reserve: Gilchrist-Zakrajsek credit spread and excess bond premium (monthly, %, since 1973)."""
    if "rows" not in _ebp:
        t = get("https://www.federalreserve.gov/econres/notes/feds-notes/ebp_csv.csv", timeout=60)
        _ebp["rows"] = list(csv.DictReader(io.StringIO(t)))
    out = [(r["date"][:7], round(num(r[col]) * 100, 1)) for r in _ebp["rows"]
           if num(r.get(col)) is not None and r["date"][:10] >= START_M]
    if not out:
        raise ValueError("no data")
    return out


def fred_bp(sid):
    return [(d, round(v * 100, 1)) for d, v in fred(sid)]


def fred_diff_bp(a, b):
    x, y = dict(fred(a)), dict(fred(b))
    return [(d, round((x[d] - y[d]) * 100, 1)) for d in sorted(x) if d in y]


# ---------------------------------------------------------------- the list
# eco: economy on the page; grp: section; w: weight in that economy's rating (0 = shown, not rated);
# up: "bad" when the number rises (all of these: wider spreads / more stress)
SERIES = [
    # United States
    dict(id="us_ig", eco="US", grp="Corporate IG", name="US investment grade (ICE BofA US Corporate)", short="US IG", unit="bp", freq="D",
         src="FRED / ICE BofA", acc=True, url="https://fred.stlouisfed.org/series/BAMLC0A0CM", w=2, f=lambda: fred_bp("BAMLC0A0CM")),
    dict(id="us_a", eco="US", grp="Corporate IG", name="US single-A corporates", short="US A", unit="bp", freq="D",
         src="FRED / ICE BofA", acc=True, url="https://fred.stlouisfed.org/series/BAMLC0A3CA", w=0, f=lambda: fred_bp("BAMLC0A3CA")),
    dict(id="us_bbb", eco="US", grp="Corporate IG", name="US BBB corporates", short="US BBB", unit="bp", freq="D",
         src="FRED / ICE BofA", acc=True, url="https://fred.stlouisfed.org/series/BAMLC0A4CBBB", w=1, f=lambda: fred_bp("BAMLC0A4CBBB")),
    dict(id="us_hy", eco="US", grp="High yield", name="US high yield (ICE BofA US HY)", short="US HY", unit="bp", freq="D",
         src="FRED / ICE BofA", acc=True, url="https://fred.stlouisfed.org/series/BAMLH0A0HYM2", w=2, f=lambda: fred_bp("BAMLH0A0HYM2")),
    dict(id="us_bb", eco="US", grp="High yield", name="US BB high yield", short="US BB", unit="bp", freq="D",
         src="FRED / ICE BofA", acc=True, url="https://fred.stlouisfed.org/series/BAMLH0A1HYBB", w=0, f=lambda: fred_bp("BAMLH0A1HYBB")),
    dict(id="us_b", eco="US", grp="High yield", name="US single-B high yield", short="US B", unit="bp", freq="D",
         src="FRED / ICE BofA", acc=True, url="https://fred.stlouisfed.org/series/BAMLH0A2HYB", w=0, f=lambda: fred_bp("BAMLH0A2HYB")),
    dict(id="us_ccc", eco="US", grp="High yield", name="US CCC and lower", short="US CCC", unit="bp", freq="D",
         src="FRED / ICE BofA", acc=True, url="https://fred.stlouisfed.org/series/BAMLH0A3HYC", w=1, f=lambda: fred_bp("BAMLH0A3HYC")),
    dict(id="us_baa", eco="US", grp="Long history", name="Moody's Baa corporate yield minus 10y Treasury", short="US Baa–10y", unit="bp", freq="D",
         src="FRED / Moody's", url="https://fred.stlouisfed.org/series/BAA10Y", w=1, f=lambda: fred_bp("BAA10Y")),
    dict(id="us_aaa", eco="US", grp="Long history", name="Moody's Aaa corporate yield minus 10y Treasury", short="US Aaa–10y", unit="bp", freq="D",
         src="FRED / Moody's", url="https://fred.stlouisfed.org/series/AAA10Y", w=0, f=lambda: fred_bp("AAA10Y")),
    dict(id="us_gz", eco="US", grp="Long history", name="GZ credit spread (Fed, Gilchrist-Zakrajsek)", short="US GZ spread", unit="bp", freq="M",
         src="Federal Reserve", url="https://www.federalreserve.gov/econres/notes/feds-notes/updating-the-recession-risk-and-the-excess-bond-premium-20161006.html", w=0, f=lambda: fed_ebp("gz_spread")),
    dict(id="us_ebp", eco="US", grp="Long history", name="Excess bond premium (Fed): the part of the GZ spread not explained by default risk", short="US EBP", unit="bp", freq="M",
         src="Federal Reserve", url="https://www.federalreserve.gov/econres/notes/feds-notes/updating-the-recession-risk-and-the-excess-bond-premium-20161006.html", w=0, f=lambda: fed_ebp("ebp")),
    dict(id="us_cp", eco="US", grp="Funding", name="US AA financial CP 3M minus 3M T-bill", short="US CP–bill", unit="bp", freq="D",
         src="FRED / Fed", url="https://fred.stlouisfed.org/series/DCPF3M", w=1, f=lambda: fred_diff_bp("DCPF3M", "DTB3")),
    dict(id="us_ciss", eco="US", grp="Stress index", name="US systemic stress (ECB CISS for the US)", short="US CISS", unit="idx", freq="D",
         src="ECB", url="https://data.ecb.europa.eu/data/datasets/CISS", w=1, f=lambda: ecb("CISS/D.US.Z0Z.4F.EC.SS_CIN.IDX")),
    # Euro area
    dict(id="eu_hy", eco="EA", grp="High yield", name="Euro high yield (ICE BofA Euro HY)", short="EUR HY", unit="bp", freq="D",
         src="FRED / ICE BofA", acc=True, url="https://fred.stlouisfed.org/series/BAMLHE00EHYIOAS", w=2, f=lambda: fred_bp("BAMLHE00EHYIOAS")),
    dict(id="ea_ciss", eco="EA", grp="Stress index", name="Euro area systemic stress (CISS)", short="EA CISS", unit="idx", freq="D",
         src="ECB", url="https://data.ecb.europa.eu/data/datasets/CISS", w=2, f=lambda: ecb("CISS/D.U2.Z0Z.4F.EC.SS_CIN.IDX")),
    dict(id="it_sov", eco="EA", grp="Sovereign stress", name="Italy sovereign stress (SovCISS)", short="IT sov", unit="idx", freq="D",
         src="ECB", url="https://data.ecb.europa.eu/data/datasets/CISS", w=1, f=lambda: ecb("CISS/D.IT.Z0Z.4F.EC.SOV_CIN.IDX")),
    dict(id="fr_sov", eco="EA", grp="Sovereign stress", name="France sovereign stress (SovCISS)", short="FR sov", unit="idx", freq="D",
         src="ECB", url="https://data.ecb.europa.eu/data/datasets/CISS", w=1, f=lambda: ecb("CISS/D.FR.Z0Z.4F.EC.SOV_CIN.IDX")),
    dict(id="es_sov", eco="EA", grp="Sovereign stress", name="Spain sovereign stress (SovCISS)", short="ES sov", unit="idx", freq="D",
         src="ECB", url="https://data.ecb.europa.eu/data/datasets/CISS", w=0, f=lambda: ecb("CISS/D.ES.Z0Z.4F.EC.SOV_CIN.IDX")),
    dict(id="de_sov", eco="EA", grp="Sovereign stress", name="Germany sovereign stress (SovCISS)", short="DE sov", unit="idx", freq="D",
         src="ECB", url="https://data.ecb.europa.eu/data/datasets/CISS", w=0, f=lambda: ecb("CISS/D.DE.Z0Z.4F.EC.SOV_CIN.IDX")),
    dict(id="it_ciss", eco="EA", grp="Country stress", name="Italy systemic stress (CISS)", short="IT CISS", unit="idx", freq="D",
         src="ECB", url="https://data.ecb.europa.eu/data/datasets/CISS", w=0, f=lambda: ecb("CISS/D.IT.Z0Z.4F.EC.SS_CIN.IDX")),
    dict(id="fr_ciss", eco="EA", grp="Country stress", name="France systemic stress (CISS)", short="FR CISS", unit="idx", freq="D",
         src="ECB", url="https://data.ecb.europa.eu/data/datasets/CISS", w=0, f=lambda: ecb("CISS/D.FR.Z0Z.4F.EC.SS_CIN.IDX")),
    dict(id="de_ciss", eco="EA", grp="Country stress", name="Germany systemic stress (CISS)", short="DE CISS", unit="idx", freq="D",
         src="ECB", url="https://data.ecb.europa.eu/data/datasets/CISS", w=0, f=lambda: ecb("CISS/D.DE.Z0Z.4F.EC.SS_CIN.IDX")),
    # United Kingdom
    dict(id="uk_ciss", eco="UK", grp="Stress index", name="UK systemic stress (ECB CISS for the UK)", short="UK CISS", unit="idx", freq="D",
         src="ECB", url="https://data.ecb.europa.eu/data/datasets/CISS", w=1, f=lambda: ecb("CISS/D.GB.Z0Z.4F.EC.SS_CIN.IDX")),
    # Canada
    dict(id="ca_fsi", eco="CA", grp="Stress index", name="Canadian financial stress index (Bank of Canada)", short="CA FSI", unit="idx", freq="M",
         src="Bank of Canada", url="https://www.bankofcanada.ca/rates/indicators/financial-stability-indicators/", w=1, f=lambda: boc("FVI_FSI_CAN")),
    # Switzerland (SNB, 5-year spot spreads over the Confederation curve)
    dict(id="ch_bank", eco="CH", grp="Corporate IG", name="CHF bank bonds (A+ to A-) vs Confederation, 5y", short="CH banks A", unit="bp", freq="M",
         src="SNB", url="https://data.snb.ch/en/topics/ziredev/cube/rendeiduebm", w=1, f=lambda: snb_spread("GBC")),
    dict(id="ch_corp_a", eco="CH", grp="Corporate IG", name="CHF corporates A+ to A- vs Confederation, 5y", short="CH corp A", unit="bp", freq="M",
         src="SNB", url="https://data.snb.ch/en/topics/ziredev/cube/rendeiduebm", w=1, f=lambda: snb_spread("IHA")),
    dict(id="ch_corp_bbb", eco="CH", grp="Corporate IG", name="CHF corporates BBB+ to BBB- vs Confederation, 5y", short="CH corp BBB", unit="bp", freq="M",
         src="SNB", url="https://data.snb.ch/en/topics/ziredev/cube/rendeiduebm", w=1, f=lambda: snb_spread("IHB")),
    dict(id="ch_canton", eco="CH", grp="Sub-sovereign", name="CHF cantons AA vs Confederation, 5y", short="CH cantons", unit="bp", freq="M",
         src="SNB", url="https://data.snb.ch/en/topics/ziredev/cube/rendeiduebm", w=0, f=lambda: snb_spread("KTB")),
    # Australia
    dict(id="au_a", eco="AU", grp="Corporate IG", name="Australian non-financial corporates A, 5y yield vs 5y Australian Government bond", short="AU A", unit="bp", freq="M",
         src="RBA (F3)", url="https://www.rba.gov.au/statistics/tables/#interest-rates", w=1, f=lambda: rba_f3("A")),
    dict(id="au_bbb", eco="AU", grp="Corporate IG", name="Australian non-financial corporates BBB, 5y yield vs 5y Australian Government bond", short="AU BBB", unit="bp", freq="M",
         src="RBA (F3)", url="https://www.rba.gov.au/statistics/tables/#interest-rates", w=1, f=lambda: rba_f3("BBB")),
    # Global context
    dict(id="em_corp", eco="GL", grp="Emerging markets", name="EM corporates (ICE BofA EM Corporate Plus)", short="EM corp", unit="bp", freq="D",
         src="FRED / ICE BofA", acc=True, url="https://fred.stlouisfed.org/series/BAMLEMCBPIOAS", w=0, f=lambda: fred_bp("BAMLEMCBPIOAS")),
]

ECOS = [
    dict(k="US", n="United States", flag="us"),
    dict(k="EA", n="Euro area", flag="eu"),
    dict(k="UK", n="United Kingdom", flag="gb"),
    dict(k="CA", n="Canada", flag="ca"),
    dict(k="CH", n="Switzerland", flag="ch"),
    dict(k="AU", n="Australia", flag="au"),
    dict(k="GL", n="Global", flag=""),
]


def main():
    os.makedirs(os.path.dirname(STORE), exist_ok=True)
    try:
        store = json.load(open(STORE, encoding="utf-8"))
    except Exception:
        store = {}
    if "--full" not in sys.argv and store.get("version") == VERSION and store.get("built") and os.path.exists(OUT):
        age = (NOW - datetime.fromisoformat(store["built"].replace("Z", "+00:00"))).total_seconds() / 3600
        if age < (0.4 if store.get("errors") else EVERY_HOURS):
            print("credit: fresh (%.1fh), skipping" % age)
            return
    old = store.get("series", {})
    keep = store.get("keep", {})          # full daily history of the series FRED truncates
    if not keep:
        for sid, o in old.items():
            if o.get("src") == "FRED / ICE BofA" and o.get("d"):
                keep[sid] = {"d": o["d"], "v": o["v"]}
    out_series, errs = [], 0
    for s in SERIES:
        meta = {k: v for k, v in s.items() if k not in ("f", "acc")}
        try:
            pts = s["f"]()
            if s.get("acc"):
                # FRED only serves the last 3 years of ICE indices: keep every day ever fetched, so history grows
                hist = dict(zip(keep.get(s["id"], {}).get("d", []), keep.get(s["id"], {}).get("v", [])))
                hist.update(dict(pts))
                pts = sorted(hist.items())
                keep[s["id"]] = {"d": [p[0] for p in pts], "v": [p[1] for p in pts]}
            meta.update(d=[p[0] for p in pts], v=[p[1] for p in pts], fetched=NOW.strftime("%Y-%m-%dT%H:%MZ"))
            print("credit: %-12s %4d pts, last %s %s" % (s["id"], len(pts), pts[-1][0], pts[-1][1]))
        except Exception as e:
            errs += 1
            health["errors"].append("%s: %s" % (s["id"], str(e)[:160]))
            print("credit: %s FAILED %s" % (s["id"], e))
            o = old.get(s["id"])
            if o and o.get("d"):
                fs = o.get("fail_since") or NOW.strftime("%Y-%m-%dT%H:%MZ")
                hrs = (NOW - datetime.fromisoformat(fs.replace("Z", "+00:00"))).total_seconds() / 3600
                if hrs < 72:
                    meta.update(d=o["d"], v=o["v"], fetched=o.get("fetched"), stale=True, fail_since=fs)
        if meta.get("d"):
            out_series.append(meta)

    # credit.js: daily points for the last ~3 years, one point per week (the week's last) before that
    def thin(m):
        if m["freq"] != "D":
            return m
        d2, v2 = [], []
        n = len(m["d"])
        for i, (d, v) in enumerate(zip(m["d"], m["v"])):
            if d >= DAILY_FULL or i == n - 1:
                d2.append(d); v2.append(v)
                continue
            nxt = m["d"][i + 1]
            if datetime.strptime(nxt, "%Y-%m-%d").isocalendar()[:2] != datetime.strptime(d, "%Y-%m-%d").isocalendar()[:2] or nxt >= DAILY_FULL:
                d2.append(d); v2.append(v)
        m2 = dict(m); m2["d"], m2["v"] = d2, v2
        return m2
    built = NOW.strftime("%Y-%m-%dT%H:%M:%SZ")
    out = {"built": built, "version": VERSION, "ecos": ECOS, "series": [thin(m) for m in out_series], "health": health}
    open(OUT, "w", encoding="utf-8").write("window.CREDIT = " + json.dumps(out, separators=(",", ":"), ensure_ascii=False) + ";\n")
    # the store keeps the last good copy of each series (for a source that stops answering) and the
    # accumulated ICE history; the copies are thinned like credit.js to keep the file small
    json.dump({"built": built, "version": VERSION, "errors": errs, "keep": keep, "series": {m["id"]: thin(m) for m in out_series}},
              open(STORE, "w", encoding="utf-8"), separators=(",", ":"))
    print("credit: wrote %d series, %d errors" % (len(out_series), errs))


if __name__ == "__main__":
    main()
