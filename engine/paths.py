"""Where everything lives. Every script gets its locations from here, so a folder move is a one-line change.

Layout of the data folder, set 2026-11-16. Which folder: --data <folder> if given, else the folder named by the
REVERSE_RECRUITER_DATA environment variable, else <project>/my-data.
  1-inbox/job-pdfs/          saved LinkedIn job PDFs (you drop them here)
  1-inbox/search-results/    pasted search-result pages (.txt) for triage
  1-inbox/tracked-jobs/      pasted LinkedIn Job Tracker → Saved pages (.txt), used to check saves match the project
  1-inbox/role-explorer/     a role to research: title + job description (.docx/.pdf/.txt), for a Role Explorer brief
  2-reports/                 round reports and search links (you read these)
  3-applications/            one folder per job application kit
  4-profile/                 resume/, linkedin/, writing-samples/, career-master.md, voice-guide.md
  5-criteria/                spec.json, changelog.md, searches.json (your rules), places.json (your city table)
  6-system/                  machine data: jobs/, reviews/, calibration/, search-runs/, *.json
  7-recommendations/         one folder per person: LinkedIn recommendations given and received (recommendations.py)
Folders you add beside these are yours: no script reads them. The pre-commit hook treats two such names,
8-mentor-advice/ and 9-learning/, as personal data too, like every folder above.
"""
import json
import os
import re
import itertools
import unicodedata
from pathlib import Path

import sys

# Every script imports this module, so this is where console output is made safe: on Windows before Python 3.15 a
# piped or redirected console is cp1252, and one "→" in a posting excerpt or an accented name stopped a script
# mid-run (a re-screen half done, a removal batch half applied).
for _stream in (sys.stdout, sys.stderr):
    try:
        if (_stream.encoding or "").lower().replace("-", "") != "utf8":
            _stream.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError, OSError):  # a replaced or closed stream (test runners, some hosts)
        pass

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_DATA = ROOT / "my-data"
DATA_ENV = "REVERSE_RECRUITER_DATA"  # set once (e.g. in Claude Code settings) when the data lives elsewhere

# Relative to the data folder. JOB_PDFS is also the prefix stored in ledger keys and job records.
JOB_PDFS = "1-inbox/job-pdfs"
SEARCH_RESULTS = "1-inbox/search-results"
TRACKED_JOBS = "1-inbox/tracked-jobs"
ROLE_EXPLORER = "1-inbox/role-explorer"
REPORTS = "2-reports"
APPLICATIONS = "3-applications"
PROFILE = "4-profile"
CRITERIA = "5-criteria"
SYSTEM = "6-system"
RECOMMENDATIONS = "7-recommendations"

# Application statuses that close a job out (pipeline.py records them; staleness.py and interviews.py read them).
TERMINAL = ("passed", "rejected", "withdrawn", "closed")


def iso_date(s):
    """argparse type for --date: a real YYYY-MM-DD date, returned unchanged ('unknown' passes through)."""
    import argparse
    import datetime
    if s == "unknown":
        return s
    try:
        if not YMD.fullmatch(s):  # Python also reads week dates ('2021-W01-1') and compact forms: not allowed here
            raise ValueError
        datetime.date.fromisoformat(s)
        return s
    except (TypeError, ValueError):
        raise argparse.ArgumentTypeError(f"not a date (YYYY-MM-DD): {s!r}")


YMD = re.compile(r"\d{4}-\d{2}-\d{2}", re.ASCII)


def past_date(s):
    """argparse type for the date something happened (an open check, an application step): iso_date, and not after
    today. A future date is a typo (2026-12-25 for 11-25), and once stored it outranks every correct date after it."""
    import argparse
    import datetime
    s = iso_date(s)
    if s != "unknown" and datetime.date.fromisoformat(s) > datetime.date.today():
        raise argparse.ArgumentTypeError(f"{s} is in the future; give the day it happened")
    return s


def round_number(s):
    """argparse type for --round: a whole number from 1 up. 0 reads as "no round given" to a plain truth test and
    was silently ignored; a negative round was recorded, and its snapshot made the next real round look empty."""
    import argparse
    try:
        n = int(s)
    except (TypeError, ValueError):
        n = 0
    if n < 1:
        raise argparse.ArgumentTypeError(f"a round is a whole number from 1 up, not {s!r}")
    return n


LEGAL_SUFFIXES = {"inc", "incorporated", "llc", "ltd", "limited", "corp", "corporation", "co", "company", "plc",
                  "gmbh", "group", "holdings", "technologies", "technology"}


