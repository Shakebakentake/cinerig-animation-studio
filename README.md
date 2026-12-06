# CineRig Animation Studio

**Turn 3D characters, a 3D set and a simple shot list into a finished animated film, entirely on your own PC.**

CineRig Animation Studio is a local animation pipeline with a browser interface. You describe a short film as a storyboard (who is in each shot, what they do, what they say, how the camera moves) and it builds the scenes in Blender, animates and lip-syncs the characters, lights and films every shot, adds voices, music and subtitles, and delivers an MP4. No cloud service, no account, no subscription.

![Demo film, rendered with Cycles](docs/images/demo.gif)

*The built-in 12-second demo film, rendered at 1080p with Cycles. Everything in it (robot, studio, animation, voice, camera work) is produced by CineRig Animation Studio.*

| Wide establishing shot | 85 mm close-up with dialogue | Orbit around the hero |
| --- | --- | --- |
| ![Shot 1](docs/images/shot1_wide.jpg) | ![Shot 2](docs/images/shot2_closeup.jpg) | ![Shot 3](docs/images/shot3_orbit.jpg) |

---

## Contents

- [Features](#features)
- [Requirements](#requirements)
- [Installation](#installation)
- [Your first film in three clicks](#your-first-film-in-three-clicks)
- [The Studio, tab by tab](#the-studio-tab-by-tab)
- [Render quality levels](#render-quality-levels)
- [Writing a storyboard](#writing-a-storyboard)
- [Examples](#examples)
- [Command line](#command-line)
- [Using your own characters, animations and sets](#using-your-own-characters-animations-and-sets)
- [Voices and lip-sync](#voices-and-lip-sync)
- [Performance](#performance)
- [How it works](#how-it-works)
- [Project layout](#project-layout)
- [Testing](#testing)
- [Troubleshooting](#troubleshooting)
- [Status and known limits](#status-and-known-limits)
- [Contributing](#contributing)
- [License](#license)

---

## Features

- **Storyboard to MP4:** a JSON storyboard (or the visual editor) becomes a complete film with picture, voice, room tone, music and optional burned-in subtitles.
- **Three render tiers:** one still per shot in seconds, a 720p draft video in minutes, and a Final Cinema render at 1920x1080 or vertical 1080x1920 (EEVEE with raytracing, or Cycles path tracing, with motion blur and depth of field).
- **Resumable, incremental rendering:** an interrupted render carries on from the last finished frame, and editing one shot re-renders only that shot.
- **Character animation:** clips such as `walk`, `idle` and `talk_explain` are blended in sequence on Blender's NLA with crossfades; characters walk between floor marks and are scaled and placed on the floor automatically.
- **Lip-sync and expressions:** mouth shapes from Rhubarb Lip Sync or from the voice's loudness, applied to viseme or ARKit shape keys or to a jaw bone; per-shot emotions (happy, angry, shocked, smug); automatic blinks, breathing and eye movement.
- **Camera choreography:** six moves (wide establishing, over the shoulder, 85 mm close-up, slow dolly-in, orbit, handheld tension) with automatic framing and focus on the speaker.
- **Lighting and looks:** five lighting rigs, six skies, optional HDRI and volumetric haze, and five colour looks with bloom, vignette and grading.
- **Bring your own assets:** Mixamo FBX characters and animations, GLB/GLTF models, `.blend` files and Gaussian splat environments (`.ply` / `.spz`, Blender 5.3+).
- **Voices:** Kokoro (offline neural), Microsoft Edge voices (online), the Windows system voice, or your own recorded `.wav` per line.
- **Browser UI:** Asset Vault with thumbnails and rig badges, a storyboard editor that validates as you type, and a render queue with progress, ETA and an in-page video player.
- **Version-aware Blender support:** all differences between Blender versions are isolated in one compatibility module.

## Requirements

| Program | Version | What it does here | Get it |
| --- | --- | --- | --- |
| Blender | 4.2 or newer (5.3 tested) | Builds, animates and renders the scenes | [blender.org/download](https://www.blender.org/download/) |
| FFmpeg | any recent build | Joins frames and sound into the MP4 | [ffmpeg.org](https://ffmpeg.org/download.html), or `winget install Gyan.FFmpeg` on Windows |
| Python | 3.11 or newer | Runs the Studio and its web interface | [python.org](https://www.python.org/downloads/) (tick "Add python.exe to PATH") |

A dedicated GPU is strongly recommended for video renders; the Studio uses NVIDIA (OptiX/CUDA), AMD (HIP), Intel (oneAPI) or Apple (Metal) GPUs automatically.

**Optional extras**

| Extra | Improves | How to add it |
| --- | --- | --- |
| [Rhubarb Lip Sync](https://github.com/DanielSWolf/rhubarb-lip-sync/releases) | Accurate mouth shapes instead of loudness-based ones | Unzip into `tools/` so that `tools/Rhubarb-Lip-Sync-.../rhubarb.exe` exists, or put `rhubarb` on your PATH |
| [Kokoro](https://github.com/thewh1teagle/kokoro-onnx) | Natural, fully offline voices | `pip install kokoro-onnx`, then place `kokoro-v1.0.onnx` and `voices-v1.0.bin` in `tools/kokoro/` |
| [edge-tts](https://github.com/rany2/edge-tts) | Natural online voices | `pip install edge-tts` (the dialogue text is sent to Microsoft's speech service) |

Without any extras the Studio still works: lip-sync follows the loudness of the voice and the Windows system voice speaks the lines (a placeholder tone keeps the timing on systems with no voice at all).

## Installation

You install three free programs once (Blender, FFmpeg, Python), download CineRig Animation Studio, and start it. Pick your system below.

### Windows 10 / 11

**1. Install the programs.** Open **PowerShell** (Start menu, type "PowerShell") and run:

```powershell
winget install --id BlenderFoundation.Blender -e
winget install --id Gyan.FFmpeg -e
winget install --id Python.Python.3.12 -e
winget install --id Git.Git -e
```

Or install them by hand from [blender.org](https://www.blender.org/download/), [gyan.dev/ffmpeg](https://www.gyan.dev/ffmpeg/builds/) and [python.org](https://www.python.org/downloads/). In the Python installer, tick **"Add python.exe to PATH"**. Git is only needed for `git clone`; you can instead click **Code â†’ Download ZIP** on GitHub and unzip it.

**2. Close PowerShell and open a new one**, so it sees the new programs, and check them:

```powershell
python --version
ffmpeg -version
git --version
```

**3. Download CineRig Animation Studio and install its Python packages:**

```powershell
cd $HOME\Documents
git clone https://github.com/Shakebakentake/cinerig-animation-studio.git
cd cinerig-animation-studio
python -m pip install -r requirements.txt
```

**4. Start it:**

```powershell
python run.py
```

Or double-click **`start_cinerig.bat`** in the folder: it installs the Python packages on first run and opens the Studio in your browser at `http://localhost:8000`. Keep the console window open while you work and close it to quit.

### macOS

```bash
# 1. Install Homebrew first if you do not have it: https://brew.sh
brew install --cask blender
brew install ffmpeg python@3.12 git

# 2. Download CineRig Animation Studio and install its packages
cd ~/Documents
git clone https://github.com/Shakebakentake/cinerig-animation-studio.git
cd cinerig-animation-studio
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt

# 3. Start it
python run.py
```

Next time, run `source .venv/bin/activate` in the folder before `python run.py`. The Studio finds Blender in `/Applications`.

### Linux (Ubuntu / Debian)

```bash
# 1. Install the programs. Distribution Blender packages are often older than 4.2:
#    if `blender --version` shows less than 4.2, use the snap or the tarball from blender.org.
sudo apt update
sudo apt install ffmpeg python3 python3-venv python3-pip git
sudo snap install blender --classic

# 2. Download CineRig Animation Studio and install its packages
git clone https://github.com/Shakebakentake/cinerig-animation-studio.git
cd cinerig-animation-studio
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt

# 3. Start it
python run.py
```

The Studio looks for Blender on your `PATH`, in `/usr/bin`, `/usr/local/bin`, `/snap/bin` and in `~/blender*/` (an unpacked tarball).

### Optional extras

```bash
# Natural offline voices (then put kokoro-v1.0.onnx and voices-v1.0.bin in tools/kokoro/,
# from https://github.com/thewh1teagle/kokoro-onnx/releases)
python -m pip install kokoro-onnx

# Natural online voices (sends the dialogue text to Microsoft's speech service)
python -m pip install edge-tts

# Tests
python -m pip install pytest
```

**Rhubarb Lip Sync:** download the zip for your system from the [Rhubarb releases page](https://github.com/DanielSWolf/rhubarb-lip-sync/releases) and unzip it into the `tools/` folder, so that `tools/Rhubarb-Lip-Sync-<version>-<system>/rhubarb` (or `rhubarb.exe`) exists. Restart the Studio; its header then shows "Lip-sync: Rhubarb".

### Check the installation

```bash
python scripts/verify_e2e.py
```

This builds the demo, renders stills and a draft video, and prints a PASS/FAIL line for each check (about 3-5 minutes on a recent GPU). If every line says PASS, everything works.

### Update to a newer version

```bash
cd cinerig-animation-studio
git pull
python -m pip install -r requirements.txt
```

Your films in `projects/` and your files in `assets/` are not touched by updates.

### Settings (environment variables)

All are optional; set them only if the defaults do not suit you.

| Variable | What it sets | Default |
| --- | --- | --- |
| `CINERIG_BLENDER` | Full path of the Blender executable to use | newest Blender 4.2+ found |
| `CINERIG_FFMPEG`, `CINERIG_FFPROBE` | Full path of `ffmpeg` / `ffprobe` | `tools/`, then `PATH` |
| `CINERIG_RHUBARB` | Full path of the `rhubarb` executable | `tools/`, then `PATH` |
| `CINERIG_KOKORO_MODEL`, `CINERIG_KOKORO_VOICES` | Kokoro model and voices files | files in `tools/kokoro/` |
| `CINERIG_ASSETS` | Asset library folder | `assets/` |
| `CINERIG_PROJECTS` | Folder holding your films | `projects/` |
| `CINERIG_CACHE` | Thumbnails and inspection cache | `cache/` |

Windows example (permanent, takes effect in new windows):

```powershell
setx CINERIG_BLENDER "D:\Apps\Blender 5.3\blender.exe"
```

macOS / Linux example (add the line to `~/.bashrc` or `~/.zshrc` to keep it):

```bash
export CINERIG_BLENDER="/opt/blender-5.3/blender"
```

## Your first film in three clicks

1. Open the **Storyboard** tab and click **Build Demo 3D Short**. This generates a robot character, a film-studio set and a 3-shot, 12-second storyboard (the first time takes about a minute).
2. Open the **Render** tab and click **Render Shot Stills**. You get one picture per shot in well under a minute, so you can check framing and lighting before rendering video.
3. Click **Render Draft** for a 720p video with voice and lip-sync, then **Render Final Cinema MP4** for the full-quality version.

Finished films are saved in `projects/<film name>/renders/`.

## The Studio, tab by tab

### 1. Asset Vault

![Asset Vault](docs/images/ui_vault.png)

Drop files onto **Characters**, **Animations**, **Environments** or **Audio**. Each file is inspected in Blender in the background and gets a thumbnail and badges showing what was found: rig type and bone count, the animation clips inside, and whether the face can lip-sync (viseme shape keys, ARKit blendshapes or a jaw bone).

### 2. Storyboard

![Storyboard editor](docs/images/ui_storyboard.png)

The filmstrip at the top shows every shot with its still and length. On the left are the film settings (frame shape, frame rate, final render engine, colour look, voice engine, music, subtitles) and the cast. On the right, each shot has its set, mood, length, the characters on stage with their floor positions and animation clips, a dialogue line, and the camera move. Problems (a missing file, an unknown character, a clip that does not exist) are listed as you type, before anything is rendered.

### 3. Render

![Render tab](docs/images/ui_render.png)

Render stills first, then the draft, then the final film. Renders run one at a time in a queue with live progress and a time estimate, can be cancelled at any time, and resume where they stopped. Each still has a **Re-render this shot** button, and the finished film plays directly in the page.

## Render quality levels

| Level | Resolution | Engine | Extras | Typical time for the 12 s demo* |
| --- | --- | --- | --- | --- |
| **Shot Stills** | 1280x720, one frame per shot | EEVEE | depth of field, bloom | about 15 seconds |
| **Draft** | 1280x720, 24 fps | EEVEE | voices, lip-sync, sound | about 2 minutes |
| **Final Cinema (EEVEE)** | 1920x1080 or 1080x1920 | EEVEE with raytracing | motion blur, depth of field, volumetrics | about 17 minutes |
| **Final Cinema (Cycles)** | 1920x1080 or 1080x1920 | Cycles, denoised | motion blur, depth of field, volumetrics | about 90 minutes |

\* Measured on a laptop with an NVIDIA RTX 5060 (8 GB). The first frame of every render takes longer while Blender prepares its shaders.

Choose EEVEE or Cycles for the final render with **Final render engine** in the film settings (`"render_engine"` in the storyboard).

## Writing a storyboard

A film is a folder holding a `project.json`. The visual editor writes this file for you, but you can also write or generate it by hand. This is the complete storyboard of the demo film ([`examples/demo_short/project.json`](examples/demo_short/project.json)):

```json
{
  "project": {"title": "Demo Short", "aspect_ratio": "16:9", "fps": 24, "render_engine": "EEVEE",
              "color_look": "Warm Pixar-Style", "subtitles": true},
  "cast": {"hero": {"asset": "characters/demo_hero.blend", "height_m": 1.7}},
  "sets": {"studio": {"asset": "sets/demo_studio.blend", "sky": "studio_soft", "lighting": "three_point_soft"}},
  "shots": [
    {"id": "s01_wide", "set": "studio", "duration_s": 4.0,
     "characters": [{"name": "hero", "start": [-2.2, 0.8], "end": [0.0, 0.0],
                     "clips": [{"action": "walk", "duration_s": 3.0}, {"action": "idle"}]}],
     "camera": {"move": "wide_establish"}},
    {"id": "s02_closeup", "set": "studio", "duration_s": 4.0, "emotion": "happy",
     "characters": [{"name": "hero", "facing_deg": 0.0, "clips": [{"action": "talk_explain"}]}],
     "dialogue": {"speaker": "hero", "text": "Welcome to CineRig Studio. Let's make a movie!"},
     "camera": {"move": "closeup_85mm"}},
    {"id": "s03_orbit", "set": "studio", "duration_s": 4.0, "emotion": "smug",
     "characters": [{"name": "hero", "facing_deg": 0.0,
                     "clips": [{"action": "fight_slash", "duration_s": 1.5}, {"action": "idle", "blend_frames": 10}]}],
     "camera": {"move": "orbit_hero"}}
  ]
}
```

Asset paths are relative to the `assets/` folder (or absolute). Positions are floor coordinates in metres from the centre of the set: `x` runs left to right as the camera sees it, `y` runs away from the camera. `facing_deg: 0` faces the camera.

### Reference

**`project`** (film settings)

| Field | Values | Default |
| --- | --- | --- |
| `title` | any text | required |
| `aspect_ratio` | `"16:9"`, `"9:16"` | `"16:9"` |
| `fps` | `24`, `30` | `24` |
| `render_engine` | `"EEVEE"`, `"CYCLES"` (Final Cinema only) | `"EEVEE"` |
| `color_look` | `"AgX High Contrast"`, `"Dark Fantasy"`, `"Noir"`, `"Warm Pixar-Style"`, `"Cyberpunk Neon"` | `"AgX High Contrast"` |
| `tts_engine` | `"auto"`, `"kokoro"`, `"edge"`, `"sapi"`, `"tone"` | `"auto"` |
| `music` | path of a music file in `assets/`, or `null` | `null` |
| `music_volume` | 0.0 to 1.0 | `0.25` |
| `room_tone` | `true` / `false` | `true` |
| `subtitles` | `true` / `false` | `false` |

**`cast.<name>`** (characters)

| Field | Values | Default |
| --- | --- | --- |
| `asset` | `.glb`, `.gltf`, `.fbx` or `.blend` file | required |
| `height_m` | target height in metres (the model is scaled to it) | `1.7` |
| `rig_type` | `"mixamo"`, `"rigify"`, `"custom"` (detected automatically when possible) | `"custom"` |
| `voice` | voice id for the voice engine, e.g. `"af_heart"` (Kokoro) or `"en-US-GuyNeural"` (Edge) | engine default |
| `lipsync.mode` | `"auto"`, `"shape_keys"`, `"jaw_bone"`, `"none"` | `"auto"` |
| `lipsync.viseme_map` | map Rhubarb mouth shapes `A`-`H`, `X` to your shape key names | `{}` |
| `lipsync.jaw_bone`, `lipsync.jaw_max_deg` | jaw bone name and how far it opens | auto, `14` |

**`sets.<name>`** (environments)

| Field | Values | Default |
| --- | --- | --- |
| `asset` | `.glb`, `.gltf`, `.fbx`, `.blend`, `.ply`, `.spz`, or `null` for the built-in studio | `null` |
| `sky` | `"studio_soft"`, `"day_clear"`, `"golden_hour"`, `"overcast"`, `"night"`, `"neon_city"` | `"studio_soft"` |
| `hdri` | `.hdr` / `.exr` environment map (overrides `sky`) | `null` |
| `fog_density` | 0.0 to 1.0 volumetric haze | `0.0` |
| `lighting` | `"three_point_soft"`, `"dramatic_rim"`, `"noir_hard"`, `"warm_key"`, `"neon_split"` | `"three_point_soft"` |

**`shots[]`**

| Field | Values | Default |
| --- | --- | --- |
| `id` | letters, digits, `_` and `-` | required |
| `set` | a name from `sets` | required |
| `duration_s` | seconds; leave out to fit the dialogue line. A shot always grows to fit its line | from dialogue |
| `emotion` | `"neutral"`, `"happy"`, `"angry"`, `"shocked"`, `"smug"` | `"neutral"` |
| `characters[]` | `name`, `start` `[x, y]`, `end` `[x, y]` (walks there), `facing_deg`, `emotion`, `clips[]` | |
| `characters[].clips[]` | `action` (clip name), `blend_frames` (crossfade, default 8), `duration_s` (default: share the rest of the shot) | `[{"action": "idle"}]` |
| `dialogue` | `speaker`, `text`, optional `audio_file` (your own `.wav`) | `null` |
| `camera.move` | `"wide_establish"`, `"over_shoulder"`, `"closeup_85mm"`, `"slow_dolly_in"`, `"orbit_hero"`, `"handheld_tension"` | `"wide_establish"` |
| `camera.lens_mm` | `24`, `35`, `50`, `85` | chosen by the move |
| `camera.target`, `camera.focus_bone` | character to frame, bone to focus on | speaker, `"head"` |
| `camera.handheld`, `camera.fstop` | extra handheld shake, aperture | `false`, chosen by the move |

Clip names are matched loosely: `walk` finds a clip called `Walk`, `Armature|walk|Layer0` or a file `assets/animations/walk.fbx`. If a clip is missing, the character falls back to `idle` and the problem is reported.

## Examples

### Demo Short (16:9, warm look, three shots)

[`examples/demo_short`](examples/demo_short/project.json) is the film shown at the top of this page: a walk-in, a close-up with a spoken line and an orbit around the hero.

```bash
python scripts/render.py examples/demo_short --tier DRAFT_VIDEO
```

### Vertical Drama (9:16 for Shorts, Reels and TikTok)

[`examples/vertical_drama`](examples/vertical_drama/project.json) is a 5-second vertical clip at 30 fps with a night sky, rim lighting, light haze and the Dark Fantasy look. Both shot lengths come from the dialogue, and the moods drive the facial expressions.

```json
{
  "project": {"title": "Vertical Drama", "aspect_ratio": "9:16", "fps": 30, "render_engine": "EEVEE",
              "color_look": "Dark Fantasy", "subtitles": true},
  "cast": {"hero": {"asset": "characters/demo_hero.blend", "height_m": 1.7}},
  "sets": {"stage": {"asset": "sets/demo_studio.blend", "sky": "night", "fog_density": 0.01,
                     "lighting": "dramatic_rim"}},
  "shots": [
    {"id": "s01_dolly", "set": "stage", "emotion": "shocked",
     "characters": [{"name": "hero", "facing_deg": 0.0, "clips": [{"action": "idle"}]}],
     "dialogue": {"speaker": "hero", "text": "Wait... did you hear that?"},
     "camera": {"move": "slow_dolly_in"}},
    {"id": "s02_handheld", "set": "stage", "emotion": "angry",
     "characters": [{"name": "hero", "facing_deg": 0.0,
                     "clips": [{"action": "angry_point", "duration_s": 2.0}, {"action": "talk_explain"}]}],
     "dialogue": {"speaker": "hero", "text": "Whoever is out there, show yourself!"},
     "camera": {"move": "handheld_tension", "handheld": true}}
  ]
}
```

![Vertical Drama stills](docs/images/vertical_drama.jpg)

*Shot stills: a shocked slow dolly-in and an angry handheld close-up.*

```bash
python scripts/render.py examples/vertical_drama               # stills
python scripts/render.py examples/vertical_drama --tier FINAL_CINEMA
```

### Make your own

Copy an example folder, edit its `project.json`, and render it from the command line, or put the folder in `projects/` and it appears in the Studio's project list.

## Command line

Everything the browser UI does is also available from a terminal.

```bash
# Start the Studio (default port 8000; the next free port is used if it is busy)
python run.py
python run.py --port 8080 --no-browser

# Render any project folder (a folder holding project.json)
python scripts/render.py <folder>                                   # one still per shot
python scripts/render.py <folder> --shots s02_closeup               # stills of chosen shots
python scripts/render.py <folder> --tier DRAFT_VIDEO                # 720p draft MP4
python scripts/render.py <folder> --tier FINAL_CINEMA               # final film

# Rebuild the demo robot and studio from code
python -c "from core import demo; demo.ensure_demo_assets(force=True)"

# Check the whole pipeline end to end (builds the demo, renders, verifies with ffprobe)
python scripts/verify_e2e.py
python scripts/verify_e2e.py --final
```

Output lands in `<folder>/renders/preview_stills/stills/`, `<folder>/renders/draft_video/` and `<folder>/renders/final_cinema/`.

## Using your own characters, animations and sets

**Mixamo** (free characters and animations from [mixamo.com](https://www.mixamo.com))
- Character: download as **FBX**, T-pose, and drop it on **Characters**.
- Animations: tick **In Place** for walks and runs, download as **FBX Without Skin**, and drop on **Animations**. Name the file after the action, for example `walk.fbx`, `idle.fbx` or `talk_explain.fbx`; storyboards refer to clips by that name.

**Models from 3D generators and marketplaces** (GLB/GLTF)
- Unrigged models work straight away as sets and props. To animate one as a character, rig it first (for example with Mixamo's auto-rigger) and bring in the FBX.

**Phone-video motion capture** (QuickMagic, Rokoko Vision and similar)
- Export with the **Mixamo** skeleton option and drop the FBX on **Animations**; it then plays on any Mixamo-rigged character.

**Gaussian splat environments** (`.ply` / `.spz`)
- Needs Blender 5.3 or newer. Drop the file on **Environments** and use it as a shot's set. The splat is a backdrop: characters stand in front of it, but it does not receive their shadows.

**Your own voice**
- Drop a `.wav` on **Audio** and choose it for a dialogue line instead of a computer voice.

Animations play on characters with a matching skeleton (for example Mixamo clips on Mixamo characters). Clips made for a different skeleton are skipped with a warning.

## Voices and lip-sync

With `"tts_engine": "auto"` the Studio uses the best voice available: **Kokoro** (offline, natural) if its model files are present, then **Edge** voices if `edge-tts` is installed and you are online, then the **Windows system voice**, then a placeholder tone. Set `"sapi"` or `"kokoro"` to stay fully offline.

Mouth shapes come from **Rhubarb Lip Sync** when it is installed, otherwise from the loudness of the voice. The header of the Studio shows which one is active. Faces are driven through, in order of preference: Rhubarb-named viseme shape keys (`viseme_A` ... `viseme_H`), Oculus/VRM visemes, ARKit blendshapes (`jawOpen`, `mouthFunnel`, ...), VRM vowel presets, or a jaw bone.

**NVIDIA Audio2Face-3D (advanced, untested hook):** bake the face animation for a line in Blender with the Audio2Face-3D extension and save it as `projects/<film>/a2f/<shot id>_<character>.blend`; that shot then uses the baked animation instead.

## Performance

Speed depends on your GPU's compute power more than its memory. The Cycles demo used about 3 GB of video memory at full GPU load on an 8 GB laptop card; a faster desktop GPU renders the same film several times quicker. Video memory starts to matter for large scenes: many detailed characters, 4K-8K textures, large Gaussian splat scans or high-resolution HDRIs.

Tips:
- Always check stills first; they cost seconds.
- Use Draft for timing and animation, and Final Cinema only once you are happy.
- EEVEE Final Cinema is roughly five times faster than Cycles and looks close for stylised films.
- Interrupted renders resume, so long Cycles renders can be stopped and continued later.

## How it works

```
 Browser UI (webui/)  â”€â”€â–º  FastAPI server  â”€â”€â–º  core/: validate storyboard (Pydantic)
                                                       â”‚  make voices + mouth cues (audio_pipeline/)
                                                       â”‚  inspect assets, resolve clips and timing
                                                       â–¼
                                             render plan (plain JSON)
                                                       â”‚
                                                       â–¼
                    blender --background --python blender_worker/director.py
                     sets â†’ cast â†’ animation â†’ lip-sync â†’ cameras â†’ life layer â†’ lights â†’ look â†’ frames
                                                       â”‚
                                                       â–¼
                    audio_pipeline/master.py: FFmpeg mixes voices, music and room tone,
                    burns subtitles and encodes the H.264 + AAC MP4
```

- Everything uncertain (file paths, clip names, timing, mouth shapes, render settings) is resolved on the host side into a plain-JSON **render plan**, so the Blender side never guesses.
- Each shot gets a **fingerprint** of everything that affects its pixels; frames whose fingerprint has not changed are reused, which makes renders resumable and incremental.
- All differences between Blender versions (engine names, the compositor, layered actions, sky models, file-format settings) live in `blender_worker/compat.py`.

## Project layout

```
run.py                     start the Studio (web server + browser)
start_cinerig.bat          Windows double-click launcher
core/                      storyboard schema, config, timing, rig mapping, render plan, pipeline, demo
audio_pipeline/            text-to-speech, lip-sync, Audio2Face hook, FFmpeg mastering
blender_worker/            code that runs inside Blender: director, compat, animator, camera rig,
                           lighting, life layer, renderer, asset inspector
webui/                     FastAPI server and the single-page browser UI
scripts/                   render.py (command line), verify_e2e.py, create_demo_assets.py
examples/                  example storyboards
assets/                    characters/, animations/, sets/, audio/ (demo assets included)
tests/                     unit tests and Blender smoke tests
docs/images/               README images
projects/                  your films and their renders (created on first use, not tracked)
```

## Testing

```bash
pip install pytest
python -m pytest                  # unit tests, plus Blender smoke tests when Blender is found
python -m pytest -m "not blender" # unit tests only
python scripts/verify_e2e.py      # full end-to-end check: stills, draft MP4, resume
```

The end-to-end check verifies that stills are not black or blown out, and uses `ffprobe` to confirm the MP4's codec, resolution, frame rate, audio stream, duration and frame count.

## Troubleshooting

| Problem | Fix |
| --- | --- |
| "Blender was not found" | Install Blender, or set `CINERIG_BLENDER` to the full path of the Blender executable. |
| "FFmpeg was not found" | Install FFmpeg and make sure `ffmpeg` runs in a new terminal. |
| The first frame takes a minute | Normal: Blender compiles its shaders once per render. Later frames are fast. |
| A character does not move its mouth | Check its Asset Vault badge. "No face rig" means it has no viseme shape keys and no jaw bone. |
| An animation is ignored | Its skeleton does not match the character. Use clips made for the same skeleton. |
| A character is white or untextured | Some GLB exports lose their materials; try the `.blend` or `.fbx` version of the model. |
| The voice sounds robotic | Install Kokoro or `edge-tts` (see [Voices and lip-sync](#voices-and-lip-sync)). |
| The browser does not open | Open `http://localhost:8000` yourself; the console shows the actual port. |

## Status and known limits

Tested on Windows 11 with Blender 5.3, FFmpeg and an NVIDIA RTX GPU: all unit tests pass, and the demo renders end to end as stills, draft video, and Final Cinema with both EEVEE and Cycles.

Not yet tested: macOS and Linux, Blender 4.2 to 5.2, real Mixamo downloads, Rhubarb, Kokoro and the Audio2Face hook.

Known limits:
- Animation clips are not retargeted between different skeletons.
- Walk cycles are slid along the path without stride matching, so feet can slide slightly.
- Gaussian splat sets do not receive character shadows.
- Some GLB characters import without their colours.

[SPRINT_PROGRESS.md](SPRINT_PROGRESS.md) records what was verified in each development phase. [README_START_HERE.md](README_START_HERE.md) is a short plain-English guide for non-technical users.

## Contributing

Bug reports, test results on other systems (macOS, Linux, other Blender versions, AMD and Intel GPUs) and pull requests are welcome. Please run `python -m pytest` before opening a pull request, and include a still or short clip when a change affects the picture.

## License

CineRig Animation Studio is free software under the [GNU General Public License v3.0 or later](LICENSE). The scripts in `blender_worker/` use Blender's Python API, which Blender licenses under the GPL. The demo robot and studio are generated by `scripts/create_demo_assets.py` and are covered by the same licence.
