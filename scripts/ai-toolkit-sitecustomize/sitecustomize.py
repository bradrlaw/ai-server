"""GPU pinning + lease for ai-toolkit jobs (ADR-0052).

ai-toolkit-ui.service puts this directory on PYTHONPATH. That makes Python import this file at
startup in every process the UI launches: training/inference jobs (`run.py <config>`) and the
UI's helper scripts (`ui_scripts/*.py`). For those processes only, and before any job code or
torch is imported, it:
  - pins the process to a card. A job whose gpu_ids (CUDA_VISIBLE_DEVICES, set by the UI) is
    exactly one leasable card ("1" or "2") trains there, so the owner can run one job per card.
    Anything else ("0", which the MCP bridge always uses, multi-GPU lists, unset) goes to the
    card picked on the status page, read from AITK_GPU_FILE (default /srv/ai/var/ai-toolkit/gpu,
    "1" or "2"; 2 if unset).
  - reserves that card with scripts/gpu_lease.py. This unloads the LLM on the card and makes
    ComfyUI let go of it. If the card can't be reserved, the job prints why (it ends up in the
    job log) and exits 75.
  - starts a detached watcher that releases the card and warms its LLM back when the job ends.
    That covers the UI's Force stop (SIGKILL) too.
Any other Python run from the venv is left alone, and so are ui_scripts started with
`--device cpu`. Ubuntu's own /usr/lib/python3.12/sitecustomize (apport crash hook) is
shadowed, which doesn't matter on this headless box.
"""
import os
import sys


def _target():
    """(kind, label) when this process is an ai-toolkit job/script, else None."""
    root = os.path.realpath(os.environ.get("AITK_ROOT", "/srv/ai/ai-toolkit"))
    if not sys.argv or not sys.argv[0]:
        return None
    script = os.path.realpath(sys.argv[0])
    if script == os.path.join(root, "run.py"):
        cfg = sys.argv[1] if len(sys.argv) > 1 else ""
        return "job", os.path.basename(os.path.dirname(os.path.abspath(cfg))) if cfg else "run.py"
    if os.path.dirname(script) == os.path.join(root, "ui_scripts"):
        argv = sys.argv[1:]
        dev = next((a.split("=", 1)[1] for a in argv if a.startswith("--device=")), None)
        if dev is None and "--device" in argv[:-1]:
            dev = argv[argv.index("--device") + 1]
        if dev and dev.lower().startswith(("cpu", "mps")):
            return None
        return "script", os.path.basename(script)
    return None


def _selected_gpu(allowed, asked=None):
    """(gpu, source): the job's own card if it asked for exactly one leasable card, else the status-page card."""
    if asked and asked.strip() in allowed:
        return asked.strip(), "gpu_ids"
    path = os.environ.get("AITK_GPU_FILE", "/srv/ai/var/ai-toolkit/gpu")
    try:
        with open(path) as f:
            gpu = f.read().strip()
    except OSError:
        gpu = ""
    gpu = gpu or os.environ.get("AITK_GPU_DEFAULT", "2")
    if gpu not in allowed:
        raise ValueError(f"{path} says GPU {gpu!r}; only {','.join(sorted(allowed))} can be used for training")
    return gpu, "status page"


def _fail(msg):
    sys.stderr.write(f"[aiserver] {msg}\n")
    sys.stderr.flush()
    os._exit(75)  # SystemExit isn't safe this early in interpreter start-up


def _main():
    target = _target()
    if target is None:
        return
    kind, label = target
    sys.path.insert(0, os.environ.get("AITK_LEASE_LIB", "/srv/ai/scripts"))
    try:
        import gpu_lease
    finally:
        sys.path.pop(0)
    asked = os.environ.get("CUDA_VISIBLE_DEVICES")
    try:
        gpu, source = _selected_gpu(gpu_lease.ALLOWED, asked)
    except ValueError as e:
        _fail(f"not starting {label}: {e}")
    os.environ["CUDA_DEVICE_ORDER"] = "PCI_BUS_ID"
    os.environ["CUDA_VISIBLE_DEVICES"] = gpu
    sys.stderr.write(f"[aiserver] {kind} {label}: training GPU is idx{gpu} (from the {source})"
                     + (f"; ignoring gpu_ids {asked}" if asked not in (None, "", gpu) else "")
                     + ". Reserving it (the LLM on that card goes offline until the job ends)...\n")
    sys.stderr.flush()
    try:
        lease = gpu_lease.acquire(gpu, "ai-toolkit", label)
    except gpu_lease.LeaseError as e:
        _fail(f"not starting {label}: {e}")
    except Exception as e:  # fail closed: training on a shared card OOMs the LLM or itself
        _fail(f"not starting {label}: couldn't reserve GPU {gpu}: {e!r}")
    gpu_lease.spawn_watcher(lease)


_main()
