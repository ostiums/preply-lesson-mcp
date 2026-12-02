from contextlib import asynccontextmanager
from datetime import date
import fcntl
import os
import re

from playwright.async_api import Error as PlaywrightError, async_playwright

from .config import Config, PreplyError
from .storage import prepare_profile


@asynccontextmanager
async def browser_page(config: Config):
    prepare_profile(config.profile_dir)
    lock_fd = os.open(config.profile_dir / ".preply-mcp.lock", os.O_CREAT | os.O_RDWR, 0o600)
    try:
        try:
            fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise PreplyError("Preply profile is busy. Finish the other MCP call or login, then retry.") from exc
        async with async_playwright() as playwright:
            try:
                context = await playwright.chromium.launch_persistent_context(
                    config.profile_dir, channel=config.channel or None,
                    headless=config.headless, accept_downloads=True,
                    ignore_default_args=["--use-mock-keychain", "--password-store=basic"],
                    locale="en-US", viewport={"width": 1440, "height": 1100},
                )
            except PlaywrightError as exc:
                raise PreplyError(
                    "Cannot start the dedicated Chrome profile. Close its Chrome window first. "
                    "Install Google Chrome if missing; run `preply-mcp login` to sign in."
                ) from exc
            try:
                page = await context.new_page()
                page.set_default_timeout(config.timeout_ms)
                page.set_default_navigation_timeout(config.timeout_ms)
                yield page
            finally:
                await context.close()
    except PlaywrightError as exc:
        raise PreplyError("Preply UI operation failed. Retry with PREPLY_HEADLESS=0 and check `preply-mcp login`.") from exc
    finally:
        os.close(lock_fd)


async def navigate(page, url: str, config: Config) -> None:
    response = await page.goto(url, wait_until="domcontentloaded")
    if response and response.status >= 400:
        raise PreplyError(f"Preply page returned HTTP {response.status}. Open it in `preply-mcp login`.")
    await page.wait_for_load_state("load")
    current = page.url
    if re.search(r"/(?:login|sign-in|signup|auth)(?:[/?#]|$)", current, re.I):
        raise PreplyError("Preply session expired. Run `preply-mcp login`, sign in, close that Chrome window and retry.")
    if not current.startswith(config.origin + "/"):
        raise PreplyError("Preply redirected away from its site. Finish sign-in using `preply-mcp login`.")
    if url not in (config.home_url, config.lessons_url):
        if config.lesson_url(current) != url:
            raise PreplyError("Preply redirected to another lesson. Re-run list_lessons and select its URL.")


async def visible_controls(scope, pattern: re.Pattern) -> list:
    controls = scope.get_by_role("button", name=pattern).or_(scope.get_by_role("link", name=pattern))
    return [controls.nth(index) for index in range(await controls.count()) if await controls.nth(index).is_visible()]


async def one_control(scope, pattern: re.Pattern):
    controls = await visible_controls(scope, pattern)
    if len(controls) > 1:
        raise PreplyError("Several matching export controls are visible. Open the lesson in Chrome to identify the right section.")
    return controls[0] if controls else None


async def lesson_scope(page):
    overview = page.get_by_role("tablist").filter(has=page.get_by_role("tab", name="Recap", exact=True))
    lesson = overview.locator("xpath=ancestor::section[1]")
    legacy = page.locator('[data-testid="lesson-insights"], [data-testid="lesson-insights-page"]')
    main = page.get_by_role("main")
    await lesson.or_(main).or_(legacy).first.wait_for(state="visible", timeout=15000)
    for candidate in (lesson, legacy, main):
        if await candidate.count() == 1 and await candidate.is_visible():
            return candidate
    raise PreplyError("Cannot identify the lesson content area. Open the lesson and report its current UI structure.")


async def lesson_title(page, scope) -> str:
    selector = page.get_by_role("button", name="Select Lesson Insights", exact=True)
    if await selector.count() == 1 and await selector.is_visible():
        text = (await selector.inner_text()).strip()
        if text:
            return text
    generic = re.compile(r"^(?:lesson insights|lesson recording|recap|summary|lesson summary|transcript|lesson transcript|"
                         r"grammar(?: feedback)?|vocabulary|pronunciation|fluency|accuracy|speaking|feedback)$", re.I)
    headings = scope.get_by_role("heading", level=1)
    for index in range(await headings.count()):
        heading = headings.nth(index)
        text = (await heading.inner_text()).strip()
        if await heading.is_visible() and text and not generic.fullmatch(text):
            return text
    return "Lesson"


MONTHS = "Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split()
CLOCK_TIME = r"(?:[01]?[0-9]|2[0-3]):[0-5][0-9]"
LESSON_SCHEDULE = re.compile(
    rf"(?P<month>{'|'.join(MONTHS)}) (?P<day>[0-9]{{1,2}}),? "
    rf"(?:(?P<year>[0-9]{{4}}),? )?{CLOCK_TIME} [–-] {CLOCK_TIME}"
)


async def lesson_date(scope) -> str | None:
    metadata = await scope.evaluate("""root => {
      const d = new Date();
      return {today: [d.getFullYear(), d.getMonth() + 1, d.getDate()],
        lines: [...root.querySelectorAll('p[data-preply-ds-component="Text"]')]
          .filter(el => el.parentElement?.previousElementSibling?.textContent.trim() === '·')
          .filter(el => el.getClientRects().length && getComputedStyle(el).visibility !== 'hidden')
          .map(el => el.innerText)};
    }""")
    today = date(*metadata["today"])
    dates = set()
    for text in metadata["lines"]:
        match = LESSON_SCHEDULE.fullmatch(" ".join(text.split()))
        if not match:
            continue
        month = MONTHS.index(match["month"]) + 1
        years = [int(match["year"])] if match["year"] else range(today.year, today.year - 5, -1)
        for year in years:
            try:
                candidate = date(year, month, int(match["day"]))
            except ValueError:
                continue
            if candidate <= today:
                dates.add(candidate.isoformat())
                break
    return dates.pop() if len(dates) == 1 else None


