"""Score sheet: how each job's score is made up, as a spreadsheet. Made on request, never by default.

Usage:  python engine/score_sheet.py --round N [--data my-data]
Reads   6-system/jobs/*.json (the review copies build_report.py wrote), 6-system/reviews/round-*.json,
        5-criteria/spec.json, 6-system/removed.json, 6-system/metrics.json, 6-system/search-runs/*.json
Writes  2-reports/<date>-round-NN-scores.xlsx (an earlier round's sheet moves to 2-reports/archive/)

Run it after build_report.py for the same round: the sheet shows the report's own numbers, part by part, and stops
if a review changed since the report copied it.

The workbook has three sheets:
  Scores      one row per saved job: company, job, workplace, location, pay, total, tier and fit; then what moved
              the fit, when the review records it ('fit_parts': a start value, requirements match, level and scope,
              each positive and negative from the criteria, gaps); then what each scoring rule added to the fit
              (domain, travel, the connection bonus, each scored negative); then the reasons a job is out
              (blocklist entry, dealbreaker, other reason). A first heading row names each group of columns. Fit
              and Total carry no sign; points added show a plus (+6), points taken away a minus (-4). Highest
              total first; a titled row separates the jobs that are out, sorted the same way (no score last). A
              job removed during the round is listed there with the score remove_job.py kept for it.
  Triage DQs  the round's search cards that were ruled out at triage, from the card alone: never read in full, so
              never scored. Each with its reason, and the blocklist entry when that was it.
  Key         what each column means and what each rule is worth.

Which column an adjustment goes to: its own "rule" when the review gives one; otherwise by its wording (domain,
travel, then the spec negative it shares the most words with); anything else is shown, with its wording, under
"Other adjustments", so the parts always add up to the total.

The file is written with the standard library (an .xlsx is a zip of XML files): no spreadsheet package is needed.
It opens in Excel, LibreOffice and Google Sheets.
"""
import argparse
import math
import os
import re
import sys
import zipfile
from pathlib import Path
from xml.sax.saxutils import escape

sys.path.insert(0, str(Path(__file__).resolve().parent))
from paths import (YMD, DataFileError, Paths, blocked_by, blocklist, case_by_case, latest_reviews,  # noqa: E402
                   read_job, read_json, read_run, round_number, to_date, tombstones)

RANKED = ("A", "B", "C", "D")
FIXED = ["Company", "Job", "Workplace", "Location", "Pay", "Total", "Tier", "Fit"]
DOMAIN, TRAVEL, CONNECTION, OTHER, OTHER_WHAT = "Domain", "Travel", "Connection", "Other adjustments", "Other (what)"
START, REQS, LEVEL = "Start", "Requirements match", "Level and scope"
GAPS, GAPS_WHAT, FIT_OTHER, FIT_OTHER_WHAT = "Gaps", "Gaps (what)", "Other fit parts", "Other fit parts (what)"
DQ = ["Blocklist", "Dealbreaker", "Other reason out"]
NOTES = "Notes"
# Words too common in rule wording to tell one rule from another.
STOP = {"required", "requires", "require", "with", "that", "this", "from", "role", "roles", "experience", "years",
        "company", "companies", "work", "where", "when", "never", "more", "than", "about", "rule", "rules", "itself"}

# styles (indexes into cellXfs in STYLES)
PLAIN, HEAD, BAND, WRAP, NUM, NUM_BOLD, PTS_MINUS, LINK, KEY_HEAD, PTS_PLUS, PTS_MINUS_DEC, PTS_PLUS_DEC = range(12)


# ---------------------------------------------------------------------------------------------- the .xlsx file

def col_letter(i):
    s = ""
    i += 1
    while i:
        i, r = divmod(i - 1, 26)
        s = chr(65 + r) + s
    return s


