#!/usr/bin/env python3
"""llama-swap config mode switcher for /srv/ai.

Renders the ACTIVE llama-swap config (config/llama-swap.yaml, which the service
reads via -watch-config) from a canonical BASE (config/llama-swap.base.yaml)
plus a small MODE OVERLAY (config/modes/<mode>.yaml). Switching a mode only
touches a few per-model knobs (--parallel, concurrencyLimit, optional
--ctx-size) and the startup preload list — the base's heavily-commented model
blocks and matrix routing stay the single source of truth.

Because llama-swap runs with -watch-config, writing the active file is enough to
reload — no service restart / sudo needed. After writing we optionally warm the
mode's preload models so the new slot counts take effect immediately.

Subcommands:
  list                 list available modes
  current              print the active mode (read from the active file marker)
  show [mode]          show effective per-model config (parallel / ctx / gpus)
  set <mode>           render + activate <mode>, then warm its preload models
  cards                manual mode: the model assigned to each GPU
  load <model>         manual mode: put <model> on its GPU(s), replacing what was there
  unload <gpu>         manual mode: empty a GPU and keep it empty

Add --json to any subcommand for machine-readable output (used by the MCP tool
and the status service).

Run with any Python that has PyYAML (system python3 has it):
  python3 scripts/llama-swap-mode.py set heavy-coding
"""
from __future__ import annotations

import argparse
import contextlib
import fcntl
import json
import os
import re
import sys
import time
import urllib.request

import yaml

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import gpu_lease  # noqa: E402
import manual_mode  # noqa: E402

ROOT = "/srv/ai"
CONFIG_DIR = os.path.join(ROOT, "config")
BASE = os.environ.get("LLAMASWAP_BASE", os.path.join(CONFIG_DIR, "llama-swap.base.yaml"))
ACTIVE = os.environ.get("LLAMASWAP_CONFIG", os.path.join(CONFIG_DIR, "llama-swap.yaml"))
MODES_DIR = os.environ.get("LLAMASWAP_MODES_DIR", os.path.join(CONFIG_DIR, "modes"))
SWAP_URL = os.environ.get("LLAMASWAP_URL", "http://127.0.0.1:9090").rstrip("/")

MARKER_RE = re.compile(r"^#\s*ACTIVE-MODE:\s*([A-Za-z0-9_-]+)")
KEY_RE = re.compile(r'^  "([a-z0-9-]+)":\s*$')
TOP_RE = re.compile(r"^[A-Za-z_]")  # top-level key (routing:, hooks:) ends the last model


def _is_comment(line: str) -> bool:
    return line.lstrip().startswith("#")


def _block_end(lines: list[str], j: int) -> int:
    """Index just past a model block that starts before `j`.

    A block still includes the comment header of the NEXT model, so every edit and
    parse below skips comment lines (base comments must render unchanged).
    """
    while j < len(lines) and not KEY_RE.match(lines[j]) and not TOP_RE.match(lines[j]):
        j += 1
    return j


# --------------------------------------------------------------------------- #
# mode overlays
# --------------------------------------------------------------------------- #
def list_modes() -> list[dict]:
    modes = []
    if not os.path.isdir(MODES_DIR):
        return modes
    for fn in sorted(os.listdir(MODES_DIR)):
        if not fn.endswith((".yaml", ".yml")):
            continue
        spec = load_mode(fn.rsplit(".", 1)[0])
        modes.append(spec)
    return modes


def load_mode(mode: str) -> dict:
    for ext in (".yaml", ".yml"):
        path = os.path.join(MODES_DIR, mode + ext)
        if os.path.exists(path):
            with open(path) as f:
                spec = yaml.safe_load(f) or {}
            spec.setdefault("name", mode)
            spec.setdefault("label", mode)
            spec.setdefault("description", "")
            spec.setdefault("overrides", {})
            spec.setdefault("preload", [])
            spec.setdefault("warm", None)
            return spec
    raise SystemExit(f"unknown mode '{mode}' (looked in {MODES_DIR})")


