"""
Aether Download Accelerator - Queue Manager
Coordina la cola persistente, límite de concurrencia, detección de duplicados,
categorías automáticas, actualización de enlaces y verificación de checksums.
"""

import asyncio
import hashlib
import os
import re
import uuid
from datetime import datetime
from typing import Callable, Dict, List, Optional
from urllib.parse import urlparse

from core.categories import categorize_output_dir, classify_filename
from core.engine import DownloadTask, RateLimiter
from core.queue_store import atomic_write_json, read_json_with_backup
from core.scheduler import ScheduleConfig, validate_hhmm
from core.security import (
    ensure_within_directory,
    sanitize_remote_filename,
    validate_custom_filename,
    validate_output_dir,
)

_HEX_RE = re.compile(r"^[0-9a-f]+$")
_HASH_CHUNK_SIZE = 256 * 1024
_DEFAULT_MAX_CONCURRENT = 3
_MAX_ALLOWED_CONCURRENT = 10
_MAX_BATCH_URLS = 100


class DuplicateDownloadError(Exception):
    """Se lanza cuando se solicita rechazar una descarga duplicada existente."""

    def __init__(self, duplicate: DownloadTask):
        super().__init__("Descarga duplicada detectada")
        self.duplicate = duplicate


def _compute_file_hash(path: str, algorithm: str) -> str:
    hasher = hashlib.new(algorithm)
    with open(path, "rb") as fh:
        while True:
            chunk = fh.read(_HASH_CHUNK_SIZE)
            if not chunk:
                break
            hasher.update(chunk)
    return hasher.hexdigest()


def _parse_expected_checksum(expected: Optional[str]) -> tuple:
    """Devuelve `(algorithm, cleaned_expected_or_None)` validando SHA-256 o MD5."""
    if expected is None:
        return "sha256", None
    if not isinstance(expected, str):
        raise ValueError("El hash esperado debe ser texto hexadecimal")
    cleaned = expected.strip().lower()
    if not cleaned:
        return "sha256", None
    if not _HEX_RE.fullmatch(cleaned):
        raise ValueError("El hash esperado debe ser SHA-256 (64 hex) o MD5 (32 hex)")
    if len(cleaned) == 64:
        return "sha256", cleaned
    if len(cleaned) == 32:
        return "md5", cleaned
    raise ValueError("El hash esperado debe ser SHA-256 (64 hex) o MD5 (32 hex)")


def _is_strong_etag(etag: Optional[str]) -> bool:
    if not etag or not isinstance(etag, str):
        return False
    stripped = etag.strip()
    return bool(stripped) and not stripped.upper().startswith("W/")


