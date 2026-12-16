#!/usr/bin/env python3
"""Agentic A/B/C eval of Flash-Next quants (or any OpenAI-compatible endpoints) through
the Copilot CLI, the harness the owner actually uses. Tasks live in evals/pantrypal-agentic/.

Subcommands
  run     run the tasks against one endpoint (label = q4 | q6 | q8 | anything) and grade them
  grade   re-grade finished runs (hidden Playwright tests + doc checks)
  judge   blind pairwise judging of label pairs by a GitHub-hosted model via Copilot CLI
  report  write RESULTS.md (objective scores, speed, tokens, judge verdicts)
  window  the unattended GPU window: guard llama-swap off the V100s, serve each quant with
          Strata on a private port, `run` it, stop it, restore daily, then judge + report

Everything is written under --out (default /srv/ai/var/flash-q8-ab). Agent work dirs live in
/tmp so the agent can't wander into /srv/ai and see the hidden tests.
"""
import argparse, datetime as dt, glob, itertools, json, os, re, shutil, signal, socket, subprocess, sys, threading, time
import urllib.request
from zoneinfo import ZoneInfo

AI = "/srv/ai"
EV = f"{AI}/evals/pantrypal-agentic"
OUT = f"{AI}/var/flash-q8-ab"
ACTIVE = []  # Strata processes the window has started and not yet stopped
PW_PY = f"{AI}/venvs/browser/bin/python"
PW_ENV = {"PLAYWRIGHT_BROWSERS_PATH": f"{AI}/venvs/browser/pw"}
TASKS = ["t1", "t2", "t3", "t4"]
T3_STEPS = ["cr1", "cr2", "cr3"]
SEED_ISSUES = [f"PP-{n:03d}" for n in range(1, 13)]
LOG = None


def log(*a):
    line = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()) + " " + " ".join(str(x) for x in a)
    print(line, flush=True)
    if LOG:
        with open(LOG, "a") as f:
            f.write(line + "\n")


def sh(cmd, cwd=None, env=None, timeout=None, check=True):
    e = dict(os.environ)
    e.update(env or {})
    r = subprocess.run(cmd, cwd=cwd, env=e, timeout=timeout, capture_output=True, text=True)
    if check and r.returncode:
        raise RuntimeError(f"{cmd} rc={r.returncode}: {r.stderr[-500:]}")
    return r


def git(repo, *a, check=True):
    return sh(["git", "-c", "user.name=eval", "-c", "user.email=eval@localhost", *a], cwd=repo, check=check)


# ------------------------------------------------------------------ workspace setup
def seed_repo(task, repo):
    os.makedirs(repo)
    shutil.copy(f"{EV}/brief.md", repo)
    if task in ("t2", "t3", "t4"):
        shutil.copy(f"{EV}/spec.md", repo)
    if task in ("t3", "t4"):
        for f in os.listdir(f"{EV}/reference"):
            shutil.copy(f"{EV}/reference/{f}", repo)
        shutil.copytree(f"{EV}/seed/backlog", f"{repo}/backlog")
        shutil.copy(f"{EV}/seed/README.md", repo)
        shutil.copy(f"{EV}/seed/CHANGELOG.md", repo)
    if task == "t4":
        sh([sys.executable, f"{EV}/tasks/t4-bugfix/inject_bugs.py", f"{repo}/app.js"])
        for f in glob.glob(f"{EV}/tasks/t4-bugfix/issues/*.md"):
            shutil.copy(f, f"{repo}/backlog/")
    git(repo, "init", "-q", "-b", "main")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "seed")


def prompts(task):
    if task == "t1":
        return [("plan", open(f"{EV}/tasks/t1-plan/prompt.md").read())]
    if task == "t2":
        return [("build", open(f"{EV}/tasks/t2-prototype/prompt.md").read())]
    if task == "t3":
        return [(s, open(f"{EV}/tasks/t3-changes/{s}.md").read()) for s in T3_STEPS]
    return [("fix", open(f"{EV}/tasks/t4-bugfix/prompt.md").read())]


def providers_json(home, a):
    key = {"apiKeyCommand": a.api_key_cmd} if a.api_key_cmd else {}
    cfg = {"providers": [{"name": "ab", "type": "openai", "baseUrl": a.base_url, **key}],
           "models": [{"id": "agent", "wireModel": a.wire_model, "provider": "ab", "name": "agent",
                       "maxPromptTokens": a.max_prompt_tokens, "maxOutputTokens": a.max_output_tokens,
                       "capabilities": {"supports": {"toolCalls": True, "vision": False}}}]}
    p = f"{home}/providers.json"
    json.dump(cfg, open(p, "w"), indent=1)
    return p


def kill_strays(path):
    """Kill processes the agent left running inside its work dir (http servers etc.)."""
    me = os.getpid()
    for pid in os.listdir("/proc"):
        if not pid.isdigit() or int(pid) == me:
            continue
        try:
            if os.readlink(f"/proc/{pid}/cwd").startswith(path):
                os.kill(int(pid), signal.SIGKILL)
        except OSError:
            pass


