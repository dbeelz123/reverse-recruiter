"""Remove a job from the project entirely.

Usage:  python engine/remove_job.py <job_id> [<job_id> ...] --reason "travel 50%" [--data my-data] [--no-tombstone]
                                    [--confirm-connections]

A job with a 1st-degree connection is never removed automatically: the command stops and names the connection, and
removes the job only when rerun with --confirm-connections after the user has said yes.

Deletes:  jobs/<id>.json, its entries in reviews/*.json and ledger.json, and its source PDFs in
          1-inbox/job-pdfs/. A source file anywhere else, or one that now belongs to another job, is left alone
          and listed.
Keeps:    a tombstone in removed.json (job ID, company, title, date, reason, plus the job's application steps and
          interview rounds when it had any, so the outcome funnel and `interviews.py lessons` keep them, and the
          score it had as "last_review", which score_sheet.py lists for jobs that are out) so a later re-save,
          a discovered duplicate or a search-results card (engine/triaged.py) is recognized instead of re-reviewed. Skip with --no-tombstone.
Reports, spec evidence, skills-gap entries and calibration questions that mention the job are cleaned
by the judgment step and the next build_report.py run.
"""
import argparse
import datetime as dt
import json
import math
from pathlib import Path

import re
import sys

from paths import Paths, is_score, latest_reviews, source_files, write_json, read_json


def sittings(iv):
    """Every sitting one interview round records, as (date, debrief): the round as it stands, and each earlier
    sitting of a round held again (interviews.py schedule --reopen)."""
    earlier = iv.get("earlier") if isinstance(iv.get("earlier"), list) else []
    return [(s.get("date"), s.get("debrief")) for s in [iv] + [e for e in earlier if isinstance(e, dict)]]


def keeps(new, old):
    """True when the debrief `new` loses nothing the debrief `old` says: every list item of `old` is in it, and
    every other answer `old` gives has an answer (a later debrief adds to the lists and replaces the rest)."""
    if not old or new == old:
        return True
    if not (isinstance(old, dict) and isinstance(new, dict)):
        return False
    for k, v in old.items():
        n = new.get(k)
        if isinstance(v, list):
            if not (isinstance(n, list) and all(x in n for x in v)):
                return False
        elif v and not n:
            return False
    return True


def same_sitting(kept, mine):
    """True when two (date, debrief) pairs, one kept in the tombstone and one on the record, are clearly one
    sitting and the record's is the same or a newer state of it: the same date, as non-empty text, with a debrief
    that loses nothing the kept one says; or the same debrief, when it says anything. Two sittings with no date
    and different debriefs, or with dates of some other shape, are not: when in doubt they count as two."""
    same_day = isinstance(kept[0], str) and bool(kept[0].strip()) and kept[0] == mine[0]
    return (same_day and keeps(mine[1], kept[1])) or (isinstance(kept[1], dict) and any(kept[1].values())
                                                       and kept[1] == mine[1])


def merged_rounds(kept, mine):
    """The interview rounds a tombstone holds after a further removal: the ones kept from the earlier removal,
    then the ones on the record removed now. A job saved again starts a new record, without the rounds the
    tombstone holds, so the kept ones stay. A kept round goes only when the record clearly holds it too, in the
    same or a newer state (a thank-you marked sent since, a date corrected), so that its debrief is not counted
    twice: an identical entry, or a round with the same number in which every sitting of the kept one is found
    again. Anything else is kept beside the record's rounds, since a debrief shown twice can be seen and put
    right, and one dropped cannot."""
    def held_again(k):
        if k in mine:
            return True
        if not isinstance(k, dict):
            return False
        return any(isinstance(m, dict) and str(m.get("round")) == str(k.get("round"))
                   and all(any(same_sitting(s, t) for t in sittings(m)) for s in sittings(k)) for m in mine)
    return [k for k in (kept if isinstance(kept, list) else []) if not held_again(k)] + mine


