"""
Central bank commentary collector -> docs/cb.js

Runs on GitHub Actions every 30 minutes. Reads a set of public RSS/Atom feeds,
keeps what is about the Fed, ECB, BoE, BoC or SNB, de-duplicates the same remark
reported by several sites, stores a rolling history, and writes a small
JavaScript file the dashboard loads.

Two kinds of item, kept apart on purpose:

  comment   A headline that IS the remark - "Fed's Waller: more hikes needed".
            From market news sites that rewrite wire flashes within minutes.
  official  A speech, release or minutes entry from a central bank's own feed.
            Usually a title rather than a quote, but complete and linked to the
            full text, and it catches speakers the news sites skip.

Standard library only, so nothing has to be installed on the runner.

    python collect.py                 # normal run
    python collect.py --fixtures DIR  # read DIR/<source-id>.xml instead of
                                      # the network, for testing
"""

import argparse
import email.utils
import html
import hashlib
import json
import os
import re
import sys
import time
import unicodedata
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
STORE = os.path.join(HERE, "data", "store.json")
OUT_JS = os.path.join(HERE, "docs", "cb.js")
OUT_HEALTH = os.path.join(HERE, "docs", "health.json")
ROSTER = os.path.join(HERE, "speakers.json")
TONES = os.path.join(HERE, "tones.json")      # written by the labelling task
VIEWS = os.path.join(HERE, "views.json")      # per-speaker rate views (Summary cheat sheet), same task

ARCHIVE = os.path.join(HERE, "data", "cb_archive.json")   # every item ever, never pruned
OUT_ARCHIVE_JS = os.path.join(HERE, "docs", "cb_archive.js")

KEEP_DAYS = 45          # held in the store
SHOW_DAYS = 30          # written to cb.js
MAX_SHOW = 1500
UA = "Mozilla/5.0 (compatible; stir-news/1.0; +https://github.com)"

