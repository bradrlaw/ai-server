#!/usr/bin/env python3
"""plan-build MCP server for /srv/ai.

Exposes a planner -> coder pipeline as MCP tools, surfaced to Open WebUI through
mcpo (OpenAPI). The general chat model (`small`, on idx0) calls these tools
and relays their output; the tools do the heavy lifting on the V100s:

  * `make_plan`       - a reasoning model designs a detailed plan (planning only)
  * `plan_and_build`  - plan with a reasoning model, then implement with a coder
  * `fast_plan_and_build` - quick plan+build on the resident V100 models (no swap)
  * `fast_make_plan`  - plan only with the resident `chat` model (no swap)
  * `implement_spec`  - implement directly from a given spec/plan (no planning)
  * `fast_implement_spec` - implement with the resident `coding` model (no swap)
  * `reset_models`    - "done": warm the default V100 models back (evict big/flash)

GPU model: the default planner is `big` (highest-precision, dual-V100) and the
default coder is `flash` (Qwen3.8-Flash-Next on Strata, dual-V100; ADR-0044). Both live on the two V100s and swap
each other in as needed; the `small` chat model on idx0 is never evicted, so
the conversation that invokes these tools keeps responding. Callers can override
the planner (`small`/`chat`/`big`) or coder per call.

Runtime: launched by mcpo via `uv run --no-project --with mcp` inside the mcpo
container (see config.json `//_deps` for why --no-project is required).
It talks to the LiteLLM gateway (host :4000, reached at host.docker.internal).
Secrets (LiteLLM master key) come from the container environment, never args.
"""
from __future__ import annotations

import json
import os
import urllib.error
import urllib.request

from mcp.server.fastmcp import FastMCP

LITELLM_BASE = os.environ.get("LITELLM_BASE", "http://host.docker.internal:4000/v1")
LITELLM_KEY = os.environ.get("LITELLM_MASTER_KEY", "")
# Reasoning planners (esp. `big`) can spend minutes thinking; allow long calls.
HTTP_TIMEOUT = float(os.environ.get("PLAN_BUILD_TIMEOUT", "1800"))
# Output budget for implementation calls. The coders are reasoning models (`flash`
# defaults to effort high), and the thinking phase spends output tokens before the code:
# a ~5k-token single-file implementation on flash used 28.9k tokens in total (2026-12-13).
IMPL_MAX_TOKENS = int(os.environ.get("PLAN_BUILD_IMPL_MAX_TOKENS", "65536"))
# Only models that live *exclusively* on idx0 (never evicted) may call these
# tools, because the tools swap `big`/`flash` onto the V100s and would
# otherwise evict the calling conversation model. The caller reports its GPU via
# the `caller_gpu` arg (injected by the model's system prompt); anything matching
# an entry here is allowed. Override with PLAN_BUILD_SAFE_GPUS (comma-separated).
# `idx0` (nvidia-smi / PCI bus order) names the slot, not the card: the card there
# changes (a P100 until it died 2026-07-27, now a Titan X stopgap; ADR-0017). `p100`
# stays accepted as a legacy alias so older system prompts and service envs still work.
SAFE_GPUS = {
    g.strip().lower()
    for g in os.environ.get("PLAN_BUILD_SAFE_GPUS", "idx0,p100").split(",")
    if g.strip()
}
# Default V100 models to restore on `reset_models` (the daily base state). Warming
# these evicts any planner/coder (`big`/`flash`) left resident. Override with
# PLAN_BUILD_DEFAULT_MODELS (comma-separated).
DEFAULT_MODELS = [
    m.strip()
    for m in os.environ.get("PLAN_BUILD_DEFAULT_MODELS", "coding,chat").split(",")
    if m.strip()
]
# The `fast_*` tools only use the resident daily V100 models (`chat`+`coding`),
# so they never evict them and may also be called from those V100 models -- not just
# the idx0 `small` model. Override with PLAN_BUILD_FAST_SAFE_GPUS (comma-separated).
FAST_SAFE_GPUS = {
    g.strip().lower()
    for g in os.environ.get("PLAN_BUILD_FAST_SAFE_GPUS", "idx0,p100,v100").split(",")
    if g.strip()
}
# Service-wide fallback for `caller_gpu` when a client can't inject it per call.
# The shared streamable-http service (Copilot BYOK over HTTP) is used by many
# sessions and the server can't know each one's model, so it declares a single
# assumed driver GPU here (set PLAN_BUILD_CALLER_GPU=idx0 on that service: "drive
# the idx0 `small` chat model, so big/flash swap onto the V100s without
# evicting the caller"). Empty by default => the stdio/mcpo path is unchanged and
# the guard still requires an explicit `caller_gpu`.
DEFAULT_CALLER_GPU = os.environ.get("PLAN_BUILD_CALLER_GPU", "").strip()

