"""Tests for pure-stdlib Wengine WebVPN AES-128-CFB URL codec."""

import unittest

from ujs_mcp.webvpn import decode_webvpn_url, decrypt_host, encode_webvpn_url, encrypt_host


class WebVpnCodecTest(unittest.TestCase):
    def test_decrypt_known_ujs_ykt_host(self) -> None:
        cipher = "77726476706e69737468656265737421e9fc55d2323a7b1e7b0c9ce29b5b"
        self.assertEqual(decrypt_host(cipher), "ykt.ujs.edu.cn")

    def test_roundtrip_hosts(self) -> None:
        for host in ("ykt.ujs.edu.cn", "ehall.ujs.edu.cn", "jwxt.ujs.edu.cn"):
            enc = encrypt_host(host)
            self.assertEqual(decrypt_host(enc), host)

    def test_url_encode_decode_roundtrip(self) -> None:
        raw_url = "https://ykt.ujs.edu.cn/sample.jsp?type=SampleDetail&id=100001"
        vpn_url = encode_webvpn_url(raw_url)
        self.assertTrue(vpn_url.startswith("https://webvpn.ujs.edu.cn/https/"))
        decoded, via_vpn = decode_webvpn_url(vpn_url)
        self.assertTrue(via_vpn)
        self.assertEqual(decoded, raw_url)

    def test_url_with_port(self) -> None:
        raw_url = "http://jwxt.ujs.edu.cn:8080/api/schedule?week=5"
        vpn_url = encode_webvpn_url(raw_url)
        self.assertIn("/http-8080/", vpn_url)
        decoded, via_vpn = decode_webvpn_url(vpn_url)
        self.assertTrue(via_vpn)
        self.assertEqual(decoded, raw_url)

    def test_non_webvpn_url_passthrough(self) -> None:
        url = "https://pass.ujs.edu.cn/cas/login"
        decoded, via_vpn = decode_webvpn_url(url)
        self.assertFalse(via_vpn)
        self.assertEqual(decoded, url)

    def test_decrypt_invalid_raises(self) -> None:
        with self.assertRaises(ValueError):
            decrypt_host("not-hex")


if __name__ == "__main__":
    unittest.main()
