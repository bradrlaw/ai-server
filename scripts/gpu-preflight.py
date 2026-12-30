#!/usr/bin/env python3
"""gpu-preflight: ask idle ComfyUI instances to release a card before llama-swap loads a model on it.

llama-swap runs every model through this wrapper (the `llama-server` macro and the `flash` cmd in
config/llama-swap.base.yaml):

    gpu-preflight.py [--model-id NAME] [--gpus 1,2] -- <real command> [args...]

ComfyUI keeps its models cached in VRAM for FREE_GPU_IDLE_SECS (300 s) after a render. An LLM
requested inside that window used to crash on load (out of memory) and return HTTP 500. Now:

1. Target cards come from --gpus, else CUDA_VISIBLE_DEVICES (llama-swap sets it per model,
   with CUDA_DEVICE_ORDER=PCI_BUS_ID so the indices match nvidia-smi).
2. Every ComfyUI instance on those cards whose hook has dropped a marker (<dir>/gpu<N>.hook.<pid>)
   is asked, however little it holds: a render may have just been submitted to it. With no such
   instance and nothing holding more than FREE_GPU_HOLD_MB, exec the command at once.
3. The request is <dir>/gpu<N>.request. The free_gpu hook in each ComfyUI instance on that card
   (scripts/comfyui-free-gpu-node.py) polls it every 0.5 s and:
   - if idle: releases its cached models, cancels its pending warm-up of the daily model (so it
     won't evict the model loading now) and acks "released";
   - if a render is queued or running: acks "busy" and keeps its models.
4. "busy" -> exit 75 with a clear message, so the load fails fast instead of crashing the render
   (llama-swap returns HTTP 500 as before). Exec once every asked instance has answered and
   nothing holds more than FREE_GPU_HOLD_MB. Past FREE_GPU_PREFLIGHT_SECS (an instance without
   the new hook still holding the card) -> exec anyway.

Leases (ADR-0052): a card reserved by scripts/gpu_lease.py (ai-toolkit training) refuses every
load at once: exit 75 naming the holder, before ComfyUI is asked anything.

Manual mode (ADR-0060): a model that isn't assigned to a card (scripts/manual_mode.py) is
refused the same way, exit 75.

Fails open: any error in the checks just execs the command. exec keeps the PID, so llama-swap's
stop signal still reaches the real server. No sudo, stdlib only.
"""
import os
import subprocess
import sys
import time

REQUEST_DIR = os.environ.get("FREE_GPU_REQUEST_DIR", "/srv/ai/var/free-gpu")
HOLD_MB = int(os.environ.get("FREE_GPU_HOLD_MB", "1024"))  # an idle ComfyUI keeps ~420 MiB of CUDA context
WAIT_SECS = float(os.environ.get("FREE_GPU_PREFLIGHT_SECS", "30"))
EXIT_BUSY = 75  # EX_TEMPFAIL


def log(msg):
    print(f"[gpu-preflight] {msg}", file=sys.stderr, flush=True)


def smi(*query):
    out = subprocess.run(["nvidia-smi", *query, "--format=csv,noheader,nounits"],
                         capture_output=True, text=True, timeout=10, check=True).stdout
    return [[c.strip() for c in line.split(",")] for line in out.splitlines() if line.strip()]


def is_comfyui(pid):
    try:
        with open(f"/proc/{pid}/cmdline", "rb") as f:
            args = f.read().decode(errors="replace").split("\0")
    except OSError:
        return False
    return any(a.endswith("main.py") and "comfyui" in a for a in args)


def comfyui_procs(gpus):
    """[(gpu_index, pid, MiB)] for every ComfyUI process on `gpus`."""
    uuid_to_idx = {u: i for i, u in smi("--query-gpu=index,uuid")}
    procs = []
    for pid, uuid, mib in smi("--query-compute-apps=pid,gpu_uuid,used_memory"):
        idx = uuid_to_idx.get(uuid)
        if idx in gpus and is_comfyui(pid):
            procs.append((idx, pid, int(mib) if mib.isdigit() else 0))
    return procs


def has_hook(gpu, pid):
    """True if this ComfyUI process runs the request-answering hook (it drops a marker)."""
    return os.path.exists(os.path.join(REQUEST_DIR, f"gpu{gpu}.hook.{pid}"))


def write_request(gpu, req_id, label):
    path = os.path.join(REQUEST_DIR, f"gpu{gpu}.request")
    tmp = f"{path}.{os.getpid()}.tmp"
    with open(tmp, "w") as f:
        f.write(f"{req_id} {label}\n")
    os.replace(tmp, path)