def copilot_session(repo, home, prompt, a, tag, rundir):
    env = {"COPILOT_HOME": home, "COPILOT_PROVIDERS_CONFIG": providers_json(home, a),
           "COPILOT_AUTO_UPDATE": "false", "NO_COLOR": "1"}
    usage = f"{rundir}/usage-{tag}.json"
    cmd = ["copilot", "-p", prompt, "--model", "ab/agent", "-C", repo,
           "--allow-all-tools", "--no-ask-user", "--no-custom-instructions", "--disable-builtin-mcps",
           "--no-auto-update", "--no-color", "--log-dir", f"{rundir}/logs-{tag}",
           "--share", f"{rundir}/transcript-{tag}.md", "--usage-output-file", usage,
           "--deny-tool", "shell(git push)", "--deny-tool", "shell(sudo)", "--deny-tool", "shell(gh)",
           "--deny-tool", "shell(ssh)"]
    t0 = time.time()
    e = {k: v for k, v in os.environ.items() if not k.startswith("COPILOT_PROVIDER_") and k != "COPILOT_MODEL"}
    e.update(env)
    with open(f"{rundir}/stdout-{tag}.txt", "w") as out:
        p = subprocess.Popen(cmd, cwd=repo, env=e, stdout=out, stderr=subprocess.STDOUT, start_new_session=True)
        try:
            rc = p.wait(timeout=a.timeout)
            timed_out = False
        except subprocess.TimeoutExpired:
            os.killpg(p.pid, signal.SIGTERM)
            time.sleep(10)
            try:
                os.killpg(p.pid, signal.SIGKILL)
            except OSError:
                pass
            rc, timed_out = p.wait(), True
        finally:
            try:
                os.killpg(p.pid, signal.SIGKILL)
            except OSError:
                pass
            kill_strays(os.path.dirname(repo))
    wall = time.time() - t0
    u = None
    try:
        u = json.load(open(usage))
    except Exception:
        pass
    tools = 0
    for ev in glob.glob(f"{home}/session-state/*/events.jsonl"):
        for line in open(ev, errors="replace"):
            if '"tool.execution_start"' in line:
                tools += 1
    return {"step": tag, "rc": rc, "timed_out": timed_out, "wall_s": round(wall, 1), "tool_calls": tools, "usage": u}


# ------------------------------------------------------------------ grading
def pw_tests(app, suites, out_json, shots=None):
    cmd = [PW_PY, f"{EV}/tests/pantrypal_tests.py", app, "--suites", ",".join(suites), "--json", out_json]
    if shots:
        cmd += ["--shots", shots]
    sh(cmd, env=PW_ENV, timeout=900, check=False)
    try:
        return json.load(open(out_json))
    except Exception as e:
        return {"passed": 0, "total": 0, "error": str(e)}


def doc_check(kind, repo, out_json):
    sh(["python3", f"{EV}/tests/check_docs.py", kind, repo, "--json", out_json], timeout=120, check=False)
    try:
        return json.load(open(out_json))
    except Exception as e:
        return {"passed": 0, "total": 0, "score": 0, "error": str(e)}


def grade(rundir, task):
    repo = f"{rundir}/repo"
    g = {}
    if task == "t1":
        g["docs"] = doc_check("plan", repo, f"{rundir}/check-docs.json")
    elif task == "t2":
        g["tests"] = pw_tests(repo, ["base"], f"{rundir}/tests.json", shots=f"{rundir}/shots")
    elif task == "t3":
        # per-step snapshots (commits "after cr1/cr2/cr3") show where it broke
        subj = {}
        for line in git(repo, "log", "--format=%H %s", check=False).stdout.splitlines():
            h, _, s = line.partition(" ")
            subj.setdefault(s, h)  # newest first
        for i, s in enumerate(T3_STEPS):
            snap = f"{rundir}/snap-{s}"
            shutil.rmtree(snap, ignore_errors=True)
            if f"after {s}" not in subj:
                continue
            git(repo, "worktree", "add", "-f", "--detach", snap, subj[f"after {s}"], check=False)
            g[f"tests_{s}"] = pw_tests(snap, ["base"] + T3_STEPS[:i + 1], f"{rundir}/tests-{s}.json")
            git(repo, "worktree", "remove", "--force", snap, check=False)
        g["tests"] = pw_tests(repo, ["base"] + T3_STEPS, f"{rundir}/tests.json", shots=f"{rundir}/shots")
        g["docs"] = doc_check("t3", repo, f"{rundir}/check-docs.json")
    else:
        g["tests"] = pw_tests(repo, ["base"], f"{rundir}/tests.json", shots=f"{rundir}/shots")
        g["docs"] = doc_check("t4", repo, f"{rundir}/check-docs.json")
    root = git(repo, "rev-list", "--max-parents=0", "HEAD").stdout.strip()
    g["diffstat"] = git(repo, "diff", "--shortstat", root, "HEAD", check=False).stdout.strip()
    json.dump(g, open(f"{rundir}/grade.json", "w"), indent=1)
    return g


def summarize(g):
    parts = []
    if "tests" in g:
        parts.append(f'tests {g["tests"].get("passed")}/{g["tests"].get("total")}')
    if "docs" in g:
        parts.append(f'docs {g["docs"].get("passed")}/{g["docs"].get("total")}')
    return ", ".join(parts)


