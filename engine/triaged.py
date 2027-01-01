"""Already-triaged listings: skip jobs that earlier search runs already decided.

Usage:
  python engine/triaged.py seed                 rebuild 6-system/triaged.json from all 6-system/search-runs/*-run-*.json,
                                                *-triage-*.json and removed.json
  python engine/triaged.py add <run.json>       append one run's decided listings (after a triage is finished)
  python engine/triaged.py check <cards.json>   mark each card {company, title[, job_id]} as seen or new; cards with
                                                status Saved, Viewed or Applied are skipped; a listing from a
                                                blocklisted company not decided before is marked
                                                "blocklist (confirm)" with the entry and reason, for the user
                                                to confirm (never DQ'd silently)
  python engine/triaged.py keeps <run.json>     end of triage: Markdown checklist of every keep (with links) to
                                                confirm each is marked Saved on LinkedIn
  python engine/triaged.py match-saved <run.json>   after extract.py: link saved jobs to an open run's rows
                                                (off-batch saves drop out of later batches; new saves that
                                                match no row are listed as "saved outside triage")
  python engine/triaged.py reposts              repost watch: writes 2-reports/repost-watch.md (listings that keep
                                                coming back, companies that repost often, terms that changed)
Every command also takes --data <folder>. Without it, the data folder is the one named by the
REVERSE_RECRUITER_DATA environment variable, else my-data next to the engine.

Matching is on normalized company + title (pasted or filmed cards rarely carry a job ID), told apart by posting
ID when the listings carry one: a LinkedIn job_id, or the company posting's address (feed_url) from a board read.
Two postings with the same company and title but different IDs (one role at two levels, a generic title like
"Senior Program Manager") get separate entries, and a card whose ID matches no entry of its title is flagged
"other posting", not skipped as decided. A card without an ID matches by title, as before, so a LinkedIn repost
with the same title is still caught; a changed title counts as new.
A DQ is final only when the posting was read in full (set by the user 2027-01-01): each entry records 'read' (the
listing says full_text_read, read_from board or pdf, or carries a feed_url; removed jobs were read from their PDFs).
A card matching a DQ made from the card alone is marked "recheck (DQ'd unread)", not skipped: read its posting
(boards.py read, or the board check) and screen it; once a read confirms the DQ, the entry is read and final. A
whole-company (blocklist) DQ stays final: reading a posting doesn't change the company.
Each sighting keeps the card's salary, location and posted line, so check can tell when a listing DQ'd before
comes back with different terms (a salary or location not seen before): it is flagged for a fresh look, not skipped.
Abbreviations used in triage files (PM, Sr, TPM) are expanded so they match the full titles on cards.
An entry with title "*" covers the whole company: written for a listing whose DQ reason starts with "blocklist"
(blocklisted companies, job-board aggregators included). It is a record, not a rule: the blocklist in spec.json
decides. A card from such a company that no blocklist entry matches any more (the entry was removed, or the card
shows a name the entry lacks) is flagged "blocklisted before" for the user, never skipped.
"""
import collections
import datetime
import json
import re
import sys
from pathlib import Path

from paths import (DataFileError, Paths, blocked_by, blocklist, case_by_case, match_key, read_json, read_run, to_date,
                   write_json, tombstones)

# The data folder in use, set by use_data() below: from --data, else the environment setting, else my-data.
P = ROOT = DATA = OUT = None

ABBR = [
    (r"\bsr\b\.?", "senior"),
    (r"\btpm\b", "technical program manager"),
    (r"\bpm\b", "product manager"),
    (r"\bmgr\b", "manager"),
    (r"\bmgmt\b", "management"),
    (r"\bal\b", "ai"),  # frame-reading typo: "Al" for "AI"
    (r"&", " and "),
]


# Words in a title's parentheses that don't tell one role from another: workplace, country, time zone, contract
# type, level range, and the notes a triage run adds ("several", "cut off"). Anything with a digit (pay, "100%")
# counts as a note too.
PAREN_NOTES = set("""remote hybrid onsite on site us usa u s united states america north only based fully
    several cut off multiple levels level available contract temp temporary full part time zone zones pacific
    mountain central eastern est edt cst cdt mst mdt pst pdt et ct mt pt or and in the year yr hour hr per""".split())


def paren_note(m):
    """A parenthetical is dropped only when it is a note: '(Remote)', '(USA)', '(Remote | $120,000-$160,000/year)',
    '(several)', '(cut off)'. A team or product name stays in the title, so 'Product Manager (Payments)' and
    'Product Manager (Growth)' at one company are two listings (whole-project review, 2026-11-27)."""
    words = [w for w in re.findall(r"[^\W_]+", m.group(1)) if not any(ch.isdigit() for ch in w)]
    return " " if all(w in PAREN_NOTES for w in words) else f" {m.group(1)} "


def norm_title(t):
    t = t.lower()
    t = re.sub(r"\(([^)]*)\)", paren_note, t)
    for pat, rep in ABBR:
        t = re.sub(pat, rep, t)
    t = re.sub(r"[^a-z0-9]+", " ", t)
    return " ".join(t.split())


