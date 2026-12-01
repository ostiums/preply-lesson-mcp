import argparse
import shutil
import subprocess
from pathlib import Path
import sys

from .config import Config, PreplyError
from .storage import prepare_profile


def login(config: Config) -> None:
    prepare_profile(config.profile_dir)
    executable = ("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
                  if sys.platform == "darwin" else shutil.which("google-chrome"))
    if not executable or not Path(executable).is_file():
        raise PreplyError("Install Google Chrome before running preply-mcp login.")
    print("Войдите в Preply. Дождитесь страницы уроков, затем завершите Chrome "
          "в этом профиле через меню Chrome → Выйти.", file=sys.stderr)
    subprocess.run([executable, f"--user-data-dir={config.profile_dir.absolute()}",
                    "--no-first-run", "--no-default-browser-check", config.home_url], check=True)


def main() -> None:
    parser = argparse.ArgumentParser(description="Локальные экспорты уроков Preply через Chrome")
    parser.add_argument("command", choices=("serve", "login", "paths"), nargs="?", default="serve")
    args = parser.parse_args()
    config = Config.from_env()
    try:
        if args.command == "login":
            login(config)
        elif args.command == "paths":
            print(f"Chrome profile: {config.profile_dir}\nPrivate exports: {config.cache_dir}")
        else:
            from .server import create_server
            create_server(config).run(transport="stdio")
    except (PreplyError, KeyboardInterrupt, EOFError) as exc:
        print(str(exc) or "Операция отменена.", file=sys.stderr)
        raise SystemExit(1) from None


if __name__ == "__main__":
    main()
