from contextlib import contextmanager
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import io
import json
import os
from pathlib import Path
import stat
import sys
from threading import Thread
import zipfile

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
import pytest

from preply_mcp.config import Config, PreplyError
from preply_mcp.storage import ArtifactBatch


class FixtureHandler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        if self.path == "/file/recording.zip":
            data = io.BytesIO()
            with zipfile.ZipFile(data, "w") as archive:
                archive.writestr("part_0.webm", b"fixture-original-audio")
                archive.writestr("part_1.webm", b"fixture-original-audio-part-two")
            return self.send_data(data.getvalue(), "application/zip", "recording.zip")
        if self.path == "/file/transcript.txt":
            return self.send_data(b"Preply original exported transcript\n", "text/plain", "lesson.txt")
        if self.path == "/file/recording.opus":
            return self.send_data(b"OggS fixture-original-opus", "audio/ogg", "recording.opus")
        if self.path == "/file/unsupported.txt":
            return self.send_data(b"This is not a recording.", "text/plain", "unsupported.txt")
        if self.path == "/en/learner-progress/english":
            html = getattr(self, "home_html", None) or '''<nav>Account navigation</nav><main>
            <article><h2>Sample English lesson</h2><a href="/edu/lesson-insights/first?source=progress">View insights</a></article>
            <a href="https://evil.example/lesson-insights/stolen">Malicious offsite lesson</a>
            <button onclick="this.outerHTML='<article><a href=/edu/lesson-insights/no-transcript>Older lesson</a></article>'">Load more</button>
            </main>'''
        elif self.path.startswith("/edu/lesson-insights/"):
            slug = self.path.rsplit("/", 1)[-1]
            transcript = '''<button role="tab" onclick="setTimeout(()=>document.querySelector('[role=tabpanel]').hidden=false, 200)">Transcript</button>
            <section role="tabpanel" aria-label="Transcript" hidden>Teacher: How are you?<br>Student: Well, thank you.</section>'''
            if slug == "export":
                transcript = '<a href="/file/transcript.txt" download>Download transcript</a>'
            elif slug == "no-transcript":
                transcript = ""
            elif slug == "blank-transcript":
                transcript = '<button role="tab" onclick="document.querySelector(\'[role=tabpanel]\').hidden=false">Transcript</button><section role="tabpanel" aria-label="Transcript" hidden></section>'
            elif slug == "visible-transcript":
                transcript = '<section role="tabpanel" aria-label="Transcript"><h2>Transcript</h2>Teacher: Visible original speech.</section>'
            elif slug == "processing-transcript":
                transcript = '<section role="tabpanel" aria-label="Transcript"><h2>Transcript</h2><p>Your transcript is still processing.</p><p>Come back later.</p></section>'
            elif slug == "heading-transcript":
                transcript = '<section role="tabpanel" aria-label="Transcript"><h2>Transcript</h2></section>'
            html = f'''<nav>PRIVATE ACCOUNT NAVIGATION</nav><main>
            <button aria-label="Select Lesson Insights">Sample English lesson</button>
            <h1>Lesson insights</h1><h2>Vocabulary</h2><p>Serendipity</p>
            <button aria-expanded="false" aria-controls="extra" onclick="this.setAttribute('aria-expanded','true'); document.querySelector('#extra').hidden=false">Grammar feedback</button>
            <p id="extra" hidden>Use the present perfect for this sentence.</p>
            <a href="/file/recording.zip" download>Download</a>{transcript}</main>'''
            if slug == "first":
                html = html.replace("<main>", '<section><div><p>English, Tutor</p><p>·</p><div><p data-preply-ds-component="Text"><span>Dec 1, 2025</span>, <span>18:00 – 18:50</span></p></div></div><div role="tablist"><button role="tab">Recap</button></div>').replace("</main>", "</section>")
                audio_link = """<a onclick="document.getElementById('audio-file').click()">download</a>
                <a hidden id="audio-file" href="/file/recording.zip" download></a>"""
                html = html.replace('<a href="/file/recording.zip" download>Download</a>', audio_link)
            if slug == "heading-insights":
                html = '<main><h1>Lesson insights</h1><h2>Vocabulary</h2><button>Download</button></main>'
            elif slug == "processing-insights":
                html = '<main><h1>Lesson insights</h1><p>We are preparing your lesson insights.</p><p>Please wait.</p></main>'
            elif slug == "unsafe-disclosures":
                html = '''<main><h1>Lesson insights</h1><p>Original lesson feedback.</p>
                <button aria-expanded="false" aria-controls="effect" onclick="document.querySelector('#effect').textContent='UNSAFE ACTION CLICKED'">Subscribe</button>
                <p id="effect">Unchanged value.</p>
                <button onclick="document.querySelector('#effect').textContent='GENERIC SHOW MORE CLICKED'">Show more</button>
                <button aria-expanded="false" aria-controls="form" onclick="document.querySelector('#effect').textContent='FORM OPENED'">Vocabulary</button>
                <form id="form" hidden><input name="payment"></form></main>'''
            elif slug == "opus":
                html = '<main><h1>Lesson recording</h1><a href="/file/recording.opus" download>Download</a></main>'
            elif slug == "invalid-audio":
                html = '<main><h1>Lesson recording</h1><a href="/file/unsupported.txt" download>Download</a></main>'
        else:
            self.send_error(404)
            return
        self.send_data(html.encode(), "text/html; charset=utf-8")

    def send_data(self, data, content_type, filename=None):
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        if filename:
            self.send_header("Content-Disposition", f'attachment; filename="{filename}"')
        self.end_headers()
        self.wfile.write(data)


