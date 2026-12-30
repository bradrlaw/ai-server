#!/usr/bin/env python3
"""AI-server status service.

A small, dependency-free (Python stdlib only) HTTP service that aggregates live
state from the local, loopback-bound components and exposes it where bridge
containers (Open WebUI) and browsers can reach it:

  GET /status.json  -> machine-readable status (consumed by the OWUI status filter)
  GET /             -> minimal auto-refreshing HTML dashboard (foundation for a
                       richer page later)
  GET /healthz      -> "ok"
  GET|POST /login, POST /logout, POST /actions/* (dashboard controls)

Access control (ADR-0027): every browser must sign in with the dashboard password
(set it with `python3 server-status-service.py --set-password`, as the service user,
no sudo). Every POST also needs the session's CSRF token. Read-only JSON stays open
to the host itself and Docker containers (STATUS_TRUSTED_READ_NETS) for the OWUI
filter and local curl; actions never are.

Sources (all read locally on the host):
  - llama-swap   : http://127.0.0.1:9090/running  and  /v1/models
  - model activity: each loaded model's own llama-server /slots (live prefill/decode
                    state + prompt size + cache reuse) and /metrics (prompt/decode t/s),
                    polled on a background thread and cached
  - ComfyUI      : http://127.0.0.1:8188/queue     (open, no auth)
                   http://127.0.0.1:8189/queue     (secure, login-gated -> "locked")
  - GPUs         : `nvidia-smi --query-gpu=... --format=csv`

Bind address/port and upstreams are configurable via environment variables:
  STATUS_HOST (default 0.0.0.0)      STATUS_PORT (default 9095)
  LLAMASWAP_URL (default http://127.0.0.1:9090)
  COMFYUI_URLS  (default "open=http://127.0.0.1:8188,secure=http://127.0.0.1:8189")
  STATUS_DISK_PATHS (default reports Root + bulk + secure; "label=path=kind" items)
  STATUS_CACHE_SECS (default 2)

Optional background workers:
  OWUI_API_KEY         set to enable pushing a live status banner into Open WebUI
  SMALL_KEEPER_ENABLED  (default true) re-warm `small` whenever the idx0 slot is empty
  SMALL_KEEP_MODEL      (default small)   SMALL_KEEP_ALT (default small-uncensored)
  SMALL_KEEPER_INTERVAL (default 60s)
"""

from __future__ import annotations

import base64
import getpass
import hashlib
import hmac
import ipaddress
import json
import math
import os
import re
import secrets
import sqlite3
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import datetime as dt
from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HOST = os.environ.get("STATUS_HOST", "0.0.0.0")
PORT = int(os.environ.get("STATUS_PORT", "9095"))
LLAMASWAP_URL = os.environ.get("LLAMASWAP_URL", "http://127.0.0.1:9090").rstrip("/")
# Active llama-swap config the mode switcher (scripts/llama-swap-mode.py) renders;
# read for the current mode marker + per-model --parallel / --ctx-size.
LLAMASWAP_CONFIG = os.environ.get("LLAMASWAP_CONFIG", "/srv/ai/config/llama-swap.yaml")
# Committed benchmark chart (docs/img/…) served at /parallel-sweep.png and shown
# in the dashboard's Benchmarks section. Empty/missing → section hidden.
BENCH_CHART = os.environ.get(
    "BENCH_CHART", "/srv/ai/docs/img/parallel-sweep-20260824.png")
BENCH_DOC_URL = os.environ.get(
    "BENCH_DOC_URL",
    "https://github.com/bradrlaw/ai-server/blob/dev/docs/benchmarking.md")
# Comma-separated filesystems to report disk usage for (one row each). Each item is
# "label=path=kind"; label and kind are optional (bare "path" also works). kind is:
#   plain  — always report statvfs of whatever is at path (default; e.g. Root "/").
#   mount  — an auto-mounted volume (e.g. the bulk drive): if not currently mounted,
#            report status "offline" instead of the underlying root fs.
#   secure — an on-demand encrypted mount (LUKS): if not mounted, report "locked".
# Detecting the not-mounted case matters so a locked/absent volume doesn't silently
# show the root filesystem's usage.
def _parse_disk_specs(raw: str):
    specs = []
    for item in raw.split(","):
        item = item.strip()
        if not item:
            continue
        parts = [x.strip() for x in item.split("=")]
        if len(parts) == 1:
            label, path, kind = parts[0], parts[0], "plain"
        elif len(parts) == 2:
            label, path, kind = parts[0], parts[1], "plain"
        else:
            label, path, kind = parts[0], parts[1], (parts[2] or "plain")
        specs.append((label, path, kind.lower()))
    return specs


STATUS_DISK_PATHS = _parse_disk_specs(
    os.environ.get(
        "STATUS_DISK_PATHS",
        "Root=/,"
        "Bulk=/srv/ai/storage-bulk=mount,"
        "Secure=/srv/ai/storage=secure",
    )
)
COMFYUI_URLS = os.environ.get(
    "COMFYUI_URLS",
    "open=http://127.0.0.1:8188,secure=http://127.0.0.1:8189",
)
# App-tier "Services" panel: health-check a list of endpoints and show up/down +
# a click-through link. Format: "name=health_url=link" items, comma-separated.
# The 3rd field is optional and may be either:
#   - a port number (e.g. 3000): link is built client-side from the browser's own
#     hostname (http://<browser-host>:<port>) so LAN and Tailscale both resolve; or
#   - a full URL (e.g. http://localhost:18789): used verbatim (for services that
#     require a specific origin, e.g. OpenClaw's Control UI needs a secure context
#     — HTTPS or localhost — and is reached over an SSH tunnel to localhost).
#   - blank: no link.
# Health is always checked from the host (127.0.0.1). Any HTTP response (incl.
# 401/403 for auth-gated UIs) counts as "up"; only a connection failure is "down".
SERVICES = os.environ.get(
    "STATUS_SERVICES",
    "Open WebUI=http://127.0.0.1:3000/health=3000,"
    "LiteLLM=http://127.0.0.1:4000/health/liveliness=,"
    "mcpo=http://127.0.0.1:8000/docs=8000,"
    "Filebrowser=http://127.0.0.1:8083/health=8083,"
    "OpenClaw=http://127.0.0.1:18789/healthz=http://localhost:18789,"
    "Hermes dashboard=http://127.0.0.1:9119/=9119,"
    "Hermes API=http://127.0.0.1:8642/health=8642,"
    "AI Toolkit=http://127.0.0.1:8675/=8675,"
    "Fooocus=http://127.0.0.1:7865/=7865,"
    "SwarmUI=http://127.0.0.1:7801/=7801,"
    "InvokeAI=http://127.0.0.1:9091/=9091",
)
CACHE_SECS = float(os.environ.get("STATUS_CACHE_SECS", "2"))
HTTP_TIMEOUT = float(os.environ.get("STATUS_HTTP_TIMEOUT", "2.5"))

# --- Optional: push a live status banner into Open WebUI ---------------------
# When OWUI_API_KEY is set, a background thread periodically writes a top-of-UI
# banner (visible on the blank new-chat screen, before the user types). Requires
# an Open WebUI admin API key (Settings > Account > API Keys). The key is read
# from the environment only — never store it in git.
OWUI_BANNER_URL = os.environ.get(
    "OWUI_BANNER_URL", "http://127.0.0.1:3000/api/v1/configs/banners"
).rstrip("/")
OWUI_CONFIG_EXPORT_URL = os.environ.get(
    "OWUI_CONFIG_EXPORT_URL", "http://127.0.0.1:3000/api/v1/configs/export"
).rstrip("/")
OWUI_API_KEY = os.environ.get("OWUI_API_KEY", "").strip()
OWUI_BANNER_INTERVAL = float(os.environ.get("OWUI_BANNER_INTERVAL", "30"))
OWUI_BANNER_ID = os.environ.get("OWUI_BANNER_ID", "server-status")
OWUI_BANNER_TYPE = os.environ.get("OWUI_BANNER_TYPE", "info")
OWUI_BANNER_DISMISSIBLE = os.environ.get("OWUI_BANNER_DISMISSIBLE", "false").lower() in (
    "1",
    "true",
    "yes",
)

# --- Optional: keep the idx0 `small` model always resident ---------------------
# The idx0 slot (Titan X stopgap; was the P100) is `(small | small-uncensored)` —
# mutually exclusive. A
# llama-swap restart, or `small-uncensored`'s ttl expiring after use, can leave the
# card empty until something requests `small`. This keeper re-warms `small` whenever
# the idx0 slot is empty. It never evicts `small-uncensored` (if that is loaded the
# user is actively using it), so it only fires when NEITHER model is resident.
SMALL_KEEPER_ENABLED = os.environ.get("SMALL_KEEPER_ENABLED", "true").lower() in (
    "1",
    "true",
    "yes",
)
SMALL_KEEP_MODEL = os.environ.get("SMALL_KEEP_MODEL", "small")
SMALL_KEEP_ALT = os.environ.get("SMALL_KEEP_ALT", "small-uncensored")
SMALL_KEEPER_INTERVAL = float(os.environ.get("SMALL_KEEPER_INTERVAL", "60"))
SMALL_KEEPER_TIMEOUT = float(os.environ.get("SMALL_KEEPER_TIMEOUT", "120"))

# --- Quiet hours (deep-idle window) -----------------------------------------
# Boundary-triggered, load-once semantics: when the window BEGINS we unload the
# daily models and stop the running ComfyUI units once so the V100s drop out of
# P0 to true cold idle; when it ENDS we restart only the units we stopped and
# re-warm the daily models once. DURING
# the window we do nothing — a client LLM request loads its model on demand via
# llama-swap and it simply stays resident until the window ends. We deliberately
# do NOT poll activity, wake ComfyUI, or re-idle mid-window: restarting ComfyUI
# on the coding/chat cards while a model was cold-loading contended for the same
# GPUs and left client requests returning empty responses.
QUIET_HOURS_ENABLED = os.environ.get("QUIET_HOURS_ENABLED", "false").lower() in (
    "1",
    "true",
    "yes",
)
QUIET_HOURS_START = os.environ.get("QUIET_HOURS_START", "02:00")
QUIET_HOURS_END = os.environ.get("QUIET_HOURS_END", "09:00")
# Timezone the window is evaluated in (e.g. America/New_York). Empty = system local
# time. Set this if the machine's clock runs in UTC but you want a wall-clock window.
QUIET_TZ = os.environ.get("QUIET_TZ", "").strip()
QUIET_CHECK_INTERVAL = float(os.environ.get("QUIET_CHECK_INTERVAL", "30"))
QUIET_UNLOAD_MODELS = os.environ.get("QUIET_UNLOAD_MODELS", "true").lower() in (
    "1",
    "true",
    "yes",
)
QUIET_STOP_COMFYUI = os.environ.get("QUIET_STOP_COMFYUI", "true").lower() in (
    "1",
    "true",
    "yes",
)
QUIET_COMFYUI_UNITS = [
    u.strip()
    for u in os.environ.get(
        "QUIET_COMFYUI_UNITS", "comfyui-open,comfyui-secure"
    ).split(",")
    if u.strip()
]
# Map each ComfyUI instance label (as it appears in COMFYUI_URLS, e.g. open/secure)
# to its systemd unit, so the dashboard can start/stop the two instances
# independently from the per-row Action buttons. Derived from QUIET_COMFYUI_UNITS by
# stripping the "comfyui-" prefix (comfyui-open -> label "open"); only units listed
# there (and thus covered by the sudoers rule) get buttons.
COMFYUI_UNIT_BY_LABEL = {
    (u[len("comfyui-"):] if u.startswith("comfyui-") else u): u
    for u in QUIET_COMFYUI_UNITS
}
# Per-instance native-fp16 toggle (--fp16-unet). Persisted as a tiny env file per
# ComfyUI unit under a tmpfs runtime dir (see scripts/comfyui-fp16.tmpfiles) so it
# AUTO-RESETS to off on every boot — no stale "enabled" survives a reboot. The
# systemd unit reads it via EnvironmentFile=-/run/comfyui-fp16/<label>.env. The
# dashboard lets you flip it ONLY while the instance is stopped, so the running
# state always matches the checkbox. --fp16-unet affects EVERY model on that
# instance. Only MiniMax-H3 GGUF (~3.9x) and Qwen-Image-Edit (~3-4x) are validated,
# and each needs its fp16 fix node to avoid black output. That is why it is off by
# default and set per run.
COMFYUI_FP16_DIR = os.environ.get("COMFYUI_FP16_DIR", "/run/comfyui-fp16")
COMFYUI_FP16_ARG = "--fp16-unet"
# Services with dashboard Start/Stop buttons. The creative tools (Fooocus/SwarmUI/
# InvokeAI) are NOT enabled at boot and are started/stopped from those buttons. Each
# holds VRAM on the V100s while up, so quiet hours stops any that are running (see
# QUIET_STOP_MANAGED). AI Toolkit (ai-toolkit-ui) is always on and holds no GPU while
# idle: each training job reserves its card itself (GPU lease, ADR-0052), so it is
# kept through quiet hours (QUIET_KEEP_MANAGED). Format:
# "Display Name=unit,Display Name=unit"; the display name must match the SERVICES
# entry so the dashboard can attach the button to the right row.
MANAGED_SERVICES = []  # list of (display_name, systemd_unit), order preserved
for _item in os.environ.get(
    "MANAGED_SERVICES", "AI Toolkit=ai-toolkit-ui,Fooocus=fooocus,SwarmUI=swarmui,InvokeAI=invokeai"
).split(","):
    _item = _item.strip()
    if not _item or "=" not in _item:
        continue
    _nm, _unit = (p.strip() for p in _item.split("=", 1))
    if _nm and _unit:
        MANAGED_SERVICES.append((_nm, _unit))
MANAGED_UNIT_BY_NAME = {nm: unit for nm, unit in MANAGED_SERVICES}
# Stop any running managed creative-tool services when quiet hours begins (they
# hold VRAM and can cause OOM for the LLM/ComfyUI tiers). They are NOT auto-started
# at window end — they are opt-in via the dashboard buttons.
QUIET_STOP_MANAGED = os.environ.get("QUIET_STOP_MANAGED", "true").lower() in (
    "1",
    "true",
    "yes",
)
# Managed units quiet hours leaves running (a night-long training job must survive).
QUIET_KEEP_MANAGED = {
    u.strip() for u in os.environ.get("QUIET_KEEP_MANAGED", "ai-toolkit-ui").split(",") if u.strip()
}
# --- ai-toolkit training GPU + GPU leases (ADR-0052) ---------------------------
# ai-toolkit jobs run on the card picked here (scripts/ai-toolkit-sitecustomize reads
# AITK_GPU_FILE when a job starts) and reserve it through scripts/gpu_lease.py for as
# long as they run; the LLM on that card is unloaded meanwhile and warmed back after.
AITK_SERVICE_NAME = os.environ.get("AITK_SERVICE_NAME", "AI Toolkit")
AITK_GPU_FILE = os.environ.get("AITK_GPU_FILE", "/srv/ai/var/ai-toolkit/gpu")
AITK_GPU_CHOICES = [g.strip() for g in os.environ.get("AITK_GPU_CHOICES", "1,2").split(",") if g.strip()]
AITK_GPU_DEFAULT = os.environ.get("AITK_GPU_DEFAULT", "2")
LEASE_SWEEP_INTERVAL = float(os.environ.get("LEASE_SWEEP_INTERVAL", "60"))
try:
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import gpu_lease
    import manual_mode
except Exception as _exc:  # noqa: BLE001 - the dashboard must come up without it
    print(f"[lease] gpu_lease unavailable ({_exc}); GPU leases not shown or swept, no manual mode")
    gpu_lease = manual_mode = None
finally:
    sys.path.pop(0)
# Command prefix used to control the ComfyUI units (needs a scoped sudoers rule).
QUIET_SYSTEMCTL = os.environ.get("QUIET_SYSTEMCTL", "sudo systemctl").split()
# Allow the dashboard to POST start/stop actions for the ComfyUI units (uses the
# same scoped sudoers rule as quiet hours). Handy for waking ComfyUI during the
# deep-idle window without an SSH session. Set false to make the page read-only.
STATUS_ACTIONS_ENABLED = os.environ.get("STATUS_ACTIONS_ENABLED", "true").lower() in (
    "1",
    "true",
    "yes",
)
# Read-only "ComfyUI MCP tools" panel (ADR-0050): each bridge serves the workflows
# saved in ComfyUI under workflows/mcp/<audience>/ and exports them itself
# (comfyui-mcp-launch.py + comfyui_workflow_export.py) into a library dir. This lists
# those libraries and each one's export state (.export-state), including errors.
WORKFLOW_TOOLS_ENABLED = os.environ.get("WORKFLOW_TOOLS_ENABLED", "true").lower() in (
    "1",
    "true",
    "yes",
)
# audience=library dir[:bridge label], comma-separated.
WORKFLOW_TOOL_DIRS = os.environ.get(
    "WORKFLOW_TOOL_DIRS",
    "family=/srv/ai/var/comfyui-mcp/family,owner=/srv/ai/var/comfyui-mcp/owner",
)
WORKFLOW_TOOL_BRIDGES = {"family": "comfyui (open, :9000)", "owner": "comfyui-secure (:9001)"}
# Surface the latest finding from the Hermes "v100-perf-scout" cron job/skill
# (read-only — opens the kanban board's SQLite file directly, no docker exec).
# Skill source: config/hermes/skills/research/v100-performance-scout/SKILL.md
# (tracked; deployed to /srv/ai/hermes/skills/research/, gitignored live copy).
V100_SCOUT_ENABLED = os.environ.get("V100_SCOUT_ENABLED", "true").lower() in (
    "1",
    "true",
    "yes",
)
V100_SCOUT_BOARD_DB = os.environ.get(
    "V100_SCOUT_BOARD_DB",
    "/srv/ai/hermes/kanban/boards/v100-perf-scout/kanban.db",
)
# Same for the "model-engine-scout" cron job/skill (models, quants, Strata, llama.cpp).
MODEL_SCOUT_BOARD_DB = os.environ.get(
    "MODEL_SCOUT_BOARD_DB",
    "/srv/ai/hermes/kanban/boards/model-engine-scout/kanban.db",
)
# Allow the dashboard to adjust per-GPU sustained power caps. The chosen watts are
# written into the gpu-fan-control config, which the daemon treats as the live
# source of truth: it re-reads power_limits every power_recheck_sec and applies any
# change with `nvidia-smi -pl` (a live cap adjustment that does NOT interrupt running
# jobs). No root/daemon restart needed — the service just rewrites the file it owns,
# and the change survives reboots. Set false to make the GPU power column read-only.
GPU_POWER_ACTIONS_ENABLED = os.environ.get(
    "GPU_POWER_ACTIONS_ENABLED", "true"
).lower() in ("1", "true", "yes")
# The gpu-fan-control config the daemon reads its per-GPU power_limits from, and the
# daemon's reconcile cadence (only used to tell the user how soon a change applies).
FAN_CONFIG = os.environ.get("FAN_CONFIG", "/srv/ai/scripts/gpu-fan-control.config.json")
FAN_RECHECK_SEC = int(os.environ.get("FAN_RECHECK_SEC", "30"))
# The fan daemon's per-tick snapshot (duty / tach rpm / stall alarm per zone) and
# its unit. systemd removes the state file's directory when the daemon stops.
FAN_STATE_FILE = os.environ.get("FAN_STATE_FILE", "/run/gpu-fan-control/state.json")
FAN_UNIT = os.environ.get("FAN_UNIT", "gpu-fan-control.service")
# Dropdown range offered on the dashboard (watts). Clamped per-card to the GPU's
# own nvidia-smi min/max power limits before rendering.
GPU_POWER_MIN_W = int(os.environ.get("GPU_POWER_MIN_W", "150"))
GPU_POWER_MAX_W = int(os.environ.get("GPU_POWER_MAX_W", "250"))
GPU_POWER_STEP_W = int(os.environ.get("GPU_POWER_STEP_W", "25"))
# Models re-warmed when the window ends (small is handled by the keeper).
QUIET_WARM_ON_EXIT = [
    m.strip()
    for m in os.environ.get("QUIET_WARM_ON_EXIT", "coding,chat").split(",")
    if m.strip()
]
# Warm these on service start when the box boots OUTSIDE the quiet window. The
# llama-swap `on_startup` hook only preloads `small`, and _exit_window (which warms
# the daily trio) only fires on an in->out window transition — which never happens
# when the machine boots already outside quiet hours. Without this, a daytime
# reboot leaves coding/chat cold until first use. Defaults to QUIET_WARM_ON_EXIT.
QUIET_WARM_ON_START = [
    m.strip()
    for m in os.environ.get(
        "QUIET_WARM_ON_START", ",".join(QUIET_WARM_ON_EXIT)
    ).split(",")
    if m.strip()
]

