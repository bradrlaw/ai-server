# ADR-0058: Multi-shot H3 videos with locked cloned voices (trailer pipeline)

- **Status:** Accepted
- **Date:** 2026-12-25
- **Deciders:** @bradrlaw (+ Copilot CLI)

## Context
MiniMax-H3 makes one 4-10 s shot with sound. Chaining shots into a longer piece (a ~2 min trailer)
showed big jumps between clips. Each shot invented its own voice, and the voices often didn't match.
Foley and room sound also jumped. Community work on long H3 videos (the geiru node packs, Roy's
workflows) locks a real audio track into the shot's audio latent. H3 then lip-syncs to it instead of
generating sound.

Pilot (3 shots of one character, same refs and identity LoRA, 0.4 MP, ref2va int8 on a V100). Voice
similarity is WavLM-sv cosine against the real voice:

| | Locked shots | Free shots |
|---|---|---|
| Voice similarity | 0.95-0.99 | 0.56-0.93 |

- Lip sync held in all shots.
- Locking replaces all of H3's audio, so locked shots lose their footsteps and room sound.
- A track stitched from fragments of other speech gave nonsense lines.
- The 8-step ref2v turbo LoRA spoke the scripted words more reliably than the 4-step one (words heard
  1.00/1.00 vs 1.00/0.67).

## Decision
- **Pipeline:** `scripts/h3_trailer.py` runs it from a JSON plan, documented in `docs/h3-trailer.md`:
  script → voice-clone TTS per line → one ComfyUI shot per line with the line locked → MMAudio effects
  from the rendered frames → cut with title cards, one room tone per place, an optional score and a
  constant final gain. Review uses Whisper (words heard) and WavLM (voice match), and
  makes a contact sheet. Shots re-roll as numbered takes.
- **Voice lock:** core `MiniMaxH3ReferenceToVideo` LATENT + `GeiruAudioSplitter` audio_latent (mask 0)
  → `LTXVConcatAVLatent`. Shots without a line are locked to silence, so H3 never invents speech.
- **TTS:** ChatterBox (English, 0.5B) runs on the Titan X (idx0), in its own venv
  `venvs/tts-chatterbox`. That venv has torch 2.6 cu124 because it still ships sm_50 kernels. It
  coexists with `small` (about 3-4 GB). `scripts/tts_clone.py` is the CLI.
  - Clone similarity to the real speaker is 0.94-0.96.
  - About 7 s of sampling per 10 s line, after a ~30 s load.
- **Node packs:** installed after a code review: geiru_cutting_room, geiru_context_suite,
  ComfyUI-H3-Prompt-IDE.
  - Their routes are realpath-confined to the instance's input/output/temp.
  - subprocess calls are ffmpeg and xdg-open only, without a shell.
  - `torch.load` uses `weights_only=True`.
  - Model downloads come only from Hugging Face.
- **Effects (MMAudio):**
  - *Faces are masked* in the frames MMAudio sees. Moving lips otherwise make it generate murmur instead of the
    action, whatever the negative prompt says. Masked: no speech in 8 of 8 takes. Unmasked: speech in 4 of 4.
  - *Constant gains only.* Cleanup steps were the cause of the pumping background. Standard deviation of the level in
    a pause: raw MMAudio 0.7 dB, after Demucs 1.5, after a loudness target 1.7, after a bed limiter 3.4. Single-pass
    loudnorm added more. All four are gone.
  - *Several seeds, scored* (speech, hiss between events, agreement on event times). Hiss, room noise and extra
    sounds depend on the seed.
  - *Timing.* The stock ComfyUI-MMAudio sampler reads 24 fps frames as 25 fps, and on short clips it stretches the
    motion features over the whole audio. Our sampler resamples and keeps 3 motion segments per second, as in
    training. Bounces of a dribbled ball in one shot (12 seeds): F1 within 0.1 s 0.87, against 0.70 stock (6 seeds).
  - *Footsteps with the feet out of frame* stay random with any sampler (F1 0.34). They are placed on the head bob
    of the walk instead. Applied only when the bob is regular; otherwise the plan can give `hits`.
