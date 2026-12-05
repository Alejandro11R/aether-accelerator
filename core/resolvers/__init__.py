from typing import Dict, Optional

import aiohttp

from .base import ResolvedDownload, ResolveError
from .google_drive import GoogleDriveResolver
from .hosts import (
    DropboxResolver,
    GitHubResolver,
    HuggingFaceResolver,
    MediaFireResolver,
    OneDriveResolver,
    PixeldrainResolver,
    SourceForgeResolver,
)


_RESOLVERS = (
    GoogleDriveResolver(),
    DropboxResolver(),
    GitHubResolver(),
    OneDriveResolver(),
    MediaFireResolver(),
    HuggingFaceResolver(),
    PixeldrainResolver(),
    SourceForgeResolver(),
)


async def resolve_url(
    url: str, session: aiohttp.ClientSession, headers: Dict[str, str]
) -> ResolvedDownload:
    for resolver in _RESOLVERS:
        if resolver.matches(url):
            return await resolver.resolve(url, session, headers)
    return ResolvedDownload(url)


async def resolve_html_interstitial(
    url: str, html_text: str, session: aiohttp.ClientSession, headers: Dict[str, str]
) -> Optional[ResolvedDownload]:
    for resolver in _RESOLVERS:
        if resolver.matches_html(url):
            resolved = await resolver.resolve_html(url, html_text, session, headers)
            if resolved is not None:
                return resolved
    return None
