"""Staleness check: is a posting still open before anyone spends time on it?

Usage:
  python engine/staleness.py gate <job>                  # before kit work or applying: FRESH (exit 0) or CHECK FIRST (exit 1);
                                                         # exit 2 when <job> matches no job, or several
  python engine/staleness.py confirm <job> open|closed [--date YYYY-MM-DD] [--note "..."]
  python engine/staleness.py tracker <folder | file.pdf ... | paste.txt> [--date YYYY-MM-DD]
                                                         # mark every job the Job Tracker lists; with PDFs, by job ID
  python engine/staleness.py status [--all]              # every queued job: listing age, last check, verdict

<job> is a job ID, a kit folder name, or a word that matches one company (same as pipeline.py).

Data gathering stays manual: the script never opens a job site. Evidence comes from three places:
  1. the saved PDF: the "Posted / Reposted N ago" line and the print date give an estimated listing date;
  2. Job Tracker → Saved (1-inbox/tracked-jobs/): a job listed with a "Posted/Reposted ... ago" line was still
     listed on that date; one marked "No longer accepting applications" is closed. Best captured by printing the
     list to PDF: each job's link carries its ID, so jobs match exactly (two jobs with the same title included), and
     when the PDFs hold every saved job (the "Saved · N" header) the reverse check lists project jobs that dropped off
     the list. A copied-text paste (.txt) still works, matched by title and company;
  3. the person saying so after opening the link ("confirm").
The latest check is kept on the job record as "open_check": {date, result: open|closed, source, note}.
A job is FRESH when it was confirmed open within FRESH_DAYS. A closed result never removes anything by itself:
closed jobs go through the removal prompt (engine/remove_job.py) like any other unsave.
"""
import argparse
import datetime as dt
import difflib
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from paths import (TERMINAL, Paths, iso_date, match_key, norm_name, past_date, read_json, write_json,  # noqa: E402
                   to_date)

FRESH_DAYS = 3    # an open check younger than this lets kit work and applying go ahead
OLD_DAYS = 30     # listings at least this old (estimated) are asked about even when a tracker capture shows them
#                   open; the user's own confirmation within FRESH_DAYS passes the gate, with the age shown
HAND = "confirmed by hand"  # source of an open check recorded by `confirm`
UNITS = {"h": 0, "hour": 0, "min": 0, "minute": 0, "d": 1, "day": 1, "w": 7, "wk": 7, "week": 7,
         "mo": 30, "month": 30, "y": 365, "yr": 365, "year": 365}
CLOSED = r"no longer accepting|not accepting applications|job (is )?closed|this job has expired"


def load(p, default=None):
    return read_json(Path(p), default)


def days_from(text):
    """'Reposted 3 weeks ago' / 'Posted 4d ago' / '1 month ago' -> days, or None."""
    m = re.search(r"(\d+)\s*(minute|min|hour|h|day|d|week|wk|w|month|mo|year|yr|y)s?\b", text or "", re.I)
    return int(m.group(1)) * UNITS[m.group(2).lower()] if m else None


def printed_date(job):
    p = job.get("printed")
    for fmt in ("%m/%d/%y", "%m/%d/%Y", "%Y-%m-%d"):
        try:
            return dt.datetime.strptime(p, fmt).date()
        except (TypeError, ValueError):
            pass
    return to_date(job.get("extracted_at"))  # None when missing or malformed


def listing_info(job, today):
    """Estimated listing date and age, whether it was a repost, and how old the PDF snapshot is."""
    snap = printed_date(job)
    d = days_from(job.get("posted"))
    listed = snap - dt.timedelta(days=d) if snap and d is not None else None
    return {"listed": listed, "age": (today - listed).days if listed else None,
            "reposted": bool(re.search(r"repost", job.get("posted") or "", re.I)),
            "snapshot": snap, "snapshot_age": (today - snap).days if snap else None}


