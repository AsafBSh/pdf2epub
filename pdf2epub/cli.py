"""Command-line interface for offline PDF conversion."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import sys

from .kobo import copy_to_kobo, find_kobo_drives, validate_drive


def convert(*args, **kwargs):
    """Load the converter (PyMuPDF, Pillow) only when a PDF is converted."""
    from .convert import convert as real_convert

    return real_convert(*args, **kwargs)


def default_output_dir():
    documents = Path.home() / "Documents"
    if os.name == "nt":
        import ctypes

        buffer = ctypes.create_unicode_buffer(260)
        # CSIDL_PERSONAL asks the shell for the user's current Documents path.
        if ctypes.windll.shell32.SHGetFolderPathW(None, 5, None, 0, buffer) == 0 and buffer.value:
            documents = Path(buffer.value)
    return documents / "PDF2epub"


def folder_pdfs(folder):
    return sorted(p for p in folder.iterdir() if p.suffix.lower() == ".pdf" and p.is_file())


_DROP_WINDOW = """
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Windows.Forms
$form = New-Object System.Windows.Forms.Form
try {
    $form.Text = 'PDF to EPUB'
    $form.Width = 460
    $form.Height = 180
    $form.StartPosition = 'CenterScreen'
    $label = New-Object System.Windows.Forms.Label
    $label.Text = 'Drop one or more PDF files here to convert them.'
    $label.TextAlign = 'MiddleCenter'
    $label.Dock = 'Fill'
    $form.Controls.Add($label)
    $label.AllowDrop = $true
    $label.Add_DragEnter({
        param($sender, $eventArgs)
        if ($eventArgs.Data.GetDataPresent([System.Windows.Forms.DataFormats]::FileDrop)) {
            $eventArgs.Effect = [System.Windows.Forms.DragDropEffects]::Copy
        }
    })
    $label.Add_DragDrop({
        param($sender, $eventArgs)
        $form.Tag = $eventArgs.Data.GetData([System.Windows.Forms.DataFormats]::FileDrop)
        $form.Close()
    })
    [void]$form.ShowDialog()
    [Console]::OutputEncoding = New-Object System.Text.UTF8Encoding($false)
    if ($form.Tag) { ConvertTo-Json -Compress -InputObject @($form.Tag) } else { '[]' }
} finally {
    $form.Dispose()
}
"""


def launch_drop_window():
    """Read Explorer's FileDrop data without passing any paths through a shell."""
    powershell = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
    result = subprocess.run([str(powershell), "-NoProfile", "-STA", "-Command", _DROP_WINDOW],
                            stdout=subprocess.PIPE, encoding="utf-8")
    if result.returncode:
        return result.returncode
    paths = json.loads(result.stdout)
    if not paths:
        return 0
    return main(["-o", str(default_output_dir()), "--", *paths])


def choose_drive(value):
    if value:
        return validate_drive(value)
    drives = find_kobo_drives()
    if len(drives) != 1:
        problem = "No Kobo found" if not drives else "Multiple Kobo drives found"
        raise ValueError(f"{problem}. Connect your Kobo and select its drive with --kobo E:")
    return validate_drive(drives[0])


def main(argv=None):
    parser = argparse.ArgumentParser(prog="pdf2epub")
    parser.add_argument("inputs", nargs="*", type=Path)
    parser.add_argument("-o", dest="output", type=Path, default=Path("."))
    parser.add_argument("--mode", choices=("auto", "reflow", "fixed"), default="auto")
    parser.add_argument("--ocr", choices=("auto", "on", "off"), default="auto")
    parser.add_argument("--ocr-lang", default="heb+eng",
                        help="OCR languages joined with +, for example heb+eng or ara")
    parser.add_argument("--list-languages", action="store_true", help="show installed OCR languages and exit")
    parser.add_argument("--dir", dest="direction", choices=("auto", "rtl", "ltr"), default="auto")
    parser.add_argument("--title")
    parser.add_argument("--author")
    parser.add_argument("--color", dest="grayscale", action="store_false")
    parser.add_argument("--max-width", dest="image_max_width", type=int, default=1072)
    parser.add_argument("--quality", dest="jpeg_quality", type=int, default=80)
    parser.add_argument("--pages")
    parser.add_argument("--kepub", action="store_true", help="write Kobo format .kepub.epub")
    parser.add_argument("-v", dest="verbose", action="store_true")
    parser.add_argument("--gui", action="store_true", help="open the conversion window")
    parser.add_argument("--kobo", nargs="?", const="", metavar="DRIVE",
                        help="copy finished books to DRIVE or detect a single Kobo")
    if argv is None:
        argv = sys.argv[1:]
    args = parser.parse_args(argv)
    if args.list_languages:
        from .ocr import installed_languages, language_name
        for code in installed_languages():
            print(f"{code:10} {language_name(code)}")
        return 0
    if args.gui or not argv:
        from .gui import launch
        launch()
        return 0
    if not args.inputs:
        parser.error("provide a PDF or folder")
    try:
        drive = choose_drive(args.kobo) if args.kobo is not None else None
    except (OSError, ValueError) as error:
        print(error, file=sys.stderr)
        return 1
    from .convert import ConvertOptions

    options = ConvertOptions(**{name: getattr(args, name) for name in ConvertOptions.__dataclass_fields__})

    def progress(done, total, message):
        print(f"[{done}/{total}] {message}", file=sys.stderr)

    failed = False
    for source in args.inputs:
        try:
            files = [source]
            if source.is_dir():
                files = folder_pdfs(source)
                if not files:
                    raise ValueError("Folder contains no PDFs")
        except (OSError, ValueError) as error:
            print(f"{source}: {error}", file=sys.stderr)
            failed = True
            continue
        for path in files:
            try:
                result = convert(path, args.output, options, progress if args.verbose else None)
                print(result.output_path)
            except Exception as error:
                print(f"{path}: {error}", file=sys.stderr)
                failed = True
                continue
            if drive is not None:
                try:
                    print(f"Copied to {copy_to_kobo(result.output_path, drive)}")
                except Exception as error:
                    print(f"Copy failed for {result.output_path}: {error}", file=sys.stderr)
                    failed = True
    return int(failed)

