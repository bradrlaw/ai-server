# pantrypal-agentic: multi-step agentic product/coding eval

Measures what a model is like as the engine behind an **agent harness (Copilot CLI)** on the
work the owner actually does: product planning, a first prototype, change requests with
backlog bookkeeping, and bug fixing. Built for the Flash-Next **UD-Q4_K_XL vs UD-Q6_K_XL vs Q8_0** A/B
(ADR-0032 only had single-shot evals), but it works for any OpenAI-compatible endpoint.

Unlike the single-prompt evals next door, the model works in a real git repo through the
Copilot CLI's tools (shell, edit, view), across several sessions, and is graded on the
resulting repository.

## Tasks
All share one fictional product, `brief.md` (PantryPal, an offline pantry tracker).

| task | start state | prompt | graded by |
|---|---|---|---|
| **t1** plan | `brief.md` | `tasks/t1-plan/prompt.md`: PRD, roadmap, backlog issues | `tests/check_docs.py plan` (structure, constraints, coverage, consistency) + judge |
| **t2** prototype | `brief.md`, `spec.md` | `tasks/t2-prototype/prompt.md`: build the app | hidden Playwright suite `base` (20 tests, incl. two timezone checks) + screenshots + judge |
| **t3** change requests | reference app + `seed/` (backlog PP-001..012, README, CHANGELOG) | 3 sequential sessions: `tasks/t3-changes/cr{1,2,3}.md` | suites `base,cr1,cr2,cr3` (32 tests, also after each CR) + `check_docs.py t3` + judge |
| **t4** bug fix | as t3, with 6 bugs injected (`inject_bugs.py`) and reports PP-101..106 | `tasks/t4-bugfix/prompt.md` | suite `base` (each bug breaks at least one test) + `check_docs.py t4` + judge |

`spec.md` is the `data-testid` contract that lets the hidden tests drive any implementation.
`reference/` is our own implementation of `spec.md` (passes `base` 20/20); `tests/solutions/t3`
implements the three CRs (passes 32/32). Neither is ever shown to the model: agents work in
`/tmp/pp-ab/...` with only the files listed above.

**Frozen:** changing a prompt, `brief.md`, `spec.md`, the seed or the tests invalidates
earlier results. Make a new versioned directory instead.

## Running
Runner: `scripts/flash-eval/agentic-ab.py` (`run`, `grade`, `judge`, `report`, `window`).

```bash
# any endpoint (example: the small model through LiteLLM; uses the Titan X only)
python3 scripts/flash-eval/agentic-ab.py --out /tmp/pp-ab-test run --label small \
  --base-url http://127.0.0.1:4000/v1 --wire-model small \
  --api-key-cmd 'sed -n s/^LITELLM_MASTER_KEY=//p /srv/ai/docker/.env' --reps 1 --tasks t4

# the Flash-Next quant A/B (takes the V100s; see "GPU window" below)
nohup python3 scripts/flash-eval/agentic-ab.py window --order q8,q6,q4 --reps 2 --not-before 02:00 \
  > /srv/ai/var/flash-q8-ab/window.out 2>&1 &
```

Each Copilot session gets a fresh, throwaway `COPILOT_HOME` with a BYOK `providers.json`
(the legacy `COPILOT_PROVIDER_*` env vars are overridden by the account's managed model policy),
`--no-custom-instructions`, `--disable-builtin-mcps`, `git push`/`gh`/`sudo`/`ssh` denied, and a
per-session timeout (default 60 min). After every session the runner commits the repo, so
`git log` holds the per-step history. Results go to `<out>/runs/<label>/<task>-r<rep>/`:
`repo/` (with `.git`), `transcript-*.md`, `usage-*.json`, `stdout-*.txt`, `tests*.json`,
`check-docs.json`, `shots/`, `grade.json`, `done.json`. Finished runs are skipped on re-run.

**Judge:** a GitHub-hosted model through Copilot CLI (default `claude-opus-5.5`, tools limited
to `view`/`glob`/`grep`) compares each pair of labels blind (folders `A/` and `B/`, no labels, no
test results) on a per-task rubric. It runs twice with the sides swapped; a pair only counts as
a win if both orders agree. The packets in `<out>/judge/` double as blind packets for a human.

**GPU window (`window`):** checks each quant's shards (exact sizes) and Strata pack, port 8095, RAM and the `copilot` CLI, optionally waits
until a US Eastern time, keeps llama-swap from loading anything onto the V100s (unloads every
model except `small`/`small-uncensored` every 4 s), serves each quant with Strata on a private
port (`127.0.0.1:8095`) through `gpu-preflight.py`, runs all tasks, stops Strata, then restores
`daily`, runs `verify-gpu-state.sh`, compares the kernel Xid count, judges and writes
`<out>/RESULTS.md`. The Strata configs are generated from `config/strata/flash.json`: each one
sets that quant's pack, native shard and tokenizer; Q6 and Q8 add `--resident-budget-gib 80`; all
drop vision. Note the bundled engram (PLE) table differs: IQ4_NL in UD-Q4_K_XL, Q8_0 in Q6/Q8.
Q4 is our 2026-10-23 download (production `flash`); unsloth's 2026-11-04 re-upload has the same
tensor types, only the table moved to its own shard.

All three quants with 2 reps take about 10-14 h, more than one quiet-hours window. Split them
across nights (e.g. `--order q8`, then `--order q6,q4`): finished runs are kept, and each window
judges every pair that has runs (cached per pair), so the second night only judges the new pairs.
Start it in quiet hours (ComfyUI is stopped 02:00-09:00 ET), at 02:00 ET or later so a Hermes
`v100-perf-scout` run (01:00 ET Sun/Tue/Thu/Sat, ~25 min on `big`) is finished. The window holds
both V100s for its whole length: `coding`, `chat` and `flash` are unavailable to everyone.

Safety: the window refuses to start Strata if port 8095 is already in use. If the V100s don't
free up after Strata stops, it aborts the remaining quants, restores `daily`, writes the report
and exits non-zero without judging. SIGTERM (`kill <pid>`) stops the run cleanly and still
restores `daily`. If `<out>/agentic-ab.log` ends with a `daily models not fully restored` warning,
run `scripts/llama-swap-mode.py set daily` yourself.
