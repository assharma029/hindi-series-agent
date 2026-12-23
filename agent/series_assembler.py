"""Turn an episode (scenes with Hindi lines + image prompts) into a 9:16 motion-comic MP4.

Per scene: voice lines (edge-tts Hindi voices, one per character) → one illustrated image → slow Ken Burns
pan/zoom for the scene's duration → English caption. Scenes are concatenated; optional background music
(assets/music.mp3 if present, ducked under the voices); title card at the start.
"""
from __future__ import annotations

import asyncio
from pathlib import Path

from . import image_gen, motion, motion_kaggle
from .utils import get_logger, probe_duration, probe_video_duration, run_ffmpeg

log = get_logger("series.media")
W, H, FPS = 1080, 1920, 30

# emotion → (rate delta %, pitch delta Hz, volume delta %) applied on top of the character's base voice settings
EMOTION = {  # (rate %, pitch Hz, volume %) deltas on top of the character's base voice
    "neutral": (4, 0, 0), "excited": (20, 16, 12), "happy": (12, 10, 6), "sad": (-12, -12, -8), "worried": (-2, 6, -4),
    "angry": (14, -8, 14), "surprised": (18, 20, 10), "whisper": (-10, -6, -35), "shout": (14, 8, 25), "laugh": (12, 14, 8),
    "nervous": (6, 8, -4), "warm": (2, 2, 0), "curious": (10, 12, 2), "focused": (0, -2, 0), "cheeky": (12, 10, 4),
    "proud": (6, 4, 8), "confused": (4, 10, -2), "scared": (16, 14, 0), "tired": (-14, -10, -10), "calm": (-4, -2, -2),
}
SHOT_HINT = {
    "wide": "wide shot, every character shown full body head to toe, small in frame, lots of environment, all facing the viewer, faces clearly visible, centred",
    "medium": "medium-wide shot, characters visible from head to knees with margin above their heads, all facing the viewer, faces clearly visible, centred",
    "closeup": "medium shot, character visible from head to waist with margin above the head, facing the viewer, face clearly visible, centred",  # no true close-ups: heads get cropped
}
NO_BACKS = "nobody seen from behind, no back of head, no cropped heads"


def _delta(base: str, delta: int, unit: str) -> str:
    """'+8%' + 14 → '+22%' ; '-8Hz' + 12 → '+4Hz'"""
    try:
        v = int(str(base).replace(unit, "").replace("+", "") or 0)
    except ValueError:
        v = 0
    v += delta
    return f"{'+' if v >= 0 else ''}{v}{unit}"


async def _tts(text: str, voice: str, rate: str, pitch: str, out: Path, volume: str = "+0%") -> None:
    import edge_tts
    comm = edge_tts.Communicate(text, voice, rate=rate or "+0%", pitch=pitch or "+0Hz", volume=volume or "+0%")
    await comm.save(str(out))
    if out.stat().st_size < 1000:
        raise RuntimeError("empty audio")


# Edge TTS sometimes closes the socket before sending audio (close code 1006): rate limiting / flaky
# network. Plan: back off and retry → swap to the other Hindi voice → drop pitch/volume tweaks → plain.
ALT_VOICE = {"hi-IN-MadhurNeural": "hi-IN-SwaraNeural", "hi-IN-SwaraNeural": "hi-IN-MadhurNeural"}


def _trim_silence(p: Path) -> Path:
    """Cut the leading/trailing silence edge-tts adds to every clip (≈0.7 s) → snappy dialogue. Keeps a 60 ms breath."""
    out = p.with_name(p.stem + "_t.wav")
    try:
        run_ffmpeg(["-i", p.name, "-af",
                    "silenceremove=start_periods=1:start_threshold=-40dB:start_silence=0.04,"
                    "areverse,silenceremove=start_periods=1:start_threshold=-40dB:start_silence=0.04,areverse",
                    "-ar", "24000", "-ac", "1", out.name], cwd=p.parent)
        if out.exists() and out.stat().st_size > 1000 and probe_duration(out) > 0.2:
            return out
    except Exception as e:  # noqa: BLE001
        log.warning("silence trim failed for %s: %s", p.name, str(e)[:80])
    return p


