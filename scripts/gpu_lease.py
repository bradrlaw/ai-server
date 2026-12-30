#!/usr/bin/env python3
"""gpu_lease: reserve a whole GPU for one long-running process (ai-toolkit training, ADR-0052).

A lease is <LEASE_DIR>/gpu<N>.json naming the holder's pid (plus its /proc start time, so a
recycled pid doesn't count). It is active exactly while that process is alive, so a holder that
crashes or is SIGKILLed can't leave a card reserved. While a lease is active:
  - scripts/gpu-preflight.py refuses every llama-swap load on that card (exit 75, fast HTTP 500
    instead of an OOM in the middle of training);
  - the ComfyUI free_gpu hook answers POST /prompt on that card with HTTP 503.

acquire() takes the card. It writes the lease first (O_EXCL, so nothing new loads onto the card
from then on), then unloads the llama-swap models on it and asks ComfyUI to release it through
the gpu-preflight request files. Finally it waits until the card is nearly empty. If a render
is running, or the card doesn't drain, it drops the lease and raises LeaseError. Once the
holder is done, release() or sweep() removes the lease and warms that card's daily model back
(GPU_LEASE_RESTORE; in manual mode the model assigned to the card, ADR-0060).

CLI (stdlib + PyYAML):
  gpu_lease.py status [--json]           active leases
  gpu_lease.py sweep                     drop stale leases (dead holder) and warm their cards
  gpu_lease.py run --gpu N --label L -- CMD...   run CMD holding the lease
  gpu_lease.py release --gpu N --force   drop a lease whatever its holder (then warm)
  gpu_lease.py warm --gpu N              warm the card's daily model(s)
"""
import contextlib
import fcntl
import json
import os
import subprocess
import sys
import time
import urllib.request

LEASE_DIR = os.environ.get("GPU_LEASE_DIR", "/srv/ai/var/gpu-lease")
LLAMASWAP_URL = os.environ.get("LLAMASWAP_URL", "http://127.0.0.1:9090").rstrip("/")
LLAMASWAP_CONFIG = os.environ.get("LLAMASWAP_CONFIG", "/srv/ai/config/llama-swap.yaml")
PREFLIGHT = os.environ.get("GPU_PREFLIGHT", "/srv/ai/scripts/gpu-preflight.py")
# Cards a lease may take. idx0 (the Titan X stopgap) serves `small` and is too small to train on.
ALLOWED = {g.strip() for g in os.environ.get("GPU_LEASE_ALLOWED", "1,2").split(",") if g.strip()}
# Daily model(s) to warm back onto a card once its lease ends: "gpu=model[+model],...".
RESTORE = {
    k.strip(): [m for m in v.split("+") if m]
    for k, v in (i.split("=", 1) for i in os.environ.get("GPU_LEASE_RESTORE", "1=coding,2=chat").split(",") if "=" in i)
}
FREE_MB = int(os.environ.get("GPU_LEASE_FREE_MB", "1500"))  # an idle ComfyUI keeps ~420 MiB of context
WAIT_SECS = float(os.environ.get("GPU_LEASE_WAIT_SECS", "120"))
EXIT_BUSY = 75


class LeaseError(RuntimeError):
    """The card can't be reserved now; the message says why, for the person or agent waiting."""


def log(msg):
    print(f"[gpu-lease] {msg}", file=sys.stderr, flush=True)


def _path(gpu):
    return os.path.join(LEASE_DIR, f"gpu{gpu}.json")


def _proc_start(pid):
    """Process start time in clock ticks (field 22 of /proc/<pid>/stat), or None if gone."""
    try:
        with open(f"/proc/{pid}/stat") as f:
            stat = f.read()
    except OSError:
        return None
    return int(stat.rsplit(")", 1)[1].split()[19])


def read(gpu):
    try:
        with open(_path(gpu)) as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def is_live(lease):
    return bool(lease) and _proc_start(lease.get("pid", -1)) == lease.get("start")


