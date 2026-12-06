# CineRig Animation Studio — Sprint Progress

Built and verified on: Windows 11, Blender 5.3.0, FFmpeg 9.1, Python 3.14, RTX 5060 Laptop GPU.

## Status: all six phases complete

| Phase | Modules | Verification (actually run) |
| --- | --- | --- |
| 0 Foundation | `core/config.py`, `core/pipeline.py`, `blender_worker/compat.py`, `blender_worker/director.py` | `tests/blender/smoke_compat.py` passes on 5.3.0 |
| 1 Schema + assets | `core/schema.py`, `core/timing.py`, `core/rig_map.py`, `core/plan.py`, `core/asset_inspector.py`, `blender_worker/inspect_asset.py` | unit tests; Blender integration test (rigged .glb → metadata + thumbnail) |
| 2 Audio + life | `audio_pipeline/tts.py`, `lipsync.py`, `a2f_adapter.py`, `blender_worker/life_layer.py` | unit tests; real edge / SAPI / tone synthesis |
| 3 Director + render | `blender_worker/lighting.py`, `animator.py`, `camera_rig.py`, `renderer.py`, `audio_pipeline/master.py` | Blender smoke tests per module; FFmpeg integration test |
| 4 WebUI | `webui/server.py`, `webui/static/*`, `run.py`, `start_cinerig.bat` | API tests; live server rendered a shot still through `/api/render` |
| 5 Self-verification | `scripts/create_demo_assets.py`, `scripts/verify_e2e.py`, `tests/` | see below |
| 6 Guide | `README_START_HERE.md` | — |

## Verification results

- `python -m pytest`: **522 passed** (521 unit + 1 headless-Blender integration).
- `python scripts/verify_e2e.py`: **23/23 checks passed** on the 3-shot demo (wide establish → close-up dialogue with lip-sync → orbit hero):
  - PREVIEW_STILLS: 3 PNGs exist, none black or blown out (about 15 s).
  - DRAFT_VIDEO: H.264 1280x720 @ 24 fps, AAC 48 kHz audio, 305 frames, 12.71 s, matches the plan (130 s to render).
  - Resume: a second draft run re-used all 305 frames (0 re-rendered, 5 s).
- Demo voice came from the edge adapter; mouth cues from the amplitude fallback (Rhubarb not installed).

## Notes and known limits

- `renderer.py` is the Blender-side frame renderer; the FFmpeg masterer lives in `audio_pipeline/master.py` (it runs on the host, not inside Blender).
- The demo is 12.7 s, not exactly 12: shot 2 grows to fit its spoken line plus pauses (dialogue is never cut).
- Only Blender 5.3 was available to test. The 4.2–5.2 branches in `compat.py` are written from those releases' APIs and fail soft, but are unverified.
- FINAL_CINEMA (EEVEE raytraced, motion blur, DoF) verified: `verify_e2e.py --final` → 34/34 checks, 1920x1080 24 fps H.264 + AAC, 305 frames, 12.71 s, rendered in 1024 s (~3.4 s/frame) on the RTX 5060 Laptop.
- FINAL_CINEMA with Cycles (GPU, OptiX/CUDA) verified on the demo as project `demo_short_cycles`: 1920x1080 24 fps H.264 + AAC, 305 frames, 12.71 s, ~18 s/frame (~92 min), ~3 GB VRAM.
- Lighting pass after review: demo haze off, Warm Pixar-Style look -> AgX Medium High Contrast at +0.1 EV, studio_soft ambient halved, three_point_soft key smaller/stronger and fill lower. The EEVEE final MP4 predates this pass.
- Not verified against real third-party files: Mixamo FBX, Rhubarb binary, Kokoro models, Audio2Face bake, real Gaussian splat scans (a synthetic splat imported and rendered).
- Animation retargeting is name-based only (same skeleton, e.g. Mixamo→Mixamo); walk cycles are not stride-matched, so feet can slide.
- `demo_hero.glb` imports with flat colours (procedural materials do not export to glTF).
- Headless EEVEE: one-time shader warm-up per Blender process (15–60 s), then ~0.4 s per 720p frame. The CPU compositor is used (GPU compositor was ~2 s/frame slower headless).