def verdict(job, today):
    """(code, text): code is fresh, check, old or closed."""
    oc = job.get("open_check") or {}
    info = listing_info(job, today)
    if oc.get("result") == "closed":
        return "closed", f"closed ({oc.get('source')}, {oc.get('date')}): removal prompt"
    try:
        checked = dt.date.fromisoformat(oc.get("date") or "")
    except ValueError:  # missing or hand-edited date: treat as never confirmed
        checked = None
    if checked and checked > today:  # a date in the future is a typo, not evidence
        return "check", f"open check dated {oc['date']}, which is in the future: check again"
    if oc.get("result") == "open" and checked:
        ago = (today - checked).days
        seen = f"seen open {oc['date']} ({oc.get('source')}, {ago} day{'' if ago == 1 else 's'} ago)"
        if ago <= FRESH_DAYS:
            if info["age"] is not None and info["age"] >= OLD_DAYS:
                # The user has looked at this posting within the fresh window and said it is open: that answers
                # the question an old listing raises, so the gate passes and keeps the age in view. A tracker
                # capture only shows the job is still listed, so it still asks.
                if oc.get("source") == HAND:
                    return "fresh", f"{seen}; listed about {info['age']} days ago (an old listing)"
                return "old", f"{seen}; listed about {info['age']} days ago, so ask whether it's still active"
            return "fresh", seen
        return "check", f"{seen}; check again"
    if job.get("external"):
        return "check", "external job: ask the recruiter or company whether it's still open"
    snap = info["snapshot_age"]
    return "check", f"never confirmed; PDF {snap} day{'' if snap == 1 else 's'} old" if snap is not None \
        else "never confirmed"


def describe_age(job, today):
    info = listing_info(job, today)
    if info["age"] is None:
        return "-"
    return f"~{info['age']}d" + (" (repost)" if info["reposted"] else "")


def save(P, job):
    write_json((P.jobs / f"{job['job_id']}.json"), job, indent=2)


def set_check(P, job, result, date, source, note=None):
    prev = job.get("open_check") or {}
    old, new = to_date(prev.get("date")), to_date(date)
    if new is None:  # e.g. a file named tracked-2026-11-31.txt: never stored over a readable check
        return False
    if old and old > dt.date.today():  # a stored date in the future is a typo, not a newer check
        old = None
    if old and old > new:
        return False  # never let an older paste overwrite a newer check (an unreadable stored date never blocks)
    job["open_check"] = {"date": date, "result": result, "source": source}
    if note:
        job["open_check"]["note"] = note
    save(P, job)
    return True


# ---- Job Tracker paste --------------------------------------------------------------------------------------------

def norm(s):
    """A title, for comparing: letters and digits only, accents and case aside."""
    return norm_name(s).replace(" ", "")


def norm_co(s):
    """A company, for comparing: the shared company rule (paths.match_key), without spaces."""
    return match_key(s).replace(" ", "")


def parse_tracker(text):
    """[(title, company, status_line)] from a pasted Job Tracker → Saved page."""
    lines = [l.strip() for l in text.splitlines()]
    out = []
    for i, line in enumerate(lines):
        m = re.match(r"^(.+?) · (.+)$", line)
        if not m or m.group(2).strip().isdigit():  # "Saved · 68" is the page header, not a job
            continue
        title = next((lines[k] for k in range(i - 1, max(i - 4, -1), -1) if lines[k]), "")
        title = re.split(r"\s*\(Verified job\)", title)[0].strip()
        status = ""
        for k in range(i + 1, min(i + 8, len(lines))):
            if re.search(r"^(Posted|Reposted)\b", lines[k], re.I) or re.search(CLOSED, lines[k], re.I):
                status = lines[k]
                break
            if re.match(r"^(.+?) · (.+)$", lines[k]):
                break
        if not status and not re.search(r"\w", title):
            continue
        out.append((title, m.group(1).strip(), status))
    return out


def same_company(a, b):
    """True when two names are one employer for the tracker: the same company key, or one key's words found in
    order as whole words in the other's ("Acme" and "Acme Robotics", as the saved-jobs list often shortens a name),
    or one key equal, once the spaces are taken out of both, to the other's first words ("T-Mobile" and "TMobile",
    "U.S. Bank" and "US Bank"; with a shortened name as well, "US Bank" and "U.S. Bank, N.A.", "Wal-Mart" and
    "Walmart Global Tech").
    Whole words, never letters inside a word: the key drops legal words, so "ION Group" is "ion", which as plain
    text sits inside "union pacific" and marked that company's job open or closed.
    A name written apart or together is matched from the start of the other name only, where a shortened name
    keeps its words: anywhere in the name, "Globe Wide Technologies" (its key is "globe wide") would be "Acme
    Globewide" too.
    Known limit of the last rule: a name written apart whose words, joined, are the first word of another
    employer's name matches it ("Work Day Staffing" and "Workday"). It cannot be told from "T-Mobile US" and
    "TMobile", it is the same looseness as "Acme" and "Acme Robotics", and the tracker still needs the title to
    match."""
    x, y = match_key(a).split(), match_key(b).split()
    if not x or not y:
        return False

    def starts(whole, words):  # `whole`, without spaces, is the first one or more of `words`, without spaces
        name = "".join(whole)
        return any("".join(words[:j]) == name for j in range(1, len(words) + 1))
    if starts(x, y) or starts(y, x):
        return True
    short, long_ = (x, y) if len(x) <= len(y) else (y, x)
    return any(long_[i:i + len(short)] == short for i in range(len(long_) - len(short) + 1))


