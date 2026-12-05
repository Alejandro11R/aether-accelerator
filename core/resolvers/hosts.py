import asyncio
import re
from html.parser import HTMLParser
from urllib.parse import parse_qsl, urlencode, urlparse

import aiohttp

from .base import BaseResolver, ResolvedDownload, ResolveError, read_interstitial


def _set_query_param(parsed, name, value, *, discard=()):
    params = [
        pair for pair in parse_qsl(parsed.query, keep_blank_values=True)
        if pair[0] != name and pair not in discard
    ]
    return parsed._replace(query=urlencode([*params, (name, value)])).geturl()


class DropboxResolver(BaseResolver):
    def matches(self, url):
        parsed = urlparse(url)
        return parsed.hostname in {"dropbox.com", "www.dropbox.com"} and parsed.path.startswith(
            ("/s/", "/scl/fi/", "/sh/")
        )

    async def resolve(self, url, session, headers):
        return ResolvedDownload(_set_query_param(urlparse(url), "dl", "1", discard=(("raw", "1"),)))


class GitHubResolver(BaseResolver):
    _BLOB_PATH = re.compile(r"^/([^/]+/[^/]+)/blob/([^/]+/.+)$")

    def matches(self, url):
        parsed = urlparse(url)
        return parsed.hostname == "github.com" and bool(self._BLOB_PATH.match(parsed.path))

    async def resolve(self, url, session, headers):
        parsed = urlparse(url)
        repo, file_path = self._BLOB_PATH.match(parsed.path).groups()
        return ResolvedDownload(parsed._replace(
            scheme="https", netloc="raw.githubusercontent.com",
            path=f"/{repo}/{file_path}", fragment="",
        ).geturl())


class OneDriveResolver(BaseResolver):
    def matches(self, url):
        host = urlparse(url).hostname or ""
        return host in {"onedrive.live.com", "1drv.ms"} or host.endswith(".sharepoint.com")

    async def resolve(self, url, session, headers):
        parsed = urlparse(url)
        downloads = [
            value for name, value in parse_qsl(parsed.query, keep_blank_values=True)
            if name == "download"
        ]
        if downloads == ["1"]:
            return ResolvedDownload(url)
        return ResolvedDownload(_set_query_param(parsed, "download", "1"))


class _MediaFireParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.download_url = None
        self.captcha = False

    def handle_starttag(self, tag, attrs):
        attrs = {name: value or "" for name, value in attrs}
        element_id = attrs.get("id", "").lower()
        classes = attrs.get("class", "").lower().split()
        if element_id in {"captcha", "captcha-form", "captcha-container"} or {
            "g-recaptcha", "h-captcha", "cf-turnstile",
        }.intersection(classes):
            self.captcha = True
        if tag == "a" and element_id == "downloadbutton":
            try:
                link = urlparse(attrs.get("href", "").strip())
            except ValueError:
                return
            if link.scheme == "https" and link.hostname and link.username is None and link.password is None:
                self.download_url = link.geturl()

    def handle_data(self, data):
        text = data.strip().casefold()
        if text == "captcha" or re.search(
            r"\b(?:verify (?:that )?you are human|(?:complete|solve|enter) (?:the )?(?:re)?captcha"
            r"|(?:re)?captcha (?:required|challenge))\b",
            text,
        ):
            self.captcha = True


class MediaFireResolver(BaseResolver):
    def matches(self, url):
        parsed = urlparse(url)
        return parsed.hostname in {"mediafire.com", "www.mediafire.com"} and bool(
            re.match(r"^/(?:file|download)/[^/]+", parsed.path)
        )

    async def resolve(self, url, session, headers):
        try:
            async with session.get(
                url, headers=headers, allow_redirects=True, timeout=aiohttp.ClientTimeout(total=10)
            ) as resp:
                return await self.resolve_html(str(resp.url), await read_interstitial(resp), session, headers)
        except (aiohttp.ClientError, asyncio.TimeoutError, ValueError):
            raise ResolveError("No se pudo consultar el enlace de descarga de MediaFire") from None

    async def resolve_html(self, url, html_text, session, headers):
        parser = _MediaFireParser()
        parser.feed(html_text)
        parser.close()
        if parser.captcha:
            raise ResolveError("MediaFire requiere completar un CAPTCHA en el navegador")
        if parser.download_url is None:
            raise ResolveError("No se encontró el enlace de descarga de MediaFire")
        return ResolvedDownload(parser.download_url)


class HuggingFaceResolver(BaseResolver):
    _FILE_PATH = re.compile(r"^/(?:datasets/|spaces/|models/)?[^/]+(?:/[^/]+)?/(blob|resolve)/[^/]+/.+$")

    def matches(self, url):
        parsed = urlparse(url)
        return parsed.hostname == "huggingface.co" and bool(self._FILE_PATH.match(parsed.path))

    async def resolve(self, url, session, headers):
        parsed = urlparse(url)
        start, end = self._FILE_PATH.match(parsed.path).span(1)
        path = f"{parsed.path[:start]}resolve{parsed.path[end:]}"
        return ResolvedDownload(_set_query_param(parsed._replace(path=path), "download", "true"))


class PixeldrainResolver(BaseResolver):
    _SHARE_PATH = re.compile(r"^/u/([^/]+)/?$")

    def matches(self, url):
        parsed = urlparse(url)
        return parsed.hostname == "pixeldrain.com" and bool(self._SHARE_PATH.match(parsed.path))

    async def resolve(self, url, session, headers):
        file_id = self._SHARE_PATH.match(urlparse(url).path).group(1)
        return ResolvedDownload(f"https://pixeldrain.com/api/file/{file_id}?download")


class SourceForgeResolver(BaseResolver):
    _SHARE_PATH = re.compile(r"^/projects/([^/]+)/files/(.+)/download/?$")

    def matches(self, url):
        parsed = urlparse(url)
        return parsed.hostname == "sourceforge.net" and bool(self._SHARE_PATH.match(parsed.path))

    async def resolve(self, url, session, headers):
        parsed = urlparse(url)
        project, file_path = self._SHARE_PATH.match(parsed.path).groups()
        return ResolvedDownload(parsed._replace(
            scheme="https", netloc="downloads.sourceforge.net",
            path=f"/project/{project}/{file_path}", fragment="",
        ).geturl())
