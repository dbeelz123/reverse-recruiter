"""Interview loop and follow-up timers: what happened in each interview, what's owed afterwards, what to learn.

Usage:
  python engine/interviews.py schedule <job> --round R --date YYYY-MM-DD [--with "..."] [--format "..."] [--reopen]
                                      # --reopen: the job is marked passed, rejected, withdrawn or closed, or the
                                      # round was already debriefed
  python engine/interviews.py debrief <job> --round R --file debrief.json      # after the interview
  python engine/interviews.py sent <job> --round R [--date YYYY-MM-DD]          # one thank-you sent: run once per
                                      # sitting, oldest first; refused once the latest sitting's note is marked
  python engine/interviews.py sent <job> --round R --correct [--date YYYY-MM-DD] [--sitting YYYY-MM-DD|N]
  python engine/interviews.py sent <job> --round R --unmark [--sitting YYYY-MM-DD|N]
                                      # replace (--correct) or take back (--unmark) a recorded sent date: the
                                      # latest sitting's, or that of the sitting named by its date or its
                                      # position (1 = the first held)
  python engine/interviews.py due [--soon N]                                    # everything owed now (or within N days)
  python engine/interviews.py lessons                                           # lessons and questions across interviews

<job> is a job ID, a kit folder name, or a word that matches one company (same as pipeline.py).

Where it lives: an "interviews" list on the job record (6-system/jobs/<id>.json), one entry per round:
  {"round", "date" (None if unknown), "with", "format", "status": scheduled|done|cancelled,
   "debrief": {"how", "asked": [...], "landed": [...], "missed": [...], "signals", "next", "lessons": [...],
               "thank_you_to": [...]},
   "thank_you": {"to": [...], "due", "sent"},
   "earlier": [{"date", "with", "format", "debrief", "thank_you"}]}   only for a round held again (schedule
   --reopen on a debriefed round): each earlier sitting, kept apart so the new one starts clean
The debrief file is a JSON object with any of the debrief keys; Claude writes it in the session scratchpad from
the candidate's answers (engine/prompts/interview-loop.md) and this script merges it. The kit's log.md stays the human record.

Follow-up timers (calendar days, counted from the last thing that happened on the job):
  thank-you note   due the day after an interview, until marked sent
  after applying   FOLLOW_APPLIED days with no response -> a polite follow-up (or a nudge to the connection)
  after outreach   FOLLOW_OUTREACH days with no reply from the connection -> one follow-up message
  after interview  FOLLOW_INTERVIEW days with no news -> check in with the recruiter or hiring manager
"""
import argparse
import collections
import datetime as dt
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from paths import TERMINAL, Paths, iso_date, past_date, read_json, write_json, tombstones  # noqa: E402

FOLLOW_APPLIED = 7
FOLLOW_OUTREACH = 5
FOLLOW_INTERVIEW = 5
DEBRIEF_KEYS = ("how", "asked", "landed", "missed", "signals", "next", "lessons", "thank_you_to")
DEBRIEF_LISTS = ("asked", "landed", "missed", "lessons", "thank_you_to")  # always lists of text


def load(p, default=None):
    return read_json(Path(p), default)


def save(P, job):
    write_json((P.jobs / f"{job['job_id']}.json"), job, indent=2)


def day(s):
    try:
        return dt.date.fromisoformat(s) if s else None
    except (TypeError, ValueError):  # "unknown" or a hand-edited value: treat as no date
        return None


def rounds_of(job):
    """The interview rounds on a job record or tombstone: the objects in its "interviews" list. A hand-edited item
    of another shape (text, a number, null) is skipped by every reader and left where it is; an "interviews"
    that is not a list counts as none."""
    ivs = job.get("interviews")
    return [iv for iv in ivs if isinstance(iv, dict)] if isinstance(ivs, list) else []


def numbered(iv):
    """True when a round carries a number: anything but a missing one, null, true/false or blank text. Only such
    a round can be picked with --round: one without is not the round "None" or "False"."""
    r = iv.get("round")
    return not (r is None or isinstance(r, bool) or not str(r).strip())


def num(iv):
    """A round's number for a message: "?" when the record has none."""
    return iv["round"] if numbered(iv) else "?"


