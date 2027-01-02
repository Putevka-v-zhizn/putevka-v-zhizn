import json
import logging
import os
import subprocess
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor, as_completed

from ai_service.openai_runtime import make_openai_client


logger = logging.getLogger(__name__)

OPENAI_TRANSCRIBE_MODEL = os.getenv("OPENAI_TRANSCRIBE_MODEL", "gpt-4o-transcribe").strip()
MAX_MODEL_AUDIO_SECONDS = int(os.getenv("OPENAI_TRANSCRIBE_MAX_SECONDS", "1400"))
CHUNK_SECONDS = int(os.getenv("OPENAI_TRANSCRIBE_CHUNK_SECONDS", "1100"))
CHUNK_OVERLAP_SECONDS = int(os.getenv("OPENAI_TRANSCRIBE_CHUNK_OVERLAP_SECONDS", "2"))
CHUNK_TRANSCRIBE_CONCURRENCY = int(os.getenv("OPENAI_TRANSCRIBE_CHUNK_CONCURRENCY", "0") or "0") or None
CHUNK_TRANSCRIBE_MIN_CONCURRENCY = int(os.getenv("OPENAI_TRANSCRIBE_CHUNK_MIN_CONCURRENCY", "1"))
CHUNK_TRANSCRIBE_MAX_CONCURRENCY = int(os.getenv("OPENAI_TRANSCRIBE_CHUNK_MAX_CONCURRENCY", "4"))
DIARIZE_MODEL = "gpt-4o-transcribe-diarize"
DIARIZE_MAX_MODEL_AUDIO_SECONDS = int(os.getenv("OPENAI_DIARIZE_MAX_SECONDS", "300"))
DIARIZE_CHUNK_SECONDS = int(os.getenv("OPENAI_DIARIZE_CHUNK_SECONDS", "300"))
DIARIZE_CHUNK_OVERLAP_SECONDS = int(os.getenv("OPENAI_DIARIZE_CHUNK_OVERLAP_SECONDS", "1"))


class NoAudioStreamError(RuntimeError):
    def __init__(self):
        super().__init__("В видео нет аудиодорожки. Для транскрибации загрузите видео со звуком.")


def _run(cmd: list[str], error_prefix: str) -> str:
    started = time.monotonic()
    proc = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    if proc.returncode != 0:
        logger.error("%s failed returncode=%s elapsed=%.2fs stderr=%s", error_prefix, proc.returncode, time.monotonic() - started, proc.stderr[-1000:])
        raise RuntimeError(f"{error_prefix} failed ({proc.returncode})\n{proc.stderr}")
    logger.debug("%s finished elapsed=%.2fs", error_prefix, time.monotonic() - started)
    return proc.stdout


def _probe_duration_seconds(media_path: str) -> float:
    output = _run(
        [
            "ffprobe",
            "-v",
            "error",
            "-select_streams",
            "a",
            "-show_entries",
            "stream=index:format=duration",
            "-of",
            "json",
            media_path,
        ],
        "ffprobe",
    )
    metadata = json.loads(output)
    if not metadata["streams"]:
        raise NoAudioStreamError()
    return float(metadata["format"]["duration"])


def _extract_audio(video_path: str, audio_path: str, start_sec: int | None = None, duration_sec: int | None = None) -> None:
    cmd = ["ffmpeg", "-y"]
    if start_sec is not None:
        cmd += ["-ss", str(start_sec)]
    if duration_sec is not None:
        cmd += ["-t", str(duration_sec)]
    cmd += ["-i", video_path, "-vn", "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le", audio_path]
    _run(cmd, "ffmpeg")


def _is_diarize_model() -> bool:
    return OPENAI_TRANSCRIBE_MODEL.strip().lower() == DIARIZE_MODEL


def _format_timestamp(seconds: float | int | None) -> str:
    total = max(int(seconds or 0), 0)
    hh = total // 3600
    mm = (total % 3600) // 60
    ss = total % 60
    return f"{hh:02d}:{mm:02d}:{ss:02d}"


def _iter_diarized_segments(result) -> list[dict]:
    if isinstance(result, dict):
        return result.get("segments") or []
    segments = getattr(result, "segments", None) or []
    normalized = []
    for segment in segments:
        if isinstance(segment, dict):
            normalized.append(segment)
        else:
            normalized.append(
                {
                    "speaker": getattr(segment, "speaker", ""),
                    "start": getattr(segment, "start", None),
                    "end": getattr(segment, "end", None),
                    "text": getattr(segment, "text", ""),
                }
            )
    return normalized


def _format_diarized_result(result, *, offset_seconds: int = 0) -> str:
    lines = []
    for segment in _iter_diarized_segments(result):
        text = (segment.get("text") or "").strip()
        if not text:
            continue
        speaker = (segment.get("speaker") or "Speaker").strip()
        start = float(segment.get("start") or 0) + offset_seconds
        lines.append(f"[{_format_timestamp(start)}] {speaker}: {text}")
    if lines:
        return "\n".join(lines)
    return (getattr(result, "text", None) or (result.get("text") if isinstance(result, dict) else "") or str(result)).strip()


def _transcribe_audio_file(audio_path: str, language: str | None) -> str:
    if _is_diarize_model():
        return _transcribe_audio_file_diarized(audio_path, language)

    client = make_openai_client()
    started = time.monotonic()
    size = os.path.getsize(audio_path)
    logger.info("OpenAI transcription request model=%s audio_bytes=%s language=%s", OPENAI_TRANSCRIBE_MODEL, size, language or "-")
    with open(audio_path, "rb") as fh:
        kwargs = {"model": OPENAI_TRANSCRIBE_MODEL, "file": fh}
        if language:
            kwargs["language"] = language
        result = client.audio.transcriptions.create(**kwargs)
    text = getattr(result, "text", None) or str(result)
    logger.info("OpenAI transcription response chars=%s elapsed=%.2fs", len(text), time.monotonic() - started)
    return text


