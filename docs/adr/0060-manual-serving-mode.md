# ADR-0060: `manual` serving mode: the owner picks each GPU's model

- **Status:** Accepted
- **Date:** 2026-12-30
- **Deciders:** @bradrlaw (+ Copilot CLI)

## Context
- In every other mode ([ADR-0015](0015-llama-swap-serving-modes.md)) a request decides what is loaded: llama-swap
  loads the model and evicts whatever shares its card.
- Other parts load models by themselves too: the ComfyUI hook after a render, `gpu_lease.py` after a training job, the
  status service (it keeps `small` on idx0, and warms the daily models after a boot or quiet hours). Models with a `ttl`
  also unload when idle.
- So a card could not be kept on one model, or kept empty for something outside this system (InvokeAI on idx1 ran out of
  memory next to `coding`).

## Decision
- New mode `manual`. Each card has one assigned model, or none. That stays until the next manual change or a mode switch.
- `scripts/llama-swap-mode.py load <model>` / `unload <gpu>` / `cards` change and show it. The status page has a dropdown
  per GPU, and the `llama-swap-mode` MCP has `load_model` and `unload_gpu`. All of them fail in the other modes.
- `big` and `flash` take both V100s. Changing either card removes them from both.
- Entering the mode keeps the models that are loaded at that moment. They reload once, as with any mode switch.
- **A request for a model that isn't assigned fails** (HTTP 500). It never evicts anything.
- **A ComfyUI render still borrows its card** (owner's choice). The assigned model comes back after the usual idle time,
  or nothing if the card is set to empty. Training leases ([ADR-0052](0052-gpu-lease-ai-toolkit-mcp.md)) work the same way.
- Quiet hours still unload everything. When they end, and after a reboot, the assigned models are loaded again.

## How it works
- The assignment is in `var/llama-swap-mode/manual.json`, written by `llama-swap-mode.py` under a lock. Everything else
  reads it through `scripts/manual_mode.py`.
- A config reload makes llama-swap stop every model, so changing one card must not touch the config. The manual config is
  therefore fixed: no `ttl`, no startup preload, and one matrix set with all models, so the matrix never evicts.
- `gpu-preflight.py` gets the model's name (`--model-id`) and refuses the ones that aren't assigned with exit 75, the same
  way it handles leases. It runs before anything is loaded, so the running models are not disturbed.
- A change writes the assignment first, then unloads, then waits until the old process has left the card, then loads.

## Consequences
- In manual mode, scheduled jobs and chats that ask for a model that isn't assigned fail (for example the Hermes research
  job, which uses `flash`). Clients only see "upstream command exited prematurely"; the reason is in
  `curl -m 2 127.0.0.1:9090/logs/stream/<model>`.
- An empty card is only empty for llama-swap. ComfyUI and training can still use it.
- After a crash of llama-swap alone, the V100 models load on their first request, as in `daily`. idx0 is reloaded within
  a minute.
- The per-model settings are those of `daily`.

## Tests
- A private llama-swap (v234) with stand-in models behind the real matrix, preflight and lease code: refused requests left
  the running processes untouched (same PIDs), swaps on one card left the others untouched, and two-card models, leases,
  re-setting the mode and going back to `daily` behaved as above.
- The status page controls were tested in a headless browser with stubbed actions.
