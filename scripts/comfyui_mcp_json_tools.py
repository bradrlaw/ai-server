"""Generic workflow-JSON tools for the ComfyUI MCP bridges (ADR-0050 addendum).

The per-workflow tools only expose the knobs the exporter could detect. These three
tools let a capable client work on the whole workflow instead:

    list_workflow_json()                 workflows this bridge can run
    get_workflow_json(workflow_id)       the saved API graph + its file inputs
    run_workflow_json(workflow_id, edits, graph, randomize_seeds)

Reference graphs come from the exporter (``<COMFY_MCP_WORKFLOW_DIR>/graphs``): the
clean API graph of each workflow saved in this bridge's ComfyUI folder, with the
saved values (no PARAM_ placeholders).

Two modes (``COMFY_MCP_CUSTOM_GRAPHS``):
  * ``edits`` (default; the family bridge): only ``workflow_id`` + ``edits`` on that
    workflow's existing, non-linked inputs. No new nodes or inputs, no links, no
    model-file changes (checkpoint / LoRA / VAE names stay as saved), no raw graphs.
  * ``full`` (the owner bridge): ``graph`` may be any API graph, and ``edits`` may add
    inputs, set links (``["node_id", output_index]``) or delete inputs (``null``).

Both modes:
  * File inputs (any input ComfyUI marks ``image_upload`` / ``video_upload`` /
    ``audio_upload`` / ``file_upload``, e.g. LoadImage.image, LoadVideo.file,
    LoadAudio.audio) accept an http(s) URL or a ``data:`` URI. The bridge fetches it and
    uploads it into this ComfyUI's input folder as ``mcp_<sha256>.<ext>``. A bare file
    name is passed through (already in the input folder). In edits mode the content must
    sniff as an image/video/audio file, so localhost-only pages can't be fetched into
    the auth-less open instance's /view.
  * A loader whose file input is empty is removed with its links. Nodes that then lack
    a required input are removed too (cascading), so optional reference slots (e.g.
    TextEncodeQwenImageEditPlus image2..image3) simply go unused.
  * Unedited ``seed`` / ``noise_seed`` values (also dotted, e.g. ``sampling_mode.seed``)
    are randomized (``randomize_seeds``), otherwise ComfyUI would return its cached
    result for an identical graph.
  * Before queueing, node types and combo values (model files, samplers, ...) are checked
    against /object_info. ComfyUI runs a prompt when *any* output validates and silently
    drops the rest, which would look like a successful run with no result.
"""

from __future__ import annotations

import base64
import copy
import hashlib
import io
import json
import mimetypes
import os
import random
import re
import threading
import time
from pathlib import Path
from typing import Any, Callable, Dict, Optional
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import parse_qs, quote, urlencode, urlsplit

import requests  # the launcher patches requests with the ComfyUI login token

GRAPHS_DIR = "graphs"
_ID_RE = re.compile(r"^[a-z0-9_]{1,64}$")
_MODEL_FILE_RE = re.compile(r"\.(safetensors|sft|gguf|ckpt|pt|pth|bin|onnx)$", re.I)
_SEED_INPUTS = {"seed", "noise_seed"}
_UPLOAD_FLAGS = {"image_upload": "image", "video_upload": "video",
                 "audio_upload": "audio", "file_upload": "file"}
# Upload-flagged inputs that don't read from the input folder.
_NO_UPLOAD_CLASSES = {"LoadImageOutput", "Painter"}
_FALLBACK_FILE_INPUTS = {"image": "image", "video": "video", "audio": "audio", "file": "file"}
_KIND_DEFAULT_EXT = {"image": ".png", "video": ".mp4", "audio": ".wav", "file": ".bin"}
_MAX_STR = 50_000
_MAX_LIST = 500


