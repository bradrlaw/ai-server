#!/usr/bin/env python3
"""Multi-shot MiniMax-H3 trailer pipeline: script -> cloned-voice lines -> locked-voice shots -> foley -> cut.

Run with the ComfyUI venv (it has faster-whisper, WavLM and soundfile for `review`):

  PY=/srv/ai/venvs/comfyui-048/bin/python
  $PY scripts/h3_trailer.py init   plan.json          # check the plan, copy refs, print the shot table
  $PY scripts/h3_trailer.py tts    plan.json [--only s01,s03] [--redo]
  $PY scripts/h3_trailer.py review plan.json --stage tts    # words heard + voice match per line
  $PY scripts/h3_trailer.py shots  plan.json [--only s03] [--redo]
  $PY scripts/h3_trailer.py foley  plan.json [--only s03]  # new sound for the current take (no re-render), new take
  $PY scripts/h3_trailer.py review plan.json --stage shots  # words heard in the mixed shot + contact sheet
  $PY scripts/h3_trailer.py assemble plan.json
  $PY scripts/h3_trailer.py status plan.json
  $PY scripts/h3_trailer.py graph  plan.json s01      # print one shot's ComfyUI API graph

Every voiced shot gets its own TTS line (ChatterBox on the Titan X, scripts/tts_clone.py). The line is padded to an
H3 length (5 + 17k frames at 24 fps) and locked into the shot's audio latent, so H3 lip-syncs to it and cannot
change the voice. Shots without a line are locked to silence, so H3 never invents speech. MMAudio then generates
foley from the rendered frames with the faces blacked out (MaskFacesForFoley: lips make it generate murmur
instead of footsteps); Demucs strips any murmur left (AudioRemoveVoices, also an 80 Hz high-pass), and the
rest is set to a loudness under the voice and mixed in. See docs/h3-trailer.md for the plan format.
"""
import argparse, glob, json, math, os, re, shutil, subprocess, sys, time, urllib.request, wave, zlib

ROOT = '/srv/ai'
WORK = f'{ROOT}/var/h3-trailer/projects'
INSTANCES = {'open': ('http://127.0.0.1:8188', 'input-open', 'output-open'),
             'secure': ('http://127.0.0.1:8189', 'input-secure', 'output-secure')}
TTS_PY = f'{ROOT}/venvs/tts-chatterbox/bin/python'
TTS_SCRIPT = f'{ROOT}/scripts/tts_clone.py'
FPS, SR = 24, 44100
MAX_FRAMES = 245  # ~10 s; longer lines should be split over two shots
TURBO = {'8step': 'h3/minimax_h3_ref2v_turbo_8step_v1.0_768p_comfyui_resized_avg_rank_64_bf16.safetensors',
         '4step': 'h3/minimax_h3_ref2v_turbo_4step_v0.1_comfyui_bf16.safetensors'}
DEFAULTS = {'instance': 'open', 'aspect': '16:9 (Widescreen)', 'megapixels': 0.4, 'turbo': '8step',
            'lead': 0.25, 'tail': 0.5, 'shot_seconds': 3.0, 'voice_db': -3, 'foley_lufs': -34, 'foley_lufs_no_line': -26,
            'foley_bed_db': -56, 'foley_bed_db_no_line': -48,
            'foley_negative': 'speech, talking, voice, singing, music, narration, static, hiss, white noise, crackle',
            'style': 'Cinematic trailer look, realistic skin, natural lip sync.',
            'loudness': -14, 'fade': 0.4}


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
    parts, n = [], 1
    for cid in s['characters']:
        c = p['characters'][cid]
        k = len(c['refs'])
        pics = ', '.join(f'<Picture {i}>' for i in range(n, n + k))
        same = ' (the same person from different angles)' if k > 1 else ''
        desc = f", {c['description']}" if c.get('description') else ''
        parts.append(f"{c['who'][0].upper() + c['who'][1:]} shown in {pics}{same}{desc}.")
        n += k
    parts.append(s['scene'].strip().rstrip('.') + '.')
    if s.get('line'):
        who = p['characters'][s['speaker']]['who']
        parts.append(f'{who[0].upper() + who[1:]} says: "{s["line"]}"')
    elif s['sound'] == 'lock':
        parts.append('No one speaks.')
    parts.append(p['style'])
    return ' '.join(parts)