def company_key(name):
    """One key per employer: the whole name, without a note in parentheses
    ("Acme (through a staffing firm)"), a leading "The", or trailing legal words ("Acme, Inc.", "Acme Group"). The
    first word alone is not a key: "The Home Depot" and "The Trade Desk" are different companies.
    Every script that compares employers builds on this one rule (norm_name underneath): company groups in the
    report and the apply queue use it as it is; match_key adds the listing-side cleanup; the blocklist matches
    whole words of norm_name instead, because a blocklist entry may name a unit ("Acme Defense")."""
    words = norm_name(str(name or "").split(" (")[0]).split()
    if len(words) > 1 and words[0] == "the":
        words = words[1:]
    while len(words) > 1 and words[-1] in LEGAL_SUFFIXES:
        words = words[:-1]
    return " ".join(words)


def match_key(name):
    """company_key for a name as a listing shows it, used wherever two sources must agree on the employer (triage
    cards against earlier decisions, the saved-jobs list against job records, the repost check): the saved-jobs
    list adds an applicant-system tag to some names ("Acme - GH"), which is dropped first.
    Deliberate (code reviews, 2026-11-25; one rule for every matcher since 2026-11-28): legal words at the end of a
    name are dropped because one employer shows under several of them ("Acme" on a card, "Acme Technologies" on
    the posting). Two different employers that collide this way are rare, and in triage a collision only skips a
    card whose title also matches and whose terms haven't changed."""
    return company_key(re.sub(r"\s+-\s+[A-Za-z]{1,4}\s*$", " ", str(name or "")))


def read_job(path):
    """A job record (6-system/jobs/<id>.json), checked for what every reader relies on: an object with a text
    'job_id', and a 'title', 'company' and 'location' that are text when they are there. Anything else stops with
    the file named, instead of a traceback halfway through a run.
    Deliberate: a title, company or location that is missing or null is allowed and reads as empty."""
    j = read_json(path, expect=dict)
    if not (isinstance(j.get("job_id"), str) and j["job_id"].strip()):
        raise DataFileError(f"Malformed job record {path}: it needs a 'job_id' as text (the file is named after "
                            f"it). Fix it by hand, or delete the file and run extract.py again.")
    for field in ("title", "company", "location"):
        if j.get(field) is not None and not isinstance(j[field], str):
            raise DataFileError(f"Malformed job record {path}: '{field}' must be text, not {j[field]!r}. Fix it by "
                                f"hand, or delete the file and run extract.py again.")
    return j


def source_files(rec, path):
    """A job record's 'source_files' (the files it was read from, relative to the data folder) as a list; none
    recorded is an empty list. Anything but a list of paths as text stops with the record named: read as it stood,
    text was taken a character at a time ("bad" became "a", "b", "d") and written back."""
    files = rec.get("source_files")
    if files is None:
        return []
    if not (isinstance(files, list) and all(isinstance(f, str) and f.strip() for f in files)):
        raise DataFileError(f"Malformed job record {path}: 'source_files' must be a list of file paths as text, "
                            f"not {files!r}. Fix it by hand; nothing was changed.")
    return files


def read_user_text(path, encoding="utf-8-sig"):
    """A text file the user supplies (a pasted results page, a card file, a job description). One that isn't UTF-8,
    or can't be opened, stops with the file named and what to do, instead of a traceback."""
    try:
        return Path(path).read_text(encoding=encoding)
    except UnicodeDecodeError:
        raise DataFileError(f"{path} isn't UTF-8 text. Save it again as UTF-8 (Notepad: Save as, Encoding UTF-8; a "
                            f"spreadsheet: CSV UTF-8) and rerun. Nothing was recorded.")
    except OSError as e:
        raise DataFileError(f"Could not read {path}: {e.strerror or e}. Close whatever has the file open, check "
                            f"that it is a file you can read, and rerun. Nothing was recorded.")


def read_run(path):
    """A search-run file (6-system/search-runs/*.json), checked for the shape every reader relies on: an object;
    'round', when present, a whole number; 'listings', when present, a list of objects; 'saved_job_ids', when
    present, a list of IDs as text; 'unrecorded_cards', when present, a whole number. Anything else stops with the file named, instead of a traceback or, worse, a run that
    silently drops out of the funnel."""
    d = read_json(path, expect=dict)
    whole = lambda v: isinstance(v, int) and not isinstance(v, bool)
    if "round" in d and not whole(d["round"]):
        raise DataFileError(f"Malformed {path}: 'round' must be a whole number, not {d['round']!r}.")
    ls = d.get("listings")
    if ls is not None and not (isinstance(ls, list) and all(isinstance(x, dict) for x in ls)):
        raise DataFileError(f"Malformed {path}: 'listings' must be a list of objects.")
    ids = d.get("saved_job_ids")  # phone-triage and recommendation runs: the saves themselves, no cards
    if ids is not None and not (isinstance(ids, list) and all(isinstance(i, str) and i.strip() for i in ids)):
        # One ID written as text would be read a character at a time ("9", "1", "0" as three saves).
        raise DataFileError(f"Malformed {path}: 'saved_job_ids' must be a list of job IDs as text, "
                            f"e.g. [\"4482029334\"].")
    if d.get("unrecorded_cards") is not None and not whole(d["unrecorded_cards"]):
        raise DataFileError(f"Malformed {path}: 'unrecorded_cards' must be a whole number, "
                            f"not {d['unrecorded_cards']!r}.")
    return d