# ---------------------------------------------------------------------------
# SOURCES
#
#   kind "curated"   every item about one of our five banks is kept
#   kind "headline"  kept only when the headline attributes a remark to an
#                    official ("Fed's Waller: ...", "ECB President Lagarde
#                    says ...") or reports a decision/minutes - so market wraps
#                    and analyst notes ("US Dollar: ... - ING") stay out
#   kind "official"  a central bank's own feed; bank is fixed, or for BIS it is
#                    worked out from the description
#
# "checked" records what had been confirmed to return a valid feed when this
# list was written. The rest are believed correct but were not reachable from
# where this was built - the health report after each run says which work.
# ---------------------------------------------------------------------------
GN = "https://news.google.com/rss/search?hl=en-US&gl=US&ceid=US:en&q="
SOURCES = [
    dict(id="il_cb", name="investingLive central banks", kind="curated",
         url="https://investinglive.com/feed/centralbank/", checked=True),
    # FXStreet dropped 23 Oct 2026: it answers 403 to feed readers (bot wall).
    dict(id="il_all", name="investingLive", kind="headline",
         url="https://investinglive.com/feed/", checked=True),
    dict(id="cnbc", name="CNBC Economy", kind="headline",
         url="https://search.cnbc.com/rs/search/combinedcms/view.xml?partnerId=wrss01&id=20910258"),
    dict(id="mw", name="MarketWatch", kind="headline",
         url="https://feeds.content.dowjones.io/public/rss/mw_topstories"),

    # Google News search feeds pick up the wire headlines (Reuters, Bloomberg,
    # MarketWatch, WSJ...) that no single free feed carries. Each query is about
    # one bank; the attribution rules below still decide what is kept, and the
    # publisher's name becomes the source. "when:2d" keeps each answer fresh.
    dict(id="gn_fed", name="Google News: Fed", kind="news",
         url=GN + "%22Fed%27s%22+OR+%22Fed+President%22+OR+%22Fed+Governor%22+OR+%22Fed+Chair%22+OR+%22Fed+Vice+Chair%22+when:2d"),
    dict(id="gn_fed2", name="Google News: Fed names", kind="news", roster="Fed",
         url=GN + "(Warsh+OR+Jefferson+OR+Waller+OR+Bowman+OR+Williams+OR+Hammack+OR+Logan+OR+Kashkari+OR+Paulson+OR+Musalem+OR+Schmid+OR+Goolsbee+OR+Daly+OR+Barkin+OR+Collins)+Fed+(says+OR+said+OR+warns+OR+sees)+when:2d"),
    dict(id="gn_ecb", name="Google News: ECB", kind="news",
         url=GN + "%22ECB%27s%22+OR+%22ECB+President%22+OR+%22ECB+policymaker%22+OR+%22ECB+chief+economist%22+OR+Lagarde+OR+Schnabel+OR+Nagel+when:2d"),
    dict(id="gn_ecb2", name="Google News: ECB names", kind="news", roster="ECB",
         url=GN + "(Lane+OR+Vujcic+OR+Cipollone+OR+Moulin+OR+Panetta+OR+Wunsch+OR+Kazaks+OR+Rehn+OR+Makhlouf+OR+Stournaras+OR+Escriva+OR+Kocher+OR+Simkus+OR+Sleijpen)+ECB+when:2d"),
    dict(id="gn_boe", name="Google News: BoE", kind="news", roster="BoE",
         url=GN + "%22BoE%27s%22+OR+%22BOE%27s%22+OR+%22Bank+of+England%27s%22+OR+%22MPC+member%22+OR+Bailey+OR+Greene+OR+Mann+OR+Pill+OR+Lombardelli+OR+Breeden+OR+Ramsden+OR+Dhingra+OR+Taylor+%22Bank+of+England%22+when:2d"),
    dict(id="gn_boc", name="Google News: BoC", kind="news", roster="BoC",
         url=GN + "%22Bank+of+Canada%22+(Macklem+OR+Rogers+OR+Gravelle+OR+Gosselin+OR+Vincent+OR+%22deputy+governor%22+OR+governor)+when:2d"),
    dict(id="gn_snb", name="Google News: SNB", kind="news", roster="SNB",
         url=GN + "%22SNB%22+(Schlegel+OR+Tschudin+OR+%22Antoine+Martin%22+OR+chairman)+when:2d"),
    dict(id="ft_cb", name="FT central banks", kind="headline",
         url="https://www.ft.com/central-banks?format=rss"),

    dict(id="fed_sp", name="Federal Reserve speeches", kind="official", bank="Fed",
         url="https://www.federalreserve.gov/feeds/speeches.xml"),
    dict(id="fed_mp", name="Federal Reserve monetary policy", kind="official", bank="Fed",
         url="https://www.federalreserve.gov/feeds/press_monetary.xml"),
    dict(id="fed_ts", name="Federal Reserve testimony", kind="official", bank="Fed",
         url="https://www.federalreserve.gov/feeds/testimony.xml"),
    dict(id="dal", name="Dallas Fed speeches", kind="official", bank="Fed",
         url="https://www.dallasfed.org/rss/speeches.xml"),
    dict(id="ecb", name="ECB press, speeches, interviews", kind="official", bank="ECB",
         url="https://www.ecb.europa.eu/rss/press.html"),
    dict(id="boe", name="Bank of England news", kind="official", bank="BoE",
         url="https://www.bankofengland.co.uk/rss/news"),
    dict(id="ecb_blog", name="ECB blog", kind="official", bank="ECB",
         url="https://www.ecb.europa.eu/rss/blog.html"),
    dict(id="boe_sp", name="Bank of England speeches", kind="official", bank="BoE",
         url="https://www.bankofengland.co.uk/rss/speeches"),
    dict(id="boc", name="Bank of Canada speeches", kind="official", bank="BoC",
         url="https://www.bankofcanada.ca/content_type/speeches/feed/"),
    dict(id="boc_pr", name="Bank of Canada press releases", kind="official", bank="BoC",
         url="https://www.bankofcanada.ca/content_type/press-releases/feed/"),
    dict(id="snb_sp", name="Swiss National Bank speeches", kind="official", bank="SNB",
         url="https://www.snb.ch/public/en/rss/speeches"),
    dict(id="snb", name="Swiss National Bank news", kind="official", bank="SNB",
         url="https://www.snb.ch/public/en/rss/news"),
    dict(id="bis", name="BIS central bankers' speeches", kind="official", bank=None,
         url="https://www.bis.org/doclist/cbspeeches.rss"),
]

BANKS = ["Fed", "ECB", "BoE", "BoC", "SNB"]

# ---------------------------------------------------------------------------
# Recognising the bank. Deliberately no names for the Fed: the chair changed
# in 2026 and rosters drift, so "Fed's <anyone>" is the reliable signal.
# Bare surnames are only trusted where they are unambiguous.
# ---------------------------------------------------------------------------
_REGIONS = (r"New York|Chicago|St\.? Louis|Atlanta|Dallas|San Francisco|Cleveland|"
            r"Richmond|Minneapolis|Boston|Philadelphia|Kansas City")
BANK_PAT = {
    "Fed": re.compile(r"\bFed\b|\bFOMC\b|Federal Reserve|\b(?:%s) Fed\b" % _REGIONS),
    "ECB": re.compile(r"\bECB\b|European Central Bank|\bLagarde\b"),
    "BoE": re.compile(r"\bBo[Ee]\b|\bBOE\b|Bank of England|\bMPC\b"),
    "BoC": re.compile(r"\bBo[Cc]\b|\bBOC\b|Bank of Canada|\bMacklem\b"),
    "SNB": re.compile(r"\bSNB\b|Swiss National Bank"),
}
# Only trusted in the curated feed, where the context is already central banks.
CURATED_EXTRA = {
    "BoE": re.compile(r"\bBailey\b"),
    "SNB": re.compile(r"\bSchlegel\b"),
}
# For BIS, the description names the institution in full.
BIS_PAT = {
    "Fed": re.compile(r"Federal Reserve|Board of Governors"),
    "ECB": re.compile(r"European Central Bank"),
    "BoE": re.compile(r"Bank of England"),
    "BoC": re.compile(r"Bank of Canada"),
    "SNB": re.compile(r"Swiss National Bank"),
}