class QueueManager:
    def __init__(
        self,
        download_dir: str,
        state_file: Optional[str] = None,
        max_concurrent: int = _DEFAULT_MAX_CONCURRENT,
        persist_queue: bool = True,
        global_speed_limit_bps: int = 0,
        schedule_poll_seconds: float = 15.0,
        clock: Optional[Callable[[], datetime]] = None,
    ):
        self.download_dir = download_dir
        self.tasks: Dict[str, DownloadTask] = {}
        self.listeners: List[Callable] = []
        self._active_runners: Dict[str, asyncio.Task] = {}
        self._queue_order: List[str] = []
        self.max_concurrent = max(1, min(int(max_concurrent), _MAX_ALLOWED_CONCURRENT))
        self.global_speed_limit_bps = max(0, int(global_speed_limit_bps))
        self.global_rate_limiter = RateLimiter(self.global_speed_limit_bps)
        self.schedule = ScheduleConfig()
        self._clock = clock or datetime.now
        self._schedule_poll_seconds = max(0.05, float(schedule_poll_seconds))
        self._scheduler_task: Optional[asyncio.Task] = None
        self._last_schedule_window: Optional[bool] = None
        self.stats_total_bytes: int = 0
        self.stats_completed_count: int = 0
        self.persist_queue = bool(persist_queue)
        self.state_file = (
            state_file
            if state_file is not None
            else (
                os.path.join(self.download_dir, ".aether-queue.json")
                if self.persist_queue
                else None
            )
        )
        os.makedirs(self.download_dir, exist_ok=True)
        if self.persist_queue and self.state_file:
            self._load_queue()

    def subscribe(self, callback: Callable):
        self.listeners.append(callback)

    def unsubscribe(self, callback: Callable):
        if callback in self.listeners:
            self.listeners.remove(callback)

    async def broadcast(self, data: dict):
        for listener in list(self.listeners):
            try:
                await listener(data)
            except Exception:
                pass

    def _active_count(self) -> int:
        return sum(1 for runner in self._active_runners.values() if not runner.done())

    def _enqueue_task_id(self, task_id: str) -> None:
        if task_id not in self._queue_order:
            self._queue_order.append(task_id)

    def _dequeue_task_id(self, task_id: str) -> None:
        if task_id in self._queue_order:
            self._queue_order.remove(task_id)

    def _task_dict_with_queue(self, task: DownloadTask) -> dict:
        data = task.to_dict()
        if task.status == "queued" and task.task_id in self._queue_order:
            data["queue_position"] = self._queue_order.index(task.task_id) + 1
        else:
            data["queue_position"] = None
        return data

    def _save_queue(self) -> None:
        """Persiste metadatos no sensibles de la cola de forma atómica."""
        if not self.persist_queue or not self.state_file:
            return
        serialized_tasks = []
        for task in self.tasks.values():
            saved_status = (
                "paused"
                if task.status in ("downloading", "initializing")
                else task.status
            )
            serialized_tasks.append({
                "id": task.task_id,
                "url": task.url,
                "filename": task.filename,
                "custom_filename": task.custom_filename,
                "output_dir": task.output_dir,
                "connections": task.connections,
                "speed_limit_bps": task.speed_limit_bps,
                "total_size": task.total_size,
                "bytes_downloaded": task.bytes_downloaded,
                "etag": task.etag,
                "last_modified": task.last_modified,
                "supports_range": task.supports_range,
                "status": saved_status,
                "error_message": task.error_message,
                "sha256": task.sha256,
                "auto_categorize": task.auto_categorize,
                "created_at": task.created_at,
            })
        payload = {
            "version": 1,
            "max_concurrent": self.max_concurrent,
            "global_speed_limit_bps": self.global_speed_limit_bps,
            "schedule": self.schedule.to_dict(),
            "stats": self.get_stats(),
            "tasks": serialized_tasks,
        }
        try:
            atomic_write_json(self.state_file, payload, backup=True)
        except OSError:
            pass

    def _load_queue(self) -> None:
        """Reconstruye tareas persistidas validando rutas y nombres de archivo."""
        if not self.state_file:
            return
        payload = read_json_with_backup(self.state_file)
        if not payload:
            return

        saved_limit = payload.get("max_concurrent")
        if isinstance(saved_limit, int) and not isinstance(saved_limit, bool):
            self.max_concurrent = max(1, min(saved_limit, _MAX_ALLOWED_CONCURRENT))

        saved_global_speed = payload.get("global_speed_limit_bps")
        if isinstance(saved_global_speed, int) and not isinstance(saved_global_speed, bool):
            self.global_speed_limit_bps = max(0, saved_global_speed)
            self.global_rate_limiter.set_rate(self.global_speed_limit_bps)

        if "schedule" in payload:
            self.schedule = ScheduleConfig.from_dict(payload.get("schedule"))

        raw_stats = payload.get("stats")
        if isinstance(raw_stats, dict):
            tb = raw_stats.get("total_bytes_downloaded")
            cc = raw_stats.get("completed_count")
            if isinstance(tb, int) and not isinstance(tb, bool):
                self.stats_total_bytes = max(0, tb)
            if isinstance(cc, int) and not isinstance(cc, bool):
                self.stats_completed_count = max(0, cc)

        raw_tasks = payload.get("tasks")
        if not isinstance(raw_tasks, list):
            return

        for item in raw_tasks:
            if not isinstance(item, dict):
                continue
            task_id = item.get("id")
            url = item.get("url")
            if not isinstance(task_id, str) or not task_id or task_id in self.tasks:
                continue
            if not isinstance(url, str) or not url.startswith(("http://", "https://")):
                continue

            try:
                output_dir = validate_output_dir(item.get("output_dir"), self.download_dir)
                raw_custom = item.get("custom_filename")
                safe_custom = (
                    validate_custom_filename(raw_custom)
                    if isinstance(raw_custom, str) and raw_custom.strip()
                    else None
                )
                raw_connections = item.get("connections", 8)
                connections = (
                    raw_connections
                    if isinstance(raw_connections, int) and not isinstance(raw_connections, bool)
                    else 8
                )
                raw_limit = item.get("speed_limit_bps", 0)
                speed_limit = (
                    max(0, raw_limit)
                    if isinstance(raw_limit, int) and not isinstance(raw_limit, bool)
                    else 0
                )

                task = DownloadTask(
                    task_id=task_id,
                    url=url,
                    output_dir=output_dir,
                    custom_filename=safe_custom,
                    connections=connections,
                    speed_limit_bps=speed_limit,
                    on_update=self._on_task_update,
                    auto_categorize=bool(item.get("auto_categorize", False)),
                    global_rate_limiter=self.global_rate_limiter,
                )

                raw_filename = item.get("filename")
                if not safe_custom and isinstance(raw_filename, str) and raw_filename.strip():
                    safe_name = sanitize_remote_filename(raw_filename, fallback=task.filename)
                    task.filename = safe_name
                    task.category = classify_filename(safe_name)
                    task._filename_resolved = True
                    task.output_path = ensure_within_directory(
                        task.output_dir, os.path.join(task.output_dir, task.filename)
                    )
                    task.meta_path = task.output_path + ".aether.json"

                if isinstance(item.get("total_size"), int) and not isinstance(item.get("total_size"), bool):
                    task.total_size = max(0, item["total_size"])
                if isinstance(item.get("bytes_downloaded"), int) and not isinstance(item.get("bytes_downloaded"), bool):
                    task.bytes_downloaded = max(0, item["bytes_downloaded"])
                    task.last_sample_bytes = task.bytes_downloaded
                if isinstance(item.get("etag"), str) or item.get("etag") is None:
                    task.etag = item.get("etag")
                if isinstance(item.get("last_modified"), str) or item.get("last_modified") is None:
                    task.last_modified = item.get("last_modified")
                if isinstance(item.get("supports_range"), bool):
                    task.supports_range = item["supports_range"]
                if isinstance(item.get("error_message"), str) or item.get("error_message") is None:
                    task.error_message = item.get("error_message")
                if isinstance(item.get("sha256"), str) or item.get("sha256") is None:
                    task.sha256 = item.get("sha256")
                if isinstance(item.get("created_at"), (int, float)) and not isinstance(item.get("created_at"), bool):
                    task.created_at = float(item["created_at"])

                saved_status = item.get("status", "paused")
                if saved_status in ("completed", "error", "paused"):
                    task.status = saved_status
                else:
                    task.status = "paused"
            except (ValueError, TypeError):
                continue

            self.tasks[task_id] = task

    def find_duplicate(
        self,
        url: Optional[str] = None,
        filename: Optional[str] = None,
        total_size: int = 0,
        etag: Optional[str] = None,
        output_dir: Optional[str] = None,
    ) -> Optional[DownloadTask]:
        """
        Busca un posible duplicado en 3 niveles (más reciente primero):
        1. Misma URL exacta.
        2. Mismo nombre + mismo tamaño conocido (> 0) (y carpeta si se especifica).
        3. Mismo ETag fuerte desde el mismo host.
        Omite descargas completadas cuyo archivo ya no existe en disco.
        """
        candidates = [
            task
            for task in self.tasks.values()
            if task.status != "completed" or os.path.exists(task.output_path)
        ]
        candidates.sort(key=lambda t: t.created_at, reverse=True)

        if url:
            for task in candidates:
                if task.url == url:
                    return task

        if filename and total_size > 0:
            norm_dir = (
                os.path.normcase(os.path.realpath(output_dir))
                if output_dir
                else None
            )
            for task in candidates:
                if task.filename == filename and task.total_size == total_size:
                    if norm_dir is None:
                        return task
                    task_dir = os.path.normcase(os.path.realpath(task.output_dir))
                    if task_dir == norm_dir:
                        return task

        if url and _is_strong_etag(etag):
            target_host = (urlparse(url).hostname or "").lower()
            target_etag = etag.strip()
            if target_host:
                for task in candidates:
                    task_host = (urlparse(task.url).hostname or "").lower()
                    if (
                        task_host == target_host
                        and _is_strong_etag(task.etag)
                        and task.etag.strip() == target_etag
                    ):
                        return task

        return None

    def _start_runner(self, task: DownloadTask) -> None:
        self._dequeue_task_id(task.task_id)
        runner = asyncio.create_task(self._run_task(task))
        self._active_runners[task.task_id] = runner

    async def _schedule_queue(self) -> None:
        """Arranca tareas en cola FIFO mientras haya cupo disponible."""
        started_tasks: List[DownloadTask] = []
        while self._queue_order and self._active_count() < self.max_concurrent:
            next_id = self._queue_order.pop(0)
            task = self.tasks.get(next_id)
            if task is None or task.status != "queued":
                continue
            existing = self._active_runners.get(next_id)
            if existing is not None and not existing.done():
                continue
            task.status = "initializing"
            self._start_runner(task)
            started_tasks.append(task)

        if started_tasks:
            self._save_queue()
            for task in started_tasks:
                await self.broadcast({"type": "task_updated", "task": self._task_dict_with_queue(task)})

    def get_stats(self) -> dict:
        return {
            "total_bytes_downloaded": self.stats_total_bytes,
            "completed_count": self.stats_completed_count,
        }

    def get_schedule_dict(self) -> dict:
        data = self.schedule.to_dict()
        data["in_window"] = (
            self.schedule.is_active_at(self._clock()) if self.schedule.enabled else None
        )
        return data

    def _system_update_payload(self) -> dict:
        return {
            "type": "system_updated",
            "max_concurrent": self.max_concurrent,
            "global_speed_limit_bps": self.global_speed_limit_bps,
            "schedule": self.get_schedule_dict(),
            "stats": self.get_stats(),
        }

    async def set_max_concurrent(self, limit: int) -> int:
        self.max_concurrent = max(1, min(int(limit), _MAX_ALLOWED_CONCURRENT))
        self._save_queue()
        await self.broadcast(self._system_update_payload())
        await self._schedule_queue()
        return self.max_concurrent

    async def set_global_speed_limit(self, limit_bps: int) -> int:
        self.global_speed_limit_bps = max(0, int(limit_bps))
        self.global_rate_limiter.set_rate(self.global_speed_limit_bps)
        self._save_queue()
        await self.broadcast(self._system_update_payload())
        return self.global_speed_limit_bps

    def start_scheduler(self) -> None:
        """Arranca el bucle periódico del programador si está habilitado."""
        if not self.schedule.enabled:
            return
        if self._scheduler_task is not None and not self._scheduler_task.done():
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        self._scheduler_task = loop.create_task(self._scheduler_loop())

    async def _stop_scheduler(self) -> None:
        task = self._scheduler_task
        self._scheduler_task = None
        if task is not None and not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    async def _scheduler_loop(self) -> None:
        try:
            while self.schedule.enabled:
                await self.evaluate_schedule_once()
                await asyncio.sleep(self._schedule_poll_seconds)
        except asyncio.CancelledError:
            return

    async def evaluate_schedule_once(self) -> Optional[str]:
        """Evalúa la ventana horaria actual y pausa o reanuda al cruzar el límite."""
        if not self.schedule.enabled:
            return None
        in_window = self.schedule.is_active_at(self._clock())
        if self._last_schedule_window is not None and in_window == self._last_schedule_window:
            return None
        self._last_schedule_window = in_window
        if in_window:
            await self.resume_all()
            await self.broadcast(self._system_update_payload())
            return "resumed"
        await self.pause_all()
        await self.broadcast(self._system_update_payload())
        return "paused"

    async def update_schedule(
        self,
        *,
        enabled: bool,
        start_time: Optional[str] = None,
        stop_time: Optional[str] = None,
    ) -> dict:
        if not isinstance(enabled, bool):
            raise ValueError("El parámetro 'enabled' debe ser booleano")
        next_start = (
            validate_hhmm(start_time, field_name="start_time")
            if start_time is not None
            else self.schedule.start_time
        )
        next_stop = (
            validate_hhmm(stop_time, field_name="stop_time")
            if stop_time is not None
            else self.schedule.stop_time
        )
        self.schedule = ScheduleConfig(
            enabled=enabled,
            start_time=next_start,
            stop_time=next_stop,
        )
        self._last_schedule_window = None
        self._save_queue()
        if enabled:
            await self.evaluate_schedule_once()
            self.start_scheduler()
        else:
            await self._stop_scheduler()
        await self.broadcast(self._system_update_payload())
        return self.get_schedule_dict()

    async def add_download(
        self,
        url: str,
        threads: int = 8,
        filename: Optional[str] = None,
        output_dir: Optional[str] = None,
        speed_limit_bps: int = 0,
        headers: Optional[Dict[str, str]] = None,
        auto_categorize: bool = False,
        reject_duplicates: bool = False,
    ) -> DownloadTask:
        target_dir = validate_output_dir(output_dir, self.download_dir)
        safe_filename = (
            validate_custom_filename(filename)
            if filename is not None and filename != ""
            else None
        )
        if auto_categorize and safe_filename:
            target_dir = validate_output_dir(
                categorize_output_dir(target_dir, safe_filename),
                self.download_dir,
            )

        if reject_duplicates:
            dup = self.find_duplicate(url=url, filename=safe_filename, output_dir=target_dir)
            if dup is not None:
                raise DuplicateDownloadError(dup)

        os.makedirs(target_dir, exist_ok=True)

        task_id = str(uuid.uuid4())[:8]
        task = DownloadTask(
            task_id=task_id,
            url=url,
            output_dir=target_dir,
            custom_filename=safe_filename,
            connections=threads,
            speed_limit_bps=speed_limit_bps,
            on_update=self._on_task_update,
            request_headers=headers,
            auto_categorize=auto_categorize,
            global_rate_limiter=self.global_rate_limiter,
        )
        self.tasks[task_id] = task

        if self._active_count() < self.max_concurrent:
            self._start_runner(task)
        else:
            task.status = "queued"
            self._enqueue_task_id(task_id)

        self._save_queue()
        await self.broadcast({"type": "task_added", "task": self._task_dict_with_queue(task)})
        return task

    async def add_batch_downloads(
        self,
        urls: List[str],
        *,
        threads: int = 8,
        output_dir: Optional[str] = None,
        speed_limit_bps: int = 0,
        headers: Optional[Dict[str, str]] = None,
        auto_categorize: bool = False,
        reject_duplicates: bool = False,
    ) -> dict:
        if not isinstance(urls, list):
            raise ValueError("La lista de URLs es inválida")
        if len(urls) > _MAX_BATCH_URLS:
            raise ValueError(f"Máximo {_MAX_BATCH_URLS} URLs por lote")

        # Validar directorio una sola vez antes de procesar el lote
        validate_output_dir(output_dir, self.download_dir)

        added: List[dict] = []
        skipped: List[dict] = []
        seen_urls = set()

        for raw_entry in urls:
            if not isinstance(raw_entry, str):
                skipped.append({"url": str(raw_entry), "reason": "URL inválida o no soportada"})
                continue
            url = raw_entry.strip()
            if not url:
                continue
            if not (url.startswith("http://") or url.startswith("https://")):
                skipped.append({"url": url, "reason": "URL inválida o no soportada"})
                continue
            try:
                parsed = urlparse(url)
            except ValueError:
                skipped.append({"url": url, "reason": "URL inválida o no soportada"})
                continue
            if not parsed.netloc:
                skipped.append({"url": url, "reason": "URL inválida o no soportada"})
                continue
            if url in seen_urls:
                skipped.append({"url": url, "reason": "Duplicada en el lote"})
                continue
            seen_urls.add(url)

            try:
                task = await self.add_download(
                    url=url,
                    threads=threads,
                    filename=None,
                    output_dir=output_dir,
                    speed_limit_bps=speed_limit_bps,
                    headers=headers,
                    auto_categorize=auto_categorize,
                    reject_duplicates=reject_duplicates,
                )
                added.append(self._task_dict_with_queue(task))
            except DuplicateDownloadError:
                skipped.append({"url": url, "reason": "Descarga duplicada"})
            except (ValueError, TypeError) as e:
                skipped.append({"url": url, "reason": str(e)})

        return {"added": added, "skipped": skipped}

    async def _run_task(self, task: DownloadTask):
        current = asyncio.current_task()
        was_completed = task.status == "completed"
        newly_completed = False
        try:
            await task.start()
            if not was_completed and task.status == "completed":
                newly_completed = True
                self.stats_completed_count += 1
                self.stats_total_bytes += max(0, int(task.total_size or task.bytes_downloaded))
        except asyncio.CancelledError:
            if task.status not in ("completed", "error"):
                task.status = "paused"
                task.speed_bps = 0.0
        except Exception as e:
            task.status = "error"
            task.error_message = str(e)
        finally:
            if self._active_runners.get(task.task_id) is current:
                self._active_runners.pop(task.task_id, None)
            self._save_queue()
            if task.task_id in self.tasks:
                await self.broadcast({"type": "task_updated", "task": self._task_dict_with_queue(task)})
            if newly_completed:
                await self.broadcast(self._system_update_payload())
            await self._schedule_queue()

    async def _stop_runner(self, task_id: str, cancel_immediately: bool = False) -> None:
        runner = self._active_runners.pop(task_id, None)
        if runner is None or runner.done():
            return
        if cancel_immediately:
            runner.cancel()
            await asyncio.gather(runner, return_exceptions=True)
            return
        try:
            await asyncio.wait_for(asyncio.shield(runner), timeout=0.2)
        except asyncio.TimeoutError:
            runner.cancel()
            await asyncio.gather(runner, return_exceptions=True)

    async def _on_task_update(self, task_dict: dict):
        if "queue_position" not in task_dict:
            task_dict = {**task_dict, "queue_position": None}
        await self.broadcast({"type": "task_progress", "task": task_dict})

    async def set_speed_limit(self, task_id: str, limit_bps: int) -> bool:
        if task_id in self.tasks:
            self.tasks[task_id].set_speed_limit(limit_bps)
            self._save_queue()
            await self.broadcast({
                "type": "task_updated",
                "task": self._task_dict_with_queue(self.tasks[task_id]),
            })
            return True
        return False

    async def pause_download(self, task_id: str) -> bool:
        if task_id not in self.tasks:
            return False
        task = self.tasks[task_id]
        if task.status == "queued":
            self._dequeue_task_id(task_id)
            task.status = "paused"
            task.speed_bps = 0.0
            self._save_queue()
            await self.broadcast({"type": "task_updated", "task": self._task_dict_with_queue(task)})
            return True
        await self._stop_task(task_id, task)
        self._save_queue()
        await self.broadcast({"type": "task_updated", "task": self._task_dict_with_queue(task)})
        await self._schedule_queue()
        return True

    async def resume_download(self, task_id: str) -> bool:
        if task_id not in self.tasks:
            return False
        task = self.tasks[task_id]
        if task.status not in ("paused", "error", "queued"):
            return False
        existing = self._active_runners.get(task_id)
        if existing is not None and not existing.done():
            return False

        if self._active_count() < self.max_concurrent:
            task.status = "initializing"
            self._start_runner(task)
        else:
            task.status = "queued"
            self._enqueue_task_id(task_id)

        self._save_queue()
        await self.broadcast({"type": "task_updated", "task": self._task_dict_with_queue(task)})
        return True

    async def pause_all(self) -> int:
        """Pausa todas las descargas activas, inicializando o en cola sin arrancar nuevas."""
        affected: List[DownloadTask] = []

        # 1. Vaciar la cola primero para evitar que _schedule_queue arranque tareas al pausar activas
        for task in list(self.tasks.values()):
            if task.status == "queued":
                self._dequeue_task_id(task.task_id)
                task.status = "paused"
                task.speed_bps = 0.0
                affected.append(task)

        # 2. Pausar todas las descargas activas / inicializando
        for task_id, task in list(self.tasks.items()):
            if task.status in ("downloading", "initializing"):
                await self._stop_task(task_id, task)
                affected.append(task)

        if affected:
            self._save_queue()
            for task in affected:
                await self.broadcast({"type": "task_updated", "task": self._task_dict_with_queue(task)})

        return len(affected)

    async def resume_all(self) -> int:
        """Reanuda todas las descargas pausadas o con error respetando max_concurrent."""
        affected: List[DownloadTask] = []
        for task_id, task in list(self.tasks.items()):
            if task.status not in ("paused", "error"):
                continue
            existing = self._active_runners.get(task_id)
            if existing is not None and not existing.done():
                continue

            if self._active_count() < self.max_concurrent:
                task.status = "initializing"
                self._start_runner(task)
            else:
                task.status = "queued"
                self._enqueue_task_id(task_id)
            affected.append(task)

        if affected:
            self._save_queue()
            for task in affected:
                await self.broadcast({"type": "task_updated", "task": self._task_dict_with_queue(task)})

        return len(affected)

    async def move_queued(self, task_id: str, direction: str) -> Optional[dict]:
        """Reordena una descarga en estado queued ('up', 'down' o 'top')."""
        if direction not in ("up", "down", "top"):
            raise ValueError("Dirección inválida: usa 'up', 'down' o 'top'")
        task = self.tasks.get(task_id)
        if task is None:
            return None
        if task.status != "queued" or task_id not in self._queue_order:
            raise ValueError("Solo se pueden reordenar descargas en cola")

        idx = self._queue_order.index(task_id)
        if direction == "up" and idx > 0:
            self._queue_order[idx - 1], self._queue_order[idx] = (
                self._queue_order[idx],
                self._queue_order[idx - 1],
            )
        elif direction == "down" and idx < len(self._queue_order) - 1:
            self._queue_order[idx + 1], self._queue_order[idx] = (
                self._queue_order[idx],
                self._queue_order[idx + 1],
            )
        elif direction == "top" and idx > 0:
            self._queue_order.pop(idx)
            self._queue_order.insert(0, task_id)

        self._save_queue()
        await self.broadcast({"type": "queue_reordered", "downloads": self.get_all()})
        return self._task_dict_with_queue(task)

    async def refresh_link(
        self,
        task_id: str,
        new_url: str,
        headers: Optional[Dict[str, str]] = None,
    ) -> Optional[dict]:
        """Reemplaza la URL origen de una tarea pausada/con error y la reanuda."""
        task = self.tasks.get(task_id)
        if task is None:
            return None
        if task.status == "completed":
            raise ValueError("No se puede actualizar el enlace de una descarga completada")

        if task_id in self._active_runners:
            await self._stop_task(task_id, task)
        self._dequeue_task_id(task_id)

        task.update_source_url(new_url, headers=headers)
        if task.status not in ("paused", "error"):
            task.status = "paused"
        self._save_queue()
        await self.resume_download(task_id)
        return self._task_dict_with_queue(task)

    async def verify_checksum(
        self,
        task_id: str,
        expected: Optional[str] = None,
    ) -> Optional[dict]:
        """Calcula SHA-256 o MD5 de un archivo completado en un hilo separado."""
        task = self.tasks.get(task_id)
        if task is None:
            return None
        if task.status != "completed":
            raise ValueError("Solo se puede verificar una descarga completada")

        algorithm, expected_clean = _parse_expected_checksum(expected)
        safe_path = ensure_within_directory(task.output_dir, task.output_path)
        if not os.path.isfile(safe_path):
            raise ValueError("El archivo descargado no existe en disco")

        actual = await asyncio.to_thread(_compute_file_hash, safe_path, algorithm)
        if algorithm == "sha256":
            task.sha256 = actual
            self._save_queue()
            await self.broadcast({"type": "task_updated", "task": self._task_dict_with_queue(task)})

        return {
            "algorithm": algorithm,
            "actual": actual,
            "expected": expected_clean,
            "matches": (actual == expected_clean) if expected_clean is not None else None,
        }

    async def _stop_task(self, task_id: str, task: DownloadTask) -> None:
        was_initializing = task.status == "initializing"
        await task.pause()
        await self._stop_runner(task_id, cancel_immediately=was_initializing)

    async def remove_download(self, task_id: str, delete_file: bool = False) -> bool:
        if task_id not in self.tasks:
            return False
        task = self.tasks[task_id]
        self._dequeue_task_id(task_id)
        await self._stop_task(task_id, task)
        if delete_file:
            safe_output = ensure_within_directory(task.output_dir, task.output_path)
            safe_meta = ensure_within_directory(task.output_dir, task.meta_path)
            for path in (safe_output, safe_meta, f"{safe_meta}.bak1", f"{safe_meta}.bak2"):
                if os.path.exists(path):
                    try:
                        os.remove(path)
                    except OSError:
                        pass
        del self.tasks[task_id]
        self._save_queue()
        await self.broadcast({"type": "task_removed", "task_id": task_id})
        await self._schedule_queue()
        return True

    async def shutdown(self) -> None:
        """Detiene el programador y todas las descargas activas de forma limpia y persiste el estado."""
        await self._stop_scheduler()
        for task_id, task in list(self.tasks.items()):
            await self._stop_task(task_id, task)
        self._save_queue()

    def get_all(self) -> List[dict]:
        queued_ordered = [
            self.tasks[tid]
            for tid in self._queue_order
            if tid in self.tasks and self.tasks[tid].status == "queued"
        ]
        queued_seen = {t.task_id for t in queued_ordered}
        for task in self.tasks.values():
            if task.status == "queued" and task.task_id not in queued_seen:
                queued_ordered.append(task)
                queued_seen.add(task.task_id)

        queued_iter = iter(queued_ordered)
        ordered_tasks: List[DownloadTask] = []
        for task in self.tasks.values():
            if task.status == "queued":
                ordered_tasks.append(next(queued_iter))
            else:
                ordered_tasks.append(task)

        return [self._task_dict_with_queue(task) for task in ordered_tasks]

    def get_task(self, task_id: str) -> Optional[dict]:
        task = self.tasks.get(task_id)
        return self._task_dict_with_queue(task) if task else None
