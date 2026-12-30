#!/usr/bin/env python3
"""Make starting pictures for scenes with Krea 2 (text to image, or Identity Edit from photos), from a small jobs file.

  PY=/srv/ai/venvs/comfyui-048/bin/python
  $PY scripts/krea_start.py show  jobs.json                          # check files and LoRAs, print every prompt; no GPU
  $PY scripts/krea_start.py make  jobs.json [--only a,b] [--batch 4] # new pictures (added to the ones already there)
  $PY scripts/krea_start.py list  jobs.json
  $PY scripts/krea_start.py pick  jobs.json s04_new 2 [--to refs/start_s04.png]   # copy picture 2 next to the plan
  $PY scripts/krea_start.py loras [text]                             # LoRAs that fit Krea 2

Job kinds: `text` (text to image: the person comes from a character LoRA), `new` (one person's photo, the prompt describes
the scene), `insert` (scene picture, then person), `pair` (person A, then person B), `plate` (an empty scene from text).
See docs/krea-start-frames.md for the file format.
"""
import argparse, functools, glob, json, math, os, re, shutil, struct, sys, time, urllib.error, zlib

import h3_trailer as h3

ROOT = h3.ROOT
LORAS = f'{ROOT}/comfyui/models/loras'
KINDS = {'text': 0, 'new': 1, 'insert': 2, 'pair': 2, 'plate': 0}
# The owner's krea2_identity_edit workflow. `boost` pulls harder toward the person, `scene_boost` toward the scene picture.
DEFAULTS = {'instance': 'open', 'aspect': '16:9', 'megapixels': 1.0, 'batch': 4, 'loras': [], 'steps': 10, 'boost': 4.0,
            'scene_boost': 1.0, 'scheduler': 'simple', 'grounding_px': 768, 'ref_max_px': 768, 'identity_strength': 1.0,
            'identity_lora': 'krea/krea2_identity_edit_v1_2.safetensors', 'model': 'krea2/krea2_turbo_bf16.safetensors'}
# Where a kind needs something else. text: the owner's Krea-2-Turbo-T2I-LoRA workflow. insert: at 768 the room is redrawn with
# another framing; at full size it stays put
KIND_DEFAULTS = {'text': {'steps': 12, 'scheduler': 'beta'}, 'insert': {'ref_max_px': 0}}
PER_JOB = ('aspect', 'megapixels', 'batch', 'steps', 'scheduler', 'boost', 'scene_boost', 'grounding_px', 'ref_max_px',
           'identity_strength', 'identity_lora')


def header(f):
    with open(f, 'rb') as fh:
        return json.loads(fh.read(struct.unpack('<Q', fh.read(8))[0]))


@functools.lru_cache(None)
def model_layers():
    names = {k.removesuffix('.weight') for k in header(f"{ROOT}/comfyui/models/diffusion_models/{DEFAULTS['model']}")}
    return names | {'lora_unet_' + n.replace('.', '_') for n in names}


def fits_krea(f):
    """Do most of the layers this LoRA changes exist in Krea 2?"""
    try:
        keys = [k for k in header(f) if k != '__metadata__']
    except (OSError, ValueError, struct.error):
        return False
    if any('.attn.to_gate.' in k for k in keys):  # diffusers names; only Krea 2 has this layer
        return True
    names = {re.sub(r'^(diffusion_model|transformer|base_model\.model)\.', '',
                    re.sub(r'\.(lora_(A|B|down|up)(\.default)?(\.weight)?|alpha|lokr_\w+|diff(_b)?|dora_scale)$', '', k)) for k in keys}
    return bool(names) and sum(n in model_layers() for n in names) > len(names) / 2


def all_loras():
    return sorted(os.path.relpath(f, LORAS) for f in glob.glob(f'{LORAS}/**/*.safetensors', recursive=True))


def find_lora(name):
    """A path under loras/, a file name, or any part of one that matches a single Krea 2 LoRA."""
    files = all_loras()
    if name in files:
        hits = [name]
    else:
        low = name.lower().removesuffix('.safetensors')
        exact = [f for f in files if os.path.basename(f).lower() == low + '.safetensors']
        hits = [f for f in exact or [f for f in files if low in f.lower()] if fits_krea(f'{LORAS}/{f}')] or exact
    if len(hits) != 1:
        sys.exit(f'LoRA "{name}": ' + ('no Krea 2 LoRA matches' if not hits else 'several match, name one of:\n  ' + '\n  '.join(hits)))
    if not fits_krea(f'{LORAS}/{hits[0]}'):
        sys.exit(f'LoRA "{hits[0]}" is not for Krea 2 (video LoRAs do not work here)')
    return hits[0]