@contextmanager
def fixture_site(home_html=None):
    handler = type("TestFixtureHandler", (FixtureHandler,), {"home_html": home_html})
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}"
    finally:
        server.shutdown()
        thread.join()
        server.server_close()


async def call(session, tool, args):
    response = await session.call_tool(tool, args)
    assert not response.isError, response
    return response.structuredContent or json.loads(response.content[0].text)


def assert_artifacts(result):
    assert result["status"] == "ok"
    manifest_path = Path(result["manifest_path"])
    manifest = json.loads(manifest_path.read_text())
    assert manifest["lesson_url"] == result["lesson_url"]
    assert stat.S_IMODE(manifest_path.stat().st_mode) == 0o600
    assert stat.S_IMODE(manifest_path.parent.stat().st_mode) == 0o700
    assert manifest["captured_at"].endswith("+00:00")
    for artifact in result["files"]:
        path = Path(artifact["path"])
        assert path.stat().st_size == artifact["bytes"]
        assert hashlib.sha256(path.read_bytes()).hexdigest() == artifact["sha256"]
        assert stat.S_IMODE(path.stat().st_mode) == 0o600
    return manifest


async def test_stdio_exports_against_real_browser(tmp_path):
    with fixture_site() as origin:
        params = StdioServerParameters(command=sys.executable,
            args=[str(Path(__file__).with_name("fixture_mcp.py")), origin,
                  str(tmp_path / "profile"), str(tmp_path / "cache")],
            env={**os.environ})
        async with stdio_client(params) as (read, write):
            async with ClientSession(read, write) as session:
                await session.initialize()
                tools = await session.list_tools()
                assert {tool.name for tool in tools.tools} == {"list_lessons", "download_audio", "download_transcript", "download_insights", "transcribe_audio"}
                lessons = await call(session, "list_lessons", {"limit": 10})
                assert lessons["complete"] is True
                assert len(lessons["lessons"]) == 2
                assert lessons["pages_scanned"] == 2
                lesson = lessons["lessons"][0]["lesson_url"]
                audio = await call(session, "download_audio", {"lesson_url": lesson})
                manifest = assert_artifacts(audio)
                assert audio["lesson_title"] == "Sample English lesson"
                assert audio["lesson_date"] == manifest["lesson_date"] == "2025-12-01"
                assert Path(audio["manifest_path"]).parent.parent.name == "2025-12-01 - Sample English lesson [first]"
                assert Path(audio["manifest_path"]).parent.name.startswith("Audio - ")
                assert manifest["audio_members"] == ["part_0.webm", "part_1.webm"]
                with zipfile.ZipFile(audio["files"][0]["path"]) as archive:
                    assert archive.read("part_0.webm") == b"fixture-original-audio"
                transcript = await call(session, "download_transcript", {"lesson_url": lesson})
                assert_artifacts(transcript)
                assert Path(transcript["manifest_path"]).parent.parent == Path(audio["manifest_path"]).parent.parent
                assert Path(transcript["manifest_path"]).parent.name.startswith("Preply transcript - ")
                assert transcript["provenance"]["source"] == "preply-original-transcript"
                text = Path(transcript["files"][0]["path"]).read_text()
                assert "Teacher: How are you?" in text
                assert "Vocabulary" not in text
                already_visible = await call(session, "download_transcript", {"lesson_url": origin + "/edu/lesson-insights/visible-transcript"})
                assert_artifacts(already_visible)
                assert "Visible original speech" in Path(already_visible["files"][0]["path"]).read_text()
                exported = await call(session, "download_transcript", {"lesson_url": origin + "/edu/lesson-insights/export"})
                assert_artifacts(exported)
                assert Path(exported["files"][0]["path"]).read_text() == "Preply original exported transcript\n"
                missing = await call(session, "download_transcript", {"lesson_url": origin + "/edu/lesson-insights/no-transcript"})
                assert missing["status"] == "unavailable" and missing["files"] == []
                blank = await call(session, "download_transcript", {"lesson_url": origin + "/edu/lesson-insights/blank-transcript"})
                assert blank["status"] == "unavailable"
                insights = await call(session, "download_insights", {"lesson_url": lesson})
                assert_artifacts(insights)
                assert [entry["name"] for entry in insights["files"]] == ["insights.txt"]
                repeated = await call(session, "download_insights", {"lesson_url": lesson})
                assert repeated["manifest_path"] == insights["manifest_path"]
                assert insights["lesson_title"] == "Sample English lesson"
                assert Path(insights["manifest_path"]).parent.name.startswith("Lesson Insights - ")
                content = Path(next(file["path"] for file in insights["files"] if file["name"].endswith(".txt"))).read_text()
                assert "Use the present perfect" in content
                assert "PRIVATE ACCOUNT NAVIGATION" not in content
                for kind, slug in [("transcript", "processing-transcript"), ("transcript", "heading-transcript"),
                                   ("insights", "heading-insights"), ("insights", "processing-insights")]:
                    unavailable = await call(session, "download_" + kind, {"lesson_url": origin + "/edu/lesson-insights/" + slug})
                    assert unavailable["status"] == "unavailable", unavailable
                    assert unavailable["files"] == []
                safe = await call(session, "download_insights", {"lesson_url": origin + "/edu/lesson-insights/unsafe-disclosures"})
                safe_text = Path(next(file["path"] for file in safe["files"] if file["name"].endswith(".txt"))).read_text()
                assert safe["provenance"]["expanded_controls"] == 0
                assert "Unchanged value." in safe_text
                assert "UNSAFE ACTION CLICKED" not in safe_text
                assert "GENERIC SHOW MORE CLICKED" not in safe_text
                assert "FORM OPENED" not in safe_text
                opus = await call(session, "download_audio", {"lesson_url": origin + "/edu/lesson-insights/opus"})
                assert_artifacts(opus)
                assert opus["files"][0]["name"] == "recording.opus"
                invalid_audio = await session.call_tool("download_audio", {"lesson_url": origin + "/edu/lesson-insights/invalid-audio"})
                assert invalid_audio.isError
                denied = await session.call_tool("download_audio", {"lesson_url": "https://evil.example/edu/lesson-insights/first"})
                assert denied.isError
    assert not list((tmp_path / "cache").glob(".pending-*"))


