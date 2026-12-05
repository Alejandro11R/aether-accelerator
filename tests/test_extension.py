import json
import re
import shutil
import subprocess
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parent.parent
EXTENSION = ROOT / "extension"

NODE_HARNESS = r"""
const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");

function load(globals) {
  vm.runInNewContext(fs.readFileSync(process.argv[1], "utf8"), globals, {
    filename: process.argv[1]
  });
}

function fakeClock() {
  let nextId = 0;
  const timers = new Map();
  return {
    timers,
    setTimeout(callback, delay) {
      timers.set(++nextId, { callback, delay });
      return nextId;
    },
    clearTimeout(id) { timers.delete(id); },
    fire(delay) {
      const pending = [...timers].filter(([, timer]) => timer.delay === delay);
      assert.equal(pending.length, 1);
      const [id, timer] = pending[0];
      timers.delete(id);
      timer.callback();
    }
  };
}

function background(fetchHandler, settings = {}, { cookies, userAgent } = {}) {
  const handlers = {};
  const calls = [];
  const clock = fakeClock();
  const listen = (name) => ({ addListener(callback) { handlers[name] = callback; } });
  let finishRemoval;

  load({
    console, URL, AbortController, setTimeout: clock.setTimeout, clearTimeout: clock.clearTimeout,
    navigator: userAgent === undefined ? undefined : { userAgent },
    async fetch(url, options) {
      calls.push({ url, ...options });
      return fetchHandler(url, options);
    },
    chrome: {
      cookies,
      runtime: { onInstalled: listen("installed"), onMessage: listen("message") },
      storage: { local: {
        get(defaults, callback) { callback({ ...defaults, ...settings }); },
        set(config) { calls.push({ stored: { ...config } }); }
      } },
      downloads: {
        onCreated: listen("download"),
        async cancel(id) { calls.push({ cancel: id }); },
        async erase(query) { calls.push({ erase: { ...query } }); }
      },
      contextMenus: {
        onClicked: listen("menuClick"),
        removeAll(callback) {
          calls.push({ removeAll: true });
          finishRemoval = callback;
        },
        create(menu) { calls.push({ menu: menu.id }); }
      },
      action: {
        setBadgeText({ text }) { calls.push({ badge: text }); },
        setBadgeBackgroundColor({ color }) { calls.push({ badgeColor: color }); }
      },
      alarms: {
        onAlarm: listen("alarm"),
        create(name, { when }) { calls.push({ alarm: name, when }); }
      }
    }
  });

  return {
    calls, handlers, clock,
    finishRemoval() { finishRemoval(); },
    download(overrides = {}) {
      return handlers.download({ id: 42, url: "https://example.org/file", ...overrides });
    },
    async message(request, sender = {}) {
      let response;
      const completion = new Promise((resolve) => { response = resolve; });
      assert.equal(handlers.message(request, sender, response), true);
      return await completion;
    }
  };
}

function ok(data) {
  return { ok: true, async json() { return data; } };
}

function abortableRequest({ signal }) {
  assert.ok(signal instanceof AbortSignal);
  return new Promise((resolve, reject) => {
    signal.addEventListener("abort", () => reject(signal.reason), { once: true });
  });
}

function mockElement(tag, namespace) {
  return {
    tag, namespace, nodeType: 1, children: [], style: {}, attributes: {}, events: {},
    classList: new Set(),
    setAttribute(name, value) { this.attributes[name] = value; },
    removeAttribute(name) { delete this.attributes[name]; },
    appendChild(child) { this.children.push(child); child.parentElement = this; },
    append(...children) { children.forEach((child) => this.appendChild(child)); },
    addEventListener(name, callback) { this.events[name] = callback; },
    matches(selector) { return this.tag === selector; },
    querySelector(selector) {
      for (const child of this.children) {
        if (child.matches(selector)) return child;
        const match = child.querySelector(selector);
        if (match) return match;
      }
      return null;
    }
  };
}

function popup(settings = {}, response, messageError) {
  const root = { dataset: { theme: "obsidian" } };
  const themes = ["obsidian", "cyber", "oled"].map((theme) => ({
    ...mockElement("button"), dataset: { setTheme: theme }
  }));
  const elements = Object.fromEntries([
    "status-dot", "status-label", "status-sub", "toggle-intercept", "select-threads",
    "btn-refresh", "btn-open-dashboard"
  ].map((id) => [id, mockElement()]));
  elements["select-min-file-size"] = {
    ...mockElement("select"), options: ["0", "1", "5", "10", "50"].map((value) => ({ value })),
    add(option) { this.options.push(option); }
  };
  const saves = [];
  let lastErrorReads = 0;
  load({
    document: {
      documentElement: root,
      addEventListener(name, callback) { assert.equal(name, "DOMContentLoaded"); callback(); },
      getElementById(id) { return elements[id]; },
      querySelectorAll(selector) { assert.equal(selector, "[data-set-theme]"); return themes; }
    },
    Option: class { constructor(label, value) { this.label = label; this.value = value; } },
    chrome: {
      storage: { local: {
        get(defaults, callback) {
          assert.equal(defaults.minFileSizeMB, 0);
          assert.equal(defaults.theme, "obsidian");
          callback({ ...defaults, ...settings });
        },
        set(config) { saves.push({ ...config }); Object.assign(settings, config); }
      } },
      runtime: {
        get lastError() { lastErrorReads++; return messageError; },
        sendMessage(request, callback) {
          assert.equal(request.action, "CHECK_ENGINE_STATUS");
          callback(response);
        }
      }
    }
  });
  return {
    root, themes, elements, saves,
    get lastErrorReads() { return lastErrorReads; },
    refresh(status) {
      response = status;
      messageError = undefined;
      elements["btn-refresh"].events.click();
    }
  };
}
"""


