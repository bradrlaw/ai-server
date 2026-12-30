#!/usr/bin/env python3
"""manual_mode: which model the owner put on each GPU while llama-swap is in `manual` mode (ADR-0060).

In manual mode a card runs only the model assigned to it, or nothing. scripts/llama-swap-mode.py
(`load` / `unload` / `set`) writes the assignment to MANUAL_STATE:

    {"cards": {"0": "small", "1": null, "2": "chat"}}

Everything that loads models by itself reads it through this module: gpu-preflight.py refuses every
other model, and gpu_lease, the ComfyUI free_gpu hook and the status service bring the assigned
model back instead of the daily one. Manual mode is on when the rendered config's ACTIVE-MODE marker
says so, so a leftover state file means nothing in the other modes. Stdlib only.
"""
import json
import os
import re

MODE = "manual"
STATE = os.environ.get("MANUAL_STATE", "/srv/ai/var/llama-swap-mode/manual.json")
CONFIG = os.environ.get("LLAMASWAP_CONFIG", "/srv/ai/config/llama-swap.yaml")


def active():
    try:
        with open(CONFIG) as f:
            m = re.match(r"#\s*ACTIVE-MODE:\s*([A-Za-z0-9_-]+)", f.readline())
    except OSError:
        return False
    return bool(m) and m.group(1) == MODE


def cards():
    """{gpu: model or None}. A missing or unreadable file reads as every card empty."""
    try:
        with open(STATE) as f:
            got = json.load(f)["cards"]
        return {str(g): (str(m) if m else None) for g, m in got.items()}
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return {}


def write(assigned):
    os.makedirs(os.path.dirname(STATE), exist_ok=True)
    tmp = f"{STATE}.{os.getpid()}.tmp"
    with open(tmp, "w") as f:
        json.dump({"cards": assigned}, f)
    os.replace(tmp, STATE)


def clear():
    try:
        os.unlink(STATE)
    except FileNotFoundError:
        pass


def models():
    """The assigned models, each once (big/flash hold two cards)."""
    return list(dict.fromkeys(m for _, m in sorted(cards().items()) if m))


def restore_list(gpu, default):
    """Models to warm back onto a card after something borrowed it: `default` outside manual mode."""
    if not active():
        return list(default)
    model = cards().get(str(gpu))
    return [model] if model else []


def refusal(model):
    """Why this model may not load now, or None if it may."""
    if not active() or model in models():
        return None
    return (f"the server is in manual mode and {model} isn't assigned to a GPU "
            f"(llama-swap-mode.py load {model}, or the status page)")