# --------------------------------------------------------------------------- #
# rendering
# --------------------------------------------------------------------------- #
def _apply_overrides(block: list[str], ov: dict) -> list[str]:
    """Edit a single model's YAML block in place per an override dict (never comments)."""
    if "parallel" in ov:
        for k, bl in enumerate(block):
            if "--parallel" in bl and not _is_comment(bl):
                block[k] = re.sub(r"--parallel\s+\d+", f"--parallel {ov['parallel']}", bl)
    if "ctx_size" in ov:
        for k, bl in enumerate(block):
            if "--ctx-size" in bl and not _is_comment(bl):
                block[k] = re.sub(r"--ctx-size\s+\d+", f"--ctx-size {ov['ctx_size']}", bl)
    if "model" in ov:
        for k, bl in enumerate(block):
            if "--model" in bl and not _is_comment(bl):
                block[k] = re.sub(r"(--model\s+)\S+", rf"\g<1>{ov['model']}", bl)
    if "spec" in ov:
        # spec: none / false  -> strip ALL speculative-decode flags (--spec-type,
        # --spec-draft-n-max, and the separate-draft-model flags --model-draft /
        # --n-gpu-layers-draft) so a parallel worker pool runs without MTP. Handles
        # both same-line (coding/chat) and one-flag-per-line (small/big) layouts.
        # spec: "draft-mtp:N" -> set draft n-max to N (same-line layouts).
        want = ov["spec"]
        if not want or want == "none":
            pats = [r"--spec-type\s+\S+", r"--spec-draft-n-max\s+\d+",
                    r"--model-draft\s+\S+", r"--n-gpu-layers-draft\s+\d+"]
            new_block = []
            for bl in block:
                if _is_comment(bl):
                    new_block.append(bl)
                    continue
                stripped = bl
                for pat in pats:
                    stripped = re.sub(pat, "", stripped)
                # drop a flag-only line that is now blank
                if bl.strip().startswith("--") and not stripped.strip():
                    continue
                new_block.append(stripped)
            block[:] = new_block
        elif ":" in str(want):
            stype, nmax = str(want).split(":", 1)
            for k, bl in enumerate(block):
                if "--spec-type" in bl and not _is_comment(bl):
                    block[k] = re.sub(r"--spec-type\s+\S+\s+--spec-draft-n-max\s+\d+",
                                      f"--spec-type {stype} --spec-draft-n-max {nmax}", bl)
    if "concurrencyLimit" in ov:
        # update if present, else insert right after the `name:` line
        found = False
        for k, bl in enumerate(block):
            if re.match(r"^    concurrencyLimit:", bl):
                block[k] = f"    concurrencyLimit: {ov['concurrencyLimit']}\n"
                found = True
                break
        if not found:
            for k, bl in enumerate(block):
                if re.match(r"^    name:", bl):
                    block.insert(k + 1, f"    concurrencyLimit: {ov['concurrencyLimit']}\n")
                    break
    return block


def _rewrite_preload(lines: list[str], preload: list[str]) -> list[str]:
    """Replace the on_startup.preload list items with `preload` (if non-empty)."""
    if not preload:
        return lines
    out, i, n = [], 0, len(lines)
    while i < n:
        line = lines[i]
        out.append(line)
        if re.match(r"^\s*preload:\s*$", line):
            indent = re.match(r"^(\s*)preload:", line).group(1)
            item_indent = indent + "  "
            # skip the existing list items
            j = i + 1
            while j < n and re.match(rf"^{item_indent}-\s", lines[j]):
                j += 1
            for model in preload:
                out.append(f'{item_indent}- "{model}"\n')
            i = j
            continue
        i += 1
    return out


def _manual_lines(lines: list[str]) -> list[str]:
    """Manual mode: no idle unloads, no startup preload, and no evictions (every model may
    co-reside as far as the matrix knows; gpu-preflight refuses the ones not assigned)."""
    matrix = yaml.safe_load("".join(lines))["routing"]["router"]["settings"]["matrix"]
    out, skip = [], None
    for line in lines:
        indent = len(line) - len(line.lstrip())
        if skip is not None:
            if not line.strip() or indent > skip:
                continue
            skip = None
        if re.match(r"^    ttl:", line):
            continue
        if re.match(r"^\s*preload:\s*$", line):
            out.append(" " * indent + "preload: []\n")
            skip = indent
        elif re.match(r"^\s*sets:\s*$", line):
            out.append(line)
            out.append(" " * (indent + 2) + 'all: "' + " & ".join(matrix["vars"]) + '"\n')
            skip = indent
        else:
            out.append(line)
    return out


