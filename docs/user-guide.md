# PDF2epub for Windows

Turn a PDF into an EPUB, an electronic book you can open on your reader. By default you get a plain `.epub` for any EPUB-compatible reader. Under **Book format**, turn on **Kobo format (.kepub.epub)** to add Kobo reading spans and save a KePub edition. The window and the drag-and-drop launcher save books in **Documents → PDF2epub**. If Windows keeps your Documents in OneDrive or another location, the program uses that location.

Your original PDF stays in place. If a book name already exists, the next book gets a number, such as `My Book (2).epub`.

## Set up once

1. Install Python 3.13 for Windows with **Add python.exe to PATH** and **Tcl/Tk** selected. Tcl/Tk supplies the window.
2. Open the project folder in File Explorer. You should see `PDF2epub.bat` and `requirements.txt` together.
3. Click File Explorer’s address bar, type `powershell` and press **Enter**. A terminal opens in that folder. A terminal is a window where you type commands.
4. Paste this command and press **Enter** to install the packages the program needs.

```powershell
python -m pip install -r requirements.txt
```

If you have several Python versions, the launchers first look for Python 3.13 in its usual per-user folder. If `python --version` shows a different version and you installed 3.13 there, use this setup command in PowerShell.

```powershell
& "$env:LOCALAPPDATA\Programs\Python\Python313\python.exe" -m pip install -r requirements.txt
```

**Optional scan reading.** OCR (optical character recognition) reads letters from a picture of a page. To use it, install the Tesseract engine. You can run this command in the same terminal.

```powershell
winget install --id UB-Mannheim.TesseractOCR -e
```

Keep the language files (`<code>.traineddata`) together in the project’s `tessdata` folder. This copy has Hebrew, English, Russian, Ukrainian, French, German, Spanish, Italian, Portuguese, Chinese (simplified) and Japanese. Chinese and Japanese also need their `chi_sim_vert` and `jpn_vert` files. To add another language, download its file from https://github.com/tesseract-ocr/tessdata_best into `tessdata`; it then appears in the window and in `--list-languages`. The program also checks the `tessdata` folder beside the installed `tesseract.exe`. After setup, conversion works offline.

## Convert from the window

The window has three parts: **Books** on the left, the page area in the middle and **Settings** on the right. The **System / Light / Dark** switch at the top right changes the colors.

1. Double-click **PDF2epub.bat**.
2. Click **+ Add PDFs** to pick files. Hold **Ctrl** to pick several. **+ Add folder** takes the PDFs directly inside one folder. Each book appears as a card with a small picture of its first page. Click a card to select it. **Remove** takes the selected book out of the list. **Clear all** empties the list.
3. The **Pages** tab shows small pictures of the selected PDF's pages, 48 at a time. Use the arrow buttons to see the next 48. A tag under each page shows what **Auto** layout will do with it: **Text** (the text flows and fits the screen), **Picture** (the page stays a picture) or **Scan (OCR)** (the program reads the text from the scan).
4. Every page has a check box. Clear it to leave that page out, or click the page picture to switch it. **Select all** and **Select none** change every page of the book at once. The line above the pages counts how many pages will be converted.
5. In **Settings**, check **Save books to**. Click **Browse** to choose a different folder. Pick a folder below the top level of a drive.
6. Leave **Layout** on **Auto** for a first try. Keep **Read scanned pages (OCR)** on to let the program try reading scans. Under **Languages in the book**, tick the languages the scans use (Hebrew and English by default). The line under the boxes shows whether the reading engine and the language files are available. **Keep colors** keeps color in pictures. Pictures are gray by default.
7. Click **Convert**. Each book card shows its status. The bar at the bottom tracks the current book. **Cancel** stops at the next page or between books. A page already being read can take a moment.
8. When a book is done, the **Reader preview** tab opens. It shows the new book on a six-inch reader screen. Use **Previous** and **Next** to turn pages. Font, margins and text size on your reader can change where pages break.
9. The **Activity** tab lists every step and warning. Click **Open folder** to see the saved books.

### Copy books to a Kobo

Copying works with either book format. Connect the Kobo with a USB data cable. Tap **Connect** on the reader if asked. In the window, click **Refresh**, turn on **Copy to Kobo when done**, and select the drive shown in File Explorer. The drive letter identifies the destination. The drive list also shows the serial number and firmware version when available.

Click **Convert**. Each finished book stays in the output folder. A second copy goes directly onto the selected drive. Check the **Activity** tab for its final name. Wait for the final summary. In File Explorer, right-click the Kobo drive and choose **Eject**. Wait until Windows says it is safe to disconnect, then unplug the cable and let the Kobo load the new books.

### Drag several PDFs into the drop window

1. Double-click **Convert-Drop-PDF-Here.bat**. A small window opens with the words **Drop one or more PDF files here**.
2. In File Explorer, hold **Ctrl** and select your PDFs. Drag the group into the open window. This gives the converter the exact names you selected, including percent signs. Close the drop window to cancel.
3. The console shows each saved path or error, then waits for a key. Find the books in **Documents → PDF2epub**. Dropping files uses automatic layout and scan reading. To copy during conversion, use the window’s **Copy to Kobo when done** switch.

## Choose a layout and reading direction

**Auto** makes a choice for each page. Ordinary text flows to fit the screen, so you can change the font size. A page dominated by illustrations or complex graphics may stay a picture. For a scanned page, the program tries OCR when enabled. If the engine or language data is missing, recognition fails, or too little readable text comes back, the page stays a picture.

**Flowing text** favors resizable text. **Exact pages** keeps every page as a picture. Try Exact pages for complex magazines with several columns, math formulas with symbols in precise positions, or forms with boxes that must line up. A pictured form preserves its appearance and cannot be filled in on the reader.

