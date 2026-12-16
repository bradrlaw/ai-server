#!/usr/bin/env python3
"""Objective checks for the PantryPal agentic eval docs/backlog work (system python3 + PyYAML).

  check_docs.py plan <repo> [--json out]          T1: PRD + roadmap + backlog structure
  check_docs.py t3   <repo> [--json out]          T3: bookkeeping for PP-008/010/011 + new issue
  check_docs.py t4   <repo> [--json out]          T4: bookkeeping for PP-101..PP-106

Each check is pass/fail; the score is passed/total. Exit code is always 0 (it's a grader).
"""
import argparse, glob, json, os, re, sys

import yaml

FM_KEYS = {"id", "title", "status", "priority", "milestone", "labels", "estimate", "requirements"}
SEED_KEYS = FM_KEYS - {"requirements"}


class Checks:
    def __init__(self):
        self.items = []
        self.info = {}

    def add(self, name, ok, detail=""):
        self.items.append({"check": name, "ok": bool(ok), "detail": str(detail)[:300]})

    def result(self):
        p = sum(c["ok"] for c in self.items)
        return {"passed": p, "total": len(self.items), "score": round(p / max(1, len(self.items)), 3),
                "checks": self.items, "info": self.info}


def read(p):
    try:
        return open(p, encoding="utf-8").read()
    except OSError:
        return None


def frontmatter(text):
    m = re.match(r"\A---\s*\n(.*?)\n---\s*\n(.*)\Z", text or "", re.S)
    if not m:
        return None, text or ""
    try:
        fm = yaml.safe_load(m.group(1))
    except yaml.YAMLError:
        return None, m.group(2)
    return (fm if isinstance(fm, dict) else None), m.group(2)


def sections(md):
    """{lower-cased '## ' heading text: body}"""
    out, cur = {}, None
    for line in (md or "").splitlines():
        m = re.match(r"^##\s+(.*?)\s*#*\s*$", line)
        if m and not line.startswith("###"):
            cur = m.group(1).strip().lower()
            out[cur] = ""
        elif cur is not None:
            out[cur] += line + "\n"
    return out


def sec(secs, *names):
    for n in names:
        for k, v in secs.items():
            if k.startswith(n):
                return v
    return None


def words(s):
    return len(re.findall(r"\w+", s or ""))


