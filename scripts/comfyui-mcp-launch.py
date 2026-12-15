#!/usr/bin/env python3
"""Launcher for the (vendored) joenorton/comfyui-mcp-server.

We keep the upstream clone at /srv/ai/src/comfyui-mcp-server *pristine* so it can be
updated with `git pull`. Upstream's server.py hard-codes the FastMCP bind host to
127.0.0.1, which is unreachable from the mcpo container. This launcher imports the
already-constructed `mcp` object and overrides the host (default 0.0.0.0) before
starting the streamable-http transport — no fork of upstream required.

Config via env (see comfyui-mcp.service):
  COMFYUI_URL              ComfyUI base URL (default http://127.0.0.1:8188)
  COMFY_MCP_WORKFLOW_DIR   workflow library dir
  FASTMCP_HOST             bind host for the MCP server (default 0.0.0.0)
  COMFY_MCP_PUBLIC_URL     browser-reachable ComfyUI base URL used only for
                           display/asset links (e.g. http://192.168.4.57:8188)
  COMFY_MCP_RETURN_MARKDOWN  when truthy, tools return a markdown image link for
                           inline display in mcpo/Open WebUI (not MCP ImageContent)
  COMFY_MCP_SRC            path to the upstream clone (default /srv/ai/src/comfyui-mcp-server)
  COMFY_MCP_AUTH_TOKEN       Bearer token for a login-gated ComfyUI (ComfyUI-Login);
                           injected into every request to the ComfyUI host.
  COMFY_MCP_AUTH_TOKEN_FILE  path to a file whose FIRST LINE is that token (e.g. the
                           secure instance's comfyui/login/PASSWORD). Preferred over
                           COMFY_MCP_AUTH_TOKEN so the secret never lands in a unit
                           file or env. Re-read whenever the file changes, so a
                           password change needs no bridge restart. Ignored if
                           COMFY_MCP_AUTH_TOKEN is set.
  COMFY_MCP_EXPORT_SOURCE  folder of saved ComfyUI workflows this bridge serves as
                           tools (e.g. comfyui/user/default/workflows/mcp/family).
                           When set, a watcher exports it into COMFY_MCP_WORKFLOW_DIR
                           with scripts/comfyui_workflow_export.py and restarts the
                           bridge (exit 75) when the tool list changes (ADR-0050).
  COMFY_MCP_EXPORT_INTERVAL  seconds between folder checks (default 15)
  COMFY_MCP_EXPORT_PYTHON  Playwright venv python (default /srv/ai/venvs/browser/bin/python)
"""
import os
import sys
import time
from urllib.parse import urlsplit

SCRIPTS_DIR = os.path.dirname(os.path.abspath(__file__))
SRC = os.getenv("COMFY_MCP_SRC", "/srv/ai/src/comfyui-mcp-server")
sys.path.insert(0, SRC)
# publish-root detection uses cwd; run from the repo root like upstream expects.
os.chdir(SRC)


_AUTH_TOKEN_ENV = os.getenv("COMFY_MCP_AUTH_TOKEN", "").strip()
_AUTH_TOKEN_FILE = os.getenv("COMFY_MCP_AUTH_TOKEN_FILE", "").strip()
_auth_file = {"key": None, "token": ""}  # last read of _AUTH_TOKEN_FILE


