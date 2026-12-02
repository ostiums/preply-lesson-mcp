# Preply lesson MCP

A local Model Context Protocol (MCP) server that lets learners export materials from their Preply lessons. It communicates over stdio and uses the controls on the Preply website through a dedicated Chrome profile. Your regular browser session stays separate, and the server does not need access to a private Preply API.

## Installation and sign-in

You need Python 3.11 or later, [uv](https://docs.astral.sh/uv/), and Google Chrome.

1. Run `uv sync --group dev` in the project directory to install the package and its test tools.
2. Run `uv run preply-mcp login`. Sign in to your Preply learner account in the Chrome window that opens. Enter your password and any one-time code in Chrome.
3. Wait until your lessons appear, then quit Chrome for that profile. On macOS, use **Chrome → Quit Google Chrome** (⌘Q). Quitting releases the profile so the server can use it.
4. Run `uv run preply-mcp serve` to start the stdio server. It waits for MCP messages and keeps stdout clear of startup messages.

Only one process can use the dedicated profile at a time. If you opened it manually, quit that Chrome instance before starting the server. To sign in again, run `login` as in step 2.

## Connect an MCP client

Configure your client to run `uv` with the arguments below. Replace the example path with the absolute path to your checkout.

```json
{
  "command": "uv",
  "args": ["--directory", "/absolute/path/to/preply-mcp", "run", "preply-mcp", "serve"]
}
```

Register the server in each client you want to use. Installing the package leaves your Codex and Claude configurations unchanged.

## Tools

| Tool | What it returns |
| --- | --- |
| `list_lessons(limit=20, max_pages=5)` | Lists `lesson-insights` links and the visible text of lesson cards on the English learner Progress page. The limits are 100 lessons and 20 pages. A result of `complete=false` means the server could not confirm that it reached the end of the list. |
| `download_audio(lesson_url)` | Saves the original recording or ZIP from the lesson’s **Download** control. If Preply provides a ZIP, the export preserves the archive with its separate `part_*.webm` files. |
| `download_transcript(lesson_url)` | Saves Preply’s transcript download or the text shown in its transcript panel. If the server cannot find the transcript, it returns `unavailable` with a reason. |
| `download_insights(lesson_url)` | Saves a single Markdown report (`insights.md`) organized by lesson section. Corrections, vocabulary and homework retain the wording shown on Preply. |
| `transcribe_audio(lesson_url)` | Transcribes the downloaded recording locally and marks the result `source=local-whisper`. Requires ffmpeg, ffprobe, whisper-cli, and a local model specified by `PREPLY_WHISPER_MODEL`. |

Use the `lesson_url` returned by `list_lessons`. The server accepts lesson URLs on `https://preply.com` without a URL fragment and drops the `source` query parameter. It recognizes English interface labels and some Russian labels. If Preply changes its layout, the server reports when it cannot identify the lesson area or export control.

Availability of Preply’s original transcript depends on the features enabled for the lesson, recording consent, and whether processing has finished. The server exports only transcript content that Preply makes available. If you need a locally generated transcript, use `transcribe_audio`. It saves a separate file and identifies Whisper as its source.

For stereo recordings, `transcribe_audio` preserves both channels and runs `whisper-cli --diarize`. The labels `(speaker 0)` and `(speaker 1)` indicate the estimated channel for each segment. `(speaker ?)` means the channel is uncertain. These labels can be unreliable when both channels carry the same voices. An agent can infer learner and tutor roles from the conversation and leave them unknown when the context is ambiguous. Mono recordings are transcribed without speaker labels. Recordings with more than two channels are mixed down to mono and handled the same way.

## Files and settings

On macOS, the Chrome profile defaults to `~/Library/Application Support/Preply MCP/chrome` and exports go to `~/Library/Application Support/Preply MCP/exports`. On Linux, the base directory is `$XDG_DATA_HOME/preply-mcp`, with `~/.local/share/preply-mcp` as the fallback.

| Environment variable | Purpose |
| --- | --- |
| `PREPLY_PROFILE_DIR` | Path to a dedicated Chrome profile. Keep it separate from your regular browser profile. |
| `PREPLY_CACHE_DIR` | Directory for private lesson exports. |
| `PREPLY_HEADLESS=0` | Shows Chrome during MCP calls. By default, the window is hidden. The `login` command always opens a visible window. |
| `PREPLY_WHISPER_MODEL` | Path to the local whisper.cpp model for transcription. |

Each export returns file paths, sizes, and SHA-256 checksums. Its directory contains a `manifest.json` with the lesson URL, capture time in UTC, export method, and source. The manifest excludes cookies and signed download URLs.

Exports are grouped by lesson, using the lesson date and title visible in Preply and the lesson ID:

```text
exports/
  2026-12-01 - English conversation [123456]/
    Audio - 2026-12-02 10-11-12 UTC/
      recording.zip
      manifest.json
    Lesson Insights - 2026-12-02 10-11-12 UTC/
      insights.md
      manifest.json
    Preply transcript - 2026-12-02 10-11-12 UTC/
      transcript.txt
      manifest.json
    Whisper transcript - 2026-12-02 10-11-12 UTC/
      transcript.txt
      manifest.json
```

The date prefix comes from the visible lesson metadata, never the export day. English month/day headers without a year resolve to the most recent past occurrence relative to the browser’s local day, including the previous year around New Year. This assumes a yearless header refers to the latest occurrence of that month/day; an explicit year is preserved. Missing, invalid, future or ambiguous metadata leaves the prefix absent. `lesson_date` is an ISO date or `null` in results and new manifests; older manifests may lack it.

Titles and IDs are sanitized and bounded for safe folder names. When no title is available, the title is `Lesson`. An existing folder for the lesson ID is reused if Preply changes its title. Repeating an export returns the existing files when the latest version has the same content and source. Changed material gets a new version. Versions captured in the same second gain `(2)`, `(3)`, and later suffixes. Downloaded audio and transcript files retain the downloaded extension. Results and manifests include `lesson_title`, `lesson_id` and `lesson_date`.

`download_audio` always makes a fresh download. `transcribe_audio` first looks for a saved recording for the same lesson, checking its byte count and SHA-256 before reuse. Existing flat export directories are left in place and their returned paths remain valid. Verified legacy recordings are reusable. For an older manifest without a title, the folder name falls back to `Lesson` and the lesson ID. No automatic migration or deletion runs.

The server writes each export to a private temporary directory and makes the complete directory available in one step. Directories have permissions `0700` and finished files have permissions `0600`. Exports stay on disk until you remove them.

Earlier Insights exports may include an HTML copy of the text. New exports write one report plus its manifest.

## Testing

Run `uv run pytest`. The integration test starts the MCP server over stdio and drives Chrome against a local test site. It checks lesson listing, audio ZIP downloads, original transcript export, expansion of Lesson Insights, file permissions, and rejection of URLs on other hosts. To verify compatibility with the current Preply interface, sign in and check a real lesson separately.

## License

This independent community project is available under the [MIT license](LICENSE).
