#!/usr/bin/env python3
"""Export saved ComfyUI workflows from one folder into an MCP bridge's tool library.

Each ComfyUI MCP bridge owns one audience (ADR-0050):
    comfyui/user/default/workflows/mcp/family/*.json -> /srv/ai/var/comfyui-mcp/family (open bridge)
    comfyui/user/default/workflows/mcp/owner/*.json  -> /srv/ai/var/comfyui-mcp/owner  (secure bridge)
Save a workflow into one of those folders from the ComfyUI Workflows tab and it
becomes a tool on that bridge; delete or move it out and the tool goes away.

Saved workflows are in ComfyUI's *UI* format, but ``/prompt`` only takes the *API*
format. Rather than re-implement that conversion (sub-graphs, widget order, bypass,
frontend-only nodes), this opens ComfyUI's own frontend in headless Chromium, loads
each workflow with ``app.loadGraphData`` and asks ``app.graphToPrompt()`` for the API
graph, which is exactly what the Queue button sends. Only GET requests are allowed
from that page, so it can't save settings or workflows back to ComfyUI. The API graph
then goes through ``comfyui_workflow_import.import_workflow`` (knob detection, title
tags, captured UI defaults), the same engine as render-based imports.

Rules:
  * Tool id = file stem lowercased, anything outside [a-z0-9] turned into '_'
    (e.g. "Wan22-I2V Remix.json" -> wan22_i2v_remix).
  * Tool description = the text of a Note / Markdown Note whose title contains
    "MCP" or "description" (top level of the workflow), else a generic one.
  * A workflow whose node types aren't installed on this ComfyUI, or that has no
    output node, is not exported; the previous good export (if any) stays live and
    the error is recorded in ``<dest>/.export-state`` (shown on the status page).
  * Only files this exporter wrote (meta ``exported_from``) are ever deleted.
  * API-format JSON dropped into the folder is used as-is (no browser).
  * Every valid workflow's clean API graph (saved values, no placeholders) is also
    written to ``<dest>/graphs/<id>.json`` for the generic ``get_workflow_json`` /
    ``run_workflow_json`` bridge tools. A workflow with no detectable prompt / input
    image gets no per-workflow tool but is still served there ("graph_only").

Runs under the Playwright venv (the bridge launcher calls it; see
comfyui-mcp-launch.py COMFY_MCP_EXPORT_SOURCE):
    PLAYWRIGHT_BROWSERS_PATH=/srv/ai/venvs/browser/pw /srv/ai/venvs/browser/bin/python \\
        scripts/comfyui_workflow_export.py --source .../mcp/family --dest /srv/ai/var/comfyui-mcp/family \\
        --comfyui http://127.0.0.1:8188
Auth for a login-gated ComfyUI comes from COMFY_MCP_AUTH_TOKEN or the first line of
COMFY_MCP_AUTH_TOKEN_FILE (same variables as the bridge).

Exit codes: 0 ran (per-file errors are in the JSON/state), 2 ComfyUI unreachable
(nothing changed; retry later), 1 unexpected failure.
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import os
import re
import sys
import tempfile
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional
from urllib.parse import urlsplit

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import comfyui_workflow_import as cwi  # noqa: E402

# Deliberately not *.json: the bridge loads every *.json in its dir (dotfiles too).
STATE_FILE = ".export-state"
# Reference API graphs for the generic workflow-JSON tools. A subfolder, so the
# bridge's non-recursive *.json glob doesn't turn them into tools.
GRAPHS_DIR = "graphs"
NOTE_TYPES = {"Note", "MarkdownNote"}
_DESC_TITLE_RE = re.compile(r"mcp|description", re.I)
PAGE_TIMEOUT_MS = 60_000


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def tool_id(stem: str) -> str:
    """The bridge's own tool-name normalization (lowercase, non-alphanumerics -> '_'),
    applied up front so the file stem, workflow id and tool name all match. Capped
    for OpenAI-style function-name limits (64)."""
    return re.sub(r"[^a-z0-9]", "_", stem.lower()).strip("_")[:60].strip("_")


def auth_token() -> str:
    tok = os.environ.get("COMFY_MCP_AUTH_TOKEN", "").strip()
    if tok:
        return tok
    path = os.environ.get("COMFY_MCP_AUTH_TOKEN_FILE", "").strip()
    if path:
        try:
            with open(path, encoding="utf-8") as fh:
                return fh.readline().strip()
        except OSError:
            return ""
    return ""


def fetch_object_info(base: str, token: str, timeout: float = 20) -> dict:
    req = urllib.request.Request(f"{base}/object_info")
    if token:
        req.add_header("Authorization", f"Bearer {token}")
    with urllib.request.urlopen(req, timeout=timeout) as resp:  # noqa: S310 (local URL)
        return json.loads(resp.read())


def description_from_notes(ui: dict) -> Optional[str]:
    for node in ui.get("nodes") or []:
        if not isinstance(node, dict) or node.get("type") not in NOTE_TYPES:
            continue
        title = str(node.get("title") or "")
        if not _DESC_TITLE_RE.search(title):
            continue
        vals = node.get("widgets_values") or []
        text = str(vals[0]).strip() if vals else ""
        if text:
            return re.sub(r"\s+", " ", text)[:1000]
    return None


def scan_sources(src: Path) -> dict[str, dict]:
    """{file name: {path, sha, tool}} for the top-level *.json in `src`."""
    out: dict[str, dict] = {}
    if not src.is_dir():
        return out
    for p in sorted(src.glob("*.json")):
        if p.name.startswith(".") or not p.is_file():
            continue
        try:
            data = p.read_bytes()
        except OSError:
            continue
        out[p.name] = {"path": p, "sha": hashlib.sha256(data).hexdigest()[:16],
                       "tool": tool_id(p.stem)}
    return out


def load_state(dest: Path) -> dict:
    try:
        st = json.loads((dest / STATE_FILE).read_text())
        if isinstance(st, dict) and isinstance(st.get("files"), dict):
            return st
    except (OSError, json.JSONDecodeError):
        pass
    return {"files": {}}


def save_state(dest: Path, state: dict) -> None:
    dest.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=dest, prefix=".export-state.", suffix=".tmp")
    with os.fdopen(fd, "w") as fh:
        json.dump(state, fh, indent=2, sort_keys=True)
        fh.write("\n")
    os.replace(tmp, dest / STATE_FILE)


def exported_tools(dest: Path) -> dict[str, str]:
    """{tool id: exported_from} for every export this script wrote into `dest`."""
    out: dict[str, str] = {}
    if not dest.is_dir():
        return out
    for meta_path in dest.glob("*.meta.json"):
        try:
            meta = json.loads(meta_path.read_text())
        except (OSError, json.JSONDecodeError):
            continue
        src = meta.get("exported_from") if isinstance(meta, dict) else None
        if src:
            out[meta_path.name[: -len(".meta.json")]] = src
    return out


def remove_tool(dest: Path, tid: str, graph: bool = True) -> None:
    """Delete a per-workflow tool (template + meta) and, unless graph=False, its
    reference graph."""
    paths = [dest / f"{tid}.json", dest / f"{tid}.meta.json"]
    if graph:
        paths.append(dest / GRAPHS_DIR / f"{tid}.json")
    for path in paths:
        try:
            path.unlink()
        except FileNotFoundError:
            pass


def exported_graphs(dest: Path) -> dict[str, str]:
    """{workflow id: exported_from} for every reference graph this script wrote."""
    out: dict[str, str] = {}
    gdir = dest / GRAPHS_DIR
    if not gdir.is_dir():
        return out
    for path in gdir.glob("*.json"):
        try:
            rec = json.loads(path.read_text())
        except (OSError, json.JSONDecodeError):
            continue
        src = rec.get("exported_from") if isinstance(rec, dict) else None
        if src:
            out[path.stem] = src
    return out


def write_graph(dest: Path, tid: str, record: dict) -> None:
    """Atomically write the reference API graph that get/run_workflow_json serve."""
    gdir = dest / GRAPHS_DIR
    gdir.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=gdir, prefix=f".{tid}.", suffix=".tmp")
    with os.fdopen(fd, "w") as fh:
        json.dump(record, fh, indent=1, sort_keys=True)
        fh.write("\n")
    os.replace(tmp, gdir / f"{tid}.json")


async def convert_ui_graphs(base: str, token: str, workflows: dict[str, dict]) -> dict[str, Any]:
    """{name: api graph | Exception} via ComfyUI's own frontend (headless)."""
    from playwright.async_api import async_playwright

    results: dict[str, Any] = {}
    async with async_playwright() as p:
        browser = await p.chromium.launch()
        try:
            ctx = await browser.new_context()
            origin = urlsplit(base)
            auth = {"authorization": "Bearer " + token} if token else {}

            async def only_reads(route):
                req = urlsplit(route.request.url)
                if (req.scheme, req.netloc) != (origin.scheme, origin.netloc):
                    # Only ComfyUI itself: no update checks, fonts or telemetry,
                    # and the login token never leaves this host.
                    await route.abort()
                elif route.request.method in ("GET", "HEAD"):
                    await route.continue_(headers={**route.request.headers, **auth})
                else:  # never let the frontend write settings/workflows back
                    await route.fulfill(status=204, body="")

            await ctx.route("**/*", only_reads)
            page = await ctx.new_page()
            page.set_default_timeout(PAGE_TIMEOUT_MS)
            await page.goto(f"{base}/", wait_until="networkidle")
            await page.wait_for_function(
                "window.app && window.app.graph && typeof window.app.graphToPrompt === 'function'")
            for name, ui in workflows.items():
                try:
                    out = await page.evaluate(
                        """async (wf) => {
                            // Node types the frontend doesn't know (custom node not
                            // installed). graphToPrompt would emit them with no
                            // class_type, so report them by name instead.
                            const LG = window.LiteGraph
                                || (window.comfyAPI && window.comfyAPI.litegraph
                                    && window.comfyAPI.litegraph.LiteGraph);
                            const reg = LG && LG.registered_node_types;
                            const subs = (wf.definitions && wf.definitions.subgraphs) || [];
                            const sgIds = new Set(subs.map(s => s.id));
                            const missing = new Set();
                            const scan = (nodes) => (nodes || []).forEach(n => {
                                const active = n.mode !== 2 && n.mode !== 4;  // muted / bypassed
                                if (reg && active && n.type && !sgIds.has(n.type) && !(n.type in reg))
                                    missing.add(n.type);
                            });
                            scan(wf.nodes);
                            subs.forEach(s => scan(s.nodes));
                            if (missing.size) return {missing: [...missing].sort()};
                            await window.app.loadGraphData(wf, true, false, null);
                            const r = await window.app.graphToPrompt();
                            return {output: r.output};
                        }""", ui)
                    if out.get("missing"):
                        results[name] = RuntimeError(
                            "node types not installed on this ComfyUI: " + ", ".join(out["missing"]))
                    else:
                        results[name] = out["output"]
                except Exception as exc:  # noqa: BLE001 - per-workflow error
                    results[name] = exc
        finally:
            await browser.close()
    return results