def lora_list(entries):
    out = []
    for e in entries:
        e = {'name': e} if isinstance(e, str) else e
        out.append((find_lora(e['name']), float(e.get('strength', 1.0))))
    return out


def size(aspect, mp):
    m = re.match(r'(\d+(?:\.\d+)?):(\d+(?:\.\d+)?)', aspect)
    if not m:
        sys.exit(f'aspect "{aspect}": write it like 16:9')
    if not 0.25 <= mp <= 2:
        sys.exit(f'megapixels {mp}: use 0.25-2 (above 2, people and objects get doubled)')
    w, h = float(m[1]), float(m[2])
    s = math.sqrt(mp * 1024 * 1024 / (w * h))
    return round(w * s / 16) * 16, round(h * s / 16) * 16


def load(path, a):
    p = json.load(open(path))
    p['base'] = os.path.dirname(os.path.abspath(path))
    given = set(p)  # set at the top of the file: wins over what a kind needs
    for k, v in DEFAULTS.items():
        p.setdefault(k, v)
    if not re.fullmatch(r'[A-Za-z0-9_-]+', p.get('name', '')):
        sys.exit('"name" is missing or has characters other than letters, digits, _ and -')
    if p['instance'] not in h3.INSTANCES:
        sys.exit(f"instance must be one of {', '.join(h3.INSTANCES)}")
    _, ind, outd = h3.INSTANCES[p['instance']]
    p['rel'] = f"kreastart/{p['name']}"
    p['input'], p['output'] = f"{ROOT}/comfyui/{ind}/{p['rel']}", f"{ROOT}/comfyui/{outd}/{p['rel']}"
    seen = set()
    for j in p.get('jobs') or sys.exit('no jobs in the file'):
        jid = j.get('id', '')
        if not re.fullmatch(r'[A-Za-z0-9_-]+', jid) or jid in seen:
            sys.exit(f'job id "{jid}" is missing, used twice, or has characters other than letters, digits, _ and -')
        seen.add(jid)
        for k, v in KIND_DEFAULTS.get(j.get('kind'), {}).items():
            if k not in given:
                j.setdefault(k, v)
        for k in PER_JOB:
            j.setdefault(k, p[k])
        j.setdefault('images', [])
        if j.get('kind') not in KINDS:
            sys.exit(f"job {jid}: kind must be one of {', '.join(KINDS)}")
        if len(j['images']) != KINDS[j['kind']]:
            sys.exit(f"job {jid}: kind {j['kind']} takes {KINDS[j['kind']]} picture(s), got {len(j['images'])}")
        if not j.get('prompt', '').strip():
            sys.exit(f'job {jid}: no prompt')
        if getattr(a, 'batch', None):
            j['batch'] = a.batch
        if not 1 <= int(j['batch']) <= 32:
            sys.exit(f'job {jid}: batch must be 1-32')
        j['wh'] = size(j['aspect'], float(j['megapixels']))
        j['stack'] = lora_list(p['loras'] + j.get('loras', []))
    for j in p['jobs']:
        for ref in j['images']:
            if ref.startswith('@') and split_ref(ref)[0] not in seen:
                sys.exit(f"job {j['id']}: {ref} points to a job that isn't in the file")
            if not ref.startswith('@') and not os.path.isfile(full(p, ref)):
                sys.exit(f"job {j['id']}: missing picture {full(p, ref)}")
    only = [x for x in (getattr(a, 'only', None) or '').split(',') if x]
    if set(only) - seen:
        sys.exit(f"--only: no job {', '.join(sorted(set(only) - seen))}")
    p['sel'] = [j for j in p['jobs'] if not only or j['id'] in only]
    return p


def full(p, f):
    return os.path.normpath(os.path.join(p['base'], os.path.expanduser(f)))


def pictures(p, jid):
    """{number: file} of the pictures a job has made."""
    out = {}
    for f in glob.glob(f"{p['output']}/{jid}_*.png"):
        m = re.fullmatch(re.escape(jid) + r'_(\d+)_s\d+_\d+_\.png', os.path.basename(f))
        if m:
            out[int(m[1])] = f
    return dict(sorted(out.items()))


def split_ref(ref):
    jid, _, n = ref[1:].partition(':')
    return jid, int(n) if n.isdigit() else None