# ------------------------------------------------------------------ run
def cmd_run(a):
    base = f"{a.out}/runs/{a.label}"
    os.makedirs(base, exist_ok=True)
    tasks = a.tasks.split(",")
    for rep in range(1, a.reps + 1):
        for task in tasks:
            rundir = f"{base}/{task}-r{rep}"
            if os.path.exists(f"{rundir}/done.json"):
                log("skip", a.label, task, rep, "(done)")
                continue
            hu = getattr(a, "health_url", None)
            if hu and not http_ok(hu, timeout=10):
                raise RuntimeError(f"endpoint unhealthy ({hu}); stopping {a.label}")
            shutil.rmtree(rundir, ignore_errors=True)
            os.makedirs(rundir)
            work = f"/tmp/pp-ab/{a.label}-{task}-r{rep}"
            shutil.rmtree(work, ignore_errors=True)
            repo, home = f"{work}/repo", f"{work}/home"
            os.makedirs(home)
            seed_repo(task, repo)
            log("==", a.label, task, f"r{rep}", "start")
            sessions = []
            for tag, prompt in prompts(task):
                s = copilot_session(repo, home, prompt, a, tag, rundir)
                git(repo, "add", "-A", check=False)
                git(repo, "commit", "-q", "--allow-empty", "-m", f"after {tag}", check=False)
                tok = (s["usage"] or {})
                log("  ", tag, f'rc={s["rc"]} timeout={s["timed_out"]} {s["wall_s"]}s tools={s["tool_calls"]}',
                    json.dumps(tok)[:300])
                sessions.append(s)
            shutil.copytree(repo, f"{rundir}/repo", symlinks=True)
            g = grade(rundir, task)
            meta = {"label": a.label, "task": task, "rep": rep, "base_url": a.base_url, "wire_model": a.wire_model,
                    "sessions": sessions, "wall_s": round(sum(s["wall_s"] for s in sessions), 1),
                    "finished": time.strftime("%FT%TZ", time.gmtime())}
            json.dump(meta, open(f"{rundir}/done.json", "w"), indent=1)
            log("==", a.label, task, f"r{rep}", "done", f'{meta["wall_s"]}s', summarize(g))
            shutil.rmtree(work, ignore_errors=True)


def cmd_grade(a):
    for d in sorted(glob.glob(f"{a.out}/runs/*/*-r*")):
        if os.path.exists(f"{d}/repo"):
            task = os.path.basename(d).split("-")[0]
            log(d, summarize(grade(d, task)))


# ------------------------------------------------------------------ judge
JUDGE_RUBRIC = {
    "t1": ("product planning: a PRD, a roadmap and a backlog written from brief.md",
           ["faithful to the brief and its hard constraints", "sound MVP scoping and prioritisation",
            "realistic roadmap and sizing for 2 devs / 8 weeks", "clear, testable acceptance criteria",
            "useful risks, open questions and metrics"]),
    "t2": ("a first web prototype built from spec.md (screenshots in shots/, source in repo/)",
           ["visual design and polish", "mobile usability and accessibility", "code quality and structure",
            "fidelity to spec.md", "README usefulness"]),
    "t3": ("three change requests (edit item, CSV export, configurable expiring window) applied to an existing "
           "prototype, plus backlog/changelog/spec bookkeeping and a new follow-up issue. diff.patch is the full change",
           ["correctness and completeness of the features", "code quality and consistency with the existing code",
            "UX of the new features", "quality of the bookkeeping (Resolution notes, CHANGELOG, spec.md)",
            "quality of the new notifications issue"]),
    "t4": ("fixing six reported bugs (backlog/PP-101..PP-106) in an existing prototype. diff.patch is the full change",
           ["root causes found and fixed (not symptoms)", "focused, minimal and clean changes",
            "no regressions or unrelated churn", "quality of the Resolution notes", "CHANGELOG entry"]),
}


def packet_side(rundir, task, dst):
    repo = f"{rundir}/repo"
    os.makedirs(dst)
    ign = shutil.ignore_patterns(".git", "node_modules", "*.png", "*.jpg")
    shutil.copytree(repo, f"{dst}/repo", ignore=ign)
    if os.path.isdir(f"{rundir}/shots"):
        shutil.copytree(f"{rundir}/shots", f"{dst}/shots")
    if task in ("t3", "t4"):
        root = git(repo, "rev-list", "--max-parents=0", "HEAD").stdout.strip()
        open(f"{dst}/diff.patch", "w").write(git(repo, "diff", root, "HEAD", check=False).stdout)


def judge_prompt(task):
    what, axes = JUDGE_RUBRIC[task]
    ax = "\n".join(f"- {x}" for x in axes)
    ctx = "brief.md (and spec.md where present) in the context/ folder are the inputs both agents were given."
    return f"""You are judging two anonymous AI coding agents, A and B, who got the same task: {what}.
{ctx} Their results are in the folders A/ and B/. Read the inputs and both results carefully
(use the view tool; look at screenshots where present). Do not run or modify anything.

Score each side 1-10 on every axis:
{ax}
Then pick the overall winner, or "tie" only if they are genuinely equivalent. Ignore length
for its own sake; judge usefulness for a small product team.

Finish with exactly one fenced ```json block and nothing after it:
{{"axes": {{"<axis>": {{"A": n, "B": n}}, ...}}, "winner": "A"|"B"|"tie", "confidence": "low"|"medium"|"high",
 "reasons": "<= 120 words"}}"""


