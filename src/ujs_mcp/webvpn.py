"""Pure standard-library Wengine WebVPN URL encoder/decoder (AES-128-CFB).

No third-party crypto dependency is required: AES-128 block encryption and
128-bit CFB mode are implemented directly using standard Python primitives.
"""

import re
import urllib.parse
from typing import List, Tuple

WEBVPN_HOST = "webvpn.ujs.edu.cn"
DEFAULT_KEY = b"wrdvpnisthebest!"
DEFAULT_IV = b"wrdvpnisthebest!"

# Standard FIPS 197 AES S-box
_SBOX: Tuple[int, ...] = (
    0x63, 0x7C, 0x77, 0x7B, 0xF2, 0x6B, 0x6F, 0xC5, 0x30, 0x01, 0x67, 0x2B, 0xFE, 0xD7, 0xAB, 0x76,
    0xCA, 0x82, 0xC9, 0x7D, 0xFA, 0x59, 0x47, 0xF0, 0xAD, 0xD4, 0xA2, 0xAF, 0x9C, 0xA4, 0x72, 0xC0,
    0xB7, 0xFD, 0x93, 0x26, 0x36, 0x3F, 0xF7, 0xCC, 0x34, 0xA5, 0xE5, 0xF1, 0x71, 0xD8, 0x31, 0x15,
    0x04, 0xC7, 0x23, 0xC3, 0x18, 0x96, 0x05, 0x9A, 0x07, 0x12, 0x80, 0xE2, 0xEB, 0x27, 0xB2, 0x75,
    0x09, 0x83, 0x2C, 0x1A, 0x1B, 0x6E, 0x5A, 0xA0, 0x52, 0x3B, 0xD6, 0xB3, 0x29, 0xE3, 0x2F, 0x84,
    0x53, 0xD1, 0x00, 0xED, 0x20, 0xFC, 0xB1, 0x5B, 0x6A, 0xCB, 0xBE, 0x39, 0x4A, 0x4C, 0x58, 0xCF,
    0xD0, 0xEF, 0xAA, 0xFB, 0x43, 0x4D, 0x33, 0x85, 0x45, 0xF9, 0x02, 0x7F, 0x50, 0x3C, 0x9F, 0xA8,
    0x51, 0xA3, 0x40, 0x8F, 0x92, 0x9D, 0x38, 0xF5, 0xBC, 0xB6, 0xDA, 0x21, 0x10, 0xFF, 0xF3, 0xD2,
    0xCD, 0x0C, 0x13, 0xEC, 0x5F, 0x97, 0x44, 0x17, 0xC4, 0xA7, 0x7E, 0x3D, 0x64, 0x5D, 0x19, 0x73,
    0x60, 0x81, 0x4F, 0xDC, 0x22, 0x2A, 0x90, 0x88, 0x46, 0xEE, 0xB8, 0x14, 0xDE, 0x5E, 0x0B, 0xDB,
    0xE0, 0x32, 0x3A, 0x0A, 0x49, 0x06, 0x24, 0x5C, 0xC2, 0xD3, 0xAC, 0x62, 0x91, 0x95, 0xE4, 0x79,
    0xE7, 0xC8, 0x37, 0x6D, 0x8D, 0xD5, 0x4E, 0xA9, 0x6C, 0x56, 0xF4, 0xEA, 0x65, 0x7A, 0xAE, 0x08,
    0xBA, 0x78, 0x25, 0x2E, 0x1C, 0xA6, 0xB4, 0xC6, 0xE8, 0xDD, 0x74, 0x1F, 0x4B, 0xBD, 0x8B, 0x8A,
    0x70, 0x3E, 0xB5, 0x66, 0x48, 0x03, 0xF6, 0x0E, 0x61, 0x35, 0x57, 0xB9, 0x86, 0xC1, 0x1D, 0x9E,
    0xE1, 0xF8, 0x98, 0x11, 0x69, 0xD9, 0x8E, 0x94, 0x9B, 0x1E, 0x87, 0xE9, 0xCE, 0x55, 0x28, 0xDF,
    0x8C, 0xA1, 0x89, 0x0D, 0xBF, 0xE6, 0x42, 0x68, 0x41, 0x99, 0x2D, 0x0F, 0xB0, 0x54, 0xBB, 0x16,
)

