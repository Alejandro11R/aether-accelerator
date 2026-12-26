import asyncio
import json
import os
import shutil
import subprocess
import tempfile
import time
import unittest
from datetime import datetime
from aiohttp import web
from aiohttp.test_utils import AioHTTPTestCase, TestServer

from core.manager import QueueManager
from core.scheduler import ScheduleConfig, validate_hhmm
from server.app import MANAGER_KEY, create_app
from tests.test_ui_security import APP_JS_PATH, _NODE_HARNESS_PRELUDE, _parse_index_html


def _parse_range_header(range_header: str, total: int):
    unit, _, spec = range_header.partition("=")
    assert unit.strip().lower() == "bytes"
    start_s, _, end_s = spec.partition("-")
    start = int(start_s)
    end = int(end_s) if end_s else total - 1
    return start, min(end, total - 1)


class TestScheduleConfig(unittest.TestCase):
    def test_daytime_and_overnight_windows(self):
        day = ScheduleConfig(enabled=True, start_time="09:00", stop_time="17:00")
        self.assertFalse(day.is_active_at(datetime(2026, 1, 1, 8, 59)))
        self.assertTrue(day.is_active_at(datetime(2026, 1, 1, 9, 0)))
        self.assertTrue(day.is_active_at(datetime(2026, 1, 1, 16, 59)))
        self.assertFalse(day.is_active_at(datetime(2026, 1, 1, 17, 0)))

        night = ScheduleConfig(enabled=True, start_time="23:00", stop_time="07:00")
        self.assertFalse(night.is_active_at(datetime(2026, 1, 1, 22, 59)))
        self.assertTrue(night.is_active_at(datetime(2026, 1, 1, 23, 0)))
        self.assertTrue(night.is_active_at(datetime(2026, 1, 2, 2, 30)))
        self.assertTrue(night.is_active_at(datetime(2026, 1, 2, 6, 59)))
        self.assertFalse(night.is_active_at(datetime(2026, 1, 2, 7, 0)))

        always = ScheduleConfig(enabled=True, start_time="00:00", stop_time="00:00")
        self.assertTrue(always.is_active_at(datetime(2026, 1, 1, 12, 0)))

    def test_validate_hhmm_and_corrupt_dict_fallback(self):
        self.assertEqual(validate_hhmm(" 07:30 "), "07:30")
        for bad in ("24:00", "25:10", "9:00", "12:60", "abc", "", 123, None):
            with self.assertRaises(ValueError):
                validate_hhmm(bad)

        recovered = ScheduleConfig.from_dict({"enabled": True, "start_time": "99:99", "stop_time": "bad"})
        self.assertTrue(recovered.enabled)
        self.assertEqual(recovered.start_time, "23:00")
        self.assertEqual(recovered.stop_time, "07:00")