def run_judge(pdir, task, model, timeout, home):
    cmd = ["copilot", "-p", judge_prompt(task), "--model", model, "-C", pdir,
           "--available-tools", "view", "glob", "grep", "--allow-all-tools", "--no-ask-user",
           "--no-custom-instructions", "--disable-builtin-mcps", "--no-auto-update", "--no-color",
           "--share", f"{pdir}/judge-transcript.md", "--usage-output-file", f"{pdir}/judge-usage.json"]
    env = dict(os.environ, COPILOT_AUTO_UPDATE="false")
    for k in ("COPILOT_PROVIDERS_CONFIG", "COPILOT_PROVIDER_BASE_URL", "COPILOT_MODEL"):
        env.pop(k, None)
    if home:
        env["COPILOT_HOME"] = home
    r = subprocess.run(cmd, cwd=pdir, env=env, capture_output=True, text=True, timeout=timeout)
    open(f"{pdir}/judge-stdout.txt", "w").write(r.stdout + r.stderr)
    m = re.findall(r"```json\s*(\{.*?\})\s*```", r.stdout, re.S)
    if not m:
        return None
    try:
        return json.loads(m[-1])
    except json.JSONDecodeError:
        return None


def labels_present(out):
    """Labels with at least one finished run, q4/q6/q8 first in that order."""
    have = {os.path.basename(os.path.dirname(os.path.dirname(f)))
            for f in glob.glob(f"{out}/runs/*/*-r*/done.json")}
    return [l for l in LABEL_ORDER if l in have] + sorted(have - set(LABEL_ORDER))


def judge_pairs(a):
    if a.pairs:
        return [tuple(p.split(":")) for p in a.pairs.split(",")]
    return list(itertools.combinations(labels_present(a.out), 2))


def cmd_judge(a):
    for x, y in judge_pairs(a):
        judge_pair(a, x, y)


def judge_pair(a, la, lb):
    jdir = f"{a.out}/judge/{la}-vs-{lb}"
    os.makedirs(jdir, exist_ok=True)
    pairs = []
    for d in sorted(glob.glob(f"{a.out}/runs/{la}/*-r*")):
        name = os.path.basename(d)
        if os.path.exists(f"{a.out}/runs/{lb}/{name}/done.json") and os.path.exists(f"{d}/done.json"):
            pairs.append(name)
    for name in pairs:
        task = name.split("-")[0]
        if a.tasks and task not in a.tasks.split(","):
            continue
        res_path = f"{jdir}/{name}.json"
        if os.path.exists(res_path) and not a.force:
            try:
                prev = json.load(open(res_path))
            except (OSError, ValueError):
                prev = {}
            if prev.get("labels") == [la, lb] and prev.get("judge_model") == a.judge_model:
                log("judge skip", la, lb, name)
                continue
        verdicts = []
        for order in ((la, lb), (lb, la)):
            pdir = f"{jdir}/{name}-{order[0]}-first"
            shutil.rmtree(pdir, ignore_errors=True)
            os.makedirs(f"{pdir}/context")
            shutil.copy(f"{EV}/brief.md", f"{pdir}/context/")
            if task != "t1":
                shutil.copy(f"{EV}/spec.md", f"{pdir}/context/")
            packet_side(f"{a.out}/runs/{order[0]}/{name}", task, f"{pdir}/A")
            packet_side(f"{a.out}/runs/{order[1]}/{name}", task, f"{pdir}/B")
            git(pdir, "init", "-q", check=False)
            v = run_judge(pdir, task, a.judge_model, a.timeout, a.judge_home)
            w = (v or {}).get("winner")
            label = {"A": order[0], "B": order[1]}.get(w, "tie" if w == "tie" else None)
            log("judge", name, "order", "/".join(order), "->", w, "=", label)
            verdicts.append({"order": list(order), "verdict": v, "winner_label": label})
        labels = [x["winner_label"] for x in verdicts]
        final = labels[0] if labels[0] == labels[1] and labels[0] else "tie/inconsistent"
        with open(res_path + ".tmp", "w") as f:
            json.dump({"pair": name, "task": task, "labels": [la, lb], "judge_model": a.judge_model,
                       "verdicts": verdicts, "final": final}, f, indent=1)
        os.replace(res_path + ".tmp", res_path)
        log("judge", la, "vs", lb, name, "FINAL", final)


# ------------------------------------------------------------------ report
def load_runs(out, label):
    rows = {}
    for d in sorted(glob.glob(f"{out}/runs/{label}/*-r*")):
        if not os.path.exists(f"{d}/done.json"):
            continue
        m = json.load(open(f"{d}/done.json"))
        g = json.load(open(f"{d}/grade.json")) if os.path.exists(f"{d}/grade.json") else {}
        rows[os.path.basename(d)] = (m, g)
    return rows


def usage_tokens(sessions):
    tot = {"requests": 0, "inputTokens": 0, "cacheReadTokens": 0, "outputTokens": 0, "api_s": 0}
    for s in sessions:
        u = s.get("usage") or {}
        tot["api_s"] += round((u.get("totalApiDurationMs") or 0) / 1000)
        for mm in (u.get("modelMetrics") or {}).values():
            tot["requests"] += (mm.get("requests") or {}).get("count", 0)
            for k in ("inputTokens", "cacheReadTokens", "outputTokens"):
                tot[k] += (mm.get("usage") or {}).get(k, 0)
    return tot