def clean(text):
    """Text safe for an XML cell: control characters (which XML 1.0 can't hold) are dropped."""
    return escape(re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", "", str(text)))


def cell_xml(ref, cell):
    value, style = cell if isinstance(cell, tuple) else (cell, PLAIN)
    if isinstance(value, dict):  # {"link": url, "text": shown}: a formula, so it works without a relationships file
        text = str(value["text"])
        quoted = lambda s: '"' + str(s).replace('"', '""') + '"'
        if len(str(value["link"])) > 255:  # Excel's limit for a text inside a formula: the title alone then
            return f'<c r="{ref}" s="{PLAIN}" t="inlineStr"><is><t xml:space="preserve">{clean(text)}</t></is></c>'
        formula = f"HYPERLINK({quoted(value['link'])},{quoted(text[:255])})"
        return f'<c r="{ref}" s="{LINK}" t="str"><f>{clean(formula)}</f><v>{clean(text[:255])}</v></c>'
    if value is None or value == "":
        return f'<c r="{ref}" s="{style}"/>' if style != PLAIN else ""
    if isinstance(value, bool):
        value = str(value)
    if isinstance(value, (int, float)) and math.isfinite(value):
        shown = int(value) if float(value).is_integer() else round(value, 2)
        return f'<c r="{ref}" s="{style}"><v>{shown}</v></c>'
    return f'<c r="{ref}" s="{style}" t="inlineStr"><is><t xml:space="preserve">{clean(value)}</t></is></c>'


def sheet_xml(rows, widths, freeze=None, merges=()):
    out = ['<?xml version="1.0" encoding="UTF-8" standalone="yes"?>',
           '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">']
    if freeze:
        cols, rws = freeze
        top_left = f"{col_letter(cols)}{rws + 1}"
        out.append(f'<sheetViews><sheetView workbookViewId="0"><pane xSplit="{cols}" ySplit="{rws}" '
                   f'topLeftCell="{top_left}" activePane="bottomRight" state="frozen"/></sheetView></sheetViews>')
    out.append("<cols>" + "".join(f'<col min="{i + 1}" max="{i + 1}" width="{w}" customWidth="1"/>'
                                  for i, w in enumerate(widths)) + "</cols>")
    out.append("<sheetData>")
    for r, row in enumerate(rows, 1):
        cells = "".join(cell_xml(f"{col_letter(c)}{r}", cell) for c, cell in enumerate(row))
        out.append(f'<row r="{r}">{cells}</row>')
    out.append("</sheetData>")
    if merges:
        out.append(f'<mergeCells count="{len(merges)}">' + "".join(f'<mergeCell ref="{m}"/>' for m in merges)
                   + "</mergeCells>")
    out.append("</worksheet>")
    return "".join(out)


STYLES = (
    '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
    '<styleSheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
    # Points a rule adds or takes away: shown with their sign (+6, -4), still numbers, so they can be summed.
    '<numFmts count="2"><numFmt numFmtId="164" formatCode="+0;-0;0"/>'
    '<numFmt numFmtId="165" formatCode="+0.0#;-0.0#;0"/></numFmts>'
    '<fonts count="5">'
    '<font><sz val="11"/><name val="Calibri"/></font>'
    '<font><b/><sz val="11"/><name val="Calibri"/></font>'
    '<font><b/><sz val="11"/><color rgb="FFFFFFFF"/><name val="Calibri"/></font>'
    '<font><sz val="11"/><color rgb="FFB42318"/><name val="Calibri"/></font>'
    '<font><u/><sz val="11"/><color rgb="FF175CD3"/><name val="Calibri"/></font>'
    '</fonts>'
    '<fills count="4">'
    '<fill><patternFill patternType="none"/></fill>'
    '<fill><patternFill patternType="gray125"/></fill>'
    '<fill><patternFill patternType="solid"><fgColor rgb="FFE4E7EC"/></patternFill></fill>'
    '<fill><patternFill patternType="solid"><fgColor rgb="FF344054"/></patternFill></fill>'
    '</fills>'
    '<borders count="2"><border><left/><right/><top/><bottom/><diagonal/></border>'
    '<border><left/><right/><top/><bottom style="thin"><color rgb="FF98A2B3"/></bottom><diagonal/></border></borders>'
    '<cellStyleXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0"/></cellStyleXfs>'
    '<cellXfs count="12">'
    '<xf numFmtId="0" fontId="0" fillId="0" borderId="0" xfId="0" applyAlignment="1"><alignment vertical="top"/></xf>'
    '<xf numFmtId="0" fontId="1" fillId="2" borderId="1" xfId="0" applyFont="1" applyFill="1" applyBorder="1" '
    'applyAlignment="1"><alignment horizontal="center" vertical="center" wrapText="1"/></xf>'
    '<xf numFmtId="0" fontId="2" fillId="3" borderId="0" xfId="0" applyFont="1" applyFill="1" applyAlignment="1">'
    '<alignment vertical="center"/></xf>'
    '<xf numFmtId="0" fontId="0" fillId="0" borderId="0" xfId="0" applyAlignment="1">'
    '<alignment vertical="top" wrapText="1"/></xf>'
    '<xf numFmtId="0" fontId="0" fillId="0" borderId="0" xfId="0" applyAlignment="1">'
    '<alignment horizontal="center" vertical="top"/></xf>'
    '<xf numFmtId="0" fontId="1" fillId="0" borderId="0" xfId="0" applyFont="1" applyAlignment="1">'
    '<alignment horizontal="center" vertical="top"/></xf>'
    '<xf numFmtId="164" fontId="3" fillId="0" borderId="0" xfId="0" applyNumberFormat="1" applyFont="1" '
    'applyAlignment="1"><alignment horizontal="center" vertical="top"/></xf>'
    '<xf numFmtId="0" fontId="4" fillId="0" borderId="0" xfId="0" applyFont="1" applyAlignment="1">'
    '<alignment vertical="top" wrapText="1"/></xf>'
    '<xf numFmtId="0" fontId="1" fillId="0" borderId="0" xfId="0" applyFont="1" applyAlignment="1">'
    '<alignment vertical="top" wrapText="1"/></xf>'
    '<xf numFmtId="164" fontId="0" fillId="0" borderId="0" xfId="0" applyNumberFormat="1" applyAlignment="1">'
    '<alignment horizontal="center" vertical="top"/></xf>'
    '<xf numFmtId="165" fontId="3" fillId="0" borderId="0" xfId="0" applyNumberFormat="1" applyFont="1" '
    'applyAlignment="1"><alignment horizontal="center" vertical="top"/></xf>'
    '<xf numFmtId="165" fontId="0" fillId="0" borderId="0" xfId="0" applyNumberFormat="1" applyAlignment="1">'
    '<alignment horizontal="center" vertical="top"/></xf>'
    '</cellXfs>'
    '</styleSheet>')


def write_xlsx(path, sheets):
    """sheets: [(name, rows, widths, freeze, merges)]. Written beside the target first, then swapped in, so a
    failed write leaves the earlier file as it was. A file open in a spreadsheet program can't be replaced on
    Windows: the command stops and says so."""
    names = [s[0] for s in sheets]
    ct = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
          '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
          '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
          '<Default Extension="xml" ContentType="application/xml"/>'
          '<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.'
          'spreadsheetml.sheet.main+xml"/>'
          '<Override PartName="/xl/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.'
          'spreadsheetml.styles+xml"/>'
          + "".join(f'<Override PartName="/xl/worksheets/sheet{i}.xml" ContentType="application/vnd.'
                    f'openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>' for i in range(1, len(names) + 1))
          + '</Types>')
    rels = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/'
            'officeDocument" Target="xl/workbook.xml"/></Relationships>')
    wb = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
          '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
          'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"><sheets>'
          + "".join(f'<sheet name="{clean(n)}" sheetId="{i}" r:id="rId{i}"/>' for i, n in enumerate(names, 1))
          + '</sheets></workbook>')
    wb_rels = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
               '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
               + "".join(f'<Relationship Id="rId{i}" Type="http://schemas.openxmlformats.org/officeDocument/2006/'
                         f'relationships/worksheet" Target="worksheets/sheet{i}.xml"/>'
                         for i in range(1, len(names) + 1))
               + f'<Relationship Id="rId{len(names) + 1}" Type="http://schemas.openxmlformats.org/officeDocument/'
                 f'2006/relationships/styles" Target="styles.xml"/></Relationships>')
    path = Path(path)
    part = path.with_name(path.name + ".part")
    try:
        with zipfile.ZipFile(part, "w", zipfile.ZIP_DEFLATED) as z:
            z.writestr("[Content_Types].xml", ct)
            z.writestr("_rels/.rels", rels)
            z.writestr("xl/workbook.xml", wb)
            z.writestr("xl/_rels/workbook.xml.rels", wb_rels)
            z.writestr("xl/styles.xml", STYLES)
            for i, (_, rows, widths, freeze, merges) in enumerate(sheets, 1):
                z.writestr(f"xl/worksheets/sheet{i}.xml", sheet_xml(rows, widths, freeze, merges))
        os.replace(part, path)
    except OSError as e:
        try:
            part.unlink()
        except OSError:
            pass
        raise DataFileError(f"Could not write {path}: {e.strerror or e}. If it is open in a spreadsheet program, "
                            f"close it there and rerun. The earlier file, if any, is as it was.")