# --- Dashboard login + CSRF (ADR-0027) -----------------------------------------
# One shared dashboard password, stored as a PBKDF2 hash in STATUS_AUTH_FILE (0600,
# owned by the service user). Missing/unreadable file => nobody can sign in (fail
# closed). Re-read on change, so a new password applies without a restart and signs
# every existing session out.
_DEFAULT_AUTH_FILE = "/srv/ai/var/status-service/auth.json"
STATUS_AUTH_FILE = os.environ.get("STATUS_AUTH_FILE", _DEFAULT_AUTH_FILE)
# Sessions live in memory only (a service restart signs everyone out). Idle = no
# request at all; an open dashboard tab polls every 5 s, so it only expires once
# closed. Max = hard cap since sign-in.
STATUS_SESSION_IDLE_SECS = float(os.environ.get("STATUS_SESSION_IDLE_SECS", str(12 * 3600)))
STATUS_SESSION_MAX_SECS = float(os.environ.get("STATUS_SESSION_MAX_SECS", str(7 * 86400)))
# Sources that may READ the JSON/chart endpoints without signing in: the host itself
# (local curl, SSH tunnels) and Docker containers (the Open WebUI status filter calls
# host.docker.internal:9095/status.json). Never applies to /, /login or /actions/*.
STATUS_TRUSTED_READ_NETS = []
for _n in os.environ.get(
    "STATUS_TRUSTED_READ_NETS", "127.0.0.0/8,::1/128,172.16.0.0/12"
).split(","):
    if _n.strip():
        STATUS_TRUSTED_READ_NETS.append(ipaddress.ip_network(_n.strip(), strict=False))
# Extra browser origins allowed to POST, e.g. if a TLS reverse proxy fronts the page
# ("https://ai.example.ts.net"). The page's own http(s)://<Host> is always allowed.
STATUS_EXTRA_ORIGINS = {
    o.strip().rstrip("/")
    for o in os.environ.get("STATUS_EXTRA_ORIGINS", "").split(",")
    if o.strip()
}
# Failed sign-ins allowed per source IP per window before it gets 429s.
STATUS_LOGIN_MAX_FAILS = int(os.environ.get("STATUS_LOGIN_MAX_FAILS", "5"))
STATUS_LOGIN_WINDOW_SECS = float(os.environ.get("STATUS_LOGIN_WINDOW_SECS", "900"))

# --- History (in-memory time series for the dashboard sparklines) -------------
# A background thread snapshots per-GPU util/power/temp/VRAM and host CPU/RAM %
# into a fixed-size ring buffer, served at /history.json for inline-SVG graphs.
# Purely in-memory (no deps, no disk) — cleared on restart. Defaults: sample
# every 15s, keep 240 points => ~1h of history.
HISTORY_ENABLED = os.environ.get("HISTORY_ENABLED", "true").lower() in (
    "1",
    "true",
    "yes",
)
HISTORY_INTERVAL = float(os.environ.get("HISTORY_INTERVAL", "15"))
HISTORY_POINTS = int(os.environ.get("HISTORY_POINTS", "240"))

# Set while quiet hours has the box in deep idle — the small keeper honours this
# and stops re-warming so it doesn't fight the quiet-hours loop.
_QUIET_SUPPRESS_KEEPER = threading.Event()

# Runtime pause switch for quiet hours, toggled from the dashboard. When SET, the
# deep-idle loop treats the window as if it never begins (and restores the box if
# it was already idle) — handy for keeping a long ComfyUI/LLM job alive through the
# window without editing the unit or SSHing in. Persisted to QUIET_STATE_FILE so
# the choice survives a service restart; you must toggle it back on (or it stays
# paused) — it is NOT auto-cleared at the window's end.
_QUIET_PAUSED = threading.Event()
QUIET_STATE_FILE = os.environ.get(
    "QUIET_STATE_FILE", "/srv/ai/var/status-service/quiet-paused"
)
# ComfyUI units that quiet hours stopped at window start. The window end restarts
# ONLY these, so on-demand instances and anything you had
# stopped yourself stay off. Persisted so a service restart mid-window still
# restores them; a list written before the current boot is ignored (the reboot
# already put every unit back to its boot default).
QUIET_COMFYUI_STOPPED_FILE = os.environ.get(
    "QUIET_COMFYUI_STOPPED_FILE", "/srv/ai/var/status-service/quiet-comfyui-stopped"
)


def _load_quiet_paused() -> None:
    """Restore the persisted pause state on startup (best effort)."""
    try:
        if os.path.exists(QUIET_STATE_FILE):
            _QUIET_PAUSED.set()
    except OSError:
        pass


def _set_quiet_paused(paused: bool) -> tuple[bool, str]:
    """Toggle the quiet-hours pause switch and persist it. Returns (ok, detail)."""
    try:
        if paused:
            os.makedirs(os.path.dirname(QUIET_STATE_FILE), exist_ok=True)
            with open(QUIET_STATE_FILE, "w", encoding="utf-8") as f:
                f.write(str(int(time.time())))
            _QUIET_PAUSED.set()
        else:
            _QUIET_PAUSED.clear()
            try:
                os.remove(QUIET_STATE_FILE)
            except FileNotFoundError:
                pass
    except OSError as exc:
        return False, f"persist {QUIET_STATE_FILE}: {exc}"
    return True, "paused" if paused else "resumed"

# Reported in status.json so the dashboard/banner can show the current mode.
_power_state = {"mode": "active", "since": time.time(), "detail": ""}


def _set_power_state(mode: str, detail: str = "") -> None:
    if _power_state["mode"] != mode:
        _power_state["since"] = time.time()
    _power_state["mode"] = mode
    _power_state["detail"] = detail


def _get_json(url: str, timeout: float | None = None):
    try:
        with urllib.request.urlopen(url, timeout=timeout or HTTP_TIMEOUT) as r:
            if 200 <= r.status < 300:
                return json.loads(r.read().decode("utf-8"))
    except Exception:
        pass
    return None


def _get_text(url: str, timeout: float | None = None):
    try:
        with urllib.request.urlopen(url, timeout=timeout or HTTP_TIMEOUT) as r:
            if 200 <= r.status < 300:
                return r.read().decode("utf-8")
    except Exception:
        pass
    return None


def _parse_prom_metrics(txt: str) -> dict:
    """Parse a llama.cpp Prometheus /metrics body into {metric: float}."""
    out: dict[str, float] = {}
    if not txt:
        return out
    for line in txt.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        parts = line.split()
        if len(parts) >= 2:
            try:
                val = float(parts[1])
            except ValueError:
                continue
            # llama.cpp can emit inf/nan gauges (e.g. before the first request);
            # those are invalid JSON and would break the page's JSON.parse.
            if math.isfinite(val):
                out[parts[0]] = val
    return out


# Activity probes hit the model's own llama-server, whose /slots and /metrics are
# served on its busy main loop — latency swings from ~0.2s to several seconds while
# it is actively inferring. So we probe them on a BACKGROUND thread (generous
# timeout) and cache the result; the status page reads the cache instantly and
# never blocks on a slow model.
ACT_TIMEOUT = max(HTTP_TIMEOUT, 6.0)
ACT_POLL_SECS = float(os.environ.get("STATUS_ACT_POLL_SECS", "2"))
ACT_STALE_SECS = float(os.environ.get("STATUS_ACT_STALE_SECS", "12"))
_activity_cache: dict[str, dict] = {}
_activity_lock = threading.Lock()


def collect_model_activity(proxy_url: str) -> dict | None:
    """Per-model live inference state from the model's own llama-server:
    active slots (prefill/decode + progress) and prompt/decode throughput."""
    base = proxy_url.rstrip("/")
    slots = _get_json(f"{base}/slots", timeout=ACT_TIMEOUT)
    metrics_txt = _get_text(f"{base}/metrics", timeout=ACT_TIMEOUT)
    metrics = _parse_prom_metrics(metrics_txt)
    slots_ok = isinstance(slots, list)
    metrics_ok = metrics_txt is not None
    # Both probes hit llama-server's busy main loop and can time out mid-inference.
    # If neither responded we have nothing new — signal the caller to keep the last
    # known sample rather than flip the page to a false "idle".
    if not slots_ok and not metrics_ok:
        return None

    active = []
    if slots_ok:
        for s in slots:
            if not isinstance(s, dict) or not s.get("is_processing"):
                continue
            n_prompt = int(s.get("n_prompt_tokens") or 0)
            cache = int(s.get("n_prompt_tokens_cache") or 0)
            processed = int(s.get("n_prompt_tokens_processed") or 0)
            fresh = max(0, n_prompt - cache)
            # Still working through fresh prompt tokens => prefill; else generating.
            phase = "prefill" if processed < fresh else "decode"
            active.append(
                {
                    "id": s.get("id"),
                    "phase": phase,
                    "n_prompt": n_prompt,
                    "cache": cache,
                    "processed": processed,
                    "fresh": fresh,
                    "n_ctx": int(s.get("n_ctx") or 0),
                }
            )

    processing = int(metrics.get("llamacpp:requests_processing", 0))
    deferred = int(metrics.get("llamacpp:requests_deferred", 0))
    # requests_processing (from /metrics) is the authoritative busy signal. If it
    # says work is in flight but /slots timed out (common during heavy prefill),
    # still report busy with a placeholder so the page doesn't show a false idle.
    busy = processing > 0 or bool(active)
    if busy and not active:
        active = [{"id": None, "phase": "working"}]

    return {
        "active": active,
        "busy": busy,
        "slots_ok": slots_ok,
        "prompt_tps": metrics.get("llamacpp:prompt_tokens_seconds"),
        "decode_tps": metrics.get("llamacpp:predicted_tokens_seconds"),
        "processing": processing,
        "deferred": deferred,
    }


def _cached_activity(proxy: str) -> dict | None:
    """Latest cached activity for a model proxy, or None if missing/stale."""
    with _activity_lock:
        c = _activity_cache.get(proxy)
    if c and c.get("data") is not None and (time.time() - c["at"]) <= ACT_STALE_SECS:
        return c["data"]
    return None


def _activity_loop() -> None:
    """Poll each loaded model's llama-server for live slot/throughput activity and
    cache it, so the (2s-cached) status page never blocks on a slow model probe."""
    while True:
        try:
            running = _get_json(f"{LLAMASWAP_URL}/running")
            proxies = set()
            rows = running.get("running") if isinstance(running, dict) else None
            for m in rows or []:
                if isinstance(m, dict) and m.get("proxy"):
                    proxies.add(m["proxy"])
            for proxy in proxies:
                data = collect_model_activity(proxy)
                # Keep the last good sample when both probes time out (data is None)
                # so a momentary stall doesn't flash the page to a false "idle".
                if data is not None:
                    with _activity_lock:
                        _activity_cache[proxy] = {"at": time.time(), "data": data}
            with _activity_lock:
                for k in list(_activity_cache):
                    if k not in proxies and (time.time() - _activity_cache[k]["at"]) > ACT_STALE_SECS:
                        del _activity_cache[k]
        except Exception:
            pass
        time.sleep(ACT_POLL_SECS)


def _http_status(url: str):
    """Return (status_code, json_or_none). status_code is None on connection error."""
    try:
        with urllib.request.urlopen(url, timeout=HTTP_TIMEOUT) as r:
            body = r.read().decode("utf-8")
            try:
                return r.status, json.loads(body)
            except Exception:
                return r.status, None
    except urllib.error.HTTPError as e:
        return e.code, None
    except Exception:
        return None, None


MODES_DIR = os.environ.get("LLAMASWAP_MODES_DIR", "/srv/ai/config/modes")
MODE_SCRIPT = os.environ.get("LLAMASWAP_MODE_SCRIPT", "/srv/ai/scripts/llama-swap-mode.py")
_MODE_NAME_RE = re.compile(r"^[A-Za-z0-9_-]+$")
_mode_switch = {"name": None, "since": 0.0, "error": ""}
_mode_lock = threading.Lock()


def list_modes() -> list:
    """Serving modes the switcher knows: [{name, label}] from config/modes/*.yaml."""
    out = []
    try:
        for f in sorted(Path(MODES_DIR).glob("*.yaml")):
            text = f.read_text()
            nm = re.search(r"^name:\s*(\S+)", text, re.M)
            lb = re.search(r'^label:\s*"?([^"\n]+?)"?\s*$', text, re.M)
            if nm and _MODE_NAME_RE.match(nm.group(1)):
                out.append({"name": nm.group(1), "label": lb.group(1) if lb else nm.group(1)})
    except OSError:
        pass
    return out


def _run_mode_switch(*args: str) -> None:
    """`llama-swap-mode.py <args>` in the background: `set` renders the config and then warms
    the mode's models, which can take minutes (a Strata cold load is about 90 s)."""
    err = ""
    try:
        r = subprocess.run([sys.executable, MODE_SCRIPT, *args], capture_output=True,
                           text=True, timeout=1800)
        if r.returncode != 0:
            err = (r.stderr or r.stdout or f"exit {r.returncode}").strip()[-300:]
    except Exception as exc:  # noqa: BLE001
        err = str(exc)[:300]
    with _mode_lock:
        _mode_switch.update(name=None, error=err)
    _cache["at"] = 0.0


def start_mode_switch(name: str) -> tuple[int, str]:
    if name not in {m["name"] for m in list_modes()}:
        return 400, f"unknown mode {name!r}"
    return _start_switch(f"switching to {name}", "set", name)


def _start_switch(what: str, *args: str) -> tuple[int, str]:
    with _mode_lock:
        if _mode_switch["name"]:
            return 409, f"busy: {_mode_switch['name']}"
        _mode_switch.update(name=what, since=time.time(), error="")
    threading.Thread(target=_run_mode_switch, args=args, daemon=True).start()
    return 202, what


def _manual_active() -> bool:
    return manual_mode is not None and manual_mode.active()


def start_card_change(gpu: str, model: str) -> tuple[int, str]:
    """Manual mode: put `model` on its card(s), or empty card `gpu` when model is ""."""
    if not _manual_active():
        return 409, "only in manual mode"
    where = gpu_lease.model_gpus()
    if model:
        if gpu not in where.get(model, ()):
            return 400, f"{model!r} doesn't run on GPU {gpu}"
        return _start_switch(f"loading {model}", "load", model)
    if gpu not in set().union(*where.values()):
        return 400, f"unknown GPU {gpu!r}"
    return _start_switch(f"emptying GPU {gpu}", "unload", gpu)


def collect_cards() -> list:
    """Manual mode: [{gpu, model, choices: [{model, gpus}]}] per card; [] in the other modes."""
    if not _manual_active():
        return []
    try:
        where = gpu_lease.model_gpus()
    except Exception as exc:  # noqa: BLE001 - the page must still render
        print(f"[mode] reading the manual cards failed: {exc}")
        return []
    assigned = manual_mode.cards()
    return [
        {"gpu": g, "model": assigned.get(g),
         "choices": [{"model": m, "gpus": sorted(on)} for m, on in where.items() if g in on]}
        for g in sorted(set().union(*where.values()))
    ]


def _daily_models(default: list) -> list:
    """What to warm after a boot or quiet hours: in manual mode, the assigned models."""
    return manual_mode.models() if _manual_active() else default


def collect_mode() -> dict:
    """Read the active llama-swap mode marker + per-model --parallel / --ctx-size.

    Parses the rendered active config (config/llama-swap.yaml) written by the mode
    switcher. Returns {"mode": <name>, "models": {name: {parallel, ctx,
    ctx_per_slot}}}. Best-effort — returns a mostly-empty dict on any error.
    """
    out = {"mode": "unknown", "models": {}}
    try:
        with open(LLAMASWAP_CONFIG) as f:
            lines = f.read().splitlines()
    except OSError:
        return out
    key_re = re.compile(r'^  "([a-z0-9-]+)":\s*$')
    for line in lines:
        mm = re.match(r"^#\s*ACTIVE-MODE:\s*([A-Za-z0-9_-]+)", line)
        if mm:
            out["mode"] = mm.group(1)
            break
        if line.strip() and not line.startswith("#"):
            break
    i, n = 0, len(lines)
    while i < n:
        m = key_re.match(lines[i])
        if m:
            name = m.group(1)
            j = i + 1
            block = []
            while j < n and not key_re.match(lines[j]):
                block.append(lines[j])
                j += 1
            text = "\n".join(block)
            info = {}
            if (pm := re.search(r"--parallel\s+(\d+)", text)):
                info["parallel"] = int(pm.group(1))
            if (cm := re.search(r"--ctx-size\s+(\d+)", text)):
                info["ctx"] = int(cm.group(1))
            if info.get("ctx"):
                info["ctx_per_slot"] = info["ctx"] // (info.get("parallel", 1) or 1)
            if info:
                out["models"][name] = info
            i = j
        else:
            i += 1
    return out


def collect_models() -> dict:
    running = _get_json(f"{LLAMASWAP_URL}/running")
    cfg = collect_mode()
    catalog = _get_json(f"{LLAMASWAP_URL}/v1/models") or {}
    catalog_rows = catalog.get("data") or [] if isinstance(catalog, dict) else []
    catalog_by_id = {
        c["id"]: c for c in catalog_rows if isinstance(c, dict) and c.get("id")
    }
    if running is None:
        return {"reachable": False, "loaded": [], "available": [],
                "mode": cfg["mode"], "config": cfg["models"],
            "modes": list_modes(), "switching": _mode_switch["name"],
            "switch_error": _mode_switch["error"]}
    rows = running.get("running") or []
    loaded = []
    loaded_ids = set()
    for m in rows:
        if isinstance(m, dict):
            name = m.get("model", "?")
            loaded_ids.add(name)
            entry = {"model": name, "state": m.get("state", "?")}
            cat = catalog_by_id.get(name)
            if cat and cat.get("name"):
                entry["display_name"] = cat["name"]
            mc = cfg["models"].get(name)
            if mc:
                entry["parallel"] = mc.get("parallel")
                entry["ctx"] = mc.get("ctx")
                entry["ctx_per_slot"] = mc.get("ctx_per_slot")
            proxy = m.get("proxy")
            if proxy:
                act = _cached_activity(proxy)
                if act is not None:
                    entry["activity"] = act
            loaded.append(entry)
    # Catalog entries not currently loaded (id + friendly display name), so the
    # status page can list what's available to swap in, not just a count.
    available = [
        {"id": c["id"], "name": c.get("name")}
        for c in catalog_rows
        if isinstance(c, dict) and c.get("id") and c["id"] not in loaded_ids
    ]
    return {"reachable": True, "loaded": loaded, "available": available,
            "mode": cfg["mode"], "config": cfg["models"],
            "modes": list_modes(), "switching": _mode_switch["name"], "cards": collect_cards(),
            "switch_error": _mode_switch["error"]}


def collect_workflows() -> list:
    """One entry per audience library (WORKFLOW_TOOL_DIRS), read-only.

    {audience, bridge, dir, source, last_run, tools: [{id, source_file, exposed,
     required, skipped, exported_at, status, error, note, live, json}]}. status is ok
    (own tool + JSON), graph_only (run_workflow_json only) or error. Tools come from the
    exporter's state file (.export-state, keyed by saved workflow file) so a workflow
    that failed to export still shows up with its error; a library with no state yet
    lists whatever *.meta.json it holds.
    """
    out: list = []
    for pair in WORKFLOW_TOOL_DIRS.split(","):
        if "=" not in pair:
            continue
        audience, wf_dir = (x.strip() for x in pair.split("=", 1))
        d = Path(wf_dir)
        try:
            state = json.loads((d / ".export-state").read_text())
        except (OSError, json.JSONDecodeError):
            state = {}
        files = state.get("files") if isinstance(state, dict) else None
        tools = []
        if isinstance(files, dict):
            for fname, rec in sorted(files.items()):
                if not isinstance(rec, dict):
                    continue
                tid = rec.get("tool") or ""
                tools.append({
                    "id": tid,
                    "source_file": fname,
                    "exposed": rec.get("exposed") or [],
                    "required": rec.get("required") or [],
                    "skipped": rec.get("skipped") or {},
                    "exported_at": rec.get("exported_at"),
                    "status": rec.get("status") or "?",
                    "error": rec.get("error"),
                    "note": rec.get("note"),
                    "live": bool(tid) and (d / f"{tid}.json").exists(),
                    "json": bool(tid) and (d / "graphs" / f"{tid}.json").exists(),
                })
        elif d.is_dir():
            for meta_path in sorted(d.glob("*.meta.json")):
                try:
                    meta = json.loads(meta_path.read_text())
                except (OSError, json.JSONDecodeError):
                    meta = {}
                tid = meta_path.name[: -len(".meta.json")]
                tools.append({
                    "id": tid, "source_file": meta.get("exported_from") or "",
                    "exposed": sorted((meta.get("params") or {}).keys()),
                    "required": meta.get("required") or [], "skipped": {},
                    "exported_at": meta.get("updated_at"), "status": "ok", "error": None,
                    "note": None, "live": (d / f"{tid}.json").exists(),
                    "json": (d / "graphs" / f"{tid}.json").exists(),
                })
        out.append({
            "audience": audience,
            "bridge": WORKFLOW_TOOL_BRIDGES.get(audience, ""),
            "dir": wf_dir,
            "source": state.get("source") if isinstance(state, dict) else None,
            "last_run": state.get("last_run") if isinstance(state, dict) else None,
            "tools": tools,
        })
    return out


def _v100_scout_excerpt(body: str) -> str:
    """Trim a scout report down to its '## HIGH VALUE' section (or the full doc
    if that heading isn't found). Not char-truncated — the status page renders
    this in a vertically scrollable box instead of cutting it off.
    """
    if not body:
        return ""
    start = body.find("## HIGH VALUE")
    text = body[start:] if start != -1 else body
    # Stop at the next '## ' heading after the first one (keep just that section).
    next_heading = text.find("\n## ", 4)
    if next_heading != -1:
        text = text[:next_heading]
    return text.strip()


