import sys
from pathlib import Path

from streamlit.web import cli as streamlit_cli


def main():
    bundle_dir = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent))
    app_path = bundle_dir / "app.py"
    sys.argv = [sys.argv[0], "run", str(app_path), "--global.developmentMode=false", "--server.headless=true",
                "--server.fileWatcherType=none", "--client.toolbarMode=minimal", *sys.argv[1:]]
    streamlit_cli.main()


if __name__ == "__main__":
    main()
