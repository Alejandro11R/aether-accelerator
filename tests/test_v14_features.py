"""
Aether Download Accelerator v1.4.0 - Feature & Security Tests
Cubre OriginMarker, almacenamiento atómico con .bak2, categorías automáticas,
detección de disco lleno (ENOSPC), TailRacer, LinkRefresher (auto y manual),
persistencia de cola sin fuga de cabeceras, límite de concurrencia, duplicados,
verificador SHA-256/MD5 en REST y comportamientos UI v1.4.0 en Node VM.
"""

import asyncio
import errno
import hashlib
import json
import os
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from aiohttp import web
from aiohttp.test_utils import AioHTTPTestCase, TestServer

from core.categories import categorize_output_dir, classify_filename
from core.engine import (
    OUT_OF_SPACE_ERROR,
    DownloadTask,
    is_out_of_space_error,
)
from core.manager import DuplicateDownloadError, QueueManager
from core.origin_marker import (
    clean_origin_url,
    format_zone_identifier,
    mark_downloaded_file,
)
from core.queue_store import atomic_write_json, read_json_with_backup
from core.resolvers.base import ResolvedDownload
from server.app import MANAGER_KEY, create_app
from tests.test_ui_security import APP_JS_PATH, _NODE_HARNESS_PRELUDE, _parse_index_html


def _parse_range_header(header: str, total: int):
    raw = header.replace("bytes=", "").strip()
    start_s, end_s = raw.split("-", 1)
    start = int(start_s)
    end = int(end_s) if end_s else total - 1
    end = min(end, total - 1)
    return start, end


class TestOriginMarker(unittest.TestCase):
    def test_clean_origin_url_strips_credentials_and_crlf(self):
        self.assertEqual(
            clean_origin_url("https://alice:secret@example.com:8443/a/b.zip?x=1\r\nHostUrl=evil"),
            "https://example.com:8443/a/b.zip?x=1HostUrl=evil",
        )
        self.assertIsNone(clean_origin_url("file:///etc/passwd"))
        self.assertIsNone(clean_origin_url("javascript:alert(1)"))
        self.assertIsNone(clean_origin_url(None))

    def test_format_zone_identifier(self):
        content = format_zone_identifier(
            "https://user:pass@cdn.example.com/file.exe",
            "https://user:pass@example.com/page",
        )
        self.assertIn("[ZoneTransfer]\r\nZoneId=3\r\n", content)
        self.assertIn("ReferrerUrl=https://example.com/page\r\n", content)
        self.assertIn("HostUrl=https://cdn.example.com/file.exe\r\n", content)
        self.assertNotIn("user:pass", content)

    def test_mark_downloaded_file_linux_and_missing_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            missing = os.path.join(tmp, "nope.bin")
            self.assertFalse(mark_downloaded_file(missing, "https://example.com/a.bin"))

            target = os.path.join(tmp, "sample.bin")
            with open(target, "wb") as fh:
                fh.write(b"abc")

            with patch("core.origin_marker.os.setxattr", create=True) as mock_xattr:
                ok = mark_downloaded_file(
                    target,
                    "https://user:pw@example.com/sample.bin",
                    "https://example.com/dl",
                    platform_name="linux",
                )
                self.assertTrue(ok)
                self.assertEqual(mock_xattr.call_count, 2)
                first_call = mock_xattr.call_args_list[0].args
                self.assertEqual(first_call[1], "user.xdg.origin.url")
                self.assertEqual(first_call[2], b"https://example.com/sample.bin")

    def test_mark_downloaded_file_handles_unsupported_fs_silently(self):
        with tempfile.TemporaryDirectory() as tmp:
            target = os.path.join(tmp, "sample.bin")
            with open(target, "wb") as fh:
                fh.write(b"abc")
            with patch(
                "core.origin_marker.os.setxattr",
                create=True,
                side_effect=OSError(errno.EOPNOTSUPP, "not supported"),
            ):
                self.assertFalse(
                    mark_downloaded_file(target, "https://example.com/a", platform_name="linux")
                )

    def test_mark_downloaded_file_windows_and_macos_dispatch(self):
        with tempfile.TemporaryDirectory() as tmp:
            target = os.path.join(tmp, "sample.exe")
            with open(target, "wb") as fh:
                fh.write(b"MZ")

            written = {}

            class _FakeFile:
                def __init__(self, path, mode, **kwargs):
                    self.path = path
                def __enter__(self):
                    return self
                def __exit__(self, *args):
                    return False
                def write(self, text):
                    written[self.path] = text

            with patch("builtins.open", _FakeFile):
                self.assertTrue(
                    mark_downloaded_file(target, "https://example.com/s.exe", platform_name="windows")
                )
            self.assertIn(f"{target}:Zone.Identifier", written)
            self.assertIn("ZoneId=3", written[f"{target}:Zone.Identifier"])

            with patch("core.origin_marker.os.setxattr", create=True) as mock_xattr:
                self.assertTrue(
                    mark_downloaded_file(target, "https://example.com/s.exe", platform_name="darwin")
                )
                self.assertEqual(mock_xattr.call_args.args[1], "com.apple.quarantine")