def _collect_scout(db_path: Path, excerpt_fn) -> dict | None:
    """Latest card filed by a Hermes scout cron skill, read from its kanban board.

    Reads the board's SQLite file directly (read-only URI, no docker exec,
    no write lock contention with the dispatcher) — same trust level as any other
    read-only collector here. Returns None if the board doesn't exist yet
    (e.g. before the first run).
    """
    if not db_path.exists():
        return None
    try:
        uri = f"file:{db_path}?mode=ro"
        con = sqlite3.connect(uri, uri=True, timeout=5)
        try:
            cur = con.cursor()
            cur.execute(
                "SELECT id, title, body, status, created_at FROM tasks "
                "ORDER BY created_at DESC LIMIT 1"
            )
            row = cur.fetchone()
            cur.execute("SELECT COUNT(*) FROM tasks WHERE status NOT IN ('done','archived')")
            open_count = cur.fetchone()[0]
        finally:
            con.close()
    except sqlite3.Error as e:
        return {"error": str(e)}
    if not row:
        return {"latest": None, "open_count": 0}
    task_id, title, body, status, created_at = row
    return {
        "latest": {
            "id": task_id,
            "title": title,
            "status": status,
            "created_at": created_at,
            "excerpt": excerpt_fn(body or ""),
        },
        "open_count": open_count,
    }


def collect_v100_scout() -> dict | None:
    """Latest card from the 'v100-performance-scout' skill (its '## HIGH VALUE' section)."""
    if not V100_SCOUT_ENABLED:
        return None
    return _collect_scout(Path(V100_SCOUT_BOARD_DB), _v100_scout_excerpt)


def collect_model_scout() -> dict | None:
    """Latest card from the 'model-engine-scout' skill (the whole report, three short sections)."""
    if not V100_SCOUT_ENABLED:
        return None
    return _collect_scout(Path(MODEL_SCOUT_BOARD_DB), lambda body: body.strip())


def collect_comfyui() -> list:
    out = []
    for pair in COMFYUI_URLS.split(","):
        pair = pair.strip()
        if not pair or "=" not in pair:
            continue
        label, url = pair.split("=", 1)
        label = label.strip()
        url = url.strip().rstrip("/")
        try:
            port = urllib.parse.urlsplit(url).port
        except Exception:
            port = None
        code, q = _http_status(f"{url}/queue")
        unit = COMFYUI_UNIT_BY_LABEL.get(label)
        fp16 = _comfyui_fp16_state(unit)
        if code in (401, 403):
            out.append({"label": label, "state": "locked", "port": port, "unit": unit, "fp16": fp16})
            continue
        if code is None or q is None:
            out.append(
                {"label": label, "state": "unreachable", "port": port, "unit": unit, "fp16": fp16}
            )
            continue
        running = len(q.get("queue_running") or [])
        pending = len(q.get("queue_pending") or [])
        out.append(
            {
                "label": label,
                "state": "busy" if (running or pending) else "idle",
                "running": running,
                "pending": pending,
                "port": port,
                "unit": unit,
                "fp16": fp16,
            }
        )
    return out


_LOOPBACK_NAMES = {"127.0.0.1", "localhost", "::1"}


def collect_services() -> list:
    """Health-check the configured app-tier services (SERVICES env). Each entry:
    {name, up, code, port, link, hint}. up=True for any HTTP response (auth-gated
    UIs return 401/403 but are still 'up'); up=False only on connection failure.
    The 3rd config field is either a port (client builds http://<browser-host>:<port>),
    a full URL (used verbatim, e.g. an SSH-tunnel localhost link), or blank. A
    localhost link gets a hint with the SSH-tunnel command it depends on."""
    out = []
    for item in SERVICES.split(","):
        item = item.strip()
        if not item or "=" not in item:
            continue
        parts = item.split("=", 2)
        name = parts[0].strip()
        health = parts[1].strip() if len(parts) > 1 else ""
        link_spec = parts[2].strip() if len(parts) > 2 else ""
        if not name or not health:
            continue
        code, _ = _http_status(health)
        port = int(link_spec) if link_spec.isdigit() else None
        link = link_spec if link_spec.startswith(("http://", "https://")) else None
        hint = None
        if link and urllib.parse.urlsplit(link).hostname in _LOOPBACK_NAMES:
            try:
                lp = urllib.parse.urlsplit(link).port or 80
            except ValueError:
                lp = 80
            node = os.uname().nodename
            host = node if "." in node else f"{node}.local"
            hint = (
                f"Works only while an SSH tunnel is open from your computer: "
                f"ssh -N -L {lp}:127.0.0.1:{lp} {getpass.getuser()}@{host}"
            )
        unit = MANAGED_UNIT_BY_NAME.get(name)
        row = {
            "name": name,
            "up": code is not None,
            "code": code,
            "port": port,
            "link": link,
            "hint": hint,
            "unit": unit,
            "managed": unit is not None,
        }
        if name == AITK_SERVICE_NAME:
            row["train_gpu"] = aitk_gpu()
            row["train_gpu_choices"] = AITK_GPU_CHOICES
            # The daily model(s) that go offline while training on each card.
            row["train_gpu_llms"] = {
                g: (gpu_lease.restore_models(g) if gpu_lease else []) for g in AITK_GPU_CHOICES
            }
        out.append(row)
    return out


def aitk_gpu() -> str:
    """The card ai-toolkit jobs will train on (AITK_GPU_FILE, else AITK_GPU_DEFAULT)."""
    try:
        with open(AITK_GPU_FILE) as f:
            gpu = f.read().strip()
    except OSError:
        gpu = ""
    return gpu or AITK_GPU_DEFAULT


def collect_leases() -> list:
    """Live GPU leases: [{gpu, owner, label, pid, since}] (stale ones are swept)."""
    if gpu_lease is None:
        return []
    out = []
    for gpu, lease in gpu_lease.all_leases().items():
        if lease.get("live"):
            out.append({k: lease.get(k) for k in ("gpu", "owner", "label", "pid", "since")})
    return out


def set_aitk_gpu(gpu: str) -> tuple[int, str]:
    """Pick the card future ai-toolkit jobs train on. Refused while a job holds a card."""
    if gpu not in AITK_GPU_CHOICES:
        return 400, f"GPU {gpu!r} isn't a training choice ({', '.join(AITK_GPU_CHOICES)})"
    held = [l for l in collect_leases() if l.get("owner") == "ai-toolkit"]
    if held and str(held[0]["gpu"]) != gpu:
        return 409, (f"an ai-toolkit job ({held[0].get('label')}) is training on GPU {held[0]['gpu']}; "
                     "change the card once it has finished")
    os.makedirs(os.path.dirname(AITK_GPU_FILE), exist_ok=True)
    tmp = AITK_GPU_FILE + ".tmp"
    with open(tmp, "w") as f:
        f.write(gpu + "\n")
    os.replace(tmp, AITK_GPU_FILE)
    print(f"[lease] ai-toolkit training GPU set to {gpu}")
    return 200, f"new ai-toolkit jobs will train on GPU {gpu}"


def _lease_sweeper_loop():
    """Drop leases whose holder died without the watcher noticing (e.g. the whole
    ai-toolkit unit was stopped) and warm those cards' daily models back."""
    while True:
        try:
            for gpu in gpu_lease.sweep():
                print(f"[lease] swept a stale lease on GPU {gpu}")
        except Exception as exc:  # noqa: BLE001 - never crash the service
            print(f"[lease] sweep error: {exc}")
        time.sleep(LEASE_SWEEP_INTERVAL)


_RUNNER_EVENT = re.compile(
    r"^(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2})Z: "
    r"(Running job: (?P<run>.+)|Job (?P<done>.+) completed with result: (?P<res>\w+)|"
    r"(?P<listen>Listening for Jobs))\s*$"
)


def parse_runner_log(text: str) -> dict:
    """Reduce a gh-runner container log to its latest state: busy (job name + start
    epoch), idle (listening), or starting; plus the last finished job and result."""
    state, job, since, last = "starting", None, None, None
    for line in text.splitlines():
        m = _RUNNER_EVENT.match(line.strip())
        if not m:
            continue
        ts = int(dt.datetime.strptime(m.group(1), "%Y-%m-%d %H:%M:%S")
                 .replace(tzinfo=dt.timezone.utc).timestamp())
        if m.group("run"):
            state, job, since = "busy", m.group("run").strip(), ts
        elif m.group("done"):
            last = {"job": m.group("done").strip(), "result": m.group("res"), "at": ts}
            state, job, since = "starting", None, None
        else:
            state, job, since = "idle", None, ts
    return {"state": state, "job": job, "since": since, "last": last}


def collect_runners() -> list:
    """Self-hosted GitHub Actions runner containers (compose service gh-runner,
    ADR-0039): per-container state and current job, read from `docker ps`/`logs`
    (no GitHub token needed). Empty list when the service isn't deployed."""
    try:
        ps = subprocess.run(
            ["docker", "ps", "-a", "--filter", "label=com.docker.compose.service=gh-runner",
             "--format", "{{.Names}}\t{{.State}}\t{{.Status}}"],
            capture_output=True, text=True, timeout=5,
        )
    except (OSError, subprocess.SubprocessError):
        return []
    out = []
    for line in sorted(ps.stdout.splitlines()):
        parts = line.split("\t")
        if len(parts) < 3:
            continue
        name, cstate, cstatus = parts[:3]
        info = {"state": "down", "job": None, "since": None, "last": None}
        if cstate == "running":
            try:
                lg = subprocess.run(["docker", "logs", "--tail", "200", name],
                                    capture_output=True, text=True, timeout=5)
                info = parse_runner_log(lg.stdout + lg.stderr)
            except (OSError, subprocess.SubprocessError):
                pass
        out.append({"name": name, "container": cstate, "uptime": cstatus, **info})
    return out


_GPU_FIELDS = [
    "index",
    "name",
    "utilization.gpu",
    "memory.used",
    "memory.total",
    "power.draw",
    "temperature.gpu",
    "power.limit",
    "power.min_limit",
    "power.max_limit",
]


def collect_gpus() -> list:
    try:
        proc = subprocess.run(
            [
                "nvidia-smi",
                "--query-gpu=" + ",".join(_GPU_FIELDS),
                "--format=csv,noheader,nounits",
            ],
            capture_output=True,
            text=True,
            timeout=HTTP_TIMEOUT,
            env={**os.environ, "CUDA_DEVICE_ORDER": "PCI_BUS_ID"},
        )
    except Exception:
        return []
    if proc.returncode != 0:
        return []

    def _num(v, cast):
        v = v.strip()
        if v in ("", "[N/A]", "N/A", "[Not Supported]"):
            return None
        try:
            return cast(float(v))
        except Exception:
            return None

    gpus = []
    for line in proc.stdout.strip().splitlines():
        parts = [p.strip() for p in line.split(",")]
        if len(parts) != len(_GPU_FIELDS):
            continue
        gpus.append(
            {
                "index": _num(parts[0], int),
                "name": parts[1],
                "util": _num(parts[2], int),
                "mem_used": _num(parts[3], int),
                "mem_total": _num(parts[4], int),
                "power": _num(parts[5], int),
                "temp": _num(parts[6], int),
                "power_limit": _num(parts[7], int),
                "power_min": _num(parts[8], int),
                "power_max": _num(parts[9], int),
            }
        )
    # Attach the *configured* cap (the gpu-fan-control target the daemon converges
    # to) so the dashboard dropdown reflects the user's setting immediately, rather
    # than snapping back to the still-enforced value during the ~30s convergence.
    targets = _configured_power_limits()
    for g in gpus:
        g["power_limit_target"] = targets.get(g.get("index"))
    return gpus


def _configured_power_limits() -> dict:
    """{gpu_index(int): watts} from the gpu-fan-control config's power_limits, or {}
    if unreadable. This is the target the fan daemon enforces (and reboots restore),
    so the dashboard treats it as the source of truth for the power dropdown."""
    try:
        with open(FAN_CONFIG, encoding="utf-8") as f:
            raw = json.load(f).get("power_limits") or {}
    except Exception:  # noqa: BLE001 - best effort; fall back to enforced value
        return {}
    out = {}
    for k, v in raw.items():
        try:
            out[int(k)] = int(v)
        except (TypeError, ValueError):
            continue
    return out


def collect_fans() -> dict:
    """The fan daemon's live state, judged: {"state", "msg", "age", "zones"}.

    state: ok | stall (a fan is held at 100% by the stall alarm) | fault (the
    daemon is in fail-safe: nvidia-smi or a zone update failing; fans at 100%)
    | stale (snapshot older than a few ticks: daemon hung) | down (daemon not
    running: the shroud fans are on BIOS auto) | unknown (unit active but no
    state file, e.g. a daemon started before the stall alarm existed).
    "zones" (the daemon's per-zone snapshots) is filled only when fresh.
    """
    try:
        with open(FAN_STATE_FILE, encoding="utf-8") as f:
            data = json.load(f)
        if not isinstance(data, dict):
            raise ValueError("not a JSON object")
    except FileNotFoundError:
        if _unit_is_active(FAN_UNIT):
            return {"state": "unknown", "age": None, "zones": [],
                    "msg": "fan daemon publishes no state (started before the stall "
                           "alarm? sudo /srv/ai/scripts/install-fan-service.sh)"}
        return {"state": "down", "age": None, "zones": [],
                "msg": "fan daemon (gpu-fan-control) not running: the GPU shroud fans "
                       "are on BIOS auto, which follows the CPU, not the GPUs"}
    except Exception as exc:  # noqa: BLE001 - best effort
        return {"state": "unknown", "age": None, "zones": [],
                "msg": f"fan state unreadable: {exc}"}
    try:
        age = max(0.0, time.time() - float(data.get("ts")))
        interval = float(data.get("interval") or 4)
    except (TypeError, ValueError):
        age, interval = None, 4.0
    if age is None or age > max(15.0, 4 * interval):
        old = "undated" if age is None else f"{age:.0f}s old"
        return {"state": "stale", "age": age, "zones": [],
                "msg": f"fan daemon state is {old} (daemon hung?)"}
    zones = [z for z in (data.get("zones") or []) if isinstance(z, dict)]
    stalled = [str(z.get("name", "?")) for z in zones if z.get("stalled")]
    faults = [str(data["fault"])] if data.get("fault") else []
    faults += [f"{z.get('name', '?')}: {z['error']}" for z in zones if z.get("error")]
    msg = []
    if stalled:
        msg.append("FAN STALL: " + ", ".join(stalled) + " (held at 100% until it spins)")
    msg += faults
    state = "stall" if stalled else ("fault" if faults else "ok")
    return {"state": state, "msg": "; ".join(msg), "age": round(age, 1), "zones": zones}


def _fan_alert(fans: dict | None) -> str:
    """Short alert for the summary line / OWUI banner; "" when all is well."""
    st = (fans or {}).get("state")
    if st == "stall":
        return (fans.get("msg") or "FAN STALL").split(";")[0]
    return {"fault": "fan daemon in fail-safe (fans 100%)", "stale": "fan daemon hung?",
            "down": "fan daemon DOWN (GPU fans on BIOS auto)"}.get(st, "")


_cpu_prev = {"total": None, "idle": None}


def _cpu_percent():
    """Instantaneous CPU %% computed from /proc/stat deltas across calls."""
    try:
        with open("/proc/stat") as f:
            for line in f:
                if line.startswith("cpu "):
                    vals = [int(x) for x in line.split()[1:]]
                    break
            else:
                return None
    except Exception:
        return None
    idle = vals[3] + (vals[4] if len(vals) > 4 else 0)  # idle + iowait
    total = sum(vals)
    prev_total, prev_idle = _cpu_prev["total"], _cpu_prev["idle"]
    _cpu_prev["total"], _cpu_prev["idle"] = total, idle
    if prev_total is None:
        return None
    dt = total - prev_total
    if dt <= 0:
        return None
    return round(100.0 * (dt - (idle - prev_idle)) / dt, 1)


def _mem_info():
    info = {}
    try:
        with open("/proc/meminfo") as f:
            for line in f:
                key, _, rest = line.partition(":")
                info[key] = int(rest.strip().split()[0])  # kB
    except Exception:
        return None
    total = info.get("MemTotal")
    avail = info.get("MemAvailable")
    if total is None or avail is None:
        return None
    used = total - avail
    return {
        "total_mb": round(total / 1024),
        "used_mb": round(used / 1024),
        "used_pct": round(100.0 * used / total, 1) if total else None,
    }


def _disk_info(specs):
    out = []
    for label, path, kind in specs:
        mounted = os.path.ismount(path)
        # A configured mount/secure volume that isn't currently mounted: report its
        # status rather than the underlying root fs it would otherwise resolve to.
        if not mounted and kind in ("mount", "secure"):
            out.append(
                {
                    "path": path,
                    "label": label,
                    "status": "locked" if kind == "secure" else "offline",
                    "mounted": False,
                    "total_gb": None,
                    "used_gb": None,
                    "used_pct": None,
                }
            )
            continue
        try:
            st = os.statvfs(path)
        except Exception:
            out.append(
                {
                    "path": path,
                    "label": label,
                    "status": "unavailable",
                    "mounted": mounted,
                    "total_gb": None,
                    "used_gb": None,
                    "used_pct": None,
                }
            )
            continue
        total = st.f_blocks * st.f_frsize
        free = st.f_bavail * st.f_frsize
        used = total - free
        out.append(
            {
                "path": path,
                "label": label,
                "status": "ok",
                "mounted": mounted,
                "total_gb": round(total / 1e9, 1),
                "used_gb": round(used / 1e9, 1),
                "used_pct": round(100.0 * used / total, 1) if total else None,
            }
        )
    return out


def read_nvme_temps(root="/sys/class/hwmon"):
    """NVMe drive temperatures from the kernel hwmon tree (world-readable).
    Returns [{"dev","model","temp_c","warn_c","crit_c"}]; [] if none."""
    out = []
    try:
        names = sorted(os.listdir(root))
    except OSError:
        return out

    def rd(p):
        try:
            with open(p) as f:
                return f.read().strip()
        except OSError:
            return None

    for h in names:
        base = os.path.join(root, h)
        if rd(base + "/name") != "nvme":
            continue
        t = rd(base + "/temp1_input")
        if t is None:
            continue
        dev = os.path.basename(os.path.realpath(base + "/device"))
        mx, cr = rd(base + "/temp1_max"), rd(base + "/temp1_crit")
        out.append({
            "dev": dev,
            "model": rd(base + "/device/model"),
            "temp_c": round(int(t) / 1000.0, 1),
            "warn_c": round(int(mx) / 1000.0, 1) if mx else None,
            "crit_c": round(int(cr) / 1000.0, 1) if cr else None,
        })
    return out


def collect_host() -> dict:
    try:
        load = [round(x, 2) for x in os.getloadavg()]
    except Exception:
        load = None
    return {
        "cpu_pct": _cpu_percent(),
        "cpus": os.cpu_count(),
        "load": load,
        "mem": _mem_info(),
        "disk": _disk_info(STATUS_DISK_PATHS),
        "nvme": read_nvme_temps(),
    }


def _summary(models: dict, comfyui: list, gpus: list, host: dict | None = None,
             fans: dict | None = None) -> str:
    if not models.get("reachable"):
        mtxt = "llama-swap unreachable"
    elif models["loaded"]:
        mtxt = "loaded: " + ", ".join(m["model"] for m in models["loaded"])
    else:
        mtxt = "no models loaded (idle)"
    parts = [mtxt]
    alert = _fan_alert(fans)
    if alert:
        parts.insert(0, "⚠ " + alert)
    busy = [c["label"] for c in comfyui if c.get("state") == "busy"]
    if busy:
        parts.append("ComfyUI busy: " + ", ".join(busy))
    if gpus:
        parts.append(f"{len(gpus)} GPUs")
    if host:
        hp = []
        if host.get("cpu_pct") is not None:
            hp.append(f"CPU {host['cpu_pct']:.0f}%")
        mem = host.get("mem")
        if mem and mem.get("used_pct") is not None:
            hp.append(f"RAM {mem['used_pct']:.0f}%")
        disk = host.get("disk") or []
        if disk and disk[0].get("used_pct") is not None:
            hp.append(f"disk {disk[0]['used_pct']:.0f}%")
        if hp:
            parts.append(" ".join(hp))
    return "  ·  ".join(parts)


def build_status() -> dict:
    models = collect_models()
    comfyui = collect_comfyui()
    gpus = collect_gpus()
    host = collect_host()
    fans = collect_fans()
    # Each GPU gets the fan zone(s) cooling it (a shroud with two fans on two
    # headers is two zones for the same GPU).
    for g in gpus:
        g["fans"] = [z for z in fans["zones"] if g.get("index") in (z.get("gpus") or [])]
    return {
        "timestamp": int(time.time()),
        "summary": _summary(models, comfyui, gpus, host, fans),
        "models": models,
        "comfyui": comfyui,
        "services": collect_services(),
        "gpu_leases": collect_leases(),
        "runners": collect_runners(),
        "gpus": gpus,
        "fans": {k: fans[k] for k in ("state", "msg", "age")},
        "host": host,
        "power_mode": _power_state["mode"],
        "workflows": collect_workflows() if WORKFLOW_TOOLS_ENABLED else [],
        "v100_scout": collect_v100_scout(),
        "model_scout": collect_model_scout(),
        "quiet": {
            "enabled": QUIET_HOURS_ENABLED,
            "paused": _QUIET_PAUSED.is_set(),
            "in_window": (
                _in_window(
                    _quiet_now(),
                    _parse_hhmm(QUIET_HOURS_START),
                    _parse_hhmm(QUIET_HOURS_END),
                )
                if QUIET_HOURS_ENABLED
                else False
            ),
            "start": QUIET_HOURS_START,
            "end": QUIET_HOURS_END,
            "tz": QUIET_TZ or "system local",
        },
        "actions": {
            "comfyui": STATUS_ACTIONS_ENABLED and bool(QUIET_COMFYUI_UNITS),
            "services": STATUS_ACTIONS_ENABLED and bool(MANAGED_SERVICES),
            "aitk_gpu": STATUS_ACTIONS_ENABLED,
            "quiet": STATUS_ACTIONS_ENABLED and QUIET_HOURS_ENABLED,
            "mode": STATUS_ACTIONS_ENABLED,
            "gpu_power": GPU_POWER_ACTIONS_ENABLED,
            "gpu_power_range": [GPU_POWER_MIN_W, GPU_POWER_MAX_W, GPU_POWER_STEP_W],
        },
    }


