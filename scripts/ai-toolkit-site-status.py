#!/usr/bin/env python3
"""Short machine status for the ai-toolkit MCP bridge (ai_toolkit_status -> site_status).

Says which card ai-toolkit trains on (picked on the status page), which LLMs a job
pauses there, and who holds each GPU lease. Read-only; run by scripts/ai-toolkit-mcp.service
through AI_TOOLKIT_MCP_STATUS_CMD.
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import gpu_lease  # noqa: E402

GPU_FILE = os.environ.get("AITK_GPU_FILE", "/srv/ai/var/ai-toolkit/gpu")
GPU_DEFAULT = os.environ.get("AITK_GPU_DEFAULT", "2")


def train_gpu():
    try:
        with open(GPU_FILE) as f:
            return f.read().strip() or GPU_DEFAULT
    except OSError:
        return GPU_DEFAULT


def main():
    gpu = train_gpu()
    paused = ", ".join(gpu_lease.RESTORE.get(gpu, [])) or "nothing"
    lines = [f"training GPU: idx{gpu} (V100 32 GB; set by the owner on the status page)",
             f"a job pauses the LLM(s) on that card while it runs: {paused}"]
    leases = gpu_lease.all_leases()
    live = {g: l for g, l in leases.items() if l["live"]}
    if not live:
        lines.append("GPU leases: none (no training job running)")
    for g, lease in sorted(leases.items()):
        state = "reserved by" if lease["live"] else "stale lease (holder gone, cleared within 60 s) of"
        lines.append(f"GPU idx{g}: {state} {gpu_lease.describe(lease)}")
    try:
        used = gpu_lease.used_mb(gpu)
        if used is not None:
            note = "" if live else " (the LLM; it's unloaded when a job starts)"
            lines.append(f"idx{gpu} VRAM in use: {used} MiB{note}")
    except Exception:
        pass
    print("\n".join(lines))


if __name__ == "__main__":
    main()