class TestQueueStoreAndCategories(unittest.TestCase):
    def test_atomic_write_and_bak2_recovery(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "queue.json")
            atomic_write_json(path, {"version": 1, "tasks": ["first"]}, backup=True)
            atomic_write_json(path, {"version": 1, "tasks": ["second"]}, backup=True)
            self.assertEqual(read_json_with_backup(path)["tasks"], ["second"])

            with open(path, "w", encoding="utf-8") as fh:
                fh.write("{corrupted")
            self.assertEqual(read_json_with_backup(path)["tasks"], ["first"])

    def test_categories_classification(self):
        self.assertEqual(classify_filename("backup.TAR.GZ"), "Comprimidos")
        self.assertEqual(classify_filename("movie.mkv"), "Videos")
        self.assertEqual(classify_filename("setup.AppImage"), "Programas")
        self.assertEqual(classify_filename("manual.pdf"), "Documentos")
        self.assertEqual(classify_filename("song.flac"), "Audio")
        self.assertEqual(classify_filename("photo.webp"), "Imágenes")
        self.assertIsNone(classify_filename("data.unknownext"))
        self.assertIsNone(classify_filename("Makefile"))
        self.assertEqual(
            categorize_output_dir("/tmp/base", "archive.tar.xz"),
            os.path.join("/tmp/base", "Comprimidos"),
        )
        self.assertEqual(categorize_output_dir("/tmp/base", "raw.xyz"), "/tmp/base")


class TestDiskSpaceDetection(unittest.IsolatedAsyncioTestCase):
    def test_is_out_of_space_error(self):
        self.assertTrue(is_out_of_space_error(OSError(errno.ENOSPC, "No space left on device")))
        win_err = OSError("disk full")
        win_err.winerror = 112
        self.assertTrue(is_out_of_space_error(win_err))
        wrapper = RuntimeError("write failed")
        wrapper.__cause__ = OSError("There is not enough space on the disk")
        self.assertTrue(is_out_of_space_error(wrapper))
        self.assertFalse(is_out_of_space_error(OSError(errno.EACCES, "Permission denied")))

    async def test_enospc_preserves_meta_state_with_clear_message(self):
        payload = b"X" * (256 * 1024)

        async def handler(request):
            if request.method == "HEAD":
                return web.Response(
                    headers={
                        "Content-Length": str(len(payload)),
                        "Accept-Ranges": "bytes",
                        "ETag": '"disk-test"',
                    }
                )
            start, end = _parse_range_header(request.headers["Range"], len(payload))
            return web.Response(
                status=206,
                body=payload[start:end + 1],
                headers={
                    "Content-Range": f"bytes {start}-{end}/{len(payload)}",
                    "Accept-Ranges": "bytes",
                    "ETag": '"disk-test"',
                },
            )

        app = web.Application()
        app.router.add_route("*", "/file.bin", handler)
        server = TestServer(app)
        await server.start_server()
        try:
            with tempfile.TemporaryDirectory() as tmp:
                task = DownloadTask(
                    task_id="disk1",
                    url=str(server.make_url("/file.bin")),
                    output_dir=tmp,
                    custom_filename="file.bin",
                    connections=2,
                    mark_origin=False,
                )
                with patch.object(
                    task,
                    "_write_chunk",
                    side_effect=OSError(errno.ENOSPC, "No space left on device"),
                ):
                    await task.start()

                self.assertEqual(task.status, "error")
                self.assertEqual(task.error_message, OUT_OF_SPACE_ERROR)
                self.assertTrue(os.path.exists(task.meta_path))
        finally:
            await server.close()