_cache = {"at": 0.0, "data": None}


def cached_status() -> dict:
    now = time.time()
    if _cache["data"] is None or (now - _cache["at"]) > CACHE_SECS:
        _cache["data"] = build_status()
        _cache["at"] = now
    return _cache["data"]


# --- History ring buffer -----------------------------------------------------
# Compact per-sample record: {"t", "cpu", "mem", "g":[{"i","n","u","p","tC","m"}]}.
# Reads cached_status() so it shares the single CPU%-delta state (no double
# counting) and one nvidia-smi cadence with the page.
_history: "deque[dict]" = deque(maxlen=HISTORY_POINTS)
_history_lock = threading.Lock()


def _compact_sample(s: dict) -> dict:
    host = s.get("host") or {}
    mem = host.get("mem") or {}
    g = []
    for gpu in s.get("gpus") or []:
        mu, mt = gpu.get("mem_used"), gpu.get("mem_total")
        g.append(
            {
                "i": gpu.get("index"),
                "n": gpu.get("name"),
                "u": gpu.get("util"),
                "p": gpu.get("power"),
                "tC": gpu.get("temp"),
                "m": round(100.0 * mu / mt) if (mu is not None and mt) else None,
            }
        )
    return {
        "t": s.get("timestamp"),
        "cpu": host.get("cpu_pct"),
        "mem": mem.get("used_pct"),
        "g": g,
    }


def _history_loop() -> None:
    while True:
        try:
            rec = _compact_sample(cached_status())
            with _history_lock:
                _history.append(rec)
        except Exception:
            pass
        time.sleep(HISTORY_INTERVAL)


def build_history() -> dict:
    with _history_lock:
        snap = list(_history)
    names: dict = {}
    for rec in snap:
        for gpu in rec.get("g", []):
            i = gpu.get("i")
            if i is not None and i not in names:
                names[i] = gpu.get("n")
    idxs = sorted(names)
    gpus = []
    for i in idxs:
        util, power, temp, memp = [], [], [], []
        for rec in snap:
            gg = next((x for x in rec.get("g", []) if x.get("i") == i), None)
            util.append(gg.get("u") if gg else None)
            power.append(gg.get("p") if gg else None)
            temp.append(gg.get("tC") if gg else None)
            memp.append(gg.get("m") if gg else None)
        gpus.append(
            {"index": i, "name": names[i], "util": util, "power": power,
             "temp": temp, "mem": memp}
        )
    return {
        "interval": HISTORY_INTERVAL,
        "points": HISTORY_POINTS,
        "count": len(snap),
        "t": [rec.get("t") for rec in snap],
        "cpu": [rec.get("cpu") for rec in snap],
        "mem": [rec.get("mem") for rec in snap],
        "gpus": gpus,
    }


# --- Open WebUI banner pusher -----------------------------------------------

def banner_text(status: dict) -> str:
    """One-line banner string for the OWUI top bar."""
    models = status.get("models") or {}
    if not models.get("reachable", True):
        mtxt = "Models: llama-swap unreachable"
    else:
        loaded = models.get("loaded") or []
        if loaded:
            mtxt = "Models: " + ", ".join(m.get("model", "?") for m in loaded)
            if models.get("available"):
                mtxt += f" ({len(models['available'])} avail)"
        else:
            mtxt = "Models: idle"
    parts = [mtxt]
    alert = _fan_alert(status.get("fans"))
    if alert:
        parts.insert(0, "⚠️ " + alert)

    gpus = status.get("gpus") or []
    if gpus:
        g = []
        for gpu in gpus:
            used = gpu.get("mem_used")
            total = gpu.get("mem_total")
            mem = ""
            if used is not None and total:
                mem = f" {used/1024:.0f}/{total/1024:.0f}GB"
            util = gpu.get("util")
            u = f"{util}%" if util is not None else "–"
            g.append(f"GPU{gpu.get('index', '?')} {u}{mem}")
        parts.append("  ".join(g))

    comfy = status.get("comfyui") or []
    busy = [c["label"] for c in comfy if c.get("state") == "busy"]
    if busy:
        parts.append("ComfyUI busy: " + ", ".join(busy))

    host = status.get("host") or {}
    hp = []
    if host.get("cpu_pct") is not None:
        hp.append(f"CPU {host['cpu_pct']:.0f}%")
    mem = host.get("mem")
    if mem and mem.get("used_pct") is not None:
        hp.append(f"RAM {mem['used_mb'] / 1024:.0f}/{mem['total_mb'] / 1024:.0f}GB")
    disk = host.get("disk") or []
    if disk and disk[0].get("used_pct") is not None:
        hp.append(f"disk {disk[0]['used_pct']:.0f}%")
    if hp:
        parts.append(" ".join(hp))

    return "🖥️  " + "  |  ".join(parts)


def _owui_get(url: str):
    req = urllib.request.Request(url, headers={"Authorization": f"Bearer {OWUI_API_KEY}"})
    try:
        with urllib.request.urlopen(req, timeout=HTTP_TIMEOUT) as r:
            if 200 <= r.status < 300:
                return json.loads(r.read().decode("utf-8"))
    except Exception:
        pass
    return None


def _owui_existing_banners() -> list:
    """Fetch current banners so we preserve any not owned by this service."""
    data = _owui_get(OWUI_CONFIG_EXPORT_URL)
    if not isinstance(data, dict):
        return []
    ui = data.get("ui") if isinstance(data.get("ui"), dict) else {}
    banners = ui.get("banners") if isinstance(ui, dict) else None
    if banners is None:
        banners = data.get("banners")
    if not isinstance(banners, list):
        return []
    return [b for b in banners if isinstance(b, dict) and b.get("id") != OWUI_BANNER_ID]


def _owui_push_banner() -> bool:
    status = cached_status()
    banner = {
        "id": OWUI_BANNER_ID,
        # a fan alarm turns the bar amber so it isn't mistaken for routine status
        "type": "warning" if _fan_alert(status.get("fans")) else OWUI_BANNER_TYPE,
        "title": "",
        "content": banner_text(status),
        "dismissible": OWUI_BANNER_DISMISSIBLE,
        "timestamp": int(time.time()),
    }
    payload = {"banners": _owui_existing_banners() + [banner]}
    body = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        OWUI_BANNER_URL,
        data=body,
        method="POST",
        headers={
            "Authorization": f"Bearer {OWUI_API_KEY}",
            "Content-Type": "application/json",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=HTTP_TIMEOUT) as r:
            return 200 <= r.status < 300
    except Exception as e:
        print(f"[banner] push failed: {e}")
        return False


def _banner_loop():
    print(f"[banner] pushing OWUI status banner every {OWUI_BANNER_INTERVAL:.0f}s")
    while True:
        _owui_push_banner()
        time.sleep(OWUI_BANNER_INTERVAL)


def _warm_model(model: str) -> bool:
    """Send a tiny request so llama-swap loads `model`. Returns True on success."""
    body = json.dumps(
        {
            "model": model,
            "messages": [{"role": "user", "content": "ping"}],
            "max_tokens": 1,
        }
    ).encode()
    req = urllib.request.Request(
        f"{LLAMASWAP_URL}/v1/chat/completions",
        data=body,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=SMALL_KEEPER_TIMEOUT) as resp:
            resp.read()
        return True
    except Exception as exc:  # noqa: BLE001 - best-effort warmup
        print(f"[keeper] warmup of {model!r} failed: {exc}")
        return False


def _fast_keeper_loop():
    print(
        f"[keeper] keeping {SMALL_KEEP_MODEL!r} resident on idx0 "
        f"(checked every {SMALL_KEEPER_INTERVAL:.0f}s; yields to {SMALL_KEEP_ALT!r})"
    )
    while True:
        try:
            running = _get_json(f"{LLAMASWAP_URL}/running")
            if running is not None:
                loaded = {
                    m.get("model")
                    for m in (running.get("running") or [])
                    if isinstance(m, dict)
                }
                # In manual mode the idx0 slot gets the model assigned to it, or stays empty.
                want = (manual_mode.restore_list("0", [SMALL_KEEP_MODEL])
                        if manual_mode else [SMALL_KEEP_MODEL])
                # Only warm when the idx0 slot is empty (neither variant loaded),
                # so we never evict small-uncensored while it is in use.
                if (
                    want
                    and not _QUIET_SUPPRESS_KEEPER.is_set()
                    and not _mode_switch["name"]
                    and SMALL_KEEP_MODEL not in loaded
                    and SMALL_KEEP_ALT not in loaded
                ):
                    print(f"[keeper] idx0 slot empty — warming {want[0]!r}")
                    _warm_model(want[0])
        except Exception as exc:  # noqa: BLE001 - keeper must never crash the service
            print(f"[keeper] loop error: {exc}")
        time.sleep(SMALL_KEEPER_INTERVAL)


# --- Quiet hours (deep-idle window) -----------------------------------------

def _parse_hhmm(value: str) -> dt.time:
    hh, _, mm = value.strip().partition(":")
    return dt.time(int(hh), int(mm or 0))


def _quiet_now() -> dt.time:
    """Current wall-clock time in QUIET_TZ (falls back to system local time)."""
    if QUIET_TZ:
        try:
            from zoneinfo import ZoneInfo

            return dt.datetime.now(ZoneInfo(QUIET_TZ)).time()
        except Exception as exc:  # noqa: BLE001 - bad tz name / missing tzdata
            print(f"[quiet] invalid QUIET_TZ {QUIET_TZ!r} ({exc}); using system local")
    return dt.datetime.now().time()


def _in_window(now: dt.time, start: dt.time, end: dt.time) -> bool:
    """True if `now` is within [start, end). Handles windows that wrap midnight."""
    if start == end:
        return False
    if start < end:
        return start <= now < end
    return now >= start or now < end  # wraps past midnight


def _unload_all_models() -> None:
    try:
        req = urllib.request.Request(
            f"{LLAMASWAP_URL}/api/models/unload",
            data=b"{}",
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=HTTP_TIMEOUT) as resp:
            resp.read()
    except Exception as exc:  # noqa: BLE001 - best effort
        print(f"[quiet] unload-all failed: {exc}")


def _systemctl_units(units: list, action: str) -> tuple[bool, str]:
    """Run `systemctl <action> <units...>` via the scoped sudo prefix, capturing
    output. Returns (ok, detail). Shared by ComfyUI and the managed creative-tool
    services (each covered by its own line in the server-status sudoers file)."""
    if not units:
        return False, "no units configured"
    cmd = [*QUIET_SYSTEMCTL, action, *units]
    try:
        proc = subprocess.run(
            cmd, check=False, timeout=90, capture_output=True, text=True
        )
    except Exception as exc:  # noqa: BLE001 - best effort
        return False, str(exc)
    ok = proc.returncode == 0
    detail = (proc.stderr or proc.stdout or "").strip()
    if not ok and not detail:
        detail = f"exit {proc.returncode}"
    return ok, detail


def _comfyui_ctl(action: str) -> tuple[bool, str]:
    """Start/stop ALL configured ComfyUI units in one command (POST
    /actions/comfyui without `unit`, kept for API back-compat). Quiet hours acts
    per unit instead, so it only restores what it stopped."""
    if not QUIET_COMFYUI_UNITS:
        return False, "no ComfyUI units configured"
    return _systemctl_units(QUIET_COMFYUI_UNITS, action)


def _comfyui_fp16_path(unit: str) -> str:
    """Env-file path holding the per-unit --fp16-unet flag (comfyui-open ->
    /run/comfyui-fp16/open.env). Callers already validate `unit` against the
    QUIET_COMFYUI_UNITS allowlist before this is reached; the label is also
    stripped to a safe filename charset and re-verified with the
    normpath+startswith idiom here as defense-in-depth, so this function can
    never be used to escape COMFYUI_FP16_DIR even if called with an
    unvalidated value in the future."""
    label = unit[len("comfyui-"):] if unit.startswith("comfyui-") else unit
    label = re.sub(r"[^A-Za-z0-9_-]", "_", label)
    base_path = os.path.normpath(COMFYUI_FP16_DIR) + os.sep
    path = os.path.normpath(os.path.join(COMFYUI_FP16_DIR, f"{label}.env"))
    if not path.startswith(base_path):
        raise ValueError(f"refusing to use fp16 path outside {COMFYUI_FP16_DIR}: {unit!r}")
    return path


def _comfyui_fp16_state(unit: str) -> bool:
    """True if the unit's native-fp16 flag file is present and enables --fp16-unet."""
    if not unit:
        return False
    try:
        with open(_comfyui_fp16_path(unit), encoding="utf-8") as f:
            return COMFYUI_FP16_ARG in f.read()
    except OSError:
        return False


def _set_comfyui_fp16(unit: str, enabled: bool) -> tuple[bool, str]:
    """Write/clear the per-unit --fp16-unet env file. Refuses while the unit is
    active — the flag must be chosen BEFORE start so the running instance always
    matches what the checkbox shows. Returns (ok, detail)."""
    if unit not in QUIET_COMFYUI_UNITS:
        return False, f"unknown ComfyUI unit {unit!r}"
    if _unit_is_active(unit):
        return False, "stop the instance before changing native fp16"
    path = _comfyui_fp16_path(unit)
    try:
        os.makedirs(COMFYUI_FP16_DIR, exist_ok=True)
        if enabled:
            with open(path, "w", encoding="utf-8") as f:
                f.write(f"COMFYUI_EXTRA_ARGS={COMFYUI_FP16_ARG}\n")
        else:
            try:
                os.remove(path)
            except FileNotFoundError:
                pass
        return True, "on" if enabled else "off"
    except OSError as exc:
        return False, str(exc)


def _reset_comfyui_fp16_all() -> None:
    """Clear every unit's native-fp16 flag so the next start comes up in the
    default, all-model-safe fp32 mode. Called at quiet-hours end (before the
    auto-restart) so the nightly restore never silently re-enables fp16."""
    for unit in QUIET_COMFYUI_UNITS:
        try:
            os.remove(_comfyui_fp16_path(unit))
        except FileNotFoundError:
            pass
        except OSError as exc:
            print(f"[fp16] reset {unit} failed: {exc}")


def _unit_is_active(unit: str) -> bool:
    """True if the systemd unit is active (no sudo needed for is-active)."""
    try:
        proc = subprocess.run(
            ["systemctl", "is-active", "--quiet", unit],
            check=False,
            timeout=10,
        )
        return proc.returncode == 0
    except Exception:  # noqa: BLE001 - best effort
        return False


def _service_ctl(unit: str, action: str) -> tuple[bool, str]:
    """Start/stop a single managed unit (AI Toolkit, Fooocus, SwarmUI, InvokeAI)."""
    return _systemctl_units([unit], action)


def _stop_managed_services() -> None:
    """Quiet-hours: stop any RUNNING managed creative-tool services so they release
    their VRAM. Skips ones that aren't active to avoid needless sudo calls/errors.
    They are deliberately NOT restarted at window end (opt-in via the dashboard)."""
    if not QUIET_STOP_MANAGED:
        return
    for name, unit in MANAGED_SERVICES:
        if unit in QUIET_KEEP_MANAGED or not _unit_is_active(unit):
            continue
        ok, detail = _service_ctl(unit, "stop")
        if ok:
            print(f"[quiet] stopped managed service {name} ({unit})")
        else:
            print(f"[quiet] stop managed {name} ({unit}) failed: {detail}")


def _set_gpu_power_limit(index: int, watts: int) -> tuple[bool, str]:
    """Persist a per-GPU sustained power cap.

    The gpu-fan-control daemon treats its config as the live source of truth: it
    re-reads `power_limits` every `power_recheck_sec` (30s) and applies any change
    with `nvidia-smi -pl`, which adjusts the cap on the fly WITHOUT resetting the
    GPU or interrupting running jobs. So we just rewrite the config here (the
    service owns the file — no root, no daemon restart needed); the new cap takes
    effect within ~30s and survives reboots.

    We do a surgical text edit of just the target line inside the `power_limits`
    block (no full JSON round-trip) to avoid churning the hand-formatted config, and
    write atomically so the daemon never sees a torn file. Returns (ok, detail)."""
    if not GPU_POWER_ACTIONS_ENABLED:
        return False, "gpu power actions disabled"
    # Validate against the live card: index must exist, watts must fall within the
    # GPU's own reported min/max power limits (falling back to the dropdown range).
    gpus = collect_gpus()
    gpu = next((g for g in gpus if g.get("index") == index), None)
    if gpu is None:
        return False, f"no GPU with index {index}"
    lo = gpu.get("power_min") or GPU_POWER_MIN_W
    hi = gpu.get("power_max") or GPU_POWER_MAX_W
    if not (lo <= watts <= hi):
        return False, f"{watts}W out of range for GPU{index} ({lo}-{hi}W)"

    try:
        with open(FAN_CONFIG, encoding="utf-8") as f:
            text = f.read()
    except OSError as exc:
        return False, f"read {FAN_CONFIG}: {exc}"

    # Isolate the `power_limits` object so we only touch its keys (indices could
    # collide with numeric keys elsewhere in the config).
    m = re.search(r'"power_limits"\s*:\s*\{', text)
    if not m:
        return False, "power_limits block not found in config"
    start = m.end() - 1  # position of the opening brace
    depth, end = 0, None
    for i in range(start, len(text)):
        if text[i] == "{":
            depth += 1
        elif text[i] == "}":
            depth -= 1
            if depth == 0:
                end = i + 1
                break
    if end is None:
        return False, "malformed power_limits block"
    block = text[start:end]
    key_re = re.compile(r'("%d"\s*:\s*)\d+' % index)
    if key_re.search(block):
        new_block = key_re.sub(lambda mm: f"{mm.group(1)}{watts}", block, count=1)
    else:
        # Index not yet present — insert it after the opening brace.
        new_block = block.replace("{", '{\n    "%d": %d,' % (index, watts), 1)
    new_text = text[:start] + new_block + text[end:]

    tmp = FAN_CONFIG + ".tmp"
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            f.write(new_text)
        os.replace(tmp, FAN_CONFIG)  # atomic — daemon never reads a torn file
    except OSError as exc:
        return False, f"write {FAN_CONFIG}: {exc}"

    return True, f"GPU{index} cap set to {watts}W (applies within ~{FAN_RECHECK_SEC}s)"


def _boot_time() -> float:
    """Kernel boot time (epoch seconds) from /proc/stat; 0.0 if unavailable."""
    try:
        with open("/proc/stat", encoding="utf-8") as f:
            for line in f:
                if line.startswith("btime "):
                    return float(line.split()[1])
    except (OSError, ValueError):
        pass
    return 0.0


def _load_quiet_stopped() -> list:
    """Units quiet hours stopped earlier THIS boot (see QUIET_COMFYUI_STOPPED_FILE)."""
    try:
        if os.stat(QUIET_COMFYUI_STOPPED_FILE).st_mtime < _boot_time():
            _save_quiet_stopped([])  # stale: written before the last reboot
            return []
        with open(QUIET_COMFYUI_STOPPED_FILE, encoding="utf-8") as f:
            return [u for u in f.read().split() if u in QUIET_COMFYUI_UNITS]
    except FileNotFoundError:
        return []
    except OSError as exc:
        print(f"[quiet] read {QUIET_COMFYUI_STOPPED_FILE} failed: {exc}")
        return []


def _save_quiet_stopped(units: list) -> None:
    """Persist (or, for an empty list, clear) the units quiet hours stopped."""
    try:
        if units:
            os.makedirs(os.path.dirname(QUIET_COMFYUI_STOPPED_FILE), exist_ok=True)
            tmp = QUIET_COMFYUI_STOPPED_FILE + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                f.write("\n".join(units) + "\n")
            os.replace(tmp, QUIET_COMFYUI_STOPPED_FILE)
        else:
            try:
                os.remove(QUIET_COMFYUI_STOPPED_FILE)
            except FileNotFoundError:
                pass
    except OSError as exc:
        print(f"[quiet] persist {QUIET_COMFYUI_STOPPED_FILE} failed: {exc}")


def _enter_deep_idle() -> None:
    print("[quiet] entering deep idle — unloading models + stopping ComfyUI")
    _QUIET_SUPPRESS_KEEPER.set()
    if QUIET_UNLOAD_MODELS:
        _unload_all_models()
    if QUIET_STOP_COMFYUI and QUIET_COMFYUI_UNITS:
        # Record what is running BEFORE stopping it, merged with any list from
        # earlier this boot (service restarted mid-window, units already stopped).
        # One unit per command: the sudoers rule allows single units or the full
        # configured set, not arbitrary subsets.
        running = [u for u in QUIET_COMFYUI_UNITS if _unit_is_active(u)]
        _save_quiet_stopped(list(dict.fromkeys(_load_quiet_stopped() + running)))
        for unit in running:
            ok, detail = _systemctl_units([unit], "stop")
            if not ok:
                print(f"[quiet] stop {unit} failed: {detail}")
    _stop_managed_services()
    _set_power_state("deep-idle", "quiet hours")