def graph(p, s, d):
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
        g['voicevol'] = {'class_type': 'AudioAdjustVolume', 'inputs': {'audio': ['split', 0], 'volume': int(p['voice_db'])}}
        audio = 'voicevol'
    else:
        g['deca'] = {'class_type': 'VAEDecodeAudio', 'inputs': {'samples': ['sample', 0], 'vae': ['avae', 0]}}
        audio = 'deca'
    if s.get('foley'):
        g['mm'] = {'class_type': 'MMAudioModelLoader', 'inputs': {
            'mmaudio_model': 'mmaudio_large_44k_v2_fp16.safetensors', 'base_precision': 'fp16'}}
        g['mmfu'] = {'class_type': 'MMAudioFeatureUtilsLoader', 'inputs': {
            'vae_model': 'mmaudio_vae_44k_fp16.safetensors', 'synchformer_model': 'mmaudio_synchformer_fp16.safetensors',
            'clip_model': 'apple_DFN5B-CLIP-ViT-H-14-384_fp16.safetensors', 'mode': '44k', 'precision': 'fp16'}}
        g['foley'] = {'class_type': 'MMAudioSampler', 'inputs': {
            'mmaudio_model': ['mm', 0], 'feature_utils': ['mmfu', 0], 'duration': frames / FPS, 'steps': 25,
            'cfg': 4.5, 'seed': int(s['seed']), 'prompt': s['foley'], 'negative_prompt': p['foley_negative'],
            'mask_away_clip': False, 'force_offload': True, 'images': ['faces', 0]}}
        # MMAudio turns moving lips into speech-like murmur (and then skips the other sounds): it sees the frames
        # with faces blacked out, voices left are stripped, then the effects level is set
        g['faces'] = {'class_type': 'MaskFacesForFoley', 'inputs': {'images': ['dec', 0], 'confidence': 0.3, 'expand': 1.5}}
        g['novoice'] = {'class_type': 'AudioRemoveVoices', 'inputs': {
            'audio': ['foley', 0], 'model': 'htdemucs', 'unload_after': True, 'max_gain_db': 12.0, 'highpass_hz': 80.0,
            'bed_max_db': float(s.get('foley_bed_db', p['foley_bed_db'] if s.get('line') else p['foley_bed_db_no_line'])),
            'target_lufs': float(s.get('foley_lufs', p['foley_lufs'] if s.get('line') else p['foley_lufs_no_line']))}}
        g['mix'] = {'class_type': 'AudioMerge', 'inputs': {
            'audio1': [audio, 0], 'audio2': ['novoice', 0], 'merge_method': 'add'}}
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
    pid = api(p, '/prompt', {'prompt': g})['prompt_id']
    while True:
        time.sleep(5)
        h = api(p, '/history/' + pid)
        if pid in h:
            st = h[pid].get('status', {})
            msgs = [m for m in st.get('messages', []) if m[0] == 'execution_error']
            return st.get('status_str') == 'success', (msgs[0][1].get('exception_message', '')[:300] if msgs else '')


def cmd_shots(p, a):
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
        for attempt in (1, 2):  # the first render after a model switch can OOM (dynamic VRAM); one retry
            t = time.time()
            ok, err = render(p, g)
            if ok:
                break
        took = time.time() - t
        print(f"{time.strftime('%H:%M:%S')} {s['id']} {frames}f seed {s['seed']} "
              f"{'OK ' + os.path.basename(takes(d, s['id'])[-1]) if ok else 'FAIL ' + err} {took:.0f}s", flush=True)


def foley_graph(p, s, d, take):
    """Sound only: keep the take's frames, rebuild its audio = locked line (or silence) + fresh MMAudio foley."""
    shutil.copyfile(take, f"{d['input']}/take_{os.path.basename(take)}")
    frames = int(subprocess.run(['ffprobe', '-v', 'error', '-count_packets', '-select_streams', 'v:0', '-show_entries',
                                 'stream=nb_read_packets', '-of', 'csv=p=0', take], capture_output=True, text=True).stdout.strip())
    g = graph(p, s, d)
    keep = {'avae', 'voicevol', 'mm', 'mmfu', 'faces', 'foley', 'novoice', 'mix', 'vid', 'save', 'frames'}
    g = {k: v for k, v in g.items() if k in keep}
    g['lv'] = {'class_type': 'LoadVideo', 'inputs': {'file': f"{d['rel']}/take_{os.path.basename(take)}"}}
    g['comp'] = {'class_type': 'GetVideoComponents', 'inputs': {'video': ['lv', 0]}}
    g['voice'] = {'class_type': 'LoadAudio', 'inputs': {'audio': f"{d['rel']}/{s['id']}.wav"}}
    g['voicevol']['inputs']['audio'] = ['voice', 0]
    g['faces']['inputs']['images'] = ['comp', 0]
    g['foley']['inputs']['duration'] = frames / FPS
    g['vid']['inputs']['images'] = ['comp', 0]
    g.pop('avae'); g.pop('frames')
    return g


