#!/usr/bin/env python3
"""
techlaw_tracker.py - Pending emerging-technology legislation + related case law.

What it does
  1. Pulls every bill in the current Congress from the official Congress.gov API
     and keeps the ones whose title or CRS summary matches the emerging-tech
     topics defined in TOPICS below (AI, weapons systems, intelligence, etc.).
  2. Drops anything already enacted, rates how central the technology is to
     each bill, and pulls the title, CRS synopsis, sponsor, cosponsors, and
     latest action.
  3. Searches CourtListener (Free Law Project) for court opinions tied to each
     topic and to the specific technologies the bills name.
  4. Flags what changed since the last run on an earlier day (new bills, new
     cosponsors, new actions).
  5. Writes report.html (readable, filterable), bills.csv, and bills.json.

Setup (both keys are free)
  Put them in a file named keys.txt next to this script:
      CONGRESS_API_KEY=...       # https://api.congress.gov/sign-up/
      COURTLISTENER_TOKEN=...    # courtlistener.com -> profile -> API
  (Environment variables with the same names also work.)

Run
  Windows: double-click "Run Tracker.bat"
  Anywhere: python3 techlaw_tracker.py [--max-bills 25] [--topics ai,weapons,intel]

Python 3.8+, standard library only. This is a research aid, not legal advice:
keyword matching finds candidates, and the case law is a list of search leads
that a lawyer still has to read and validate (including whether a case is
still good law).
"""
import argparse
import concurrent.futures as cf
import csv
import datetime as dt
import hashlib
import html
import json
import os
import re
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import webbrowser
from collections import Counter
from pathlib import Path

CONGRESS_API = "https://api.congress.gov/v3"
CL_SEARCH = "https://www.courtlistener.com/api/rest/v4/search/"
CL_SITE = "https://www.courtlistener.com"
SCRIPT_DIR = Path(__file__).resolve().parent
REL_LABEL = {"primary": "Primary focus", "substantial": "Substantial", "passing": "Passing mention"}
REL_RANK = {"primary": 0, "substantial": 1, "passing": 2}

# ---------------------------------------------------------------------------
# TOPICS - edit freely. "patterns" are regexes matched (case-insensitively)
# against bill titles and CRS summaries. "case_queries" are CourtListener
# searches (quoted phrases, AND/OR supported) run once per topic.
# ---------------------------------------------------------------------------
TOPICS = {
    "ai": {
        "label": "Artificial intelligence",
        "patterns": [
            r"artificial intelligence", r"(?-i:\bA\.?I\.?\b)", r"machine learning",
            r"generative", r"deep ?fakes?", r"algorithm\w*", r"large language models?",
            r"foundation models?", r"automated decision\w*", r"chatbots?",
            r"synthetic media", r"digital replicas?", r"frontier models?",
        ],
        "case_queries": [
            '"artificial intelligence" AND ("First Amendment" OR "Section 230")',
            '"artificial intelligence" AND copyright AND ("fair use" OR authorship)',
            'deepfake OR "digital replica" OR "synthetic media"',
        ],
    },
    "weapons": {
        "label": "Weapons systems & defense tech",
        "patterns": [
            r"autonomous weapons?", r"lethal autonomous", r"unmanned (?:aircraft|aerial|systems?|vehicles?|maritime)",
            r"drones?", r"counter-?UAS", r"hypersonic\w*", r"directed[- ]energy",
            r"loitering munitions?", r"missile defense", r"nuclear command",
        ],
        "case_queries": [
            '"unmanned aircraft" AND (preemption OR "Fourth Amendment")',
            'drone AND "targeted killing"',
            '"Arms Export Control Act" AND "First Amendment"',
        ],
    },
    "intel": {
        "label": "Intelligence & surveillance",
        "patterns": [
            r"intelligence authorization", r"intelligence community", r"foreign intelligence",
            r"\bFISA\b", r"section 702", r"surveillance", r"facial recognition",
            r"biometric\w*", r"data brokers?", r"spyware", r"geolocation", r"geofenc\w+",
        ],
        "case_queries": [
            '"Foreign Intelligence Surveillance Act" AND "Section 702"',
            '"cell-site location" AND "Fourth Amendment"',
            '"facial recognition" AND (biometric OR "Fourth Amendment")',
        ],
    },
    "cyber": {
        "label": "Cybersecurity & encryption",
        "patterns": [
            r"cyber\w*", r"ransomware", r"encrypt\w+", r"zero[- ]trust",
            r"software bill of materials", r"post-quantum",
        ],
        "case_queries": [
            '"Computer Fraud and Abuse Act" AND "exceeds authorized access"',
            'encryption AND "source code" AND "First Amendment"',
            '"data breach" AND standing AND "Article III"',
        ],
    },
    "quantum": {
        "label": "Quantum",
        "patterns": [r"quantum"],
        "case_queries": [
            'quantum AND (cryptography OR encryption OR computing)',
        ],
    },
    "chips": {
        "label": "Semiconductors & export controls",
        "patterns": [
            r"semiconductors?", r"microelectronics", r"export controls?",
            r"entity list", r"advanced (?:computing|chips?)", r"outbound investment",
        ],
        "case_queries": [
            '"Export Administration Regulations" AND (semiconductor OR technology)',
            '"International Emergency Economic Powers Act" AND technology',
            '"Committee on Foreign Investment in the United States"',
        ],
    },
    "biotech": {
        "label": "Biotechnology",
        "patterns": [
            r"biotechnolog\w+", r"synthetic biology", r"gene(?:tic)? (?:editing|synthesis)",
            r"biosecurity", r"biomanufactur\w+", r"genomic\w*",
        ],
        "case_queries": [
            'gene AND patent AND "natural phenomenon"',
            '"genetic information" AND privacy',
        ],
    },
    "space": {
        "label": "Space",
        "patterns": [
            r"space force", r"satellites?", r"commercial space", r"cislunar",
            r"orbital debris", r"space situational",
        ],
        "case_queries": [
            '"Commercial Space Launch Act"',
            'satellite AND "Federal Communications Commission" AND license AND spectrum',
        ],
    },
    "digital_assets": {
        "label": "Digital assets",
        "patterns": [
            r"digital assets?", r"crypto(?:currenc\w+|\b)", r"blockchain",
            r"stablecoins?", r"central bank digital currenc\w+", r"distributed ledger",
        ],
        "case_queries": [
            '"digital asset" AND "investment contract"',
            'cryptocurrency AND "Bank Secrecy Act"',
        ],
    },
    "robotics": {
        "label": "Robotics & autonomous vehicles",
        "patterns": [
            r"autonomous vehicles?", r"self-driving", r"automated driving",
            r"robot\w*", r"humanoid",
        ],
        "case_queries": [
            '"autonomous vehicle" OR "self-driving"',
            'Autopilot AND "product liability" AND vehicle',
        ],
    },
    "general": {
        "label": "Emerging tech (general)",
        "patterns": [r"emerging technolog\w+", r"critical technolog\w+", r"critical and emerging"],
        "case_queries": ['"emerging technology" AND (regulation OR statute)'],
    },
}

