# Multi-shot H3 trailers (script → voice → shots → foley → cut)

Just want to make one? See the [quick guide](h3-trailer-guide.md) for asking Copilot to do it.

`scripts/h3_trailer.py` turns a JSON plan into a short multi-shot video (a trailer) with MiniMax-H3
reference-to-video. Characters and voices stay consistent from shot to shot because:

- **Looks:** every shot gets the same 1–6 reference photos of each character (`<Picture N>`), plus that
  character's LoRA if there is one.
- **Voice:** each spoken line is made by voice-clone TTS (ChatterBox, `scripts/tts_clone.py`, on the
  Titan X) from one short voice sample. The line is **locked** into the shot's audio latent
  (`GeiruAudioSplitter` → `LTXVConcatAVLatent`). H3 lip-syncs to it and cannot change the voice or
  the words.
- **Silence:** shots without a line are locked to silence, so H3 never invents speech.
- **Sound effects:** locking replaces all of H3's own audio, so MMAudio makes the effects from the rendered frames.
  Nothing in the chain is tuned per clip:
  - **Faces are blacked out** in the frames MMAudio sees (Mask Faces For Foley). Moving lips otherwise make it
    generate murmur *instead of* footsteps. The video keeps its faces.
  - **Timing:** the stock MMAudio node puts sounds 0.1-0.2 s late on short 24 fps clips. MMAudio Sampler (any fps,
    synced) fixes that.
  - **Several takes, best one kept:** 4 seeds are scored for murmur, hiss and agreement on *when* things happen.
    Sounds that follow visible motion land at the same time for every seed; invented extras don't.
  - **Footsteps with the feet out of frame:** no seed can see them, so they are placed on the head bob of the walk
    (one step per bob). `hits` in the shot sets the times by hand for anything else.
- **Room tone:** each entry in `rooms` becomes one steady tone, shaped like an MMAudio recording of that place. It
  runs unbroken across consecutive shots in the same room.
