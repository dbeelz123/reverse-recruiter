"""Read job postings from company job boards: the target-employer sweep, and postings found elsewhere by address.

Usage:
  python engine/boards.py sweep [--only <name>[,<name>...]] [--out <file.json>]
        Read the open roles of every target employer whose job system is readable (6-system/target-employers.json:
        'system', 'board', 'readable'), keep the titles in the user's field, and write one row per posting with
        its full text to 6-system/board-sweeps/sweep-<date>.json (or --out). Then run
        `triaged.py check <that file>` to mark the postings decided before.
  python engine/boards.py read <url | urls.json> [--out <file.json>]
        Read postings by address (one URL, or a JSON list of objects with 'url' or 'original_url', such as the
        listings a job-board connector returned): the company's own board first, then the page's schema.org
        JobPosting, then the page text. Writes the rows to --out (default: 6-system/board-sweeps/read-<date>.json).
Every command also takes --data <folder>.

Reading is read-only and polite: robots.txt is honored (a disallowed address is skipped and counted), one request
at a time with a pause between requests, and a plain user agent.

Job systems read: Greenhouse, Ashby and Lever (public feeds), Workday (the career site's own JSON), Oracle
Recruiting Cloud (its REST search), Avature (Lenovo- and BMC-style career sites), Jobvite, BambooHR, Paylocity,
IBM's careers search (listing summaries only: its posting pages answer with an empty page), Google's careers
pages (robots.txt allows the first results page only, so several narrow searches are run) and ServiceNow's
sitemap. Tested 2026-12-31 to 2027-01-01; see docs/how-it-works.md for the systems that can't be read.
"""
import datetime
import html
import json
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import urllib.robotparser
from pathlib import Path

from paths import DataFileError, Paths, read_json, write_json

UA = "job-board-reader/0.1 (personal use)"

# Titles kept from a board: the roles the search covers, at a senior level, without the titles it never wants.
ROLE = re.compile(r"\b(product manager|technical program manager|product lead|product owner|solutions? architect|"
                  r"technical architect|cloud architect|program manager|product management|enterprise architect|"
                  r"partner architect|portfolio manager)\b", re.I)
LEVEL = re.compile(r"\b(senior|sr\.?|staff|principal|lead|group|iii|iv|advisory|distinguished|consulting|consultant|"
                   r"expert)\b", re.I)
NOT = re.compile(r"\b(vp|vice president|director|intern|internship|associate|apprentice|head of|chief|graduate|"
                 r"student)\b", re.I)
KEYWORDS = ("product manager", "program manager", "architect", "product owner")


def wanted(title):
    return bool(title and ROLE.search(title) and LEVEL.search(title) and not NOT.search(title))


def text(h):
    """HTML to plain text, one block per line."""
    h = re.sub(r"(?is)<(script|style|noscript)\b.*?</\1\s*>", "\n", html.unescape(h or ""))
    t = html.unescape(re.sub(r"<[^>]+>", "\n", h))
    return re.sub(r"\n\s*\n+", "\n", t).strip()


class Fetcher:
    """One request at a time, a pause after each, robots.txt honored. get() returns (status, body): body is parsed
    JSON when the answer is JSON, else text; (status, None) on an error. status is "robots" when robots.txt
    disallows the address."""

    def __init__(self, pause=1.2):
        self.pause = pause
        self.robots = {}
        self.counts = {"requests": 0, "robots": 0, "errors": 0}

    def allowed(self, url):
        p = urllib.parse.urlsplit(url)
        base = f"{p.scheme}://{p.netloc}"
        if base not in self.robots:
            rp = urllib.robotparser.RobotFileParser()
            try:
                req = urllib.request.Request(base + "/robots.txt", headers={"User-Agent": UA})
                rp.parse(urllib.request.urlopen(req, timeout=20).read().decode("utf-8", "replace").splitlines())
            except Exception:
                rp.parse([])  # no robots.txt (or none readable): nothing is disallowed
            self.robots[base] = rp
        return self.robots[base].can_fetch(UA, url)

    def get(self, url, body=None):
        if not self.allowed(url):
            self.counts["robots"] += 1
            return "robots", None
        h = {"User-Agent": UA, "Accept": "application/json, text/html;q=0.9"}
        data = None
        if body is not None:
            h["Content-Type"] = "application/json"
            data = json.dumps(body).encode()
        self.counts["requests"] += 1
        try:
            req = urllib.request.Request(url, data=data, headers=h, method="POST" if data else "GET")
            with urllib.request.urlopen(req, timeout=40) as r:
                raw = r.read().decode("utf-8", "replace")
                try:
                    return r.status, json.loads(raw)
                except ValueError:
                    return r.status, raw
        except urllib.error.HTTPError as e:
            self.counts["errors"] += 1
            return e.code, None
        except Exception as e:
            self.counts["errors"] += 1
            return str(e)[:80], None
        finally:
            time.sleep(self.pause)


