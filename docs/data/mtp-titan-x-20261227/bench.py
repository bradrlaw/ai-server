"""t.py NAME ROUNDS [extra server flags...] : test server on idx0 with small-uncensored's live flags."""
import json,os,shlex,signal,subprocess,sys,time,urllib.request,yaml
name,rounds,extra=sys.argv[1],int(sys.argv[2]),sys.argv[3:]
PORT=18090
c=yaml.safe_load(open("/srv/ai/config/llama-swap.yaml")); cmd=c["models"]["small-uncensored"]["cmd"]
for k,v in c["macros"].items(): cmd=cmd.replace("${%s}"%k,str(v))
cmd=shlex.split(cmd.replace("${PORT}",str(PORT)).replace("${models_dir}",c["macros"]["models_dir"]))
cmd=cmd[cmd.index("--")+1:]
i=0
while i<len(extra):                       # override flags that are already there
    f=extra[i]; val=extra[i+1] if i+1<len(extra) and not extra[i+1].startswith("--") else None
    if f in cmd:
        j=cmd.index(f); cmd[j:j+(2 if val is not None else 1)]=[]
    if val!="DROP": cmd+= [f]+([val] if val is not None else [])
    i+=2 if val is not None else 1
env=dict(os.environ,CUDA_DEVICE_ORDER="PCI_BUS_ID",CUDA_VISIBLE_DEVICES="0")
log=open(f"{name}.log","w"); p=subprocess.Popen(cmd,env=env,stdout=log,stderr=subprocess.STDOUT)
def out(**k): print(json.dumps({"cfg":name,"t":time.strftime("%H:%M:%S"),**k}),flush=True)
def vram(): return int(subprocess.check_output(["nvidia-smi","-i","0","--query-gpu=memory.used","--format=csv,noheader,nounits"]))
def ask(msgs,n,temp=0.7):
    b={"messages":msgs,"max_tokens":n,"temperature":temp,"seed":7}
    r=json.load(urllib.request.urlopen(urllib.request.Request(f"http://127.0.0.1:{PORT}/v1/chat/completions",json.dumps(b).encode(),{"Content-Type":"application/json"}),timeout=900))
    t=r["timings"]; d=t.get("draft_n") or 0
    return r["choices"][0]["message"].get("content") or "",dict(prompt=t["prompt_n"],cached=t.get("cache_n"),prefill=round(t["prompt_per_second"],1),gen=t["predicted_n"],tps=round(t["predicted_per_second"],1),accept=round(t.get("draft_n_accepted",0)/d,3) if d else None)
def docs(k,chars):
    fs=sorted(x for x in os.listdir("/srv/ai/docs/adr") if x.endswith(".md")); fs=fs[k%len(fs):]+fs[:k%len(fs)]
    return "".join(open("/srv/ai/docs/adr/"+f).read() for f in fs)[:chars]
try:
    t0=time.time()
    while True:
        if p.poll() is not None: raise RuntimeError("server exited while loading")
        try:
            if json.load(urllib.request.urlopen(f"http://127.0.0.1:{PORT}/health",timeout=2))["status"]=="ok": break
        except (OSError,KeyError): pass
        if time.time()-t0>240: raise RuntimeError("load timeout")
        time.sleep(1)
    out(event="loaded",s=round(time.time()-t0,1),vram=vram())
    ask([{"role":"user","content":"hi"}],8)
    for lab,q,n,temp in [("story","Write a 400-word story about a lighthouse keeper.",600,.7),("code","Write a Python module with an LRU cache class, a TTL cache class and unit tests for both. Code only.",900,.2),("tool-json","List the 40 largest countries as a JSON array of objects with name, capital, continent and approx_population.",900,0)]:
        _,r=ask([{"role":"user","content":q}],n,temp); out(test=lab,**r)
    for k in range(rounds):
        m=[{"role":"user","content":docs(k*5,60000)+"\n\nWrite a detailed, structured summary of the text above, at least 1200 words."}]
        a,r=ask(m,1600); out(test=f"long{k}",**r)
        m+=[{"role":"assistant","content":a},{"role":"user","content":"Now turn that into a runbook with numbered steps and example shell commands."}]
        _,r=ask(m,700); out(test=f"follow{k}",vram=vram(),**r)
    out(event="PASS")
except Exception as e:
    time.sleep(2); L=open(log.name,errors="replace").read().splitlines()
    out(event="FAIL",err=repr(e)[:200],exit=p.poll(),log=[x[:260] for x in L if any(w in x.lower() for w in ("error","fail","illegal","abort","out of memory"))][-10:])
finally:
    p.send_signal(signal.SIGTERM)
    try: p.wait(40)
    except subprocess.TimeoutExpired: p.kill()
