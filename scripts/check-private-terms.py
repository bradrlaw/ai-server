#!/usr/bin/env python3
"""Block private names (personal LoRAs, trigger words, datasets, jobs) from reaching GitHub.

The repo is public. This checker never stores or prints the terms themselves: they come from
untracked sources and every hit is printed masked.

Term sources (all local, never tracked):
  1. $GIT_DIR/info/private-terms         one term per line, '#' comments (edit by hand)
  2. ai-toolkit: dataset folder names, job output folder names, and job names, trigger words
     and dataset folders from the UI database (aitk_db.db, read-only)
  3. ComfyUI LoRA file names (comfyui/models/loras/**, stem only, >= 6 chars)
  $GIT_DIR/info/private-terms-allow lists terms to ignore (false positives).

Matching is case-insensitive. Manual and ai-toolkit terms also match with separators removed
("my-lora 50" matches "mylora50"); LoRA stems match literally.

Modes:
  --staged          staged paths + full contents of staged files (pre-commit hook)
  --msg FILE        a commit message file (commit-msg hook)
  --push            refs on stdin in pre-push format: every new commit's message, paths, blobs
  --rev A..B        same as --push for a revision range
  --all             every commit message, path and blob in the whole history
  --text            text on stdin (check PR/issue bodies before `gh pr create`)
  --gh [REPO]       all PR/issue titles, bodies, comments and review comments on GitHub
  --list-sources    print how many terms each source contributes (no terms)
Exit status: 0 clean, 1 hits found, 2 usage/setup error.
"""
import json
import os
import re
import sqlite3
import subprocess
import sys

AI = os.environ.get("AI_ROOT", "/srv/ai")
AITK = os.path.join(AI, "ai-toolkit")
LORA_DIR = os.path.join(AI, "comfyui/models/loras")
MIN_LEN = 4
MIN_LORA_LEN = 6
MAX_BLOB = 200 * 1024 * 1024


def git(*args, inp=None, check=True):
    r = subprocess.run(["git", *args], input=inp, capture_output=True, check=False)
    if check and r.returncode:
        sys.exit(f"check-private-terms: git {' '.join(args)} failed: {r.stderr.decode(errors='replace').strip()}")
    return r.stdout


def git_dir():
    return git("rev-parse", "--git-common-dir").decode().strip()


def read_list(path):
    try:
        with open(path, encoding="utf-8") as f:
            return [l.strip() for l in f if l.strip() and not l.lstrip().startswith("#")]
    except FileNotFoundError:
        return []


def aitk_terms():
    out = []
    for sub in ("datasets", "output"):
        d = os.path.join(AITK, sub)
        if os.path.isdir(d):
            out += [n for n in os.listdir(d) if not n.startswith(".")]
    db = os.path.join(AITK, "aitk_db.db")
    if os.path.exists(db):
        try:
            c = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
            for name, cfg in c.execute("select name, job_config from Job"):
                out.append(name)
                try:
                    for p in json.loads(cfg)["config"]["process"]:
                        if p.get("trigger_word"):
                            out.append(p["trigger_word"])
                        for ds in p.get("datasets", []):
                            fp = ds.get("folder_path", "")
                            if fp:
                                out.append(os.path.basename(fp.rstrip("/")))
                except (KeyError, TypeError, ValueError):
                    pass
            c.close()
        except sqlite3.Error as e:
            print(f"check-private-terms: warning: can't read {db}: {e}", file=sys.stderr)
    return out


def lora_terms():
    out = []
    for root, _, files in os.walk(LORA_DIR):
        for f in files:
            stem, ext = os.path.splitext(f)
            if ext in (".safetensors", ".pt", ".ckpt", ".bin", ".gguf") and len(stem) >= MIN_LORA_LEN:
                out.append(stem)
    return out


def squash(s):
    return re.sub(r"[^a-z0-9]", "", s.lower())


class Terms:
    def __init__(self):
        gd = git_dir()
        allow = {t.lower() for t in read_list(os.path.join(gd, "info", "private-terms-allow"))}
        self.sources = {
            "manual": read_list(os.path.join(gd, "info", "private-terms")),
            "ai-toolkit": aitk_terms(),
            "lora": lora_terms(),
        }
        self.literal, self.squashed = {}, {}
        for src, terms in self.sources.items():
            for t in terms:
                lt = t.lower()
                if len(lt) < MIN_LEN or lt in allow:
                    continue
                self.literal.setdefault(lt, src)
                if src != "lora" and len(squash(t)) >= MIN_LEN:
                    self.squashed.setdefault(squash(t), src)
        if not self.literal:
            sys.exit("check-private-terms: no terms loaded; refusing to pass. "
                     f"Add terms to {os.path.join(gd, 'info', 'private-terms')}")
        # Byte patterns so blobs (incl. PNG tEXt metadata) are scanned without decoding.
        self.lit_re = re.compile(b"|".join(re.escape(t.encode()) for t in
                                           sorted(self.literal, key=len, reverse=True)))
        self.sq_terms = sorted(self.squashed, key=len, reverse=True)

    def find(self, data):
        if isinstance(data, str):
            data = data.encode("utf-8", "replace")
        low = data.lower()
        hits = {m.group().decode() for m in self.lit_re.finditer(low)}
        if self.sq_terms and len(low) < 20 * 1024 * 1024:
            sq = re.sub(rb"[^a-z0-9]", b"", low)
            hits |= {t for t in self.sq_terms if t.encode() in sq}
        return hits


def mask(t):
    return f"{t[:3]}…({len(t)} chars)"