def active(gpu):
    """The live lease on this card, or None."""
    lease = read(gpu)
    return lease if is_live(lease) else None


def all_leases():
    """{gpu: lease} for every lease file, live or stale (lease["live"] says which)."""
    out = {}
    try:
        names = os.listdir(LEASE_DIR)
    except OSError:
        return out
    for name in sorted(names):
        if name.startswith("gpu") and name.endswith(".json"):
            gpu = name[3:-5]
            lease = read(gpu)
            if lease:
                out[gpu] = dict(lease, live=is_live(lease))
    return out


def describe(lease):
    since = time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime(lease.get("since", 0)))
    return f"{lease.get('owner', '?')} ({lease.get('label', '?')}, pid {lease.get('pid')}, since {since})"


def _smi(*query):
    out = subprocess.run(["nvidia-smi", *query, "--format=csv,noheader,nounits"],
                         capture_output=True, text=True, timeout=10, check=True).stdout
    return [[c.strip() for c in line.split(",")] for line in out.splitlines() if line.strip()]


def used_mb(gpu):
    for idx, used in _smi("--query-gpu=index,memory.used"):
        if idx == str(gpu):
            return int(used)
    raise LeaseError(f"nvidia-smi has no GPU {gpu}")


def holders(gpu):
    """['name pid (MiB)'] for compute processes on the card."""
    uuid = {i: u for i, u in _smi("--query-gpu=index,uuid")}.get(str(gpu))
    out = []
    for pid, guuid, mib in _smi("--query-compute-apps=pid,gpu_uuid,used_memory"):
        if guuid == uuid:
            try:
                with open(f"/proc/{pid}/comm") as f:
                    name = f.read().strip()
            except OSError:
                name = "?"
            out.append(f"{name} pid {pid} ({mib} MiB)")
    return out


def model_gpus():
    """{model: {gpu,...}} from the rendered llama-swap config (env CUDA_VISIBLE_DEVICES or --gpus)."""
    import re
    import yaml
    with open(LLAMASWAP_CONFIG) as f:
        models = (yaml.safe_load(f) or {}).get("models", {})
    out = {}
    for name, spec in models.items():
        gpus = set()
        for e in spec.get("env", []) or []:
            if str(e).startswith("CUDA_VISIBLE_DEVICES="):
                gpus.update(g.strip() for g in str(e).split("=", 1)[1].split(","))
        for m in re.findall(r"--gpus\s+(\S+)", str(spec.get("cmd", ""))):
            gpus.update(g.strip() for g in m.split(","))
        out[name] = {g for g in gpus if g}
    return out


def _http(method, path, body=None, timeout=30):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(f"{LLAMASWAP_URL}{path}", data=data, method=method,
                                 headers={"Content-Type": "application/json"} if data else {})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        raw = r.read()
    return json.loads(raw) if raw[:1] in (b"{", b"[") else raw


def unload_models_on(gpu):
    """Unload every running llama-swap model that uses this card. Returns their names."""
    on_card = {m for m, g in model_gpus().items() if str(gpu) in g}
    running = [m.get("model") for m in _http("GET", "/running", timeout=10).get("running", [])]
    gone = []
    for name in running:
        if name in on_card:
            _http("POST", f"/api/models/unload/{name}", timeout=60)
            gone.append(name)
    return gone


def _ask_comfyui(gpu, label):
    """Ask ComfyUI on the card to release it (gpu-preflight's request files). False if it's rendering."""
    env = dict(os.environ, GPU_LEASE_SKIP="1")
    r = subprocess.run([sys.executable, PREFLIGHT, "--gpus", str(gpu), "--", "true"],
                       env=env, capture_output=True, text=True, timeout=WAIT_SECS + 30)
    if r.returncode == EXIT_BUSY:
        return False
    return True


