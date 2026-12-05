from asyncio import IncompleteReadError
from dataclasses import dataclass
from typing import Dict, Optional

import aiohttp


@dataclass
class ResolvedDownload:
    url: str
    suggested_filename: Optional[str] = None
    extra_headers: Optional[Dict[str, str]] = None


class ResolveError(Exception):
    pass


class BaseResolver:
    def matches(self, url: str) -> bool:
        raise NotImplementedError

    async def resolve(
        self, url: str, session: aiohttp.ClientSession, headers: Dict[str, str]
    ) -> ResolvedDownload:
        raise NotImplementedError

    def matches_html(self, url: str) -> bool:
        return self.matches(url)

    async def resolve_html(
        self,
        url: str,
        html_text: str,
        session: aiohttp.ClientSession,
        headers: Dict[str, str],
    ) -> Optional[ResolvedDownload]:
        return None


async def read_interstitial(resp: aiohttp.ClientResponse) -> str:
    try:
        body = await resp.content.readexactly(512 * 1024)
    except IncompleteReadError as error:
        body = error.partial

    try:
        return body.decode(resp.charset or "utf-8", errors="replace")
    except LookupError:
        return body.decode("utf-8", errors="replace")