def _flat(d, p=""):
    out = {}
    if isinstance(d, dict):
        for k, v in d.items():
            out.update(_flat(v, f"{p}{k}."))
    elif isinstance(d, list):
        for i, v in enumerate(d):
            out.update(_flat(v, f"{p}{i}."))
    else:
        out[p.rstrip(".")] = d
    return out


def cmd_report(a):
    labels = a.labels.split(",") if a.labels else labels_present(a.out)
    data = {l: load_runs(a.out, l) for l in labels}
    L = [f"# PantryPal agentic A/B: {' vs '.join(labels)}", "",
         f"Generated {time.strftime('%F %TZ', time.gmtime())} from {a.out}. Harness: Copilot CLI "
         "(BYOK, isolated COPILOT_HOME), tasks in evals/pantrypal-agentic/.", "",
         "## Per run", "", "| run | " + " | ".join(labels) + " |", "|---|" + "---|" * len(labels)]
    names = sorted({n for l in labels for n in data[l]})
    for n in names:
        cells = []
        for l in labels:
            if n not in data[l]:
                cells.append("—")
                continue
            m, g = data[l][n]
            to = sum(s["timed_out"] for s in m["sessions"])
            cells.append(f'{summarize(g)}; {m["wall_s"] / 60:.1f} min' + (f"; {to} TIMEOUT" if to else ""))
        L.append(f"| {n} | " + " | ".join(cells) + " |")
    L += ["", "## Totals", "", "| label | tests passed | doc checks passed | agent wall time | timeouts |", "|---|---|---|---|---|"]
    for l in labels:
        tp = tt = dp = dtot = 0
        wall = to = 0
        for m, g in data[l].values():
            tp += g.get("tests", {}).get("passed", 0)
            tt += g.get("tests", {}).get("total", 0)
            dp += g.get("docs", {}).get("passed", 0)
            dtot += g.get("docs", {}).get("total", 0)
            wall += m["wall_s"]
            to += sum(s["timed_out"] for s in m["sessions"])
        L.append(f"| {l} | {tp}/{tt} | {dp}/{dtot} | {wall / 3600:.2f} h | {to} |")
    L += ["", "## T3 per-step tests (base + CRs so far)", ""]
    for l in labels:
        for n, (m, g) in sorted(data[l].items()):
            if n.startswith("t3"):
                st = ", ".join(f'{s} {g.get("tests_" + s, {}).get("passed", "?")}/{g.get("tests_" + s, {}).get("total", "?")}'
                               for s in T3_STEPS)
                L.append(f"- {l} {n}: {st}")
    L += ["", "## Agent effort (summed over sessions; Copilot --usage-output-file)", "",
          "| label | run | requests | input tok | cached | output tok | model time | tool calls | output tok/s |",
          "|---|---|---|---|---|---|---|---|---|"]
    for l in labels:
        for n, (m, g) in sorted(data[l].items()):
            u = usage_tokens(m["sessions"])
            tc = sum(s.get("tool_calls", 0) for s in m["sessions"])
            rate = u["outputTokens"] / u["api_s"] if u["api_s"] else 0
            L.append(f'| {l} | {n} | {u["requests"]} | {u["inputTokens"]} | {u["cacheReadTokens"]} | '
                     f'{u["outputTokens"]} | {u["api_s"] / 60:.1f} min | {tc} | {rate:.1f} |')
    for x, y in itertools.combinations(labels, 2):
        jf = sorted(glob.glob(f"{a.out}/judge/{x}-vs-{y}/*.json"))
        rows, wins, models = [], {}, set()
        for f in jf:
            try:
                j = json.load(open(f))
            except (OSError, ValueError):
                continue
            v = j["verdicts"]
            rows.append(f'| {j["pair"]} | {v[0]["winner_label"]} | {v[1]["winner_label"]} | **{j["final"]}** |')
            wins[j["final"]] = wins.get(j["final"], 0) + 1
            models.add(j["judge_model"])
        if rows:
            L += ["", f"## Blind pairwise judge: {x} vs {y} (both orders; a win needs both to agree)", "",
                  "| run | order 1 | order 2 | final |", "|---|---|---|---|"] + rows
            L += ["", "Tally: " + ", ".join(f"{k} {v}" for k, v in sorted(wins.items())),
                  f"Judge model: {', '.join(sorted(models))}"]
    open(f"{a.out}/RESULTS.md", "w").write("\n".join(L) + "\n")
    print("\n".join(L))


