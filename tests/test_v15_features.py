import asyncio
import hashlib
import json
import os
import shutil
import subprocess
import tempfile
import unittest
from aiohttp import web
from aiohttp.test_utils import AioHTTPTestCase, TestServer

from core.engine import DownloadTask
from server.app import MANAGER_KEY, create_app
from tests.test_ui_security import APP_JS_PATH, _NODE_HARNESS_PRELUDE, _parse_index_html


def _parse_range_header(range_header: str, total: int):
    unit, _, spec = range_header.partition("=")
    assert unit.strip().lower() == "bytes"
    start_s, _, end_s = spec.partition("-")
    start = int(start_s)
    end = int(end_s) if end_s else total - 1
    return start, min(end, total - 1)


class TestRemoteAutoCategorization(unittest.IsolatedAsyncioTestCase):
    async def test_auto_categorizes_from_remote_content_disposition(self):
        payload = b"MP4-VIDEO-DATA-" * 4096
        expected_sha = hashlib.sha256(payload).hexdigest()

        async def video_handler(request):
            headers = {
                "Content-Disposition": 'attachment; filename="concert-4k.mp4"',
                "Accept-Ranges": "bytes",
                "ETag": '"vid-15"',
            }
            if request.method == "HEAD":
                headers["Content-Length"] = str(len(payload))
                return web.Response(headers=headers)
            if "Range" in request.headers:
                start, end = _parse_range_header(request.headers["Range"], len(payload))
                headers["Content-Range"] = f"bytes {start}-{end}/{len(payload)}"
                return web.Response(status=206, body=payload[start:end + 1], headers=headers)
            headers["Content-Length"] = str(len(payload))
            return web.Response(body=payload, headers=headers)

        async def unknown_handler(request):
            headers = {
                "Content-Disposition": 'attachment; filename="blob.customext"',
                "Accept-Ranges": "bytes",
            }
            if request.method == "HEAD":
                headers["Content-Length"] = str(len(payload))
                return web.Response(headers=headers)
            if "Range" in request.headers:
                start, end = _parse_range_header(request.headers["Range"], len(payload))
                headers["Content-Range"] = f"bytes {start}-{end}/{len(payload)}"
                return web.Response(status=206, body=payload[start:end + 1], headers=headers)
            headers["Content-Length"] = str(len(payload))
            return web.Response(body=payload, headers=headers)

        app = web.Application()
        app.router.add_route("*", "/get-video", video_handler)
        app.router.add_route("*", "/get-unknown", unknown_handler)
        server = TestServer(app)
        await server.start_server()
        try:
            with tempfile.TemporaryDirectory() as tmp:
                task = DownloadTask(
                    task_id="cat1",
                    url=str(server.make_url("/get-video")),
                    output_dir=tmp,
                    custom_filename=None,
                    connections=2,
                    auto_categorize=True,
                    mark_origin=False,
                )
                await task.start()

                self.assertEqual(task.status, "completed")
                self.assertEqual(task.filename, "concert-4k.mp4")
                self.assertEqual(task.category, "Videos")
                self.assertEqual(
                    os.path.realpath(task.output_dir),
                    os.path.realpath(os.path.join(tmp, "Videos")),
                )
                self.assertTrue(os.path.isfile(os.path.join(tmp, "Videos", "concert-4k.mp4")))
                with open(task.output_path, "rb") as fh:
                    self.assertEqual(hashlib.sha256(fh.read()).hexdigest(), expected_sha)
                task_dict = task.to_dict()
                self.assertEqual(task_dict["category"], "Videos")
                self.assertTrue(task_dict["auto_categorize"])

                task_unknown = DownloadTask(
                    task_id="cat2",
                    url=str(server.make_url("/get-unknown")),
                    output_dir=tmp,
                    custom_filename=None,
                    connections=1,
                    auto_categorize=True,
                    mark_origin=False,
                )
                await task_unknown.start()
                self.assertEqual(task_unknown.status, "completed")
                self.assertIsNone(task_unknown.category)
                self.assertEqual(
                    os.path.realpath(task_unknown.output_dir),
                    os.path.realpath(tmp),
                )
                self.assertTrue(os.path.isfile(os.path.join(tmp, "blob.customext")))
        finally:
            await server.close()


