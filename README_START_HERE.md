# CineRig Animation Studio — Start Here

CineRig Animation Studio turns 3D characters, a 3D set and a simple shot list into a finished animated video (MP4) on your own PC. No cloud account, no subscription.

You need three free programs installed once:

| Program | What it does here | Where to get it |
| --- | --- | --- |
| **Blender** 4.2 or newer | Builds and films the 3D scene | blender.org |
| **FFmpeg** | Joins the frames and sound into an MP4 | `winget install Gyan.FFmpeg` |
| **Python** 3.11 or newer | Runs the Studio | python.org (tick "Add python.exe to PATH") |

## 1. Start the Studio

Double-click **`start_cinerig.bat`**.

The first run installs a few small Python packages, then your browser opens at `http://localhost:8000`. Leave the black window open while you work; close it to quit.

(Mac/Linux or prefer a terminal: `pip install -r requirements.txt`, then `python run.py`.)

## 2. Make your first video in three clicks

1. Open the **Storyboard** tab and click **Build Demo 3D Short**. This creates a sample robot character, a film-studio set and a 3-shot, 12-second film.
2. Open the **Render** tab and click **Render Shot Stills**. In well under a minute you get one picture per shot, so you can check framing, lighting and poses before spending time on video.
3. Click **Render Draft**. A few minutes later the video plays in the page. When you are happy, **Render Final Cinema MP4** makes the full-quality 1080p version.

The three quality levels:

| Button | What you get | Typical time |
| --- | --- | --- |
| Render Shot Stills | One 720p picture per shot | seconds |
| Render Draft | 720p, 24 fps video with sound and lip-sync | minutes |
| Render Final Cinema MP4 | 1080p (or vertical 1080×1920) with motion blur and soft focus | much longer |

If a render is interrupted, press the button again: it carries on from the last finished frame. If you change one shot, only that shot is re-rendered.

Your videos are saved in `projects/<your film>/renders/`.

## 3. Use your own characters, animations and sets

Open the **Asset Vault** tab and drag files onto the matching drop zone. Each file gets a thumbnail and badges telling you what the Studio found in it (skeleton, animations, face controls).

**Free Mixamo characters and animations** (mixamo.com)
- Character: pick one, download as **FBX**, "T-pose", and drop it on **Characters**.
- Animations: pick a motion, tick **In Place** for walks and runs, download as **FBX — Without Skin**, and drop it on **Animations**.
- Name the animation file after the action you want, for example `walk.fbx`, `idle.fbx`, `talk_explain.fbx`. The storyboard finds it by that name.

**AI-generated models (Hunyuan3D, Trellis and similar)**
- Export as **GLB** and drop on **Characters** or **Environments**.
- These models usually have no skeleton, so they work as sets and props straight away. To animate one as a character, upload it to Mixamo first (it adds a skeleton automatically), then bring the Mixamo FBX in here.

**Phone-video motion capture (QuickMagic, Rokoko Vision)**
- Export the captured motion as **FBX** using the **Mixamo** skeleton option, and drop it on **Animations**.
- It then works on any Mixamo-rigged character. Motions made for a different skeleton are skipped with a warning.

**Gaussian Splat environments (`.ply` / `.spz`)**
- Needs **Blender 5.3 or newer**. Drop the file on **Environments** and choose it as a shot's set.
- The splat is a backdrop: characters stand in front of it, but it does not catch their shadows.

**Your own recorded voice**
- Drop a `.wav` on **Audio**, then choose it for a dialogue line instead of the computer voice.

Characters are resized to the height you set (1.7 m by default) and placed with their feet on the floor automatically.

## 4. Voices

The Studio picks the best voice available, in this order:

1. **Kokoro** (natural, fully offline) — if you place `kokoro-v1.0.onnx` and `voices-v1.0.bin` in `tools/kokoro/`.
2. **Edge voices** (natural, free) — needs internet; the dialogue text is sent to Microsoft to be spoken.
3. **Windows built-in voice** — fully offline, more robotic.
4. Placeholder beeps — so timing still works with no voice at all.

To stay fully offline, set **TTS engine** to `sapi` (or `kokoro`) in the project settings.

## 5. Better lip-sync (optional)

Out of the box, mouths move by listening to how loud the voice is. That works everywhere but is approximate.

**Rhubarb Lip Sync (any PC, recommended)**
1. Download the Windows zip from github.com/DanielSWolf/rhubarb-lip-sync/releases.
2. Unzip it into the `tools` folder, so you have `tools/Rhubarb-Lip-Sync-…/rhubarb.exe`.
3. Restart the Studio. The header chip changes from "amplitude fallback" to "Rhubarb", and mouths now form real speech shapes.

**NVIDIA Audio2Face-3D (NVIDIA graphics card, advanced)**
1. Your character needs ARKit-style face controls (the Asset Vault badge says "arkit").
2. Render stills once so the line's audio exists in `projects/<film>/audio/`.
3. In Blender, use the Audio2Face-3D extension to generate the face animation from that audio and bake it onto the character.
4. Save that Blender file as `projects/<film>/a2f/<shot id>_<character>.blend`.
5. Render again; that shot now uses the baked face animation.

This Audio2Face route is a hook only: it has not been tested against the real extension.

## 6. If something goes wrong

- **"Blender was not found"** — install Blender, or set the `CINERIG_BLENDER` environment variable to the full path of `blender.exe`.
- **The first picture takes a minute** — normal. Blender prepares the graphics card once per render; later frames are fast.
- **A character doesn't move its mouth** — check its Asset Vault badge. "No face rig" means the model has no face controls or jaw bone.
- **An animation is ignored** — its skeleton doesn't match the character. Use animations made for the same skeleton (for example Mixamo with Mixamo).
- **Check everything at once** — run `python scripts/verify_e2e.py`. It rebuilds the demo, renders it and reports each check.

Technical notes and what was verified are in `SPRINT_PROGRESS.md`.
