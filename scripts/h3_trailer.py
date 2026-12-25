#!/usr/bin/env python3
"""Multi-shot MiniMax-H3 trailer pipeline: script -> cloned-voice lines -> locked-voice shots -> foley -> cut.

Run with the ComfyUI venv (it has faster-whisper, WavLM and soundfile for `review`):

  PY=/srv/ai/venvs/comfyui-048/bin/python
  $PY scripts/h3_trailer.py init   plan.json          # check the plan, copy refs, print the shot table
  $PY scripts/h3_trailer.py tts    plan.json [--only s01,s03] [--redo]
  $PY scripts/h3_trailer.py review plan.json --stage tts    # words heard + voice match per line
  $PY scripts/h3_trailer.py shots  plan.json [--only s03] [--redo]
  $PY scripts/h3_trailer.py foley  plan.json [--only s03]  # new effects for the current take (no re-render)
  $PY scripts/h3_trailer.py review plan.json --stage shots  # words heard in the mixed shot + contact sheet
  $PY scripts/h3_trailer.py assemble plan.json
  $PY scripts/h3_trailer.py status plan.json
  $PY scripts/h3_trailer.py graph  plan.json s01      # print one shot's ComfyUI API graph

Every voiced shot gets its own TTS line (ChatterBox on the Titan X, scripts/tts_clone.py). The line is padded to an
H3 length (5 + 17k frames at 24 fps) and locked into the shot's audio latent, so H3 lip-syncs to it and cannot
change the voice. Shots without a line are locked to silence, so H3 never invents speech. MMAudio then makes several
takes of the effects from the rendered frames (faces blacked out, or lips give murmur instead of footsteps); the
cleanest one whose timing agrees with the picture is used. Each room gets one steady synthetic tone over the whole
cut. Every level is a constant gain (h3_sound.py). See docs/h3-trailer.md for the plan format.
"""
import argparse, glob, json, math, os, re, shutil, subprocess, sys, time, urllib.request, wave, zlib

ROOT = '/srv/ai'
WORK = f'{ROOT}/var/h3-trailer/projects'
INSTANCES = {'open': ('http://127.0.0.1:8188', 'input-open', 'output-open'),
             'secure': ('http://127.0.0.1:8189', 'input-secure', 'output-secure')}
TTS_PY = f'{ROOT}/venvs/tts-chatterbox/bin/python'
TTS_SCRIPT = f'{ROOT}/scripts/tts_clone.py'
FPS, SR = 24, 44100
FACE_MODEL = f'{ROOT}/comfyui/models/ultralytics/bbox/face_yolov8m.pt'
MAX_FRAMES = 245  # ~10 s; longer lines should be split over two shots
TURBO = {'8step': 'h3/minimax_h3_ref2v_turbo_8step_v1.0_768p_comfyui_resized_avg_rank_64_bf16.safetensors',
         '4step': 'h3/minimax_h3_ref2v_turbo_4step_v0.1_comfyui_bf16.safetensors'}
DEFAULTS = {'instance': 'open', 'aspect': '16:9 (Widescreen)', 'megapixels': 0.4, 'turbo': '8step',
            'lead': 0.25, 'tail': 0.5, 'shot_seconds': 3.0, 'voice_lufs': -24, 'fx_db': -34, 'fx_db_no_line': -28, 'room_db': -57,
            'fx_candidates': 4, 'rooms': {},
            'foley_negative': 'speech, talking, voice, singing, music, narration, static, hiss, white noise, crackle',
            'style': 'Cinematic trailer look, realistic skin, natural lip sync.',
            'language': 'English', 'loudness': -16, 'fade': 0.4}


# ---------------------------------------------------------------- plan

def load_plan(path):
    p = json.load(open(path))
    base = os.path.dirname(os.path.abspath(path))
    for k, v in DEFAULTS.items():
        p.setdefault(k, v)
    if not re.fullmatch(r'[A-Za-z0-9_-]+', p.get('name', '')):
        sys.exit('plan.name must be letters, digits, _ or -')
    if p['instance'] not in INSTANCES:
        sys.exit(f"instance must be one of {list(INSTANCES)}")
    if p['turbo'] not in TURBO:
        sys.exit(f"turbo must be one of {list(TURBO)}")
    chars = p.setdefault('characters', {})
    for cid, c in chars.items():
        c['refs'] = [abspath(base, r) for r in c.get('refs', [])]
        if not 1 <= len(c['refs']) <= 6:
            sys.exit(f'character {cid}: give 1-6 ref images')
        if c.get('voice_sample'):
            c['voice_sample'] = abspath(base, c['voice_sample'])
        c.setdefault('who', 'the person')
        for f in c['refs'] + ([c['voice_sample']] if c.get('voice_sample') else []):
            if not os.path.isfile(f):
                sys.exit(f'character {cid}: missing file {f}')
    seen = set()
    for s in p.get('shots', []):
        if not re.fullmatch(r'[A-Za-z0-9_-]+', s.get('id', '')) or s['id'] in seen:
            sys.exit(f"shot id {s.get('id')!r} missing, duplicate or not [A-Za-z0-9_-]")
        seen.add(s['id'])
        s.setdefault('type', 'shot')
        if s['type'] == 'title':
            continue
        s.setdefault('characters', [s['speaker']] if s.get('speaker') else [])
        for cid in s['characters']:
            if cid not in chars:
                sys.exit(f"shot {s['id']}: unknown character {cid}")
        if s.get('line'):
            spk = s.get('speaker') or (s['characters'][0] if len(s['characters']) == 1 else None)
            if not spk or not chars[spk].get('voice_sample'):
                sys.exit(f"shot {s['id']}: a line needs a speaker with a voice_sample")
            s['speaker'] = spk
            if spk not in s['characters']:
                s['characters'].append(spk)
        s.setdefault('sound', 'lock')
        if s.get('room') and s['room'] not in p['rooms']:
            sys.exit(f"shot {s['id']}: room {s['room']!r} is not in plan.rooms")
        if s['sound'] not in ('lock', 'native'):
            sys.exit(f"shot {s['id']}: sound must be lock or native")
        if s['sound'] == 'native' and s.get('line'):
            sys.exit(f"shot {s['id']}: a line always locks the voice; drop sound: native")
        s.setdefault('seed', zlib.crc32(s['id'].encode()) % 10**6)
    if 'music' in p and p['music'].get('file'):
        p['music']['file'] = abspath(base, p['music']['file'])
    p['_path'] = os.path.abspath(path)
    return p