def row(company, title, url, txt, system, location="", workplace=None, posted=None, full=True):
    return {"company": company, "title": (title or "").strip(), "feed_url": url, "location": location or "",
            "workplace": workplace, "posted": posted, "system": system, "full_text": full, "text": txt or ""}


# --- One reader per job system: (employer name, board field, get) -> rows ----------------------------------------

def greenhouse(name, board, get):
    out = []
    for slug in [s.split(" ")[0] for s in re.split(r";\s*", board) if s.strip()]:
        st, d = get(f"https://boards-api.greenhouse.io/v1/boards/{slug}/jobs?content=true")
        for j in (d or {}).get("jobs", []) if isinstance(d, dict) else []:
            if wanted(j.get("title")):
                out.append(row(name, j["title"], j.get("absolute_url"), text(j.get("content")), "greenhouse",
                               (j.get("location") or {}).get("name", ""), posted=j.get("updated_at")))
    return out


def ashby(name, board, get):
    st, d = get(f"https://api.ashbyhq.com/posting-api/job-board/{board}?includeCompensation=true")
    out = []
    for j in (d or {}).get("jobs", []) if isinstance(d, dict) else []:
        if j.get("isListed", True) and wanted(j.get("title")):
            pay = (j.get("compensation") or {}).get("compensationTierSummary")
            out.append(row(name, j["title"], j.get("jobUrl"),
                           (j.get("descriptionPlain") or text(j.get("descriptionHtml"))) + (f"\nPay: {pay}" if pay else ""),
                           "ashby", j.get("location", ""), "Remote" if j.get("isRemote") else j.get("workplaceType"),
                           j.get("publishedAt")))
    return out


def lever_text(j):
    lists = "\n".join(x.get("text", "") + ":\n" + text(x.get("content")) for x in j.get("lists", []))
    return "\n".join([j.get("descriptionPlain", ""), lists, j.get("additionalPlain") or ""])


def lever(name, board, get):
    st, d = get(f"https://api.lever.co/v0/postings/{board}?mode=json")
    return [row(name, j["text"], j.get("hostedUrl"), lever_text(j), "lever", (j.get("categories") or {}).get("location", ""),
                j.get("workplaceType")) for j in (d if isinstance(d, list) else []) if wanted(j.get("text"))]


def workday_base(board):
    """'https://acme.wd5.myworkdayjobs.com/Careers' -> (host, site, JSON base)."""
    b = re.sub(r"^https?://", "", board).rstrip("/")
    host, site = b.split("/")[0], b.split("/")[-1]
    return host, site, f"https://{host}/wday/cxs/{host.split('.')[0]}/{site}"


def workday(name, board, get, keywords=KEYWORDS, pages=5):
    host, site, base = workday_base(board)
    seen = {}
    for kw in keywords:
        for off in range(0, 20 * pages, 20):
            st, d = get(base + "/jobs", {"appliedFacets": {}, "limit": 20, "offset": off, "searchText": kw})
            ps = (d or {}).get("jobPostings", []) if isinstance(d, dict) else []
            for p in ps:
                seen.setdefault(p.get("externalPath"), p)
            if len(ps) < 20:
                break
    out = []
    for path, p in seen.items():
        if not path or not wanted(p.get("title")):
            continue
        st, d = get(base + path)
        i = (d or {}).get("jobPostingInfo") if isinstance(d, dict) else None
        if not i:
            continue
        loc = "; ".join([i.get("location") or ""] + (i.get("additionalLocations") or []))
        out.append(row(name, p["title"], f"https://{host}/{site}{path}", text(i.get("jobDescription")), "workday", loc,
                       i.get("remoteType"), i.get("startDate")))
    return out