_RCON: Tuple[int, ...] = (0x01, 0x02, 0x04, 0x08, 0x10, 0x20, 0x40, 0x80, 0x1B, 0x36)

_WEBVPN_PATH_RE = re.compile(r"^/(https?)(?:-(\d+))?/([0-9a-fA-F]{34,})(/.*)?$")


def _xtime(a: int) -> int:
    return ((a << 1) ^ 0x1B) & 0xFF if (a & 0x80) else ((a << 1) & 0xFF)


def _expand_key_128(key: bytes) -> List[List[int]]:
    if len(key) != 16:
        raise ValueError("AES-128 key must be exactly 16 bytes")
    w: List[int] = list(key)
    for round_idx in range(10):
        t0, t1, t2, t3 = w[-4], w[-3], w[-2], w[-1]
        # RotWord + SubWord + Rcon
        t0, t1, t2, t3 = (
            _SBOX[t1] ^ _RCON[round_idx],
            _SBOX[t2],
            _SBOX[t3],
            _SBOX[t0],
        )
        t_word = (t0, t1, t2, t3)
        for j in range(4):
            w.append(w[-16] ^ t_word[j])
        for _ in range(12):
            w.append(w[-16] ^ w[-4])
    return [w[i * 16 : (i + 1) * 16] for i in range(11)]


def _aes128_encrypt_block(block: bytes, round_keys: List[List[int]]) -> bytes:
    state = [block[i] ^ round_keys[0][i] for i in range(16)]
    for rnd in range(1, 11):
        # SubBytes
        state = [_SBOX[b] for b in state]
        # ShiftRows (column-major state)
        state = [
            state[0], state[5], state[10], state[15],
            state[4], state[9], state[14], state[3],
            state[8], state[13], state[2], state[7],
            state[12], state[1], state[6], state[11],
        ]
        # MixColumns (skip on final round)
        if rnd < 10:
            mixed = [0] * 16
            for col in range(0, 16, 4):
                a0, a1, a2, a3 = state[col], state[col + 1], state[col + 2], state[col + 3]
                t = a0 ^ a1 ^ a2 ^ a3
                mixed[col] = a0 ^ t ^ _xtime(a0 ^ a1)
                mixed[col + 1] = a1 ^ t ^ _xtime(a1 ^ a2)
                mixed[col + 2] = a2 ^ t ^ _xtime(a2 ^ a3)
                mixed[col + 3] = a3 ^ t ^ _xtime(a3 ^ a0)
            state = mixed
        # AddRoundKey
        rk = round_keys[rnd]
        state = [state[i] ^ rk[i] for i in range(16)]
    return bytes(state)


def _aes128_cfb_encrypt(plaintext: bytes, key: bytes, iv: bytes) -> bytes:
    if len(iv) != 16:
        raise ValueError("AES-128-CFB IV must be exactly 16 bytes")
    round_keys = _expand_key_128(key)
    out = bytearray()
    feedback = iv
    for offset in range(0, len(plaintext), 16):
        chunk = plaintext[offset : offset + 16]
        keystream = _aes128_encrypt_block(feedback, round_keys)
        cipher_chunk = bytes(b ^ k for b, k in zip(chunk, keystream))
        out.extend(cipher_chunk)
        if len(cipher_chunk) == 16:
            feedback = cipher_chunk
    return bytes(out)