def abspath(base, f):
    return f if os.path.isabs(f) else os.path.normpath(os.path.join(base, f))


def dirs(p):
    _, ind, outd = INSTANCES[p['instance']]
    rel = f"h3trailer/{p['name']}"
    d = {'work': f"{WORK}/{p['name']}", 'rel': rel,
         'input': f'{ROOT}/comfyui/{ind}/{rel}', 'output': f'{ROOT}/comfyui/{outd}/{rel}'}
    for k in ('work', 'input', 'output'):
        os.makedirs(d[k], exist_ok=True)
    os.makedirs(f"{d['work']}/tts", exist_ok=True)
    return d


def snap(frames):
    return 5 + 17 * max(0, math.ceil((frames - 5) / 17))


def wav_seconds(f):
    with wave.open(f) as w:
        return w.getnframes() / w.getframerate()


def shot_frames(p, s, d):
    if s.get('frames'):
        return snap(int(s['frames']))
    if s.get('line'):
        t = f"{d['work']}/tts/{s['id']}.wav"
        if not os.path.isfile(t):
            return None
        return snap(math.ceil((p['lead'] + wav_seconds(t) + p['tail']) * FPS))
    return snap(round(float(s.get('seconds', p['shot_seconds'])) * FPS))


def ref_names(p, cid):
    return [f'{cid}_{i + 1}{os.path.splitext(r)[1].lower()}' for i, r in enumerate(p['characters'][cid]['refs'])]


def takes(d, sid):
    return sorted(glob.glob(f"{d['output']}/{sid}_*_.mp4"))


def current_take(p, d, s):
    t = takes(d, s['id'])
    if not t:
        return None
    if s.get('take'):
        hit = [f for f in t if f.endswith(f"_{int(s['take']):05d}_.mp4")]
        return hit[0] if hit else None
    return t[-1]


# ---------------------------------------------------------------- init / tts

def cmd_init(p, a):
    d = dirs(p)
    for cid in p['characters']:
        for src, name in zip(p['characters'][cid]['refs'], ref_names(p, cid)):
            shutil.copyfile(src, f"{d['input']}/{name}")
    json.dump({k: v for k, v in p.items()}, open(f"{d['work']}/plan.resolved.json", 'w'), indent=1)
    cmd_status(p, a)


def cmd_tts(p, a):
    d = dirs(p)
    only = set(a.only.split(',')) if a.only else None
    by_voice = {}
    for s in p['shots']:
        if s['type'] != 'shot' or not s.get('line') or (only and s['id'] not in only):
            continue
        out = f"{d['work']}/tts/{s['id']}.wav"
        if os.path.isfile(out) and not a.redo:
            continue
        t = dict(s.get('tts', {}), id=s['id'], text=s['line'])
        t.setdefault('seed', s['seed'])
        by_voice.setdefault(s['speaker'], []).append(t)
    if not by_voice:
        print('tts: nothing to do')
    for cid, lines in by_voice.items():
        c = p['characters'][cid]
        lf = f"{d['work']}/tts/lines_{cid}.json"
        json.dump(lines, open(lf, 'w'), indent=1)
        cmd = [TTS_PY, TTS_SCRIPT, '--sample', c['voice_sample'], '--lines', lf, '--out-dir', f"{d['work']}/tts"]
        for k in ('exaggeration', 'cfg', 'temperature'):
            if k in c.get('tts', {}):
                cmd += [f'--{k}', str(c['tts'][k])]
        print(f'tts: {cid}: {len(lines)} line(s) on the Titan X', flush=True)
        subprocess.run(cmd, check=True)
    for s in p['shots']:
        if s['type'] == 'shot':
            prepare_audio(p, s, d)
    cmd_status(p, a)


def prepare_audio(p, s, d):
    """Write the padded lock track (line or silence) into the ComfyUI input dir. Returns its relative name."""
    if s['sound'] == 'native':
        return None
    frames = shot_frames(p, s, d)
    if frames is None:
        return None
    dur = frames / FPS
    out = f"{d['input']}/{s['id']}.wav"
    if s.get('line'):
        src = f"{d['work']}/tts/{s['id']}.wav"
        lead = int(p['lead'] * 1000)
        af = f'adelay={lead}|{lead},apad,atrim=0:{dur:.4f}'
        cmd = ['ffmpeg', '-v', 'error', '-y', '-i', src, '-af', af, '-ac', '2', '-ar', str(SR), out]
    else:
        cmd = ['ffmpeg', '-v', 'error', '-y', '-f', 'lavfi', '-i', f'anullsrc=r={SR}:cl=stereo', '-t', f'{dur:.4f}', out]
    subprocess.run(cmd, check=True)
    return f"{d['rel']}/{s['id']}.wav"


# ---------------------------------------------------------------- graph

