import json, time, urllib.request, base64, subprocess
U = "http://127.0.0.1:8095/v1/chat/completions"
def call(body):
    t = time.time()
    r = json.load(urllib.request.urlopen(urllib.request.Request(U, json.dumps(body).encode(), {"Content-Type": "application/json"}), timeout=600))
    return r, time.time() - t
def show(name, r, dt):
    m = r["choices"][0]["message"]; u = r["usage"]; tm = r.get("timings", {})
    print(f"== {name}: {dt:.1f}s  completion={u['completion_tokens']} reasoning_chars={len(m.get('reasoning_content') or '')} "
          f"tg={tm.get('predicted_per_second',0):.1f} t/s  draft_acc={tm.get('draft_n_accepted')}/{tm.get('draft_n')}")
    print("   ", (m.get("content") or "")[:300].replace("\n", " "), m.get("tool_calls") and json.dumps(m["tool_calls"])[:300])
base = {"model": "qwen4", "max_tokens": 4000}
q = "A train leaves at 14:35 and arrives at 18:10 the same day. How long is the trip in minutes? Answer briefly."
r, dt = call({**base, "messages": [{"role": "user", "content": q}], "chat_template_kwargs": {"enable_thinking": False}, "temperature": 0.7, "top_p": 0.8, "top_k": 20, "presence_penalty": 1.5}); show("think off", r, dt)
r, dt = call({**base, "messages": [{"role": "user", "content": q}], "temperature": 1.0, "top_p": 0.95, "top_k": 20}); show("think default(high)", r, dt)
tools = [{"type": "function", "function": {"name": "get_weather", "description": "Get current weather", "parameters": {"type": "object", "properties": {"city": {"type": "string"}, "unit": {"type": "string", "enum": ["c", "f"]}}, "required": ["city"]}}}]
r, dt = call({**base, "messages": [{"role": "user", "content": "What's the weather in Raleigh in fahrenheit?"}], "tools": tools, "tool_choice": "auto", "chat_template_kwargs": {"reasoning_effort": "low"}}); show("tool call", r, dt)
img = "/srv/ai/tmp/cu48_imgs.png"
b64 = base64.b64encode(open(img, "rb").read()).decode()
r, dt = call({**base, "messages": [{"role": "user", "content": [{"type": "text", "text": "Describe the two images in one sentence each."}, {"type": "image_url", "image_url": {"url": "data:image/png;base64," + b64}}]}], "chat_template_kwargs": {"enable_thinking": False}}); show("vision", r, dt)
