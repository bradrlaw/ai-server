# Starting pictures with Krea 2

`scripts/krea_start.py` makes pictures of given people in given scenes, mainly as a `start_frame` for the
[trailer pipeline](h3-trailer.md#start-frame). Two ways, with the node setup and settings of the owner's ComfyUI workflows:

- **Text to image** (`Krea-2-Turbo-T2I-LoRA`): the person comes from a character LoRA. The better likeness, so the first choice for
  anyone who has one.
- **Identity Edit** (`krea2_identity_edit`): the person comes from a photo. For people without a LoRA, and for putting someone into
  an existing picture.

To have Copilot write the prompts from a script, ask for the `krea-start-frame` skill (in `~/.copilot/skills/` on the server):

> Use the krea-start-frame skill. Read [script] and write starting-picture prompts for scenes 2 and 5. The man is [photo], the
> woman is [photo]. Use LoRA [name] at 0.8, 4 pictures per prompt. Show me the prompts before making anything.

## Commands

```
PY=/srv/ai/venvs/comfyui-048/bin/python
$PY scripts/krea_start.py show  jobs.json                         # check the file and print every prompt, no GPU
$PY scripts/krea_start.py make  jobs.json [--only a,b] [--batch 4]
$PY scripts/krea_start.py pick  jobs.json s04_pair 2              # copy to refs/start_s04.png, prints the start_frame line
$PY scripts/krea_start.py list  jobs.json
$PY scripts/krea_start.py loras [text]                            # LoRAs that fit Krea 2
```

`make` adds pictures to the ones already there. They and `sheet.jpg` are in `comfyui/output-<instance>/kreastart/<name>/`.

## Jobs file

```json
{"name": "kitchen", "aspect": "16:9", "batch": 4, "loras": [{"name": "my-style", "strength": 0.8}],
 "jobs": [
  {"id": "s03_text", "shot": "s03", "kind": "text", "loras": [{"name": "my-character", "strength": 1.0}], "prompt": "TRIGGER, a man in a green sweater, stands in a bright kitchen ..."},
  {"id": "s04_new", "shot": "s04", "kind": "new", "images": ["refs/man.jpg"], "prompt": "Place this man in a bright kitchen ..."},
  {"id": "s04_room", "shot": "s04", "kind": "plate", "batch": 1, "prompt": "Photo of an empty living room ..."},
  {"id": "s04_insert", "shot": "s04", "kind": "insert", "images": ["@s04_room:1", "refs/man.jpg"], "prompt": "Add the man from the second picture to the room in the first picture ..."},
  {"id": "s05_pair", "shot": "s05", "kind": "pair", "images": ["refs/man.jpg", "refs/woman.jpg"], "prompt": "Put the man from the first picture and the woman from the second picture together ..."}]}
```

| Kind | Pictures, in this order | Use |
|---|---|---|
| `text` | none | Text to image. The person comes from a character LoRA and its trigger word |
| `new` | person | The prompt describes the whole scene |
| `insert` | scene, person | Adds the person to a picture and leaves the rest alone |
| `pair` | person A, person B | Both people in a new scene |
| `plate` | none | An empty scene from text, for `insert` |

- Paths are relative to the file. `@job:2` is picture 2 of another job.
- `loras`: for all jobs, or on one job. A path under `comfyui/models/loras/`, or part of a file name that matches one Krea 2 LoRA.
- `seed`: optional. Each further picture uses the next seed.

Settings, for all jobs or on one job:

| Key | Default | Meaning |
|---|---|---|
| `batch` | `4` | Pictures per prompt, made one after the other |
| `aspect`, `megapixels` | `16:9`, `1.0` | Use the video's aspect. 2 MP at most |
| `steps` | `10`, `text`: `12` | |
| `scheduler` | `simple`, `text`: `beta` | |
| `boost` | `4` | Pull toward the person's photo (both photos in `pair`) |
| `scene_boost` | `1` | Pull toward the scene picture in `insert` |
| `ref_max_px` | `768`, `insert`: `0` | Size of the pictures the model sees; 0 = as large as the output |
| `grounding_px` | `768` | Size of the pictures the text encoder sees |
| `identity_lora`, `identity_strength` | v1.2, `1.0` | `krea/krea2_identity_edit_v2.safetensors` also works, with `boost` 2 |

A setting at the top of the file also replaces the special values of `text` and `insert`.

`instance` (top level only): `open` or `secure`, as in the trailer plan.

## What the tests showed

One made-up pair of people, 1360x768, one or two pictures per setting:

- **`insert` needs the scene at full size.** At 768 the room was redrawn with another framing (mean difference 33-59 of 255 away from
  the person). At 0 it stayed put (8). It takes 95 s per picture instead of 45 s.
- **A second person** can be inserted into a finished picture; the first person and the room stay.
- **Heights** described by what you see ("the top of her head only reaches his chin") came out clearly, though not to the centimetre.
- **v1.2 against v2:** both keep the faces. v2 framed the pair closer although the prompt asked for full body.
- **`text`** takes 30-35 s per picture. A second person inserted into its result fitted in, and the first person and the room stayed.
- Not tested here: character LoRAs (the better likeness of `text` is the owner's finding), three or more people, the `secure` instance.
