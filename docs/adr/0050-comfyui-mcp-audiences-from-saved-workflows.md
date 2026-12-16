# ADR-0050: ComfyUI MCP tools per audience, exported from saved workflows

- **Status:** Accepted
- **Date:** 2026-12-14
- **Deciders:** @bradrlaw (+ Copilot CLI)

## Context
- Both ComfyUI MCP bridges (`comfyui-mcp` → open `:8188`, `comfyui-mcp-secure` → secure `:8189`,
  ADR-0012/ADR-0026) served one shared library, `config/comfyui-mcp/workflows/`. Every tool was
  visible to anyone who could use either Open WebUI connection.
- A tool was an API-format copy of a ComfyUI workflow. Getting one meant rendering once and importing
  the API graph embedded in the render (`comfyui_workflow_import.py`, or the status page's Sync
  panel). The copy then drifted from the workflow saved in ComfyUI, and the render and the saved
  workflow could disagree. This happened with `qwen_image_edit_2509`: the edited workflow had never
  been rendered, so Sync picked up an older render.
- The household will use Open WebUI too. Some of the owner's workflows (e.g. the Qwen edit with NSFW
  LoRAs) must not be offered to family members.
- Open WebUI 0.11 enforces access **per tool-server connection** (`config.access_grants`; empty =
  admin-only). It can forward user identity to a tool server, but it fetches one tool list per
  connection, so a single connection cannot show different tools to different users.
- A spike showed that ComfyUI's own frontend can do the UI→API conversion without a render. Load a
  saved workflow in headless Chromium, call `app.loadGraphData()` and then `app.graphToPrompt()`.
  That is exactly what the Queue button sends: sub-graphs are flattened, bypassed and muted nodes
  dropped, promoted widget values applied. It takes about 5 s for two workflows. Chromium/Playwright
  was already on the host for browser-fetch (ADR-0034).

## Decision
- **Two audiences, one per bridge, keyed by a ComfyUI Workflows-tab folder:**

  | Folder in ComfyUI | Bridge / OWUI connection | Library (generated) | Who sees it |
  |---|---|---|---|
  | `mcp/family/` | `comfyui-mcp` `:9000` → open `:8188` / `comfyui` | `/srv/ai/var/comfyui-mcp/family` | "Family" group + admins |
  | `mcp/owner/` | `comfyui-mcp-secure` `:9001` → secure `:8189` / `comfyui-secure` | `/srv/ai/var/comfyui-mcp/owner` | admins only |

  The `comfyui` connection's `access_grants` gives the OWUI group **Family** read access.
  `comfyui-secure` keeps empty grants, which means admin-only.
- **Start empty.** Only workflows saved into those folders become tools. The old shared library
  (`config/comfyui-mcp/workflows/`, incl. the frozen tracked snapshot) is no longer served.
- **Exporter** `scripts/comfyui_workflow_export.py` (Playwright venv):
  - It loads each saved workflow into the bridge's own ComfyUI frontend (with the login token for
    `:8189`) and takes the API graph from `graphToPrompt()`. Only GET requests are allowed from that
    page, so it never writes settings or workflows back.
  - It refuses a workflow that uses node types not installed on that instance or that has no output
    node. Otherwise it feeds the graph to the existing `import_workflow` engine (knob detection,
    `@tag` titles, captured UI defaults).
  - Tool id = the file stem, normalized like the bridge does (`Wan22-I2V Remix.json` →
    `wan22_i2v_remix`). The tool description comes from a Note / Markdown Note titled "MCP…" or
    "…description…".
  - A workflow with neither a `prompt` nor an `input_image` knob gets no dedicated tool, with a hint
    to add `@prompt`. Since ADR-0051 it is still served as JSON ("graph_only").
  - A failed re-export leaves the last good export live. The error goes to
    `<library>/.export-state`, which the status page reads.
  - Exports whose saved workflow is gone are deleted. Only files carrying the exporter's
    `exported_from` marker are ever deleted.