US_LOCATION_ID = "300000000149325"  # Oracle Recruiting Cloud's id for the United States (same on every tenant tested)


def oracle(name, board, get, keywords=KEYWORDS):
    m = re.match(r"(?:https?://)?([^/]+)/.*?/sites/([^/?#]+)", board)
    if not m:
        return []
    host, site = m.groups()
    api = f"https://{host}/hcmRestApi/resources/latest"
    seen = {}
    for kw in keywords:
        for off in range(0, 200, 25):
            st, d = get(f"{api}/recruitingCEJobRequisitions?onlyData=true&expand=requisitionList.secondaryLocations"
                        f"&finder=findReqs;siteNumber={site},keyword={urllib.parse.quote(kw)},"
                        f"locationId={US_LOCATION_ID},limit=25,offset={off}")
            items = (d or {}).get("items") if isinstance(d, dict) else None
            reqs = (items or [{}])[0].get("requisitionList", []) if items else []
            for j in reqs:
                seen.setdefault(j.get("Id"), j)
            if len(reqs) < 25:
                break
    out = []
    for i, j in seen.items():
        if not i or not wanted(j.get("Title")) or j.get("PrimaryLocationCountry") not in ("US", None):
            continue
        st, d = get(f'{api}/recruitingCEJobRequisitionDetails?expand=all&onlyData=true&finder=ById;Id="{i}",'
                    f'siteNumber={site}')
        it = ((d or {}).get("items") or [{}])[0] if isinstance(d, dict) else {}
        body = text("\n".join(it.get(k) or "" for k in ("ExternalDescriptionStr", "ExternalQualificationsStr",
                                                        "ExternalResponsibilitiesStr", "CorporateDescriptionStr")))
        locs = "; ".join([j.get("PrimaryLocation") or ""] + [s.get("Name", "") for s in j.get("secondaryLocations") or []])
        out.append(row(name, j["Title"], f"https://{host}/hcmUI/CandidateExperience/en/sites/{site}/job/{i}", body,
                       "oracle", locs, j.get("WorkplaceType") or None, j.get("PostedDate"), full=bool(body)))
    return out


def avature(name, board, get, keywords=KEYWORDS):
    base = "https://" + re.sub(r"^https?://", "", board).rstrip("/").removesuffix("/SearchJobs")
    links = {}
    for kw in keywords:
        for off in range(0, 60, 12):
            st, d = get(f"{base}/SearchJobs/?search={urllib.parse.quote_plus(kw)}&jobOffset={off}")
            new = 0
            for u, t in re.findall(r'href="(https?://[^"]*/JobDetail/[^"]+)"[^>]*>\s*([^<]{4,160}?)\s*<',
                                   d if isinstance(d, str) else ""):
                if t.strip().lower() in ("apply", "read more", "view job") or u in links:
                    continue
                links[u] = t.strip()
                new += 1
            if not new:
                break
    out = []
    for u, t in links.items():
        if not wanted(t):
            continue
        st, d = get(u)
        d = d if isinstance(d, str) else ""
        body = text(d)
        out.append(row(name, t, u, body[:30000], "avature", avature_location(d), full=len(body) > 1500))
    return out


def avature_location(page):
    """Avature shows a posting's place as labeled fields (Country/Region, State, City, Additional Locations)."""
    fields = re.findall(r'field__label[^>]*>(.*?)</div>\s*<div class="article__content__view__field__value[^"]*">'
                        r'(.*?)</div>', page, re.S)
    parts = [" ".join(text(v).split()) for k, v in fields
             if re.search(r"country|state|city|location", text(k), re.I) and text(v).strip()]
    return "; ".join(parts)


