import subprocess,sys,time,json,urllib.request,urllib.error,os,signal
M="/srv/ai/models/qwen4-35b-a3b"
def run(flags):
    urllib.request.urlopen(urllib.request.Request("http://127.0.0.1:9090/api/models/unload/small",method="POST"),timeout=60); time.sleep(2)
    cmd=["/srv/ai/src/llama.cpp/build/bin/llama-server","--model",f"{M}/UD-Q4_K_XL/Qwen4-35B-A3B-UD-Q4_K_XL-00001-of-00002.gguf","--ple",f"{M}/engram/Qwen4-35B-A3B-engram-Q8_0.gguf_file",
      "--load-mode","mmap","--lazy-mode","on","-ot","per_layer_token_embd=CPU","--cpu-moe","--ctx-size","16384","--host","127.0.0.1","--port","18090","--n-gpu-layers","999","--flash-attn","on","--jinja"]+flags
    p=subprocess.Popen(cmd,env=dict(os.environ,CUDA_DEVICE_ORDER="PCI_BUS_ID",CUDA_VISIBLE_DEVICES="0"),stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
    try:
        for _ in range(120):
            try:
                if json.load(urllib.request.urlopen("http://127.0.0.1:18090/health",timeout=2))["status"]=="ok": break
            except Exception: time.sleep(1)
        out=[]
        for name,extra in [("plain",{}),("effort low",{"reasoning_effort":"low"}),("effort none",{"reasoning_effort":"none"}),("enable_thinking false",{"chat_template_kwargs":{"enable_thinking":False}}),("owui-like false+none",{"chat_template_kwargs":{"enable_thinking":False},"reasoning_effort":"none"})]:
            b=dict({"messages":[{"role":"user","content":"Is 391 prime? Answer briefly."}],"max_tokens":1500,"temperature":0.7},**extra)
            try:
                r=json.load(urllib.request.urlopen(urllib.request.Request("http://127.0.0.1:18090/v1/chat/completions",json.dumps(b).encode(),{"Content-Type":"application/json"}),timeout=300))
                m=r["choices"][0]["message"]; out.append(f"{name}: reasoning {len(m.get('reasoning_content') or '')} chars, content {(m.get('content') or '')[:50]!r}")
            except urllib.error.HTTPError as e: out.append(f"{name}: HTTP {e.code} {e.read()[:120]}")
        return out
    finally:
        p.send_signal(signal.SIGTERM); p.wait(30)
for flags in (["--reasoning-effort","none"],["--reasoning-effort","off"],["--reasoning-budget","0"]):
    print(flags); [print("  ",l) for l in run(flags)]