# Human-readable "who may call this" clauses, embedded in guard refusal messages.
_STRICT_WHO = (
    "a model that lives exclusively on idx0 (the `small` chat model) -- this tool "
    "swaps `big`/`flash` onto the V100s and would otherwise evict the caller and "
    "break the conversation"
)
_FAST_WHO = (
    "the idx0 `small` model or a V100 daily model (`chat`/`coding`) -- this tool uses the "
    "resident `chat`+`coding` models in place and won't evict them"
)

mcp = FastMCP("plan-build")


def _gpu_guard(
    caller_gpu: str,
    allowed: set[str] | None = None,
    who: str = _STRICT_WHO,
) -> str | None:
    """Return a refusal message if the caller's GPU isn't allowed, else None.

    Callers must report their GPU/tier via `caller_gpu` (injected by the model's
    system prompt). `allowed` defaults to `SAFE_GPUS` (idx0-only); tools that don't
    evict the daily V100 models can pass a wider set (e.g. `FAST_SAFE_GPUS`).
    """
    allowed = SAFE_GPUS if allowed is None else allowed
    val = (caller_gpu or DEFAULT_CALLER_GPU or "").strip().lower()
    if not val:
        return (
            f"⚠️ Refused: this tool must be called from {who}. The caller did not report "
            "its GPU (`caller_gpu`). Set the model's system prompt to always pass "
            "`caller_gpu` on plan-build calls, and only enable this tool on the "
            "appropriate model(s)."
        )
    if any(safe in val for safe in allowed):
        return None
    return (
        f"⚠️ Refused: the caller reported caller_gpu='{caller_gpu}', which is not "
        f"permitted here. This tool must be called from {who}."
    )


# Human-readable model labels shown in output bylines so profile names ("chat",
# "coding", ...) are never confused with each other. Keep these, and the model names
# in the tool docstrings below, in sync with config/llama-swap.base.yaml.
MODEL_LABELS = {
    "small": "Qwen4-35B-A3B (experts in RAM), idx0",
    "coding": "Qwen3.8-27B",
    "chat": "Qwen4-35B-A3B MoE",
    "big": "Qwen3.8-27B UD-Q8_K_XL",
    "flash": "Qwen3.8-Flash-Next 125B MoE, Strata",
}


def _by(model: str) -> str:
    """Byline like ``_by `chat` (Qwen4-35B-A3B MoE)_`` for tool output."""
    label = MODEL_LABELS.get(model)
    return f"_by `{model}` ({label})_" if label else f"_by `{model}`_"