def jobvite(name, board, get):
    co = board.strip("/").split("/")[-1]
    st, d = get(f"https://jobs.jobvite.com/{co}/jobs")
    out = []
    for path, t in dict(re.findall(r'href="(/' + re.escape(co) + r'/job/[^"]+)"[^>]*>\s*([^<]{3,160}?)\s*<',
                                   d if isinstance(d, str) else "")).items():
        if not wanted(t):
            continue
        st, dd = get("https://jobs.jobvite.com" + path)
        dd = dd if isinstance(dd, str) else ""
        m = re.search(r'class="jv-job-detail-meta"[^>]*>(.*?)</p>', dd, re.S)
        out.append(row(name, t, "https://jobs.jobvite.com" + path, text(dd)[:30000], "jobvite",
                       " ".join(text(m.group(1)).split()) if m else ""))
    return out


def bamboohr(name, board, get):
    sub = re.sub(r"^https?://", "", board).split(".")[0]
    st, d = get(f"https://{sub}.bamboohr.com/careers/list")
    out = []
    for j in (d or {}).get("result", []) if isinstance(d, dict) else []:
        if not wanted(j.get("jobOpeningName")):
            continue
        st, dd = get(f"https://{sub}.bamboohr.com/careers/{j['id']}/detail")
        jo = ((dd or {}).get("result") or {}).get("jobOpening", {}) if isinstance(dd, dict) else {}
        loc = j.get("location") or {}
        remote = "Remote" if j.get("isRemote") or str(j.get("locationType")) == "1" else None
        out.append(row(name, j["jobOpeningName"], f"https://{sub}.bamboohr.com/careers/{j['id']}",
                       text(jo.get("description")), "bamboohr",
                       ", ".join(x for x in (loc.get("city"), loc.get("state")) if x), remote))
    return out


def paylocity(name, board, get):
    st, d = get(board if board.startswith("http") else "https://" + board)
    m = re.search(r"window\.pageData\s*=\s*(\{.*?\});\s*\n", d if isinstance(d, str) else "", re.S)
    try:
        jobs = json.loads(m.group(1)).get("Jobs", []) if m else []
    except ValueError:
        jobs = []
    out = []
    for j in jobs:
        if not wanted(j.get("JobTitle")):
            continue
        u = f"https://recruiting.paylocity.com/Recruiting/Jobs/Details/{j['JobId']}"
        st, dd = get(u)
        out.append(row(name, j["JobTitle"], u, text(dd if isinstance(dd, str) else "")[:30000], "paylocity",
                       j.get("LocationName") or "", "Remote" if j.get("IsRemote") else None))
    return out


IBM_QUERIES = ("product manager", "program manager", "solution architect", "product owner", "technical architect")


def ibm(name, board, get, queries=IBM_QUERIES):
    """IBM's careers search (www-api.ibm.com). Posting pages answer with an empty page, so each row carries the
    listing summary only (full_text false): screen it as incomplete, or read the posting by hand."""
    hits = {}
    for kw in queries:
        for fr in range(0, 300, 50):
            body = {"appId": "careers", "scopes": ["careers2"], "size": 50, "from": fr, "lang": "zz",
                    "query": {"bool": {"must": [{"simple_query_string": {
                        "query": kw, "fields": ["keywords^1", "body^1", "title^2"]}}]}},
                    "sort": [{"_score": "desc"}], "localeSelector": {}, "sm": {"query": kw, "lang": "zz"},
                    "_source": ["_id", "title", "url", "description", "field_keyword_17", "field_keyword_19"]}
            st, d = get("https://www-api.ibm.com/search/api/v2", body)
            hs = (d or {}).get("hits", {}).get("hits", []) if isinstance(d, dict) else []
            for h in hs:
                s = h.get("_source") or {}
                hits.setdefault(s.get("url"), s)
            if len(hs) < 50:
                break
    out = []
    for u, s in hits.items():
        t = s.get("title", "")
        if not u or not wanted(t):
            continue
        unit = t.split(" - ")[0] if " - " in t else ""
        company = f"IBM ({unit})" if unit in ("Confluent", "HashiCorp", "Red Hat") else "IBM"
        out.append(row(company, t, u, "[listing summary only] " + text(s.get("description")), "ibm",
                       s.get("field_keyword_19", ""), s.get("field_keyword_17") or None, full=False))
    return out