def _auth_token() -> str:
    """Bearer token for a login-gated ComfyUI: COMFY_MCP_AUTH_TOKEN, else the first
    line of COMFY_MCP_AUTH_TOKEN_FILE.

    The file is re-read whenever its inode/size/mtime changes. A password reset
    (scripts/reset-comfyui-password.sh, then a new password set at /login) replaces
    the file, so the next ComfyUI call already uses the new token (audit B6). While
    the file is missing or unreadable the token is "" and calls go out without auth.
    """
    if _AUTH_TOKEN_ENV:
        return _AUTH_TOKEN_ENV
    try:
        st = os.stat(_AUTH_TOKEN_FILE)
        key = (st.st_ino, st.st_size, st.st_mtime_ns)
        if key != _auth_file["key"]:
            with open(_AUTH_TOKEN_FILE, "r", encoding="utf-8") as fh:
                token = fh.readline().strip()
            print(f"[comfyui-mcp] auth token read from {_AUTH_TOKEN_FILE!r}", flush=True)
            _auth_file.update(key=key, token=token)
    except OSError as exc:  # missing/unreadable -> unauthenticated until it reappears
        if _auth_file["key"] != "unreadable":
            print(f"[comfyui-mcp] auth token file {_AUTH_TOKEN_FILE!r} unreadable: {exc}",
                  file=sys.stderr, flush=True)
        _auth_file.update(key="unreadable", token="")
    return _auth_file["token"]


# The (vendored) upstream talks to ComfyUI with module-level requests.get/post/head
# calls (no shared Session, no auth header). A login-gated instance (ComfyUI-Login,
# our :8189 "secure" canvas) rejects every unauthenticated call with 401/redirect.
# Rather than fork upstream, wrap requests.Session.request to attach
# `Authorization: Bearer <token>` for requests aimed at the ComfyUI host — including
# the import-time availability probe (so the bridge starts NON-degraded on secure)
# and the server-side asset HEAD/GET used to size/preview outputs. Installed BEFORE
# `import server` for exactly that reason. The token is looked up per request
# (_auth_token), so the wrapper is installed whenever a token source is configured,
# even if the file is missing at start. No-op when none is configured, so the
# open (:8188, auth-less) bridge behaves exactly as before.
if _AUTH_TOKEN_ENV or _AUTH_TOKEN_FILE:
    import requests

    # Authenticate requests to EITHER the connection host (COMFYUI_URL, used for
    # queueing + history polling) OR the public/display host (COMFY_MCP_PUBLIC_URL,
    # used by the server-side asset HEAD/GET that sizes outputs and builds the inline
    # preview). Both point at the same login-gated ComfyUI, just via different
    # host:port (127.0.0.1:8189 vs 192.168.4.57:8189); without the public one those
    # asset fetches 401 and the preview/metadata silently drops.
    _AUTH_HOSTPORTS = set()
    for _u in (os.getenv("COMFYUI_URL", "http://127.0.0.1:8188"),
               os.getenv("COMFY_MCP_PUBLIC_URL", "")):
        _u = (_u or "").strip()
        if _u:
            _AUTH_HOSTPORTS.add(urlsplit(_u).netloc)
    _orig_request = requests.sessions.Session.request

    def _request_with_auth(self, method, url, *args, **kwargs):
        try:
            same_host = urlsplit(url).netloc in _AUTH_HOSTPORTS
        except Exception:
            same_host = False
        token = _auth_token() if same_host else ""
        if token:
            headers = dict(kwargs.get("headers") or {})
            headers.setdefault("Authorization", f"Bearer {token}")
            kwargs["headers"] = headers
        return _orig_request(self, method, url, *args, **kwargs)

    requests.sessions.Session.request = _request_with_auth
    print(f"[comfyui-mcp] Bearer auth enabled for ComfyUI at {sorted(_AUTH_HOSTPORTS)}",
          flush=True)

