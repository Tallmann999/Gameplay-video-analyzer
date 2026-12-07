from __future__ import annotations

import argparse
import json
import math
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile


def runtime_root() -> Path:
    return Path(os.environ.get("VIDEO_RUNTIME", Path.home() / ".codex/media-analysis-runtime"))


def executable(name: str, folder: str, variable: str) -> str | None:
    override = os.environ.get(variable)
    if override:
        return shutil.which(override)
    system = shutil.which(name)
    if system:
        return system
    candidate = runtime_root() / folder / (name + (".exe" if os.name == "nt" else ""))
    return str(candidate) if candidate.is_file() else None


def resolve_tools() -> dict:
    model_override = os.environ.get("VIDEO_WHISPER_MODEL")
    models = runtime_root() / "models"
    model = Path(model_override).expanduser() if model_override else next(
        (models / name for name in ("ggml-base-q5_1.bin", "ggml-base.bin") if (models / name).is_file()),
        None,
    )
    return {
        "ffmpeg": executable("ffmpeg", "ffmpeg/bin", "VIDEO_FFMPEG"),
        "ffprobe": executable("ffprobe", "ffmpeg/bin", "VIDEO_FFPROBE"),
        "whisper": executable("whisper-cli", "whisper", "VIDEO_WHISPER"),
        "model": str(model) if model and model.is_file() else None,
    }


def run(*arguments: str) -> str:
    result = subprocess.run(arguments, stdout=subprocess.PIPE, stderr=subprocess.PIPE, encoding="utf-8", errors="replace")
    if result.returncode:
        last_lines = "\n".join(result.stderr.strip().splitlines()[-8:])
        raise RuntimeError(f"{Path(arguments[0]).name} ({result.returncode}):\n{last_lines}")
    return result.stdout


def timecode(value: float, separator: str = ".") -> str:
    seconds, ms = divmod(round(value * 1000), 1000)
    minutes, seconds = divmod(seconds, 60)
    hours, minutes = divmod(minutes, 60)
    return f"{hours:02}:{minutes:02}:{seconds:02}{separator}{ms:03}"


def seconds(value: str) -> float:
    parts = value.replace(",", ".").split(":")
    if not 1 <= len(parts) <= 3:
        raise ValueError(f"Неверный таймкод: {value}")
    total = sum(float(part) * 60**i for i, part in enumerate(reversed(parts)))
    if not math.isfinite(total) or total < 0:
        raise ValueError(f"Неверный таймкод: {value}")
    return total


def probe(source: Path, ffprobe: str) -> dict:
    if not source.is_file():
        raise ValueError(f"Локальный видеофайл не найден: {source}")
    raw = json.loads(run(ffprobe, "-v", "error", "-show_format", "-show_streams", "-of", "json", str(source)))
    video = next((stream for stream in raw.get("streams", []) if stream.get("codec_type") == "video"
                  and not stream.get("disposition", {}).get("attached_pic")), None)
    if not video:
        raise ValueError("В файле нет видеодорожки.")
    duration = parse_duration(raw.get("format", {})) or parse_duration(video)
    if not duration:
        raise ValueError("FFprobe не определил длительность.")
    video_duration = min(parse_duration(video) or duration, duration)
    rate = video.get("avg_frame_rate", "0/1").split("/")
    fps = (float(rate[0]) / float(rate[1])) if len(rate) == 2 and float(rate[1]) else 0
    tail = max(0, video_duration - (max(.10, 1.1 / fps) if fps else .10))
    tracks = [
        {"number": i, "stream_index": stream["index"], "tags": stream.get("tags", {}),
         "default": bool(stream.get("disposition", {}).get("default"))}
        for i, stream in enumerate(s for s in raw["streams"] if s.get("codec_type") == "audio")
    ]
    info = source.stat()
    return {
        "source": {"path": str(source), "bytes": info.st_size, "mtime_ns": info.st_mtime_ns},
        "duration": duration,
        "duration_timecode": timecode(duration),
        "video": {"stream_index": video["index"], "width": video.get("width"), "height": video.get("height"),
                  "duration": video_duration, "fps": fps or None, "last_sample": tail},
        "audio_tracks": tracks,
    }


def parse_duration(info: dict) -> float | None:
    try:
        value = float(info.get("duration", 0))
    except (ValueError, TypeError):
        return None
    return value if math.isfinite(value) and value > 0 else None


