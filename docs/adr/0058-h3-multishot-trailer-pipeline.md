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
  script → voice-clone TTS per line → one ComfyUI shot per line with the line locked → MMAudio foley
  from the rendered frames, voices removed, mixed under the voice → ffmpeg cut with title cards, an optional ducked
  music bed and loudness normalisation. Review uses Whisper (words heard) and WavLM (voice match), and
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
- **Foley without voices:** MMAudio turns moving lips into speech-like murmur, even with "speech" in its negative
  prompt. Under a line it sounded like an echo or a second speaker; in a silent shot, like clipped words.
  - Shot 1's "room tone" was 99.9% voice by Demucs stems.
  - A stronger negative prompt didn't help. Neither did dropping the image features (`mask_away_clip`).
    Text-only foley still left 46% voice and loses sync.
  - So foley goes through a new local node, Audio Remove Voices
    (`scripts/comfyui-foley-node.py`, Demucs htdemucs, ~3 s per shot). It keeps all stems except vocals.
  - Removing the voice did not bring back the other sounds. In the hallway shot MMAudio made only voice while
    the lips moved; the footsteps started after the last word (-65 to -72 dB before, about -40 after).
    With the faces blacked out in MMAudio's frames (face_yolov8m, box ×1.5; node Mask Faces For Foley in the
    same file) the footsteps ran the whole clip and the voice stem fell to about -83 dB. The video keeps its faces.
  - The "buzz" left after a line was almost all below 200 Hz (hum from the "ambience" prompt plus separation
    leftovers). Audio Remove Voices high-passes the effects at 80 Hz (24 dB/oct); footsteps stay.
  - A loudness target alone set a steady room tone as loud as sparse footsteps (-38 dB, 5 dB under the voice), and
    raised MMAudio's hiss swells between words. The node now holds the steady floor (20th percentile of 50 ms RMS)
    down to -56 dBFS under a line (-48 without), with a 10 dB knee so footsteps keep their level. "static, hiss,
    white noise, crackle" in the negative prompt cut the hiss ~6 dB more.
  - The node then sets the effects loudness: -34 LUFS under a line (lines sit near -21) and -26 LUFS
    without one. The gain is capped at +12 dB, so near-silence is not amplified into artifacts.
- **Per-shot UI workflow:** saved locally in ComfyUI (`h3trailer/h3_trailer_shot`), with titled INPUT
  nodes, for hand-made shots. It is not an MCP tool.
- **Agent use:** a personal Copilot CLI skill (`~/.copilot/skills/h3-trailer/SKILL.md`) drives the
  steps. It is not tracked.

## Consequences
- Positive: the voice stays the same across shots, and the scripted words are said as written. Shots
  are independent, so one can be re-rolled without touching the rest. Everything runs on our cards.
- Positive: the Titan X gets a job it is suited to, and the V100s are only used for rendering.
- Negative: every shot pays the full H3 cost (~400 s per 6 s shot at 0.4 MP, 8-step). A 2 min trailer
  takes about 2-2.5 h of rendering on one V100.
- Negative: wardrobe can still drift between shots, although the same refs and the description in
  every prompt mostly hold it. One speaker per shot.
- Negative: two more venv packages in comfyui-048 (demucs, s3tokenizer, conformer), installed under a
  torch/numpy/transformers constraint, and ~6 GB for the TTS venv.
- Follow-ups:
  - Chained context (geiru_context_suite, Keystone) for continuous shots longer than one H3 window.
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