class Report:
    def __init__(self, terms):
        self.terms, self.n = terms, 0

    def check(self, where, data):
        for t in sorted(self.terms.find(data)):
            src = self.terms.literal.get(t) or self.terms.squashed.get(t, "?")
            print(f"PRIVATE TERM {mask(t)} [{src}] in {where}")
            self.n += 1


def blob_batch(rep, items):
    """items: list of (where, blob_sha). Scans blob contents via one cat-file process."""
    if not items:
        return
    p = subprocess.Popen(["git", "cat-file", "--batch"], stdin=subprocess.PIPE, stdout=subprocess.PIPE)
    for where, sha in items:
        p.stdin.write(sha.encode() + b"\n")
        p.stdin.flush()
        hdr = p.stdout.readline().split()
        if len(hdr) < 3 or hdr[1] != b"blob":
            continue
        size = int(hdr[2])
        data = p.stdout.read(size)
        p.stdout.read(1)
        if size <= MAX_BLOB:
            rep.check(where, data)
    p.stdin.close()
    p.wait()


def scan_commits(rep, revs):
    shas = git("rev-list", *revs).decode().split()
    for c in shas:
        short = c[:9]
        rep.check(f"commit {short} message", git("log", "-1", "--format=%an%n%ae%n%B", c))
        out = git("diff-tree", "-r", "-z", "--no-commit-id", "--root", "--diff-filter=AMRC", c)
        f = out.split(b"\0")
        items, i = [], 0
        while i < len(f) - 1:
            meta = f[i].decode().split()
            if not meta:
                i += 1
                continue
            status = meta[4]
            path = f[i + 1].decode(errors="replace")
            i += 2
            if status[0] in "RC":
                path = f[i].decode(errors="replace")
                i += 1
            rep.check(f"commit {short} path", path)
            items.append((f"commit {short} {path}", meta[3]))
        blob_batch(rep, items)
    return len(shas)


def push_revs(stdin):
    revs = []
    zero = "0" * 40
    for line in stdin.read().splitlines():
        parts = line.split()
        if len(parts) != 4 or parts[1] == zero:
            continue
        local, remote = parts[1], parts[3]
        known = subprocess.run(["git", "cat-file", "-e", remote], capture_output=True).returncode == 0
        if remote != zero and known:
            revs.append([local, f"^{remote}"])
        else:
            revs.append([local, "--not", "--remotes"])
    return revs


def gh_rows(path):
    r = subprocess.run(["gh", "api", "--paginate", path, "--jq", ".[] | tojson"],
                       capture_output=True, text=True)
    if r.returncode:
        sys.exit(f"check-private-terms: gh api {path} failed: {r.stderr.strip()}")
    return [json.loads(l) for l in r.stdout.splitlines() if l.strip()]


def gh_text(repo):
    items = []
    calls = [
        (f"repos/{repo}/issues?state=all&per_page=100", "issue/PR #{number}", ("title", "body")),
        (f"repos/{repo}/issues/comments?per_page=100", "comment {html_url}", ("body",)),
        (f"repos/{repo}/pulls/comments?per_page=100", "review comment {html_url}", ("body",)),
    ]
    for path, label, fields in calls:
        for it in gh_rows(path):
            items.append((label.format(**it), "\n".join(str(it.get(k) or "") for k in fields)))
    for pr in gh_rows(f"repos/{repo}/pulls?state=all&per_page=100"):
        for rv in gh_rows(f"repos/{repo}/pulls/{pr['number']}/reviews"):
            if rv.get("body"):
                items.append((f"review on PR #{pr['number']}", rv["body"]))
    return items


def main(argv):
    if not argv or argv[0] in ("-h", "--help"):
        print(__doc__)
        return 0 if argv else 2
    mode = argv[0]
    terms = Terms()
    rep = Report(terms)
    if mode == "--list-sources":
        for src, ts in terms.sources.items():
            print(f"{src}: {len(ts)} terms")
        print(f"active: {len(terms.literal)} literal, {len(terms.squashed)} separator-insensitive")
        return 0
    if mode == "--staged":
        out = git("diff", "--cached", "--name-only", "-z", "--diff-filter=AMRC").split(b"\0")
        paths = [p.decode(errors="replace") for p in out if p]
        items = []
        for p in paths:
            rep.check("staged path", p)
            sha = git("rev-parse", f":{p}", check=False).decode().strip()
            if sha:
                items.append((f"staged {p}", sha))
        blob_batch(rep, items)
    elif mode == "--msg" and len(argv) == 2:
        with open(argv[1], "rb") as f:
            msg = b"\n".join(l for l in f.read().split(b"\n") if not l.startswith(b"#"))
        rep.check("commit message", msg)
    elif mode == "--push":
        for revs in push_revs(sys.stdin):
            scan_commits(rep, revs)
    elif mode == "--rev" and len(argv) == 2:
        scan_commits(rep, [argv[1]])
    elif mode == "--all":
        n = scan_commits(rep, ["--all"])
        print(f"scanned {n} commits", file=sys.stderr)
    elif mode == "--text":
        rep.check("text", sys.stdin.buffer.read())
    elif mode == "--gh":
        repo = argv[1] if len(argv) > 1 else "bradrlaw/ai-server"
        items = gh_text(repo)
        for where, text in items:
            rep.check(where, text)
        print(f"scanned {len(items)} GitHub texts", file=sys.stderr)
    else:
        print(__doc__)
        return 2
    if rep.n:
        print(f"\ncheck-private-terms: {rep.n} hit(s). This repo is public: remove the private names "
              "(use generic wording such as 'identity LoRA'). False positive? Add the term to "
              f"{os.path.join(git_dir(), 'info', 'private-terms-allow')}.", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