def _sniff_ext(raw: bytes) -> Optional[str]:
    head = raw[:64]
    if head.startswith(b"\x89PNG"):
        return ".png"
    if head.startswith(b"\xff\xd8\xff"):
        return ".jpg"
    if head.startswith(b"GIF8"):
        return ".gif"
    if head.startswith(b"RIFF") and len(head) >= 12:
        return {b"WEBP": ".webp", b"WAVE": ".wav", b"AVI ": ".avi"}.get(head[8:12])
    if head[4:8] == b"ftyp":
        brand = head[8:12]
        if brand == b"qt  ":
            return ".mov"
        if brand in (b"M4A ", b"M4B "):
            return ".m4a"
        return ".mp4"
    if head.startswith(b"\x1aE\xdf\xa3"):
        return ".webm" if b"webm" in raw[:4096] else ".mkv"
    if head.startswith(b"OggS"):
        return ".ogg"
    if head.startswith(b"fLaC"):
        return ".flac"
    if head.startswith(b"ID3") or head[:2] in (b"\xff\xfb", b"\xff\xf3", b"\xff\xf2"):
        return ".mp3"
    if head.startswith(b"glTF"):
        return ".glb"
    if head.startswith(b"BM"):
        return ".bmp"
    if head[:4] in (b"II*\x00", b"MM\x00*"):
        return ".tiff"
    return None


def _ext_from_name(name: str) -> Optional[str]:
    ext = os.path.splitext(name or "")[1].lower()
    return ext if re.fullmatch(r"\.[a-z0-9]{1,5}", ext or "") else None