def prompt_text(p, s):
    """MiniMax's full-reference format. The spoken line must be in <d> with a speaker ID: with plain quotes H3 often
    leaves the mouth shut, whatever the locked voice says."""
    cids, n, subj, keep = s['characters'], 1, [], []
    for i, cid in enumerate(cids, 1):
        c = p['characters'][cid]
        k = len(c['refs'])
        pics = ', '.join(f'<Picture {x}>' for x in range(n, n + k))
        same = ' (the same person from different angles)' if k > 1 else ''
        desc = f", {c['description']}" if c.get('description') else ''
        subj.append(f"<Subject {i}> is {c['who']} shown in {pics}{same}{desc}.")
        keep.append(f'<Subject {i}> (appears in [Shot 1]): fully_preserved - the face, hair and build match the pictures.')
        n += k
    scene = s['scene'].strip().rstrip('.') + '.'
    if len(cids) == 1:
        scene = '<Subject 1> ' + scene
    elif scene:
        scene = scene[0].upper() + scene[1:]
    shot = f'[Shot 1] {scene}'
    if s.get('line'):
        i = cids.index(s['speaker']) + 1
        lang = s.get('language', p['language'])
        shot += (f' The face and mouth of <Subject {i}> are clearly visible. <Subject {i}> (S1) speaks on camera and says, '
                 f"<d>[{lang}] {s['line'].strip()}</d> The lips and jaw of <Subject {i}> move with every word, "
                 'and the mouth rests in the pauses.')
    elif s['sound'] == 'lock' and cids:
        shot += ' Nobody speaks and all lips stay closed.'
    room = p['rooms'].get(s.get('room'), 'quiet room tone').strip().rstrip('.')
    out = []
    if subj:
        out.append('subject_definitions:\n' + '\n'.join(subj))
    out.append(f'summary:\n[reference generation] {scene}')
    if keep:
        out.append('retention_analysis:\n' + '\n'.join(keep))
    out.append(f"detailed_description:\n{p['style']}\n{shot}")
    out.append(f'overall_soundscape:\n{room[0].upper() + room[1:]}.')
    out.append('non_diegetic_music:\nN/A')
    return '\n\n'.join(out)


def fx_db(p, s):
    return s.get('fx_db', p['fx_db'] if s.get('line') else p['fx_db_no_line'])


def graph(p, s, d, foley=False):
    """One shot. foley=True adds the effects inside the graph (for the ComfyUI UI); the pipeline makes them in cmd_foley."""
    frames = shot_frames(p, s, d)
    if frames is None:
        sys.exit(f"shot {s['id']}: run tts first")
    if frames > MAX_FRAMES:
        sys.exit(f"shot {s['id']}: {frames} frames (> {MAX_FRAMES}); shorten or split the line")
    g = {
        'frames': {'class_type': 'PrimitiveInt', 'inputs': {'value': frames}},
        'unet': {'class_type': 'H3ModelLoaderAny', 'inputs': {
            'model_name': 'minimax_h3_ref2va_pruned_int8_convrot.safetensors', 'activation_reserve_gb': 0.0}},
        'turbo': {'class_type': 'LoraLoaderModelOnly', 'inputs': {
            'lora_name': TURBO[p['turbo']], 'strength_model': 1.0, 'model': ['unet', 0]}},
        'clip': {'class_type': 'CLIPLoader', 'inputs': {
            'clip_name': 'qwen3vl_32b_minimax_h3_nvfp4_awq.safetensors', 'type': 'minimax', 'device': 'default'}},
        'vvae': {'class_type': 'VAELoader', 'inputs': {'vae_name': 'minimax_h3_video_vae_int8_convrot.safetensors'}},
        'avae': {'class_type': 'VAELoader', 'inputs': {'vae_name': 'minimax_h3_audio_vae_fp32.safetensors'}},
        'res': {'class_type': 'ResolutionSelector', 'inputs': {
            'aspect_ratio': p['aspect'], 'megapixels': float(p['megapixels']), 'multiple': 32}},
        'r2v': {'class_type': 'MiniMaxH3ReferenceToVideo', 'inputs': {
            'prompt': prompt_text(p, s), 'width': ['res', 0], 'height': ['res', 1], 'length': ['frames', 0],
            'ref_image_size': 'match', 'clip': ['clip', 0], 'vae': ['vvae', 0], 'audio_vae': ['avae', 0]}},
        'noise': {'class_type': 'RandomNoise', 'inputs': {'noise_seed': int(s['seed'])}},
        'sampler': {'class_type': 'KSamplerSelect', 'inputs': {'sampler_name': 'res_multistep'}},
        'dec': {'class_type': 'VAEDecode', 'inputs': {'samples': ['sample', 0], 'vae': ['vvae', 0]}},
        'save': {'class_type': 'SaveVideo', 'inputs': {
            'filename_prefix': f"{d['rel']}/{s['id']}", 'format': 'auto', 'codec': 'auto', 'video': ['vid', 0]}},
    }
    model = 'turbo'
    for cid in s['characters']:  # character LoRAs stack on the turbo LoRA
        c = p['characters'][cid]
        if c.get('lora'):
            g[f'lora_{cid}'] = {'class_type': 'LoraLoaderModelOnly', 'inputs': {
                'lora_name': c['lora'], 'strength_model': float(c.get('lora_strength', 1.0)), 'model': [model, 0]}}
            model = f'lora_{cid}'
    if p['turbo'] == '8step':
        g['shift'] = {'class_type': 'MiniMaxH3SigmaShift', 'inputs': {
            'model': [model, 0], 'shift_video': 12.0, 'shift_audio': 3.0}}
        model = 'shift'
        g['sampler']['inputs']['sampler_name'] = 'euler'
        steps, sched = 8, 'beta'
    else:
        steps, sched = 4, 'simple'
    g['guider'] = {'class_type': 'BasicGuider', 'inputs': {'model': [model, 0], 'conditioning': ['r2v', 0]}}
    g['sigmas'] = {'class_type': 'BasicScheduler', 'inputs': {
        'scheduler': sched, 'steps': steps, 'denoise': 1.0, 'model': [model, 0]}}
    g['sample'] = {'class_type': 'SamplerCustomAdvanced', 'inputs': {
        'noise': ['noise', 0], 'guider': ['guider', 0], 'sampler': ['sampler', 0], 'sigmas': ['sigmas', 0],
        'latent_image': ['r2v', 1]}}
    n = 0
    for cid in s['characters']:
        for name in ref_names(p, cid):
            g[f'ref{n}'] = {'class_type': 'LoadImage', 'inputs': {'image': f"{d['rel']}/{name}"}}
            g['r2v']['inputs'][f'ref_images.ref_image_{n}'] = [f'ref{n}', 0]
            n += 1

    if s['sound'] == 'lock':
        track = f"{d['rel']}/{s['id']}.wav"
        if not os.path.isfile(f"{d['input']}/{s['id']}.wav"):
            sys.exit(f"shot {s['id']}: lock track missing, run tts first")
        g['shotno'] = {'class_type': 'PrimitiveInt', 'inputs': {'value': 1}}
        g['split'] = {'class_type': 'GeiruAudioSplitter', 'inputs': {
            'audio_file': track, 'audio_vae': 'minimax_h3_audio_vae_fp32.safetensors',
            'clip_seconds': frames / FPS, 'overlap_frames': 0, 'number_of_clips': 1,
            'split_name': f"h3trailer_{p['name']}_{s['id']}", 'vc_state': json.dumps({'use': 'original'}),
            'edit_state': '{}', 'shot_number': ['shotno', 0], 'clip_frames': ['frames', 0]}}
        g['lock'] = {'class_type': 'LTXVConcatAVLatent', 'inputs': {'video_latent': ['r2v', 1], 'audio_latent': ['split', 1]}}
        g['sample']['inputs']['latent_image'] = ['lock', 0]
        # output 0 is the exact lock track (the shot's slice of the file), not a VAE round trip of it
        audio = 'split'
    else:
        g['deca'] = {'class_type': 'VAEDecodeAudio', 'inputs': {'samples': ['sample', 0], 'vae': ['avae', 0]}}
        audio = 'deca'
    if foley and s.get('foley'):
        g['mm'] = {'class_type': 'MMAudioModelLoader', 'inputs': {
            'mmaudio_model': 'mmaudio_large_44k_v2_fp16.safetensors', 'base_precision': 'fp16'}}
        g['mmfu'] = {'class_type': 'MMAudioFeatureUtilsLoader', 'inputs': {
            'vae_model': 'mmaudio_vae_44k_fp16.safetensors', 'synchformer_model': 'mmaudio_synchformer_fp16.safetensors',
            'clip_model': 'apple_DFN5B-CLIP-ViT-H-14-384_fp16.safetensors', 'mode': '44k', 'precision': 'fp16'}}
        g['foley'] = {'class_type': 'MMAudioSamplerSynced', 'inputs': {
            'mmaudio_model': ['mm', 0], 'feature_utils': ['mmfu', 0], 'images': ['faces', 0], 'fps': float(FPS),
            'prompt': s['foley'], 'negative_prompt': p['foley_negative'], 'steps': 25, 'cfg': 4.5, 'seed': int(s['seed']),
            'min_seconds': 5.0}}
        # moving lips make MMAudio generate murmur instead of the action, so it sees the frames with faces blacked out
        g['faces'] = {'class_type': 'MaskFacesForFoley', 'inputs': {'images': ['dec', 0], 'confidence': 0.3, 'expand': 1.5}}
        g['fxlevel'] = {'class_type': 'FoleyLevel', 'inputs': {
            'audio': ['foley', 0], 'loud_parts_db': float(fx_db(p, s)), 'max_floor_db': float(p['room_db'] + 10), 'highpass_hz': 80.0}}
        g['mix'] = {'class_type': 'AudioMerge', 'inputs': {
            'audio1': [audio, 0], 'audio2': ['fxlevel', 0], 'merge_method': 'add'}}
        audio = 'mix'
    g['vid'] = {'class_type': 'CreateVideo', 'inputs': {'fps': FPS, 'images': ['dec', 0], 'audio': [audio, 0]}}
    return g


