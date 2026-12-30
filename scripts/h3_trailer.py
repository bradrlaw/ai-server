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
  $PY scripts/h3_trailer.py music  plan.json          # score from music.prompt (ACE-Step 1.5)
  $PY scripts/h3_trailer.py assemble plan.json
  $PY scripts/h3_trailer.py upscale plan.json [--both]      # 2x the finished shots, then: assemble plan.json --upscaled
  $PY scripts/h3_trailer.py status plan.json
  $PY scripts/h3_trailer.py graph  plan.json s01      # print one shot's ComfyUI API graph

Every voiced shot gets its own TTS line (ChatterBox on the Titan X, scripts/tts_clone.py). The line is padded to an
H3 length (5 + 17k frames at 24 fps) and locked into the shot's audio latent, so H3 lip-syncs to it and cannot
change the voice. Shots without a line are locked to silence, so H3 never invents speech. MMAudio then makes several
takes of the effects from the rendered frames (faces blacked out, or lips give murmur instead of footsteps); the
cleanest one whose timing agrees with the picture is used. Each room gets one steady synthetic tone over the whole
cut. Every level is a constant gain (h3_sound.py). A shot with `continues` picks up the previous shot's last frames
(Geiru Context), so both play as one take. See docs/h3-trailer.md for the plan format.
"""
import argparse, ctypes, glob, json, math, os, re, shutil, signal, subprocess, sys, threading, time, urllib.request, wave, zlib

ROOT = '/srv/ai'
WORK = f'{ROOT}/var/h3-trailer/projects'
INSTANCES = {'open': ('http://127.0.0.1:8188', 'input-open', 'output-open'),
             'secure': ('http://127.0.0.1:8189', 'input-secure', 'output-secure')}
TTS_PY = f'{ROOT}/venvs/tts-chatterbox/bin/python'
TTS_SCRIPT = f'{ROOT}/scripts/tts_clone.py'
FPS, SR = 24, 44100
FONT = '/usr/share/fonts/truetype/dejavu/DejaVuSerif-Bold.ttf'
FACE_MODEL = f'{ROOT}/comfyui/models/ultralytics/bbox/face_yolov8m.pt'
HELD, DROP = 22, 17  # a continuing shot starts on the 22 frames before the join; the 17 after it are thrown away (see settle)
MUSIC_MODEL = 'ace_step_1.5_turbo_aio.safetensors'
UPSCALE_NODES = f'{ROOT}/comfyui/custom_nodes_h3up'  # only the upscale server loads these packs
UPSCALE_MODEL = 'minimax_h3_latent_upscaler_3d_conv_v1_fp16.safetensors'
MAX_FRAMES = 245  # ~10 s; longer lines should be split over two shots
TURBO = {'8step': 'h3/minimax_h3_ref2v_turbo_8step_v1.0_768p_comfyui_resized_avg_rank_64_bf16.safetensors',
         '4step': 'h3/minimax_h3_ref2v_turbo_4step_v0.1_comfyui_bf16.safetensors'}
DEFAULTS = {'instance': 'open', 'aspect': '16:9 (Widescreen)', 'megapixels': 0.4, 'turbo': '8step', 'fast': False,
            'lead': 0.25, 'tail': 0.5, 'shot_seconds': 3.0, 'voice_lufs': -24, 'fx_db': -34, 'fx_db_no_line': -28, 'room_db': -57,
            'fx_candidates': 4, 'rooms': {},
            'foley_negative': 'speech, talking, voice, singing, music, narration, static, hiss, white noise, crackle',
            'style': 'Cinematic trailer look, realistic skin, natural lip sync.',
            'upscale': {'scale': '2x', 'steps': 4, 'start_noise': 63.0},
            'language': 'English', 'loudness': -16, 'fade': 0.4}


# ---------------------------------------------------------------- plan

def load_plan(path):
    p = json.load(open(path))
    base = os.path.dirname(os.path.abspath(path))
    for k, v in DEFAULTS.items():
        p.setdefault(k, v)
    p['upscale'] = {**DEFAULTS['upscale'], **p['upscale']}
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
    seen, prev = set(), None
    for s in p.get('shots', []):
        if not re.fullmatch(r'[A-Za-z0-9_-]+', s.get('id', '')) or s['id'] in seen:
            sys.exit(f"shot id {s.get('id')!r} missing, duplicate or not [A-Za-z0-9_-]")
        seen.add(s['id'])
        s.setdefault('type', 'shot')
        if s['type'] == 'title':
            prev = None
            continue
        if s.get('continues'):
            if not prev or prev.get('sound') != 'lock' or s.get('sound', 'lock') != 'lock':
                sys.exit(f"shot {s['id']}: continues needs a shot (no title, no sound: native) right before it")
            for k in ('foley', 'foley_seed', 'hits', 'fx_db', 'room'):
                if k in s:
                    sys.exit(f"shot {s['id']}: put {k} on the first shot of the take, it covers the whole take")
                if k in prev:
                    s[k] = prev[k]
            s.setdefault('scene', prev['scene'])
            s.setdefault('characters', list(prev['characters']))
            s['prev'], prev['next'] = prev['id'], s['id']
        if s.get('start_frame'):
            if s.get('continues'):
                sys.exit(f"shot {s['id']}: start_frame goes on the first shot of a take; this one already starts from {s['prev']}")
            s['start_frame'] = abspath(base, s['start_frame'])
            if not os.path.isfile(s['start_frame']):
                sys.exit(f"shot {s['id']}: missing file {s['start_frame']}")
        prev = s
        s.setdefault('characters', [s['speaker']] if s.get('speaker') and not s.get('voiceover') else [])
        for cid in s['characters']:
            if cid not in chars:
                sys.exit(f"shot {s['id']}: unknown character {cid}")
        if s.get('line'):
            spk = s.get('speaker') or (s['characters'][0] if len(s['characters']) == 1 else None)
            if not spk or not chars[spk].get('voice_sample'):
                sys.exit(f"shot {s['id']}: a line needs a speaker with a voice_sample")
            s['speaker'] = spk
            if spk not in s['characters'] and not s.get('voiceover'):
                s['characters'].append(spk)
        s.setdefault('sound', 'lock')
        s.setdefault('fast', p['fast'])
        if not isinstance(s['fast'], bool):
            sys.exit(f"shot {s['id']}: fast must be true or false")
        if s['fast'] and p['turbo'] != '8step':
            sys.exit(f"shot {s['id']}: fast is for turbo 8step (at 4 steps it saves little and the lips follow the voice less)")
        if s.get('room') and s['room'] not in p['rooms']:
            sys.exit(f"shot {s['id']}: room {s['room']!r} is not in plan.rooms")
        if s['sound'] not in ('lock', 'native'):
            sys.exit(f"shot {s['id']}: sound must be lock or native")
        if s['sound'] == 'native' and s.get('line'):
            sys.exit(f"shot {s['id']}: a line always locks the voice; drop sound: native")
        s.setdefault('seed', zlib.crc32(s['id'].encode()) % 10**6)
        if s.get('end') and s.get('sound') == 'native':
            sys.exit(f"shot {s['id']}: end needs sound: lock")
    m = p.get('music') or {}
    if m.get('file'):
        m['file'] = abspath(base, m['file'])
    if m.get('until') and m['until'] not in seen:
        sys.exit(f"music.until: no part {m['until']!r}")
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


def trims(s):
    """Frames cut off the start and the end of a rendered shot that is part of a longer take."""
    return HELD if s.get('prev') else 0, DROP if s.get('next') and not s.get('whole') else 0


def lock_track(s):
    """File name of the track H3 is locked to. It differs from the shot's voice track when the shot overlaps its
    neighbours, and for a voiceover (heard in the cut, but nobody on screen says it)."""
    return f"{s['id']}{'_lock' if any(trims(s)) or s.get('voiceover') else ''}.wav"


def shot_frames(p, s, d):
    """Frames to render. The shot plays for that minus its trims."""
    if s.get('frames'):
        n = int(s['frames'])
    elif s.get('line'):
        t = f"{d['work']}/tts/{s['id']}.wav"
        if not os.path.isfile(t):
            return None
        n = math.ceil(max(p['lead'] + wav_seconds(t) + p['tail'], float(s.get('seconds', 0))) * FPS)
    else:
        n = round(float(s.get('seconds', p['shot_seconds'])) * FPS)
    return snap((max(n, HELD) if s.get('next') else n) + sum(trims(s)))


def ref_names(p, cid):
    return [f'{cid}_{i + 1}{os.path.splitext(r)[1].lower()}' for i, r in enumerate(p['characters'][cid]['refs'])]


def start_name(s):
    return f"start_{s['id']}{os.path.splitext(s['start_frame'])[1].lower()}"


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


def by_id(p, sid):
    return next(s for s in p['shots'] if s['id'] == sid)


def whole_take(p, s):
    """The shots that play as one take with this one, in order (just the shot itself if nothing continues)."""
    while s.get('prev'):
        s = by_id(p, s['prev'])
    out = [s]
    while out[-1].get('next'):
        out.append(by_id(p, out[-1]['next']))
    return out


def latent_file(take):
    """Saved latent of a take, for the shot that continues it."""
    return f"{os.path.dirname(take)}/latents/{os.path.basename(take).removesuffix('_.mp4')}.safetensors"


def joins(d):
    """{take: the take it continues}, for takes made with `continues`."""
    f = f"{d['work']}/joins.json"
    return json.load(open(f)) if os.path.isfile(f) else {}


def latent_frames(f):
    """Frames in a saved latent: 17 for every 5 steps (1, 4, 4, 4, 4)."""
    with open(f, 'rb') as h:
        steps = json.loads(h.read(int.from_bytes(h.read(8), 'little')))['video']['shape'][2]
    return steps // 5 * 17 + (4 * (steps % 5) - 3 if steps % 5 else 0)


def spare_frames(d, take):
    """Frames at the end of a take's latent that its video does not show."""
    head = HELD if joins(d).get(os.path.basename(take)) else 0
    return latent_frames(latent_file(take)) - head - frame_count(take)


