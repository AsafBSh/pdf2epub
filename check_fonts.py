import sys, glob, os
from fontTools.ttLib import TTFont
for f in sorted(glob.glob(os.path.join(sys.argv[1], "*.ttf"))):
    cmap = TTFont(f).getBestCmap()
    heb = sum(1 for c in range(0x05D0, 0x05EB) if c in cmap)      # letters, 27
    nik = sum(1 for c in range(0x05B0, 0x05C8) if c in cmap)      # nikud/marks, 24
    lat = sum(1 for c in range(0x41, 0x7B) if c in cmap)          # basic Latin, 58
    print(f"{os.path.basename(f):32} letters {heb:2}/27  nikud {nik:2}/24  latin {lat:2}/58  glyphs {len(cmap)}")