# ---------------------------------------------------------------- shots

def api(p, path, data=None):
    base = INSTANCES[p['instance']][0]
    h = {'Content-Type': 'application/json'}
    if p['instance'] == 'secure':
        h['Authorization'] = 'Bearer ' + open(f'{ROOT}/comfyui/login/PASSWORD').readline().strip()
    r = urllib.request.Request(base + path, data=json.dumps(data).encode() if data else None, headers=h)
    return json.loads(urllib.request.urlopen(r, timeout=60).read() or b'{}')


def render(p, g):
    """Queue a graph and wait. One retry: the first job after a model switch can run out of VRAM (dynamic VRAM)."""
    ok, err = render_once(p, g)
    return (ok, err) if ok or 'out of memory' not in err else render_once(p, g)


def render_once(p, g):
    pid = api(p, '/prompt', {'prompt': g})['prompt_id']
    while True:
        time.sleep(5)
        h = api(p, '/history/' + pid)
        if pid in h:
            st = h[pid].get('status', {})
            msgs = [m for m in st.get('messages', []) if m[0] == 'execution_error']
            return st.get('status_str') == 'success', (msgs[0][1].get('exception_message', '')[:300] if msgs else '')


def cmd_shots(p, a):
    render_shots(p, a)
    a.redo = False  # effects are made again for new takes only
    cmd_foley(p, a)


def render_shots(p, a):
    d = dirs(p)
    only = set(a.only.split(',')) if a.only else None
    for s in p['shots']:
        if s['type'] != 'shot' or (only and s['id'] not in only):
            continue
        if takes(d, s['id']) and not a.redo:
            continue
        if s['sound'] == 'lock':
            prepare_audio(p, s, d)
        g = graph(p, s, d)
        frames = g['frames']['inputs']['value']
        t = time.time()
        ok, err = render(p, g)
        took = time.time() - t
        print(f"{time.strftime('%H:%M:%S')} {s['id']} {frames}f seed {s['seed']} "
              f"{'OK ' + os.path.basename(takes(d, s['id'])[-1]) if ok else 'FAIL ' + err} {took:.0f}s", flush=True)