def settle(p, d):
    """Mark shots whose take was finished before a shot continuing it was added. Such a take has no spare frames to
    throw away: it plays whole and the next shot joins at its very end. A new take gets the spare frames."""
    for s in p['shots']:
        s.pop('whole', None)
        cur = current_take(p, d, s) if s.get('next') else None
        if cur and os.path.isfile(latent_file(cur)) and spare_frames(d, cur) == 0 and latent_frames(latent_file(cur)) >= HELD:
            s['whole'] = True


def outdated(p, d, s):
    """Why the current take no longer fits its neighbours, or None."""
    cur = current_take(p, d, s)
    if not cur:
        return None
    before = current_take(p, d, by_id(p, s['prev'])) if s.get('prev') else None
    if joins(d).get(os.path.basename(cur)) != (os.path.basename(before) if before else None):
        return f"does not continue {os.path.basename(before)}" if before else f"continues {s.get('prev') or 'a shot it should not'}"
    if s.get('next') and not os.path.isfile(latent_file(cur)):
        return f"has no saved latent for {s['next']}"
    if s.get('next') and spare_frames(d, cur) != trims(s)[1]:
        return f"cannot be continued by {s['next']}"
    return None


# ---------------------------------------------------------------- init / tts

def image_size(f):
    from PIL import Image, ImageOps
    with Image.open(f) as im:
        return ImageOps.exif_transpose(im).size


def cmd_init(p, a):
    d = dirs(p)
    for cid in p['characters']:
        for src, name in zip(p['characters'][cid]['refs'], ref_names(p, cid)):
            shutil.copyfile(src, f"{d['input']}/{name}")
    w, h = (float(x) for x in p['aspect'].split()[0].split(':'))
    for s in p['shots']:
        if s.get('start_frame'):
            iw, ih = image_size(s['start_frame'])
            lost = 1 - min(iw / ih, w / h) / max(iw / ih, w / h)
            if lost > 0.03:
                print(f"{s['id']}: start_frame is {iw}x{ih}, not {w:g}:{h:g}: {lost:.0%} of it is cropped off at the "
                      f"{'sides' if iw / ih > w / h else 'top and bottom'}")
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
    """Write the shot's voice track (line or silence, as long as the shot plays) into the ComfyUI input dir, plus the
    lock track to render with when the shot is part of a longer take."""
    if s['sound'] == 'native':
        return
    frames = shot_frames(p, s, d)
    if frames is None:
        return
    head, tail = trims(s)
    dur = (frames - head - tail) / FPS
    out = f"{d['input']}/{s['id']}.wav"
    if s.get('line'):
        src = f"{d['work']}/tts/{s['id']}.wav"
        lead = int(p['lead'] * 1000)
        af = f'adelay={lead}|{lead},apad,atrim=0:{dur:.4f}'
        cmd = ['ffmpeg', '-v', 'error', '-y', '-i', src, '-af', af, '-ac', '2', '-ar', str(SR), out]
    else:
        cmd = ['ffmpeg', '-v', 'error', '-y', '-f', 'lavfi', '-i', f'anullsrc=r={SR}:cl=stereo', '-t', f'{dur:.4f}', out]
    subprocess.run(cmd, check=True)
    if lock_track(s) == f"{s['id']}.wav":
        return
    # held frames keep the sound they were made with; the dropped frames at the end get silence
    import numpy as np
    import soundfile as sf
    x = [sf.read(out, always_2d=True)[0] * (0 if s.get('voiceover') else 1), np.zeros((round(tail / FPS * SR), 2))]
    if head:
        before = f"{d['input']}/{lock_track(by_id(p, s['prev']))}"
        if not os.path.isfile(before):
            return
        end = round((shot_frames(p, by_id(p, s['prev']), d) - trims(by_id(p, s['prev']))[1]) / FPS * SR)
        x.insert(0, sf.read(before, always_2d=True)[0][:end][-round(head / FPS * SR):])
    sf.write(f"{d['input']}/{lock_track(s)}", np.concatenate(x), SR)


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
    if s.get('line') and not s.get('voiceover'):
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


