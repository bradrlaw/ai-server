#!/usr/bin/env python3
"""bench.py LABEL -> speed/vision/RAM probe of the server on :8095; appends JSON to results.jsonl."""
import json, os, subprocess, sys, time, urllib.request
URL = "http://127.0.0.1:8095"
label = sys.argv[1]
wiki = open("/srv/ai/src/llama.cpp/wikitext-2-raw/wiki.test.raw").read()
def post(path, body, timeout=900):
    r = urllib.request.Request(URL + path, json.dumps(body).encode(), {"Content-Type": "application/json"})
    return json.loads(urllib.request.urlopen(r, timeout=timeout).read())
def chat(content, mt, **kw):
    b = {"model": "qwen4", "max_tokens": mt, "messages": [{"role": "user", "content": content}],
         "reasoning_effort": "none", "cache_prompt": False, "temperature": 0, **kw}
    return post("/v1/chat/completions", b)
out = {"label": label, "t": time.strftime("%FT%TZ", time.gmtime())}
# decode: short prompt, 512 tokens, 3 reps (code + prose)
for kind, p in [("code", "Write a Python module implementing a thread-safe LRU cache with TTL expiry, full docstrings and unit tests."),
                ("prose", "Write a detailed 600-word essay on the history of the printing press.")]:
    d = []
    for _ in range(3):
        r = chat(p, 512, ignore_eos=True)
        d.append(r["timings"]["predicted_per_second"])
    out[f"decode_{kind}"] = sorted(d)[1]
# prefill at ~8K / ~32K / ~100K tokens (chars/4 approx), 1 generated token... use 16 tokens
for n in (8000, 32000, 100000):
    txt = wiki[: n * 4]
    r = chat("Summarise in one line:\n" + txt, 16)
    out[f"prefill_{n//1000}k"] = round(r["timings"]["prompt_per_second"], 1)
    out[f"prompt_n_{n//1000}k"] = r["timings"]["prompt_n"]
# vision (base64 inline)
import base64, io
try:
    from PIL import Image, ImageDraw
    im = Image.new("RGB", (256, 256), "white"); ImageDraw.Draw(im).polygon([(128, 30), (30, 220), (226, 220)], fill="green")
    buf = io.BytesIO(); im.save(buf, "PNG")
    r = chat([{"type": "text", "text": "Shape and colour? Two words."},
              {"type": "image_url", "image_url": {"url": "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode()}}], 20)
    out["vision"] = r["choices"][0]["message"]["content"].strip()
except Exception as e:
    out["vision"] = f"ERR {e}"
# memory
pid = subprocess.run(["pgrep", "-f", "port 8095"], capture_output=True, text=True).stdout.split()[0]
st = open(f"/proc/{pid}/status").read()
out["rss_gb"] = round(int([l for l in st.splitlines() if l.startswith("VmRSS")][0].split()[1]) / 1e6, 1)
out["vram_idx2_mib"] = int(subprocess.run(["nvidia-smi", "-i", "2", "--query-gpu=memory.used", "--format=csv,noheader,nounits"],
                                          capture_output=True, text=True, env={**os.environ, "CUDA_DEVICE_ORDER": "PCI_BUS_ID"}).stdout.strip())
print(json.dumps(out))
open("results.jsonl", "a").write(json.dumps(out) + "\n")