def norm_company(c):
    # The one company rule every matcher shares (paths.match_key, where the reasoning is): this used to be a rule
    # of its own, with its own list of legal words and no handling of accents or a leading "The".
    return match_key(c)


def key(company, title):
    return norm_company(company) + "|" + ("*" if title == "*" else norm_title(title))


# Query parameters that only track where a click came from; any other parameter may name the posting
# (Eightfold's ?pid=, Greenhouse's ?gh_jid=) and is kept.
TRACKING = re.compile(r"^(utm_.*|source|src|ref|refs|feedid|lever-source|gh_src|iis|iisn|codes|allowscroll|.*campaign.*)$")


def norm_url(u):
    """A posting address reduced to what names the posting: no scheme, 'www.', trailing slash, fragment, tracking
    parameters or '/apply' step; a Workday posting is its site and requisition number, so the same requisition
    listed under two locations is one posting."""
    if not isinstance(u, str) or "://" not in u:
        return None
    from urllib.parse import parse_qsl, urlsplit
    s = urlsplit(u.strip())
    host = s.netloc.lower().removeprefix("www.")
    path = re.sub(r"/apply/?$", "", s.path).rstrip("/")
    if "myworkdayjobs.com" in host:
        m = re.match(r"[^_]*_(.+?)(?:-\d+)?$", path.split("/")[-1])  # title slugs use hyphens; the ID follows "_"
        if m:
            return f"{host}/{path.strip('/').split('/')[0]}/{m.group(1)}"
    q = sorted((k, v) for k, v in parse_qsl(s.query) if not TRACKING.match(k.lower()))
    return host + path + ("?" + "&".join(f"{k}={v}" for k, v in q) if q else "")


def ids_of(x):
    """The posting IDs a listing, card or entry carries: its job_id, its feed_url (normalized) and, for an entry,
    the addresses stored under 'postings'."""
    out = set()
    jid = x.get("job_id")
    if isinstance(jid, (str, int)) and str(jid).strip():
        out.add(str(jid).strip())
    u = norm_url(x.get("feed_url"))
    if u:
        out.add(u)
    posts = x.get("postings")
    if isinstance(posts, list):
        out.update(p for p in posts if isinstance(p, str) and p)
    return out


def pick(cands, ids):
    """Which of the entries sharing a company and title a listing with these IDs belongs to. One sharing an ID;
    else one with no ID at all (an older entry, recorded before IDs were kept); else none, when every entry of the
    title carries other IDs: a different posting. A listing without IDs goes to the latest entry of the title."""
    if not cands:
        return None
    if not ids:
        return cands[-1]
    same = [e for e in cands if ids_of(e) & ids]
    if same:
        return same[0]
    bare = [e for e in cands if not ids_of(e)]
    return bare[-1] if bare else None


def was_read(x):
    """True when a listing's decision was made on the full posting, not the card alone."""
    return bool(x.get("full_text_read") or x.get("read_from") in ("board", "pdf", "posting") or x.get("feed_url"))


def add_ids(e, ids):
    """Record IDs on an entry: a LinkedIn-style job_id in 'job_id' (if it has none), addresses in 'postings'."""
    for i in sorted(ids):
        if "/" in i:
            posts = e.setdefault("postings", [])
            if i not in posts:
                posts.append(i)
        elif not e.get("job_id"):
            e["job_id"] = i


def run_listings(run, src):
    """A run file's listings, checked to be a list of objects; anything else stops with the file named (a skipped
    listing could silently drop a triage decision)."""
    listings = run.get("listings", []) if isinstance(run, dict) else None
    if not isinstance(listings, list):
        raise DataFileError(f"Malformed {src}: expected an object with a 'listings' list.")
    for i, x in enumerate(listings):
        if not isinstance(x, dict):
            raise DataFileError(f"Malformed {src}: listings[{i}] is not an object.")
    return listings


def require_names(x, i, src, what="listings"):
    """Stop with the file named unless a listing or card has a company and a title."""
    for f in ("company", "title"):
        if not (isinstance(x.get(f), str) and x[f].strip()):
            raise DataFileError(f"Malformed {src}: {what}[{i}] ({x.get('id', x.get('n', 'no id'))}) has no {f}.")


