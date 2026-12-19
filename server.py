"""AL MUSIC v3.1 - HeartMuLa uzak AI muzik koprusu + yerel sentezleyici + MP3/MP4 motoru."""
from __future__ import annotations

import asyncio
import math
import os
import re
import shutil
import struct
import subprocess
import tempfile
import time
import uuid
import wave
from pathlib import Path
from typing import Any, List, Optional

import requests
import uvicorn
from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

BASE_DIR = Path(__file__).resolve().parent
HTML_FILE = BASE_DIR / "index.html"
GENERATED_DIR = BASE_DIR / "generated"
GENERATED_DIR.mkdir(exist_ok=True)


def load_env_file(path: Path) -> None:
    """ayarlar.env dosyasındaki basit ANAHTAR=DEGER satırlarını okur."""
    if not path.exists():
        return
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if key and key not in os.environ:
            os.environ[key] = value


load_env_file(BASE_DIR / "ayarlar.env")

SPACE_ID = os.getenv("HEARTMULA_SPACE", "mrfakename/HeartMuLa").strip() or "mrfakename/HeartMuLa"
HF_TOKEN = os.getenv("HF_TOKEN", "").strip() or None
FALLBACK_TO_SYNTH = os.getenv("FALLBACK_TO_SYNTH", "1").strip() not in ("0", "false", "False", "hayir")

app = FastAPI(title="AL MUSIC v3.1 - HeartMuLa + MP3/MP4", version="3.1.0")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.mount("/generated", StaticFiles(directory=str(GENERATED_DIR)), name="generated")

_gradio_client: Any = None
_client_lock = asyncio.Lock()
_generation_lock = asyncio.Lock()

LANG_TAG_MAP = {
    "Türkçe": "Turkish vocal, Anatolian phrasing",
    "Kurmancî": "Kurdish Kurmanji vocal",
    "Soranî": "Kurdish Sorani vocal",
    "Zazakî": "Zaza vocal",
    "Korece": "Korean K-ballad/pop phrasing",
    "İngilizce": "English vocal",
    "Arapça": "Arabic maqam phrasing",
    "Almanca": "German vocal",
    "Fransızca": "French vocal",
    "İspanyolca": "Spanish vocal",
    "İtalyanca": "Italian vocal",
    "Rusça": "Russian vocal",
    "Japonca": "Japanese vocal",
    "Çince": "Mandarin vocal",
    "Farsça": "Persian vocal",
    "Enstrümantal": "instrumental only, no vocals",
    "Diğer": "multilingual expressive phrasing",
}

INSTRUMENT_TAG_MAP = {
    "Bağlama": "saz, baglama, plucked folk lute",
    "Divan sazı": "deep baglama, anatolian lute",
    "Ney": "ney flute, breathy woodwind",
    "Keman": "violin, expressive strings",
    "Çello": "cello, warm low strings",
    "Piyano": "acoustic grand piano",
    "Elektrik piyano": "rhodes electric piano",
    "Ud": "oud, fretless lute",
    "Kanun": "qanun, hammered zither",
    "Bateri": "acoustic drum kit, tight groove",
    "Synthesizer": "warm analog synth pad",
    "Bas gitar": "clean electric bass",
    "Akustik gitar": "fingerstyle acoustic guitar",
    "Elektrik gitar": "clean electric guitar",
}


def get_ffmpeg_exe() -> Optional[str]:
    """Sistemdeki veya imageio-ffmpeg içindeki ffmpeg yolunu döndürür."""
    system_ffmpeg = shutil.which("ffmpeg")
    if system_ffmpeg:
        return system_ffmpeg
    try:
        import imageio_ffmpeg

        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:
        return None


def get_heartmula_client() -> Any:
    """HeartMuLa Gradio istemcisini tek seferlik oluşturur ve önbellekte tutar."""
    global _gradio_client
    if _gradio_client is None:
        from gradio_client import Client

        kwargs: dict[str, Any] = {"verbose": False}
        if HF_TOKEN:
            kwargs["token"] = HF_TOKEN
        _gradio_client = Client(SPACE_ID, **kwargs)
    return _gradio_client