def graph(p, s, d, foley=False, fast=True):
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
    if p.get('lora'):  # plan-level LoRAs (e.g. a general style LoRA) stack on the turbo LoRA first
        g['lora_plan'] = {'class_type': 'LoraLoaderModelOnly', 'inputs': {
            'lora_name': p['lora'], 'strength_model': float(p.get('lora_strength', 1.0)), 'model': [model, 0]}}
        model = 'lora_plan'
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
    if s['fast'] and fast:  # last in the chain, after every LoRA: 3 of the 8 steps come from its cache
        g['fast'] = {'class_type': 'WASLiteCa', 'inputs': {
            'model': [model, 0], 'settings': 'fast', 'start_percent': 0.15, 'end_percent': 0.9, 'gate_rank': 3, 'warmup_steps': 8,
            'refresh_interval': 5, 'max_order': 1, 'forecast': 'taylor', 'correction': 'ttc'}}
        model = 'fast'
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
    if s.get('start_frame'):  # frame 0 is this picture; `upscale` works from the take and doesn't need it
        shutil.copyfile(s['start_frame'], f"{d['input']}/{start_name(s)}")
        g['first'] = {'class_type': 'LoadImage', 'inputs': {'image': f"{d['rel']}/{start_name(s)}"}}
        g['start'] = {'class_type': 'MiniMaxH3AddGuide', 'inputs': {
            'positive': ['r2v', 0], 'latent': ['r2v', 1], 'vae': ['vvae', 0], 'image': ['first', 0], 'frame_idx': 0}}
        g['guider']['inputs']['conditioning'] = ['start', 0]

    if s['sound'] == 'lock':
        track = lock_track(s)
        if not os.path.isfile(f"{d['input']}/{track}"):
            sys.exit(f"shot {s['id']}: lock track missing, run tts first")
        track = f"{d['rel']}/{track}"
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
    images, (head, tail) = 'dec', trims(s)
    if head:
        before, drop = current_take(p, d, by_id(p, s['prev'])), trims(by_id(p, s['prev']))[1]
        if not before or not os.path.isfile(latent_file(before)):
            sys.exit(f"shot {s['id']}: render {s['prev']} first")
        # after the voice lock: the node keeps the audio mask it gets. hold_audio off, the lock track already has that sound
        g['before'] = {'class_type': 'GeiruLoadLatent', 'inputs': {
            'latent_path': f"{d['rel']}/latents/{os.path.basename(latent_file(before))}", 'clip_index': 1}}
        g['hold'] = {'class_type': 'H3ClownContextExperimental', 'inputs': {
            'latent': ['lock', 0], 'previous_shot': ['before', 0], 'head_frames': HELD + drop, 'drop_last': drop, 'drop_first': 0,
            'hold_audio': False, 'first_shot': 1, 'audio_drop_last': 0, 'audio_feather_ticks': 0, 'degradation_protection': False}}
        g['sample']['inputs']['latent_image'] = ['hold', 0]
    if tail or not foley:  # for the shot that continues this one, and for `upscale`
        n = max([int(x[:-5].rsplit('_', 1)[1]) for x in takes(d, s['id'])], default=0) + 1
        g['keep'] = {'class_type': 'GeiruSaveLatent', 'inputs': {
            'latent': ['sample', 0], 'filename_prefix': f"{d['rel']}/latents/{s['id']}", 'clip_index': n}}
    if head or tail:
        g['pos'] = {'class_type': 'PrimitiveInt', 'inputs': {'value': 2}}
        g['trim'] = {'class_type': 'GeiruH3ContextTrimExperimental', 'inputs': {
            'images': ['dec', 0], 'audio': [audio, 0], 'overlap_frames': HELD + DROP, 'drop_last': DROP, 'fps': float(FPS),
            'shot_number': ['pos', 0], 'first_shot': 1 if head else 2, 'last_shot': 3 if tail else 2}}
        images = 'trim'
    sound = ['trim', 1] if images == 'trim' else [audio, 0]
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
        g['faces'] = {'class_type': 'MaskFacesForFoley', 'inputs': {'images': [images, 0], 'confidence': 0.3, 'expand': 1.5}}
        g['fxlevel'] = {'class_type': 'FoleyLevel', 'inputs': {
            'audio': ['foley', 0], 'loud_parts_db': float(fx_db(p, s)), 'max_floor_db': float(p['room_db'] + 10), 'highpass_hz': 80.0}}
        g['mix'] = {'class_type': 'AudioMerge', 'inputs': {
            'audio1': sound, 'audio2': ['fxlevel', 0], 'merge_method': 'add'}}
        sound = ['mix', 0]
    g['vid'] = {'class_type': 'CreateVideo', 'inputs': {'fps': FPS, 'images': [images, 0], 'audio': sound}}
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
    settle(p, dirs(p))
    cmd_foley(p, a)


