# Multi-shot H3 trailers (script → voice → shots → foley → cut)

`scripts/h3_trailer.py` turns a JSON plan into a short multi-shot video (a trailer) with MiniMax-H3
reference-to-video. Characters and voices stay consistent from shot to shot because:

- **Looks:** every shot gets the same 1–6 reference photos of each character (`<Picture N>`), plus that
  character's LoRA if there is one.
- **Voice:** each spoken line is made by voice-clone TTS (ChatterBox, `scripts/tts_clone.py`, on the
  Titan X) from one short voice sample. The line is **locked** into the shot's audio latent
  (`GeiruAudioSplitter` → `LTXVConcatAVLatent`). H3 lip-syncs to it and cannot change the voice or
  the words.
- **Silence:** shots without a line are locked to silence, so H3 never invents speech.
- **Sound effects:** locking replaces all of H3's own audio. MMAudio adds foley from the rendered frames.
  MMAudio also turns moving lips into speech-like murmur, which sounds like an echo or a second speaker,
  and its negative prompt doesn't stop it. While a face talks it makes *only* murmur: footsteps started
  after the last word. Two nodes in `scripts/comfyui-foley-node.py` fix this:
  - **Mask Faces For Foley** blacks out faces (face_yolov8m, box ×1.5) in the frames MMAudio sees. The
    rendered video keeps its faces. About 10 s per shot on CPU, less on the GPU.
  - **Audio Remove Voices** (Demucs, about 3 s per shot) drops any voice that gets through. It also cuts
    rumble and hum below 80 Hz, then sets the effects to a target loudness with the gain capped at +12 dB.
    Last it holds the steady bed (room tone, hiss) down to `foley_bed_db` while footsteps and impacts keep
    their level; a loudness target alone made a constant room tone as loud as sparse footsteps.
  The result is mixed under the voice.

Measured in the pilot (WavLM speaker similarity, 1.0 = identical):

| Voice | Similarity to the real voice |
|---|---|
| Locked shot (H3 keeps the track exactly) | 0.95–0.99 |
| Voice H3 makes up on its own | 0.56–0.93 |
| ChatterBox clone | 0.94–0.96 |

## Requirements (all installed)

| Piece | Where |
|---|---|
| ComfyUI nodes | geiru_cutting_room (audio lock), ComfyUI-MMAudio, Mask Faces For Foley + Audio Remove Voices (`custom_nodes/foley_nodes.py`, needs ultralytics + `models/ultralytics/bbox/face_yolov8m.pt`), core H3 nodes |
| H3 models | `minimax_h3_ref2va_pruned_int8_convrot`, `qwen3vl_32b_minimax_h3_nvfp4_awq` text encoder, video int8 / audio fp32 VAEs |
| Speed LoRAs | `h3/minimax_h3_ref2v_turbo_8step_v1.0_768p_…rank_64_bf16` (default) or `…turbo_4step_v0.1…` |
| TTS | venv `venvs/tts-chatterbox` (torch 2.6 cu124, runs on the Titan X sm_52); weights `comfyui/models/TTS/chatterbox/English/` |
| Review | `venvs/comfyui-048` (faster-whisper large-v3, WavLM `models/audio/wavlm-base-plus-sv`) |

Run the driver with `venvs/comfyui-048/bin/python`. It calls the TTS venv itself.

Rebuilding the TTS venv:
- python3-venv isn't installed, so it is created with virtualenv from the ComfyUI venv.
- chatterbox-tts goes in without its demo and multilingual extras (gradio, pykakasi, spacy-pkuseg).