_B = r"(?:Fed|FOMC|ECB|BoE|BOE|BoC|BOC|SNB)"
_ROLE = (r"(?:Chair|Chairman|Chairwoman|Vice Chair|President|Vice President|Governor|"
         r"Deputy Governor|policymaker|policy maker|official|member|board member|"
         r"Executive Board member|chief economist|Chief Economist)")
ATTRIBUTION = [
    re.compile(_B + r"(?:'s|’s)\s+[A-Z]"),                     # Fed's Waller
    re.compile(_B + r"\s+" + _ROLE + r"\b"),                          # ECB President ...
    re.compile(r"\b(?:%s) Fed(?:'s|’s)?\s+(?:President\s+)?[A-Z]" % _REGIONS),
    re.compile(r"\b(?:Lagarde|Macklem)\b"),
    re.compile(_B + r"\s+[A-Z][A-Za-z\-]+\s*:"),                  # Fed Williams: ...
    re.compile(_B + r"\b.*\b(?:minutes|decision|statement|accounts|press conference|"
               r"testimony|rate decision)\b", re.I),
    re.compile(_B + r"\s+(?:holds|hikes|raises|cuts|keeps|leaves)\b"),
    re.compile(r"\bBeige Book\b|\bdot plot\b", re.I),
]

# Mixed-content official feeds (ECB press, BoE news) carry banknote, supervision
# and job notices too. Keep what bears on policy.
OFFICIAL_KEEP = re.compile(
    r"speech|interview|blog|monetary policy|policy decision|decision|account|"
    r"minutes|statement|testimony|hearing|press conference|introductory|remarks|"
    r"podcast|letter|rate|inflation|economic outlook|projection|Monetary Policy Report|"
    r"Financial Stability", re.I)

# Official items that are not about rates or the economy. Checked against the
# title and the start of the description, for every official feed.
OFFICIAL_DROP = re.compile(
    r"digital euro|tokeni[sz]|payment|banknote|counterfeit|supervis|regulat|"
    r"prudential|\bPRA\b|cyber|climate|data portal|statistic|fintech|crypto|"
    r"stablecoin|financial inclusion|appointment|vacanc|consultation|"
    r"Money Market Committee|resolution regime|anti-money|sanction|"
    r"enforcement|bank capital|capital requirement|stress test|operational resilience|"
    r"Sub[- ]?Committee|Court of Directors|Market Participants Group|Taskforce|"
    r"\bFXJSC\b|Committee dates|Money Markets Code|bank note|\bposition\b|Coordination Exercise|"
    r"\bPRA\b|Prudential Regulation|insurance|Nobel|Brunner|workforce",
    re.I)

NAME_STOP = set("""The A An Minutes Rate Rates Policy Survey Beige Book Board Staff
Monetary Decision Statement Says Said Sees See Warns Expects Report Economic Outlook
Chair Chairman President Governor Vice Deputy Officials Official Member Members Bank
Central New York Chicago St Louis Atlanta Dallas San Francisco Cleveland Richmond
Minneapolis Boston Philadelphia Kansas City Fed ECB BoE BOE BoC BOC SNB FOMC MPC
Speech Remarks Interview Testimony Press Release Is Will May Could Should Accounts
Account Data Survey Staff Projections Availability Media Opening Fireside Panel
Webinar Discussion Lecture Keynote Conference Facility Notice Asset Purchase
Market Markets Notice Gilt Sales""".split())

SPEAKER_PATS = [
    re.compile(_B + r"\s+([A-Z][A-Za-z\-]+)\s*:"),                # Fed Williams: ...
    re.compile(_B + r"(?:'s|’s)\s+([A-Z][A-Za-z\-]+)"),
    re.compile(r"\b(?:%s) Fed(?:'s|’s)?\s+(?:President\s+)?([A-Z][A-Za-z\-]+)" % _REGIONS),
    re.compile(_ROLE + r"(?:\s+for\s+Supervision)?\s+([A-Z][A-Za-z\-]+)"),
    re.compile(r"\b(Lagarde|Macklem|Bailey|Schlegel)\b"),
]

STOPWORDS = set("""the a an and or of to in on for at by with from as is are was be
been says said say sees see its it that this than more less not no will would could
should may might after before over under into about amid amid fed ecb boe boc snb
fomc s""".split())


# ---------------------------------------------------------------------------
def fetch(url, timeout=25):
    req = urllib.request.Request(url, headers={
        "User-Agent": UA,
        "Accept": "application/rss+xml, application/atom+xml, application/xml, text/xml, */*",
        "Accept-Encoding": "identity",
    })
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