def read_ack(gpu, pid, req_id):
    try:
        with open(os.path.join(REQUEST_DIR, f"gpu{gpu}.ack.{pid}")) as f:
            got, status = (f.read().split() + ["", ""])[:2]
    except OSError:
        return None
    return status if got == req_id else None


def preflight(gpus, label):
    """Return normally to go ahead and exec; sys.exit(EXIT_BUSY) if a render holds the card.

    Asks every ComfyUI on the cards that runs the hook, even one holding almost nothing: a
    render may have just been submitted to it. ComfyUI without the hook (no marker) is only
    waited for while it holds more than HOLD_MB, and never answers."""
    procs = comfyui_procs(gpus)
    asked = [(g, p) for g, p, m in procs if has_hook(g, p)]
    if not asked and all(m <= HOLD_MB for _, _, m in procs):
        return
    os.makedirs(REQUEST_DIR, mode=0o700, exist_ok=True)
    req_id = str(time.time_ns())
    for gpu in sorted({g for g, _, _ in procs}):
        write_request(gpu, req_id, label)
    holding = [f"GPU {g} pid {p} ({m} MiB)" for g, p, m in procs if m > HOLD_MB]
    if holding:
        log(f"ComfyUI holds {', '.join(holding)}; asked it to release for {label}")
    start = time.monotonic()
    while True:
        acks = {(g, p): read_ack(g, p, req_id) for g, p in asked}
        for (gpu, pid), status in acks.items():
            if status == "busy":
                log(f"ComfyUI (pid {pid}) is rendering on GPU {gpu}; not loading {label} now. "
                    "Retry when the render has finished.")
                sys.exit(EXIT_BUSY)
        live = {(g, p) for g, p, _ in comfyui_procs(gpus)}
        waiting = [k for k, status in acks.items() if status is None and k in live]
        holders = [(g, p, m) for g, p, m in comfyui_procs(gpus) if m > HOLD_MB]
        if not waiting and not holders:
            if holding:
                log(f"GPU(s) {','.join(gpus)} released in {time.monotonic() - start:.1f}s")
            return
        if time.monotonic() - start > WAIT_SECS:
            log(f"ComfyUI didn't release within {WAIT_SECS:.0f}s "
                f"(waiting={waiting}, holding={holders}); loading anyway")
            return
        time.sleep(0.2)


def check_leases(gpus, label):
    """sys.exit(EXIT_BUSY) if a live gpu_lease reserves any of the cards."""
    if os.environ.get("GPU_LEASE_SKIP") == "1":  # gpu_lease.acquire asking ComfyUI to release
        return
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import gpu_lease
    for gpu in gpus:
        lease = gpu_lease.active(gpu)
        if lease:
            log(f"GPU {gpu} is reserved for {gpu_lease.describe(lease)}; not loading {label}. "
                "It comes back when that job ends.")
            sys.exit(EXIT_BUSY)


def check_manual(model_id):
    """sys.exit(EXIT_BUSY) if the server is in manual mode and this model isn't assigned."""
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import manual_mode
    why = manual_mode.refusal(model_id)
    if why:
        log(f"not loading {model_id}: {why}")
        sys.exit(EXIT_BUSY)


def main(argv):
    gpus = model_id = None
    while len(argv) > 1 and argv[0] in ("--gpus", "--model-id"):
        if argv[0] == "--gpus":
            gpus = argv[1]
        else:
            model_id = argv[1]
        argv = argv[2:]
    if argv[:1] == ["--"]:
        argv = argv[1:]
    if not argv:
        sys.exit("usage: gpu-preflight.py [--model-id NAME] [--gpus 1,2] -- <command> [args...]")
    gpus = [g.strip() for g in (gpus or os.environ.get("CUDA_VISIBLE_DEVICES", "")).split(",") if g.strip()]
    if gpus:
        label = os.path.basename(argv[0])
        if "--model" in argv[:-1]:
            label = os.path.basename(argv[argv.index("--model") + 1])
        try:
            if model_id:
                check_manual(model_id)
            check_leases(gpus, label)
            preflight(gpus, label)
        except SystemExit:
            raise
        except Exception as e:  # never block a load because the check itself failed
            log(f"check failed ({type(e).__name__}: {e}); loading anyway")
    os.execvp(argv[0], argv)


if __name__ == "__main__":
    main(sys.argv[1:])