def _transcribe_audio_file_diarized(audio_path: str, language: str | None, *, offset_seconds: int = 0) -> str:
    client = make_openai_client()
    started = time.monotonic()
    size = os.path.getsize(audio_path)
    logger.info("OpenAI diarized transcription request model=%s audio_bytes=%s language=%s", OPENAI_TRANSCRIBE_MODEL, size, language or "-")
    with open(audio_path, "rb") as fh:
        kwargs = {
            "model": OPENAI_TRANSCRIBE_MODEL,
            "file": fh,
            "response_format": "diarized_json",
            "chunking_strategy": "auto",
        }
        if language:
            kwargs["language"] = language
        result = client.audio.transcriptions.create(**kwargs)
    text = _format_diarized_result(result, offset_seconds=offset_seconds)
    logger.info("OpenAI diarized transcription response chars=%s elapsed=%.2fs", len(text), time.monotonic() - started)
    return text


def _transcribe_chunk(chunk_path: str, language: str | None, *, start_seconds: int, is_diarized: bool) -> str:
    if is_diarized:
        text = _transcribe_audio_file_diarized(chunk_path, language, offset_seconds=start_seconds).strip()
        return f"{text}\n"
    text = _transcribe_audio_file(chunk_path, language).strip()
    return f"[{_format_timestamp(start_seconds)}]\n{text}\n"


def _chunk_transcribe_workers(chunk_count: int) -> int:
    if chunk_count <= 1:
        return 1
    if CHUNK_TRANSCRIBE_CONCURRENCY:
        return max(1, min(CHUNK_TRANSCRIBE_CONCURRENCY, chunk_count))

    cpu_count = os.cpu_count() or 1
    max_concurrency = max(1, CHUNK_TRANSCRIBE_MAX_CONCURRENCY)
    min_concurrency = max(1, min(CHUNK_TRANSCRIBE_MIN_CONCURRENCY, max_concurrency))
    adaptive_limit = max(min_concurrency, min(max_concurrency, cpu_count))
    return max(1, min(chunk_count, adaptive_limit))


def transcribe_media_file(media_path: str, language: str | None = "ru") -> str:
    started = time.monotonic()
    duration = _probe_duration_seconds(media_path)
    logger.info("Media duration probed file=%s duration=%.2fs", media_path, duration)
    is_diarized = _is_diarize_model()
    max_model_audio_seconds = DIARIZE_MAX_MODEL_AUDIO_SECONDS if is_diarized else MAX_MODEL_AUDIO_SECONDS
    chunk_seconds = DIARIZE_CHUNK_SECONDS if is_diarized else CHUNK_SECONDS
    chunk_overlap_seconds = DIARIZE_CHUNK_OVERLAP_SECONDS if is_diarized else CHUNK_OVERLAP_SECONDS
    if duration <= max_model_audio_seconds:
        with tempfile.TemporaryDirectory() as tmp:
            audio_path = os.path.join(tmp, "audio.wav")
            _extract_audio(media_path, audio_path)
            if is_diarized:
                text = _transcribe_audio_file_diarized(audio_path, language)
            else:
                text = _transcribe_audio_file(audio_path, language)
            logger.info("Media transcription finished chunks=1 elapsed=%.2fs", time.monotonic() - started)
            return text

    parts: list[str] = []
    with tempfile.TemporaryDirectory() as tmp:
        step = max(1, chunk_seconds - chunk_overlap_seconds)
        start = 0
        idx = 0
        total = int(duration) + 1
        chunks: list[tuple[int, int, str]] = []
        while start < total:
            chunk_path = os.path.join(tmp, f"chunk_{idx:03d}.wav")
            chunk_duration = min(chunk_seconds, total - start)
            logger.info("Preparing media chunk index=%s start=%s duration=%s", idx, start, chunk_duration)
            _extract_audio(media_path, chunk_path, start_sec=start, duration_sec=chunk_duration)
            chunks.append((idx, start, chunk_path))
            idx += 1
            start += step
        max_workers = _chunk_transcribe_workers(len(chunks))
        logger.info(
            "Transcribing media chunks concurrently chunks=%s max_workers=%s override=%s min=%s max=%s",
            len(chunks),
            max_workers,
            CHUNK_TRANSCRIBE_CONCURRENCY or "-",
            CHUNK_TRANSCRIBE_MIN_CONCURRENCY,
            CHUNK_TRANSCRIBE_MAX_CONCURRENCY,
        )
        indexed_parts: list[tuple[int, str]] = []
        with ThreadPoolExecutor(max_workers=max_workers) as executor:
            futures = {
                executor.submit(_transcribe_chunk, chunk_path, language, start_seconds=chunk_start, is_diarized=is_diarized): chunk_idx
                for chunk_idx, chunk_start, chunk_path in chunks
            }
            for future in as_completed(futures):
                chunk_idx = futures[future]
                indexed_parts.append((chunk_idx, future.result()))
                logger.info("Media chunk transcribed index=%s", chunk_idx)
        parts = [text for _, text in sorted(indexed_parts, key=lambda item: item[0])]
    result = "\n".join(parts).strip()
    logger.info("Media transcription finished chunks=%s chars=%s elapsed=%.2fs", idx, len(result), time.monotonic() - started)
    return result