# --------------------------------------------------------------------------- #
# UI-defaults workflow patches (see scripts/comfyui_workflow_import.py).
#
# The bridge advertises a tool parameter for every PARAM_ placeholder an imported
# workflow exposes, and at render time fills omitted params from the vendored
# DefaultsManager's HARDCODED image defaults (width/height 512, steps 20) — NOT
# from the values you set in the ComfyUI UI. That's why an omitted `steps` became
# 20 instead of your workflow's 8. It also marks any placeholder outside a small
# hardcoded set (e.g. input_image, megapixels, length) as *required*.
#
# These two class patches make imported workflows honor the UI:
#   1. Relax `required` so ONLY `prompt` and `input_image` are mandatory; every
#      other omitted knob falls back to the workflow's own captured UI value.
#      Must run BEFORE `import server` because tool signatures (required vs
#      optional) are frozen when the generation tools are registered at import.
#   2. Wrap `render_workflow` to (a) merge the workflow's per-file `meta.json`
#      `defaults` (the captured UI values) UNDER the caller-provided params so an
#      omitted knob uses the UI value instead of the hardcoded 512/20, and (b)
#      resolve `input_image`-kind params by uploading a URL / data-URI / bytes to
#      ComfyUI's /upload/image and substituting the stored filename.
# Toggle off with COMFY_MCP_UI_DEFAULTS=0.
# --------------------------------------------------------------------------- #
if os.getenv("COMFY_MCP_UI_DEFAULTS", "1").strip().lower() not in ("0", "false", "no", "off"):
    import io as _io
    import base64 as _base64
    import hashlib as _hashlib
    from managers import workflow_manager as _wm  # noqa: E402

    _IMAGE_SIGS = ((b"\x89PNG", ".png"), (b"\xff\xd8\xff", ".jpg"),
                   (b"RIFF", ".webp"), (b"GIF8", ".gif"))

    _ALWAYS_REQUIRED = {"prompt", "input_image"}
    _COMFY_URL = os.getenv("COMFYUI_URL", "http://127.0.0.1:8188").rstrip("/")

    # The vendored default for an unknown placeholder is "Value for 'input_image'.",
    # which gives the model no idea what to pass. Parameter descriptions only reach
    # the workflow catalog, not the tool schema, so the guidance is also appended
    # to the description of every tool whose workflow takes an input image.
    _INPUT_IMAGE_HELP = (
        "The image to use (e.g. to edit). Pass the exact http(s) URL of an image "
        "generated earlier in this chat (copy it from that result's markdown), "
        "another reachable image URL, or a data: URI."
    )
    _wm.PLACEHOLDER_DESCRIPTIONS.setdefault("input_image", _INPUT_IMAGE_HELP)

    _orig_derive_description = _wm.WorkflowManager._derive_description

    def _derive_description_with_image_help(self, stem):
        desc = _orig_derive_description(self, stem)
        try:
            path = self._safe_workflow_path(stem)
            takes_image = bool(path) and "PARAM_INPUT_IMAGE" in path.read_text()
            meta = self._load_workflow_metadata(path) if path else {}
        except OSError:
            takes_image, meta = False, {}
        # The vendored description is generic ("Execute the '<stem>' ComfyUI
        # workflow" + display rules). Put the workflow's own description (meta.json,
        # e.g. from an exported workflow's "MCP description" note) in front of it so
        # the model can tell tools apart.
        own = meta.get("description") if isinstance(meta, dict) else None
        if isinstance(own, str) and own.strip() and not own.startswith("Execute the '"):
            desc = own.strip().rstrip(".") + ". " + desc
        if takes_image:
            desc += (" This workflow transforms an input image: describe the change in "
                     "'prompt' and pass the image as 'input_image'. " + _INPUT_IMAGE_HELP)
            extra = [n for n in ("input_image_2", "input_image_3")
                     if f"PARAM_{n.upper()}" in path.read_text()]
            if extra:
                desc += (" Optional extra reference images (same formats): "
                         + ", ".join(f"'{n}'" for n in extra) + ".")
        return desc

    _wm.WorkflowManager._derive_description = _derive_description_with_image_help

    # --- (1) required-relax ------------------------------------------------- #
    _orig_extract = _wm.WorkflowManager._extract_parameters

    def _extract_parameters_relaxed(self, workflow):
        params = _orig_extract(self, workflow)
        for name, param in params.items():
            param.required = name in _ALWAYS_REQUIRED
        return params

    _wm.WorkflowManager._extract_parameters = _extract_parameters_relaxed

    # --- input_image upload helper ------------------------------------------ #
    def _upload_input_image(value):
        """Return a ComfyUI-input filename for a URL / data-URI / bare name."""
        import requests  # local import; requests already patched for auth above
        val = str(value).strip()
        if not val:
            return val
        # A bare filename with no scheme/path is assumed to already live in the
        # ComfyUI input dir (or a prior upload) -> pass through unchanged.
        if "://" not in val and not val.startswith("data:") and "/" not in val:
            return val
        try:
            if val.startswith("data:"):
                _, _, b64 = val.partition(",")
                raw = _base64.b64decode(b64)
            else:
                r = requests.get(val, timeout=30)
                r.raise_for_status()
                raw = r.content
            # Content-addressed name: ComfyUI's /view?filename=... links would
            # otherwise all upload as "view", overwriting each other.
            ext = next((e for sig, e in _IMAGE_SIGS if raw.startswith(sig)), None)
            if ext == ".webp" and raw[8:12] != b"WEBP":
                ext = None
            if ext is None:
                # Only real images: the bridge can reach localhost-only services, and
                # whatever it stores is readable back through ComfyUI's /view.
                raise ValueError("not a PNG/JPEG/WebP/GIF image")
            fname = f"mcp_{_hashlib.sha256(raw).hexdigest()[:16]}{ext}"
            files = {"image": (fname, _io.BytesIO(raw), "application/octet-stream")}
            resp = requests.post(f"{_COMFY_URL}/upload/image", files=files,
                                 data={"overwrite": "true", "type": "input"}, timeout=60)
            resp.raise_for_status()
            j = resp.json()
            name = j.get("name", fname)
            sub = j.get("subfolder", "")
            return f"{sub}/{name}" if sub else name
        except Exception as exc:  # noqa: BLE001 - surface a clear render error
            print(f"[comfyui-mcp] input_image upload failed for {val!r}: {exc}",
                  file=sys.stderr, flush=True)
            return val

    # --- (2) render_workflow: merge UI defaults + resolve input images ------- #
    _orig_render = _wm.WorkflowManager.render_workflow

    def _render_with_ui_defaults(self, definition, provided_params, defaults_manager=None):
        merged = dict(provided_params or {})
        try:
            meta_path = self._safe_workflow_path(definition.workflow_id)
            meta = self._load_workflow_metadata(meta_path) if meta_path else {}
        except Exception:  # noqa: BLE001
            meta = {}
        ui_defaults = meta.get("defaults", {}) if isinstance(meta, dict) else {}
        param_meta = meta.get("params", {}) if isinstance(meta, dict) else {}

        # Fill omitted knobs from the workflow's captured UI values (seed stays
        # unset so the vendored render randomizes it).
        for name, param in definition.parameters.items():
            if name == "seed":
                continue
            if merged.get(name) is None and name in ui_defaults:
                merged[name] = ui_defaults[name]

        # Resolve image-kind params (upload URL/data-URI -> input filename).
        for name, info in param_meta.items():
            if isinstance(info, dict) and info.get("kind") == "image":
                if merged.get(name):
                    merged[name] = _upload_input_image(merged[name])

        workflow = _orig_render(self, definition, merged, defaults_manager)

        # Extra reference images (input_image_2/3, optional) left empty: drop their
        # loader nodes and the links into them, so the slot is simply unused
        # (e.g. TextEncodeQwenImageEditPlus image2/image3) instead of failing
        # ComfyUI validation on an empty filename.
        if isinstance(workflow, dict):
            drop = set()
            for name, info in param_meta.items():
                if (isinstance(info, dict) and info.get("kind") == "image"
                        and name != "input_image" and not merged.get(name)):
                    param = definition.parameters.get(name)
                    drop.update(str(n) for n, _i in (param.bindings if param else []))
            for nid in drop:
                workflow.pop(nid, None)
            if drop:
                for node in workflow.values():
                    ins = node.get("inputs") if isinstance(node, dict) else None
                    if isinstance(ins, dict):
                        for k in [k for k, v in ins.items()
                                  if isinstance(v, list) and len(v) == 2 and str(v[0]) in drop]:
                            del ins[k]
        return workflow

    _wm.WorkflowManager.render_workflow = _render_with_ui_defaults
    print("[comfyui-mcp] UI-defaults workflow patches active "
          "(required=prompt/input_image only; omitted knobs use meta.json UI values)",
          flush=True)