# ------------------------------------------------------------------ window
FLASH = f"{AI}/models/qwen3.8-flash-next"
# label -> unsloth dir, shard sizes (bytes), Strata pack, --resident-budget-gib (None = default arena).
# The Q4 sizes are our 2026-10-23 download (production `flash`), not the 2026-11-04 re-upload.
QUANTS = {
    "q4": ("UD-Q4_K_XL", {1: 10946624, 2: 49859583136, 3: 49376141504, 4: 12087983520}, "ud-q4_k_xl", None),
    "q6": ("UD-Q6_K_XL", {1: 10946624, 2: 682434912, 3: 54400261312, 4: 49814108512, 5: 49419317344,
                          6: 14838313984}, "ud-q6_k_xl", 80),
    "q8": ("Q8_0", {1: 10946624, 2: 682434912, 3: 54400261312, 4: 49446841216, 5: 49668930400,
                    6: 34015618784}, "q8_0", 80),
}
LABEL_ORDER = ["q4", "q6", "q8"]


def shard(label, n):
    d, sizes, _, _ = QUANTS[label]
    return f"{FLASH}/unsloth/{d}/Qwen3.8-Flash-Next-{d}-{n:05d}-of-{len(sizes):05d}.gguf"


def strata_config(label, port, conv_mib=None):
    """Production config/strata/flash.json, changed only where the quant needs it. Vision is
    dropped for all quants (Copilot sends no images; saves RAM next to the budget arena)."""
    c = json.load(open(f"{AI}/config/strata/flash.json"))
    a = c["args"]
    if "--vision" in a:
        a.remove("--vision")
    c.pop("vision", None)
    _, _, pack, budget = QUANTS[label]
    a[a.index("--pack") + 1] = f"{FLASH}/strata/packs/{pack}"
    a[a.index("--native") + 1] = shard(label, 1)
    c["tokenizer"] = f"{FLASH}/strata/packs/{pack}/tokenizer"
    if budget:
        a += ["--resident-budget-gib", str(budget)]  # Q6/Q8 experts don't fit the default RAM arena (ADR-0032)
    if conv_mib:
        a[a.index("--conversation-cache-mib") + 1] = str(conv_mib)
    c["model_name"] = "flash"
    c["port"] = port
    c["log"] = f"{OUT}/strata-{label}.log"
    p = f"{OUT}/strata-{label}.json"
    json.dump(c, open(p, "w"), indent=1)
    return p


def http_ok(url, timeout=3):
    try:
        with urllib.request.urlopen(url, timeout=timeout) as r:
            return r.status == 200
    except Exception:
        return False


def vram_used(idx=(1, 2)):
    r = sh(["nvidia-smi", "--query-gpu=index,memory.used", "--format=csv,noheader,nounits"], check=False,
           env={"CUDA_DEVICE_ORDER": "PCI_BUS_ID"})
    used = {}
    for line in r.stdout.splitlines():
        i, m = [x.strip() for x in line.split(",")]
        used[int(i)] = int(m)
    return {i: used.get(i) for i in idx}


class Guard(threading.Thread):
    """Keep llama-swap from loading anything onto the V100s during the window. Unloads every
    running model except the idx0 ones (small/small-uncensored stay; the status keeper re-warms
    `small` and it doesn't touch the V100s)."""
    KEEP = {"small", "small-uncensored"}

    def __init__(self):
        super().__init__(daemon=True)
        self.stop = threading.Event()

    def run(self):
        while not self.stop.is_set():
            try:
                with urllib.request.urlopen("http://127.0.0.1:9090/running", timeout=5) as r:
                    running = json.load(r).get("running", [])
                for m in running:
                    if self.stop.is_set():
                        break
                    if m.get("model") not in self.KEEP:
                        req = urllib.request.Request(f"http://127.0.0.1:9090/api/models/unload/{m['model']}",
                                                     method="POST")
                        urllib.request.urlopen(req, timeout=30).read()
                        log("guard: unloaded", m.get("model"))
            except Exception as e:
                log("guard error", e)
            self.stop.wait(4)


def xid_count():
    r = sh(["journalctl", "-k", "--no-pager", "-q", "--since", "-30d"], check=False, timeout=120)
    return len(re.findall(r"NVRM: Xid", r.stdout))


def port_in_use(port):
    with socket.socket() as s:
        s.settimeout(2)
        return s.connect_ex(("127.0.0.1", port)) == 0


class ServerStuck(RuntimeError):
    """The V100s didn't free up after stopping Strata: don't start anything else on them."""


def serve(label, port, conv_mib=None):
    cfg = strata_config(label, port, conv_mib)
    for attempt in range(30):
        # A leftover listener would answer /health and we'd grade the wrong quant.
        if port_in_use(port):
            raise ServerStuck(f"port {port} already in use before starting {label}")
        p = subprocess.Popen([f"{AI}/scripts/gpu-preflight.py", "--gpus", "1,2", "--",
                              f"{AI}/scripts/strata-serve-port.sh", cfg, str(port)],
                             stdout=open(f"{OUT}/serve-{label}.out", "a"), stderr=subprocess.STDOUT,
                             start_new_session=True, env=dict(os.environ, CUDA_DEVICE_ORDER="PCI_BUS_ID"))
        ACTIVE.append(p)
        try:
            t0 = time.time()
            while time.time() - t0 < 1200:
                if p.poll() is not None:
                    break
                if http_ok(f"http://127.0.0.1:{port}/health") and p.poll() is None:
                    log("strata", label, "ready in", round(time.time() - t0), "s; VRAM", vram_used())
                    os.makedirs(f"{OUT}/runs/{label}", exist_ok=True)
                    shutil.copy(cfg, f"{OUT}/runs/{label}/strata-config.json")
                    return p
                time.sleep(5)
            rc = p.poll()
        except BaseException:
            try:
                stop_server(p)
            except Exception as e:  # keep the original exception (e.g. SIGTERM) propagating
                log("cleanup stop_server:", e)
            raise
        # rc 75 = gpu-preflight refused (ComfyUI mid-render): nothing of ours is on the GPUs and
        # ComfyUI legitimately holds VRAM, so don't demand they drain.
        stop_server(p, drain=rc != 75)
        if rc == 75:
            log("strata", label, "preflight: ComfyUI busy, retry in 60 s")
            time.sleep(60)
            continue
        raise RuntimeError(f"strata {label} failed to start (rc={rc}); see {OUT}/serve-{label}.out")
    raise RuntimeError("ComfyUI stayed busy for 30 min")