def listing_entries(run, src):
    """Turn one triage/run file into entries. Saved jobs are skipped (they live in jobs/)."""
    search, date = run.get("search", "?"), run.get("date", "?")
    for i, x in enumerate(run_listings(run, src)):
        # A malformed decided listing stops with the file named: skipping it would silently drop a decision.
        status = x.get("status")
        if status == "saved":
            continue
        decision = x.get("decision") or ("dq" if status in ("auto DQ", "already DQ") else None)
        if decision is None:
            continue  # undecided listing: not triaged
        for f in ("reason", "note", "status"):  # the reason is the first of these that holds anything
            if x.get(f) is not None and not isinstance(x[f], str):
                raise DataFileError(f"Malformed {src}: listings[{i}] ({x.get('id', 'no id')}) is decided but its "
                                    f"'{f}' is not text: {x[f]!r}.")
        reason = x.get("reason") or x.get("note") or status or ""
        company = x.get("company")
        if not isinstance(company, str) or not company.strip():
            raise DataFileError(f"Malformed {src}: listings[{i}] ({x.get('id', 'no id')}) is decided but has no company.")
        if reason.startswith("blocklist"):
            titles = ["*"]
        elif isinstance(x.get("title"), str):
            titles = [t.strip() for t in x["title"].split(";") if t.strip()]
        else:
            raise DataFileError(f"Malformed {src}: listings[{i}] ({x.get('id', 'no id')}) is decided but has no title.")
        seen = {"search": search, "date": date, "id": x.get("id")}
        seen.update({f: x[f] for f in TERMS + ("posted",) if isinstance(x.get(f), str) and x[f].strip()})
        # Posting IDs only for a single, named title: a whole-company entry or a row naming several titles isn't one
        # posting.
        ids = ids_of(x) if titles != ["*"] and len(titles) == 1 else set()
        for t in titles:
            e = {
                "company": company,
                "title": t,
                "decision": decision,
                "reason": reason,
                "seen": [dict(seen)],
                "source": src,
                "read": was_read(x),
            }
            add_ids(e, ids)
            yield e


TERMS = ("salary", "location")  # card terms kept on each sighting; a value never seen before counts as a change


def norm_terms(s):
    s = re.sub(r"\.00\b", "", s.lower())
    return " ".join(re.sub(r"[^a-z0-9$%+\-]+", " ", s).split())


def sightings(entry):
    """An entry's sightings that are objects; a missing, null or hand-edited 'seen' (or odd items in it) is skipped."""
    seen = entry.get("seen") if isinstance(entry, dict) else None
    return [s for s in seen if isinstance(s, dict)] if isinstance(seen, list) else []


def changed_terms(card, entry):
    """Terms on this card that no earlier sighting of the entry showed. Comparing against every earlier value,
    not just the last, keeps one posting listed in several cities (or at several levels) from looking changed.
    A side with no value (older sightings, cards without a salary line) is not a change."""
    out = {}
    for f in TERMS:
        new = card.get(f)
        olds = [s[f] for s in sightings(entry) if isinstance(s.get(f), str) and s[f].strip()]
        if isinstance(new, str) and new.strip() and olds and norm_terms(new) not in {norm_terms(o) for o in olds}:
            out[f] = {"was": olds[-1], "now": new}
    return out


def by_title(entries):
    idx = collections.defaultdict(list)
    for e in entries:
        idx[key(e["company"], e["title"])].append(e)
    return idx


def merge(entries, new):
    idx = by_title(entries)
    added = updated = 0
    for n in new:
        k = key(n["company"], n["title"])
        e = pick(idx[k], ids_of(n))
        if e is not None:
            e["seen"] = sightings(e) + [s for s in n["seen"] if s not in sightings(e)]
            if n["decision"] != e["decision"]:
                e["read"] = n.get("read", False)  # a new decision stands on its own reading
            else:
                e["read"] = bool(e.get("read") or n.get("read"))
            if n["decision"] != e["decision"] or n["reason"] != e["reason"]:
                e["decision"], e["reason"] = n["decision"], n["reason"]  # latest decision wins
            add_ids(e, ids_of(n))
            updated += 1
        else:
            entries.append(n)
            idx[k].append(n)
            added += 1
    return added, updated


def load():
    if OUT.exists():
        db = read_json(OUT, expect=dict)
        entries = db.get("entries")
        if not isinstance(entries, list):
            raise DataFileError(f"Malformed {OUT}: 'entries' must be a list.")
        # Every entry must be an object with a company and title (strings; company may be "" for an old tombstone)
        # and, if it has one, a text job_id (an object or list would break the ID lookups).
        for i, e in enumerate(entries):
            if not (isinstance(e, dict) and isinstance(e.get("company"), str) and isinstance(e.get("title"), str)
                    and isinstance(e.get("job_id") or "", str) and isinstance(e.get("read", False), bool)
                    and (e.get("postings") is None or (isinstance(e["postings"], list)
                                                       and all(isinstance(p, str) for p in e["postings"])))):
                raise DataFileError(f"Malformed {OUT}: entries[{i}] needs 'company' and 'title' (and a text "
                                    f"'job_id' and a list of text 'postings', if any). Fix it by hand or rebuild the file with 'triaged.py seed'.")
        return db
    return {"updated": None, "note": __doc__.split("\n\n")[0], "entries": []}


def save(db):
    db["entries"].sort(key=lambda e: (norm_company(e["company"]), norm_title(e["title"]) if e["title"] != "*" else ""))
    write_json(OUT, db, indent=1, newline=True)