def main():
    ap = argparse.ArgumentParser()
    root = Path(__file__).resolve().parent.parent
    ap.add_argument("job_ids", nargs="+")
    ap.add_argument("--reason", required=True)
    ap.add_argument("--data", default=None)
    ap.add_argument("--no-tombstone", action="store_true")
    ap.add_argument("--confirm-connections", action="store_true",
                    help="the user has confirmed removing jobs that have a 1st-degree connection")
    args = ap.parse_args()
    P = Paths(args.data)
    data = P.data

    ledger_p = P.ledger
    # Both are checked up front, so a damaged file stops the removal before anything has changed.
    ledger = read_json(ledger_p, {}, expect=dict)
    tomb_p = P.removed
    tombs = read_json(tomb_p, [], expect=list)

    # Jobs with a 1st-degree connection are never removed automatically: every job in the batch is checked before
    # anything changes, and the connections are named, so the user confirms with them in view.
    for jid in args.job_ids:
        if not re.fullmatch(r"[\w-]+", jid):
            sys.exit(f"Not a job ID: {jid!r}")
    import connections
    import recommendations
    people = connections.load(P)
    recs = recommendations.load(P)
    reviews = latest_reviews(P)
    held = []
    for jid in args.job_ids:
        rec = read_json(P.jobs / f"{jid}.json", {}, expect=dict)
        named = [n for n, _ in connections.people_at(dict(rec, job_id=jid), recs, people)]
        if not named:
            # A connection recorded only as the review's bonus (a referral noted by hand, or a connection whose list
            # wasn't captured): the report shows it as a connection, so it holds the removal as well.
            bonus = (reviews[jid][0] if jid in reviews else rec.get("review") or {}).get("network_bonus")
            if is_score(bonus) and bonus > 0:
                named = [f"the review records a connection bonus (+{bonus:g}) with no name"]
        if not named:
            # No connection recorded for this job, but the posting's own teaser points to one (the connection list
            # wasn't captured, and nobody is tied to the job in connections.json): that holds the removal too.
            named = [f"the posting's teaser says '{t}' (no connection recorded for this job)"
                     for t in connections.teaser_hints(rec)]
        if named:
            held.append(f"{rec.get('company') or jid} - {rec.get('title') or ''} ({jid}): {', '.join(named)}")
    if held and not args.confirm_connections:
        sys.exit("Not removed: these jobs have a 1st-degree connection, which is never removed automatically.\n  "
                 + "\n  ".join(held) + "\nAsk the user; on a yes, rerun with --confirm-connections.")
    for h in held:
        print(f"Removing with the user's confirmation; connection: {h}")
    # Every review file is read once before anything changes (the removal loop rewrites them).
    review_files = {rv: read_json(rv, expect=dict) for rv in sorted(P.reviews.glob("*.json"))}
    # An ID the project has never held is a typo: stopping here keeps a tombstone for a job that doesn't exist out
    # of removed.json, where it would later flag a real job with that ID as "previously removed". A job removed
    # earlier (tombstone, nothing else left) is simply reported as done.
    owned = {v.get("job_id") for v in ledger.values() if isinstance(v, dict)}
    gone = {t.get("job_id") for t in tombs if isinstance(t, dict)}
    unknown = [j for j in args.job_ids if not (P.jobs / f"{j}.json").exists() and j not in reviews
               and j not in owned and j not in gone
               and not any(j in (r.get("jobs") or {}) for r in review_files.values())]
    if unknown:
        sys.exit(f"No such job: {', '.join(unknown)} (no job record, review or ledger entry, and never removed "
                 f"before). Nothing was changed; check the job ID.")

    for jid in args.job_ids:  # every record of the batch is checked before the first job is removed
        source_files(read_json(P.jobs / f"{jid}.json", {}, expect=dict), P.jobs / f"{jid}.json")

    def last_review(rec, jid):
        """The job's score as it stood, kept in the tombstone: removing a job deletes its review, and with it how
        the job had scored, which the score sheet (score_sheet.py) lists for jobs that are out. Taken from the
        record's copy (the report's own numbers, connection level included); for a job removed before any report
        copied its review, from the review file, with the total added up from the review's own figures."""
        copy = rec.get("review") if isinstance(rec.get("review"), dict) else None
        entry = reviews[jid][0] if jid in reviews and isinstance(reviews[jid][0], dict) else None
        r = copy or entry
        if r is None:
            return None
        kept = {k: r[k] for k in ("fit", "total", "tier", "network_bonus", "adjustments", "fit_parts", "dealbreakers",
                                  "pay", "round") if r.get(k) is not None}
        if "total" not in kept and is_score(r.get("fit")):
            adj = [a["points"] for a in r.get("adjustments") or [] if isinstance(a, dict) and is_score(a.get("points"))]
            bonus = r.get("network_bonus") if is_score(r.get("network_bonus")) else 0
            kept.update(total=math.floor(r["fit"] + sum(adj) + bonus + 0.5), total_from="the review file")
        if copy is None and jid in reviews:
            kept.setdefault("round", reviews[jid][1])
        for k in ("workplace", "location", "url"):
            if isinstance(rec.get(k), str) and rec[k]:
                kept[k] = rec[k]
        return kept or None
    for jid in args.job_ids:
        done = []
        rec_p = P.jobs / f"{jid}.json"
        label = jid
        rec = read_json(rec_p, {}, expect=dict)  # a damaged record stops here, before anything has changed
        company, title, pipeline = rec.get("company"), rec.get("title"), rec.get("pipeline")
        interviews = rec.get("interviews") if isinstance(rec.get("interviews"), list) else None
        scored = last_review(rec, jid)
        if rec:
            label = f"{company} - {title} ({jid})"
        # Only files inside the saved-PDF inbox are ever deleted; anything else in source_files is left alone.
        # A file the ledger now ties to another job is that job's: LinkedIn names a PDF after the title and company,
        # so a location twin or a repost saved over this job's file has the same name.
        pdfs, refused, others = [], [], []
        for f in source_files(rec, rec_p):
            owner = (ledger.get(f) or {}).get("job_id") if isinstance(ledger.get(f), dict) else None
            if not P.inside(data / f, P.job_pdfs):
                refused.append(f)
            elif owner and owner != jid:
                others.append(f"{f} (now job {owner})")
            else:
                pdfs.append(f)
        # The tombstone is written first, so an interrupted removal is still recognized and can be rerun.
        today = dt.date.today().isoformat()
        prior = next((t for t in reversed(tombs) if isinstance(t, dict) and t.get("job_id") == jid), None)
        if not args.no_tombstone and prior is None:
            tomb = {"job_id": jid, "removed": today, "reason": args.reason}
            if company:
                tomb.update(company=company, title=title)
            if pipeline:  # keep application history so engine/pipeline.py's outcome funnel still counts it
                tomb["pipeline"] = pipeline
            if interviews:  # and the interview record: `interviews.py lessons` reads debriefs of removed jobs too
                tomb["interviews"] = interviews
            if scored:
                tomb["last_review"] = scored
            tombs.append(tomb)
            write_json(tomb_p, tombs)
        elif not args.no_tombstone and rec:
            # Removed before, saved again and now removed again: the tombstone takes this removal's date, reason
            # and application history (one tombstone per job, so nothing counts it twice), and keeps the earlier
            # removal in "earlier". On the same day with the same reason it may be a rerun of an interrupted
            # removal, so no earlier removal is listed; what the record holds is still merged in, and a rerun
            # with the same record changes nothing.
            before = json.dumps(prior, sort_keys=True)
            if prior.get("reason") != args.reason or prior.get("removed") != today:
                prior.setdefault("earlier", []).append({"removed": prior.get("removed"),
                                                        "reason": prior.get("reason")})
                prior.update(removed=today, reason=args.reason)
            if company:
                prior.update(company=company, title=title)
            if pipeline:
                prior["pipeline"] = pipeline
            if interviews:
                prior["interviews"] = merged_rounds(prior.get("interviews"), interviews)
            if scored:  # the score of the save now being removed; an earlier removal's is kept when this has none
                prior["last_review"] = scored
            if json.dumps(prior, sort_keys=True) != before:
                write_json(tomb_p, tombs)
                done.append("tombstone updated (removed before)")
        if not rec and prior is not None and jid not in owned and jid not in reviews:
            print(f"{jid}: already removed ({prior.get('removed')}: {prior.get('reason')})")
            continue
        for rv in review_files:
            r = read_json(rv, expect=dict)
            if jid in r.get("jobs", {}):
                del r["jobs"][jid]
                write_json(rv, r)
                done.append(f"review {rv.name}")
        for key in [k for k, v in ledger.items() if isinstance(v, dict) and v.get("job_id") == jid]:
            del ledger[key]
            done.append(f"ledger entry {key}")
        write_json(ledger_p, ledger)
        locked = []
        for f in pdfs:
            if (data / f).exists():
                try:
                    (data / f).unlink()
                    done.append(f"deleted {f}")
                except OSError as e:  # e.g. open in a PDF viewer (Windows won't delete an open file)
                    locked.append(f"{f} ({e.strerror or e})")
        if locked:
            # The job record is kept, so rerunning finds the remaining PDFs; the tombstone is already in place.
            print(f"{label}: " + ", ".join(done))
            sys.exit(f"Could not delete: {'; '.join(locked)}. Close the file (e.g. in a PDF viewer) and rerun the "
                     f"same command to finish the removal.")
        if rec_p.exists():
            rec_p.unlink()
            done.append("deleted job record")
        for f in refused:
            done.append(f"LEFT ALONE (outside {P.rel(P.job_pdfs)}): {f}")
        for f in others:
            done.append(f"LEFT ALONE (belongs to another job): {f}")
        print(f"{label}: " + (", ".join(done) or "nothing found"))


if __name__ == "__main__":
    main()