# ------------------------------------------------------------------------------------------------- the columns

def words(text):
    return {w for w in re.findall(r"[a-z]{4,}", str(text).lower()) if w not in STOP}


def short_label(value):
    """A rule's wording cut to a column heading: up to its first colon (when at least three words come before it:
    "Red flag: ..." keeps what follows), then its first parenthesis, then, if still long, its first comma or full
    stop; at most 60 characters."""
    label = str(value).strip()
    head = label.split(":", 1)[0]
    if ":" in label and len(head.split()) >= 3:
        label = head
    label = label.split(" (", 1)[0].strip()
    if len(label) > 40:
        label = re.split(r", |\. ", label, maxsplit=1)[0].strip()
    return label if len(label) <= 60 else label[:59].rstrip() + "…"


def column_for(adj, negatives):
    """The column one adjustment belongs to: (heading, the spec negative it matched or None)."""
    if isinstance(adj.get("rule"), str) and adj["rule"].strip():
        named = adj["rule"].strip()
        for n in negatives:
            if short_label(n["value"]).lower() == named.lower() or n["value"].strip().lower() == named.lower():
                return short_label(n["value"]), n
        return named, None
    reason = str(adj.get("reason") or "")
    if re.search(r"\bdomain\b|\bstretch\b", reason, re.I):
        return DOMAIN, None
    if re.search(r"\btravel|\boff-?sites?\b|\bunstated\b|\bimplied\b", reason, re.I):
        return TRAVEL, None
    mine, best, hit = words(reason), 0, None
    for n in negatives:
        shared = len(mine & words(n["value"]))
        if shared > best:
            best, hit = shared, n
    if hit is not None and best >= 2:
        return short_label(hit["value"]), hit
    return OTHER, None


