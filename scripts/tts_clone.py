#!/usr/bin/env python3
"""Voice-cloning TTS (ChatterBox, English) on the Titan X (idx0).

Clones the voice in a short reference sample (5-15 s of clean speech) and speaks each line.
One wav per line, 44.1 kHz stereo, peak-safe. Run with the tts venv:

  venvs/tts-chatterbox/bin/python scripts/tts_clone.py --sample voice.wav --text "Line." --out line.wav
  venvs/tts-chatterbox/bin/python scripts/tts_clone.py --sample voice.wav --lines lines.json --out-dir dir/

lines.json: [{"id": "s01", "text": "...", "exaggeration": 0.5, "cfg": 0.5, "temperature": 0.8, "seed": 1}, ...]
(only id and text are required). Prints one "id <seconds>" line per file written.
"""
import argparse, json, os, sys

os.environ.setdefault('CUDA_DEVICE_ORDER', 'PCI_BUS_ID')
os.environ.setdefault('CUDA_VISIBLE_DEVICES', '0')  # the Titan X; torch 2.6 cu124 still ships sm_50 kernels

import torch, torchaudio  # noqa: E402

MODEL_DIR = '/srv/ai/comfyui/models/TTS/chatterbox/English'
OUT_SR = 44100


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--sample', required=True, help='reference voice wav/mp3 (5-15 s, one speaker, no music)')
    ap.add_argument('--text')
    ap.add_argument('--out')
    ap.add_argument('--lines', help='JSON list of {"id", "text", optional exaggeration/cfg/temperature/seed}')
    ap.add_argument('--out-dir')
    ap.add_argument('--exaggeration', type=float, default=0.5, help='emotion intensity, 0.25-2 (default 0.5)')
    ap.add_argument('--cfg', type=float, default=0.5, help='pace/adherence, lower = slower (default 0.5)')
    ap.add_argument('--temperature', type=float, default=0.8)
    ap.add_argument('--seed', type=int, default=0)
    ap.add_argument('--device', default='cuda' if torch.cuda.is_available() else 'cpu')
    a = ap.parse_args()
    if a.lines:
        if not a.out_dir:
            ap.error('--lines needs --out-dir')
        jobs = [(j['id'], j['text'], j, os.path.join(a.out_dir, f"{j['id']}.wav")) for j in json.load(open(a.lines))]
        os.makedirs(a.out_dir, exist_ok=True)
    elif a.text and a.out:
        jobs = [('line', a.text, {}, a.out)]
    else:
        ap.error('give --text and --out, or --lines and --out-dir')

    from chatterbox.tts import ChatterboxTTS
    tts = ChatterboxTTS.from_local(MODEL_DIR, a.device)
    tts.prepare_conditionals(a.sample, exaggeration=a.exaggeration)
    for jid, text, opt, out in jobs:
        torch.manual_seed(int(opt.get('seed', a.seed)))
        wav = tts.generate(text, exaggeration=float(opt.get('exaggeration', a.exaggeration)),
                           cfg_weight=float(opt.get('cfg', a.cfg)), temperature=float(opt.get('temperature', a.temperature)))
        wav = torchaudio.functional.resample(wav.cpu().float(), tts.sr, OUT_SR)
        wav = wav * min(1.0, 0.89 / max(1e-6, float(wav.abs().max())))  # about -1 dBFS peak
        os.makedirs(os.path.dirname(os.path.abspath(out)), exist_ok=True)
        torchaudio.save(out, wav.repeat(2, 1) if wav.shape[0] == 1 else wav, OUT_SR)
        print(jid, f'{wav.shape[-1] / OUT_SR:.2f}', flush=True)


if __name__ == '__main__':
    sys.exit(main())