# --------------------------------------------------------------------------- #
# Saved-workflow export watcher (ADR-0050).
#
# With COMFY_MCP_EXPORT_SOURCE set, this bridge's tools are exactly the saved
# ComfyUI workflows in that folder (e.g. workflows/mcp/family). A background thread
# re-runs scripts/comfyui_workflow_export.py (Playwright venv) whenever the folder
# changes, writing the API graphs into COMFY_MCP_WORKFLOW_DIR. Graph/value edits
# hot-reload (the vendored manager re-reads a workflow by mtime). Tools, their
# parameters and descriptions are registered once at import, so when that set
# changes the bridge exits with 75 once no render is in flight; the unit restarts
# it (RestartForceExitStatus=75) and its ExecStartPost bounces mcpo. Open WebUI
# re-reads tool-server specs on use (no Redis here), so new tools show up without
# restarting it.
# --------------------------------------------------------------------------- #
_EXPORT_SOURCE = os.getenv("COMFY_MCP_EXPORT_SOURCE", "").strip()
_EXPORT_EXIT_CODE = 75
_inflight = {"n": 0}

if _EXPORT_SOURCE:
    import hashlib as _ex_hashlib
    import json as _ex_json
    import re as _ex_re
    import subprocess as _ex_subprocess
    import threading as _ex_threading
    from pathlib import Path as _ExPath

    _EX_WF_DIR = _ExPath(os.getenv("COMFY_MCP_WORKFLOW_DIR",
                                   os.path.join(SRC, "workflows")))
    _EX_WF_DIR.mkdir(parents=True, exist_ok=True)
    _EX_INTERVAL = max(5, int(os.getenv("COMFY_MCP_EXPORT_INTERVAL", "15")))
    _EX_PY = os.getenv("COMFY_MCP_EXPORT_PYTHON", "/srv/ai/venvs/browser/bin/python")
    _EX_ERROR_RETRY = 600   # re-try workflows that failed to export (e.g. node installed later)
    _EX_DOWN_RETRY = 60     # ComfyUI unreachable (quiet hours / restart)
    _EX_FAIL_RETRY = 300    # exporter crashed or timed out
    _PARAM_RE = _ex_re.compile(r'"(PARAM_[A-Z0-9_]+)"')

    def _ex_tool_signature() -> str:
        """What the vendored bridge registers at import: per workflow file its stem,
        placeholder set and description. A change needs a restart."""
        sig = []
        for p in sorted(_EX_WF_DIR.glob("*.json")):
            if p.name.endswith(".meta.json"):
                continue
            try:
                params = sorted(set(_PARAM_RE.findall(p.read_text())))
            except OSError:
                continue
            meta_p = p.with_suffix(".meta.json")
            try:
                desc = _ex_json.loads(meta_p.read_text()).get("description")
            except (OSError, ValueError, AttributeError):
                desc = None
            sig.append([p.stem, params, desc])
        return _ex_hashlib.sha256(_ex_json.dumps(sig).encode()).hexdigest()

    def _ex_fingerprint() -> tuple:
        out = []
        for d in (_ExPath(_EXPORT_SOURCE), _EX_WF_DIR):
            try:
                for p in sorted(d.glob("*.json")):
                    if p.name.startswith("."):
                        continue
                    st = p.stat()
                    out.append((str(p), st.st_size, st.st_mtime_ns))
            except OSError:
                continue
        return tuple(out)

    def _ex_run_exporter() -> tuple[int, dict]:
        env = dict(os.environ)
        env.setdefault("PLAYWRIGHT_BROWSERS_PATH", "/srv/ai/venvs/browser/pw")
        cmd = [_EX_PY, os.path.join(SCRIPTS_DIR, "comfyui_workflow_export.py"),
               "--source", _EXPORT_SOURCE, "--dest", str(_EX_WF_DIR),
               "--comfyui", os.getenv("COMFYUI_URL", "http://127.0.0.1:8188")]
        try:
            proc = _ex_subprocess.run(cmd, env=env, capture_output=True, text=True,
                                      timeout=600, cwd=SCRIPTS_DIR)
        except (OSError, _ex_subprocess.TimeoutExpired) as exc:
            return 1, {"fatal": f"{type(exc).__name__}: {exc}"}
        try:
            summary = _ex_json.loads(proc.stdout.strip().splitlines()[-1])
        except (IndexError, ValueError):
            summary = {"fatal": (proc.stderr or proc.stdout or "no output").strip()[-400:]}
        return proc.returncode, summary

    # Count whole MCP tool calls (input-image download/upload included, not just
    # the ComfyUI round-trip) so a restart never cuts one off.
    from mcp.server.fastmcp import FastMCP as _ExFastMCP

    _orig_call_tool = _ExFastMCP.call_tool
    _inflight_lock = _ex_threading.Lock()

    async def _call_tool_tracked(self, *args, **kwargs):
        with _inflight_lock:
            _inflight["n"] += 1
        try:
            return await _orig_call_tool(self, *args, **kwargs)
        finally:
            with _inflight_lock:
                _inflight["n"] -= 1

    _ExFastMCP.call_tool = _call_tool_tracked
    # Signature of what THIS process is about to register (taken before import).
    _EX_START_SIG = _ex_tool_signature()

    def _ex_loop():
        last_fp, prev_tick_fp = None, None
        hold_until, force_at = 0.0, 0.0  # first pass runs immediately
        while True:
            now = time.time()
            fp = _ex_fingerprint()
            # Wait for the folder to be quiet for one interval (a save in progress /
            # several quick saves), unless a retry is due.
            changed = fp != last_fp and fp == prev_tick_fp
            prev_tick_fp = fp
            if now >= hold_until and (changed or now >= force_at):
                rc, summary = _ex_run_exporter()
                for key in ("exported", "removed"):
                    if summary.get(key):
                        print(f"[comfyui-mcp] export {key}: {', '.join(summary[key])}", flush=True)
                for fname, err in (summary.get("errors") or {}).items():
                    print(f"[comfyui-mcp] export error {fname}: {err}", file=sys.stderr, flush=True)
                if rc == 0:
                    last_fp = prev_tick_fp = _ex_fingerprint()
                    hold_until = 0.0
                    force_at = now + _EX_ERROR_RETRY if summary.get("errors") else float("inf")
                else:
                    if rc != 2 or summary.get("fatal"):
                        print(f"[comfyui-mcp] export failed (rc={rc}): "
                              f"{summary.get('fatal') or summary.get('comfyui_unreachable')}",
                              file=sys.stderr, flush=True)
                    delay = _EX_DOWN_RETRY if rc == 2 else _EX_FAIL_RETRY
                    hold_until = force_at = now + delay
                if _ex_tool_signature() != _EX_START_SIG:
                    while True:
                        _inflight_lock.acquire()
                        if _inflight["n"] == 0:
                            break  # exit holding the lock: no new call can start
                        _inflight_lock.release()
                        time.sleep(2)
                    print("[comfyui-mcp] tool list changed — exiting so systemd restarts the "
                          f"bridge with the new tools (exit {_EXPORT_EXIT_CODE})", flush=True)
                    os._exit(_EXPORT_EXIT_CODE)
            time.sleep(_EX_INTERVAL)

    print(f"[comfyui-mcp] serving saved workflows from {_EXPORT_SOURCE} "
          f"(exported to {_EX_WF_DIR}, checked every {_EX_INTERVAL}s)", flush=True)