def _exit_window() -> None:
    print("[quiet] window ended — restoring active state")
    _QUIET_SUPPRESS_KEEPER.clear()
    _reset_comfyui_fp16_all()
    if QUIET_STOP_COMFYUI:
        units = _load_quiet_stopped()
        print(f"[quiet] restarting ComfyUI units it stopped: {', '.join(units) or 'none'}")
        for unit in units:
            ok, detail = _systemctl_units([unit], "start")
            if not ok:
                print(f"[quiet] start {unit} failed: {detail}")
        _save_quiet_stopped([])
    for m in _daily_models(QUIET_WARM_ON_EXIT):
        _warm_model(m)
    _set_power_state("active", "")


def _quiet_hours_loop():
    start = _parse_hhmm(QUIET_HOURS_START)
    end = _parse_hhmm(QUIET_HOURS_END)
    _load_quiet_paused()
    print(
        f"[quiet] deep-idle window {QUIET_HOURS_START}–{QUIET_HOURS_END} "
        f"({QUIET_TZ or 'system local'}); load-once, restore at window end"
        + (" — currently PAUSED" if _QUIET_PAUSED.is_set() else "")
    )
    # phase: "active" (outside window) | "idle" (inside window, deep idle entered).
    # We act ONLY on the window boundaries: unload + stop ComfyUI once when it
    # begins, restore once when it ends. During the window we don't poll activity,
    # wake, or re-idle — a model loaded on demand stays resident until the window
    # ends. This avoids the ComfyUI-restart GPU contention that emptied responses.
    #
    # The runtime pause switch (_QUIET_PAUSED, toggled from the dashboard) folds
    # into the same boundary machine: while paused the effective window is never
    # "in", so we never enter deep idle, and if we were already idle when it's
    # paused the next tick trips the in->out transition and restores the box.
    phase = "active"

    def effective_in_window() -> bool:
        return _in_window(_quiet_now(), start, end) and not _QUIET_PAUSED.is_set()

    # A stopped-units list from earlier this boot while we start OUTSIDE the
    # window means its end was missed (service down across it, or paused while
    # down): start in "idle" so the first tick runs the normal restore.
    if not effective_in_window() and _load_quiet_stopped():
        print("[quiet] window end was missed while the service was down — restoring")
        phase = "idle"

    # On a fresh boot / service restart OUTSIDE the quiet window, warm the daily
    # models once. Nothing else does: the llama-swap on_startup hook only preloads
    # `small`, and _exit_window (which warms coding/chat) only fires on an in->out
    # transition that never happens when we boot already outside the window. If we
    # boot INSIDE the window, leave them cold — the loop enters deep idle below.
    if QUIET_WARM_ON_START and phase == "active" and not effective_in_window():
        print(
            "[quiet] booted outside quiet window — warming "
            f"{', '.join(_daily_models(QUIET_WARM_ON_START)) or 'nothing (manual mode)'}"
        )
        for m in _daily_models(QUIET_WARM_ON_START):
            _warm_model(m)
    while True:
        try:
            in_window = effective_in_window()
            if in_window and phase == "active":
                _enter_deep_idle()
                phase = "idle"
            elif not in_window and phase == "idle":
                _exit_window()
                phase = "active"
        except Exception as exc:  # noqa: BLE001 - loop must never crash the service
            print(f"[quiet] loop error: {exc}")
        time.sleep(QUIET_CHECK_INTERVAL)



