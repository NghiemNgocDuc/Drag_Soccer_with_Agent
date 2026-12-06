"""Build lossless WOFF2 assets from the checked-in TTF originals.

Developer-only dependencies: fonttools and brotli. No runtime dependency.
Run from the repository root: python tools/compress_fonts.py
"""
from pathlib import Path
import hashlib
import io
import re

from fontTools.ttLib import TTFont

ROOT = Path(__file__).resolve().parents[1]
FONTS = ROOT / 'static/vendor/fonts'


def main():
    original_bytes = compressed_bytes = 0
    for sheet in (FONTS / 'be-vietnam.css', FONTS / 'space-grotesk.css'):
        css = sheet.read_text(encoding='utf-8')
        def convert(match):
            nonlocal original_bytes, compressed_bytes
            stem = re.sub(r'\.[0-9a-f]{16}\.woff2$', '', match[1])
            stem = re.sub(r'\.ttf$', '', stem)
            source = FONTS / (stem + '.ttf')
            font = TTFont(source, recalcTimestamp=False)
            font.flavor = 'woff2'
            stream = io.BytesIO()
            font.save(stream)
            data = stream.getvalue()
            restored = TTFont(io.BytesIO(data))
            assert restored.getBestCmap() == font.getBestCmap()
            assert restored.getGlyphOrder() == font.getGlyphOrder()
            assert restored['hmtx'].metrics == font['hmtx'].metrics
            assert len(data) < source.stat().st_size
            name = stem + '.' + hashlib.sha256(data).hexdigest()[:16] + '.woff2'
            (FONTS / name).write_bytes(data)
            original_bytes += source.stat().st_size
            compressed_bytes += len(data)
            return "url(/static/vendor/fonts/" + name + ") format('woff2')"
        css, count = re.subn(r"url\(/static/vendor/fonts/([^\)]+)\) format\('(?:truetype|woff2)'\)", convert, css)
        assert count > 0
        sheet.write_text(css, encoding='utf-8', newline='\n')
    print(f'Fonts: {original_bytes:,} -> {compressed_bytes:,} bytes ({(1-compressed_bytes/original_bytes):.1%} smaller); all glyph maps and advances preserved.')


if __name__ == '__main__':
    main()