def render_on(p, s, d, inst):
    """Render one shot on an instance. On the other instance the inputs are lent to it and the results moved back."""
    g, own = graph(p, s, d), inst == p['instance']
    if own:
        return render(p, g)
    q = dict(p, instance=inst)
    o = dirs(q)
    names = ([lock_track(s)] if s['sound'] == 'lock' else []) + ([start_name(s)] if s.get('start_frame') else [])
    for f in names + [n for cid in s['characters'] for n in ref_names(p, cid)]:
        shutil.copyfile(f"{d['input']}/{f}", f"{o['input']}/{f}")
    os.makedirs(f"{o['output']}/latents", exist_ok=True)
    if s.get('prev'):
        f = latent_file(current_take(p, d, by_id(p, s['prev'])))
        shutil.copyfile(f, f"{o['output']}/latents/{os.path.basename(f)}")
    n = max([int(x[:-5].rsplit('_', 1)[1]) for x in takes(d, s['id'])], default=0) + 1
    for f in takes(o, s['id']):
        os.remove(f)
    ok, err = render(q, g)
    if ok:
        os.makedirs(f"{d['output']}/latents", exist_ok=True)
        shutil.move(f"{o['output']}/latents/{s['id']}_{n:05d}.safetensors", f"{d['output']}/latents/{s['id']}_{n:05d}.safetensors")
        shutil.move(takes(o, s['id'])[-1], f"{d['output']}/{s['id']}_{n:05d}_.mp4")
    return ok, err


def render_shots(p, a):
    d = dirs(p)
    only = set(a.only.split(',')) if a.only else None
    if a.both and p['instance'] != 'open':
        sys.exit('--both is for plans on the open instance; secure material stays on the secure one')
    todo = [whole_take(p, s) for s in p['shots'] if s['type'] == 'shot' and not s.get('prev')]
    todo = [g for g in todo if not only or only & {s['id'] for s in g}]
    lock, failed = threading.Lock(), []

    def one(s, inst):
        old = outdated(p, d, s)
        if (only and s['id'] not in only and not old) or (takes(d, s['id']) and not a.redo and not old):
            return True
        if old:
            print(f"{s['id']}: {os.path.basename(current_take(p, d, s))} {old}", flush=True)
            if s.get('take') and not a.redo:
                print(f"shot {s['id']}: take {s['take']} is pinned, remove `take` to render a new one", flush=True)
                return False
        if s.get('prev') and (not current_take(p, d, by_id(p, s['prev'])) or outdated(p, d, by_id(p, s['prev']))):
            print(f"shot {s['id']}: render {s['prev']} first", flush=True)
            return False
        s.pop('whole', None)  # a new take is made with spare frames
        if s['sound'] == 'lock':
            prepare_audio(p, s, d)
        if s['fast'] and 'WASLiteCa' not in api(dict(p, instance=inst), '/object_info/WASLiteCa'):
            sys.exit(f"fast needs the LiteCa node on {inst}: run scripts/install-liteca-node.sh and restart ComfyUI")
        t = time.time()
        ok, err = render_on(p, s, d, inst)
        took = time.time() - t
        if ok and s.get('prev'):
            with lock:
                j = joins(d)
                j[os.path.basename(takes(d, s['id'])[-1])] = os.path.basename(current_take(p, d, by_id(p, s['prev'])))
                json.dump(j, open(f"{d['work']}/joins.json", 'w'), indent=1)
        print(f"{time.strftime('%H:%M:%S')} {s['id']} {shot_frames(p, s, d)}f seed {s['seed']} {inst} "
              f"{'OK ' + os.path.basename(takes(d, s['id'])[-1]) if ok else 'FAIL ' + err} {took:.0f}s", flush=True)
        return ok

    def work(inst):
        while True:
            with lock:
                group = todo.pop(0) if todo else None
            if not group:
                return
            for s in group:  # the shots of a longer take build on each other
                try:
                    ok = one(s, inst)
                except (Exception, SystemExit) as e:
                    print(f"{s['id']}: {e}", flush=True)
                    ok = False
                if not ok:
                    failed.append(s['id'])
                    break
    workers = [threading.Thread(target=work, args=(i,)) for i in (list(INSTANCES) if a.both else [p['instance']])]
    for w in workers:
        w.start()
    for w in workers:
        w.join()
    if failed:
        print(f'shots: not rendered: {failed}', flush=True)


# ---------------------------------------------------------------- upscale

def up_file(d, take):
    return f"{d['output']}/up/{os.path.basename(take)}"


def up_key(p, d, s):
    """What an upscaled shot was made from. It includes the shots before it in a longer take: their detail carries over."""
    before = whole_take(p, s)
    before = before[:[x['id'] for x in before].index(s['id']) + 1]
    return {**p['upscale'], 'takes': [os.path.basename(current_take(p, d, x) or '') for x in before]}


def up_state(d):
    f = f"{d['work']}/upscale.json"
    return json.load(open(f)) if os.path.isfile(f) else {}


def up_done(p, d, s):
    """The upscaled file of the shot's current take, or None."""
    take = current_take(p, d, s)
    ok = take and os.path.isfile(up_file(d, take)) and up_state(d).get(os.path.basename(take)) == up_key(p, d, s)
    return up_file(d, take) if ok else None


def upscale_graph(p, s, d, chain, index):
    """H3 Chain Upscale of one saved latent, with the models and conditioning the shot was rendered with."""
    full = graph(p, s, d, fast=False)
    model, g, need = full['guider']['inputs']['model'], {}, ['r2v', 'vvae']
    need.append(model[0])
    while need:
        k = need.pop()
        if k not in g:
            g[k] = full[k]
            need += [v[0] for v in full[k]['inputs'].values() if isinstance(v, list) and v and v[0] in full]
    u, drop = p['upscale'], trims(by_id(p, s['prev']))[1] if s.get('prev') else 0
    g['up'] = {'class_type': 'MiniMaxH3ChainUpscale', 'inputs': {
        'model': model, 'vae': ['vvae', 0], 'conditioning': ['r2v', 0], 'chain_folder': f'{chain}/low', 'output_folder': f'{chain}/high',
        'clip_index': index, 'pin_length': str(HELD), 'geiru_drop_last': str(drop or 'off'), 'joins': 'chained', 'follow_save_latent': False,
        'upscale_model': UPSCALE_MODEL, 'scale': u['scale'], 'custom_scale': 2.0, 'refine': True, 'sampler_name': 'euler',
        'start_noise': float(u['start_noise']), 'upscale_steps': int(u['steps']), 'lora_source': 'from the wire',
        # 30000: three tiles per step at 1728x960. One 60000-token tile took 6 min per step on a V100 instead of 3
        'token_budget': 30000, 'tile_overlap': 64, 'min_tile_size': 256, 'blend_curve': 'smooth',
        'make_video': True, 'sound': 'silent', 'codec': 'H.264', 'crf': 14, 'encoder_speed': 'medium', 'audio_kbps': '320',
        'keep_frames': False, 'gpu_encode': False, 'make_movie': False, 'frame_rate': '24',
        'smooth_model': '(no models in models/frame_interpolation)', 'run_upscale': True, 'save_copies': False, 'sharpen': 0.0}}
    return g


