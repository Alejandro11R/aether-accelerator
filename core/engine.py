"""
Aether Download Accelerator - Core Download Engine
Asincronía pura con aiohttp, segmentación dinámica y escritura concurrente segura.
Verificación estricta de límites, validación de ETag, fallback lineal y persistencia atómica.
"""

import os
import re
import errno
import time
import asyncio
import aiohttp
from http.cookies import CookieError, SimpleCookie
from typing import Dict, List, Optional, Callable
from urllib.parse import unquote, urlparse
from yarl import URL

from core.categories import categorize_output_dir, classify_filename
from core.origin_marker import mark_downloaded_file
from core.queue_store import atomic_write_json, read_json_with_backup
from core.resolvers import ResolvedDownload, ResolveError, resolve_html_interstitial, resolve_url
from core.resolvers.base import read_interstitial
from core.resolvers.google_drive import DRIVE_HOSTS
from core.segment import Segment
from core.security import (
    validate_custom_filename,
    validate_output_dir,
    sanitize_remote_filename,
    sanitize_request_headers,
    ensure_within_directory,
)

MIN_SPLIT_CHUNK = 2 * 1024 * 1024  # 2MB mínimo para dividir un segmento
TAIL_RACE_MAX_BYTES = MIN_SPLIT_CHUNK
TAIL_RACE_GRACE_SECONDS = 1.5
BUFFER_SIZE = 64 * 1024            # 64KB por paquete de lectura
MAX_RETRIES = 5
PERMANENT_HTTP_ERRORS = frozenset({400, 401, 403, 404, 405, 410, 416})
DEFAULT_USER_AGENT = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/126.0.0.0 Safari/537.36 Aether/1.0"
)
INTERSTITIAL_ERROR = "El servidor devolvió una página HTML en lugar del archivo"
OUT_OF_SPACE_ERROR = "Espacio insuficiente en disco. Libera espacio y reanuda la descarga sin perder progreso."
_OUT_OF_SPACE_MARKERS = ("enospc", "no space left on device", "not enough space on the disk")
_DISPOSITION_PARAM = re.compile(r';\s*([^\s;=]+)\s*=\s*(?:"((?:[^"\\]|\\.)*)"|([^;]*))')
_UTF8_FILENAME = re.compile(r"^utf-8'[^']*'(.+)$", re.IGNORECASE)


def is_out_of_space_error(exc: Optional[BaseException]) -> bool:
    """Detecta errores de disco lleno (ENOSPC / ERROR_DISK_FULL) en la cadena de excepciones."""
    seen = set()
    current = exc
    depth = 0
    while current is not None and id(current) not in seen and depth < 16:
        seen.add(id(current))
        depth += 1
        if getattr(current, "errno", None) == errno.ENOSPC:
            return True
        if getattr(current, "winerror", None) in (39, 112):
            return True
        msg = str(current).lower()
        if any(marker in msg for marker in _OUT_OF_SPACE_MARKERS):
            return True
        current = current.__cause__ or current.__context__
    return False


def _content_disposition_filename(content_disposition: str) -> Optional[str]:
    filename = None
    for name, quoted, bare in _DISPOSITION_PARAM.findall(content_disposition):
        value = re.sub(r'\\(["\\])', r'\1', quoted) if quoted else bare.strip()
        if name.lower() == "filename":
            filename = filename or value
        elif name.lower() == "filename*":
            extended = _UTF8_FILENAME.fullmatch(value)
            if extended and not re.search(r"%(?![0-9a-f]{2})", extended[1], re.IGNORECASE):
                try:
                    return unquote(extended[1], errors="strict")
                except UnicodeDecodeError:
                    pass
    return filename


class RateLimiter:
    """Implementación Token Bucket para limitar el ancho de banda sin jitter."""
    def __init__(self, rate_bps: int = 0):
        self.rate_bps = max(0, rate_bps)
        self.allowance = float(self.rate_bps)
        self.last_check = time.monotonic()
        self._lock = asyncio.Lock()
        self._rate_epoch = 0

    def set_rate(self, rate_bps: int) -> None:
        self.rate_bps = max(0, rate_bps)
        self.allowance = float(self.rate_bps)
        self.last_check = time.monotonic()
        self._rate_epoch += 1

    async def consume(self, amount: int) -> None:
        async with self._lock:
            if self.rate_bps <= 0:
                return
            now = time.monotonic()
            elapsed = max(0.0, now - self.last_check)
            self.last_check = now
            self.allowance = min(
                float(self.rate_bps),
                self.allowance + elapsed * self.rate_bps,
            )
            self.allowance -= amount
            wait_time = (-self.allowance) / self.rate_bps if self.allowance < 0 else 0.0
            epoch = self._rate_epoch

        while wait_time > 0:
            if self.rate_bps <= 0 or self._rate_epoch != epoch:
                break
            slice_s = min(wait_time, 0.2)
            await asyncio.sleep(slice_s)
            wait_time -= slice_s