def to_date(s):
    """'2026-11-19' (or a complete ISO timestamp, 'T' or space after the date) -> date; anything missing or
    malformed -> None, never an exception. A longer value must parse as a whole timestamp, so '2026-11-24junk' and
    '2026-11-19Tjunk' are None. Every date read back from a data file goes through this, so one hand-edited value
    can't stop a command."""
    import datetime
    if not s:
        return None
    s = str(s)
    if not YMD.match(s):  # week dates ('2021-W01-1') and other ISO forms Python accepts are not data dates
        return None
    try:
        if len(s) == 10:
            return datetime.date.fromisoformat(s)
        if s[10] not in "T ":
            return None
        if s.endswith("Z"):  # Python 3.10's fromisoformat doesn't read 'Z'
            s = s[:-1] + "+00:00"
        return datetime.datetime.fromisoformat(s).date()
    except (TypeError, ValueError, IndexError):
        return None


def blocklist(spec, path):
    """spec.json's company_blocklist entries, each checked to be an object with a text 'value' (the company name).
    A malformed entry stops the command and names it, rather than being skipped: a silently dropped entry would
    let that company's jobs back in.
    The name is needed whatever the entry's status, unlike the text of a rule in the other sections (spec_rules):
    triage and the report's lead list match blocklist entries of every status, proposed ones included, so an entry
    skipped for having no name could let a company the user meant to block through without a word."""
    entries = spec.get("company_blocklist", [])
    if not isinstance(entries, list):
        raise DataFileError(f"Malformed {path}: company_blocklist must be a list.")
    for i, b in enumerate(entries):
        if not (isinstance(b, dict) and isinstance(b.get("value"), str) and b["value"].strip()):
            raise DataFileError(f"Malformed {path}: company_blocklist[{i}] needs a 'value' with the company name, "
                                f"whatever its status (triage and the report's lead list match blocklist entries "
                                f"of every status). Add the name, or delete the entry.")
        al = b.get("aliases")
        if al is not None and not (isinstance(al, list) and all(isinstance(a, str) and a.strip() for a in al)):
            # A plain string would be read one character at a time, so "A" would block every "A ..." company.
            raise DataFileError(f"Malformed {path}: company_blocklist[{i}] 'aliases' must be a list of names.")
        # "case_by_case": "false" would read as true, and a misspelled "match" would fall back to whole-word
        # matching without a word, so both must be exactly what the matcher expects.
        if not isinstance(b.get("case_by_case", False), bool):
            raise DataFileError(f"Malformed {path}: company_blocklist[{i}] 'case_by_case' must be true or false.")
        if b.get("match", "exact") != "exact":
            raise DataFileError(f"Malformed {path}: company_blocklist[{i}] 'match' can only be \"exact\".")
        # Names are compared by their Latin letters and digits (norm_name). A name with none ("???", a name in
        # another script) can never match, not even its own company, so it is named here instead of being carried
        # as an entry that blocks nothing. A category entry ("Companies ...") matches only through its aliases
        # and may stand as a note with none.
        # An unreadable 'value' is fine beside an alias that can be read (the entry matches by the alias); an
        # unreadable alias never is.
        names = blocklist_names(b)
        notes = [a for a in al or [] if only_notes(a)]
        if notes:  # compared as the note's own words, it would block companies that carry them
            raise DataFileError(f"Malformed {path}: company_blocklist[{i}]: the alias {notes[0]!r} is only a note "
                                f"in parentheses, not a name. Write the company's name there, or take it out.")
        dead = [a for a in al or [] if not norm_name(a)]
        usable = any(norm_name(n) for n in names) or b["value"].strip().lower().startswith("companies ")
        if dead or not usable:
            unreadable = dead or [n for n in names if not norm_name(n)]
            what = (f"the name {unreadable[0]!r} has no Latin letters or digits" if unreadable
                    else f"its 'value' {b['value']!r} gives no name (the name is the text before \" (\")")
            raise DataFileError(f"Malformed {path}: company_blocklist[{i}] can never match a company: {what}. "
                                f"Names are compared by their Latin letters and digits: write the name that way "
                                f"as the 'value', or add it under 'aliases'.")
        # A name partly in another script is compared by its Latin part alone ("<name> Search" reads as "search",
        # "<name> LLC" as "llc"), which matches other companies and not reliably its own; so is a name of which
        # the comparison drops a whole word ("Ø Search"). A Latin letter dropped inside a word ("Ørsted") is no
        # fault: the same name on a listing loses it too, and the word left still tells the company apart. A
        # modifier mark (the okina in "Hawaiʻi", an apostrophe written as a modifier letter) is no letter of
        # another script: inside a word it is dropped like punctuation, and only a word made of nothing else is
        # a lost word.
        for n in names:
            left = norm_name(n).split()
            if not left:
                continue  # nothing readable at all: handled above (fine beside an alias that can be read)
            foreign = [ch for ch in n if ch.isalnum() and not norm_name(ch) and unicodedata.category(ch) != "Lm"
                       and not unicodedata.name(ch, "").startswith("LATIN ")]
            # The words as the comparison sees them: it ends a word at anything that is no letter or digit, so
            # "Ø-Search" has the word "Ø" just as "Ø Search" has.
            words = ["".join(g) for is_word, g in itertools.groupby(n, key=str.isalnum) if is_word]
            lost = [w for w in words if not norm_name(w)]
            how = (f"Names are compared by their unaccented Latin letters (a to z) and digits, so this one is "
                   f"compared as {' '.join(left)!r}, which would match other companies.")
            if foreign:
                raise DataFileError(f"Malformed {path}: company_blocklist[{i}]: the name {n!r} is partly in "
                                    f"another script. {how} Write the whole name in Latin letters.")
            if lost:
                raise DataFileError(f"Malformed {path}: company_blocklist[{i}]: the word {lost[0]!r} in the name "
                                    f"{n!r} is dropped whole when names are compared. {how} Write that word with "
                                    f"the letters a to z.")
    return entries