class MusicRequest(BaseModel):
    title: str = Field(default="İsimsiz şarkı", max_length=120)
    lyrics: str = Field(default="", max_length=12000)
    prompt: str = Field(default="", max_length=16000)
    language: str = Field(default="Türkçe", max_length=40)
    vocal: str = Field(default="instrumental", max_length=80)
    style: str = Field(default="Türkçe Pop", max_length=100)
    tempo: str = Field(default="Orta", max_length=60)
    mood: str = Field(default="Duyguya göre otomatik", max_length=120)
    duration: int = Field(default=0, ge=0, le=360)
    instruments: List[str] = Field(default_factory=list, max_length=60)
    instrumental: bool = True


def safe_slug(text: str) -> str:
    cleaned = re.sub(r"[^a-zA-Z0-9_-ğüşöçıİĞÜŞÖÇ ]", "", (text or "")).strip()
    cleaned = re.sub(r"\s+", "-", cleaned)
    return cleaned[:40] or "al-music"


def make_tags(req: MusicRequest) -> str:
    parts: list[str] = []
    if req.style:
        parts.append(req.style.strip())
    if req.tempo and req.tempo != "Otomatik / Tarza uygun":
        parts.append(req.tempo.strip())
    if req.mood and req.mood != "Duyguya göre otomatik":
        parts.append(req.mood.strip())

    for inst in req.instruments[:8]:
        parts.append(INSTRUMENT_TAG_MAP.get(inst, inst))

    if req.instrumental or req.language == "Enstrümantal":
        parts.extend(["instrumental only", "no vocals", "no singing"])
    else:
        lang_tag = LANG_TAG_MAP.get(req.language, req.language)
        if lang_tag:
            parts.append(lang_tag)
        if req.vocal and req.vocal != "instrumental":
            parts.append(req.vocal)

    seen, clean = set(), []
    for p in parts:
        k = " ".join(str(p).replace("\n", " ").split()).lower()
        if k and k not in seen:
            seen.add(k)
            clean.append(" ".join(str(p).replace("\n", " ").split()))
    return ", ".join(clean[:14]) or "warm, melodic, balanced mix"


def find_gradio_file(result: Any) -> Path:
    if isinstance(result, (list, tuple)) and result:
        result = result[0]
    if isinstance(result, dict):
        result = result.get("path") or result.get("name") or result.get("url")
    elif hasattr(result, "path"):
        result = result.path
    if not isinstance(result, str):
        raise RuntimeError(f"Beklenmeyen ses çıktısı: {type(result).__name__}")
    path = Path(result)
    if not path.is_file():
        raise RuntimeError("HeartMuLa ses dosyasını indirmedi.")
    return path


def convert_to_mp3(source_path: Path, mp3_path: Path) -> bool:
    ffmpeg = get_ffmpeg_exe()
    if not ffmpeg:
        return False
    audio_filter = (
        "highpass=f=35,"
        "equalizer=f=260:width_type=q:w=1.5:g=-3,"
        "alimiter=limit=0.89"
    )
    cmd = [
        ffmpeg,
        "-y",
        "-i",
        str(source_path),
        "-af",
        audio_filter,
        "-codec:a",
        "libmp3lame",
        "-b:a",
        "192k",
        str(mp3_path),
    ]
    res = subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return res.returncode == 0 and mp3_path.exists()


def midi_to_hz(midi_note: float) -> float:
    return 440.0 * (2.0 ** ((midi_note - 69.0) / 12.0))


def estimate_duration(lyrics: str, requested: int) -> int:
    """Süre 0 (Otomatik) ise söz uzunluğuna göre doğal süre (en fazla 360 sn) belirler."""
    if requested and requested > 0:
        return max(15, min(360, int(requested)))
    text = (lyrics or "").strip()
    if not text or text == "[Instrumental]":
        return 90
    words = len(text.split())
    est = int(words / 2.1) + 25
    return max(60, min(360, est))