async def lesson_metadata(page, scope) -> tuple[str, str | None]:
    return await lesson_title(page, scope), await lesson_date(scope)


async def wait_for_lesson_list(page, timeout_ms: int) -> str:
    state_script = r"""() => {
      const visible = el => !!el && el.getClientRects().length > 0 && getComputedStyle(el).visibility !== 'hidden';
      if ([...document.querySelectorAll('input[type=password]')].some(visible)) return 'login';
      if ([...document.querySelectorAll('a[href*="lesson-insights"]')].some(visible)) return 'lessons';
      const main = document.querySelector('main');
      const text = main?.innerText || '';
      if (/\b(no (?:completed |past )?lessons(?: yet)?|you (?:don't|do not) have any lessons yet)\b|(?:пока нет (?:прошедших )?уроков|у вас ещё нет уроков)/i.test(text)) return 'empty';
      return false;
    }"""
    try:
        state = await page.wait_for_function(state_script, timeout=timeout_ms)
    except PlaywrightError as exc:
        raise PreplyError("Preply lesson list did not show recognizable lesson links or an explicit empty state. Retry in visible Chrome after the page finishes loading.") from exc
    result = await state.json_value()
    if result == "login":
        raise PreplyError("Preply requires sign-in. Run `preply-mcp login` and retry.")
    return result


async def visible_transcript_panel(scope):
    panels = scope.get_by_role("tabpanel", name=re.compile(r"^(?:lesson )?transcript$|^транскрипт$|^транскрипция$|^расшифровка$", re.I)).or_(
        scope.locator('[data-testid="transcript"], [data-testid="lesson-transcript"], [aria-label="Transcript"]'))
    visible = [panels.nth(index) for index in range(await panels.count()) if await panels.nth(index).is_visible()]
    if len(visible) > 1:
        raise PreplyError("Several transcript regions are visible. Open the lesson to identify the original transcript.")
    return visible[0] if visible else None


async def unavailable_content(scope) -> bool:
    return await scope.evaluate(r"""root => {
      const visible = el => el.getClientRects().length > 0 && getComputedStyle(el).visibility !== 'hidden';
      const placeholder = /^(?:(?:your |the |lesson |this )*(?:transcript|insights|lesson insights|recording)\s+(?:(?:is|are)\s+)?(?:being processed|(?:still )?processing|not (?:yet )?(?:ready|available)|unavailable|will be (?:ready|available).*)[.!…]?|(?:we(?:['’]re| are)\s+)?(?:processing|preparing|generating)\s+(?:(?:your|the|this)\s+)?(?:lesson(?: insights)?|transcript|insights|recording).*|(?:processing|still processing|not available|not ready|coming soon|please wait|loading|check back later|come back later)(?:[.!…]|\s.*)?|(?:транскрипт|расшифровка|урок|запись|анализ урока)\s+(?:ещё )?(?:обрабатывается|не готов[а]?|недоступ[её]н[а]?).*)$/i;
      const content = [];
      const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT);
      while (walker.nextNode()) {
        const node = walker.currentNode, parent = node.parentElement;
        if (!parent || !visible(parent) || parent.closest('h1,h2,h3,h4,h5,h6,button,a,nav,script,style,[hidden],[aria-hidden="true"]')) continue;
        const text = node.textContent.trim();
        if (text && !/^(?:lesson insights|transcript|lesson transcript|транскрипт|расшифровка)$/i.test(text)) content.push(text);
      }
      return content.length === 0 || content.every(text => placeholder.test(text));
    }""")


DISCLOSURE_NAMES = re.compile(r"^(?:lesson summary|summary|grammar(?: feedback)?|vocabulary|pronunciation|fluency|accuracy|speaking|feedback|transcript|lesson transcript|конспект|грамматика|словарь|произношение|обратная связь|транскрипт|расшифровка)$", re.I)
MORE_NAMES = re.compile(r"^(?:show more|read more|expand|показать больше|читать далее)$", re.I)


async def expand_sections(scope) -> int:
    count = 0
    controls = scope.locator('button[aria-expanded="false"][aria-controls]')
    for index in range(min(await controls.count(), 20) - 1, -1, -1):
        candidate = controls.nth(index)
        if not await candidate.is_visible():
            continue
        name = ((await candidate.get_attribute("aria-label")) or await candidate.inner_text()).strip()
        if not DISCLOSURE_NAMES.fullmatch(name):
            if not MORE_NAMES.fullmatch(name):
                continue
            heading = await candidate.evaluate("el => el.closest('section,article')?.querySelector('h2,h3,h4')?.innerText || ''")
            if not DISCLOSURE_NAMES.fullmatch(heading.strip()):
                continue
        target_id = await candidate.get_attribute("aria-controls")
        read_only_target = await scope.evaluate("""(root, id) => {
          const target = document.getElementById(id);
          return !!target && root.contains(target) && !target.matches('form,input,select,textarea,[role=dialog]')
            && !target.querySelector('form,input,select,textarea,[role=dialog]');
        }""", target_id)
        if not read_only_target:
            continue
        await candidate.click()
        count += 1
    return count