def place(location):
    """The location without the workplace LinkedIn appends to it ("Denver, CO (Remote)" -> "Denver, CO")."""
    return re.sub(r"\s*\((Remote|Hybrid|On-site)\)\s*$", "", str(location or "")).strip()


def pay_of(*values):
    """The first pay text that holds a figure; "not listed" and the like show as an empty cell."""
    for v in values:
        if isinstance(v, list):
            v = ", ".join(str(x) for x in v if x)
        if isinstance(v, str) and re.search(r"\d", v):
            return v.strip()
    return ""


def blocklist_text(company, blocked, kept=False):
    hit = blocked_by(company or "", blocked)
    if not hit:
        return ""
    text = str(hit["value"]) + (f": {hit['reason']}" if hit.get("reason") else "")
    if case_by_case(hit):
        text += " (case by case" + ("; this job was kept)" if kept else ")")
    return text


# --------------------------------------------------------------------------------------------------- the rows

def rule_heading(text, rules):
    """The column heading for a fit part's rule: the spec rule it names (its wording, its heading, or the rule it
    shares the most words with), otherwise its own wording cut to a heading."""
    t = str(text).strip()
    for n in rules:
        if t.lower() in (n["value"].strip().lower(), short_label(n["value"]).lower()):
            return short_label(n["value"])
    mine, best, hit = words(t), 0, None
    for n in rules:
        shared = len(mine & words(n["value"]))
        if shared > best:
            best, hit = shared, n
    return short_label(hit["value"]) if hit is not None and best >= 2 else short_label(t)


def rules_of(spec, section):
    """A section's rules that are in force (not superseded, rejected or retired), in the spec's order."""
    return [r for r in spec.get(section) or []
            if isinstance(r, dict) and isinstance(r.get("value"), str) and r.get("status") in ("confirmed", "proposed")]


def fill_score(row, r, negatives, positives, used, fit_used, whole_score):
    """Put one review's numbers on a row: total, tier, fit, what moved the fit, and what each rule added."""
    row["tier"], row["fit"], row["total"] = r.get("tier") or "", r.get("fit"), r.get("total")
    net = r.get("network_bonus") or 0
    row["connection"] = net or None
    for a in r.get("adjustments") or []:
        if not isinstance(a, dict) or not isinstance(a.get("points"), (int, float)):
            continue
        head, _ = column_for(a, negatives)
        row["points"][head] = row["points"].get(head, 0) + a["points"]
        if head == OTHER:
            row["other"].append(f"{a['points']:+g}: {a.get('reason')}")
        elif head not in (DOMAIN, TRAVEL) and head not in used:
            used.append(head)
    parts = [x for x in r.get("fit_parts") or [] if isinstance(x, dict) and isinstance(x.get("points"), (int, float))]
    for x in parts:
        kind, pts = x.get("kind"), x["points"]
        if kind == "start":
            head = START
        elif kind == "requirements":
            head = REQS
        elif kind == "level":
            head = LEVEL
        elif kind in ("positive", "negative"):
            head = rule_heading(x.get("rule"), positives if kind == "positive" else negatives)
            if (kind, head) not in fit_used:
                fit_used.append((kind, head))
        elif kind == "gap":
            head = GAPS
            row["gaps"].append(f"{pts:+g}: {x.get('what')}")
        else:
            head = FIT_OTHER
            row["fit_other"].append(f"{pts:+g}: {x.get('what')}")
        row["parts"][head] = row["parts"].get(head, 0) + pts
    row["has_parts"] = bool(parts)
    if isinstance(row["fit"], (int, float)) and isinstance(row["total"], (int, float)):
        added = row["fit"] + net + sum(row["points"].values())
        if whole_score(added) != row["total"] and not r.get("total_from"):
            row["notes"].append(f"the parts add up to {added:g}, the report shows {row['total']:g}")
    if parts and isinstance(row["fit"], (int, float)) and abs(sum(row["parts"].values()) - row["fit"]) > 0.005:
        row["notes"].append(f"the fit's parts add up to {sum(row['parts'].values()):g}, the fit is {row['fit']:g}")
    listed = r.get("dealbreakers")
    listed = listed if isinstance(listed, list) else [listed] if listed else []
    row["dealbreaker"] = "; ".join(str(d) for d in listed if d)


