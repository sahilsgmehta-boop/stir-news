import urllib.request, json, re, sys
UA = "Mozilla/5.0 (compatible; stir-news/1.0)"
def get(u, t=60):
    with urllib.request.urlopen(urllib.request.Request(u, headers={"User-Agent": UA, "Accept": "*/*"}), timeout=t) as r:
        return r.read().decode("utf-8", "replace")
def tryit(name, u, show=lambda t: t[-300:]):
    try:
        t = get(u); print("OK  ", name, len(t), "|", show(t).replace("\n", " / ")[:400])
    except Exception as e:
        print("FAIL", name, str(e)[:150])
F = ["BAMLC0A0CM","BAMLC0A1CAAA","BAMLC0A2CAA","BAMLC0A3CA","BAMLC0A4CBBB","BAMLH0A0HYM2","BAMLH0A1HYBB","BAMLH0A2HYB","BAMLH0A3HYC",
     "BAMLHE00EHYIOAS","BAMLEMCBPIOAS","BAMLEMHBHYCRPIOAS","DCPF3M","DCPN3M","DTB3","BAMLHE00EC0A0CMOAS","BAMLEC0A0RMEY"]
for s in F:
    tryit("FRED " + s, "https://fred.stlouisfed.org/graph/fredgraph.csv?id=" + s, lambda t: t[:30] + " ... " + t[-60:] + " rows=" + str(t.count("\n")))
E = "https://data-api.ecb.europa.eu/service/data/"
for k in ["CISS/D.U2.Z0Z.4F.EC.SS_CIN.IDX","CISS/D.DE.Z0Z.4F.EC.SS_CIN.IDX","CISS/D.FR.Z0Z.4F.EC.SS_CIN.IDX","CISS/D.IT.Z0Z.4F.EC.SS_CIN.IDX",
          "CISS/D.ES.Z0Z.4F.EC.SS_CIN.IDX","CISS/D.US.Z0Z.4F.EC.SS_CIN.IDX","CISS/D.GB.Z0Z.4F.EC.SS_CIN.IDX","CISS/D.CN.Z0Z.4F.EC.SS_CIN.IDX",
          "CISS/D.U2.Z0Z.4F.EC.SS_BM.CON","CISS/D.US.Z0Z.4F.EC.SS_CI.IDX","CISS/D.GB.Z0Z.4F.EC.SS_CI.IDX","CISS/M.U2.Z0Z.4F.EC.SOV_EW.IDX","CISS/M.IT.Z0Z.4F.EC.SOV_EW.IDX",
          "CISS/D.IT.Z0Z.4F.EC.SOV_CI.IDX","FM/D.IT.EUR.4F.BB.IT10YT_RR.YLD","FM/D.DE.EUR.4F.BB.DE10YT_RR.YLD","FM/B.IT.EUR.4F.BB.IT10YT_RR.YLD"]:
    tryit("ECB " + k, E + k + "?format=csvdata&lastNObservations=3", lambda t: " ".join(re.findall(r"\n[^\n]*", t)[-3:])[-300:])
try:
    t = get("https://data-api.ecb.europa.eu/service/data/CISS?format=csvdata&lastNObservations=1&detail=serieskeysonly")
    print("CISS keys:", sorted(set(re.findall(r"CISS\.[A-Z]\.[A-Z0-9]+\.[A-Z0-9]+\.[A-Z0-9]+\.[A-Z0-9]+\.[A-Z0-9_]+\.[A-Z]+", t)))[:200])
except Exception as e: print("CISS list fail", e)
D = "https://api.db.nomics.world/v22/series/BDF/FM?observations=1&limit=50&dimensions=" + urllib.request.quote(json.dumps({"PROVIDER_FM_ID": ["IT10YT_RR","DE10YT_RR","FR10YT_RR","ES10YT_RR"]}))
try:
    j = json.loads(get(D, 90))
    for s in j["series"]["docs"]:
        print("DBN", s["series_code"], s.get("@frequency"), s["period"][-2:], s["value"][-2:])
except Exception as e: print("DBN fail", e)
tryit("RBA F3", "https://www.rba.gov.au/statistics/tables/csv/f3-data.csv", lambda t: t[:400] + " ... " + t[-200:])
try:
    t = get("https://www.bankofcanada.ca/valet/lists/groups/json")
    j = json.loads(t)["groups"]
    for k, v in j.items():
        lab = (v.get("label","") + " " + v.get("description","")).lower()
        if any(w in lab for w in ["spread","stress","corporate","credit","provinc"]): print("BOC", k, v.get("label"))
except Exception as e: print("BOC fail", e)
tryit("BOE gilt", "https://www.bankofengland.co.uk/boeapps/database/_iadb-fromshowcolumns.asp?csv.x=yes&Datefrom=01/Nov/2026&Dateto=now&SeriesCodes=IUDMNZC&CSVF=TN&UsingCodes=Y&VPD=Y&VFD=N")
for c in ["rendopar","rendoblim","rendoblid","rendeiduebm"]:
    tryit("SNB " + c, "https://data.snb.ch/api/cube/%s/data/csv/en" % c, lambda t: t[:250] + " ... " + t[-150:])