def _local(tag):
    return tag.rsplit("}", 1)[-1] if "}" in tag else tag


def _child_text(el, *names):
    for c in el:
        if _local(c.tag) in names and (c.text or "").strip():
            return c.text.strip()
    return ""


def _atom_link(el):
    for c in el:
        if _local(c.tag) == "link":
            href = c.get("href")
            if href and c.get("rel", "alternate") == "alternate":
                return href
            if (c.text or "").strip():
                return c.text.strip()
    return ""


def parse_feed(raw):
    """RSS 2.0, RSS 1.0 (RDF) and Atom. Returns a list of dicts."""
    root = ET.fromstring(raw)
    out = []
    for el in root.iter():
        name = _local(el.tag)
        if name not in ("item", "entry"):
            continue
        title = _child_text(el, "title")
        link = _child_text(el, "link") or _atom_link(el)
        if not link:
            g = _child_text(el, "guid")
            if g.startswith("http"):
                link = g
        date = _child_text(el, "pubDate", "published", "updated", "date")
        desc = _child_text(el, "description", "summary", "encoded")
        pub = _child_text(el, "source")              # Google News: the publisher
        out.append(dict(title=title, link=link, date=date, desc=desc, pub=pub))
    return out


_TAG = re.compile(r"<[^>]+>")
_WS = re.compile(r"\s+")


def clean(s):
    # some feeds encode entities twice ("&amp;#8217;")
    s = html.unescape(html.unescape(s or ""))
    s = _TAG.sub(" ", s)
    return _WS.sub(" ", s).strip()


def parse_date(s, fallback):
    s = (s or "").strip()
    if not s:
        return fallback
    try:
        d = email.utils.parsedate_to_datetime(s)
    except (TypeError, ValueError, IndexError):
        d = None
    if d is None:
        try:
            d = datetime.fromisoformat(s.replace("Z", "+00:00"))
        except ValueError:
            return fallback
    if d.tzinfo is None:
        d = d.replace(tzinfo=timezone.utc)
    d = d.astimezone(timezone.utc)
    if d > fallback + timedelta(hours=1):       # a feed dated in the future
        return fallback
    return d


def find_bank(text, curated=False):
    hits = [b for b in BANKS if BANK_PAT[b].search(text)]
    if not hits and curated:
        hits = [b for b, p in CURATED_EXTRA.items() if p.search(text)]
    if not hits:
        return None
    if len(hits) == 1:
        return hits[0]
    # several named - take the one that comes first in the headline
    return min(hits, key=lambda b: BANK_PAT[b].search(text).start()
               if BANK_PAT[b].search(text) else 10**6)


_BYLINE = re.compile(r"\b(?:Interview with|Speech by|Remarks by|Statement by|"
                     r"Blog post by|Op-ed by|Testimony by)\s+(?:Mr\.?\s+|Ms\.?\s+|Dr\.?\s+)?"
                     r"((?:[A-Z][\w\.\-]*\s+){0,3}[A-Z][\w\-]+)")


_LEAD_COLON = re.compile(r"^((?:[A-Z][\w\.\-’']+\s+){0,3}[A-Z][\w\-’']+)\s*:\s")
_LEAD_COMMA = re.compile(r"^([A-Z][a-z][\w\-]+),\s+[A-Z]")


_ROSTER_PAT = None


def roster_find(bank, text):
    """First roster member of `bank` named in `text`, accent- and case-blind."""
    global _ROSTER_PAT
    if _ROSTER_PAT is None:
        _ROSTER_PAT = {}
        people, _ = load_roster()
        for p in people:
            for n in [p["name"]] + list(p.get("aliases", [])):
                _ROSTER_PAT.setdefault(p["bank"], []).append(
                    (re.compile(r"\b" + re.escape(fold(n)) + r"\b"), p["name"]))
    t = fold(text)
    best = None
    for pat, name in _ROSTER_PAT.get(bank, []):
        m = pat.search(t)
        if m and (best is None or m.start() < best[0]):
            best = (m.start(), name)
    return best[1] if best else ""


def official_speaker(title, desc):
    m = _LEAD_COLON.match(title)
    if m:
        last = m.group(1).split()[-1]
        if last not in NAME_STOP:
            return last
    m = _LEAD_COMMA.match(title)
    if m and m.group(1) not in NAME_STOP:
        return m.group(1)
    return find_speaker(title) or find_speaker(desc[:300])


def find_speaker(text):
    m = _BYLINE.search(text)
    if m:
        last = m.group(1).split()[-1]
        if last not in NAME_STOP and len(last) > 2:
            return last
    for p in SPEAKER_PATS:
        for m in p.finditer(text):
            name = m.group(1)
            if name not in NAME_STOP and len(name) > 2:
                return name
    return ""


