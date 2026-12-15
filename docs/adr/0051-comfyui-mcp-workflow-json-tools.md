# ADR-0051: Generic workflow-JSON tools on the ComfyUI MCP bridges

- **Status:** Accepted
- **Date:** 2026-12-15
- **Deciders:** @bradrlaw (+ Copilot CLI)

## Context
- ADR-0050 turns each workflow saved in `mcp/family` / `mcp/owner` into one MCP tool with a fixed
  set of knobs (`prompt`, `input_image`, `@input_image_2/3`, `steps`, ...). Each new kind of input
  needs importer work: a new tag, a new knob, launcher patches.
- Real workflows outgrow that quickly. Qwen-Image 2.1 edit takes up to **10** reference images. Video
  and audio workflows take several clips. The importer skipped that workflow's images ("10 image
  loaders") and exposed only `prompt`.
- The vendored bridge's generic tools don't cover it either. `run_workflow` only fills existing
  `PARAM_*` placeholders. `run_custom_workflow` runs a raw graph but has no file uploads, no output
  list, and none of our launcher fixes.
- Models in Open WebUI handle JSON well. A model can read an API graph, find the loader and prompt
  nodes by `class_type` / title, and send back the few values it wants changed.

## Decision
- Both bridges get three extra tools (`scripts/comfyui_mcp_json_tools.py`, registered by
  `scripts/comfyui-mcp-launch.py`, `COMFY_MCP_JSON_TOOLS=1` by default):
  - `list_workflow_json()`: every workflow in that bridge's library, with its description, file-input
    counts per kind, and `runnable: false` + a hint when the workflow needs missing node types or models.
  - `get_workflow_json(workflow_id)`: the API graph (`{node_id: {class_type, inputs, _meta.title}}`),
    a `file_inputs` list (node id, input, kind, title, current file) and any `problems`.
  - `run_workflow_json(workflow_id, edits, graph, randomize_seeds=true)`: runs the saved graph with
    `edits = {node_id: {input: value}}`, or a whole client-built `graph`.
- **Reference graphs come from the ADR-0050 exporter.** Every valid workflow is also written to
  `<library>/graphs/<id>.json`, un-templatized, as the frontend's `graphToPrompt()` produced it. A
  workflow with no `prompt` / `input_image` knob is no longer an error. It is exported as
  **graph_only** (JSON tools only, no dedicated tool), and the status page shows a neutral "JSON only" pill.
