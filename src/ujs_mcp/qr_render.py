"""Pure standard-library PNG decoder, lossless QR module extractor, and renderer.

Supports 8-bit non-interlaced PNG images with color types 0 (grayscale),
2 (RGB), 3 (indexed palette), and 6 (RGBA), including all 5 PNG row filters.
"""

import ctypes
import struct
import sys
import zlib
from typing import List, Optional, Tuple

PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"


def _paeth_predictor(a: int, b: int, c: int) -> int:
    p = a + b - c
    pa = abs(p - a)
    pb = abs(p - b)
    pc = abs(p - c)
    if pa <= pb and pa <= pc:
        return a
    if pb <= pc:
        return b
    return c


def _unfilter_rows(raw: bytes, width: int, height: int, bpp: int) -> List[bytes]:
    stride = width * bpp
    expected = height * (stride + 1)
    if len(raw) < expected:
        raise ValueError(f"PNG image data truncated: got {len(raw)} bytes, expected {expected}")
    rows: List[bytes] = []
    prev = bytearray(stride)
    offset = 0
    for _ in range(height):
        filt = raw[offset]
        offset += 1
        src = raw[offset : offset + stride]
        offset += stride
        cur = bytearray(stride)
        if filt == 0:  # None
            cur[:] = src
        elif filt == 1:  # Sub
            for i in range(stride):
                left = cur[i - bpp] if i >= bpp else 0
                cur[i] = (src[i] + left) & 0xFF
        elif filt == 2:  # Up
            for i in range(stride):
                cur[i] = (src[i] + prev[i]) & 0xFF
        elif filt == 3:  # Average
            for i in range(stride):
                left = cur[i - bpp] if i >= bpp else 0
                up = prev[i]
                cur[i] = (src[i] + ((left + up) >> 1)) & 0xFF
        elif filt == 4:  # Paeth
            for i in range(stride):
                left = cur[i - bpp] if i >= bpp else 0
                up = prev[i]
                up_left = prev[i - bpp] if i >= bpp else 0
                cur[i] = (src[i] + _paeth_predictor(left, up, up_left)) & 0xFF
        else:
            raise ValueError(f"Unsupported PNG filter type: {filt}")
        rows.append(bytes(cur))
        prev = cur
    return rows