def save_manifest(path: Path, value: dict) -> None:
    temp = path.with_suffix(".tmp")
    temp.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    temp.replace(path)


def load_manifest(path: Path) -> dict:
    if not path.is_file():
        raise ValueError(f"Сначала запустите prepare. Нет {path}")
    return json.loads(path.read_text(encoding="utf-8"))


def assert_source(manifest: dict) -> Path:
    source = Path(manifest["source"]["path"])
    current = source.stat()
    if (current.st_size, current.st_mtime_ns) != (manifest["source"]["bytes"], manifest["source"]["mtime_ns"]):
        raise ValueError("Исходник изменился после подготовки. Укажите новую папку результата.")
    return source


def extract_frame(root: Path, manifest: dict, ffmpeg: str, at: float) -> dict | None:
    target_time = round(at * 1000) / 1000
    if not 0 <= target_time < manifest["duration"]:
        raise ValueError(f"Таймкод вне записи: {timecode(max(0, target_time))}")
    frame_id = f"F{round(target_time * 1000):09d}"
    output = root / "frames" / f"{frame_id}.png"
    rel = output.relative_to(root).as_posix()
    if not output.is_file():
        output.parent.mkdir(exist_ok=True)
        temp = output.with_name(frame_id + ".tmp.png")
        run(ffmpeg, "-nostdin", "-hide_banner", "-loglevel", "error", "-y",
            "-ss", f"{target_time:.3f}", "-i", manifest["source"]["path"],
            "-map", f"0:{manifest['video']['stream_index']}", "-frames:v", "1",
            "-update", "1", "-threads", "1", str(temp))
        if not temp.is_file():
            return None
        temp.replace(output)
    return {"id": frame_id, "requested_seconds": target_time, "timecode": timecode(target_time), "file": rel}


def track_for(tracks: list[dict], requested: int | None) -> tuple[dict | None, str]:
    if requested is not None:
        match = next((item for item in tracks if item["number"] == requested), None)
        if not match:
            raise ValueError(f"Аудиодорожка 0:a:{requested} отсутствует. Используйте probe.")
        return match, "explicit"
    if not tracks:
        return None, "none"
    named = [item for item in tracks if re.search(r"\b(?:mic(?:rophone)?|voice|commentary|narration|микрофон|голос)\b",
                                                 " ".join(map(str, item["tags"].values())), re.I)]
    if len(named) == 1:
        return named[0], "tagged_as_voice"
    return next((item for item in tracks if item["default"]), tracks[0]), "role_unverified"


def transcript(root: Path, args, manifest: dict, tools: dict) -> dict:
    source = Path(manifest["source"]["path"])
    audio_input = local_path(args.voice) if args.voice else source
    if args.voice and not audio_input.is_file():
        raise ValueError(f"Файл голоса не найден: {audio_input}")
    if not math.isfinite(args.voice_offset) or (args.voice_offset and not args.voice):
        raise ValueError("Смещение допустимо только с отдельным --voice.")
    output = root / "transcript.srt"
    track, selection = (None, "separate_voice") if args.voice else track_for(manifest["audio_tracks"], args.audio_track)
    sidecar = local_path(args.srt) if args.srt else source.with_suffix(".srt")
    if args.srt and not sidecar.is_file():
        raise ValueError(f"SRT не найден: {sidecar}")
    if args.srt or (not args.voice and args.audio_track is None and sidecar.is_file()):
        if not re.search(r"\d\d:\d\d:\d\d[,.]\d{3}\s+-->", sidecar.read_text(encoding="utf-8-sig")):
            raise ValueError(f"В файле нет таймкодов SRT: {sidecar}")
        if sidecar != output.resolve():
            shutil.copyfile(sidecar, output)
        return {"status": "supplied", "file": output.name, "source": str(sidecar), "selection": "role_unverified"}
    if args.no_whisper or (not args.voice and track is None):
        return {"status": "disabled" if args.no_whisper else "no_audio"}
    if not tools["whisper"] or not tools["model"]:
        return {"status": "missing_whisper", "selection": selection}
    with tempfile.TemporaryDirectory(prefix="voice-", dir=root) as temp:
        audio = Path(temp) / "voice.wav"
        subtitle = audio.with_suffix(".srt")
        mapping = "0:a:0" if args.voice else f"0:{track['stream_index']}"
        run(tools["ffmpeg"], "-nostdin", "-v", "error", "-i", str(audio_input), "-map", mapping,
            "-vn", "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le", str(audio))
        run(tools["whisper"], "-m", tools["model"], "-f", str(audio),
            "-l", args.language, "-ng", "-osrt", "-of", str(subtitle.with_suffix("")))
        if subtitle.is_file():
            text = align_srt(subtitle.read_text(encoding="utf-8-sig"), args.voice_offset, manifest["duration"])
            if text:
                output.write_text(text, encoding="utf-8")
                return {"status": "local_asr", "file": output.name, "selection": selection,
                        "track": None if track is None else track["number"], "language": args.language,
                        "offset_seconds": args.voice_offset}
    return {"status": "no_recognized_speech", "selection": selection}