RULE_STATUSES = ("proposed", "confirmed", "rejected", "superseded", "retired")


def rule_statuses(spec):
    """The statuses a rule may carry: the standard ones, plus any the user's own status_legend in spec.json names."""
    legend = spec.get("status_legend")
    return set(RULE_STATUSES) | ({k for k in legend if isinstance(k, str)} if isinstance(legend, dict) else set())


def spec_rules(spec, path, section):
    """One section of spec.json's rules (dealbreakers, negatives, qualifiers, company_blocklist), each entry checked
    to be an object with a known 'status'. A mistyped status ("confimed") or a missing one stops the command and
    names the rule: a script that screens only confirmed rules would otherwise leave that rule out without a word,
    and a job it should flag would pass."""
    entries = spec.get(section, [])
    if not isinstance(entries, list):
        raise DataFileError(f"Malformed {path}: {section} must be a list.")
    known = rule_statuses(spec)
    for i, r in enumerate(entries):
        if not isinstance(r, dict):
            raise DataFileError(f"Malformed {path}: {section}[{i}] is not an object ({str(r)[:60]!r}).")
        if not (isinstance(r.get("status"), str) and r["status"] in known):
            raise DataFileError(f"Malformed {path}: {section}[{i}] ({str(r.get('value', '?'))[:60]!r}) has the status "
                                f"{r.get('status')!r}. Use one of: {', '.join(sorted(known))} (a rule counts in "
                                f"screening only when it is \"confirmed\"). To use a status of your own, add it to "
                                f"status_legend in the same file.")
    # A confirmed rule is screened and printed by its text, so it needs one. A rule that is not confirmed is never
    # screened: one kept only as a note (rejected, retired) may lack its text without stopping anything.
    # A blocklist entry is the exception: blocklist() requires its company name whatever the status, and says so
    # in its own words, so the name is left to it.
    for i, r in enumerate(entries):
        if section != "company_blocklist" and r["status"] == "confirmed" and not (isinstance(r.get("value"), str) and r["value"].strip()):
            raise DataFileError(f"Malformed {path}: {section}[{i}] is confirmed but has no 'value': the rule in "
                                f"words.")
    return entries


def radius_miles(spec, path):
    """The radius for hybrid and on-site jobs (work_arrangement.machine_rule.radius_miles, 50 when not set), checked
    to be a number from 0 up. A negative radius put every city outside it, the center included, and text stopped
    with a traceback."""
    return location_rule(spec, path)["radius"]