class JsonTools:
    def __init__(self, *, comfy_url: str, workflow_dir: str, full_graphs: bool,
                 comfyui_client, asset_registry, build_response: Callable[..., dict],
                 guess_outputs: Callable[[dict], Any], public_base: Callable[[], str],
                 max_upload_mb: int = 512):
        self.comfy_url = comfy_url.rstrip("/")
        self.graphs_dir = Path(workflow_dir) / GRAPHS_DIR
        self.full = full_graphs
        self.client = comfyui_client
        self.registry = asset_registry
        self.build_response = build_response
        self.guess_outputs = guess_outputs
        self.public_base = public_base
        self.max_upload = max_upload_mb * 1024 * 1024
        self._oi: Optional[dict] = None
        self._oi_at = 0.0
        self._oi_lock = threading.Lock()

    # ------------------------------------------------------------------ helpers
    def object_info(self) -> Optional[dict]:
        with self._oi_lock:
            if self._oi is not None and time.time() - self._oi_at < 300:
                return self._oi
            try:
                r = requests.get(f"{self.comfy_url}/object_info", timeout=20)
                r.raise_for_status()
                self._oi, self._oi_at = r.json(), time.time()
            except Exception:  # noqa: BLE001 - fall back to the name heuristic
                pass
            return self._oi

    def file_input_kind(self, class_type: str, input_name: str) -> Optional[str]:
        if class_type in _NO_UPLOAD_CLASSES:
            return None
        oi = self.object_info()
        if oi and class_type in oi:
            spec_all = oi[class_type].get("input") or {}
            for sect in ("required", "optional"):
                spec = (spec_all.get(sect) or {}).get(input_name)
                if isinstance(spec, list) and len(spec) > 1 and isinstance(spec[1], dict):
                    for flag, kind in _UPLOAD_FLAGS.items():
                        if spec[1].get(flag):
                            return kind
            return None
        if "load" in class_type.lower():
            return _FALLBACK_FILE_INPUTS.get(input_name)
        return None

    @staticmethod
    def _combo_options(spec: Any) -> Optional[list]:
        if not isinstance(spec, list) or not spec:
            return None
        if isinstance(spec[0], list):
            return spec[0]
        if spec[0] == "COMBO" and len(spec) > 1 and isinstance(spec[1], dict) \
                and isinstance(spec[1].get("options"), list) \
                and all(isinstance(o, (str, int, float)) for o in spec[1]["options"]):
            return spec[1]["options"]
        return None

    def _validation_errors(self, graph: dict, oi: dict) -> list:
        errs = []
        for nid, node in graph.items():
            ct = str(node.get("class_type", ""))
            if ct not in oi:
                errs.append(f"node {nid}: node type {ct!r} is not installed on this server")
                continue
            spec_all = oi[ct].get("input") or {}
            for inp, val in (node.get("inputs") or {}).items():
                if isinstance(val, list) or self.file_input_kind(ct, inp):
                    continue
                spec = (spec_all.get("required") or {}).get(inp) \
                    or (spec_all.get("optional") or {}).get(inp)
                opts = self._combo_options(spec)
                if opts is not None and val not in opts:
                    base = str(val).replace("\\", "/").rsplit("/", 1)[-1]
                    alt = [o for o in opts if isinstance(o, str)
                           and o.replace("\\", "/").rsplit("/", 1)[-1] == base]
                    if alt:
                        errs.append(f"node {nid} ({ct}).{inp}: {val!r} not found; the same file "
                                    f"is installed as {alt[0]!r}")
                        continue
                    errs.append(f"node {nid} ({ct}).{inp}: {val!r} is not available here "
                                f"(choices: {', '.join(map(str, opts[:12]))}"
                                f"{', ...' if len(opts) > 12 else ''})")
        return errs

    def validate(self, graph: dict) -> None:
        """Catch missing node types / model files before queueing: ComfyUI accepts a prompt
        when *any* output validates and silently skips the rest, which looks like success."""
        oi = self.object_info()
        if not oi:
            return
        errs = self._validation_errors(graph, oi)
        if errs:
            with self._oi_lock:
                self._oi = None  # a model may have just been added: re-check once with fresh info
            oi = self.object_info()
            errs = self._validation_errors(graph, oi) if oi else errs
        if errs:
            more = f" (+{len(errs) - 8} more)" if len(errs) > 8 else ""
            raise ValueError("workflow can't run on this server: " + "; ".join(errs[:8]) + more)

    def input_spec(self, class_type: str, input_name: str) -> Any:
        spec_all = ((self.object_info() or {}).get(class_type) or {}).get("input") or {}
        return (spec_all.get("required") or {}).get(input_name) \
            or (spec_all.get("optional") or {}).get(input_name)

    def int_range(self, class_type: str, input_name: str) -> tuple:
        """Seed range from the node's own min/max (ComfyUI rejects values past max)."""
        spec = self.input_spec(class_type, input_name)
        opts = spec[1] if isinstance(spec, list) and len(spec) > 1 and isinstance(spec[1], dict) else {}
        lo, hi = opts.get("min", 0), opts.get("max", 2**32 - 1)
        try:
            lo, hi = max(0, int(lo)), int(hi)
        except (TypeError, ValueError):
            lo, hi = 0, 2**32 - 1
        return (lo, hi) if hi > lo else (0, 2**32 - 1)

    def is_model_choice(self, class_type: str, input_name: str) -> bool:
        """A dropdown that lists model files (even if the saved value is e.g. "None")."""
        opts = self._combo_options(self.input_spec(class_type, input_name))
        return bool(opts) and any(isinstance(o, str) and _MODEL_FILE_RE.search(o) for o in opts)

    # ------------------------------------------------------------------ models
    def _get_json(self, path: str) -> Any:
        r = requests.get(f"{self.comfy_url}{path}", timeout=30)
        r.raise_for_status()
        return r.json()

    def list_model_files(self, folder: str = "") -> dict:
        """One level of ComfyUI's model tree, from its own /models API (so extra model
        paths and symlinked cold storage are included)."""
        parts = [p for p in str(folder or "").replace("\\", "/").strip().strip("/").split("/") if p]
        if any(p in (".", "..") for p in parts):
            raise ValueError("folder must be a model folder path like 'loras' or 'loras/qwenedit'")
        types = self._get_json("/models")
        if not parts:
            def count(t: str) -> tuple:
                try:
                    return t, len(self._get_json(f"/experiment/models/{quote(t)}"))
                except Exception:  # noqa: BLE001
                    return t, None
            with ThreadPoolExecutor(8) as ex:
                counts = dict(ex.map(count, types))
            rows = [{"folder": t, "files": counts[t]} for t in types if counts.get(t)]
            return {"folder": "", "folders": rows,
                    "empty_folders": [t for t in types if not counts.get(t)],
                    "next": "list_model_files(folder) to see a folder's files and sub-folders"}
        top = parts[0]
        if top not in types:
            raise ValueError(f"unknown model folder {top!r}; folders: {', '.join(types)}")
        prefix = "/".join(parts[1:])
        prefix = prefix + "/" if prefix else ""
        seen, subdirs, files = set(), {}, []
        for item in self._get_json(f"/experiment/models/{quote(top)}"):
            name = str(item.get("name", "")).replace("\\", "/")
            if name in seen or not name.startswith(prefix):
                continue
            seen.add(name)
            rest = name[len(prefix):]
            if "/" in rest:
                d = rest.split("/", 1)[0]
                subdirs[d] = subdirs.get(d, 0) + 1
                continue
            rec = {"name": rest, "path": name}
            if isinstance(item.get("size"), (int, float)):
                rec["size_gb"] = round(item["size"] / 1e9, 2)
            if isinstance(item.get("modified"), (int, float)):
                rec["modified"] = time.strftime("%Y-%m-%d", time.gmtime(item["modified"]))
            files.append(rec)
        if prefix and not files and not subdirs:
            raise ValueError(f"no such folder: {'/'.join(parts)}")
        files.sort(key=lambda r: r["name"].lower())
        out = {"folder": "/".join(parts),
               "folders": [{"name": d, "folder": "/".join(parts + [d]), "files": n}
                           for d, n in sorted(subdirs.items(), key=lambda kv: kv[0].lower())],
               "files": files[:_MAX_LIST], "file_count": len(files)}
        if len(files) > _MAX_LIST:
            out["truncated"] = True
        return out

    def required_inputs(self, class_type: str) -> set:
        oi = self.object_info() or {}
        return set(((oi.get(class_type) or {}).get("input") or {}).get("required") or {})

    def is_output_node(self, class_type: str) -> bool:
        oi = self.object_info() or {}
        return bool((oi.get(class_type) or {}).get("output_node"))

    def file_inputs(self, graph: dict) -> list:
        out = []
        for nid, node in graph.items():
            if not isinstance(node, dict):
                continue
            ct = str(node.get("class_type", ""))
            for inp, val in (node.get("inputs") or {}).items():
                if isinstance(val, list):
                    continue
                kind = self.file_input_kind(ct, inp)
                if kind:
                    out.append({"node_id": nid, "input": inp, "kind": kind, "class_type": ct,
                                "title": (node.get("_meta") or {}).get("title") or ct,
                                "current": val})
        return sorted(out, key=lambda r: (r["kind"], str(r["title"]), r["node_id"]))

    def load_ref(self, workflow_id: str) -> dict:
        wid = str(workflow_id or "").strip().lower()
        if not _ID_RE.match(wid):
            raise ValueError(f"unknown workflow_id {workflow_id!r} (see list_workflow_json)")
        path = self.graphs_dir / f"{wid}.json"
        try:
            rec = json.loads(path.read_text())
        except (OSError, json.JSONDecodeError):
            raise ValueError(f"unknown workflow_id {workflow_id!r} (see list_workflow_json)") from None
        if not isinstance(rec, dict) or not isinstance(rec.get("graph"), dict):
            raise ValueError(f"workflow {wid!r} has no usable graph")
        return rec

    def upload(self, value: str, kind: str) -> str:
        val = value.strip()
        if val.startswith("data:"):
            header, _, b64 = val.partition(",")
            try:
                raw = base64.b64decode(b64, validate=False)
            except Exception as exc:  # noqa: BLE001
                raise ValueError(f"bad data: URI ({exc})") from None
            ctype = header[5:].split(";")[0]
            name_hint = ""
        else:
            with requests.get(val, timeout=(15, 120), stream=True) as r:
                r.raise_for_status()
                buf = io.BytesIO()
                for chunk in r.iter_content(1 << 20):
                    buf.write(chunk)
                    if buf.tell() > self.max_upload:
                        raise ValueError(f"file larger than {self.max_upload >> 20} MB: {val}")
                raw = buf.getvalue()
                ctype = (r.headers.get("Content-Type") or "").split(";")[0].strip()
            parts = urlsplit(val)
            q = parse_qs(parts.query)
            name_hint = (q.get("filename") or [""])[0] or os.path.basename(parts.path)
        if not raw:
            raise ValueError(f"empty file: {val[:120]}")
        # Family bridge: only real media. The bridge can reach localhost-only services and
        # the stored copy is readable back through the auth-less open ComfyUI's /view.
        if not self.full and _sniff_ext(raw) is None:
            raise ValueError(f"not a recognized image/video/audio file: {val[:120]}")
        ext = (_sniff_ext(raw) or _ext_from_name(name_hint)
               or (mimetypes.guess_extension(ctype) if ctype else None)
               or _KIND_DEFAULT_EXT.get(kind, ".bin"))
        fname = f"mcp_{hashlib.sha256(raw).hexdigest()[:16]}{ext}"
        resp = requests.post(f"{self.comfy_url}/upload/image",
                             files={"image": (fname, io.BytesIO(raw), "application/octet-stream")},
                             data={"overwrite": "true", "type": "input"}, timeout=300)
        resp.raise_for_status()
        j = resp.json()
        name = j.get("name", fname)
        sub = j.get("subfolder", "")
        return f"{sub}/{name}" if sub else name

    # ------------------------------------------------------------------ editing
    def apply_edits(self, graph: dict, ref: Optional[dict], edits: dict, report: dict) -> set:
        """Apply {node_id: {input: value}} in place; returns the (node, input) pairs set."""
        touched: set = set()
        if not isinstance(edits, dict):
            raise ValueError("edits must be an object: {node_id: {input_name: value}}")
        for nid, changes in edits.items():
            nid = str(nid)
            if nid not in graph:
                raise ValueError(f"edits: node {nid!r} is not in the workflow")
            if not isinstance(changes, dict):
                raise ValueError(f"edits[{nid!r}] must be an object of input_name: value")
            ins = graph[nid].setdefault("inputs", {})
            for inp, val in changes.items():
                inp = str(inp)
                if not self.full:
                    self._check_restricted(ref or graph, nid, inp, val)
                if val is None:
                    if not self.full:
                        raise ValueError("edits: removing inputs needs the owner bridge")
                    ins.pop(inp, None)
                else:
                    if isinstance(val, str) and len(val) > _MAX_STR:
                        raise ValueError(f"edits[{nid!r}][{inp!r}] is longer than {_MAX_STR} characters")
                    ins[inp] = val
                touched.add((nid, inp))
        report["edited"] = sorted(f"{n}.{i}" for n, i in touched)
        return touched

    def _check_restricted(self, ref: dict, nid: str, inp: str, val: Any) -> None:
        node = ref.get(nid)
        where = f"edits[{nid!r}][{inp!r}]"
        if not isinstance(node, dict) or inp not in (node.get("inputs") or {}):
            raise ValueError(f"{where}: this bridge only changes existing inputs of the saved workflow")
        cur = node["inputs"][inp]
        if isinstance(cur, list):
            raise ValueError(f"{where}: that input is wired to another node and can't be changed here")
        if not isinstance(val, (str, int, float, bool)):
            raise ValueError(f"{where}: value must be a string, number or boolean")
        if any(isinstance(v, str) and _MODEL_FILE_RE.search(v.strip()) for v in (cur, val)) \
                or self.is_model_choice(str(node.get("class_type", "")), inp):
            raise ValueError(f"{where}: model files (checkpoints, LoRAs, ...) can't be changed on this bridge")

    def resolve_files(self, graph: dict, report: dict) -> None:
        uploads = []
        for nid, node in graph.items():
            ct = str(node.get("class_type", ""))
            for inp, val in list((node.get("inputs") or {}).items()):
                if not isinstance(val, str):
                    continue
                v = val.strip()
                if not (v.startswith(("http://", "https://")) or v.startswith("data:")):
                    continue
                kind = self.file_input_kind(ct, inp)
                if not kind:
                    continue
                try:
                    node["inputs"][inp] = self.upload(v, kind)
                except Exception as exc:  # noqa: BLE001
                    raise ValueError(f"could not load {kind} for node {nid} ({inp}): {exc}") from None
                uploads.append(f"{nid}.{inp} -> {node['inputs'][inp]}")
        if uploads:
            report["uploaded"] = uploads

    def prune_empty_loaders(self, graph: dict, report: dict) -> None:
        drop = set()
        for nid, node in graph.items():
            ct = str(node.get("class_type", ""))
            for inp, val in (node.get("inputs") or {}).items():
                if (val is None or (isinstance(val, str) and not val.strip())) \
                        and self.file_input_kind(ct, inp):
                    drop.add(nid)
        removed = []
        while drop:
            for nid in drop:
                graph.pop(nid, None)
            removed.extend(sorted(drop))
            nxt = set()
            for nid, node in graph.items():
                ins = node.get("inputs") or {}
                lost = [k for k, v in ins.items()
                        if isinstance(v, list) and len(v) == 2 and str(v[0]) in drop]
                for k in lost:
                    del ins[k]
                if set(lost) & self.required_inputs(str(node.get("class_type", ""))):
                    nxt.add(nid)
            drop = nxt
        if removed:
            report["removed_unused_nodes"] = removed
            if not any(self.is_output_node(str(n.get("class_type", ""))) for n in graph.values()):
                raise ValueError("no output node left after removing the empty file inputs "
                                 f"({', '.join(removed)}); provide those files")

    def randomize(self, graph: dict, touched: set, report: dict) -> None:
        done = []
        for nid, node in graph.items():
            for inp in list(node.get("inputs") or {}):
                if inp.rsplit(".", 1)[-1] not in _SEED_INPUTS:
                    continue
                if (nid, inp) in touched or not isinstance(node["inputs"][inp], int) \
                        or isinstance(node["inputs"][inp], bool):
                    continue
                lo, hi = self.int_range(str(node.get("class_type", "")), inp)
                node["inputs"][inp] = random.randint(lo, hi)
                done.append(f"{nid}.{inp}")
        if done:
            report["randomized_seeds"] = done

    def outputs(self, raw_outputs: dict) -> list:
        base = self.public_base().rstrip("/")
        out = []
        for nid, data in (raw_outputs or {}).items():
            if not isinstance(data, dict):
                continue
            for key, items in data.items():
                if not isinstance(items, list):
                    continue
                for it in items:
                    if not isinstance(it, dict) or not it.get("filename"):
                        continue
                    q = urlencode({"filename": it["filename"], "subfolder": it.get("subfolder", ""),
                                   "type": it.get("type", "output")})
                    url = f"{base}/view?{q}"
                    rec = {"node_id": nid, "kind": key, "filename": it["filename"], "url": url}
                    if os.path.splitext(it["filename"])[1].lower() in (".png", ".jpg", ".jpeg", ".webp", ".gif"):
                        rec["markdown"] = f"![{it['filename']}]({url})"
                    out.append(rec)
        return out