class TestTailRacerAndLinkRefresher(unittest.IsolatedAsyncioTestCase):
    async def test_tail_racer_beats_slow_worker_without_corruption(self):
        payload = os.urandom(3 * 1024 * 1024)
        expected_sha = hashlib.sha256(payload).hexdigest()
        seg1_requests = {"count": 0}

        async def handler(request):
            if request.method == "HEAD":
                return web.Response(
                    headers={
                        "Content-Length": str(len(payload)),
                        "Accept-Ranges": "bytes",
                        "ETag": '"race-v1"',
                    }
                )
            start, end = _parse_range_header(request.headers["Range"], len(payload))
            body = payload[start:end + 1]
            resp = web.StreamResponse(
                status=206,
                headers={
                    "Content-Range": f"bytes {start}-{end}/{len(payload)}",
                    "Content-Length": str(len(body)),
                    "Accept-Ranges": "bytes",
                    "ETag": '"race-v1"',
                },
            )
            await resp.prepare(request)
            if start >= len(payload) // 2:
                seg1_requests["count"] += 1
                if seg1_requests["count"] == 1:
                    # Worker principal lento para que el TailRacer gane la cola
                    for idx in range(0, len(body), 64 * 1024):
                        await resp.write(body[idx:idx + 64 * 1024])
                        await asyncio.sleep(0.25)
                    await resp.write_eof()
                    return resp
            await resp.write(body)
            await resp.write_eof()
            return resp

        app = web.Application()
        app.router.add_route("*", "/race.bin", handler)
        server = TestServer(app)
        await server.start_server()
        try:
            with tempfile.TemporaryDirectory() as tmp:
                task = DownloadTask(
                    task_id="race1",
                    url=str(server.make_url("/race.bin")),
                    output_dir=tmp,
                    custom_filename="race.bin",
                    connections=2,
                    tail_race_enabled=True,
                    tail_race_grace=0.05,
                    mark_origin=False,
                )
                await asyncio.wait_for(task.start(), timeout=8.0)

                self.assertEqual(task.status, "completed")
                self.assertGreaterEqual(seg1_requests["count"], 2)
                with open(task.output_path, "rb") as fh:
                    actual_sha = hashlib.sha256(fh.read()).hexdigest()
                self.assertEqual(actual_sha, expected_sha)
        finally:
            await server.close()

    async def test_tail_racer_failure_does_not_break_primary_worker(self):
        payload = os.urandom(512 * 1024)
        expected_sha = hashlib.sha256(payload).hexdigest()
        seg1_hits = {"count": 0}

        async def handler(request):
            if request.method == "HEAD":
                return web.Response(
                    headers={
                        "Content-Length": str(len(payload)),
                        "Accept-Ranges": "bytes",
                        "ETag": '"race-fail"',
                    }
                )
            start, end = _parse_range_header(request.headers["Range"], len(payload))
            body = payload[start:end + 1]
            if start >= len(payload) // 2:
                seg1_hits["count"] += 1
                if seg1_hits["count"] >= 2:
                    return web.Response(status=500, text="racer error")
                resp = web.StreamResponse(
                    status=206,
                    headers={
                        "Content-Range": f"bytes {start}-{end}/{len(payload)}",
                        "Content-Length": str(len(body)),
                        "Accept-Ranges": "bytes",
                    },
                )
                await resp.prepare(request)
                for idx in range(0, len(body), 64 * 1024):
                    await resp.write(body[idx:idx + 64 * 1024])
                    await asyncio.sleep(0.35)
                await resp.write_eof()
                return resp
            return web.Response(
                status=206,
                body=body,
                headers={
                    "Content-Range": f"bytes {start}-{end}/{len(payload)}",
                    "Accept-Ranges": "bytes",
                },
            )

        app = web.Application()
        app.router.add_route("*", "/race-fail.bin", handler)
        server = TestServer(app)
        await server.start_server()
        try:
            with tempfile.TemporaryDirectory() as tmp:
                task = DownloadTask(
                    task_id="racef",
                    url=str(server.make_url("/race-fail.bin")),
                    output_dir=tmp,
                    custom_filename="race-fail.bin",
                    connections=2,
                    tail_race_enabled=True,
                    tail_race_grace=0.05,
                    mark_origin=False,
                )
                await asyncio.wait_for(task.start(), timeout=10.0)
                self.assertEqual(task.status, "completed")
                with open(task.output_path, "rb") as fh:
                    self.assertEqual(hashlib.sha256(fh.read()).hexdigest(), expected_sha)
        finally:
            await server.close()

    async def test_auto_link_refresher_recovers_on_403_and_rejects_mismatched_file(self):
        payload = b"R" * (512 * 1024)
        expected_sha = hashlib.sha256(payload).hexdigest()
        resolve_calls = {"count": 0}
        first_chunk_served = {"done": False}

        async def signed_handler(request):
            token = request.match_info["token"]
            if request.method == "HEAD":
                return web.Response(
                    headers={
                        "Content-Length": str(len(payload)),
                        "Accept-Ranges": "bytes",
                        "ETag": '"stable-etag"',
                        "Last-Modified": "Wed, 21 Oct 2015 07:28:00 GMT",
                    }
                )
            start, end = _parse_range_header(request.headers["Range"], len(payload))
            if token == "old":
                if start == 0 and end == 0:
                    return web.Response(
                        status=206,
                        body=payload[:1],
                        headers={
                            "Content-Range": f"bytes 0-0/{len(payload)}",
                            "Accept-Ranges": "bytes",
                            "ETag": '"stable-etag"',
                        },
                    )
                if not first_chunk_served["done"]:
                    first_chunk_served["done"] = True
                    return web.Response(status=403, text="expired signed url")
            return web.Response(
                status=206,
                body=payload[start:end + 1],
                headers={
                    "Content-Range": f"bytes {start}-{end}/{len(payload)}",
                    "Accept-Ranges": "bytes",
                    "ETag": '"stable-etag"',
                    "Last-Modified": "Wed, 21 Oct 2015 07:28:00 GMT",
                },
            )

        async def mismatch_handler(request):
            return web.Response(
                status=206,
                body=b"Z",
                headers={
                    "Content-Range": f"bytes 0-0/{len(payload) + 10}",
                    "Accept-Ranges": "bytes",
                    "ETag": '"different"',
                },
            )

        app = web.Application()
        app.router.add_route("*", "/signed/{token}", signed_handler)
        app.router.add_route("*", "/mismatch", mismatch_handler)
        server = TestServer(app)
        await server.start_server()
        try:
            old_url = str(server.make_url("/signed/old"))
            new_url = str(server.make_url("/signed/new"))
            mismatch_url = str(server.make_url("/mismatch"))

            async def fake_resolve(url, session, headers):
                resolve_calls["count"] += 1
                return ResolvedDownload(old_url if resolve_calls["count"] == 1 else new_url)

            with tempfile.TemporaryDirectory() as tmp:
                task = DownloadTask(
                    task_id="ref1",
                    url="https://origin.example/source",
                    output_dir=tmp,
                    custom_filename="refreshed.bin",
                    connections=2,
                    refresh_min_interval=0.0,
                    mark_origin=False,
                )
                with patch("core.engine.resolve_url", side_effect=fake_resolve):
                    await task.start()

                self.assertEqual(task.status, "completed")
                self.assertGreaterEqual(task.refresh_count, 1)
                with open(task.output_path, "rb") as fh:
                    self.assertEqual(hashlib.sha256(fh.read()).hexdigest(), expected_sha)

            # Verify mismatched file size/ETag is rejected during auto-refresh
            resolve_calls["count"] = 0

            async def fake_resolve_mismatch(url, session, headers):
                resolve_calls["count"] += 1
                return ResolvedDownload(old_url if resolve_calls["count"] == 1 else mismatch_url)

            first_chunk_served["done"] = False
            with tempfile.TemporaryDirectory() as tmp:
                task2 = DownloadTask(
                    task_id="ref2",
                    url="https://origin.example/source2",
                    output_dir=tmp,
                    custom_filename="mismatch.bin",
                    connections=1,
                    refresh_min_interval=0.0,
                    mark_origin=False,
                )
                with patch("core.engine.resolve_url", side_effect=fake_resolve_mismatch):
                    await task2.start()

                self.assertEqual(task2.status, "error")
                self.assertEqual(task2.refresh_count, 0)
        finally:
            await server.close()


