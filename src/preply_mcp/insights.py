"""Turn visible lesson insights into a readable text document."""

from __future__ import annotations

import re

_SECTIONS = {"Grammar", "Vocabulary", "Pronunciation", "Homework"}
_NOISE = {
    "Shared", "Show less", "Show more", "Practice now", "Start homework",
    "Schedule now", "Save all words to your vocab",
    "Get flashcards and exercises in the Preply app.",
    "You can complete the exercises from the Practice tab in your app.",
    "What do you think of these insights?", "Tutor feedback",
    "See how far you've come", "See all progress", "Vocabulary size",
    "Keep track of your insights, stats, and see your progress over time all in one place.",
    "Keep track of your insights.",
}
_HELPFUL = r"(?:Was|Were) (?:this|the|these) .* helpful\?"
_NOISE_PATTERNS = (
    r"Complete \d+ lessons? to unlock your first .* score\.",
    r"Save all words \(\d+\)",
    _HELPFUL,
    r"Schedule your next lesson with .+ to keep learning\.",
    r"Practice before your next lesson with .+",
    r"AI-generated insights may contain errors\..*",
)
_CATEGORY = re.compile(r"What you (can improve|did well)\s*\d*", re.I)
_METADATA = re.compile(r"(?:Pre-)?[ABC][12](?:\+)?\s*[•·]\s*.+", re.I)

_SUBHEADINGS = {
    "What you can improve", "What you did well", "Key vocabulary", "Synonyms",
    "Topics discussed", "Today's focus", "Your learning goal", "Insights from your lesson",
}
_DATE_TIME = re.compile(r"(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)\w* \d{1,2},? .+\d{1,2}:\d{2}.*")


def _is_vocab_item(lines: list[str], index: int) -> bool:
    return index + 1 < len(lines) and bool(_METADATA.fullmatch(lines[index + 1]))


def _split_header(lines: list[str], title: str) -> tuple[list[str], list[str], set[str]]:
    banner = {title.strip().casefold(), "lesson insights", "shared"}
    start = 0
    while start < len(lines) and lines[start].casefold() in banner:
        start += 1
    tabs = ["Recap", "Grammar", "Vocabulary", "Pronunciation", "Homework"]
    if lines[start:start + len(tabs)] != tabs:
        return lines[start:], [], set()
    lines = lines[start + len(tabs):]
    metadata: list[str] = []
    tutors: set[str] = set()
    result: list[str] = []
    header_end = next((i for i, line in enumerate(lines[:12]) if line == title.strip()), None)
    if header_end is None:
        header_end = next((i for i, line in enumerate(lines) if line in _SECTIONS or line in _SUBHEADINGS), 0)
    i = 0
    while i < header_end:
        line = lines[i]
        date_index = i + 1
        if date_index < header_end and lines[date_index] == "·":
            date_index += 1
        if (re.fullmatch(r"[^\W\d_]+(?: [^\W\d_]+)*, [^,]+", line) and date_index < header_end
                and _DATE_TIME.fullmatch(lines[date_index])):
            language, tutor = line.split(", ", 1)
            metadata.extend([f"Language: {language}", f"Tutor: {tutor}", f"Lesson time: {lines[date_index]}"])
            tutors.add(tutor)
            i = date_index + 1
        elif _DATE_TIME.fullmatch(line):
            metadata.append(f"Lesson time: {line}")
            i += 1
        else:
            result.append(line)
            i += 1
    if header_end < len(lines) and lines[header_end] == title.strip():
        header_end += 1
    return result + lines[header_end:], metadata, tutors


def _category_label(line: str) -> str | None:
    match = _CATEGORY.fullmatch(line.strip())
    return "What you " + match[1].casefold() if match else None