@pytest.mark.parametrize("home_html,expected", [
    ('<main><p>Loading</p></main><script>setTimeout(() => {document.querySelector("main").innerHTML = \'<a href="/edu/lesson-insights/first">Delayed lesson</a>\'}, 800)</script>', 1),
    ('<main><h1>Your lessons</h1><p>No lessons yet.</p></main>', 0),
    ('<main><h1>Unrecognized dashboard</h1></main>', None),
])
async def test_home_readiness_and_explicit_empty_state(tmp_path, home_html, expected):
    with fixture_site(home_html) as origin:
        params = StdioServerParameters(command=sys.executable,
            args=[str(Path(__file__).with_name("fixture_mcp.py")), origin,
                  str(tmp_path / "profile"), str(tmp_path / "cache")], env={**os.environ})
        async with stdio_client(params) as (read, write):
            async with ClientSession(read, write) as session:
                await session.initialize()
                response = await session.call_tool("list_lessons", {})
                if expected is None:
                    assert response.isError
                    assert "recognizable lesson links or an explicit empty state" in response.content[0].text
                else:
                    assert not response.isError, response
                    data = response.structuredContent or json.loads(response.content[0].text)
                    assert len(data["lessons"]) == expected
                    assert data["complete"] is True


def test_artifact_batch_removes_unpublished_files_on_error(tmp_path):
    with pytest.raises(RuntimeError, match="export interrupted"):
        with ArtifactBatch(tmp_path / "cache", "https://preply.com/edu/lesson-insights/one", "transcript") as batch:
            (batch.staging / "private.txt").write_text("Private transcript fragment")
            raise RuntimeError("export interrupted")
    assert list((tmp_path / "cache").iterdir()) == []