def location_rule(spec, path):
    """The location rule for hybrid and on-site jobs (spec.json -> work_arrangement.machine_rule), checked as a
    whole before anything uses it: {"radius": miles, "center": (lat, lon) or None, "name": the center's name or "",
    "geo": its LinkedIn geo ID or None}. A user who only takes remote work has no center. Every script that screens
    by distance reads the rule here, so a latitude typed as text, or a center with no longitude, stops each of them
    with the field named instead of a traceback part way through a report."""
    where = f"Malformed {path}: work_arrangement.machine_rule"
    wa = spec.get("work_arrangement") if isinstance(spec, dict) else None
    if wa is not None and not isinstance(wa, dict):
        raise DataFileError(f"Malformed {path}: work_arrangement must be an object.")
    rule = (wa or {}).get("machine_rule")
    if rule is not None and not isinstance(rule, dict):
        raise DataFileError(f"{where} must be an object.")
    rule = rule or {}
    r = rule.get("radius_miles", 50)
    if not (is_score(r) and r >= 0):
        raise DataFileError(f"{where}.radius_miles must be a number of miles from 0 up, not {r!r}.")
    c = rule.get("hybrid_onsite_center")
    if c is None or c == {}:
        return {"radius": r, "center": None, "name": "", "geo": None}
    if not isinstance(c, dict):
        raise DataFileError(f"{where}.hybrid_onsite_center must be an object with 'name', 'lat' and 'lon'.")
    lat, lon = c.get("lat"), c.get("lon")
    if not (is_score(lat) and -90 <= lat <= 90 and is_score(lon) and -180 <= lon <= 180):
        raise DataFileError(f"{where}.hybrid_onsite_center needs 'lat' (-90 to 90) and 'lon' (-180 to 180) as "
                            f"numbers, not lat {lat!r}, lon {lon!r}.")
    name = c.get("name")
    if name is not None and not isinstance(name, str):
        raise DataFileError(f"{where}.hybrid_onsite_center 'name' must be text (\"City, ST\"), not {name!r}.")
    return {"radius": r, "center": (lat, lon), "name": name or "", "geo": c.get("linkedin_geo_id")}


def norm_name(s):
    """Company name for blocklist matching: accents dropped ('TUSAŞ' -> 'tusas'), '&' read as 'and', case and
    punctuation ignored ('MOOG, Inc.' -> 'moog inc')."""
    s = unicodedata.normalize("NFKD", str(s or "")).encode("ascii", "ignore").decode("ascii")
    s = s.casefold().replace("&", " and ")
    return " ".join(re.sub(r"[^a-z0-9]+", " ", s).split())


def only_notes(text):
    """True when a blocklist value or alias is nothing but notes in parentheses: one ("(defense arm)"), several
    ("(defense arm) (see note)") or one inside another, with no letter or digit outside them. "(ISC)2" is not:
    a digit stands outside the parentheses."""
    rest, before = str(text), None
    while "(" in str(text) and rest != before:
        before, rest = rest, re.sub(r"\([^()]*\)", " ", rest)
    return "(" in str(text) and not any(ch.isalnum() for ch in rest)


def blocklist_names(entry):
    """The names one blocklist entry matches: the value's text before ' (' plus any 'aliases'. Category entries
    (values starting 'Companies ...', e.g. 'Companies owned by ...') match only through their aliases. A value made
    only of notes in parentheses gives no name (only_notes); a name that merely starts with a parenthesis
    ("(ISC)2") is a name."""
    v = entry["value"]
    names = [] if v.lower().startswith("companies ") or only_notes(v) else [v.strip().split(" (")[0].strip()]
    names += [a for a in entry.get("aliases") or [] if isinstance(a, str) and a.strip()]
    return [n for n in names if n]


def case_by_case(entry):
    """A blocklist entry for a company that also does work outside the blocked area (e.g. a parent company whose
    defense unit is blocked): its listings are judged one by one, never blocked or hidden automatically."""
    return bool(entry.get("case_by_case"))


def blocked_by(company, entries, confirmed_only=False):
    """The blocklist entry that matches a company name, or None. Names match as whole words, case-insensitive
    ('SAIC' doesn't hit 'Mosaic', 'Arity' doesn't hit 'Clarity'); an entry with "match": "exact" must equal the
    whole company name (e.g. 'Via', which would otherwise also hit 'Via Transportation'). A firm entry wins over a
    case-by-case one, so 'Boeing Defense, Space & Security' matches the unit's entry, not the parent's."""
    c = norm_name(company)
    if not c:
        return None
    soft = None
    for b in entries:
        if confirmed_only and b.get("status") != "confirmed":
            continue
        for n in blocklist_names(b):
            n = norm_name(n)
            if not n:
                continue
            if b.get("match") == "exact":
                hit = c == n
            else:
                hit = bool(re.search(r"(?<![a-z0-9])" + re.escape(n) + r"(?![a-z0-9])", c))
            if hit:
                if not case_by_case(b):
                    return b
                soft = soft or b
    return soft