def attributed(title):
    return any(p.search(title) for p in ATTRIBUTION) or bool(roster_said(title)[0])


# "Bailey says...", "Schnabel warns...", "Logan: ..." - a roster member's surname
# followed by a reporting verb or a colon. Surnames that are also common words or
# first names (Martin, Lane, Cook, Mann...) only count with their bank named too.
_SAID = r"(?:\s+(?:says?|said|warns?|sees|signals?|backs?|urges?|expects?|calls?|flags?|"
_SAID += r"repeats?|reiterates?|stresses|cautions?|argues?|thinks|believes|suggests?|tells|"
_SAID += r"pushes back|favou?rs?|wants?|rules? out|is open to|open to|not ruling out)\b|\s*:)"
_AMBIG = {"martin", "lane", "cook", "mann", "taylor", "greene", "rogers", "vincent",
          "collins", "daly", "pill", "williams", "logan", "jefferson", "lombardelli"}
_SAID_PAT = None
# Google News publishers that repost wire headlines for crypto or SEO audiences
PUB_DROP = re.compile(r"coin|crypto|bitget|bloomingbit|biggo|kucoin|binance|"
                      r"motley fool|tradingview|traders union|invezz|economies\.com", re.I)


def news_ok(title):
    """Stricter test for open-web (Google News) headlines: a roster member is named,
    with their bank (or full name) in the headline, and the remark is attributed."""
    rb, _ = roster_said(title)
    if rb and BANK_PAT[rb].search(title):
        return True
    bank = find_bank(title)
    if rb and not bank:
        people, _ = load_roster()
        full = {p["name"]: fold(p.get("full", "")) for p in people}
        return any(f and f in fold(title) for f in full.values())
    if not bank or not roster_find(bank, title):
        return False
    return any(ATTRIBUTION[i].search(title) for i in (0, 1, 2, 4))


def roster_said(title):
    """(bank, surname) when the headline attributes a remark to a roster member."""
    global _SAID_PAT
    if _SAID_PAT is None:
        _SAID_PAT = []
        people, _ = load_roster()
        for p in people:
            for n in [p["name"]] + list(p.get("aliases", [])):
                _SAID_PAT.append((p["bank"], p["name"], fold(n), fold(p.get("full", "")),
                                  re.compile(r"\b" + re.escape(fold(n)) + _SAID)))
    t = fold(title)
    for bank, name, n, full, pat in _SAID_PAT:
        if not pat.search(t):
            continue
        if n in _AMBIG and not (full and full in t) and not BANK_PAT[bank].search(title):
            continue
        return bank, name
    return None, ""


def tokens(s):
    return {w for w in re.findall(r"[a-z0-9]+", s.lower())
            if len(w) > 2 and w not in STOPWORDS}


def similar(a, b):
    if not a or not b:
        return 0.0
    return len(a & b) / float(len(a | b))


def canon_url(u):
    u = (u or "").strip()
    u = re.sub(r"[?#].*$", "", u)
    return u.rstrip("/").lower()


# ---------------------------------------------------------------------------
def classify(src, it, now, near=None):
    title = clean(it["title"])
    desc = clean(it["desc"])
    if not title:
        return None
    url = (it["link"] or "").strip()
    if not url.lower().startswith(("http://", "https://")):
        url = ""
    t = parse_date(it["date"], now)
    kind = src["kind"]

    if kind == "official":
        if OFFICIAL_DROP.search(title + " " + desc[:300]):
            return None
        if src.get("bank"):
            bank = src["bank"]
            if src["id"] in ("ecb", "boe", "snb", "boc_pr") and not OFFICIAL_KEEP.search(title + " " + desc[:300]):
                return None
        else:                                           # BIS: every bank in the world
            blob = title + " " + desc[:400]
            bank = next((b for b, p in BIS_PAT.items() if p.search(blob)), None)
            if not bank:
                return None
        speaker = (roster_find(bank, title) or roster_find(bank, desc[:400])
                   or official_speaker(title, desc))
        tier = "official"
    else:
        pub = clean(it.get("pub", ""))
        if kind == "news":                          # Google News: "<title> - <publisher>"
            if pub and title.endswith(" - " + pub):
                title = title[:-len(pub) - 3].strip()
            elif " - " in title:
                title, pub = title.rsplit(" - ", 1)[0].strip(), pub or title.rsplit(" - ", 1)[1].strip()
            desc = ""                               # only repeats the title
        rb, rname = roster_said(title)
        bank = find_bank(title, curated=(kind == "curated")) or rb
        if not bank:
            return None
        if re.search(r"\bformer\b|\bex-", title, re.I):   # ex-officials speak for no one
            return None
        if kind == "news":
            if PUB_DROP.search(pub) or re.search(r"[^\x00-\u024f]", pub) or len(re.findall(r"[^\x00-\u024f\u2018-\u201f\u2013\u2014\u2026\u2212]", title)) > 3:
                return None
            # from the open web, only a named policymaker counts - "Fed decision key
            # for bitcoin" or "Fed's balance sheet" pieces match the looser patterns
            if not news_ok(title):
                if near is not None and len(near) < 10:
                    near.append(title[:160])
                return None
        if kind in ("headline", "news") and not attributed(title):
            if near is not None and len(near) < 10:
                near.append(title[:160])
            return None
        speaker = (rname if rb == bank else "") or find_speaker(title) or roster_find(bank, title)
        tier = "comment"
        if kind == "news" and pub:
            src = dict(src, name=pub[:60])

    d = desc[:600] if desc and fold(desc[:80]) != fold(title[:80]) else ""
    return dict(t=t.strftime("%Y-%m-%dT%H:%M:%SZ"), bank=bank, speaker=speaker,
                hl=title, url=url, src=src["name"], tier=tier, tone="", also=[], desc=d)