def _clean_lines(lines: list[str], tutors: set[str]) -> list[str]:
    result: list[str] = []
    section = "Recap"
    i = 0
    while i < len(lines):
        line = lines[i]
        if _is_vocab_item(lines, i):
            result.extend(lines[i:i + 2])
            i += 2
            continue
        if i and lines[i - 1] in {"You said", "Correction", "Synonym"}:
            result.append(line)
            i += 1
            continue
        if line in _SECTIONS:
            section = line
        if line == "Speaking time":
            end = i + 1
            totals = []
            while end < len(lines):
                candidate = lines[end]
                if re.fullmatch(r"\d+\s*min(?:utes?)?\s*\(\d+(?:\.\d+)?%\)", candidate):
                    totals.append(candidate)
                elif candidate not in {"You", *tutors} and not (candidate.isdigit() and not totals):
                    break
                end += 1
            if totals:
                result.append("Speaking time (as displayed): " + " · ".join(totals))
                i = end
                continue
            if i + 1 < len(lines) and lines[i + 1] == "Vocabulary size":
                i += 1
                continue
        label = _category_label(line)
        if label:
            result.append(label)
            if (i + 2 < len(lines) and lines[i + 1].isdigit()
                    and (_category_label(lines[i + 2]) or lines[i + 2] == "You said")):
                i += 1
            i += 1
            continue
        if section == "Homework" and i + 1 < len(lines):
            progress = re.fullmatch(r"(\d+)/(\d+)", line)
            if progress and re.fullmatch(
                    rf"{progress[1]} of {progress[2]} exercises? completed", lines[i + 1]):
                i += 2
                continue
        if (line.isdigit() and i and re.fullmatch(_HELPFUL, lines[i - 1])
                and (i + 1 == len(lines) or lines[i + 1] == "Show less")):
            i += 1
            continue
        speaking_label = (line == "Speaking" and i + 1 < len(lines)
                          and (lines[i + 1] == "Pronunciation"
                               or re.fullmatch(r"Complete \d+ lessons? to unlock your first speaking score\.", lines[i + 1])))
        if not speaking_label and line not in _NOISE and not any(re.fullmatch(pattern, line) for pattern in _NOISE_PATTERNS):
            result.append(line)
        i += 1
    return result


def _sections(lines: list[str]) -> list[tuple[str, list[str]]]:
    sections: list[tuple[str, list[str]]] = [("Recap", [])]
    current = sections[0][1]
    for i, line in enumerate(lines):
        previous = lines[i - 1] if i else None
        following = lines[i + 1] if i + 1 < len(lines) else None
        quoted = previous in {"You said", "Correction"} or (
            previous == "Synonym" and (following is None or following in _SECTIONS or following == "You said")
        )
        if not quoted and not _is_vocab_item(lines, i) and line in _SECTIONS:
            if sections[-1][0] != line:
                sections.append((line, []))
            current = sections[-1][1]
        elif not quoted and _category_label(line):
            # Older exports append the other category after the page footer.
            grammar = next((body for name, body in sections if name == "Grammar"), None)
            if grammar is None:
                grammar = []
                sections.append(("Grammar", grammar))
            current = grammar
            current.append(line)
        else:
            current.append(line)
    return sections


def _resolve_grammar(lines: list[str], active_label: str | None) -> list[str]:
    result: list[str] = []
    i = 0
    first_group = True
    while i < len(lines):
        if not _category_label(lines[i]):
            result.append(lines[i])
            i += 1
            continue
        labels = []
        while i < len(lines) and _category_label(lines[i]):
            labels.append(lines[i])
            i += 1
        end = next((j for j in range(i, len(lines)) if _category_label(lines[j])), len(lines))
        cards = lines[i:end]
        if first_group and active_label:
            label = active_label
        elif len(labels) == 1:
            label = labels[0]
        elif "Correction" in cards:
            label = "What you can improve"
        elif "You said" in cards:
            label = "What you did well"
        else:
            result.extend(labels)
            first_group = False
            continue
        result.extend([label, *cards])
        first_group = False
        i = end
    if first_group and active_label and "You said" in result:
        start = result.index("You said")
        result.insert(start, active_label)
    return result


_GRAMMAR_CATEGORIES = {
    "preposition", "prepositions", "verb tense", "verb form", "article", "adverbial",
    "determiner", "conjunction", "word order", "subject-verb agreement",
    "quantifier determiners", "word form", "noun singular or plural",
}


def _is_grammar_category(line: str) -> bool:
    return all(part.strip().casefold() in _GRAMMAR_CATEGORIES for part in line.split(","))