def match_job(jobs, title, company):
    cands = [j for j in jobs.values() if same_company(company, j.get("company"))]
    exact = [j for j in cands if norm(j.get("title")) == norm(title)]
    if len(exact) == 1:
        return exact[0]
    # Fuzzy fallback only when exactly one job at the company is close: two near-identical titles (one posting at
    # two levels, or a repost) would otherwise let a paste mark the wrong job open or closed.
    close = [j for j in cands if difflib.SequenceMatcher(None, norm(j.get("title")), norm(title)).ratio() >= 0.85]
    return close[0] if len(close) == 1 else None


def tracker_files(paths):
    """The files a tracker command reads: each path as given, a folder's top-level PDFs (in natural order: page2
    before page10), or its .txt pastes when it has no PDFs."""
    def natural(p):
        return [int(t) if t.isdigit() else t.lower() for t in re.split(r"(\d+)", p.name)]
    out = []
    for p in map(Path, paths):
        if p.is_dir():
            out += sorted(p.glob("*.pdf"), key=natural) or sorted(p.glob("*.txt"), key=natural)
        elif p.exists():
            out.append(p)
        else:
            raise SystemExit(f"Not found: {p}")
    if not out:
        raise SystemExit("No tracker files found")
    return out


def read_tracker_pdfs(files):
    """Job Tracker → Saved printed to PDF (any number of pages or files, overlapping is fine) ->
    ({job_id: card text}, saved count from the page header or None). Each job's link covers its whole card (title,
    company · location, Posted/closed line), so the card is read from the link's area and matched by job ID. If a
    link covers only part of its card (no Posted/closed line inside it), the area is widened within the card's own
    column (up to the next job link to its right on the same rows, else the page edge) and down to the next job link
    below it in that column (else CARD_REACH points), so the status line is still found without reaching into another
    card. Across overlapping pages, a reading whose status came from the link's own area beats a widened one."""
    import pymupdf
    cards, header = {}, None  # cards: {job_id: (score, text)}
    for f in files:
        with pymupdf.open(f) as doc:
            for page in doc:
                if header is None and (m := re.search(r"Saved · (\d+)", page.get_text())):
                    header = int(m.group(1))
                links = [(l["from"], m.group(1)) for l in page.get_links()
                         if (m := re.search(r"/jobs/view/(\d+)", l.get("uri") or ""))]
                for rect, jid in links:
                    text = page.get_textbox(rect).strip()
                    widened = False
                    if not has_status(text):
                        others = [r for r, other in links if other != jid]
                        # the column ends where another card starts to the right on overlapping rows
                        right = min([r.x0 for r in others if r.x0 >= rect.x1 - 1 and r.y0 < rect.y1 + CARD_REACH
                                     and r.y1 > rect.y0] + [page.rect.x1])
                        # the card ends where the next card in the same column starts
                        below = [r.y0 for r in others if r.y0 > rect.y0 + 1 and r.x0 < right and r.x1 > rect.x0]
                        bottom = min(below) if below else min(rect.y1 + CARD_REACH, page.rect.y1)
                        text = page.get_textbox(pymupdf.Rect(rect.x0, rect.y0, right, bottom)).strip()
                        widened = True
                    score = (has_status(text), not widened, len(text))
                    if jid not in cards or score > cards[jid][0]:
                        cards[jid] = (score, text)
    return {jid: text for jid, (_, text) in cards.items()}, header


CARD_REACH = 150  # points below a partial link to look for its status line when no other card follows in its column


def has_status(text):
    return bool(re.search(r"(?m)^\s*(Posted|Reposted)\b", text or "", re.I) or re.search(CLOSED, text or "", re.I))