def upscale_server(p, gpu):
    """A private ComfyUI (localhost) on one card, with the upscale packs and the plan's own folders. It ends with this process."""
    _, ind, outd = INSTANCES[p['instance']]
    home, port = f'{ROOT}/var/h3-trailer/upscale-server/gpu{gpu}', 8200 + int(gpu)
    os.makedirs(f'{home}/user', exist_ok=True)
    open(f'{home}/paths.yaml', 'w').write(f'h3up:\n  custom_nodes: {UPSCALE_NODES}\n')
    env = dict(os.environ, CUDA_DEVICE_ORDER='PCI_BUS_ID', CUDA_VISIBLE_DEVICES=str(gpu), PYTORCH_CUDA_ALLOC_CONF='expandable_segments:True',
               # the lease already cleared the card and restores its model: keep the free_gpu node out of it
               FREE_GPU_PATHS='/off', FREE_GPU_IDLE_SECS='0', FREE_GPU_RESTORE='')
    proc = subprocess.Popen(
        [sys.executable, 'main.py', '--listen', '127.0.0.1', '--port', str(port), '--disable-pinned-memory', '--disable-cuda-graphs',
         '--fp16-unet', '--output-directory', f'{ROOT}/comfyui/{outd}', '--input-directory', f'{ROOT}/comfyui/{ind}',
         '--temp-directory', f'{home}/temp', '--user-directory', f'{home}/user',
         '--database-url', f'sqlite:///{home}/user/comfyui.db', '--extra-model-paths-config', f'{home}/paths.yaml'],
        cwd=f'{ROOT}/comfyui', env=env, stdout=open(f'{home}/server.log', 'w'), stderr=subprocess.STDOUT,
        preexec_fn=lambda: ctypes.CDLL(None).prctl(1, signal.SIGTERM))  # PR_SET_PDEATHSIG
    INSTANCES[f'up{gpu}'] = (f'http://127.0.0.1:{port}', ind, outd)
    for _ in range(90):
        time.sleep(2)
        if proc.poll() is not None:
            break
        try:
            if 'MiniMaxH3ChainUpscale' in api(dict(p, instance=f'up{gpu}'), '/object_info/MiniMaxH3ChainUpscale'):
                return proc
            break
        except OSError:
            pass
    proc.terminate()
    sys.exit(f'upscale: the server on GPU {gpu} did not start with the upscale nodes, see {home}/server.log')


def upscale_take(p, d, group, inst):
    """Upscale the shots of one take in order. Each continues the detail of the one before it."""
    chain = f"{d['rel']}/up/chain_{group[0]['id']}"
    root = f"{d['output']}/up/chain_{group[0]['id']}"
    shutil.rmtree(root, ignore_errors=True)
    os.makedirs(f'{root}/low')
    for i, s in enumerate(group, 1):
        shutil.copyfile(latent_file(current_take(p, d, s)), f'{root}/low/clip_{i:05d}.safetensors')
    for i, s in enumerate(group, 1):
        t, take = time.time(), current_take(p, d, s)
        ok, err = render(dict(p, instance=inst), upscale_graph(p, s, d, chain, i))
        if not ok:
            raise RuntimeError(f"{s['id']}: {err}")
        clip, (head, tail) = f'{root}/high/clip_{i:05d}/clip_{i:05d}.mp4', trims(s)
        n, want = frame_count(clip) - head - tail, frame_count(take)
        if n != want:
            raise RuntimeError(f"{s['id']}: {n} upscaled frames for a take of {want}")
        subprocess.run(['ffmpeg', '-v', 'error', '-y', '-i', clip, '-vf', f'trim=start_frame={head}:end_frame={head + want},setpts=PTS-STARTPTS',
                        '-an', '-c:v', 'libx264', '-crf', '14', '-pix_fmt', 'yuv420p', up_file(d, take)], check=True)
        yield s, take, time.time() - t
    shutil.rmtree(root)


def cmd_upscale(p, a):
    """Upscale the current takes on private ComfyUI servers. The cards are leased, so their LLMs are offline meanwhile."""
    import gpu_lease
    d = dirs(p)
    only = set(a.only.split(',')) if a.only else None
    shots = [s for s in p['shots'] if s['type'] == 'shot']
    bad = [s['id'] for s in shots if not current_take(p, d, s) or outdated(p, d, s)]
    if bad:
        sys.exit(f'upscale: {bad} not rendered or out of date, run shots')
    todo = [whole_take(p, s) for s in shots if not s.get('prev')]
    todo = [g for g in todo if (not only or only & {s['id'] for s in g}) and (a.redo or not all(up_done(p, d, s) for s in g))]
    bare = [s['id'] for g in todo for s in g if not os.path.isfile(latent_file(current_take(p, d, s)))]
    if bare:
        sys.exit(f"upscale: no saved latent for {bare} (rendered by an older version). Run shots --only {','.join(bare)} --redo")
    if not todo:
        print('upscale: nothing to do')
        return
    if a.both and p['instance'] != 'open':
        sys.exit('--both is for plans on the open instance')
    cards = ['1', '2'] if a.both else ['1' if p['instance'] == 'open' else '2']
    leases, servers, lock, failed = [], [], threading.Lock(), []

    def work(gpu):
        while True:
            with lock:
                group = todo.pop(0) if todo else None
            if not group:
                return
            try:
                for s, take, took in upscale_take(p, d, group, f'up{gpu}'):
                    with lock:
                        st = up_state(d)
                        st[os.path.basename(take)] = up_key(p, d, s)
                        json.dump(st, open(f"{d['work']}/upscale.json", 'w'), indent=1)
                    print(f"{time.strftime('%H:%M:%S')} {s['id']} GPU {gpu} OK up/{os.path.basename(take)} {took:.0f}s", flush=True)
            except (Exception, SystemExit) as e:
                print(f"{group[0]['id']}: upscale failed: {e}", flush=True)
                failed.append(group[0]['id'])
    signal.signal(signal.SIGTERM, lambda *_: sys.exit('upscale: stopped'))
    try:
        for g in cards:
            try:
                leases.append(gpu_lease.acquire(g, 'h3-trailer', f"upscale {p['name']}"))
            except gpu_lease.LeaseError as e:
                sys.exit(f'upscale: {e}')
        servers += [upscale_server(p, g) for g in cards]
        workers = [threading.Thread(target=work, args=(g,), daemon=True) for g in cards]
        for w in workers:
            w.start()
        for w in workers:
            w.join()
    finally:
        for s in servers:
            s.terminate()
        for s in servers:
            s.wait(60)
        for x in leases:
            gpu_lease.release(x)
    if failed:
        sys.exit(f'upscale: not done: {failed}')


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