class DownloadTask:
    def __init__(
        self,
        task_id: str,
        url: str,
        output_dir: str,
        custom_filename: Optional[str] = None,
        connections: int = 8,
        speed_limit_bps: int = 0,
        on_update: Optional[Callable] = None,
        retry_base_delay: float = 0.5,
        request_headers: Optional[Dict[str, str]] = None,
        tail_race_enabled: bool = True,
        tail_race_grace: float = TAIL_RACE_GRACE_SECONDS,
        refresh_min_interval: float = 15.0,
        mark_origin: bool = True,
        auto_categorize: bool = False,
        global_rate_limiter: Optional[RateLimiter] = None,
    ):
        self.task_id = task_id
        self.url = url
        self.resolved_url: str = url
        self._request_headers = sanitize_request_headers(request_headers)
        self._resolver_headers: Dict[str, str] = {}
        self._resolver_filename: Optional[str] = None
        self._seeded_cookie_hosts = set()
        self.tail_race_enabled = bool(tail_race_enabled)
        self.tail_race_grace = max(0.0, float(tail_race_grace))
        self.refresh_min_interval = max(0.0, float(refresh_min_interval))
        self.mark_origin = bool(mark_origin)
        self.auto_categorize = bool(auto_categorize)
        self._base_output_dir = output_dir
        self.output_dir = output_dir
        if custom_filename is not None:
            self.custom_filename = validate_custom_filename(custom_filename)
            self.filename = self.custom_filename
            self._filename_resolved = True
        else:
            self.custom_filename = None
            self.filename = "download.bin"
            self._filename_resolved = False
        self.category: Optional[str] = classify_filename(self.filename)

        self.connections = max(1, min(connections, 32))
        self.speed_limit_bps = speed_limit_bps
        self.rate_limiter = RateLimiter(speed_limit_bps)
        self.global_rate_limiter = global_rate_limiter
        self.on_update = on_update
        self.retry_base_delay = max(0.0, float(retry_base_delay))

        self.output_path = ensure_within_directory(
            self.output_dir,
            os.path.join(self.output_dir, self.filename),
        )
        self.meta_path = self.output_path + ".aether.json"
        
        self.total_size: int = 0
        self.supports_range: bool = False
        self.etag: Optional[str] = None
        self.last_modified: Optional[str] = None
        self.sha256: Optional[str] = None
        self.created_at: float = time.time()
        self.segments: List[Segment] = []
        
        self.status = "initializing"  # initializing, queued, downloading, paused, completed, error
        self.error_message: Optional[str] = None
        self.speed_bps: float = 0.0
        self.bytes_downloaded: int = 0
        self.start_time: float = 0.0
        self.last_sample_time: float = 0.0
        self.last_sample_bytes: int = 0
        
        self._workers: List[asyncio.Task] = []
        self._active_racers: Dict[int, asyncio.Task] = {}
        self._refresh_lock = asyncio.Lock()
        self._last_refresh_bytes: int = -1
        self._last_refresh_at: float = 0.0
        self.refresh_count: int = 0
        self._lock = asyncio.Lock()
        self._io_lock = asyncio.Lock()
        self._stop_event = asyncio.Event()
        self._file_handle = None

    async def _consume_bandwidth(self, amount: int) -> None:
        """Aplica el limitador por tarea y el limitador global compartido."""
        await self.rate_limiter.consume(amount)
        if self.global_rate_limiter is not None:
            await self.global_rate_limiter.consume(amount)

    @property
    def progress_percentage(self) -> float:
        if self.total_size <= 0:
            return 0.0
        downloaded = sum(s.current_byte - s.start_byte for s in self.segments)
        return min(100.0, max(0.0, (downloaded / self.total_size) * 100.0))

    @property
    def eta_seconds(self) -> int:
        if self.speed_bps <= 0 or self.total_size <= 0:
            return -1
        remaining = self.total_size - self.bytes_downloaded
        return max(0, int(remaining / self.speed_bps))

    def _seed_session_cookies(self, session: aiohttp.ClientSession, target_url: str) -> None:
        raw_cookie = self._request_headers.get("Cookie")
        if not raw_cookie:
            return

        original, target = URL(self.url), URL(target_url)
        source_host, host = original.raw_host, target.raw_host
        if not host or host in self._seeded_cookie_hosts or target.scheme not in ("http", "https"):
            return
        if original.scheme == "https" and target.scheme != "https":
            return
        if source_host != host and not (
            target.scheme == "https" and source_host in DRIVE_HOSTS and host in DRIVE_HOSTS
        ):
            return

        pairs = {}
        for pair in raw_cookie.split(";"):
            cookie = SimpleCookie()
            try:
                cookie.load(pair.strip())
            except CookieError:
                continue
            for name, morsel in cookie.items():
                morsel["path"] = "/"
                if target.scheme == "https":
                    morsel["secure"] = True
                pairs.setdefault(name, morsel)
        session.cookie_jar.update_cookies(pairs, response_url=target)
        self._seeded_cookie_hosts.add(host)

    def _build_request_headers(self, extra: Optional[Dict[str, str]] = None) -> Dict[str, str]:
        headers = {"User-Agent": self._request_headers.get("User-Agent", DEFAULT_USER_AGENT)}
        if "Referer" in self._request_headers:
            headers["Referer"] = self._request_headers["Referer"]
        headers.update(self._resolver_headers)
        if extra:
            headers.update(extra)
        return {key: value for key, value in headers.items() if key.lower() != "cookie"}

    def _apply_resolution(self, session: aiohttp.ClientSession, resolved: ResolvedDownload) -> None:
        self.resolved_url = resolved.url
        self._seed_session_cookies(session, self.resolved_url)
        if resolved.suggested_filename:
            self._resolver_filename = resolved.suggested_filename
        if resolved.extra_headers:
            self._resolver_headers.update(resolved.extra_headers)

    def _is_html_interstitial(self, resp: aiohttp.ClientResponse) -> bool:
        content_type = resp.headers.get("Content-Type", "").lower()
        if not content_type.startswith(("text/html", "application/xhtml+xml")):
            return False
        disposition = resp.headers.get("Content-Disposition", "").partition(";")[0].strip().lower()
        html_extensions = (".html", ".htm")
        return (
            disposition != "attachment"
            and not (self.custom_filename or "").lower().endswith(html_extensions)
            and not unquote(urlparse(str(resp.url)).path).lower().endswith(html_extensions)
        )

    async def probe(self, session: aiohttp.ClientSession) -> bool:
        """Sondea metadatos y resuelve como máximo un formulario intersticial."""
        timeout = aiohttp.ClientTimeout(total=10)
        try:
            for can_resolve in (True, False):
                headers = self._build_request_headers({"Accept": "*/*"})
                head_interstitial = False
                try:
                    async with session.head(
                        self.resolved_url, headers=headers, allow_redirects=True, timeout=timeout
                    ) as resp:
                        if resp.status == 200:
                            self.resolved_url = str(resp.url)
                            self._seed_session_cookies(session, self.resolved_url)
                            head_interstitial = self._is_html_interstitial(resp)
                            if not head_interstitial:
                                self._parse_headers(resp)
                                return True
                except (aiohttp.ClientConnectorError, aiohttp.InvalidURL):
                    raise
                except Exception:
                    pass

                range_attempts = (False,) if head_interstitial else (True, False)
                for use_range in range_attempts:
                    get_headers = {**headers, "Range": "bytes=0-0"} if use_range else headers
                    async with session.get(
                        self.resolved_url, headers=get_headers, allow_redirects=True, timeout=timeout
                    ) as resp:
                        interstitial = self._is_html_interstitial(resp)
                        if resp.status not in (200, 206):
                            if can_resolve and interstitial and resp.status in (401, 403, 429):
                                await resolve_html_interstitial(
                                    str(resp.url), await read_interstitial(resp), session, headers,
                                )
                            self.error_message = f"Servidor respondió con código HTTP {resp.status}"
                            return False

                        self.resolved_url = str(resp.url)
                        self._seed_session_cookies(session, self.resolved_url)
                        if not interstitial:
                            self._parse_headers(resp)
                            self.supports_range = self.supports_range or resp.status == 206
                            return True
                        if not can_resolve:
                            break
                        if use_range and resp.status == 206:
                            continue
                        resolved = await resolve_html_interstitial(
                            self.resolved_url, await read_interstitial(resp), session, headers,
                        )
                        if resolved is not None:
                            self._apply_resolution(session, resolved)
                            break
                        self.error_message = INTERSTITIAL_ERROR
                        return False
        except ResolveError as error:
            self.error_message = str(error)
            return False
        except Exception:
            self.error_message = "Error al conectar con la URL"
            return False

        self.error_message = INTERSTITIAL_ERROR
        return False

    def _parse_headers(self, resp: aiohttp.ClientResponse):
        # Resolver nombre de archivo una sola vez (preservando fallbacks en reanudación)
        if not self.custom_filename and not self._filename_resolved:
            raw_name = (
                _content_disposition_filename(resp.headers.get("Content-Disposition", ""))
                or self._resolver_filename
                or os.path.basename(urlparse(str(resp.url)).path)
            )

            fallback = f"download_{int(time.time())}.bin"
            self.filename = sanitize_remote_filename(raw_name, fallback=fallback)
            self.category = classify_filename(self.filename)
            if self.auto_categorize and self.category:
                categorized_dir = validate_output_dir(
                    categorize_output_dir(self._base_output_dir, self.filename),
                    self._base_output_dir,
                )
                os.makedirs(categorized_dir, exist_ok=True)
                self.output_dir = categorized_dir
            self.output_path = ensure_within_directory(
                self.output_dir,
                os.path.join(self.output_dir, self.filename),
            )
            self.meta_path = self.output_path + ".aether.json"
            self._filename_resolved = True

        # Actualizar tamaño y capacidades Range de forma incondicional desde las cabeceras actuales
        self.supports_range = False
        cr = resp.headers.get("Content-Range", "")
        cr_match = re.search(r'/(\d+)', cr) if cr else None
        cl = resp.headers.get("Content-Length")
        if cr_match:
            self.total_size = int(cr_match.group(1))
            self.supports_range = True
        elif not cr and cl and cl.isdigit():
            self.total_size = int(cl)
        else:
            self.total_size = 0

        if resp.headers.get("Accept-Ranges", "").strip().lower() == "bytes":
            self.supports_range = True

        self.etag = resp.headers.get("ETag")
        self.last_modified = resp.headers.get("Last-Modified")

    def _init_segments(self):
        """Inicializa los segmentos iniciales."""
        self.segments = []
        if self.supports_range and self.total_size > 0:
            num_conns = min(self.connections, self.total_size)
            chunk_size = self.total_size // num_conns
            for i in range(num_conns):
                start = i * chunk_size
                end = self.total_size - 1 if i == num_conns - 1 else ((i + 1) * chunk_size - 1)
                self.segments.append(Segment(
                    id=i,
                    start_byte=start,
                    current_byte=start,
                    end_byte=end,
                    status="pending"
                ))
        else:
            # Fallback a segmento único si no soporta Range o tamaño desconocido
            self.segments.append(Segment(
                id=0,
                start_byte=0,
                current_byte=0,
                end_byte=self.total_size - 1 if self.total_size > 0 else 0,
                status="pending"
            ))

    async def _write_chunk(self, offset: int, data: bytes) -> None:
        """Escribe un bloque en el desplazamiento exacto usando pwrite en POSIX o lock dedicado en Windows."""
        if not data:
            return
        if hasattr(os, "pwrite"):
            fd = self._file_handle.fileno()
            written = 0
            total = len(data)
            while written < total:
                buf = data if written == 0 else memoryview(data)[written:]
                n = os.pwrite(fd, buf, offset + written)
                if n <= 0:
                    raise OSError("os.pwrite wrote 0 bytes")
                written += n
        else:
            async with self._io_lock:
                self._file_handle.seek(offset)
                self._file_handle.write(data)

    def _format_disk_error(self, exc: OSError) -> str:
        """Devuelve un mensaje claro cuando falta espacio en disco."""
        if is_out_of_space_error(exc):
            return OUT_OF_SPACE_ERROR
        return f"Error de escritura en disco: {exc}"

    def _cleanup_meta_files(self) -> None:
        """Elimina archivos de metadatos (.aether.json, .tmp y .bak1/.bak2) si existen."""
        for path in (
            self.meta_path,
            f"{self.meta_path}.tmp",
            f"{self.meta_path}.bak1",
            f"{self.meta_path}.bak2",
        ):
            if os.path.exists(path):
                try:
                    os.remove(path)
                except Exception:
                    pass

    def _save_state(self):
        """Persiste el estado de los segmentos en disco de forma atómica."""
        if not self.supports_range or self.total_size <= 0 or not self.segments:
            return
        state = {
            "task_id": self.task_id,
            "url": self.url,
            "filename": self.filename,
            "total_size": self.total_size,
            "etag": self.etag,
            "last_modified": self.last_modified,
            "segments": [s.to_dict() for s in self.segments]
        }
        try:
            atomic_write_json(self.meta_path, state, backup=False)
        except Exception:
            pass

    def _load_state(self) -> bool:
        """Carga el estado previo si existe para reanudar, validando ETag/Last-Modified y restaurando bytes."""
        if not os.path.exists(self.meta_path) or not os.path.exists(self.output_path):
            return False
        state = read_json_with_backup(self.meta_path)
        if not state:
            return False
        try:
            if state.get("total_size") != self.total_size or state.get("url") != self.url:
                return False
            saved_etag = state.get("etag")
            if saved_etag and self.etag and saved_etag != self.etag:
                return False
            saved_lm = state.get("last_modified")
            if saved_lm and self.last_modified and saved_lm != self.last_modified:
                return False
            raw_segments = state.get("segments", [])
            if not raw_segments:
                return False
            self.segments = [
                Segment(
                    id=s["id"],
                    start_byte=s["start_byte"],
                    current_byte=s["current_byte"],
                    end_byte=s["end_byte"],
                    status="paused" if s["current_byte"] <= s["end_byte"] else "completed",
                    bytes_downloaded=max(0, min(s["current_byte"], s["end_byte"] + 1) - s["start_byte"]),
                )
                for s in raw_segments
            ]
            self.bytes_downloaded = sum(
                max(0, min(s.current_byte, s.end_byte + 1) - s.start_byte)
                for s in self.segments
            )
            self.last_sample_bytes = self.bytes_downloaded
            return True
        except Exception:
            pass
        return False

    def update_source_url(self, new_url: str, headers: Optional[Dict[str, str]] = None) -> None:
        """Actualiza la URL origen para reanudar un enlace caducado preservando progreso en disco."""
        self.url = new_url
        self.resolved_url = new_url
        self._resolver_headers.clear()
        self._resolver_filename = None
        self._seeded_cookie_hosts.clear()
        self._last_refresh_bytes = -1
        self._last_refresh_at = 0.0
        self.error_message = None
        if headers is not None:
            self._request_headers = sanitize_request_headers(headers)
        if os.path.exists(self.meta_path):
            state = read_json_with_backup(self.meta_path)
            if state:
                state["url"] = new_url
                try:
                    atomic_write_json(self.meta_path, state, backup=False)
                except Exception:
                    pass

    async def _try_auto_refresh_link(
        self,
        session: aiohttp.ClientSession,
        failed_url: str,
    ) -> bool:
        """
        Re-resuelve la URL origen tras un HTTP 403/410 (enlace firmado caducado) y
        verifica que tamaño, ETag y Last-Modified sigan coincidiendo antes de continuar.
        """
        async with self._refresh_lock:
            if self._stop_event.is_set():
                return False
            if self.resolved_url != failed_url:
                return True
            if not self.supports_range or self.total_size <= 0:
                return False
            now = time.monotonic()
            if self._last_refresh_bytes >= 0:
                if (
                    self.bytes_downloaded <= self._last_refresh_bytes
                    or now - self._last_refresh_at < self.refresh_min_interval
                ):
                    return False

            candidate_url = self.url
            candidate_headers: Dict[str, str] = {}
            try:
                self._seed_session_cookies(session, self.url)
                resolved = await resolve_url(self.url, session, self._build_request_headers())
                candidate_url = resolved.url
                candidate_headers = dict(resolved.extra_headers or {})
            except Exception:
                return False

            if candidate_url == failed_url:
                return False

            timeout = aiohttp.ClientTimeout(total=10)
            probe_url = candidate_url
            extra_headers = dict(candidate_headers)
            valid_resp = None

            try:
                for can_resolve in (True, False):
                    req_headers = self._build_request_headers({**extra_headers, "Range": "bytes=0-0"})
                    async with session.get(
                        probe_url, headers=req_headers, allow_redirects=True, timeout=timeout
                    ) as resp:
                        if resp.status not in (200, 206):
                            return False
                        probe_url = str(resp.url)
                        self._seed_session_cookies(session, probe_url)
                        if self._is_html_interstitial(resp):
                            if not can_resolve:
                                return False
                            resolved_html = await resolve_html_interstitial(
                                probe_url, await read_interstitial(resp), session, req_headers
                            )
                            if resolved_html is None:
                                return False
                            probe_url = resolved_html.url
                            extra_headers.update(resolved_html.extra_headers or {})
                            continue

                        accept_ranges = resp.headers.get("Accept-Ranges", "").strip().lower() == "bytes"
                        if resp.status != 206 and not accept_ranges:
                            return False

                        cr = resp.headers.get("Content-Range", "")
                        cr_match = re.search(r'/(\d+)', cr) if cr else None
                        cl = resp.headers.get("Content-Length")
                        new_size = (
                            int(cr_match.group(1))
                            if cr_match
                            else (int(cl) if not cr and cl and cl.isdigit() else 0)
                        )
                        if new_size != self.total_size:
                            return False

                        new_etag = resp.headers.get("ETag")
                        if self.etag and new_etag and self.etag != new_etag:
                            return False
                        new_lm = resp.headers.get("Last-Modified")
                        if self.last_modified and new_lm and self.last_modified != new_lm:
                            return False

                        valid_resp = (probe_url, extra_headers, new_etag, new_lm)
                        break
            except Exception:
                return False

            if valid_resp is None:
                return False

            new_url, new_headers, new_etag, new_lm = valid_resp
            self.resolved_url = new_url
            if new_headers:
                self._resolver_headers.update(new_headers)
            if new_etag:
                self.etag = new_etag
            if new_lm:
                self.last_modified = new_lm
            self._last_refresh_bytes = self.bytes_downloaded
            self._last_refresh_at = now
            self.refresh_count += 1
            return True

    def _set_error_state(self, segment: Optional[Segment], message: str) -> None:
        """Marca fallo fatal en la tarea y detiene los workers activos sin pisar una pausa."""
        if self._stop_event.is_set() and self.status != "error":
            if segment is not None and segment.status not in ("completed", "error"):
                segment.status = "paused"
            return
        if segment is not None:
            segment.status = "error"
            segment.speed_bps = 0.0
        if self.error_message is None:
            self.error_message = message
        self.status = "error"
        self.speed_bps = 0.0
        self._stop_event.set()

    def _mark_segment_paused(
        self,
        segment: Segment,
        *,
        unknown_size: bool = False,
        downloaded: int = 0,
    ) -> None:
        """Actualiza el segmento a paused respetando límites conocidos o finales de flujo."""
        if unknown_size:
            segment.end_byte = max(0, downloaded - 1)
        if segment.status not in ("completed", "error") and self.status != "error":
            segment.status = "paused"

    def _advance_linear_segment(
        self,
        segment: Segment,
        chunk_len: int,
        expected_size: int,
    ) -> None:
        """Actualiza progreso lineal evitando que tamaño desconocido marque completed antes de EOF."""
        if expected_size == 0:
            segment.end_byte = max(segment.end_byte, segment.current_byte + chunk_len)
        segment.update_progress(chunk_len)
        if expected_size == 0:
            segment.status = "downloading"
        self.bytes_downloaded += chunk_len

    def _finalize_linear_stream(
        self,
        segment: Segment,
        expected_size: int,
        downloaded: int,
    ) -> None:
        """Valida EOF o pausa al concluir la lectura de un flujo lineal."""
        if self._stop_event.is_set():
            self._mark_segment_paused(
                segment,
                unknown_size=(expected_size == 0),
                downloaded=downloaded,
            )
            return
        if expected_size > 0 and downloaded < expected_size:
            self._set_error_state(segment, "Descarga truncada antes de completar Content-Length")
            return
        if expected_size == 0:
            self.total_size = downloaded
            segment.end_byte = max(0, downloaded - 1)
        segment.status = "completed"
        segment.speed_bps = 0.0

    async def _sleep_or_stop(self, delay: float) -> bool:
        """Espera el backoff exponencial o retorna True de inmediato si la tarea se detuvo."""
        if self._stop_event.is_set():
            return True
        if delay <= 0:
            await asyncio.sleep(0)
            return self._stop_event.is_set()
        try:
            await asyncio.wait_for(self._stop_event.wait(), timeout=delay)
            return True
        except asyncio.TimeoutError:
            return False

    async def _wait_for_retry(
        self,
        segment: Segment,
        retries: int,
        exhausted_message: str,
        *,
        use_lock: bool = True,
    ) -> Optional[int]:
        """Aplica backoff exponencial acotado; retorna nuevo contador o None si debe abortar."""
        next_retry = retries + 1
        if next_retry > MAX_RETRIES:
            if use_lock:
                async with self._lock:
                    self._set_error_state(segment, exhausted_message)
            else:
                self._set_error_state(segment, exhausted_message)
            return None

        if use_lock:
            async with self._lock:
                segment.status = "reconnecting"
        else:
            segment.status = "reconnecting"

        delay = min(self.retry_base_delay * (2 ** (next_retry - 1)), 8.0)
        if await self._sleep_or_stop(delay):
            if use_lock:
                async with self._lock:
                    self._mark_segment_paused(segment)
            else:
                self._mark_segment_paused(segment)
            return None
        return next_retry

    async def start(self):
        """Inicia o reanuda la descarga acelerada."""
        self._stop_event.clear()
        self.status = "downloading"
        self.error_message = None
        self.speed_bps = 0.0
        self.start_time = time.time()
        self.last_sample_time = self.start_time
        self.last_sample_bytes = self.bytes_downloaded
        self._workers = []
        self._active_racers = {}
        self.resolved_url = self.url
        self._resolver_filename = None
        self._resolver_headers.clear()
        self._seeded_cookie_hosts.clear()

        os.makedirs(self.output_dir, exist_ok=True)

        connector = aiohttp.TCPConnector(limit=64)
        async with aiohttp.ClientSession(
            connector=connector, cookie_jar=aiohttp.CookieJar(unsafe=True)
        ) as session:
            try:
                self._seed_session_cookies(session, self.url)
                resolved = await resolve_url(self.url, session, self._build_request_headers())
                self._apply_resolution(session, resolved)
            except ResolveError as error:
                self.status = "error"
                self.error_message = str(error)
                return
            except (aiohttp.ClientError, asyncio.TimeoutError, ValueError):
                self.status = "error"
                self.error_message = "Error al resolver la URL de descarga"
                return

            # 1. Sondear siempre para obtener ETag, tamaño y soporte Range actuales
            success = await self.probe(session)
            if not success:
                self.status = "paused" if self._stop_event.is_set() else "error"
                return

            if self._stop_event.is_set():
                self.status = "paused"
                return

            # 2. Rama con Range y tamaño conocido
            if self.supports_range and self.total_size > 0:
                if not self._load_state():
                    self.bytes_downloaded = 0
                    self.last_sample_bytes = 0
                    self._init_segments()
                    # Pre-asignar tamaño del archivo
                    try:
                        with open(self.output_path, "wb") as f:
                            f.truncate(self.total_size)
                    except OSError as e:
                        self.status = "error"
                        self.error_message = self._format_disk_error(e)
                        return

                # Abrir archivo para escrituras concurrentes
                try:
                    self._file_handle = open(self.output_path, "r+b")
                except OSError as e:
                    self.status = "error"
                    self.error_message = self._format_disk_error(e)
                    return
                balancer = None
                speed_sampler = None

                try:
                    self._workers = [
                        asyncio.create_task(self._worker(session, seg))
                        for seg in self.segments
                    ]
                    balancer = asyncio.create_task(self._dynamic_balancer(session))
                    speed_sampler = asyncio.create_task(self._speed_sampler())

                    # Drenar todos los workers, incluidos los añadidos dinámicamente
                    while True:
                        pending = [w for w in self._workers if not w.done()]
                        if not pending:
                            break
                        await asyncio.gather(*pending, return_exceptions=True)

                    balancer.cancel()
                    await asyncio.gather(balancer, return_exceptions=True)

                    racers = [r for r in self._active_racers.values() if not r.done()]
                    for racer in racers:
                        racer.cancel()
                    if racers:
                        await asyncio.gather(*racers, return_exceptions=True)
                    self._active_racers.clear()

                    stragglers = [w for w in self._workers if not w.done()]
                    if stragglers:
                        await asyncio.gather(*stragglers, return_exceptions=True)

                    speed_sampler.cancel()
                    await asyncio.gather(speed_sampler, return_exceptions=True)

                    if self.supports_range:
                        all_done = all(s.current_byte > s.end_byte for s in self.segments)
                    else:
                        all_done = len(self.segments) == 1 and self.segments[0].status == "completed"

                    if all_done and not self._stop_event.is_set() and self.status != "error":
                        self.status = "completed"
                        self.speed_bps = 0.0
                    elif self._stop_event.is_set() and self.status == "downloading":
                        self.status = "paused"
                        self.speed_bps = 0.0
                finally:
                    if balancer is not None and not balancer.done():
                        balancer.cancel()
                        await asyncio.gather(balancer, return_exceptions=True)
                    racers = [r for r in self._active_racers.values() if not r.done()]
                    for racer in racers:
                        racer.cancel()
                    if racers:
                        await asyncio.gather(*racers, return_exceptions=True)
                    self._active_racers.clear()
                    if speed_sampler is not None and not speed_sampler.done():
                        speed_sampler.cancel()
                        await asyncio.gather(speed_sampler, return_exceptions=True)

                    if self._file_handle:
                        try:
                            self._file_handle.flush()
                        except Exception:
                            pass
                        self._file_handle.close()
                        self._file_handle = None

                    if self.status == "completed":
                        self._cleanup_meta_files()
                    else:
                        self._save_state()
            else:
                # Rama de flujo único sin Range o sin Content-Length
                self.bytes_downloaded = 0
                self.last_sample_bytes = 0
                self._init_segments()
                speed_sampler = asyncio.create_task(self._speed_sampler())
                single_task = asyncio.create_task(self._single_stream_download(session))
                self._workers = [single_task]
                try:
                    await asyncio.gather(single_task, return_exceptions=True)
                    all_done = len(self.segments) == 1 and self.segments[0].status == "completed"
                    if all_done and not self._stop_event.is_set() and self.status != "error":
                        self.status = "completed"
                        self.speed_bps = 0.0
                        self._cleanup_meta_files()
                    elif self._stop_event.is_set() and self.status == "downloading":
                        if self.segments and self.segments[0].status not in ("completed", "error"):
                            self.segments[0].status = "paused"
                        self.status = "paused"
                        self.speed_bps = 0.0
                finally:
                    if not single_task.done():
                        single_task.cancel()
                        await asyncio.gather(single_task, return_exceptions=True)
                    if not speed_sampler.done():
                        speed_sampler.cancel()
                    await asyncio.gather(speed_sampler, return_exceptions=True)

        if self.status == "completed":
            if self.mark_origin:
                mark_downloaded_file(
                    self.output_path,
                    self.url,
                    self._request_headers.get("Referer"),
                )
            self._request_headers.clear()
            self._resolver_headers.clear()

    async def _consume_inline_200(
        self,
        resp: aiohttp.ClientResponse,
        segment: Segment,
    ) -> None:
        """Degrada inline una respuesta 200 OK de conexión única sin lanzar un segundo GET."""
        async with self._lock:
            self.supports_range = False
            cl = resp.headers.get("Content-Length")
            expected_size = int(cl) if cl and cl.isdigit() else self.total_size
            if cl and cl.isdigit():
                self.total_size = expected_size
                segment.end_byte = max(0, expected_size - 1)
            segment.start_byte = 0
            segment.current_byte = 0
            segment.bytes_downloaded = 0
            segment.status = "downloading"
            self.bytes_downloaded = 0
            self.last_sample_bytes = 0

        try:
            async with self._io_lock:
                if self._file_handle and not self._file_handle.closed:
                    self._file_handle.seek(0)
                    self._file_handle.truncate(0)
        except OSError as e:
            async with self._lock:
                self._set_error_state(segment, self._format_disk_error(e))
            return
        self._cleanup_meta_files()

        offset = 0
        try:
            while not self._stop_event.is_set():
                chunk = await resp.content.read(BUFFER_SIZE)
                if not chunk:
                    break
                chunk_len = len(chunk)
                try:
                    await self._write_chunk(offset, chunk)
                except OSError as e:
                    async with self._lock:
                        self._set_error_state(segment, self._format_disk_error(e))
                    return

                async with self._lock:
                    self._advance_linear_segment(segment, chunk_len, expected_size)
                offset += chunk_len
                await self._consume_bandwidth(chunk_len)
        except asyncio.CancelledError:
            async with self._lock:
                self._mark_segment_paused(segment, unknown_size=(expected_size == 0), downloaded=offset)
            return
        except Exception:
            async with self._lock:
                self._set_error_state(segment, "Error de transmisión")
            return

        async with self._lock:
            self._finalize_linear_stream(segment, expected_size, offset)

    async def _worker(self, session: aiohttp.ClientSession, segment: Segment):
        """Worker individual que descarga un rango específico."""
        retries = 0
        while not self._stop_event.is_set():
            async with self._lock:
                if segment.current_byte > segment.end_byte:
                    segment.status = "completed"
                    break
                req_start = segment.current_byte
                req_end = segment.end_byte
                segment.status = "downloading"

            current_url = self.resolved_url
            headers = self._build_request_headers({"Range": f"bytes={req_start}-{req_end}"})

            try:
                async with session.get(
                    current_url,
                    headers=headers,
                    allow_redirects=True,
                    timeout=aiohttp.ClientTimeout(total=None, sock_read=30),
                ) as resp:
                    if resp.status in (200, 206) and self._is_html_interstitial(resp):
                        async with self._lock:
                            self._set_error_state(segment, INTERSTITIAL_ERROR)
                        return

                    if resp.status == 200:
                        async with self._lock:
                            can_degrade = len(self.segments) == 1 and segment.current_byte == 0
                        if can_degrade:
                            await self._consume_inline_200(resp, segment)
                            return
                        async with self._lock:
                            self._set_error_state(segment, "El servidor ignoró Range y devolvió HTTP 200")
                        return

                    if resp.status in (403, 410):
                        if await self._try_auto_refresh_link(session, current_url):
                            continue

                    if resp.status in PERMANENT_HTTP_ERRORS:
                        async with self._lock:
                            self._set_error_state(segment, f"Error HTTP permanente {resp.status}")
                        return

                    if resp.status != 206:
                        next_retry = await self._wait_for_retry(
                            segment,
                            retries,
                            f"Error HTTP {resp.status} tras {MAX_RETRIES} reintentos",
                        )
                        if next_retry is None:
                            return
                        retries = next_retry
                        continue

                    while not self._stop_event.is_set():
                        chunk = await resp.content.read(BUFFER_SIZE)
                        if not chunk:
                            break
                        retries = 0

                        async with self._lock:
                            remaining = segment.end_byte - segment.current_byte + 1
                            if remaining <= 0:
                                segment.status = "completed"
                                break
                            if len(chunk) > remaining:
                                chunk = chunk[:remaining]
                            offset = segment.current_byte
                            chunk_len = len(chunk)
                            segment.update_progress(chunk_len)
                            self.bytes_downloaded += chunk_len
                            seg_done = segment.current_byte > segment.end_byte

                        try:
                            await self._write_chunk(offset, chunk)
                        except OSError as e:
                            async with self._lock:
                                segment.current_byte = max(
                                    segment.start_byte,
                                    segment.current_byte - chunk_len,
                                )
                                segment.bytes_downloaded = max(
                                    0,
                                    segment.bytes_downloaded - chunk_len,
                                )
                                self.bytes_downloaded = max(
                                    0,
                                    self.bytes_downloaded - chunk_len,
                                )
                                if segment.status == "completed":
                                    segment.status = "downloading"
                                self._set_error_state(segment, self._format_disk_error(e))
                            return

                        await self._consume_bandwidth(chunk_len)

                        if seg_done:
                            break

                    async with self._lock:
                        if segment.current_byte > segment.end_byte:
                            segment.status = "completed"
                            break
                        if self._stop_event.is_set():
                            self._mark_segment_paused(segment)
                            break

                    next_retry = await self._wait_for_retry(
                        segment,
                        retries,
                        f"Flujo 206 incompleto tras {MAX_RETRIES} reintentos",
                    )
                    if next_retry is None:
                        return
                    retries = next_retry

            except asyncio.CancelledError:
                async with self._lock:
                    if segment.current_byte > segment.end_byte:
                        segment.status = "completed"
                    else:
                        self._mark_segment_paused(segment)
                break
            except Exception:
                if self._stop_event.is_set():
                    async with self._lock:
                        self._mark_segment_paused(segment)
                    break
                next_retry = await self._wait_for_retry(
                    segment,
                    retries,
                    f"Error de red tras {MAX_RETRIES} reintentos",
                )
                if next_retry is None:
                    return
                retries = next_retry

        async with self._lock:
            if self._stop_event.is_set():
                self._mark_segment_paused(segment)

    async def _tail_race(self, session: aiohttp.ClientSession, segment: Segment) -> None:
        """
        Descarga especulativamente en memoria la cola final de un segmento demasiado
        pequeño para volver a dividirse. El primero que entregue los bytes gana;
        cualquier fallo del racer se ignora para no afectar al worker principal.
        """
        current_task = asyncio.current_task()
        try:
            if await self._sleep_or_stop(self.tail_race_grace):
                return
            async with self._lock:
                if (
                    self._stop_event.is_set()
                    or not self.supports_range
                    or segment.status != "downloading"
                ):
                    return
                start = segment.current_byte
                end = segment.end_byte
                length = end - start + 1
                if not (1 <= length <= TAIL_RACE_MAX_BYTES):
                    return

            headers = self._build_request_headers({"Range": f"bytes={start}-{end}"})
            buf = bytearray()
            async with session.get(
                self.resolved_url,
                headers=headers,
                allow_redirects=True,
                timeout=aiohttp.ClientTimeout(total=None, sock_read=15),
            ) as resp:
                if resp.status != 206 or self._is_html_interstitial(resp):
                    return
                cl = resp.headers.get("Content-Length")
                if cl and cl.isdigit() and int(cl) != length:
                    return
                while not self._stop_event.is_set():
                    chunk = await resp.content.read(BUFFER_SIZE)
                    if not chunk:
                        break
                    buf.extend(chunk)
                    if len(buf) > length:
                        return
                    async with self._lock:
                        if segment.current_byte > end or segment.status != "downloading":
                            return

            if len(buf) != length:
                return

            async with self._lock:
                cur = segment.current_byte
                if (
                    self._stop_event.is_set()
                    or cur > segment.end_byte
                    or cur < start
                ):
                    return
                slice_start = cur - start
                slice_end = min(end, segment.end_byte) - start + 1
                data = bytes(buf[slice_start:slice_end])
                if not data:
                    return
                offset = cur
                chunk_len = len(data)
                segment.update_progress(chunk_len)
                self.bytes_downloaded += chunk_len

            try:
                await self._write_chunk(offset, data)
            except OSError as e:
                async with self._lock:
                    segment.current_byte = max(
                        segment.start_byte,
                        segment.current_byte - chunk_len,
                    )
                    segment.bytes_downloaded = max(
                        0,
                        segment.bytes_downloaded - chunk_len,
                    )
                    self.bytes_downloaded = max(
                        0,
                        self.bytes_downloaded - chunk_len,
                    )
                    if segment.status == "completed":
                        segment.status = "downloading"
                    self._set_error_state(segment, self._format_disk_error(e))
                return

            await self._consume_bandwidth(chunk_len)
        except (asyncio.CancelledError, Exception):
            return
        finally:
            if self._active_racers.get(segment.id) is current_task:
                self._active_racers.pop(segment.id, None)

    async def _dynamic_balancer(self, session: aiohttp.ClientSession):
        """
        Algoritmo de balanceo dinámico de IDM / XDM:
        Si un worker termina temprano y otro segmento tiene muchos bytes pendientes,
        divide el segmento activo por la mitad y reasigna el hilo libre.
        Si la cola restante es pequeña (<= TAIL_RACE_MAX_BYTES), lanza un TailRacer.
        """
        while not self._stop_event.is_set():
            await asyncio.sleep(1.0)
            async with self._lock:
                if self._stop_event.is_set() or not self.supports_range:
                    break
                completed = [s for s in self.segments if s.status == "completed"]
                active = [s for s in self.segments if s.status == "downloading"]

                if completed and active:
                    # Encontrar el segmento con más bytes pendientes
                    largest = max(active, key=lambda s: s.remaining_bytes, default=None)
                    if (
                        largest
                        and largest.remaining_bytes >= MIN_SPLIT_CHUNK
                        and len(self.segments) < 32
                    ):
                        # Dividir en dos
                        mid = largest.current_byte + (largest.remaining_bytes // 2)
                        new_start = mid + 1
                        new_end = largest.end_byte

                        largest.end_byte = mid  # El actual se queda con la primera mitad

                        new_id = len(self.segments)
                        new_seg = Segment(
                            id=new_id,
                            start_byte=new_start,
                            current_byte=new_start,
                            end_byte=new_end,
                            status="pending"
                        )
                        self.segments.append(new_seg)

                        # Lanzar nuevo worker para la segunda mitad
                        task = asyncio.create_task(self._worker(session, new_seg))
                        self._workers.append(task)
                    elif (
                        self.tail_race_enabled
                        and largest is not None
                        and 1 <= largest.remaining_bytes <= TAIL_RACE_MAX_BYTES
                        and largest.id not in self._active_racers
                    ):
                        racer = asyncio.create_task(self._tail_race(session, largest))
                        self._active_racers[largest.id] = racer

    async def _single_stream_download(self, session: aiohttp.ClientSession):
        """Descarga lineal en streaming para servidores que no aceptan Range."""
        seg = self.segments[0]
        headers = self._build_request_headers()
        retries = 0

        try:
            while not self._stop_event.is_set():
                seg.status = "downloading"
                try:
                    async with session.get(
                        self.resolved_url,
                        headers=headers,
                        allow_redirects=True,
                        timeout=aiohttp.ClientTimeout(total=None, sock_read=30),
                    ) as resp:
                        if resp.status in PERMANENT_HTTP_ERRORS:
                            self._set_error_state(seg, f"Error HTTP permanente {resp.status}")
                            return

                        if resp.status != 200:
                            next_retry = await self._wait_for_retry(
                                seg,
                                retries,
                                f"Error HTTP {resp.status} tras {MAX_RETRIES} reintentos",
                                use_lock=False,
                            )
                            if next_retry is None:
                                return
                            retries = next_retry
                            continue

                        if self._is_html_interstitial(resp):
                            self._set_error_state(seg, INTERSTITIAL_ERROR)
                            return

                        if self.total_size == 0:
                            cl = resp.headers.get("Content-Length")
                            if cl and cl.isdigit():
                                self.total_size = int(cl)
                                seg.end_byte = max(0, self.total_size - 1)

                        self._cleanup_meta_files()
                        try:
                            self._file_handle = open(self.output_path, "wb")
                        except OSError as e:
                            self._set_error_state(seg, self._format_disk_error(e))
                            return

                        try:
                            while not self._stop_event.is_set():
                                chunk = await resp.content.read(BUFFER_SIZE)
                                if not chunk:
                                    break
                                chunk_len = len(chunk)
                                try:
                                    self._file_handle.write(chunk)
                                except OSError as e:
                                    self._set_error_state(seg, self._format_disk_error(e))
                                    return
                                self._advance_linear_segment(seg, chunk_len, self.total_size)
                                await self._consume_bandwidth(chunk_len)
                        finally:
                            if self._file_handle:
                                try:
                                    self._file_handle.flush()
                                except Exception:
                                    pass
                                self._file_handle.close()
                                self._file_handle = None

                        self._finalize_linear_stream(seg, self.total_size, self.bytes_downloaded)
                        return

                except asyncio.CancelledError:
                    self._mark_segment_paused(
                        seg,
                        unknown_size=(self.total_size == 0),
                        downloaded=self.bytes_downloaded,
                    )
                    return
                except Exception:
                    if self._stop_event.is_set():
                        self._mark_segment_paused(
                            seg,
                            unknown_size=(self.total_size == 0),
                            downloaded=self.bytes_downloaded,
                        )
                        return
                    if self.bytes_downloaded > 0:
                        self._set_error_state(seg, "Error de transmisión")
                        return
                    next_retry = await self._wait_for_retry(
                        seg,
                        retries,
                        f"Error de red tras {MAX_RETRIES} reintentos",
                        use_lock=False,
                    )
                    if next_retry is None:
                        return
                    retries = next_retry
        except asyncio.CancelledError:
            self._mark_segment_paused(
                seg,
                unknown_size=(self.total_size == 0),
                downloaded=self.bytes_downloaded,
            )
            return

        if self._stop_event.is_set():
            self._mark_segment_paused(
                seg,
                unknown_size=(self.total_size == 0),
                downloaded=self.bytes_downloaded,
            )

    async def _speed_sampler(self):
        """Muestra y calcula la velocidad global promedio cada 500ms."""
        while not self._stop_event.is_set():
            await asyncio.sleep(0.5)
            now = time.time()
            delta = now - self.last_sample_time
            if delta > 0:
                bytes_delta = self.bytes_downloaded - self.last_sample_bytes
                instant_speed = bytes_delta / delta
                self.speed_bps = (self.speed_bps * 0.6) + (instant_speed * 0.4)
                self.last_sample_time = now
                self.last_sample_bytes = self.bytes_downloaded

            if self.on_update:
                try:
                    await self.on_update(self.to_dict())
                except Exception:
                    pass

    def set_speed_limit(self, limit_bps: int):
        self.speed_limit_bps = max(0, limit_bps)
        self.rate_limiter.set_rate(self.speed_limit_bps)

    async def pause(self):
        """Pausa la descarga de forma limpia."""
        if self.status == "completed":
            return
        self._stop_event.set()
        racers = [r for r in self._active_racers.values() if not r.done()]
        for racer in racers:
            racer.cancel()
        if racers:
            await asyncio.gather(*racers, return_exceptions=True)
        self._active_racers.clear()
        while True:
            pending = [w for w in self._workers if not w.done()]
            if not pending:
                break
            for w in pending:
                w.cancel()
            await asyncio.gather(*pending, return_exceptions=True)

        if self._file_handle and not self._file_handle.closed:
            try:
                self._file_handle.flush()
            except Exception:
                pass

        if self.status not in ("completed", "error"):
            self.status = "paused"
            self.speed_bps = 0.0
            self._save_state()

    def to_dict(self) -> dict:
        return {
            "id": self.task_id,
            "url": self.url,
            "filename": self.filename,
            "output_dir": self.output_dir,
            "output_path": self.output_path,
            "total_size": self.total_size,
            "bytes_downloaded": self.bytes_downloaded,
            "progress": round(self.progress_percentage, 1),
            "speed_bps": round(self.speed_bps),
            "speed_limit_bps": self.speed_limit_bps,
            "eta_seconds": self.eta_seconds,
            "status": self.status,
            "supports_range": self.supports_range,
            "connections": len(self.segments),
            "error_message": self.error_message,
            "sha256": self.sha256,
            "category": self.category,
            "auto_categorize": self.auto_categorize,
            "segments": [s.to_dict() for s in self.segments]
        }