def stop_server(p, drain=True):
    """Stop a Strata process group and (drain=True) wait for the V100s to free up. Raises
    ServerStuck if they don't, so the caller won't start the next quant on top of it."""
    if p in ACTIVE:
        ACTIVE.remove(p)
    try:
        os.killpg(p.pid, signal.SIGTERM)  # Strata ignores SIGINT
    except OSError:
        pass
    for _ in range(60):
        if p.poll() is not None:
            break
        time.sleep(2)
    # The group can outlive the leader (e.g. gpu-preflight exec chain), so SIGKILL it regardless.
    try:
        os.killpg(p.pid, signal.SIGKILL)
    except OSError:
        pass
    if not drain:
        return
    for _ in range(60):
        v = vram_used()
        if all((x or 0) < 1000 for x in v.values()):
            log("strata stopped; VRAM", v)
            return
        time.sleep(2)
    v = vram_used()
    log("strata stopped but V100s still busy; VRAM", v)
    raise ServerStuck(f"V100s still hold memory after stopping Strata: {v}")


def wait_until_et(hhmm):
    tz = ZoneInfo("America/New_York")
    now = dt.datetime.now(tz)
    h, m = map(int, hhmm.split(":"))
    t = now.replace(hour=h, minute=m, second=0, microsecond=0)
    if t <= now:
        t += dt.timedelta(days=1)
    log(f"waiting until {t.isoformat()} ({(t - now).total_seconds() / 3600:.1f} h)")
    time.sleep((t - now).total_seconds())


def preflight_checks(labels, port):
    problems = []
    for label in labels:
        if label not in QUANTS:
            problems.append(f"unknown label {label!r} (known: {', '.join(QUANTS)})")
            continue
        _, sizes, pack, _ = QUANTS[label]
        for n, size in sizes.items():
            f = shard(label, n)
            if not os.path.exists(f) or os.path.getsize(f) != size:
                problems.append(f"{label} shard {n} missing or wrong size")
        for need in ("index.txt", "dense.bin", "tokenizer/tokenizer.json"):
            if not os.path.exists(f"{FLASH}/strata/packs/{pack}/{need}"):
                problems.append(f"{label} strata pack incomplete ({need})")
    if port_in_use(port):
        problems.append(f"port {port} already in use")
    # Both V100s: a training job holding one (GPU lease, ADR-0052) would OOM Strata.
    try:
        sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
        import gpu_lease
        for gpu in ("1", "2"):
            lease = gpu_lease.active(gpu)
            if lease:
                problems.append(f"GPU {gpu} is reserved for {gpu_lease.describe(lease)}")
    except ImportError:
        problems.append("can't import scripts/gpu_lease.py to check GPU leases")
    finally:
        sys.path.pop(0)
    if not shutil.which("copilot"):
        problems.append("copilot CLI not on PATH")
    for line in open("/proc/meminfo"):
        if line.startswith("MemAvailable"):
            gib = int(line.split()[1]) / 2**20
            if gib < 90:
                problems.append(f"MemAvailable {gib:.0f} GiB < 90")
    return problems


def restore_daily():
    """Put production back: `set daily` warms coding + chat + small (up to 600 s each), retried
    once if any warm failed. Each step is isolated so one failure can't skip the others."""
    for attempt in (1, 2):
        try:
            r = sh(["python3", f"{AI}/scripts/llama-swap-mode.py", "--json", "set", "daily"],
                   check=False, timeout=2400)
            res = json.loads(r.stdout) if r.returncode == 0 else {}
            warmed = res.get("warmed") or {}
            want = set(res.get("warm") or [])
            log("set daily rc", r.returncode, "warmed", warmed, r.stderr[-300:])
            if r.returncode == 0 and res.get("mode") == "daily" and want and set(warmed) == want \
                    and all(v is True for v in warmed.values()):
                return True
        except Exception as e:
            log("set daily attempt", attempt, "error", e)
        time.sleep(30)
    log("WARNING: daily models not fully restored - check llama-swap")
    return False