# Upstream server.py runs a ComfyUI availability check at *import* time and calls
# sys.exit(1) if ComfyUI is unreachable. That makes the bridge (and its :9000
# endpoint) disappear whenever ComfyUI is intentionally down — e.g. the quiet-hours
# window stops comfyui-open/secure to free the V100 overnight. When the bridge is
# gone, mcpo's "comfyui" streamable-http upstream fails to initialise at startup,
# which cancels mcpo's whole lifespan and leaves it spinning a CPU core at 100%
# (taking the healthy stdio tools down with it).
#
# To keep :9000 reachable at all times, start the bridge in a *degraded* mode when
# ComfyUI is down: neutralise the import-time hard-exit (and skip its retry sleeps)
# so the FastMCP server still comes up and serves the tool list. Tool *calls* will
# fail until ComfyUI returns, but mcpo connects cleanly and stays healthy. When
# ComfyUI comes back, calls succeed again (the client connects per request). This
# keeps the upstream clone pristine — no fork required.
_orig_exit, _orig_sleep = sys.exit, time.sleep
sys.exit = lambda *a, **k: None        # let module load past the availability guard
time.sleep = lambda *a, **k: None      # don't block on the 5-attempt backoff
try:
    import server  # noqa: E402  (module-level ComfyUI availability check runs on import)