def latest_reviews(P, upto=None, check=None):
    """{job_id: (review entry, round)} from every reviews/round-NN.json up to round `upto` (all when None); a later
    round's entry wins. The review files are the source of truth: job records hold a copy that only build_report.py
    refreshes, so anything that runs before the report in a round (metrics.py) must read these. `check(path, jid,
    entry)` validates each entry."""
    import re
    out = {}
    files = sorted((int(m.group(1)), f) for f in P.reviews.glob("round-*.json")
                   if (m := re.fullmatch(r"round-(\d+)\.json", f.name)))
    for n, f in files:
        if upto is not None and n > upto:
            continue
        # expect=dict: a file that isn't an object (e.g. "[]") must stop the command, not silently drop a round.
        jobs = (read_json(f, None, expect=dict) or {}).get("jobs", {})
        if not isinstance(jobs, dict):
            raise DataFileError(f"Malformed review file {f}: 'jobs' must be an object keyed by job ID.")
        for jid, entry in jobs.items():
            if check:
                check(f, jid, entry)
            out[jid] = (entry, n)
    return out


def tombstones(path):
    """removed.json entries that are usable: objects with a text job_id. Anything else is skipped (an object or
    list as job_id would break the ID lookups)."""
    # expect=list: a file whose top level isn't a list stops with the file named (iterating an object's keys would
    # silently drop every removal). Single damaged entries are still skipped, by design (tests/test_robustness.py).
    return [t for t in read_json(path, [], expect=list) or []
            if isinstance(t, dict) and isinstance(t.get("job_id"), str) and t["job_id"].strip()]


def removed_before(path, job_id):
    """The latest removed.json tombstone for this job ID, or None: a job removed earlier and now saved or ingested
    again. The job is still processed (a reopened posting is a legitimate re-save), but flagged for the user."""
    hits = [t for t in tombstones(path) if t["job_id"] == job_id]
    return hits[-1] if hits else None


def is_score(x):
    """A real, finite number: true/false (a subclass of int) and NaN/infinity don't count."""
    import math
    return isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x)


PLAIN_BONUS = 8  # what a review records for a 1st-degree connection (review-rubric.md, rule 5)


def plain_bonus(spec):
    """The plain connection bonus a review may record: 8, or the spec's own figure (scoring.network.plus_points, else
    .points) when it sets one."""
    net = (spec.get("scoring") or {}).get("network") if isinstance(spec, dict) else None
    net = net if isinstance(net, dict) else {}
    own = net.get("plus_points", net.get("points"))
    return own if is_score(own) and own > 0 else PLAIN_BONUS


def review_score_problems(r, plain=PLAIN_BONUS):
    """What's wrong with a review entry's numbers (empty when nothing is): 'fit' is a number from 0 to 100, or null
    only for tier X (excluded) or ? (incomplete) (review-rubric.md); 'network_bonus' is 0 or the plain connection
    bonus (8, or `plain`, the spec's own figure: the report sets the final points from the connection's level, so
    any other number in a review is a slip that would move the score); each adjustment's 'points' is a number.
    Shared by build_report.py and rescreen.py."""
    problems = []
    fit = r.get("fit", "missing")
    if fit is not None and not (is_score(fit) and 0 <= fit <= 100):
        problems.append(f"'fit' must be a number from 0 to 100 (or null for an excluded job), not {fit!r}")
    if fit is None and r.get("tier") not in ("X", "?"):
        problems.append(f"a null 'fit' goes only with tier X (excluded) or ? (incomplete), not tier {r.get('tier')!r}")
    bonus = r.get("network_bonus", 0)
    if not (is_score(bonus) and bonus in {0, PLAIN_BONUS, plain}):
        allowed = " or ".join(f"{v:g}" for v in sorted({0, PLAIN_BONUS, plain}))
        problems.append(f"'network_bonus' must be {allowed} (0: no 1st-degree connection; otherwise the plain "
                        f"connection bonus, which the report turns into the points for the connection's level), "
                        f"not {bonus!r}")
    adj = r.get("adjustments", [])
    if not isinstance(adj, list) or not all(isinstance(a, dict) and is_score(a.get("points"))
                                            and isinstance(a.get("reason"), str) and a["reason"].strip() for a in adj):
        problems.append("'adjustments' must be a list of {reason, points}: reason as text, points a number")
    problems += fit_parts_problems(r)
    return problems


