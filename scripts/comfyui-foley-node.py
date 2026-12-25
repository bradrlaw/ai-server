"""
foley_nodes - ComfyUI nodes that make MMAudio foley usable under dialogue (docs/h3-trailer.md, ADR-0058).

Why: MMAudio (video-to-audio) turns moving lips into speech-like murmur, even with "speech" in
its negative prompt. While a face talks it makes murmur *instead of* the other sounds (footsteps
only started once the mouth closed). Under a locked dialogue line that sounds like an echo or a
second speaker, and in shots without dialogue like clipped words.

- Mask Faces For Foley: blacks out faces (face_yolov8m) in the frames MMAudio sees, so it follows
  the body and the scene. The rendered video is not touched.
- Audio Remove Voices: Demucs keeps every stem but vocals, so murmur that still gets through is dropped.
  It also high-passes the rest (rumble/hum that "ambience" prompts and the separation leave), sets its
  loudness, and can hold the steady bed (room tone, hiss) down while footsteps and impacts keep their level.

Audio Remove Voices:

Outputs: `no_voices` (sum of every Demucs stem except vocals) and `voices` (the removed part,
for checking). Same length, sample rate and channel count as the input. Optional `target_lufs`
sets the loudness of `no_voices` (BS.1770, pyloudnorm). The gain is capped by `max_gain_db`, so
near-silence is not pumped up into Demucs artifacts, and the peak is kept under -1 dBFS.
Needs the `demucs` package in the ComfyUI venv. The weights come from the Hugging Face cache
(adefossez/HTDemucs, downloaded on first use).
Mask Faces For Foley needs ultralytics and comfyui/models/ultralytics/bbox/face_yolov8m.pt.
Installed to comfyui/custom_nodes/foley_nodes.py by scripts/install-comfyui-instances.sh.
"""
import os
import torch

MODELS = ["htdemucs", "htdemucs_ft"]
_cache = {}


def _model(name):
    if name not in _cache:
        from demucs.pretrained import get_model
        _cache.clear()
        net = get_model(name)
        net.eval()
        _cache[name] = net
    return _cache[name]


def remove_voices(waveform, sr, model="htdemucs", device=None):
    """waveform [B, C, T] -> (no_voices, voices), both [B, C, T] at sr."""
    import torchaudio
    from demucs.apply import apply_model
    net = _model(model)
    dev = device or torch.device("cpu")
    msr = int(net.samplerate)
    vi = list(net.sources).index("vocals")
    keep, drop = [], []
    for wav in waveform:
        wav = wav[None] if wav.dim() == 1 else wav
        ch, n = wav.shape[0], wav.shape[-1]
        x = wav.float()
        x = x.repeat(2, 1) if ch == 1 else x[:2]
        if sr != msr:
            x = torchaudio.functional.resample(x, sr, msr)
        ref = x.mean(0)
        mu, sd = ref.mean(), ref.std().clamp_min(1e-8)
        with torch.no_grad():
            src = apply_model(net.to(dev), ((x - mu) / sd)[None].to(dev), device=dev, split=True,
                              overlap=0.25, progress=False)[0]
        src = (src * sd).cpu()  # the mean offset is ~0 for audio; adding it to every stem would multiply it
        voc = src[vi]
        rest = src.sum(0) - voc
        out = []
        for y in (rest, voc):
            if sr != msr:
                y = torchaudio.functional.resample(y, msr, sr)
            y = y[..., :n]
            if y.shape[-1] < n:
                y = torch.nn.functional.pad(y, (0, n - y.shape[-1]))
            out.append(y.mean(0, keepdim=True) if ch == 1 else y)
        keep.append(out[0])
        drop.append(out[1])
    return torch.stack(keep), torch.stack(drop)


