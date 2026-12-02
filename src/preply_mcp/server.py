from mcp.server.fastmcp import FastMCP
from mcp.types import ToolAnnotations

from .config import Config
from .service import PreplyService


def create_server(config: Config | None = None) -> FastMCP:
    service = PreplyService(config or Config.from_env())
    server = FastMCP("Preply lessons", instructions=(
        "Read the learner's Preply lesson UI using a dedicated local Chrome profile. "
        "Use list_lessons URLs. Exports contain personal lesson data and stay on this computer. "
        "download_transcript is the Preply original; transcribe_audio is separately labelled local speech recognition. "
        "Unavailable means the requested content was not exposed in the UI. Never invent it."
    ))
    read_annotations = ToolAnnotations(readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=True)
    export_annotations = ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=False, openWorldHint=True)

    @server.tool(annotations=read_annotations)
    async def list_lessons(limit: int = 20, max_pages: int = 5) -> dict:
        """List visible learner lesson-insights links from the English learner progress page with bounded UI pagination."""
        return await service.list_lessons(limit, max_pages)

    @server.tool(annotations=export_annotations)
    async def download_audio(lesson_url: str) -> dict:
        """Download the original lesson recording/ZIP via its visible Download control to private local storage."""
        return await service.download_audio(lesson_url)

    @server.tool(annotations=export_annotations)
    async def download_transcript(lesson_url: str) -> dict:
        """Export Preply's original transcript via explicit UI controls, or report actionable unavailability."""
        return await service.download_transcript(lesson_url)

    @server.tool(annotations=export_annotations)
    async def download_insights(lesson_url: str) -> dict:
        """Save a readable text report with expanded lesson feedback, vocabulary and homework."""
        return await service.download_insights(lesson_url)

    @server.tool(annotations=export_annotations)
    async def transcribe_audio(lesson_url: str) -> dict:
        """Create a local-whisper transcript. Requires PREPLY_WHISPER_MODEL; not Preply's original.

        Stereo speaker 0/1/? labels are channel estimates, not identities or learner/tutor
        roles. Mono has no labels. Infer roles separately from context when justified;
        leave ambiguous roles unknown.
        """
        return await service.transcribe_audio(lesson_url)

    return server