def validate_graph(graph: Any, object_info: dict) -> Optional[str]:
    if not isinstance(graph, dict) or not graph:
        return "empty graph (nothing to run)"
    missing = sorted({str(n.get("class_type")) for n in graph.values()
                      if isinstance(n, dict) and n.get("class_type") not in object_info})
    if missing:
        return "node types not installed on this ComfyUI: " + ", ".join(missing)
    if not any(object_info.get(n.get("class_type"), {}).get("output_node")
               for n in graph.values() if isinstance(n, dict)):
        return "no output node (add a Save Image / Save Video node)"
    return None


def run(src: Path, dest: Path, base: str, label: str, force: bool = False) -> tuple[int, dict]:
    base = base.rstrip("/")
    token = auth_token()
    sources = scan_sources(src)
    state = load_state(dest)
    files_state: dict = state["files"]
    summary: dict = {"source": str(src), "dest": str(dest), "exported": [], "removed": [],
                     "unchanged": [], "errors": {}}

    # Tool-id collisions: the first file (sorted) wins.
    owner_of: dict[str, str] = {}
    for fname, info in sources.items():
        tid = info["tool"]
        if not tid:
            summary["errors"][fname] = "file name has no usable characters for a tool id"
        elif tid in owner_of:
            summary["errors"][fname] = f"tool id '{tid}' already used by {owner_of[tid]}"
        else:
            owner_of[tid] = fname
    for fname in summary["errors"]:
        sources.pop(fname, None)

    # Remove exports whose source workflow is gone (only files we wrote).
    for tid, rel in sorted(exported_tools(dest).items()):
        if owner_of.get(tid) != Path(rel).name:
            remove_tool(dest, tid)
            summary["removed"].append(tid)
    for tid, rel in sorted(exported_graphs(dest).items()):
        if owner_of.get(tid) != Path(rel).name:
            # Graph only: a tool file of that id not claimed above isn't ours to delete.
            (dest / GRAPHS_DIR / f"{tid}.json").unlink(missing_ok=True)
            if tid not in summary["removed"]:
                summary["removed"].append(tid)
    for fname in list(files_state):
        if fname not in sources:
            files_state.pop(fname)

    def _current(f: str, i: dict) -> bool:
        st = files_state.get(f, {})
        if st.get("sha") != i["sha"] or not (dest / GRAPHS_DIR / f"{i['tool']}.json").exists():
            return False
        if st.get("status") == "ok":
            return (dest / f"{i['tool']}.json").exists()
        return st.get("status") == "graph_only"

    todo = {f: i for f, i in sources.items() if force or not _current(f, i)}
    summary["unchanged"] = sorted(sources[f]["tool"] for f in sources if f not in todo)

    if todo:
        try:
            object_info = fetch_object_info(base, token)
        except (urllib.error.URLError, OSError, ValueError) as exc:
            summary["comfyui_unreachable"] = f"{base}: {exc}"
            state["last_run"] = {"at": _now(), "result": "comfyui unreachable"}
            save_state(dest, state)
            return 2, summary

        ui_graphs: dict[str, dict] = {}
        graphs: dict[str, Any] = {}
        descs: dict[str, Optional[str]] = {}
        for fname, info in todo.items():
            try:
                obj = json.loads(info["path"].read_text())
            except (OSError, json.JSONDecodeError) as exc:
                graphs[fname] = exc
                continue
            if cwi.looks_like_api_graph(obj):
                graphs[fname] = obj
                descs[fname] = None
            elif isinstance(obj, dict) and isinstance(obj.get("nodes"), list):
                ui_graphs[fname] = obj
                descs[fname] = description_from_notes(obj)
            else:
                graphs[fname] = ValueError("not a ComfyUI workflow (UI or API format)")
        if ui_graphs:
            try:
                graphs.update(asyncio.run(convert_ui_graphs(base, token, ui_graphs)))
            except Exception as exc:  # noqa: BLE001 - browser/page failure hits all
                for fname in ui_graphs:
                    graphs[fname] = RuntimeError(f"headless ComfyUI frontend failed: {exc}")

        for fname, info in sorted(todo.items()):
            tid = info["tool"]
            rec = {"sha": info["sha"], "tool": tid, "checked_at": _now()}
            graph = graphs.get(fname)
            if isinstance(graph, RuntimeError):
                err = str(graph)
            elif isinstance(graph, Exception):
                err = f"{type(graph).__name__}: {graph}"
            else:
                err = validate_graph(graph, object_info)
            if err is None:
                rel = f"{label}/{fname}" if label else fname
                # The generic default starts "Execute the '", which the launcher leaves
                # out of the tool description (the vendored text already says it).
                desc = descs.get(fname) or f"Execute the '{info['path'].stem}' ComfyUI workflow."
                kwargs = dict(dest_dir=dest,
                              extra_meta={"exported_from": rel, "source_sha": info["sha"],
                                          "name": info["path"].stem, "description": desc})
                try:
                    # Every valid workflow is runnable through run_workflow_json, even
                    # when no simple per-workflow tool can be derived from it.
                    write_graph(dest, tid, {
                        "workflow_id": tid, "name": info["path"].stem,
                        "description": descs.get(fname) or "",
                        "exported_from": rel, "source_sha": info["sha"],
                        "exported_at": rec["checked_at"], "graph": graph})
                    rec["graph"] = True
                    # Dry run first so a broken edit never overwrites the last good export.
                    rep = cwi.import_workflow(tid, graph, f"workflow:{rel}", dry_run=True, **kwargs)
                    if not {"prompt", "input_image"} & set(rep["exposed"]):
                        why = "; ".join(f"{k}: {v}" for k, v in sorted(rep["skipped"].items()))
                        # Not an error: the workflow is served as JSON only. Drop a
                        # per-workflow tool left over from an earlier version.
                        if tid in exported_tools(dest):
                            remove_tool(dest, tid, graph=False)
                        rec.update(status="graph_only", exported_at=rec["checked_at"],
                                   exposed=[], skipped=rep["skipped"], required=[],
                                   note=("JSON only (run_workflow_json): no prompt or input "
                                         "image found for a simple tool. Add @prompt / "
                                         "@input_image title tags to get one"
                                         + (f" [skipped: {why}]" if why else "")))
                        summary["exported"].append(tid)
                    else:
                        rep = cwi.import_workflow(tid, graph, f"workflow:{rel}", **kwargs)
                        rec.update(status="ok", exported_at=rec["checked_at"],
                                   exposed=sorted(rep["exposed"]), skipped=rep["skipped"],
                                   required=rep["required"])
                        summary["exported"].append(tid)
                except Exception as exc:  # noqa: BLE001
                    err = f"{type(exc).__name__}: {exc}"
            if err is not None:
                prev = files_state.get(fname, {})
                rec.update(status="error", error=err,
                           live_export=(dest / f"{tid}.json").exists(),
                           graph=(dest / GRAPHS_DIR / f"{tid}.json").exists(),
                           exported_at=prev.get("exported_at"))
                summary["errors"][fname] = err
            files_state[fname] = rec

    for fname, err in summary["errors"].items():
        if fname not in files_state:  # collisions / unusable names
            files_state[fname] = {"status": "error", "error": err, "checked_at": _now()}
    state["source"] = str(src)
    state["comfyui"] = base
    state["last_run"] = {"at": _now(),
                         "result": "errors" if summary["errors"] else "ok",
                         "exported": summary["exported"], "removed": summary["removed"]}
    save_state(dest, state)
    return 0, summary


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--source", type=Path, required=True,
                    help="folder of saved ComfyUI workflows (e.g. .../workflows/mcp/family)")
    ap.add_argument("--dest", type=Path, required=True, help="bridge tool library dir")
    ap.add_argument("--comfyui", default=os.environ.get("COMFYUI_URL", "http://127.0.0.1:8188"),
                    help="ComfyUI base URL used for the conversion (default $COMFYUI_URL)")
    ap.add_argument("--label", default=None,
                    help="prefix for exported_from (default: '<parent>/<folder>' of --source)")
    ap.add_argument("--force", action="store_true", help="re-export every workflow")
    args = ap.parse_args(argv)
    label = args.label if args.label is not None else f"{args.source.parent.name}/{args.source.name}"
    try:
        code, summary = run(args.source, args.dest, args.comfyui, label, force=args.force)
    except Exception as exc:  # noqa: BLE001
        print(json.dumps({"fatal": f"{type(exc).__name__}: {exc}"}))
        return 1
    print(json.dumps(summary, sort_keys=True))
    return code


if __name__ == "__main__":
    sys.exit(main())