@contextlib.contextmanager
def _locked(gpu):
    """Per-card lock around creating/removing its lease, so a holder's check-then-unlink can't
    delete a lease that someone else wrote in between."""
    os.makedirs(LEASE_DIR, mode=0o700, exist_ok=True)
    fd = os.open(os.path.join(LEASE_DIR, f"gpu{gpu}.lock"), os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


def _write_new(gpu, lease):
    """Publish the lease atomically (a complete file or none): FileExistsError if the card is taken."""
    os.makedirs(LEASE_DIR, mode=0o700, exist_ok=True)
    tmp = f"{_path(gpu)}.{os.getpid()}.tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        with os.fdopen(fd, "w") as f:
            json.dump(lease, f)
        with _locked(gpu):
            os.link(tmp, _path(gpu))
    finally:
        os.unlink(tmp)


def _same(a, b):
    return bool(a) and bool(b) and (a.get("pid"), a.get("start")) == (b.get("pid"), b.get("start"))


def _remove(gpu, lease):
    """Remove the card's lease file, but only if it still names that holder."""
    with _locked(gpu):
        if not _same(read(gpu), lease):
            return False
        try:
            os.unlink(_path(gpu))
            return True
        except FileNotFoundError:
            return False


def _remove_unreadable(gpu, min_age=10.0):
    """Drop a lease file nobody can parse (not written by this version), once it's clearly old."""
    with _locked(gpu):
        try:
            if read(gpu) is None and time.time() - os.stat(_path(gpu)).st_mtime > min_age:
                os.unlink(_path(gpu))
        except FileNotFoundError:
            pass


def acquire(gpu, owner, label, pid=None):
    """Reserve the card for `pid` (default: this process) and clear it. Returns the lease.

    Raises LeaseError (lease not held) if another holder has it, a render is running, or the
    card doesn't drain within GPU_LEASE_WAIT_SECS."""
    gpu = str(gpu)
    if gpu not in ALLOWED:
        raise LeaseError(f"GPU {gpu} can't be reserved here (allowed: {','.join(sorted(ALLOWED))}).")
    pid = pid or os.getpid()
    lease = {"gpu": int(gpu), "pid": pid, "start": _proc_start(pid), "owner": owner,
             "label": label, "since": int(time.time())}
    for _ in range(3):
        try:
            _write_new(gpu, lease)
            break
        except FileExistsError:
            cur = read(gpu)
            if is_live(cur):
                raise LeaseError(f"GPU {gpu} is already reserved by {describe(cur)}.")
            if cur:
                _remove(gpu, cur)  # stale: its holder is gone
            else:
                _remove_unreadable(gpu)
                time.sleep(0.2)
    else:
        raise LeaseError(f"couldn't create the lease on GPU {gpu} (raced another holder)")
    try:
        gone = unload_models_on(gpu)
        if gone:
            log(f"GPU {gpu}: unloaded {', '.join(gone)} for {label}")
        if not _ask_comfyui(gpu, label):
            raise LeaseError(f"ComfyUI is rendering on GPU {gpu}; try again when the render is done.")
        deadline = time.monotonic() + WAIT_SECS
        while (mb := used_mb(gpu)) > FREE_MB:
            if time.monotonic() > deadline:
                raise LeaseError(f"GPU {gpu} still has {mb} MiB in use after {WAIT_SECS:.0f}s: "
                                 f"{'; '.join(holders(gpu)) or 'unknown holder'}.")
            time.sleep(1)
        log(f"GPU {gpu} reserved for {label} ({mb} MiB in use)")
        return lease
    except BaseException:
        _remove(gpu, lease)
        warm(gpu)
        raise


def release(lease, restore=True):
    """Drop this holder's lease and (by default) warm the card's daily model back."""
    if _remove(lease["gpu"], lease):
        log(f"GPU {lease['gpu']} released by {lease.get('label')}")
        if restore:
            warm(lease["gpu"])


def restore_models(gpu):
    """Models that come back onto the card when its lease ends."""
    here = os.path.dirname(os.path.abspath(__file__))
    if here not in sys.path:
        sys.path.append(here)
    import manual_mode
    return manual_mode.restore_list(gpu, RESTORE.get(str(gpu), []))


def warm(gpu, background=True):
    """Warm the card's restore_models() (detached by default, so exits aren't held up)."""
    gpu = str(gpu)
    if not restore_models(gpu) or active(gpu):
        return
    if background:
        subprocess.Popen([sys.executable, os.path.abspath(__file__), "warm", "--gpu", gpu, "--foreground"],
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         start_new_session=True)
        return
    for model in restore_models(gpu):
        try:
            _http("POST", "/v1/chat/completions",
                  {"model": model, "messages": [{"role": "user", "content": "hi"}], "max_tokens": 1}, timeout=600)
            log(f"warmed {model} back onto GPU {gpu}")
        except Exception as e:
            log(f"warming {model} on GPU {gpu} failed: {e}")


def watch(gpu, poll=2.0):
    """Wait for the card's lease holder to exit, then release it (and warm the card)."""
    lease = read(gpu)
    while lease and is_live(lease):
        time.sleep(poll)
    if lease:
        release(lease)


def spawn_watcher(lease):
    """Detached `watch` so a SIGKILLed holder (UI Force stop) frees the card within seconds."""
    subprocess.Popen([sys.executable, os.path.abspath(__file__), "watch", "--gpu", str(lease["gpu"])],
                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, start_new_session=True)


def sweep():
    """Remove leases whose holder is gone and warm those cards. Returns the GPUs swept."""
    swept = []
    for gpu, lease in all_leases().items():
        if not lease["live"] and _remove(gpu, lease):
            log(f"GPU {gpu}: dropped stale lease of {describe(lease)}")
            warm(gpu)
            swept.append(gpu)
    return swept


def _arg(args, flag, default=None):
    return args[args.index(flag) + 1] if flag in args[:-1] else default


def main(argv):
    cmd, args = (argv[0] if argv else "status"), argv[1:]
    if cmd == "status":
        leases = all_leases()
        if "--json" in args:
            print(json.dumps(leases))
        for gpu, lease in leases.items():
            if "--json" not in args:
                print(f"GPU {gpu}: {'reserved by' if lease['live'] else 'STALE lease of'} {describe(lease)}")
        if not leases and "--json" not in args:
            print("no GPU leases")
        return 0
    if cmd == "sweep":
        print(",".join(sweep()) or "nothing stale")
        return 0
    if cmd == "watch":
        watch(_arg(args, "--gpu"))
        return 0
    if cmd == "warm":
        warm(_arg(args, "--gpu"), background="--foreground" not in args)
        return 0
    if cmd == "release":
        gpu = _arg(args, "--gpu")
        lease = read(gpu)
        if not lease:
            print(f"no lease on GPU {gpu}")
            return 0
        if lease and is_live(lease) and "--force" not in args:
            sys.exit(f"GPU {gpu} is held by live {describe(lease)}; add --force to drop it anyway")
        release(lease)
        return 0
    if cmd == "run":
        gpu, label = _arg(args, "--gpu"), _arg(args, "--label", "gpu_lease run")
        child = args[args.index("--") + 1:] if "--" in args else []
        if not gpu or not child:
            sys.exit("usage: gpu_lease.py run --gpu N [--label L] -- CMD...")
        try:
            lease = acquire(gpu, "gpu_lease run", label)
        except LeaseError as e:
            log(str(e))
            return EXIT_BUSY
        try:
            return subprocess.call(child, env=dict(os.environ, CUDA_DEVICE_ORDER="PCI_BUS_ID",
                                                   CUDA_VISIBLE_DEVICES=str(gpu)))
        finally:
            release(lease)
    sys.exit(__doc__)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