def add_tombstones(entries, only_new=False):
    """Merge removed.json tombstones into entries (each removed job counts as DQ'd). With only_new, skip
    tombstones whose job ID is already present, so a lookup copy picks up removals made since the last seed."""
    removed = tombstones(P.removed)  # malformed entries are skipped
    have = {e.get("job_id") for e in entries if e.get("job_id")} if only_new else set()
    for r in removed:
        if r["job_id"] in have:
            continue
        e = {"company": r.get("company", ""), "title": r.get("title", ""), "job_id": r["job_id"], "decision": "dq",
             "reason": "removed: " + r.get("reason", "(no reason recorded)"),
             "seen": [{"search": "saved", "date": r.get("removed")}], "source": "removed.json", "read": True}
        old = pick([x for x in entries if key(x["company"], x["title"]) == key(e["company"], e["title"])],
                   {r["job_id"]}) if e["company"] else None
        if old is None:
            entries.append(e)  # (an older tombstone without company/title matches only by job ID)
            continue
        # A removal older than the entry's latest decision (e.g. a posting that closed, then was relisted and kept)
        # adds its date but doesn't overrule that decision. A removal on the same day does: within a day, removal
        # follows the decision (a job kept in triage, then removed in the round). No removal date: can't order it.
        gone = to_date(r.get("removed"))
        later = gone is None or any((to_date(s.get("date")) or gone) > gone for s in sightings(old))
        old["seen"] = sightings(old) + [s for s in e["seen"] if s not in sightings(old)]
        if not later:
            old["decision"], old["reason"], old["read"] = e["decision"], e["reason"], True
        if not old.get("job_id"):
            old["job_id"] = e["job_id"]
    return removed


def seed():
    db = {"updated": None, "note": __doc__.split("\n\n")[0], "entries": []}
    # Every run file, oldest run first: the same files metrics.py and modes.py count, in the order `add` saw them,
    # so "latest decision wins" means the latest run, not the last file name in the alphabet (2026-11-27 review).
    runs = [(f, read_run(f)) for f in sorted(P.search_runs.glob("*.json"))]
    runs.sort(key=lambda r: (str(r[1].get("date") or ""), r[0].name))
    for f, run in runs:
        a, u = merge(db["entries"], listing_entries(run, P.rel(f)))
        print(f"{f.name}: {a} added, {u} already present")
    removed = add_tombstones(db["entries"])
    dates = [d for d in (to_date(r.get("removed")) for r in removed) if d]  # malformed dates are skipped
    db["updated"] = (max(dates) if dates else datetime.date.today()).isoformat()
    save(db)
    print(f"{len(db['entries'])} entries -> {OUT.relative_to(ROOT)}")


def add(path):
    p = Path(path).resolve()
    run = read_json(p)
    run_listings(run, p.name)
    # Triage mode (docs/how-it-works.md -> Triage modes): stamp the current mode on the run, and check that every card
    # The user decided in a batch carries the agent's own call ("likely"), so agreement can be measured.
    if "mode" not in run:
        import modes
        run = modes.with_mode(run, modes.mode(P).get("mode", "catch-up"))
        write_json(p, run, indent=1)
    missing = [x.get("id") for x in run.get("listings", []) if x.get("batch") and x.get("decision")
               and not x.get("likely") and not str(x.get("status", "")).startswith("saved")]
    if missing:
        print(f"WARNING: {len(missing)} decided batch cards have no 'likely' call (agent's prediction): "
              f"{', '.join(str(i) for i in missing[:12])}{' ...' if len(missing) > 12 else ''}")
    db = load()
    src = p.relative_to(DATA).as_posix() if DATA in p.parents else p.name
    a, u = merge(db["entries"], listing_entries(run, src))
    db["updated"] = run.get("date", db["updated"])
    save(db)
    print(f"{a} added, {u} updated -> {len(db['entries'])} entries")


WAS_BLOCKED = "flag (blocklisted before)"
OTHER = "flag (other posting)"
UNREAD = "recheck (DQ'd unread)"