class TestBatchAndGlobalQueueApi(AioHTTPTestCase):
    async def get_application(self):
        self.tmp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp_dir.cleanup)
        self.download_dir = os.path.join(self.tmp_dir.name, "downloads")
        self.ui_dir = os.path.join(self.tmp_dir.name, "ui")
        os.makedirs(self.download_dir, exist_ok=True)
        os.makedirs(self.ui_dir, exist_ok=True)
        with open(os.path.join(self.ui_dir, "index.html"), "w", encoding="utf-8") as fh:
            fh.write("<!doctype html><html><body>ok</body></html>")

        self.file_bytes = b"AETHER-V15-" * 2048
        self.release_slow = asyncio.Event()

        async def slow_handler(request):
            name = request.match_info.get("name", "item.bin")
            headers = {
                "Content-Disposition": f'attachment; filename="{name}"',
                "Accept-Ranges": "bytes",
            }
            if request.method == "HEAD":
                headers["Content-Length"] = str(len(self.file_bytes))
                return web.Response(headers=headers)
            await self.release_slow.wait()
            start, end = _parse_range_header(request.headers["Range"], len(self.file_bytes))
            headers["Content-Range"] = f"bytes {start}-{end}/{len(self.file_bytes)}"
            return web.Response(status=206, body=self.file_bytes[start:end + 1], headers=headers)

        fixture_app = web.Application()
        fixture_app.router.add_route("*", "/files/{name}", slow_handler)
        self.fixture_server = TestServer(fixture_app)
        await self.fixture_server.start_server()
        self.addAsyncCleanup(self.fixture_server.close)

        return create_app(download_dir=self.download_dir, ui_dir=self.ui_dir)

    async def test_batch_move_pause_all_and_resume_all(self):
        # Content-Type enforcement
        r_ct_batch = await self.client.post("/api/downloads/batch", data="urls=http://a")
        self.assertEqual(r_ct_batch.status, 415)
        r_ct_move = await self.client.post("/api/downloads/abc/move", data="direction=up")
        self.assertEqual(r_ct_move.status, 415)

        # Batch validation errors
        r_empty = await self.client.post("/api/downloads/batch", json={"urls": []})
        self.assertEqual(r_empty.status, 400)

        r_over = await self.client.post(
            "/api/downloads/batch",
            json={"urls": [f"https://example.com/{i}.bin" for i in range(101)]},
        )
        self.assertEqual(r_over.status, 400)

        r_invalid = await self.client.post(
            "/api/downloads/batch",
            json={"urls": ["ftp://bad.example/file.zip", "not-a-url"]},
        )
        self.assertEqual(r_invalid.status, 400)
        self.assertEqual(len((await r_invalid.json())["skipped"]), 2)

        # Restrict concurrency to 1 so 3 tasks enter queued state
        r_cfg = await self.client.post("/api/system/config", json={"max_concurrent": 1})
        self.assertEqual(r_cfg.status, 200)

        u1 = str(self.fixture_server.make_url("/files/alpha.iso"))
        u2 = str(self.fixture_server.make_url("/files/beta.zip"))
        u3 = str(self.fixture_server.make_url("/files/gamma.mp4"))
        u4 = str(self.fixture_server.make_url("/files/delta.pdf"))

        # Connect WebSocket to verify queue_reordered broadcast
        ws = await self.client.ws_connect("/ws")
        init_msg = await ws.receive_json()
        self.assertEqual(init_msg["type"], "init")

        r_batch = await self.client.post(
            "/api/downloads/batch",
            json={
                "urls": [u1, "ftp://skip.me/x", u2, u2, u3, u4],
                "threads": 2,
                "auto_categorize": True,
                "headers": {"Cookie": "session=BATCH_SECRET_999"},
            },
        )
        self.assertEqual(r_batch.status, 200)
        batch_data = await r_batch.json()
        self.assertTrue(batch_data["success"])
        self.assertEqual(len(batch_data["added"]), 4)
        self.assertEqual(len(batch_data["skipped"]), 2)
        self.assertTrue(all(t["auto_categorize"] is True for t in batch_data["added"]))

        active_id = batch_data["added"][0]["id"]
        q1_id = batch_data["added"][1]["id"]
        q2_id = batch_data["added"][2]["id"]
        q3_id = batch_data["added"][3]["id"]
        self.assertEqual(batch_data["added"][1]["status"], "queued")
        self.assertEqual(batch_data["added"][1]["queue_position"], 1)
        self.assertEqual(batch_data["added"][2]["queue_position"], 2)
        self.assertEqual(batch_data["added"][3]["queue_position"], 3)

        # Privacy check: Cookie must never leak into .aether-queue.json
        manager = self.app[MANAGER_KEY]
        with open(manager.state_file, "r", encoding="utf-8") as fh:
            raw_queue = fh.read()
        self.assertNotIn("BATCH_SECRET_999", raw_queue)
        self.assertNotIn("Cookie", raw_queue)

        # Move errors: 404, 400 (non-queued), 400 (bad direction)
        self.assertEqual(
            (await self.client.post("/api/downloads/doesnotexist/move", json={"direction": "up"})).status,
            404,
        )
        self.assertEqual(
            (await self.client.post(f"/api/downloads/{active_id}/move", json={"direction": "up"})).status,
            400,
        )
        self.assertEqual(
            (await self.client.post(f"/api/downloads/{q1_id}/move", json={"direction": "left"})).status,
            400,
        )

        # Move q3 up -> order becomes [q1, q3, q2]
        r_up = await self.client.post(f"/api/downloads/{q3_id}/move", json={"direction": "up"})
        self.assertEqual(r_up.status, 200)
        self.assertEqual((await r_up.json())["task"]["queue_position"], 2)

        # Move q2 to top -> order becomes [q2, q1, q3]
        r_top = await self.client.post(f"/api/downloads/{q2_id}/move", json={"direction": "top"})
        self.assertEqual(r_top.status, 200)
        self.assertEqual((await r_top.json())["task"]["queue_position"], 1)

        # Move q2 down -> order becomes [q1, q2, q3]
        r_down = await self.client.post(f"/api/downloads/{q2_id}/move", json={"direction": "down"})
        self.assertEqual(r_down.status, 200)
        self.assertEqual((await r_down.json())["task"]["queue_position"], 2)

        # Check WS received queue_reordered
        reordered_seen = False
        for _ in range(25):
            msg = await asyncio.wait_for(ws.receive_json(), timeout=2.0)
            if msg.get("type") == "queue_reordered":
                reordered_seen = True
                break
        self.assertTrue(reordered_seen)
        await ws.close()

        # Verify GET /api/downloads reflects queued order
        all_downloads = (await (await self.client.get("/api/downloads")).json())["downloads"]
        queued_ids = [d["id"] for d in all_downloads if d["status"] == "queued"]
        self.assertEqual(queued_ids, [q1_id, q2_id, q3_id])

        # Pause all -> pauses active + all 3 queued without starting queued tasks
        r_pause_all = await self.client.post("/api/downloads/pause-all")
        self.assertEqual(r_pause_all.status, 200)
        self.assertEqual((await r_pause_all.json())["count"], 4)
        self.assertTrue(all(t.status == "paused" for t in manager.tasks.values()))

        # Resume all -> resumes 1 active and queues 3 (respecting max_concurrent=1)
        r_resume_all = await self.client.post("/api/downloads/resume-all")
        self.assertEqual(r_resume_all.status, 200)
        self.assertEqual((await r_resume_all.json())["count"], 4)
        await asyncio.sleep(0.05)
        queued_after = [t for t in manager.tasks.values() if t.status == "queued"]
        active_after = [t for t in manager.tasks.values() if t.status in ("initializing", "downloading")]
        self.assertEqual(len(active_after), 1)
        self.assertEqual(len(queued_after), 3)

        # Cleanup cleanly
        await self.client.post("/api/downloads/pause-all")
        self.release_slow.set()


