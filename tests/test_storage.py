from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import hashlib
import json
import zipfile
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from preply_mcp.config import Config, PreplyError
from preply_mcp.service import PreplyService
from preply_mcp.storage import ArtifactBatch, lesson_id, saved_audio


URL = "https://preply.com/edu/lesson-insights/123"


def export(cache, title="English conversation", kind="audio", url=URL, lesson_date=None,
           content=b"original recording", details=None):
    with ArtifactBatch(cache, url, kind, title, lesson_date) as batch:
        (batch.staging / "recording.zip").write_bytes(content)
        return batch.commit("fixture", details=details)


def test_versions_titles_and_collision_suffixes(tmp_path, monkeypatch):
    class FrozenTime(datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2026, 12, 2, 10, 11, 12, tzinfo=timezone.utc)
    monkeypatch.setattr("preply_mcp.storage.datetime", FrozenTime)
    first = export(tmp_path)
    second = export(tmp_path, "New lesson title", content=b"updated recording")
    a, b = Path(first["manifest_path"]), Path(second["manifest_path"])
    assert a.parent.parent == b.parent.parent == tmp_path / "English conversation [123]"
    assert a.parent.name == "Audio - 2026-12-02 10-11-12 UTC"
    assert b.parent.name == "Audio - 2026-12-02 10-11-12 UTC (2)"
    assert a.read_bytes() != b.read_bytes()
    assert second["lesson_title"] == "New lesson title"
    reverted = export(tmp_path)
    assert Path(reverted["manifest_path"]).parent.name.endswith(" (3)")
    assert export(tmp_path) == reverted
    for kind, label in [("insights", "Lesson Insights"), ("transcript", "Preply transcript"),
                        ("local-transcript", "Whisper transcript")]:
        result = export(tmp_path, kind=kind)
        assert Path(result["manifest_path"]).parent.name == label + " - 2026-12-02 10-11-12 UTC"


def test_concurrent_identical_publication_reuses_one_version(tmp_path):
    cache = tmp_path / "new" / "cache"
    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(lambda number: export(cache, f"Title {number}"), range(16)))
    manifests = [Path(result["manifest_path"]) for result in results]
    assert len(set(manifests)) == 1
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
    latest = export(tmp_path, content=b"updated recording")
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


def test_reuse_ignores_capture_and_presentation_metadata(tmp_path):
    first = export(tmp_path, lesson_date="2026-12-01")
    second = export(tmp_path, title="Updated title", lesson_date="2026-12-02")
    assert second == first
    assert len(list(tmp_path.glob("*/*/manifest.json"))) == 1
    assert not list(tmp_path.glob(".pending-*"))


def test_changed_content_then_reverted_content_creates_a_new_current_version(tmp_path):
    first = export(tmp_path)
    different = export(tmp_path, content=b"different recording")
    replacement = export(tmp_path)
    assert replacement["manifest_path"] not in {first["manifest_path"], different["manifest_path"]}
    assert export(tmp_path) == replacement


@pytest.mark.parametrize("field", ["source", "model_filename", "audio_manifest_path", "method_detail"])
def test_material_provenance_preserves_versions(tmp_path, field):
    first = export(tmp_path, details={field: "original"})
    second = export(tmp_path, details={field: "changed"})
    assert second["manifest_path"] != first["manifest_path"]
    reverted = export(tmp_path, details={field: "original"})
    assert reverted["manifest_path"] not in {first["manifest_path"], second["manifest_path"]}
    assert export(tmp_path, details={field: "original"}) == reverted


def test_reuse_checks_every_artifact(tmp_path):
    def insights(text):
        with ArtifactBatch(tmp_path, URL, "insights") as batch:
            (batch.staging / "insights.txt").write_text("same text")
            (batch.staging / "insights.html").write_text(text)
            return batch.commit("fixture")
    first = insights("original html")
    assert insights("original html") == first
    assert insights("changed html")["manifest_path"] != first["manifest_path"]
    Path(first["files"][1]["path"]).write_text("tampered text")
    assert insights("original html")["manifest_path"] != first["manifest_path"]


def recording_zip(path, *, year=2025, content=b"audio samples", name="recording.mp3", compression=zipfile.ZIP_STORED):
    with zipfile.ZipFile(path, "w", compression=compression) as archive:
        info = zipfile.ZipInfo(name, date_time=(year, 1, 1, 0, 0, 0))
        info.compress_type = compression
        archive.writestr(info, content)
        archive.comment = str(year).encode()
    return path.read_bytes()


def test_audio_zip_reuse_compares_content_and_returns_preserved_hash(tmp_path):
    first_bytes = recording_zip(tmp_path / "first.zip")
    second_bytes = recording_zip(tmp_path / "second.zip", year=2026, compression=zipfile.ZIP_DEFLATED)
    assert first_bytes != second_bytes
    first = export(tmp_path / "exports", content=first_bytes)
    second = export(tmp_path / "exports", content=second_bytes)
    assert second == first
    preserved = Path(second["files"][0]["path"]).read_bytes()
    assert preserved == first_bytes
    assert second["files"][0]["sha256"] == hashlib.sha256(preserved).hexdigest()
    assert not list((tmp_path / "exports").glob(".pending-*"))


@pytest.mark.parametrize("change", [{"content": b"changed samples"}, {"name": "different.mp3"}])
def test_changed_audio_zip_members_preserve_versions(tmp_path, change):
    first = export(tmp_path / "exports", content=recording_zip(tmp_path / "first.zip"))
    second = export(tmp_path / "exports", content=recording_zip(tmp_path / "second.zip", **change))
    assert first["manifest_path"] != second["manifest_path"]


@pytest.mark.parametrize("limit", ["ZIP_COMPARE_MAX_BYTES", "ZIP_COMPARE_MAX_MEMBERS"])
def test_zip_comparison_limits_preserve_distinct_downloads(tmp_path, monkeypatch, limit):
    monkeypatch.setattr("preply_mcp.storage." + limit, 0)
    first = export(tmp_path / "exports", content=recording_zip(tmp_path / "first.zip"))
    second = export(tmp_path / "exports", content=recording_zip(tmp_path / "second.zip", year=2026))
    assert first["manifest_path"] != second["manifest_path"]


def test_unsupported_zip_compression_preserves_distinct_downloads(tmp_path):
    first = export(tmp_path / "exports", content=recording_zip(tmp_path / "first.zip", compression=zipfile.ZIP_BZIP2))
    second = export(tmp_path / "exports", content=recording_zip(tmp_path / "second.zip", year=2026, compression=zipfile.ZIP_BZIP2))
    assert first["manifest_path"] != second["manifest_path"]


def test_reuse_skips_corrupt_latest_version(tmp_path):
    first = export(tmp_path)
    latest = export(tmp_path, content=b"changed recording")
    Path(latest["files"][0]["path"]).write_bytes(b"tampered recording")
    assert export(tmp_path) == first