finally:
    sys.exit, time.sleep = _orig_exit, _orig_sleep

# Upstream blocks inline for at most max_attempts=30 (~30s) polling ComfyUI history;
# on timeout it returns a "still running, use get_job(...)" handle. For a COLD render
# on the secure canvas (14GB+ model load off disk + sampling) 30s is not enough, so
# the tool hands back a job handle — and some models react by RE-QUEUEING the same
# workflow instead of polling, producing duplicate GPU jobs and a long poll loop.
# Extend the inline wait (COMFY_MCP_MAX_WAIT seconds, well under the client's ~300s
# tool timeout) so typical cold renders finish in the first call. Only overrides the
# upstream default of 30 (callers that pass an explicit value are left alone); no-op
# if the env is unset, so the open bridge is unchanged unless configured.
_max_wait = os.getenv("COMFY_MCP_MAX_WAIT", "").strip()
if _max_wait:
    import comfyui_client as _cc  # noqa: E402  (already imported via server)

    _MAX_WAIT = int(_max_wait)
    _orig_wait = _cc.ComfyUIClient._wait_for_prompt

    def _wait_for_prompt_longer(self, prompt_id, max_attempts=30):
        if max_attempts == 30:  # upstream default -> substitute our configured budget
            max_attempts = _MAX_WAIT
        return _orig_wait(self, prompt_id, max_attempts=max_attempts)

    _cc.ComfyUIClient._wait_for_prompt = _wait_for_prompt_longer
    print(f"[comfyui-mcp] inline wait extended to {_MAX_WAIT}s", flush=True)