def decode_png_to_grayscale(png_bytes: bytes) -> List[List[int]]:
    """Decode PNG bytes into a 2D matrix of grayscale luminance values (0..255)."""
    if not png_bytes.startswith(PNG_SIGNATURE):
        raise ValueError("Invalid PNG signature")

    pos = len(PNG_SIGNATURE)
    width = 0
    height = 0
    bit_depth = 0
    color_type = -1
    interlace = 0
    palette: List[Tuple[int, int, int]] = []
    idat_chunks: List[bytes] = []

    while pos + 8 <= len(png_bytes):
        length, chunk_type = struct.unpack(">I4s", png_bytes[pos : pos + 8])
        pos += 8
        if pos + length + 4 > len(png_bytes):
            raise ValueError("Truncated PNG chunk")
        data = png_bytes[pos : pos + length]
        pos += length + 4  # skip CRC

        if chunk_type == b"IHDR":
            width, height, bit_depth, color_type, comp, flt, interlace = struct.unpack(">IIBBBBB", data)
            if comp != 0 or flt != 0:
                raise ValueError("Unsupported PNG compression/filter method")
        elif chunk_type == b"PLTE":
            palette = [
                (data[i], data[i + 1], data[i + 2])
                for i in range(0, len(data) - (len(data) % 3), 3)
            ]
        elif chunk_type == b"IDAT":
            idat_chunks.append(data)
        elif chunk_type == b"IEND":
            break

    if width <= 0 or height <= 0:
        raise ValueError("PNG missing valid IHDR chunk")
    if bit_depth != 8:
        raise ValueError(f"Unsupported PNG bit depth: {bit_depth} (only 8-bit supported)")
    if interlace != 0:
        raise ValueError("Interlaced PNG is not supported")

    bpp_map = {0: 1, 2: 3, 3: 1, 6: 4}
    if color_type not in bpp_map:
        raise ValueError(f"Unsupported PNG color type: {color_type}")
    bpp = bpp_map[color_type]

    if not idat_chunks:
        raise ValueError("PNG missing IDAT chunk")

    raw = zlib.decompress(b"".join(idat_chunks))
    rows = _unfilter_rows(raw, width, height, bpp)

    gray: List[List[int]] = []
    for row in rows:
        out_row: List[int] = []
        if color_type == 0:
            out_row = list(row)
        elif color_type == 2:
            for x in range(0, width * 3, 3):
                r, g, b = row[x], row[x + 1], row[x + 2]
                out_row.append((299 * r + 587 * g + 114 * b) // 1000)
        elif color_type == 3:
            for idx in row:
                if idx < len(palette):
                    r, g, b = palette[idx]
                    out_row.append((299 * r + 587 * g + 114 * b) // 1000)
                else:
                    out_row.append(255)
        else:  # color_type == 6 (RGBA composited over white background)
            for x in range(0, width * 4, 4):
                r, g, b, a = row[x], row[x + 1], row[x + 2], row[x + 3]
                if a < 255:
                    inv = 255 - a
                    r = (r * a + 255 * inv) // 255
                    g = (g * a + 255 * inv) // 255
                    b = (b * a + 255 * inv) // 255
                out_row.append((299 * r + 587 * g + 114 * b) // 1000)
        gray.append(out_row)
    return gray


def _to_dark_matrix(gray: List[List[int]], threshold: int = 128) -> List[List[bool]]:
    return [[px < threshold for px in row] for row in gray]


def _crop_border(matrix: List[List[bool]]) -> List[List[bool]]:
    height = len(matrix)
    if height == 0:
        return matrix
    width = len(matrix[0])
    min_y, max_y = height, -1
    min_x, max_x = width, -1
    for y, row in enumerate(matrix):
        for x, is_dark in enumerate(row):
            if is_dark:
                if y < min_y:
                    min_y = y
                if y > max_y:
                    max_y = y
                if x < min_x:
                    min_x = x
                if x > max_x:
                    max_x = x
    if max_y < min_y or max_x < min_x:
        return matrix
    return [row[min_x : max_x + 1] for row in matrix[min_y : max_y + 1]]


def _detect_module_size(matrix: List[List[bool]]) -> Optional[float]:
    """Detect exact QR module pixel size from the top-left 7-module finder bar."""
    height = len(matrix)
    width = len(matrix[0]) if height else 0
    if height < 7 or width < 7:
        return None

    # Primary: top-left finder pattern top edge is always 7 dark modules wide.
    row0 = matrix[0]
    top_run = 0
    for is_dark in row0:
        if is_dark:
            top_run += 1
        else:
            break
    if top_run >= 7:
        candidate = top_run / 7.0
        est_modules = width / candidate
        nearest_qr = round((est_modules - 17.0) / 4.0) * 4 + 17
        if 21 <= nearest_qr <= 177 and abs(est_modules - nearest_qr) <= 0.6:
            return width / float(nearest_qr)
        if top_run % 7 == 0 and 17 <= round(est_modules) <= 177:
            return candidate

    # Fallback: smallest positive run across sampled rows.
    runs: List[int] = []
    sample_rows = sorted({0, height // 14, height // 7, height - 1 - (height // 14), height - 1})
    for y in sample_rows:
        row = matrix[y]
        if not row:
            continue
        cur = row[0]
        count = 1
        for px in row[1:]:
            if px == cur:
                count += 1
            else:
                runs.append(count)
                cur = px
                count = 1
        runs.append(count)
    positive = sorted(r for r in runs if r > 0)
    if positive and 1 <= positive[0] <= max(1, height // 15):
        return float(positive[0])
    return None


def extract_qr_modules(png_bytes: bytes) -> List[List[bool]]:
    """Decode a QR PNG and return the exact lossless 2D boolean module matrix."""
    gray = decode_png_to_grayscale(png_bytes)
    dark = _to_dark_matrix(gray)
    cropped = _crop_border(dark)
    height = len(cropped)
    width = len(cropped[0]) if height else 0
    if height == 0 or width == 0:
        return []

    module_size = _detect_module_size(cropped)
    if module_size and module_size >= 1.0:
        mod_w = max(1, round(width / module_size))
        mod_h = max(1, round(height / module_size))
        if 17 <= mod_w <= 177 and 17 <= mod_h <= 177:
            modules: List[List[bool]] = []
            for my in range(mod_h):
                sy = min(height - 1, int((my + 0.5) * height / mod_h))
                row: List[bool] = []
                for mx in range(mod_w):
                    sx = min(width - 1, int((mx + 0.5) * width / mod_w))
                    row.append(cropped[sy][sx])
                modules.append(row)
            return modules

    return cropped


def _resample_if_oversized(matrix: List[List[bool]], max_width: int) -> List[List[bool]]:
    height = len(matrix)
    width = len(matrix[0]) if height else 0
    if width == 0 or height == 0 or width <= max_width:
        return matrix
    target_w = max_width
    target_h = max(1, round(height * target_w / width))
    sampled: List[List[bool]] = []
    for ty in range(target_h):
        sy = min(height - 1, int((ty + 0.5) * height / target_h))
        row: List[bool] = []
        for tx in range(target_w):
            sx = min(width - 1, int((tx + 0.5) * width / target_w))
            row.append(matrix[sy][sx])
        sampled.append(row)
    return sampled


def _add_quiet_zone(matrix: List[List[bool]], border: int = 2) -> List[List[bool]]:
    if border <= 0 or not matrix:
        return matrix
    width = len(matrix[0])
    blank_row = [False] * (width + border * 2)
    padded = [blank_row[:] for _ in range(border)]
    pad = [False] * border
    for row in matrix:
        padded.append(pad + row + pad)
    padded.extend(blank_row[:] for _ in range(border))
    return padded


def _png_chunk(tag: bytes, data: bytes) -> bytes:
    crc = zlib.crc32(tag + data) & 0xFFFFFFFF
    return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", crc)


def encode_grayscale_png(
    modules: List[List[bool]],
    *,
    scale: int = 8,
    quiet_zone: int = 4,
) -> bytes:
    """Encode a 2D boolean QR module matrix into a crisp white-background PNG."""
    padded = _add_quiet_zone(modules, border=max(0, int(quiet_zone)))
    if not padded:
        raise ValueError("Cannot encode empty QR matrix")
    sc = max(1, int(scale))
    height = len(padded) * sc
    width = len(padded[0]) * sc

    raw_rows = bytearray()
    for row in padded:
        expanded = bytearray()
        for cell_dark in row:
            val = 0 if cell_dark else 255
            expanded.extend([val] * sc)
        for _ in range(sc):
            raw_rows.append(0)  # Filter None
            raw_rows.extend(expanded)

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 0, 0, 0, 0)
    idat = zlib.compress(bytes(raw_rows), level=6)
    return PNG_SIGNATURE + _png_chunk(b"IHDR", ihdr) + _png_chunk(b"IDAT", idat) + _png_chunk(b"IEND", b"")


def build_scannable_png(
    png_bytes: bytes,
    *,
    scale: int = 8,
    quiet_zone: int = 4,
) -> bytes:
    """Return a crisp, upscaled black-on-white QR PNG from raw CAS PNG bytes."""
    modules = extract_qr_modules(png_bytes)
    if not modules:
        return png_bytes
    return encode_grayscale_png(modules, scale=scale, quiet_zone=quiet_zone)


def enable_windows_ansi() -> bool:
    """Enable VT100/ANSI escape processing on Windows consoles when possible."""
    if not sys.platform.startswith("win"):
        return True
    try:
        kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
        std_error_handle = -12
        enable_vt = 0x0004
        handle = kernel32.GetStdHandle(std_error_handle)
        if handle in (0, -1):
            return False
        mode = ctypes.c_uint32()
        if not kernel32.GetConsoleMode(handle, ctypes.byref(mode)):
            return False
        if mode.value & enable_vt:
            return True
        return bool(kernel32.SetConsoleMode(handle, mode.value | enable_vt))
    except Exception:
        return False


def render_png_to_terminal(
    png_bytes: bytes,
    *,
    max_width: int = 65,
    quiet_zone: int = 2,
    invert: bool = True,
    use_ansi: bool = True,
) -> str:
    """Decode a QR PNG and render it losslessly with Unicode half-block characters.

    Uses ``max_width=65`` by default so standard QR versions up to Version 10
    (including UJS's 45x45 Version 7 QR code) render 1:1 without dropping modules.
    """
    extracted = extract_qr_modules(png_bytes)
    if not extracted:
        return ""
    max_inner = max(17, max_width - quiet_zone * 2)
    # Only resample if genuinely larger than max_inner (never distort standard 45x45 QR).
    scaled = _resample_if_oversized(extracted, max_width=max_inner)
    modules = _add_quiet_zone(scaled, border=quiet_zone)

    lines: List[str] = []
    height = len(modules)
    width = len(modules[0])

    if use_ansi:
        # Explicit crisp black-on-white cells (fg=30 black, bg=47 white) avoid
        # blue PowerShell console bleed-through between glyph lines.
        prefix = "\x1b[30;47m"
        reset = "\x1b[0m"
        for y in range(0, height, 2):
            upper_row = modules[y]
            lower_row = modules[y + 1] if y + 1 < height else [False] * width
            chars: List[str] = []
            for x in range(width):
                top_dark = upper_row[x]
                bot_dark = lower_row[x]
                if top_dark and bot_dark:
                    chars.append("█")
                elif top_dark and not bot_dark:
                    chars.append("▀")
                elif not top_dark and bot_dark:
                    chars.append("▄")
                else:
                    chars.append(" ")
            lines.append(prefix + "".join(chars) + reset)
        return "\n".join(lines)

    def is_ink(cell_dark: bool) -> bool:
        return (not cell_dark) if invert else cell_dark

    for y in range(0, height, 2):
        upper_row = modules[y]
        lower_row = modules[y + 1] if y + 1 < height else [False] * width
        chars = []
        for x in range(width):
            top = is_ink(upper_row[x])
            bot = is_ink(lower_row[x])
            if top and bot:
                chars.append("█")
            elif top and not bot:
                chars.append("▀")
            elif not top and bot:
                chars.append("▄")
            else:
                chars.append(" ")
        lines.append("".join(chars))
    return "\n".join(lines)