GOOGLE_QUERIES = ("product manager cloud", "product manager infrastructure", "product manager storage",
                  "product manager migration", "technical program manager", "technical program manager cloud",
                  "program manager infrastructure", "solutions architect", "customer engineer infrastructure",
                  "product manager AI platform", "product manager enterprise", "product manager reliability")
GOOGLE = "https://www.google.com/about/careers/applications/"


def google(name, board, get, queries=GOOGLE_QUERIES):
    """Google's careers pages. robots.txt allows only the first page of results, so many narrow searches."""
    links = []
    for q in queries:
        st, d = get(f"{GOOGLE}jobs/results?q={urllib.parse.quote(q)}&location=United%20States")
        for p in re.findall(r'href="(jobs/results/\d+[^"?]*)', d if isinstance(d, str) else ""):
            if p not in links:
                links.append(p)
    out = []
    for p in links:
        if not wanted(p.split("/")[-1].replace("-", " ")):  # the address carries the title: skip a page not wanted
            continue
        st, d = get(GOOGLE + p)
        d = d if isinstance(d, str) else ""
        m = re.search(r"<title>([^<]+)", d)
        t = html.unescape(m.group(1)).split(" — ")[0].strip() if m else ""
        if not wanted(t):
            continue
        page = text(d)
        # The posting's own block follows "Back to jobs search" and its title; the results list on the left of the
        # page (other jobs, their places, their "Remote eligible") comes before it and is left out.
        i = page.find("Back to jobs search\n" + t)
        body = page[i + len("Back to jobs search\n"):][:20000] if i >= 0 else page[:20000]
        m = re.search(r"\nplace\n(.*?)\n(?:bar_chart|Apply)\n", body[:2000], re.S)
        place = " ".join(m.group(1).split()) if m else ""
        locs = place.replace(" ;", ";")
        remote = "Remote" if "remote eligible" in place.lower() else None
        out.append(row("Google", t, GOOGLE + p, body, "google", locs[:300], remote))
    return out


def jsonld(page):
    """The first schema.org JobPosting object in a page's JSON-LD, or None."""
    for m in re.finditer(r"<script[^>]*application/ld\+json[^>]*>(.*?)</script>", page or "", re.S):
        try:
            stack = [json.loads(m.group(1).strip())]
        except ValueError:
            continue
        while stack:
            n = stack.pop()
            if isinstance(n, list):
                stack += n
            elif isinstance(n, dict):
                t = n.get("@type")
                if "JobPosting" in (t if isinstance(t, list) else [t]):
                    return n
                stack += list(n.values())
    return None


def sitemap(name, board, get):
    """A career site whose sitemap lists every job (ServiceNow): titles from the addresses, text from the page."""
    host = re.sub(r"^https?://", "", board).split("/")[0].split(" ")[0]
    st, sm = get(f"https://{host}/sitemap.xml")
    out = []
    for u in re.findall(r"<loc>([^<]+)</loc>", sm if isinstance(sm, str) else ""):
        if "/jobs/" not in u:
            continue
        slug = u.rstrip("/").split("/")[-1]
        if not wanted(slug.replace("-", " ")):
            continue
        st, d = get(u)
        d = d if isinstance(d, str) else ""
        jp = jsonld(d) or {}
        # Without JSON-LD the page title reads "<job title>, <location> | <site>".
        head = html.unescape((re.search(r"<title>([^<]+)", d) or re.search(r"()", "")).group(1)).split(" | ")[0].strip()
        t0, _, place = head.rpartition(", ") if ", " in head else (head, "", "")
        t = jp.get("title") or t0 or slug.replace("-", " ").title()
        body = text(jp.get("description")) if jp.get("description") else text(d)[:20000]
        loc = json.dumps(jp.get("jobLocation"))[:300] if jp.get("jobLocation") else place
        out.append(row(name, t, u, body, "sitemap", loc, jp.get("jobLocationType"), jp.get("datePosted")))
    return out


def reader_for(entry):
    """The reader for a target-employer record, from its 'system' and 'board', or None."""
    s = (entry.get("system") or "").lower()
    b = (entry.get("board") or "").lower()
    if s in ("greenhouse", "ashby", "lever", "workday", "oracle", "jobvite", "bamboohr", "paylocity"):
        return globals()[s]
    if "avature" in s:
        return ibm if "ibm" in b or "ibm" in s else avature
    if s == "own-site":
        if "google.com" in b:
            return google
        if "sitemap" in b:
            return sitemap
    return None


