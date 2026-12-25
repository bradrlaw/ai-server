"""
foley_nodes - ComfyUI nodes that make MMAudio foley usable under dialogue (docs/h3-trailer.md, ADR-0058).

- Mask Faces For Foley: blacks out faces (face_yolov8m) in the frames MMAudio sees. Otherwise moving lips make it
  generate speech-like murmur instead of footsteps and impacts, whatever the negative prompt says.
- MMAudio Sampler (any fps, synced): the stock sampler assumes 8/25 fps input and stretches the motion features of
  short clips, so on 24 fps video every sound comes 0.1-0.2 s late. Needs ComfyUI-MMAudio.
- Foley Level: high-pass and one constant gain. Nothing follows the signal, so the background can't pump.

Mask Faces For Foley needs ultralytics and comfyui/models/ultralytics/bbox/face_yolov8m.pt.
Installed to comfyui/custom_nodes/foley_nodes.py by scripts/install-comfyui-instances.sh.
"""
import math
import os
import torch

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


class FoleyLevel:
    CATEGORY = "audio"
    RETURN_TYPES = ("AUDIO",)
    RETURN_NAMES = ("audio",)
    FUNCTION = "run"
    DESCRIPTION = ("High-pass, then one constant gain: the loud parts (95th percentile of 100 ms RMS) land at loud_parts_db, "
                   "but the median never above max_floor_db. Nothing follows the signal, so the background can't pump.")

    @classmethod
    def INPUT_TYPES(cls):
        num = lambda v, lo, hi: ("FLOAT", {"default": v, "min": lo, "max": hi, "step": 0.5})
        return {"required": {"audio": ("AUDIO",), "loud_parts_db": num(-34.0, -80.0, 0.0),
                             "max_floor_db": num(-47.0, -100.0, 0.0), "highpass_hz": num(80.0, 0.0, 1000.0)}}

    def run(self, audio, loud_parts_db, max_floor_db, highpass_hz):
        import torchaudio.functional as AF
        sr, w = audio["sample_rate"], audio["waveform"].float().cpu()
        if highpass_hz > 0:
            for q in (0.5412, 1.3066):  # 4th-order Butterworth
                w = AF.highpass_biquad(w, sr, highpass_hz, q)
        hop = max(1, min(int(sr * 0.1), w.shape[-1]))
        n = w.shape[-1] // hop
        rms = 10 * torch.log10(w.mean(1)[..., :n * hop].reshape(w.shape[0], n, hop).pow(2).mean(-1) + 1e-12)
        gain = torch.minimum(loud_parts_db - rms.quantile(0.95, dim=1), max_floor_db - rms.quantile(0.5, dim=1))
        return ({"waveform": w * (10 ** (gain / 20))[:, None, None], "sample_rate": sr},)


def _resample(images, fps, rate, count):
    """`count` frames at `rate` per second; the last frame is held past the end of the clip."""
    t = (torch.arange(count) + 0.5) / rate
    return images[(t * fps).long().clamp(max=images.shape[0] - 1)]


class MMAudioSamplerSynced:
    CATEGORY = "audio"
    RETURN_TYPES = ("AUDIO",)
    RETURN_NAMES = ("audio",)
    FUNCTION = "run"
    DESCRIPTION = ("MMAudio for a video of any frame rate. The stock sampler reads the frames as if they were 8 fps (content) "
                   "and 25 fps (motion), and on short clips stretches the motion over the audio: sounds come late. This one resamples "
                   "the frames and keeps the motion on time. Clips shorter than min_seconds hold their last frame.")

    @classmethod
    def INPUT_TYPES(cls):
        return {"required": {
            "mmaudio_model": ("MMAUDIO_MODEL",),
            "feature_utils": ("MMAUDIO_FEATUREUTILS",),
            "images": ("IMAGE",),
            "fps": ("FLOAT", {"default": 24.0, "min": 1.0, "max": 120.0, "step": 0.001}),
            "prompt": ("STRING", {"default": "", "multiline": True}),
            "negative_prompt": ("STRING", {"default": "", "multiline": True}),
            "steps": ("INT", {"default": 25, "min": 1, "max": 200}),
            "cfg": ("FLOAT", {"default": 4.5, "min": 1.0, "max": 20.0, "step": 0.1}),
            "seed": ("INT", {"default": 0, "min": 0, "max": 0xffffffffffffffff}),
            "min_seconds": ("FLOAT", {"default": 5.0, "min": 0.0, "max": 30.0, "step": 0.1}),
        }}

    def run(self, mmaudio_model, feature_utils, images, fps, prompt, negative_prompt, steps, cfg, seed, min_seconds):
        import comfy.model_management as mm
        import torch.nn.functional as F
        import nodes
        lib = nodes.NODE_CLASS_MAPPINGS["MMAudioSampler"].sample.__globals__  # ComfyUI-MMAudio's own helpers
        seconds = images.shape[0] / fps
        # MMAudio stretches the motion features (8 frames per segment) over the whole audio. In training that is 24 segments
        # for 8 s, so keep 3 segments per second; the stock count is lower on short clips and every sound comes late.
        segments = math.ceil(max(seconds, min_seconds) * 3 - 1e-6)
        length = segments / 3
        dev, off = mm.get_torch_device(), mm.unet_offload_device()

        def prep(rate, count, size, crop):
            x = _resample(images, fps, rate, count)[..., :3].permute(0, 3, 1, 2)
            h, w = x.shape[2:]
            to = (size, size) if not crop else (size, round(w * size / h)) if w >= h else (round(h * size / w), size)
            x = torch.cat([F.interpolate(b.to(dev).float(), to, mode="bicubic", antialias=True).clamp(0, 1) for b in x.split(32)])
            top, left = (x.shape[2] - size) // 2, (x.shape[3] - size) // 2
            return x[:, :, top:top + size, left:left + size][None]
        content, motion = prep(8.0, int(8 * length + 1e-6), 384, False), prep(25.0, 8 * segments + 8, 224, True) * 2 - 1
        cfg_seq = mmaudio_model.seq_cfg
        cfg_seq.duration = length
        mmaudio_model.update_seq_lengths(cfg_seq.latent_seq_len, content.shape[1], 8 * segments)
        feature_utils.to(dev)
        mmaudio_model.to(dev)
        try:
            wave = lib["generate"](content, motion, [prompt], negative_text=[negative_prompt], feature_utils=feature_utils,
                                   net=mmaudio_model, fm=lib["FlowMatching"](min_sigma=0, inference_mode="euler", num_steps=steps),
                                   rng=torch.Generator(device=dev).manual_seed(seed), cfg_strength=cfg).float().cpu()
        finally:
            mmaudio_model.to(off)
            feature_utils.to(off)
            mm.soft_empty_cache()
        return ({"waveform": wave[..., :round(seconds * 44100)], "sample_rate": 44100},)


NODE_CLASS_MAPPINGS = {"MaskFacesForFoley": MaskFacesForFoley,
                       "MMAudioSamplerSynced": MMAudioSamplerSynced, "FoleyLevel": FoleyLevel}
NODE_DISPLAY_NAME_MAPPINGS = {"MaskFacesForFoley": "Mask Faces For Foley",
                              "MMAudioSamplerSynced": "MMAudio Sampler (any fps, synced)",
                              "FoleyLevel": "Foley Level (constant gain)"}