def check(path):
    cards = read_json(Path(path))
    if not isinstance(cards, list) or not all(isinstance(c, dict) for c in cards):
        raise DataFileError(f"Malformed {Path(path).name}: expected a list of card objects (from ingest_results.py).")
    for i, c in enumerate(cards):
        require_names(c, i, Path(path).name, what="cards")
    db = load()
    # Jobs removed since the last seed are in removed.json only: add them to this lookup (triaged.json is unchanged).
    add_tombstones(db["entries"], only_new=True)
    by_key = by_title([e for e in db["entries"] if e["company"]])
    by_id = {i: e for e in db["entries"] for i in ids_of(e)}
    spec = read_json(P.spec, {}, expect=dict)
    blocks = blocklist(spec, P.spec)
    for c in cards:
        c.pop("triaged", None)  # a mark from an earlier check of this file is recomputed, never carried over
        status = c.get("status") or []
        # Saved/Applied on LinkedIn: already in the user's saves (synced with the project) or applied -> no triage.
        # Opportunistic saves made during batches are linked at round start by match-saved.
        # Viewed: the user already looked at it and didn't save it, or saved it and it was DQ'd -> no triage.
        for flag, act in (("Saved", "skip (saved)"), ("Applied", "skip (applied)"), ("Viewed", "skip (viewed)")):
            if flag in status:
                c["triaged"] = {"decision": None, "reason": flag, "action": act}
                break
        if c.get("triaged"):
            continue
        ids = ids_of(c)
        cands = by_key.get(key(c["company"], c["title"]), [])
        hit = next((by_id[i] for i in sorted(ids) if i in by_id), None) or pick(cands, ids)
        if hit is None and cands:
            # Same company and title, decided before, but every entry of it is another posting: judge this one
            # (a generic title or a second level of one role), with the earlier decision shown.
            last = cands[-1]
            c["triaged"] = {"decision": last["decision"], "reason": last["reason"],
                            "seen": (sightings(last) or [None])[-1], "action": OTHER}
            continue
        # A blocklisted company's listing not decided before: shown with the entry and its reason for the user to
        # confirm (set by the user 2026-11-24), never DQ'd silently.
        bl = None if hit else blocked_by(c["company"], blocks)
        if bl:
            c["triaged"] = {"decision": None, "action": "blocklist (confirm)", "blocklist": bl["value"],
                            "reason": bl.get("reason", ""), "case_by_case": case_by_case(bl)}
            continue
        # A whole-company entry is reached only when no blocklist entry matches the company now (a match was shown
        # for confirmation just above). Skipping on it would keep a company blocked after the user took it off
        # the blocklist, so the card is flagged instead, with what to do either way.
        whole = None if hit else (by_key.get(key(c["company"], "*")) or [None])[-1]
        if whole:
            c["triaged"] = {"decision": whole["decision"], "reason": whole["reason"],
                            "seen": (sightings(whole) or [None])[-1], "action": WAS_BLOCKED}
            continue
        # DQ'd before -> skip. Kept/maybe before but not saved -> flag it rather than skip.
        if hit:
            # Company-group cuts are not judgments on the job itself (rule changed 2026-11-17): flag, don't skip.
            group_cut = "company group" in (hit.get("reason") or "")
            action = "skip" if hit["decision"] == "dq" and not group_cut else "flag"
            if action == "skip" and not hit.get("read"):
                action = UNREAD  # DQ'd from the card alone: not final until the posting is read
            c["triaged"] = {"decision": hit["decision"], "reason": hit["reason"],
                            "seen": (sightings(hit) or [None])[-1], "action": action}
            # A DQ'd listing back with terms not seen before (e.g. a higher salary, now remote): look again.
            changed = changed_terms(c, hit) if c["triaged"]["action"] == "skip" else {}
            if changed:
                c["triaged"].update(action="flag (terms changed)", changed=changed)
        else:
            c["triaged"] = None
    write_json(Path(path), cards, indent=1)
    acts = [c["triaged"]["action"] if c["triaged"] else "new" for c in cards]
    print(f"{len(cards)} cards: {acts.count('skip (saved)')} skip (Saved), {acts.count('skip (viewed)')} skip (Viewed), "
          f"{acts.count('skip (applied)')} skip (Applied), {acts.count('skip')} skip (DQ'd before, posting read), "
          f"{acts.count(UNREAD)} recheck (DQ'd before from the card alone: read the posting), "
          f"{acts.count('flag (terms changed)')} flag (DQ'd before, terms changed), "
          f"{acts.count('blocklist (confirm)')} blocklisted (confirm), "
          f"{acts.count('flag')} flag (kept before), "
          + (f"{acts.count(OTHER)} flag (same title, other posting), " if OTHER in acts else "")
          + ""
          + (f"{acts.count(WAS_BLOCKED)} flag (blocklisted before), " if WAS_BLOCKED in acts else "")
          + f"{acts.count('new')} new; marked in {path}")
    for c in cards:
        if c["triaged"] and c["triaged"]["action"] == WAS_BLOCKED:
            print(f"  blocklisted before, no blocklist entry matches now: {c['company']} - {c['title']} (DQ'd as: "
                  f"{c['triaged']['reason']}). Still out as a company: add it to company_blocklist in spec.json (or "
                  f"as an alias on its entry). Out under another rule, or no longer out: judge the card by the "
                  f"rules as they stand.")
    for c in cards:
        if c["triaged"] and c["triaged"]["action"] == "blocklist (confirm)":
            soft = " [case by case: is this role in the blocked area?]" if c["triaged"]["case_by_case"] else ""
            print(f"  blocklisted{soft}: {c['company']} - {c['title']} -> {c['triaged']['blocklist']}: "
                  f"{c['triaged']['reason']}")
    for c in cards:
        if c["triaged"] and c["triaged"]["action"] == "flag (terms changed)":
            what = "; ".join(f"{f}: {v['was']} -> {v['now']}" for f, v in c["triaged"]["changed"].items())
            print(f"  terms changed: {c['company']} - {c['title']} ({what}); DQ'd before: {c['triaged']['reason']}")