def _card(lines: list[str], start: int, kind: str) -> tuple[list[str], int]:
    end = start + 1
    while end < len(lines) and lines[end] != "You said" and lines[end] not in _SUBHEADINGS:
        end += 1
    body = lines[start + 1:end]
    marker = "Synonym" if kind == "synonyms" else "Correction"
    if marker in body:
        split = body.index(marker)
        original = " ".join(body[:split])
        after = body[split + 1:]
        if original and after:
            if kind == "synonyms":
                rendered = [f"- {original} → {after[0]}"]
                rendered.extend(f"  {line}" for line in after[1:])
                return rendered, end
            rendered = [f"- You said: {original}", f"  Correction: {after[0]}"]
            explanation = after[1:]
            if explanation and _is_grammar_category(explanation[0]):
                rendered.append(f"  Category: {explanation.pop(0)}")
            rendered.extend(f"  Explanation: {line}" for line in explanation)
            return rendered, end
    if kind == "strengths" and body:
        rendered = [f"- You said: {body[0]}"]
        feedback = body[1:]
        if feedback and _is_grammar_category(feedback[0]):
            rendered.append(f"  Category: {feedback.pop(0)}")
        rendered.extend(f"  Feedback: {line}" for line in feedback)
        return rendered, end
    # Partial cards stay explicit; an absent marker must not imply a pairing.
    return ["You said:", *body], end


def _render(name: str, lines: list[str]) -> list[str]:
    result: list[str] = []
    i = 0
    mode = ""
    while i < len(lines):
        line = lines[i]
        if mode == "vocabulary" and _is_vocab_item(lines, i):
            result.append(f"- {line} — {lines[i + 1]}")
            i += 1
        elif line in _SUBHEADINGS or (line.startswith("How ") and "help you reach your goal" in line):
            mode = {"What you did well": "strengths", "Synonyms": "synonyms", "Key vocabulary": "vocabulary", "Topics discussed": "topics"}.get(line, "")
            if line.startswith("How "):
                mode = "topics"
            result.extend(["", f"### {line}", ""])
        elif line == "You said":
            rendered, i = _card(lines, i, mode)
            result.extend(rendered)
            result.append("")
            continue
        elif line.isdigit() and mode == "topics" and i + 1 < len(lines):
            result.extend(["", f"{line}. **{lines[i + 1]}**", ""])
            i += 1
        elif name == "Pronunciation" and line in {"You", "Example"}:
            pass
        elif name == "Homework" and i + 1 < len(lines) and re.fullmatch(r".+ [•·] \d+ min", lines[i + 1]):
            result.extend(["", f"- {line} — {lines[i + 1]}"])
            i += 1
        elif line == "From Preply":
            result.append("Source: Preply")
        elif line == "Based on your trial lesson":
            result.extend(["", line, ""])
        elif name == "Pronunciation" and (line.startswith("...") or i + 1 < len(lines) and lines[i + 1] == "You"):
            result.append(f"- {line}")
        else:
            result.extend([line, ""])
        i += 1
    return result


def format_insights(
    text: str,
    title: str,
    lesson_date: str | None = None,
    *,
    alternate_grammar: tuple[str, str, str] | None = None,
) -> str:
    """Format UI text, optionally using explicit active/alternate grammar labels.

    ``alternate_grammar`` holds the active label, alternate label, and alternate
    cards' text. Labels can include the UI count, joined or on a separate line.
    """
    raw_lines = [line.strip() for line in text.splitlines() if line.strip()]
    body, metadata, tutors = _split_header(raw_lines, title)
    sections = _sections(_clean_lines(body, tutors))
    active = _category_label(alternate_grammar[0]) if alternate_grammar else None
    for name, lines in sections:
        if name == "Grammar":
            lines[:] = _resolve_grammar(lines, active)
    if alternate_grammar:
        _, alternate_label, cards_text = alternate_grammar
        label = _category_label(alternate_label)
        grammar = next((lines for name, lines in sections if name == "Grammar"), None)
        if grammar is None:
            grammar = []
            sections.append(("Grammar", grammar))
        cards = _clean_lines([line.strip() for line in cards_text.splitlines() if line.strip()], tutors)
        grammar.extend([label or alternate_label, *cards])
    output = [f"# {title.strip() or 'Lesson insights'}", "", "Lesson insights" + (f" · {lesson_date.strip()}" if lesson_date and lesson_date.strip() else "")]
    if metadata:
        output.extend(["", *metadata])
    for name, lines in sections:
        if lines:
            output.extend(["", f"## {name}", "", *_render(name, lines)])
    return re.sub(r"\n{3,}", "\n\n", "\n".join(output)).strip() + "\n"
