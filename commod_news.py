"""
Commodity news collector -> docs/commod_news.js        (30 Nov 2026)

For the commodities dashboard (commodities.html, News tab). Reads public RSS
feeds from official sources and commodity trade press, plus the GDELT global
news index (keyword searches by commodity), tags every headline with the
markets it is about, merges the same story reported by several outlets, keeps
a rolling 14-day store and writes a small JavaScript file the page loads.

Headlines and links only - never article text.
Standard library only. Paces itself (at most once every 12 minutes), so it can
be started both from the workflow loop and from the end of collect.py.

    python commod_news.py           # normal run
    python commod_news.py --force   # ignore the pacing
"""

import email.utils
import html
import json
import os
import re
import sys
import time
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
STORE = os.path.join(HERE, "data", "commod_news_store.json")
OUT_JS = os.path.join(HERE, "docs", "commod_news.js")
KEEP_DAYS = 14
SHOW_DAYS = 7
MAX_SHOW = 3000
MIN_GAP_MIN = 12          # pacing between runs
GDELT_EVERY_MIN = 28      # GDELT asks for gentle use
TIME_BUDGET_S = int(os.environ.get("COMMOD_BUDGET", "420"))   # stop fetching after this, write what we have
UA = "Mozilla/5.0 (compatible; stir-news-commodities/1.0; +https://github.com)"

# ---------------------------------------------------------------------------
# SOURCES  (kind: official | news)   a source that keeps failing can be deleted
SOURCES = [
    # official
    ("EIA Today in Energy", "official", "https://www.eia.gov/rss/todayinenergy.xml"),
    ("EIA press releases", "official", "https://www.eia.gov/rss/press_rss.xml"),
    ("USDA news releases", "official", "https://www.usda.gov/rss/latest-releases.xml"),
    ("USDA FAS", "official", "https://www.fas.usda.gov/rss.xml"),
    ("OPEC press", "official", "https://www.opec.org/opec_web/en/press_room/rss.xml"),
    ("IEA news", "official", "https://www.iea.org/api/rss/news"),
    ("Federal Reserve", "official", "https://www.federalreserve.gov/feeds/press_all.xml"),
    ("ECB press", "official", "https://www.ecb.europa.eu/rss/press.html"),
    ("CFTC press", "official", "https://www.cftc.gov/RSS/RSSGP/rssgp.xml"),
    # energy
    ("Oilprice.com", "news", "https://oilprice.com/rss/main"),
    ("Rigzone", "news", "https://www.rigzone.com/news/rss/rigzone_latest.aspx"),
    ("Hellenic Shipping News", "news", "https://www.hellenicshippingnews.com/feed/"),
    ("gCaptain", "news", "https://gcaptain.com/feed/"),
    ("LNG Prime", "news", "https://lngprime.com/feed/"),
    ("Offshore Energy", "news", "https://www.offshore-energy.biz/feed/"),
    ("CNBC Energy", "news", "https://www.cnbc.com/id/19836768/device/rss/rss.html"),
    # agriculture
    ("farmdoc daily", "news", "https://farmdocdaily.illinois.edu/feed"),
    ("Brownfield Ag News", "news", "https://www.brownfieldagnews.com/feed/"),
    ("DTN Ag News", "news", "https://www.dtnpf.com/agriculture/web/ag/news/rss"),
    ("World-Grain", "news", "https://www.world-grain.com/rss/articles"),
    ("Agriculture.com", "news", "https://www.agriculture.com/rss/news"),
    ("Comunicaffe", "news", "https://www.comunicaffe.com/feed/"),
    ("Global Coffee Report", "news", "https://www.gcrmag.com/feed/"),
    ("ChiniMandi (sugar)", "news", "https://www.chinimandi.com/feed/"),
    # metals
    ("Mining.com", "news", "https://www.mining.com/feed/"),
    ("Kitco News", "news", "https://www.kitco.com/rss/KitcoNews.xml"),
    ("Mining Weekly", "news", "https://www.miningweekly.com/page/rss"),
    # broad business
    ("BBC Business", "news", "https://feeds.bbci.co.uk/news/business/rss.xml"),
    ("Investing.com commodities", "news", "https://www.investing.com/rss/news_11.rss"),
]