# Appended to each specific technology term a bill names, to find disputes
# rather than passing mentions.
DOCTRINE_CLAUSE = ('("First Amendment" OR "Fourth Amendment" OR "due process" OR preemption '
                   'OR "Commerce Clause" OR "separation of powers")')
TERM_ALIASES = {"ai": "artificial intelligence", "a.i.": "artificial intelligence",
                "a.i": "artificial intelligence", "fisa": "Foreign Intelligence Surveillance Act"}

BILL_TYPES_DEFAULT = ["hr", "s", "hjres", "sjres"]
BILL_TYPES_ALL = BILL_TYPES_DEFAULT + ["hconres", "sconres", "hres", "sres"]
TYPE_SLUG = {"hr": "house-bill", "s": "senate-bill", "hjres": "house-joint-resolution",
             "sjres": "senate-joint-resolution", "hconres": "house-concurrent-resolution",
             "sconres": "senate-concurrent-resolution", "hres": "house-resolution",
             "sres": "senate-resolution"}
TYPE_LABEL = {"hr": "H.R.", "s": "S.", "hjres": "H.J.Res.", "sjres": "S.J.Res.",
              "hconres": "H.Con.Res.", "sconres": "S.Con.Res.", "hres": "H.Res.", "sres": "S.Res."}
ENACTED_RE = re.compile(r"became (?:public|private) law", re.I)


def log(msg):
    print(msg, file=sys.stderr, flush=True)


def load_keys():
    """Read KEY=VALUE lines from keys.txt next to this script (env vars win)."""
    f = SCRIPT_DIR / "keys.txt"
    if not f.exists():
        return
    for line in f.read_text(encoding="utf-8-sig").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        k, v = k.strip(), v.strip().strip("\"'`")
        if k and v and not os.environ.get(k):
            os.environ[k] = v


class ApiError(Exception):
    pass


class RateLimited(ApiError):
    def __init__(self, wait):
        super().__init__("rate limited for %ds" % wait)
        self.wait = wait


class Http:
    """GET-JSON with on-disk cache, retries, and backoff. Thread-safe."""

    def __init__(self, cache_dir, ttl_hours, refresh):
        self.cache_dir = Path(cache_dir)
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        self.ttl = ttl_hours * 3600
        self.refresh = refresh
        self.lock = threading.Lock()

    def _path(self, url, params):
        public = sorted((k, str(v)) for k, v in params.items() if k != "api_key")
        key = hashlib.sha1((url + json.dumps(public)).encode()).hexdigest()
        return self.cache_dir / (key + ".json")

    def peek(self, url, params=None, ttl=None, force=False):
        """Return the saved response if it is fresh enough, else None. No network."""
        path = self._path(url, dict(params or {}))
        ttl = self.ttl if ttl is None else ttl
        if (force or not self.refresh) and path.exists() and time.time() - path.stat().st_mtime < ttl:
            try:
                return json.loads(path.read_text(encoding="utf-8"))
            except ValueError:
                pass
        return None

    def get(self, url, params=None, headers=None, ttl=None, max_wait=None):
        params = dict(params or {})
        cached = self.peek(url, params, ttl)
        if cached is not None:
            return cached
        path = self._path(url, params)
        full = url + ("?" + urllib.parse.urlencode(params) if params else "")
        hdrs = {"User-Agent": "techlaw-tracker/1.0", "Accept": "application/json"}
        hdrs.update(headers or {})
        last = None
        for attempt in range(10):
            try:
                req = urllib.request.Request(full, headers=hdrs)
                with urllib.request.urlopen(req, timeout=60) as resp:
                    data = json.loads(resp.read().decode("utf-8"))
                tmp = path.with_suffix(".tmp%d" % threading.get_ident())
                tmp.write_text(json.dumps(data), encoding="utf-8")
                os.replace(tmp, path)
                return data
            except urllib.error.HTTPError as e:
                last = e
                if e.code in (429, 500, 502, 503, 504):
                    retry_after = e.headers.get("Retry-After", "")
                    wait = int(retry_after) if retry_after.isdigit() else min(3 * 2 ** attempt, 600)
                    if e.code == 429 and max_wait is not None and wait > max_wait:
                        raise RateLimited(wait)
                    if e.code == 429:
                        log("  rate limited by %s; waiting %ds" % (urllib.parse.urlparse(url).netloc, wait))
                    if e.code != 429 and attempt >= 5:
                        break
                    time.sleep(min(wait, 900))
                    continue
                if e.code in (401, 403):
                    raise ApiError("%s rejected the request (HTTP %d). Check your API key/token."
                                   % (urllib.parse.urlparse(url).netloc, e.code))
                if e.code == 404:
                    return {}
                raise ApiError("HTTP %d from %s" % (e.code, url))
            except (urllib.error.URLError, TimeoutError, ValueError) as e:
                last = e
                if attempt >= 5:
                    break
                time.sleep(2 * (attempt + 1))
        raise ApiError("Gave up on %s after retries: %s" % (url, last))