def texts(v):
    """The text items of a debrief or thank-you answer: a list's text items, or one text as a list of one. A
    hand-edited value of another shape (a number, null, objects in the list) has nothing to print."""
    v = [v] if isinstance(v, str) else v if isinstance(v, list) else []
    return [x for x in v if isinstance(x, str) and x.strip()]


def no_number_note(job):
    """What to say when the record holds rounds with no number: no command can pick them."""
    n = sum(1 for iv in rounds_of(job) if not numbered(iv))
    return (f"{n} round(s) on the job record ({job.get('job_id')}.json) have no number and can't be picked with "
            f"--round: give each a \"round\" by hand.") if n else ""


def find_round(job, rnd, create=False):
    if job.get("interviews") is not None and not isinstance(job["interviews"], list):
        # Nothing is written over it: what it holds may be the user's only record of a round.
        sys.exit(f"{short(job)}: \"interviews\" on the job record ({job.get('job_id')}.json) is not a list of "
                 f"rounds. Put it right by hand first; nothing was changed.")
    note = no_number_note(job)
    if not str(rnd).strip():  # never a round of its own, and never one of the rounds with no number
        sys.exit(f"{short(job)}: --round is blank: give the round's number. Nothing was changed."
                 + (f" {note}" if note else ""))
    # A round with no number is not round "None": it is never the one typed.
    found = next((iv for iv in rounds_of(job) if numbered(iv) and str(iv["round"]) == str(rnd)), None)
    if found is not None:
        return found
    if not create:
        sys.exit(f"No round {rnd} recorded for {job['company']}; schedule it first." + (f" {note}" if note else ""))
    if note:  # schedule and debrief are about to add a round: the user may have meant one of those
        print(f"Note: {note}")
    iv = {"round": str(rnd), "date": None, "status": "scheduled"}
    job.setdefault("interviews", [])
    if job["interviews"] is None:
        job["interviews"] = []
    job["interviews"].append(iv)
    return iv


def earlier_sittings(iv):
    """The earlier sittings of a round held again, as a list of objects; a hand-edited value of another shape
    (a number, text, odd items in the list) counts as none."""
    e = iv.get("earlier")
    return [x for x in e if isinstance(x, dict)] if isinstance(e, list) else []


def short(job):
    return f"{(job.get('company') or '').split(' (')[0]}: {job.get('title')}"


# ---- what's owed --------------------------------------------------------------------------------------------------

def due_items(job, today, soon=0):
    """[(due_date, text)] owed on this job by today + soon days. Empty for closed-out jobs."""
    pl = job.get("pipeline") or {}
    if pl.get("status") in TERMINAL or pl.get("status") == "offer":
        return []
    horizon = today + dt.timedelta(days=soon)
    out = []
    ivs = rounds_of(job)
    for iv in ivs:
        d = day(iv.get("date"))
        if iv.get("status") == "scheduled" and d:
            if d < today:
                out.append((d, f"Debrief round {num(iv)} ({d}): tell me how it went"))
            elif d <= horizon:
                out.append((d, f"Round {num(iv)} on {d}" + (f" with {iv['with']}" if iv.get("with") else "")
                               + ": run the staleness gate and the primer check"))
        # A thank-you is owed for every sitting that took place: the round as it stands once debriefed, and each
        # earlier sitting of a round held again (schedule --reopen), which was debriefed by definition.
        owed = [e.get("thank_you") for e in earlier_sittings(iv)]
        owed += [iv.get("thank_you")] if iv.get("status") == "done" else []
        for ty in owed:
            ty = ty if isinstance(ty, dict) else {}
            # day() is None for an unreadable hand-edited due date: skipped here rather than crashing the comparison.
            if day(ty.get("due")) and not ty.get("sent") and day(ty["due"]) <= horizon:
                to = ", ".join(texts(ty.get("to"))) or "the panel"
                out.append((day(ty["due"]),
                            f"Send the round {num(iv)} thank-you to {to} (draft in the kit folder)"))
    # Timers run from the most recent dated event or interview on the job.
    # Steps on the same day keep the order they were recorded in (as pipeline.last_event does): the position breaks
    # the tie, not the stage's name, so "outreach, then applied" on one day runs the timer from applying. A finished
    # interview on that day comes after the pipeline's steps.
    events = [(day(e.get("date")), n, e.get("stage")) for n, e in enumerate(pl.get("events", []))]
    events += [(day(iv.get("date")), len(events) + n, "interview-done")
               for n, iv in enumerate(ivs) if iv.get("status") == "done"]
    events = [e for e in events if e[0]]  # undated or unreadable dates can't start a timer
    # A round still marked scheduled (upcoming, undated, or past and awaiting its debrief) means the ball isn't in
    # the employer's court yet, so no "no news" timer runs; the debrief reminder above covers a past round.
    upcoming = any(iv.get("status") == "scheduled" for iv in ivs)
    if events and not upcoming:
        last_date, _, last_stage = max(events, key=lambda e: e[:2])
        # Suggest a nudge from a connection only when the job has a 1st-degree one, and name them.
        names = [c.get("name") for c in job.get("connections_1st") or [] if isinstance(c, dict) and c.get("name")]
        nudge = f" or ask {' or '.join(names)} for a nudge" if names else ""
        rule = {"applied": (FOLLOW_APPLIED, f"no response since applying: send a short follow-up{nudge}"),
                "outreach": (FOLLOW_OUTREACH, "no reply from your connection: one friendly follow-up"),
                "interview-done": (FOLLOW_INTERVIEW, "no news since the interview: check in with the recruiter or "
                                                     "hiring manager"),
                "interview": (FOLLOW_INTERVIEW, "no news since the interview: check in with the recruiter or "
                                                "hiring manager")}.get(last_stage)
        if rule:
            when = last_date + dt.timedelta(days=rule[0])
            if when <= horizon:
                out.append((when, f"{rule[1]} (last step {last_stage.replace('-done', '')} {last_date})"))
    return sorted(out)