_HTML = """<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="csrf-token" content="__CSRF_TOKEN__">
<title>AI Server Status</title>
<style>
  :root { color-scheme: dark; }
  body { font-family: system-ui, sans-serif; margin: 0; background:#0f1115; color:#e6e6e6; }
  header { padding: 16px 20px; background:#151922; border-bottom:1px solid #232a36; }
  h1 { font-size: 18px; margin:0; }
  .modebar { margin-top:6px; font-size:13px; color:#c9d1e0; }
  .modebar select { background:#1b2230; color:#e6edf3; border:1px solid #2f3a4f; border-radius:6px; padding:3px 6px; }
  .sub { color:#8b95a7; font-size: 12px; margin-top:4px; }
  main { padding: 20px; display:grid; gap:16px; max-width: 1800px; margin:0 auto;
    grid-template-columns: repeat(auto-fill, minmax(380px, 1fr)); grid-auto-flow: dense; }
  section { background:#151922; border:1px solid #232a36; border-radius:10px; padding:14px 16px;
    grid-column: span 1; min-width:0; max-width:100%; overflow-x:auto; container-type:inline-size; }
  section.w-wide { grid-column: span 2; }
  section.w-full { grid-column: 1 / -1; }
  section.dragging { opacity:.4; }
  @media (max-width: 820px) {
    main { grid-template-columns: 1fr; }
    section.w-wide, section.w-full { grid-column: span 1; }
  }
  /* Responsive per-card reflow: react to the CARD's own width (container query),
     not the viewport — a "normal" card in a wide grid is just as narrow as one
     on a phone. table-layout:fixed (below) + fluid .spark/.bar already keep
     tables from ever overflowing; this just tightens things further on very
     narrow cards. */
  @container (max-width: 520px) {
    table { font-size:12px; }
    th, td { padding:4px 6px; }
  }
  h2 { font-size: 13px; text-transform:uppercase; letter-spacing:.05em; color:#8b95a7; margin:0 0 10px;
    display:flex; align-items:center; gap:6px; }
  h2 .hgrow { flex:1 1 auto; display:flex; align-items:center; gap:6px; min-width:0; }
  .drag-handle { cursor:grab; color:#4a5668; font-size:14px; letter-spacing:-1px; user-select:none; flex:0 0 auto; touch-action:none; }
  .drag-handle:active { cursor:grabbing; }
  button.wbtn { background:none; border:1px solid #2c3a4f; color:#6b7890; border-radius:5px; font-size:11px;
    padding:1px 6px; cursor:pointer; flex:0 0 auto; font-family:inherit; }
  button.wbtn:hover { color:#cdd6e4; border-color:#4b8ce0; }
  /* table-layout:fixed is the load-bearing fix for "never scroll horizontally":
     auto layout sizes columns to fit content first and overflows if that's
     wider than the card; fixed layout divides the card's actual width among
     columns and forces cell content (incl. the sparkline/bar SVGs below,
     which are fluid %-width) to shrink/wrap to fit instead. */
  table { width:100%; table-layout:fixed; border-collapse: collapse; font-size: 14px; }
  th, td { text-align:left; padding:6px 8px; border-bottom:1px solid #202634;
    overflow-wrap:anywhere; word-break:break-word; }
  th { color:#8b95a7; font-weight:600; }
  .pill { display:inline-block; padding:1px 8px; border-radius:999px; font-size:12px; }
  .idle { background:#1e2a1e; color:#7fce7f; }
  .busy { background:#2a2410; color:#e6c04b; }
  .bad  { background:#2a1616; color:#e07f7f; }
  .bar { background:#202634; border-radius:4px; height:8px; overflow:hidden; width:100%; max-width:120px; display:inline-block; vertical-align:middle; }
  .bar > i { display:block; height:100%; background:#4b8ce0; }
  .bar > i.busy { background:#e6c04b; }
  .bar > i.bad { background:#e07f7f; }
  .spark { display:inline-block; vertical-align:middle; background:#0f1115; border:1px solid #202634; border-radius:3px;
    width:100%; max-width:150px; height:24px; }
  .spark path { vector-effect: non-scaling-stroke; }
  .cur { display:inline-block; min-width:52px; text-align:right; font-variant-numeric:tabular-nums; margin-left:6px; color:#cdd6e4; }
  .hsub { color:#8b95a7; font-size:11px; }
  details.wflib { margin:6px 0; border:1px solid #232a36; border-radius:8px; }
  details.wflib > summary { cursor:pointer; padding:6px 8px; list-style:none; user-select:none; }
  details.wflib > summary::-webkit-details-marker { display:none; }
  details.wflib > summary::before { content:'▸'; display:inline-block; width:14px; color:#8b95a7; }
  details.wflib[open] > summary::before { content:'▾'; }
  details.wflib > .wfbody { padding:0 8px 8px; }
  .wfscroll { max-height:360px; overflow-y:auto; }
  .wfscroll th { position:sticky; top:0; background:#151922; z-index:1; }
  button.act { background:#1c2635; color:#cdd6e4; border:1px solid #2c3a4f; border-radius:6px;
    padding:3px 10px; font-size:12px; cursor:pointer; margin-left:6px; font-family:inherit; }
  button.act:hover { background:#243247; }
  button.act:disabled { opacity:.5; cursor:default; }
  label.fp16lbl { font-size:12px; color:#9fb0c7; margin-left:8px; cursor:pointer;
    user-select:none; vertical-align:middle; }
  label.fp16lbl input { vertical-align:middle; margin-right:3px; cursor:pointer; }
  label.fp16lbl input:disabled { cursor:default; }
  .switch { position:relative; display:inline-block; width:42px; height:22px; vertical-align:middle; }
  .switch input { opacity:0; width:0; height:0; }
  .switch .slider { position:absolute; inset:0; cursor:pointer; background:#3a2a2a; border:1px solid #5a3a3a;
    border-radius:999px; transition:.2s; }
  .switch .slider:before { content:""; position:absolute; height:16px; width:16px; left:2px; top:2px;
    background:#e6e6e6; border-radius:50%; transition:.2s; }
  .switch input:checked + .slider { background:#1e2a1e; border-color:#2e4a2e; }
  .switch input:checked + .slider:before { transform:translateX(20px); }
  .switch input:disabled + .slider { opacity:.5; cursor:default; }
  select.plim { background:#1c2635; color:#cdd6e4; border:1px solid #2c3a4f; border-radius:6px;
    padding:2px 6px; font-size:12px; font-family:inherit; cursor:pointer; width:100%; max-width:100%;
    box-sizing:border-box; }
  select.plim:disabled { opacity:.5; cursor:default; }
  #svcmsg { margin-left:8px; }
  #toasts { position:fixed; right:16px; bottom:16px; display:flex; flex-direction:column;
    gap:8px; z-index:1000; pointer-events:none; }
  .toast { background:#1c2635; color:#e6e6e6; border:1px solid #2c3a4f; border-left:3px solid #4b8ce0;
    border-radius:8px; padding:10px 14px; font-size:13px; max-width:320px;
    box-shadow:0 4px 14px rgba(0,0,0,.4); opacity:0; transform:translateY(8px);
    transition:opacity .25s ease, transform .25s ease; }
  .toast.show { opacity:1; transform:translateY(0); }
  .toast.bad { border-left-color:#e07f7f; }
  /* Grid items stretch to match the tallest sibling in their row by default —
     that's what makes this card line up with its row-mates (e.g. GPUs/History)
     instead of using a hardcoded height. The excerpt's flex-basis just keeps
     the card from becoming the row's tallest contributor on its own (long
     report); flex-grow then fills whatever extra height the stretch gives it,
     uncapped — the outer grid row already bounds the total height, so this
     can't grow unboundedly. Scrolls only if the actual text overflows that. */
  #v100scoutsec, #modelscoutsec { display:flex; flex-direction:column; }
  #v100scout, #modelscout { flex:1 1 auto; min-height:0; display:flex; flex-direction:column; }
  #v100scout .excerpt, #modelscout .excerpt { flex:1 1 180px; min-height:0; overflow-y:auto; }
</style></head>
<body>
<div id="toasts"></div>
<header><button class="act" style="float:right" onclick="logout()">Sign out</button><button class="act" style="float:right;margin-right:8px" onclick="resetLayout()" title="Restore default section order/widths">Reset layout</button><h1>AI Server Status</h1><div class="modebar" id="modebar" style="display:none">Mode <select id="modesel" onchange="switchMode(this)" title="Switch the llama-swap serving mode"></select> <span class="sub" id="modemsg"></span></div><div class="sub" id="sub">loading…</div></header>
<main>
  <section id="modelssec"><h2><span class="drag-handle" title="Drag to reorder">⠿</span><span class="hgrow">Models (llama-swap) <span class="hsub" id="modebadge"></span></span><button class="wbtn" onclick="cycleWidth('modelssec')" title="Resize">⤢</button></h2><div id="cards" class="modebar" style="display:none;margin-bottom:10px"></div><div id="models">…</div></section>
  <section id="gpussec"><h2><span class="drag-handle" title="Drag to reorder">⠿</span><span class="hgrow">GPUs</span><button class="wbtn" onclick="cycleWidth('gpussec')" title="Resize">⤢</button></h2><div id="gpus">…</div></section>
  <section id="historysec"><h2><span class="drag-handle" title="Drag to reorder">⠿</span><span class="hgrow">History <span class="hsub" id="histspan"></span></span><button class="wbtn" onclick="cycleWidth('historysec')" title="Resize">⤢</button></h2><div id="history">…</div></section>
  <section id="hostsec"><h2><span class="drag-handle" title="Drag to reorder">⠿</span><span class="hgrow">Host (CPU / RAM / Disk)</span><button class="wbtn" onclick="cycleWidth('hostsec')" title="Resize">⤢</button></h2><div id="host">…</div></section>
  <section id="servicessec"><h2><span class="drag-handle" title="Drag to reorder">⠿</span><span class="hgrow">Services <span class="hsub" id="svcactions"></span></span><button class="wbtn" onclick="cycleWidth('servicessec')" title="Resize">⤢</button></h2><div id="services">…</div></section>
  <section id="runnerssec" style="display:none"><h2><span class="drag-handle" title="Drag to reorder">⠿</span><span class="hgrow">GitHub Actions runners <span class="hsub" id="runnersmsg"></span></span><button class="wbtn" onclick="cycleWidth('runnerssec')" title="Resize">⤢</button></h2><div id="runners">…</div></section>
  <section id="wfsyncsec" style="display:none"><h2><span class="drag-handle" title="Drag to reorder">⠿</span><span class="hgrow">ComfyUI MCP tools <span class="hsub" id="wfsyncmsg"></span></span><button class="wbtn" onclick="cycleWidth('wfsyncsec')" title="Resize">⤢</button></h2>
    <div class="sub" style="margin-bottom:8px">Every workflow saved in ComfyUI under <b>mcp/family/</b> or <b>mcp/owner/</b> is a chat tool on that audience's bridge. Saving updates it within ~30 s; a new or removed tool (or a changed knob set) restarts the bridge by itself. Chat can override the knobs listed; everything else uses the saved values. Tag a node title with <code>@prompt</code> / <code>@input_image</code> / <code>@steps</code> … when a knob isn't found.</div>
    <div id="wfsync">…</div>
  </section>
  <section id="v100scoutsec" style="display:none"><h2><span class="drag-handle" title="Drag to reorder">⠿</span><span class="hgrow">Latest V100 findings <span class="hsub" id="v100scoutmsg"></span></span><button class="wbtn" onclick="cycleWidth('v100scoutsec')" title="Resize">⤢</button></h2>
    <div class="sub" style="margin-bottom:8px">Most recent report from the Hermes <code>v100-perf-scout</code> research skill.</div>
    <div id="v100scout">…</div>
  </section>
  <section id="modelscoutsec" style="display:none"><h2><span class="drag-handle" title="Drag to reorder">⠿</span><span class="hgrow">Latest model &amp; engine findings <span class="hsub" id="modelscoutmsg"></span></span><button class="wbtn" onclick="cycleWidth('modelscoutsec')" title="Resize">⤢</button></h2>
    <div class="sub" style="margin-bottom:8px">Most recent report from the Hermes <code>model-engine-scout</code> research skill (models, quants, Strata, llama.cpp).</div>
    <div id="modelscout">…</div>
  </section>
  <section id="quietsec" style="display:none"><h2><span class="drag-handle" title="Drag to reorder">⠿</span><span class="hgrow">Quiet hours <span class="hsub" id="quietstate"></span></span><button class="wbtn" onclick="cycleWidth('quietsec')" title="Resize">⤢</button></h2>
    <div id="quietctl">…</div>
    <div class="sub" id="quiethint" style="margin-top:8px"></div>
  </section>
  <section id="benchsec"><h2><span class="drag-handle" title="Drag to reorder">⠿</span><span class="hgrow">Benchmarks <span class="hsub">· <a id="benchlink" href="__BENCH_DOC_URL__" target="_blank" style="color:#8b95a7">docs/benchmarking.md</a></span></span><button class="wbtn" onclick="cycleWidth('benchsec')" title="Resize">⤢</button></h2>
    <div class="sub" style="margin-bottom:8px">llama-swap <code>--parallel</code> throughput sweep — peak aggregate tok/s per model (higher = more concurrent throughput; raising <code>--parallel</code> divides per-request context).</div>
    <a id="benchimglink" href="parallel-sweep.png" target="_blank"><img id="benchimg" src="parallel-sweep.png" alt="parallel throughput sweep chart" style="max-width:100%;border:1px solid #232a36;border-radius:8px" onerror="document.getElementById('benchsec').style.display='none'"></a>
  </section>
</main>
<script>
const CSRF=(document.querySelector('meta[name="csrf-token"]')||{}).content||'';
// Every request goes through api(): it sends the session's CSRF token (required on
// POSTs) and returns to the sign-in page when the session has expired.
async function api(url, opts){
  opts=Object.assign({cache:'no-store', credentials:'same-origin'}, opts||{});
  opts.headers=Object.assign({'X-CSRF-Token':CSRF}, opts.headers||{});
  const r=await fetch(url, opts);
  if(r.status===401){ location.href='login'; throw new Error('signed out'); }
  return r;
}
async function logout(){ try{ await api('logout',{method:'POST'}); }catch(e){} location.href='login'; }
function pill(state){const c=state==='idle'?'idle':(state==='busy'?'busy':'bad');return `<span class="pill ${c}">${state}</span>`;}
function esc(s){return String(s).replace(/[&<>]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;'}[c]));}
// Minimal markdown -> HTML for scout report excerpts (headings, lists, bold/italic, inline code, links).
// Escapes everything first, so inline HTML in source markdown is inert.
function mdToHtml(src){
  const lines = esc(src||'').split('\\n');
  let html = '', inList = null; // inList: 'ul' | 'ol' | null
  function closeList(){ if(inList){ html += '</'+inList+'>'; inList=null; } }
  function inline(t){
    return t
      .replace(/`([^`]+)`/g, '<code>$1</code>')
      .replace(/\*\*([^*]+)\*\*/g, '<b>$1</b>')
      .replace(/(^|[^*])\*([^*]+)\*(?!\*)/g, '$1<i>$2</i>')
      .replace(/\[([^\]]+)\]\((https?:\/\/[^\s)]+)\)/g, '<a href="$2" target="_blank" style="color:#4b8ce0">$1</a>');
  }
  for(const raw of lines){
    const line = raw.trimEnd();
    let m;
    if((m=line.match(/^(#{2,4})\s+(.*)$/))){
      closeList();
      const lvl = Math.min(6, m[1].length+2); // ## -> h4, ### -> h5, #### -> h6 (keep compact in-card)
      html += '<h'+lvl+' style="margin:10px 0 4px">'+inline(m[2])+'</h'+lvl+'>';
    } else if((m=line.match(/^[-*]\s+(.*)$/))){
      if(inList!=='ul'){ closeList(); html+='<ul style="margin:4px 0 4px 18px;padding:0">'; inList='ul'; }
      html += '<li>'+inline(m[1])+'</li>';
    } else if((m=line.match(/^\d+\.\s+(.*)$/))){
      if(inList!=='ol'){ closeList(); html+='<ol style="margin:4px 0 4px 18px;padding:0">'; inList='ol'; }
      html += '<li>'+inline(m[1])+'</li>';
    } else if(line===''){
      closeList();
    } else {
      closeList();
      html += '<div>'+inline(line)+'</div>';
    }
  }
  closeList();
  return html;
}
function fmtK(n){ if(n==null) return '–'; return n>=1000? (n/1000).toFixed(1)+'k' : String(n); }
function activityHtml(a){
  if(!a) return '<span class="sub">–</span>';
  const active = a.active || [];
  const lines = active.map(s=>{
    if(s.phase==='prefill'){
      const pct = s.fresh? Math.round(100*s.processed/s.fresh):0;
      return `${pill('busy')} prefill <span class="bar"><i class="busy" style="width:${pct}%"></i></span> ${fmtK(s.processed)}/${fmtK(s.fresh)} tok (${pct}%)`;
    }
    if(s.phase==='decode'){
      return `${pill('busy')} decode <span class="sub">ctx ${fmtK(s.n_prompt)} tok</span>`;
    }
    return `${pill('busy')} working`;  // busy per /metrics but /slots detail unavailable
  });
  const head = lines.length? lines.join('<br>') : pill('idle')+' idle';
  const sub = [];
  // Throughput gauges from /metrics linger at their last-request value after a
  // request finishes, so only surface them while actually busy — otherwise an
  // idle model looks like it's still prefilling/decoding.
  if(a.busy){
    if(a.prompt_tps) sub.push(`prefill ${Math.round(a.prompt_tps)} t/s`);
    if(a.decode_tps) sub.push(`decode ${Math.round(a.decode_tps)} t/s`);
    active.forEach(s=>{ if(s.n_prompt) sub.push(`slot ${s.id}: ${Math.round(100*s.cache/s.n_prompt)}% cached`); });
    if(a.deferred) sub.push(`${a.deferred} queued`);
  }
  return head + (sub.length? `<div class="sub" style="margin-top:4px">${sub.join(' · ')}</div>`:'');
}
function gpuLimitCell(g, canSet, range){
  const enforced = g.power_limit;
  const cur = (g.power_limit_target!=null)? g.power_limit_target : enforced;
  if(!canSet || cur==null){
    return `<td>${cur!=null? cur+' W':'–'}</td>`;
  }
  const step = range[2]||25;
  const lo = Math.max(range[0], g.power_min!=null? g.power_min : range[0]);
  const hi = Math.min(range[1], g.power_max!=null? g.power_max : range[1]);
  const opts = [];
  for(let w=Math.ceil(lo/step)*step; w<=hi; w+=step){ opts.push(w); }
  if(!opts.includes(cur)) { opts.push(cur); opts.sort((a,b)=>a-b); }
  const sel = opts.map(w=>`<option value="${w}"${w===cur?' selected':''}>${w} W</option>`).join('');
  // Note when the enforced cap is still converging to the chosen target (~30s).
  const pend = (enforced!=null && enforced!==cur)? ` <span class="hsub">→ ${enforced} W…</span>`:'';
  return `<td class="g"><select class="plim" onchange="setGpuPower(this, ${g.index})">${sel}</select>`+
    `${pend} <span class="hsub" id="gpumsg-${g.index}"></span></td>`;
}
async function setGpuPower(el, index){
  const watts = el.value;
  const msg = document.getElementById('gpumsg-'+index);
  el.disabled = true;
  if(msg) msg.textContent = '…';
  try{
    const r = await api('actions/gpu-power?index='+index+'&watts='+encodeURIComponent(watts), {method:'POST'});
    const d = await r.json();
    if(d.ok){
      if(msg) msg.textContent = esc(d.detail || ('set '+watts+' W'));
      toast('GPU'+index+' power limit set to '+watts+' W — may take up to 30 seconds to take effect.');
    } else {
      const why = esc(d.detail||d.error||String(r.status));
      if(msg) msg.textContent = 'failed: '+why;
      toast('GPU'+index+' power limit change failed: '+why, true);
    }
  }catch(e){
    if(msg) msg.textContent = 'error: '+esc(String(e));
    toast('GPU'+index+' power limit error: '+esc(String(e)), true);
  }
  finally{ el.disabled=false; setTimeout(refresh, 1500); }
}
function toast(text, bad){
  const box = document.getElementById('toasts');
  if(!box) return;
  const t = document.createElement('div');
  t.className = 'toast' + (bad? ' bad':'');
  t.textContent = text;
  box.appendChild(t);
  requestAnimationFrame(()=>t.classList.add('show'));
  const dwell = bad? 6000 : 4000;
  setTimeout(()=>{ t.classList.remove('show'); setTimeout(()=>t.remove(), 300); }, dwell);
}
function fanCell(g){
  // the fan daemon's zone(s) cooling this GPU (status.json gpus[].fans)
  const fs = g.fans || [];
  if(!fs.length) return '<td>–</td>';
  const attr = s => esc(s).replace(/"/g,'&quot;');
  return '<td class="g">' + fs.map(f=>{
    const tip = attr(f.name + ': ' + (f.pwm||'no pwm') +
      (f.tach ? ' / '+f.tach+', stall alarm < '+f.stall_rpm+' rpm' : ' / no tach') +
      (f.stalls ? ' · '+f.stalls+' stall(s) since the daemon started' : ''));
    let t;
    if(f.monitor_only) t = 'own fan' + (f.gpufan!=null ? ' '+f.gpufan+'%' : '');
    else if(f.stalled) t = `<span class="pill bad">STALL${f.rpm!=null ? ' '+f.rpm+' rpm' : ''} → 100%</span>`;
    else if(f.error) t = '<span class="pill bad">error → 100%</span>';
    else t = (f.duty!=null ? f.duty+'%' : '–') +
      (f.rpm!=null ? ' · '+f.rpm+' rpm' : (f.tach ? '' : ' <span class="hsub">no tach</span>'));
    return `<span title="${tip}">${t}</span>`;
  }).join('<br>') + '</td>';
}
function bar(label, pct, txt, shown){
  const p = (pct!=null)? Math.max(0, Math.min(100, pct)) : 0;
  const cls = p>=90? 'bad' : (p>=70? 'busy' : '');
  return `<tr><td>${label}</td>`+
    `<td><span class="bar"><i class="${cls}" style="width:${p}%"></i></span> ${pct!=null?(shown!=null?shown:pct+'%'):'–'}</td>`+
    `<td class="sub">${txt||''}</td></tr>`;
}
function lastVal(a){ for(let i=a.length-1;i>=0;i--){ if(a[i]!=null) return a[i]; } return null; }
function spark(vals, opts){
  opts = opts || {};
  const w = 150, h = 30, pad = 2;
  const nums = vals.filter(v=>v!=null);
  if(!nums.length) return '<svg class="spark" width="'+w+'" height="'+h+'"></svg>';
  let mn = (opts.min!=null)? opts.min : Math.min(...nums);
  let mx = (opts.max!=null)? opts.max : Math.max(...nums);
  if(mx<=mn) mx = mn + 1;
  const n = vals.length;
  const step = n>1? (w-2*pad)/(n-1) : 0;
  const y = v => (h-pad) - ((v-mn)/(mx-mn))*(h-2*pad);
  let d='';
  vals.forEach((v,i)=>{ if(v==null) return; const x=pad+i*step; d += (d? 'L':'M') + x.toFixed(1) + ' ' + y(v).toFixed(1); });
  const col = opts.color || '#4b8ce0';
  return '<svg class="spark" viewBox="0 0 '+w+' '+h+'" width="'+w+'" height="'+h+'" preserveAspectRatio="none">'+
         '<path d="'+d+'" fill="none" stroke="'+col+'" stroke-width="1.5"/></svg>';
}
function cell(vals, unit, opts){
  const cur = lastVal(vals);
  return '<td class="g">'+spark(vals, opts)+'<span class="cur">'+(cur!=null? cur+unit : '–')+'</span></td>';
}
async function refreshHistory(){
  try{
    const r = await api('history.json'); const d = await r.json();
    if(!d.count){ document.getElementById('history').innerHTML = '<span class="sub">collecting… (first sample within '+Math.round(d.interval)+'s)</span>'; return; }
    const mins = Math.round(d.count*d.interval/60);
    document.getElementById('histspan').textContent = '· last '+(mins>=1? mins+' min':d.count*d.interval+'s')+' ('+d.count+' pts @ '+Math.round(d.interval)+'s)';
    let html = '<table><tr><th>GPU</th><th>Util</th><th>Power</th><th>Temp</th><th>VRAM</th></tr>';
    d.gpus.forEach(g=>{
      html += '<tr><td>'+g.index+' '+esc(g.name||'')+'</td>'+
        cell(g.util,'%',{min:0,max:100,color:'#4b8ce0'})+
        cell(g.power,' W',{color:'#e6c04b'})+
        cell(g.temp,'°C',{color:'#e07f7f'})+
        cell(g.mem,'%',{min:0,max:100,color:'#7fce7f'})+'</tr>';
    });
    html += '</table>';
    html += '<table style="margin-top:10px"><tr><th>Host</th><th>CPU</th><th>RAM</th></tr>'+
      '<tr><td>system</td>'+
      cell(d.cpu,'%',{min:0,max:100,color:'#4b8ce0'})+
      cell(d.mem,'%',{min:0,max:100,color:'#b58ce0'})+'</tr></table>';
    document.getElementById('history').innerHTML = html;
  }catch(e){ document.getElementById('history').innerHTML = '<span class="sub">history error: '+esc(String(e))+'</span>'; }
}
function renderModeBar(m, actions){
  const bar=document.getElementById('modebar'), sel=document.getElementById('modesel'), msg=document.getElementById('modemsg');
  if(!bar||!sel||!m||!m.modes||!m.modes.length||!(actions&&actions.mode)){ if(bar) bar.style.display='none'; return; }
  bar.style.display='';
  if(document.activeElement!==sel){
    sel.innerHTML=m.modes.map(x=>'<option value="'+esc(x.name)+'">'+esc(x.label)+'</option>').join('');
    sel.value=m.mode;
  }
  sel.disabled=!!m.switching;
  msg.textContent=m.switching? m.switching+'… (can take a few minutes)' : (m.switch_error? 'last change failed: '+m.switch_error : '');
}
function renderCards(m, actions){
  const box=document.getElementById('cards'), cards=m.cards||[];
  if(!cards.length||!(actions&&actions.mode)){ box.style.display='none'; return; }
  box.style.display='';
  if(box.contains(document.activeElement)&&!m.switching) return;
  box.innerHTML=cards.map(c=>'<div style="margin:4px 0">GPU '+esc(c.gpu)+' <select data-gpu="'+esc(c.gpu)+'" onchange="switchCard(this)"'+(m.switching?' disabled':'')+'>'+
    '<option value="">(empty)</option>'+
    c.choices.map(x=>'<option value="'+esc(x.model)+'"'+(x.model===c.model?' selected':'')+'>'+esc(x.model)+(x.gpus.length>1?' (GPUs '+esc(x.gpus.join('+'))+')':'')+'</option>').join('')+
    '</select></div>').join('');
}
async function switchCard(el){
  const gpu=el.dataset.gpu, model=el.value;
  el.blur();
  if(!confirm((model? 'Load '+model+' on GPU '+gpu : 'Empty GPU '+gpu)+'?\\nWhat runs there now is unloaded; in-flight requests to it fail.')){ setTimeout(refresh,0); return; }
  el.disabled=true;
  try{
    const r=await api('actions/card?gpu='+encodeURIComponent(gpu)+'&model='+encodeURIComponent(model),{method:'POST'});
    const dd=await r.json();
    toast(dd.ok? esc(dd.detail)+'…' : 'Change failed: '+esc(dd.detail||dd.error||String(r.status)), !dd.ok);
  }catch(e){ toast('Change error: '+esc(String(e)), true); }
  finally{ setTimeout(refresh, 800); }
}
async function switchMode(el){
  const name=el.value;
  if(!confirm('Switch serving mode to "'+name+'"?\\nThis unloads and reloads models; in-flight requests may fail.')){ setTimeout(refresh,0); return; }
  el.disabled=true;
  try{
    const r=await api('actions/mode?name='+encodeURIComponent(name),{method:'POST'});
    const dd=await r.json();
    toast(dd.ok? 'Switching to '+name+'…' : 'Mode switch failed: '+esc(dd.detail||dd.error||String(r.status)), !dd.ok);
  }catch(e){ toast('Mode switch error: '+esc(String(e)), true); }
  finally{ setTimeout(refresh, 800); }
}
let LAST_STATUS=null;
async function refresh(){  try{
    const r = await api('status.json'); const d = await r.json(); LAST_STATUS=d;
    document.getElementById('sub').textContent = d.summary + '  ·  updated ' + new Date(d.timestamp*1000).toLocaleTimeString();
    // models
    let m = d.models;
    const mode = m.mode && m.mode!=='unknown' ? m.mode : null;
    document.getElementById('modebadge').textContent = mode ? '· mode: '+mode : '';
    renderModeBar(m, d.actions);
    renderCards(m, d.actions);
    function cfgCols(x){
      const p = x.parallel!=null ? x.parallel : (m.config&&m.config[x.model]? m.config[x.model].parallel : null);
      const cps = x.ctx_per_slot!=null ? x.ctx_per_slot : (m.config&&m.config[x.model]? m.config[x.model].ctx_per_slot : null);
      const ctx = x.ctx!=null ? x.ctx : (m.config&&m.config[x.model]? m.config[x.model].ctx : null);
      const ctxTxt = cps!=null ? (fmtK(cps) + (p>1? ' ×'+p : '')) : '–';
      return `<td>${p!=null? p : '–'}</td><td title="${ctx!=null? ctx+' total':''}">${ctxTxt}</td>`;
    }
    function availHtml(avail){
      if(!avail || !avail.length) return '';
      const items = avail.map(a=>
        `<span class="pill idle">${esc(a.id)}</span>${a.name? ' <span class="sub">'+esc(a.name)+'</span>':''}`
      ).join('<br>');
      return `<div class="sub" style="margin-top:8px">${avail.length} available:</div><div style="margin-top:4px;line-height:1.9">${items}</div>`;
    }
    if(!m.reachable){ document.getElementById('models').innerHTML = pill('unreachable'); }
    else if(!m.loaded.length){ document.getElementById('models').innerHTML = pill('idle') + availHtml(m.available); }
    else {
      document.getElementById('models').innerHTML =
        '<table><tr><th>Model</th><th>State</th><th>Par</th><th>Ctx/slot</th><th>Activity</th></tr>' +
        m.loaded.map(x=>`<tr><td><b>${esc(x.model)}</b>${x.display_name? '<br><span class="sub">'+esc(x.display_name)+'</span>':''}</td><td>${pill(x.state==='ready'?'idle':'busy')} ${esc(x.state)}</td>${cfgCols(x)}<td>${activityHtml(x.activity)}</td></tr>`).join('') +
        '</table>' + availHtml(m.available);
    }
    // gpus
    const gpuAct = d.actions && d.actions.gpu_power;
    const plimRange = (d.actions && d.actions.gpu_power_range) || [150,250,25];
    const fd = d.fans || {};
    const fanWarn = (fd.state && fd.state!=='ok') ?
      `<div class="sub" style="margin-top:8px"><span class="pill ${fd.state==='unknown'?'busy':'bad'}">fans: ${esc(fd.state)}</span> ${esc(fd.msg||'')}</div>` : '';
    document.getElementById('gpus').innerHTML = d.gpus.length ?
      '<table><tr><th>GPU</th><th>Util</th><th>VRAM</th><th>Limit</th><th>Power</th><th>Temp</th><th>Fan</th></tr>' +
      d.gpus.map(g=>{
        const memPct = (g.mem_used!=null&&g.mem_total)? Math.round(100*g.mem_used/g.mem_total):0;
        return `<tr><td>${g.index} ${esc(g.name)}</td>`+
        `<td>${g.util!=null?g.util+'%':'–'}</td>`+
        `<td><span class="bar"><i style="width:${memPct}%"></i></span> ${g.mem_used??'–'}/${g.mem_total??'–'} MB</td>`+
        gpuLimitCell(g, gpuAct, plimRange)+
        `<td>${g.power!=null?g.power+' W':'–'}</td>`+
        `<td>${g.temp!=null?g.temp+'°C':'–'}</td>`+fanCell(g)+`</tr>`;
      }).join('') + '</table>' + fanWarn
      : pill('unavailable') + fanWarn;
    // host (cpu/ram/disk)
    const h = d.host || {};
    if(h && (h.cpu_pct!=null || h.mem || (h.disk&&h.disk.length))){
      const rows = [];
      const cpuTxt = (h.cpu_pct!=null? h.cpu_pct+'%':'–') +
        (h.load? ` <span class="sub">load ${h.load.join(' / ')} · ${h.cpus} cores</span>`:'');
      rows.push(bar('CPU', h.cpu_pct, cpuTxt));
      if(h.mem){ rows.push(bar('RAM', h.mem.used_pct,
        `${(h.mem.used_mb/1024).toFixed(1)} / ${(h.mem.total_mb/1024).toFixed(1)} GB`)); }
      (h.disk||[]).forEach(dk=>{
        const nm='Disk '+esc(dk.label||dk.path);
        if(dk.used_pct==null){
          const st=dk.status||'n/a';
          const cls=(st==='locked')?'busy':'bad';
          const icon=(st==='locked')?'🔒 ':'';
          rows.push(bar(nm, null, `<span class="pill ${cls}">${icon}${esc(st)}</span>`));
        } else {
          rows.push(bar(nm, dk.used_pct,
            `${dk.used_gb.toFixed(0)} / ${dk.total_gb.toFixed(0)} GB`));
        }
      });
      (h.nvme||[]).forEach(nv=>{
        const lim = nv.crit_c || nv.warn_c || 85;
        rows.push(bar('NVMe '+esc((nv.model||nv.dev)), 100*nv.temp_c/lim,
          nv.warn_c? `warn ${nv.warn_c.toFixed(0)} °C`:'', nv.temp_c.toFixed(0)+' °C'));
      });
      document.getElementById('host').innerHTML =
        '<table><tr><th>Resource</th><th>Usage</th><th></th></tr>'+rows.join('')+'</table>';
    } else { document.getElementById('host').innerHTML = pill('unavailable'); }
    // services (app-tier health + click-through links) with ComfyUI folded in
    const svc = d.services || [];
    const comfy = d.comfyui || [];
    const attr = s => esc(s).replace(/"/g,'&quot;');
    const linkHtml = (link, port, hint) =>
      link ? `<a href="${attr(link)}" target="_blank" style="color:#4b8ce0">${esc(link.replace('https://','').replace('http://',''))}</a>`
        + (hint ? ` <span class="sub" title="${attr(hint)}">· SSH tunnel</span>` : '')
      : port!=null ? `<a href="http://${location.hostname}:${port}" target="_blank" style="color:#4b8ce0">:${port}</a>`
      : '<span class="sub">–</span>';
    const canServiceAct = d.actions && d.actions.services;
    const canComfyAct = d.actions && d.actions.comfyui;
    const svcRows = svc.map(s=>{
      const p = s.up ? `<span class="pill idle">up</span>` : `<span class="pill bad">down</span>`;
      const code = s.code!=null ? ` <span class="sub">${s.code}</span>` : '';
      let act = '';
      if(canServiceAct && s.managed){
        act = s.up
          ? `<button class="act" onclick="serviceAction('${esc(s.name)}','stop')">⏹ Stop</button>`
          : `<button class="act" onclick="serviceAction('${esc(s.name)}','start')">▶ Start</button>`;
      }
      let extra = '';
      if(s.train_gpu!=null){ act += aitkGpuControl(s, d); extra = aitkTrainingNote(d); }
      return `<tr><td>${esc(s.name)}${extra}</td><td>${p}${code}</td><td>${linkHtml(s.link, s.port, s.hint)}</td><td>${act}</td></tr>`;
    });
    const comfyRows = comfy.map(c=>{
      let state;
      if(c.state==='busy') state = `<span class="pill busy">busy</span> <span class="sub">${c.running} running, ${c.pending} queued</span>`;
      else if(c.state==='idle') state = `<span class="pill idle">idle</span>`;
      else if(c.state==='locked') state = `<span class="pill busy">🔒 locked</span>`;
      else state = `<span class="pill bad">down</span>`;
      const up = (c.state==='idle'||c.state==='busy'||c.state==='locked');
      let act = '';
      if(canComfyAct && c.unit){
        act = up
          ? `<button class="act" onclick="comfyAction('stop','${esc(c.unit)}')">⏹ Stop</button>`
          : `<button class="act" onclick="comfyAction('start','${esc(c.unit)}')">▶ Start</button>`;
        // Native fp16 (--fp16-unet) toggle. Editable ONLY while the instance is
        // stopped (a running instance already baked the flag into its args), so
        // the checkbox always mirrors the live state. ~3.9× MiniMax-H3 on GGUF,
        // but affects EVERY model on this instance — hence off by default.
        const dis = up ? 'disabled' : '';
        const ck = c.fp16 ? 'checked' : '';
        const tt = up
          ? 'stop this instance to change native fp16'
          : 'native fp16 (--fp16-unet): ~3.9× MiniMax-H3 on GGUF, ~3-4× Qwen-Image-Edit, but affects ALL models on this instance';
        act += ` <label class="fp16lbl" title="${tt}"><input type="checkbox" ${ck} ${dis}`
          + ` onclick="comfyFp16('${esc(c.unit)}', this.checked)"> fp16</label>`;
      }
      return `<tr><td>ComfyUI <span class="sub">${esc(c.label)}</span></td><td>${state}</td><td>${linkHtml(null, c.port)}</td><td>${act}</td></tr>`;
    });
    const allRows = svcRows.concat(comfyRows);
    // Don't rebuild the table under an open training-GPU dropdown.
    if(!(document.activeElement && document.activeElement.id==='aitkgpu'))
    document.getElementById('services').innerHTML = allRows.length ?
      '<table><tr><th>Service</th><th>State</th><th>Link</th><th>Action</th></tr>' + allRows.join('') + '</table>'
      : pill('none');
    // Per-row Start/Stop buttons live in the Action column above (ComfyUI open/secure
    // controlled independently, and the managed creative tools). The header just
    // carries the shared status message for those actions.
    const el = document.getElementById('svcactions');
    el.innerHTML = (canComfyAct || canServiceAct)
      ? `<span id="svcmsg" class="hsub"></span>` : '';
    // Quiet-hours toggle: pause/resume the nightly deep-idle window at runtime so a
    // long ComfyUI/LLM job can run through it without editing the unit.
    renderQuiet(d);
    renderRunners(d);
    renderWorkflows(d);
    renderV100Scout(d);
    renderModelScout(d);
  }catch(e){ document.getElementById('sub').textContent = 'status service error: ' + e; }
}
function renderQuiet(d){
  const sec = document.getElementById('quietsec');
  const q = d.quiet;
  const canAct = d.actions && d.actions.quiet;
  if(!q || !q.enabled){ sec.style.display='none'; return; }
  sec.style.display='';
  // "on" (checked) = quiet hours armed; "off" (unchecked) = paused.
  const armed = !q.paused;
  const stateEl = document.getElementById('quietstate');
  if(q.paused) stateEl.innerHTML = `· <span class="pill bad">paused</span>`;
  else if(q.in_window) stateEl.innerHTML = `· <span class="pill busy">active now</span>`;
  else stateEl.innerHTML = `· <span class="pill idle">armed</span>`;
  const dis = canAct ? '' : ' disabled';
  document.getElementById('quietctl').innerHTML =
    `<label class="switch"><input type="checkbox" id="quietsw"${armed?' checked':''}${dis} onchange="toggleQuiet(this)"><span class="slider"></span></label>`+
    `<span style="margin-left:10px">Nightly deep-idle window <b>${esc(q.start)}–${esc(q.end)}</b> <span class="hsub">(${esc(q.tz)})</span></span>`+
    `<span id="quietmsg" class="hsub" style="margin-left:8px"></span>`;
  document.getElementById('quiethint').textContent = q.paused
    ? 'Paused — models & ComfyUI will stay up through tonight’s window. Toggle on to re-arm (stays paused until you do).'
    : (q.in_window
        ? 'Window is active now: turning this off will restore models & ComfyUI immediately.'
        : 'Armed: at the window start, models unload and ComfyUI stops until the window ends. Turn off to keep a long job alive through it.');
}
async function toggleQuiet(el){
  const paused = !el.checked;  // unchecked = paused
  const msg=document.getElementById('quietmsg');
  el.disabled=true;
  if(msg) msg.textContent='…';
  try{
    const r=await api('actions/quiet?paused='+paused,{method:'POST'});
    const dd=await r.json();
    if(dd.ok){
      toast(dd.paused? 'Quiet hours paused — the box will stay awake through tonight’s window.'
                     : 'Quiet hours re-armed.');
    } else {
      const why = esc(dd.detail||dd.error||String(r.status));
      if(msg) msg.textContent='failed: '+why;
      toast('Quiet-hours toggle failed: '+why, true);
    }
  }catch(e){ if(msg) msg.textContent='error: '+esc(String(e)); toast('Quiet-hours toggle error: '+esc(String(e)), true); }
  finally{ el.disabled=false; setTimeout(refresh, 800); }
}
async function comfyAction(action, unit){
  const msg=document.getElementById('svcmsg');
  document.querySelectorAll('#services button.act').forEach(b=>b.disabled=true);
  const label = unit ? unit.replace('comfyui-','') : 'all';
  if(msg) msg.textContent = (action==='start'?'starting ':'stopping ')+'ComfyUI '+label+'…';
  try{
    const q='actions/comfyui?action='+action+(unit?('&unit='+encodeURIComponent(unit)):'');
    const r=await api(q,{method:'POST'});
    const d=await r.json();
    if(msg) msg.textContent = d.ok ? ('ComfyUI '+label+' '+action+' ok') : ('failed: '+(d.detail||d.error||r.status));
  }catch(e){ if(msg) msg.textContent='error: '+e; }
  finally{ setTimeout(refresh, 1200); }
}
async function comfyFp16(unit, enabled){
  const msg=document.getElementById('svcmsg');
  document.querySelectorAll('#services input[type=checkbox]').forEach(b=>b.disabled=true);
  const label = unit.replace('comfyui-','');
  if(msg) msg.textContent = 'setting ComfyUI '+label+' native fp16 '+(enabled?'on':'off')+'…';
  try{
    const q='actions/comfyui-fp16?unit='+encodeURIComponent(unit)+'&enabled='+(enabled?'true':'false');
    const r=await api(q,{method:'POST'});
    const d=await r.json();
    if(msg) msg.textContent = d.ok
      ? ('ComfyUI '+label+' native fp16 '+(enabled?'on':'off'))
      : ('failed: '+(d.detail||d.error||r.status));
  }catch(e){ if(msg) msg.textContent='error: '+e; }
  finally{ setTimeout(refresh, 900); }
}
function renderRunners(d){
  const sec=document.getElementById('runnerssec');
  const rs=d.runners||[];
  if(!rs.length){ sec.style.display='none'; return; }
  sec.style.display='';
  const busy=rs.filter(r=>r.state==='busy').length;
  document.getElementById('runnersmsg').textContent=busy+' busy / '+rs.length;
  const now=Math.floor(Date.now()/1000);
  const dur=s=>s>=60?Math.floor(s/60)+'m '+(s%60)+'s':s+'s';
  const rows=rs.map(r=>{
    const cls=r.state==='busy'?'busy':(r.state==='idle'?'ok':'bad');
    const job=r.state==='busy'?('<b>'+esc(r.job)+'</b> <span class="sub">'+dur(Math.max(0,now-r.since))+'</span>'):'<span class="sub">—</span>';
    const l=r.last?(esc(r.last.job)+' · '+esc(r.last.result)+' <span class="sub">'+dur(Math.max(0,now-r.last.at))+' ago</span>'):'<span class="sub">—</span>';
    return `<tr><td>${esc(r.name)}</td><td><span class="pill ${cls}">${esc(r.state)}</span></td><td>${job}</td><td>${l}</td><td class="sub">${esc(r.uptime)}</td></tr>`;
  });
  document.getElementById('runners').innerHTML='<table><tr><th>Runner</th><th>State</th><th>Current job</th><th>Last job</th><th>Container</th></tr>'+rows.join('')+'</table>';
}
function renderWorkflows(d){
  const sec=document.getElementById('wfsyncsec');
  const libs=d.workflows||[];
  if(!libs.length){ sec.style.display='none'; return; }
  sec.style.display='';
  const ts=t=>t?esc(String(t).slice(0,19).replace('T',' ')):'—';
  let nErr=0;
  const blocks=libs.map(l=>{
    const tools=l.tools||[];
    const rows=tools.map(t=>{
      let st;
      if(t.status==='ok') st='<span class="pill ok">live</span>';
      else if(t.status==='graph_only') st='<span class="pill idle">JSON only</span>';
      else { nErr++; st='<span class="pill bad">error</span>'+((t.live||t.json)?' <span class="hsub">previous export still live</span>':''); }
      const sk=Object.keys(t.skipped||{});
      const exposed=(t.exposed||[]).map(k=>(t.required||[]).includes(k)?'<b>'+esc(k)+'</b>':esc(k)).join(', ')||'<span class="sub">—</span>';
      let detail='';
      if(t.error) detail+='<div class="sub" style="color:#e06c6c">'+esc(t.error)+'</div>';
      if(t.note) detail+='<div class="hsub">'+esc(t.note)+'</div>';
      if(sk.length) detail+='<div class="hsub">not exposed: '+sk.map(k=>esc(k)+' ('+esc(t.skipped[k])+')').join('; ')+'</div>';
      return `<tr><td><b>${esc(t.id||'?')}</b><br><span class="hsub">${esc(t.source_file||'')}</span></td><td>${st}<br><span class="hsub">${ts(t.exported_at)}</span></td><td class="sub">${exposed}${detail}</td></tr>`;
    });
    const lr=l.last_run||{};
    const libErr=tools.filter(t=>t.status!=='ok'&&t.status!=='graph_only').length;
    const count=tools.length+' tool'+(tools.length===1?'':'s')
      +(libErr?' · <span style="color:#e07f7f">'+libErr+' error'+(libErr>1?'s':'')+'</span>':'');
    const head='<b>'+esc(l.audience)+'</b> <span class="sub">'+count+'</span> <span class="hsub">→ '+esc(l.bridge||l.dir)
      +(lr.at?(' · last check '+ts(lr.at)+(lr.result&&lr.result!=='ok'?' ('+esc(lr.result)+')':'')):' · not exported yet')+'</span>';
    const body=rows.length
      ? '<div class="wfscroll" data-aud="'+esc(l.audience)+'"><table><tr><th>Tool</th><th>State</th><th>Chat can set (<b>bold</b> = required)</th></tr>'+rows.join('')+'</table></div>'
      : '<div class="sub">No tools — save a workflow into <b>mcp/'+esc(l.audience)+'/</b> in ComfyUI.</div>';
    const foot=rows.length?'<div class="hsub" style="margin-top:4px">Every workflow here can also be fetched and run as JSON (list_workflow_json / get_workflow_json / run_workflow_json).</div>':'';
    // Collapsed by default; a library with export errors opens itself until you close it.
    const saved=WF_OPEN[l.audience];
    const open=saved===undefined?libErr>0:saved;
    return '<details class="wflib" data-aud="'+esc(l.audience)+'"'+(open?' open':'')+'><summary>'+head
      +'</summary><div class="wfbody">'+body+foot+'</div></details>';
  });
  document.getElementById('wfsyncmsg').textContent=nErr?(nErr+' export error'+(nErr>1?'s':'')):'';
  const box=document.getElementById('wfsync');
  // The card re-renders every 5 s: keep each list's scroll position across the swap.
  const scroll={};
  box.querySelectorAll('.wfscroll').forEach(e=>{ scroll[e.dataset.aud]=e.scrollTop; });
  box.innerHTML=blocks.join('');
  box.querySelectorAll('.wfscroll').forEach(e=>{ if(scroll[e.dataset.aud]) e.scrollTop=scroll[e.dataset.aud]; });
  if(!box.dataset.wired){
    box.dataset.wired='1';
    box.addEventListener('toggle', ev=>{
      const det=ev.target;
      if(!det.classList||!det.classList.contains('wflib')) return;
      WF_OPEN[det.dataset.aud]=det.open;
      try{ localStorage.setItem(WF_OPEN_KEY, JSON.stringify(WF_OPEN)); }catch(e){}
    }, true);  // 'toggle' doesn't bubble
  }
}
const WF_OPEN_KEY='aiStatusWfOpen';
let WF_OPEN={};
try{ WF_OPEN=JSON.parse(localStorage.getItem(WF_OPEN_KEY)||'{}')||{}; }catch(e){}
function renderScout(secId, msgId, bodyId, sc, board){
  const sec=document.getElementById(secId);
  if(!sec) return;
  if(!sc || sc.error || !sc.latest){ sec.style.display='none'; return; }
  sec.style.display='';
  const l=sc.latest;
  const when=l.created_at ? new Date(l.created_at*1000).toLocaleString() : 'unknown';
  document.getElementById(msgId).textContent =
    sc.open_count>1 ? (sc.open_count+' cards awaiting review') : '';
  document.getElementById(bodyId).innerHTML =
    '<div><b>'+esc(l.title||l.id)+'</b> <span class="hsub">'+esc(String(l.status||'?'))+' · '+esc(when)+'</span></div>'
    +'<div class="sub excerpt" style="margin-top:6px;padding-right:4px">'+(l.excerpt?mdToHtml(l.excerpt):'(no excerpt)')+'</div>'
    +'<div class="hsub" style="margin-top:6px"><a href="http://'+location.hostname+':9119/kanban" target="_blank" style="color:#4b8ce0">View on the Hermes kanban board</a> ('+esc(board)+')</div>';
}
function renderV100Scout(d){ renderScout('v100scoutsec','v100scoutmsg','v100scout',d.v100_scout,'v100-perf-scout'); }
function renderModelScout(d){ renderScout('modelscoutsec','modelscoutmsg','modelscout',d.model_scout,'model-engine-scout'); }
// AI Toolkit (ADR-0052): each job reserves the card picked here while it runs.
function aitkJobs(d){ return (d.gpu_leases||[]).filter(l=>l.owner==='ai-toolkit'); }
function aitkTrainingNote(d){
  return aitkJobs(d).map(l=>` <span class="pill busy" title="the LLM on this card is offline until the job ends">`
    +`training on idx${esc(String(l.gpu))}: ${esc(l.label||'job')}</span>`).join('');
}
function aitkGpuControl(s, d){
  if(!(d.actions && d.actions.aitk_gpu)) return ` <span class="hsub">trains on idx${esc(s.train_gpu)}</span>`;
  const busy = aitkJobs(d).length>0;
  const llms = s.train_gpu_llms||{};
  const opts = (s.train_gpu_choices||[]).map(g=>
    `<option value="${esc(g)}"${g===s.train_gpu?' selected':''}>idx${esc(g)}</option>`).join('');
  const off = (llms[s.train_gpu]||[]).join(', ');
  const tt = busy ? 'a training job is running; change the card when it has finished'
    : 'GPU that new ai-toolkit jobs train on; the LLM named next to it goes offline while a job runs';
  return ` <label class="fp16lbl" title="${tt}">train on <select id="aitkgpu" class="plim" ${busy?'disabled':''}`
    + ` style="width:auto" onchange="aitkGpu(this)">${opts}</select></label>`
    + (off ? `<div class="hsub">jobs pause ${esc(off)}</div>` : '');
}
async function aitkGpu(el){
  el.disabled=true;
  try{
    const r=await api('actions/aitk-gpu?gpu='+encodeURIComponent(el.value),{method:'POST'});
    const d=await r.json();
    toast(d.ok ? d.detail : ('Training GPU not changed: '+(d.detail||d.error||r.status)));
  }catch(e){ toast('error: '+e); }
  finally{ el.blur(); setTimeout(refresh, 300); }
}
async function serviceAction(name, action){
  const msg=document.getElementById('svcmsg');
  const jobs = (name==='AI Toolkit' && action==='stop' && LAST_STATUS) ? aitkJobs(LAST_STATUS) : [];
  if(jobs.length && !confirm('Stopping AI Toolkit kills the running training job ('
      + jobs.map(l=>l.label||'job').join(', ') + '). Its card is released and its LLM warmed back. Stop anyway?')) return;
  document.querySelectorAll('#services button.act').forEach(b=>b.disabled=true);
  if(msg) msg.textContent = (action==='start'?'starting ':'stopping ')+name+'…';
  try{
    const r=await api('actions/service?name='+encodeURIComponent(name)+'&action='+action,{method:'POST'});
    const d=await r.json();
    if(msg) msg.textContent = d.ok ? (name+' '+action+' ok') : ('failed: '+(d.detail||d.error||r.status));
    if(d.ok && action==='start') toast(name+' starting — first launch can take a while if it downloads deps.');
  }catch(e){ if(msg) msg.textContent='error: '+e; }
  finally{ setTimeout(refresh, action==='start'?2500:1200); }
}
// --- Customizable layout: per-section width (normal/wide/full) + drag-to-reorder,
// persisted in localStorage (client-only; never sent to the server). Order/width
// apply once at load — refresh() only repopulates each section's inner content,
// it never touches <main>'s children, so this survives every 5s poll untouched.
const LAYOUT_KEY = 'statusLayout.v1';
function loadLayout(){
  try{ return JSON.parse(localStorage.getItem(LAYOUT_KEY)||'{}'); }catch(e){ return {}; }
}
function currentLayout(){
  const main=document.querySelector('main');
  const order=[...main.children].filter(s=>s.id).map(s=>s.id);
  const widths={};
  main.querySelectorAll('section[id]').forEach(s=>{ widths[s.id]=s.dataset.w||'normal'; });
  return {order, widths};
}
function persistLayout(){
  try{ localStorage.setItem(LAYOUT_KEY, JSON.stringify(currentLayout())); }catch(e){}
}
function applyLayout(){
  const layout=loadLayout();
  const main=document.querySelector('main');
  if(layout.order && layout.order.length){
    const bySec=new Map([...main.children].filter(s=>s.id).map(s=>[s.id,s]));
    layout.order.forEach(id=>{ const el=bySec.get(id); if(el){ main.appendChild(el); bySec.delete(id); } });
    // Sections not in a saved (older) layout — e.g. newly added cards — keep
    // their original relative order, appended after the restored ones.
    bySec.forEach(el=>main.appendChild(el));
  }
  if(layout.widths){
    Object.entries(layout.widths).forEach(([id,w])=>{
      const el=document.getElementById(id);
      if(el){ el.classList.remove('w-normal','w-wide','w-full'); el.classList.add('w-'+w); el.dataset.w=w; }
    });
  }
}
function cycleWidth(id){
  const el=document.getElementById(id);
  if(!el) return;
  const steps=['normal','wide','full'];
  const next=steps[(steps.indexOf(el.dataset.w||'normal')+1)%steps.length];
  el.classList.remove('w-normal','w-wide','w-full');
  el.classList.add('w-'+next);
  el.dataset.w=next;
  persistLayout();
}
function resetLayout(){
  try{ localStorage.removeItem(LAYOUT_KEY); }catch(e){}
  location.reload();
}
// Pointer Events instead of native HTML5 drag-and-drop: the native DnD API
// needs dataTransfer wiring and behaves inconsistently with nested interactive
// controls (selects/buttons) and scrollable (overflow-x:auto) cards across
// browsers. Pointer events give full manual control and work the same for
// mouse/touch/pen everywhere.
let _dragSec=null, _dragPointerId=null;
function _sectionAtPoint(main, x, y){
  const secs=[...main.querySelectorAll(':scope > section')].filter(s=>s!==_dragSec);
  for(const s of secs){
    const r=s.getBoundingClientRect();
    if(x>=r.left && x<=r.right && y>=r.top && y<=r.bottom) return s;
  }
  // Pointer is over a gap (grid gutter) — fall back to nearest card center.
  let best=null, bestDist=Infinity;
  for(const s of secs){
    const r=s.getBoundingClientRect();
    const d=Math.hypot(x-(r.left+r.width/2), y-(r.top+r.height/2));
    if(d<bestDist){ bestDist=d; best=s; }
  }
  return best;
}
function initDragReorder(){
  const main=document.querySelector('main');
  function onMove(e){
    if(!_dragSec) return;
    const target=_sectionAtPoint(main, e.clientX, e.clientY);
    if(!target) return;
    const r=target.getBoundingClientRect();
    const before = e.clientY < r.top + r.height/2;
    const ref = before ? target : target.nextElementSibling;
    if(ref!==_dragSec) main.insertBefore(_dragSec, ref);
  }
  function onUp(){
    if(!_dragSec) return;
    _dragSec.classList.remove('dragging');
    window.removeEventListener('pointermove', onMove);
    window.removeEventListener('pointerup', onUp);
    window.removeEventListener('pointercancel', onUp);
    _dragSec=null; _dragPointerId=null;
    persistLayout();
  }
  main.querySelectorAll(':scope > section').forEach(sec=>{
    const handle=sec.querySelector(':scope > h2 .drag-handle');
    if(!handle) return;
    handle.addEventListener('pointerdown', e=>{
      e.preventDefault();
      _dragSec=sec; _dragPointerId=e.pointerId;
      sec.classList.add('dragging');
      window.addEventListener('pointermove', onMove);
      window.addEventListener('pointerup', onUp);
      window.addEventListener('pointercancel', onUp);
    });
  });
}
applyLayout();
initDragReorder();
refresh(); setInterval(refresh, 5000);
refreshHistory(); setInterval(refreshHistory, 15000);
</script>
</body></html>
"""