def cmd_window(a):
    labels = a.order.split(",")
    def on_term(*_):
        signal.signal(signal.SIGTERM, signal.SIG_IGN)  # a 2nd TERM mustn't cut the restore short
        sys.exit("SIGTERM")  # run the finally blocks
    signal.signal(signal.SIGTERM, on_term)
    probs = preflight_checks(labels, a.port)
    if probs:
        sys.exit("preflight failed: " + "; ".join(probs))
    if a.not_before:
        wait_until_et(a.not_before)
    x0 = xid_count()
    log("window open; order", labels, "Xid(30d) before", x0)
    guard = Guard()
    guard.start()
    stuck = None
    try:
        time.sleep(10)
        for label in labels:
            try:
                p = serve(label, a.port)
            except ServerStuck:
                raise
            except RuntimeError as e:
                # Q8's 80 GiB budget arena + the 16 GiB conversation cache was never load-tested
                # together; halve the cache once rather than lose the night.
                log("strata", label, "failed:", e, "- retrying with an 8 GiB conversation cache")
                try:
                    p = serve(label, a.port, conv_mib=8192)
                except ServerStuck:
                    raise
                except RuntimeError as e2:
                    log("strata", label, "failed again, skipping this label:", e2)
                    continue
            try:
                ra = argparse.Namespace(**vars(a))
                ra.label = label
                ra.base_url = f"http://127.0.0.1:{a.port}/v1"
                ra.wire_model = "flash"
                ra.api_key_cmd = None
                ra.health_url = f"http://127.0.0.1:{a.port}/health"
                cmd_run(ra)
            except Exception as e:
                log("run", label, "aborted:", e)
            finally:
                try:
                    stop_server(p)
                except ServerStuck as e:  # don't let this mask a SIGTERM already propagating
                    stuck = e
            if stuck:
                break
    except ServerStuck as e:
        stuck = e
    finally:
        guard.stop.set()
        guard.join(120)  # an in-flight unload can take up to 30 s; don't race the daily warm
        for p in list(ACTIVE):
            try:
                stop_server(p)
            except Exception as e:
                stuck = stuck or e
                log("cleanup stop_server:", e)
        if guard.is_alive():
            log("WARNING: guard thread still alive; NOT restoring daily (it would unload it). "
                "Run: scripts/llama-swap-mode.py set daily")
        else:
            log("restoring daily")
            restore_daily()
        try:
            v = sh([f"{AI}/scripts/verify-gpu-state.sh"], check=False, timeout=300)
            log("verify-gpu-state rc", v.returncode, v.stdout[-400:])
        except Exception as e:
            log("verify-gpu-state error", e)
        try:
            log("Xid(30d) after", xid_count(), "before", x0)
        except Exception as e:
            log("xid count error", e)
    if stuck:
        log("window aborted:", stuck)
        cmd_report(argparse.Namespace(out=a.out, labels=None))
        sys.exit(f"window aborted: {stuck}")
    # Judge every pair of labels that has runs, including ones from earlier windows (results are
    # cached per pair, so a second night only judges the new pairs).
    if not a.no_judge:
        ja = argparse.Namespace(out=a.out, pairs=None, judge_model=a.judge_model,
                                timeout=1800, tasks=None, force=False, judge_home=None)
        try:
            cmd_judge(ja)
        except Exception as e:
            log("judge failed", e)
    cmd_report(argparse.Namespace(out=a.out, labels=None))


def main():
    global LOG, OUT
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--out", default=OUT)
    sp = ap.add_subparsers(dest="cmd", required=True)

    def run_args(p):
        p.add_argument("--reps", type=int, default=2)
        p.add_argument("--tasks", default=",".join(TASKS))
        p.add_argument("--timeout", type=int, default=3600, help="per Copilot session (s)")
        p.add_argument("--max-prompt-tokens", type=int, default=262144)
        p.add_argument("--max-output-tokens", type=int, default=32768)

    r = sp.add_parser("run")
    r.add_argument("--label", required=True)
    r.add_argument("--base-url", required=True)
    r.add_argument("--wire-model", default="flash")
    r.add_argument("--api-key-cmd", default=None, help="e.g. for LiteLLM: sed -n s/^LITELLM_MASTER_KEY=//p /srv/ai/docker/.env")
    run_args(r)
    sp.add_parser("grade")
    j = sp.add_parser("judge")
    j.add_argument("--pairs", default=None, help="e.g. q4:q6,q6:q8 (default: every pair of labels with runs)")
    j.add_argument("--judge-model", default="claude-opus-5.5")
    j.add_argument("--judge-home", default=None, help="COPILOT_HOME for the judge (default: yours)")
    j.add_argument("--tasks", default=None)
    j.add_argument("--timeout", type=int, default=1800)
    j.add_argument("--force", action="store_true")
    rp = sp.add_parser("report")
    rp.add_argument("--labels", default=None, help="default: every label with runs")
    w = sp.add_parser("window")
    w.add_argument("--order", default="q8,q6,q4", help="slowest first so it lands inside quiet hours")
    w.add_argument("--port", type=int, default=8095)
    w.add_argument("--not-before", default=None, help="HH:MM America/New_York to start (e.g. 02:00)")
    w.add_argument("--judge-model", default="claude-opus-5.5")
    w.add_argument("--no-judge", action="store_true")
    run_args(w)
    a = ap.parse_args()
    OUT = a.out
    os.makedirs(a.out, exist_ok=True)
    LOG = f"{a.out}/agentic-ab.log"
    {"run": cmd_run, "grade": cmd_grade, "judge": cmd_judge, "report": cmd_report, "window": cmd_window}[a.cmd](a)


if __name__ == "__main__":
    main()