def due_table(P, today, soon=0):
    """Rows for the apply queue's Due section: (date, job, text)."""
    rows = []
    for f in sorted(P.jobs.glob("*.json")):
        j = load(f)
        for d, text in due_items(j, today, soon):
            rows.append((d, j, text))
    return sorted(rows, key=lambda r: r[0])


# ---- commands -----------------------------------------------------------------------------------------------------

def schedule(P, job, a):
    was = (job.get("pipeline") or {}).get("status")
    if was in TERMINAL and not a.reopen:  # checked before anything changes: a closed-out job is never revived quietly
        sys.exit(f"{short(job)} is marked '{was}'. If the employer has come back to you, rerun with --reopen to "
                 f"schedule the interview and reopen it; otherwise check the job ID.")
    held = next((iv for iv in rounds_of(job) if numbered(iv) and str(iv["round"]) == str(a.round)
                 and iv.get("status") == "done"), None)
    if held and not a.reopen:  # a debriefed round is never quietly reset to "scheduled" (due would ask again)
        sys.exit(f"{short(job)}: round {a.round} already took place ({held.get('date') or 'date unknown'}) and was "
                 f"debriefed. For a new round, use the next round number; to redo this one, rerun with --reopen.")
    iv = find_round(job, a.round, create=True)
    kept = ""
    if held:
        # The round is held again (--reopen). What was recorded for the first sitting is the user's own account of
        # an interview that took place, so it is kept, apart, under "earlier"; left on the round it would mix into
        # the new sitting's debrief, and its sent thank-you would pass for the new one's.
        first = {k: iv.pop(k) for k in ("date", "with", "format", "debrief", "thank_you") if k in iv}
        iv["earlier"] = earlier_sittings(iv) + [first]
        iv["date"] = None
        kept = (f"; the sitting of {first.get('date') or 'an unknown date'} and its debrief are kept under "
                f"\"earlier\" on the round")
    date = None if a.date == "unknown" else a.date
    iv.update({k: v for k, v in (("date", date), ("with", a.with_), ("format", a.format)) if v})
    if a.date == "unknown":  # said outright (a postponed round): the old date goes, so `due` stops asking
        iv["date"] = None
    iv["status"] = "scheduled"
    pl = job.setdefault("pipeline", {"events": []})
    if pl.get("status") not in ("interview", "offer"):
        note = f"Round {a.round} scheduled for {date or 'a date to confirm'}"
        if was in TERMINAL:
            note += f" (reopened; was {was})"
        pl.setdefault("events", []).append({"date": dt.date.today().isoformat(), "stage": "interview", "note": note})
        pl["status"] = "interview"
        pl.pop("next", None)
    pl["stage"] = f"round {a.round} on {iv['date']}" if iv.get("date") else f"round {a.round}"
    pl["updated"] = dt.date.today().isoformat()
    save(P, job)
    print(f"{short(job)}: round {a.round} scheduled ({iv.get('date') or 'date unknown'}){kept}")