# GDELT global news index: one search per theme (English-language sources, last 24 hours)
GDELT = [
    ("crude", '("crude oil" OR OPEC OR "oil prices" OR Brent OR "WTI")'),
    ("products", '(diesel OR gasoline OR refinery OR "jet fuel" OR gasoil)'),
    ("gas", '("natural gas" OR LNG OR "Henry Hub" OR "TTF gas" OR "gas prices")'),
    ("grains", '(wheat OR corn OR maize OR soybeans OR soybean OR "grain exports")'),
    ("softs", '(coffee OR cocoa OR cotton OR "sugar prices" OR "sugar output")'),
    ("metals", '("gold prices" OR "silver prices" OR "copper prices" OR "copper mine")'),
    ("livestock", '("cattle prices" OR "hog prices" OR "beef prices" OR "pork prices" OR "swine fever")'),
]
GDELT_URL = "https://api.gdeltproject.org/api/v2/doc/doc?query={q}%20sourcelang:english&mode=artlist&maxrecords=75&format=json&timespan=1d&sort=datedesc"

# ---------------------------------------------------------------------------
# TAGS: dashboard product keys, matched on whole words in the headline (and summary for official feeds)
TAGS = [
    ("Brent", r"\bbrent\b"),
    ("WTI", r"\bwti\b|west texas|\bcushing\b"),
    ("Crude", r"\bcrude\b|\boil prices?\b|\bopec\+?|\bbarrels?\b|\boil (?:output|supply|demand|market|exports?|imports?)\b"),
    ("Gasoil", r"\bgasoil\b|\bdiesel\b|middle distillates?|\bjet fuel\b"),
    ("HeatOil", r"heating oil|\bulsd\b|\bdistillates?\b"),
    ("RBOB", r"\bgasoline\b|\brbob\b|\bpetrol\b"),
    ("Refining", r"\brefiner(?:y|ies|s)\b|refining margins?|crack spreads?"),
    ("NatGas", r"natural gas|henry hub|\blng\b"),
    ("TTF", r"\bttf\b|european gas|dutch gas|eu gas"),
    ("NBP", r"\bnbp\b|uk gas|british gas prices"),
    ("Wheat", r"\bwheat\b"),
    ("Corn", r"\bcorn\b|\bmaize\b"),
    ("Soybeans", r"\bsoybeans?\b|\bsoy\b|\bsoya\b"),
    ("Soymeal", r"soybean meal|\bsoymeal\b|\bcrush(?:ing)?\b"),
    ("Soyoil", r"soybean oil|\bsoyoil\b|\bbiodiesel\b|renewable diesel"),
    ("Coffee", r"\bcoffee\b|\barabica\b|\brobusta\b"),
    ("Cocoa", r"\bcocoa\b"),
    ("Sugar", r"\bsugar\b|\bcane\b|\bethanol\b"),
    ("Cotton", r"\bcotton\b"),
    ("Cattle", r"\bcattle\b|\bbeef\b"),
    ("Hogs", r"\bhogs?\b|\bpork\b|swine fever"),
    ("Gold", r"\bgold\b"),
    ("Silver", r"\bsilver\b"),
    ("Copper", r"\bcopper\b"),
    ("Metals", r"\balumini?um\b|\bnickel\b|\bzinc\b|iron ore|\blithium\b|\bsmelters?\b"),
    ("Macro", r"\bfed\b|\bfomc\b|\becb\b|\binflation\b|\bcpi\b|\btariffs?\b|\bdollar\b|interest rates?|\brecession\b|china'?s economy"),
]
TAGS_RE = [(k, re.compile(p, re.I)) for k, p in TAGS]
NOISE = re.compile(r"\bgold medal|\bolympic|golden globe|\bfootball\b|\brecipe|\bhoroscope", re.I)
STOP = set("the a an and or of to in on for at by with from as is are was be been says said say its it that this than more less not no will would could should may might after before over under into about amid".split())


