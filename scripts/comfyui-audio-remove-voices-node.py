"""
audio_remove_voices - ComfyUI node: strip voices from an AUDIO with Demucs, keep everything else.

Why: MMAudio (video-to-audio foley) turns moving lips into speech-like murmur, even with "speech"
in its negative prompt. Under a locked dialogue line that sounds like an echo or a second
speaker, and in shots without dialogue like clipped words (docs/h3-trailer.md, ADR-0058).
Running the foley through this node before mixing keeps the footsteps, room tone and impacts
and drops the voices.

Outputs: `no_voices` (sum of every Demucs stem except vocals) and `voices` (the removed part,
for checking). Same length, sample rate and channel count as the input. Optional `target_lufs`
sets the loudness of `no_voices` (BS.1770, pyloudnorm). The gain is capped by `max_gain_db`, so
near-silence is not pumped up into Demucs artifacts, and the peak is kept under -1 dBFS.
Needs the `demucs` package in the ComfyUI venv. The weights come from the Hugging Face cache
(adefossez/HTDemucs, downloaded on first use).
Installed to comfyui/custom_nodes/audio_remove_voices.py by scripts/install-comfyui-instances.sh.
"""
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
        }}

    def run(self, audio, model, unload_after, target_lufs=0.0, max_gain_db=12.0):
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
        if target_lufs < 0:
            rest = set_loudness(rest, int(sr), target_lufs, max_gain_db)
        return ({"waveform": rest, "sample_rate": sr}, {"waveform": voc, "sample_rate": sr})


NODE_CLASS_MAPPINGS = {"AudioRemoveVoices": AudioRemoveVoices}
NODE_DISPLAY_NAME_MAPPINGS = {"AudioRemoveVoices": "Audio Remove Voices (Demucs)"}