```bash
/srv/ai/venvs/comfyui-048/bin/python -m virtualenv -p /usr/bin/python3.12 /srv/ai/venvs/tts-chatterbox
V=/srv/ai/venvs/tts-chatterbox/bin/pip
$V install torch==2.6.0 torchaudio==2.6.0 --index-url https://download.pytorch.org/whl/cu124
$V install --no-deps chatterbox-tts==0.1.7
$V install conformer==0.3.2 diffusers==0.29.0 librosa==0.11.0 numpy==1.26.4 omegaconf==2.4.0 pyloudnorm==0.2.0 \
  resemble-perth==1.0.1 s3tokenizer==0.3.0 safetensors==0.5.3 transformers==5.2.0
# weights (ve, t3_cfg, s3gen, tokenizer.json, conds.pt) from ResembleAI/chatterbox:
/srv/ai/scripts/hf-dl download ResembleAI/chatterbox --local-dir /srv/ai/comfyui/models/TTS/chatterbox/English \
  --include 've.safetensors' 't3_cfg.safetensors' 's3gen.safetensors' 'tokenizer.json' 'conds.pt'
```

## Steps

```bash
PY=/srv/ai/venvs/comfyui-048/bin/python; T=/srv/ai/scripts/h3_trailer.py
$PY $T init plan.json                 # validate, copy refs to ComfyUI input, show the shot table
$PY $T tts plan.json                  # one wav per line (Titan X, ~5-10 s per line after a ~30 s load)
$PY $T review plan.json --stage tts   # words heard (Whisper) + voice match per line; redo bad lines
$PY $T shots plan.json                # render every shot that has no take yet (ComfyUI queue)
$PY $T foley plan.json                # optional: new sound for the current takes, no video re-render (~30 s/shot)
$PY $T review plan.json --stage shots # words heard in the mixed shot + contact sheet (3 frames/shot)
$PY $T assemble plan.json             # cut, title cards, optional music bed with ducking, loudness
$PY $T status plan.json               # lengths, takes, which take is used
```

- **Redo a line:** change its `tts` settings or `seed`, then run `tts --only s03 --redo`. Re-render the
  shot afterwards, because its length and lip sync follow the line.
- **New sound only:** change `foley` / `foley_lufs` / `seed`, then run `foley --only s03`. It keeps the frames
  of the current take and adds a new take with fresh foley.
- **Re-roll a shot:** change its `seed` (or `scene`), then run `shots --only s03 --redo`. Each run adds a
  take (`s03_00002_.mp4`). The newest take is used unless the shot sets `"take": N`.

Where things go:
- **Work files** (TTS, review, assembly): `var/h3-trailer/projects/<name>/`
- **Inputs** (refs and lock tracks): `comfyui/input-<instance>/h3trailer/<name>/`
- **Shots and the final `<name>_trailer.mp4`:** `comfyui/output-<instance>/h3trailer/<name>/`

Final files are visible in the ComfyUI UI and filebrowser.

## Plan format

```json
{
  "name": "my_trailer",
  "instance": "open",
  "aspect": "16:9 (Widescreen)", "megapixels": 0.4, "turbo": "8step",
  "style": "Cinematic trailer look, realistic skin, natural lip sync.",
  "characters": {
    "hero": {
      "who": "the man", "description": "short dark hair, wearing a grey hoodie",
      "refs": ["refs/hero_front.jpg", "refs/hero_side.jpg", "refs/hero_full.jpg"],
      "voice_sample": "voices/hero.wav",
      "lora": "h3/hero-lora.safetensors", "lora_strength": 1.0,
      "tts": {"exaggeration": 0.5, "cfg": 0.5}
    }
  },
  "shots": [
    {"id": "s01", "speaker": "hero", "scene": "sits in an empty locker room, interview, medium close-up",
     "line": "Nobody gave me a chance.", "foley": "quiet room tone", "seed": 101},
    {"id": "t01", "type": "title", "text": "THIS SPRING", "seconds": 2},
    {"id": "s02", "characters": ["hero"], "scene": "runs up stadium stairs at dawn, wide shot",
     "seconds": 3, "foley": "footsteps on concrete, heavy breathing, wind"}
  ],
  "music": {"file": "music/bed.mp3", "db": -16, "duck": true}
}
```