def debrief(P, job, a):
    # Everything is checked before the round is touched.
    if a.date == "unknown":  # iso_date lets it through for `schedule`; a debrief records the day it was held
        sys.exit(f"{short(job)}: --date unknown is not a day the round was held: give the date (YYYY-MM-DD), or "
                 f"leave --date out. Nothing was changed.")
    data = read_json(Path(a.file), expect=dict)
    unknown = set(data) - set(DEBRIEF_KEYS)
    if unknown:
        sys.exit(f"Unknown debrief keys: {', '.join(sorted(unknown))}. Use: {', '.join(DEBRIEF_KEYS)}")
    for k in DEBRIEF_LISTS:
        v = data.get(k)
        if isinstance(v, str):  # one item written as text: a list of one (iterating it gave single letters)
            data[k] = [v] if v.strip() else []
        elif v is not None and not (isinstance(v, list) and all(isinstance(x, str) for x in v)):
            sys.exit(f"{Path(a.file).name}: '{k}' must be a list of text items.")
    # A round debriefed without having been scheduled is recorded here the way `schedule` would have: the
    # application moves to the interview stage (unless it is already there, or closed out), so the queue, the
    # funnel and the follow-up timers see the interview instead of "applied, no response".
    planned = any(numbered(x) and str(x["round"]) == str(a.round) for x in rounds_of(job))
    iv = find_round(job, a.round, create=True)
    if iv.get("debrief") is not None and not isinstance(iv["debrief"], dict):
        # Text or a list written there by hand may be the user's only note of the round: never written over.
        sys.exit(f"{short(job)}: round {a.round}'s \"debrief\" on the job record ({job.get('job_id')}.json) is not "
                 f"a set of answers ({str(iv['debrief'])[:40]!r}). Put it right by hand first (move the text to "
                 f"\"how\", say). Nothing was changed.")
    if not planned:
        pl = job.setdefault("pipeline", {"events": []})
        if pl.get("status") not in ("interview", "offer") + tuple(TERMINAL):
            pl.setdefault("events", []).append({"date": a.date or dt.date.today().isoformat(), "stage": "interview",
                                                "note": f"Round {a.round} held (recorded at its debrief)"})
            pl["status"] = "interview"
            pl.pop("next", None)
    if a.date and iv.get("date") and a.date != iv["date"]:
        print(f"Round {a.round} was scheduled for {iv['date']}; recorded as held on {a.date}.")
        iv["date"] = a.date
    db = iv.setdefault("debrief", {})
    for k, v in data.items():
        if isinstance(v, list):
            # What the record holds stays as it is, whatever its shape (one text, a number, an object, repeats):
            # the file's items are added after it, each once, unless the record holds it already. Items are
            # compared as written (their JSON text), so 1, true and "1" are three items.
            had = db.get(k)
            had = had if isinstance(had, list) else [] if had is None or had == "" else [had]
            seen = {json.dumps(x, sort_keys=True) for x in had}
            db[k] = had + [x for x in v if not (json.dumps(x) in seen or seen.add(json.dumps(x)))]
        else:
            db[k] = v
    iv["status"] = "done"
    if not iv.get("date"):
        iv["date"] = a.date
    to = data.get("thank_you_to")
    notes = []
    if to is not None:
        old = iv.get("thank_you") if isinstance(iv.get("thank_you"), dict) else {}  # hand-edited into text: none
        when = day(iv["date"]) or dt.date.today()
        # A repeated debrief keeps the due date already set (with no interview date, today would restart the timer).
        due = old.get("due") if day(old.get("due")) else (when + dt.timedelta(days=1)).isoformat()
        # Everyone the round's debrief names, so a second debrief that adds a name doesn't drop the first.
        iv["thank_you"] = {"to": db.get("thank_you_to", to), "due": due, "sent": old.get("sent")}
        # Said when a repeated debrief changes who the note goes to: it can add a name, never correct or remove
        # one, and a name added after the note was marked as sent would otherwise ride on that mark unseen.
        before_names = texts(old.get("to"))
        added = [x for x in texts(to) if x not in before_names]
        if before_names and added:
            notes.append(f"Round {a.round}'s thank-you now goes to {', '.join(texts(iv['thank_you']['to']))}: a "
                         f"debrief adds names and never takes one out. To correct or remove a name, edit "
                         f"\"thank_you\" and \"debrief\" on the job record ({job.get('job_id')}.json) by hand.")
        if before_names and added and old.get("sent"):  # not a note marked before its first debrief
            notes.append(f"Note: that thank-you is already marked as sent ({old['sent']}), and "
                         f"{', '.join(added)} came after it. If a note to them is still to send, run `sent "
                         f"--round {a.round} --unmark`, and `sent` again once it has gone.")
    pl = job.setdefault("pipeline", {"events": []})
    pl["stage"] = (f"round {a.round} done" + (f" {iv['date']}" if iv.get("date") else "")
                   + (f"; next: {data['next']}" if data.get("next") else ""))
    pl["updated"] = dt.date.today().isoformat()
    save(P, job)
    print(f"{short(job)}: round {a.round} debriefed ({len(texts(db.get('asked')))} questions, "
          f"{len(texts(db.get('lessons')))} lessons)" + (f"; thank-you due {iv['thank_you']['due']}" if to else ""))
    for line in notes:
        print(line)