def new_row(job_id, company, title, url="", workplace="", location="", pay=""):
    return {"company": company or "", "title": title or "", "url": url or "", "workplace": workplace or "",
            "location": place(location), "pay": pay, "points": {}, "other": [], "parts": {}, "gaps": [],
            "fit_other": [], "has_parts": False, "notes": [], "total": None, "tier": "", "fit": None,
            "connection": None, "dealbreaker": "", "reason_out": "", "blocklist": "", "job_id": job_id}


def gather(P, rnd):
    """Everything the Scores sheet shows, read and checked before anything is written."""
    from precision import changed_since_copied
    from build_report import whole_score
    spec = read_json(P.spec, {}, expect=dict)
    blocked = blocklist(spec, P.spec)
    negatives, positives = rules_of(spec, "negatives"), rules_of(spec, "positives") + rules_of(spec, "qualifiers")
    files = latest_reviews(P, upto=rnd)
    records = [read_job(f) for f in sorted(P.jobs.glob("*.json"))]
    stale = []
    for j in records:
        copy = j.get("review") if isinstance(j.get("review"), dict) else None
        entry = files.get(j["job_id"])
        if entry is None and copy is None:
            continue
        if (entry is None or copy is None or not isinstance(entry[0], dict) or copy.get("round") != entry[1]
                or changed_since_copied(entry[0], copy) or entry[0].get("fit_parts") != copy.get("fit_parts")):
            stale.append(f"{j.get('company') or '?'} - {j.get('title') or '?'} ({j['job_id']})")
    if stale:
        raise DataFileError(
            f"The job records don't hold round {rnd}'s scores as the report computes them, for {len(stale)} job(s):\n  "
            + "\n  ".join(stale[:15]) + ("\n  ..." if len(stale) > 15 else "")
            + f"\nRun build_report.py --round {rnd} first (the sheet shows the report's own numbers), then rerun. "
              f"Nothing was written.")

    used = []  # rule columns in first-use order: every negative that carries points, then any matched by wording
    for n in negatives:
        if isinstance(n.get("points"), (int, float)) and not isinstance(n.get("points"), bool):
            used.append(short_label(n["value"]))
    fit_used = []  # (kind, heading) of the positives and negatives that moved some job's fit, in first-use order
    rows = []
    for j in records:
        r = j.get("review") if isinstance(j.get("review"), dict) else None
        row = new_row(j["job_id"], j.get("company"), j.get("title"), j.get("url"), j.get("workplace"),
                      j.get("location"), pay_of((r or {}).get("pay"), j.get("salary"), j.get("pay")))
        if r is None or r.get("tier") == "?":
            row["group"] = "open"
            row["notes"].append("not reviewed yet" if r is None else "posting incomplete: needs a re-save")
            row["blocklist"] = blocklist_text(row["company"], blocked)
            rows.append(row)
            continue
        fill_score(row, r, negatives, positives, used, fit_used, whole_score)
        people = [f"{p.get('name')} ({p.get('level')})" for p in r.get("network") or [] if isinstance(p, dict)]
        if people:
            row["notes"].append("connection: " + ", ".join(people))
        for p in r.get("recommendation") or []:
            if isinstance(p, dict):
                row["notes"].append(f"recommendation {p.get('direction')}: {p.get('name')}")
        if r.get("strength"):
            row["notes"].append(str(r["strength"]))
        if r.get("tier") == "X":
            row["group"] = "out"
        elif r.get("held"):
            row["group"] = "open"
            row["notes"].append("held for calibration")
        else:
            row["group"] = "ranked" if r.get("tier") in RANKED else "open"
        row["blocklist"] = blocklist_text(row["company"], blocked, kept=row["group"] == "ranked")
        rows.append(row)

    # Jobs that arrived in this round and have been removed since: out, with the reason, and with the score they
    # had when remove_job.py kept it (removals made before it kept scores have none).
    import metrics
    current = {r["job_id"] for r in rows}
    per_round, early, first = metrics.saves_by_round(P, metrics.load(P)["rounds"])
    arrived = set(per_round.get(rnd, [])) | (set(early) if first == rnd else set())
    seen = set()
    for t in tombstones(P.removed):
        jid = t["job_id"]
        if jid in arrived and jid not in current and jid not in seen:
            seen.add(jid)
            last = t.get("last_review") if isinstance(t.get("last_review"), dict) else {}
            text = lambda d, k: d.get(k) if isinstance(d.get(k), str) else ""
            row = new_row(jid, text(t, "company"), text(t, "title"), text(last, "url"), text(last, "workplace"),
                          text(last, "location"), pay_of(last.get("pay")))
            if last:
                fill_score(row, last, negatives, positives, used, fit_used, whole_score)
                row["notes"].append("score as it stood when removed")
            row["tier"], row["group"] = "X", "out"
            row["reason_out"] = str(t.get("reason") or "")
            row["notes"].append(f"removed {t.get('removed')}" if t.get("removed") else "removed")
            row["blocklist"] = blocklist_text(row["company"], blocked)
            rows.append(row)
    return spec, negatives, positives, used, fit_used, rows


