import stat
import subprocess
import tempfile
import unittest
import wave
import zipfile
from pathlib import Path
from unittest.mock import patch

from preply_mcp.transcribe import TranscriptionError, _archive_parts, transcribe


class TranscribeTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.directory = Path(self.temporary.name)
        self.audio = self.directory / "recording.wav"
        self.audio.write_bytes(b"recording")
        self.model = self.directory / "model.bin"
        self.model.write_bytes(b"model")
        self.channels = 1
        self.srt = "1\n00:00:00,000 --> 00:00:01,000\nHello there.\n\n"

    def archive(self, entries):
        archive = self.directory / "recording.zip"
        with zipfile.ZipFile(archive, "w") as output:
            for name, value in entries:
                output.writestr(name, value)
        destination = self.directory / "extracted"
        destination.mkdir()
        return archive, destination

    def test_zip_parts_are_numeric_and_original_is_unchanged(self):
        archive, destination = self.archive([
            ("lesson/part_10.webm", b"\x1a\x45\xdf\xa3tenth"),
            ("lesson/part_2.webm", b"\x1a\x45\xdf\xa3second"),
        ])
        original = archive.read_bytes()
        parts = _archive_parts(archive, destination)
        self.assertEqual([part.read_bytes() for part in parts], [b"\x1a\x45\xdf\xa3second", b"\x1a\x45\xdf\xa3tenth"])
        self.assertEqual(archive.read_bytes(), original)

    def test_zip_traversal_is_rejected_before_extraction(self):
        archive, destination = self.archive([
            ("part_1.webm", b"audio"), ("../escaped.webm", b"unsafe"),
        ])
        with self.assertRaisesRegex(TranscriptionError, "Unsafe"):
            _archive_parts(archive, destination)
        self.assertEqual(list(destination.iterdir()), [])

    def test_zip_symlinks_are_rejected(self):
        link = zipfile.ZipInfo("part_1.webm")
        link.create_system = 3
        link.external_attr = (stat.S_IFLNK | 0o777) << 16
        archive, destination = self.archive([(link, b"/etc/passwd")])
        with self.assertRaisesRegex(TranscriptionError, "Unsafe"):
            _archive_parts(archive, destination)

    def test_zip_disguised_playlist_is_rejected(self):
        archive, destination = self.archive([("part_1.webm", b"#EXTM3U\n/etc/passwd")])
        with self.assertRaisesRegex(TranscriptionError, "complete WebM"):
            _archive_parts(archive, destination)

    def test_zip_duplicate_numbers_are_ambiguous(self):
        archive, destination = self.archive([
            ("part_1.webm", b"one"), ("part_01.webm", b"another"),
        ])
        with self.assertRaisesRegex(TranscriptionError, "duplicate"):
            _archive_parts(archive, destination)

    def test_zip_multiple_series_are_ambiguous(self):
        archive, destination = self.archive([
            ("one/part_1.webm", b"one"), ("two/part_2.webm", b"two"),
        ])
        with self.assertRaisesRegex(TranscriptionError, "one series"):
            _archive_parts(archive, destination)

    def test_zip_uncompressed_size_is_bounded(self):
        archive, destination = self.archive([("part_1.webm", b"too large")])
        with patch("preply_mcp.transcribe.MAX_INPUT_BYTES", 2):
            with self.assertRaisesRegex(TranscriptionError, "size limit"):
                _archive_parts(archive, destination)

    def fake_run(self, command, **kwargs):
        if command[0] == "ffprobe":
            Path(command[-1]).write_text(str(self.channels))
        elif command[0] == "ffmpeg":
            with wave.open(command[-1], "wb") as output:
                channels = int(command[command.index("-ac") + 1])
                output.setnchannels(channels)
                output.setsampwidth(2)
                output.setframerate(16000)
                output.writeframes(b"\0\0" * 16000 * channels)
        else:
            destination = Path(command[command.index("--output-file") + 1])
            destination.with_suffix(".srt").write_text(
                self.srt, encoding="utf-8"
            )
        return subprocess.CompletedProcess(command, 0)

    @patch("preply_mcp.transcribe.shutil.which", side_effect=lambda name: name)
    def test_timestamp_source_and_no_original_changes(self, _):
        original = self.audio.read_bytes()
        with patch("preply_mcp.transcribe.subprocess.run", side_effect=self.fake_run) as runner:
            result = transcribe(self.audio, self.model, "en")
        self.assertEqual(result, "Source: locally generated transcription (whisper.cpp)\n\n"
                         "[00:00:00.000 --> 00:00:01.000] Hello there.\n")
        self.assertEqual(self.audio.read_bytes(), original)
        self.assertEqual(self.model.read_bytes(), b"model")
        self.assertNotIn("speaker", result.lower())
        for call in runner.call_args_list:
            self.assertNotIn("shell", call.kwargs)
        self.assertNotIn("--diarize", runner.call_args_list[-1].args[0])

    @patch("preply_mcp.transcribe.shutil.which", side_effect=lambda name: name)
    def test_stereo_keeps_whisper_speaker_markers_and_uncertainty(self, _):
        self.channels = 2
        self.srt = ("1\n00:00:00,000 --> 00:00:01,000\n(speaker 0) Hello.\n\n"
                    "2\n00:00:01,000 --> 00:00:02,000\n(speaker 1) Hi.\n\n"
                    "3\n00:00:02,000 --> 00:00:03,000\n(speaker ?) Together.\n\n")
        with patch("preply_mcp.transcribe.subprocess.run", side_effect=self.fake_run) as runner:
            result = transcribe(self.audio, self.model, "en")
        self.assertIn("--diarize", runner.call_args_list[-1].args[0])
        self.assertIn("[00:00:00.000 --> 00:00:01.000] (speaker 0) Hello.", result)
        self.assertIn("[00:00:01.000 --> 00:00:02.000] (speaker 1) Hi.", result)
        self.assertIn("[00:00:02.000 --> 00:00:03.000] (speaker ?) Together.", result)
        self.assertIn("not identities or learner/tutor roles", result)
        self.assertIn("(speaker ?) is uncertain", result)

    @patch("preply_mcp.transcribe.shutil.which", side_effect=lambda name: name)
    def test_multichannel_downmix_stays_mono_without_speaker_labels(self, _):
        self.channels = 6
        with patch("preply_mcp.transcribe.subprocess.run", side_effect=self.fake_run) as runner:
            result = transcribe(self.audio, self.model)
        probe, decoder, recognizer = [call.args[0] for call in runner.call_args_list]
        self.assertEqual(probe[probe.index("-f") + 1], "wav")
        self.assertEqual(probe[probe.index("-protocol_whitelist") + 1], "file,pipe")
        self.assertEqual(decoder[decoder.index("-ac") + 1], "1")
        self.assertNotIn("--diarize", recognizer)
        self.assertNotIn("speaker", result.lower())

    def test_missing_model_and_option_like_language_are_rejected(self):
        for model, language in [(self.directory / "missing", "auto"),
                                (self.model, "--translate")]:
            with self.assertRaises(TranscriptionError):
                transcribe(self.audio, model, language)

    @patch("preply_mcp.transcribe.shutil.which", side_effect=lambda name: name)
    def test_external_failure_has_clear_error(self, _):
        with patch("preply_mcp.transcribe.subprocess.run",
                   side_effect=subprocess.TimeoutExpired("ffprobe", 60)):
            with self.assertRaisesRegex(TranscriptionError, "ffprobe failed: TimeoutExpired"):
                transcribe(self.audio, self.model)


if __name__ == "__main__":
    unittest.main()
