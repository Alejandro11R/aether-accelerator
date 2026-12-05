/**
 * AETHER DOWNLOAD ACCELERATOR — BROWSER EXTENSION SERVICE WORKER
 * Intercepta descargas del navegador, gestiona el menú contextual y conecta con el motor Aether.
 */

const DEFAULT_CONFIG = {
  enabled: true,
  primaryPort: 8765,
  fallbackPort: 8769,
  threads: 8,
  minFileSizeMB: 0 // Interceptar todo por defecto
};
const ENGINE_CHECK_TIMEOUT_MS = 1500;
const CLEAR_BADGE_ALARM = "aether-clear-badge";

// Inicialización de menús contextuales y configuración
chrome.runtime.onInstalled.addListener(() => {
  chrome.storage.local.get(DEFAULT_CONFIG, (cfg) => {
    chrome.storage.local.set(cfg);
  });

  chrome.contextMenus.removeAll(() => {
    chrome.contextMenus.create({
      id: "aether-download-link",
      title: "⚡ Descargar enlace con Aether",
      contexts: ["link"]
    });

    chrome.contextMenus.create({
      id: "aether-download-media",
      title: "⚡ Descargar multimedia con Aether",
      contexts: ["video", "audio", "image"]
    });
  });
});

// Manejo de clics en el menú contextual
chrome.contextMenus.onClicked.addListener((info, tab) => {
  const options = { referrer: info.pageUrl || tab?.url };
  if (info.menuItemId === "aether-download-link" && info.linkUrl) {
    return sendToAether(info.linkUrl, undefined, undefined, undefined, options);
  } else if (info.menuItemId === "aether-download-media" && info.srcUrl) {
    return sendToAether(info.srcUrl, undefined, undefined, undefined, options);
  }
});

// Intercepción automática de descargas del navegador (Estilo IDM)
chrome.downloads.onCreated.addListener(async (downloadItem) => {
  const cfg = await getStoredConfig();
  if (!cfg.enabled) return;

  const url = downloadItem.finalUrl || downloadItem.url;
  if (!isInterceptableUrl(url)) return;
  if (downloadItem.url && !isInterceptableUrl(downloadItem.url)) return;
  if (downloadItem.fileSize > 0 && downloadItem.fileSize < cfg.minFileSizeMB * 1024 * 1024) return;

  const engine = await checkEngineStatus(cfg);
  if (!engine.online) return;

  // Conservar la descarga nativa hasta que Aether acepte la transferencia.
  const filename = sanitizeFilename(downloadItem.filename);
  if (!await sendToAether(url, filename, cfg.threads, [engine.port], { referrer: downloadItem.referrer })) return;

  try {
    await chrome.downloads.cancel(downloadItem.id);
    await chrome.downloads.erase({ id: downloadItem.id, state: "interrupted" });
  } catch (e) {
    console.warn("No se pudo cancelar la descarga nativa:", e);
  }
});