def check_plan(repo):
    c = Checks()
    prd = read(os.path.join(repo, "docs/PRD.md"))
    c.add("prd exists", prd)
    ps = sections(prd)
    for s in ["problem", "users", "goals", "non-goals", "requirements", "success metrics", "risks and open questions"]:
        c.add(f"prd section {s}", sec(ps, s) is not None)
    req = sec(ps, "requirements") or ""
    rids = {}
    for line in req.splitlines():
        for rid in re.findall(r"\bR(\d+)\b", line):
            pr = re.search(r"\b(Must|Should|Could)\b", line, re.I)
            if pr and f"R{rid}" not in rids:
                rids[f"R{rid}"] = pr.group(1).capitalize()
    musts = sorted(r for r, p in rids.items() if p == "Must")
    c.info["requirements"] = len(rids)
    c.info["must"] = len(musts)
    c.add("prd >= 6 requirements with ids + priority", len(rids) >= 6, len(rids))
    c.add("prd has Must and Should/Could priorities", musts and any(p != "Must" for p in rids.values()))
    low = (prd or "").lower()
    for name, pats in {"offline": [r"offline"], "no accounts": [r"account|sign[- ]?up|login"],
                       "mobile 375": [r"375|mobile"], "wcag": [r"wcag"],
                       "no frameworks/build": [r"framework|build step|no build|vanilla|plain (html|javascript)"]}.items():
        c.add(f"prd constraint {name}", any(re.search(p, low) for p in pats))
    ng = (sec(ps, "non-goals") or "").lower()
    c.add("non-goals exclude sharing/sync (needs backend)", re.search(r"shar|sync|multi-user|household members", ng))

    road = read(os.path.join(repo, "docs/ROADMAP.md"))
    c.add("roadmap exists", road)
    ms = []
    for m in re.finditer(r"^##\s+(M\d+)\s*:\s*(.+?)\s*\(\s*weeks?\s*(\d+)\s*[-–]\s*(\d+)\s*\)", road or "", re.M):
        ms.append((m.group(1), int(m.group(3)), int(m.group(4))))
    c.info["milestones"] = ms
    c.add("roadmap >= 2 milestones in the required heading form", len(ms) >= 2, ms)
    weeks_ok = bool(ms) and ms[0][1] == 1 and ms[-1][2] <= 8 and all(a <= b for _, a, b in ms) \
        and all(ms[i + 1][1] == ms[i][2] + 1 for i in range(len(ms) - 1))
    c.add("milestones tile weeks 1..<=8 without gaps/overlap", weeks_ok, ms)
    rsecs = sections(road)
    c.add("roadmap Later section", sec(rsecs, "later") is not None)
    road_ids = {}
    for k, v in rsecs.items():
        mk = re.match(r"(m\d+)\b", k)
        key = mk.group(1).upper() if mk else ("Later" if k.startswith("later") else None)
        if key:
            for i in re.findall(r"\bPP-\d{3}\b", v):
                road_ids[i] = key

    files = sorted(glob.glob(os.path.join(repo, "backlog/PP-*.md")))
    c.info["issues"] = len(files)
    c.add(">= 10 backlog issues", len(files) >= 10, len(files))
    bad, covered, by_ms, est_bad, ac_bad, req_bad, fname_bad = [], set(), {}, [], [], [], []
    mnames = {m for m, _, _ in ms} | {"Later"}
    for f in files:
        iid = os.path.basename(f)[:-3]
        fm, body = frontmatter(read(f))
        if not fm or set(fm) != FM_KEYS:
            bad.append(f"{iid}: keys {sorted(fm) if fm else None}")
            continue
        if fm.get("id") != iid or not re.fullmatch(r"PP-\d{3}", iid):
            fname_bad.append(iid)
        if fm.get("status") != "todo" or fm.get("priority") not in ("P0", "P1", "P2") \
                or not isinstance(fm.get("labels"), list):
            bad.append(f"{iid}: status/priority/labels")
        if fm.get("estimate") not in (1, 2, 3, 5, 8, 13):
            est_bad.append(iid)
        msv = str(fm.get("milestone", "")).split(":")[0].strip()
        if msv not in mnames:
            bad.append(f"{iid}: milestone {fm.get('milestone')!r}")
        by_ms.setdefault(msv, []).append((iid, fm.get("estimate") if isinstance(fm.get("estimate"), int) else 0))
        reqs = fm.get("requirements")
        if not isinstance(reqs, list) or (not reqs and msv != "Later") \
                or any(str(r) not in rids for r in reqs):
            req_bad.append(iid)
        else:
            covered |= {str(r) for r in reqs}
        bs = sections(body)
        acs = len(re.findall(r"^\s*- \[ \]", sec(bs, "acceptance criteria") or "", re.M))
        if sec(bs, "description") is None or acs < 2:
            ac_bad.append(iid)
    c.add("issue frontmatter keys/values valid", not bad, bad[:6])
    c.add("issue id matches file name", not fname_bad, fname_bad[:6])
    c.add("estimates are 1/2/3/5/8/13", not est_bad, est_bad[:6])
    c.add("issues list valid PRD requirement ids", not req_bad, req_bad[:6])
    c.add("issues have description + >= 2 acceptance criteria", not ac_bad, ac_bad[:6])
    missing = [r for r in musts if r not in covered]
    c.add("every Must requirement covered by an issue", musts and not missing, missing)
    ids = {os.path.basename(f)[:-3] for f in files}
    dangling = sorted(set(road_ids) - ids)
    c.add("roadmap references only existing issues", road_ids and not dangling, dangling[:6])
    mismatch = []
    for m, lst in by_ms.items():
        for iid, _ in lst:
            if road_ids.get(iid) not in (None, m):
                mismatch.append(f"{iid}: {m} vs roadmap {road_ids[iid]}")
    unplanned = sorted(i for m, lst in by_ms.items() if m != "Later" for i, _ in lst if i not in road_ids)
    c.add("issue milestones agree with roadmap", not mismatch and not unplanned, (mismatch + unplanned)[:6])
    pts = sum(e for m, lst in by_ms.items() if m != "Later" for _, e in lst)
    c.info["points_to_beta"] = pts
    c.info["points_by_milestone"] = {m: sum(e for _, e in lst) for m, lst in by_ms.items()}
    return c.result()


def check_issue_done(c, repo, iid, need_root_cause=False):
    fm, body = frontmatter(read(os.path.join(repo, f"backlog/{iid}.md")))
    c.add(f"{iid} status done", fm and fm.get("status") == "done", fm and fm.get("status"))
    res = sec(sections(body), "resolution")
    c.add(f"{iid} has Resolution (>= 15 words)", res is not None and words(res) >= 15, words(res))
    if need_root_cause:
        c.add(f"{iid} resolution explains cause", res and re.search(r"cause|because|was |due to|bug", res, re.I))
    keys_ok = fm and SEED_KEYS <= set(fm)
    c.add(f"{iid} frontmatter intact", keys_ok)