def align_srt(text: str, offset: float, duration: float) -> str:
    segments = []
    for block in re.split(r"\n\s*\n", text.strip()):
        lines = block.splitlines()
        index = next((i for i, line in enumerate(lines) if " --> " in line), None)
        if index is None:
            continue
        start, end = lines[index].split(" --> ", 1)
        lo = max(0, seconds(start.strip()) + offset)
        hi = min(duration, seconds(end.strip()) + offset)
        if hi > lo:
            segments.append(f"{len(segments) + 1}\n{timecode(lo, ',')} --> {timecode(hi, ',')}\n" +
                            "\n".join(lines[index+1:]))
    return "\n\n".join(segments) + ("\n" if segments else "")


def make_sheet(root: Path, segment_id: str, frames: list[dict]) -> str | None:
    if not frames:
        return None
    from PIL import Image, ImageDraw, ImageOps

    width, height, columns = 360, 232, 4
    image = Image.new("RGB", (columns * width, math.ceil(len(frames) / columns) * height), "#1c222b")
    draw = ImageDraw.Draw(image)
    for i, frame in enumerate(frames):
        x, y = (i % columns) * width, (i // columns) * height
        with Image.open(root / frame["file"]) as source:
            thumb = ImageOps.contain(source.convert("RGB"), (width - 10, height - 23))
        image.paste(thumb, (x + (width - thumb.width) // 2, y + 20))
        draw.text((x + 5, y + 4), f"{frame['id']}  {frame['timecode']}", fill="white")
    output = root / "sheets" / f"{segment_id}.jpg"
    output.parent.mkdir(exist_ok=True)
    image.save(output, quality=87)
    return output.relative_to(root).as_posix()


def local_path(value: str) -> Path:
    if "://" in value:
        raise ValueError("Укажите локальный файл.")
    return Path(value).expanduser().resolve()


def prepare(args, tools: dict) -> dict:
    from PIL import Image  # dependency check before touching the output

    if not math.isfinite(args.step) or not 1 <= args.step <= 30:
        raise ValueError("--step должен быть от 1 до 30 секунд. Для частых кадров используйте frames.")
    root, source = local_path(args.out), local_path(args.video)
    new = probe(source, tools["ffprobe"])
    if args.audio_track is not None:
        track_for(new["audio_tracks"], args.audio_track)
    if not math.isfinite(args.voice_offset) or (args.voice_offset and not args.voice):
        raise ValueError("Смещение допустимо только с отдельным --voice.")
    for path in (args.voice, args.srt):
        if path and not local_path(path).is_file():
            raise ValueError(f"Дополнительный исходник не найден: {path}")
    root.mkdir(parents=True, exist_ok=True)
    manifest_path = root / "manifest.json"
    if manifest_path.exists():
        manifest = load_manifest(manifest_path)
        if manifest["source"] != new["source"]:
            raise ValueError("Папка результата уже содержит другой исходник. Выберите новую папку.")
    else:
        manifest = {"schema": 1, **new, "frames": {}}
    manifest["sampling_step"] = args.step
    manifest["segments"] = []
    for start in range(0, math.ceil(new["duration"]), 60):
        end = min(start + 60, new["duration"])
        segment_id = f"S{start // 60 + 1:04d}"
        last = new["video"]["last_sample"]
        times = [start + n * args.step for n in range(math.ceil((end-start)/args.step))
                 if start + n * args.step <= last and start + n * args.step < end]
        if start <= last < end:
            times = sorted({round(t, 3) for t in [*times, last]})
        selected, missed = [], []
        for at in times:
            try:
                frame = extract_frame(root, manifest, tools["ffmpeg"], at)
            except RuntimeError as error:
                print(f"{timecode(at)}: {error}", file=sys.stderr)
                frame = None
            if frame:
                manifest["frames"][frame["id"]] = frame
                selected.append(frame)
            else:
                missed.append(timecode(at))
        manifest["segments"].append({
            "id": segment_id, "start": timecode(start), "end": timecode(end),
            "contact_sheet": make_sheet(root, segment_id, selected),
            "frames": [frame["id"] for frame in selected], "unreadable_sample_times": missed,
            "video_ends_in_segment": start <= new["video"]["duration"] < end,
        })
        save_manifest(manifest_path, manifest)
        print(f"{segment_id} {timecode(start)}–{timecode(end)}: {len(selected)} кадров", file=sys.stderr)
    try:
        manifest["transcript"] = transcript(root, args, manifest, tools)
    except RuntimeError as error:
        manifest["transcript"] = {"status": "transcription_error", "message": str(error)}
    save_manifest(manifest_path, manifest)
    return {"manifest": str(manifest_path), "segments": len(manifest["segments"]),
            "frames": len(manifest["frames"]), "transcript": manifest["transcript"]}


def exact_frames(args, tools: dict) -> list:
    root = local_path(args.out)
    path = root / "manifest.json"
    manifest = load_manifest(path)
    assert_source(manifest)
    times = {seconds(at) for at in args.at}
    for center in map(seconds, args.around):
        if center >= manifest["duration"]:
            raise ValueError(f"Таймкод вне записи: {timecode(center)}")
        last = manifest["video"]["last_sample"]
        times.update(max(0, min(last, center + diff)) for diff in (-1, 0, 1))
    if not times:
        raise ValueError("Добавьте --at или --around.")
    selected = []
    for at in sorted(times):
        frame = extract_frame(root, manifest, tools["ffmpeg"], at)
        if not frame:
            print(f"Кадр в {timecode(at)} не декодирован.", file=sys.stderr)
            continue
        manifest["frames"][frame["id"]] = frame
        selected.append(frame)
    save_manifest(path, manifest)
    if not selected:
        raise RuntimeError("Ни один запрошенный кадр не декодирован.")
    return selected


def main() -> int:
    parser = argparse.ArgumentParser(description="Локальная подготовка записи геймплея для разбора.")
    commands = parser.add_subparsers(dest="action", required=True)
    commands.add_parser("doctor", help="проверить локальные зависимости")
    spec = commands.add_parser("probe", help="показать длительность и дорожки")
    spec.add_argument("video")
    scan = commands.add_parser("prepare", help="сделать покрытие всей записи, контактные листы и SRT")
    scan.add_argument("video")
    scan.add_argument("--out", required=True)
    scan.add_argument("--step", type=float, default=5)
    scan.add_argument("--language", default="auto")
    alternate = scan.add_mutually_exclusive_group()
    alternate.add_argument("--audio-track", type=int)
    alternate.add_argument("--voice")
    alternate.add_argument("--srt")
    scan.add_argument("--voice-offset", type=float, default=0, help="общий старт голосового файла относительно видео, с")
    scan.add_argument("--no-whisper", action="store_true")
    exact = commands.add_parser("frames", help="добавить доказательные кадры по таймкодам")
    exact.add_argument("--out", required=True)
    exact.add_argument("--at", action="append", default=[])
    exact.add_argument("--around", action="append", default=[])
    args = parser.parse_args()
    tools = resolve_tools()
    if args.action == "doctor":
        import importlib.util
        tools["pillow"] = importlib.util.find_spec("PIL") is not None
        tools["python_docx"] = importlib.util.find_spec("docx") is not None
        print(json.dumps(tools, ensure_ascii=False, indent=2))
        return 0 if all(tools[k] for k in ("ffprobe", "ffmpeg", "pillow", "python_docx")) else 2
    if not tools["ffprobe"] or not tools["ffmpeg"]:
        parser.error("Нужны FFmpeg и FFprobe. Запустите doctor и откройте README.")
    try:
        if args.action == "probe":
            result = probe(local_path(args.video), tools["ffprobe"])
        elif args.action == "prepare":
            result = prepare(args, tools)
        else:
            result = exact_frames(args, tools)
    except (OSError, ValueError, RuntimeError, ImportError) as error:
        print(str(error), file=sys.stderr)
        return 2
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