def match_saved(path):
    """Link saved jobs (jobs/*.json, after extract.py) to the rows of an open triage run.

    Covers saves made off-batch: from a Find link that landed on another job, or a job LinkedIn showed
    beside the search. A matched row that isn't decided yet becomes keep / "saved (off-batch)", so it drops
    out of later batches. New jobs (no review yet) that match no row are listed as "saved outside triage";
    they still get the full review in the round, like every saved job.
    """
    p = Path(path)
    run = read_json(p)
    rows = {}
    for i, e in enumerate(run_listings(run, p.name)):
        require_names(e, i, p.name)
        rows.setdefault(key(e["company"], e["title"]), []).append(e)
    linked, conflicts, outside, ambiguous, other = [], [], [], [], []
    saved, unnamed = named_jobs()
    # Several saved jobs with the same company and title (one role in two cities, say) can't be told apart by key:
    # a row already carrying one of their IDs keeps it, and the other rows stay unlinked and are listed for the user,
    # instead of each job overwriting the last one's link.
    by_key = collections.defaultdict(list)
    for j in saved:
        by_key[key(j.get("company", ""), j.get("title", ""))].append(j["job_id"])
    for j in saved:
        k = key(j.get("company", ""), j.get("title", ""))
        matched = rows.get(k, [])
        hits = matched
        shared = by_key[k] if len(by_key[k]) > 1 else None
        if shared:
            if j["job_id"] == shared[0]:  # list each unlinked row once, under the first of the look-alike jobs
                ambiguous += [f'{e["id"]} {j["company"]} - {j["title"]}: matches saved jobs {", ".join(shared)}; '
                              f'set its job_id by hand' for e in matched if e.get("job_id") not in shared]
            hits = [e for e in matched if e.get("job_id") == j["job_id"]]  # only rows already tied to this job
        for e in hits:
            if e.get("job_id") == j["job_id"] and not shared:
                continue  # linked in an earlier run
            if e.get("job_id") and str(e["job_id"]) != str(j["job_id"]):
                # The row is another posting's (an earlier listing since removed, a repost under a new ID): its ID
                # and its decision stay as they are. Relinking it would hand that posting's decision to this job.
                other.append(f'{e.get("id")} {j["company"]} - {j["title"]}: the row is job {e["job_id"]}, the '
                             f'saved job is {j["job_id"]}')
                continue
            e["job_id"] = j["job_id"]
            if e.get("status") == "saved":  # already marked Saved on the results card
                continue
            if e.get("decision") == "dq":
                conflicts.append(f'{j["company"]} - {j["title"]} ({j["job_id"]}): saved, but DQ in this run ({e.get("reason", "")})')
            elif not e.get("decision"):
                e["decision"], e["reason"], e["status"] = "keep", "saved off-batch", "saved (off-batch)"
                linked.append(f'{e["id"]} {j["company"]} - {j["title"]} ({j["job_id"]})')
        if not matched and not j.get("review"):
            outside.append(f'{j["company"]} - {j["title"]} ({j["job_id"]})')
    write_json(p, run, indent=1)
    print(f"{len(linked)} undecided rows now saved (off-batch):", *linked, sep="\n  ")
    print(f"{len(conflicts)} saved jobs DQ'd in this run (check):", *conflicts, sep="\n  ")
    print(f"{len(outside)} new saved jobs outside this triage:", *outside, sep="\n  ")
    if ambiguous:
        print(f"{len(ambiguous)} rows match several saved jobs with the same company and title (ambiguous, "
              f"left unlinked):", *ambiguous, sep="\n  ")
    if other:
        print(f"{len(other)} rows with the same company and title already carry another job's ID (left as they are; "
              f"if it is the same posting under a new ID, judge it as a repost):", *other, sep="\n  ")
    if unnamed:
        print(f"{len(unnamed)} job records have no company and title yet (only a connections PDF was read: save "
              f"the job's main PDF and run extract.py again), so they were not matched:", *unnamed, sep="\n  ")


def named_jobs():
    """(job records with a text company and title, [IDs of the rest]). A record made from a connections PDF alone
    has neither until the job's main PDF is extracted; it can't be matched by company and title."""
    named, unnamed = [], []
    for f in sorted(P.jobs.glob("*.json")):
        j = read_json(f, expect=dict)
        ok = all(isinstance(j.get(k), str) and j[k].strip() for k in ("company", "title"))
        (named if ok else unnamed).append(j if ok else str(j.get("job_id") or f.stem))
    return named, unnamed


def keeps(path):
    """Save-check list at the end of a triage: every keep in the run, as a Markdown table with links,
    so the user can confirm each one is marked Saved on LinkedIn before saving the PDFs."""
    run = read_json(Path(path))
    rows = [e for e in run_listings(run, Path(path).name) if e.get("decision") == "keep"]
    for i, e in enumerate(rows):
        require_names(e, i, Path(path).name, what="keeps")
    print(f"{len(rows)} keeps in {run.get('search', '?')} ({run.get('date', '?')}). Confirm each is Saved on LinkedIn.\n")
    print("| # | Job | Location | Batch | LinkedIn match | PDF saved |")
    print("|---|---|---|---|---|---|")
    for i, e in enumerate(rows, 1):
        link = e.get("url") or e.get("find")
        pdf = "yes" if e.get("job_id") else ""
        print(f"| {i} | [{e['company']}: {e['title']}]({link}) | {e.get('location', '')} | {e.get('batch', '')} | "
              f"{e.get('linkedin_match', '')} | {pdf} |")


EVERGREEN_DAYS = 21  # seen across at least this many days ...
EVERGREEN_DATES = 3  # ... on at least this many separate days: likely evergreen (a pipeline or ghost listing)
RESURFACE_GAP = 7  # gone from the results for at least this many days, then back: a relisting


def _dates(entry, saved=False):
    """Separate days the entry was seen in search results (saved=True: days a saved copy was removed instead)."""
    out = set()
    for s in sightings(entry):
        if (str(s.get("search")).lower() == "saved") != saved:
            continue
        d = to_date(s.get("date"))  # malformed or missing dates are skipped (paths.to_date)
        if d:
            out.add(d)
    return sorted(out)