class TestExtension(unittest.TestCase):
    def run_node(self, path, script):
        node = shutil.which("node")
        self.assertIsNotNone(node, "node binary must be available in PATH")
        # An unresolved Chrome callback can otherwise let Node exit successfully.
        program = NODE_HARNESS + """
const watchdog = setTimeout(() => {
  console.error("Chrome callback did not finish");
  process.exit(2);
}, 5000);

(async () => {
""" + script + """
})().finally(() => clearTimeout(watchdog)).catch((error) => {
  console.error(error);
  process.exitCode = 1;
});
"""
        proc = subprocess.run(
            [node, "-e", program, str(EXTENSION / path)],
            capture_output=True,
            encoding="utf-8",
            timeout=15,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, f"Node harness failed:\n{proc.stdout}\n{proc.stderr}")
        self.assertEqual(proc.stdout, "")
        self.assertEqual(proc.stderr, "")

    def test_native_download_survives_offline_engine_and_health_timeout(self):
        self.run_node("scripts/background.js", r"""
const offline = background(async () => { throw new Error("Connection refused"); });
await offline.download();
assert.equal(offline.calls.length, 2);
assert.ok(offline.calls.every((call) => call.url.endsWith("/api/system")));
assert.equal(offline.clock.timers.size, 0);

const stalled = background((url, options) => abortableRequest(options));
const download = stalled.download();
await Promise.resolve();
assert.equal(stalled.calls.length, 2);
stalled.clock.fire(1500);
await download;
assert.ok(stalled.calls.every((call) => call.signal.aborted));
assert.equal(stalled.calls.length, 2);
""")

    def test_native_filters_apply_before_contacting_the_engine(self):
        self.run_node("scripts/background.js", r"""
const disabled = background(() => assert.fail("engine must not be contacted"), { enabled: false });
await disabled.download();
assert.deepEqual(disabled.calls, []);

const app = background(() => assert.fail("engine must not be contacted"), { minFileSizeMB: 5 });
await app.download({ fileSize: 5 * 1024 * 1024 - 1 });
for (const url of [
  "blob:https://example.org/file", "data:text/plain,abc", "ftp://example.org/file",
  "http-something://example.org/file", "http://", "http://127.0.0.1/file",
  "https://localhost:8443/file", "https://localhost./file"
]) {
  await app.download({ url });
}
await app.download({ finalUrl: "http://localhost/file" });
await app.download({ url: "blob:https://example.org/file", finalUrl: "https://example.org/file" });
await app.download({ fileSize: 1, finalUrl: "https://example.org/file" });
assert.deepEqual(app.calls, []);
""")

    def test_online_handoff_posts_json_before_canceling_native_download(self):
        self.run_node("scripts/background.js", r"""
let acceptDownload;
const finalUrl = "https://cdn.example.org/file?source=http://localhost:8765/";
const referrer = "https://example.org/downloads";
const cookieQueries = [];
const app = background((url, options) => {
  if (url.includes(":8765/")) return abortableRequest(options);
  if (url.endsWith("/api/system")) return ok({ active_tasks: 0 });
  return new Promise((resolve) => { acceptDownload = resolve; });
}, { minFileSizeMB: 5, threads: 16 }, {
  cookies: {
    async getAll(query) {
      cookieQueries.push({ ...query });
      return [
        { name: "session", value: "test-session" }, { name: "empty", value: "" },
        { name: "", value: "invalid" }, { name: "bad;name", value: "invalid" }
      ];
    }
  },
  userAgent: "Aether Test Browser"
});

const handoff = app.download({
  fileSize: 5 * 1024 * 1024,
  url: "https://example.org/file",
  finalUrl,
  referrer,
  filename: "C:\\Downloads\\../../ .distro?:\u0000.iso. "
});
while (!acceptDownload) await new Promise((resolve) => setImmediate(resolve));
assert.deepEqual(app.calls.map((call) => call.url), [
  "http://127.0.0.1:8765/api/system",
  "http://127.0.0.1:8769/api/system",
  "http://127.0.0.1:8769/api/downloads"
]);
assert.equal(app.calls[0].signal.aborted, true);
const post = app.calls[2];
assert.equal(post.method, "POST");
assert.equal(post.headers["Content-Type"], "application/json");
assert.deepEqual(cookieQueries, [{ url: finalUrl }]);
assert.deepEqual(JSON.parse(post.body), {
  url: finalUrl,
  threads: 16, filename: "distro___.iso",
  headers: { Cookie: "session=test-session; empty=", Referer: referrer, "User-Agent": "Aether Test Browser" }
});
acceptDownload(ok({ success: true }));
await handoff;
assert.deepEqual(app.calls.slice(-2), [{ cancel: 42 }, { erase: { id: 42, state: "interrupted" } }]);
assert.ok(!app.calls.some((call) => "stored" in call));
""")

    def test_context_menu_and_video_handoffs_forward_session_headers(self):
        self.run_node("scripts/background.js", r"""
const cookieQueries = [];
const app = background(async () => ok({ success: true }), {}, {
  cookies: {
    async getAll(query) {
      cookieQueries.push({ ...query });
      return [{ name: "session", value: "test-session" }];
    }
  }
});
const linkUrl = "https://cdn.example.org/file";
const mediaUrl = "https://cdn.example.org/audio";
const videoUrl = "https://cdn.example.org/video";
const pageUrl = "https://example.org/article";
const tab = { url: "https://example.org/tab" };
const sender = { tab: { url: "https://example.org/player" } };
await app.handlers.menuClick({ menuItemId: "aether-download-link", linkUrl, pageUrl }, tab);
await app.handlers.menuClick({ menuItemId: "aether-download-media", srcUrl: mediaUrl }, tab);
assert.equal((await app.message({ action: "DOWNLOAD_VIDEO", url: videoUrl }, sender)).success, true);

assert.deepEqual(cookieQueries, [linkUrl, mediaUrl, videoUrl].map((url) => ({ url })));
const bodies = app.calls.filter((call) => call.method === "POST").map((call) => JSON.parse(call.body));
assert.deepEqual(bodies, [[linkUrl, pageUrl], [mediaUrl, tab.url], [videoUrl, sender.tab.url]].map(([url, referrer]) => ({
  url, filename: null, threads: 8, headers: { Cookie: "session=test-session", Referer: referrer }
})));
assert.ok(!app.calls.some((call) => "stored" in call));
""")

    def test_cookie_errors_and_invalid_referrers_do_not_block_handoffs(self):
        self.run_node("scripts/background.js", r"""
const lookupError = new Error("cookie lookup denied");
const cases = [
  [async () => [], "chrome-extension://extension-id/page.html"],
  [async () => { throw lookupError; }, "about:blank"],
  [() => { throw lookupError; }, "https://"],
  [undefined, undefined]
];
const url = "https://example.org/video";
for (const [getAll, referrer] of cases) {
  const app = background(async () => ok({ success: true }), {}, {
    cookies: getAll && { getAll }, userAgent: "   "
  });
  const result = await app.message({ action: "DOWNLOAD_VIDEO", url }, { tab: { url: referrer } });
  assert.equal(result.success, true);
  const [post] = app.calls.filter((call) => call.method === "POST");
  assert.deepEqual(JSON.parse(post.body), { url, filename: null, threads: 8 });
}

const app = background(async () => ok({ success: true }), {}, {
  cookies: { async getAll() { throw lookupError; } }, userAgent: "Aether Test Browser"
});
const referrer = "http://example.org/player";
await app.download({ url, referrer });
const [post] = app.calls.filter((call) => call.method === "POST");
assert.deepEqual(JSON.parse(post.body).headers, { Referer: referrer, "User-Agent": "Aether Test Browser" });
assert.ok(app.calls.some((call) => call.cancel === 42));
""")

    def test_session_handoff_stays_on_loopback(self):
        self.run_node("scripts/background.js", r"""
const app = background(async () => ok({ success: true }), {
  primaryPort: "8765@example.org:80", fallbackPort: "8769"
}, { cookies: { async getAll() { return [{ name: "session", value: "test-session" }]; } } });
assert.equal((await app.message({ action: "DOWNLOAD_VIDEO", url: "https://example.org/video" })).success, true);
const posts = app.calls.filter((call) => call.method === "POST");
assert.deepEqual(posts.map(({ url, redirect }) => ({ url, redirect })), [
  { url: "http://127.0.0.1:8769/api/downloads", redirect: "error" }
]);
assert.equal(JSON.parse(posts[0].body).headers.Cookie, "session=test-session");
""")

    def test_background_has_no_cookie_logging(self):
        source = (EXTENSION / "scripts/background.js").read_text(encoding="utf-8")
        self.assertNotRegex(source, r"(?is)\bconsole\s*\.\s*\w+\s*\([^;]*\bcookies?\b")

    def test_rejected_handoff_keeps_native_download(self):
        self.run_node("scripts/background.js", r"""
const app = background(async (url) => {
  if (url.endsWith("/api/system")) return ok({ active_tasks: 0 });
  return { ok: false };
});
await app.download();
assert.ok(app.calls.some((call) => call.method === "POST"));
assert.ok(!app.calls.some((call) => call.cancel || call.erase));
""")

    def test_native_and_video_handoffs_sanitize_filename_and_report_result(self):
        self.run_node("scripts/background.js", r"""
const app = background(async () => ok({ success: true }), { minFileSizeMB: 50 });
for (const filename of ["C:\\cast\\con.txt", "/tmp/PRN", "nUl .mp4", "COM9.zip", "LPT1", " ... "]) {
  await app.download({ filename, fileSize: -1 });
}
const request = { action: "DOWNLOAD_VIDEO", url: "https://example.org/video" };
assert.equal((await app.message({ ...request, title: "AUX" })).success, true);
assert.equal((await app.message({ ...request, title: "directory\\ .My?:clip..name. " })).success, true);
assert.deepEqual(app.calls.filter((call) => call.method === "POST").map((call) => JSON.parse(call.body).filename), [
  null, null, null, null, null, null, null, "My__clip_name.mp4"
]);
const offline = background(async () => { throw new Error("Connection refused"); });
assert.equal((await offline.message(request)).success, false);
assert.equal((await offline.message({ action: "DOWNLOAD_VIDEO" })).success, false);
""")

    def test_install_replaces_context_menus(self):
        self.run_node("scripts/background.js", r"""
const app = background(async () => ok({ success: true }));
app.handlers.installed();
assert.deepEqual(app.calls, [
  { stored: { enabled: true, primaryPort: 8765, fallbackPort: 8769, threads: 8, minFileSizeMB: 0 } },
  { removeAll: true }
]);
app.finishRemoval();
assert.deepEqual(app.calls.slice(-2), [{ menu: "aether-download-link" }, { menu: "aether-download-media" }]);
""")

    def test_badge_distinguishes_accepted_and_failed_requests_and_clears(self):
        self.run_node("scripts/background.js", r"""
const request = { action: "DOWNLOAD_VIDEO", url: "https://example.org/video" };
for (const [success, text, color] of [[true, "⚡", "#00f2fe"], [false, "!", "#ef4444"]]) {
  const app = background(async (url) => {
    if (url.includes(":8765/")) throw new Error("Connection refused");
    return ok({ success });
  });
  assert.equal((await app.message(request)).success, success);
  assert.deepEqual(app.calls.filter((call) => "badge" in call), [{ badge: text }]);
  assert.deepEqual(app.calls.filter((call) => "badgeColor" in call), [{ badgeColor: color }]);
  assert.equal(app.clock.timers.size, 0);
  const alarms = app.calls.filter((call) => call.alarm);
  assert.equal(alarms.length, 1);
  assert.equal(alarms[0].alarm, "aether-clear-badge");
  assert.ok(alarms[0].when > Date.now());
  app.handlers.alarm({ name: "unrelated" });
  assert.ok(!app.calls.some((call) => call.badge === ""));
  app.handlers.alarm({ name: alarms[0].alarm });
  assert.deepEqual(app.calls.at(-1), { badge: "" });
}
""")

    def test_content_builds_safe_button_and_reports_video_handoff(self):
        source = (EXTENSION / "scripts/content.js").read_text(encoding="utf-8")
        self.assertNotIn("innerHTML", source)
        self.assertNotRegex(source, r"\balert\s*\(")
        self.run_node("scripts/content.js", r"""
const clock = fakeClock();
const body = mockElement("body");
const video = mockElement("video");
body.appendChild(video);
const document = {
  body, title: '<img src=x onerror="oops()">',
  querySelectorAll: () => [video],
  createElement: mockElement,
  createElementNS: (namespace, tag) => mockElement(tag, namespace)
};
const requests = [];
const chrome = { runtime: {
  sendMessage(request, callback) { requests.push({ ...request }); this.respond = callback; }
} };
load({
  document, chrome,
  window: { getComputedStyle: () => ({ position: "static" }) },
  MutationObserver: class { observe() {} },
  setTimeout: clock.setTimeout, clearTimeout: clock.clearTimeout
});

const button = body.children[1];
assert.equal(button.tag, "button");
assert.equal(button.type, "button");
assert.equal(button.className, "aether-video-grabber-btn");
const [icon, label] = button.children;
assert.equal(icon.namespace, "http://www.w3.org/2000/svg");
assert.equal(icon.children[0].tag, "polygon");
assert.equal(label.textContent, "Descargar con Aether");

const click = () => button.events.click({ preventDefault() {}, stopPropagation() {} });
video.currentSrc = "blob:https://example.org/video";
click();
assert.equal(label.textContent, "Enlace de vídeo no disponible");
assert.deepEqual(requests, []);

video.currentSrc = "https://example.org/video";
click();
click();
assert.deepEqual(requests, [{ action: "DOWNLOAD_VIDEO", url: video.currentSrc, title: document.title }]);
assert.equal(label.textContent, "Enviando a Aether…");
chrome.runtime.respond({ success: true });
assert.equal(label.textContent, "Enviado a Aether");
clock.fire(2500);
assert.equal(label.textContent, "Descargar con Aether");
assert.equal(button.children[0], icon);

click();
chrome.runtime.respond({ success: false });
assert.equal(label.textContent, "No se pudo enviar a Aether");
""")

    def test_content_observer_debounces_only_relevant_insertions(self):
        self.run_node("scripts/content.js", r"""
const clock = fakeClock();
const body = mockElement("body");
const videos = [];
let scans = 0;
let mutations;
const document = {
  body: null,
  querySelectorAll(selector) { assert.equal(selector, "video"); scans++; return videos; },
  createElement: mockElement,
  createElementNS: (namespace, tag) => mockElement(tag, namespace)
};
const globals = {
  document, Node: { ELEMENT_NODE: 1 },
  window: { getComputedStyle: () => ({ position: "static" }) },
  MutationObserver: class {
    constructor(callback) { mutations = callback; }
    observe(target, options) {
      assert.equal(target, body);
      assert.equal(options.childList, true);
      assert.equal(options.subtree, true);
    }
  },
  setTimeout: clock.setTimeout, clearTimeout: clock.clearTimeout
};
load(globals);
assert.equal(scans, 0);
assert.equal(mutations, undefined);
document.body = body;
load(globals);
assert.equal(scans, 1);
mutations([{ addedNodes: [{ nodeType: 3 }, mockElement("div")] }, { addedNodes: [] }]);
assert.equal(clock.timers.size, 0);
const wrapper = mockElement("div");
const video = mockElement("video");
wrapper.appendChild(video);
videos.push(video);
mutations([{ addedNodes: [wrapper] }]);
const [firstTimer] = clock.timers.keys();
mutations([{ addedNodes: [video] }]);
assert.equal(clock.timers.has(firstTimer), false);
assert.equal(scans, 1);
clock.fire(250);
assert.equal(scans, 2);
assert.equal(wrapper.children[1].className, "aether-video-grabber-btn");
mutations([{ addedNodes: [wrapper.children[1]] }]);
assert.equal(clock.timers.size, 0);
""")

    def test_popup_version_persists_threshold_and_handles_runtime_error(self):
        html = (EXTENSION / "popup/popup.html").read_text(encoding="utf-8")
        self.assertRegex(html, r'class="badge-tag">\s*v1\.3\s*<')
        select = re.search(r'<select id="select-min-file-size"[^>]*>(.*?)</select>', html, re.S)
        self.assertIsNotNone(select)
        self.assertEqual(re.findall(r'<option value="(\d+)"', select[1]), ["0", "1", "5", "10", "50"])
        self.run_node("popup/popup.js", r"""
const app = popup({ minFileSizeMB: 7 }, undefined, { message: "Connection not available" });
const { elements, saves } = app;
const select = elements["select-min-file-size"];
assert.equal(select.value, "7");
assert.ok(select.options.some((option) => option.value === "7"));
assert.equal(app.lastErrorReads, 1);
assert.equal(elements["status-dot"].className, "status-dot offline");
select.value = "10";
select.events.change();
select.value = "0";
select.events.change();
assert.deepEqual(saves, [{ minFileSizeMB: 10 }, { minFileSizeMB: 0 }]);
app.refresh({ online: true, port: 8769, info: { active_tasks: 1 } });
assert.equal(app.lastErrorReads, 2);
assert.equal(elements["status-dot"].className, "status-dot online");
""")

    def test_popup_theme_controls_apply_persist_and_restore_selection(self):
        html = (EXTENSION / "popup/popup.html").read_text(encoding="utf-8")
        self.assertRegex(html, r'<html\b[^>]*\bdata-theme="obsidian"')
        self.assertEqual(
            re.findall(r'<button\b[^>]*data-set-theme="([a-z]+)"[^>]*aria-label="([^"]+)"', html),
            [("obsidian", "Obsidian"), ("cyber", "Cyber"), ("oled", "Frost")],
        )
        self.run_node("popup/popup.js", r"""
const settings = {};
const app = popup(settings);
function assertTheme({ root, themes }, theme) {
  assert.equal(root.dataset.theme, theme);
  for (const button of themes) {
    assert.equal(button.attributes["aria-pressed"], String(button.dataset.setTheme === theme));
  }
}
assertTheme(app, "obsidian");
assertTheme(popup({ theme: "unsupported" }), "obsidian");
for (const theme of ["cyber", "oled", "obsidian"]) {
  app.themes.find((button) => button.dataset.setTheme === theme).events.click();
  assert.deepEqual(app.saves.at(-1), { theme });
  assertTheme(app, theme);
  assertTheme(popup(settings), theme);
}
""")

    def test_popup_formats_live_engine_speed_when_positive(self):
        self.run_node("popup/popup.js", r"""
const status = { online: true, port: 8769 };
const app = popup({}, { ...status, info: { total_speed_bps: 13_002_342, active_tasks: 2 } });
const subtitle = app.elements["status-sub"];
assert.equal(subtitle.textContent, "127.0.0.1:8769 · 12.4 MB/s (2 activas)");
app.refresh({ ...status, info: { total_speed_bps: 12_800, active_tasks: 1 } });
assert.equal(subtitle.textContent, "127.0.0.1:8769 · 12.5 KB/s (1 activa)");
app.refresh({ ...status, info: { total_speed_bps: 512, active_tasks: 1 } });
assert.equal(subtitle.textContent, "127.0.0.1:8769 · 512 B/s (1 activa)");
app.refresh({ ...status, info: { total_speed_bps: 0.2, active_tasks: 1 } });
assert.equal(subtitle.textContent, "127.0.0.1:8769 · <1 B/s (1 activa)");
app.refresh({ ...status, info: { total_speed_bps: 0, active_tasks: 0 } });
assert.equal(subtitle.textContent, "127.0.0.1:8769 (0 activas)");
app.refresh(status);
assert.equal(subtitle.textContent, "127.0.0.1:8769 (0 activas)");
""")

    def test_extension_avoids_inline_handlers_and_popup_uses_static_glass(self):
        for path in EXTENSION.rglob("*"):
            if path.suffix not in {".css", ".html", ".js", ".json"}:
                continue
            with self.subTest(path=path.relative_to(EXTENSION)):
                source = path.read_text(encoding="utf-8")
                self.assertNotRegex(source, r"(?i)\b(?:innerHTML|onclick\s*=)")
                if path.parent == EXTENSION / "popup":
                    self.assertNotIn("backdrop-filter", source.lower())
        css = (EXTENSION / "popup/popup.css").read_text(encoding="utf-8")
        for token in (
            '[data-theme="cyber"]', '[data-theme="oled"]', "var(--bg-void)",
            "radial-gradient(", "var(--inner-glow)", "tabular-nums", "prefers-reduced-motion: reduce",
        ):
            with self.subTest(token=token):
                self.assertIn(token, css)

    def test_manifest_permissions_match_privacy_policy(self):
        manifest = json.loads((EXTENSION / "manifest.json").read_text(encoding="utf-8"))
        self.assertEqual(manifest["manifest_version"], 3)
        self.assertEqual(manifest["version"], "1.3.0")
        self.assertIn("alarms", manifest["permissions"])
        self.assertIn("cookies", manifest["permissions"])
        policy = (ROOT / "PRIVACY_POLICY.md").read_text(encoding="utf-8")
        permissions_section = policy.split("## 2. Permissions Justification", 1)[1].split("## 3.", 1)[0]
        documented = re.findall(r"\*\*`([^`]+)`\*\*", permissions_section)
        self.assertCountEqual(documented, manifest["permissions"] + manifest["host_permissions"])
        self.assertRegex(permissions_section, r"\*\*`cookies`\*\*: [^\n]*`http://127\.0\.0\.1`[^\n]*")


if __name__ == "__main__":
    unittest.main()