def _tts_robust(text: str, voice: str, rate: str, pitch: str, out: Path, vol: str, where: str) -> None:
    import time
    alt = ALT_VOICE.get(voice, voice)
    plan = [
        (voice, rate, pitch, vol), (voice, rate, pitch, vol), (voice, rate, pitch, vol),  # same settings, backoff
        (alt, rate, pitch, vol),                                                           # other voice
        (voice, rate, "+0Hz", "+0%"),                                                      # no pitch/volume
        (alt, rate, "+0Hz", "+0%"),
        (voice, "+0%", "+0Hz", "+0%"),                                                     # completely plain
        (alt, "+0%", "+0Hz", "+0%"),
    ]
    last: Exception | None = None
    for n, (v, r, pt, vl) in enumerate(plan):
        try:
            asyncio.run(_tts(text, v, r, pt, out, vl))
            if n >= 3:
                log.warning("TTS ok for %s using fallback #%d (%s %s %s)", where, n, v, r, pt)
            return
        except Exception as e:  # noqa: BLE001
            last = e
            wait = min(5 * (n + 1), 30)
            log.warning("TTS retry %d for %s: %s — waiting %ds", n + 1, where, str(e)[:90], wait)
            time.sleep(wait)
    raise RuntimeError(f"TTS failed for {where} after {len(plan)} attempts: {last}")


