"""Turn a captured LinkedIn search-results file into cards for triage.

Usage:  python engine/ingest_results.py <results file> <cards.json out>

Supported input (the only supported way to capture a search run):
  .txt / .md  LinkedIn results copied by hand from the laptop browser and pasted page after page.
              Cards are anchored on the location line (title, company, location are the first three lines).
              LinkedIn's "may not be exact matches" banner is detected and marks every later card.
  .csv        One row per card with a header row. Required columns: title, company, location.
  .json       A list of objects with the same fields.
              Optional columns/fields: salary, posted, status ("Saved; Viewed"), network, section.

CSV/JSON is the hand-off format for any other capture method the user chooses to run themselves. Such methods
are not provided or supported here, and the user is responsible for following each site's terms of use.

Output: a list of cards {n, title, company, location, workplace, salary, posted, status[], network[],
section, line, find}. find is a LinkedIn search link with title and company quoted as exact phrases. workplace is Remote / Hybrid / On-site, or "workplace unknown" when the card shows a city
only (check it; don't assume on-site). Next step: python engine/triaged.py check <cards.json>.
"""
import csv
import io
import json
import re
import sys
from collections import Counter
from pathlib import Path
from urllib.parse import quote

from locations import US_STATES
from paths import read_json, read_user_text, write_json

STATUS = ("Viewed", "Saved", "Applied", "Promoted", "Easy Apply", "Be an early applicant", "Actively reviewing applicants")
LOC = re.compile(r"\((Remote|Hybrid|On-site)\)$|Metropolitan Area$|^[A-Z][\w .'-]+ Area$|^United States$"
                 r"|, United States$")
CITY_STATE = re.compile(r"^[A-Z][\w .'-]+, ([A-Z]{2})$")
STATES = set(US_STATES) | {"DC", "PR"}
# Words that mark a line as a title, not a place. Whole words: "Lead" must not rule out "Leadville, CO".
TITLE_WORDS = re.compile(r"\b(Product|Manager|Lead|Director|Owner)\b|Verified job")


def is_loc(s):
    """A card's location line: '... (Remote)', 'City, ST' with a real state ('Chief of Staff, AI' is a title),
    'San Francisco Bay Area', 'Greater Boston Area', 'United States'."""
    m = CITY_STATE.match(s)
    return bool(LOC.search(s) or (m and m.group(1) in STATES)) and not TITLE_WORDS.search(s)