- **Watcher in the launcher** (`COMFY_MCP_EXPORT_SOURCE`):
  - It polls the folder every 15 s and exports once a change has been quiet for one interval.
    Failed workflows are retried every 10 min; while ComfyUI is down it retries every 60 s.
  - Value-only edits hot-reload, because the vendored manager re-reads a workflow by mtime.
  - A change to the registered tool set (file stems, `PARAM_*` sets, descriptions) makes the bridge
    exit with **75**, once no render of its own is in flight. The units set
    `SuccessExitStatus=75` / `RestartForceExitStatus=75`, so systemd restarts it without sudo and
    without a failed state, and `ExecStartPost` bounces mcpo.
  - Open WebUI here has no Redis, so it re-fetches tool-server specs on use, and new tools appear
    without restarting it.
- The launcher puts a workflow's own description in front of the generic vendored tool description.
- Multi-image workflows: the title tags `@input_image_2` / `@input_image_3` add optional extra
  image inputs. Several Load Image nodes are never auto-bound to one `input_image`. An optional
  image that ends up empty has its loader node and links removed before submission.
- The status page's render-based **Sync** panel and `POST /actions/sync-workflow` are replaced by a
  read-only **ComfyUI MCP tools** panel, which lists each audience's tools, knobs, export time and
  errors. `comfyui_workflow_import.py` stays as the engine and a manual CLI.

## Consequences
- Positive:
  - The owner curates tools in ComfyUI itself: save into a folder to add a tool, edit and save to
    update it, delete it to remove it. There is no render and no sync step.
  - Family members get only the family set. The owner's set lives on the login-gated instance
    behind the mcpo-only bridge (ADR-0026).
  - Tools exactly match the saved workflow, including sub-graph promoted widgets, which the old
    render-import only matched if a render existed.
- Negative / trade-offs:
  - Visibility depends on the OWUI connection grant. The open bridge `:9000` and open ComfyUI
    `:8188` remain auth-less on the LAN, as before. Open and secure ComfyUI share one user
    directory, so the open UI can also browse `mcp/owner` workflows, as it always could for every
    saved workflow. The family boundary is about what chat offers, not a security boundary against
    someone on the LAN.
  - Admins see both connections (the owner's chats list family + owner tools).
  - A tool-set change briefly restarts that bridge and mcpo (a few seconds; other mcpo tools blip
    too).
  - Exporting needs the target ComfyUI up. During quiet hours changes wait until it is back.
  - A Chromium launch per change (about 5 s, about 300 MB, transient).
  - Knobs the importer can't find (e.g. a prompt behind switch/concat nodes, or several Load Image
    nodes) need an `@prompt` / `@input_image` title tag in the saved workflow. The status page
    shows what was skipped and why.
- Follow-ups / things to watch:
  - A ComfyUI frontend upgrade could rename `window.app` / `graphToPrompt`. The exporter would then
    report "headless ComfyUI frontend failed" for every workflow and keep the previous exports.
  - Identity forwarding (`ENABLE_FORWARD_USER_INFO_HEADERS` + mcpo `client_header_forwarding`) is
    not used. Add it only if per-user audit or enforcement inside a bridge is needed.
  - Other tool servers (time, fetch, browser-fetch, …) are still admin-only. Grant them to Family
    separately if wanted.

- 2026-12-15: ADR-0051 adds generic `list_workflow_json` / `get_workflow_json` /
  `run_workflow_json` tools on both bridges for workflows with many or unusual inputs.

## Alternatives considered
- **One bridge, filter per user via forwarded identity headers.** OWUI lists one spec per
  connection, so tools can't be hidden per user. Calls could only be rejected after the model
  picked them. Rejected.
- **Keep render-based import + Sync.** It needs a render of the exact saved version and drifted
  silently. Rejected.
- **Pure-Python UI→API converter from `/object_info`.** It is fragile with sub-graphs, widget
  order, `control_after_generate`, frontend-only nodes and promoted widgets, and it would chase
  every frontend change. Rejected in favour of the frontend's own converter.
- **Migrate the existing 8 tools into the audiences.** The owner chose to start empty.