def set_loudness(w, sr, target_lufs, max_gain_db):
    """w [B, C, T]: gain each item toward target_lufs, at most max_gain_db up, peak <= -1 dBFS."""
    import pyloudnorm
    meter = pyloudnorm.Meter(sr)
    out = []
    for x in w:
        try:
            cur = meter.integrated_loudness(x.T.numpy().astype("float64"))
        except ValueError:  # shorter than one 400 ms block
            cur = float("-inf")
        gain = 0.0 if cur == float("-inf") else min(target_lufs - cur, max_gain_db)
        y = x * 10 ** (gain / 20)
        peak = float(y.abs().max())
        if peak > 0.891:
            y = y * (0.891 / peak)
        out.append(y)
    return torch.stack(out)


def limit_bed(w, sr, bed_db, knee_db=10.0, hop_s=0.01, win_s=0.05, release_s=0.12):
    """w [B, C, T]: pull the steady floor (20th percentile of 50 ms RMS: room tone, hiss) down to bed_db dBFS.
    Gain is reduced only near the floor: parts >= floor + knee_db (footsteps, impacts) keep their level. The gain
    opens at once (transients) and closes over release_s (no pumping). Never raises anything."""
    import numpy as np
    out = []
    for x in w:
        m = x.mean(0).double().numpy()
        hop, win = int(sr * hop_s), int(sr * win_s)
        pad = np.pad(m, (win // 2, win // 2))
        n = len(m) // hop + 1
        env = np.array([10 * np.log10((pad[i * hop:i * hop + win] ** 2).mean() + 1e-18) for i in range(n)])
        live = env[env > -90]
        floor = float(np.percentile(live, 20)) if len(live) else -200.0
        cut = max(0.0, floor - bed_db)
        if cut == 0:
            out.append(x)
            continue
        g = -cut * np.clip((floor + knee_db - env) / knee_db, 0, 1)
        a = np.exp(-hop_s / release_s)
        for i in range(1, n):
            if g[i] < g[i - 1]:
                g[i] = a * g[i - 1] + (1 - a) * g[i]
        gs = np.interp(np.arange(len(m)), np.arange(n) * hop, g)
        out.append(x * torch.from_numpy(10 ** (gs / 20)).to(x.dtype))
        print(f"[AudioRemoveVoices] bed floor {floor:.1f} dBFS -> {bed_db:.1f} (cut {cut:.1f} dB)")
    return torch.stack(out)


class AudioRemoveVoices:
    CATEGORY = "audio"
    RETURN_TYPES = ("AUDIO", "AUDIO")
    RETURN_NAMES = ("no_voices", "voices")
    FUNCTION = "run"
    DESCRIPTION = ("Removes voices from audio with Demucs and keeps the rest (footsteps, room tone, effects). "
                   "Use it on MMAudio foley before mixing it under dialogue: MMAudio makes speech-like murmur "
                   "from moving lips.")

    @classmethod
    def INPUT_TYPES(cls):
        return {"required": {
            "audio": ("AUDIO",),
            "model": (MODELS, {"default": "htdemucs", "tooltip": "htdemucs is fast; htdemucs_ft is 4x slower and a bit cleaner."}),
            "unload_after": ("BOOLEAN", {"default": True, "tooltip": "Free the Demucs model from VRAM after the run."}),
            "target_lufs": ("FLOAT", {"default": 0.0, "min": -70.0, "max": 0.0, "step": 0.5,
                                      "tooltip": "Loudness of no_voices. 0 = leave the level alone. Dialogue lines sit near -21 LUFS; "
                                                 "about -34 keeps effects under a line, -26 for shots without one."}),
            "max_gain_db": ("FLOAT", {"default": 12.0, "min": 0.0, "max": 40.0, "step": 0.5,
                                      "tooltip": "Most the level may go up, so near-silence isn't amplified into artifacts."}),
            "highpass_hz": ("FLOAT", {"default": 80.0, "min": 0.0, "max": 400.0, "step": 5.0,
                                      "tooltip": "Cut rumble/hum below this (24 dB/oct) before the level is set. 0 = off."}),
            "bed_max_db": ("FLOAT", {"default": 0.0, "min": -90.0, "max": 0.0, "step": 1.0,
                                     "tooltip": "After the loudness step, pull the steady floor (room tone, hiss) down to this dBFS; "
                                                "footsteps and impacts keep their level. 0 = off. About -56 under a line, -48 without."}),
        }}

    def run(self, audio, model, unload_after, target_lufs=0.0, max_gain_db=12.0, highpass_hz=80.0, bed_max_db=0.0):
        import comfy.model_management as mm
        dev = mm.get_torch_device()
        try:
            rest, voc = remove_voices(audio["waveform"], int(audio["sample_rate"]), model, dev)
        finally:
            if unload_after:
                for net in _cache.values():
                    net.to("cpu")
                _cache.clear()
                mm.soft_empty_cache()
        sr = audio["sample_rate"]
        if highpass_hz > 0:
            import torchaudio
            for _ in range(2):
                rest = torchaudio.functional.highpass_biquad(rest, int(sr), float(highpass_hz))
        if target_lufs < 0:
            rest = set_loudness(rest, int(sr), target_lufs, max_gain_db)
        if bed_max_db < 0:
            rest = limit_bed(rest.float(), int(sr), bed_max_db)
        return ({"waveform": rest, "sample_rate": sr}, {"waveform": voc, "sample_rate": sr})


FACE_MODEL = "face_yolov8m.pt"
_face = {}


def _face_model():
    if "m" not in _face:
        import folder_paths
        from ultralytics import YOLO
        _face["m"] = YOLO(os.path.join(folder_paths.models_dir, "ultralytics", "bbox", FACE_MODEL))
    return _face["m"]


class MaskFacesForFoley:
    CATEGORY = "audio"
    RETURN_TYPES = ("IMAGE", "INT")
    RETURN_NAMES = ("images", "faces_found")
    FUNCTION = "run"
    DESCRIPTION = ("Blacks out faces in frames meant for MMAudio, so it makes the sounds of the action (footsteps, "
                   "impacts) instead of speech-like murmur from moving lips. Feed only MMAudio with it, not the video.")

    @classmethod
    def INPUT_TYPES(cls):
        return {"required": {
            "images": ("IMAGE",),
            "confidence": ("FLOAT", {"default": 0.3, "min": 0.05, "max": 0.95, "step": 0.05}),
            "expand": ("FLOAT", {"default": 1.5, "min": 1.0, "max": 3.0, "step": 0.1,
                                 "tooltip": "Box size relative to the detected face (covers the chin and jaw)."}),
        }}

    def run(self, images, confidence, expand):
        import comfy.model_management as mm
        model = _face_model()
        dev = mm.get_torch_device()
        out = images.clone()
        n, h, w = images.shape[0], images.shape[1], images.shape[2]
        found = 0
        for i in range(0, n, 16):
            batch = (images[i:i + 16, :, :, [2, 1, 0]].clamp(0, 1) * 255).byte().cpu().numpy()  # RGB -> BGR uint8
            res = model.predict(list(batch), conf=confidence, verbose=False, device=dev)
            for j, r in enumerate(res):
                for x0, y0, x1, y1 in r.boxes.xyxy.cpu().tolist():
                    cx, cy, bw, bh = (x0 + x1) / 2, (y0 + y1) / 2, (x1 - x0) * expand, (y1 - y0) * expand
                    out[i + j, max(0, int(cy - bh / 2)):min(h, int(cy + bh / 2)), max(0, int(cx - bw / 2)):min(w, int(cx + bw / 2)), :] = 0
                    found += 1
        mm.soft_empty_cache()
        print(f"[MaskFacesForFoley] {n} frames, {found} face boxes masked")
        return (out, found)


NODE_CLASS_MAPPINGS = {"AudioRemoveVoices": AudioRemoveVoices, "MaskFacesForFoley": MaskFacesForFoley}
NODE_DISPLAY_NAME_MAPPINGS = {"AudioRemoveVoices": "Audio Remove Voices (Demucs)",
                              "MaskFacesForFoley": "Mask Faces For Foley"}
