import unittest
from asyncio import IncompleteReadError
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock
from urllib.parse import parse_qs, urlparse

import aiohttp

from core.resolvers import ResolveError, resolve_html_interstitial, resolve_url


class TestResolvers(unittest.IsolatedAsyncioTestCase):
    async def test_google_drive_url_variants_and_account_parameters(self):
        for url in (
            "https://drive.google.com/file/d/file123/view?resourcekey=key%2B1&authuser=2",
            "https://drive.google.com/open?id=file123&resourcekey=key%2B1&authuser=2",
            "https://drive.google.com/uc?id=file123&resourcekey=key%2B1&authuser=2",
            "https://docs.google.com/uc?id=file123&resourcekey=key%2B1&authuser=2",
            "https://drive.usercontent.google.com/download?id=file123&resourcekey=key%2B1&authuser=2",
        ):
            with self.subTest(url=url):
                result = await resolve_url(url, None, {})
                self.assertEqual(
                    result.url,
                    "https://drive.usercontent.google.com/download?"
                    "id=file123&export=download&confirm=t&resourcekey=key%2B1&authuser=2",
                )

        direct_url = "https://drive.usercontent.google.com/download?id=file123&confirm=yes&uuid=abc&at=token"
        result = await resolve_url(direct_url, None, {})
        self.assertEqual(
            parse_qs(urlparse(result.url).query),
            {"id": ["file123"], "export": ["download"], "confirm": ["yes"], "uuid": ["abc"], "at": ["token"]},
        )

    async def test_google_drive_hidden_fields_and_filename(self):
        html = """
        <form id="unrelated"><input type="hidden" name="ignored" value="before"></form>
        <span class="other uc-name-size"><a>Manual <strong>&amp;</strong> guía.pdf</a> (12 MB)</span>
        <form id="download-form" action="/download?confirm=old&amp;action_token=a%2Bb">
          <input type="hidden" name="id" value="file123">
          <input type="hidden" name="export" value="download">
          <input type="hidden" name="confirm" value="yes">
          <input type="hidden" name="uuid" value="abc-123">
          <input type="hidden" name="at" value="a+b&amp;c">
          <input type="hidden" name="unknown" value="">
          <input type="hidden" name="authuser" value="3">
          <input type="text" name="ignored" value="visible">
        </form>
        <input type="hidden" name="ignored" value="outside">
        """
        url = "https://drive.usercontent.google.com/download?id=file123&resourcekey=rkey&authuser=2"
        result = await resolve_html_interstitial(url, html, None, {})
        parsed = urlparse(result.url)
        self.assertEqual((parsed.scheme, parsed.hostname, parsed.path),
                         ("https", "drive.usercontent.google.com", "/download"))
        self.assertEqual(parse_qs(parsed.query, keep_blank_values=True), {
            "action_token": ["a+b"], "id": ["file123"], "export": ["download"], "confirm": ["yes"],
            "uuid": ["abc-123"], "at": ["a+b&c"], "unknown": [""], "authuser": ["3"], "resourcekey": ["rkey"],
        })
        self.assertEqual(result.suggested_filename, "Manual & guía.pdf")

    async def test_google_drive_can_select_form_by_action(self):
        url = "https://drive.google.com/uc?id=file123"
        for action in ("https://drive.usercontent.google.com/download", "//drive.google.com/uc"):
            with self.subTest(action=action):
                result = await resolve_html_interstitial(
                    url, f'<form action="{action}"><input type="hidden" name="confirm" value="t"></form>',
                    None, {},
                )
                self.assertEqual(result.url, f"https:{action}?confirm=t" if action.startswith("//")
                                 else f"{action}?confirm=t")

        unsafe = '<form id="download-form" action="https://drive.google.com.example.org/uc"></form>'
        self.assertIsNone(await resolve_html_interstitial(url, unsafe, None, {}))

    async def test_google_drive_login_quota_and_captcha_errors(self):
        url = "https://drive.usercontent.google.com/download?id=file123"
        for html, error_text in (
            ('<a href="https://accounts.google.com/ServiceLogin">Sign in</a>', "iniciar sesión"),
            ('<form id="login-form"><input type="password"></form>', "iniciar sesión"),
            ('<form><input type="password"></form>', "iniciar sesión"),
            ("<p>Too many users have viewed or downloaded this file recently.</p>", "cuota"),
            ("<p>Demasiados usuarios han visto o descargado este archivo.</p>", "cuota"),
            ('<div class="g-recaptcha"></div>', "CAPTCHA"),
        ):
            with self.subTest(html=html), self.assertRaisesRegex(ResolveError, error_text):
                await resolve_html_interstitial(url, html, None, {})
        with self.assertRaisesRegex(ResolveError, "iniciar sesión"):
            await resolve_html_interstitial("https://accounts.google.com/signin", "<p>Continue</p>", None, {})

    async def test_dropbox_links_force_download(self):
        for path in ("/s/key/a.zip", "/scl/fi/key/a.zip", "/sh/key/folder"):
            for host in ("dropbox.com", "www.dropbox.com"):
                with self.subTest(path=path, host=host):
                    url = f"https://{host}{path}?rlkey=token&dl=0&raw=1&dl=1"
                    result = await resolve_url(url, None, {})
                    self.assertEqual(result.url, f"https://{host}{path}?rlkey=token&dl=1")

    async def test_github_only_converts_blob_links(self):
        blob = "https://github.com/user/repo/blob/main/a/b%20c.txt#L1"
        result = await resolve_url(blob, None, {})
        self.assertEqual(result.url, "https://raw.githubusercontent.com/user/repo/main/a/b%20c.txt")
        for url in (
            "https://github.com/user/repo/releases/download/v1/a.zip",
            "https://github.com/user/repo/archive/refs/heads/main.zip",
        ):
            self.assertEqual((await resolve_url(url, None, {})).url, url)

    async def test_onedrive_and_sharepoint_links_add_download(self):
        for url in (
            "https://onedrive.live.com/?id=file&download=0",
            "https://1drv.ms/u/s!file?e=key",
            "https://tenant.sharepoint.com/:u:/s/files/file?e=key",
        ):
            with self.subTest(url=url):
                result = await resolve_url(url, None, {})
                self.assertEqual(parse_qs(urlparse(result.url).query)["download"], ["1"])
                self.assertEqual((await resolve_url(result.url, None, {})).url, result.url)
        direct = "https://1drv.ms/u/s!file?download=1&token=sig%20value"
        self.assertEqual((await resolve_url(direct, None, {})).url, direct)

    async def test_mediafire_fetch_extracts_download_button_with_bounded_read(self):
        html = b"""
        <a href="https://wrong.example.org/file">Other</a>
        <a href="https://download1.mediafire.com/key/a.zip?e=1&amp;t=2" id="downloadButton">Download captcha.zip</a>
        """
        expected = "https://download1.mediafire.com/key/a.zip?e=1&t=2"
        session = MagicMock(spec=aiohttp.ClientSession)
        for url in ("https://www.mediafire.com/file/key/a.zip/file", "https://mediafire.com/download/key"):
            with self.subTest(url=url):
                read = AsyncMock(side_effect=IncompleteReadError(html, 512 * 1024))
                response = SimpleNamespace(url=url, charset="utf-8", content=SimpleNamespace(readexactly=read))
                session.get.return_value.__aenter__.return_value = response
                headers = {"User-Agent": "Test browser"}
                self.assertEqual((await resolve_url(url, session, headers)).url, expected)
                self.assertEqual(session.get.call_args.args, (url,))
                self.assertEqual(session.get.call_args.kwargs["headers"], headers)
                read.assert_awaited_once_with(512 * 1024)
                self.assertEqual((await resolve_html_interstitial(url, html.decode(), session, headers)).url, expected)

    async def test_mediafire_rejects_captcha_and_absent_or_unsafe_button(self):
        url = "https://www.mediafire.com/file/key/a.zip/file"
        for html, error_text in (
            ('<div class="g-recaptcha"></div><a id="downloadButton" href="https://cdn.example.org/a.zip">File</a>',
             "CAPTCHA"),
            ("<p>Verify you are human</p>", "CAPTCHA"),
            ("<p>CAPTCHA required</p>", "CAPTCHA"),
            ("<p>File unavailable</p>", "No se encontró"),
            ('<a id="downloadButton" href="javascript:alert(1)">Download</a>', "No se encontró"),
        ):
            with self.subTest(html=html), self.assertRaisesRegex(ResolveError, error_text):
                await resolve_html_interstitial(url, html, None, {})

    async def test_huggingface_blob_and_resolve_links(self):
        for path in ("/model/blob/main/a.bin", "/org/model/blob/dev/sub/a.bin",
                     "/datasets/org/data/blob/main/a.bin", "/org/blob/blob/main/a.bin"):
            with self.subTest(path=path):
                url = f"https://huggingface.co{path}?revision=abc&download=false"
                expected = "/resolve/".join(path.rsplit("/blob/", 1))
                result = await resolve_url(url, None, {})
                self.assertEqual(result.url, f"https://huggingface.co{expected}?revision=abc&download=true")
                self.assertEqual((await resolve_url(result.url, None, {})).url, result.url)

    async def test_pixeldrain_and_sourceforge(self):
        for url, expected in (
            ("https://pixeldrain.com/u/abc123", "https://pixeldrain.com/api/file/abc123?download"),
            ("https://sourceforge.net/projects/example/files/v1/b%20c.zip/download",
             "https://downloads.sourceforge.net/project/example/v1/b%20c.zip"),
        ):
            with self.subTest(url=url):
                self.assertEqual((await resolve_url(url, None, {})).url, expected)

    async def test_unknown_urls_and_interstitials_are_left_to_the_engine(self):
        for url in (
            "https://drive.google.com.example.org/file/d/fake/view",
            "https://drive.google.com/drive/folders/folder123",
            "https://huggingface.co/docs/hub/index",
            "https://fake-sharepoint.com/file",
            "https://example.org/file.zip",
        ):
            with self.subTest(url=url):
                self.assertEqual((await resolve_url(url, None, {})).url, url)
                self.assertIsNone(await resolve_html_interstitial(url, "<p>Unexpected</p>", None, {}))