def picture(p, ref):
    """A file, or "@job:2" for picture 2 of another job."""
    if not ref.startswith('@'):
        return full(p, ref)
    jid, n = split_ref(ref)
    pics = pictures(p, jid)
    if n is None:
        sys.exit(f'{ref}: say which picture, e.g. @{jid}:1 (there: {", ".join(map(str, pics)) or "none yet"})')
    return pics.get(n) or sys.exit(f'{ref}: that picture does not exist yet, make {jid} first')


def graph(p, j, n, seed):
    w, hh = j['wh']
    g = {'unet': {'class_type': 'UNETLoader', 'inputs': {'unet_name': p['model'], 'weight_dtype': 'default'}},
         'clip': {'class_type': 'CLIPLoader', 'inputs': {'clip_name': 'qwen3vl_4b_fp8_scaled.safetensors', 'type': 'krea2', 'device': 'default'}},
         'vae': {'class_type': 'VAELoader', 'inputs': {'vae_name': 'qwen_image_vae.safetensors'}},
         'lat': {'class_type': 'EmptySD3LatentImage', 'inputs': {'width': w, 'height': hh, 'batch_size': 1}}}
    model, clip = ['unet', 0], ['clip', 0]
    for i, (f, s) in enumerate(j['stack']):
        g[f'lora{i}'] = {'class_type': 'LoraLoader', 'inputs': {
            'model': model, 'clip': clip, 'lora_name': f, 'strength_model': s, 'strength_clip': s}}
        model, clip = [f'lora{i}', 0], [f'lora{i}', 1]
    if not j['images']:
        for k, t in (('pos', j['prompt']), ('neg', '')):
            g[k] = {'class_type': 'CLIPTextEncode', 'inputs': {'clip': clip, 'text': t}}
    else:
        g['identity'] = {'class_type': 'LoraLoaderModelOnly', 'inputs': {
            'model': model, 'lora_name': j['identity_lora'], 'strength_model': float(j['identity_strength'])}}
        names = []
        for i, ref in enumerate(j['images']):
            src = picture(p, ref)
            names.append(f"{j['id']}_{i + 1}{os.path.splitext(src)[1].lower()}")
            os.makedirs(p['input'], exist_ok=True)
            shutil.copyfile(src, f"{p['input']}/{names[-1]}")
            g[f'img{i}'] = {'class_type': 'LoadImage', 'inputs': {'image': f"{p['rel']}/{names[-1]}"}}
        for k, t in (('pos', j['prompt']), ('neg', '')):
            g[k] = {'class_type': 'Krea2EditGroundedEncode', 'inputs': {
                'clip': clip, 'prompt': t, 'grounding_px': int(j['grounding_px']), 'system_prompt': '', 'image': ['img0', 0]}}
            if len(names) == 2:
                g[k]['inputs']['image_b'] = ['img1', 0]
        g['patch'] = {'class_type': 'Krea2EditModelPatch', 'inputs': {
            'model': ['identity', 0], 'vae': ['vae', 0], 'source_image': [f'img{len(names) - 1}', 0], 'fit_mode': 'fit',
            'ref_boost': float(j['boost']), 'ref_boost_a': float(j['boost'] if j['kind'] == 'pair' else j['scene_boost']),
            'ref_boost_mode': 'multiplier', 'ref_boost_ramp_pivot': 0.6, 'ref_boost_ramp_width': 0.5, 'ref_boost_floor': 0.15,
            'ref_max_px': int(j['ref_max_px'])}}
        if len(names) == 2:  # the patch node puts source_image last; the encoder reads image first. Same order in both
            g['patch']['inputs']['source_image_b'] = ['img0', 0]
        model = ['patch', 0]
    g['sample'] = {'class_type': 'KSampler', 'inputs': {
        'model': model, 'positive': ['pos', 0], 'negative': ['neg', 0], 'latent_image': ['lat', 0], 'seed': seed,
        'steps': int(j['steps']), 'cfg': 1.0, 'sampler_name': 'euler', 'scheduler': j['scheduler'], 'denoise': 1.0}}
    g['decode'] = {'class_type': 'VAEDecode', 'inputs': {'samples': ['sample', 0], 'vae': ['vae', 0]}}
    g['save'] = {'class_type': 'SaveImage', 'inputs': {
        'images': ['decode', 0], 'filename_prefix': f"{p['rel']}/{j['id']}_{n:03d}_s{seed}"}}
    return g