FIT_PART_KINDS = ("start", "requirements", "level", "positive", "negative", "gap", "other")


def fit_parts_problems(r):
    """What's wrong with a review's 'fit_parts' (empty when nothing is, or when it has none): the record of what
    moved the fit (review-rubric.md -> Fit parts). A list of {kind, points}: one "start", then what was added or
    taken away. A "positive" or "negative" names its spec rule in 'rule'; a "gap" or "other" says what in 'what'.
    The points add up to the fit: a breakdown that doesn't is worse than none, because the sheet would show parts
    of a number that isn't the one being ranked."""
    parts = r.get("fit_parts")
    if parts is None:
        return []
    if not isinstance(parts, list) or not all(isinstance(x, dict) for x in parts):
        return ["'fit_parts' must be a list of {kind, points} objects"]
    if not parts:
        return []
    problems = []
    for i, x in enumerate(parts, 1):
        kind = x.get("kind")
        if kind not in FIT_PART_KINDS:
            problems.append(f"fit_parts[{i}]: 'kind' must be one of {', '.join(FIT_PART_KINDS)}, not {kind!r}")
            continue
        if not is_score(x.get("points")):
            problems.append(f"fit_parts[{i}] ({kind}): 'points' must be a number, not {x.get('points')!r}")
        need = "rule" if kind in ("positive", "negative") else "what" if kind in ("gap", "other") else None
        if need and not (isinstance(x.get(need), str) and x[need].strip()):
            problems.append(f"fit_parts[{i}] ({kind}): needs '{need}' as text"
                            + (" (the rule's wording in spec.json)" if need == "rule" else ""))
    if sum(1 for x in parts if x.get("kind") == "start") != 1:
        problems.append("fit_parts needs exactly one part of kind \"start\" (the value every job starts from)")
    fit = r.get("fit")
    if fit is None:
        problems.append("fit_parts goes with a 'fit': a job with no fit has no parts")
    elif is_score(fit) and not problems:
        total = sum(x["points"] for x in parts)
        if abs(total - fit) > 0.005:
            problems.append(f"fit_parts add up to {total:g}, but 'fit' is {fit:g}: they must be equal")
    return problems


def fit_parts_setting(spec):
    """spec.json -> scoring.fit_parts when it is in force: {"start": the value every job starts from, "from_round":
    the first round whose reviews must carry fit_parts}; None when the criteria don't ask for a breakdown."""
    s = (spec.get("scoring") or {}).get("fit_parts") if isinstance(spec, dict) else None
    if not isinstance(s, dict) or s.get("status") in ("rejected", "superseded", "retired"):
        return None
    first = s.get("from_round")
    return {"start": s["start"] if is_score(s.get("start")) else None,
            "from_round": first if isinstance(first, int) and not isinstance(first, bool) else None}


def write_json(path, obj, indent=2, ensure_ascii=False, newline=False):
    """Write JSON atomically: a temporary file in the same folder, then os.replace, so a crash mid-write never
    leaves a half-written record. Every script writes its JSON through this.
    Deliberate (code reviews, 2026-11-25 and 2026-11-27): the temporary name is fixed (<name>.tmp), and a link planted
    at that name inside the user's own data folder is not guarded against; the folder is the user's, and a fixed
    name leaves at most one stray file after a crash."""
    path = Path(path)
    tmp = path.with_name(path.name + ".tmp")
    text = json.dumps(obj, indent=indent, ensure_ascii=ensure_ascii) + ("\n" if newline else "")  # before any file
    try:
        tmp.write_text(text, encoding="utf-8")
        os.replace(tmp, path)
    except OSError as e:
        # Writing the temporary copy failed (the disk is full, the folder can't be written to), or the target can't
        # be replaced (on Windows: open in another program, or mid-sync). Either way the file is as it was; the
        # temporary copy, whole or partial, is cleared away, and the command stops with the file named.
        try:
            tmp.unlink()
        except OSError:
            pass
        raise DataFileError(f"Could not write {path}: {e.strerror or e}. Nothing in it was changed. Check that the "
                            f"disk has room and the folder can be written to, close whatever has the file open (an "
                            f"editor, a sync in progress), and rerun.")


class DataFileError(SystemExit):
    pass


_REQUIRED = object()