def fetch(url, timeout=25):
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "application/rss+xml, application/atom+xml, application/xml, application/json, text/xml, */*", "Accept-Encoding": "identity"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


def _local(tag):
    return tag.rsplit("}", 1)[-1] if "}" in tag else tag


def _txt(el, *names):
    for c in el:
        if _local(c.tag) in names:
            if (c.text or "").strip():
                return c.text.strip()
            if _local(c.tag) == "link" and c.get("href"):
                return c.get("href")
    return ""


def clean(s):
    s = html.unescape(re.sub(r"<[^>]+>", " ", s or ""))
    return re.sub(r"\s+", " ", s).strip()


def parse_time(s):
    if not s:
        return None
    try:
        d = email.utils.parsedate_to_datetime(s)
        return d.astimezone(timezone.utc) if d.tzinfo else d.replace(tzinfo=timezone.utc)
    except Exception:
        pass
    for fmt in ("%Y-%m-%dT%H:%M:%S%z", "%Y-%m-%dT%H:%M:%SZ", "%Y-%m-%dT%H:%M:%S.%f%z", "%Y-%m-%d %H:%M:%S", "%Y%m%dT%H%M%SZ"):
        try:
            d = datetime.strptime(s.replace("Z", "+0000") if "%z" in fmt else s, fmt)
            return d if d.tzinfo else d.replace(tzinfo=timezone.utc)
        except Exception:
            continue
    return None


def parse_feed(raw):
    root = ET.fromstring(raw)
    out = []
    for el in root.iter():
        if _local(el.tag) not in ("item", "entry"):
            continue
        title = clean(_txt(el, "title"))
        link = _txt(el, "link", "guid")
        when = parse_time(_txt(el, "pubDate", "published", "updated", "date"))
        summ = clean(_txt(el, "description", "summary"))[:400]
        if title and link:
            out.append({"title": title, "url": link.strip(), "t": when, "sum": summ})
    return out


def tags_for(text):
    if NOISE.search(text):
        return []
    tags = [k for k, rx in TAGS_RE if rx.search(text)]
    if "Crude" in tags:
        tags = [t for t in tags if t != "Crude"] + [t for t in ("Brent", "WTI") if t not in tags]
    if "Refining" in tags:
        tags = [t for t in tags if t != "Refining"] + [t for t in ("Gasoil", "HeatOil", "RBOB") if t not in tags]
    return sorted(set(tags))


def words(t):
    return set(w for w in re.findall(r"[a-z0-9]+", t.lower()) if w not in STOP and len(w) > 2)


def load_store():
    try:
        with open(STORE) as f:
            return json.load(f)
    except Exception:
        return {"items": [], "last_run": 0, "last_gdelt": 0}


def add(store, item, src, kind, now):
    t = item["t"] or now
    if t > now + timedelta(hours=1):
        t = now
    if t < now - timedelta(days=KEEP_DAYS):
        return 0
    text = item["title"] + (" " + item["sum"] if kind == "official" else "")
    tg = tags_for(text)
    if not tg:
        return 0
    if tg == ["Macro"] and kind != "official":
        return 0                       # general macro headlines from news sites: only via official feeds
    url = item["url"]
    if url in store["_urls"]:
        return 0
    w = words(item["title"])
    for ex in store["_recent"]:        # same story from another outlet within a day: merge
        if abs(ex["t"] - t.timestamp()) < 86400:
            ew = set(ex.get("w", []))
            if w and ew and len(w & ew) / len(w | ew) >= 0.6:
                if src not in ex["srcs"]:
                    ex["srcs"].append(src)
                ex["tags"] = sorted(set(ex["tags"]) | set(tg))
                return 0
    rec = {"t": int(t.timestamp()), "title": item["title"][:300], "url": url, "srcs": [src], "kind": kind, "tags": tg, "w": sorted(w)[:40]}
    store["items"].append(rec); store["_recent"].append(rec); store["_urls"].add(url)
    return 1