def by_score(rows):
    """Highest total first; jobs with no score last; then by company and title so the order never shuffles."""
    return sorted(rows, key=lambda r: (r["total"] is None, -(r["total"] or 0), r["company"].lower(),
                                       r["title"].lower(), r["job_id"]))


def scores_sheet(rnd, used, fit_used, rows):
    # What moved the fit: shown only once some review records it.
    fit_cols = []
    if any(r["has_parts"] for r in rows):
        fit_cols = ([START, REQS, LEVEL] + [h for k, h in fit_used if k == "positive"]
                    + [h for k, h in fit_used if k == "negative"] + [GAPS, GAPS_WHAT, FIT_OTHER, FIT_OTHER_WHAT])
    rule_cols = [DOMAIN, TRAVEL, CONNECTION] + used + [OTHER, OTHER_WHAT]
    # A rule can move the fit in one job and carry points of its own in another: two columns, told apart.
    shown = {h: f"{h} (in the fit)" if h in rule_cols else h for h in fit_cols}
    head = FIXED + [shown[h] for h in fit_cols] + rule_cols + DQ + [NOTES]
    width = {"Company": 26, "Job": 44, "Workplace": 11, "Location": 22, "Pay": 20, "Total": 8, "Tier": 6, "Fit": 7,
             OTHER_WHAT: 36, GAPS_WHAT: 40, FIT_OTHER_WHAT: 36, START: 8, "Blocklist": 40, "Dealbreaker": 46,
             "Other reason out": 46, NOTES: 40}
    rule_like = set(used) | {shown.get(h, h) for _, h in fit_used}
    widths = [width.get(h, 16 if h in rule_like else 12) for h in head]

    def points(v):
        if v is None or v == 0:
            return None
        whole = float(v).is_integer()  # a whole number shows as +6 or -4; a part of a point with its decimals
        return (v, (PTS_MINUS if whole else PTS_MINUS_DEC) if v < 0 else (PTS_PLUS if whole else PTS_PLUS_DEC))

    def line(r):
        job = {"link": r["url"], "text": r["title"]} if r["url"] and r["title"] else (r["title"], WRAP)
        cells = [(r["company"], WRAP), job, r["workplace"], (r["location"], WRAP), (r["pay"], WRAP),
                 (r["total"], NUM_BOLD), (r["tier"], NUM_BOLD), (r["fit"], NUM)]
        for h in fit_cols:
            if h == START:
                cells.append((r["parts"].get(h), NUM))  # where every job starts: a value, not points added
            elif h == GAPS_WHAT:
                cells.append(("; ".join(r["gaps"]), WRAP))
            elif h == FIT_OTHER_WHAT:
                cells.append(("; ".join(r["fit_other"]), WRAP))
            else:
                cells.append(points(r["parts"].get(h)))
        for h in rule_cols:
            if h == CONNECTION:
                cells.append(points(r["connection"]))
            elif h == OTHER_WHAT:
                cells.append(("; ".join(r["other"]), WRAP))
            else:
                cells.append(points(r["points"].get(h)))
        cells += [(r["blocklist"], WRAP), (r["dealbreaker"], WRAP), (r["reason_out"], WRAP),
                  ("; ".join(r["notes"]), WRAP)]
        return cells

    ranked = by_score([r for r in rows if r["group"] == "ranked"])
    held = by_score([r for r in rows if r["group"] == "open"])
    out = by_score([r for r in rows if r["group"] == "out"])

    # Two heading rows: what each group of columns is, then the columns.
    groups = [("The job", 5), ("Score", 3)]
    if fit_cols:
        groups.append(("What moved the Fit (Start and these add up to Fit)", len(fit_cols)))
    groups += [("Added to the Fit by a rule (Fit and these add up to Total)", len(rule_cols)),
               ("Why a job is out", len(DQ)), ("", 1)]
    top, merges, at = [], [], 0
    for label, span in groups:
        top += [(label, HEAD)] + [("", HEAD)] * (span - 1)
        if span > 1:
            merges.append(f"{col_letter(at)}1:{col_letter(at + span - 1)}1")
        at += span
    table = [top, [(h, HEAD) for h in head]]

    def band(text):
        table.append([(text, BAND)] + [("", BAND)] * (len(head) - 1))
        merges.append(f"A{len(table)}:{col_letter(len(head) - 1)}{len(table)}")

    table += [line(r) for r in ranked]
    if held:
        band(f"NOT ON THE RANKED LIST YET ({len(held)}): held for calibration, not reviewed, or an incomplete posting")
        table += [line(r) for r in held]
    scored = sum(1 for r in out if r["total"] is not None)
    band(f"DISQUALIFIED ({len(out)}): out on a dealbreaker, a blocklist entry or another reason; "
         f"{scored} with a score, highest first" + ("" if out else " (none this round)"))
    table += [line(r) for r in out]
    return ("Scores", table, widths, (2, 2), merges), len(ranked), len(held), len(out)