def take_names(p, d, s):
    """What effects are made for: the take, or all takes of a longer take ('a.mp4+b.mp4'). None if one is missing."""
    t = [current_take(p, d, x) for x in whole_take(p, s)]
    return None if None in t else '+'.join(os.path.basename(x) for x in t)


def effects(p, d, s):
    """The effects entry for the shot's current take (shared by the shots of a longer take), or None."""
    r = sound_state(d).get(whole_take(p, s)[0]['id'])
    return r if r and r['take'] == take_names(p, d, s) else None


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
        if s['type'] != 'shot' or s.get('prev') or not s.get('foley') or s['sound'] != 'lock':
            continue
        group = whole_take(p, s)
        if only and not only & {x['id'] for x in group}:
            continue
        base = take_names(p, d, s)
        if not base or any(outdated(p, d, x) for x in group):
            print(f"{s['id']}: skipped (no take yet)" if not base else f"{s['id']}: skipped (run shots, a take is outdated)")
            continue
        old = st.get(s['id'], {})
        if old.get('prompt') == s['foley'] and old.get('take') == base and not a.redo:
            continue
        name = f"take_{s['id']}.mp4"
        take, parts = f"{d['input']}/{name}", [current_take(p, d, x) for x in group]
        if len(parts) == 1:
            shutil.copyfile(parts[0], take)
        else:  # one sound track over the joins
            subprocess.run(['ffmpeg', '-v', 'error', '-y', *sum((['-i', x] for x in parts), []), '-filter_complex',
                            ''.join(f'[{i}:v]' for i in range(len(parts))) + f'concat=n={len(parts)}:v=1:a=0[v]', '-map', '[v]',
                            '-r', str(FPS), '-c:v', 'libx264', '-crf', '14', '-pix_fmt', 'yuv420p', take], check=True)
        seed = int(s.get('foley_seed', s['seed'])) + (100 if a.redo else 0) * (1 + old.get('rolls', 0))
        t = time.time()
        hits = contact_times(s, take)
        if hits:
            print(f"{s['id']}: sounds placed at {hits}", flush=True)
        r = pick_sound(p, d, s['id'], s['foley'], frame_count(take) / FPS, seed, snd.score_effects, f"{d['rel']}/{name}", hits)
        os.remove(take)
        r.update(take=base, rolls=old.get('rolls', 0) + (1 if a.redo else 0), muted=r['speech'] >= 0.2)
        put(s['id'], r)
        note = 'OK' if r['ok'] else ('MUTED: every candidate has voices, change `foley`' if r['muted'] else 'NOISY: best of a bad lot, change `foley` or --redo')
        if r.get('sync', 1.0) < 0.6:
            note += ', TIMING UNSURE (takes disagree; give `hits`)'
        print(f"{time.strftime('%H:%M:%S')} {s['id']} effects for {base}: seed {r['seed']} {note} {time.time() - t:.0f}s", flush=True)


def cmd_music(p, a):
    """Instrumental score from music.prompt (ACE-Step 1.5), as long as the part of the cut it plays under."""
    d, m = dirs(p), p.get('music') or {}
    if not m.get('prompt'):
        sys.exit('music: give music.prompt (and optionally bpm, key, seed, until)')
    need = music_end(p, [part_frames(p, s, d) for s in p['shots']]) / FPS
    sec = need * 1.6 + 5  # longer than needed: the best stretch is cut out, without a silent intro or an early ending
    g = {'ck': {'class_type': 'CheckpointLoaderSimple', 'inputs': {'ckpt_name': MUSIC_MODEL}},
         # ACE-Step overflows to NaN in fp16, which a V100 gets by default
         'f32': {'class_type': 'ModelComputeDtype', 'inputs': {'model': ['ck', 0], 'dtype': 'fp32'}},
         'shift': {'class_type': 'ModelSamplingAuraFlow', 'inputs': {'model': ['f32', 0], 'shift': 3.0}},
         'text': {'class_type': 'TextEncodeAceStepAudio1.5', 'inputs': {
             'clip': ['ck', 1], 'tags': m['prompt'], 'lyrics': m.get('structure', '[Instrumental]'), 'seed': int(m.get('seed', 1)),
             'bpm': int(m.get('bpm', 90)), 'duration': sec, 'timesignature': '4', 'language': 'en',
             'keyscale': m.get('key', 'D minor'), 'generate_audio_codes': True, 'cfg_scale': 2.0, 'temperature': 0.85,
             'top_p': 0.9, 'top_k': 0, 'min_p': 0.0}},
         'zero': {'class_type': 'ConditioningZeroOut', 'inputs': {'conditioning': ['text', 0]}},
         'lat': {'class_type': 'EmptyAceStep1.5LatentAudio', 'inputs': {'seconds': sec, 'batch_size': 1}},
         'ks': {'class_type': 'KSampler', 'inputs': {
             'model': ['shift', 0], 'seed': int(m.get('seed', 1)), 'steps': 8, 'cfg': 1.0, 'sampler_name': 'euler',
             'scheduler': 'simple', 'positive': ['text', 0], 'negative': ['zero', 0], 'latent_image': ['lat', 0], 'denoise': 1.0}},
         'dec': {'class_type': 'VAEDecodeAudio', 'inputs': {'samples': ['ks', 0], 'vae': ['ck', 2]}},
         'save': {'class_type': 'SaveAudio', 'inputs': {'audio': ['dec', 0], 'filename_prefix': f"{d['rel']}/music"}}}
    import h3_sound as snd
    got, first = [], int(m.get('seed', 1))
    for seed in range(first, first + int(m.get('candidates', 4))):
        g['text']['inputs']['seed'] = g['ks']['inputs']['seed'] = seed
        g['save']['inputs']['filename_prefix'] = f"{d['rel']}/score_{seed}"
        ok, err = render(p, g)
        if not ok:
            sys.exit(f'music failed: {err}')
        f = sorted(glob.glob(f"{d['output']}/score_{seed}_*.flac"))[-1]
        m = snd.read(f)
        tries = [(x, snd.score_music(m[x * SR:round((x + need) * SR)], speech=False)) for x in range(int(len(m) / SR - need) + 1)]
        at = min(tries, key=lambda x: x[1]['cost'])[0]
        r = dict(snd.score_music(m[at * SR:round((at + need) * SR)]), start=at)
        got.append((r['cost'], seed, f, at))
        print(f"    seed {seed}: " + ' '.join(f'{k} {v}' for k, v in r.items()), flush=True)
    cost, seed, f, at = min(got)
    if cost >= 1000:
        sys.exit('music: no take has sound')
    n = len(glob.glob(f"{d['output']}/music_*.flac")) + 1
    keep = f"{d['output']}/music_{n:05d}.flac"
    subprocess.run(['ffmpeg', '-v', 'error', '-y', '-ss', str(at), '-i', f, '-t', f'{need:.3f}',
                    '-af', f"afade=t=in:d={1.0 if at else 0.02}", keep], check=True)
    for x in got:
        os.remove(x[2])
    print(f"music: {keep} ({need:.0f} s, seed {seed})")