def mmaudio_graph(prefix, prompt, negative, seconds, seeds, video=None):
    """MMAudio takes of one prompt, one per seed, saved raw as <prefix>_<seed>. With a video: synced to its masked frames."""
    g = {'mm': {'class_type': 'MMAudioModelLoader', 'inputs': {
            'mmaudio_model': 'mmaudio_large_44k_v2_fp16.safetensors', 'base_precision': 'fp16'}},
         'mmfu': {'class_type': 'MMAudioFeatureUtilsLoader', 'inputs': {
            'vae_model': 'mmaudio_vae_44k_fp16.safetensors', 'synchformer_model': 'mmaudio_synchformer_fp16.safetensors',
            'clip_model': 'apple_DFN5B-CLIP-ViT-H-14-384_fp16.safetensors', 'mode': '44k', 'precision': 'fp16'}}}
    if video:
        g['lv'] = {'class_type': 'LoadVideo', 'inputs': {'file': video}}
        g['comp'] = {'class_type': 'GetVideoComponents', 'inputs': {'video': ['lv', 0]}}
        g['faces'] = {'class_type': 'MaskFacesForFoley', 'inputs': {'images': ['comp', 0], 'confidence': 0.3, 'expand': 1.5}}
    for x in seeds:
        inp = {'mmaudio_model': ['mm', 0], 'feature_utils': ['mmfu', 0], 'steps': 25, 'cfg': 4.5, 'seed': x,
               'prompt': prompt, 'negative_prompt': negative}
        if video:  # the stock sampler reads 24 fps as 25 and stretches the motion on short clips: sounds come 0.1-0.2 s late
            g[f'fx{x}'] = {'class_type': 'MMAudioSamplerSynced', 'inputs': {
                **inp, 'images': ['faces', 0], 'fps': float(FPS), 'min_seconds': 5.0}}
        else:
            g[f'fx{x}'] = {'class_type': 'MMAudioSampler', 'inputs': {
                **inp, 'duration': seconds, 'mask_away_clip': False, 'force_offload': True}}
        g[f'save{x}'] = {'class_type': 'SaveAudio', 'inputs': {'audio': [f'fx{x}', 0], 'filename_prefix': f'{prefix}_{x}'}}
    return g


def frame_count(f):
    return int(subprocess.run(['ffprobe', '-v', 'error', '-count_packets', '-select_streams', 'v:0', '-show_entries',
                               'stream=nb_read_packets', '-of', 'csv=p=0', f], capture_output=True, text=True, check=True).stdout.strip())


def pick_sound(p, d, key, prompt, seconds, seed, score, video=None, hits=None):
    """Generate fx_candidates takes, score them, keep the best in <work>/fx. One more batch if none is good.
    With `hits` (seconds) the events of each take are moved there; otherwise takes must agree on when things happen."""
    import h3_sound as snd
    n, got = int(p['fx_candidates']), []
    os.makedirs(f"{d['work']}/fx", exist_ok=True)
    for batch in (0, 1):
        seeds = [int(seed) + batch * n + i for i in range(n)]
        ok, err = render(p, mmaudio_graph(f"{d['rel']}/fx/{key}", prompt, p['foley_negative'], seconds, seeds, video))
        if not ok:
            sys.exit(f'{key}: MMAudio failed: {err}')
        for x in seeds:
            f = sorted(glob.glob(f"{d['output']}/fx/{key}_{x}_*.flac"))[-1]
            m = snd.read(f)
            r = {'seed': x, 'file': f, **score(m)}
            if video:
                r['events'] = snd.onsets(m)
                r['audio'] = snd.retime(m, hits) if hits else None
                if hits and r['audio'] is None:
                    r['ok'], r['cost'] = False, r['cost'] + 100
            got.append(r)
        if video and not hits:
            for r, a in zip(got, snd.agreement([r['events'] for r in got])):
                r.update(sync=a)
        rank = [(r.get('ok', True), -r['cost'] - 40 * (1 - r.get('sync', 1.0))) for r in got]
        best = got[rank.index(max(rank))]
        if best.get('ok', True) and best.get('sync', 1.0) >= 0.6:
            break
    for r in got:
        print(f"    seed {r['seed']}: " + ' '.join(f'{k} {v}' for k, v in r.items() if k not in ('seed', 'file', 'audio')), flush=True)
    moved = best.pop('audio', None)
    keep = f"{d['work']}/fx/{key}.flac"
    if moved is not None:
        import soundfile as sf
        sf.write(keep, moved * min(1.0, 0.9 / max(1e-9, abs(moved).max())), snd.SR)
        best['hits'] = hits
    else:
        shutil.copyfile(best['file'], keep)
    for f in glob.glob(f"{d['output']}/fx/{key}_*.flac"):
        os.remove(f)
    best.update(file=keep, prompt=prompt)
    return best


def contact_times(s, take):
    """When the sounds of a shot must land: `hits` from the plan, or the head bob for footsteps. None: MMAudio decides."""
    if s.get('hits'):
        return [float(x) for x in s['hits']]
    if not re.search(r'footstep|walking|running|jogging', s['foley'], re.I) or s.get('hits') is False:
        return None
    import numpy as np
    from ultralytics import YOLO
    import h3_sound as snd
    w, h = 640, 360
    raw = subprocess.run(['ffmpeg', '-v', 'error', '-i', take, '-vf', f'scale={w}:{h}', '-f', 'rawvideo', '-pix_fmt', 'bgr24', '-'],
                         capture_output=True, check=True).stdout
    return snd.head_steps(np.frombuffer(raw, np.uint8).reshape(-1, h, w, 3), FPS, YOLO(FACE_MODEL)) or None


def sound_state(d):
    f = f"{d['work']}/fx/sound.json"
    return json.load(open(f)) if os.path.isfile(f) else {}