class TestQueuePersistenceConcurrencyAndApi(AioHTTPTestCase):
    async def get_application(self):
        self.tmp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp_dir.cleanup)
        self.download_dir = os.path.join(self.tmp_dir.name, "downloads")
        self.ui_dir = os.path.join(self.tmp_dir.name, "ui")
        os.makedirs(self.download_dir, exist_ok=True)
        os.makedirs(self.ui_dir, exist_ok=True)
        with open(os.path.join(self.ui_dir, "index.html"), "w", encoding="utf-8") as fh:
            fh.write("<!doctype html><html><body>ok</body></html>")

        # Local fixture download server
        self.file_bytes = b"AETHER-V14-" * 10000
        self.file_sha256 = hashlib.sha256(self.file_bytes).hexdigest()
        self.file_md5 = hashlib.md5(self.file_bytes).hexdigest()
        self.release_slow = asyncio.Event()

        async def fast_handler(request):
            if request.method == "HEAD":
                return web.Response(
                    headers={
                        "Content-Length": str(len(self.file_bytes)),
                        "Accept-Ranges": "bytes",
                        "ETag": '"v14-fast"',
                    }
                )
            start, end = _parse_range_header(request.headers["Range"], len(self.file_bytes))
            return web.Response(
                status=206,
                body=self.file_bytes[start:end + 1],
                headers={
                    "Content-Range": f"bytes {start}-{end}/{len(self.file_bytes)}",
                    "Accept-Ranges": "bytes",
                    "ETag": '"v14-fast"',
                },
            )

        async def slow_handler(request):
            if request.method == "HEAD":
                return web.Response(
                    headers={
                        "Content-Length": str(len(self.file_bytes)),
                        "Accept-Ranges": "bytes",
                        "ETag": '"v14-slow"',
                    }
                )
            await self.release_slow.wait()
            start, end = _parse_range_header(request.headers["Range"], len(self.file_bytes))
            return web.Response(
                status=206,
                body=self.file_bytes[start:end + 1],
                headers={
                    "Content-Range": f"bytes {start}-{end}/{len(self.file_bytes)}",
                    "Accept-Ranges": "bytes",
                    "ETag": '"v14-slow"',
                },
            )

        fixture_app = web.Application()
        fixture_app.router.add_route("*", "/fast.bin", fast_handler)
        fixture_app.router.add_route("*", "/slow.bin", slow_handler)
        self.fixture_server = TestServer(fixture_app)
        await self.fixture_server.start_server()
        self.addAsyncCleanup(self.fixture_server.close)

        return create_app(download_dir=self.download_dir, ui_dir=self.ui_dir)

    async def test_verify_checksum_and_config_and_duplicate_endpoints(self):
        # Content-Type enforcement on new POST endpoints
        r_ct = await self.client.post("/api/system/config", data="x=1")
        self.assertEqual(r_ct.status, 415)
        r_ct_v = await self.client.post("/api/downloads/abc/verify", data="x=1")
        self.assertEqual(r_ct_v.status, 415)
        r_ct_r = await self.client.post("/api/downloads/abc/refresh-link", data="x=1")
        self.assertEqual(r_ct_r.status, 415)

        # Update max_concurrent via REST
        r_cfg = await self.client.post("/api/system/config", json={"max_concurrent": 1})
        self.assertEqual(r_cfg.status, 200)
        self.assertEqual((await r_cfg.json())["max_concurrent"], 1)

        fast_url = str(self.fixture_server.make_url("/fast.bin"))
        r_add = await self.client.post(
            "/api/downloads",
            json={
                "url": fast_url,
                "filename": "archive.tar.gz",
                "threads": 2,
                "auto_categorize": True,
                "headers": {"Cookie": "sid=TOPSECRET123"},
            },
        )
        self.assertEqual(r_add.status, 200)
        added = (await r_add.json())["task"]
        task_id = added["id"]
        self.assertTrue(added["output_dir"].endswith("Comprimidos"))

        # Wait for completion
        manager = self.app[MANAGER_KEY]
        for _ in range(50):
            if manager.tasks[task_id].status == "completed":
                break
            await asyncio.sleep(0.05)
        self.assertEqual(manager.tasks[task_id].status, "completed")

        # Duplicate check: reject_duplicates=True returns 409; otherwise returns duplicate_of
        r_dup409 = await self.client.post(
            "/api/downloads",
            json={"url": fast_url, "reject_duplicates": True},
        )
        self.assertEqual(r_dup409.status, 409)

        # Queue persistence must never leak Cookie/Referer/User-Agent
        state_file = manager.state_file
        self.assertTrue(os.path.isfile(state_file))
        with open(state_file, "r", encoding="utf-8") as fh:
            raw_queue = fh.read()
        self.assertNotIn("TOPSECRET123", raw_queue)
        self.assertNotIn("Cookie", raw_queue)

        # Verify checksum (SHA-256 match, mismatch, MD5 match, invalid)
        r_ok = await self.client.post(
            f"/api/downloads/{task_id}/verify",
            json={"expected": self.file_sha256.upper()},
        )
        self.assertEqual(r_ok.status, 200)
        d_ok = await r_ok.json()
        self.assertTrue(d_ok["matches"])
        self.assertEqual(d_ok["algorithm"], "sha256")
        self.assertEqual(d_ok["actual"], self.file_sha256)

        r_bad = await self.client.post(
            f"/api/downloads/{task_id}/verify",
            json={"expected": "0" * 64},
        )
        self.assertEqual(r_bad.status, 200)
        self.assertFalse((await r_bad.json())["matches"])

        r_md5 = await self.client.post(
            f"/api/downloads/{task_id}/verify",
            json={"expected": self.file_md5},
        )
        self.assertEqual(r_md5.status, 200)
        d_md5 = await r_md5.json()
        self.assertTrue(d_md5["matches"])
        self.assertEqual(d_md5["algorithm"], "md5")

        r_invalid = await self.client.post(
            f"/api/downloads/{task_id}/verify",
            json={"expected": "not-a-hash"},
        )
        self.assertEqual(r_invalid.status, 400)

        # Reconstruct QueueManager from persisted state
        reloaded = QueueManager(download_dir=self.download_dir)
        self.assertIn(task_id, reloaded.tasks)
        self.assertEqual(reloaded.tasks[task_id].sha256, self.file_sha256)
        self.assertEqual(reloaded.max_concurrent, 1)

        # Queueing & draining with max_concurrent=1
        slow_url = str(self.fixture_server.make_url("/slow.bin"))
        t1 = await manager.add_download(slow_url, filename="first.bin", threads=1)
        t2 = await manager.add_download(fast_url, filename="second.bin", threads=1)
        await asyncio.sleep(0.05)
        self.assertEqual(t2.status, "queued")

        # Increasing concurrency starts queued task immediately
        await manager.set_max_concurrent(2)
        for _ in range(50):
            if manager.tasks[t2.task_id].status == "completed":
                break
            await asyncio.sleep(0.05)
        self.assertEqual(manager.tasks[t2.task_id].status, "completed")
        self.release_slow.set()
        for _ in range(50):
            if manager.tasks[t1.task_id].status == "completed":
                break
            await asyncio.sleep(0.05)

        # Manual refresh-link on paused/error task resumes cleanly
        t_paused = await manager.add_download(slow_url, filename="paused.bin", threads=1)
        await manager.pause_download(t_paused.task_id)
        r_ref = await self.client.post(
            f"/api/downloads/{t_paused.task_id}/refresh-link",
            json={"url": fast_url},
        )
        self.assertEqual(r_ref.status, 200)
        for _ in range(50):
            if manager.tasks[t_paused.task_id].status == "completed":
                break
            await asyncio.sleep(0.05)
        self.assertEqual(manager.tasks[t_paused.task_id].status, "completed")

    async def test_duplicate_skips_deleted_completed_file(self):
        manager = QueueManager(download_dir=self.download_dir, persist_queue=False)
        fast_url = str(self.fixture_server.make_url("/fast.bin"))
        task = await manager.add_download(fast_url, filename="gone.bin", threads=1)
        for _ in range(50):
            if task.status == "completed":
                break
            await asyncio.sleep(0.05)
        self.assertEqual(task.status, "completed")
        self.assertIsNotNone(manager.find_duplicate(url=fast_url))
        os.remove(task.output_path)
        self.assertIsNone(manager.find_duplicate(url=fast_url))


