"""
Aether Download Accelerator - Origin Marker (Mark-of-the-Web / Quarantine)
Marca los archivos descargados como provenientes de internet según el SO,
limpiando credenciales y saltos de línea de la URL de origen.
"""

import os
import platform
import subprocess
import time
from typing import Optional
from urllib.parse import urlsplit, urlunsplit

_XATTR_BIN = "/usr/bin/xattr"
_XATTR_TIMEOUT_SECONDS = 10


def _detect_platform(platform_name: Optional[str] = None) -> str:
    raw = (platform_name if platform_name is not None else platform.system()).lower()
    if raw.startswith("win"):
        return "windows"
    if raw == "darwin" or raw.startswith("mac"):
        return "darwin"
    return "linux"


def clean_origin_url(url: Optional[str]) -> Optional[str]:
    """
    Conserva únicamente URLs HTTP/HTTPS, elimina CR/LF/NUL y remueve cualquier
    credencial `user:pass@` de la autoridad para evitar fugas en metadatos del SO.
    """
    if not isinstance(url, str):
        return None
    text = url.replace("\r", "").replace("\n", "").replace("\x00", "").strip()
    if not text:
        return None
    try:
        parsed = urlsplit(text)
        scheme = (parsed.scheme or "").lower()
        hostname = parsed.hostname
        port = parsed.port
    except ValueError:
        return None

    if scheme not in ("http", "https") or not hostname:
        return None

    formatted_host = f"[{hostname}]" if ":" in hostname else hostname
    netloc = f"{formatted_host}:{port}" if port is not None else formatted_host
    return urlunsplit((scheme, netloc, parsed.path, parsed.query, parsed.fragment))


def format_zone_identifier(url: Optional[str], referrer: Optional[str] = None) -> str:
    """Genera el contenido del stream NTFS Zone.Identifier (ZoneId=3: Internet)."""
    clean_url = clean_origin_url(url)
    clean_ref = clean_origin_url(referrer)
    lines = ["[ZoneTransfer]", "ZoneId=3"]
    if clean_ref:
        lines.append(f"ReferrerUrl={clean_ref}")
    if clean_url:
        lines.append(f"HostUrl={clean_url}")
    return "\r\n".join(lines) + "\r\n"


def _mark_windows(path: str, url: Optional[str], referrer: Optional[str]) -> bool:
    content = format_zone_identifier(url, referrer)
    with open(f"{path}:Zone.Identifier", "w", encoding="utf-8", newline="") as fh:
        fh.write(content)
    return True


def _mark_macos(path: str) -> bool:
    quarantine_value = f"0081;{int(time.time()):x};Aether;"
    if hasattr(os, "setxattr"):
        os.setxattr(path, "com.apple.quarantine", quarantine_value.encode("utf-8"))
        return True
    subprocess.run(
        [_XATTR_BIN, "-w", "com.apple.quarantine", quarantine_value, path],
        timeout=_XATTR_TIMEOUT_SECONDS,
        check=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    return True


def _mark_linux(path: str, url: Optional[str], referrer: Optional[str]) -> bool:
    if not hasattr(os, "setxattr"):
        return False
    clean_url = clean_origin_url(url)
    clean_ref = clean_origin_url(referrer)
    wrote = False
    if clean_url:
        os.setxattr(path, "user.xdg.origin.url", clean_url.encode("utf-8"))
        wrote = True
    if clean_ref:
        os.setxattr(path, "user.xdg.referrer.url", clean_ref.encode("utf-8"))
        wrote = True
    return wrote


def mark_downloaded_file(
    path: str,
    url: Optional[str],
    referrer: Optional[str] = None,
    platform_name: Optional[str] = None,
) -> bool:
    """
    Aplica la marca de origen de internet al archivo completado según el SO.
    Nunca lanza excepciones: sistemas de archivos sin ADS/xattr simplemente retornan False.
    """
    try:
        if not path or not os.path.isfile(path):
            return False
        target_os = _detect_platform(platform_name)
        if target_os == "windows":
            return _mark_windows(path, url, referrer)
        if target_os == "darwin":
            return _mark_macos(path)
        return _mark_linux(path, url, referrer)
    except Exception:
        return False