**RTL** means right-to-left reading, as in Hebrew. **LTR** means left-to-right, as in English. Start with **Text direction → Auto**. If a Hebrew book opens in the wrong direction, choose **Right-to-left**. For scans in Hebrew and English, keep both ticked. For one language, tick only that one. Each extra language makes reading slower. Language controls recognition. Direction controls reading order.

Some Hebrew PDFs leave a small gap inside a word, so the converted text can show a stray space from the original PDF, as in `זכאו ת`.

## Use the terminal

Open PowerShell in the project folder as described under setup. The second example creates a local folder with a space in its name. Replace the file names with your own and keep the quotation marks. For the last two examples, connect the Kobo first. Replace `E:` with its actual drive letter.

```powershell
python -m pdf2epub "My Book.pdf"
python -m pdf2epub "My Book.pdf" "Hebrew Book.pdf" -o ".\My Books"
python -m pdf2epub "My Book.pdf" -o ".\My Books" --kobo
python -m pdf2epub "Hebrew Book.pdf" -o ".\My Books" --kepub --kobo "E:"
```

Give one or more PDF paths or folder paths. A folder includes only its immediate PDF files. With no arguments, the program opens the window.

| Option | What it does |
| --- | --- |
| `-h`, `--help` | Show the command options and exit. |
| `-o "folder"` | Save books here. The terminal defaults to its current folder. |
| `--mode auto` | Choose `auto` (default, decide per page), `reflow` (flowing text), or `fixed` (exact page pictures). |
| `--ocr auto` | Choose `auto` (default, try on scans), `on` (also try on eligible picture pages with sparse text), or `off` (skip recognition). Exact pages always uses pictures. |
| `--ocr-lang heb+eng` | Select installed OCR language codes. Join multiple codes with `+`. Default is Hebrew and English, `heb+eng`. |
| `--list-languages` | Show the installed OCR language codes and names, then exit. |
| `--dir auto` | Choose `auto` (default, detect direction), `rtl` (right-to-left), or `ltr` (left-to-right). |
| `--title "Book title"` | Set the displayed title. Normally it comes from the PDF or, if missing, its filename. |
| `--author "Author name"` | Set the displayed author. Normally it comes from the PDF and may be blank. |
| `--color` | Keep color images. Without this flag images use grayscale. |
| `--max-width 1072` | Set the maximum image width in pixels. Use a positive whole number. Default is 1072. |
| `--quality 80` | Set JPEG image quality from 1 to 100. Higher values usually make larger books. Default is 80. |
| `--pages "1-3,5"` | Convert the listed pages and ranges. Count the first PDF page as 1. By default all pages are included. |
| `--kepub` | Save a Kobo edition ending in `.kepub.epub`. Use this independently of `--kobo` copying. |
| `-v` | Print page progress in the terminal. Normally it prints saved paths and errors. |
| `--gui` | Open the conversion window. |
| `--kobo` | Put this after the inputs to detect one connected Kobo. With zero or several devices, the command asks you to select a drive. Without this flag, books are saved locally. |
| `--kobo "E:"` | Copy to this specific drive. You can also give a directory that contains the Kobo’s `.kobo` folder. |

## Build the Windows program

To get a program that runs on a PC without Python, build it once:

```powershell
python packaging/build.py
```

The first build creates a private Python environment in `build\venv` and downloads the needed packages into it (internet needed once). It takes several minutes. The result is the folder `dist\PDF2epub` (about 340 MB):

- `PDF2epub.exe` opens the window. Make a desktop shortcut to it if you like.
- `pdf2epub-cli.exe` is the command line, with the same options as `python -m pdf2epub`.
- `README.md` is this guide.
- `tessdata` holds the OCR language files. Scan reading works without installing Tesseract, because the reading engine is built into the program. To add a language, put its `.traineddata` file in this folder.

Copy or zip the whole `PDF2epub` folder to move it to another PC; the `.exe` files do not work alone. Before giving the program to other people, note that PyMuPDF is licensed under the AGPL.

## If something goes wrong

- **Windows cannot find Python, or the window closes.** Open a fresh terminal in the project folder. Type `python --version`. If it fails, run the Python installer again and enable PATH. If the window still closes, run `python -m pdf2epub --gui` in that terminal to see the error. For a missing package, repeat the setup command. For a missing Tkinter module, enable Tcl/Tk in the Python installer.
- **A scan stays a picture.** Check that scan reading is enabled and Layout is Auto. Check the OCR message next to the box. If the engine is missing, install Tesseract. If data is missing, check the filenames and language codes. For a custom installation, the Windows environment variable `TESSERACT_EXE` can point to `tesseract.exe`, and `PDF2EPUB_TESSDATA` can point to the folder holding both language files. Reopen the program after changing them. Check the conversion log for pages that OCR could not read reliably.
- **No Kobo found.** Unlock the Kobo, accept its USB connection prompt and look for it in File Explorer. Try a cable that carries data. Click **Refresh** after the drive appears. With several Kobos, select the intended drive letter.
- **Copy failed.** The finished local book is in the output folder. Check that the reader is still connected, has free space and allows writing. After reconnecting, you can copy the saved book onto the Kobo with File Explorer. Eject it after the copy finishes.
- **Scan reading quality differs by language.** Hebrew, English, Russian, Ukrainian, French, German, Spanish, Italian, Portuguese and simplified Chinese read well from clean scans. Japanese line order can come out mixed, and vertical Japanese or Chinese pages are not supported. Check a few pages with **Reader preview** before copying the book.