def read_json(path, default=_REQUIRED, expect=None):
    """Read a JSON data file. A missing file returns `default` (or stops with a clear message when no default is
    given); a damaged file, one that can't be read, or one whose top level isn't `expect` (dict or list), stops
    with a message naming the file instead of a raw traceback."""
    path = Path(path)
    if not path.exists():
        if default is _REQUIRED:
            raise DataFileError(f"Missing data file: {path}")
        return default
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))  # a leading byte-order mark is not damage
    except (json.JSONDecodeError, UnicodeDecodeError) as e:
        raise DataFileError(f"Damaged data file: {path}\n  {e}\n  Fix it by hand or restore it from a backup, "
                            f"then rerun.")
    except OSError as e:
        # The file is there but can't be opened: another program has it (on Windows), a sync is in progress, the
        # permissions don't allow it, or a folder sits at its name. Nothing was read and nothing was changed.
        raise DataFileError(f"Could not read {path}: {e.strerror or e}. Close whatever has the file open (an "
                            f"editor, a sync in progress), check that it is a file you can read, and rerun.")
    if expect is not None and not isinstance(data, expect):
        raise DataFileError(f"Unexpected content in {path}: expected a JSON {expect.__name__}, "
                            f"found {type(data).__name__}.")
    return data


class Paths:
    def __init__(self, data=None):
        env = os.environ.get(DATA_ENV, "").strip()
        if data is None and env and not Path(env).is_dir():  # a typo here must not quietly fall back to my-data/
            raise DataFileError(f"{DATA_ENV} points to {env}, which isn't a folder. Fix the setting or pass --data.")
        if data is not None and not (str(data).strip() and Path(data).is_dir()):
            # A typo in --data must not read as an empty project, or be created as a new one by the first script
            # that writes (extract.py, sweep.py): the data folder is always made by the user (docs/setup.md).
            raise DataFileError(f"--data {data!r} isn't a folder. Check the path; to start a new data folder, create "
                                f"it first (docs/setup.md).")
        d = Path(data) if data is not None else Path(env) if env else DEFAULT_DATA
        self.data = d
        # inbox
        self.job_pdfs = d / JOB_PDFS
        self.search_results = d / SEARCH_RESULTS
        self.tracked_jobs = d / TRACKED_JOBS
        self.role_explorer = d / ROLE_EXPLORER
        # reports and applications
        self.reports = d / REPORTS
        self.search_links = d / REPORTS / "search-links.md"
        self.applications = d / APPLICATIONS
        # profile
        self.profile_dir = d / PROFILE
        self.resume_dir = d / PROFILE / "resume"
        self.linkedin_dir = d / PROFILE / "linkedin"
        self.career_master = d / PROFILE / "career-master.md"
        self.voice_guide = d / PROFILE / "voice-guide.md"
        # criteria
        self.spec = d / CRITERIA / "spec.json"
        self.places = d / CRITERIA / "places.json"  # the user's city table for the radius check (locations.py)
        self.changelog = d / CRITERIA / "changelog.md"
        self.searches = d / CRITERIA / "searches.json"
        self.connections = d / CRITERIA / "connections.json"  # the user's call on each connection (connections.py)
        # system data
        sysd = d / SYSTEM
        self.jobs = sysd / "jobs"
        self.reviews = sysd / "reviews"
        self.calibration = sysd / "calibration"
        self.search_runs = sysd / "search-runs"
        self.profile_json = sysd / "profile.json"
        self.skills_gap = sysd / "skills-gap.json"
        self.ledger = sysd / "ledger.json"
        self.triaged = sysd / "triaged.json"
        self.removed = sysd / "removed.json"
        self.metrics = sysd / "metrics.json"
        self.linkedin_project = sysd / "linkedin-project.json"  # numbers published on the LinkedIn project
        self.target_employers = sysd / "target-employers.json"  # each target employer's job system (boards.py)
        self.board_sweeps = sysd / "board-sweeps"  # openings read from company job boards (boards.py)
        # LinkedIn recommendations, one folder per person
        self.recommendations = d / RECOMMENDATIONS

    def inside(self, p, folder=None):
        """True when p resolves inside folder (default: the data folder). Guards every delete and copy. The folder
        must itself resolve inside the data folder, so a linked folder (symlink or junction) pointing elsewhere
        never widens the boundary."""
        root = Path(self.data).resolve()
        base = Path(folder or self.data).resolve()
        try:
            base.relative_to(root)
            Path(p).resolve().relative_to(base)
            return True
        except ValueError:
            return False

    def rel(self, p):
        """Path relative to the data folder, with forward slashes (as stored in ledger keys and job records)."""
        return Path(p).resolve().relative_to(self.data.resolve()).as_posix()