# ---------------------------------------------------------------------------
# Matching
# ---------------------------------------------------------------------------
def compile_topics(selected, extra_keywords):
    topics = {k: dict(v) for k, v in TOPICS.items() if not selected or k in selected}
    if extra_keywords:
        topics["custom"] = {"label": "Custom keywords",
                            "patterns": [re.escape(k) for k in extra_keywords],
                            "case_queries": ['"%s"' % k for k in extra_keywords]}
    for t in topics.values():
        t["regex"] = re.compile(r"(?<!\w)(?:%s)(?!\w)" % "|".join(t["patterns"]), re.I)
    return topics


def match_topics(text, topics):
    """Return {topic_key: [matched terms]} for a piece of text."""
    out = {}
    if not text:
        return out
    for key, t in topics.items():
        terms = {re.sub(r"\s+", " ", m.group(0)).strip().lower() for m in t["regex"].finditer(text)}
        if terms:
            out[key] = sorted(terms)
    return out


def strip_html(s):
    s = re.sub(r"</p\s*>|<br\s*/?>|</li\s*>", "\n", s or "", flags=re.I)
    s = re.sub(r"<[^>]+>", "", s)
    s = html.unescape(s)
    return re.sub(r"\n\s*\n+", "\n\n", re.sub(r"[ \t]+", " ", s)).strip()


def current_congress(today=None):
    today = today or dt.date.today()
    year = today.year
    if today.month == 1 and today.day < 3 and year % 2 == 1:
        year -= 1  # new Congress convenes Jan 3 of odd years
    return (year - 1789) // 2 + 1


def ordinal(n):
    suffix = "th" if 10 <= n % 100 <= 20 else {1: "st", 2: "nd", 3: "rd"}.get(n % 10, "th")
    return "%d%s" % (n, suffix)