def _aes128_cfb_decrypt(ciphertext: bytes, key: bytes, iv: bytes) -> bytes:
    if len(iv) != 16:
        raise ValueError("AES-128-CFB IV must be exactly 16 bytes")
    round_keys = _expand_key_128(key)
    out = bytearray()
    feedback = iv
    for offset in range(0, len(ciphertext), 16):
        chunk = ciphertext[offset : offset + 16]
        keystream = _aes128_encrypt_block(feedback, round_keys)
        plain_chunk = bytes(b ^ k for b, k in zip(chunk, keystream))
        out.extend(plain_chunk)
        if len(chunk) == 16:
            feedback = chunk
    return bytes(out)


def encrypt_host(
    host: str,
    *,
    key: bytes = DEFAULT_KEY,
    iv: bytes = DEFAULT_IV,
) -> str:
    """Encrypt a hostname using Wengine WebVPN AES-128-CFB scheme."""
    host_clean = host.strip().lower()
    if not host_clean:
        raise ValueError("Host must not be empty")
    ciphertext = _aes128_cfb_encrypt(host_clean.encode("utf-8"), key, iv)
    return (iv + ciphertext).hex()


def decrypt_host(
    cipher_hex: str,
    *,
    key: bytes = DEFAULT_KEY,
) -> str:
    """Decrypt a Wengine WebVPN hex-encoded host segment."""
    cleaned = cipher_hex.strip()
    if len(cleaned) <= 32 or len(cleaned) % 2 != 0:
        raise ValueError("Invalid WebVPN encrypted host length")
    try:
        raw = bytes.fromhex(cleaned)
    except ValueError as exc:
        raise ValueError("WebVPN encrypted host is not valid hex") from exc
    iv, ciphertext = raw[:16], raw[16:]
    plaintext = _aes128_cfb_decrypt(ciphertext, key, iv)
    try:
        decoded = plaintext.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ValueError("Decrypted WebVPN host is not valid UTF-8") from exc
    if not decoded or any(ord(ch) < 33 or ord(ch) > 126 for ch in decoded):
        raise ValueError("Decrypted WebVPN host contains invalid characters")
    return decoded


def encode_webvpn_url(
    url: str,
    *,
    vpn_host: str = WEBVPN_HOST,
    key: bytes = DEFAULT_KEY,
    iv: bytes = DEFAULT_IV,
) -> str:
    """Rewrite an internal campus URL into a Wengine WebVPN URL."""
    parsed = urllib.parse.urlsplit(url)
    scheme = parsed.scheme.lower()
    if scheme not in ("http", "https") or not parsed.hostname:
        return url
    host = parsed.hostname.lower()
    if host == vpn_host.lower():
        return url
    proto = f"{scheme}-{parsed.port}" if parsed.port else scheme
    enc_host = encrypt_host(host, key=key, iv=iv)
    path = parsed.path if parsed.path.startswith("/") else ("/" + parsed.path if parsed.path else "/")
    return urllib.parse.urlunsplit(("https", vpn_host, f"/{proto}/{enc_host}{path}", parsed.query, parsed.fragment))


def decode_webvpn_url(
    url: str,
    *,
    vpn_host: str = WEBVPN_HOST,
    key: bytes = DEFAULT_KEY,
) -> Tuple[str, bool]:
    """Decode a Wengine WebVPN URL back to its real target URL.

    Returns ``(real_url, via_webvpn)``.
    """
    parsed = urllib.parse.urlsplit(url)
    if (parsed.hostname or "").lower() != vpn_host.lower():
        return url, False
    match = _WEBVPN_PATH_RE.match(parsed.path or "")
    if not match:
        return url, False
    scheme, port, enc_host, rest_path = match.groups()
    try:
        real_host = decrypt_host(enc_host, key=key)
    except ValueError:
        return url, False
    netloc = f"{real_host}:{port}" if port else real_host
    real_path = rest_path or "/"
    real_url = urllib.parse.urlunsplit((scheme.lower(), netloc, real_path, parsed.query, parsed.fragment))
    return real_url, True