def cmd_foley(p, a):
    """Effects for the current take of each shot, and one room tone per room. Never touches the video."""
    import h3_sound as snd
    d = dirs(p)
    only = set(a.only.split(',')) if a.only else None
    st = sound_state(d)

    def put(key, r):
        st[key] = r
        json.dump(st, open(f"{d['work']}/fx/sound.json", 'w'), indent=1)

    for name in dict.fromkeys(s['room'] for s in p['shots'] if s.get('room')):
        prompt, key = p['rooms'][name], f'room_{name}'
        if only or (st.get(key, {}).get('prompt') == prompt and not a.redo):
            continue
        r = pick_sound(p, d, key, prompt, 8.0, zlib.crc32(name.encode()) % 10**6, snd.score_room)
        put(key, r)
        print(f"room {name}: seed {r['seed']} swing {r['swing']} dB", flush=True)
    for s in p['shots']:
        if s['type'] != 'shot' or (only and s['id'] not in only) or not s.get('foley') or s['sound'] != 'lock':
            continue
        take = current_take(p, d, s)
        if not take:
            print(f"{s['id']}: skipped (no take yet)")
            continue
        old, base = st.get(s['id'], {}), os.path.basename(take)
        if old.get('prompt') == s['foley'] and old.get('take') == base and not a.redo:
            continue
        shutil.copyfile(take, f"{d['input']}/take_{base}")
        seed = int(s.get('foley_seed', s['seed'])) + (100 if a.redo else 0) * (1 + old.get('rolls', 0))
        t = time.time()
        hits = contact_times(s, take)
        if hits:
            print(f"{s['id']}: sounds placed at {hits}", flush=True)
        r = pick_sound(p, d, s['id'], s['foley'], frame_count(take) / FPS, seed, snd.score_effects, f"{d['rel']}/take_{base}", hits)
        os.remove(f"{d['input']}/take_{base}")
        r.update(take=base, rolls=old.get('rolls', 0) + (1 if a.redo else 0), muted=r['speech'] >= 0.2)
        put(s['id'], r)
        note = 'OK' if r['ok'] else ('MUTED: every candidate has voices, change `foley`' if r['muted'] else 'NOISY: best of a bad lot, change `foley` or --redo')
        if r.get('sync', 1.0) < 0.6:
            note += ', TIMING UNSURE (takes disagree; give `hits`)'
        print(f"{time.strftime('%H:%M:%S')} {s['id']} effects for {base}: seed {r['seed']} {note} {time.time() - t:.0f}s", flush=True)


# ---------------------------------------------------------------- mix (constant gains only, see h3_sound.py)

def mix_shot(p, s, d, n):
    """Voice + effects of one shot as a stereo array of n samples (room tone is added over the whole cut)."""
    import numpy as np
    import h3_sound as snd
    out = np.zeros((n, 2))

    def add(m, fade=0.0):
        m = snd.fades(np.stack([m, m], 1), fade)[:n]
        out[:len(m)] += m
    if s['sound'] == 'native':
        w = f"{d['work']}/fx/{s['id']}_native.wav"
        os.makedirs(os.path.dirname(w), exist_ok=True)
        subprocess.run(['ffmpeg', '-v', 'error', '-y', '-i', current_take(p, d, s), '-vn', '-ar', str(SR), w], check=True)
        add(snd.voice_level(snd.read(w), p['fx_db_no_line']), 0.02)
        return out
    if s.get('line'):
        add(snd.voice_level(snd.read(f"{d['input']}/{s['id']}.wav"), p['voice_lufs']))
    r = sound_state(d).get(s['id'])
    if s.get('foley') and r and not r['muted'] and r['take'] == os.path.basename(current_take(p, d, s)):
        add(snd.level(snd.read(r['file']), fx_db(p, s), p['room_db'] + 10), 0.02)
    return out


