"""MCP process for local integration fixtures; not an installed entry point."""
from pathlib import Path
import sys

from preply_mcp.config import Config
from preply_mcp.server import create_server

create_server(Config(profile_dir=Path(sys.argv[2]), cache_dir=Path(sys.argv[3]),
                     origin=sys.argv[1], channel="chrome", headless=True,
                     timeout_ms=2000)).run(transport="stdio")
