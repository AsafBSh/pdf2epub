import sys

from .cli import launch_drop_window, main

if __name__ == "__main__":
    # Redirected Windows consoles may use a code page without Hebrew letters.
    if sys.stdout is not None:
        sys.stdout.reconfigure(errors="backslashreplace")
    raise SystemExit(launch_drop_window() if sys.argv[1:] == ["--drop-window"] else main())