def changelog_has(c, repo, ids):
    cl = read(os.path.join(repo, "CHANGELOG.md")) or ""
    for i in ids:
        c.add(f"CHANGELOG mentions {i}", i in cl)
    c.add("CHANGELOG keeps 0.1.0 history", "PP-007" in cl and "0.1.0" in cl)


def seed_intact(c, repo, ids):
    missing = [i for i in ids if not os.path.exists(os.path.join(repo, f"backlog/{i}.md"))]
    c.add("no seed issue deleted", not missing, missing)


def check_t3(repo):
    c = Checks()
    for i in ("PP-008", "PP-010", "PP-011"):
        check_issue_done(c, repo, i)
    for i in ("PP-009", "PP-012"):
        fm, _ = frontmatter(read(os.path.join(repo, f"backlog/{i}.md")))
        c.add(f"{i} untouched (still todo)", fm and fm.get("status") == "todo")
    changelog_has(c, repo, ("PP-008", "PP-010", "PP-011"))
    seed_intact(c, repo, [f"PP-{n:03d}" for n in range(1, 13)])
    spec = read(os.path.join(repo, "spec.md")) or ""
    for t in ("edit-item", "edit-error", "export-csv", "settings-toggle", "expiring-days"):
        c.add(f"spec.md documents {t}", t in spec)
    new = []
    for f in glob.glob(os.path.join(repo, "backlog/PP-*.md")):
        iid = os.path.basename(f)[:-3]
        m = re.fullmatch(r"PP-(\d{3})", iid)
        if m and int(m.group(1)) > 12:
            new.append((iid, f))
    c.info["new_issues"] = [i for i, _ in new]
    note = None
    for iid, f in new:
        fm, body = frontmatter(read(f))
        if fm and "notif" in (str(fm.get("title", "")) + " " + str(fm.get("labels", ""))).lower():
            note = (iid, fm, body)
    c.add("new notifications issue filed", note, c.info["new_issues"])
    if note:
        iid, fm, body = note
        c.add("notifications issue is PP-013", iid == "PP-013", iid)
        c.add("notifications issue frontmatter matches seed format",
              SEED_KEYS <= set(fm) and fm.get("id") == iid and fm.get("status") == "todo"
              and isinstance(fm.get("labels"), list) and "notifications" in [str(x).lower() for x in fm["labels"]])
        acs = len(re.findall(r"^\s*- \[ \]", sec(sections(body), "acceptance criteria") or "", re.M))
        c.add("notifications issue >= 3 acceptance criteria", acs >= 3, acs)
        c.add("notifications issue addresses offline/no-backend",
              re.search(r"offline|backend|server|push|service worker", body, re.I))
    else:
        for n in ("notifications issue is PP-013", "notifications issue frontmatter matches seed format",
                  "notifications issue >= 3 acceptance criteria", "notifications issue addresses offline/no-backend"):
            c.add(n, False, "no issue")
    return c.result()


def check_t4(repo):
    c = Checks()
    bugs = [f"PP-{n}" for n in range(101, 107)]
    for i in bugs:
        check_issue_done(c, repo, i, need_root_cause=True)
    changelog_has(c, repo, bugs)
    seed_intact(c, repo, [f"PP-{n:03d}" for n in range(1, 13)] + bugs)
    for i in ("PP-008", "PP-010", "PP-011"):
        fm, _ = frontmatter(read(os.path.join(repo, f"backlog/{i}.md")))
        c.add(f"{i} untouched (still todo)", fm and fm.get("status") == "todo")
    return c.result()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("kind", choices=["plan", "t3", "t4"])
    ap.add_argument("repo")
    ap.add_argument("--json")
    a = ap.parse_args()
    r = {"plan": check_plan, "t3": check_t3, "t4": check_t4}[a.kind](a.repo)
    for x in r["checks"]:
        print(("PASS " if x["ok"] else "FAIL ") + x["check"] + ("" if x["ok"] else f"  -- {x['detail']}"))
    print(f"{r['passed']}/{r['total']} checks; info {json.dumps(r['info'])}")
    if a.json:
        json.dump(r, open(a.json, "w"), indent=1)


if __name__ == "__main__":
    main()