def tracker_pdf(P, files, date):
    """Mark every saved job open or closed by job ID, and list what doesn't match in either direction."""
    import pipeline  # imported here: pipeline.py imports this module for the apply queue
    jobs = {f.stem: load(f) for f in P.jobs.glob("*.json")}
    cards, header = read_tracker_pdfs(files)
    opened = closed = skipped = 0
    missing, no_status = [], []
    for jid, card in cards.items():
        lines = [l.strip() for l in card.splitlines() if l.strip()]
        name = " · ".join(lines[:2]) if lines else jid
        status = next((l for l in lines if re.search(r"^(Posted|Reposted)\b", l, re.I) or re.search(CLOSED, l, re.I)),
                      "")
        j = jobs.get(jid)
        if not j:
            missing.append(f"{name} - https://www.linkedin.com/jobs/view/{jid}/")
            continue
        if not status:
            no_status.append(f"{j.get('company')}: {j.get('title')} ({jid})")
            continue
        result = "closed" if re.search(CLOSED, card, re.I) else "open"
        if set_check(P, j, result, date, "tracker PDF", status):
            opened += result == "open"
            closed += result == "closed"
        else:
            skipped += 1
    print(f"{len(files)} tracker PDF(s) ({date}): {len(cards)} saved jobs"
          + (f" of Saved · {header}" if header is not None else "")
          + f"; marked {opened} open, {closed} closed; {skipped} kept a newer check")
    for s in missing:
        print(f"  - saved but not in the project: {s}")
    for s in no_status:
        print(f"  - no Posted/closed line; check by hand: {s}")
    if header is None or len(cards) != header:
        print(f"  ! the PDFs show {len(cards)} jobs" + (f" but the header says {header}" if header is not None else
              " and no 'Saved · N' header") + ": a page may be missing, so the reverse check is skipped")
    else:
        gone = []
        for jid, j in sorted(jobs.items()):
            pl = j.get("pipeline") or {}
            if not jid.isdigit() or jid in cards or j.get("external") or pl.get("status") in TERMINAL:
                continue
            if pipeline.reached(pl, False) >= pipeline.STAGES.index("applied"):
                continue  # applied jobs move to LinkedIn's Applied tab
            gone.append(f"{j.get('company')}: {j.get('title')} - https://www.linkedin.com/jobs/view/{jid}/")
        for s in gone:
            print(f"  - in the project but no longer saved (closed, or unsaved?): {s}")
        if gone:
            print("  Ask the user; closed or unsaved jobs go through the removal prompt (engine/remove_job.py).")
    if closed:
        print("  Closed jobs need the removal prompt (engine/remove_job.py); `status` lists them.")


def tracker(P, path, date):
    jobs = {f.stem: load(f) for f in P.jobs.glob("*.json")}
    try:
        text = Path(path).read_text(encoding="utf-8-sig")
    except UnicodeDecodeError:
        raise SystemExit(f"{Path(path).name} isn't UTF-8 text. Save the paste as UTF-8 (Notepad: Save as, "
                         f"Encoding UTF-8) and rerun.")
    entries = parse_tracker(text)
    header = re.search(r"Saved · (\d+)", text)
    opened = closed = skipped = 0
    unmatched = []
    for title, company, status in entries:
        j = match_job(jobs, title, company)
        if not j:
            unmatched.append(f"{company}: {title}")
            continue
        if re.search(CLOSED, status, re.I):
            result = "closed"
        elif status:
            result = "open"
        else:
            unmatched.append(f"{company}: {title} (no Posted/closed line; check by hand)")
            continue
        if set_check(P, j, result, date, "tracker paste", status):
            opened += result == "open"
            closed += result == "closed"
        else:
            skipped += 1
    print(f"{Path(path).name} ({date}): {len(entries)} listed"
          + (f" of Saved · {header.group(1)}" if header else "")
          + f"; marked {opened} open, {closed} closed; {skipped} kept a newer check")
    if header and len(entries) < int(header.group(1)):
        print(f"  ! the paste lists {len(entries)} of {header.group(1)} saved jobs: a page may be missing "
              f"(closed jobs can also show without a Posted line)")
    for u in unmatched:
        print(f"  - not in the project: {u}")
    if closed:
        print("  Closed jobs need the removal prompt (engine/remove_job.py); `status` lists them.")


# ---- commands -----------------------------------------------------------------------------------------------------

def gate(job, today):
    code, text = verdict(job, today)
    name = f"{job.get('company')} - {job.get('title')}"
    if code == "fresh":
        print(f"FRESH: {name}: {text}")
        return True
    print(f"CHECK FIRST: {name}: {text}")
    print(f"  Listing age: {describe_age(job, today)} · link: {job.get('url')}")
    print("  Open the link (or paste Job Tracker → Saved), then: "
          f"python engine/staleness.py confirm {job['job_id']} open|closed")
    return False