def room_track(p, d, spans, total):
    """Room tone over the whole cut. spans: (start, end, room or None) in samples. Shots that follow each other in the
    same room (title cards between them included) share one unbroken tone."""
    import numpy as np
    import h3_sound as snd
    st, out, runs = sound_state(d), np.zeros((total, 2)), []
    for i, (a, b, room) in enumerate(spans):
        if room == 'title':
            before = runs[-1][2] if runs else None
            after = next((x[2] for x in spans[i + 1:] if x[2] != 'title'), None)
            room = before if before == after else None
        if runs and runs[-1][2] == room:
            runs[-1][1] = b
        else:
            runs.append([a, b, room])
    x = int(0.15 * SR)  # overlap at a room change
    for a, b, room in runs:
        if room and f'room_{room}' in st:
            a, b = max(0, a - x // 2), min(total, b + x // 2)
            r = st[f'room_{room}']
            tone = snd.room_tone(snd.read(r['file']), (b - a) / SR, float(p['room_db']), seed=r['seed'])
            out[a:b] += snd.fades(tone[:b - a], 0.15)
    return out


# ---------------------------------------------------------------- review

def _audio16k(path):
    import numpy as np
    r = subprocess.run(['ffmpeg', '-v', 'error', '-i', path, '-vn', '-ac', '1', '-ar', '16000', '-f', 'f32le', '-'],
                       capture_output=True, check=True)
    return np.frombuffer(r.stdout, np.float32)


def cmd_review(p, a):
    import difflib
    d = dirs(p)
    from faster_whisper import WhisperModel
    wm = WhisperModel(f'{ROOT}/models/whisper/faster-whisper-large-v3', device='cpu', compute_type='int8')
    norm = lambda t: re.sub(r"[^a-z0-9' ]", ' ', t.lower()).split()  # noqa: E731

    def heard(path, line):
        # VAD keeps Whisper from inventing words on near-silent foley ("Thank you.", "Let's go.")
        said = ' '.join(x.text for x in wm.transcribe(_audio16k(path), language='en', vad_filter=True)[0]).strip()
        if not line:
            return None, said
        sm = difflib.SequenceMatcher(None, norm(line), norm(said))
        return sum(b.size for b in sm.get_matching_blocks()) / max(1, len(norm(line))), said

    sim = None
    if a.stage == 'tts':
        import torch
        from transformers import AutoFeatureExtractor, WavLMForXVector
        m = f'{ROOT}/models/audio/wavlm-base-plus-sv'
        fe, net = AutoFeatureExtractor.from_pretrained(m), WavLMForXVector.from_pretrained(m).eval()

        def emb(path):
            with torch.no_grad():
                e = net(**fe(_audio16k(path), sampling_rate=16000, return_tensors='pt')).embeddings[0]
            return torch.nn.functional.normalize(e, dim=-1)
        refs = {}
        sim = lambda path, cid: float(emb(path) @ refs.setdefault(cid, emb(p['characters'][cid]['voice_sample'])))  # noqa: E731

    rows, report, strips = [], {}, []
    for s in p['shots']:
        if s['type'] != 'shot':
            continue
        if a.stage == 'tts':
            f = f"{d['work']}/tts/{s['id']}.wav"
            if not s.get('line') or not os.path.isfile(f):
                continue
            acc, said = heard(f, s['line'])
            v = sim(f, s['speaker'])
            report[s['id']] = {'seconds': round(wav_seconds(f), 2), 'words_ok': round(acc, 2), 'voice_match': round(v, 3), 'heard': said}
            rows.append(f"{s['id']:8s} {wav_seconds(f):5.1f}s  words {acc:4.2f}  voice {v:5.3f}  heard: {said}")
        else:
            f = current_take(p, d, s)
            if not f:
                continue
            frames = []
            for i, q in enumerate((0.2, 0.5, 0.85)):
                fr = f"{d['work']}/frame_{s['id']}_{i}.jpg"
                dur = float(subprocess.run(['ffprobe', '-v', 'error', '-show_entries', 'format=duration', '-of', 'csv=p=0', f],
                                           capture_output=True, text=True).stdout)
                subprocess.run(['ffmpeg', '-v', 'error', '-y', '-ss', f'{dur * q:.2f}', '-i', f, '-frames:v', '1',
                                '-vf', 'scale=480:-2', fr], check=True)
                frames.append(fr)
            r = {'take': os.path.basename(f), 'frames': frames}
            import soundfile as sf
            mix = f"{d['work']}/mix_{s['id']}.wav"
            sf.write(mix, mix_shot(p, s, d, int(frame_count(f) / FPS * SR)), SR)
            acc, said = heard(mix, s.get('line'))
            if s.get('line'):
                import h3_lips
                lip, strip = h3_lips.lips(f, _audio16k(f"{d['input']}/{s['id']}.wav"), FPS)
                strips.append(strip)
                r.update(words_ok=round(acc, 2), heard=said, lip_match=None if lip is None else round(lip, 2))
                line = (f'  words {acc:4.2f}  lips ' + ('NO FACE' if lip is None else f"{lip:4.2f}{'' if lip >= h3_lips.OK else ' MOUTH SHUT?'}")
                        + f'  heard: {said}')
            else:  # no line: any speech here is foley murmur that got through
                r.update(stray_speech=said)
                line = f'  STRAY SPEECH: {said}' if said else '  no speech (ok)'
            fx = sound_state(d).get(s['id'])
            if s.get('foley') and s['sound'] == 'lock':
                r['effects'] = fx
                line += '\n' + ' ' * 9 + ('effects: ' + ('MISSING, run foley' if not fx or fx['take'] != r['take'] else 'MUTED (voices)' if fx['muted']
                                                         else f"{'ok' if fx['ok'] else 'NOISY'} (hiss {fx['hiss']} dB, seed {fx['seed']})"))
            report[s['id']] = r
            rows.append(f"{s['id']:8s} {os.path.basename(f)}{line}")
    if a.stage == 'shots' and report:
        sheet = f"{d['work']}/contact_sheet.jpg"
        ins = sum((['-i', fr] for r in report.values() for fr in r['frames']), [])
        n = len(report)
        subprocess.run(['ffmpeg', '-v', 'error', '-y', *ins, '-filter_complex',
                        f"{''.join(f'[{i}:v]' for i in range(3 * n))}concat=n={3 * n}:v=1:a=0,tile=3x{n}", '-frames:v', '1', sheet],
                       check=True)
        if strips:
            import cv2
            import numpy as np
            cv2.imwrite(f"{d['work']}/lips.jpg", np.concatenate(strips, 0))
            rows.append(f"mouths while the voice is on (one row per spoken shot): {d['work']}/lips.jpg")
        rows.append(f'contact sheet (one row per shot, in shot order): {sheet}')
    json.dump(report, open(f"{d['work']}/review_{a.stage}.json", 'w'), indent=1)
    print('\n'.join(rows) or 'review: nothing to review yet')


# ---------------------------------------------------------------- assemble

def probe_size(f):
    out = subprocess.run(['ffprobe', '-v', 'error', '-select_streams', 'v:0', '-show_entries', 'stream=width,height',
                          '-of', 'csv=p=0', f], capture_output=True, text=True, check=True).stdout.strip()
    w, h = out.split(',')
    return int(w), int(h)


def static_loudness(p, src, pre):
    """One fixed gain to p['loudness'] LUFS + a peak limiter. Single-pass loudnorm rides the level: it lifts every pause,
    so the background swells between words. The limiter takes some loudness back, hence the repeated measurement."""
    gain, got = 0.0, None
    for _ in range(4):
        chain = f"volume={gain:.2f}dB,alimiter=limit={10 ** (-1.5 / 20):.4f}:level=disabled"
        err = subprocess.run(['ffmpeg', '-hide_banner', '-nostats', *src, '-filter_complex',
                              f'{pre}{chain},ebur128[o]', '-map', '[o]', '-f', 'null', '-'], capture_output=True, text=True, check=True).stderr
        got = float(re.findall(r'I:\s+(-?[\d.]+) LUFS', err)[-1])
        if abs(p['loudness'] - got) < 0.2:
            break
        gain += p['loudness'] - got
    return chain, got


def cmd_assemble(p, a):
    d = dirs(p)
    clips, missing = [], []
    for s in p['shots']:
        if s['type'] == 'shot':
            f = current_take(p, d, s)
            (clips if f else missing).append(f or s['id'])
    stale = [s['id'] for s in p['shots'] if s['type'] == 'shot' and s['sound'] == 'lock' and s.get('foley') and s['id'] not in missing
             and sound_state(d).get(s['id'], {}).get('take') != os.path.basename(current_take(p, d, s))]
    if stale:
        sys.exit(f'assemble: no effects for the current take of {stale}, run foley')
    if missing:
        sys.exit(f'assemble: shots not rendered yet: {missing}')
    if not clips:
        sys.exit('assemble: no shots')
    w, h = probe_size(clips[0])
    font = '/usr/share/fonts/truetype/dejavu/DejaVuSerif-Bold.ttf'
    tmp = f"{d['work']}/assemble"
    os.makedirs(tmp, exist_ok=True)
    parts = []
    for i, s in enumerate(p['shots']):
        out = f'{tmp}/{i:03d}_{s["id"]}.mp4'
        if s['type'] == 'title':
            sec = float(s.get('seconds', 2.5))
            txt = s.get('text', '').replace('\\', '\\\\').replace(':', '\\:').replace("'", '\u2019')
            vf = (f"drawtext=fontfile={font}:text='{txt}':fontcolor=white:fontsize={h // 12}:x=(w-tw)/2:y=(h-th)/2,"
                  f"fade=t=in:st=0:d=0.4,fade=t=out:st={max(0, sec - 0.4):.2f}:d=0.4")
            cmd = ['ffmpeg', '-v', 'error', '-y', '-f', 'lavfi', '-i', f'color=c=black:s={w}x{h}:r={FPS}:d={sec}',
                   '-t', f'{sec}', '-vf', vf]
        else:
            cmd = ['ffmpeg', '-v', 'error', '-y', '-i', current_take(p, d, s),
                   '-vf', f'scale={w}:{h}:force_original_aspect_ratio=decrease,pad={w}:{h}:(ow-iw)/2:(oh-ih)/2,fps={FPS}']
        cmd += ['-c:v', 'libx264', '-crf', '16', '-pix_fmt', 'yuv420p', '-an', out]
        subprocess.run(cmd, check=True)
        parts.append(out)
    import numpy as np
    import soundfile as sf
    ends = np.cumsum([frame_count(x) for x in parts])
    marks = [0] + [int(round(e / FPS * SR)) for e in ends]
    track = np.zeros((marks[-1], 2))
    spans = []
    for s, i0, i1 in zip(p['shots'], marks, marks[1:]):
        spans.append((i0, i1, 'title' if s['type'] == 'title' else s.get('room')))
        if s['type'] == 'shot':
            track[i0:i1] += mix_shot(p, s, d, i1 - i0)
    track += room_track(p, d, spans, marks[-1])
    mixwav = f'{tmp}/mix.wav'
    sf.write(mixwav, track, SR, subtype='FLOAT')
    lst = f'{tmp}/list.txt'
    open(lst, 'w').write(''.join(f"file '{x}'\n" for x in parts))
    cut = f'{tmp}/cut.mp4'
    subprocess.run(['ffmpeg', '-v', 'error', '-y', '-f', 'concat', '-safe', '0', '-i', lst, '-c', 'copy', cut], check=True)
    total = float(subprocess.run(['ffprobe', '-v', 'error', '-show_entries', 'format=duration', '-of', 'csv=p=0', cut],
                                 capture_output=True, text=True).stdout)
    fade = float(p['fade'])
    vf = f"fade=t=in:st=0:d={fade},fade=t=out:st={max(0, total - fade):.2f}:d={fade}" if fade else 'null'
    music = p.get('music') or {}
    final = f"{d['output']}/{p['name']}_trailer.mp4"
    src, pre = ['-i', cut, '-i', mixwav], '[1:a]'
    if music.get('file'):
        src += ['-i', music['file']]
        pre = (f"[2:a]aloop=loop=-1:size=2e9,atrim=0:{total:.3f},volume={float(music.get('db', -16))}dB,"
               f"afade=t=out:st={max(0, total - 2):.2f}:d=2[m];[1:a]asplit=2[v][key];")
        pre += ("[m][key]sidechaincompress=threshold=0.03:ratio=8:attack=20:release=400[md];" if music.get('duck', True)
                else '[key]anullsink;[m]anull[md];')
        pre += "[v][md]amix=inputs=2:duration=first:normalize=0,"
    chain, got = static_loudness(p, src, pre)
    cmd = ['ffmpeg', '-v', 'error', '-y', *src, '-filter_complex', f'{pre}{chain}[a]', '-map', '0:v', '-map', '[a]', '-vf', vf,
           '-c:v', 'libx264', '-crf', '16', '-pix_fmt', 'yuv420p', '-c:a', 'aac', '-b:a', '256k', '-ar', str(SR), final]
    subprocess.run(cmd, check=True)
    print(f'assemble: {final} ({total:.1f} s, {len(parts)} parts, {w}x{h}, {got:.1f} LUFS)')


# ---------------------------------------------------------------- status

def cmd_status(p, a):
    d = dirs(p)
    total, rows = 0.0, []
    for s in p['shots']:
        if s['type'] == 'title':
            sec = float(s.get('seconds', 2.5))
            total += sec
            rows.append(f"{s['id']:8s} title  {sec:5.1f}s  \"{s.get('text', '')}\"")
            continue
        fr = shot_frames(p, s, d)
        sec = fr / FPS if fr else 0
        total += sec
        tts = '-' if not s.get('line') else ('ok' if os.path.isfile(f"{d['work']}/tts/{s['id']}.wav") else 'todo')
        cur = current_take(p, d, s)
        rows.append(f"{s['id']:8s} shot   {(str(fr) + 'f') if fr else '?':>5s} {sec:5.1f}s  tts {tts:4s} "
                    f"takes {len(takes(d, s['id']))}  using {os.path.basename(cur) if cur else '-'}  seed {s['seed']}")
    print(f"{p['name']}: {len(p['shots'])} parts, ~{total:.0f} s, instance {p['instance']}, turbo {p['turbo']}\n"
          f"work {d['work']}\nshots {d['output']}")
    print('\n'.join(rows))


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('cmd', choices=['init', 'tts', 'shots', 'foley', 'review', 'assemble', 'status', 'graph'])
    ap.add_argument('plan')
    ap.add_argument('shot', nargs='?', help='shot id (graph)')
    ap.add_argument('--only', help='comma-separated shot ids')
    ap.add_argument('--redo', action='store_true', help='tts: overwrite lines; shots: render a new take')
    ap.add_argument('--stage', choices=['tts', 'shots'], default='shots')
    a = ap.parse_args()
    p = load_plan(a.plan)
    if a.cmd == 'graph':
        s = next((x for x in p['shots'] if x['id'] == a.shot), None) or sys.exit('graph: give a shot id')
        print(json.dumps(graph(p, s, dirs(p), foley=True), indent=1))
        return
    {'init': cmd_init, 'tts': cmd_tts, 'shots': cmd_shots, 'foley': cmd_foley, 'review': cmd_review,
     'assemble': cmd_assemble, 'status': cmd_status}[a.cmd](p, a)


if __name__ == '__main__':
    main()
