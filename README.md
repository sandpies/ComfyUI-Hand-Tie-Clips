---
license: mit
tags:
  - comfyui
  - comfyui-nodes
  - custom-nodes
  - video
  - video-generation
  - text-to-video
  - image-to-video
  - minimax-h3
---

<div align="center">

# Hand Tie Clips

**Multi-shot studio for MiniMax H3, in one ComfyUI node.**

An assistant that knows the node · shot cards · reference rail · lossless per-hop cache with solo retakes · one-take long shots · guided swaps · 2 MP upsample

[**▶ Try the UI in your browser**](https://sandpies.github.io/ComfyUI-Hand-Tie-Clips/demo.html) · [Quick Start](#quick-start) · [Prompting](PROMPTING.md) · [Models](docs/MODELS.md) · [Changelog](CHANGELOG.md)

</div>

![The Assistant tab: ask in plain words, get an answer or a card to apply](https://media.githubusercontent.com/media/sandpies/ComfyUI-Hand-Tie-Clips/main/docs/img/v5-control-centre.png)

<div align="center">
<img src="https://media.githubusercontent.com/media/sandpies/ComfyUI-Hand-Tie-Clips/main/docs/img/v5-release-notes.png" width="620" alt="V5.0 release notes: rewrote everything, added a bunch of stuff, should work, don't ask questions i'm dumb, also i'm on holiday for a week. Sandpies™ — Enterprise-grade software, questionable customer service.">
</div>

*(The serious version is in the [changelog](CHANGELOG.md).)*

---

## New in 5.0

| | |
|---|---|
| **Say it, get it** | The **Assistant** (the old Write tab) knows HTC and sees your film. *"Make her sound more embarrassed in the first shot"*, *"8 steps"*, *"which tab do I use?"* Every change comes as a card you apply, with **Undo**. [How it works](#the-assistant) |
| **Fix one second, keep the rest** | **Fix a part** redraws a small stretch of a finished shot, and can change a spoken word: put the new words in quotes. Draw a box to redraw only one face or object, or pick **Sound only** and leave the picture alone. Works on Sand Tie films too. |
| **People talk through the joins** | On `sand_tie`, a conversation runs across hops without a pause at every seam. |
| **One graphics card is enough** | A writer on your computer sleeps while a film renders and wakes when you need it. |
| **A new look** | Five workspaces, four themes, and a short setup guide on a new node and in the Starter. |

<div align="center">
  <p><strong>Fix a part: one word changed, <em>watch</em> to <em>locket</em>. The picture is untouched</strong></p>
  <video controls preload="metadata" width="60%" style="max-width:560px; border-radius:8px;" src="https://huggingface.co/sandpies/ComfyUI-Hand-Tie-Clips/resolve/main/docs/img/v5-fix-a-word-ab.mp4">
    <source src="https://huggingface.co/sandpies/ComfyUI-Hand-Tie-Clips/resolve/main/docs/img/v5-fix-a-word-ab.mp4" type="video/mp4">
    <source src="https://media.githubusercontent.com/media/sandpies/ComfyUI-Hand-Tie-Clips/main/docs/img/v5-fix-a-word-ab.mp4" type="video/mp4">
  </video>
</div>
<div align="center">
  <p><strong>Sand Tie: a 22 s conversation in three hops, no cuts (upscaled afterwards)</strong></p>
  <video controls preload="metadata" width="60%" style="max-width:560px; border-radius:8px;" src="https://huggingface.co/sandpies/ComfyUI-Hand-Tie-Clips/resolve/main/docs/img/v5-talk-through-a-join.mp4">
    <source src="https://huggingface.co/sandpies/ComfyUI-Hand-Tie-Clips/resolve/main/docs/img/v5-talk-through-a-join.mp4" type="video/mp4">
    <source src="https://media.githubusercontent.com/media/sandpies/ComfyUI-Hand-Tie-Clips/main/docs/img/v5-talk-through-a-join.mp4" type="video/mp4">
  </video>
</div>

<p align="center"><sub>Sample cast in these two clips: Momo and Floyd from H3 Studio 2 by Lora-Daddy.</sub></p>

---

## Showcase

<div align="center">
  <p><strong>Sand Tie one-take music video: 2:03, no cuts, song locked</strong></p>
  <video controls preload="metadata" width="50%" style="max-width:480px; border-radius:8px;" src="https://huggingface.co/sandpies/ComfyUI-Hand-Tie-Clips/resolve/main/docs/img/sand-tie-mv-walk-me-through-the-night.mp4">
    <source src="https://huggingface.co/sandpies/ComfyUI-Hand-Tie-Clips/resolve/main/docs/img/sand-tie-mv-walk-me-through-the-night.mp4" type="video/mp4">
    <source src="https://media.githubusercontent.com/media/sandpies/ComfyUI-Hand-Tie-Clips/main/docs/img/sand-tie-mv-walk-me-through-the-night.mp4" type="video/mp4">
  </video>
</div>
<div align="center">
  <p><strong>Music video: 2:14, cut to the song (<code>motion_context</code> with <code>restart</code> cuts)</strong></p>
  <video controls preload="metadata" width="60%" style="max-width:560px; border-radius:8px;" src="https://huggingface.co/sandpies/ComfyUI-Hand-Tie-Clips/resolve/main/docs/img/kyo-finale-nukero-mv.mp4">
    <source src="https://huggingface.co/sandpies/ComfyUI-Hand-Tie-Clips/resolve/main/docs/img/kyo-finale-nukero-mv.mp4" type="video/mp4">
    <source src="https://media.githubusercontent.com/media/sandpies/ComfyUI-Hand-Tie-Clips/main/docs/img/kyo-finale-nukero-mv.mp4" type="video/mp4">
  </video>
</div>
<div align="center">
  <p><strong>✦ Editorial Ad Studio: a 20 s beat-cut ad</strong></p>
  <video controls preload="metadata" width="50%" style="max-width:480px; border-radius:8px;" src="https://huggingface.co/sandpies/ComfyUI-Hand-Tie-Clips/resolve/main/docs/img/editorial-ad-20s.mp4">
    <source src="https://huggingface.co/sandpies/ComfyUI-Hand-Tie-Clips/resolve/main/docs/img/editorial-ad-20s.mp4" type="video/mp4">
    <source src="https://media.githubusercontent.com/media/sandpies/ComfyUI-Hand-Tie-Clips/main/docs/img/editorial-ad-20s.mp4" type="video/mp4">
  </video>
</div>
<div align="center">
  <p><strong>Sand Tie: 65 s walking selfie, one take, upsampled</strong></p>
  <video controls preload="metadata" width="30%" style="max-width:300px; border-radius:8px;" src="https://huggingface.co/sandpies/ComfyUI-Hand-Tie-Clips/resolve/main/docs/img/sand-tie-walking-selfie-65s.mp4">
    <source src="https://huggingface.co/sandpies/ComfyUI-Hand-Tie-Clips/resolve/main/docs/img/sand-tie-walking-selfie-65s.mp4" type="video/mp4">
    <source src="https://media.githubusercontent.com/media/sandpies/ComfyUI-Hand-Tie-Clips/main/docs/img/sand-tie-walking-selfie-65s.mp4" type="video/mp4">
  </video>
</div>

---

## Quick Start

```bash
cd ComfyUI/custom_nodes
git clone https://github.com/sandpies/ComfyUI-Hand-Tie-Clips.git
```

1. **Restart ComfyUI** and hard-refresh the browser (`Ctrl+Shift+R`). The chain needs no pip packages; a few optional features do ([see below](#what-each-feature-needs)).
2. Drag **`workflows/HandTieClips_Starter.json`** onto ComfyUI and point the loaders at your MiniMax H3 ref2va checkpoint, text encoder and VAEs.
3. **REFS**: drop a character photo on row 1 and tag it, e.g. `@maya`.
4. **SCRIPT**: write one beat per shot card, then **Queue**.

Missing a file? The **⤓ Downloads** tab (or `python htc_fetch.py`) shows what you have and fetches the rest into the right folder.

---

## The Control Room

| Tab | What it does |
|---|---|
| **🎬 Script** | **`Simple`** (`chains = 1`): paste a standard 6-field H3 `ref2va` / `t2va` prompt (passed through untouched) or plain prose. **`Shots`**: one card per hop (5–15 s) with camera, framing, pace and join. |
| **🖼️ Refs** | Up to 9 stills on the node, no `Load Image` chains: `@tags`, subject numbers, per-photo megapixel caps (plus an optional `qwen` size for the text encoder), per-hop schedules, per-character voices. |
| **🎞️ Timeline** | Scrub every hop, inspect the join frames, **lock** keepers, or `⏵` re-roll one shot while the rest load from the lossless cache. **Fix a part** redraws just one stretch of a finished hop from a line of text: the whole frame, a box you draw in the player, or only the sound (needs `cache_hops` on). |
| **🎵 Media** | Start frame, up to 3 reference videos and 3 voice clips, a ducked music bed, or a **Master Audio File** that locks lip sync across the film. |
| **✦ Assistant** | Say what you want in plain words: write a film, change a shot, fix a moment, "8 steps", or just ask how something works. It knows HTC and sees your film; every change comes as a card you apply, with **Undo**. [More below](#the-assistant). |
| **🎭 Swap** | One-hop character or head swap driven by a reference video's motion and audio (`replace_person`, `head_swap`, `face_only`, `keep_person`), wardrobe override, Swap LoRAs loaded for you. |
| **↦ Extend** | Drop a clip and the chain continues it from its last frames and sound; output = source + new hops. |
| **📄 Standard** | SandTie Scribe: clean-room single-generation prompt rig (`Ref2VA`, `T2VA`, `I2VA`/`FL2VA`/`L2VA`, Start-Frame Prep), 19 dials, Reference Bible, Eye Scan, time-tied beats, video → beats. Also the standalone **SandTie PromptRig (H3)** node. |
| **✦ Editorial** | 1–3 photos → a 15 or 20 s beat-cut ad with giant type (`3:4`, `9:16`, `16:9`, 1–3 hops): 8 palettes or your own, 3–12 cuts from 50 layouts, beat, tone and sung language; the LLM writes the words (`⚡ Auto-Cook`) or a built-in deck needs no GPU (`♻ Instant Deck`). 12 spot presets, 8 one-click Supercombos. |
| **⤓ Downloads** | Every file each feature needs, what you have marked; one click fetches the rest (resumable, sha256-checked). |

---

![Shot cards beside the Timeline](https://media.githubusercontent.com/media/sandpies/ComfyUI-Hand-Tie-Clips/main/docs/img/v5-script.png)

The tabs sit in five workspaces (Story & Script, Cast & Refs, Stage & Fix, Run & Audio, Lab & Assets), with four themes in the header.

---

## The Assistant

The **Assistant** tab (called Write before 5.0) talks to an AI writer of your choice, picked under **Setup**:

- **On your computer:** LM Studio, llama.cpp, Ollama, KoboldCpp, vLLM, or nInfer / basalt, which HTC can start for you.
- **Online:** paste an API key. It stays in `htc_secrets.json` on your computer and is never saved in a workflow or a video.

**One graphics card is enough.** A writer on your computer sleeps while a film renders and wakes when you need it. A message sent during a render is answered when the render is done. Quick commands ("8 steps", "render", "open timeline") work at any moment, without a writer. **Free GPU** puts it to sleep at once.

**Two writers:** the Scribe can use its own small, fast writer while the Assistant uses a big one. They take turns on the card. Your own basalt server is never closed; HTC remembers how you start it, and starts it the same way when you open the Assistant.

**Your own AI agent** (Claude Code, Codex, Gemini CLI, OpenCode or any MCP program on the same computer) can join: **Setup > Connect another AI agent**. It sees your film and gets the same HTC knowledge. What it proposes appears as cards; it cannot change anything or start a render by itself.

---

## Joining Shots (`pin_mech`)

| Mode | Use it for | How it works |
|---|---|---|
| **`motion_context`** *(default)* | Relays of ~5–6 hops on turbo (~7–8 non-turbo with Refine), plus `restart` cuts between scenes | The previous hop's sampler AV latent carries into the next with in-latent head inpainting and distribution locking; resets cleanly on `restart`. Built in; design credit to [NikoDemon80's ComfyUI-H3-Motion-Context](https://github.com/NikoDemon80/ComfyUI-H3-Motion-Context). |
| **`sand_tie`** | One continuous take: a whole song as one walking shot, a scene that moves through places, selfie vlogs | Each take (hops up to the next `anchor: restart`) renders as **one video**: hops are overlapping windows, the take is finished together, so there is no join. Retake one hop and only its window is re-drawn. `tone_lock` stops long takes brightening; `master_audio_file` keeps lip sync for a whole song. Write every hop with the same camera sentence and actions on an `At mm:ss-mm:ss,` timeline (the Assistant does it for you). **Needs** H3 context windows ([Comfy-Org/ComfyUI#17425](https://github.com/Comfy-Org/ComfyUI/pull/17425)) and `overlap` 0.9 s; the node checks first. |
| ~~`hand_tie`~~ *(retired 2026-12-03)* | — | Saved graphs still load and render as `auto` (the log says so). |

**What the text encoder sees.** Core gives Qwen3-VL the same small copy of a reference the video model gets, so a character sheet arrives as a thumbnail. HTC shows Qwen its own view by retention: sheets and garments from the original file at ~1 MP (or the render size, if larger), props small, the rest as Core sends it. Override per picture with the `qwen` box on its REFS row (0.3–8 MP). Log: `@tag: Qwen sees the original at WxH`.

---

## Finishing (`⚙ Run`)

**Single clips.** `Simple` mode gives one generation the REFS rail, the upscale 2nd pass and upsample. Run the first pass at **6–8 steps** so the audio resolves (unless you use a 4-step turbo LoRA); the **upscale 2nd pass** needs only **2–3 steps**. Its LoRA slots are yours to fill.

**Refine (`hop_refine: full`).** A gentle low-sigma detail pass per hop (wire a stock 30-step DiT to `refine_model` while the main wire runs turbo). It holds `motion_context` chains to ~5–6 hops on turbo and ~7–8 non-turbo before texture visibly changes: plan a `restart` cut every 4–5 hops, or use `sand_tie`.

**Upsample (`upsample: on`).** After the last hop the film is sized up to `upsample_megapixels` (default 2.0) in overlapping latent chunks (102 frames, 17 shared) and re-drawn, tiles sized to your GPU, sparse attention on.

| Method | What it does |
|---|---|
| **`regen2k`** *(default)* | Re-draws detail with an Open-H3-Regenerate-2K LoRA: 3 Euler steps from sigma 0.6 (0.8 = original recipe, sharper, more face drift), strength `upsample_denoise` 0.8, each hop's own prompt, seed 42. |
| **`ic`** | In-context: keeps each piece's frames and soundtrack in view, so faces, lettering and mouths stay the film's own. Slower; needs the plain unpruned `minimax_h3_ref2va_*` DiT with no LoRAs (on `upsample_dit` or the MODEL wire), and loads no text encoder. The run stops up front and names the fix if the model can't do it. |

`upsample steps`: `3 (recipe)` or `2 (faster)`. `face_pass` (`auto`/`on`/`off`) switches the small-face pass from the same row. The optional **HTC Upsample Settings** node exposes every number.

**De-Rope (`derope: on`).** For films without upsample: after the film is built, smeared ("roped") fast-motion bursts are found and redrawn sharp, each with its own hop's prompt, references and seed, never across a join; the sound is untouched. Also a standalone node, **HTC De-Roper**, for any H3 sampler. Toggling upsample on a cached chain skips the hops. KJNodes older than 2026-09-06 drops sparse attention to dense (the log says so).

<details>
<summary>Upsample files</summary>

1. **Latent upscaler** → `models/latent_upscale_models/`: [`minimax_h3_latent_upscaler_3d_conv_v1_bf16`](https://huggingface.co/LBH-123-AI/Minimax_h3_latent_Upscaler/blob/main/minimax_h3_latent_upscaler_3d_conv_v1/minimax_h3_latent_upscaler_3d_conv_v1_bf16.safetensors) (old names still load), or the 2D [`minimax_h3_latent_upscaler_2d_conv_v1_bf16`](https://huggingface.co/LBH-123-AI/Minimax_h3_latent_Upscaler/blob/main/minimax_h3_latent_upscaler_2d_conv_v1/minimax_h3_latent_upscaler_2d_conv_v1_bf16.safetensors) (182M vs 345M params) with `upsample_sharpness` 1 (faithful) – 6 (sharpest).
2. **`regen2k` LoRA** → `models/loras/`: [`open_h3_regenerate_2k_r256pp_bf16`](https://huggingface.co/sandpies/ComfyUI-H3-Video-Upsampler/blob/main/lora/open_h3_regenerate_2k_r256pp_bf16.safetensors) (3.77 GB, rank-256 of NVlabs' [Open-H3-Regenerate-2K](https://huggingface.co/Efficient-Large-Model/Open-H3-Regenerate-2K)).
3. **`ic` only** → `models/loras/`: [`minimax_h3_open_regenerate_2k_ic_lora_avg_rank_21_bf16`](https://huggingface.co/Kijai/MiniMax-H3-experimental/blob/main/loras/minimax_h3_open_regenerate_2k_ic_lora_avg_rank_21_bf16.safetensors) + [`minimax_h3_hyperflow_8step_v1.0`](https://huggingface.co/videorebirth/hyperflow/blob/main/minimax_h3_hyperflow_8step_v1.0.safetensors) (+ [`minimax_h3_lms_v1.0_r64`](https://huggingface.co/Alissonerdx/Minimax-H3-ComfyUI/blob/main/loras/minimax_h3_lms_v1.0_r64.safetensors) if you have it), on the DiT [`minimax_h3_ref2va_int8_convrot`](https://huggingface.co/Comfy-Org/MiniMax-H3/blob/main/diffusion_models/minimax_h3_ref2va_int8_convrot.safetensors).
4. **`upsample_dit`** *(optional)*: a separate model for the re-draw; unwired, the MODEL wire is used with hop LoRAs stripped.

The old h3upscale x2 LoRA is retired (`upsample_lora` is ignored).

</details>

*Upscale any existing video: **H3 Video Upsampler (file to file)** (`workflows/HandTieClips_Upsample_Video_File.json`, flat RAM at any length), **H3 Video Upsampler (finished clip)** (`workflows/HandTieClips_Upsample_Video.json`), or the standalone [ComfyUI-H3-Video-Upsampler](https://github.com/sandpies/ComfyUI-H3-Video-Upsampler).*

---

## What each feature needs

The Starter note lists what a plain chain loads; everything else is optional. Every file, link and folder: **[docs/MODELS.md](docs/MODELS.md)**.

| Feature | Needs |
|---|---|
| **Upsample** | Latent upscaler + Regen2K LoRA; `ic` adds the IC + HyperFlow LoRAs on the plain ref2va DiT |
| **Assistant, Standard, Studio lyrics** | A local LLM (LM Studio, llama.cpp, Ollama, KoboldCpp, vLLM, nInfer, basalt…) with **16k+ context**, or an API key for an online one; a **vision** model for Eye Scan and start-image reading |
| **Swap** | Viggle Remake `swap` + `edit` LoRAs; Track People / Paint Shot Pins add SAM 3.1 `sam3.1_multiplex_fp16` (`checkpoints`) |
| **RefMod Sheet → Single Shot, Studio images** | One Image Forge engine: Qwen-Image 2.1 (+ Viggle Turbo LoRA), MOSS-Image, MiniMax-H3-Image or P-H3-Image (the tab shows which it finds) |
| **RefMod cut-outs** | SAM in `models/sams` (+ `segment_anything`), or `pip install rembg` |
| **RefMod Shots → Sheet, beat editor, steering dials** | Nothing (eleven dial files ship in `dials/`; your own build with `clip` wired) |
| **Studio song generation** | YuE2 nodes + `yue2_3b_int8_convrot` (`checkpoints`); SheetSage2 for song → sheet |
| **Lip sync `auto:vocals`, song Listen, `dialogue_lock` drafts** | HDemucs and/or Whisper, via Downloads or `python htc_fetch.py audio` |
| **`face_pass`** | YuNet (232 KB, downloads itself) + `opencv-python` |

<details>
<summary>Companion packs & checkpoints</summary>

| Component | Where |
|---|---|
| **Previews / older graphs** | Sparse attention, AdaLN fix and LoRA loading are built in since 4.0. [ComfyUI-KJNodes](https://github.com/kijai/ComfyUI-KJNodes) for `taeh3` previews; [ComfyUI-PlagueKind-Nodes](https://github.com/PlagueKind/ComfyUI-PlagueKind-Nodes) still works |
| **Ref2VA checkpoints (CleanTie / HandTie / SilkTie)** | [sandpies/cleantie-v2Sing-hybrid](https://huggingface.co/sandpies/cleantie-v2Sing-hybrid): 8-step baked, V2 series in `v2/` (`int8_minmaxxed` 21.4 GiB, `w6_g16_hq` 19.3 GiB for 24 GB GPUs, `w4w6_compact` 14.3 GiB for 16 GB) + PureTurbo LoRA |
| **Upscaler LoRA & standalone pack** | [HF](https://huggingface.co/sandpies/ComfyUI-H3-Video-Upsampler) · [GitHub](https://github.com/sandpies/ComfyUI-H3-Video-Upsampler) |
| **Latent upscaler weights** | [LBH-123-AI/Minimax_h3_latent_Upscaler](https://huggingface.co/LBH-123-AI/Minimax_h3_latent_Upscaler) |

</details>

---

## Prompting in 5 rules

H3 samples at **CFG 1.0 with no negative prompt**: every word you write is *added*.

| ❌ Don't write | ✅ Write instead |
|---|---|
| *"She stops talking."* (names talking, so she keeps talking) | *"She smiles with her lips closed. The low hum of the refrigerator."* |
| *"No music, silent room."* (silence invites invented speech) | A specific room tone: *"Soft rain on the windowpane, distant traffic hum."* |
| Her hair, face and clothes again on shots 2, 3, 4 | Only the **new action**; the rail and join carry her look |
| Shot 2 ending mid-sentence when shot 3 should be quiet | Finish the action at the **end of shot 2** so shot 3 inherits the settled state |
| The last shot's `tail` on `ongoing` | `settle` or `hold`, so the film lands |

Full guide: **[PROMPTING.md](PROMPTING.md)**.

---

<details>
<summary>Included nodes (category "Hand Tie Clips")</summary>

- **H3 Ref2VA Chain (`HandTieClips`)**: the studio node (`images`, `audio`, `info`, `contact_sheet`).
- **H3 Chain Preview (`HTCChainPreview`)**: live progress, seam side-by-side, end-of-run A/V drift monitor.
- **H3 Video Upsampler (`HTCVideoUpsampler`)**: upscale any finished clip with the chain's recipe.
- **H3 Video Upsampler (file to file) (`HTCVideoUpsamplerToFile`)**: Load Video straight to MP4 a chunk at a time, flat RAM at any length.
- **HTC Video Frames (lean) (`HTCVideoFrames`)**: Get Video Components at half the peak RAM; trim, 24 fps re-time and resize while decoding.
- **HTC Load Video (path) (`HTCLoadVideoPath`)**: load from a file path, no upload or 100 MB limit; reports resolution, fps, length, codec, audio.
- **H3 Tiled Upsampler (`HTCTiledUpsampler`)**: latent-input tiled upsampler for custom graphs.
- **HTC Upsample Settings (`HTCUpsampleSettings`)**: every upsample number on the chain's `upsample_settings` socket.
- **HTC Save Video (long-form) (`HTCSaveVideo`)**: streams frames, per-pair GPU frame generation, NVENC constant quality, a keyframe on every cut.
- **H3 RefMod Builder (`HTCRefModBuilder`)**: reusable visual/voice reference modules for the REFS rail.
- **H3 Token LoRA (HTC) (`HTCTokenLoRA`)**: one strength per token kind (video, reference pictures, prompt, soundtrack), slots A/B/C + **Add LoRA**, per-slot block range. Audio 0 keeps voices on the plain model; all 1 = a normal loader. Works with chunked feed-forward and sparse attention.
- **H3 Cache (`HTCH3Cache`)**: residual step cache ([silveroxides](https://github.com/silveroxides) / [PlagueKind](https://github.com/PlagueKind)).
- **SandTie PromptRig (H3) (`SandTiePromptRig`)**: standalone prompt rig (`Ref2VA`, `T2VA`, `I2VA`/`FL2VA`/`L2VA`, Start-Frame Prep, 0-VRAM `CPU Tie`); outputs `prompt`, or `positive` + `latent` in Direct H3 Conditioning mode.
- **HTC Sparse Attention (`HTCSparseAttention`)**: sparse / low-VRAM attention on Comfy Kitchen kernels; presets `turbo_sla_*`, `native_sol_*`, `*_spark_balanced`, `dense_low_vram` (the rest behind Show Advanced).
- **HTC Patch (`HTCPatch`)**: redraw part of a finished H3 video from one line of text: wire Load Video, set `start_s` / `end_s`, write `change`. Best for small changes; the rest of the clip is held and pasted back.
- **HTC Steering Dials (`HTCSteeringDials`) / Make Steering Dial (`HTCMakeSteeringDial`)**: push motion, expression, energy and look (lineart, sakuga, camera, impact, colour, texture) in prompt space; eleven dials ship in `dials/`, your own from `A ||| B` pairs go in `models/loras/dials/`. `dial_steps` early 50% keeps detail and sound clean; `audio_protect` keeps the generated sound off the dials entirely (about 2x sampling time); `[dials: ...]` in a beat sets one hop.
- **HTC De-Roper (`HTCDeRoper`)**: finds smeared fast-motion bursts in a sampled clip and redraws only them, sharp; untouched frames and sound pass through. Also `derope` on the chain node.
- **HTC AdaLN LoRA Fix (`HTCAdaLNFix`)**: ports dense LoRAs' AdaLN keys onto pruned H3 checkpoints for other loaders (adapted from [PlagueKind](https://github.com/PlagueKind)'s MIT fix).

</details>

## Credits

- **[NikoDemon80](https://github.com/NikoDemon80/ComfyUI-H3-Motion-Context)**: latent-slice + end-aligned audio design behind `motion_context`.
- **LD Studio (`H3Studio-LD`)**: inspired SandTie's modular CFG=1 multi-dial prompting, vocal registers and positive-only discipline.
- **wangweihong ([`comfyui-cinematic-gallery`](https://github.com/wangweihong/comfyui-cinematic-gallery))**: H3-verified camera trajectories, lens/film looks and styles.
- **loopforge0 ([`minimaxh3-shots-skills`](https://github.com/loopforge0/minimaxh3-shots-skills))**: H3 12-primitive camera grammar, Open-End Range Law, background-plate amplitude scaling, zero-hardware phrasing, audio semicolon findings.

Full notices: **[THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)**.
