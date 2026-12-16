# Path A — Hebrew fonts + test book for Kobo Aura Edition 2 (Mark 6, FW 4.38)

## What is in this folder
- `fonts/` — 8 TTF files, already named the way Kobo wants (`Family-Style.ttf`).
  - **Tinos** Regular/Bold/Italic/BoldItalic — Times-like, Latin + Hebrew, full nikud. Best general pick.
  - **DavidLibre** Regular/Bold — classic Israeli book face. 23/24 nikud marks (one rare mark missing).
  - **NotoSerifHebrew** Regular/Bold — clean, full nikud, Latin glyphs included.
  - All verified with `check_fonts.py`: 27/27 Hebrew letters in every file.
- `books/` — three copies of the same test book:
  - `hebrew-test.epub` — opens in the old Adobe renderer. Expect RTL to be poor here.
  - `hebrew-test.kepub.epub` — opens in Kobo's own renderer. This is the one that should work.
  - `hebrew-test-embedded.kepub.epub` — same, with Noto Serif Hebrew embedded; pick "Publisher Default" font.
- `build_test_epub.py`, `check_fonts.py` — the scripts that made/verified the above.

## Copy to the device
1. Plug the Kobo in over USB, tap **Connect** on the device.
2. On the KOBOeReader drive root, create a folder named exactly `fonts` (lowercase) if it is not there.
3. Copy all 8 TTF files from `fonts/` into it. No subfolders.
4. Copy the three files from `books/` to the drive root (or any folder).
5. Eject the drive (Windows: Safely Remove). The Kobo shows "Processing content" and restarts.

## Test
1. Open `hebrew-test.kepub.epub`. Tap the middle of the page, tap **Aa**.
   Pick **Tinos** (or DavidLibre / NotoSerifHebrew). Squares = font without Hebrew; should not happen now.
2. Check, top to bottom:
   - Line 1 (with nikud): dots sit under/inside letters, not floating or shifted.
   - Line 3: numbers 1948 and 2026 read left-to-right inside the RTL sentence.
   - Line 4: "Kobo Aura Edition 2" stays LTR in the middle of Hebrew.
   - Line 5 (English with Hebrew words): words in correct order, not scrambled. This is the known weak spot.
   - Last line: the word "סוף" must be at the right edge.
3. Tap the **left** side of the screen: it should go forward (spine is RTL). If not: Settings > Reading settings > tap zones, or just swipe.
4. Open `hebrew-test.epub` and compare. If it looks worse, you have confirmed: always use `.kepub.epub` for Hebrew.
5. Open `hebrew-test-embedded.kepub.epub`, choose **Publisher Default** in Aa. Should look the same as (1) with Noto.

## Converting your own books
- Fastest: calibre > Preferences > Plugins > Kobo Touch device driver > tick **"Use Kobo viewer for EPUB books"**, then send to device. Calibre renames to `.kepub.epub` and adds the Kobo spans.
- Or: just rename `book.epub` to `book.kepub.epub` by hand. Works for most books.
- If pages turn the wrong way: open in Sigil / calibre editor, in `content.opf` change `<spine ...>` to `<spine ... page-progression-direction="rtl">`.
- If a book shows squares even with Tinos selected: it has an embedded font without Hebrew. In Aa pick a device font instead of Publisher Default.

## If line 5 (mixed text) is scrambled
That is a renderer bug seen on firmware 4.x and 5.x. Options, in order: wrap each Hebrew run in `<bdi>` or `<span dir="rtl">` (calibre editor search/replace), or move to Path B (KOReader), which renders bidi correctly.

## Dictionary pop-up shows squares instead of Hebrew
Verified on this device (firmware 4.38.23684): open a book, tap the middle of the page, Aa, and choose a
Hebrew-capable font (Tinos or Noto Serif Hebrew). After that the English-Hebrew dictionary pop-up shows
Hebrew. Keep that font selected in the books where you use the dictionary. No firmware patch needed.