def sent(P, job, a):
    iv = find_round(job, a.round)
    # A thank-you reported as sent goes to the sitting that has owed one longest: each earlier sitting of a round
    # held again (schedule --reopen), oldest first, then the round as it stands once it is debriefed. So every
    # sitting can be marked, in the order the notes fell due, by running `sent` once per note.
    owing = [e for e in earlier_sittings(iv) if isinstance(e.get("thank_you"), dict)
             and not e["thank_you"].get("sent")]
    if iv.get("status") == "done" and isinstance(iv.get("thank_you"), dict) and not iv["thank_you"].get("sent"):
        owing.append(iv)
    # The date already recorded for the round as it stands, if any: once every note is marked, one more `sent` must
    # not replace it without a word.
    marked = lambda s: s["thank_you"].get("sent") if isinstance(s.get("thank_you"), dict) else None
    recorded = marked(iv)
    every = earlier_sittings(iv) + [iv]  # in the order held; --sitting N counts from 1

    def of(s):
        if s.get("date"):
            return f"the sitting of {s['date']}"
        n = next(i for i, x in enumerate(every, 1) if x is s)
        return f"sitting {n} (no date recorded)" if len(every) > 1 else "the sitting of an unknown date"
    listed = (f"Its sittings: {', '.join(f'{n}: ' + str(s.get('date') or 'no date') for n, s in enumerate(every, 1))} "
              f"(--sitting 1 is the first held).")
    if a.date == "unknown":  # iso_date lets it through for `schedule`; a note was sent on a day or not at all
        sys.exit(f"{short(job)}: --date unknown is not a day a note was sent: give the date (YYYY-MM-DD), or leave "
                 f"--date out for today. Nothing was changed.")
    if a.unmark and a.date:
        sys.exit(f"{short(job)}: --unmark takes no --date: it takes back the recorded sent date, it doesn't set "
                 f"one. Nothing was changed.")
    a.date = a.date or dt.date.today().isoformat()
    target = iv  # --correct and --unmark act on the round as it stands, unless --sitting names another sitting
    if a.sitting is not None:
        if not (a.correct or a.unmark):
            sys.exit(f"{short(job)}: --sitting goes with --correct or --unmark. A plain `sent` marks the sitting "
                     f"that has owed a thank-you longest. Nothing was changed.")
        if isinstance(a.sitting, int):  # by position, for sittings with no date or with the same one
            if not 1 <= a.sitting <= len(every):
                sys.exit(f"{short(job)}: round {a.round} has no sitting {a.sitting}. {listed} Nothing was changed.")
            target = every[a.sitting - 1]
        else:
            named = [s for s in every if s.get("date") == a.sitting]
            if len(named) != 1:
                sys.exit(f"{short(job)}: round {a.round} has {'more than one' if named else 'no'} sitting dated "
                         f"{a.sitting}. {listed} Nothing was changed.")
            target = named[0]
    if a.correct or a.unmark:
        # Asked for outright: replace, or take back, a recorded sent date. Never a way to mark a note.
        word, was = ("correct" if a.correct else "unmark"), marked(target)
        unclear = bool(a.correct and a.sitting is None and owing)  # a plain `sent` would go to another sitting
        if unclear or not was:
            sys.exit(f"{short(job)}: round {a.round} has nothing to {word}: "
                     + (f"the thank-you for {of(owing[0])} is not marked as sent yet. Run `sent` without --correct "
                        f"to mark it, or name the sitting to correct with --sitting. {listed}" if unclear
                        else f"no sent date is recorded for {of(target)}.") + " Nothing was changed.")
        if a.correct:
            target["thank_you"]["sent"] = a.date
            done = f"sent date corrected from {was} to {a.date} (for {of(target)})"
        else:
            target["thank_you"]["sent"] = None
            if not any(target["thank_you"].values()):  # a mark made before the debrief: back to how it was
                del target["thank_you"]
            # Said as it is: whether `due` lists the note again depends on the job (not when it is closed out).
            done = (f"mark removed (it was {was}, for {of(target)}); "
                    + ("the note counts as not sent" if "thank_you" in target
                       else "no thank-you is recorded for it now"
                       + (": the round's debrief sets one when it names who to thank" if target is iv else "")))
        save(P, job)
        print(f"{short(job)}: round {a.round} thank-you {done}")
        return
    if owing:
        owing[0]["thank_you"]["sent"] = a.date
        which = of(owing[0])
    elif recorded:
        sys.exit(f"{short(job)}: round {a.round} owes no thank-you: the one for {of(iv)} is already marked as "
                 f"sent ({recorded})" + (", and no earlier sitting owes one" if earlier_sittings(iv) else "")
                 + f". Nothing was changed. If {recorded} is the wrong date, rerun with --correct; if that note "
                 f"was not sent, with --unmark; otherwise check the round number.")
    else:
        # Nothing recorded as owed and nothing marked: the note went out before the debrief was recorded, or no
        # recipients were given. That only makes sense for a sitting that has taken place: marking one still to
        # come would make its thank-you read as sent before the interview, and the debrief keeps the mark.
        held = day(iv.get("date"))
        if iv.get("status") == "scheduled" and not (held and held <= dt.date.today()):
            sys.exit(f"{short(job)}: round {a.round} is scheduled for {iv.get('date') or 'a date to confirm'} "
                     f"and no earlier sitting owes a thank-you, so there is nothing to mark as sent. Record the "
                     f"debrief first, or check the round number.")
        if not isinstance(iv.get("thank_you"), dict):  # missing, or hand-edited into text: start a proper one
            iv["thank_you"] = {}
        iv["thank_you"]["sent"] = a.date
        # Said outright, so a mark that went to a sitting the user didn't mean is seen at once.
        which = of(iv) + (", not debriefed yet: its debrief will keep this mark; --unmark takes it back"
                          if iv.get("status") == "scheduled" else "")
    save(P, job)
    print(f"{short(job)}: round {a.round} thank-you sent {a.date} (for {which})")