def cmd_foley(p, a):
    d = dirs(p)
    only = set(a.only.split(',')) if a.only else None
    for s in p['shots']:
        if s['type'] != 'shot' or (only and s['id'] not in only):
            continue
        take = current_take(p, d, s)
        if not take or s['sound'] != 'lock' or not s.get('foley'):
            print(f"{s['id']}: skipped (needs a take, sound lock and a foley prompt)")
            continue
        prepare_audio(p, s, d)
        t = time.time()
        ok, err = render(p, foley_graph(p, s, d, take))
        print(f"{time.strftime('%H:%M:%S')} {s['id']} sound from {os.path.basename(take)} "
              f"{'OK ' + os.path.basename(takes(d, s['id'])[-1]) if ok else 'FAIL ' + err} {time.time() - t:.0f}s", flush=True)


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

    rows, report = [], {}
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
            acc, said = heard(f, s.get('line'))
            if s.get('line'):
                r.update(words_ok=round(acc, 2), heard=said)
                line = f'  words {acc:4.2f}  heard: {said}'
            else:  # no line: any speech here is foley murmur that got through
                r.update(stray_speech=said)
                line = f'  STRAY SPEECH: {said}' if said else '  no speech (ok)'
            report[s['id']] = r
            rows.append(f"{s['id']:8s} {os.path.basename(f)}{line}")
    if a.stage == 'shots' and report:
        sheet = f"{d['work']}/contact_sheet.jpg"
        ins = sum((['-i', fr] for r in report.values() for fr in r['frames']), [])
        n = len(report)
        subprocess.run(['ffmpeg', '-v', 'error', '-y', *ins, '-filter_complex',
                        f"{''.join(f'[{i}:v]' for i in range(3 * n))}concat=n={3 * n}:v=1:a=0,tile=3x{n}", '-frames:v', '1', sheet],
                       check=True)
        rows.append(f'contact sheet (one row per shot, in shot order): {sheet}')
    json.dump(report, open(f"{d['work']}/review_{a.stage}.json", 'w'), indent=1)
    print('\n'.join(rows) or 'review: nothing to review yet')


# ---------------------------------------------------------------- assemble

def probe_size(f):
    out = subprocess.run(['ffprobe', '-v', 'error', '-select_streams', 'v:0', '-show_entries', 'stream=width,height',
                          '-of', 'csv=p=0', f], capture_output=True, text=True, check=True).stdout.strip()
    w, h = out.split(',')
    return int(w), int(h)


def cmd_assemble(p, a):
    d = dirs(p)
    clips, missing = [], []
    for s in p['shots']:
        if s['type'] == 'shot':
            f = current_take(p, d, s)
            (clips if f else missing).append(f or s['id'])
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
                   '-f', 'lavfi', '-i', f'anullsrc=r={SR}:cl=stereo', '-t', f'{sec}', '-vf', vf]
        else:
            cmd = ['ffmpeg', '-v', 'error', '-y', '-i', current_take(p, d, s),
                   '-vf', f'scale={w}:{h}:force_original_aspect_ratio=decrease,pad={w}:{h}:(ow-iw)/2:(oh-ih)/2,fps={FPS}']
        cmd += ['-c:v', 'libx264', '-crf', '16', '-pix_fmt', 'yuv420p', '-c:a', 'aac', '-b:a', '256k', '-ar', str(SR), '-ac', '2', out]
        subprocess.run(cmd, check=True)
        parts.append(out)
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
    ln = f"loudnorm=I={p['loudness']}:TP=-1.5:LRA=11"
    if music.get('file'):
        mdb = float(music.get('db', -16))
        af = (f"[1:a]aloop=loop=-1:size=2e9,atrim=0:{total:.3f},volume={mdb}dB,afade=t=out:st={max(0, total - 2):.2f}:d=2[m];"
              "[0:a]asplit=2[v][key];")
        af += ("[m][key]sidechaincompress=threshold=0.03:ratio=8:attack=20:release=400[md];" if music.get('duck', True)
               else '[key]anullsink;[m]anull[md];')
        af += f"[v][md]amix=inputs=2:duration=first:normalize=0,{ln}[a]"
        cmd = ['ffmpeg', '-v', 'error', '-y', '-i', cut, '-i', music['file'], '-filter_complex', af,
               '-map', '0:v', '-map', '[a]', '-vf', vf]
    else:
        cmd = ['ffmpeg', '-v', 'error', '-y', '-i', cut, '-af', ln, '-vf', vf]
    cmd += ['-c:v', 'libx264', '-crf', '16', '-pix_fmt', 'yuv420p', '-c:a', 'aac', '-b:a', '256k', '-ar', str(SR), final]
    subprocess.run(cmd, check=True)
    print(f'assemble: {final} ({total:.1f} s, {len(parts)} parts, {w}x{h})')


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
        print(json.dumps(graph(p, s, dirs(p)), indent=1))
        return
    {'init': cmd_init, 'tts': cmd_tts, 'shots': cmd_shots, 'foley': cmd_foley, 'review': cmd_review,
     'assemble': cmd_assemble, 'status': cmd_status}[a.cmd](p, a)


if __name__ == '__main__':
    main()