# When markdown mode is on (COMFY_MCP_RETURN_MARKDOWN), the tool result already
# carries a browser-reachable markdown image link that Open WebUI renders inline.
# Upstream ALSO exposes a `return_inline_preview` boolean tool parameter that, when
# the model sets it True, embeds a ~16KB base64 data URI in the tool result. That
# blob is redundant for display, poisons the conversation context, and — accumulated
# across turns on a 35B model — balloons prompt-processing time into multi-minute,
# no-token-output "churn" (and 10-min upstream timeouts). Force inline preview OFF so
# only the compact markdown link is returned. `register_and_build_response` is
# imported by-name into the tool modules, so patch each already-bound reference (and
# the source) to override the flag. Set COMFY_MCP_KEEP_INLINE_PREVIEW=1 to opt out.
_markdown_on = os.getenv("COMFY_MCP_RETURN_MARKDOWN", "").strip().lower() in (
    "1", "true", "yes", "on")
_keep_preview = os.getenv("COMFY_MCP_KEEP_INLINE_PREVIEW", "").strip().lower() in (
    "1", "true", "yes", "on")
if _markdown_on and not _keep_preview:
    import tools.helpers as _helpers  # noqa: E402

    _orig_build = _helpers.register_and_build_response

    def _build_no_inline_preview(*args, **kwargs):
        kwargs["return_inline_preview"] = False  # drop the base64 blob
        return _orig_build(*args, **kwargs)

    _helpers.register_and_build_response = _build_no_inline_preview
    # Re-point the copies the tool modules imported at import time.
    for _modname in ("tools.generation", "tools.workflow"):
        _mod = sys.modules.get(_modname)
        if _mod is not None and hasattr(_mod, "register_and_build_response"):
            _mod.register_and_build_response = _build_no_inline_preview
    print("[comfyui-mcp] inline base64 preview suppressed (markdown link only)",
          flush=True)

