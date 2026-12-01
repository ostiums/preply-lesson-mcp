from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import shutil
import tempfile
from uuid import uuid4

from .config import PreplyError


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
        directory.mkdir(mode=0o700)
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


class ArtifactBatch:
    def __init__(self, cache: Path, lesson_url: str, kind: str):
        cache = cache.absolute()
        private_directory(cache)
        self.cache = cache
        self.lesson_url = lesson_url
        self.kind = kind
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
            digest = hashlib.sha256()
            with path.open("rb") as stream:
                for block in iter(lambda: stream.read(1024 * 1024), b""):
                    digest.update(block)
            files.append({"name": path.name, "bytes": path.stat().st_size, "sha256": digest.hexdigest()})
        manifest = {
            "schema_version": 1, "lesson_url": self.lesson_url, "kind": self.kind,
            "captured_at": datetime.now(timezone.utc).isoformat(), "method": method,
            "original_filename": original_filename, "files": files, **(details or {}),
        }
        manifest_path = self.staging / "manifest.json"
        manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n")
        manifest_path.chmod(0o600)
        for path in self.staging.iterdir():
            with path.open("rb") as stream:
                os.fsync(stream.fileno())
        lesson_key = hashlib.sha256(self.lesson_url.encode()).hexdigest()[:16]
        target = self.cache / f"{lesson_key}-{self.kind}-{uuid4().hex[:12]}"
        os.replace(self.staging, target)
        return {"status": "ok", "kind": self.kind, "lesson_url": self.lesson_url,
                "manifest_path": str(target / "manifest.json"),
                "files": [{**file, "path": str(target / file["name"])} for file in files],
                "provenance": manifest}

    def close(self) -> None:
        if self.staging.exists():
            shutil.rmtree(self.staging)