def triage_sheet(P, rnd, blocked):
    """The round's search cards ruled out at triage. Not scored: they were decided from the card."""
    head = ["Company", "Job", "Workplace", "Location", "Pay", "Blocklist", "Reason", "Search", "Run file"]
    rows = []
    for f in sorted(P.search_runs.glob("*.json")):
        run = read_run(f)
        if run.get("round") != rnd:
            continue
        for x in run.get("listings") or []:
            status = x.get("status") if isinstance(x.get("status"), str) else ""
            if not (x.get("decision") == "dq" or status in ("auto DQ", "already DQ")):
                continue
            text = lambda k: x.get(k) if isinstance(x.get(k), str) else ""
            reason = text("reason") or text("note") or status
            rows.append((text("company"), text("title"), text("workplace"), place(text("location")),
                         pay_of(x.get("salary")), blocklist_text(text("company"), blocked), reason,
                         str(run.get("search") or ""), f.name))
    rows.sort(key=lambda r: (r[0].lower(), r[1].lower()))
    table = [[(h, HEAD) for h in head]] + [[(c, WRAP) for c in r] for r in rows]
    if not rows:
        table.append([("No search cards were ruled out at triage in this round (phone-triage and recommendation "
                       "saves have no cards).", WRAP)])
    return ("Triage DQs", table, [26, 44, 11, 22, 18, 40, 50, 10, 30], (2, 1), ()), len(rows)