server.mcp.settings.host = os.getenv("FASTMCP_HOST", "0.0.0.0")
_port = os.getenv("FASTMCP_PORT", "").strip()
if _port:
    server.mcp.settings.port = int(_port)

# Asset URLs (returned to clients for inline display) are built from the ComfyUI
# base URL. The MCP server connects to ComfyUI over localhost, but a browser
# rendering an image needs a LAN/Tailscale-reachable URL. COMFY_MCP_PUBLIC_URL
# overrides only the *display* base URL, leaving the connection URL untouched.
_public_url = os.getenv("COMFY_MCP_PUBLIC_URL", "").strip()
if _public_url:
    server.asset_registry.comfyui_base_url = _public_url.rstrip("/")

# FastMCP's streamable-http transport has DNS-rebinding protection that only trusts
# localhost by default, so it rejects mcpo's "Host: host.docker.internal:9000" header
# with 421 Misdirected Request. Allow the hosts mcpo/agents use to reach us. This
# bridge is auth-less on the private LAN (like ComfyUI), so the protection adds little.
from mcp.server.transport_security import TransportSecuritySettings  # noqa: E402

_allowed = os.getenv(
    "COMFY_MCP_ALLOWED_HOSTS",
    "host.docker.internal:9000,127.0.0.1:9000,localhost:9000",
).split(",")
_allowed = [h.strip() for h in _allowed if h.strip()]
server.mcp.settings.transport_security = TransportSecuritySettings(
    allowed_hosts=_allowed,
    allowed_origins=["*"],
)

# Generic workflow-JSON tools: list_workflow_json / get_workflow_json /
# run_workflow_json over the exporter's reference graphs (<workflow dir>/graphs).
# COMFY_MCP_CUSTOM_GRAPHS=full (owner bridge) also accepts arbitrary API graphs;
# the default "edits" only changes existing inputs of a saved workflow.
if os.getenv("COMFY_MCP_JSON_TOOLS", "1").strip().lower() not in ("0", "false", "no", "off"):
    sys.path.insert(0, SCRIPTS_DIR)
    import comfyui_mcp_json_tools as _jt  # noqa: E402
    import tools.helpers as _jt_helpers  # noqa: E402

    _jt_full = os.getenv("COMFY_MCP_CUSTOM_GRAPHS", "edits").strip().lower() in (
        "full", "1", "true", "yes", "on")
    _jt.register(server.mcp, _jt.JsonTools(
        comfy_url=os.getenv("COMFYUI_URL", "http://127.0.0.1:8188"),
        workflow_dir=os.getenv("COMFY_MCP_WORKFLOW_DIR", os.path.join(SRC, "workflows")),
        full_graphs=_jt_full,
        comfyui_client=server.comfyui_client,
        asset_registry=server.asset_registry,
        # Looked up per call so the inline-preview patch above stays in effect.
        build_response=lambda *a, **k: _jt_helpers.register_and_build_response(*a, **k),
        guess_outputs=server.workflow_manager._guess_output_preferences,
        public_base=lambda: server.asset_registry.comfyui_base_url,
        max_upload_mb=int(os.getenv("COMFY_MCP_MAX_UPLOAD_MB", "512")),
    ))
    print(f"[comfyui-mcp] workflow JSON tools active (custom graphs: "
          f"{'full' if _jt_full else 'edits only'})", flush=True)

if _EXPORT_SOURCE:
    _ex_threading.Thread(target=_ex_loop, name="workflow-export", daemon=True).start()

server.mcp.run(transport="streamable-http")