def merge(store, new):
    """Add new items, folding in repeats of the same remark from other sites."""
    by_url = {canon_url(x["url"]): x for x in store if x["url"]}
    added = 0
    for n in new:
        cu = canon_url(n["url"])
        if cu and cu in by_url:
            continue
        nt = tokens(n["hl"])
        n_time = datetime.strptime(n["t"], "%Y-%m-%dT%H:%M:%SZ")
        dup = None
        for x in store:
            if x["bank"] != n["bank"] or x["tier"] != n["tier"]:
                continue
            x_time = datetime.strptime(x["t"], "%Y-%m-%dT%H:%M:%SZ")
            window = 10 * 86400 if n["tier"] == "official" else 36 * 3600
            if abs((x_time - n_time).total_seconds()) > window:
                continue
            s = similar(tokens(x["hl"]), nt)
            same_person = n["speaker"] and n["speaker"] == x["speaker"]
            if s >= 0.5 or (same_person and s >= 0.35):
                dup = x
                break
        if dup:
            if n["src"] != dup["src"] and n["src"] not in dup["also"]:
                dup["also"].append(n["src"])
            if not dup["speaker"] and n["speaker"]:
                dup["speaker"] = n["speaker"]
            if len(n.get("desc", "")) > len(dup.get("desc", "")):
                dup["desc"] = n["desc"]
            continue
        store.append(n)
        if cu:
            by_url[cu] = n
        added += 1
    return added


def load_store():
    try:
        with open(STORE, encoding="utf-8") as f:
            return json.load(f).get("items", [])
    except (OSError, ValueError):
        return []


def fold(s):
    """'Šimkus' and 'Simkus' are the same person to a headline writer."""
    s = unicodedata.normalize("NFKD", s or "")
    return "".join(c for c in s if not unicodedata.combining(c)).lower().strip()


def load_roster():
    """speakers.json - the hand-assessed lean of each policymaker."""
    try:
        with open(ROSTER, encoding="utf-8") as f:
            people = json.load(f).get("speakers", [])
    except (OSError, ValueError) as e:
        print("speakers.json unreadable, continuing without leans:", e)
        return [], {}
    index = {}
    firsts = {}
    for p in people:
        for n in [p["name"]] + list(p.get("aliases", [])):
            index[p["bank"] + "|" + fold(n)] = p["name"]
        first = p.get("full", "").split()[0] if p.get("full") else ""
        if first:
            firsts.setdefault(p["bank"] + "|" + fold(first), []).append(p["name"])
    for k, names in firsts.items():                 # "Carolyn" -> Rogers, if unambiguous
        if len(names) == 1 and k not in index:
            index[k] = names[0]
    return people, index


def item_id(x):
    """Stable key for an item, so a label attaches to it across runs."""
    basis = canon_url(x.get("url")) or (x["bank"] + "|" + x["hl"])
    return hashlib.sha1(basis.encode("utf-8")).hexdigest()[:12]


def load_views():
    """views.json - each policymaker's stated rate views, for the dashboard's Summary."""
    try:
        with open(VIEWS, encoding="utf-8") as f:
            v = json.load(f)
        return {"banks": v.get("banks", {}), "speakers": v.get("speakers", {})}
    except (OSError, ValueError) as e:
        print("views.json unreadable, continuing without the summary:", e)
        return {"banks": {}, "speakers": {}}


def load_tones():
    """tones.json - per-comment labels written by the scheduled labelling task.
    {"tones": {id: {"tone": hawk|dove|neutral, "score": -10..10, "read": "..."}}}"""
    try:
        with open(TONES, encoding="utf-8") as f:
            return json.load(f).get("tones", {})
    except (OSError, ValueError):
        return {}


def write_outputs(store, health, now):
    people, index = load_roster()
    clean_items(store, index)
    tones = load_tones()
    _apply_labels(store, tones)
    # Headlines the labelling task marked "drop" never reach the page or the archive:
    # a recap of remarks made on an earlier day ("recap"), or a story that is not the
    # policymaker's own remark at all ("not a remark": previews, profiles, market wraps).
    # They stay in the store so the same headline is not picked up and labelled again.
    dropped = {k for k, v in tones.items() if isinstance(v, dict) and v.get("drop")}
    return _write(store, health, now, people, dropped)