def create_rich_track_wav(
    output_path: Path,
    duration_sec: int = 60,
    tempo: str = "Orta",
    mood: str = "",
    style: str = "",
    instruments: Optional[List[str]] = None,
) -> None:
    """
    Daha dengeli ve uğultusu azaltılmış yerel enstrümantal yedek sentezleyici:
    Alt frekans yığılmasını ve sert yankı geri beslemesini sınırlar.
    """
    duration_sec = max(20, min(180, int(duration_sec or 60)))
    sample_rate = 44100

    bpm_map = {
        "Çok yavaş": 68,
        "Yavaş": 78,
        "Orta": 92,
        "Orta-hareketli": 106,
        "Hareketli": 118,
        "Çok hareketli": 128,
    }
    bpm = bpm_map.get(tempo, 92)
    beat_dur = 60.0 / bpm
    bar_dur = beat_dur * 4.0
    total_bars = max(4, int(round(duration_sec / bar_dur)))
    total_samples = int(total_bars * bar_dur * sample_rate)

    style_low = (style or "").lower()
    mood_low = (mood or "").lower()

    if any(k in style_low for k in ("arabesk", "sanat", "oryantal", "arap", "fantazi", "bozlak", "uzun hava")) or any(
        k in mood_low for k in ("mistik", "gizemli")
    ):
        root = 57
        scale = [0, 2, 3, 5, 7, 8, 10, 12]
        chords = [[0, 3, 7], [5, 8, 12], [7, 10, 14], [0, 3, 7]]
    elif any(k in mood_low for k in ("hüzün", "melankol", "derin", "özlem", "dramatik", "gerilim")) or any(
        k in style_low for k in ("türkü", "halk", "blues", "lo-fi", "rap", "trap")
    ):
        root = 57
        scale = [0, 2, 3, 5, 7, 8, 10, 12]
        chords = [[0, 3, 7], [8, 12, 15], [3, 7, 10], [5, 8, 12]]
    else:
        root = 60
        scale = [0, 2, 4, 5, 7, 9, 11, 12]
        chords = [[0, 4, 7], [7, 11, 14], [9, 12, 16], [5, 9, 12]]

    verse_motif = [0, 2, 4, 3, 2, 0, 1, 2]
    chorus_motif = [4, 5, 7, 5, 4, 3, 2, 4]

    inst_set = {x.lower() for x in (instruments or [])}
    has_strings = any(k in " ".join(inst_set) for k in ("keman", "çello", "yaylı", "orkestra", "viyola"))
    has_perc = any(k in " ".join(inst_set) for k in ("bateri", "davul", "darbuka", "bendir", "tabla", "cajon"))

    buf = [0.0] * total_samples
    delay_samples = int(beat_dur * 0.375 * sample_rate)

    def add_sample(idx: int, val: float) -> None:
        if 0 <= idx < total_samples:
            buf[idx] += val

    for bar in range(total_bars):
        progress = bar / max(1, total_bars - 1)
        if bar < 2:
            section = "intro"
        elif bar >= total_bars - 2:
            section = "outro"
        elif (0.30 <= progress < 0.55) or (0.70 <= progress < 0.90):
            section = "chorus"
        else:
            section = "verse"

        chord = chords[bar % len(chords)]
        bar_start = int(bar * bar_dur * sample_rate)
        bar_len = int(bar_dur * sample_rate)

        pad_gain = (0.095 if has_strings else 0.075) if section == "chorus" else 0.06
        chord_freqs = [midi_to_hz(root - 12 + n) for n in chord]
        for i in range(bar_len):
            t = i / sample_rate
            env = min(1.0, i / (sample_rate * 0.35)) * min(1.0, (bar_len - i) / (sample_rate * 0.45))
            s = sum(math.sin(2 * math.pi * f * t) for f in chord_freqs)
            add_sample(bar_start + i, (s / len(chord_freqs)) * pad_gain * env)

        if section != "intro":
            bass_root = midi_to_hz(root - 24 + chord[0])
            for b in (0, 2):
                b_start = bar_start + int(b * beat_dur * sample_rate)
                b_len = int(beat_dur * 1.1 * sample_rate)
                b_gain = 0.14 if section == "chorus" else 0.10
                for i in range(b_len):
                    t = i / sample_rate
                    env = min(1.0, i / (sample_rate * 0.04)) * math.exp(-2.6 * t / beat_dur)
                    add_sample(b_start + i, math.sin(2 * math.pi * bass_root * t) * b_gain * env)

        if has_perc and section in ("verse", "chorus"):
            for b in range(4):
                p_start = bar_start + int(b * beat_dur * sample_rate)
                p_len = int(0.08 * sample_rate)
                p_gain = 0.06 if b in (0, 2) else 0.035
                freq = 95.0 if b in (0, 2) else 190.0
                for i in range(p_len):
                    t = i / sample_rate
                    env = math.exp(-38.0 * t)
                    add_sample(p_start + i, math.sin(2 * math.pi * freq * t) * p_gain * env)

        motif = chorus_motif if section == "chorus" else verse_motif
        steps = 4 if section in ("verse", "chorus") else 2
        step_dur = bar_dur / steps
        octave_shift = 12 if section == "chorus" else 0
        lead_gain = 0.15 if section == "chorus" else (0.12 if section == "verse" else 0.08)
        for st in range(steps):
            deg = motif[(bar * 2 + st) % len(motif)]
            note_midi = root + scale[deg % len(scale)] + octave_shift
            if section == "outro" and st == steps - 1:
                note_midi = root
            nf = midi_to_hz(note_midi)
            n_start = bar_start + int(st * step_dur * sample_rate)
            n_len = int(step_dur * 1.05 * sample_rate)
            for i in range(n_len):
                t = i / sample_rate
                env = min(1.0, i / (sample_rate * 0.03)) * math.exp(-2.6 * t / max(0.3, step_dur))
                s = math.sin(2 * math.pi * nf * t) + 0.12 * math.sin(4 * math.pi * nf * t)
                val = s * lead_gain * env
                add_sample(n_start + i, val)
                add_sample(n_start + i + delay_samples, val * 0.12)

    alpha = 0.24
    prev = 0.0
    for i in range(total_samples):
        prev = prev + alpha * (buf[i] - prev)
        buf[i] = prev

    fade_in = min(int(sample_rate * 1.5), total_samples // 6)
    fade_out = min(int(sample_rate * 3.0), total_samples // 5)
    for i in range(fade_in):
        buf[i] *= i / max(1, fade_in)
    for i in range(fade_out):
        buf[total_samples - 1 - i] *= i / max(1, fade_out)

    peak = max((abs(x) for x in buf), default=1.0)
    norm = 0.72 / peak if peak > 0 else 1.0

    with wave.open(str(output_path), "w") as wav_file:
        wav_file.setnchannels(1)
        wav_file.setsampwidth(2)
        wav_file.setframerate(sample_rate)
        packed = struct.pack(
            f"<{total_samples}h",
            *(int(max(-1.0, min(1.0, x * norm)) * 32767) for x in buf),
        )
        wav_file.writeframes(packed)


def finalize_audio_response(wav_path: Path, slug: str, uid: str, duration: int, mode: str, message: str) -> dict[str, Any]:
    mp3_path = GENERATED_DIR / f"{slug}-{uid}.mp3"
    if convert_to_mp3(wav_path, mp3_path):
        try:
            if wav_path.exists() and wav_path != mp3_path:
                wav_path.unlink(missing_ok=True)
        except Exception:
            pass
        return {
            "audioUrl": f"/generated/{mp3_path.name}",
            "audio_url": f"/generated/{mp3_path.name}",
            "format": "mp3",
            "duration": duration,
            "mode": mode,
            "message": message,
        }
    return {
        "audioUrl": f"/generated/{wav_path.name}",
        "audio_url": f"/generated/{wav_path.name}",
        "format": "wav",
        "duration": duration,
        "mode": mode,
        "message": message + " (MP3 dönüşümü için ffmpeg bulunamadığından WAV kaydedildi.)",
    }


@app.get("/")
def serve_index():
    if HTML_FILE.is_file():
        return FileResponse(HTML_FILE, media_type="text/html; charset=utf-8")
    return JSONResponse({"status": "ok", "message": "AL MUSIC API çalışıyor."})


@app.get("/robots.txt", response_class=PlainTextResponse)
def robots_txt(request: Request):
    base = str(request.base_url).rstrip("/")
    return f"User-agent: *\nAllow: /\nSitemap: {base}/sitemap.xml\n"


@app.get("/sitemap.xml")
def sitemap_xml(request: Request):
    base = str(request.base_url).rstrip("/")
    xml = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
        f'<url><loc>{base}/</loc><changefreq>weekly</changefreq><priority>1.0</priority></url>'
        '</urlset>'
    )
    return Response(content=xml, media_type="application/xml")


@app.get("/health")
def health_check():
    api_url = os.getenv("MUSIC_API_URL", "").strip()
    return {
        "status": "ok",
        "service": "AL MUSIC",
        "engine": "custom-api" if api_url else f"heartmula ({SPACE_ID})",
        "fallback_synth": FALLBACK_TO_SYNTH,
        "ffmpeg": bool(get_ffmpeg_exe()),
        "timestamp": int(time.time()),
    }


@app.post("/api/music/generate")
async def generate_music(req: MusicRequest):
    slug = safe_slug(req.title)
    uid = uuid.uuid4().hex[:8]
    duration = estimate_duration(req.lyrics if not req.instrumental else "", req.duration)

    api_url = os.getenv("MUSIC_API_URL", "").strip()
    api_key = os.getenv("MUSIC_API_KEY", "").strip()
    if api_url:
        headers = {"Content-Type": "application/json"}
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"
        payload = req.model_dump()
        try:
            r = await asyncio.to_thread(requests.post, api_url, json=payload, headers=headers, timeout=180)
            r.raise_for_status()
            content_type = r.headers.get("content-type", "").lower()
            if content_type.startswith("audio/"):
                ext = "mp3" if "mpeg" in content_type else "wav"
                out_path = GENERATED_DIR / f"{slug}-{uid}.{ext}"
                out_path.write_bytes(r.content)
                return {
                    "audioUrl": f"/generated/{out_path.name}",
                    "audio_url": f"/generated/{out_path.name}",
                    "format": ext,
                    "duration": duration,
                    "mode": "custom-api",
                    "message": "Şarkın harici API üzerinden oluşturuldu! 🎵",
                }
            data = r.json()
            audio_url = data.get("audioUrl") or data.get("audio_url") or data.get("url")
            if audio_url:
                return {
                    "audioUrl": audio_url,
                    "audio_url": audio_url,
                    "format": data.get("format", "mp3"),
                    "duration": duration,
                    "mode": "custom-api",
                    "message": "Şarkın harici API üzerinden oluşturuldu! 🎵",
                }
        except Exception as exc:
            if not FALLBACK_TO_SYNTH:
                raise HTTPException(502, f"Harici müzik API hatası: {exc}") from exc

    lyrics = req.lyrics.strip()
    if req.instrumental and not lyrics:
        lyrics = "[Instrumental]"
    if not lyrics:
        raise HTTPException(400, "Özel modda önce şarkı sözlerini yazmalısın.")

    tags = make_tags(req)
    wav_path = GENERATED_DIR / f"{slug}-{uid}.wav"
    heartmula_error: Optional[str] = None

    async with _generation_lock:
        try:
            async with _client_lock:
                client = await asyncio.to_thread(get_heartmula_client)
            result = await asyncio.to_thread(
                client.predict,
                lyrics,
                tags,
                duration,
                1.0,
                50,
                1.5,
                api_name="/generate_music",
            )
            source = await asyncio.to_thread(find_gradio_file, result)
            await asyncio.to_thread(shutil.copyfile, source, wav_path)
            return finalize_audio_response(
                wav_path,
                slug,
                uid,
                duration,
                "heartmula",
                f"Şarkın HeartMuLa AI motoru ile oluşturuldu ({duration} sn hedef). Dinleyebilir veya indirebilirsin! 🎵",
            )
        except Exception as exc:
            heartmula_error = str(exc).strip() or exc.__class__.__name__

    if not FALLBACK_TO_SYNTH:
        raise HTTPException(502, f"HeartMuLa bağlantısı başarısız: {heartmula_error[:500]}")

    await asyncio.to_thread(
        create_rich_track_wav,
        wav_path,
        duration,
        req.tempo or "Orta",
        req.mood or "",
        req.style or "",
        req.instruments,
    )
    short_err = (heartmula_error or "")[:120]
    return finalize_audio_response(
        wav_path,
        slug,
        uid,
        duration,
        "local-synth",
        f"HeartMuLa şu an yanıt veremedi ({short_err}); bu yüzden {duration} sn enstrümantal yedek parça üretildi. Daha sonra tekrar deneyebilirsin.",
    )


@app.post("/api/video/generate")
async def generate_video(
    title: str = Form("AL MUSIC Klip"),
    duration: int = Form(60),
    format: str = Form("16:9"),
    existingAudioUrl: str = Form(""),
    audio: Optional[UploadFile] = File(None),
    images: List[UploadFile] = File(default=[]),
):
    ffmpeg = get_ffmpeg_exe()
    if not ffmpeg:
        return JSONResponse(
            {"error": "MP4 oluşturmak için ffmpeg bulunamadı. Lütfen requirements.txt paketlerini yeniden kur."},
            status_code=500,
        )

    duration = max(10, min(180, int(duration or 60)))
    if "9:16" in format:
        width, height = 720, 1280
    elif "1:1" in format:
        width, height = 720, 720
    else:
        width, height = 1280, 720

    slug = safe_slug(title)
    uid = uuid.uuid4().hex[:8]
    out_mp4 = GENERATED_DIR / f"{slug}-{uid}.mp4"

    with tempfile.TemporaryDirectory(prefix="almusic_vid_") as tmp:
        tmp_dir = Path(tmp)

        audio_path: Optional[Path] = None
        if audio is not None and audio.filename:
            ext = Path(audio.filename).suffix or ".mp3"
            audio_path = tmp_dir / f"track{ext}"
            audio_path.write_bytes(await audio.read())
        elif existingAudioUrl and existingAudioUrl.startswith("/generated/"):
            candidate = GENERATED_DIR / Path(existingAudioUrl).name
            if candidate.exists():
                audio_path = candidate

        saved_images: List[Path] = []
        for idx, img in enumerate(images or []):
            if not img or not img.filename:
                continue
            ext = Path(img.filename).suffix.lower()
            if ext not in (".png", ".jpg", ".jpeg", ".webp", ".bmp"):
                continue
            p = tmp_dir / f"img_{idx:03d}{ext}"
            p.write_bytes(await img.read())
            saved_images.append(p)

        vf_scale = (
            f"scale={width}:{height}:force_original_aspect_ratio=decrease,"
            f"pad={width}:{height}:(ow-iw)/2:(oh-ih)/2:color=#121024,format=yuv420p"
        )

        if saved_images:
            per_img = max(1.5, duration / len(saved_images))
            concat_file = tmp_dir / "slides.txt"
            lines = []
            for p in saved_images:
                escaped = str(p).replace("'", "'\\''")
                lines.append(f"file '{escaped}'")
                lines.append(f"duration {per_img:.3f}")
            last_escaped = str(saved_images[-1]).replace("'", "'\\''")
            lines.append(f"file '{last_escaped}'")
            concat_file.write_text("\n".join(lines), encoding="utf-8")

            cmd = [ffmpeg, "-y", "-f", "concat", "-safe", "0", "-i", str(concat_file)]
        else:
            cmd = [
                ffmpeg,
                "-y",
                "-f",
                "lavfi",
                "-i",
                f"color=c=#1e1638:s={width}x{height}:r=25:d={duration}",
            ]

        if audio_path and audio_path.exists():
            cmd.extend(["-stream_loop", "-1", "-i", str(audio_path)])
            cmd.extend([
                "-vf", vf_scale,
                "-t", str(duration),
                "-c:v", "libx264", "-preset", "veryfast", "-crf", "23", "-r", "25",
                "-c:a", "aac", "-b:a", "160k",
                "-shortest",
                "-movflags", "+faststart",
                str(out_mp4),
            ])
        else:
            cmd.extend([
                "-vf", vf_scale,
                "-t", str(duration),
                "-c:v", "libx264", "-preset", "veryfast", "-crf", "23", "-r", "25",
                "-movflags", "+faststart",
                str(out_mp4),
            ])

        res = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        if res.returncode != 0 or not out_mp4.exists():
            err_tail = (res.stderr or "")[-300:]
            return JSONResponse({"error": f"MP4 klip oluşturulamadı: {err_tail}"}, status_code=500)

    return {
        "videoUrl": f"/generated/{out_mp4.name}",
        "format": "mp4",
        "duration": duration,
        "resolution": f"{width}x{height}",
        "message": "MP4 klip oluşturuldu ve indirmeye hazır.",
    }


if __name__ == "__main__":
    port = int(os.getenv("PORT", "8000"))
    print(f"AL MUSIC v3.1 (HeartMuLa + MP3/MP4) çalışıyor: http://localhost:{port}")
    host = os.getenv("HOST", "0.0.0.0")
    uvicorn.run("server:app", host=host, port=port, reload=False)