@pytest.mark.parametrize("url", ["https://evil.example/edu/lesson-insights/1", "http://preply.com/edu/lesson-insights/1",
    "https://preply.com.evil.example/edu/lesson-insights/1", "https://preply.com/en/home",
    "https://preply.com/en/lesson-insights", "https://preply.com/edu/lesson-insights/../home",
    "https://preply.com/edu/lesson-insights/%2e%2e/home", "https://preply.com/edu/lesson-insights/1?next=evil",
    "https://preply.com/edu/lesson-insights/1#foo", "https://u:p@preply.com/edu/lesson-insights/1"])
def test_rejects_nonlesson_urls(tmp_path, url):
    config = Config(tmp_path / "profile", tmp_path / "cache")
    with pytest.raises(PreplyError):
        config.lesson_url(url)

def test_login_rejects_regular_profile_before_launch(tmp_path, monkeypatch):
    from preply_mcp.cli import login
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    normal = tmp_path / "Library/Application Support/Google/Chrome"
    with pytest.raises(PreplyError, match="dedicated"):
        login(Config(normal, tmp_path / "exports"))
    assert not normal.exists()


async def test_lesson_date_uses_visible_metadata_and_browser_day(tmp_path):
    from preply_mcp.browser import browser_page, lesson_date
    async with browser_page(Config(tmp_path / "profile", tmp_path / "cache")) as page:
        await page.evaluate("() => { window.Date = class extends Date { constructor() { super('2027-01-02T12:00:00'); } }; }")
        for markup, expected in [
            ('<span>Dec 1</span>, <span>18:00 – 18:50</span>', "2026-12-01"),
            ('Nov 25, 2025, 19:00 – 19:50', "2025-11-25"),
            ('Jan 2, 08:00 – 08:50', "2027-01-02"),
            ('Feb 29, 18:00 – 18:50', "2024-02-29"),
            ('Feb 30, 18:00 – 18:50', None),
            ('Dec 1, 25:00 – 25:50', None),
            ('2026-12-01', None),
            ('Dec 1, 18:00 – 18:50</p><p data-preply-ds-component="Text">Nov 25, 18:00 – 18:50', None),
            ('<span hidden>Dec 1, 18:00 – 18:50</span>', None),
        ]:
            await page.set_content('<main><div><p>English, Tutor</p><p>·</p><div><p data-preply-ds-component="Text">' + markup + '</p></div></div><section><p data-preply-ds-component="Text">Dec 2, 18:00 – 18:50</p></section></main>')
            assert await lesson_date(page.locator("main")) == expected
