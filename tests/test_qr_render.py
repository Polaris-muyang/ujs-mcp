"""Tests for pure-stdlib PNG decoder, terminal QR renderer, and CAS form parser."""

import struct
import unittest
import zlib

from ujs_mcp.auth import parse_qr_login_form
from ujs_mcp.errors import QrLoginError
from ujs_mcp.qr_render import (
    build_scannable_png,
    decode_png_to_grayscale,
    extract_qr_modules,
    render_png_to_terminal,
)


def _make_png(width: int, height: int, pixels: bytes, color_type: int, filter_type: int = 0) -> bytes:
    """Build a minimal valid PNG byte stream."""
    bpp = {0: 1, 2: 3, 6: 4}[color_type]
    stride = width * bpp
    raw_rows = bytearray()
    for y in range(height):
        row = pixels[y * stride : (y + 1) * stride]
        if filter_type == 0:
            raw_rows.append(0)
            raw_rows.extend(row)
        elif filter_type == 1:
            raw_rows.append(1)
            for i in range(stride):
                left = row[i - bpp] if i >= bpp else 0
                raw_rows.append((row[i] - left) & 0xFF)
        else:
            raise ValueError("Unsupported helper filter")

    def chunk(tag: bytes, data: bytes) -> bytes:
        crc = zlib.crc32(tag + data) & 0xFFFFFFFF
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", crc)

    ihdr = struct.pack(">IIBBBBB", width, height, 8, color_type, 0, 0, 0)
    idat = zlib.compress(bytes(raw_rows))
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", idat) + chunk(b"IEND", b"")


class QrRenderAndFormParserTest(unittest.TestCase):
    def test_decode_rgb_png_with_sub_filter(self) -> None:
        # 4x4 checkerboard in RGB
        pixels = bytearray()
        for y in range(4):
            for x in range(4):
                c = 0 if (x + y) % 2 == 0 else 255
                pixels.extend((c, c, c))
        png = _make_png(4, 4, bytes(pixels), color_type=2, filter_type=1)
        gray = decode_png_to_grayscale(png)
        self.assertEqual(len(gray), 4)
        self.assertEqual(gray[0][0], 0)
        self.assertEqual(gray[0][1], 255)
        self.assertEqual(gray[1][0], 255)
        self.assertEqual(gray[1][1], 0)

    def test_decode_grayscale_and_render_terminal(self) -> None:
        w = h = 6
        pixels = bytearray()
        for y in range(h):
            for x in range(w):
                dark = x in (1, 4) or y in (1, 4)
                pixels.append(0 if dark else 255)
        png = _make_png(w, h, bytes(pixels), color_type=0, filter_type=0)
        art = render_png_to_terminal(png, max_width=20, quiet_zone=1, use_ansi=False)
        self.assertTrue(len(art) > 0)
        self.assertTrue(any(ch in art for ch in ("█", "▀", "▄")))

    def test_extract_exact_45x45_qr_modules_without_distortion(self) -> None:
        n = 45
        scale = 3
        border = 6
        grid = [[False] * n for _ in range(n)]

        def place_finder(ox: int, oy: int) -> None:
            for dy in range(7):
                for dx in range(7):
                    ring = dx in (0, 6) or dy in (0, 6)
                    center = 2 <= dx <= 4 and 2 <= dy <= 4
                    grid[oy + dy][ox + dx] = ring or center

        place_finder(0, 0)
        place_finder(n - 7, 0)
        place_finder(0, n - 7)
        # Checker timing patterns + sample payload modules
        for i in range(8, n - 8):
            grid[6][i] = (i % 2 == 0)
            grid[i][6] = (i % 2 == 0)
        for y in range(10, 35, 3):
            for x in range(10, 35, 2):
                grid[y][x] = True

        img_size = n * scale + border * 2
        pixels = bytearray()
        for py in range(img_size):
            for px in range(img_size):
                if border <= px < img_size - border and border <= py < img_size - border:
                    dark = grid[(py - border) // scale][(px - border) // scale]
                else:
                    dark = False
                c = 0 if dark else 255
                pixels.extend((c, c, c))
        png = _make_png(img_size, img_size, bytes(pixels), color_type=2, filter_type=0)

        extracted = extract_qr_modules(png)
        self.assertEqual(len(extracted), n)
        self.assertEqual(len(extracted[0]), n)
        self.assertEqual(extracted, grid)

        upscaled = build_scannable_png(png, scale=8, quiet_zone=4)
        self.assertTrue(upscaled.startswith(b"\x89PNG\r\n\x1a\n"))
        up_w, up_h = struct.unpack(">II", upscaled[16:24])
        self.assertEqual((up_w, up_h), ((n + 8) * 8, (n + 8) * 8))

        art = render_png_to_terminal(png, use_ansi=False)
        lines = art.splitlines()
        self.assertEqual(len(lines), (n + 4 + 1) // 2)  # 25 rows, no dropped modules
        self.assertEqual(len(lines[0]), n + 4)  # 49 cols exact

    def test_parse_qr_login_form(self) -> None:
        sample_html = """
        <html><body>
          <form id="casLoginForm" action="/cas/login"><input type="hidden" name="lt" value="WRONG"/></form>
          <form id="qrLoginForm" action="/cas/login;jsessionid=ABC123" method="post">
            <input type="hidden" name="lt" value="LT-DEMO-1"/>
            <input type="hidden" name="uuid" id="uuid" value=""/>
            <input type="hidden" name="dllt" value="qrLogin"/>
            <input type="hidden" name="execution" value="e1s1"/>
            <input type="hidden" name="_eventId" value="submit"/>
            <input type="hidden" name="rmShown" value="1"/>
          </form>
        </body></html>
        """
        parsed = parse_qr_login_form(sample_html)
        self.assertEqual(parsed["action"], "/cas/login;jsessionid=ABC123")
        self.assertEqual(parsed["fields"]["lt"], "LT-DEMO-1")
        self.assertEqual(parsed["fields"]["dllt"], "qrLogin")
        self.assertEqual(parsed["fields"]["execution"], "e1s1")

    def test_parse_qr_login_form_missing_raises(self) -> None:
        with self.assertRaises(QrLoginError):
            parse_qr_login_form("<html><body>no form</body></html>")


if __name__ == "__main__":
    unittest.main()