- **File inputs are found from ComfyUI's `/object_info`.** Any input flagged `image_upload`,
  `video_upload`, `audio_upload` or `file_upload` counts (LoadImage, LoadVideo, LoadAudio, Load3D,
  ...). If `/object_info` is unreachable, the fallback is loader class names. A file input accepts an http(s) URL or a
  `data:` URI. The bridge streams it (capped at `COMFY_MCP_MAX_UPLOAD_MB`, default 512), sniffs the
  type, and uploads it to that instance's input folder as `mcp_<sha>.<ext>`. On the family bridge the
  content **must sniff as image/video/audio**. Otherwise a caller could make the bridge fetch a
  localhost-only page (e.g. llama-swap's `:9090` captures) and read it back through the auth-less
  open ComfyUI's `/view`. The same check now applies to the per-workflow `input_image` upload on both
  bridges (images only).
- **Run-time fixes, same as the per-workflow tools:**
  - Loaders left empty are removed, along with anything that required them.
    Optional reference slots just go unused. If no output node is left, the call fails.
  - Unedited `seed` / `noise_seed` inputs (also dotted ones like `sampling_mode.seed`) are randomized
    within the node's own min/max,
    because ComfyUI otherwise returns its cached result for an identical graph.
  - **Pre-flight validation** against `/object_info`: unknown node types and combo values that aren't
    installed (model files, samplers) are rejected with the available choices. ComfyUI accepts a prompt
    as long as *any* output validates and silently skips the rest. A missing UNet would otherwise come
    back as a "successful" run with no image.
  - The response reports what was edited, uploaded, removed and randomized (`applied`). It also lists
    every saved file (`outputs`, with `markdown` for images), plus the usual `asset_url` / `markdown`
    for the main result.
- **Per-audience permissions (`COMFY_MCP_CUSTOM_GRAPHS`):**

  | Bridge | Mode | Allowed |
  |---|---|---|
  | `comfyui-mcp` (family, open `:8188`) | `edits` | `workflow_id` + edits to **existing, unwired** scalar inputs of that saved workflow. No `graph`, no new inputs or links, no deletions, no model-file changes (any dropdown that lists model files, even if it was saved as `None`, and any `.safetensors`/`.gguf`/... value). Strings are capped at 50k. |
  | `comfyui-mcp-secure` (owner, secure `:8189`) | `full` | Anything: a whole `graph`, new inputs, links, `null` to delete an input, model swaps. |

- **Model browser, owner bridge only:** `list_model_files(folder="")` lists one level of ComfyUI's
  model tree per call, using ComfyUI's own `/models` and `/experiment/models/<folder>` APIs, so
  extra model paths, symlinked cold storage and the secure login all work. `""` returns the model folder
  types with file counts. `"loras"` or `"loras/qwenedit"` returns sub-folders (with counts) and files
  (`path` = the exact loader value, size, date). Clients walk the tree with repeated calls. The
  family bridge doesn't get it: it can't swap models, and the list would show every model and LoRA
  name to family chats.
- Validation errors suggest the installed path when the same file name sits in another sub-folder
  (e.g. a saved `qwen_image_2.1_turbo_int8_convrot.safetensors` that is installed as
  `qwen/qwen_image_2.1_turbo_int8_convrot.safetensors`).
- The per-workflow tools from ADR-0050 stay. They are the simple path for one-prompt / one-image use.

## Consequences
- Positive:
  - Any saved workflow is usable from chat as soon as it is saved, whatever its inputs (10 images,
    several videos or audio clips), with no importer changes and no title tags.
  - The model sees the real graph, so it can change any value the owner didn't foresee: sizes, LoRA
    strengths, steps, switches.
  - Missing models and node packs are reported up front, both in `list_workflow_json` / `get_workflow_json`
    and before queueing.
- Negative / trade-offs:
  - Graphs are large (about 25-35 nodes, some with long system prompts), so `get_workflow_json` costs
    several thousand tokens of the model's context. Small models may struggle to pick the right node
    ids. The per-workflow tools remain for them.
  - Family edit mode is an allow-list of values, not a sandbox. A family member can still change any
    unwired prompt, size or step count in a family workflow (e.g. very large sizes). That is the same
    trust level as the auth-less open ComfyUI UI on the LAN (ADR-0050).
  - The owner bridge runs arbitrary graphs on the secure instance. It is already admin-only and
    mcpo-only (ADR-0026).
  - Validation uses a `/object_info` cache (5 min). If validation fails, the cache is refreshed once,
    so a model downloaded a moment ago is found.
- Follow-ups / things to watch:
  - Open WebUI still doesn't forward chat-attached images to MCP tools. File inputs must be URLs
    (an earlier render's `/view` link or any reachable URL) or `data:` URIs.
  - Long jobs return `{status: running, prompt_id}` after `COMFY_MCP_MAX_WAIT`. Poll `get_job`, which
    returns only the first asset, not the `outputs` list.

## Alternatives considered
- **More title tags** (`@input_image_4..10`, `@input_video_N`, `@input_audio_N`). These grow the tool
  schema per workflow, still need importer work for every new input type, and can't express
  "change this LoRA strength". Kept only for the simple tools.
- **Accept only whole graphs from clients.** That is simplest for the owner, but family would get
  arbitrary node execution on the open instance, and every call would have to resend the whole graph.
  Edits keyed by node id are smaller and can be checked against the saved graph.
- **Reuse the vendored `run_workflow` / `run_custom_workflow`.** No uploads, no pruning, no
  validation, and only the first output. Wrapping them would have needed the same code anyway.