def clean_items(store, index):
    """Today's rules over everything held (also used to seed the archive)."""
    store[:] = [x for x in store
                if not (x["tier"] == "official" and OFFICIAL_DROP.search(x["hl"]))]
    for x in store:
        if x["tier"] == "official":
            sp = roster_find(x["bank"], x["hl"]) or official_speaker(x["hl"], "")
            if sp:
                x["speaker"] = sp
            elif x["speaker"] in NAME_STOP:
                x["speaker"] = ""
        elif not x["speaker"]:
            x["speaker"] = find_speaker(x["hl"]) or roster_find(x["bank"], x["hl"])
    for x in store:                              # one spelling per person
        if x["speaker"]:
            x["speaker"] = index.get(x["bank"] + "|" + fold(x["speaker"]), x["speaker"])
    # Re-run de-duplication over everything held, oldest first, so a rule
    # change also folds together pairs that arrived before it existed.
    fresh = []
    merge(fresh, sorted(store, key=lambda x: x["t"]))
    store[:] = fresh
    # comments that no longer pass today's attribution rules leave history too
    store[:] = [x for x in store
                if not (x["tier"] == "comment" and x["src"] != "investingLive central banks"
                        and not attributed(x["hl"]))]
    # open-web headlines (their source is a publisher, not one of our feeds) must
    # pass the stricter test, so rule changes also clear earlier arrivals
    ours = {src["name"] for src in SOURCES}
    store[:] = [x for x in store
                if not (x["tier"] == "comment" and x["src"] not in ours and not news_ok(x["hl"]))]
    for x in store:
        x.setdefault("desc", "")


def _apply_labels(store, tones):
    for x in store:
        x["id"] = item_id(x)
        t = tones.get(x["id"]) or {}
        x["tone"] = t.get("tone", "") if t.get("tone") in ("hawk", "dove", "neutral") else ""
        x["score"] = t.get("score") if isinstance(t.get("score"), (int, float)) else None
        x["read"] = str(t.get("read", ""))[:200]
        # the fuller brief, when the labelling run wrote one
        x["sum"] = str(t.get("sum", ""))[:300]
        x["pts"] = [str(v)[:240] for v in (t.get("pts") or []) if str(v).strip()][:8]
        x["rr"] = str(t.get("rr", ""))[:500]
        x["ev"] = str(t.get("ev", ""))[:160]
        x["basis"] = t.get("basis") if t.get("basis") in ("verbatim", "reports") else ""
        x["drop"] = str(t.get("drop", "") or "")


def _write(store, health, now, people, dropped=frozenset()):
    os.makedirs(os.path.dirname(STORE), exist_ok=True)
    os.makedirs(os.path.dirname(OUT_JS), exist_ok=True)

    cut_keep = (now - timedelta(days=KEEP_DAYS)).strftime("%Y-%m-%dT%H:%M:%SZ")
    store = [x for x in store if x["t"] >= cut_keep]
    store.sort(key=lambda x: x["t"], reverse=True)
    with open(STORE, "w", encoding="utf-8") as f:
        json.dump({"items": store}, f, ensure_ascii=False, indent=0)

    cut_show = (now - timedelta(days=SHOW_DAYS)).strftime("%Y-%m-%dT%H:%M:%SZ")
    show = [x for x in store if x["t"] >= cut_show and not x.get("drop")][:MAX_SHOW]
    payload = {
        "built": now.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "cols": ["t", "bank", "speaker", "headline", "tone", "url", "source", "tier", "also",
                 "id", "score", "read", "sum", "pts", "rr", "ev", "basis"],
        "sources": [{k: v for k, v in h.items() if k != "near_misses"} for h in health],
        "speakers": [[p["bank"], p["name"], p["full"], p["role"], p["lean"],
                      p["confidence"], p["basis"], p["asof"], p.get("vote", "")] for p in people],
        "items": [[x["t"], x["bank"], x["speaker"], x["hl"], x["tone"], x["url"],
                   x["src"], x["tier"], x["also"], x["id"], x["score"], x["read"],
                   x["sum"], x["pts"], x["rr"], x["ev"], x["basis"]]
                  for x in show],
        "views": load_views(),
    }
    body = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    # json.dumps cannot produce "</script>", but escape "</" anyway so the file
    # is safe even if it is ever inlined into a page
    body = body.replace("</", "<\\/")
    with open(OUT_JS, "w", encoding="utf-8") as f:
        f.write("window.STELLAR_CB = " + body + ";\n")
    with open(OUT_HEALTH, "w", encoding="utf-8") as f:
        json.dump({"built": payload["built"], "sources": health}, f, indent=1)
    write_archive(store, payload, dropped)
    return len(show)