class TestGlobalLimitSchedulerAndStatsApi(AioHTTPTestCase):
    async def get_application(self):
        self.tmp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp_dir.cleanup)
        self.download_dir = os.path.join(self.tmp_dir.name, "downloads")
        self.ui_dir = os.path.join(self.tmp_dir.name, "ui")
        os.makedirs(self.download_dir, exist_ok=True)
        os.makedirs(self.ui_dir, exist_ok=True)
        with open(os.path.join(self.ui_dir, "index.html"), "w", encoding="utf-8") as fh:
            fh.write("<!doctype html><html><body>ok</body></html>")

        self.payload = b"AETHER-V16-" * 18000  # ~198 KB
        self.release_gate = asyncio.Event()

        async def gated_handler(request):
            headers = {
                "Accept-Ranges": "bytes",
                "ETag": '"v16-gated"',
            }
            if request.method == "HEAD":
                headers["Content-Length"] = str(len(self.payload))
                return web.Response(headers=headers)
            await self.release_gate.wait()
            start, end = _parse_range_header(request.headers["Range"], len(self.payload))
            headers["Content-Range"] = f"bytes {start}-{end}/{len(self.payload)}"
            return web.Response(status=206, body=self.payload[start:end + 1], headers=headers)

        fixture_app = web.Application()
        fixture_app.router.add_route("*", "/file.bin", gated_handler)
        self.fixture_server = TestServer(fixture_app)
        await self.fixture_server.start_server()
        self.addAsyncCleanup(self.fixture_server.close)

        return create_app(download_dir=self.download_dir, ui_dir=self.ui_dir)

    async def test_global_speed_limit_scheduler_and_persistent_stats(self):
        manager = self.app[MANAGER_KEY]
        fake_now = [datetime(2026, 1, 1, 22, 30)]
        manager._clock = lambda: fake_now[0]

        # Content-Type enforcement
        r_ct = await self.client.post("/api/system/schedule", data="enabled=true")
        self.assertEqual(r_ct.status, 415)

        # Validation errors
        self.assertEqual(
            (await self.client.post("/api/system/schedule", json={"enabled": "yes"})).status,
            400,
        )
        self.assertEqual(
            (await self.client.post(
                "/api/system/schedule",
                json={"enabled": True, "start_time": "25:00", "stop_time": "07:00"},
            )).status,
            400,
        )
        self.assertEqual(
            (await self.client.post("/api/system/config", json={"global_speed_limit_bps": -1})).status,
            400,
        )

        # Configure global speed limit (~260 KB/s so ~198 KB completes quickly but measurably throttled)
        r_cfg = await self.client.post("/api/system/config", json={"global_speed_limit_bps": 400_000})
        self.assertEqual(r_cfg.status, 200)
        cfg_data = await r_cfg.json()
        self.assertEqual(cfg_data["global_speed_limit_bps"], 400_000)
        self.assertEqual(manager.global_rate_limiter.rate_bps, 400_000)

        # Add download while gated
        file_url = str(self.fixture_server.make_url("/file.bin"))
        r_add = await self.client.post(
            "/api/downloads",
            json={"url": file_url, "filename": "scheduled.bin", "threads": 2},
        )
        self.assertEqual(r_add.status, 200)
        task_id = (await r_add.json())["task"]["id"]
        await asyncio.sleep(0.05)

        # Enable overnight schedule 23:00 -> 07:00 while clock is 22:30 -> pauses active task
        r_sched = await self.client.post(
            "/api/system/schedule",
            json={"enabled": True, "start_time": "23:00", "stop_time": "07:00"},
        )
        self.assertEqual(r_sched.status, 200)
        sched_data = (await r_sched.json())["schedule"]
        self.assertTrue(sched_data["enabled"])
        self.assertFalse(sched_data["in_window"])
        self.assertEqual(manager.tasks[task_id].status, "paused")

        # Advance clock into active window (23:05) and release fixture server gate
        self.release_gate.set()
        fake_now[0] = datetime(2026, 1, 1, 23, 5)
        t0 = time.monotonic()
        action = await manager.evaluate_schedule_once()
        self.assertEqual(action, "resumed")

        for _ in range(100):
            if manager.tasks[task_id].status == "completed":
                break
            await asyncio.sleep(0.05)
        elapsed = time.monotonic() - t0
        self.assertEqual(manager.tasks[task_id].status, "completed")
        self.assertGreaterEqual(elapsed, 0.05)

        # Verify GET /api/system exposes global limit, schedule, and persistent stats
        sys_info = await (await self.client.get("/api/system")).json()
        self.assertEqual(sys_info["global_speed_limit_bps"], 400_000)
        self.assertTrue(sys_info["schedule"]["enabled"])
        self.assertTrue(sys_info["schedule"]["in_window"])
        self.assertEqual(sys_info["stats"]["completed_count"], 1)
        self.assertEqual(sys_info["stats"]["total_bytes_downloaded"], len(self.payload))

        # Disable schedule cleanly
        r_off = await self.client.post("/api/system/schedule", json={"enabled": False})
        self.assertEqual(r_off.status, 200)
        self.assertFalse((await r_off.json())["schedule"]["enabled"])

        # Re-enable before reload test to verify persistence of schedule + global limit + stats
        await self.client.post(
            "/api/system/schedule",
            json={"enabled": True, "start_time": "01:15", "stop_time": "06:45"},
        )
        reloaded = QueueManager(download_dir=self.download_dir)
        self.assertEqual(reloaded.global_speed_limit_bps, 400_000)
        self.assertEqual(reloaded.global_rate_limiter.rate_bps, 400_000)
        self.assertTrue(reloaded.schedule.enabled)
        self.assertEqual(reloaded.schedule.start_time, "01:15")
        self.assertEqual(reloaded.schedule.stop_time, "06:45")
        self.assertEqual(reloaded.stats_completed_count, 1)
        self.assertEqual(reloaded.stats_total_bytes, len(self.payload))


