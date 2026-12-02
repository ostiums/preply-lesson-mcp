from datetime import date, datetime, timezone
import fcntl
import hashlib
import json
import os
from pathlib import Path
import shutil
import tempfile
import re
import unicodedata
import zipfile
import zlib
from urllib.parse import unquote, urlsplit

from .config import PreplyError
from .transcribe import FORMATS


def private_directory(path: Path) -> None:
    path = path.absolute()
    if any(parent.is_symlink() for parent in (path, *path.parents)):
        raise PreplyError("Profile and export paths must not contain symlinks.")
    missing = []
    current = path
    while not current.exists():
        missing.append(current)
        current = current.parent
    for directory in reversed(missing):
        directory.mkdir(mode=0o700, exist_ok=True)
        if directory.is_symlink() or not directory.is_dir():
            raise PreplyError("Profile and export paths must not contain symlinks.")
    if not path.is_dir():
        raise PreplyError("Profile/export path is not a directory.")
    path.chmod(0o700)


def prepare_profile(profile_dir: Path) -> None:
    home = Path.home()
    normal_profiles = [home / "Library/Application Support/Google/Chrome",
                       home / "Library/Application Support/Chromium",
                       home / ".config/google-chrome", home / ".config/chromium"]
    profile = profile_dir.resolve()
    if any(profile == root or root in profile.parents or profile in root.parents for root in normal_profiles):
        raise PreplyError("Use a dedicated Preply profile outside the normal Chrome/Chromium user data directory.")
    private_directory(profile_dir)


EXPORT_LABELS = {"audio": "Audio", "insights": "Lesson Insights",
                 "transcript": "Preply transcript", "local-transcript": "Whisper transcript"}


def safe_component(value: str, max_bytes: int, fallback: str) -> str:
    value = unicodedata.normalize("NFC", value)
    value = "".join(" " if unicodedata.category(char).startswith("C") or char in '/\\:<>"|?*[]' else char
                    for char in value)
    value = re.sub(r"\s+", " ", value).strip(" .")
    return value.encode("utf-8")[:max_bytes].decode("utf-8", errors="ignore").rstrip(" .") or fallback


def lesson_id(lesson_url: str) -> str:
    raw = unquote(urlsplit(lesson_url).path).rstrip("/").rsplit("/", 1)[-1]
    clean = safe_component(raw, 64, "lesson")
    if clean != raw:
        clean = safe_component(raw, 47, "lesson") + "-" + hashlib.sha256(raw.encode()).hexdigest()[:16]
    return clean


def valid_lesson_date(value: object) -> str | None:
    if isinstance(value, str) and re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value):
        try:
            return date.fromisoformat(value).isoformat()
        except ValueError:
            pass
    return None


def export_result(manifest_path: Path, manifest: dict) -> dict:
    url = manifest["lesson_url"]
    return {"status": "ok", "kind": manifest["kind"], "lesson_url": url,
            "lesson_title": manifest.get("lesson_title") or "Lesson", "lesson_id": lesson_id(url),
            "lesson_date": valid_lesson_date(manifest.get("lesson_date")),
            "manifest_path": str(manifest_path), "provenance": manifest,
            "files": [{**entry, "path": str(manifest_path.parent / entry["name"])} for entry in manifest["files"]]}