ARCHIVE_COLS = ["t", "bank", "speaker", "headline", "tone", "url", "source", "tier", "also",
                "id", "score", "read", "sum", "pts", "rr", "ev", "basis"]


def write_archive(store, payload, dropped=frozenset()):
    """The comment history for the dashboard's CB commentary page. The store
    drops items after KEEP_DAYS; the archive keeps every item for good, and
    takes the latest labels each run (labels land hours after the headline)."""
    try:
        with open(ARCHIVE, encoding="utf-8") as f:
            arch = json.load(f).get("items", {})
    except (OSError, ValueError):
        arch = {}
    for k in dropped:                            # also clears rows archived before the flag
        arch.pop(k, None)
    for x in store:
        if x.get("drop"):
            continue
        row = [x["t"], x["bank"], x["speaker"], x["hl"], x["tone"], x["url"], x["src"],
               x["tier"], x["also"], x["id"], x["score"], x["read"], x["sum"], x["pts"],
               x["rr"], x["ev"], x["basis"]]
        old = arch.get(x["id"])
        if old:
            # never lose a label: keep the archived value where the new one is empty
            row = [n if (n not in ("", None, [])) else o for n, o in zip(row, old)]
        arch[x["id"]] = row
    rows = sorted(arch.values(), key=lambda r: r[0], reverse=True)
    with open(ARCHIVE, "w", encoding="utf-8") as f:
        json.dump({"cols": ARCHIVE_COLS, "items": {r[9]: r for r in rows}}, f,
                  ensure_ascii=False, separators=(",", ":"))
    body = json.dumps({"built": payload["built"], "cols": ARCHIVE_COLS,
                       "first": rows[-1][0] if rows else "", "items": rows},
                      ensure_ascii=False, separators=(",", ":")).replace("</", "<\\/")
    with open(OUT_ARCHIVE_JS, "w", encoding="utf-8") as f:
        f.write("window.STELLAR_CB_ARCHIVE = " + body + ";\n")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--fixtures", help="read <dir>/<id>.xml instead of the network")
    args = ap.parse_args()

    now = datetime.now(timezone.utc).replace(microsecond=0)
    store = load_store()
    health = []
    total_new = 0

    for src in SOURCES:
        rec = dict(id=src["id"], name=src["name"], kind=src["kind"], ok=False,
                   fetched=0, kept=0, added=0, error="")
        try:
            if args.fixtures:
                p = os.path.join(args.fixtures, src["id"] + ".xml")
                if not os.path.exists(p):
                    rec["error"] = "no fixture"
                    health.append(rec)
                    continue
                with open(p, "rb") as f:
                    raw = f.read()
            else:
                raw = fetch(src["url"])
            items = parse_feed(raw)
            rec["fetched"] = len(items)
            near = []
            kept = [k for k in (classify(src, it, now, near) for it in items) if k]
            if src["kind"] in ("headline", "news"):
                rec["near_misses"] = near
            rec["kept"] = len(kept)
            rec["added"] = merge(store, kept)
            total_new += rec["added"]
            # a Google News search answering with no items just means no news in its window (e.g. no SNB
            # speaker in 2 days): the feed worked. Other feeds should never be empty.
            rec["ok"] = rec["fetched"] > 0 or src["kind"] == "news"
            if not rec["ok"]:
                rec["error"] = "feed returned no items"
        except Exception as e:                    # one bad source never stops the run
            rec["error"] = (type(e).__name__ + ": " + str(e))[:200]
            # Google News sometimes answers "429 Too Many Requests" for one search: a pause on their side, not a
            # broken source; the next pass (15 minutes) asks again
            if src["kind"] == "news" and "429" in str(e):
                rec["ok"] = True
                rec["error"] = "rate-limited by Google News this pass; retried next pass"
        health.append(rec)
        if not args.fixtures:
            time.sleep(1)

    shown = write_outputs(store, health, now)

    ok = sum(1 for h in health if h["ok"])
    print("sources ok: %d of %d   new items: %d   in cb.js: %d"
          % (ok, len(health), total_new, shown))
    for h in health:
        print("  %-4s %-36s fetched %3d  kept %3d  new %3d  %s"
              % ("ok" if h["ok"] else "FAIL", h["name"], h["fetched"], h["kept"],
                 h["added"], h["error"]))
    return 0


def _commod_news():
    # Commodity news (commod_news.py) also runs from the workflow loop; started here too so a
    # change goes live on the next pass. Separate process, own time limit, paces itself:
    # it can never affect cb.js, which is already written by now.
    try:
        import subprocess
        subprocess.run([sys.executable, os.path.join(HERE, "commod_news.py")], timeout=280,
                       env=dict(os.environ, COMMOD_BUDGET="200"))
    except Exception as e:
        print("commod_news not run:", e)


if __name__ == "__main__":
    rc = main()
    _commod_news()
    sys.exit(rc)