def due(P, today, soon):
    rows = due_table(P, today, soon)
    if not rows:
        print("Nothing due." if not soon else f"Nothing due in the next {soon} days.")
    for d, j, text in rows:
        late = (today - d).days
        tag = "today" if late == 0 else (f"{late}d overdue" if late > 0 else f"in {-late}d")
        print(f"- [{tag}] {short(j)}: {text}")


def lessons(P):
    jobs = [load(f) for f in sorted(P.jobs.glob("*.json"))] + [t for t in tombstones(P.removed) if t.get("interviews")]
    # A round held more than once (schedule --reopen) keeps each earlier sitting under "earlier": those debriefs
    # count here like any other, in the order the sittings took place.
    rounds = []
    for j in jobs:
        for iv in rounds_of(j):
            sittings = [dict(e, round=iv.get("round")) for e in earlier_sittings(iv)]
            # A debrief hand-edited into text has no lists to read: skipped, like any other odd shape.
            rounds += [(j, s) for s in sittings + [iv] if isinstance(s.get("debrief"), dict) and s["debrief"]]
    if not rounds:
        print("No debriefs yet.")
        return
    print(f"# Interview lessons ({len(rounds)} debriefed rounds)\n")
    for j, iv in rounds:
        db = iv["debrief"]
        print(f"## {short(j)}: round {num(iv)} ({iv.get('date') or 'date ?'})")
        for k, label in (("how", "How it went"), ("signals", "Signals")):
            # One text; a list written there by hand reads as its text items, and is left out when it has none.
            said = "; ".join(texts(db[k])) if isinstance(db.get(k), list) else db.get(k)
            if said:
                print(f"- {label}: {said}")
        for k, label in (("landed", "Landed"), ("missed", "Missed"), ("lessons", "Lesson")):
            for x in texts(db.get(k)):
                print(f"- {label}: {x}")
        print()
    asked = collections.Counter(re.sub(r"\s+", " ", q.strip().lower()) for _, iv in rounds
                                for q in texts(iv["debrief"].get("asked")))
    print("## Questions asked (most frequent first)")
    for q, n in asked.most_common():
        print(f"- {n}x {q}")


