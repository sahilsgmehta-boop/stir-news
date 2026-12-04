import urllib.request, json, re, time
UA = "Mozilla/5.0 (compatible; stir-news/1.0)"
def get(u, t=150):
    with urllib.request.urlopen(urllib.request.Request(u, headers={"User-Agent": UA, "Accept": "*/*"}), timeout=t) as r:
        return r.read().decode("utf-8", "replace")
for c in ["rendoblid", "rendeiduebm"]:
    try:
        d = get("https://data.snb.ch/api/cube/%s/dimensions/en" % c, 60); print("SNBDIM", c, d[:3000])
    except Exception as e: print("SNBDIM fail", c, e)
    try:
        t = get("https://data.snb.ch/api/cube/%s/data/csv/en" % c, 90).splitlines(); print("SNBDATA", c, t[:4], t[-4:])
    except Exception as e: print("SNBDATA fail", c, e)
for g in ["FVI_OVERALL_FINANCIAL_SYSTEM", "FSR_2026_C12", "FSR_2026_C1"]:
    try:
        j = json.loads(get("https://www.bankofcanada.ca/valet/observations/group/%s/json?recent=3" % g, 60))
        print("BOCG", g, json.dumps(j.get("seriesDetail"))[:800], json.dumps(j.get("observations"))[-500:])
    except Exception as e: print("BOCG fail", g, e)
try:
    t = get("https://www.bankofcanada.ca/valet/lists/groups/json", 60); j = json.loads(t)["groups"]
    print("BOC FVI groups:", [ (k, v.get("label")) for k, v in j.items() if k.startswith("FVI") ])
except Exception as e: print(e)
t0 = time.time()
for s in ["BAMLC0A0CM", "BAMLHE00EHYIOAS"]:
    try:
        t = get("https://fred.stlouisfed.org/graph/fredgraph.csv?id=" + s); print("FRED OK", s, round(time.time()-t0), t[:40], t[-40:], t.count("\n"))
    except Exception as e: print("FRED FAIL", s, round(time.time()-t0), e)
for u in ["https://fred.stlouisfed.org/graph/fredgraph.csv?id=BAMLH0A0HYM2&cosd=2026-01-01", "https://fred.stlouisfed.org/data/BAMLH0A0HYM2.txt"]:
    t0 = time.time()
    try:
        t = get(u); print("FRED2 OK", u, round(time.time()-t0), t[-80:])
    except Exception as e: print("FRED2 FAIL", u, round(time.time()-t0), e)
