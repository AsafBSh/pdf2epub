"""Entry point of pdf2epub-cli.exe: the command line, same options as `python -m pdf2epub`."""
import sys

from pdf2epub.cli import main

if __name__ == "__main__":
    sys.exit(main())