Paths are relative to the plan file.

**Top level** (all optional except `name`, `characters` and `shots`):

| Key | Default | Meaning |
|---|---|---|
| `instance` | `open` | `open` (:8188) or `secure` (:8189, uses the login token) |
| `aspect` | `16:9 (Widescreen)` | `ResolutionSelector` label |
| `megapixels` | `0.4` | 0.4 MP takes ~400 s per 6 s shot at 8 steps on a V100 |
| `turbo` | `8step` | `8step` (euler/beta, shift 12/3; follows the words better) or `4step` (res_multistep, ~40% faster) |
| `lead` / `tail` | `0.25` / `0.5` | Seconds of silence before and after each line |
| `shot_seconds` | `3.0` | Length of shots without a line |
| `voice_db` | `-3` | Voice level in the shot mix |
| `foley_lufs` | `-34` | Foley loudness under a line (lines sit near -21 LUFS) |
| `foley_lufs_no_line` | `-26` | Foley loudness in shots without a line (a per-shot `foley_lufs` overrides both) |
| `foley_bed_db` | `-56` | Steady floor (room tone, hiss) under a line is held down to this dBFS; footsteps and impacts keep their level |
| `foley_bed_db_no_line` | `-48` | The same without a line (a per-shot `foley_bed_db` overrides both) |
| `foley_negative` | speech, music, …, static, hiss | MMAudio negative prompt (the hiss words cut MMAudio's static swells ~6 dB) |
| `loudness` | `-14` | Final LUFS (loudnorm) |
| `fade` | `0.4` | Fade in/out of the whole cut |

**Character fields:**
- `who`: how the prompt names them ("the man", "the young woman").
- `description`: wardrobe and look. Repeat it to keep outfits consistent.
- `refs`: 1–6 photos. Varied angles, face clearly visible.
- `voice_sample`: 5–15 s of clean speech from one speaker, no music. Run Demucs first if needed.
- `lora`: a path under `comfyui/models/loras/`, plus `lora_strength`.
- `tts`: defaults for that voice.

**Shot fields:**
- `id`: unique, `[A-Za-z0-9_-]`.
- `type`: `shot` (default) or `title`. Titles take `text` and `seconds`.
- `characters` and/or `speaker`: who is in the shot. The speaker is added to `characters`.
- `scene`: the action, framing and camera.
- `line`: one sentence or two. It sets the shot length (≤ ~10 s; split longer lines into two shots).
- `foley`: sounds for MMAudio: footsteps, room tone, wind, impacts. Leave it out for a dry voice. **No
  voices** ("chatter", "crowd talking", "people laughing"): they are removed anyway and only leave artifacts.
  Name concrete sounds; "ambience" alone mostly gives low hum.
- `seconds` or `frames`: length of shots without a line. Frames snap up to 5 + 17k.
- `sound`: `lock` (default) or `native`. `native` lets H3 make its own sound. Only for shots without
  a line, and H3 may invent speech.
- `seed`, `take`.
- `tts`: `exaggeration` 0.25–2, `cfg`, `temperature`, `seed`.

## Tips

- One speaker per shot. Two characters can share a shot, but only the `speaker`'s line is locked.
- Write lines as complete sentences. Lines stitched from fragments of other audio sound like nonsense.
- Keep wardrobe in `description` and use the same refs every time. Outfits can still drift between
  shots; re-roll the seed when they do.
- Faces melt when the head is small in the frame. Prefer medium and close shots for characters, and
  wide shots without characters.
- For a ~2 min trailer: about 20–25 shots of 3–6 s plus 3–5 title cards. At 0.4 MP 8-step that is
  roughly 2–2.5 h of rendering.
- `graph plan.json s01` prints the exact ComfyUI API graph of a shot, so it can be loaded and tweaked
  in the UI.