def key_sheet(rnd, spec, negatives, positives, used, fit_used):
    scoring = spec.get("scoring") if isinstance(spec.get("scoring"), dict) else {}
    rule = lambda k: str((scoring.get(k) or {}).get("rule") or "") if isinstance(scoring.get(k), dict) else ""
    lines = [
        ("How to read this", f"Round {rnd}. Total = Fit + every rule column + Connection, rounded to a whole number "
                             f"(a half rounds up). Fit and Total carry no sign. Points a rule adds to the fit show "
                             f"a plus (+6); points it takes away show a minus (-4). An empty cell means the rule "
                             f"didn't apply to that job."),
        ("Tier", "A from 80, B from 65, C from 50, D below 50, set from the Total. X: out (disqualified)."),
        ("Fit", "The review's judgment of the whole posting against the profile, 0 to 100, before any rule under "
                "'Added to the Fit by a rule'. When a review records what moved it, the columns under 'What moved "
                "the Fit' show that, and add up to the Fit; a job reviewed before that was recorded has those cells "
                "empty, and what moved its fit is in the report's write-up of the job (looks good, caveats, gaps)."),
        (DOMAIN, rule("domain") or "The domain bonus, when the criteria set one."),
        (TRAVEL, rule("travel") or "The travel rule, when the criteria set one."),
        (CONNECTION, rule("network") or "The bonus for a 1st-degree connection at the company; the best one counts."),
    ]
    fit_heads = {h for _, h in fit_used}
    if fit_heads:
        lines += [
            (START, "The value every job starts from before anything about the posting is weighed."),
            (REQS, "Points for how far the posting's required qualifications are clearly met."),
            (LEVEL, "Points for the role's seniority and scope against the target."),
        ]
        for rules, kind in ((positives, "positive"), (negatives, "negative")):
            for n in rules:
                if (kind, short_label(n["value"])) in fit_used:
                    lines.append((short_label(n["value"]), f"A {kind} from the criteria that moved the fit: " + n["value"]))
        lines += [(GAPS, "Points taken off for required items not met; each is named in the next column."),
                  (FIT_OTHER, "Anything else that moved the fit; its wording is in the next column.")]
    for n in negatives:
        label = short_label(n["value"])
        if label in used:
            pts = n.get("points")
            worth = f"{pts:g} points. " if isinstance(pts, (int, float)) and not isinstance(pts, bool) else ""
            lines.append((label, worth + n["value"]))
    lines += [
        (OTHER, "Adjustments this sheet couldn't tie to one rule; their wording is in the next column."),
        ("Blocklist", "The company-blocklist entry the company matches, with its reason. A case-by-case entry "
                      "doesn't rule a job out by itself."),
        ("Dealbreaker", "The dealbreaker(s) the review lists for the job."),
        ("Other reason out", "The reason recorded when the job was removed. A removed job shows the score it had "
                             "at removal when one was kept; jobs removed before scores were kept show none."),
        ("Inside the Fit", "These criteria move the Fit and have no column in this sheet (none of the jobs listed "
                           "records them as a part of its fit):"),
    ]
    for n in negatives:
        if short_label(n["value"]) not in used and short_label(n["value"]) not in fit_heads:
            lines.append(("  negative", n["value"]))
    for p in positives:
        if short_label(p["value"]) not in fit_heads:
            lines.append(("  positive", p["value"]))
    table = [[("Column", HEAD), ("What it shows", HEAD)]] + [[(a, KEY_HEAD), (b, WRAP)] for a, b in lines]
    return ("Key", table, [28, 120], (0, 1), ())


def archive_earlier(P, rnd):
    moved = []
    for f in sorted(P.reports.glob("*-round-*-scores.xlsx")):
        m = re.search(r"-round-(\d+)-scores\.xlsx$", f.name)
        if f.is_file() and m and int(m.group(1)) < rnd:
            (P.reports / "archive").mkdir(exist_ok=True)
            f.replace(P.reports / "archive" / f.name)
            moved.append(f.name)
    if moved:
        print("Archived earlier score sheets: " + ", ".join(moved))


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--data", default=None)
    ap.add_argument("--round", type=round_number, required=True)
    args = ap.parse_args()
    P = Paths(args.data)
    name = f"round-{args.round:02d}"
    review = read_json(P.reviews / f"{name}.json", None, expect=dict)
    date = (review or {}).get("date")
    if not (isinstance(date, str) and YMD.fullmatch(date) and to_date(date)):
        raise SystemExit(f"No usable review file for round {args.round}: {P.reviews / f'{name}.json'} needs a 'date' "
                         f"written YYYY-MM-DD (it names the sheet). Nothing was written.")
    spec, negatives, positives, used, fit_used, rows = gather(P, args.round)
    scores, ranked, held, out = scores_sheet(args.round, used, fit_used, rows)
    triage, cards = triage_sheet(P, args.round, blocklist(spec, P.spec))
    path = P.reports / f"{date}-{name}-scores.xlsx"
    path.parent.mkdir(parents=True, exist_ok=True)
    write_xlsx(path, [scores, triage, key_sheet(args.round, spec, negatives, positives, used, fit_used)])
    print(f"Wrote {path}  ({ranked} ranked, {held} not on the list yet, {out} disqualified; "
          f"{cards} search cards ruled out at triage)")
    archive_earlier(P, args.round)


if __name__ == "__main__":
    main()