# ---------------------------------------------------------------------------
# Congress.gov
# ---------------------------------------------------------------------------
class Congress:
    def __init__(self, http, api_key, congress, workers):
        self.http, self.key, self.congress, self.workers = http, api_key, congress, workers

    def _get(self, path, **params):
        params.update(api_key=self.key, format="json")
        return self.http.get("%s/%s" % (CONGRESS_API, path), params)

    def _paged(self, path, item_key, **params):
        first = self._get(path, limit=250, offset=0, **params)
        items = list(first.get(item_key) or [])
        total = (first.get("pagination") or {}).get("count") or len(items)
        offsets = range(250, total, 250)
        if offsets:
            with cf.ThreadPoolExecutor(self.workers) as pool:
                for page in pool.map(lambda o: self._get(path, limit=250, offset=o, **params), offsets):
                    items.extend(page.get(item_key) or [])
        return items

    def scan(self, bill_types, topics, titles_only):
        """Return {(type, number): candidate} for bills matching any topic."""
        self.titles_only = titles_only
        titles, latest = {}, {}
        for bt in bill_types:
            bills = self._paged("bill/%d/%s" % (self.congress, bt), "bills")
            log("  %-8s %5d bills scanned by title" % (TYPE_LABEL[bt], len(bills)))
            for b in bills:
                if b.get("number"):
                    titles[(bt, str(b["number"]))] = b.get("title") or ""

        if not titles_only:
            start_year = 1789 + (self.congress - 1) * 2
            summaries = self._paged(
                "summaries/%d" % self.congress, "summaries",
                fromDateTime="%d-01-03T00:00:00Z" % start_year,
                toDateTime=dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:00:00Z"))
            log("  %d CRS summaries scanned" % len(summaries))
            for s in summaries:
                b = s.get("bill") or {}
                key = ((b.get("type") or "").lower(), str(b.get("number") or ""))
                if key[0] not in bill_types or not key[1]:
                    continue
                titles.setdefault(key, b.get("title") or "")
                stamp = (s.get("actionDate") or "", s.get("updateDate") or "")
                if key not in latest or stamp > latest[key][0]:
                    latest[key] = (stamp, s)  # keep the most recent summary per bill

        found = {}
        for key, title in titles.items():
            s = latest.get(key, (None, None))[1]
            text = strip_html(s.get("text")) if s else ""
            t_hits, s_hits = match_topics(title, topics), match_topics(text, topics)
            if not t_hits and not s_hits:
                continue
            merged = {}
            for hits in (t_hits, s_hits):
                for k, terms in hits.items():
                    merged[k] = sorted(set(merged.get(k, [])) | set(terms))
            mentions = sum(1 for t in topics.values() for _ in t["regex"].finditer(text))
            # How central is the technology? Title match = the bill is about it.
            # Otherwise several mentions, or any mention in a short summary, is
            # substantial; one or two mentions in a long summary is passing.
            if t_hits:
                relevance = "primary"
            elif mentions >= 3 or len(text) <= 1200:
                relevance = "substantial"
            else:
                relevance = "passing"
            why = []
            if t_hits:
                why.append("title mentions " + ", ".join(
                    '"%s"' % x for x in sorted({x for v in t_hits.values() for x in v})))
            if mentions:
                why.append("%d mention%s in the CRS summary (%s)" % (
                    mentions, "" if mentions == 1 else "s",
                    ", ".join('"%s"' % x for x in sorted({x for v in s_hits.values() for x in v})[:6])))
            found[key] = {
                "type": key[0], "number": key[1], "title": title, "topics": merged,
                "relevance": relevance, "why": "; ".join(why), "summary": text,
                "summary_as_of": "%s (%s)" % (s.get("actionDesc") or "", s.get("actionDate") or "") if s else ""}
        return found

    def enrich(self, c):
        base = "bill/%d/%s/%s" % (self.congress, c["type"], c["number"])
        b = self._get(base).get("bill") or {}
        latest = b.get("latestAction") or {}
        c.update(
            title=b.get("title") or c["title"],
            introduced=b.get("introducedDate") or "",
            policy_area=(b.get("policyArea") or {}).get("name") or "",
            latest_action=latest.get("text") or "",
            latest_action_date=latest.get("actionDate") or "",
            enacted=bool(b.get("laws")) or bool(ENACTED_RE.search(latest.get("text") or "")),
            sponsors=[s.get("fullName") or " ".join(filter(None, [s.get("firstName"), s.get("lastName")]))
                      for s in b.get("sponsors") or []],
            cosponsors=[],
            url="https://www.congress.gov/bill/%s-congress/%s/%s"
                % (ordinal(self.congress), TYPE_SLUG[c["type"]], c["number"]),
        )
        if c["enacted"]:
            return c
        if (b.get("cosponsors") or {}).get("count"):
            for co in self._paged(base + "/cosponsors", "cosponsors"):
                if co.get("sponsorshipWithdrawnDate"):
                    continue
                c["cosponsors"].append({"name": co.get("fullName") or "",
                                        "original": bool(co.get("isOriginalCosponsor")),
                                        "date": co.get("sponsorshipDate") or ""})
        if self.titles_only and (b.get("summaries") or {}).get("count"):
            sums = self._get(base + "/summaries", limit=250).get("summaries") or []
            if sums:
                s = max(sums, key=lambda x: (x.get("actionDate") or "", x.get("updateDate") or ""))
                c["summary"] = strip_html(s.get("text"))
                c["summary_as_of"] = "%s (%s)" % (s.get("actionDesc") or "", s.get("actionDate") or "")
        return c

# ---------------------------------------------------------------------------
# CourtListener
# ---------------------------------------------------------------------------
class CaseLaw:
    """CourtListener search, paced and budgeted for the free tier
    (5 requests/minute, 50/hour, 125/day). Finished searches are saved for
    30 days, so each rerun only spends requests on searches still missing."""
    SPACING = 12.5          # seconds between live requests
    KEEP = 30 * 24 * 3600   # how long saved searches stay valid

    def __init__(self, http, token, per_query, courts, budget):
        self.http, self.token, self.n, self.courts = http, token, per_query, courts
        self.budget, self.used, self.pending, self.last = budget, 0, 0, 0.0
        self.stopped = False

    def search(self, query):
        params = {"q": query, "type": "o", "order_by": "score desc"}
        if self.courts:
            params["court"] = self.courts
        data = self.http.peek(CL_SEARCH, params, ttl=self.KEEP, force=True)
        if data is None:
            if self.stopped or self.used >= self.budget:
                self.pending += 1
                return []
            time.sleep(max(0.0, self.last + self.SPACING - time.time()))
            headers = {"Authorization": "Token " + self.token} if self.token else {}
            try:
                data = self.http.get(CL_SEARCH, params, headers, ttl=0, max_wait=90)
            except RateLimited as e:
                log("  CourtListener's hourly/daily allowance is used up (resets in about %d min)."
                    % (e.wait // 60 + 1))
                self.stopped = True
                self.pending += 1
                return []
            except ApiError as e:
                log("  ! CourtListener unavailable (%s)." % e)
                if not self.token:
                    log("    Set COURTLISTENER_TOKEN (free account) and rerun.")
                self.stopped = True
                self.pending += 1
                return []
            finally:
                self.last = time.time()
            self.used += 1
            if self.used % 5 == 0:
                log("  %d new court searches done" % self.used)
        out = []
        for r in (data.get("results") or [])[: self.n]:
            cites = r.get("citation") or []
            ops = r.get("opinions") or []
            out.append({
                "id": r.get("cluster_id"),
                "name": strip_html(r.get("caseName") or ""),
                "court": r.get("court") or "",
                "date": r.get("dateFiled") or "",
                "citation": cites[0] if cites else (r.get("docketNumber") or ""),
                "cited_by": r.get("citeCount") or 0,
                "url": CL_SITE + (r.get("absolute_url") or ""),
                "snippet": strip_html(ops[0].get("snippet") or "")[:400] if ops else "",
                "query": query,
            })
        return out


def gather_cases(bills, topics, cl, max_term_queries, per_bill):
    used = sorted({k for b in bills for k in b["topics"]})
    log("Searching case law for %d topics (paced to CourtListener's 5-per-minute limit)..." % len(used))
    # Round-robin so every topic gets its first search before any gets a second.
    results = {}
    for i in range(max(len(topics[k]["case_queries"]) for k in used)):
        for key in used:
            qs = topics[key]["case_queries"]
            if i < len(qs):
                results[qs[i]] = cl.search(qs[i])
    topic_cases = {}
    for key in used:
        seen, rows = set(), []
        for q in topics[key]["case_queries"]:
            for c in results[q]:
                if c["id"] not in seen:
                    seen.add(c["id"])
                    rows.append(c)
        topic_cases[key] = rows

    def norm(term):
        term = TERM_ALIASES.get(term, term)
        return term if len(term) >= 5 else None

    counts = Counter(t for b in bills for terms in b["topics"].values()
                     for t in {norm(x) for x in terms} if t)
    top_terms = [t for t, _ in counts.most_common(max_term_queries)]
    log("Searching case law for %d specific technologies named in bills..." % len(top_terms))
    term_cases = {t: cl.search('"%s" AND %s' % (t, DOCTRINE_CLAUSE)) for t in top_terms}

    for b in bills:
        seen, rows = set(), []
        terms = sorted({norm(x) for ts in b["topics"].values() for x in ts} - {None},
                       key=lambda t: counts[t])  # rarest (most specific) first
        pools = [term_cases.get(t, [])[:3] for t in terms] + [topic_cases.get(k, []) for k in b["topics"]]
        for pool in pools:
            for c in pool:
                if c["id"] not in seen and len(rows) < per_bill:
                    seen.add(c["id"])
                    rows.append(c)
        b["cases"] = rows
    return topic_cases


# ---------------------------------------------------------------------------
# Output
# ---------------------------------------------------------------------------
def bill_id(b):
    return "%s %s" % (TYPE_LABEL[b["type"]], b["number"])


def case_line(c):
    year = c["date"][:4]
    return "%s, %s (%s %s)" % (c["name"], c["citation"], c["court"], year)


# ---------------------------------------------------------------------------
# What changed since the last run
# ---------------------------------------------------------------------------
def load_baseline(out, scope):
    """Return the snapshot to compare against: the most recent run from an
    earlier day that used the same settings. Reruns on the same day keep
    comparing against it, so changes do not vanish when you rerun."""
    prev, base = out / "bills.json", out / "baseline.json"
    try:
        text = prev.read_text(encoding="utf-8")
        p = json.loads(text)
        if p.get("scope") == scope and p.get("generated", "")[:10] < dt.date.today().isoformat():
            base.write_text(text, encoding="utf-8")
    except (OSError, ValueError):
        pass
    try:
        b = json.loads(base.read_text(encoding="utf-8"))
        return b if b.get("scope") == scope else None
    except (OSError, ValueError):
        return None


def mark_changes(bills, baseline):
    """Set b["changes"] on each bill. Returns (baseline date, bills no longer listed)."""
    for b in bills:
        b["changes"] = []
    if not baseline:
        return None, []
    old = {(x["type"], x["number"]): x for x in baseline.get("bills") or []}
    for b in bills:
        o = old.get((b["type"], b["number"]))
        if o is None:
            b["changes"].append("New on this list")
            continue
        before = {c["name"] for c in o.get("cosponsors") or []}
        added = [c["name"] for c in b["cosponsors"] if c["name"] not in before]
        if added:
            b["changes"].append("%d new cosponsor%s: %s" % (len(added), "" if len(added) == 1 else "s",
                                                             ", ".join(added)))
        if (b["latest_action_date"], b["latest_action"]) != (o.get("latest_action_date"), o.get("latest_action")):
            b["changes"].append("New action: " + b["latest_action"])
    now = {(b["type"], b["number"]) for b in bills}
    gone = [bill_id(x) for k, x in old.items() if k not in now]
    return baseline.get("generated", "")[:10], gone


# ---------------------------------------------------------------------------
# Output files
# ---------------------------------------------------------------------------
def write_csv(path, bills, topics):
    with open(path, "w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f)
        w.writerow(["Bill", "Title", "Relevance", "Why it matched", "Topics", "Sponsor", "Cosponsor count",
                    "Cosponsors", "Introduced", "Latest action date", "Latest action", "Changed since last run",
                    "Policy area", "Synopsis", "Congress.gov URL", "Potentially relevant cases", "Case URLs"])
        for b in bills:
            w.writerow([bill_id(b), b["title"], REL_LABEL[b["relevance"]], b["why"],
                        "; ".join(topics[k]["label"] for k in b["topics"]),
                        "; ".join(b["sponsors"]), len(b["cosponsors"]),
                        "; ".join(c["name"] for c in b["cosponsors"]), b["introduced"],
                        b["latest_action_date"], b["latest_action"], "; ".join(b["changes"]), b["policy_area"],
                        b["summary"] or "(no CRS summary published yet)", b["url"],
                        " | ".join(case_line(c) for c in b["cases"]),
                        " | ".join(c["url"] for c in b["cases"])])


def write_html(path, bills, topics, topic_cases, congress, pending=0, since=None, gone=()):
    e = html.escape

    def case_li(c):
        return ('<li><a href="%s" target="_blank" rel="noopener">%s</a> <span class="meta">%s &middot; %s &middot; %s'
                ' &middot; cited by %s</span>%s</li>'
                % (e(c["url"]), e(c["name"]), e(c["citation"]), e(c["court"]), e(c["date"]), c["cited_by"],
                   '<div class="snip">%s</div>' % e(c["snippet"]) if c["snippet"] else ""))

    used = [k for k in topics if any(k in b["topics"] for b in bills)]
    rel_n = Counter(b["relevance"] for b in bills)
    changed = [b for b in bills if b["changes"]]
    parts = ["""<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Emerging-tech legislation tracker</title><style>
body{font:15px/1.5 system-ui,-apple-system,Segoe UI,sans-serif;max-width:980px;margin:0 auto;padding:24px;color:#1c2330;background:#f6f7f9}
h1{font-size:24px;margin:0 0 4px}h2{font-size:18px;margin:32px 0 8px}h3{font-size:16px;margin:0 0 6px}
.note{background:#fff8e1;border:1px solid #ecd58a;border-radius:6px;padding:10px 14px;margin:14px 0;font-size:13.5px}
.news{background:#e9f6ec;border-color:#a9d5b3}
.bar{position:sticky;top:0;background:#f6f7f9;padding:10px 0;z-index:2}
input[type=search]{width:100%;padding:9px 12px;font-size:15px;border:1px solid #b8c0cc;border-radius:6px;box-sizing:border-box}
.chips{margin-top:8px}.chip{display:inline-block;border:1px solid #b8c0cc;border-radius:14px;padding:2px 10px;margin:2px 4px 2px 0;font-size:13px;cursor:pointer;background:#fff;color:#1c2330}
.chip.on{background:#1d3b6b;color:#fff;border-color:#1d3b6b}
.opts{margin-top:6px;font-size:13px;color:#5a6475}.opts label{margin-right:14px;cursor:pointer}
.bill{background:#fff;border:1px solid #d9dee6;border-radius:8px;padding:16px 18px;margin:12px 0}
.tag,.rel{display:inline-block;border-radius:4px;padding:1px 7px;font-size:12px;margin-right:4px}
.tag{background:#e6edf7;color:#1d3b6b}.rel{font-weight:600;color:#fff}
.rel-primary{background:#1d3b6b}.rel-substantial{background:#4d6f9f}.rel-passing{background:#8a93a3}
.why{color:#5a6475;font-size:13px;margin-top:4px}
.chg{background:#e9f6ec;border-left:3px solid #3c9a56;padding:4px 10px;margin:8px 0;font-size:13.5px}
.meta{color:#5a6475;font-size:13px}.lbl{font-weight:600}
.sum{white-space:pre-wrap;margin:8px 0}.snip{color:#444c5a;font-size:13px;margin:2px 0 6px}
ul{padding-left:20px;margin:6px 0}li{margin:4px 0}details{margin:6px 0}summary{cursor:pointer}
a{color:#1d4f9c}#count{font-size:13px;color:#5a6475;margin-top:6px}
</style></head><body>"""]
    parts.append("<h1>Pending emerging-technology legislation &mdash; %s Congress</h1>" % ordinal(congress))
    parts.append('<div class="meta">Generated %s &middot; %d bills (%d primary focus, %d substantial, %d passing mention)'
                 ' &middot; sources: Congress.gov API, CourtListener</div>'
                 % (dt.datetime.now().strftime("%B %d, %Y %H:%M"), len(bills), rel_n["primary"],
                    rel_n["substantial"], rel_n["passing"]))
    if since:
        n_new = sum(1 for b in bills if "New on this list" in b["changes"])
        n_cos = sum(1 for b in bills if any("cosponsor" in c for c in b["changes"]))
        n_act = sum(1 for b in bills if any(c.startswith("New action") for c in b["changes"]))
        gone_txt = ""
        if gone:
            gone_txt = " No longer listed (enacted or no longer matching): %s%s." % (
                e(", ".join(list(gone)[:15])), " and %d more" % (len(gone) - 15) if len(gone) > 15 else "")
        parts.append('<div class="note news"><b>Since the %s run:</b> %d bill%s new on this list, %d with new '
                     'cosponsors, %d with a new action.%s</div>'
                     % (e(since), n_new, "" if n_new == 1 else "s", n_cos, n_act, gone_txt))
    else:
        parts.append('<div class="note news"><b>First run with these settings.</b> Runs on later days will flag new '
                     'bills, new cosponsors, and new actions here.</div>')
    parts.append('<div class="note"><b>Research aid, not legal advice.</b> Bills are selected by keyword, so expect some '
                 'false positives and misses. Synopses are the Congressional Research Service summaries. Cases are '
                 'search leads matched by topic and by the technologies each bill names; they have not been reviewed '
                 'for relevance or checked for subsequent history.</div>')
    if pending:
        parts.append('<div class="note"><b>Case law is incomplete:</b> %d court searches are still waiting on '
                     'CourtListener\'s free-tier limits. Run the tool again later to fill them in.</div>' % pending)
    hide_default = " checked" if rel_n["passing"] and (rel_n["primary"] or rel_n["substantial"]) else ""
    parts.append('<div class="bar"><input type="search" id="q" placeholder="Filter by bill, sponsor, keyword...">'
                 '<div class="chips">%s</div><div class="opts">'
                 '<label><input type="checkbox" id="hidepass"%s> Hide passing mentions (%d)</label>'
                 '<label><input type="checkbox" id="onlychg"> Only bills changed since last run (%d)</label>'
                 '</div><div id="count"></div></div>'
                 % ("".join('<button class="chip" data-t="%s">%s (%d)</button>'
                            % (k, e(topics[k]["label"]), sum(1 for b in bills if k in b["topics"])) for k in used),
                    hide_default, rel_n["passing"], len(changed)))
    for b in bills:
        cos = b["cosponsors"]
        cos_html = "none"
        if cos:
            names = ", ".join(e(c["name"]) + ("*" if c["original"] else "") for c in cos)
            cos_html = names if len(cos) <= 6 else "<details><summary>%d cosponsors</summary>%s</details>" % (len(cos), names)
        parts.append('<div class="bill" data-topics="%s" data-rel="%s" data-chg="%d">'
                     % (" ".join(b["topics"]), b["relevance"], 1 if b["changes"] else 0))
        parts.append('<h3><a href="%s" target="_blank" rel="noopener">%s</a> &mdash; %s</h3>'
                     % (e(b["url"]), e(bill_id(b)), e(b["title"])))
        parts.append('<div><span class="rel rel-%s">%s</span>%s</div>' % (
            b["relevance"], REL_LABEL[b["relevance"]],
            "".join('<span class="tag">%s</span>' % e(topics[k]["label"]) for k in b["topics"])))
        parts.append('<div class="why">Why it matched: %s</div>' % e(b["why"]))
        if b["changes"]:
            parts.append('<div class="chg"><b>Since last run:</b> %s</div>' % e("; ".join(b["changes"])))
        parts.append('<div class="meta" style="margin-top:6px"><span class="lbl">Sponsor:</span> %s<br>'
                     '<span class="lbl">Cosponsors</span> (* = original): %s<br>'
                     '<span class="lbl">Introduced:</span> %s &middot; <span class="lbl">Latest action</span> (%s): %s</div>'
                     % (e("; ".join(b["sponsors"]) or "n/a"), cos_html, e(b["introduced"]),
                        e(b["latest_action_date"]), e(b["latest_action"])))
        if b["summary"]:
            parts.append('<div class="sum">%s</div><div class="meta">CRS summary as of: %s</div>'
                         % (e(b["summary"]), e(b["summary_as_of"])))
        else:
            parts.append('<div class="sum meta"><i>No CRS summary published yet; see the bill text on Congress.gov.</i></div>')
        if b["cases"]:
            parts.append("<details><summary>Potentially relevant case law (%d)</summary><ul>%s</ul></details>"
                         % (len(b["cases"]), "".join(case_li(c) for c in b["cases"])))
        parts.append("</div>")
    parts.append("<h2>Case law by topic</h2>")
    for k in used:
        rows = topic_cases.get(k) or []
        parts.append("<details><summary><b>%s</b> (%d cases)</summary><ul>%s</ul></details>"
                     % (e(topics[k]["label"]), len(rows), "".join(case_li(c) for c in rows)))
    parts.append("""<script>
const q=document.getElementById('q'),hp=document.getElementById('hidepass'),oc=document.getElementById('onlychg'),
chips=[...document.querySelectorAll('.chip')],bills=[...document.querySelectorAll('.bill')],cnt=document.getElementById('count');
function apply(){const s=q.value.toLowerCase(),on=chips.filter(c=>c.classList.contains('on')).map(c=>c.dataset.t);let n=0;
bills.forEach(b=>{const t=b.dataset.topics.split(' ');
const show=(!s||b.textContent.toLowerCase().includes(s))&&(!on.length||on.some(x=>t.includes(x)))
&&(!hp.checked||b.dataset.rel!=='passing')&&(!oc.checked||b.dataset.chg==='1');
b.style.display=show?'':'none';if(show)n++;});cnt.textContent='Showing '+n+' of '+bills.length+' bills';}
q.addEventListener('input',apply);hp.addEventListener('change',apply);oc.addEventListener('change',apply);
chips.forEach(c=>c.addEventListener('click',()=>{c.classList.toggle('on');apply();}));apply();
</script></body></html>""")
    Path(path).write_text("\n".join(parts), encoding="utf-8")


# ---------------------------------------------------------------------------
def main(argv=None):
    ap = argparse.ArgumentParser(description="Track pending emerging-tech bills in Congress and related case law.")
    ap.add_argument("--congress", type=int, default=current_congress(), help="Congress number (default: current)")
    ap.add_argument("--topics", default="", help="Comma-separated topic keys (default: all). Options: " + ", ".join(TOPICS))
    ap.add_argument("--keyword", action="append", default=[], help="Extra keyword/phrase to track (repeatable)")
    ap.add_argument("--include-resolutions", action="store_true", help="Also scan simple/concurrent resolutions")
    ap.add_argument("--titles-only", action="store_true", help="Match bill titles only (faster, fewer hits)")
    ap.add_argument("--skip-passing", action="store_true", help="Leave out bills that only mention a topic in passing")
    ap.add_argument("--max-bills", type=int, default=0, help="Stop after the N most relevant bills (for trial runs)")
    ap.add_argument("--no-cases", action="store_true", help="Skip the case law search")
    ap.add_argument("--cases-per-query", type=int, default=5)
    ap.add_argument("--cases-per-bill", type=int, default=8)
    ap.add_argument("--case-budget", type=int, default=45,
                    help="Max new CourtListener searches per run (free tier: 50/hour, 125/day)")
    ap.add_argument("--max-term-queries", type=int, default=18, help="Cap on technology-specific case searches")
    ap.add_argument("--courts", default="", help='CourtListener court ids, space-separated, e.g. "scotus cadc ca9"')
    ap.add_argument("--out", default="", help="Output directory (default: techlaw_output next to this script)")
    ap.add_argument("--cache-hours", type=float, default=12, help="Reuse Congress.gov responses newer than this")
    ap.add_argument("--refresh", action="store_true", help="Re-download Congress data (saved court searches are kept)")
    ap.add_argument("--no-open", action="store_true", help="Do not open the report in a browser when done")
    ap.add_argument("--workers", type=int, default=6)
    args = ap.parse_args(argv)

    load_keys()
    api_key = os.environ.get("CONGRESS_API_KEY", "").strip()
    if not api_key:
        sys.exit("No Congress.gov key found. Put CONGRESS_API_KEY=your_key in keys.txt next to this script.\n"
                 "Free key: https://api.congress.gov/sign-up/")
    selected = [t.strip() for t in args.topics.split(",") if t.strip()]
    bad = [t for t in selected if t not in TOPICS]
    if bad:
        sys.exit("Unknown topic(s): %s. Options: %s" % (", ".join(bad), ", ".join(TOPICS)))

    out = Path(args.out) if args.out else SCRIPT_DIR / "techlaw_output"
    out.mkdir(parents=True, exist_ok=True)
    http = Http(out / ".cache", args.cache_hours, args.refresh)
    topics = compile_topics(selected, args.keyword)
    cg = Congress(http, api_key, args.congress, args.workers)
    types = BILL_TYPES_ALL if args.include_resolutions else BILL_TYPES_DEFAULT
    scope = {"congress": args.congress, "topics": sorted(selected), "keywords": sorted(args.keyword),
             "types": types, "titles_only": args.titles_only, "skip_passing": args.skip_passing,
             "max_bills": args.max_bills}
    baseline = load_baseline(out, scope)

    try:
        log("Scanning the %s Congress..." % ordinal(args.congress))
        cands = list(cg.scan(types, topics, args.titles_only).values())
        if args.skip_passing:
            cands = [c for c in cands if c["relevance"] != "passing"]
        cands.sort(key=lambda c: (REL_RANK[c["relevance"]], types.index(c["type"]), int(c["number"])))
        if args.max_bills:
            cands = cands[: args.max_bills]
        n = Counter(c["relevance"] for c in cands)
        log("%d bills match (%d primary focus, %d substantial, %d passing mention). "
            "Pulling sponsors and cosponsors..." % (len(cands), n["primary"], n["substantial"], n["passing"]))
        bills = []
        with cf.ThreadPoolExecutor(args.workers) as pool:
            for i, b in enumerate(pool.map(cg.enrich, cands), 1):
                if not b["enacted"]:
                    bills.append(b)
                if i % 100 == 0:
                    log("  %d/%d" % (i, len(cands)))
    except ApiError as e:
        sys.exit("Error: %s" % e)
    log("%d pending (%d already enacted were dropped)." % (len(bills), len(cands) - len(bills)))

    topic_cases, pending = {}, 0
    for b in bills:
        b["cases"] = []
    if not args.no_cases and bills:
        cl = CaseLaw(http, os.environ.get("COURTLISTENER_TOKEN", "").strip(), args.cases_per_query, args.courts,
                     args.case_budget)
        if not cl.token:
            log("Note: no COURTLISTENER_TOKEN in keys.txt; trying anonymously (may be refused or throttled).")
        topic_cases = gather_cases(bills, topics, cl, args.max_term_queries, args.cases_per_bill)
        pending = cl.pending

    since, gone = mark_changes(bills, baseline)
    bills.sort(key=lambda b: b["latest_action_date"], reverse=True)
    bills.sort(key=lambda b: REL_RANK[b["relevance"]])  # stable: most relevant first, newest action within each
    report = out / "report.html"
    write_html(report, bills, topics, topic_cases, args.congress, pending, since, gone)
    write_csv(out / "bills.csv", bills, topics)
    (out / "bills.json").write_text(json.dumps({
        "generated": dt.datetime.now().isoformat(timespec="seconds"), "congress": args.congress, "scope": scope,
        "bills": bills, "topic_cases": topic_cases}, indent=2), encoding="utf-8")
    log("Done. Report: %s" % report)
    if since:
        log("%d bills changed since the %s run." % (sum(1 for b in bills if b["changes"]), since))
    if pending:
        log("Case law is partial: %d court searches are still to do. CourtListener's free tier allows "
            "50 searches an hour and 125 a day.\nRun this again in about an hour to fill in "
            "more; finished searches are saved, so nothing is repeated." % pending)
    if not args.no_open:
        try:
            webbrowser.open(report.resolve().as_uri())
        except Exception:
            pass


if __name__ == "__main__":
    main()