def cmd_show(p, a):
    for j in p['sel']:
        print(f"\n## {j['id']}" + (f" (shot {j['shot']})" if j.get('shot') else ''))
        print(f"{j['kind']}, {j['wh'][0]}x{j['wh'][1]}, {j['batch']} picture(s), {len(pictures(p, j['id']))} made so far")
        for i, ref in enumerate(j['images']):
            role = {'new': ['person'], 'insert': ['scene', 'person'], 'pair': ['person A', 'person B']}[j['kind']][i]
            print(f'  picture {i + 1} = {role}: {ref}')
        for f, s in j['stack']:
            print(f'  LoRA {f} at {s:g}')
        if j['kind'] == 'text' and not j['stack']:
            print('  no LoRA: the people will be strangers')
        print(f"\n{j['prompt'].strip()}")


def cmd_make(p, a):
    bad = 0
    for j in p['sel']:
        base = int(j['seed']) if 'seed' in j else zlib.crc32(f"{p['name']}/{j['id']}".encode())
        first = max(pictures(p, j['id']), default=0) + 1
        for n in range(first, first + int(j['batch'])):
            t = time.time()
            try:
                ok, err = h3.render(p, graph(p, j, n, base + n - 1))
            except urllib.error.HTTPError as e:
                body = e.read().decode(errors='replace')[:600]
                sys.exit(f"ComfyUI ({p['instance']}) said {e.code}" + (' (the card is reserved, see gpu_lease.py status)' if e.code == 503 else '') + f': {body}')
            except urllib.error.URLError as e:
                sys.exit(f"ComfyUI ({p['instance']}) is not reachable: {e.reason}")
            bad += not ok
            print(f"{j['id']} {n}: {'OK' if ok else 'FAILED ' + err} {time.time() - t:.0f}s {pictures(p, j['id']).get(n, '')}", flush=True)
    sheet(p)
    if bad:
        sys.exit(f'{bad} picture(s) failed')


def sheet(p):
    from PIL import Image, ImageDraw, ImageFont
    rows = [(j['id'], list(pictures(p, j['id']).items())) for j in p['sel']]
    cells = [(jid, n, f) for jid, r in rows for n, f in r]
    if not cells:
        return
    font, cols, w = ImageFont.truetype(h3.FONT, 20), 4, 480
    lines = [r[i:i + cols] for r in ([(jid, n, f) for n, f in x] for jid, x in rows) for i in range(0, len(r), cols)]
    ims = {f: Image.open(f).convert('RGB') for _, _, f in cells}
    hs = [max(round(ims[f].height * w / ims[f].width) for _, _, f in l) + 30 for l in lines]
    out = Image.new('RGB', (w * max(map(len, lines)), sum(hs)), 'black')
    draw, y = ImageDraw.Draw(out), 0
    for l, h in zip(lines, hs):
        for x, (jid, n, f) in enumerate(l):
            draw.text((x * w + 8, y + 3), f'{jid}  {n}', fill='yellow', font=font)
            out.paste(ims[f].resize((w, round(ims[f].height * w / ims[f].width))), (x * w, y + 30))
        y += h
    out.save(f"{p['output']}/sheet.jpg", quality=90)
    print(f"sheet: {p['output']}/sheet.jpg")


def cmd_list(p, a):
    for j in p['sel']:
        for n, f in pictures(p, j['id']).items():
            print(f"{j['id']} {n}  {f}")


def cmd_pick(p, a):
    j = next((j for j in p['jobs'] if j['id'] == a.job), None) or sys.exit(f'no job {a.job}')
    src = pictures(p, a.job).get(a.number) or sys.exit(f'{a.job} has no picture {a.number}')
    dst = full(p, a.to or f"refs/start_{j.get('shot') or a.job}.png")
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    shutil.copyfile(src, dst)
    print(f'{dst}\nin plan.json, shot {j.get("shot", "?")}: "start_frame": "{os.path.relpath(dst, p["base"])}"')


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest='cmd', required=True)
    for c in ('show', 'make', 'list', 'pick'):
        s = sub.add_parser(c)
        s.add_argument('jobs')
        if c in ('show', 'make', 'list'):
            s.add_argument('--only', help='job ids, comma-separated')
        if c in ('show', 'make'):
            s.add_argument('--batch', type=int, help='pictures per prompt, instead of the number in the file')
        if c == 'pick':
            s.add_argument('job')
            s.add_argument('number', type=int)
            s.add_argument('--to', help='where to copy it, relative to the jobs file')
    s = sub.add_parser('loras')
    s.add_argument('text', nargs='?', default='')
    a = ap.parse_args()
    if a.cmd == 'loras':
        print('\n'.join(f for f in all_loras() if a.text.lower() in f.lower() and fits_krea(f'{LORAS}/{f}')))
        return
    globals()['cmd_' + a.cmd](load(a.jobs, a), a)


if __name__ == '__main__':
    main()