def main():
    force = "--force" in sys.argv
    now = datetime.now(timezone.utc)
    store = load_store()
    if not force and time.time() - store.get("last_run", 0) < MIN_GAP_MIN * 60:
        print("commod_news: ran %d min ago, skipping" % ((time.time() - store["last_run"]) / 60))
        return 0
    start = time.time()
    health = []
    store["_urls"] = set(i["url"] for i in store["items"])
    store["_recent"] = [i for i in store["items"] if i["t"] > (now - timedelta(days=2)).timestamp()]
    for name, kind, url in SOURCES:
        if time.time() - start > TIME_BUDGET_S:
            health.append({"name": name, "ok": False, "error": "skipped: time budget"}); continue
        rec = {"name": name, "kind": kind, "ok": False, "fetched": 0, "added": 0, "error": ""}
        try:
            items = parse_feed(fetch(url))
            rec["fetched"] = len(items)
            rec["added"] = sum(add(store, it, name, kind, now) for it in items)
            rec["ok"] = len(items) > 0
            if not items:
                rec["error"] = "feed returned no items"
        except Exception as e:
            rec["error"] = (type(e).__name__ + ": " + str(e))[:160]
        health.append(rec)
        time.sleep(0.5)
    # GDELT, every ~half hour
    if force or time.time() - store.get("last_gdelt", 0) > GDELT_EVERY_MIN * 60:
        for theme, q in GDELT:
            if time.time() - start > TIME_BUDGET_S:
                break
            rec = {"name": "GDELT: " + theme, "kind": "news", "ok": False, "fetched": 0, "added": 0, "error": ""}
            try:
                data = json.loads(fetch(GDELT_URL.format(q=urllib.parse.quote(q)), timeout=40) or b"{}")
                arts = data.get("articles", [])
                rec["fetched"] = len(arts)
                for a in arts:
                    it = {"title": clean(a.get("title", "")), "url": a.get("url", ""), "t": parse_time(a.get("seendate", "")), "sum": ""}
                    rec["added"] += add(store, it, a.get("domain") or "GDELT", "news", now)
                rec["ok"] = True
            except Exception as e:
                rec["error"] = (type(e).__name__ + ": " + str(e))[:160]
            health.append(rec)
            time.sleep(6)               # GDELT asks for one request every few seconds
        store["last_gdelt"] = time.time()
    # prune and write
    cut = (now - timedelta(days=KEEP_DAYS)).timestamp()
    store["items"] = [i for i in store["items"] if i["t"] >= cut]
    store["items"].sort(key=lambda i: -i["t"])
    store["last_run"] = time.time()
    store["health"] = health or store.get("health", [])
    store.pop("_urls", None); store.pop("_recent", None)
    os.makedirs(os.path.dirname(STORE), exist_ok=True)
    with open(STORE, "w") as f:
        json.dump(store, f, separators=(",", ":"))
    show_cut = (now - timedelta(days=SHOW_DAYS)).timestamp()
    show = [[i["t"], i["title"], i["url"], i["srcs"], i["kind"][0], i["tags"]] for i in store["items"] if i["t"] >= show_cut][:MAX_SHOW]
    out = {"built": now.strftime("%Y-%m-%dT%H:%M:%SZ"), "cols": ["t", "title", "url", "sources", "kind", "tags"], "items": show,
           "health": [{k: h[k] for k in ("name", "ok", "fetched", "added", "error") if k in h} for h in store["health"]]}
    os.makedirs(os.path.dirname(OUT_JS), exist_ok=True)
    with open(OUT_JS, "w") as f:
        f.write("window.COMMOD_NEWS = " + json.dumps(out, separators=(",", ":"), ensure_ascii=False) + ";\n")
    ok = sum(1 for h in health if h["ok"])
    print("commod_news: sources ok %d of %d, items shown %d" % (ok, len(health), len(show)))
    for h in health:
        print("  %-4s %-30s fetched %3d new %3d %s" % ("ok" if h["ok"] else "FAIL", h["name"], h.get("fetched", 0), h.get("added", 0), h.get("error", "")))
    return 0


if __name__ == "__main__":
    sys.exit(main())