def register(mcp, tools: JsonTools) -> None:
    mode_note = (
        "This bridge accepts a full custom `graph` and structural edits."
        if tools.full else
        "This bridge only accepts `workflow_id` + `edits` that change existing, unwired "
        "inputs of that saved workflow (no new nodes, links or model-file changes).")

    @mcp.tool()
    def list_workflow_json() -> dict:
        """List the saved ComfyUI workflows you can fetch with get_workflow_json and run with
        run_workflow_json (including ones that have no dedicated tool).

        Returns workflow ids, descriptions, and how many image/video/audio file inputs each has.
        """
        rows = []
        if tools.graphs_dir.is_dir():
            for path in sorted(tools.graphs_dir.glob("*.json")):
                try:
                    rec = json.loads(path.read_text())
                except (OSError, json.JSONDecodeError):
                    continue
                g = rec.get("graph") if isinstance(rec, dict) else None
                if not isinstance(g, dict):
                    continue
                kinds: Dict[str, int] = {}
                for fi in tools.file_inputs(g):
                    kinds[fi["kind"]] = kinds.get(fi["kind"], 0) + 1
                row = {"workflow_id": path.stem, "name": rec.get("name"),
                       "description": rec.get("description") or "",
                       "file_inputs": kinds, "nodes": len(g),
                       "exported_at": rec.get("exported_at")}
                oi = tools.object_info()
                if oi and tools._validation_errors(g, oi):
                    row["runnable"] = False
                    row["problem"] = "needs node types or model files that aren't installed " \
                                     "(see get_workflow_json)"
                rows.append(row)
        return {"workflows": rows, "count": len(rows),
                "next": "get_workflow_json(workflow_id) for the graph; run_workflow_json to run it"}

    @mcp.tool()
    def get_workflow_json(workflow_id: str) -> dict:
        """Get a saved ComfyUI workflow as an API-format graph so you can edit and run it.

        Returns `graph` ({node_id: {class_type, inputs, _meta.title}}; an input that is a
        ["node_id", index] pair is a link to another node's output) and `file_inputs`: every
        image/video/audio loader (node_id, input, kind, title, current file).
        To run it, call run_workflow_json(workflow_id, edits={node_id: {input: value}}) with
        only the inputs you change, e.g. the prompt text and the loaders' files (pass a URL of
        an earlier result or any reachable http(s) URL / data: URI; the bridge uploads it).
        Loaders you leave empty ("") are dropped if their slot is optional.
        """
        rec = tools.load_ref(workflow_id)
        g = rec["graph"]
        out = {"workflow_id": rec.get("workflow_id") or workflow_id,
               "name": rec.get("name"), "description": rec.get("description") or "",
               "graph": g, "file_inputs": tools.file_inputs(g),
               "mode": "full" if tools.full else "edits", "note": mode_note}
        oi = tools.object_info()
        problems = tools._validation_errors(g, oi) if oi else []
        if problems:
            out["problems"] = problems
        return out

    @mcp.tool()
    def run_workflow_json(workflow_id: Optional[str] = None,
                          edits: Optional[Dict[str, Dict[str, Any]]] = None,
                          graph: Optional[Dict[str, Any]] = None,
                          randomize_seeds: bool = True) -> dict:
        """Run a ComfyUI workflow from its API-format JSON.

        Usually: workflow_id (from list_workflow_json) plus `edits` =
        {node_id: {input_name: new_value}} with only what you change (prompt text, sizes,
        steps, file inputs ...). File inputs (LoadImage.image, LoadVideo.file,
        LoadAudio.audio, ...) take an http(s) URL or data: URI; the bridge uploads it.
        Leave a loader "" to drop an optional reference slot. Unedited seeds are randomized
        unless randomize_seeds=false. Alternatively pass a whole API `graph` (owner bridge).
        Returns asset_url / markdown for the main result plus `outputs` (every file the run
        saved), or {status: running, prompt_id} for long jobs (poll get_job).
        Show results by copying the `markdown` field verbatim.
        """
        report: Dict[str, Any] = {}
        try:
            ref = None
            if isinstance(graph, str):
                graph = json.loads(graph)
            if graph is not None:
                if not tools.full:
                    raise ValueError("custom graphs need the owner bridge; use workflow_id + edits")
                if not isinstance(graph, dict) or not graph or not all(
                        isinstance(n, dict) and n.get("class_type") for n in graph.values()):
                    if isinstance(graph, dict) and isinstance(graph.get("nodes"), list):
                        raise ValueError("that is a UI-format workflow; send the API format "
                                         "({node_id: {class_type, inputs}}) from get_workflow_json")
                    raise ValueError("graph must be an API-format object {node_id: {class_type, inputs}}")
                work = copy.deepcopy(graph)
                wid = str(workflow_id or "custom_graph")
            elif workflow_id:
                rec = tools.load_ref(workflow_id)
                ref = rec["graph"]
                work = copy.deepcopy(ref)
                wid = rec.get("workflow_id") or str(workflow_id)
            else:
                raise ValueError("pass workflow_id (+ edits) or a graph")
            if isinstance(edits, str):
                edits = json.loads(edits)
            touched = tools.apply_edits(work, ref, edits, report) if edits else set()
            tools.resolve_files(work, report)
            tools.prune_empty_loaders(work, report)
            if randomize_seeds:
                tools.randomize(work, touched, report)
            tools.validate(work)
            result = tools.client.run_custom_workflow(
                work, preferred_output_keys=tools.guess_outputs(work))
            if result.get("status") == "running":
                result["applied"] = report
                return result
            resp = tools.build_response(result, wid, tools.registry,
                                        tool_name="run_workflow_json",
                                        return_inline_preview=False, session_id=None)
            outs = tools.outputs(result.get("raw_outputs") or {})
            if len(outs) > 1:
                resp["outputs"] = outs
            resp["applied"] = report
            return resp
        except Exception as exc:  # noqa: BLE001 - return a readable error to the model
            return {"error": str(exc), "applied": report}

    if tools.full:
        # Owner bridge only (ADR-0051 addendum): model swaps are allowed there, and the
        # listing names every installed model/LoRA, which family chats don't need.
        @mcp.tool()
        def list_model_files(folder: str = "") -> dict:
            """Browse the ComfyUI model files on this server, one folder level per call.

            folder="" lists the model folder types (checkpoints, loras, diffusion_models,
            text_encoders, vae, ...) with file counts. folder="loras" lists that folder's
            sub-folders and files; folder="loras/qwenedit" goes one level deeper, and so on.
            Each file's `path` is the exact value to put in a loader input of the graph
            (e.g. LoraLoaderModelOnly.lora_name, UNETLoader.unet_name, CLIPLoader.clip_name,
            VAELoader.vae_name) when editing with run_workflow_json.
            """
            try:
                return tools.list_model_files(folder)
            except Exception as exc:  # noqa: BLE001
                return {"error": str(exc)}