def _search_id(name):
    """'S2 v4' -> 'S2': versions of one search count as the same search."""
    return str(name or "").split()[0].upper() if name else ""


def watch(entries):
    """Per listing: separate days seen, span, whether it went away and came back, a 'Reposted' label, and
    salaries seen. Listings with no company or a whole-company ('*') entry are left out.

    'Gone and back' needs proof it was gone: a gap of RESURFACE_GAP+ days during which a search that found the
    listing ran without it. A gap that only means the search wasn't run is not a relisting."""
    runs = {}  # search id -> dates it ran (from every sighting on record)
    for e in entries:
        for s in sightings(e):
            d = to_date(s.get("date"))
            if d:
                runs.setdefault(_search_id(s.get("search")), set()).add(d)
    runs.pop("SAVED", None)
    rows = []
    for e in entries:
        if not e.get("company") or e.get("title") == "*":
            continue
        d = _dates(e)
        if not d:
            continue
        gone = _dates(e, saved=True)
        mine = {_search_id(s.get("search")) for s in sightings(e)} - {"SAVED"}
        ran = set().union(*(runs.get(m, set()) for m in mine)) if mine else set()
        gaps = [(b - a).days for a, b in zip(d, d[1:]) if any(a < r < b for r in ran)]
        salaries = []
        for s in sightings(e):
            v = s.get("salary")
            if isinstance(v, str) and v.strip() and norm_terms(v) not in {norm_terms(x) for x in salaries}:
                salaries.append(v)
        rows.append({
            "entry": e, "days": len(d), "first": d[0], "last": d[-1], "span": (d[-1] - d[0]).days,
            "resurfaced": any(g >= RESURFACE_GAP for g in gaps),
            # A saved copy was removed (closed, DQ'd), and the listing showed up in search results after that:
            # the latest such removal before the last sighting.
            "after_removal": max((g for g in gone if g < d[-1]), default=None),
            "reposted": any("repost" in str(s.get("posted", "")).lower() for s in sightings(e)),
            "salaries": salaries,
        })
    for r in rows:
        r["evergreen"] = r["days"] >= EVERGREEN_DATES and r["span"] >= EVERGREEN_DAYS
    return rows