class TestV15UiControls(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.node_bin = shutil.which("node")
        _, cls.dom_tree, _ = _parse_index_html()

    def _run_node(self, test_js: str):
        self.assertIsNotNone(self.node_bin, "node binary must be available in PATH")
        full_script = (
            _NODE_HARNESS_PRELUDE
            + "\n(async () => {\n"
            + test_js
            + "\n})().catch((err) => { console.error(err && err.stack ? err.stack : String(err)); process.exit(1); });\n"
        )
        proc = subprocess.run(
            [self.node_bin, "-e", full_script],
            input=json.dumps({"appJsPath": APP_JS_PATH, "domTree": self.dom_tree}),
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=15,
            check=False,
        )
        self.assertEqual(
            proc.returncode,
            0,
            msg=f"Node harness failed:\nSTDOUT: {proc.stdout}\nSTDERR: {proc.stderr}",
        )
        return json.loads(proc.stdout)

    def test_v15_icons_search_bulk_reorder_open_folder_and_batch_modal(self):
        test_js = r"""
const assert = require("node:assert/strict");

fetchHandler = async (url, opts) => {
  if (url === "/api/downloads/pause-all") return { ok: true, json: async () => ({ success: true, count: 2 }) };
  if (url === "/api/downloads/resume-all") return { ok: true, json: async () => ({ success: true, count: 1 }) };
  if (url.endsWith("/move")) return { ok: true, json: async () => ({ success: true, task: { id: "q-2", status: "queued", queue_position: 1 } }) };
  if (url === "/api/system/open-folder") return { ok: true, json: async () => ({ success: true }) };
  if (url === "/api/downloads/batch") return { ok: true, json: async () => ({ success: true, added: [{ id: "b1" }, { id: "b2" }], skipped: [] }) };
  return { ok: true, json: async () => ({ success: true }) };
};

const initialTasks = [
  { id: "dl-1", filename: "movie.mp4", url: "https://cdn.test/movie.mp4", status: "downloading", category: "Videos", progress: 42, speed_bps: 2048000, total_size: 10000, bytes_downloaded: 4200, connections: 8, segments: [] },
  { id: "q-1", filename: "backup.tar.gz", url: "https://cdn.test/backup.tar.gz", status: "queued", category: "Comprimidos", queue_position: 1, progress: 0, speed_bps: 0, total_size: 5000, bytes_downloaded: 0, connections: 4, segments: [] },
  { id: "q-2", filename: "ubuntu.iso", url: "https://cdn.test/ubuntu.iso", status: "queued", category: "Programas", queue_position: 2, progress: 0, speed_bps: 0, total_size: 9000, bytes_downloaded: 0, connections: 4, segments: [] },
  { id: "done-1", filename: "report.pdf", url: "https://cdn.test/report.pdf", status: "completed", category: "Documentos", output_dir: "/tmp/dl/Documentos", progress: 100, speed_bps: 0, total_size: 1000, bytes_downloaded: 1000, connections: 1, segments: [] },
  { id: "p-1", filename: "song.flac", url: "https://cdn.test/song.flac", status: "paused", category: "Audio", progress: 15, speed_bps: 0, total_size: 2000, bytes_downloaded: 300, connections: 2, segments: [] },
];

sendWs({ type: "init", downloads: initialTasks, download_dir: "/tmp/dl", max_concurrent: 3 });

const list = mockDocument.getElementById("downloads-list");
const cards = Object.fromEntries(list.children.map((c) => [c.dataset.taskId, c]));

// 1. File-type category icons, active highlight & status-tinted progress bars
assert.ok(cards["dl-1"].classList.contains("is-active"));
assert.ok(cards["dl-1"].querySelector(".item-file-icon").classList.contains("cat-video"));
assert.ok(cards["dl-1"].querySelector(".item-progress-fill").classList.contains("fill-downloading"));
assert.ok(cards["q-1"].querySelector(".item-file-icon").classList.contains("cat-archive"));
assert.ok(cards["q-2"].querySelector(".item-file-icon").classList.contains("cat-program"));
assert.ok(cards["done-1"].querySelector(".item-file-icon").classList.contains("cat-document"));
assert.ok(cards["done-1"].querySelector(".item-progress-fill").classList.contains("fill-completed"));
assert.ok(cards["p-1"].querySelector(".item-file-icon").classList.contains("cat-audio"));

// 2. Queued reorder buttons & queue position text
assert.equal(cards["q-2"].querySelector(".row-queue-order").hidden, false);
assert.equal(cards["dl-1"].querySelector(".row-queue-order").hidden, true);
assert.match(cards["q-2"].querySelector(".item-meta").children[3].textContent, /En cola #2/);
cards["q-2"].querySelector('[data-action="move-up"]').click();
await flushMicrotasks();
const moveCall = fetchCalls.find((c) => c.url === "/api/downloads/q-2/move");
assert.ok(moveCall);
assert.equal(JSON.parse(moveCall.body).direction, "up");

// WS queue_reordered updates DOM order
sendWs({ type: "queue_reordered", downloads: [initialTasks[0], { ...initialTasks[2], queue_position: 1 }, { ...initialTasks[1], queue_position: 2 }, initialTasks[3], initialTasks[4]] });
assert.deepEqual(list.children.map((c) => c.dataset.taskId), ["dl-1", "q-2", "q-1", "done-1", "p-1"]);

// 3. Completed 1-click open folder button
assert.equal(cards["done-1"].querySelector('[data-action="open-item-folder"]').hidden, false);
assert.equal(cards["dl-1"].querySelector('[data-action="open-item-folder"]').hidden, true);
cards["done-1"].querySelector('[data-action="open-item-folder"]').click();
await flushMicrotasks();
const openCall = fetchCalls.find((c) => c.url === "/api/system/open-folder");
assert.ok(openCall);
assert.equal(JSON.parse(openCall.body).dir, "/tmp/dl/Documentos");

// 4. Search input + '/' hotkey + Escape clear
const searchInput = mockDocument.getElementById("input-queue-search");
const emptyNotice = mockDocument.getElementById("queue-filter-empty");
mockDocument.activeElement = mockDocument.getElementById("btn-open-modal");
let slashPrevented = false;
mockDocument.dispatchEvent("keydown", { key: "/", preventDefault: () => { slashPrevented = true; } });
assert.equal(slashPrevented, true);
assert.equal(mockDocument.activeElement, searchInput);

searchInput.value = "ubuntu";
searchInput.dispatchEvent("input");
assert.deepEqual(list.children.filter((c) => !c.hidden).map((c) => c.dataset.taskId), ["q-2"]);
assert.equal(emptyNotice.hidden, true);

searchInput.value = "no-existe-xyz";
searchInput.dispatchEvent("input");
assert.equal(list.children.filter((c) => !c.hidden).length, 0);
assert.equal(emptyNotice.hidden, false);

mockDocument.dispatchEvent("keydown", { key: "Escape", preventDefault: () => {} });
assert.equal(searchInput.value, "");
assert.equal(list.children.filter((c) => !c.hidden).length, 5);

// 5. Global Pause All / Resume All
const btnPauseAll = mockDocument.getElementById("btn-pause-all");
const btnResumeAll = mockDocument.getElementById("btn-resume-all");
assert.equal(btnPauseAll.disabled, false);
assert.equal(btnResumeAll.disabled, false);
btnPauseAll.click();
await flushMicrotasks();
btnResumeAll.click();
await flushMicrotasks();
assert.ok(fetchCalls.some((c) => c.method === "POST" && c.url === "/api/downloads/pause-all"));
assert.ok(fetchCalls.some((c) => c.method === "POST" && c.url === "/api/downloads/resume-all"));

// 6. Multi-line Ctrl+V auto-opens Batch mode + auto_categorize persists + submits /api/downloads/batch
const modal = mockDocument.getElementById("modal-new-download");
const tabBatch = mockDocument.getElementById("tab-mode-batch");
const panelSingle = mockDocument.getElementById("panel-single-url");
const panelBatch = mockDocument.getElementById("panel-batch-urls");
const batchArea = mockDocument.getElementById("input-batch-urls");
const batchCount = mockDocument.getElementById("batch-url-count");
const autoCat = mockDocument.getElementById("checkbox-auto-categorize");
const form = mockDocument.getElementById("form-new-download");

mockDocument.activeElement = mockDocument.getElementById("btn-open-modal");
let batchPasteHandled = false;
mockDocument.dispatchEvent("paste", {
  clipboardData: { getData: () => "https://cdn.test/a.zip\nhttps://cdn.test/b.mp4\n" },
  preventDefault: () => { batchPasteHandled = true; },
});
assert.equal(batchPasteHandled, true);
assert.equal(modal.classList.contains("open"), true);
assert.equal(tabBatch.getAttribute("aria-selected"), "true");
assert.equal(panelSingle.hidden, true);
assert.equal(panelBatch.hidden, false);
assert.match(batchCount.textContent, /2 URLs válidas/);

autoCat.checked = true;
autoCat.dispatchEvent("change");
assert.equal(sandbox.localStorage.getItem("aether-auto-categorize"), "true");

form.dispatchEvent("submit", { preventDefault: () => {} });
await flushMicrotasks();
const batchCall = fetchCalls.find((c) => c.url === "/api/downloads/batch");
assert.ok(batchCall);
const batchBody = JSON.parse(batchCall.body);
assert.deepEqual(batchBody.urls, ["https://cdn.test/a.zip", "https://cdn.test/b.mp4"]);
assert.equal(batchBody.auto_categorize, true);
assert.equal(modal.classList.contains("open"), false);

assert.equal(innerHtmlWrites.length, 0);
assert.deepEqual(consoleErrors, []);
process.stdout.write(JSON.stringify({ ok: true }));
"""
        data = self._run_node(test_js)
        self.assertTrue(data["ok"])


if __name__ == "__main__":
    unittest.main()