def status(P, today, show_all):
    import pipeline  # imported here: pipeline.py imports this module for the apply queue
    jobs = {f.stem: load(f) for f in sorted(P.jobs.glob("*.json"))}
    rows = []
    for j in jobs.values():
        rev = j.get("review") or {}
        pl = j.get("pipeline") or {}
        if pl.get("status") in TERMINAL:
            continue
        applied = pipeline.reached(pl, False) >= pipeline.STAGES.index("applied")
        if not show_all and (applied or rev.get("tier") not in ("A", "B")):
            continue
        code, text = verdict(j, today)
        rows.append((["closed", "old", "check", "fresh"].index(code), -(rev.get("total") or 0), j, code, text))
    rows.sort(key=lambda r: r[:2])
    print(f"| Job | Score | Listed | Verdict |\n|---|---|---|---|")
    for _, _, j, code, text in rows:
        print(f"| {j.get('company')}: {j.get('title')} | {(j.get('review') or {}).get('total', '-')} | "
              f"{describe_age(j, today)} | **{code}**: {text} |")
    counts = {c: sum(1 for r in rows if r[3] == c) for c in ("fresh", "check", "old", "closed")}
    print("\n" + ", ".join(f"{v} {k}" for k, v in counts.items()))


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--data", default=None)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("gate").add_argument("job")
    c = sub.add_parser("confirm")
    c.add_argument("job")
    c.add_argument("result", choices=["open", "closed"])
    c.add_argument("--date", type=past_date, default=dt.date.today().isoformat())
    c.add_argument("--note")
    t = sub.add_parser("tracker")
    t.add_argument("paste", nargs="+", help="Job Tracker → Saved printed to PDF (files or their folder), or a .txt paste")
    t.add_argument("--date", type=past_date, help="the day the page was copied (default: a date in the file name, else the file's "
                                  "modified date)")
    s = sub.add_parser("status")
    s.add_argument("--all", action="store_true", help="include applied jobs and C/D tiers")
    a = ap.parse_args()
    P = Paths(a.data)
    today = dt.date.today()
    if a.cmd == "tracker":
        files = tracker_files(a.paste)
        def capture_date(group):
            """The day a capture was made: --date, else a date in the first file's name (tracked-2026-11-17.txt),
            else the newest file time. A date in a name must be a real day and not in the future."""
            named = re.search(r"\d{4}-\d{2}-\d{2}", group[0].name)
            if a.date or not named:
                return a.date or dt.date.fromtimestamp(max(f.stat().st_mtime for f in group)).isoformat()
            d = to_date(named.group(0))
            if d is None or d > today:
                raise SystemExit(f"{group[0].name}: the date in the file name ({named.group(0)}) isn't a day up to "
                                 f"today. Rename the file, or pass --date YYYY-MM-DD.")
            return named.group(0)
        pdfs = [f for f in files if f.suffix.lower() == ".pdf"]
        pastes = [f for f in files if f.suffix.lower() != ".pdf"]
        # Checked before anything is marked. The PDFs are the pages of one capture; each paste is a capture of its
        # own, with its own date.
        dates = {f: capture_date([f]) for f in pastes}
        if pdfs:
            tracker_pdf(P, pdfs, capture_date(pdfs))
        for f in sorted(pastes, key=lambda f: dates[f]):
            tracker(P, f, dates[f])
        return
    if a.cmd == "status":
        status(P, today, a.all)
        return
    from pipeline import kits, resolve
    jobs = {f.stem: load(f) for f in P.jobs.glob("*.json")}
    try:
        job = jobs[resolve(jobs, kits(P), a.job)]
    except SystemExit as e:
        if a.cmd != "gate":
            raise
        # Exit 2, not 1: to whoever runs the gate, 1 means CHECK FIRST for a job that was found. A name that
        # matches no job (or several) must not read as that.
        print(e, file=sys.stderr)
        sys.exit(2)
    if a.cmd == "gate":
        sys.exit(0 if gate(job, today) else 1)
    if not set_check(P, job, a.result, a.date, HAND, a.note):
        kept = job.get("open_check") or {}
        sys.exit(f"Not recorded: {job['company']} - {job['title']} already has a newer check ({kept.get('result')} "
                 f"on {kept.get('date')}, {kept.get('source')}), and {a.date} is before it.")
    print(f"{job['company']} - {job['title']}: {a.result} on {a.date}")
    if a.result == "closed":
        print("  Closed: put it through the removal prompt (ask, then engine/remove_job.py) and record "
              f"`python engine/pipeline.py record {job['job_id']} closed` if it was in the apply queue.")


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    main()