_LOGIN_HTML = """<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>AI Server Status — sign in</title>
<style>
  :root { color-scheme: dark; }
  body { font-family: system-ui, sans-serif; margin:0; background:#0f1115; color:#e6e6e6;
    display:flex; min-height:100vh; align-items:center; justify-content:center; }
  form { background:#151922; border:1px solid #232a36; border-radius:10px; padding:22px 24px; width:300px; }
  h1 { font-size:18px; margin:0 0 14px; }
  input { width:100%; box-sizing:border-box; background:#0f1115; color:#e6e6e6;
    border:1px solid #2c3a4f; border-radius:6px; padding:8px 10px; font-size:14px; }
  button { margin-top:12px; width:100%; background:#1c2635; color:#cdd6e4; border:1px solid #2c3a4f;
    border-radius:6px; padding:8px; font-size:14px; cursor:pointer; font-family:inherit; }
  button:hover { background:#243247; }
  .msg { color:#e07f7f; font-size:13px; margin-top:10px; white-space:pre-wrap; }
</style></head><body>
<form method="post" action="login">
  <h1>AI Server Status</h1>
  <input type="password" name="password" autocomplete="current-password"
    placeholder="Dashboard password" autofocus required>
  <button type="submit">Sign in</button>
  <div class="msg">__MSG__</div>
</form></body></html>
"""

# The exact command that writes the file this process reads (STATUS_AUTH_FILE may
# come from server-status.env, which the CLI doesn't load on its own).
_SET_PASSWORD_CMD = (
    ("" if STATUS_AUTH_FILE == _DEFAULT_AUTH_FILE else f"STATUS_AUTH_FILE={STATUS_AUTH_FILE} ")
    + "python3 /srv/ai/scripts/server-status-service.py --set-password"
)
_NO_PASSWORD_MSG = (
    "No dashboard password is set. On the server, as the service user, run:\n"
    + _SET_PASSWORD_CMD
)
_SESSION_COOKIE = "ai_status_sid"
_PBKDF2_ITERS = 600_000
_MAX_SESSIONS = 64
_MAX_BODY = 8192

_auth_lock = threading.Lock()
_auth_cache: dict = {"key": None, "rec": None}
_sessions: dict[str, dict] = {}
_sessions_lock = threading.Lock()
_login_fails: dict[str, deque] = {}
_login_lock = threading.Lock()
_login_check_lock = threading.Lock()