def readable(entry):
    """Marked readable in target-employers.json: tested yes, a public feed, or partly."""
    r = str(entry.get("readable") or "").lower()
    return r.startswith(("yes", "tested", "public feed", "partial"))


# --- Reading one posting by address (for listings found on a job-board connector or a LinkedIn card) -------------

def read_url(u, get):
    """(how, location, text) for one posting address: the company board's own feed where the address names one,
    else the page's schema.org JobPosting, else the page text ('page'), else ('none:<status>', '', '')."""
    p = urllib.parse.urlsplit(u)
    q = urllib.parse.parse_qs(p.query)
    m = re.match(r"/([^/]+)/jobs/(\d+)", p.path)
    if "greenhouse.io" in p.netloc and m:
        st, d = get(f"https://boards-api.greenhouse.io/v1/boards/{m.group(1)}/jobs/{m.group(2)}")
        if isinstance(d, dict) and d.get("content"):
            return "greenhouse", (d.get("location") or {}).get("name", ""), text(d["content"])
    if "ashbyhq.com" in p.netloc and p.path.strip("/").count("/") >= 1:
        org, jid = p.path.strip("/").split("/")[:2]
        st, d = get(f"https://api.ashbyhq.com/posting-api/job-board/{org}?includeCompensation=true")
        for j in (d or {}).get("jobs", []) if isinstance(d, dict) else []:
            if j.get("id") == jid:
                pay = (j.get("compensation") or {}).get("compensationTierSummary") or ""
                return ("ashby", f"{j.get('location')} | remote={j.get('isRemote')} | {j.get('workplaceType')}",
                        text(j.get("descriptionHtml")) + (f"\nPay: {pay}" if pay else ""))
    if "lever.co" in p.netloc and p.path.strip("/").count("/") >= 1:
        co, jid = p.path.strip("/").split("/")[:2]
        st, d = get(f"https://api.lever.co/v0/postings/{co}/{jid}")
        if isinstance(d, dict) and d.get("text"):
            return "lever", json.dumps(d.get("categories")), lever_text(d)
    m = re.match(r"https://([^.]+)\.(wd\d+)\.myworkdayjobs\.com/(?:[a-z]{2}-[A-Z]{2}/)?([^/]+)(/job/.+?)(?:/apply)?/?$",
                 u.split("?")[0])
    if m:
        t, dc, site, path = m.groups()
        st, d = get(f"https://{t}.{dc}.myworkdayjobs.com/wday/cxs/{t}/{site}{path}")
        i = (d or {}).get("jobPostingInfo") if isinstance(d, dict) else None
        if i:
            return ("workday", f"{i.get('location')} | {i.get('remoteType')} | {i.get('additionalLocations')}",
                    text(i.get("jobDescription")))
    if "apply.workable.com" in p.netloc:
        seg = [x for x in p.path.strip("/").split("/") if x]
        if len(seg) >= 3:
            st, d = get(f"https://apply.workable.com/api/v2/accounts/{seg[0]}/jobs/{seg[2]}")
            if isinstance(d, dict) and d.get("description"):
                return ("workable", f"{json.dumps(d.get('location'))} | {d.get('workplace') or d.get('remote')}",
                        "\n".join(text(d.get(k, "")) for k in ("description", "requirements", "benefits")))
    st, page = get(u)
    page = page if isinstance(page, str) else ""
    jp = jsonld(page)
    if jp and jp.get("description"):
        return "jsonld", f"{json.dumps(jp.get('jobLocation'))[:300]} | {jp.get('jobLocationType')}", text(jp["description"])
    if "gh_jid" in q:  # a company page that embeds a Greenhouse board
        sl = re.search(r"boards(?:-api)?\.greenhouse\.io/(?:v1/boards/)?([a-z0-9_-]+)", page)
        if sl:
            st2, d = get(f"https://boards-api.greenhouse.io/v1/boards/{sl.group(1)}/jobs/{q['gh_jid'][0]}")
            if isinstance(d, dict) and d.get("content"):
                return "greenhouse", (d.get("location") or {}).get("name", ""), text(d["content"])
    body = text(page)
    return ("page", "", body[:25000]) if len(body) > 1500 else (f"none:{st}", "", "")


