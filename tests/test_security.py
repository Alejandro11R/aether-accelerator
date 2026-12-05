import os
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from core.security import (
    ensure_within_directory,
    sanitize_remote_filename,
    sanitize_request_headers,
    validate_custom_filename,
    validate_output_dir,
)


class TestSecurityValidation(unittest.TestCase):
    def test_sanitize_request_headers_normalizes_only_allowed_nonempty_values(self):
        raw = {
            "cOoKiE": "  session=123  ",
            "REFERER": " https://example.org/path ",
            "uSeR-aGeNt": "   ",
            "Authorization": "Bearer secret",
            "X-Other": "value",
        }
        self.assertEqual(sanitize_request_headers(raw), {
            "Cookie": "session=123",
            "Referer": "https://example.org/path",
        })
        self.assertEqual(sanitize_request_headers(None), {})
        self.assertEqual(sanitize_request_headers({"User-Agent": " Aether Test "}), {"User-Agent": "Aether Test"})
        self.assertEqual(sanitize_request_headers({"Referer": "http://localhost"}), {"Referer": "http://localhost"})

    def test_sanitize_request_headers_rejects_types_and_controls_even_in_ignored_headers(self):
        invalid_headers = [[], "Cookie: a=b", 12, {1: "x"}, {"Ignored": 42}]
        for char in "\r\n\x00":
            invalid_headers.extend(({"Ignored" + char: "value"}, {"Ignored": "value" + char}))
        for raw in invalid_headers:
            with self.subTest(raw=raw), self.assertRaises(ValueError):
                sanitize_request_headers(raw)

    def test_sanitize_request_headers_rejects_invalid_referers(self):
        for referer in ("javascript:alert(1)", "//example.org", "https:///room", "https://[invalid"):
            with self.subTest(referer=referer), self.assertRaisesRegex(ValueError, "Referer"):
                sanitize_request_headers({"Referer": referer})

    def test_sanitize_request_headers_enforces_limits_after_trimming(self):
        for name, limit, prefix in (
            ("Cookie", 16384, "sid="), ("Referer", 2048, "https://example.org/"), ("User-Agent", 1024, ""),
        ):
            with self.subTest(name=name):
                value = prefix + "a" * (limit - len(prefix))
                self.assertEqual(sanitize_request_headers({name: f" {value} "}), {name: value})
                with self.assertRaisesRegex(ValueError, name):
                    sanitize_request_headers({name: value + "a"})

    def test_validate_custom_filename_accepts_safe_names(self):
        self.assertEqual(validate_custom_filename("  ubuntu-24.04.iso  "), "ubuntu-24.04.iso")
        self.assertEqual(validate_custom_filename("archivo_v1.2.tar.gz"), "archivo_v1.2.tar.gz")

    def test_validate_custom_filename_rejects_traversal_hidden_and_reserved(self):
        bad_names = [
            "",
            "   ",
            ".bashrc",
            "..",
            "../evil.sh",
            r"sub\..\..\evil.sh",
            "/etc/passwd",
            "C:\\Windows\\system32\\cmd.exe",
            "bad\x00name.bin",
            "CON",
            "nul.txt",
            "com1",
            "LPT9.log",
            "bad:name?.iso",
        ]
        for name in bad_names:
            with self.subTest(name=name):
                with self.assertRaises(ValueError):
                    validate_custom_filename(name)

    def test_sanitize_remote_filename_cleans_paths_encoded_traversal_and_reserved(self):
        self.assertEqual(sanitize_remote_filename("../../%2e%2e/etc/passwd"), "passwd")
        self.assertEqual(sanitize_remote_filename(r"folder\..\..\\.bashrc"), "bashrc")
        self.assertEqual(sanitize_remote_filename("CON.txt"), "_CON.txt")
        self.assertEqual(sanitize_remote_filename("..."), "download.bin")
        self.assertEqual(sanitize_remote_filename("bad<script>?.iso"), "bad_script__.iso")

    def _create_symlink_or_skip(self, target: str, link_path: str) -> None:
        try:
            os.symlink(target, link_path)
        except (OSError, NotImplementedError):
            self.skipTest("Symlinks require elevated privileges on this OS")

    def test_validate_output_dir_policies(self):
        with tempfile.TemporaryDirectory() as tmp_home, tempfile.TemporaryDirectory() as outside_dir:
            default_dir = os.path.join(tmp_home, "Downloads", "Aether")
            os.makedirs(default_dir, exist_ok=True)
            safe_sub = os.path.join(tmp_home, "Videos")
            os.makedirs(safe_sub, exist_ok=True)
            hidden_dir = os.path.join(tmp_home, ".ssh")
            os.makedirs(hidden_dir, exist_ok=True)
            nested_hidden = os.path.join(tmp_home, "Downloads", ".hidden")
            os.makedirs(nested_hidden, exist_ok=True)

            with patch("os.path.expanduser", side_effect=lambda p: tmp_home if p == "~" else p.replace("~/", tmp_home + "/", 1)):
                self.assertEqual(validate_output_dir(None, default_dir), os.path.realpath(default_dir))
                self.assertEqual(validate_output_dir("", default_dir), os.path.realpath(default_dir))
                self.assertEqual(validate_output_dir("~/Videos", default_dir), os.path.realpath(safe_sub))

                for forbidden in [tmp_home, "~", hidden_dir, nested_hidden, outside_dir]:
                    with self.subTest(forbidden=forbidden):
                        with self.assertRaises(ValueError):
                            validate_output_dir(forbidden, default_dir)

    def test_validate_output_dir_rejects_symlink_escape(self):
        with tempfile.TemporaryDirectory() as tmp_home, tempfile.TemporaryDirectory() as outside_dir:
            default_dir = os.path.join(tmp_home, "Downloads", "Aether")
            os.makedirs(default_dir, exist_ok=True)

            symlink_escape = os.path.join(tmp_home, "Downloads", "escape_link")
            self._create_symlink_or_skip(outside_dir, symlink_escape)

            with patch("os.path.expanduser", side_effect=lambda p: tmp_home if p == "~" else p.replace("~/", tmp_home + "/", 1)):
                with self.assertRaises(ValueError):
                    validate_output_dir(symlink_escape, default_dir)

    def test_ensure_within_directory_blocks_escapes(self):
        with tempfile.TemporaryDirectory() as base_dir, tempfile.TemporaryDirectory() as outside_dir:
            inside = os.path.join(base_dir, "file.bin")
            self.assertEqual(ensure_within_directory(base_dir, inside), os.path.realpath(inside))
            with self.assertRaises(ValueError):
                ensure_within_directory(base_dir, os.path.join(base_dir, "..", "evil.bin"))
            with self.assertRaises(ValueError):
                ensure_within_directory(base_dir, os.path.join(outside_dir, "evil.bin"))

    def test_additional_edge_cases(self):
        self.assertEqual(
            sanitize_remote_filename("%252e%252e%252f%252e%252e%252fetc%252fpasswd"),
            "passwd",
        )
        self.assertEqual(sanitize_remote_filename("///"), "download.bin")
        self.assertEqual(sanitize_remote_filename("a/b/.."), "download.bin")
        with self.assertRaises(ValueError):
            validate_custom_filename("trailing.")

    def test_ensure_within_directory_blocks_symlink_escape(self):
        with tempfile.TemporaryDirectory() as base_dir, tempfile.TemporaryDirectory() as outside_dir:
            link_path = os.path.join(base_dir, "link.bin")
            self._create_symlink_or_skip(os.path.join(outside_dir, "secret.bin"), link_path)
            with self.assertRaises(ValueError):
                ensure_within_directory(base_dir, link_path)


if __name__ == "__main__":
    unittest.main()