def reposts():
    """Repost watch: write 2-reports/repost-watch.md from the sightings in triaged.json.

    Relisting is mostly in good faith (evergreen roles, several openings, a refreshed date, a failed search), but a
    listing that never goes away can be a pipeline or ghost posting, and a company that reposts constantly may be
    collecting profiles. This only reports patterns; it never removes or skips anything by itself."""
    db = load()
    add_tombstones(db["entries"], only_new=True)  # removals since the last seed show as DQ'd here too
    rows = watch(db["entries"])
    if not rows:
        print("No dated sightings in triaged.json yet.")
        return
    first = min(r["first"] for r in rows)
    last = max(r["last"] for r in rows)
    history = (last - first).days
    ever = sorted([r for r in rows if r["evergreen"]], key=lambda r: (-r["span"], -r["days"]))
    back = sorted([r for r in rows if r["resurfaced"] and not r["evergreen"]], key=lambda r: -r["span"])
    paid = [r for r in rows if len(r["salaries"]) > 1]
    again = sorted([r for r in rows if r["after_removal"]], key=lambda r: r["after_removal"])
    comp = {}
    for r in rows:
        c = comp.setdefault(norm_company(r["entry"]["company"]), {"name": r["entry"]["company"], "listings": 0,
                                                                  "back": 0, "reposted": 0})
        c["listings"] += 1
        c["back"] += r["resurfaced"] or r["evergreen"]
        c["reposted"] += r["reposted"]
    comps = sorted([c for c in comp.values() if c["back"] or c["reposted"] >= 2],
                   key=lambda c: (-c["back"], -c["reposted"], -c["listings"]))
    current = {}
    for j in named_jobs()[0]:  # a record with no company and title yet can't be a current listing by name
        current[key(j["company"], j["title"])] = j
    cur_ever = [r for r in ever if key(r["entry"]["company"], r["entry"]["title"]) in current]

    def name(r):
        e = r["entry"]
        return f"{e['company']}: {e['title']}"

    L = ["# Repost watch", "",
         f"*Built {datetime.date.today().isoformat()} from {len(rows)} listings in triaged.json, sighted "
         f"{first.isoformat()} to {last.isoformat()} ({history} days). Rebuilt each round "
         "(`python engine/triaged.py reposts`).*", "",
         "Relisting is usually in good faith: an evergreen role, several openings, a refreshed date or a failed search. "
         "A listing that never goes away can also be a pipeline or ghost posting, and a company that relists "
         "constantly may be collecting profiles. This page only shows patterns; nothing is removed or skipped "
         "because of it.", ""]
    if history < EVERGREEN_DAYS:
        L += [f"**Too early to judge:** the sightings cover {history} days, under the {EVERGREEN_DAYS} needed to call "
              "anything evergreen. Listings seen on several dates so far are mostly the same live posting turning up "
              "in different searches.", ""]
    L += [f"## Current jobs that look evergreen ({len(cur_ever)})", "",
          f"Saved jobs whose company and title have shown up on {EVERGREEN_DATES}+ separate days across "
          f"{EVERGREEN_DAYS}+ days. Worth a staleness check before any kit work.", ""]
    L += [f"- {name(r)}: {r['days']} days seen over {r['span']} days ({r['first']} to {r['last']})" for r in cur_ever] \
        or ["None."]
    L += ["", f"## Evergreen listings ({len(ever)})", "",
          f"Seen on {EVERGREEN_DATES}+ separate days across {EVERGREEN_DAYS}+ days.", ""]
    if ever:
        L += ["| Listing | Decision | Days seen | Span | First | Last | Reposted label |", "|---|---|---|---|---|---|---|"]
        L += [f"| {name(r)} | {r['entry']['decision']} | {r['days']} | {r['span']}d | {r['first']} | {r['last']} | "
              f"{'yes' if r['reposted'] else ''} |" for r in ever]
    else:
        L += ["None yet."]
    L += ["", f"## Gone and back ({len(back)})", "",
          f"Missing from the results for {RESURFACE_GAP}+ days, then seen again.", ""]
    L += [f"- {name(r)} ({r['entry']['decision']}): {r['first']} to {r['last']}" for r in back] or ["None yet."]
    L += ["", f"## Removed, then listed again ({len(again)})", "",
          "A saved copy was removed from the project (closed, DQ'd or a duplicate), and the same company and title "
          "showed up in search results later: a relisting under a new job ID, or the same posting still up "
          "(a card shows no job ID, so open it to tell).", ""]
    L += [f"- {name(r)} ({r['entry']['decision']}): removed {r['after_removal']}, seen again {r['last']}"
          for r in again] or ["None yet."]
    L += ["", f"## Salary changed between sightings ({len(paid)})", "",
          "The same company and title shown with different pay (or one posting at several levels). "
          "A DQ'd listing back with new terms is also flagged at triage (`triaged.py check`).", ""]
    L += [f"- {name(r)} ({r['entry']['decision']}): " + " / ".join(r["salaries"]) for r in paid] or ["None yet."]
    L += ["", f"## Companies that relist ({len(comps)})", "",
          "Companies with listings that came back or stayed up, or two or more 'Reposted' labels.", ""]
    if comps:
        L += ["| Company | Listings seen | Came back or evergreen | Reposted labels |", "|---|---|---|---|"]
        L += [f"| {c['name']} | {c['listings']} | {c['back']} | {c['reposted']} |" for c in comps[:25]]
    else:
        L += ["None yet."]
    out = P.reports / "repost-watch.md"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text("\n".join(L) + "\n", encoding="utf-8")
    print(f"Repost watch: {len(ever)} evergreen ({len(cur_ever)} among current jobs), {len(back)} gone and back, "
          f"{len(again)} listed again after removal, "
          f"{len(paid)} with changed pay, {len(comps)} companies; history {history} days -> {P.rel(out)}")


def use_data(folder=None):
    """Point the module at a data folder: --data's, or with no folder given the default one (the environment
    setting, else my-data)."""
    global P, ROOT, DATA, OUT
    P = Paths(folder)
    ROOT, DATA, OUT = P.data.parent, P.data, P.triaged


# The default folder serves scripts that import this module (metrics.py and others use key()). A setting that names
# a folder which isn't there is not reported here: this runs on import, before any command line is read, and an
# explicit --data must win over the setting. main() reports it when no --data is given, as does every script through
# its own Paths().
try:
    use_data()
except DataFileError:
    pass


COMMANDS = {"seed": (seed, None), "reposts": (reposts, None), "add": (add, "<run.json>"),
            "check": (check, "<cards.json>"), "keeps": (keeps, "<run.json>"), "match-saved": (match_saved, "<run.json>")}


def main(argv):
    """Run one command. A mistyped command or a missing file name stops with a message and a failing exit code:
    printing the usage and exiting 0 read as success to whoever ran it."""
    argv = list(argv)
    if "-h" in argv or "--help" in argv:
        print(__doc__)
        return
    if "--data" in argv:  # accepted anywhere on the line, like the other scripts
        i = argv.index("--data")
        if i + 1 >= len(argv):
            sys.exit("--data needs a folder after it.")
        use_data(argv[i + 1])
        del argv[i:i + 2]
    elif P is None:
        use_data()  # the environment setting was refused on import: report it now, with no --data to use instead
    names = ", ".join(COMMANDS)
    if not argv:
        sys.exit(f"No command given. Use one of: {names} (python engine/triaged.py --help for details).")
    cmd, rest = argv[0], argv[1:]
    if cmd not in COMMANDS:
        sys.exit(f"Unknown command {cmd!r}. Use one of: {names} (python engine/triaged.py --help for details).")
    fn, arg = COMMANDS[cmd]
    if len(rest) != (1 if arg else 0):
        sys.exit(f"Usage: python engine/triaged.py {cmd}{' ' + arg if arg else ''} [--data <folder>]")
    fn(*rest)


if __name__ == "__main__":
    main(sys.argv[1:])