def render(mode: str) -> str:
    spec = load_mode(mode)
    overrides = spec.get("overrides") or {}
    with open(BASE) as f:
        lines = f.read().splitlines(keepends=True)

    out, i, n = [], 0, len(lines)
    while i < n:
        line = lines[i]
        m = KEY_RE.match(line)
        if m and m.group(1) in overrides:
            j = _block_end(lines, i + 1)
            out.extend(_apply_overrides(lines[i:j], overrides[m.group(1)]))
            i = j
        else:
            out.append(line)
            i += 1

    out = _rewrite_preload(out, spec.get("preload") or [])
    if spec.get("manual"):
        out = _manual_lines(out)

    header = (
        f"# ACTIVE-MODE: {spec['name']}\n"
        f"# GENERATED by scripts/llama-swap-mode.py from config/llama-swap.base.yaml\n"
        f"#   + config/modes/{spec['name']}.yaml — DO NOT EDIT BY HAND.\n"
        f"#   Switch modes: scripts/llama-swap-mode.py set <mode>\n"
        f"# {spec['label']}\n"
        f"#\n"
    )
    return header + "".join(out)


# --------------------------------------------------------------------------- #
# active-file inspection
# --------------------------------------------------------------------------- #
def current_mode(path: str = ACTIVE) -> str:
    try:
        with open(path) as f:
            for line in f:
                mm = MARKER_RE.match(line)
                if mm:
                    return mm.group(1)
                if not line.startswith("#") and line.strip():
                    break
    except FileNotFoundError:
        return "unknown"
    return "unknown"


def effective_config(path: str = ACTIVE) -> dict:
    """Parse per-model --parallel / --ctx-size / concurrencyLimit / gpus."""
    try:
        with open(path) as f:
            lines = f.read().splitlines(keepends=True)
    except FileNotFoundError:
        return {}
    models: dict[str, dict] = {}
    i, n = 0, len(lines)
    while i < n:
        m = KEY_RE.match(lines[i])
        if m:
            name = m.group(1)
            j = _block_end(lines, i + 1)
            text = "".join(b for b in lines[i + 1:j] if not _is_comment(b))
            info: dict = {}
            if (mm := re.search(r"--parallel\s+(\d+)", text)):
                info["parallel"] = int(mm.group(1))
            if (mm := re.search(r"--ctx-size\s+(\d+)", text)):
                info["ctx"] = int(mm.group(1))
            if (mm := re.search(r"concurrencyLimit:\s*(\d+)", text)):
                info["concurrencyLimit"] = int(mm.group(1))
            if (mm := re.search(r"CUDA_VISIBLE_DEVICES=([\d,]+)", text)):
                info["gpus"] = mm.group(1)
            if "parallel" in info or "ctx" in info:
                p = info.get("parallel", 1) or 1
                if info.get("ctx"):
                    info["ctx_per_slot"] = info["ctx"] // p
                models[name] = info
            i = j
        else:
            i += 1
    return models