- **Longer takes:** a shot with `continues` picks up the last frames of the shot before it (Geiru Context), so both
  play as one unbroken take. See [Longer takes](#longer-takes).
- **Constant gains only.** Demucs separation, a bed limiter and single-pass loudnorm were all tried and removed:
  each made a quiet background swell and pump.

Measured in the pilot (WavLM speaker similarity, 1.0 = identical):

| Voice | Similarity to the real voice |
|---|---|
| Locked shot (H3 keeps the track exactly) | 0.95–0.99 |
| Voice H3 makes up on its own | 0.56–0.93 |
| ChatterBox clone | 0.94–0.96 |

## Requirements (all installed)

| Piece | Where |
|---|---|
| ComfyUI nodes | geiru_cutting_room (audio lock), ComfyUI-MMAudio, Mask Faces For Foley, MMAudio Sampler (any fps, synced) and Foley Level (`custom_nodes/foley_nodes.py`, needs ultralytics + `models/ultralytics/bbox/face_yolov8m.pt`), core H3 nodes |
| H3 models | `minimax_h3_ref2va_pruned_int8_convrot`, `qwen3vl_32b_minimax_h3_nvfp4_awq` text encoder, video int8 / audio fp32 VAEs |
| Speed LoRAs | `h3/minimax_h3_ref2v_turbo_8step_v1.0_768p_…rank_64_bf16` (default) or `…turbo_4step_v0.1…` |
| TTS | venv `venvs/tts-chatterbox` (torch 2.6 cu124, runs on the Titan X sm_52); weights `comfyui/models/TTS/chatterbox/English/` |
| Longer takes | geiru_context_suite (Geiru Context, Context Trim, save/load latent) |
| Upscale (optional) | Two node packs in `comfyui/custom_nodes_h3up/`, model `minimax_h3_latent_upscaler_3d_conv_v1_fp16`. See [Upscale](#upscale) |
| Fast shots (optional) | LiteCa Feature Cache: `scripts/install-liteca-node.sh`, then restart ComfyUI |
| Music (optional) | ACE-Step 1.5: `models/checkpoints/ace_step_1.5_turbo_aio.safetensors` (10 GB, Comfy-Org/ace_step_1.5_ComfyUI_files) |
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
$PY $T shots plan.json                # render every shot that has no take yet (--both: on both V100s at once)
$PY $T foley plan.json                # optional: new effects for the current takes, no video re-render (~40 s/shot)
$PY $T review plan.json --stage shots # words heard, lips vs voice, mouth strips + contact sheet (3 frames/shot)
$PY $T music plan.json                # optional: make the score from music.prompt
$PY $T assemble plan.json             # cut, title cards, end card, music, loudness
$PY $T upscale plan.json --both       # optional, last: 2x the current takes (~15 min per 5 s shot and card)
$PY $T assemble plan.json --upscaled  # the same cut from the upscaled shots -> <name>_trailer_upscaled.mp4
$PY $T status plan.json               # lengths, takes, which take is used
```

- **Dead gaps:** ChatterBox sometimes stops for seconds in the middle of a line. A take with a pause over 1 s
  is made again with the next seed (4 tries), and `tts` prints the seed it used. Silence after a line is cut off.
- **Both cards:** `shots --both` also uses comfyui-secure (idx2), so `coding` and `chat` are both offline meanwhile.
  Results are moved back to the plan's own folders. Only for plans on `open`.
- **Redo a line:** change its `tts` settings or `seed`, then run `tts --only s03 --redo`. Re-render the
  shot afterwards, because its length and lip sync follow the line.
- **Lips:** `review --stage shots` compares lip opening with the voice (`lips`) and writes `lips.jpg`, the mouth while
  the voice is on. `MOUTH SHUT?` (under 0.25) means look at the strip; if the mouth is shut, re-roll the shot.
- **New sound only:** change `foley` (or `hits`), then run `foley --only s03`. `--redo` tries new seeds with the
  same text. The video is not touched. `shots` runs this step by itself for new takes.
- **Levels only** (`voice_lufs`, `fx_db`, `room_db`, `loudness`): just run `assemble` again.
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
  "rooms": {"locker": "quiet empty locker room, faint ventilation", "stadium": "open air stadium at dawn, light wind"},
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
     "line": "Nobody gave me a chance.", "room": "locker", "seed": 101},
    {"id": "t01", "type": "title", "text": "THIS SPRING", "seconds": 2},
    {"id": "s02", "characters": ["hero"], "scene": "runs up stadium stairs at dawn, wide shot",
     "seconds": 3, "room": "stadium", "foley": "running footsteps on concrete"}
  ],
  "music": {"prompt": "sparse piano, slow build, deep drums, no vocals", "bpm": 84, "key": "D minor", "until": "s02"}
}
```

Paths are relative to the plan file.

**Top level** (all optional except `name`, `characters` and `shots`):

| Key | Default | Meaning |
|---|---|---|
| `instance` | `open` | `open` (:8188) or `secure` (:8189, uses the login token) |
| `aspect` | `16:9 (Widescreen)` | `ResolutionSelector` label |
| `megapixels` | `0.4` | 0.4 MP takes ~400 s per 6 s shot at 8 steps on a V100 |
| `lora`, `lora_strength` | none, `1.0` | A LoRA for every shot, a path under `comfyui/models/loras/`. Character LoRAs are added on top |
| `turbo` | `8step` | `8step` (euler/beta, shift 12/3; follows the words better) or `4step` (res_multistep, ~40% faster) |
| `fast` | `false` | `true` renders 25-30 % sooner ([Fast shots](#fast-shots)). A shot's own `fast` overrides it |
| `lead` / `tail` | `0.25` / `0.5` | Seconds of silence before and after each line |
| `shot_seconds` | `3.0` | Length of shots without a line |
| `rooms` | `{}` | Name → description of the background sound of a place. Shots point to it with `room` |
| `voice_lufs` | `-24` | Loudness of each line in the mix |
| `fx_db` / `fx_db_no_line` | `-34` / `-28` | Level of the loud parts of the effects (dBFS), with and without a line. A shot's own `fx_db` overrides both |
| `room_db` | `-57` | Room tone level (dBFS) before the final loudness step |
| `fx_candidates` | `4` | MMAudio takes per shot and room. A second batch runs if none is clean and in sync |
| `foley_negative` | speech, music, …, static, hiss | MMAudio negative prompt |
| `upscale` | `{"scale": "2x", "steps": 4, "start_noise": 63}` | Settings of the `upscale` step. Higher `start_noise` redraws more |
| `loudness` | `-16` | Final LUFS (one constant gain plus a peak limiter) |
| `fade` | `0.4` | Fade in/out of the whole cut |

**Music** (`music`, optional): a `file`, or a `prompt` for the `music` command.
- For `prompt`: `bpm`, `key`, `seed` and `structure` (section tags such as `[Intro - piano]`). `candidates` (4) takes are
  made, longer than needed. The stretch with the fewest near-silent seconds and no singing is cut out.
- `until`: id of the part where the music stops (after a `fade_out` of 1 s). Default: the end of the cut.
- `lufs` (-30) sets its level, `duck_db` (-7) how far it drops around lines. The drop is one steady step per line or
  group of lines, not a compressor, so the music doesn't pump.

**Character fields:**
- `who`: how the prompt names them ("the man", "the young woman"). It completes "<Subject 1> is …". For a LoRA with a
  trigger word: `"TRIGGER, the man"`.
- `description`: wardrobe and look. Repeat it to keep outfits consistent.
- `refs`: 1–6 photos. Varied angles, face clearly visible. Crop them to head and shoulders: logos on clothes and
  striking backgrounds in the photos turn up in the shots.
- `voice_sample`: 5–15 s of clean speech from one speaker, no music. Run Demucs first if needed.
- `lora`: a path under `comfyui/models/loras/`, plus `lora_strength`.
- `tts`: defaults for that voice.

**Shot fields:**
- `id`: unique, `[A-Za-z0-9_-]`.
- `type`: `shot` (default) or `title`. Titles take `text` (`\n` for more lines), an optional smaller `sub`, and `seconds`.
- `continues`: `true` makes this shot pick up where the previous one ends ([Longer takes](#longer-takes)).
- `start_frame`: a picture the shot opens on ([Start frame](#start-frame)). Not together with `continues`.
- `voiceover`: `true` when the line is heard but nobody on screen says it. The `speaker` is then not added to
  `characters`, so the shot can show a place, or the character doing something else.
- `end`: `{"fade": 1.5, "text": "COMING SOON", "hold": 3}`. The shot fades to black while the text comes up, and the text
  stays for `hold` seconds. Meant for the last shot.
- `characters` and/or `speaker`: who is in the shot. The speaker is added to `characters`.
- `scene`: the action, framing and camera, starting with a verb when one person is in the shot ("walks down …"). Leave the
  spoken words out: the script writes the prompt in MiniMax's reference format, with `line` in `<d>` tags.
- `line`: one sentence or two. It sets the shot length (≤ ~10 s; split longer lines into two shots).
- `room`: a name from `rooms`. The background goes here, not in `foley`.
- `foley`: the sounds of the *action* only: footsteps, ball, impacts, door. Name concrete sounds. No voices. Leave it
  out if nothing visible makes a sound.
  For footsteps, name the shoe and how hard it lands: "soft quiet footsteps of rubber-soled sneakers, dull muted thuds".
  Plain "footsteps on concrete" comes out as hard dress shoes. Still too loud: lower the shot's `fx_db` by 5.
- `hits`: seconds at which the sounds must land, e.g. `[0.4, 1.0, 1.65]`. Only needed when `foley` reports `TIMING
  UNSURE`. `false` turns off head-bob placement for footsteps.
- `seconds` or `frames`: length of shots without a line. With a line, `seconds` is a minimum. Frames snap up to 5 + 17k.
- `sound`: `lock` (default) or `native`. `native` lets H3 make its own sound. Only for shots without
  a line, and H3 may invent speech.
- `seed`, `take`.
- `fast`: `true` or `false` for this shot only ([Fast shots](#fast-shots)).
- `tts`: `exaggeration` 0.25–2, `cfg`, `temperature`, `seed`.
- `language`: language tag of the line in the prompt (default `English`, also a top-level key). The TTS is English only.

## Longer takes

One H3 clip is at most ~10 s. For a longer unbroken shot, give the next one `"continues": true`:

```json
{"id": "a1", "speaker": "hero", "scene": "walks down a hallway toward the camera, tracking shot",
 "line": "So I stopped asking.", "room": "hallway", "foley": "footsteps on tile floor"},
{"id": "a2", "continues": true, "speaker": "hero", "line": "And I started working."}
```

- **How it joins:** 39 frames overlap. The new clip starts from the last 22 frames that are kept of the clip before;
  that clip's final 17 frames are thrown away. The driver renders the extra frames and trims them off again.
- **Adding a continuation to a finished shot** works and keeps that shot's take as it is. It has no spare frames to throw
  away, so it plays to its end and the new clip starts from its very last 22 frames. Only the new shot is rendered.
  If the first shot has `foley`, the effects are made again, over the whole take.
- **Scene and characters** are taken over unless the shot sets its own. Describe the action as already going on
  ("keeps walking"), in the same place and framing.
- **Framing** follows the first shot, whatever the later scenes say. For lines, start with a close-up.
- **Sounds and room** go on the first shot only (`foley`, `hits`, `room`, `fx_db`). The effects are made once over the whole
  take, so footsteps run through the joins.
- **Lines** never cross a join: each shot keeps its own line and the pauses around it.
- **Re-rolling** a shot makes the shots after it in the same take outdated. `status` says so, and `shots` renders them again.
- **Not possible** after a title card, or with `sound: native`.
- Tested with two and three clips (10.8 s). Longer chains may drift in colour or likeness.

## Start frame

`"start_frame": "refs/kitchen.png"` makes a picture the first frame of the shot. Use it for what the prompt doesn't get
right: how tall two people are next to each other, who stands where, the room.

```json
{"id": "s04", "start_frame": "refs/kitchen.png", "characters": ["man", "woman"], "speaker": "man",
 "scene": "The man and the woman stand facing each other in the kitchen, static shot", "line": "We should paint that wall."},
{"id": "s05", "continues": true, "speaker": "man", "line": "Maybe this weekend."}
```

- **The picture is really in the video**, so it needs the right room, clothes, light and faces. The characters' `refs` are
  still used as well.
- **Same shape as the video** (16:9: 1344x768). Anything else is cropped to the middle; `init` says how much is lost.
- **On the first shot of a take only.** The shots that continue it carry its framing and heights on.
- **`scene` has to fit the picture:** describe what happens from there on, not another place or framing.
- **Changed the picture?** Render the shot again with `--redo`. `status` doesn't notice.
- **Faces:** in a full-length picture they are small, and lip movement hardly shows. Go closer for lines.
- Tested on one pair of characters: first frame 30 dB PSNR against the picture, heights unchanged over two chained shots.

## Fast shots

`"fast": true`, for the whole plan or for one shot, computes 5 of the 8 steps and rebuilds the other 3 from a cache
(LiteCa, from WAS Node Suite). Off by default.

| Same seeds, 0.4 MP, one V100 | Normal | Fast |
|---|---|---|
| One man walking and talking, three chained shots (10.8 s) | 980 s | 685 s |
| Two people standing, two chained shots (6.6 s) | 645 s | 485 s |

- **Longer takes:** the joins were as smooth as in the normal version, and face, clothes and colours held over three shots.
- **It is another take:** the same seed gives other movement and details. Turning it on or off doesn't mark finished takes as
  outdated; use `--redo` to render them again.
- **Weaker with fast action:** softer picture and blurrier hands. Leave it off for those shots.
- **Only with `turbo` `8step`.** At 4 steps it saves little and the lips followed the voice less.
- **`upscale` ignores it** and always computes every step.
- **Not tested** with a character LoRA.

## Upscale

`upscale` turns a finished 864x480 cut into 1728x960. Do it last: a re-rolled shot has to be upscaled again.

- **How:** each shot's saved latent is enlarged by a small model, then H3 redraws the detail in 4 steps, in tiles, with the
  shot's own prompt, photos and LoRA (`MiniMaxH3ChainUpscale`). The shots of a longer take are done in order, so the detail
  carries over the joins.
- **Sound** is not touched. `assemble --upscaled` mixes it exactly as before.
- **It does not fix the picture.** Faces, beards and hands that change in the small version change in the big one too.
- **Cards:** it leases one V100 (`--both`: two) and starts a private ComfyUI on localhost:8201/8202, so `coding` (and `chat`)
  are offline and the normal ComfyUI refuses renders on that card. All of it ends with the command. Logs:
  `var/h3-trailer/upscale-server/gpu<N>/server.log`.
- **Stopping:** `kill <pid>` of the command frees the cards. Finished shots are kept, and the next run does the rest.
- **Old takes:** takes rendered before this step existed have no saved latent. `upscale` names them; render them again.

Install (once). The packs stay out of `custom_nodes`, so the two normal ComfyUI instances never load them:

```bash
mkdir -p /srv/ai/comfyui/custom_nodes_h3up && cd /srv/ai/comfyui/custom_nodes_h3up
git clone https://github.com/NikoDemon80/ComfyUI-H3-Motion-Context && git -C ComfyUI-H3-Motion-Context checkout 4f4771d
git clone https://github.com/bbaudio-2025/Comfyui-MMH3-UltimateUpscale && git -C Comfyui-MMH3-UltimateUpscale checkout c10e114
/srv/ai/scripts/hf-dl download LBH-123-AI/Minimax_h3_latent_Upscaler \
  minimax_h3_latent_upscaler_3d_conv_v1/minimax_h3_latent_upscaler_3d_conv_v1_fp16.safetensors --local-dir /tmp/h3up
mv /tmp/h3up/*/*.safetensors /srv/ai/comfyui/models/latent_upscale_models/
```

## Tips

- One speaker per shot. Two characters can share a shot, but only the `speaker`'s line is locked.
- Write lines as complete sentences. Lines stitched from fragments of other audio sound like nonsense.
- H3 likes to add brand marks to sportswear. "Unbranded" in the prompt did not stop it; tight framing hides them.
- Lips are hard to read on a dark or small face. For lines, ask for light on the face and a close-up.
- A beard can look thinner while the character talks, mostly under the lower lip when the mouth is wide open. Reference
  photos with the same beard length, "thick, dense" wording and a weaker LoRA changed little in a five-way test (one seed).
- Keep wardrobe in `description` and use the same refs every time. Outfits can still drift between
  shots; re-roll the seed when they do.
- Faces melt when the head is small in the frame. Prefer medium and close shots for characters, and
  wide shots without characters.
- For a ~2 min trailer: about 20–25 shots of 3–6 s plus 3–5 title cards. At 0.4 MP 8-step that is
  roughly 2–2.5 h of rendering.
- `graph plan.json s01` prints the exact ComfyUI API graph of a shot, so it can be loaded and tweaked
  in the UI.