class TestUiV14Features(unittest.TestCase):
    def test_ui_queued_concurrency_verify_and_refresh_link_without_innerhtml(self):
        node_bin = shutil.which("node")
        self.assertIsNotNone(node_bin)
        _, dom_tree, _ = _parse_index_html()

        test_js = r"""
        const queuedTask = {
          id: "q1",
          url: "https://example.com/q.bin",
          filename: "q.bin",
          status: "queued",
          progress: 0,
          speed_bps: 0,
          bytes_downloaded: 0,
          total_size: 1000,
          connections: 0,
          segments: [],
        };
        const doneTask = {
          id: "c1",
          url: "https://example.com/c.bin",
          filename: "c.bin",
          status: "completed",
          progress: 100,
          speed_bps: 0,
          bytes_downloaded: 1000,
          total_size: 1000,
          connections: 1,
          sha256: null,
          segments: [],
        };
        const errTask = {
          id: "e1",
          url: "https://example.com/old.bin",
          filename: "e.bin",
          status: "error",
          error_message: "Error HTTP permanente 403",
          progress: 50,
          speed_bps: 0,
          bytes_downloaded: 500,
          total_size: 1000,
          connections: 1,
          segments: [],
        };

        sendWs({
          type: "init",
          downloads: [queuedTask, doneTask, errTask],
          download_dir: "/tmp/dl",
          max_concurrent: 5,
        });

        const maxSelect = mockDocument.getElementById("select-max-concurrent");
        if (maxSelect.value !== "5") {
          throw new Error("Expected max_concurrent select to sync to 5, got " + maxSelect.value);
        }

        // Change max_concurrent -> POST /api/system/config
        maxSelect.value = "2";
        maxSelect.dispatchEvent({ type: "change" });
        await flushMicrotasks();

        // Trigger checksum verification on completed row
        const listEl = mockDocument.getElementById("downloads-list");
        const findByAction = (root, action) => {
          if (!root) return null;
          if (root.attributes && root.attributes["data-action"] === action) return root;
          for (const child of root.children || []) {
            const hit = findByAction(child, action);
            if (hit) return hit;
          }
          return null;
        };
        const findByClass = (root, cls) => {
          if (!root) return null;
          if (root.classList && root.classList.contains(cls)) return root;
          for (const child of root.children || []) {
            const hit = findByClass(child, cls);
            if (hit) return hit;
          }
          return null;
        };

        const doneCard = listEl.children.find((c) => c.dataset && c.dataset.taskId === "c1");
        const verifyBtn = findByAction(doneCard, "verify-checksum");
        const verifyInput = findByClass(doneCard, "row-checksum-input");
        verifyInput.value = "a".repeat(64);
        verifyBtn.dispatchEvent({ type: "click" });
        await flushMicrotasks();

        const errCard = listEl.children.find((c) => c.dataset && c.dataset.taskId === "e1");
        const toggleRefBtn = findByAction(errCard, "toggle-refresh-link");
        toggleRefBtn.dispatchEvent({ type: "click" });
        const refInput = findByClass(errCard, "row-refresh-input");
        refInput.value = "https://example.com/fresh.bin";
        const refSubmit = findByAction(errCard, "submit-refresh-link");
        refSubmit.dispatchEvent({ type: "click" });
        await flushMicrotasks();

        const queuedCard = listEl.children.find((c) => c.dataset && c.dataset.taskId === "q1");
        const qText = (function collectText(n) {
          return (n.textContent || "") + " " + (n.children || []).map(collectText).join(" ");
        })(queuedCard);

        console.log(JSON.stringify({
          innerHtmlWrites: innerHtmlWrites.length,
          queuedHasEnCola: qText.includes("En cola"),
          fetchUrls: fetchCalls.map((f) => f.url),
        }));
        """

        full_script = (
            _NODE_HARNESS_PRELUDE
            + """
globalThis.fetch = async (url, options) => {
  fetchCalls.push({ url, options });
  if (url === "/api/system/config") {
    return { ok: true, json: async () => ({ success: true, max_concurrent: 2 }) };
  }
  if (url.endsWith("/verify")) {
    return { ok: true, json: async () => ({ success: true, algorithm: "sha256", actual: "a".repeat(64), expected: "a".repeat(64), matches: true }) };
  }
  if (url.endsWith("/refresh-link")) {
    return { ok: true, json: async () => ({ success: true, task: { id: "e1", status: "downloading" } }) };
  }
  return { ok: true, json: async () => ({ success: true }) };
};
"""
            + "\n(async () => {\n"
            + test_js
            + "\n})().catch((err) => { console.error(err && err.stack ? err.stack : String(err)); process.exit(1); });\n"
        )
        proc = subprocess.run(
            [node_bin, "-e", full_script],
            input=json.dumps({"appJsPath": APP_JS_PATH, "domTree": dom_tree}),
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=15,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, msg=proc.stderr or proc.stdout)
        result = json.loads(proc.stdout.strip().splitlines()[-1])
        self.assertEqual(result["innerHtmlWrites"], 0)
        self.assertTrue(result["queuedHasEnCola"])
        self.assertIn("/api/system/config", result["fetchUrls"])
        self.assertIn("/api/downloads/c1/verify", result["fetchUrls"])
        self.assertIn("/api/downloads/e1/refresh-link", result["fetchUrls"])


if __name__ == "__main__":
    unittest.main()