def _hash_password(pw: str) -> dict:
    salt = secrets.token_bytes(16)
    dk = hashlib.pbkdf2_hmac("sha256", pw.encode("utf-8"), salt, _PBKDF2_ITERS)
    return {
        "algo": "pbkdf2_sha256",
        "iterations": _PBKDF2_ITERS,
        "salt": base64.b64encode(salt).decode(),
        "hash": base64.b64encode(dk).decode(),
    }


def _load_auth() -> dict | None:
    """The stored password record, or None if unset/unreadable (fail closed).
    Cached on (mtime, size, inode) so a password change is picked up live."""
    try:
        st = os.stat(STATUS_AUTH_FILE)
    except OSError:
        return None
    key = (st.st_mtime_ns, st.st_size, st.st_ino)
    with _auth_lock:
        if _auth_cache["key"] == key:
            return _auth_cache["rec"]
    try:
        with open(STATUS_AUTH_FILE, encoding="utf-8") as f:
            rec = json.load(f)
        if rec.get("algo") != "pbkdf2_sha256" or int(rec["iterations"]) < 100_000:
            raise ValueError("unsupported hash record")
        rec["_salt"] = base64.b64decode(rec["salt"])
        rec["_dk"] = base64.b64decode(rec["hash"])
    except Exception as exc:  # noqa: BLE001 - any bad file => locked
        print(f"[auth] cannot use {STATUS_AUTH_FILE}: {exc} — sign-in disabled", flush=True)
        rec = None
    with _auth_lock:
        _auth_cache.update(key=key, rec=rec)
    return rec


def _check_password(pw: str) -> dict | None:
    """Return the auth record when pw matches it, else None."""
    rec = _load_auth()
    if rec is None or not pw:
        return None
    dk = hashlib.pbkdf2_hmac(
        "sha256", pw.encode("utf-8"), rec["_salt"], int(rec["iterations"])
    )
    return rec if hmac.compare_digest(dk, rec["_dk"]) else None


def _new_session(gen: str) -> str:
    sid = secrets.token_urlsafe(32)
    now = time.time()
    with _sessions_lock:
        if len(_sessions) >= _MAX_SESSIONS:
            del _sessions[min(_sessions, key=lambda k: _sessions[k]["last"])]
        _sessions[sid] = {
            "csrf": secrets.token_urlsafe(32), "created": now, "last": now, "gen": gen,
        }
    return sid


def _get_session(sid: str | None) -> dict | None:
    """Validate + touch a session. Sessions minted under an older password (gen)
    or past the idle/max lifetime are dropped."""
    if not sid:
        return None
    rec = _load_auth()
    now = time.time()
    with _sessions_lock:
        s = _sessions.get(sid)
        if s is None:
            return None
        if (
            rec is None
            or s["gen"] != rec["hash"]
            or now - s["last"] > STATUS_SESSION_IDLE_SECS
            or now - s["created"] > STATUS_SESSION_MAX_SECS
        ):
            del _sessions[sid]
            return None
        s["last"] = now
        return dict(s, sid=sid)


def _drop_session(sid: str | None) -> None:
    with _sessions_lock:
        _sessions.pop(sid or "", None)


def _login_blocked(ip: str) -> bool:
    now = time.time()
    with _login_lock:
        for k in list(_login_fails):
            dq = _login_fails[k]
            while dq and now - dq[0] > STATUS_LOGIN_WINDOW_SECS:
                dq.popleft()
            if not dq:
                del _login_fails[k]
        return len(_login_fails.get(ip, ())) >= STATUS_LOGIN_MAX_FAILS


def _login_failed(ip: str) -> None:
    with _login_lock:
        _login_fails.setdefault(ip, deque()).append(time.time())


def _login_succeeded(ip: str) -> None:
    with _login_lock:
        _login_fails.pop(ip, None)


def _cli_set_password() -> int:
    """`--set-password`: prompt for the dashboard password and store its hash."""
    if os.geteuid() == 0:
        print("Run this as the service user (brad), not root — the service must be "
              "able to read the file it writes.", file=sys.stderr)
        return 1
    pw = getpass.getpass("New dashboard password: ")
    if len(pw) < 8:
        print("Too short — use at least 8 characters (a passphrase is best).",
              file=sys.stderr)
        return 1
    if getpass.getpass("Repeat it: ") != pw:
        print("The two entries differ — nothing changed.", file=sys.stderr)
        return 1
    rec = _hash_password(pw)
    rec["set_at"] = dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")
    os.makedirs(os.path.dirname(STATUS_AUTH_FILE), exist_ok=True)
    tmp = f"{STATUS_AUTH_FILE}.tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(rec, f)
        f.write("\n")
    os.chmod(tmp, 0o600)
    os.replace(tmp, STATUS_AUTH_FILE)
    print(f"Saved {STATUS_AUTH_FILE} (mode 0600). A running service picks it up "
          "immediately and signs out existing dashboard sessions.")
    return 0


class Handler(BaseHTTPRequestHandler):
    def _security_headers(self):
        # No CORS headers at all: other origins can't read responses, and a
        # cross-origin request carrying X-CSRF-Token needs a preflight (OPTIONS),
        # which this server doesn't implement, so the browser never sends it.
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Content-Security-Policy", "frame-ancestors 'none'")
        self.send_header("Referrer-Policy", "same-origin")
        self.send_header("Cross-Origin-Resource-Policy", "same-origin")

    def _send(self, code: int, body: bytes, ctype: str, headers=()):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self._security_headers()
        for k, v in headers:
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def _send_json(self, code: int, obj: dict, headers=()):
        self._send(code, json.dumps(obj).encode("utf-8"), "application/json", headers)

    def _redirect(self, location: str, headers=()):
        self.send_response(303)
        self.send_header("Location", location)
        self.send_header("Content-Length", "0")
        self._security_headers()
        for k, v in headers:
            self.send_header(k, v)
        self.end_headers()

    def _send_login(self, code: int = 200, msg: str = ""):
        if not msg and _load_auth() is None:
            msg = _NO_PASSWORD_MSG
        safe = msg.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
        self._send(code, _LOGIN_HTML.replace("__MSG__", safe).encode("utf-8"),
                   "text/html; charset=utf-8")

    def _client_ip(self) -> str:
        ip = self.client_address[0]
        try:
            a = ipaddress.ip_address(ip)
            if isinstance(a, ipaddress.IPv6Address) and a.ipv4_mapped:
                return str(a.ipv4_mapped)
            return str(a)
        except ValueError:
            return ip

    def _trusted_reader(self) -> bool:
        try:
            a = ipaddress.ip_address(self._client_ip())
        except ValueError:
            return False
        return any(a in n for n in STATUS_TRUSTED_READ_NETS)

    def _session(self) -> dict | None:
        # Parse by hand: other apps on this host share the cookie jar (cookies
        # ignore ports) and SimpleCookie gives up on the first odd cookie. Try every
        # ai_status_sid value: a page on another port can plant a decoy with a longer
        # Path, which browsers send first, to lock the real session out.
        for part in (self.headers.get("Cookie") or "").split(";"):
            k, _, v = part.strip().partition("=")
            if k == _SESSION_COOKIE:
                sess = _get_session(v.strip())
                if sess:
                    return sess
        return None

    def _same_origin(self) -> bool:
        """Browsers send Origin + Sec-Fetch-Site on every POST; when present they must
        name this exact origin. Other ports on this host are other origins but the
        SAME site (SameSite cookies flow to them), so SameSite alone isn't enough."""
        sfs = (self.headers.get("Sec-Fetch-Site") or "").lower()
        if sfs and sfs not in ("same-origin", "none"):
            return False
        origin = self.headers.get("Origin")
        if origin is None:
            return True  # non-browser client; still needs the session + CSRF token
        host = self.headers.get("Host") or ""
        allowed = {f"http://{host}", f"https://{host}"} | STATUS_EXTRA_ORIGINS
        return origin.rstrip("/") in allowed

    def _read_body(self) -> bytes | None:
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            return None
        if length < 0 or length > _MAX_BODY:
            return None
        return self.rfile.read(length) if length else b""

    def _handle_login(self, raw: bytes):
        ip = self._client_ip()
        if not self._same_origin():
            print(f"[auth] cross-site sign-in blocked from {ip}", flush=True)
            return self._send_login(403, "Cross-site sign-in blocked.")
        if _load_auth() is None:
            return self._send_login(503, _NO_PASSWORD_MSG)
        form = urllib.parse.parse_qs(raw.decode("utf-8", "replace"))
        pw = (form.get("password") or [""])[0]
        # One check at a time, so a burst of parallel guesses can't all slip past
        # the lockout before the first failure is recorded (and hashing stays on
        # one core). The failure delay happens outside the lock.
        with _login_check_lock:
            blocked = _login_blocked(ip)
            rec = None if blocked else _check_password(pw)
            if rec is None and not blocked:
                _login_failed(ip)
        if blocked:
            return self._send_login(
                429, "Too many failed attempts — try again in a few minutes.")
        if rec is None:
            print(f"[auth] sign-in FAILED from {ip}", flush=True)
            time.sleep(1.0)
            return self._send_login(401, "Wrong password.")
        _login_succeeded(ip)
        sid = _new_session(rec["hash"])
        print(f"[auth] signed in from {ip}", flush=True)
        # Browser-session cookie (no Max-Age); the server enforces the lifetimes.
        self._redirect("./", headers=[(
            "Set-Cookie", f"{_SESSION_COOKIE}={sid}; Path=/; HttpOnly; SameSite=Strict",
        )])

    def do_GET(self):  # noqa: N802
        path = self.path.split("?", 1)[0]
        if path == "/healthz":
            return self._send(200, b"ok", "text/plain")
        if path == "/login":
            if self._session():
                return self._redirect("./")
            return self._send_login()
        if path == "/":
            sess = self._session()
            if not sess:
                return self._redirect("login")
            html = (_HTML.replace("__BENCH_DOC_URL__", BENCH_DOC_URL)
                    .replace("__CSRF_TOKEN__", sess["csrf"]))
            return self._send(200, html.encode("utf-8"), "text/html; charset=utf-8")
        if path not in ("/status.json", "/status", "/history.json", "/history",
                        "/parallel-sweep.png", "/bench-chart.png"):
            return self._send(404, b"not found", "text/plain")
        if not (self._session() or self._trusted_reader()):
            return self._send_json(401, {"ok": False, "error": "login required"})
        if path in ("/status.json", "/status"):
            body = json.dumps(cached_status()).encode("utf-8")
            self._send(200, body, "application/json")
        elif path in ("/history.json", "/history"):
            body = json.dumps(build_history()).encode("utf-8")
            self._send(200, body, "application/json")
        else:
            try:
                with open(BENCH_CHART, "rb") as f:
                    self._send(200, f.read(), "image/png")
            except OSError:
                self._send(404, b"chart not found", "text/plain")

    def do_POST(self):  # noqa: N802
        path = self.path.split("?", 1)[0]
        raw = self._read_body()
        if raw is None:
            self.close_connection = True
            return self._send_json(413, {"ok": False, "error": "bad or oversized body"})
        if path == "/login":
            return self._handle_login(raw)
        # Everything else changes state: signed-in session + same origin + the
        # session's CSRF token in a custom header, for every source address.
        sess = self._session()
        if not sess:
            return self._send_json(401, {"ok": False, "error": "login required"})
        if not self._same_origin():
            print(f"[auth] cross-site POST {path} blocked from {self._client_ip()}",
                  flush=True)
            return self._send_json(403, {"ok": False, "error": "cross-site request blocked"})
        token = self.headers.get("X-CSRF-Token") or ""
        if not hmac.compare_digest(token.encode("utf-8"), sess["csrf"].encode("utf-8")):
            return self._send_json(403, {"ok": False, "error": "bad or missing CSRF token"})
        if path == "/logout":
            _drop_session(sess["sid"])
            return self._send_json(200, {"ok": True}, headers=[(
                "Set-Cookie",
                f"{_SESSION_COOKIE}=; Path=/; Max-Age=0; HttpOnly; SameSite=Strict",
            )])
        if path == "/actions/comfyui":
            if not STATUS_ACTIONS_ENABLED or not QUIET_COMFYUI_UNITS:
                self._send(403, json.dumps(
                    {"ok": False, "error": "comfyui actions disabled"}
                ).encode("utf-8"), "application/json")
                return
            qs = urllib.parse.parse_qs(
                self.path.split("?", 1)[1] if "?" in self.path else "")
            action = (qs.get("action", ["start"])[0]).lower()
            # Only start/stop are covered by the scoped sudoers rule
            # (/etc/sudoers.d/server-status-comfyui); restart would block on a
            # password prompt, so reject anything else.
            if action not in ("start", "stop"):
                self._send(400, json.dumps(
                    {"ok": False, "error": f"bad action {action!r}"}
                ).encode("utf-8"), "application/json")
                return
            # Optional `unit` selects a single ComfyUI instance (comfyui-open /
            # comfyui-secure) so open and secure can be controlled independently.
            # Must be one of the configured units (also what the sudoers rule allows).
            # Omitted -> act on all units together (back-compat).
            unit = (qs.get("unit", [""])[0]).strip()
            if unit:
                if unit not in QUIET_COMFYUI_UNITS:
                    self._send(400, json.dumps(
                        {"ok": False, "error": f"unknown ComfyUI unit {unit!r}"}
                    ).encode("utf-8"), "application/json")
                    return
                units = [unit]
                ok, detail = _systemctl_units(units, action)
            else:
                units = QUIET_COMFYUI_UNITS
                ok, detail = _comfyui_ctl(action)
            _cache["at"] = 0.0  # force the next status poll to re-probe
            body = json.dumps({
                "ok": ok, "action": action,
                "units": units, "detail": detail[:500],
            }).encode("utf-8")
            self._send(200 if ok else 500, body, "application/json")
        elif path == "/actions/comfyui-fp16":
            # Toggle a single ComfyUI instance's --fp16-unet flag. Only allowed
            # while the instance is stopped (_set_comfyui_fp16 enforces this), so
            # the checkbox always reflects the running state. Off by default and
            # auto-cleared on boot (tmpfs) and at quiet-hours end.
            if not STATUS_ACTIONS_ENABLED or not QUIET_COMFYUI_UNITS:
                self._send(403, json.dumps(
                    {"ok": False, "error": "comfyui actions disabled"}
                ).encode("utf-8"), "application/json")
                return
            qs = urllib.parse.parse_qs(
                self.path.split("?", 1)[1] if "?" in self.path else "")
            unit = (qs.get("unit", [""])[0]).strip()
            enabled = (qs.get("enabled", ["false"])[0]).lower() in (
                "1", "true", "yes", "on")
            ok, detail = _set_comfyui_fp16(unit, enabled)
            _cache["at"] = 0.0  # force the next status poll to reflect the change
            body = json.dumps({
                "ok": ok, "unit": unit, "enabled": enabled, "detail": detail[:500],
            }).encode("utf-8")
            self._send(200 if ok else 400, body, "application/json")
        elif path == "/actions/service":
            # Start/stop a managed service (AI Toolkit, Fooocus, SwarmUI, InvokeAI).
            # Each unit has its own line in the server-status sudoers file.
            if not STATUS_ACTIONS_ENABLED or not MANAGED_SERVICES:
                self._send(403, json.dumps(
                    {"ok": False, "error": "service actions disabled"}
                ).encode("utf-8"), "application/json")
                return
            qs = urllib.parse.parse_qs(
                self.path.split("?", 1)[1] if "?" in self.path else "")
            name = qs.get("name", [""])[0]
            action = (qs.get("action", ["start"])[0]).lower()
            unit = MANAGED_UNIT_BY_NAME.get(name)
            if unit is None:
                self._send(400, json.dumps(
                    {"ok": False, "error": f"unknown service {name!r}"}
                ).encode("utf-8"), "application/json")
                return
            if action not in ("start", "stop"):
                self._send(400, json.dumps(
                    {"ok": False, "error": f"bad action {action!r}"}
                ).encode("utf-8"), "application/json")
                return
            ok, detail = _service_ctl(unit, action)
            _cache["at"] = 0.0  # force the next status poll to re-probe
            body = json.dumps({
                "ok": ok, "name": name, "action": action,
                "unit": unit, "detail": detail[:500],
            }).encode("utf-8")
            self._send(200 if ok else 500, body, "application/json")
        elif path == "/actions/aitk-gpu":
            if not STATUS_ACTIONS_ENABLED:
                self._send(403, json.dumps(
                    {"ok": False, "error": "actions disabled"}).encode("utf-8"), "application/json")
                return
            qs = urllib.parse.parse_qs(
                self.path.split("?", 1)[1] if "?" in self.path else "")
            code, detail = set_aitk_gpu(qs.get("gpu", [""])[0].strip())
            _cache["at"] = 0.0
            self._send(code, json.dumps({"ok": code == 200, "detail": detail}).encode("utf-8"),
                       "application/json")
        elif path == "/actions/quiet":
            if not STATUS_ACTIONS_ENABLED or not QUIET_HOURS_ENABLED:
                self._send(403, json.dumps(
                    {"ok": False, "error": "quiet-hours actions disabled"}
                ).encode("utf-8"), "application/json")
                return
            qs = urllib.parse.parse_qs(
                self.path.split("?", 1)[1] if "?" in self.path else "")
            # `paused=true` pauses (disables) quiet hours; `paused=false` resumes it.
            paused = (qs.get("paused", ["true"])[0]).lower() in ("1", "true", "yes")
            ok, detail = _set_quiet_paused(paused)
            _cache["at"] = 0.0  # force the next status poll to reflect the change
            body = json.dumps({
                "ok": ok, "paused": _QUIET_PAUSED.is_set(), "detail": detail[:500],
            }).encode("utf-8")
            self._send(200 if ok else 500, body, "application/json")
        elif path == "/actions/mode":
            if not STATUS_ACTIONS_ENABLED:
                self._send(403, json.dumps(
                    {"ok": False, "error": "actions disabled"}).encode("utf-8"), "application/json")
                return
            qs = urllib.parse.parse_qs(
                self.path.split("?", 1)[1] if "?" in self.path else "")
            code, detail = start_mode_switch(qs.get("name", [""])[0])
            _cache["at"] = 0.0
            self._send(code, json.dumps(
                {"ok": code == 202, "detail": detail}).encode("utf-8"), "application/json")
        elif path == "/actions/card":
            if not STATUS_ACTIONS_ENABLED:
                self._send(403, json.dumps(
                    {"ok": False, "error": "actions disabled"}).encode("utf-8"), "application/json")
                return
            qs = urllib.parse.parse_qs(
                self.path.split("?", 1)[1] if "?" in self.path else "")
            code, detail = start_card_change(qs.get("gpu", [""])[0], qs.get("model", [""])[0])
            _cache["at"] = 0.0
            self._send(code, json.dumps(
                {"ok": code == 202, "detail": detail}).encode("utf-8"), "application/json")
        elif path == "/actions/gpu-power":
            if not GPU_POWER_ACTIONS_ENABLED:
                self._send(403, json.dumps(
                    {"ok": False, "error": "gpu power actions disabled"}
                ).encode("utf-8"), "application/json")
                return
            qs = urllib.parse.parse_qs(
                self.path.split("?", 1)[1] if "?" in self.path else "")
            try:
                index = int(qs.get("index", [""])[0])
                watts = int(qs.get("watts", [""])[0])
            except (ValueError, IndexError):
                self._send(400, json.dumps(
                    {"ok": False, "error": "index and watts must be integers"}
                ).encode("utf-8"), "application/json")
                return
            ok, detail = _set_gpu_power_limit(index, watts)
            _cache["at"] = 0.0  # force the next status poll to re-probe the limit
            body = json.dumps({
                "ok": ok, "index": index, "watts": watts, "detail": detail[:500],
            }).encode("utf-8")
            self._send(200 if ok else 500, body, "application/json")
        else:
            self._send(404, b"not found", "text/plain")

    def log_message(self, *args):  # silence per-request stderr logging
        pass


def main():
    threading.Thread(target=_activity_loop, daemon=True).start()
    if HISTORY_ENABLED:
        threading.Thread(target=_history_loop, daemon=True).start()
    else:
        print("[history] HISTORY_ENABLED=false — time-series disabled")
    if OWUI_API_KEY:
        threading.Thread(target=_banner_loop, daemon=True).start()
    else:
        print("[banner] OWUI_API_KEY not set — OWUI banner push disabled")
    if gpu_lease is not None:
        threading.Thread(target=_lease_sweeper_loop, daemon=True).start()
    if SMALL_KEEPER_ENABLED:
        threading.Thread(target=_fast_keeper_loop, daemon=True).start()
    else:
        print("[keeper] SMALL_KEEPER_ENABLED=false — small keeper disabled")
    if QUIET_HOURS_ENABLED:
        threading.Thread(target=_quiet_hours_loop, daemon=True).start()
    else:
        print("[quiet] QUIET_HOURS_ENABLED=false — deep-idle window disabled")
    server = ThreadingHTTPServer((HOST, PORT), Handler)
    print(f"ai-server status service listening on http://{HOST}:{PORT}")
    if _load_auth() is None:
        print(f"[auth] no dashboard password in {STATUS_AUTH_FILE} — the dashboard is "
              f"locked; run: {_SET_PASSWORD_CMD}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    # Under systemd stdout is a pipe, so Python block-buffers it: log lines reached
    # the journal hours late, stamped with the flush time. Flush per line instead.
    sys.stdout.reconfigure(line_buffering=True)
    if "--set-password" in sys.argv[1:]:
        sys.exit(_cli_set_password())
    main()