def clean_title(s):
    s = re.sub(r"^Selected, ", "", s)
    m = re.match(r"^(.*?) \(Verified job\)(.*)$", s)
    if m:
        return m.group(1).strip()
    n = len(s)
    if n % 2 == 0 and s[: n // 2] == s[n // 2:]:  # LinkedIn copies the title twice
        return s[: n // 2].strip()
    return s


def find_link(title, company):
    """LinkedIn search for one listing. Title and company are quoted as exact phrases: unquoted, LinkedIn
    weights the title and often lands on another company's job."""
    q = f'"{title.replace(chr(34), "")}" "{company.replace(chr(34), "")}"'
    # Pin location (all of the US) in the URL: without it LinkedIn reuses the location from the last search, e.g. a
    # local S7 radius hid every remote job behind the Find links (2026-11-17). No date filter: a "Past month" filter
    # hid Bitwarden's older (reposted) listing the same day, and leaving it out searches any time.
    return ("https://www.linkedin.com/jobs/search/?keywords=" + quote(q, safe="")
            + "&location=United%20States&geoId=103644278")


def workplace(loc):
    for w in ("Remote", "Hybrid", "On-site"):
        if f"({w})" in loc:
            return w
    return "workplace unknown"


def parse_paste(text):
    lines = [(i + 1, l.strip()) for i, l in enumerate(text.splitlines())]
    ne = [(i, s) for i, s in lines if s and s not in ("·", "•")]
    cards, cur, section, k = [], None, "exact", 0
    while k < len(ne):
        i, s = ne[k]
        # Only LinkedIn's own banner line counts: a note at the top of a paste may quote the banner text.
        if s.startswith("We found more results") and "may not be exact matches" in s:
            section = "after banner"
            k += 1
            continue
        if (k + 2 < len(ne) and is_loc(ne[k + 2][1]) and not is_loc(s) and not is_loc(ne[k + 1][1])
                and not re.search(r"/yr|/hr|^Posted|works? here", s)):
            loc = ne[k + 2][1]
            cur = {"n": len(cards) + 1, "title": clean_title(s), "company": ne[k + 1][1], "location": loc,
                   "workplace": workplace(loc), "salary": None, "posted": None, "status": [], "network": [],
                   "section": section, "line": i}
            cards.append(cur)
            k += 3
            continue
        if cur is not None:
            if re.search(r"/yr|/hr", s):
                cur["salary"] = s
            elif s.startswith(("Posted", "Reposted")):
                cur["posted"] = re.sub(r"^(.*? ago)\1$", r"\1", s.replace("Posted ", ""))
            elif s in STATUS:
                cur["status"].append(s)
            elif re.search(r"works? here|connection", s):
                cur["network"].append(s)
        k += 1
    return cards


def unparsed_cards(text, cards):
    """Lines that look like a card's location but belong to no card: [(line number, text)]. A card is recognized by
    its third line; when the first two don't fit (a title that reads as a place, a missing company line), the card
    would otherwise vanish without a word."""
    lines = [l.strip() for l in text.splitlines()]
    used = set()
    for c in cards:  # each card's own location line: the first line at or after its title that reads the same
        if c.get("line"):
            used.add(next((n for n in range(c["line"], len(lines) + 1) if lines[n - 1] == c["location"]), None))
    return [(i, s) for i, s in enumerate(lines, 1) if s and is_loc(s) and i not in used]


def from_rows(rows):
    cards = []
    for n, r in enumerate(rows, 1):
        if None in r:  # csv.DictReader files a row's extra fields under None: an unquoted comma shifted the columns
            sys.exit(f"row {n}: more fields than the header row has columns (extra: {r[None]!r}); put quotes around "
                     f"any value that contains a comma and rerun")
        r = {k.strip().lower(): (v.strip() if isinstance(v, str) else v) for k, v in r.items()}
        bad = [k for k in ("title", "company", "location", "salary", "posted", "section")
               if r.get(k) is not None and not isinstance(r[k], str)]
        bad += [k for k in ("status", "network") if r.get(k) is not None and not (
            isinstance(r[k], str) or (isinstance(r[k], list) and all(isinstance(x, str) for x in r[k])))]
        if bad:
            sys.exit(f"row {n}: {', '.join(bad)} must be text" + (" (status and network may be a list of text)"
                     if {"status", "network"} & set(bad) else "") + "; fix the row and rerun")
        if not any(v for v in r.values() if isinstance(v, str)) and not any(isinstance(v, list) and v
                                                                         for v in r.values()):
            continue  # a fully blank row (e.g. a trailing empty CSV line)
        if not (r.get("title") and r.get("company")):  # a half-filled row would silently lose a listing
            sys.exit(f"row {n}: title and company are both required (got title {r.get('title')!r}, company "
                     f"{r.get('company')!r}); fix the row and rerun")
        if not r.get("location"):  # required for CSV/JSON (see the docstring): the workplace filter guard needs it
            sys.exit(f"row {n}: location is missing (required with title and company); fix the row and rerun")
        loc = r["location"]
        st = r.get("status") or []
        cards.append({"n": len(cards) + 1, "title": r["title"], "company": r["company"], "location": loc,
                      "workplace": workplace(loc), "salary": r.get("salary") or None, "posted": r.get("posted") or None,
                      "status": st if isinstance(st, list) else [x.strip() for x in st.split(";") if x.strip()],
                      "network": [r["network"]] if isinstance(r.get("network"), str) and r["network"] else (r.get("network") or []),
                      "section": r.get("section") or "exact", "line": None})
    return cards


def main():
    if len(sys.argv) != 3:
        print(__doc__)
        sys.exit(1)
    src, out = Path(sys.argv[1]), Path(sys.argv[2])
    ext = src.suffix.lower()
    missed = []
    if not src.is_file():
        sys.exit(f"No such file: {src}")
    if ext in (".txt", ".md"):
        text = read_user_text(src)  # utf-8-sig: a byte-order mark would stick to the first title
        cards = parse_paste(text)
        missed = unparsed_cards(text, cards)
    elif ext == ".csv":
        # Decoded in one go, so a file that isn't UTF-8 stops with the file named wherever the bad byte is; opened
        # with newline="" as the csv module asks, so a line break inside a quoted field is kept.
        try:
            with src.open(encoding="utf-8-sig", newline="") as f:
                text = f.read()
        except (UnicodeDecodeError, OSError):
            text = read_user_text(src)  # the same failure, reported with the file named
        reader = csv.DictReader(io.StringIO(text, newline=""))
        missing = {"title", "company", "location"} - {(h or "").strip().lower() for h in reader.fieldnames or []}
        if missing:
            sys.exit(f"{src}: the header row needs columns {', '.join(sorted(missing))} "
                     f"(found: {', '.join(reader.fieldnames or []) or 'none'})")
        cards = from_rows(reader)
    elif ext == ".json":
        rows = read_json(src, expect=list)
        if not all(isinstance(r, dict) for r in rows):
            sys.exit(f"{src}: every item must be an object with title, company and location")
        cards = from_rows(rows)
    else:
        sys.exit(f"Unsupported file type {ext}: use .txt/.md (pasted results), .csv or .json")
    for c in cards:
        c["find"] = find_link(c["title"], c["company"])
    write_json(out, cards, indent=1)
    banner = next((c["n"] for c in cards if c["section"] == "after banner"), None)
    print(f"{len(cards)} cards -> {out}")
    if missed:
        print(f"CHECK: {len(missed)} location-like lines belong to no card (a listing may have been missed; look at "
              f"the lines around each in {src.name}):")
        for n, s in missed[:20]:
            print(f"  line {n}: {s}")
        if len(missed) > 20:
            print(f"  ... and {len(missed) - 20} more")
    print("workplace:", dict(Counter(c["workplace"] for c in cards)))
    print("Saved:", sum("Saved" in c["status"] for c in cards), " Viewed:", sum("Viewed" in c["status"] for c in cards),
          " banner before card:", banner)
    # Filter guard: a remote search should return (almost) only Remote or city-only cards.
    non_remote = [c for c in cards if c["workplace"] in ("Hybrid", "On-site")]
    if cards and len(non_remote) / len(cards) > 0.05:
        print(f"WARNING: {len(non_remote)} of {len(cards)} cards are Hybrid/On-site. If this was a remote search, the Remote "
              "filter was probably off: re-run it with the pre-run checklist before triaging. (Expected for local searches like S7.)")


if __name__ == "__main__":
    main()