def music_file(p, d):
    m = p.get('music') or {}
    return m.get('file') or (sorted(glob.glob(f"{d['output']}/music_*.flac")) or [None])[-1]


def part_frames(p, s, d):
    """Frames a title or shot plays for in the cut."""
    if s['type'] == 'title':
        return round(float(s.get('seconds', 2.5)) * FPS)
    f = shot_frames(p, s, d) or sys.exit(f"shot {s['id']}: run tts first")
    return f - sum(trims(s)) + round(float((s.get('end') or {}).get('hold', 0)) * FPS)


def music_end(p, frames):
    """Frame at which the music stops: the start of the part named in music.until, or the end of the cut."""
    until = (p.get('music') or {}).get('until')
    n = next((i for i, s in enumerate(p['shots']) if s['id'] == until), len(frames))
    return sum(frames[:n])


def music_track(p, d, voiced, frames):
    """The score at music.lufs, one steady step lower (music.duck_db) around each line. voiced: bool per sample."""
    import numpy as np
    import soundfile as sf
    from scipy.ndimage import uniform_filter1d
    import h3_sound as snd
    m, total = p.get('music') or {}, len(voiced)
    f = music_file(p, d)
    if not f:
        return 0
    n = min(total, round(music_end(p, frames) / FPS * SR))
    tmp = f"{d['work']}/assemble/music.wav"
    subprocess.run(['ffmpeg', '-v', 'error', '-y', '-stream_loop', '-1', '-i', f, '-t', f'{n / SR:.3f}', '-ac', '2', '-ar', str(SR), tmp], check=True)
    x = snd.voice_level(sf.read(tmp, always_2d=True)[0], float(m.get('lufs', -30)))[:n]
    # lines closer than 1.2 s share one dip; the level moves over 0.5 s
    w, k = 100, round(1.2 * 100)
    v = np.pad(voiced[:len(voiced) // (SR // w) * (SR // w)].reshape(-1, SR // w).any(1), k)
    v = np.array([v[max(0, i - k // 2):i + k // 2].any() for i in range(len(v))])
    v = ~np.array([(~v)[max(0, i - k // 4):i + k // 4].any() for i in range(len(v))])
    g = uniform_filter1d(np.where(v[k:-k], float(m.get('duck_db', -7)), 0.0), w // 2)
    g = np.interp(np.arange(len(x)) / SR, np.arange(len(g)) / w, g)
    x = x * (10 ** (g / 20))[:, None]
    e = min(len(x), round(float(m.get('fade_out', 1.0)) * SR))
    x[len(x) - e:] *= np.linspace(1, 0, e)[:, None] ** 2
    out = np.zeros((total, 2))
    out[:len(x)] = x
    return out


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
    r = effects(p, d, s)
    if s.get('foley') and r and not r['muted']:
        group = whole_take(p, s)
        at = round(sum(frame_count(current_take(p, d, x)) for x in group[:group.index(s)]) / FPS * SR)
        db = fx_db(p, dict(s, line=any(x.get('line') for x in group)))
        m = snd.level(snd.read(r['file']), db, p['room_db'] + 10)
        m = snd.fades(np.stack([m, m], 1), 0.02)[at:at + n]
        out[:len(m)] += m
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
            tone = tone[:b - a]
            out[a:a + len(tone)] += snd.fades(tone, 0.15)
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
            if s.get('line') and s.get('voiceover'):
                r.update(words_ok=round(acc, 2), heard=said)
                line = f'  words {acc:4.2f}  voiceover  heard: {said}'
            elif s.get('line'):
                import h3_lips
                lip, strip = h3_lips.lips(f, _audio16k(f"{d['input']}/{s['id']}.wav"), FPS)
                strips.append(strip)
                r.update(words_ok=round(acc, 2), heard=said, lip_match=None if lip is None else round(lip, 2))
                line = (f'  words {acc:4.2f}  lips ' + ('NO FACE' if lip is None else f"{lip:4.2f}{'' if lip >= h3_lips.OK else ' MOUTH SHUT?'}")
                        + f'  heard: {said}')
            else:  # no line: any speech here is foley murmur that got through
                r.update(stray_speech=said)
                line = f'  STRAY SPEECH: {said}' if said else '  no speech (ok)'
            fx = effects(p, d, s)
            if s.get('foley') and s['sound'] == 'lock':
                r['effects'] = fx
                line += '\n' + ' ' * 9 + ('effects: ' + ('MISSING, run foley' if not fx else 'MUTED (voices)' if fx['muted']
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


def text_filter(text, h, sub=None, start=None, dur=0.6):
    """Centred title lines, plus an optional smaller line. With `start` the text fades in over `dur` seconds from there."""
    big, small, out = h // 12, h // 24, []
    rows = [(x, big) for x in text.split('\n')] + [(x, small) for x in (sub or '').split('\n') if x]
    y = f'(h-{sum(int(z * 1.5) for _, z in rows)})/2'
    alpha = f":alpha='clip((t-{start:.2f})/{dur},0,1)'" if start is not None else ''
    for x, z in rows:
        x = x.replace('\\', '\\\\').replace(':', '\\:').replace('%', '\\%').replace("'", '\u2019')
        # y_align=font: rows with and without descenders keep the same spacing
        out.append(f"drawtext=fontfile={FONT}:text='{x}':fontcolor=white:fontsize={z}:x=(w-tw)/2:y={y}:y_align=font{alpha}")
        y += f'+{int(z * 1.5)}'
    return ','.join(out)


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
             and not effects(p, d, s)]
    old = [s['id'] for s in p['shots'] if s['type'] == 'shot' and outdated(p, d, s)]
    if old:
        sys.exit(f'assemble: {old} no longer fit the shots around them, run shots')
    if stale:
        sys.exit(f'assemble: no effects for the current take of {stale}, run foley')
    if missing:
        sys.exit(f'assemble: shots not rendered yet: {missing}')
    if not clips:
        sys.exit('assemble: no shots')
    if a.upscaled:
        low = [s['id'] for s in p['shots'] if s['type'] == 'shot' and not up_done(p, d, s)]
        if low:
            sys.exit(f'assemble: {low} not upscaled yet, run upscale')
    pick = (lambda s: up_done(p, d, s)) if a.upscaled else (lambda s: current_take(p, d, s))
    w, h = probe_size(up_file(d, clips[0]) if a.upscaled else clips[0])
    tmp = f"{d['work']}/assemble"
    os.makedirs(tmp, exist_ok=True)
    parts = []
    for i, s in enumerate(p['shots']):
        out = f'{tmp}/{i:03d}_{s["id"]}.mp4'
        if s['type'] == 'title':
            sec = float(s.get('seconds', 2.5))
            vf = (f"{text_filter(s.get('text', ''), h, s.get('sub'))},"
                  f"fade=t=in:st=0:d=0.4,fade=t=out:st={max(0, sec - 0.4):.2f}:d=0.4")
            cmd = ['ffmpeg', '-v', 'error', '-y', '-f', 'lavfi', '-i', f'color=c=black:s={w}x{h}:r={FPS}:d={sec}',
                   '-t', f'{sec}', '-vf', vf]
        else:
            vf = f'scale={w}:{h}:force_original_aspect_ratio=decrease,pad={w}:{h}:(ow-iw)/2:(oh-ih)/2,fps={FPS}'
            if s.get('end'):  # fade to black, text comes up and stays
                e = s['end']
                hold, fd = float(e.get('hold', 0)), float(e.get('fade', 1.2))
                st = frame_count(current_take(p, d, s)) / FPS - fd
                vf += (f',tpad=stop_mode=clone:stop_duration={hold},fade=t=out:st={st:.2f}:d={fd}'
                       + (',' + text_filter(e['text'], h, e.get('sub'), st + fd / 2, 1.0) if e.get('text') else ''))
            cmd = ['ffmpeg', '-v', 'error', '-y', '-i', pick(s), '-vf', vf]
        cmd += ['-c:v', 'libx264', '-crf', '16', '-pix_fmt', 'yuv420p', '-an', out]
        subprocess.run(cmd, check=True)
        parts.append(out)
    import numpy as np
    import soundfile as sf
    import h3_sound as snd
    lengths = [frame_count(x) for x in parts]
    ends = np.cumsum(lengths)
    marks = [0] + [int(round(e / FPS * SR)) for e in ends]
    track = np.zeros((marks[-1], 2))
    spans, voiced = [], np.zeros(marks[-1], bool)
    for s, i0, i1 in zip(p['shots'], marks, marks[1:]):
        spans.append((i0, i1, 'title' if s['type'] == 'title' else s.get('room')))
        if s['type'] == 'shot':
            x = mix_shot(p, s, d, i1 - i0)
            if s.get('line'):
                loud = np.flatnonzero(np.abs(snd.read(f"{d['input']}/{s['id']}.wav")) > 0.01)
                voiced[i0 + loud[0]:min(i1, i0 + loud[-1])] = True
            track[i0:i1] += x
    track += room_track(p, d, spans, marks[-1])
    end = p['shots'][-1].get('end') or {}
    n = round(float(end.get('hold', 0)) * SR)
    if n:  # the sound goes out with the picture, over the held black
        track[-n:] *= np.linspace(1, 0, n)[:, None] ** 2
    track += music_track(p, d, voiced, lengths)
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
    final = f"{d['output']}/{p['name']}_trailer{'_upscaled' if a.upscaled else ''}.mp4"
    src, pre = ['-i', cut, '-i', mixwav], '[1:a]'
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
        fr = fr and fr - sum(trims(s))
        sec = fr / FPS + float((s.get('end') or {}).get('hold', 0)) if fr else 0
        total += sec
        tts = '-' if not s.get('line') else ('ok' if os.path.isfile(f"{d['work']}/tts/{s['id']}.wav") else 'todo')
        cur = current_take(p, d, s)
        rows.append(f"{s['id']:8s} shot   {(str(fr) + 'f') if fr else '?':>5s} {sec:5.1f}s  tts {tts:4s} "
                    f"takes {len(takes(d, s['id']))}  using {os.path.basename(cur) if cur else '-'}  seed {s['seed']}"
                    + ('  fast' if s['fast'] else '') + (f"  continues {s['prev']}" if s.get('prev') else '') + ('  OUTDATED, run shots' if outdated(p, d, s) else ''))
    print(f"{p['name']}: {len(p['shots'])} parts, ~{total:.0f} s, instance {p['instance']}, turbo {p['turbo']}\n"
          f"work {d['work']}\nshots {d['output']}")
    print('\n'.join(rows))


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('cmd', choices=['init', 'tts', 'shots', 'foley', 'music', 'review', 'upscale', 'assemble', 'status', 'graph'])
    ap.add_argument('plan')
    ap.add_argument('shot', nargs='?', help='shot id (graph)')
    ap.add_argument('--only', help='comma-separated shot ids')
    ap.add_argument('--redo', action='store_true', help='tts: overwrite lines; shots: render a new take')
    ap.add_argument('--both', action='store_true', help='shots, upscale: use both V100s')
    ap.add_argument('--upscaled', action='store_true', help='assemble: use the upscaled shots')
    ap.add_argument('--stage', choices=['tts', 'shots'], default='shots')
    a = ap.parse_args()
    p = load_plan(a.plan)
    settle(p, dirs(p))
    if a.cmd == 'graph':
        s = next((x for x in p['shots'] if x['id'] == a.shot), None) or sys.exit('graph: give a shot id')
        s.pop('whole', None)
        print(json.dumps(graph(p, s, dirs(p), foley=True), indent=1))
        return
    {'init': cmd_init, 'tts': cmd_tts, 'shots': cmd_shots, 'foley': cmd_foley, 'music': cmd_music, 'review': cmd_review, 'upscale': cmd_upscale,
     'assemble': cmd_assemble, 'status': cmd_status}[a.cmd](p, a)


if __name__ == '__main__':
    main()