def sitting_ref(s):
    """argparse type for --sitting: a position (1, 2, ...) as a number, or a YYYY-MM-DD date as text."""
    if s.isascii() and s.isdigit():
        return int(s)
    try:
        if s == "unknown":
            raise argparse.ArgumentTypeError("")
        return iso_date(s)
    except argparse.ArgumentTypeError:
        raise argparse.ArgumentTypeError(f"{s!r} is neither a date (YYYY-MM-DD) nor a position (1 = the first "
                                         f"sitting held, 2 = the next)") from None


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--data", default=None)
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("schedule")
    s.add_argument("job")
    s.add_argument("--round", required=True)
    s.add_argument("--date", type=iso_date, help="YYYY-MM-DD; leave out if unknown")
    s.add_argument("--with", dest="with_", help="who is on the panel")
    s.add_argument("--format", help="e.g. Teams video, phone, on site")
    s.add_argument("--reopen", action="store_true",
                   help="schedule on a job marked passed, rejected, withdrawn or closed, and reopen it; or "
                        "schedule a round number that was already debriefed")
    d = sub.add_parser("debrief")
    d.add_argument("job")
    d.add_argument("--round", required=True)
    d.add_argument("--file", required=True,
                   help="debrief JSON (write it in the session scratchpad). A repeated debrief adds to the lists "
                        "(questions, lessons, who to thank) and never takes an item out: correct or remove one "
                        "by hand in the job record")
    d.add_argument("--date", type=past_date, default=None,
                   help="the day the round was held, if none is recorded or it moved (today or earlier)")
    t = sub.add_parser("sent")
    t.add_argument("job")
    t.add_argument("--round", required=True)
    t.add_argument("--date", type=past_date, default=None,
                   help="the day the note was sent (default: today; never a day still to come)")
    fix = t.add_mutually_exclusive_group()
    fix.add_argument("--correct", action="store_true",
                     help="replace the sent date already recorded for the round's latest sitting, or the one "
                          "named with --sitting (without it, `sent` marks one note that is still owed and "
                          "never changes a recorded date)")
    fix.add_argument("--unmark", action="store_true",
                     help="take back the sent date recorded for the round's latest sitting, or the one "
                          "named with --sitting (a note marked by mistake): it counts as not sent")
    t.add_argument("--sitting", type=sitting_ref, metavar="YYYY-MM-DD|N",
                   help="with --correct or --unmark, for a round held more than once: the sitting meant instead "
                        "of the latest, by its date or by its position (1 = the first held), which also works "
                        "for sittings with no date or with the same one")
    u = sub.add_parser("due")
    u.add_argument("--soon", type=int, default=0, help="also list what falls due in the next N days")
    sub.add_parser("lessons")
    a = ap.parse_args()
    P = Paths(a.data)
    today = dt.date.today()
    if a.cmd == "due":
        return due(P, today, a.soon)
    if a.cmd == "lessons":
        return lessons(P)
    from pipeline import kits, resolve  # imported here: pipeline.py imports this module for the apply queue
    jobs = {f.stem: load(f) for f in P.jobs.glob("*.json")}
    job = jobs[resolve(jobs, kits(P), a.job)]
    {"schedule": schedule, "debrief": debrief, "sent": sent}[a.cmd](P, job, a)


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    main()
