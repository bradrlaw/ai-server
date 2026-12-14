import subprocess, sys, time, os, signal, re
def pid8095():
    m = re.search(r'pid=(\d+)', subprocess.run(["ss", "-ltnp"], capture_output=True, text=True).stdout.split(":8095 ")[1]) if ":8095 " in subprocess.run(["ss", "-ltnp"], capture_output=True, text=True).stdout else None
    return int(m.group(1)) if m else None
def stop():
    p = pid8095()
    if p:
        os.kill(p, signal.SIGTERM)
        for _ in range(30):
            time.sleep(1)
            if not pid8095(): break
    time.sleep(3)
def start(ctx, *extra, log="srv-try.log"):
    stop()
    subprocess.Popen(["setsid", "./serve.sh", str(ctx), *extra], stdout=open(log, "w"), stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL)
    for _ in range(80):
        time.sleep(3)
        t = open(log).read()
        if "listening on" in t: break
        if "failed to initialize" in t or "exiting" in t: break
    mem = subprocess.run(["nvidia-smi", "--query-gpu=memory.used", "--format=csv,noheader", "-i", "2"], capture_output=True, text=True).stdout.strip()
    ok = "listening on" in open(log).read()
    print(f"ctx={ctx} {' '.join(extra)} -> {'OK' if ok else 'FAIL'} {mem}", flush=True)
    return ok
if __name__ == "__main__":
    if sys.argv[1] == "stop": stop()
    else: start(*sys.argv[1:])