function isHttpUrl(url) {
  if (typeof url !== "string" || !/^https?:\/\//.test(url)) return false;
  try {
    return Boolean(new URL(url).hostname);
  } catch {
    return false;
  }
}

function isInterceptableUrl(url) {
  if (!isHttpUrl(url)) return false;
  const hostname = new URL(url).hostname.replace(/\.$/, "");
  return hostname !== "127.0.0.1" && hostname !== "localhost";
}

async function getCookiesHeader(url) {
  if (!isHttpUrl(url)) return null;
  try {
    const cookies = await chrome.cookies?.getAll?.({ url });
    if (!Array.isArray(cookies)) return null;
    return cookies
      .filter((cookie) => typeof cookie?.name === "string" && /^[!#$%&'*+.^_`|~\w-]+$/.test(cookie.name)
        && typeof cookie.value === "string")
      .map(({ name, value }) => `${name}=${value}`)
      .join("; ") || null;
  } catch {
    return null;
  }
}

async function buildRequestHeaders(url, referrer) {
  const headers = {};
  const cookies = await getCookiesHeader(url);
  if (cookies !== null) headers.Cookie = cookies;
  if (isHttpUrl(referrer)) headers.Referer = referrer;
  if (typeof navigator !== "undefined" && typeof navigator.userAgent === "string" && navigator.userAgent.trim()) {
    headers["User-Agent"] = navigator.userAgent;
  }
  return Object.keys(headers).length ? headers : undefined;
}

function sanitizeFilename(filename) {
  if (typeof filename !== "string") return null;

  const basename = filename.split(/[\/\\]/).pop()
    .replace(/[\\/*?:"<>|\u0000-\u001f\u007f-\u009f]/g, "_")
    .replace(/^[.\s]+|[.\s]+$/g, "");
  const stem = basename.split(".", 1)[0].trim();
  if (!basename || /^(?:CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])$/i.test(stem)) return null;
  return basename.replace(/\.{2,}/g, "_");
}

// Comunicación con content scripts (Sniffer de vídeo)
chrome.runtime.onMessage.addListener((request, sender, sendResponse) => {
  if (request.action === "DOWNLOAD_VIDEO") {
    const title = sanitizeFilename(request.title);
    const download = request.url
      ? sendToAether(request.url, title ? title + ".mp4" : null, undefined, undefined, { referrer: sender?.tab?.url })
      : Promise.resolve(false);
    download.then((success) => sendResponse({ success }), () => sendResponse({ success: false }));
    return true;
  } else if (request.action === "CHECK_ENGINE_STATUS") {
    checkEngineStatus().then((status) => sendResponse(status), () => sendResponse({ online: false }));
    return true;
  }
});

/**
 * Envía la petición de descarga al motor local Aether probando puertos automáticamente.
 */
async function sendToAether(url, filename = null, threads = DEFAULT_CONFIG.threads, ports, options = {}) {
  if (!ports) {
    const cfg = await getStoredConfig();
    ports = [cfg.primaryPort, cfg.fallbackPort].filter(Boolean);
  }

  const headers = await buildRequestHeaders(url, options?.referrer);
  for (const port of ports) {
    const localPort = Number(port);
    if (!Number.isInteger(localPort) || localPort < 1 || localPort > 65535) continue;
    try {
      const response = await fetch(`http://127.0.0.1:${localPort}/api/downloads`, {
        method: "POST",
        redirect: "error",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          url,
          threads,
          filename,
          ...(headers ? { headers } : {})
        })
      });

      if (response.ok) {
        const data = await response.json();
        if (data.success === true) {
          notifyUser(true);
          return true;
        }
      }
    } catch {}
  }

  notifyUser(false);
  return false;
}

async function checkEngineStatus(cfg) {
  cfg ??= await getStoredConfig();
  const ports = new Set([cfg.primaryPort, cfg.fallbackPort].filter(Boolean));
  const controller = new AbortController();
  const timeout = setTimeout(() => controller.abort(), ENGINE_CHECK_TIMEOUT_MS);

  try {
    return await Promise.any(Array.from(ports, async (port) => {
      const response = await fetch(`http://127.0.0.1:${port}/api/system`, { signal: controller.signal });
      if (!response.ok) throw new Error("El motor no está disponible");
      return { online: true, port, info: await response.json() };
    }));
  } catch {
    return { online: false };
  } finally {
    clearTimeout(timeout);
    controller.abort();
  }
}

function getStoredConfig() {
  return new Promise((resolve) => {
    chrome.storage.local.get(DEFAULT_CONFIG, (cfg) => resolve(cfg));
  });
}

function notifyUser(success = true) {
  chrome.action.setBadgeText({ text: success ? "⚡" : "!" });
  chrome.action.setBadgeBackgroundColor({ color: success ? "#00f2fe" : "#ef4444" });
  chrome.alarms.create(CLEAR_BADGE_ALARM, { when: Date.now() + 3000 });
}

chrome.alarms.onAlarm.addListener((alarm) => {
  if (alarm.name === CLEAR_BADGE_ALARM) chrome.action.setBadgeText({ text: "" });
});
