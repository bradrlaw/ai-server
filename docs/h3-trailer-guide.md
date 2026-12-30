# Making a trailer with Copilot (quick guide)

How to get a multi-shot video with consistent characters and cloned voices by asking Copilot CLI for it. Copilot writes
the plan and runs the commands. For the plan format and how it works inside, see [h3-trailer.md](h3-trailer.md).

## Start

Run Copilot on the server. The skill is in `~/.copilot/skills/h3-trailer/` there, not in this repo.

```bash
cd /srv/ai
copilot                                                    # a cloud model
COPILOT_MODEL=small-uncensored scripts/copilot-byok.sh     # a local model
```

For a run without permission prompts, add `--allow-all-tools`.

Rendering takes over one or both V100s, so a local model on the wrong card would cut itself off:

| Model you run Copilot on | Plan instance | Both cards (`--both`) |
|---|---|---|
| Any cloud model | `open` or `secure` | yes, `open` only |
| `small-uncensored` | `open` or `secure` | yes, `open` only |
| `chat` | `open` only | no |
| `chat-uncensored` | `secure` only | no |
| `coding`, `big`, `flash` | don't use | no |

Use `secure` for private material. While it renders, `open` takes `coding` offline, `secure` takes `chat` offline, and
`--both` takes both.

## What to give it

- **Characters:** 1-6 photos and a clean 5-15 s voice sample for each. Crop photos to head and shoulders on a plain
  background. Or reuse a character: "reuse the character `hero` from `<path to an earlier plan.json>`".
- **Optional LoRA:** its path relative to `comfyui/models/loras/`, never absolute.
- **Script or outline**, target length, tone and aspect ratio.
- **Music:** a description, your own file, or none.
- **Instance:** `open` or `secure`.

## Example prompts

**Your own script:**
> Use the h3-trailer skill. My script is in /srv/ai/var/h3-trailer/myscript.txt. Keep the dialogue word for word, only
> split it into shots. Show me the shot list before rendering.

**From an outline:**
> Use the h3-trailer skill. Turn this outline into a 60 second vertical trailer: [outline]. Write the dialogue, add a hook
> and a closing title. Keep my ending. Show me the shot list before rendering.

**Unattended:**
> Use the h3-trailer skill to make [idea], start to finish, without asking me anything. I approve all GPU work, including
> taking coding and chat offline. Look at the contact sheet yourself and re-roll bad shots. List the output files at the end.

## Work in batches

Check a few scenes before rendering more:

1. > Use the h3-trailer skill. Here is my outline: [outline]. Do only the first 3 shots, assemble a rough cut, then stop.
2. Watch it. Ask for changes: "re-roll s02, he should look at the camera".
3. > Continue the trailer plan [name]. Keep the finished shots, add the next 3, assemble, then stop.
4. Leave music, the closing fade and the upscale for the end.

Finished shots are never rendered again unless you ask, except that re-rolling a shot also re-renders the ones chained after it.

**Shots are chained by default:** in the same place and time, each shot starts from the last frames of the one before, in
runs of up to three. A chain can't change the camera angle. To break it, say "hard cut to a new angle at s04" or "make
this a montage, no chaining". When a new shot is chained to a finished one, footsteps and other effects are made again
over the whole take, so listen to them again. Starting from a video made elsewhere is not supported.

## Start from a picture

To fix heights, positions or the room, make a picture (for example in Krea) and use it as the first frame:

> Use /srv/ai/var/h3-trailer/plans/[name]/refs/kitchen.png as the start_frame of s04, and chain s05 and s06 to it.

Give it the same shape as the video. It becomes the first frame as it is, so room, clothes and faces must be right.
It can't be combined with chaining on the same shot: put it on the first shot of the chain.

The krea-start-frame skill writes the prompts from your script and makes such pictures: see [krea-start-frames.md](krea-start-frames.md).

## Length

- **One shot:** about 10 s at most. Unbroken takes are tested up to three clips (10.8 s); longer ones may drift.
- **Whole video:** no fixed limit. The longest so far is about a minute.
- **Time on one card:** about 7-10 min per shot of up to 6 s. A 2 min trailer is 20-25 shots, 2-2.5 h. `--both` halves it.
- **Quicker:** say "use fast mode" for 25-30 % less render time. Good for drafts and talking shots, weaker for fast
  action. It gives a different take, so don't switch it on for shots you already like.
- **Upscale to double size:** about 15 min more per 5 s shot.

## Aspect ratio

One setting for the whole video. Say "make it vertical", or set `aspect` in the plan to one of these exact values:

| `aspect` | Size | Upscaled | Title letters per line |
|---|---|---|---|
| `16:9 (Widescreen)` (default) | 864x480 | 1728x960 | 27 |
| `21:9 (Ultrawide)` | 992x416 | 1984x832 | 36 |
| `3:2 (Photo)` | 800x544 | 1600x1088 | 22 |
| `4:3 (Standard)` | 736x576 | 1472x1152 | 19 |
| `1:1 (Square)` | 640x640 | 1280x1280 | 15 |
| `3:4 (Portrait Standard)` | 576x736 | 1152x1472 | 11 |
| `2:3 (Portrait Photo)` | 544x800 | 1088x1600 | 10 |
| `9:16 (Portrait Widescreen)` | 480x864 | 960x1728 | 8 |

- **Tested:** only 16:9 so far. The other sizes are calculated, so make a short test first.
- **Titles:** the last column is roughly how many capitals fit. Longer lines are cut off; split them with `\n`
  (`COMING\nSOON`).
- **For phones:** 9:16, held upright. It is the closest preset to an iPhone 13 or newer (19.5:9) and the format of
  Reels, TikTok and Shorts.

## What works best in a script

- One speaker per shot, in complete sentences of at most about 9 s. For a conversation, cut between the speakers.
- Medium or close framing for people. Small faces melt, so keep wide shots empty.
- Describe what the camera sees ("he grips the rail, jaw tight"), not thoughts.
- Put the clothes in the character's description, so they stay the same.
- For lines, ask for a close-up with light on the face.

## Watch and fix

The video is `comfyui/output-<instance>/h3trailer/<name>/<name>_trailer.mp4` (`_trailer_upscaled.mp4` after the upscale).

| Problem | Ask for |
|---|---|
| Wrong face, clothes or action, mouth shut | "re-roll s03" (renders that shot again) |
| Line sounds wrong | "redo the voice of s03 with another seed" (then renders that shot again) |
| Wrong or noisy effects | "make new effects for s03" (no render) |
| Too loud or quiet | "lower the footsteps in s03" (no render) |

Progress of a running job: ask "status of the trailer?", or run

```bash
/srv/ai/venvs/comfyui-048/bin/python /srv/ai/scripts/h3_trailer.py status /srv/ai/var/h3-trailer/plans/<name>/plan.json
```