def saved_audio(cache: Path, lesson_url: str) -> dict | None:
    """Reuse a complete, verified recording, including exports in the old flat layout."""
    if not cache.exists():
        return None
    private_directory(cache)
    candidates = []
    for path in (*cache.glob("*/manifest.json"), *cache.glob("*/*/manifest.json")):
        try:
            if (any(part.startswith(".") for part in path.relative_to(cache).parts)
                    or any(parent.is_symlink() for parent in (path, *path.parents))):
                continue
            manifest = json.loads(path.read_text())
            if (not isinstance(manifest, dict) or manifest.get("lesson_url") != lesson_url or manifest.get("kind") != "audio"
                    or not isinstance(manifest.get("lesson_title", ""), str)):
                continue
            captured = datetime.fromisoformat(manifest["captured_at"])
            if captured.tzinfo is None:
                continue
            candidates.append((captured, path, manifest))
        except (OSError, ValueError, KeyError, TypeError):
            continue
    for _, path, manifest in sorted(candidates, key=lambda candidate: candidate[0], reverse=True):
        try:
            files = manifest["files"]
            if not isinstance(files, list) or len(files) != 1:
                continue
            entry = files[0]
            name = entry["name"]
            if not isinstance(name, str) or name in {".", ".."} or Path(name).name != name or "\\" in name:
                continue
            audio = path.parent / name
            if audio.suffix.lower() not in {".zip", *FORMATS} or not audio.is_file() or audio.is_symlink():
                continue
            if not 0 < audio.stat().st_size == entry["bytes"]:
                continue
            with audio.open("rb") as stream:
                digest = hashlib.file_digest(stream, "sha256").hexdigest()
            if digest != entry["sha256"]:
                continue
            return export_result(path, manifest)
        except (OSError, ValueError, KeyError, TypeError):
            continue
    return None


# ZIP timestamps, compression and container metadata do not change the recording.
ZIP_COMPARE_MAX_BYTES = 512 * 1024 * 1024
ZIP_COMPARE_MAX_MEMBERS = 1024


def zip_content(path: Path) -> list[tuple[str, str]] | None:
    try:
        if path.stat().st_size > ZIP_COMPARE_MAX_BYTES:
            return None
        with zipfile.ZipFile(path) as archive:
            members = archive.infolist()
            if (len(members) > ZIP_COMPARE_MAX_MEMBERS
                    or sum(member.file_size for member in members) > ZIP_COMPARE_MAX_BYTES
                    or len({member.filename for member in members}) != len(members)
                    or any(member.flag_bits & 1 or member.compress_type not in
                           {zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED} for member in members)):
                return None
            remaining = ZIP_COMPARE_MAX_BYTES
            contents = []
            for member in members:
                digest = hashlib.sha256()
                with archive.open(member) as stream:
                    while chunk := stream.read(min(1024 * 1024, remaining + 1)):
                        remaining -= len(chunk)
                        if remaining < 0:
                            return None
                        digest.update(chunk)
                contents.append((member.filename, digest.hexdigest()))
            return sorted(contents)
    except (OSError, ValueError, RuntimeError, NotImplementedError, zipfile.BadZipFile,
            zipfile.LargeZipFile, EOFError, zlib.error):
        return None


def matching_export(lesson: Path, manifest: dict, staging: Path) -> dict | None:
    # These fields describe capture/presentation, rather than the source or output.
    ignored = {"captured_at", "files", "lesson_title", "lesson_date", "lesson_id",
               "original_filename", "expanded_controls", "note", "archive_members", "audio_members"}
    provenance = {key: value for key, value in manifest.items() if key not in ignored}
    candidates = []
    for path in lesson.glob("*/manifest.json"):
        try:
            if path.is_symlink() or path.parent.is_symlink() or path.parent.name.startswith("."):
                continue
            previous = json.loads(path.read_text())
            if (not isinstance(previous, dict) or previous.get("lesson_url") != manifest["lesson_url"]
                    or previous.get("kind") != manifest["kind"]):
                continue
            captured = datetime.fromisoformat(previous["captured_at"])
            if captured.tzinfo is not None:
                version = re.search(r" \(([0-9]+)\)$", path.parent.name)
                candidates.append((captured, int(version[1]) if version else 1, path, previous))
        except (OSError, ValueError, KeyError, TypeError):
            continue
    for _, _, path, previous in sorted(candidates, key=lambda candidate: candidate[:2], reverse=True):
        try:
            entries = previous["files"]
            if not isinstance(entries, list):
                continue
            old_files = {}
            for old in entries:
                name = old["name"]
                if (not isinstance(name, str) or name in {".", ".."} or Path(name).name != name
                        or "\\" in name or name in old_files):
                    break
                saved = path.parent / name
                if saved.is_symlink() or not saved.is_file() or saved.stat().st_size != old["bytes"]:
                    break
                with saved.open("rb") as stream:
                    digest = hashlib.file_digest(stream, "sha256").hexdigest()
                if digest != old["sha256"]:
                    break
                old_files[name] = old
            else:
                # Only the latest complete version can be reused: A -> B -> A is a new capture.
                if provenance != {key: value for key, value in previous.items() if key not in ignored}:
                    return None
                if old_files.keys() != {entry["name"] for entry in manifest["files"]}:
                    return None
                for entry in manifest["files"]:
                    name = entry["name"]
                    if old_files[name]["sha256"] == entry["sha256"]:
                        continue
                    if manifest["kind"] != "audio" or Path(name).suffix.lower() != ".zip":
                        return None
                    content = zip_content(staging / name)
                    if content is None or content != zip_content(path.parent / name):
                        return None
                return export_result(path, previous)
        except (OSError, ValueError, KeyError, TypeError):
            continue
    return None