- **Prompt format:** MiniMax's full-reference sections, with the line as `<Subject 1> (S1) ... says, <d>[English] ...</d>`.
  `<d>` is a dedicated token in H3's tokenizer. With the line in plain quotes, both clips of a two-clip hallway test
  played the locked voice over a shut mouth (lip/voice correlation 0.07). Same seeds, new format: 0.50, and visibly
  speaking. Earlier quoted takes did speak, so quotes fail only sometimes. `review` now measures it (`scripts/h3_lips.py`).
- **Longer takes** (`continues`): Geiru Context (`H3ClownContextExperimental`) after the voice lock, so the lock's audio mask
  survives, with 39 frames of overlap: 22 held, 17 thrown away. The earlier clip's latent is saved per take, and a new take
  of it marks the later clips as outdated. Lines never cross a join. Effects are made once over the joined video.
  A take finished before its continuation was added has nothing to throw away: it is kept whole and the next clip holds its
  last 22 frames (`settle`, 2026-12-27). Until then the driver joined 17 frames before the end without trimming the take.
  Frame change at the joins of a three-clip take was 9.1 and 9.6, against 9.1 and 10.2 nearby. Without the hold it was 36.7.
- **Music** (optional): ACE-Step 1.5 on core ComfyUI nodes, computed in fp32 (fp16, the V100 default, gives NaN), best of
  four takes, with one steady step down around each line. This replaced
  the sidechain compressor, whose level followed every syllable.
- **Upscale** (optional, 2026-12-25): `upscale` runs H3 Chain Upscale (from H3 Motion Context v1.0) over the saved latents,
  864x480 to 1728x960, on a private ComfyUI per V100 under a GPU lease. The packs are not in the normal instances: Motion
  Context adds web routes that can change paths and delete files, and `:8188` has no login. Every shot now saves its latent.
  Tiles are capped at 30000 tokens: about 15 min per 124-frame shot, where the default made one tile of 6 min per step.
- **Room tone:** noise shaped by the median spectrum of an MMAudio recording of the place, one unbroken tone per room.
  Using recordings directly brings swells, a loop point and a jump at every cut.
- **Per-shot UI workflow:** saved locally in ComfyUI (`h3trailer/h3_trailer_shot`), with titled INPUT
  nodes, for hand-made shots. It is not an MCP tool.
- **Agent use:** a personal Copilot CLI skill (`~/.copilot/skills/h3-trailer/SKILL.md`) drives the
  steps. It is not tracked.

**Start frame (2026-12-28):** `start_frame` pins a picture as frame 0 with the core node `MiniMaxH3AddGuide`, next to the
character references. Prompts alone didn't hold the height difference between two people. The picture is a condition, not a
lock: one test gave 30 dB PSNR on frame 0. It is refused on a `continues` shot, whose start is already held.

## Consequences
- Positive: the voice stays the same across shots, and the scripted words are said as written. Shots
  are independent, so one can be re-rolled without touching the rest. Everything runs on our cards.
- Positive: the Titan X gets a job it is suited to, and the V100s are only used for rendering.
- Negative: every shot pays the full H3 cost (~400 s per 6 s shot at 0.4 MP, 8-step). A 2 min trailer
  takes about 2-2.5 h of rendering on one V100.
- Negative: wardrobe can still drift between shots, although the same refs and the description in
  every prompt mostly hold it. One speaker per shot.
- Negative: three more venv packages in comfyui-048 (demucs for voice-sample prep, s3tokenizer, conformer), installed under a
  torch/numpy/transformers constraint, and ~6 GB for the TTS venv.
- Negative: the effects chain was tuned by ear and measurement on three shots of one character. Shots with several
  people, running or other actions are untested.
- Follow-ups:
  - Drift protection (Keystone) if takes of more than three clips lose colour or likeness.
  - Multi-speaker shots.
  - ChatterBox voice conversion of real recordings, as an alternative to TTS.

## Alternatives considered
- **Let H3 make the voices (no lock).** Voice similarity 0.56-0.93 and wrong words in some shots.
- **TTS-Audio-Suite node pack.** 60+ dependencies and runtime pip installs into the ComfyUI venv;
  rejected in favour of a separate venv and a small CLI.
- **Geiru Prophecy.** It loads its output files with `torch.load(weights_only=False)`, and its wiring
  can be done with core nodes. Rejected.
- **TTS on a V100.** It would take a card from rendering or the LLMs. ChatterBox is fast enough on the
  Titan X.