# --- Commands -----------------------------------------------------------------------------------------------------

def sweep(P, only=None, out=None, fetcher=None):
    f = fetcher or Fetcher()
    emps = read_json(P.target_employers, expect=dict).get("employers")
    if not isinstance(emps, list):
        raise DataFileError(f"Malformed {P.rel(P.target_employers)}: expected an 'employers' list.")
    names = {n.strip().lower() for n in only.split(",")} if only else None
    rows, log = [], {}
    for e in emps:
        name = e.get("employer", "?")
        if names and name.lower() not in names and not any(n in name.lower() for n in names):
            continue
        fn = reader_for(e)
        if not fn or not (readable(e) or names):
            continue
        try:
            got = fn(name, e.get("board") or "", f.get)
        except Exception as ex:  # one board's failure never stops the sweep
            log[name] = f"error: {str(ex)[:80]}"
            print(f"{name}: error ({str(ex)[:80]})", flush=True)
            continue
        rows += got
        log[name] = len(got)
        print(f"{name} ({fn.__name__}): {len(got)} postings in the field", flush=True)
    today = datetime.date.today().isoformat()
    dest = Path(out) if out else P.board_sweeps / f"sweep-{today}.json"
    dest.parent.mkdir(parents=True, exist_ok=True)
    write_json(dest, rows, indent=1)
    print(f"{len(rows)} postings from {len(log)} employers -> {dest}. Requests {f.counts['requests']}, "
          f"refused by robots.txt {f.counts['robots']}, errors {f.counts['errors']}.")
    return rows, log


def read(P, source, out=None, fetcher=None):
    f = fetcher or Fetcher()
    if Path(source).is_file():
        items = read_json(Path(source))
        if not isinstance(items, list):
            raise DataFileError(f"Malformed {source}: expected a list of objects with 'url' or 'original_url'.")
    else:
        items = [{"url": source}]
    rows = []
    for x in items:
        u = x.get("original_url") or x.get("url") if isinstance(x, dict) else None
        if not u:
            continue
        try:
            how, loc, body = read_url(u, f.get)
        except Exception as ex:
            how, loc, body = f"error:{str(ex)[:60]}", "", ""
        r = dict(x)
        r.update(feed_url=u, read_as=how, board_location=loc, text=body,
                 full_text=not how.startswith(("none", "error")))
        rows.append(r)
        print(f"{how:10} {len(body):6}  {str(x.get('company', ''))[:30]} - {str(x.get('title', ''))[:50]}", flush=True)
    dest = Path(out) if out else P.board_sweeps / f"read-{datetime.date.today().isoformat()}.json"
    dest.parent.mkdir(parents=True, exist_ok=True)
    write_json(dest, rows, indent=1)
    ok = sum(r["full_text"] for r in rows)
    print(f"{ok} of {len(rows)} postings read -> {dest}. Refused by robots.txt {f.counts['robots']}.")
    return rows


def main(argv):
    argv = list(argv)
    if not argv or argv[0] in ("-h", "--help"):
        print(__doc__)
        return
    opts = {}
    for flag in ("--data", "--only", "--out"):
        if flag in argv:
            i = argv.index(flag)
            if i + 1 >= len(argv):
                sys.exit(f"{flag} needs a value after it.")
            opts[flag] = argv[i + 1]
            del argv[i:i + 2]
    P = Paths(opts.get("--data"))
    cmd, rest = argv[0], argv[1:]
    if cmd == "sweep" and not rest:
        sweep(P, opts.get("--only"), opts.get("--out"))
    elif cmd == "read" and len(rest) == 1:
        read(P, rest[0], opts.get("--out"))
    else:
        sys.exit("Usage: python engine/boards.py sweep [--only <names>] [--out <file>] | read <url|urls.json> "
                 "[--out <file>] [--data <folder>]")


if __name__ == "__main__":
    main(sys.argv[1:])