class ArtifactBatch:
    def __init__(self, cache: Path, lesson_url: str, kind: str, lesson_title: str = "Lesson",
                 lesson_date: str | None = None):
        cache = cache.absolute()
        private_directory(cache)
        self.cache = cache
        self.lesson_url = lesson_url
        self.kind = kind
        self.lesson_title = lesson_title.strip() or "Lesson"
        self.lesson_date = valid_lesson_date(lesson_date)
        self.lesson_id = lesson_id(lesson_url)
        if kind not in EXPORT_LABELS:
            raise PreplyError("Unknown export kind.")
        self.staging = Path(tempfile.mkdtemp(prefix=".pending-", dir=cache))

    def __enter__(self) -> "ArtifactBatch":
        return self

    def __exit__(self, exc_type, exc_value, traceback) -> None:
        self.close()

    def commit(self, method: str, *, original_filename: str | None = None,
               details: dict | None = None) -> dict:
        files = []
        for path in sorted(self.staging.iterdir()):
            if not path.is_file() or path.is_symlink():
                raise PreplyError("Unexpected artifact type.")
            path.chmod(0o600)
            with path.open("rb") as stream:
                digest = hashlib.file_digest(stream, "sha256").hexdigest()
            files.append({"name": path.name, "bytes": path.stat().st_size, "sha256": digest})
        captured = datetime.now(timezone.utc)
        manifest = {
            "schema_version": 1, "lesson_url": self.lesson_url, "kind": self.kind,
            "captured_at": captured.isoformat(), "method": method,
            "original_filename": original_filename, "files": files, **(details or {}),
            "lesson_title": self.lesson_title, "lesson_id": self.lesson_id, "lesson_date": self.lesson_date,
        }
        manifest_path = self.staging / "manifest.json"
        manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n")
        manifest_path.chmod(0o600)
        for path in self.staging.iterdir():
            with path.open("rb") as stream:
                os.fsync(stream.fileno())
        private_directory(self.cache)
        lock_fd = os.open(self.cache / ".exports.lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
        try:
            fcntl.flock(lock_fd, fcntl.LOCK_EX)
            suffix = f" [{self.lesson_id}]"
            matches = sorted(path for path in self.cache.iterdir() if path.name.endswith(suffix))
            if len(matches) > 1:
                raise PreplyError("Several export folders match this lesson ID. Keep one lesson folder before exporting again.")
            prefix = self.lesson_date + " - " if self.lesson_date else ""
            lesson = matches[0] if matches else self.cache / (prefix + safe_component(self.lesson_title, 120, "Lesson") + suffix)
            private_directory(lesson)
            existing = matching_export(lesson, manifest, self.staging)
            if existing is not None:
                return existing
            lesson_fd = os.open(lesson, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            try:
                stem = f"{EXPORT_LABELS[self.kind]} - {captured.strftime('%Y-%m-%d %H-%M-%S UTC')}"
                name, index = stem, 1
                while True:
                    try:
                        os.stat(name, dir_fd=lesson_fd, follow_symlinks=False)
                    except FileNotFoundError:
                        break
                    index += 1
                    name = f"{stem} ({index})"
                os.rename(self.staging, name, dst_dir_fd=lesson_fd)
                target = lesson / name
            finally:
                os.close(lesson_fd)
        finally:
            os.close(lock_fd)
        return export_result(target / "manifest.json", manifest)

    def close(self) -> None:
        if self.staging.exists():
            shutil.rmtree(self.staging)
