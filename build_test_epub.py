"""Build Hebrew RTL test books for Kobo: plain .epub, .kepub.epub, and .kepub.epub with embedded font.

Usage: python -I build_test_epub.py <out_dir> <font.ttf>
"""
import os
import sys
import uuid
import zipfile

out_dir, font_path = sys.argv[1], sys.argv[2]
uid = "urn:uuid:" + str(uuid.uuid4())

paras = [
    ("he", "בְּרֵאשִׁית בָּרָא אֱלֹהִים אֵת הַשָּׁמַיִם וְאֵת הָאָרֶץ. (עם ניקוד)"),
    ("he", "בראשית ברא אלוהים את השמים ואת הארץ. והארץ הייתה תוהו ובוהו, וחושך על פני תהום."),
    ("he", "משפט עם מספרים: בשנת 1948 הוקמה המדינה, ובשנת 2026 בדקנו את הקובו."),
    ("he", "משפט עם אנגלית בפנים: הספר הזה נקרא Kobo Aura Edition 2 והוא עובד יפה."),
    ("en", "English paragraph with Hebrew inside: the word <bdi>שלום</bdi> means peace, and <bdi>ספר</bdi> means book."),
    ("he", "סימני פיסוק: “מרכאות”, סוגריים (כאלה), מקף – וסימן שאלה? וקריאה!"),
    ("he", "פסקה ארוכה כדי לבדוק יישור לימין ושבירת שורות. " * 6),
]


def chapter(embed):
    body = []
    for i, (lang, text) in enumerate(paras, 1):
        d = "rtl" if lang == "he" else "ltr"
        body.append(
            f'<p dir="{d}" lang="{lang}" class="{d}">'
            f'<span class="koboSpan" id="kobo.{i}.1">{text}</span></p>'
        )
    font_css = ""
    if embed:
        font_css = (
            '@font-face{font-family:"TestHebrew";src:url(font.ttf);}\n'
            'body{font-family:"TestHebrew",serif;}\n'
        )
    nl = "\n"
    return f'''<?xml version="1.0" encoding="utf-8"?>
<!DOCTYPE html>
<html xmlns="http://www.w3.org/1999/xhtml" xmlns:epub="http://www.idpf.org/2007/ops" xml:lang="he" lang="he" dir="rtl">
<head><meta charset="utf-8"/><title>בדיקת עברית</title>
<style>
{font_css}body{{direction:rtl;}}
p.rtl{{direction:rtl;text-align:right;unicode-bidi:embed;}}
p.ltr{{direction:ltr;text-align:left;unicode-bidi:embed;}}
h1{{text-align:right;}}
</style></head>
<body>
<h1><span class="koboSpan" id="kobo.0.1">בדיקת עברית בקובו</span></h1>
{nl.join(body)}
<p dir="rtl" class="rtl"><span class="koboSpan" id="kobo.99.1">סוף העמוד. אם המילה "סוף" בצד ימין, RTL עובד.</span></p>
</body></html>'''


def opf(embed):
    font_item = '<item id="font" href="font.ttf" media-type="font/ttf"/>' if embed else ""
    suffix = " (גופן מוטמע)" if embed else ""
    return f'''<?xml version="1.0" encoding="utf-8"?>
<package xmlns="http://www.idpf.org/2007/opf" version="3.0" unique-identifier="uid" xml:lang="he" dir="rtl">
<metadata xmlns:dc="http://purl.org/dc/elements/1.1/">
<dc:identifier id="uid">{uid}</dc:identifier>
<dc:title dir="rtl" xml:lang="he">בדיקת עברית{suffix}</dc:title>
<dc:language>he</dc:language>
<dc:creator>Kobo Hebrew Test</dc:creator>
<meta property="dcterms:modified">2026-10-30T00:00:00Z</meta>
</metadata>
<manifest>
<item id="nav" href="nav.xhtml" media-type="application/xhtml+xml" properties="nav"/>
<item id="ch1" href="ch1.xhtml" media-type="application/xhtml+xml"/>
{font_item}
</manifest>
<spine page-progression-direction="rtl">
<itemref idref="ch1"/>
</spine>
</package>'''


NAV = '''<?xml version="1.0" encoding="utf-8"?>
<!DOCTYPE html>
<html xmlns="http://www.w3.org/1999/xhtml" xmlns:epub="http://www.idpf.org/2007/ops" xml:lang="he" dir="rtl">
<head><title>תוכן</title></head>
<body><nav epub:type="toc" id="toc"><h1>תוכן</h1><ol><li><a href="ch1.xhtml">בדיקת עברית</a></li></ol></nav></body></html>'''

CONTAINER = '''<?xml version="1.0" encoding="UTF-8"?>
<container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">
<rootfiles><rootfile full-path="OEBPS/content.opf" media-type="application/oebps-package+xml"/></rootfiles></container>'''


def build(name, embed):
    path = os.path.join(out_dir, name)
    with zipfile.ZipFile(path, "w") as z:
        z.writestr(zipfile.ZipInfo("mimetype"), "application/epub+zip", compress_type=zipfile.ZIP_STORED)
        z.writestr("META-INF/container.xml", CONTAINER, zipfile.ZIP_DEFLATED)
        z.writestr("OEBPS/content.opf", opf(embed), zipfile.ZIP_DEFLATED)
        z.writestr("OEBPS/nav.xhtml", NAV, zipfile.ZIP_DEFLATED)
        z.writestr("OEBPS/ch1.xhtml", chapter(embed), zipfile.ZIP_DEFLATED)
        if embed:
            z.write(font_path, "OEBPS/font.ttf", zipfile.ZIP_DEFLATED)
    print("built", path, os.path.getsize(path), "bytes")


os.makedirs(out_dir, exist_ok=True)
build("hebrew-test.epub", False)
build("hebrew-test.kepub.epub", False)
build("hebrew-test-embedded.kepub.epub", True)
