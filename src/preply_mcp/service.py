import asyncio
from html import escape
from pathlib import Path
import re
from urllib.parse import urljoin
import zipfile

from playwright.async_api import TimeoutError as PlaywrightTimeout

from playwright.async_api import TimeoutError as PlaywrightTimeoutError

from .browser import (browser_page, expand_sections, lesson_date, lesson_scope, lesson_title, navigate, one_control,
                      unavailable_content, visible_transcript_panel, wait_for_lesson_list)
from .config import Config, PreplyError
from .storage import ArtifactBatch, saved_audio
from .transcribe import FORMATS


AUDIO_SUFFIXES = frozenset(FORMATS)
TRANSCRIPT_DOWNLOAD_NAMES = re.compile(r"^(download transcript|export transcript|скачать (транскрипт|расшифровку))$", re.I)
TRANSCRIPT_NAMES = re.compile(r"^(transcript|lesson transcript|транскрипт|транскрипция|расшифровка)$", re.I)


class PreplyService:
    def __init__(self, config: Config):
        self.config = config
        self._lock = asyncio.Lock()

    async def list_lessons(self, limit: int = 20, max_pages: int = 5) -> dict:
        if not 1 <= limit <= 100 or not 1 <= max_pages <= 20:
            raise PreplyError("limit must be 1..100 and max_pages must be 1..20.")
        async with self._lock, browser_page(self.config) as page:
            await navigate(page, self.config.lessons_url, self.config)
            home_state = await wait_for_lesson_list(page, self.config.timeout_ms)
            lessons = {}
            pages_scanned = 0
            exhausted = False
            for _ in range(max_pages):
                pages_scanned += 1
                # Lazy-rendered lesson cards appear as the learner scrolls the progress page.
                previous = -1
                for _ in range(8):
                    links = page.locator('a[href*="lesson-insights"]')
                    count = await links.count()
                    if count == previous:
                        break
                    previous = count
                    await page.evaluate("window.scrollTo(0, document.body.scrollHeight)")
                    await page.wait_for_timeout(350)
                links = page.locator('a[href*="lesson-insights"]')
                for index in range(await links.count()):
                    link = links.nth(index)
                    if not await link.is_visible():
                        continue
                    href = await link.get_attribute("href")
                    if not href:
                        continue
                    try:
                        url = self.config.lesson_url(urljoin(page.url, href))
                    except PreplyError:
                        continue
                    label = (await link.inner_text()).strip()
                    context = await link.evaluate("el => { const card = el.closest('article,li,[data-testid*=lesson-card]'); return card ? card.innerText : el.parentElement.innerText; }")
                    lessons.setdefault(url, {"lesson_url": url, "label": label, "visible_context": context.strip()[:4000]})
                if len(lessons) >= limit:
                    break
                next_button = await one_control(page, re.compile(r"^(next|next page|load more|show more lessons|далее|загрузить ещё)$", re.I))
                if next_button is None or not await next_button.is_enabled():
                    exhausted = True
                    break
                old_links = await links.evaluate_all("els => els.map(el => el.href).join('\\n')")
                await next_button.click()
                try:
                    await page.wait_for_function(
                        "previous => [...document.querySelectorAll('a[href*=\"lesson-insights\"]')].map(el => el.href).join('\\n') !== previous",
                        arg=old_links, timeout=5000,
                    )
                except PlaywrightTimeoutError as exc:
                    raise PreplyError("Lesson pagination did not update. Retry in visible Chrome.") from exc
            result = list(lessons.values())
            if not result and home_state != "empty":
                raise PreplyError("Preply lesson list has no recognized lesson URLs and no explicit empty state. Open the learner home in visible Chrome to check its current layout.")
            return {"status": "ok", "lessons": result[:limit], "source_url": self.config.lessons_url,
                    "pages_scanned": pages_scanned, "complete": exhausted and len(result) <= limit,
                    "note": "Only lesson links visible in the learner UI are listed. No calendar ordering is inferred."}

    async def download_audio(self, lesson_url: str) -> dict:
        url = self.config.lesson_url(lesson_url)
        async with self._lock, browser_page(self.config) as page:
            await navigate(page, url, self.config)
            scope = await lesson_scope(page)
            title = await lesson_title(page, scope)
            date = await lesson_date(scope)
            control = await one_control(scope, re.compile(r"^(download audio|download recording|download lesson recording|скачать запись|скачать аудио)$", re.I))
            if control is None:
                control = await one_control(scope, re.compile(r"^download$", re.I))
            if control is None:
                footer = scope.locator("a:not([href])").filter(has_text=re.compile(r"^download$", re.I))
                if await footer.count() == 1 and await footer.is_visible():
                    control = footer
            if control is None:
                return self.unavailable("audio", url, "Recording export is not visible. Check lesson recording consent, processing status and availability in Preply.")
            with ArtifactBatch(self.config.cache_dir, url, "audio", title, date) as batch:
                original_name, path = await self._download(page, control, batch, "recording")
                details = {"source": "preply-ui-download", "media_identification": "filename-extension; media streams not decoded"}
                if zipfile.is_zipfile(path):
                    with zipfile.ZipFile(path) as archive:
                        names = archive.namelist()
                        audio_names = [name for name in names if Path(name).suffix.lower() in AUDIO_SUFFIXES]
                        if not audio_names:
                            raise PreplyError("Preply downloaded a ZIP without audio/video files. No audio export was saved.")
                    details.update({"archive_members": names, "audio_members": audio_names,
                                    "note": "Original ZIP preserved. Audio parts are not concatenated or transcoded."})
                elif path.suffix.lower() not in AUDIO_SUFFIXES:
                    raise PreplyError("The Download control did not return an audio/video file or ZIP. No audio export was saved.")
                return batch.commit("browser-download", original_filename=original_name, details=details)

    async def download_transcript(self, lesson_url: str) -> dict:
        url = self.config.lesson_url(lesson_url)
        async with self._lock, browser_page(self.config) as page:
            await navigate(page, url, self.config)
            scope = await lesson_scope(page)
            title = await lesson_title(page, scope)
            date = await lesson_date(scope)
            download = await one_control(scope, TRANSCRIPT_DOWNLOAD_NAMES)
            panel = await visible_transcript_panel(scope)
            if download is None and panel is None:
                controls = scope.get_by_role("tab", name=TRANSCRIPT_NAMES).or_(scope.get_by_role("button", name=TRANSCRIPT_NAMES)).or_(scope.get_by_role("link", name=TRANSCRIPT_NAMES))
                visible = [controls.nth(i) for i in range(await controls.count()) if await controls.nth(i).is_visible()]
                if len(visible) != 1:
                    return self.unavailable("transcript", url, "Preply exposes no unambiguous transcript control or visible transcript region for this lesson. Open the lesson, check transcript availability, or use transcribe_audio for a separately labelled local transcript.")
                await visible[0].click()
                scope = await lesson_scope(page)
                ready = scope.get_by_role("button", name=TRANSCRIPT_DOWNLOAD_NAMES).or_(
                    scope.get_by_role("link", name=TRANSCRIPT_DOWNLOAD_NAMES)).or_(
                    scope.get_by_role("tabpanel", name=TRANSCRIPT_NAMES)).or_(
                    scope.locator('[data-testid="transcript"], [data-testid="lesson-transcript"], [aria-label="Transcript"]'))
                try:
                    await ready.filter(visible=True).first.wait_for(timeout=min(8000, self.config.timeout_ms))
                except PlaywrightTimeout:
                    return self.unavailable("transcript", url, "Transcript opened but did not load. Retry the export.")
                download = await one_control(scope, TRANSCRIPT_DOWNLOAD_NAMES)
                panel = await visible_transcript_panel(scope)
            with ArtifactBatch(self.config.cache_dir, url, "transcript", title, date) as batch:
                if download:
                    original_name, path = await self._download(page, download, batch, "transcript")
                    if path.stat().st_size == 0:
                        raise PreplyError("Preply returned an empty transcript file.")
                    return batch.commit("browser-download", original_filename=original_name, details={"source": "preply-original-transcript"})
                if panel is None:
                    return self.unavailable("transcript", url, "Transcript opened, but its text region could not be identified. No lesson-summary text was substituted.")
                expanded = await expand_sections(panel)
                if await unavailable_content(panel):
                    return self.unavailable("transcript", url, "The transcript region contains no speech text or reports processing/unavailability. Retry after Preply finishes processing.")
                text = (await panel.inner_text()).strip()
                (batch.staging / "transcript.txt").write_text(text + "\n")
                return batch.commit("visible-transcript-text", details={"source": "preply-original-transcript", "expanded_controls": expanded,
                                    "note": "Visible text from Preply's transcript region. Completeness beyond the loaded UI is not guaranteed."})

    async def download_insights(self, lesson_url: str) -> dict:
        url = self.config.lesson_url(lesson_url)
        async with self._lock, browser_page(self.config) as page:
            await navigate(page, url, self.config)
            scope = await lesson_scope(page)
            title = await lesson_title(page, scope)
            date = await lesson_date(scope)
            expanded = await expand_sections(scope)
            for name in ("Read more", "See full recap", "See all grammar feedback",
                         "See all vocabulary", "See all pronunciation feedback"):
                more = scope.get_by_role("button", name=re.compile(r"^(?:\d+\s+)?" + name + "$", re.I))
                if await more.count() == 1 and await more.is_visible():
                    await more.click()
                    expanded += 1
            text = (await scope.inner_text()).strip()
            if await unavailable_content(scope):
                return self.unavailable("insights", url, "The lesson content area contains no insights or reports processing/unavailability. Retry when Preply finishes processing.")
            feedback = scope.get_by_role("listbox", name="Grammar feedback")
            alternative = feedback.get_by_role("option", selected=False)
            if await alternative.count() == 1 and await alternative.is_visible():
                label = await alternative.inner_text()
                await alternative.click()
                cards = feedback.locator("xpath=following-sibling::*[1]")
                if await cards.count() == 1:
                    text += "\n\n" + label.strip() + "\n\n" + (await cards.inner_text()).strip()
            with ArtifactBatch(self.config.cache_dir, url, "insights", title, date) as batch:
                (batch.staging / "insights.txt").write_text(text + "\n")
                (batch.staging / "insights.html").write_text('<meta charset="utf-8"><pre>' + escape(text) + "</pre>")
                return batch.commit("visible-lesson-content", details={"source": "preply-lesson-ui", "expanded_controls": expanded,
                                    "note": "Snapshot of the lesson content area after expansion. May include lesson controls; not a generated summary or transcript."})

    async def transcribe_audio(self, lesson_url: str) -> dict:
        import os
        model_value = os.environ.get("PREPLY_WHISPER_MODEL")
        if not model_value or not Path(model_value).expanduser().is_file():
            raise PreplyError("Set PREPLY_WHISPER_MODEL to a local whisper.cpp model file before using transcribe_audio.")
        from .transcribe import transcribe
        url = self.config.lesson_url(lesson_url)
        audio = await asyncio.to_thread(saved_audio, self.config.cache_dir, url)
        if audio is None:
            audio = await self.download_audio(url)
        if audio["status"] != "ok":
            return audio
        with ArtifactBatch(self.config.cache_dir, audio["lesson_url"], "local-transcript", audio["lesson_title"], audio.get("lesson_date")) as batch:
            source = Path(audio["files"][0]["path"])
            text = await asyncio.to_thread(transcribe, source, Path(model_value).expanduser())
            if not text.strip():
                raise PreplyError("Local Whisper returned an empty transcript.")
            (batch.staging / "transcript.txt").write_text(text.strip() + "\n")
            return batch.commit("local-speech-recognition", details={"source": "local-whisper", "original_transcript": False,
                                "audio_manifest_path": audio["manifest_path"], "model_filename": Path(model_value).name})

    async def _download(self, page, control, batch: ArtifactBatch, stem: str):
        async with page.expect_download(timeout=self.config.timeout_ms) as event:
            await control.click()
        download = await event.value
        suffix = Path(download.suggested_filename).suffix.lower()
        if not re.fullmatch(r"\.[a-z0-9]{1,8}", suffix):
            suffix = ".bin"
        path = batch.staging / (stem + suffix)
        await download.save_as(path)
        failure = await download.failure()
        if failure:
            raise PreplyError("Preply download failed. Retry the export in Chrome.")
        return download.suggested_filename, path

    @staticmethod
    def unavailable(kind: str, url: str, reason: str) -> dict:
        return {"status": "unavailable", "kind": kind, "lesson_url": url, "reason": reason,
                "files": [], "source": "preply-learner-ui"}