# --------------------------------------------------------------------------- #
# activation
# --------------------------------------------------------------------------- #
def _warm(model: str, timeout: float = 600.0) -> bool:
    body = json.dumps({
        "model": model,
        "messages": [{"role": "user", "content": "ok"}],
        "max_tokens": 1,
        "stream": False,
    }).encode()
    req = urllib.request.Request(
        f"{SWAP_URL}/v1/chat/completions", data=body,
        headers={"Content-Type": "application/json"}, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status == 200
    except Exception:
        return False


@contextlib.contextmanager
def _manual_lock():
    """One change to the assignment at a time (CLI, status page and MCP can all ask)."""
    os.makedirs(os.path.dirname(manual_mode.STATE), exist_ok=True)
    with open(manual_mode.STATE + ".lock", "w") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        yield


def _running() -> list[str]:
    return [m["model"] for m in gpu_lease._http("GET", "/running", timeout=10).get("running") or []]


def _all_cards() -> dict:
    return {g: None for g in sorted(set().union(*gpu_lease.model_gpus().values()))}


def _swap_pids(gpus: set[str]) -> list[str]:
    """Processes on these cards that llama-swap started (at any depth)."""
    uuids = {u for i, u in gpu_lease._smi("--query-gpu=index,uuid") if i in gpus}
    found = []
    for pid, uuid in gpu_lease._smi("--query-compute-apps=pid,gpu_uuid"):
        p = pid if uuid in uuids else "0"
        while p not in ("0", "1"):
            try:
                with open(f"/proc/{p}/stat") as f:
                    head, tail = f.read().rsplit(")", 1)
            except OSError:
                break
            if head.endswith("(llama-swap"):
                found.append(pid)
                break
            p = tail.split()[1]
    return found


def _empty_cards(gpus: set[str], keep: str | None = None, wait: float = 60.0) -> list[str]:
    """Unload what llama-swap runs on these cards, except `keep`. The unload call can return before
    the process has left the card, so wait for that: loading into it would run out of memory."""
    where = gpu_lease.model_gpus()
    gone = [m for m in _running() if m != keep and where.get(m, set()) & gpus]
    for model in gone:
        gpu_lease._http("POST", f"/api/models/unload/{model}", timeout=60)
    deadline = time.monotonic() + wait
    # A client may ask for `keep` meanwhile; then it is loading already and there's nothing to wait for.
    while (gone and time.monotonic() < deadline and _swap_pids(gpus)
           and not (keep and keep in _running())):
        time.sleep(0.5)
    return gone


def _need_manual() -> None:
    if not manual_mode.active():
        raise SystemExit(f"only in manual mode (now: {current_mode()}); run `set manual` first")


def _warm_assigned(model: str) -> tuple[bool, str]:
    """Load an assigned model now. Returns (loaded, why not)."""
    for gpu in sorted(gpu_lease.model_gpus()[model]):
        lease = gpu_lease.active(gpu)
        if lease:
            return False, (f"GPU {gpu} is reserved for {gpu_lease.describe(lease)}; "
                           f"{model} loads when that job ends")
    if _warm(model):
        return True, ""
    if model not in manual_mode.models():
        return False, f"{model} was replaced by another change while it was loading"
    return False, (f"{model} is assigned but didn't load (a ComfyUI render may hold the card). "
                   f"It loads on the next request; details: curl -m 2 {SWAP_URL}/logs/stream/{model}")


def load_model(model: str) -> dict:
    """Manual mode: put a model on its card(s). Other cards keep running untouched."""
    where = gpu_lease.model_gpus()
    if model not in where:
        raise SystemExit(f"unknown model '{model}' (known: {', '.join(where)})")
    with _manual_lock():
        _need_manual()
        cards = {**_all_cards(), **manual_mode.cards()}
        displaced = {cards[g] for g in where[model]} - {None, model}
        # A two-card model that loses one card leaves the other one empty.
        cards = {g: (None if m in displaced else m) for g, m in cards.items()}
        cards.update({g: model for g in where[model]})
        # Written before unloading, so a client can't bring the old model back in between.
        manual_mode.write(cards)
        gone = _empty_cards(where[model], keep=model)
    ok, why = _warm_assigned(model)
    return {"loaded": model if ok else None, "unloaded": gone, "detail": why,
            "cards": manual_mode.cards()}


def unload_card(gpu: str) -> dict:
    """Manual mode: empty a card and keep it empty (both cards if a two-card model is on it)."""
    with _manual_lock():
        _need_manual()
        cards = {**_all_cards(), **manual_mode.cards()}
        if gpu not in cards:
            raise SystemExit(f"unknown GPU '{gpu}' (known: {', '.join(cards)})")
        model = cards[gpu]
        manual_mode.write({g: (None if g == gpu or (model and m == model) else m)
                           for g, m in cards.items()})
        gone = _empty_cards({gpu})
    return {"unloaded": gone, "detail": "", "cards": manual_mode.cards()}


def _initial_cards() -> dict:
    """What manual mode starts with: the models loaded right now."""
    cards = _all_cards()
    where = gpu_lease.model_gpus()
    for model in _running():
        cards.update({g: model for g in where.get(model, ())})
    return cards


def set_mode(mode: str, warm: bool = True) -> dict:
    spec = load_mode(mode)
    rendered = render(mode)
    # sanity: the rendered active config must be valid YAML
    yaml.safe_load(rendered)
    manual = bool(spec.get("manual"))
    with _manual_lock():
        # Setting manual again (e.g. after a base edit) keeps the assignment.
        if manual and not manual_mode.active():
            manual_mode.write(_initial_cards())
        with open(ACTIVE, "w") as f:
            f.write(rendered)
        if not manual:
            manual_mode.clear()
    # give -watch-config a moment to reload
    time.sleep(3)
    warmed = {}
    warm_models = manual_mode.models() if manual else spec.get("warm")
    if warm_models is None:
        warm_models = spec.get("preload") or []
    if warm:
        for model in warm_models:
            warmed[model] = _warm(model)
            if manual and not warmed[model]:
                # The old process can still be stopping after the reload; "keeps what's loaded" needs a retry.
                time.sleep(5)
                warmed[model] = _warm(model)
    return {
        **({"cards": manual_mode.cards()} if manual else {}),
        "mode": spec["name"],
        "label": spec["label"],
        "description": " ".join((spec.get("description") or "").split()),
        "preload": spec.get("preload") or [],
        "warm": warm_models,
        "warmed": warmed,
        "effective": effective_config(ACTIVE),
    }


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #
def _fmt_ctx(v: int | None) -> str:
    if not v:
        return "–"
    return f"{v/1000:.0f}k" if v >= 1000 else str(v)


def _print_cards(cards: dict) -> None:
    for gpu, model in sorted(cards.items()):
        print(f"  GPU {gpu}: {model or '(empty)'}")


def main() -> None:
    ap = argparse.ArgumentParser(description="llama-swap config mode switcher")
    ap.add_argument("--json", action="store_true", help="machine-readable output")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("list", help="list available modes")
    sub.add_parser("current", help="print the active mode")
    p_show = sub.add_parser("show", help="show effective per-model config")
    p_show.add_argument("mode", nargs="?", help="mode to render+show (default: active)")
    p_set = sub.add_parser("set", help="activate a mode")
    p_set.add_argument("mode")
    p_set.add_argument("--no-warm", action="store_true", help="don't warm preload models")
    sub.add_parser("cards", help="manual mode: the model assigned to each GPU")
    p_load = sub.add_parser("load", help="manual mode: put a model on its GPU(s)")
    p_load.add_argument("model")
    p_unload = sub.add_parser("unload", help="manual mode: empty a GPU")
    p_unload.add_argument("gpu")
    a = ap.parse_args()

    if a.cmd in ("cards", "load", "unload"):
        if a.cmd == "cards":
            _need_manual()
            result = {"cards": {**_all_cards(), **manual_mode.cards()}}
        else:
            try:
                result = load_model(a.model) if a.cmd == "load" else unload_card(a.gpu)
            except OSError as e:
                raise SystemExit(f"llama-swap didn't answer at {SWAP_URL}: {e}") from None
        if a.json:
            print(json.dumps(result, indent=2))
        else:
            if result.get("unloaded"):
                print(f"unloaded: {', '.join(result['unloaded'])}")
            if result.get("detail"):
                print(result["detail"])
            _print_cards(result["cards"])
        if a.cmd == "load" and not result["loaded"]:
            raise SystemExit(result["detail"] if a.json else 1)
        return

    if a.cmd == "list":
        modes = list_modes()
        cur = current_mode()
        if a.json:
            print(json.dumps({"current": cur, "modes": modes}, indent=2))
        else:
            for mspec in modes:
                mark = "* " if mspec["name"] == cur else "  "
                print(f"{mark}{mspec['name']:<14} {mspec['label']}")
                desc = " ".join((mspec.get("description") or "").split())
                if desc:
                    print(f"                 {desc}")
        return

    if a.cmd == "current":
        cur = current_mode()
        if a.json:
            print(json.dumps({"current": cur, "effective": effective_config(),
                              **({"cards": manual_mode.cards()} if manual_mode.active() else {})}, indent=2))
        else:
            print(cur)
        return

    if a.cmd == "show":
        if a.mode:
            rendered = render(a.mode)
            tmp = "/tmp/llama-swap-mode-show.yaml"
            with open(tmp, "w") as f:
                f.write(rendered)
            eff = effective_config(tmp)
            os.unlink(tmp)
            name = a.mode
        else:
            eff = effective_config()
            name = current_mode()
        if a.json:
            print(json.dumps({"mode": name, "effective": eff}, indent=2))
        else:
            print(f"mode: {name}")
            print(f"{'model':<16}{'parallel':>9}{'ctx':>8}{'ctx/slot':>10}{'gpus':>7}")
            for mdl, info in eff.items():
                print(f"{mdl:<16}{info.get('parallel','–'):>9}"
                      f"{_fmt_ctx(info.get('ctx')):>8}"
                      f"{_fmt_ctx(info.get('ctx_per_slot')):>10}"
                      f"{info.get('gpus','–'):>7}")
        return

    if a.cmd == "set":
        result = set_mode(a.mode, warm=not a.no_warm)
        if a.json:
            print(json.dumps(result, indent=2))
        else:
            print(f"activated mode: {result['mode']} — {result['label']}")
            if result["warmed"]:
                for mdl, ok in result["warmed"].items():
                    print(f"  warm {mdl}: {'ok' if ok else 'FAILED'}")
            print(f"{'model':<16}{'parallel':>9}{'ctx':>8}{'ctx/slot':>10}")
            for mdl, info in result["effective"].items():
                print(f"{mdl:<16}{info.get('parallel','–'):>9}"
                      f"{_fmt_ctx(info.get('ctx')):>8}"
                      f"{_fmt_ctx(info.get('ctx_per_slot')):>10}")
        return


if __name__ == "__main__":
    main()