def _chat(model: str, prompt: str, max_tokens: int) -> dict:
    """Call the LiteLLM gateway; return {content, finish, tokens}."""
    body = json.dumps(
        {
            "model": model,
            "messages": [{"role": "user", "content": prompt}],
            "temperature": 0,
            "top_p": 1.0,
            "max_tokens": max_tokens,
        }
    ).encode()
    req = urllib.request.Request(
        f"{LITELLM_BASE}/chat/completions",
        data=body,
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {LITELLM_KEY}",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=HTTP_TIMEOUT) as resp:
            data = json.load(resp)
    except urllib.error.HTTPError as e:  # surface gateway errors readably
        detail = e.read().decode("utf-8", "replace")[:500]
        raise RuntimeError(f"LiteLLM HTTP {e.code} for model '{model}': {detail}") from None
    except urllib.error.URLError as e:
        raise RuntimeError(
            f"Could not reach LiteLLM at {LITELLM_BASE} ({e.reason}). "
            "Is the gateway up and is host.docker.internal mapped?"
        ) from None
    choice = data["choices"][0]
    msg = choice.get("message", {})
    return {
        "content": (msg.get("content") or "").strip(),
        "finish": choice.get("finish_reason"),
        "tokens": data.get("usage", {}).get("completion_tokens"),
    }


def _plan_prompt(task: str) -> str:
    return (
        "You are a senior software engineer writing an implementation plan for another "
        "engineer who will write the code. Do NOT write the full implementation yourself. "
        "Produce a precise, actionable plan that removes ambiguity:\n"
        "1. Restate the requirements and call out any that are under-specified, choosing "
        "sensible, explicit defaults.\n"
        "2. The data structures / interfaces (with exact shapes and signatures).\n"
        "3. A numbered, ordered task list to implement each part.\n"
        "4. The tricky edge cases and how to handle them.\n"
        "5. How correctness should be verified (key test scenarios).\n"
        "Be thorough but concise. Output the plan as Markdown.\n\n"
        f"TASK:\n{task}"
    )


def _impl_prompt(spec: str) -> str:
    return (
        "Implement the following completely and correctly. Follow it precisely, including "
        "any edge-case handling it specifies. Output the final code in fenced code "
        "block(s), followed by a one-paragraph note on assumptions and how to run/test.\n\n"
        f"SPECIFICATION / PLAN:\n{spec}"
    )


@mcp.tool()
def make_plan(task: str, caller_gpu: str = "", planner_model: str = "big") -> str:
    """Design a detailed implementation plan for a coding task (planning only).

    Use to think through a non-trivial or under-specified task before writing
    code. Review/edit the returned plan, then pass it to `implement_spec` (or
    call `plan_and_build` to do both in one step).

    Args:
        task: Natural-language description of what to build.
        caller_gpu: REQUIRED. The GPU/card the calling model runs on (e.g.
            "idx0"). Injected by your system prompt. This tool only runs when the
            caller lives exclusively on idx0 (the `small` model), because it
            swaps `big`/`flash` onto the V100s and would otherwise evict the
            caller. Always pass this.
        planner_model: Model that writes the plan. 'big' (default, Qwen3.8-27B
            UD-Q8_K_XL, highest precision, slower) or 'chat' (Qwen4-35B-A3B MoE,
            reasoning, faster) on the V100s, or 'small' (Qwen4-35B-A3B on idx0,
            no thinking, ~25 t/s, weaker plans, no GPU swap).

    Returns:
        Markdown plan.

    Note: 'big' can take several minutes (deep reasoning) and swaps onto the V100s.
    """
    refusal = _gpu_guard(caller_gpu)
    if refusal:
        return refusal
    if not task or not task.strip():
        return "Error: `task` must be a non-empty description of what to build."
    plan = _chat(planner_model, _plan_prompt(task), max_tokens=24000)
    if plan["finish"] == "length":
        plan["content"] += "\n\n_(plan was truncated by the token limit)_"
    return (
        f"# Plan\n{_by(planner_model)}\n\n**Task:** {task.strip()}\n\n"
        f"{plan['content']}\n\n"
        "> Next: review/edit this plan, then call `implement_spec` to build it."
    )


@mcp.tool()
def plan_and_build(
    task: str,
    caller_gpu: str = "",
    planner_model: str = "big",
    coder_model: str = "flash",
) -> str:
    """Plan a coding task with a reasoning model, then implement it with a coder.

    Best for non-trivial or under-specified tasks: the planner resolves ambiguity
    and designs the approach, then the coding model writes it.

    Args:
        task: Natural-language description of what to build.
        caller_gpu: REQUIRED. The GPU/card the calling model runs on (e.g.
            "idx0"). Injected by your system prompt. This tool only runs when the
            caller lives exclusively on idx0 (the `small` model), because it
            swaps `big`/`flash` onto the V100s and would otherwise evict the
            caller. Always pass this.
        planner_model: Model that writes the plan. Default 'big' (Qwen3.8-27B
            UD-Q8_K_XL, highest precision). Alternatives: 'chat' (Qwen4-35B-A3B MoE,
            faster reasoning) or 'small' (Qwen4-35B-A3B, idx0,
            no thinking, ~25 t/s, no GPU swap).
        coder_model: Coding model that implements the plan. Default 'flash'
            (Qwen3.8-Flash-Next 125B MoE, reasoning, ~90 s load onto both V100s).

    Returns:
        Markdown containing both the plan and the implementation.

    Note: With the default 'big' planner, this can take several minutes (deep
    reasoning) plus a GPU swap from the planner to the coder. The 'small' chat
    model stays resident on idx0, so your conversation keeps responding.
    """
    refusal = _gpu_guard(caller_gpu)
    if refusal:
        return refusal
    if not task or not task.strip():
        return "Error: `task` must be a non-empty description of what to build."
    plan = _chat(planner_model, _plan_prompt(task), max_tokens=24000)
    if plan["finish"] == "length":
        plan["content"] += "\n\n_(plan was truncated by the token limit)_"
    impl = _chat(coder_model, _impl_prompt(plan["content"]), max_tokens=IMPL_MAX_TOKENS)
    if impl["finish"] == "length":
        impl["content"] += "\n\n_(implementation was truncated by the token limit)_"
    return (
        f"# Plan-and-build\n\n**Task:** {task.strip()}\n\n"
        f"## Plan\n{_by(planner_model)}\n\n{plan['content']}\n\n"
        f"## Implementation\n{_by(coder_model)}\n\n{impl['content']}\n"
    )


@mcp.tool()
def fast_plan_and_build(
    task: str,
    caller_gpu: str = "",
    planner_model: str = "chat",
    coder_model: str = "coding",
) -> str:
    """Quick plan + implement using the resident daily V100 models (no GPU swap).

    The interactive counterpart to `plan_and_build`: it plans with `chat`
    (Qwen4 MoE reasoner) and implements with `coding` (Qwen3.8-27B) -- the two
    models normally already resident together on the V100s (idx2 + idx1). Because
    it uses them in place, there is NO model swap, so it is fast and well-suited to
    interactive programming sessions.

    Prefer this for everyday/interactive tasks. Use `plan_and_build` (`big` +
    `flash`) instead for very complex or long-running / overnight work that
    needs maximum planning depth and the 125B coder.

    Args:
        task: Natural-language description of what to build.
        caller_gpu: REQUIRED. The GPU the calling model runs on ("idx0" for the
            `small` model, or "v100" for the `chat`/`coding` models). Injected by
            your system prompt. Because this tool only uses the resident
            `chat`/`coding` models, it may be called from the idx0 `small` model OR
            those V100 daily models.
        planner_model: Planner. Default 'chat' (Qwen4-35B-A3B MoE).
        coder_model: Coder. Default 'coding' (Qwen3.8-27B).

    Returns:
        Markdown containing both the plan and the implementation.
    """
    refusal = _gpu_guard(caller_gpu, FAST_SAFE_GPUS, who=_FAST_WHO)
    if refusal:
        return refusal
    if not task or not task.strip():
        return "Error: `task` must be a non-empty description of what to build."
    plan = _chat(planner_model, _plan_prompt(task), max_tokens=24000)
    if plan["finish"] == "length":
        plan["content"] += "\n\n_(plan was truncated by the token limit)_"
    impl = _chat(coder_model, _impl_prompt(plan["content"]), max_tokens=IMPL_MAX_TOKENS)
    if impl["finish"] == "length":
        impl["content"] += "\n\n_(implementation was truncated by the token limit)_"
    return (
        f"# Fast plan-and-build\n\n**Task:** {task.strip()}\n\n"
        f"## Plan\n{_by(planner_model)}\n\n{plan['content']}\n\n"
        f"## Implementation\n{_by(coder_model)}\n\n{impl['content']}\n"
    )


@mcp.tool()
def fast_make_plan(task: str, caller_gpu: str = "", planner_model: str = "chat") -> str:
    """Design an implementation plan using the resident `chat` model (no GPU swap).

    The interactive counterpart to `make_plan`: it plans with `chat` (Qwen4 MoE
    reasoner), a daily V100 model that stays resident, so there is no model swap.
    Review/edit the returned plan, then pass it to `fast_implement_spec` (or use
    `fast_plan_and_build` to do both in one step). Use `make_plan` (`big`) instead
    for very complex or long-running work that needs maximum planning depth.

    Args:
        task: Natural-language description of what to build.
        caller_gpu: REQUIRED. The GPU the calling model runs on ("idx0" for the
            `small` model, or "v100" for the `chat`/`coding` models). Injected by
            your system prompt. Because this tool only uses the resident `chat`
            model, it may be called from the idx0 `small` model OR those V100 daily
            models.
        planner_model: Planner. Default 'chat' (Qwen4-35B-A3B MoE).

    Returns:
        Markdown plan.
    """
    refusal = _gpu_guard(caller_gpu, FAST_SAFE_GPUS, who=_FAST_WHO)
    if refusal:
        return refusal
    if not task or not task.strip():
        return "Error: `task` must be a non-empty description of what to build."
    plan = _chat(planner_model, _plan_prompt(task), max_tokens=24000)
    if plan["finish"] == "length":
        plan["content"] += "\n\n_(plan was truncated by the token limit)_"
    return (
        f"# Plan\n{_by(planner_model)}\n\n**Task:** {task.strip()}\n\n"
        f"{plan['content']}\n\n"
        "> Next: review/edit this plan, then call `fast_implement_spec` to build it."
    )


@mcp.tool()
def implement_spec(spec: str, caller_gpu: str = "", coder_model: str = "flash") -> str:
    """Implement code directly from a specification or plan (no planning step).

    Use when you already have a clear spec/plan -- e.g. one produced by
    `make_plan` (optionally edited), or a detailed spec you wrote yourself.

    Args:
        spec: The specification or implementation plan to build from.
        caller_gpu: REQUIRED. The GPU/card the calling model runs on (e.g.
            "idx0"). Injected by your system prompt. This tool only runs when the
            caller lives exclusively on idx0 (the `small` model), because it
            swaps `flash` onto the V100s and would otherwise evict the
            caller. Always pass this.
        coder_model: Coding model that implements it. Default 'flash'
            (Qwen3.8-Flash-Next 125B MoE, reasoning, ~90 s load onto both V100s).

    Returns:
        Markdown with the implementation produced by the coding model.
    """
    refusal = _gpu_guard(caller_gpu)
    if refusal:
        return refusal
    if not spec or not spec.strip():
        return "Error: `spec` must be a non-empty specification or plan."
    impl = _chat(coder_model, _impl_prompt(spec), max_tokens=IMPL_MAX_TOKENS)
    if impl["finish"] == "length":
        impl["content"] += "\n\n_(implementation was truncated by the token limit)_"
    return f"# Implementation\n{_by(coder_model)}\n\n{impl['content']}\n"


@mcp.tool()
def fast_implement_spec(spec: str, caller_gpu: str = "", coder_model: str = "coding") -> str:
    """Implement code from a spec/plan using the resident `coding` model (no swap).

    The interactive counterpart to `implement_spec`: it implements with `coding`
    (Qwen3.8-27B), a daily V100 model that stays resident, so there is no model
    swap. Use when you already have a clear spec/plan -- e.g. one from
    `fast_make_plan` (optionally edited), or a detailed spec you wrote yourself.
    Use `implement_spec` (`flash`, 125B MoE) instead for the largest/most complex
    implementations.

    Args:
        spec: The specification or implementation plan to build from.
        caller_gpu: REQUIRED. The GPU the calling model runs on ("idx0" for the
            `small` model, or "v100" for the `chat`/`coding` models). Injected by
            your system prompt. Because this tool only uses the resident `coding`
            model, it may be called from the idx0 `small` model OR those V100 daily
            models.
        coder_model: Coder. Default 'coding' (Qwen3.8-27B).

    Returns:
        Markdown with the implementation produced by the coding model.
    """
    refusal = _gpu_guard(caller_gpu, FAST_SAFE_GPUS, who=_FAST_WHO)
    if refusal:
        return refusal
    if not spec or not spec.strip():
        return "Error: `spec` must be a non-empty specification or plan."
    impl = _chat(coder_model, _impl_prompt(spec), max_tokens=IMPL_MAX_TOKENS)
    if impl["finish"] == "length":
        impl["content"] += "\n\n_(implementation was truncated by the token limit)_"
    return f"# Implementation\n{_by(coder_model)}\n\n{impl['content']}\n"


@mcp.tool()
def reset_models(caller_gpu: str = "") -> str:
    """Reset the V100s to their default daily models (free the planner/coder).

    Call this when the user is finished planning/building and wants to return to
    the base state -- e.g. they say "stop", "reset", "done", "free the GPUs", or
    "go back to normal". It warms the default coding models back onto the V100s,
    which evicts any planner/coder (`big`/`flash`) left resident from earlier
    plan-build calls. The `small` chat model on idx0 is unaffected, so this
    conversation keeps responding.

    Args:
        caller_gpu: REQUIRED. The GPU/card the calling model runs on (e.g.
            "idx0"). Injected by your system prompt. Same idx0-exclusive rule as
            the other tools.

    Returns:
        A short status line listing which models were restored.
    """
    refusal = _gpu_guard(caller_gpu)
    if refusal:
        return refusal
    if not DEFAULT_MODELS:
        return "No default models configured (PLAN_BUILD_DEFAULT_MODELS is empty)."
    restored, failed = [], []
    for m in DEFAULT_MODELS:
        try:
            _chat(m, "ok", max_tokens=1)  # tiny warmup request triggers the load
            restored.append(m)
        except RuntimeError as e:
            failed.append(f"`{m}` ({e})")
    parts = []
    if restored:
        parts.append("✅ Reset the V100s to the default models: " + ", ".join(f"`{m}`" for m in restored) + ".")
    if failed:
        parts.append("⚠️ Failed to restore: " + "; ".join(failed) + ".")
    parts.append("The `small` model (idx0) was unaffected.")
    return " ".join(parts)


if __name__ == "__main__":
    # Default transport is stdio (unchanged): mcpo launches this inside its
    # container over stdio. The AI server also runs it as a shared, unauthenticated
    # streamable-http service (scripts/plan-build-mcp.service) so a dependency-free
    # Copilot BYOK client can register it with `copilot mcp add --transport http`.
    _transport = os.environ.get("PLAN_BUILD_TRANSPORT", "stdio").strip().lower()
    if _transport in ("streamable-http", "streamable_http", "http"):
        mcp.settings.host = os.environ.get("PLAN_BUILD_HOST", "0.0.0.0")
        _port = os.environ.get("PLAN_BUILD_PORT", "").strip()
        if _port:
            mcp.settings.port = int(_port)
        # Unauthenticated bridge on the private LAN/Tailscale. Clients connect by
        # LAN/Tailscale IP or hostname (not localhost), so FastMCP's default
        # DNS-rebinding protection (localhost-only Host allow-list) would reject
        # them with 421 Misdirected Request. Disable it here — safe on a trusted
        # private network, and this endpoint has no auth anyway (like comfyui-mcp).
        from mcp.server.transport_security import TransportSecuritySettings

        mcp.settings.transport_security = TransportSecuritySettings(
            enable_dns_rebinding_protection=False,
            allowed_origins=["*"],
        )
        mcp.run(transport="streamable-http")
    else:
        mcp.run()
