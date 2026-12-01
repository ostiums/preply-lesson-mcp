"""Opt-in, local transcription of a recording or a Preply parts archive."""

from __future__ import annotations

import re
import shutil
import stat
import subprocess
import tempfile
import wave
import zipfile
from pathlib import Path, PurePosixPath


MAX_INPUT_BYTES = 2 * 1024**3
MAX_ARCHIVE_MEMBERS = 512
MAX_DURATION_SECONDS = 4 * 60 * 60
PART_NAME = re.compile(r"part_(\d+)\.webm", re.IGNORECASE)
FORMATS = {
    ".webm": "matroska", ".mkv": "matroska", ".mp3": "mp3",
    ".wav": "wav", ".m4a": "mov", ".mp4": "mov", ".ogg": "ogg",
    ".opus": "ogg", ".flac": "flac", ".aiff": "aiff", ".aif": "aiff",
}


class TranscriptionError(RuntimeError):
    """The local recording could not be transcribed safely."""


def _run(command: list[str], directory: Path, timeout: int) -> None:
    # Keep process output on disk instead of buffering a lesson's logs in RAM.
    log = directory / "process.log"
    try:
        with log.open("wb") as output:
            subprocess.run(command, stdin=subprocess.DEVNULL, stdout=output,
                           stderr=subprocess.STDOUT, check=True, timeout=timeout)
    except (OSError, subprocess.SubprocessError) as exc:
        # Do not expose local recording paths or the contents of tool logs to MCP.
        raise TranscriptionError(f"{Path(command[0]).name} failed: {type(exc).__name__}") from exc


def _archive_parts(audio: Path, directory: Path) -> list[Path]:
    with zipfile.ZipFile(audio) as archive:
        entries = archive.infolist()
        if len(entries) > MAX_ARCHIVE_MEMBERS:
            raise TranscriptionError("Recording archive has too many members")
        if sum(entry.file_size for entry in entries) > MAX_INPUT_BYTES:
            raise TranscriptionError("Recording archive exceeds the uncompressed size limit")
        parts: dict[int, zipfile.ZipInfo] = {}
        parents: set[PurePosixPath] = set()
        for entry in entries:
            name = PurePosixPath(entry.filename)
            if (name.is_absolute() or ".." in name.parts or "\\" in entry.filename
                    or ":" in entry.filename or stat.S_ISLNK(entry.external_attr >> 16)):
                raise TranscriptionError("Unsafe recording archive member")
            if entry.flag_bits & 1:
                raise TranscriptionError("Encrypted recording archives are not supported")
            if entry.file_size > max(1, entry.compress_size) * 200:
                raise TranscriptionError("Recording archive compression ratio exceeds the limit")
            if entry.is_dir():
                continue
            match = PART_NAME.fullmatch(name.name)
            if match:
                index = int(match[1])
                if index in parts:
                    raise TranscriptionError("Recording archive has duplicate part numbers")
                parts[index] = entry
                parents.add(name.parent)
        if not parts or len(parents) != 1:
            raise TranscriptionError("Expected one series of part_N.webm recording fragments")
        result = []
        for position, index in enumerate(sorted(parts)):
            entry = parts[index]
            # Never extract archive paths. Only generated names enter the work folder.
            target = directory / f"part_{position:04d}.webm"
            remaining = entry.file_size
            with archive.open(entry) as source, target.open("xb") as output:
                while chunk := source.read(min(1024 * 1024, remaining + 1)):
                    remaining -= len(chunk)
                    if remaining < 0:
                        raise TranscriptionError("Recording archive member exceeds its declared size")
                    output.write(chunk)
            if remaining:
                raise TranscriptionError("Recording archive member is incomplete")
            with target.open("rb") as extracted:
                if extracted.read(4) != b"\x1a\x45\xdf\xa3":
                    raise TranscriptionError("Expected complete WebM fragments with EBML headers")
            result.append(target)
        return result