class TestV16UiControls(unittest.TestCase):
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

    def test_v16_global_limit_scheduler_modal_stats_and_notifications(self):
        test_js = r"""
const assert = require("node:assert/strict");

const sentNotifications = [];
class MockNotification {
  constructor(title, opts) {
    sentNotifications.push({ title, body: opts && opts.body });
  }
}
MockNotification.permission = "granted";
MockNotification.requestPermission = async () => "granted";
sandbox.Notification = MockNotification;

fetchHandler = async (url, opts) => {
  const body = opts && opts.body ? JSON.parse(opts.body) : {};
  if (url === "/api/system/config") {
    return {
      ok: true,
      json: async () => ({ success: true, max_concurrent: 3, global_speed_limit_bps: body.global_speed_limit_bps || 0 }),
    };
  }
  if (url === "/api/system/schedule") {
    return {
      ok: true,
      json: async () => ({
        success: true,
        schedule: { enabled: body.enabled, start_time: body.start_time, stop_time: body.stop_time, in_window: true },
      }),
    };
  }
  return { ok: true, json: async () => ({ success: true }) };
};

// 1. WS init syncs global limit, schedule button, and persistent stats without firing notifications
sendWs({
  type: "init",
  downloads: [
    { id: "old-done", filename: "old.zip", status: "completed", total_size: 1024, bytes_downloaded: 1024, progress: 100, segments: [] },
    { id: "live-1", filename: "ubuntu.iso", status: "downloading", total_size: 2097152, bytes_downloaded: 1048576, progress: 50, segments: [] },
  ],
  download_dir: "/tmp/dl",
  max_concurrent: 3,
  global_speed_limit_bps: 5242880,
  schedule: { enabled: true, start_time: "23:00", stop_time: "07:00", in_window: false },
  stats: { completed_count: 3, total_bytes_downloaded: 1572864 },
});

const globalLimitSelect = mockDocument.getElementById("select-global-limit");
const btnScheduler = mockDocument.getElementById("btn-open-scheduler");
const schedLabel = mockDocument.getElementById("scheduler-btn-label");
const statsText = mockDocument.getElementById("session-stats-text");
const btnNotify = mockDocument.getElementById("btn-toggle-notifications");

assert.equal(globalLimitSelect.value, "5242880");
assert.ok(btnScheduler.classList.contains("is-scheduled"));
assert.equal(schedLabel.textContent, "23:00–07:00");
assert.equal(statsText.textContent, "3 completadas · 1.5 MB");
assert.equal(sentNotifications.length, 0);

// 2. Changing global speed limit posts to /api/system/config
globalLimitSelect.value = "10485760";
globalLimitSelect.dispatchEvent("change");
await flushMicrotasks();
const cfgCall = fetchCalls.find((c) => c.url === "/api/system/config");
assert.ok(cfgCall);
assert.equal(JSON.parse(cfgCall.body).global_speed_limit_bps, 10485760);

// 3. Scheduler modal opens, submits /api/system/schedule, updates UI, and closes
const modalSched = mockDocument.getElementById("modal-scheduler");
const chkEnabled = mockDocument.getElementById("checkbox-scheduler-enabled");
const inpStart = mockDocument.getElementById("input-schedule-start");
const inpStop = mockDocument.getElementById("input-schedule-stop");
const formSched = mockDocument.getElementById("form-scheduler");

btnScheduler.click();
assert.equal(modalSched.classList.contains("open"), true);
assert.equal(chkEnabled.checked, true);
inpStart.value = "01:00";
inpStop.value = "06:00";
formSched.dispatchEvent("submit", { preventDefault: () => {} });
await flushMicrotasks();

const schedCall = fetchCalls.find((c) => c.url === "/api/system/schedule");
assert.ok(schedCall);
assert.deepEqual(JSON.parse(schedCall.body), { enabled: true, start_time: "01:00", stop_time: "06:00" });
assert.equal(modalSched.classList.contains("open"), false);
assert.equal(schedLabel.textContent, "01:00–06:00");

// Escape closes scheduler modal
btnScheduler.click();
assert.equal(modalSched.classList.contains("open"), true);
mockDocument.dispatchEvent("keydown", { key: "Escape", preventDefault: () => {} });
assert.equal(modalSched.classList.contains("open"), false);

// 4. Enable notifications and verify transition downloading -> completed triggers Notification
btnNotify.click();
await flushMicrotasks();
assert.equal(sandbox.localStorage.getItem("aether-notifications"), "true");
assert.equal(btnNotify.getAttribute("aria-pressed"), "true");

sendWs({
  type: "task_updated",
  task: { id: "live-1", filename: "ubuntu.iso", status: "completed", total_size: 2097152, bytes_downloaded: 2097152, progress: 100, segments: [] },
});
assert.equal(sentNotifications.length, 1);
assert.equal(sentNotifications[0].title, "Descarga completada");
assert.match(sentNotifications[0].body, /ubuntu\.iso/);

// Updating stats via system_updated refreshes stats strip
sendWs({
  type: "system_updated",
  stats: { completed_count: 4, total_bytes_downloaded: 3670016 },
});
assert.equal(statsText.textContent, "4 completadas · 3.5 MB");

assert.equal(innerHtmlWrites.length, 0);
assert.deepEqual(consoleErrors, []);
process.stdout.write(JSON.stringify({ ok: true }));
"""
        data = self._run_node(test_js)
        self.assertTrue(data["ok"])


if __name__ == "__main__":
    unittest.main()
