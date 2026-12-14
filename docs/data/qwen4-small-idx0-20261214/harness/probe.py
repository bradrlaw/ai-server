import subprocess, sys, time, json, urllib.request, os, signal
N=int(sys.argv[1]); CTX=int(sys.argv[2]) if len(sys.argv)>2 else 65536; UB=int(sys.argv[3]) if len(sys.argv)>3 else 512
PORT=18090; M="/srv/ai/models/qwen4-35b-a3b"
cmd=["/srv/ai/src/llama.cpp/build/bin/llama-server","--model",f"{M}/UD-Q4_K_XL/Qwen4-35B-A3B-UD-Q4_K_XL-00001-of-00002.gguf",
 "--ple",f"{M}/engram/Qwen4-35B-A3B-engram-Q8_0.gguf_file","--load-mode","mmap","--lazy-mode","on","-ot","per_layer_token_embd=CPU",
 "--n-cpu-moe",str(N),"--ctx-size",str(CTX),"--cache-type-k","q8_0","--cache-type-v","q8_0","--parallel","1",
 "--batch-size","2048","--ubatch-size",str(UB),"--reasoning-effort","low","--threads","10",
 "--host","127.0.0.1","--port",str(PORT),"--n-gpu-layers","999","--flash-attn","on","--jinja"]
env=dict(os.environ,CUDA_DEVICE_ORDER="PCI_BUS_ID",CUDA_VISIBLE_DEVICES="0")
log=open(f"/srv/ai/tmp/qwen4-idx0/server-n{N}-c{CTX}-u{UB}.log","w")
urllib.request.urlopen(urllib.request.Request("http://127.0.0.1:9090/api/models/unload/small",method="POST"),timeout=60); time.sleep(2)
p=subprocess.Popen(cmd,env=env,stdout=log,stderr=subprocess.STDOUT)
def vram(): return int(subprocess.check_output(["nvidia-smi","--id=0","--query-gpu=memory.used","--format=csv,noheader,nounits"]).decode().split()[0])
def post(body,timeout=900):
    r=urllib.request.Request(f"http://127.0.0.1:{PORT}/v1/chat/completions",json.dumps(body).encode(),{"Content-Type":"application/json"})
    return json.load(urllib.request.urlopen(r,timeout=timeout))
res={"n_cpu_moe":N,"ctx":CTX,"ubatch":UB}
try:
    t0=time.time()
    while True:
        if p.poll() is not None: res["error"]="server exited"; break
        try:
            if json.load(urllib.request.urlopen(f"http://127.0.0.1:{PORT}/health",timeout=2)).get("status")=="ok": break
        except Exception: pass
        if time.time()-t0>300: res["error"]="timeout"; break
        time.sleep(2)
    if "error" not in res:
        res["load_s"]=round(time.time()-t0,1); res["vram_idle_mib"]=vram()
        post({"messages":[{"role":"user","content":"hi"}],"max_tokens":8})
        r=post({"messages":[{"role":"user","content":"Write a 300-word story about a lighthouse keeper."}],"max_tokens":600,"temperature":0.7})
        t=r["timings"]; res["decode_tps"]=round(t["predicted_per_second"],1); res["gen_tokens"]=t["predicted_n"]
        msg=r["choices"][0]["message"]; res["content_chars"]=len(msg.get("content") or ""); res["reasoning_chars"]=len(msg.get("reasoning_content") or ""); res["finish"]=r["choices"][0]["finish_reason"]
        filler=" ".join(f"Line {i}: the quick brown fox jumps over the lazy dog number {i}." for i in range(700))
        r=post({"messages":[{"role":"user","content":filler+"\n\nWhat number is on line 523? Answer with the number only."}],"max_tokens":300,"temperature":0})
        t=r["timings"]; res["prefill_tokens"]=t["prompt_n"]; res["prefill_tps"]=round(t["prompt_per_second"],1)
        res["needle"]=(r["choices"][0]["message"].get("content") or "").strip()[:40]; res["decode_tps_after_ctx"]=round(t["predicted_per_second"],1)
        res["vram_peak_mib"]=vram()
except Exception as e: res["error"]=repr(e)
finally:
    p.send_signal(signal.SIGTERM)
    try: p.wait(30)
    except Exception: p.kill()
    if "error" in res: res["log_tail"]=open(log.name).read()[-1500:]
print(json.dumps(res))
