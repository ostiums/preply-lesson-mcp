from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import json
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from preply_mcp.config import Config, PreplyError
from preply_mcp.service import PreplyService
from preply_mcp.storage import ArtifactBatch, lesson_id, saved_audio


URL = "https://preply.com/edu/lesson-insights/123"


def export(cache, title="English conversation", kind="audio", url=URL, lesson_date=None):
    with ArtifactBatch(cache, url, kind, title, lesson_date) as batch:
        (batch.staging / "recording.zip").write_bytes(b"original recording")
        return batch.commit("fixture")


def test_versions_titles_and_collision_suffixes(tmp_path, monkeypatch):
    class FrozenTime(datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2026, 12, 2, 10, 11, 12, tzinfo=timezone.utc)
    monkeypatch.setattr("preply_mcp.storage.datetime", FrozenTime)
    first = export(tmp_path)
    second = export(tmp_path, "New lesson title")
    a, b = Path(first["manifest_path"]), Path(second["manifest_path"])
    assert a.parent.parent == b.parent.parent == tmp_path / "English conversation [123]"
    assert a.parent.name == "Audio - 2026-12-02 10-11-12 UTC"
    assert b.parent.name == "Audio - 2026-12-02 10-11-12 UTC (2)"
    assert a.read_bytes() != b.read_bytes()
    assert second["lesson_title"] == "New lesson title"
    for kind, label in [("insights", "Lesson Insights"), ("transcript", "Preply transcript"),
                        ("local-transcript", "Whisper transcript")]:
        result = export(tmp_path, kind=kind)
        assert Path(result["manifest_path"]).parent.name == label + " - 2026-12-02 10-11-12 UTC"


def test_concurrent_publication_keeps_one_lesson_and_every_version(tmp_path):
    cache = tmp_path / "new" / "cache"
    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(lambda number: export(cache, f"Title {number}"), range(16)))
    manifests = [Path(result["manifest_path"]) for result in results]
    assert len(set(manifests)) == 16
    assert len({path.parent.parent for path in manifests}) == 1
    for result in results:
        assert Path(result["files"][0]["path"]).read_bytes() == b"original recording"
        assert json.loads(Path(result["manifest_path"]).read_text())["lesson_title"] == result["lesson_title"]
    assert not list(cache.glob(".pending-*"))


@pytest.mark.parametrize("title", ["../ Outside / evil\\path:\x00", " . ", "🌍" * 200])
def test_bounded_safe_components(tmp_path, title):
    url = "https://preply.com/edu/lesson-insights/" + "%2F%2E%2E%5C" * 100
    result = export(tmp_path, title, url=url)
    path = Path(result["manifest_path"])
    assert path.resolve().is_relative_to(tmp_path.resolve())
    assert len(path.parent.parent.name.encode()) <= 187
    assert len(lesson_id(url).encode()) <= 64
    assert not any(char in path.parent.parent.name for char in "/\\:\x00")
    if title == " . ":
        assert path.parent.parent.name.startswith("Lesson [")


def test_symlink_lesson_folder_and_staged_file_are_rejected(tmp_path):
    cache, outside = tmp_path / "cache", tmp_path / "outside"
    cache.mkdir()
    outside.mkdir()
    (cache / "English conversation [123]").symlink_to(outside, target_is_directory=True)
    with pytest.raises(PreplyError, match="symlink"):
        export(cache)
    assert list(outside.iterdir()) == []
    with ArtifactBatch(cache, URL, "audio") as batch:
        (batch.staging / "recording.zip").symlink_to(outside)
        with pytest.raises(PreplyError, match="artifact type"):
            batch.commit("fixture")


def test_audio_reuse_verifies_hash_and_ignores_pending_and_symlinks(tmp_path):
    older = export(tmp_path)
    latest = export(tmp_path)
    assert saved_audio(tmp_path, URL)["manifest_path"] == latest["manifest_path"]
    Path(latest["files"][0]["path"]).write_bytes(b"tampered recording")
    assert saved_audio(tmp_path, URL)["manifest_path"] == older["manifest_path"]
    with ArtifactBatch(tmp_path, URL, "audio") as pending:
        (pending.staging / "manifest.json").write_text(json.dumps(latest["provenance"]))
        (pending.staging / "recording.zip").write_bytes(b"original recording")
        audio = Path(older["files"][0]["path"])
        outside = tmp_path / "outside.zip"
        audio.rename(outside)
        audio.symlink_to(outside)
        assert saved_audio(tmp_path, URL) is None
    assert saved_audio(tmp_path, URL.replace("123", "different")) is None


def test_legacy_audio_is_reusable_with_or_without_title(tmp_path):
    result = export(tmp_path)
    directory = Path(result["manifest_path"]).parent
    legacy = tmp_path / "old-hash-audio-random"
    directory.rename(legacy)
    assert saved_audio(tmp_path, URL)["manifest_path"] == str(legacy / "manifest.json")
    manifest = json.loads((legacy / "manifest.json").read_text())
    del manifest["lesson_title"]
    del manifest["lesson_date"]
    (legacy / "manifest.json").write_text(json.dumps(manifest))
    assert saved_audio(tmp_path, URL)["lesson_title"] == "Lesson"
    assert saved_audio(tmp_path, URL)["lesson_date"] is None


async def test_whisper_reuses_verified_audio_and_title(tmp_path, monkeypatch):
    audio = export(tmp_path / "exports", lesson_date="2026-12-01")
    model = tmp_path / "model.bin"
    model.write_bytes(b"model")
    monkeypatch.setenv("PREPLY_WHISPER_MODEL", str(model))
    monkeypatch.setattr("preply_mcp.transcribe.transcribe", lambda *args: "Recognized speech")
    service = PreplyService(Config(tmp_path / "profile", tmp_path / "exports"))
    service.download_audio = AsyncMock(side_effect=AssertionError("Unexpected repeat download"))
    result = await service.transcribe_audio(URL)
    assert result["lesson_title"] == audio["lesson_title"]
    assert result["lesson_date"] == result["provenance"]["lesson_date"] == "2026-12-01"
    assert result["provenance"]["audio_manifest_path"] == audio["manifest_path"]
    assert Path(result["manifest_path"]).parent.name.startswith("Whisper transcript - ")
    assert Path(result["manifest_path"]).parent.parent == Path(audio["manifest_path"]).parent.parent


@pytest.mark.parametrize("value,expected", [("2026-12-01", "2026-12-01"), (None, None),
    ("2026-02-30", None), ("20261201", None), ("../../outside", None), (123, None)])
def test_lesson_date_prefix_validation_and_existing_folder_stability(tmp_path, value, expected):
    first = export(tmp_path, lesson_date=value)
    prefix = expected + " - " if expected else ""
    assert Path(first["manifest_path"]).parent.parent.name == prefix + "English conversation [123]"
    assert first["lesson_date"] == first["provenance"]["lesson_date"] == expected
    assert saved_audio(tmp_path, URL)["lesson_date"] == expected
    second = export(tmp_path, lesson_date="2026-11-25")
    assert Path(second["manifest_path"]).parent.parent == Path(first["manifest_path"]).parent.parent