def transcribe(audio: Path, model: Path, language: str = "auto") -> str:
    """Return timestamped text with whisper.cpp's neutral stereo speaker labels.

    ``model`` must be an existing whisper.cpp GGML model. No model is downloaded.
    A ZIP must contain a single numbered series of complete WebM fragments. These
    are concatenated chronologically, following JimZhang37's export workflow.
    The recording and archive are never modified; intermediates are temporary.
    Stereo labels identify channel energy, not learner/tutor roles or identities.
    """
    audio, model = Path(audio).expanduser().resolve(), Path(model).expanduser().resolve()
    if not audio.is_file() or not model.is_file():
        raise TranscriptionError("Recording and explicit local model must both exist")
    if not 0 < audio.stat().st_size <= MAX_INPUT_BYTES:
        raise TranscriptionError("Recording is empty or exceeds the 2 GiB limit")
    if not re.fullmatch(r"auto|[a-z]{2,3}", language):
        raise TranscriptionError("Use 'auto' or a two/three-letter language code")
    ffmpeg, ffprobe, whisper = (shutil.which(name) for name in ("ffmpeg", "ffprobe", "whisper-cli"))
    if not ffmpeg or not ffprobe or not whisper:
        raise TranscriptionError("Local transcription requires ffmpeg, ffprobe and whisper-cli on PATH")
    with tempfile.TemporaryDirectory(prefix="preply-asr-") as temporary:
        directory = Path(temporary)
        wav = directory / "audio.wav"
        input_args = ["-protocol_whitelist", "file,pipe"]
        try:
            if audio.suffix.lower() == ".zip":
                parts = _archive_parts(audio, directory)
                listing = directory / "parts.txt"
                listing.write_text("".join(f"file '{part.name}'\n" for part in parts))
                input_args += ["-f", "concat", "-safe", "1", "-i", str(listing)]
            else:
                if audio.suffix.lower() not in FORMATS:
                    raise TranscriptionError("Unsupported local recording format")
                # Force a media demuxer so a disguised playlist cannot read other files.
                input_args += ["-f", FORMATS[audio.suffix.lower()], "-i", str(audio)]
            probe = directory / "channels.txt"
            _run([ffprobe, "-v", "error", *input_args, "-select_streams", "a:0",
                  "-show_entries", "stream=channels", "-of", "csv=p=0", "-o", str(probe)],
                 directory, timeout=60)
            channels = int(probe.read_text().strip())
            stereo = channels == 2
            command = [ffmpeg, "-nostdin", "-v", "error", *input_args,
                       "-map", "0:a:0", "-vn", "-t", str(MAX_DURATION_SECONDS + 1),
                       "-ar", "16000", "-ac", "2" if stereo else "1",
                       "-c:a", "pcm_s16le", str(wav)]
            _run(command, directory, timeout=600)
            with wave.open(str(wav), "rb") as decoded:
                duration = decoded.getnframes() / decoded.getframerate()
            if not 0 < duration <= MAX_DURATION_SECONDS:
                raise TranscriptionError("Recording must be nonempty and at most four hours")
            destination = directory / "transcript"
            _run([whisper, "--model", str(model), "--file", str(wav),
                  "--language", language, "--output-srt", "--output-file", str(destination)]
                 + (["--diarize"] if stereo else []),
                 directory, timeout=7200)
            text = destination.with_suffix(".srt").read_text(encoding="utf-8-sig")
        except (OSError, ValueError, EOFError, wave.Error, zipfile.BadZipFile, RuntimeError) as exc:
            if isinstance(exc, TranscriptionError):
                raise
            raise TranscriptionError(f"Could not process local recording: {type(exc).__name__}") from exc
        lines = []
        for block in re.split(r"\n\s*\n", text.strip()):
            rows = block.strip().splitlines()
            if len(rows) >= 3 and re.fullmatch(r"\d{2,}:\d{2}:\d{2},\d{3} --> \d{2,}:\d{2}:\d{2},\d{3}", rows[1]):
                content = " ".join(rows[2:]).strip()
                if content:
                    lines.append(f"[{rows[1].replace(',', '.')}] {content}")
            elif block.strip():
                raise TranscriptionError("Local recognizer produced malformed timestamped text")
        if not lines:
            raise TranscriptionError("Local recognizer produced no timestamped speech")
        source = "Source: locally generated transcription (whisper.cpp)\n"
        if stereo:
            source += ("Speaker labels are stereo channel estimates, not identities or learner/tutor roles. "
                       "(speaker 0) and (speaker 1) refer to channels; (speaker ?) is uncertain. "
                       "Mixed or duplicated voices can make these labels unreliable.\n")
        return source + "\n" + "\n".join(lines) + "\n"