def _ass(captions: list[tuple[float, float, str]], title: str, title_secs: float, dest: Path, size: int) -> Path:
    def t(x: float) -> str:
        h, rem = divmod(max(x, 0), 3600); m, s = divmod(rem, 60)
        return f"{int(h)}:{int(m):02d}:{s:05.2f}"
    head = f"""[Script Info]
ScriptType: v4.00+
PlayResX: {W}
PlayResY: {H}
WrapStyle: 0

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Cap,DejaVu Sans,{size},&H00FFFFFF,&H00FFFFFF,&H00000000,&H90000000,1,0,0,0,100,100,0,0,3,3,0,2,70,70,260,1
Style: Title,DejaVu Sans,{int(size * 1.5)},&H00FFFFFF,&H00FFFFFF,&H00000000,&HA0000000,1,0,0,0,100,100,0,0,3,4,0,5,80,80,0,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    ev = [f"Dialogue: 0,{t(0)},{t(title_secs)},Title,,0,0,0,,{title}"]
    ev += [f"Dialogue: 0,{t(a)},{t(b)},Cap,,0,0,0,,{c.replace('{', '(').replace('}', ')')}" for a, b, c in captions if c]
    dest.write_text(head + "\n".join(ev) + "\n", encoding="utf-8")
    return dest


def assemble_episode(ep: dict, bible: dict, scfg: dict, workdir: Path, out_path: Path) -> dict:
    workdir.mkdir(parents=True, exist_ok=True)
    chars = bible["characters"]
    style = bible["art_style"].strip()
    title_secs = scfg.get("title_card_seconds", 2.5)

    # ---- 1. voices per scene (lines concatenated with short pauses) ----------------------------------
    scene_audio: list[Path] = []
    durations: list[float] = []
    for i, sc in enumerate(ep["scenes"]):
        parts = []
        for j, line in enumerate(sc["lines"]):
            c = chars.get(line["speaker"]) or chars["narrator"]
            dr, dp, dv = EMOTION.get(line.get("emotion", "neutral"), EMOTION["neutral"])
            rate, pitch, vol = _delta(c.get("rate", "+0%"), dr, "%"), _delta(c.get("pitch", "+0Hz"), dp, "Hz"), _delta("+0%", dv, "%")
            text = line["text"].replace("...", "…")  # ellipsis = natural pause in edge-tts
            p = workdir / f"s{i:02d}_l{j:02d}.mp3"
            _tts_robust(text, c["voice"], rate, pitch, p, vol, f"scene {i} line {j}")
            parts.append(_trim_silence(p))
        lst = workdir / f"s{i:02d}_list.txt"
        gap = float(scfg.get("line_gap_seconds", 0.18))  # edge-tts pads ~0.7 s of silence per clip; we trim it and add our own short beat
        sil = workdir / "sil.wav"
        if not sil.exists():
            run_ffmpeg(["-f", "lavfi", "-i", "anullsrc=r=24000:cl=mono", "-t", f"{gap:.2f}", str(sil)])
        lst.write_text("".join(f"file '{p.name}'\nfile 'sil.wav'\n" for p in parts), encoding="utf-8")
        sa = workdir / f"s{i:02d}.m4a"
        run_ffmpeg(["-f", "concat", "-safe", "0", "-i", lst.name, "-ar", "48000", "-ac", "2", "-c:a", "aac", "-b:a", "128k", sa.name], cwd=workdir)
        d = probe_duration(sa) + float(scfg.get("scene_tail_seconds", 0.25))  # short tail so the picture lingers
        scene_audio.append(sa); durations.append(d)
    log.info("Voices done: %d scenes, %.0fs", len(durations), sum(durations))

    # ---- 2. images ------------------------------------------------------------------------------------
    char_sheet = "; ".join(f"{v['name']} ({v['look']})" for k, v in chars.items() if v.get("look"))
    providers = []
    for i, sc in enumerate(ep["scenes"]):
        # Style goes FIRST and is repeated at the end: FLUX follows the opening words most strongly.
        prompt = (f"{style}. {SHOT_HINT.get(sc.get('shot', 'medium'), SHOT_HINT['medium'])}. "
                  f"Cartoon illustration of: {sc['image_prompt']}. Character designs: {char_sheet}. "
                  f"Rendered as {style.split(',')[0]}, cel-shaded 2D animation still, NOT a photograph, no realism, "
                  f"{NO_BACKS}, no cut-off bodies.")
        img = workdir / f"img{i:02d}.jpg"
        _, prov = image_gen.generate(prompt, img, scfg, W, H, seed=ep["n"] * 100 + i)
        providers.append(prov)
        log.info("Image %d/%d via %s", i + 1, len(ep["scenes"]), prov)
    n_cards = providers.count("card")
    if n_cards > int(scfg.get("max_card_scenes", 2)):
        raise RuntimeError(f"{n_cards}/{len(providers)} scenes have no real image (placeholder cards) — not publishing. "
                           f"Check CF_ACCOUNT_ID / CF_API_TOKEN (Cloudflare) in your secrets.")

    # ---- 3. per-scene video: real motion (HF image-to-video) for selected scenes, Ken Burns for the rest -----
    mcfg = scfg.get("motion", {}) or {}
    n_anim = int(mcfg.get("scenes_per_episode", 0)) if mcfg.get("enabled") else 0
    idxs = list(range(len(durations)))
    if n_anim >= len(idxs):
        anim_set = set(idxs)
    elif n_anim <= 0:
        anim_set = set()
    else:
        step = (len(idxs) - 1) / max(n_anim - 1, 1)
        anim_set = {round(i * step) for i in range(n_anim)}
    seg_files = []
    animated = 0
    cands = [i for i in idxs if i in anim_set and providers[i] != "card"]
    mprov = [str(x).lower() for x in (mcfg.get("providers") or ["kaggle", "huggingface"])]
    raw_clips: dict[int, Path] = {}
    if cands and "kaggle" in mprov and motion_kaggle.available():
        jobs = [{"idx": i, "image": workdir / f"img{i:02d}.jpg", "seconds": min(durations[i], float(mcfg.get("clip_seconds", 3))),
                 "prompt": motion.MOTION_PROMPT.format(ep["scenes"][i].get("caption_en", ""))} for i in cands]
        raw_clips = motion_kaggle.animate_batch(jobs, workdir, mcfg)
    for i, (sa, d) in enumerate(zip(scene_audio, durations)):
        frames = int(d * FPS)
        seg = workdir / f"seg{i:02d}.mp4"
        clip = None
        if i in cands:
            raw = raw_clips.get(i)
            if raw is None and "huggingface" in mprov:
                raw = motion.animate(workdir / f"img{i:02d}.jpg", ep["scenes"][i].get("caption_en", ""), min(d, 6), workdir / f"raw{i:02d}.mp4", mcfg)
            if raw:
                try:
                    clip = motion.fit_to_duration_speed(raw, d, W, H, FPS, workdir / f"mot{i:02d}.mp4", float(mcfg.get("speed", 1.4)))
                    animated += 1
                except Exception as e:  # noqa: BLE001
                    log.warning("fit_to_duration failed: %s", str(e)[:120])
                    clip = None
        if clip:
            run_ffmpeg(["-i", clip.name, "-i", sa.name, "-t", f"{d:.3f}", "-c:v", "copy", "-ar", "48000", "-ac", "2", "-c:a", "aac",
                        "-b:a", "128k", seg.name], cwd=workdir)
            vd = probe_video_duration(seg)
            if abs(vd - d) <= 0.6:
                seg_files.append(seg)
                continue
            # the animated segment came out the wrong length (seen on CI ffmpeg) — use a camera move instead
            log.warning("scene %d: animated segment is %.1fs but should be %.1fs — falling back to camera move", i, vd, d)
            animated -= 1
        zoom_in = i % 2 == 0
        zmax = 1.10
        step = (zmax - 1.0) / max(frames, 1)
        z = f"min(zoom+{step:.6f},{zmax})" if zoom_in else f"if(eq(on,1),{zmax},max(zoom-{step:.6f},1.0))"
        x = f"(iw-iw/zoom)*(0.25+0.5*on/{frames})" if i % 4 < 2 else f"(iw-iw/zoom)*(0.75-0.5*on/{frames})"
        vf = (f"scale={W * 2}:{H * 2}:force_original_aspect_ratio=increase,crop={W * 2}:{H * 2},"
              f"zoompan=z='{z}':x='{x}':y='ih/2-(ih/zoom/2)':d={frames}:s={W}x{H}:fps={FPS},format=yuv420p")
        run_ffmpeg(["-loop", "1", "-i", f"img{i:02d}.jpg", "-i", sa.name, "-vf", vf, "-t", f"{d:.3f}",
                    "-c:v", "libx264", "-preset", "veryfast", "-crf", "23", "-ar", "48000", "-ac", "2", "-c:a", "aac", "-b:a", "128k", "-shortest", seg.name], cwd=workdir)
        seg_files.append(seg)
    if n_anim:
        log.info("Motion: %d/%d scenes animated (%d via Kaggle)", animated, len(cands), len(raw_clips))

    # ---- 4. title card + concat ----------------------------------------------------------------------
    title_clip = workdir / "title.mp4"
    run_ffmpeg(["-loop", "1", "-i", "img00.jpg", "-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo", "-t", f"{title_secs}",
                "-vf", f"scale={W}:{H}:force_original_aspect_ratio=increase,crop={W}:{H},boxblur=8:2,eq=brightness=-0.15,format=yuv420p",
                "-c:v", "libx264", "-preset", "veryfast", "-crf", "23", "-ar", "48000", "-ac", "2", "-c:a", "aac", "-b:a", "128k", "-shortest", title_clip.name], cwd=workdir)
    clips = [title_clip] + seg_files
    clip_durs = [title_secs] + durations
    fade = scfg.get("crossfade_seconds", 0.5)
    joined = workdir / "joined.mp4"
    # chain xfade/acrossfade: each transition shortens the total by `fade`
    inputs = [a for c in clips for a in ("-i", c.name)]
    # normalise every input so xfade/acrossfade accept them
    vf = "".join(f"[{i}:v]fps={FPS},settb=AVTB,format=yuv420p[n{i}];" for i in range(len(clips)))
    af = "".join(f"[{i}:a]aformat=sample_rates=48000:channel_layouts=stereo,asettb=AVTB[m{i}];" for i in range(len(clips)))
    off = 0.0
    for i in range(1, len(clips)):
        off += clip_durs[i - 1] - fade
        vin = "[n0]" if i == 1 else f"[v{i - 1}]"
        ain = "[m0]" if i == 1 else f"[a{i - 1}]"
        vf += f"{vin}[n{i}]xfade=transition=fade:duration={fade}:offset={off:.3f}[v{i}];"
        af += f"{ain}[m{i}]acrossfade=d={fade}[a{i}];"
    last = len(clips) - 1
    run_ffmpeg(inputs + ["-filter_complex", vf + af, "-map", f"[v{last}]", "-map", f"[a{last}]",
                         "-c:v", "libx264", "-preset", "veryfast", "-crf", "23", "-ar", "48000", "-ac", "2", "-c:a", "aac", "-b:a", "128k", joined.name], cwd=workdir)
    expected = sum(clip_durs) - fade * (len(clips) - 1)
    jv, ja = probe_video_duration(joined), probe_duration(joined)
    if jv < expected - 1.0 or jv < ja - 1.0:
        # the xfade chain dropped frames somewhere (video ends early, voice continues) — rebuild with plain cuts
        log.warning("cross-fade join produced %.1fs of video for %.1fs expected (audio %.1fs); rejoining with plain cuts", jv, expected, ja)
        for c in clips:
            log.warning("  %s: video %.2fs / container %.2fs", c.name, probe_video_duration(c), probe_duration(c))
        n = len(clips)
        norm = "".join(f"[{i}:v]fps={FPS},settb=AVTB,setpts=PTS-STARTPTS,format=yuv420p[c{i}];"
                       f"[{i}:a]aformat=sample_rates=48000:channel_layouts=stereo,asetpts=PTS-STARTPTS[d{i}];" for i in range(n))
        pairs = "".join(f"[c{i}][d{i}]" for i in range(n))
        run_ffmpeg(inputs + ["-filter_complex", f"{norm}{pairs}concat=n={n}:v=1:a=1[v][a]", "-map", "[v]", "-map", "[a]",
                             "-c:v", "libx264", "-preset", "veryfast", "-crf", "23", "-ar", "48000", "-ac", "2", "-c:a", "aac", "-b:a", "128k",
                             joined.name], cwd=workdir)
        fade = 0.0
        jv, ja = probe_video_duration(joined), probe_duration(joined)
        if jv < ja - 1.5:
            raise RuntimeError(f"video track ({jv:.1f}s) still shorter than audio ({ja:.1f}s) — not publishing a frozen video")
    durations = [d - fade for d in durations]  # captions timeline after fades
    title_secs = title_secs - fade

    # ---- 5. captions + music --------------------------------------------------------------------------
    caps, t = [], title_secs
    for sc, d in zip(ep["scenes"], durations):
        caps.append((t + 0.1, t + d - 0.1, sc["caption_en"])); t += d
    title_txt = f"{bible['title']}\\NEpisode {ep['n']}: {ep['title_en']}"
    ass = _ass(caps, title_txt, title_secs, workdir / "caps.ass", scfg.get("caption_font_size", 54))

    music = Path(scfg.get("music_file", "assets/music.mp3"))
    out_path.parent.mkdir(parents=True, exist_ok=True)
    if music.exists():
        run_ffmpeg(["-i", joined.name, "-stream_loop", "-1", "-i", str(music.resolve()),
                    "-filter_complex", (f"[1:a]volume={scfg.get('music_volume', 0.18)},aformat=sample_rates=48000:channel_layouts=stereo[m];"
                                        f"[0:a]asplit=2[v1][v2];[m][v1]sidechaincompress=threshold=0.05:ratio=8:attack=50:release=600[duck];"
                                        f"[v2][duck]amix=inputs=2:duration=first:dropout_transition=2:normalize=0[a]"),
                    "-map", "0:v", "-map", "[a]", "-vf", f"subtitles={ass.name},format=yuv420p",
                    "-c:v", "libx264", "-profile:v", "high", "-level", "4.0", "-preset", "veryfast", "-crf", "24",
                    "-maxrate", "3500k", "-bufsize", "7000k", "-r", str(FPS), "-pix_fmt", "yuv420p",
                    "-c:a", "aac", "-b:a", "128k", "-ar", "48000", "-movflags", "+faststart", str(out_path.resolve())], cwd=workdir)
    else:
        run_ffmpeg(["-i", joined.name, "-vf", f"subtitles={ass.name},format=yuv420p", "-c:v", "libx264", "-profile:v", "high",
                    "-level", "4.0", "-preset", "veryfast", "-crf", "24", "-maxrate", "3500k", "-bufsize", "7000k", "-r", str(FPS),
                    "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "128k", "-ar", "48000", "-movflags", "+faststart",
                    str(out_path.resolve())], cwd=workdir)

    thumb = out_path.with_suffix(".jpg")
    run_ffmpeg(["-ss", f"{title_secs + 1}", "-i", str(out_path), "-frames:v", "1", "-q:v", "3", str(thumb)])
    total = probe_duration(out_path)
    log.info("Episode video ready: %s (%.0fs, %.1f MB, images via %s)", out_path.name, total,
             out_path.stat().st_size / 1e6, "/".join(sorted(set(providers))))
    return {"path": out_path, "thumbnail": thumb, "duration": total, "width": W, "height": H}
