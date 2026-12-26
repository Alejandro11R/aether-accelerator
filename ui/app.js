/**
 * AETHER ACCELERATOR — FRONTEND CLIENT (Phase 2A)
 * Renderizado incremental DOM, throttling en vivo, banda segmentada inline y modales accesibles.
 */

document.addEventListener("DOMContentLoaded", () => {
  // --- 0. CONSTANTES Y ESTADO LOCAL ---
  const ALLOWED_THEMES = new Set(["obsidian", "cyber", "oled"]);
  const ALLOWED_STATUSES = new Set([
    "initializing",
    "queued",
    "downloading",
    "paused",
    "completed",
    "error",
  ]);
  const ALLOWED_TOAST_VARIANTS = new Set(["info", "success", "warning", "error"]);
  const ACTIVE_QUEUE_STATUSES = new Set(["downloading", "initializing", "queued", "paused"]);
  const SEGMENT_LEGEND = [
    ["active", "Activo"],
    ["completed", "Completado"],
    ["paused", "Pausado"],
    ["error", "Error"],
  ];

  const THREAD_OPTIONS = [
    { value: "4", label: "4 Hilos (Ligero)" },
    { value: "8", label: "8 Hilos (Recomendado)", selected: true },
    { value: "16", label: "16 Hilos (Ultra Rápido)" },
    { value: "24", label: "24 Hilos (Fibra 1Gbps+)" },
    { value: "32", label: "32 Hilos (Máxima Saturación)" },
  ];

  const SPEED_LIMIT_OPTIONS = [
    { value: "0", label: "⚡ Ilimitado (Máxima red)", selected: true },
    { value: "1048576", label: "1 MB/s (Bajo consumo)" },
    { value: "5242880", label: "5 MB/s (Para jugar/navegar)" },
    { value: "10485760", label: "10 MB/s (Streaming fluido)" },
    { value: "20971520", label: "20 MB/s (Rápido)" },
  ];

  const ROW_LIMIT_OPTIONS = [
    { value: "0", label: "⚡ Ilimitado", selected: true },
    { value: "1048576", label: "1 MB/s" },
    { value: "5242880", label: "5 MB/s" },
    { value: "10485760", label: "10 MB/s" },
    { value: "20971520", label: "20 MB/s" },
  ];
  const ROW_LIMIT_PRESET_VALUES = new Set(ROW_LIMIT_OPTIONS.map((o) => o.value));

  let downloads = [];
  const rowMap = new Map();
  const previousTaskStatus = new Map();
  const expandedTaskIds = new Set();
  let queueFilter = "all";
  let searchQuery = "";
  let clearingCompleted = false;
  let bulkActionRunning = false;
  let modalMode = "single";
  let pendingDeleteTaskId = null;
  let quickFoldersList = [];
  let wsConnected = false;
  let pendingSparklineRedraw = false;
  let rowSeq = 0;

  let ws = null;
  let reconnectTimer = null;
  let defaultDownloadDir = "";
  let emptyStateCard = null;
  let quickInlineRefs = null;
  let lastFocusedBeforeModal = null;
  const speedHistory = new Array(30).fill(0);

  // --- ELEMENTOS DOM ---
  const liveIndicatorEl = document.getElementById("live-indicator");
  const totalSpeedEl = document.getElementById("total-speed");
  const totalSpeedUnitEl = document.getElementById("total-speed-unit");
  const totalThreadsEl = document.getElementById("total-threads");
  const activeTasksLabelEl = document.getElementById("active-tasks-label");
  const sessionStatsTextEl = document.getElementById("session-stats-text");
  const downloadDirTextEl = document.getElementById("download-dir-text");
  const btnOpenFolder = document.getElementById("btn-open-folder");
  const btnOpenScheduler = document.getElementById("btn-open-scheduler");
  const schedulerBtnLabelEl = document.getElementById("scheduler-btn-label");
  const btnToggleNotifications = document.getElementById("btn-toggle-notifications");
  const downloadsCountEl = document.getElementById("downloads-count");
  const downloadsListEl = document.getElementById("downloads-list");
  const queueFilterButtons = document.querySelectorAll(".queue-filter");
  const queueFilterEmptyEl = document.getElementById("queue-filter-empty");
  const inputQueueSearch = document.getElementById("input-queue-search");
  const btnPauseAll = document.getElementById("btn-pause-all");
  const btnResumeAll = document.getElementById("btn-resume-all");
  const selectGlobalLimit = document.getElementById("select-global-limit");
  const selectMaxConcurrent = document.getElementById("select-max-concurrent");
  const btnClearCompleted = document.getElementById("btn-clear-completed");
  const toastContainerEl = document.getElementById("toast-container");
  let currentMaxConcurrent = 3;
  let currentGlobalLimitBps = 0;
  let customGlobalLimitOption = null;
  let currentSchedule = { enabled: false, start_time: "23:00", stop_time: "07:00", in_window: null };
  let notificationsEnabled = localStorage.getItem("aether-notifications") === "true";

  // Modal Programador Horario
  const modalScheduler = document.getElementById("modal-scheduler");
  const btnCloseScheduler = document.getElementById("btn-close-scheduler");
  const btnCancelScheduler = document.getElementById("btn-cancel-scheduler");
  const formScheduler = document.getElementById("form-scheduler");
  const checkboxSchedulerEnabled = document.getElementById("checkbox-scheduler-enabled");
  const inputScheduleStart = document.getElementById("input-schedule-start");
  const inputScheduleStop = document.getElementById("input-schedule-stop");
  const schedulerStatusHintEl = document.getElementById("scheduler-status-hint");
  const btnSaveScheduler = document.getElementById("btn-save-scheduler");

  // Sparkline
  const sparklineLine = document.getElementById("sparkline-line");
  const sparklineArea = document.getElementById("sparkline-area");

  // Modal Nueva Descarga
  const modalNewDownload = document.getElementById("modal-new-download");
  const btnOpenModal = document.getElementById("btn-open-modal");
  const btnCloseModal = document.getElementById("btn-close-modal");
  const btnCancelModal = document.getElementById("btn-cancel-modal");
  const formNewDownload = document.getElementById("form-new-download");
  const btnSubmitDownload = document.getElementById("btn-submit-download");
  const btnSubmitDownloadLabel = document.getElementById("btn-submit-download-label");
  const tabModeSingle = document.getElementById("tab-mode-single");
  const tabModeBatch = document.getElementById("tab-mode-batch");
  const panelSingleUrl = document.getElementById("panel-single-url");
  const panelBatchUrls = document.getElementById("panel-batch-urls");
  const inputUrl = document.getElementById("input-url");
  const inputBatchUrls = document.getElementById("input-batch-urls");
  const batchUrlCountEl = document.getElementById("batch-url-count");
  const btnPasteBatch = document.getElementById("btn-paste-batch");
  const inputFilename = document.getElementById("input-filename");
  const inputDir = document.getElementById("input-dir");
  const quickFolders = document.getElementById("quick-folders");
  const selectThreads = document.getElementById("select-threads");
  const selectSpeedLimit = document.getElementById("select-speed-limit");
  const checkboxAutoCategorize = document.getElementById("checkbox-auto-categorize");
  const btnPaste = document.getElementById("btn-paste");

  // Modal Confirmación de Eliminación
  const modalDeleteDownload = document.getElementById("modal-delete-download");
  const btnCloseDeleteModal = document.getElementById("btn-close-delete-modal");
  const btnCancelDeleteModal = document.getElementById("btn-cancel-delete-modal");
  const deleteModalFilenameEl = document.getElementById("delete-modal-filename");
  const checkboxDeleteFileEl = document.getElementById("checkbox-delete-file");
  const btnConfirmDelete = document.getElementById("btn-confirm-delete");

  // --- 1. GESTOR DE TEMAS DIAL ---
  const rawSavedTheme = localStorage.getItem("aether-theme") || "obsidian";
  const savedTheme = ALLOWED_THEMES.has(rawSavedTheme) ? rawSavedTheme : "obsidian";
  document.documentElement.setAttribute("data-theme", savedTheme);
  updateDialButtons(savedTheme);

  document.querySelectorAll(".dial-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      const rawTheme = btn.dataset ? btn.dataset.setTheme : "obsidian";
      const theme = ALLOWED_THEMES.has(rawTheme) ? rawTheme : "obsidian";
      document.documentElement.setAttribute("data-theme", theme);
      localStorage.setItem("aether-theme", theme);
      updateDialButtons(theme);
    });
  });

  function updateDialButtons(currentTheme) {
    document.querySelectorAll(".dial-btn").forEach((btn) => {
      const isActive = btn.dataset && btn.dataset.setTheme === currentTheme;
      btn.classList.toggle("active", Boolean(isActive));
      btn.setAttribute("aria-pressed", isActive ? "true" : "false");
    });
  }

  // --- 2. SEGURIDAD & HELPERS DOM ---
  function safeStatusClass(status) {
    return ALLOWED_STATUSES.has(status) ? status : "initializing";
  }

  function safePercent(value) {
    const num = Number(value);
    if (!Number.isFinite(num)) return 0;
    return Math.max(0, Math.min(100, num));
  }

  function createSvgIcon(width, height, fill, stroke, strokeWidth, childrenSpecs) {
    const svgNs = "http://www.w3.org/2000/svg";
    const svg = document.createElementNS(svgNs, "svg");
    svg.setAttribute("width", String(width));
    svg.setAttribute("height", String(height));
    svg.setAttribute("viewBox", "0 0 24 24");
    svg.setAttribute("fill", fill);
    if (stroke) svg.setAttribute("stroke", stroke);
    if (strokeWidth != null) svg.setAttribute("stroke-width", String(strokeWidth));
    svg.setAttribute("aria-hidden", "true");
    childrenSpecs.forEach(([tag, attrs]) => {
      const child = document.createElementNS(svgNs, tag);
      Object.entries(attrs).forEach(([key, val]) => {
        child.setAttribute(key, String(val));
      });
      svg.appendChild(child);
    });
    return svg;
  }

  function removeNode(parent, child) {
    if (!child) return;
    if (typeof child.remove === "function") {
      child.remove();
    } else if (parent && typeof parent.removeChild === "function") {
      parent.removeChild(child);
    } else if (parent && Array.isArray(parent.children)) {
      parent.children = parent.children.filter((node) => node !== child);
    }
  }

  function placeChildAt(parent, child, index) {
    if (!parent || !child) return;
    const currentAtIndex = parent.children[index];
    if (currentAtIndex === child) return;
    if (typeof parent.insertBefore === "function") {
      parent.insertBefore(child, currentAtIndex || null);
      return;
    }
    if (Array.isArray(parent.children)) {
      const existingIdx = parent.children.indexOf(child);
      if (existingIdx !== -1) {
        parent.children.splice(existingIdx, 1);
      }
      parent.children.splice(Math.min(index, parent.children.length), 0, child);
      return;
    }
    parent.appendChild(child);
  }

  function setElementVisible(el, visible) {
    if (!el) return;
    if (visible) {
      el.hidden = false;
      if (typeof el.removeAttribute === "function") {
        el.removeAttribute("hidden");
      }
      el.style.display = "";
    } else {
      el.hidden = true;
      el.setAttribute("hidden", "");
      el.style.display = "none";
    }
  }

  function populateSelectOptions(selectEl, options) {
    selectEl.replaceChildren();
    options.forEach((opt) => {
      const option = document.createElement("option");
      option.value = opt.value;
      option.textContent = opt.label;
      if (opt.selected) {
        option.selected = true;
        selectEl.value = opt.value;
      }
      selectEl.appendChild(option);
    });
  }

  function upsertDownloadTask(task) {
    if (!task || !task.id) return false;
    const idx = downloads.findIndex((d) => d.id === task.id);
    if (idx !== -1) {
      downloads[idx] = task;
    } else {
      downloads.unshift(task);
    }
    return true;
  }

  async function apiRequest(url, options, fallbackError) {
    const resp = await fetch(url, options);
    const data = await resp.json().catch(() => ({}));
    const isHttpOk = resp && (resp.ok === undefined || resp.ok);
    if (!isHttpOk || !data || !data.success) {
      return { ok: false, error: (data && data.error) || fallbackError, data };
    }
    return { ok: true, error: null, data };
  }

  function wireClipboardPaste(buttonEl, targetInput, focusAfter = false) {
    if (!buttonEl || !targetInput) return;
    buttonEl.addEventListener("click", async () => {
      try {
        if (!navigator.clipboard || !navigator.clipboard.readText) {
          showToast("Portapapeles no disponible. Pega manualmente con Ctrl+V.", "warning");
          return;
        }
        const text = await navigator.clipboard.readText();
        if (text) {
          targetInput.value = text.trim();
          if (focusAfter && typeof targetInput.focus === "function") {
            targetInput.focus();
          }
        }
      } catch (_) {
        showToast("Por favor permite el acceso al portapapeles o pega con Ctrl+V.", "warning");
      }
    });
  }

  function wireQuickFolderSelect(selectEl, targetInput) {
    if (!selectEl || !targetInput) return;
    selectEl.addEventListener("change", () => {
      if (selectEl.value) {
        targetInput.value = selectEl.value;
      }
    });
  }

  function jsonParse(str) {
    return JSON.parse(str);
  }

  function formatBytes(bytes) {
    const num = Number(bytes);
    if (!Number.isFinite(num) || num <= 0) return "0 B";
    const k = 1024;
    const sizes = ["B", "KB", "MB", "GB", "TB"];
    const i = Math.min(sizes.length - 1, Math.floor(Math.log(num) / Math.log(k)));
    return parseFloat((num / Math.pow(k, i)).toFixed(2)) + " " + sizes[i];
  }

  function formatSpeed(bytesPerSec) {
    const num = Number(bytesPerSec);
    if (!Number.isFinite(num) || num <= 0) return { val: "0.0", unit: "KB/s" };
    const mb = num / (1024 * 1024);
    if (mb >= 1) {
      return { val: mb.toFixed(2), unit: "MB/s" };
    }
    const kb = num / 1024;
    return { val: kb.toFixed(1), unit: "KB/s" };
  }

  function formatEta(seconds) {
    if (seconds == null || !Number.isFinite(Number(seconds)) || Number(seconds) < 0) {
      return "Calculando...";
    }
    const secNum = Math.floor(Number(seconds));
    if (secNum === 0) return "Completado";
    const mins = Math.floor(secNum / 60);
    const secs = secNum % 60;
    if (mins >= 60) {
      const hours = Math.floor(mins / 60);
      return `ETA: ${hours}h ${mins % 60}m`;
    }
    return `ETA: ${mins}m ${secs}s`;
  }

  function formatTaskEtaText(task, safeStatus) {
    if (safeStatus === "completed") return "Completado";
    if (safeStatus === "queued") {
      const pos = Number(task.queue_position);
      return Number.isFinite(pos) && pos > 0 ? `En cola #${pos}` : "En cola";
    }
    if (safeStatus === "paused") return "Pausado";
    if (safeStatus === "error") return "Error";
    return formatEta(task.eta_seconds);
  }

  const CATEGORY_EXT_MAP = {
    ".mp4": "Videos", ".mkv": "Videos", ".webm": "Videos", ".mov": "Videos",
    ".avi": "Videos", ".flv": "Videos", ".m4v": "Videos", ".ts": "Videos",
    ".mp3": "Audio", ".flac": "Audio", ".wav": "Audio", ".ogg": "Audio",
    ".m4a": "Audio", ".opus": "Audio", ".aac": "Audio",
    ".zip": "Comprimidos", ".rar": "Comprimidos", ".7z": "Comprimidos",
    ".tar": "Comprimidos", ".gz": "Comprimidos", ".bz2": "Comprimidos",
    ".xz": "Comprimidos", ".zst": "Comprimidos",
    ".pdf": "Documentos", ".doc": "Documentos", ".docx": "Documentos",
    ".xls": "Documentos", ".xlsx": "Documentos", ".ppt": "Documentos",
    ".pptx": "Documentos", ".txt": "Documentos", ".epub": "Documentos",
    ".csv": "Documentos", ".md": "Documentos",
    ".exe": "Programas", ".msi": "Programas", ".dmg": "Programas",
    ".pkg": "Programas", ".deb": "Programas", ".rpm": "Programas",
    ".appimage": "Programas", ".iso": "Programas", ".apk": "Programas",
    ".png": "Imágenes", ".jpg": "Imágenes", ".jpeg": "Imágenes",
    ".webp": "Imágenes", ".gif": "Imágenes", ".svg": "Imágenes",
    ".avif": "Imágenes", ".bmp": "Imágenes",
  };

  function resolveTaskCategory(task) {
    if (task && typeof task.category === "string" && task.category.trim()) {
      return task.category.trim();
    }
    const name = task && typeof task.filename === "string" ? task.filename.trim().toLowerCase() : "";
    if (!name) return "";
    if (
      name.endsWith(".tar.gz") ||
      name.endsWith(".tar.xz") ||
      name.endsWith(".tar.bz2") ||
      name.endsWith(".tar.zst")
    ) {
      return "Comprimidos";
    }
    const dot = name.lastIndexOf(".");
    if (dot === -1) return "";
    return CATEGORY_EXT_MAP[name.slice(dot)] || "";
  }

  function categoryStyleKey(category) {
    switch (category) {
      case "Videos": return "cat-video";
      case "Audio": return "cat-audio";
      case "Comprimidos": return "cat-archive";
      case "Documentos": return "cat-document";
      case "Programas": return "cat-program";
      case "Imágenes": return "cat-image";
      default: return "cat-file";
    }
  }

  function createCategorySvg(catClass) {
    switch (catClass) {
      case "cat-video":
        return createSvgIcon(18, 18, "none", "currentColor", 1.9, [
          ["rect", { x: 2, y: 4, width: 20, height: 16, rx: 2 }],
          ["polygon", { points: "10 9 16 12 10 15 10 9" }],
        ]);
      case "cat-audio":
        return createSvgIcon(18, 18, "none", "currentColor", 1.9, [
          ["path", { d: "M9 18V5l12-2v13" }],
          ["circle", { cx: 6, cy: 18, r: 3 }],
          ["circle", { cx: 18, cy: 16, r: 3 }],
        ]);
      case "cat-archive":
        return createSvgIcon(18, 18, "none", "currentColor", 1.9, [
          ["path", { d: "M21 8v13H3V8" }],
          ["path", { d: "M1 3h22v5H1z" }],
          ["line", { x1: 10, y1: 12, x2: 14, y2: 12 }],
        ]);
      case "cat-document":
        return createSvgIcon(18, 18, "none", "currentColor", 1.9, [
          ["path", { d: "M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z" }],
          ["polyline", { points: "14 2 14 8 20 8" }],
          ["line", { x1: 8, y1: 13, x2: 16, y2: 13 }],
          ["line", { x1: 8, y1: 17, x2: 13, y2: 17 }],
        ]);
      case "cat-program":
        return createSvgIcon(18, 18, "none", "currentColor", 1.9, [
          ["rect", { x: 4, y: 4, width: 16, height: 16, rx: 2 }],
          ["polyline", { points: "9 10 12 12 9 14" }],
          ["line", { x1: 13, y1: 14, x2: 16, y2: 14 }],
        ]);
      case "cat-image":
        return createSvgIcon(18, 18, "none", "currentColor", 1.9, [
          ["rect", { x: 3, y: 3, width: 18, height: 18, rx: 2 }],
          ["circle", { cx: 8.5, cy: 8.5, r: 1.5 }],
          ["polyline", { points: "21 15 16 10 5 21" }],
        ]);
      default:
        return createSvgIcon(18, 18, "none", "currentColor", 1.9, [
          ["path", { d: "M13 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V9z" }],
          ["polyline", { points: "13 2 13 9 20 9" }],
        ]);
    }
  }

  function extractBatchUrls(rawText) {
    if (typeof rawText !== "string" || !rawText.trim()) return [];
    const lines = rawText.split(/\r?\n/);
    const result = [];
    const seen = new Set();
    for (const raw of lines) {
      const cleaned = raw.trim();
      if (!cleaned || !/^https?:\/\/\S+/.test(cleaned)) continue;
      if (seen.has(cleaned)) continue;
      seen.add(cleaned);
      result.push(cleaned);
    }
    return result;
  }

  function syncBatchUrlCount() {
    if (!batchUrlCountEl || !inputBatchUrls) return;
    const urls = extractBatchUrls(inputBatchUrls.value || "");
    const count = urls.length;
    batchUrlCountEl.textContent =
      count === 1
        ? "1 URL válida detectada"
        : `${count} URLs válidas detectadas`;
  }

  const GLOBAL_LIMIT_PRESET_VALUES = new Set(["0", "2097152", "5242880", "10485760", "26214400", "52428800"]);

  function syncMaxConcurrentSelect(value) {
    const parsed = parseInt(value, 10);
    if (!Number.isFinite(parsed) || parsed < 1 || parsed > 10) return;
    currentMaxConcurrent = parsed;
    if (selectMaxConcurrent && document.activeElement !== selectMaxConcurrent) {
      selectMaxConcurrent.value = String(parsed);
    }
  }

  function syncGlobalLimitSelect(value) {
    const parsed = parseInt(value, 10);
    if (!Number.isFinite(parsed) || parsed < 0) return;
    currentGlobalLimitBps = parsed;
    if (!selectGlobalLimit || document.activeElement === selectGlobalLimit) return;
    const limitStr = String(parsed);
    if (!GLOBAL_LIMIT_PRESET_VALUES.has(limitStr)) {
      const fmt = formatSpeed(parsed);
      if (!customGlobalLimitOption) {
        customGlobalLimitOption = document.createElement("option");
        selectGlobalLimit.appendChild(customGlobalLimitOption);
      }
      customGlobalLimitOption.value = limitStr;
      customGlobalLimitOption.textContent = `${fmt.val} ${fmt.unit} (Actual)`;
    } else if (customGlobalLimitOption) {
      removeNode(selectGlobalLimit, customGlobalLimitOption);
      customGlobalLimitOption = null;
    }
    selectGlobalLimit.value = limitStr;
  }

  function syncScheduleUI(schedule) {
    if (!schedule || typeof schedule !== "object") return;
    currentSchedule = {
      enabled: Boolean(schedule.enabled),
      start_time: typeof schedule.start_time === "string" ? schedule.start_time : "23:00",
      stop_time: typeof schedule.stop_time === "string" ? schedule.stop_time : "07:00",
      in_window: schedule.in_window == null ? null : Boolean(schedule.in_window),
    };
    if (btnOpenScheduler) {
      btnOpenScheduler.classList.toggle("is-scheduled", currentSchedule.enabled);
    }
    if (schedulerBtnLabelEl) {
      schedulerBtnLabelEl.textContent = currentSchedule.enabled
        ? `${currentSchedule.start_time}–${currentSchedule.stop_time}`
        : "Programar";
    }
    if (schedulerStatusHintEl) {
      if (currentSchedule.enabled) {
        schedulerStatusHintEl.textContent = currentSchedule.in_window
          ? `Horario activo ahora (${currentSchedule.start_time}–${currentSchedule.stop_time}). Las descargas están habilitadas.`
          : `Fuera de horario (${currentSchedule.start_time}–${currentSchedule.stop_time}). La cola se reanudará automáticamente a las ${currentSchedule.start_time}.`;
      } else {
        schedulerStatusHintEl.textContent =
          "Soporta ventanas nocturnas (ej. 23:00 a 07:00). Reanuda la cola al iniciar y pausa automáticamente al finalizar.";
      }
    }
  }

  function syncStatsUI(stats) {
    if (!stats || typeof stats !== "object" || !sessionStatsTextEl) return;
    const count = Math.max(0, Number(stats.completed_count) || 0);
    const totalBytes = Math.max(0, Number(stats.total_bytes_downloaded) || 0);
    const label = count === 1 ? "1 completada" : `${count} completadas`;
    sessionStatsTextEl.textContent = `${label} · ${formatBytes(totalBytes)}`;
  }

  function syncNotificationsButton() {
    if (!btnToggleNotifications) return;
    btnToggleNotifications.classList.toggle("active", notificationsEnabled);
    btnToggleNotifications.setAttribute("aria-pressed", notificationsEnabled ? "true" : "false");
    const label = notificationsEnabled
      ? "Notificaciones activadas (clic para silenciar)"
      : "Activar notificaciones al completar";
    btnToggleNotifications.title = label;
    btnToggleNotifications.setAttribute("aria-label", label);
  }

  function notifyTaskTransition(task) {
    if (!task || !task.id) return;
    const prev = previousTaskStatus.get(task.id);
    const next = task.status;
    previousTaskStatus.set(task.id, next);
    if (!notificationsEnabled) return;
    if (!prev || prev === next) return;
    if (!["initializing", "downloading", "queued"].includes(prev)) return;
    if (next !== "completed" && next !== "error") return;

    const name = task.filename || task.id;
    const title = next === "completed" ? "Descarga completada" : "Error en descarga";
    const body =
      next === "completed"
        ? `${name} (${formatBytes(task.total_size || task.bytes_downloaded)})`
        : `${name}: ${task.error_message || "Ocurrió un error"}`;

    showToast(`${title}: ${name}`, next === "completed" ? "success" : "error");
    try {
      if (typeof Notification !== "undefined" && Notification.permission === "granted") {
        new Notification(title, { body });
      }
    } catch (_) {}
  }

  syncNotificationsButton();

  if (btnToggleNotifications) {
    btnToggleNotifications.addEventListener("click", async () => {
      if (notificationsEnabled) {
        notificationsEnabled = false;
        localStorage.setItem("aether-notifications", "false");
        syncNotificationsButton();
        showToast("Notificaciones silenciadas.", "info");
        return;
      }
      if (typeof Notification !== "undefined" && Notification.permission === "default" && typeof Notification.requestPermission === "function") {
        try {
          const perm = await Notification.requestPermission();
          if (perm === "denied") {
            showToast("Permiso de notificaciones bloqueado en el navegador; se usarán avisos en pantalla.", "warning");
          }
        } catch (_) {}
      }
      notificationsEnabled = true;
      localStorage.setItem("aether-notifications", "true");
      syncNotificationsButton();
      showToast("Notificaciones activadas al completar descargas.", "success");
    });
  }

  // --- 3. NOTIFICACIONES TOAST ACCESIBLES ---
  function showToast(message, variant = "info", durationMs = 4500) {
    if (!toastContainerEl) return;
    const safeVariant = ALLOWED_TOAST_VARIANTS.has(variant) ? variant : "info";
    const toast = document.createElement("div");
    toast.className = safeVariant === "info" ? "toast" : `toast toast-${safeVariant}`;
    toast.setAttribute("role", safeVariant === "error" ? "alert" : "status");
    toast.textContent = message == null ? "" : String(message);

    toast.addEventListener("click", () => {
      removeNode(toastContainerEl, toast);
    });

    toastContainerEl.appendChild(toast);

    while (toastContainerEl.children.length > 5) {
      removeNode(toastContainerEl, toastContainerEl.children[0]);
    }

    if (durationMs > 0 && typeof setTimeout === "function") {
      setTimeout(() => {
        removeNode(toastContainerEl, toast);
      }, durationMs);
    }
  }

  // --- 4. ESTADO EN VIVO WEBSOCKET & SPARKLINE ---
  function updateLiveStatus(connected) {
    wsConnected = Boolean(connected);
    if (!liveIndicatorEl) return;
    liveIndicatorEl.classList.toggle("connected", wsConnected);
    liveIndicatorEl.classList.toggle("disconnected", !wsConnected);
    const titleText = wsConnected
      ? "Conectado en tiempo real con el motor Aether"
      : "Desconectado del motor. Reintentando...";
    liveIndicatorEl.title = titleText;
    liveIndicatorEl.setAttribute("title", titleText);
  }

  function populateQuickFoldersSelect(selectEl, folders) {
    if (!selectEl) return;
    const previousValue = selectEl.value || "";
    selectEl.replaceChildren();

    const placeholder = document.createElement("option");
    placeholder.value = "";
    placeholder.textContent = "Rutas rápidas...";
    selectEl.appendChild(placeholder);

    if (!Array.isArray(folders)) return;

    folders.forEach((folder) => {
      if (!folder || typeof folder !== "object") return;
      const path = typeof folder.path === "string" ? folder.path : "";
      const label = typeof folder.label === "string" && folder.label ? folder.label : path;
      if (!path) return;

      const option = document.createElement("option");
      option.value = path;
      option.textContent = label;
      selectEl.appendChild(option);
    });

    if (previousValue && folders.some((f) => f && f.path === previousValue)) {
      selectEl.value = previousValue;
    } else {
      selectEl.value = "";
    }
  }

  function refreshQuickFolderSelects() {
    populateQuickFoldersSelect(quickFolders, quickFoldersList);
    if (quickInlineRefs && quickInlineRefs.quickFoldersSelect) {
      populateQuickFoldersSelect(quickInlineRefs.quickFoldersSelect, quickFoldersList);
    }
  }

  function connectWebSocket() {
    if (reconnectTimer && typeof clearTimeout === "function") {
      clearTimeout(reconnectTimer);
      reconnectTimer = null;
    }
    const protocol = window.location.protocol === "https:" ? "wss:" : "ws:";
    const wsUrl = `${protocol}//${window.location.host}/ws`;

    ws = new WebSocket(wsUrl);

    ws.onopen = () => {
      updateLiveStatus(true);
      console.log("[Aether WS] Conectado al motor.");
    };

    ws.onmessage = (event) => {
      try {
        const msg = jsonParse(event.data);
        handleWsMessage(msg);
      } catch (e) {
        console.error("Error al procesar mensaje WS", e);
      }
    };

    ws.onclose = () => {
      updateLiveStatus(false);
      console.warn("[Aether WS] Desconectado. Reintentando en 2s...");
      if (!reconnectTimer && typeof setTimeout === "function") {
        reconnectTimer = setTimeout(() => {
          reconnectTimer = null;
          connectWebSocket();
        }, 2000);
      }
    };

    ws.onerror = (err) => {
      updateLiveStatus(false);
      console.error("[Aether WS] Error:", err);
      try {
        ws.close();
      } catch (_) {}
    };
  }

  function handleWsMessage(msg) {
    if (!msg || typeof msg !== "object") return;

    if (msg.type === "init") {
      downloads = Array.isArray(msg.downloads) ? msg.downloads : [];
      previousTaskStatus.clear();
      downloads.forEach((task) => {
        if (task && task.id) previousTaskStatus.set(task.id, task.status);
      });
      if (typeof msg.download_dir === "string" && msg.download_dir) {
        defaultDownloadDir = msg.download_dir;
        if (downloadDirTextEl) {
          downloadDirTextEl.textContent = msg.download_dir;
        }
        const preferredDir = localStorage.getItem("aether-dir") || defaultDownloadDir;
        if (inputDir && !inputDir.value) {
          inputDir.value = preferredDir;
        }
        if (quickInlineRefs && quickInlineRefs.dirInput && !quickInlineRefs.dirInput.value) {
          quickInlineRefs.dirInput.value = preferredDir;
        }
      }
      if (Array.isArray(msg.quick_folders)) {
        quickFoldersList = msg.quick_folders;
        refreshQuickFolderSelects();
      }
      if (msg.max_concurrent != null) {
        syncMaxConcurrentSelect(msg.max_concurrent);
      }
      if (msg.global_speed_limit_bps != null) {
        syncGlobalLimitSelect(msg.global_speed_limit_bps);
      }
      if (msg.schedule) {
        syncScheduleUI(msg.schedule);
      }
      if (msg.stats) {
        syncStatsUI(msg.stats);
      }
      renderAll();
    } else if (msg.type === "system_updated") {
      if (msg.max_concurrent != null) {
        syncMaxConcurrentSelect(msg.max_concurrent);
      }
      if (msg.global_speed_limit_bps != null) {
        syncGlobalLimitSelect(msg.global_speed_limit_bps);
      }
      if (msg.schedule) {
        syncScheduleUI(msg.schedule);
      }
      if (msg.stats) {
        syncStatsUI(msg.stats);
      }
    } else if (msg.type === "queue_reordered") {
      if (Array.isArray(msg.downloads)) {
        downloads = msg.downloads;
        renderAll();
      }
    } else if (msg.type === "task_added" || msg.type === "task_updated" || msg.type === "task_progress") {
      if (msg.task) {
        notifyTaskTransition(msg.task);
      }
      if (upsertDownloadTask(msg.task)) {
        renderAll();
      }
    } else if (msg.type === "task_removed") {
      downloads = downloads.filter((d) => d.id !== msg.task_id);
      previousTaskStatus.delete(msg.task_id);
      expandedTaskIds.delete(msg.task_id);
      if (pendingDeleteTaskId === msg.task_id) {
        closeDeleteModal();
      }
      renderAll();
    } else if (msg.type === "error") {
      showToast(msg.message || msg.error || "Error del servidor.", "error");
    }
  }

  function updateMetrics() {
    const activeTasks = downloads.filter((d) => d.status === "downloading");
    const totalSpeed = activeTasks.reduce((acc, d) => acc + (Number(d.speed_bps) || 0), 0);
    const totalConnections = activeTasks.reduce((acc, d) => acc + (Number(d.connections) || 0), 0);

    const speedFmt = formatSpeed(totalSpeed);
    if (totalSpeedEl) totalSpeedEl.textContent = speedFmt.val;
    if (totalSpeedUnitEl) totalSpeedUnitEl.textContent = speedFmt.unit;
    if (totalThreadsEl) totalThreadsEl.textContent = String(totalConnections);
    if (activeTasksLabelEl) {
      activeTasksLabelEl.textContent = `${activeTasks.length} ${activeTasks.length === 1 ? "descarga activa" : "descargas activas"}`;
    }
    if (downloadsCountEl) {
      downloadsCountEl.textContent = String(downloads.length);
    }

    speedHistory.shift();
    speedHistory.push(totalSpeed);

    if (document.hidden) {
      pendingSparklineRedraw = true;
      return;
    }
    drawSparkline();
  }

  function drawSparkline() {
    if (document.hidden) {
      pendingSparklineRedraw = true;
      return;
    }
    pendingSparklineRedraw = false;
    if (!sparklineLine || !sparklineArea) return;

    const max = Math.max(...speedHistory, 1024 * 1024);
    const width = 300;
    const height = 50;
    const step = width / (speedHistory.length - 1);

    const points = speedHistory.map((val, idx) => {
      const x = idx * step;
      const y = height - (val / max) * (height - 6) - 3;
      return `${x.toFixed(1)},${y.toFixed(1)}`;
    });

    const linePath = `M ${points.join(" L ")}`;
    const areaPath = `M 0,${height} L ${points.join(" L ")} L ${width},${height} Z`;

    sparklineLine.setAttribute("d", linePath);
    sparklineArea.setAttribute("d", areaPath);
  }

  document.addEventListener("visibilitychange", () => {
    if (!document.hidden && pendingSparklineRedraw) {
      drawSparkline();
    }
  });

  // --- 5. ENVÍO DE DESCARGAS (COMPARTIDO MODAL / INLINE) ---
  async function submitDownloadRequest({
    url,
    threads,
    speedLimit,
    filename,
    customDir,
    autoCategorize = false,
    submitBtn,
    onSuccess,
  }) {
    const trimmedUrl = (url || "").trim();
    if (!trimmedUrl) return;

    const parsedThreads = parseInt(threads, 10);
    const parsedLimit = parseInt(speedLimit, 10);
    const cleanFilename = (filename || "").trim();
    const cleanDir = (customDir || "").trim();

    if (cleanDir) {
      localStorage.setItem("aether-dir", cleanDir);
      if (inputDir) inputDir.value = cleanDir;
    }

    if (submitBtn) submitBtn.disabled = true;

    try {
      const payload = {
        url: trimmedUrl,
        threads: Number.isFinite(parsedThreads) ? parsedThreads : 8,
        filename: cleanFilename,
        dir: cleanDir,
        speed_limit_bps: Number.isFinite(parsedLimit) && parsedLimit >= 0 ? parsedLimit : 0,
      };
      if (autoCategorize) {
        payload.auto_categorize = true;
      }
      const result = await apiRequest(
        "/api/downloads",
        {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(payload),
        },
        "No se pudo iniciar la descarga."
      );
      if (result.ok && result.data && result.data.success) {
        if (result.data.duplicate_of) {
          showToast("Aviso: ya existe una descarga similar en la cola.", "warning");
        }
        if (typeof onSuccess === "function") onSuccess(result.data);
      } else {
        showToast(result.error || "No se pudo iniciar la descarga.", "error");
      }
    } catch (err) {
      showToast("Error al conectar con el servidor: " + err.message, "error");
    } finally {
      if (submitBtn) submitBtn.disabled = false;
    }
  }

  async function submitBatchDownloadRequest({
    rawUrlsText,
    threads,
    speedLimit,
    customDir,
    autoCategorize = false,
    submitBtn,
    onSuccess,
  }) {
    const urls = extractBatchUrls(rawUrlsText);
    if (urls.length === 0) {
      showToast("Introduce al menos una URL HTTP o HTTPS válida (una por línea).", "warning");
      return;
    }

    const parsedThreads = parseInt(threads, 10);
    const parsedLimit = parseInt(speedLimit, 10);
    const cleanDir = (customDir || "").trim();

    if (cleanDir) {
      localStorage.setItem("aether-dir", cleanDir);
      if (inputDir) inputDir.value = cleanDir;
    }

    if (submitBtn) submitBtn.disabled = true;

    try {
      const result = await apiRequest(
        "/api/downloads/batch",
        {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            urls,
            threads: Number.isFinite(parsedThreads) ? parsedThreads : 8,
            dir: cleanDir,
            speed_limit_bps: Number.isFinite(parsedLimit) && parsedLimit >= 0 ? parsedLimit : 0,
            auto_categorize: Boolean(autoCategorize),
          }),
        },
        "No se pudo iniciar el lote de descargas."
      );
      if (result.ok && result.data && result.data.success) {
        const addedCount = Array.isArray(result.data.added) ? result.data.added.length : urls.length;
        const skippedCount = Array.isArray(result.data.skipped) ? result.data.skipped.length : 0;
        const skippedNote = skippedCount > 0 ? ` (${skippedCount} omitidas)` : "";
        showToast(
          addedCount === 1
            ? `Se añadió 1 descarga al lote${skippedNote}.`
            : `Se añadieron ${addedCount} descargas al lote${skippedNote}.`,
          "success"
        );
        if (typeof onSuccess === "function") onSuccess(result.data);
      } else {
        showToast(result.error || "No se pudo iniciar el lote de descargas.", "error");
      }
    } catch (err) {
      showToast("Error al conectar con el servidor: " + err.message, "error");
    } finally {
      if (submitBtn) submitBtn.disabled = false;
    }
  }

  // --- 6. ESTADO VACÍO ACCIONABLE (#form-quick-download) ---
  function createQuickEmptyCard() {
    const card = document.createElement("div");
    card.className = "quick-empty-card glass-card";

    const header = document.createElement("div");
    header.className = "quick-empty-header";

    const headerText = document.createElement("div");
    const heading = document.createElement("h3");
    heading.textContent = "No hay descargas activas";
    const desc = document.createElement("p");
    desc.textContent =
      "Pega un enlace directo para acelerar tu descarga con segmentación concurrente.";
    headerText.appendChild(heading);
    headerText.appendChild(desc);
    header.appendChild(headerText);

    const form = document.createElement("form");
    form.id = "form-quick-download";
    form.className = "quick-form";

    const mainRow = document.createElement("div");
    mainRow.className = "quick-form-row";

    const urlInput = document.createElement("input");
    urlInput.type = "url";
    urlInput.id = "quick-url";
    urlInput.placeholder = "https://servidor.com/archivo-pesado.iso";
    urlInput.required = true;
    urlInput.setAttribute("required", "");
    urlInput.setAttribute("autocomplete", "off");

    const pasteBtn = document.createElement("button");
    pasteBtn.type = "button";
    pasteBtn.id = "btn-quick-paste";
    pasteBtn.className = "btn-secondary";
    pasteBtn.title = "Pegar del portapapeles";
    pasteBtn.textContent = "Pegar";

    const submitBtn = document.createElement("button");
    submitBtn.type = "submit";
    submitBtn.className = "btn-primary glow-button";
    submitBtn.appendChild(
      createSvgIcon(16, 16, "none", "currentColor", 2, [
        ["polygon", { points: "13 2 3 14 12 14 11 22 21 10 12 10 13 2" }],
      ])
    );
    const submitLabel = document.createElement("span");
    submitLabel.textContent = "Descargar";
    submitBtn.appendChild(submitLabel);

    mainRow.appendChild(urlInput);
    mainRow.appendChild(pasteBtn);
    mainRow.appendChild(submitBtn);

    const advancedDetails = document.createElement("details");
    advancedDetails.className = "quick-advanced";

    const advancedSummary = document.createElement("summary");
    advancedSummary.textContent = "Opciones avanzadas (hilos, límite y carpeta)";
    advancedDetails.appendChild(advancedSummary);

    const advancedGrid = document.createElement("div");
    advancedGrid.className = "quick-advanced-grid";

    // Hilos
    const threadsGroup = document.createElement("div");
    threadsGroup.className = "form-group";
    const threadsLabel = document.createElement("label");
    threadsLabel.setAttribute("for", "quick-threads");
    threadsLabel.textContent = "Hilos Paralelos";
    const threadsSelect = document.createElement("select");
    threadsSelect.id = "quick-threads";
    threadsSelect.className = "custom-select";
    populateSelectOptions(threadsSelect, THREAD_OPTIONS);
    threadsGroup.appendChild(threadsLabel);
    threadsGroup.appendChild(threadsSelect);

    // Límite
    const limitGroup = document.createElement("div");
    limitGroup.className = "form-group";
    const limitLabel = document.createElement("label");
    limitLabel.setAttribute("for", "quick-speed-limit");
    limitLabel.textContent = "Límite de Ancho de Banda";
    const limitSelect = document.createElement("select");
    limitSelect.id = "quick-speed-limit";
    limitSelect.className = "custom-select";
    populateSelectOptions(limitSelect, SPEED_LIMIT_OPTIONS);
    limitGroup.appendChild(limitLabel);
    limitGroup.appendChild(limitSelect);

    // Nombre
    const filenameGroup = document.createElement("div");
    filenameGroup.className = "form-group";
    const filenameLabel = document.createElement("label");
    filenameLabel.setAttribute("for", "quick-filename");
    filenameLabel.textContent = "Nombre Personalizado (Opcional)";
    const filenameInput = document.createElement("input");
    filenameInput.type = "text";
    filenameInput.id = "quick-filename";
    filenameInput.placeholder = "Detectar automáticamente";
    filenameGroup.appendChild(filenameLabel);
    filenameGroup.appendChild(filenameInput);

    // Carpeta
    const dirGroup = document.createElement("div");
    dirGroup.className = "form-group";
    const dirLabel = document.createElement("label");
    dirLabel.setAttribute("for", "quick-dir");
    dirLabel.textContent = "Carpeta de Destino";
    const dirRow = document.createElement("div");
    dirRow.className = "input-with-action";
    const dirInput = document.createElement("input");
    dirInput.type = "text";
    dirInput.id = "quick-dir";
    dirInput.placeholder = "Carpeta de destino predeterminada";
    dirInput.value = localStorage.getItem("aether-dir") || defaultDownloadDir || "";

    const quickFoldersInline = document.createElement("select");
    quickFoldersInline.id = "quick-folders-inline";
    quickFoldersInline.className = "custom-select quick-folders-select";
    quickFoldersInline.setAttribute("aria-label", "Rutas rápidas");
    populateQuickFoldersSelect(quickFoldersInline, quickFoldersList);

    dirRow.appendChild(dirInput);
    dirRow.appendChild(quickFoldersInline);
    dirGroup.appendChild(dirLabel);
    dirGroup.appendChild(dirRow);

    advancedGrid.appendChild(threadsGroup);
    advancedGrid.appendChild(limitGroup);
    advancedGrid.appendChild(filenameGroup);
    advancedGrid.appendChild(dirGroup);
    advancedDetails.appendChild(advancedGrid);

    form.appendChild(mainRow);
    form.appendChild(advancedDetails);

    card.appendChild(header);
    card.appendChild(form);

    // Listeners inline
    wireClipboardPaste(pasteBtn, urlInput, true);
    wireQuickFolderSelect(quickFoldersInline, dirInput);

    form.addEventListener("submit", async (e) => {
      e.preventDefault();
      await submitDownloadRequest({
        url: urlInput.value,
        threads: threadsSelect.value,
        speedLimit: limitSelect.value,
        filename: filenameInput.value,
        customDir: dirInput.value,
        submitBtn,
        onSuccess: () => {
          urlInput.value = "";
          filenameInput.value = "";
        },
      });
    });

    quickInlineRefs = {
      card,
      form,
      urlInput,
      threadsSelect,
      limitSelect,
      filenameInput,
      dirInput,
      quickFoldersSelect: quickFoldersInline,
      submitBtn,
    };

    return card;
  }

  // --- 7. RENDERIZADO INCREMENTAL DE FILAS & DRAWER INLINE ---
  function syncLimitSelectOptions(refs, taskLimit) {
    const limitStr = String(taskLimit);
    const hasCustom = !ROW_LIMIT_PRESET_VALUES.has(limitStr);

    if (hasCustom) {
      const fmt = formatSpeed(taskLimit);
      const customLabel = `${fmt.val} ${fmt.unit} (Actual)`;
      if (!refs.customLimitOption) {
        const opt = document.createElement("option");
        refs.customLimitOption = opt;
        refs.limitSelect.appendChild(opt);
      }
      refs.customLimitOption.value = limitStr;
      refs.customLimitOption.textContent = customLabel;
    } else if (refs.customLimitOption) {
      removeNode(refs.limitSelect, refs.customLimitOption);
      refs.customLimitOption = null;
    }

    refs.limitSelect.value = limitStr;
  }

  function updateSegmentBand(refs, task) {
    const segments = Array.isArray(task.segments) ? task.segments : [];
    refs.segmentMeta.textContent = `${segments.length} ${segments.length === 1 ? "hilo" : "hilos"} · ${
      task.supports_range ? "Paralelo Concurrente" : "Stream Lineal"
    }`;

    refs.segmentBand.hidden = segments.length === 0;
    refs.segmentLegend.hidden = segments.length === 0;
    if (refs.segmentCells.length !== segments.length) {
      refs.segmentBand.replaceChildren();
      refs.segmentCells = [];
      for (let i = 0; i < segments.length; i += 1) {
        const cell = document.createElement("div");
        cell.className = "segment-band-cell";
        const fill = document.createElement("div");
        fill.className = "segment-band-fill";
        cell.appendChild(fill);
        refs.segmentBand.appendChild(cell);
        refs.segmentCells.push({ cell, fill });
      }
    }

    segments.forEach((seg, idx) => {
      const { cell, fill } = refs.segmentCells[idx];
      const segStatus = safeStatusClass(seg.status);
      const segProgress = safePercent(seg.progress);
      const segTotal = Math.max(1, Number(seg.total) || 1);
      const statusSuffix = segStatus === "initializing" ? "" : ` ${segStatus}`;

      cell.className = `segment-band-cell${statusSuffix}`;
      cell.style.flexGrow = String(segTotal);
      fill.style.width = `${segProgress}%`;

      const segTitle = `Hilo #${Number(seg.id) + 1}: ${segProgress}% (${segStatus})`;
      cell.title = segTitle;
      cell.setAttribute("aria-label", segTitle);
    });

    // Lista colapsable de rangos de bytes
    refs.rangesSummary.textContent = `Rangos de bytes por hilo (${segments.length})`;
    if (refs.rangeItems.length !== segments.length) {
      refs.rangesList.replaceChildren();
      refs.rangeItems = [];
      for (let i = 0; i < segments.length; i += 1) {
        const item = document.createElement("div");
        item.className = "row-range-item";
        const left = document.createElement("span");
        const right = document.createElement("span");
        item.appendChild(left);
        item.appendChild(right);
        refs.rangesList.appendChild(item);
        refs.rangeItems.push({ item, left, right });
      }
    }

    segments.forEach((seg, idx) => {
      const { left, right } = refs.rangeItems[idx];
      const segStatus = safeStatusClass(seg.status);
      const speedFmt = formatSpeed(seg.speed_bps);
      const speedText =
        Number(seg.speed_bps) > 0
          ? `${speedFmt.val} ${speedFmt.unit}`
          : segStatus === "completed"
          ? "Listo"
          : "0 KB/s";
      const downloaded = Math.max(
        0,
        (Number(seg.current_byte) || 0) - (Number(seg.start_byte) || 0)
      );
      left.textContent = `#${Number(seg.id) + 1} · ${speedText}`;
      right.textContent = `${formatBytes(downloaded)} / ${formatBytes(seg.total)}`;
    });
  }

  function createTaskRow(task) {
    const taskId = String(task.id || "");

    const card = document.createElement("div");
    card.className = "download-item-card glass-card";
    card.dataset.taskId = taskId;

    // Resumen superior
    const summary = document.createElement("div");
    summary.className = "item-summary";

    const fileIconEl = document.createElement("div");
    fileIconEl.className = "item-file-icon cat-file";
    fileIconEl.setAttribute("aria-hidden", "true");

    const itemMain = document.createElement("div");
    itemMain.className = "item-main";

    const titleRow = document.createElement("div");
    titleRow.className = "item-title-row";

    const filenameEl = document.createElement("span");
    filenameEl.className = "item-filename";

    const badgeEl = document.createElement("span");
    badgeEl.className = "item-badge";

    titleRow.appendChild(filenameEl);
    titleRow.appendChild(badgeEl);

    const metaEl = document.createElement("div");
    metaEl.className = "item-meta font-mono";

    const sizeSpan = document.createElement("span");
    const speedSpan = document.createElement("span");
    const progressSpan = document.createElement("span");
    const etaSpan = document.createElement("span");
    const connSpan = document.createElement("span");

    metaEl.appendChild(sizeSpan);
    metaEl.appendChild(speedSpan);
    metaEl.appendChild(progressSpan);
    metaEl.appendChild(etaSpan);
    metaEl.appendChild(connSpan);

    const trackEl = document.createElement("div");
    trackEl.className = "item-progress-track";

    const fillEl = document.createElement("div");
    fillEl.className = "item-progress-fill";
    trackEl.appendChild(fillEl);

    itemMain.appendChild(titleRow);
    itemMain.appendChild(metaEl);
    itemMain.appendChild(trackEl);

    // Acciones
    const actionsEl = document.createElement("div");
    actionsEl.className = "item-actions";

    const queueOrderGroup = document.createElement("div");
    queueOrderGroup.className = "row-queue-order";
    setElementVisible(queueOrderGroup, false);

    const moveUpBtn = document.createElement("button");
    moveUpBtn.type = "button";
    moveUpBtn.className = "btn-icon btn-queue-move";
    moveUpBtn.setAttribute("data-action", "move-up");
    moveUpBtn.title = "Subir prioridad en la cola";
    moveUpBtn.setAttribute("aria-label", "Subir prioridad en la cola");
    moveUpBtn.appendChild(
      createSvgIcon(13, 13, "none", "currentColor", 2.2, [
        ["polyline", { points: "18 15 12 9 6 15" }],
      ])
    );

    const moveDownBtn = document.createElement("button");
    moveDownBtn.type = "button";
    moveDownBtn.className = "btn-icon btn-queue-move";
    moveDownBtn.setAttribute("data-action", "move-down");
    moveDownBtn.title = "Bajar prioridad en la cola";
    moveDownBtn.setAttribute("aria-label", "Bajar prioridad en la cola");
    moveDownBtn.appendChild(
      createSvgIcon(13, 13, "none", "currentColor", 2.2, [
        ["polyline", { points: "6 9 12 15 18 9" }],
      ])
    );

    queueOrderGroup.appendChild(moveUpBtn);
    queueOrderGroup.appendChild(moveDownBtn);

    const openItemFolderBtn = document.createElement("button");
    openItemFolderBtn.type = "button";
    openItemFolderBtn.className = "btn-icon btn-open-item-folder";
    openItemFolderBtn.setAttribute("data-action", "open-item-folder");
    openItemFolderBtn.title = "Abrir carpeta del archivo";
    openItemFolderBtn.setAttribute("aria-label", "Abrir carpeta del archivo");
    openItemFolderBtn.appendChild(
      createSvgIcon(14, 14, "none", "currentColor", 2, [
        ["path", { d: "M22 19a2 2 0 0 1-2 2H4a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h5l2 3h9a2 2 0 0 1 2 2z" }],
      ])
    );
    setElementVisible(openItemFolderBtn, false);

    const pauseBtn = document.createElement("button");
    pauseBtn.type = "button";
    pauseBtn.className = "btn-icon";

    const detailsBtn = document.createElement("button");
    detailsBtn.type = "button";
    detailsBtn.className = "btn-details";
    detailsBtn.setAttribute("aria-expanded", "false");
    detailsBtn.textContent = "Detalles ▾";

    const deleteBtn = document.createElement("button");
    deleteBtn.type = "button";
    deleteBtn.className = "btn-icon btn-danger";
    deleteBtn.title = "Eliminar descarga";
    deleteBtn.setAttribute("aria-label", "Eliminar descarga");
    deleteBtn.appendChild(
      createSvgIcon(14, 14, "none", "currentColor", 2, [
        ["line", { x1: 18, y1: 6, x2: 6, y2: 18 }],
        ["line", { x1: 6, y1: 6, x2: 18, y2: 18 }],
      ])
    );

    actionsEl.appendChild(pauseBtn);
    actionsEl.appendChild(queueOrderGroup);
    actionsEl.appendChild(openItemFolderBtn);
    actionsEl.appendChild(detailsBtn);
    actionsEl.appendChild(deleteBtn);

    summary.appendChild(fileIconEl);
    summary.appendChild(itemMain);
    summary.appendChild(actionsEl);

    // Banner de error inline
    const errorBanner = document.createElement("div");
    errorBanner.className = "item-error-banner";
    errorBanner.setAttribute("role", "alert");
    setElementVisible(errorBanner, false);

    // Drawer inline expandible
    const drawer = document.createElement("div");
    drawer.className = "row-details-drawer";
    setElementVisible(drawer, false);

    const drawerToolbar = document.createElement("div");
    drawerToolbar.className = "row-drawer-toolbar";

    const drawerUrl = document.createElement("span");
    drawerUrl.className = "row-drawer-url font-mono";

    const drawerActions = document.createElement("div");
    drawerActions.className = "row-drawer-actions";

    const copyUrlBtn = document.createElement("button");
    copyUrlBtn.type = "button";
    copyUrlBtn.className = "btn-secondary row-copy-url";
    copyUrlBtn.setAttribute("data-action", "copy-url");
    copyUrlBtn.textContent = "Copiar enlace";

    const toggleRefreshBtn = document.createElement("button");
    toggleRefreshBtn.type = "button";
    toggleRefreshBtn.className = "btn-secondary row-refresh-toggle";
    toggleRefreshBtn.setAttribute("data-action", "toggle-refresh-link");
    toggleRefreshBtn.textContent = "Actualizar enlace";
    setElementVisible(toggleRefreshBtn, false);

    const limitGroup = document.createElement("div");
    limitGroup.className = "row-limit-group";
    const limitLabel = document.createElement("label");
    rowSeq += 1;
    const limitSelectId = `row-limit-${rowSeq}`;
    limitLabel.setAttribute("for", limitSelectId);
    limitLabel.textContent = "Límite:";

    const limitSelect = document.createElement("select");
    limitSelect.id = limitSelectId;
    limitSelect.className = "row-limit-select";
    limitSelect.setAttribute("aria-label", "Límite de velocidad en vivo");
    populateSelectOptions(limitSelect, ROW_LIMIT_OPTIONS);

    limitGroup.appendChild(limitLabel);
    limitGroup.appendChild(limitSelect);

    drawerToolbar.appendChild(drawerUrl);
    drawerActions.appendChild(copyUrlBtn);
    drawerActions.appendChild(toggleRefreshBtn);
    drawerActions.appendChild(limitGroup);
    drawerToolbar.appendChild(drawerActions);

    // Sección inline para actualizar enlace caducado (pausado/error)
    const refreshBox = document.createElement("div");
    refreshBox.className = "row-refresh-box";
    setElementVisible(refreshBox, false);

    const refreshInput = document.createElement("input");
    refreshInput.type = "url";
    refreshInput.className = "row-refresh-input";
    refreshInput.placeholder = "https://nuevo-enlace-firmado.com/archivo";
    refreshInput.setAttribute("aria-label", "Nuevo enlace de descarga");

    const refreshSubmitBtn = document.createElement("button");
    refreshSubmitBtn.type = "button";
    refreshSubmitBtn.className = "btn-primary row-refresh-submit";
    refreshSubmitBtn.setAttribute("data-action", "submit-refresh-link");
    refreshSubmitBtn.textContent = "Reanudar";

    refreshBox.appendChild(refreshInput);
    refreshBox.appendChild(refreshSubmitBtn);

    // Sección inline para verificar checksum SHA-256 / MD5 (completadas)
    const checksumBox = document.createElement("div");
    checksumBox.className = "row-checksum-box";
    setElementVisible(checksumBox, false);

    const checksumRow = document.createElement("div");
    checksumRow.className = "row-checksum-controls";

    const checksumInput = document.createElement("input");
    checksumInput.type = "text";
    checksumInput.className = "row-checksum-input font-mono";
    checksumInput.placeholder = "Pegar SHA-256 o MD5 esperado (opcional)";
    checksumInput.setAttribute("aria-label", "Hash esperado SHA-256 o MD5");

    const checksumBtn = document.createElement("button");
    checksumBtn.type = "button";
    checksumBtn.className = "btn-secondary row-checksum-btn";
    checksumBtn.setAttribute("data-action", "verify-checksum");
    checksumBtn.textContent = "Verificar SHA-256";

    checksumRow.appendChild(checksumInput);
    checksumRow.appendChild(checksumBtn);

    const checksumResult = document.createElement("div");
    checksumResult.className = "checksum-result font-mono";
    checksumResult.setAttribute("role", "status");
    setElementVisible(checksumResult, false);

    checksumBox.appendChild(checksumRow);
    checksumBox.appendChild(checksumResult);

    const bandHeader = document.createElement("div");
    bandHeader.className = "segment-band-header";
    const bandTitle = document.createElement("span");
    bandTitle.className = "segment-band-title";
    bandTitle.textContent = "Banda Segmentada";
    const segmentMeta = document.createElement("span");
    segmentMeta.className = "font-mono";
    bandHeader.appendChild(bandTitle);
    bandHeader.appendChild(segmentMeta);

    const segmentBand = document.createElement("div");
    segmentBand.className = "segment-band";
    segmentBand.setAttribute("role", "group");
    segmentBand.setAttribute("aria-label", "Progreso de segmentos paralelos");

    const segmentLegend = document.createElement("ul");
    segmentLegend.className = "segment-legend";
    segmentLegend.setAttribute("aria-label", "Estados de los segmentos");
    SEGMENT_LEGEND.forEach(([status, label]) => {
      const item = document.createElement("li");
      const swatch = document.createElement("span");
      swatch.className = `segment-legend-swatch segment-band-cell ${status}`;
      swatch.setAttribute("aria-hidden", "true");
      const fill = document.createElement("span");
      fill.className = "segment-band-fill";
      swatch.appendChild(fill);
      const text = document.createElement("span");
      text.textContent = label;
      item.appendChild(swatch);
      item.appendChild(text);
      segmentLegend.appendChild(item);
    });

    const rangesDetails = document.createElement("details");
    rangesDetails.className = "row-ranges-details";
    const rangesSummary = document.createElement("summary");
    rangesSummary.textContent = "Rangos de bytes por hilo (0)";
    const rangesList = document.createElement("div");
    rangesList.className = "row-ranges-list font-mono";
    rangesDetails.appendChild(rangesSummary);
    rangesDetails.appendChild(rangesList);

    drawer.appendChild(drawerToolbar);
    drawer.appendChild(refreshBox);
    drawer.appendChild(checksumBox);
    drawer.appendChild(bandHeader);
    drawer.appendChild(segmentBand);
    drawer.appendChild(segmentLegend);
    drawer.appendChild(rangesDetails);

    card.appendChild(summary);
    card.appendChild(errorBanner);
    card.appendChild(drawer);

    const refs = {
      taskId,
      currentStatus: safeStatusClass(task.status),
      lastFilename: task.filename || "",
      lastPauseIsDownloading: null,
      lastCategoryKey: null,
      lastTask: task,
      card,
      fileIconEl,
      filenameEl,
      badgeEl,
      sizeSpan,
      speedSpan,
      progressSpan,
      etaSpan,
      connSpan,
      fillEl,
      queueOrderGroup,
      moveUpBtn,
      moveDownBtn,
      openItemFolderBtn,
      pauseBtn,
      detailsBtn,
      deleteBtn,
      errorBanner,
      drawer,
      drawerUrl,
      copyUrlBtn,
      toggleRefreshBtn,
      refreshBox,
      refreshInput,
      refreshSubmitBtn,
      refreshOpen: false,
      checksumBox,
      checksumInput,
      checksumBtn,
      checksumResult,
      lastChecksumStatus: null,
      limitSelect,
      customLimitOption: null,
      segmentMeta,
      segmentBand,
      segmentLegend,
      segmentCells: [],
      rangesDetails,
      rangesSummary,
      rangesList,
      rangeItems: [],
      drawerInitialized: false,
    };

    moveUpBtn.addEventListener("click", (e) => {
      e.stopPropagation();
      moveQueuedTask(refs.taskId, "up");
    });

    moveDownBtn.addEventListener("click", (e) => {
      e.stopPropagation();
      moveQueuedTask(refs.taskId, "down");
    });

    openItemFolderBtn.addEventListener("click", async (e) => {
      e.stopPropagation();
      const targetDir = (refs.lastTask && refs.lastTask.output_dir) || defaultDownloadDir;
      try {
        const result = await apiRequest(
          "/api/system/open-folder",
          {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ dir: targetDir }),
          },
          "No se pudo abrir la carpeta del archivo."
        );
        if (!result.ok) {
          showToast(result.error, "error");
        }
      } catch (err) {
        showToast("Error al abrir la carpeta: " + err.message, "error");
      }
    });

    pauseBtn.addEventListener("click", (e) => {
      e.stopPropagation();
      togglePause(refs.taskId, refs.currentStatus);
    });

    detailsBtn.addEventListener("click", (e) => {
      e.stopPropagation();
      if (expandedTaskIds.has(refs.taskId)) {
        expandedTaskIds.delete(refs.taskId);
      } else {
        expandedTaskIds.add(refs.taskId);
      }
      const latestTask = downloads.find((d) => d.id === refs.taskId) || refs.lastTask;
      if (latestTask) {
        updateTaskRow(refs, latestTask);
      }
    });

    deleteBtn.addEventListener("click", (e) => {
      e.stopPropagation();
      openDeleteModal(refs.taskId, refs.lastFilename);
    });

    copyUrlBtn.addEventListener("click", async () => {
      const url = refs.lastTask.url;
      if (typeof url !== "string" || !url) return;
      try {
        await navigator.clipboard.writeText(url);
        showToast("Enlace copiado.", "success");
      } catch (_) {
        const selection = window.getSelection?.();
        if (selection) {
          const range = document.createRange();
          range.selectNodeContents(drawerUrl);
          selection.removeAllRanges();
          selection.addRange(range);
          showToast("Pulsa Ctrl+C para copiar el enlace seleccionado.", "warning");
        } else {
          showToast("Selecciona el enlace y pulsa Ctrl+C para copiarlo.", "warning");
        }
      }
    });

    limitSelect.addEventListener("change", async () => {
      const parsedVal = parseInt(limitSelect.value, 10);
      const limitBps = Number.isFinite(parsedVal) && parsedVal >= 0 ? parsedVal : 0;
      try {
        const result = await apiRequest(
          `/api/downloads/${encodeURIComponent(refs.taskId)}/limit`,
          {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ limit_bps: limitBps }),
          },
          "No se pudo actualizar el límite de velocidad."
        );
        if (!result.ok) {
          showToast(result.error, "error");
          syncLimitSelectOptions(
            refs,
            Math.max(0, Number(refs.lastTask && refs.lastTask.speed_limit_bps) || 0)
          );
        } else {
          const speedFmt = formatSpeed(limitBps);
          showToast(
            limitBps === 0
              ? "Límite de velocidad eliminado (Ilimitado)."
              : `Límite actualizado a ${speedFmt.val} ${speedFmt.unit}.`,
            "success"
          );
        }
      } catch (err) {
        showToast("Error al actualizar límite: " + err.message, "error");
        syncLimitSelectOptions(
          refs,
          Math.max(0, Number(refs.lastTask && refs.lastTask.speed_limit_bps) || 0)
        );
      }
    });

    toggleRefreshBtn.addEventListener("click", () => {
      refs.refreshOpen = !refs.refreshOpen;
      setElementVisible(refreshBox, refs.refreshOpen);
      if (refs.refreshOpen && !refreshInput.value && typeof refs.lastTask.url === "string") {
        refreshInput.value = refs.lastTask.url;
      }
      if (refs.refreshOpen && typeof refreshInput.focus === "function") {
        refreshInput.focus();
      }
    });

    refreshSubmitBtn.addEventListener("click", async () => {
      const nextUrl = (refreshInput.value || "").trim();
      if (!/^https?:\/\//.test(nextUrl)) {
        showToast("Introduce una URL HTTP o HTTPS válida.", "warning");
        return;
      }
      refreshSubmitBtn.disabled = true;
      try {
        const result = await apiRequest(
          `/api/downloads/${encodeURIComponent(refs.taskId)}/refresh-link`,
          {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ url: nextUrl }),
          },
          "No se pudo actualizar el enlace de descarga."
        );
        if (!result.ok) {
          showToast(result.error, "error");
        } else {
          refs.refreshOpen = false;
          setElementVisible(refreshBox, false);
          showToast("Enlace actualizado. Reanudando descarga.", "success");
        }
      } catch (err) {
        showToast("Error al actualizar enlace: " + err.message, "error");
      } finally {
        refreshSubmitBtn.disabled = false;
      }
    });

    checksumBtn.addEventListener("click", async () => {
      const expected = (checksumInput.value || "").trim();
      checksumBtn.disabled = true;
      try {
        const result = await apiRequest(
          `/api/downloads/${encodeURIComponent(refs.taskId)}/verify`,
          {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ expected }),
          },
          "No se pudo verificar la integridad del archivo."
        );
        if (!result.ok) {
          refs.lastChecksumStatus = "mismatch";
          checksumResult.className = "checksum-result font-mono mismatch";
          checksumResult.textContent = result.error;
          setElementVisible(checksumResult, true);
          showToast(result.error, "error");
          return;
        }
        const algoLabel = String(result.data.algorithm || "sha256").toUpperCase();
        const actualHash = String(result.data.actual || "");
        if (result.data.matches === true) {
          refs.lastChecksumStatus = "match";
          checksumResult.className = "checksum-result font-mono match";
          checksumResult.textContent = `✔ Coincide (${algoLabel}): ${actualHash}`;
          showToast(`${algoLabel} verificado correctamente.`, "success");
        } else if (result.data.matches === false) {
          refs.lastChecksumStatus = "mismatch";
          checksumResult.className = "checksum-result font-mono mismatch";
          checksumResult.textContent = `✕ No coincide (${algoLabel}): ${actualHash}`;
          showToast(`El hash ${algoLabel} no coincide.`, "error");
        } else {
          refs.lastChecksumStatus = "computed";
          checksumResult.className = "checksum-result font-mono";
          checksumResult.textContent = `${algoLabel}: ${actualHash}`;
        }
        setElementVisible(checksumResult, true);
      } catch (err) {
        showToast("Error al verificar checksum: " + err.message, "error");
      } finally {
        checksumBtn.disabled = false;
      }
    });

    updateTaskRow(refs, task);
    return refs;
  }

  function updateTaskRow(refs, task) {
    const safeStatus = safeStatusClass(task.status);
    const taskProgress = safePercent(task.progress);
    const speedFmt = formatSpeed(task.speed_bps);
    const isExpanded = expandedTaskIds.has(refs.taskId);
    const isDownloading = safeStatus === "downloading";

    refs.currentStatus = safeStatus;
    refs.lastFilename = task.filename || "";
    refs.lastTask = task;

    refs.card.classList.toggle("expanded", isExpanded);
    refs.card.classList.toggle("is-active", isDownloading);

    const category = resolveTaskCategory(task);
    const catKey = categoryStyleKey(category);
    if (refs.lastCategoryKey !== catKey) {
      refs.fileIconEl.className = `item-file-icon ${catKey}`;
      refs.fileIconEl.replaceChildren(createCategorySvg(catKey));
      refs.fileIconEl.title = category || "Archivo";
      refs.lastCategoryKey = catKey;
    }

    refs.filenameEl.textContent = task.filename || "Descargando...";
    refs.badgeEl.className = `item-badge badge-${safeStatus}`;
    refs.badgeEl.textContent = task.status || safeStatus;

    refs.sizeSpan.textContent = `${formatBytes(task.bytes_downloaded)} / ${
      Number(task.total_size) > 0 ? formatBytes(task.total_size) : "?"
    }`;
    refs.speedSpan.textContent =
      Number(task.speed_bps) > 0 ? `${speedFmt.val} ${speedFmt.unit}` : "";
    refs.progressSpan.textContent = `${taskProgress}%`;
    refs.etaSpan.textContent = formatTaskEtaText(task, safeStatus);
    refs.connSpan.textContent = `${Number(task.connections) || 0} hilos`;

    refs.fillEl.className = `item-progress-fill fill-${safeStatus}`;
    refs.fillEl.style.width = `${taskProgress}%`;

    setElementVisible(refs.queueOrderGroup, safeStatus === "queued");
    setElementVisible(refs.openItemFolderBtn, safeStatus === "completed");

    if (refs.lastPauseIsDownloading !== isDownloading) {
      refs.pauseBtn.replaceChildren(
        isDownloading
          ? createSvgIcon(14, 14, "currentColor", null, null, [
              ["rect", { x: 6, y: 4, width: 4, height: 16 }],
              ["rect", { x: 14, y: 4, width: 4, height: 16 }],
            ])
          : createSvgIcon(14, 14, "currentColor", null, null, [
              ["polygon", { points: "5 3 19 12 5 21 5 3" }],
            ])
      );
      const pauseLabel = isDownloading ? "Pausar descarga" : "Reanudar descarga";
      refs.pauseBtn.title = pauseLabel;
      refs.pauseBtn.setAttribute("aria-label", pauseLabel);
      refs.lastPauseIsDownloading = isDownloading;
    }
    refs.pauseBtn.disabled = safeStatus === "completed";

    refs.detailsBtn.classList.toggle("expanded", isExpanded);
    refs.detailsBtn.setAttribute("aria-expanded", isExpanded ? "true" : "false");
    refs.detailsBtn.textContent = isExpanded ? "Ocultar ▴" : "Detalles ▾";

    const hasErrorBanner =
      safeStatus === "error" &&
      typeof task.error_message === "string" &&
      task.error_message.trim().length > 0;
    if (hasErrorBanner) {
      refs.errorBanner.textContent = task.error_message;
      setElementVisible(refs.errorBanner, true);
    } else {
      refs.errorBanner.textContent = "";
      setElementVisible(refs.errorBanner, false);
    }

    setElementVisible(refs.drawer, isExpanded);
    const url = typeof task.url === "string" ? task.url : "";
    if (refs.drawerUrl.textContent !== url) refs.drawerUrl.textContent = url;
    refs.copyUrlBtn.disabled = !url;

    const canRefreshLink = safeStatus === "paused" || safeStatus === "error";
    setElementVisible(refs.toggleRefreshBtn, canRefreshLink);
    if (!canRefreshLink) {
      refs.refreshOpen = false;
      setElementVisible(refs.refreshBox, false);
    }

    const canVerify = safeStatus === "completed";
    setElementVisible(refs.checksumBox, canVerify);
    if (canVerify && !refs.lastChecksumStatus && typeof task.sha256 === "string" && task.sha256) {
      refs.checksumResult.className = "checksum-result font-mono";
      refs.checksumResult.textContent = `SHA256: ${task.sha256}`;
      setElementVisible(refs.checksumResult, true);
    }

    const taskLimit = Math.max(0, Number(task.speed_limit_bps) || 0);
    if (document.activeElement !== refs.limitSelect) {
      syncLimitSelectOptions(refs, taskLimit);
    }

    if (isExpanded || !refs.drawerInitialized) {
      updateSegmentBand(refs, task);
      refs.drawerInitialized = true;
    }
  }

  function syncDownloadsList() {
    if (!downloadsListEl) return;

    if (downloads.length > 0 && emptyStateCard) {
      removeNode(downloadsListEl, emptyStateCard);
      emptyStateCard = null;
      quickInlineRefs = null;
    }

    const activeIds = new Set(downloads.map((d) => String(d.id || "")));
    for (const [taskId, refs] of rowMap.entries()) {
      if (!activeIds.has(taskId)) {
        removeNode(downloadsListEl, refs.card);
        rowMap.delete(taskId);
      }
    }

    downloads.forEach((task, index) => {
      const taskId = String(task.id || "");
      let refs = rowMap.get(taskId);
      if (!refs) {
        refs = createTaskRow(task);
        rowMap.set(taskId, refs);
      } else {
        updateTaskRow(refs, task);
      }
      placeChildAt(downloadsListEl, refs.card, index);
    });

    if (downloads.length === 0 && !emptyStateCard) {
      emptyStateCard = createQuickEmptyCard();
      downloadsListEl.appendChild(emptyStateCard);
    }
  }

  function syncQueueControls() {
    let hasMatches = false;
    let hasCompleted = false;
    let hasPausable = false;
    let hasResumable = false;
    const query = searchQuery;

    for (const { card, lastTask } of rowMap.values()) {
      const status = lastTask.status;
      const matchesFilter = queueFilter === "active"
        ? ACTIVE_QUEUE_STATUSES.has(status)
        : queueFilter === "all" || status === queueFilter;
      let matchesSearch = true;
      if (query) {
        const haystack = [
          lastTask.filename || "",
          lastTask.url || "",
          resolveTaskCategory(lastTask),
          status || "",
        ].join(" ").toLowerCase();
        matchesSearch = haystack.includes(query);
      }
      const visible = matchesFilter && matchesSearch;
      const hidden = !visible;
      if (card.hidden !== hidden) card.hidden = hidden;
      hasMatches ||= visible;
      hasCompleted ||= status === "completed";
      hasPausable ||= (status === "downloading" || status === "initializing" || status === "queued");
      hasResumable ||= (status === "paused" || status === "error");
    }
    const isFiltering = queueFilter !== "all" || Boolean(query);
    if (emptyStateCard) emptyStateCard.hidden = isFiltering;
    if (queueFilterEmptyEl) queueFilterEmptyEl.hidden = !isFiltering || hasMatches;
    if (btnClearCompleted) btnClearCompleted.disabled = clearingCompleted || !hasCompleted;
    if (btnPauseAll) btnPauseAll.disabled = bulkActionRunning || !hasPausable;
    if (btnResumeAll) btnResumeAll.disabled = bulkActionRunning || !hasResumable;
  }

  if (inputQueueSearch) {
    inputQueueSearch.addEventListener("input", () => {
      searchQuery = (inputQueueSearch.value || "").trim().toLowerCase();
      syncQueueControls();
    });
  }

  async function runBulkQueueAction(action) {
    if (bulkActionRunning) return;
    bulkActionRunning = true;
    syncQueueControls();
    const isPause = action === "pause-all";
    try {
      const result = await apiRequest(
        `/api/downloads/${action}`,
        { method: "POST" },
        isPause
          ? "No se pudieron pausar las descargas."
          : "No se pudieron reanudar las descargas."
      );
      if (!result.ok) {
        showToast(result.error, "error");
      } else {
        const count = Number(result.data && result.data.count) || 0;
        if (count > 0) {
          showToast(
            isPause
              ? (count === 1 ? "Se pausó 1 descarga." : `Se pausaron ${count} descargas.`)
              : (count === 1 ? "Se reanudó 1 descarga." : `Se reanudaron ${count} descargas.`),
            "success"
          );
        }
      }
    } catch (err) {
      showToast("Error de conexión con el servidor: " + err.message, "error");
    } finally {
      bulkActionRunning = false;
      syncQueueControls();
    }
  }

  async function moveQueuedTask(taskId, direction) {
    try {
      const result = await apiRequest(
        `/api/downloads/${encodeURIComponent(taskId)}/move`,
        {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ direction }),
        },
        "No se pudo reordenar la cola."
      );
      if (!result.ok) {
        showToast(result.error, "error");
      }
    } catch (err) {
      showToast("Error al reordenar la cola: " + err.message, "error");
    }
  }

  if (btnPauseAll) {
    btnPauseAll.addEventListener("click", () => runBulkQueueAction("pause-all"));
  }
  if (btnResumeAll) {
    btnResumeAll.addEventListener("click", () => runBulkQueueAction("resume-all"));
  }

  queueFilterButtons.forEach((button) => {
    button.addEventListener("click", () => {
      queueFilter = button.dataset.filter;
      queueFilterButtons.forEach((chip) => {
        chip.setAttribute("aria-pressed", String(chip === button));
      });
      syncQueueControls();
    });
  });

  if (selectGlobalLimit) {
    selectGlobalLimit.addEventListener("change", async () => {
      const parsed = parseInt(selectGlobalLimit.value, 10);
      const nextVal = Number.isFinite(parsed) && parsed >= 0 ? parsed : 0;
      try {
        const result = await apiRequest(
          "/api/system/config",
          {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ global_speed_limit_bps: nextVal }),
          },
          "No se pudo actualizar el límite global de velocidad."
        );
        if (!result.ok) {
          showToast(result.error, "error");
          syncGlobalLimitSelect(currentGlobalLimitBps);
        } else {
          currentGlobalLimitBps = Number(result.data.global_speed_limit_bps) || 0;
          const fmt = formatSpeed(currentGlobalLimitBps);
          showToast(
            currentGlobalLimitBps === 0
              ? "Límite global eliminado (Ilimitado)."
              : `Límite global fijado en ${fmt.val} ${fmt.unit}.`,
            "success"
          );
        }
      } catch (err) {
        showToast("Error al actualizar límite global: " + err.message, "error");
        syncGlobalLimitSelect(currentGlobalLimitBps);
      }
    });
  }

  if (selectMaxConcurrent) {
    selectMaxConcurrent.addEventListener("change", async () => {
      const parsed = parseInt(selectMaxConcurrent.value, 10);
      const nextVal = Number.isFinite(parsed) && parsed >= 1 && parsed <= 10 ? parsed : 3;
      try {
        const result = await apiRequest(
          "/api/system/config",
          {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ max_concurrent: nextVal }),
          },
          "No se pudo actualizar el límite de descargas simultáneas."
        );
        if (!result.ok) {
          showToast(result.error, "error");
          selectMaxConcurrent.value = String(currentMaxConcurrent);
        } else {
          currentMaxConcurrent = Number(result.data.max_concurrent) || nextVal;
          showToast(`Máximo de descargas simultáneas: ${currentMaxConcurrent}.`, "success");
        }
      } catch (err) {
        showToast("Error al actualizar configuración: " + err.message, "error");
        selectMaxConcurrent.value = String(currentMaxConcurrent);
      }
    });
  }

  function renderAll() {
    updateMetrics();
    syncDownloadsList();
    syncQueueControls();
  }

  // --- 8. ACCIONES DE CONTROL ---
  function deleteDownload(id, deleteFile = false) {
    return apiRequest(
      `/api/downloads/${encodeURIComponent(id)}?delete_file=${deleteFile}`,
      { method: "DELETE" },
      "No se pudo eliminar la descarga."
    );
  }

  if (btnClearCompleted) {
    btnClearCompleted.addEventListener("click", async () => {
      if (clearingCompleted) return;
      const completed = downloads.filter((task) => task.status === "completed");
      if (completed.length === 0) return;
      clearingCompleted = true;
      syncQueueControls();

      const removedIds = new Set();
      try {
        await Promise.all(completed.map(async ({ id }) => {
          try {
            const result = await deleteDownload(id);
            if (result.ok) removedIds.add(id);
          } catch (_) {
            // Las descargas que fallen quedan en la cola para reintentar.
          }
        }));
        const remaining = downloads.filter((task) => !removedIds.has(task.id));
        if (remaining.length !== downloads.length) {
          removedIds.forEach((id) => expandedTaskIds.delete(String(id)));
          downloads = remaining;
          renderAll();
        }

        const removed = removedIds.size;
        const failed = completed.length - removed;
        if (removed > 0) {
          showToast(
            removed === 1 ? "Se quitó 1 descarga completada de la cola." :
              `Se quitaron ${removed} descargas completadas de la cola.`,
            "success"
          );
        }
        if (failed > 0) {
          showToast(
            failed === 1 ? "No se pudo quitar 1 descarga de la cola." :
              `No se pudieron quitar ${failed} descargas de la cola.`,
            "error"
          );
        }
      } finally {
        clearingCompleted = false;
        syncQueueControls();
      }
    });
  }

  async function togglePause(taskId, status) {
    const action = status === "downloading" ? "pause" : "resume";
    const fallbackError = `No se pudo ${action === "pause" ? "pausar" : "reanudar"} la descarga.`;
    try {
      const result = await apiRequest(
        `/api/downloads/${encodeURIComponent(taskId)}/${action}`,
        { method: "POST" },
        fallbackError
      );
      if (!result.ok) {
        showToast(result.error, "error");
      }
    } catch (e) {
      console.error(`Error al ${action} descarga`, e);
      showToast("Error de conexión con el servidor.", "error");
    }
  }

  // --- 9. ABRIR CARPETA DE DESCARGAS ---
  if (btnOpenFolder) {
    btnOpenFolder.addEventListener("click", async () => {
      try {
        const result = await apiRequest(
          "/api/system/open-folder",
          {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ dir: defaultDownloadDir }),
          },
          "No se pudo abrir la carpeta de descargas."
        );
        if (!result.ok) {
          showToast(result.error, "error");
        }
      } catch (err) {
        showToast("Error al abrir la carpeta: " + err.message, "error");
      }
    });
  }

  function restoreModalFocus() {
    if (
      lastFocusedBeforeModal &&
      lastFocusedBeforeModal.isConnected !== false &&
      typeof lastFocusedBeforeModal.focus === "function"
    ) {
      lastFocusedBeforeModal.focus();
    }
    lastFocusedBeforeModal = null;
  }

  // --- 10. MODAL CONFIRMACIÓN DE ELIMINACIÓN ---
  function openDeleteModal(taskId, filename) {
    pendingDeleteTaskId = taskId;
    if (deleteModalFilenameEl) {
      deleteModalFilenameEl.textContent = filename || taskId;
    }
    if (checkboxDeleteFileEl) {
      checkboxDeleteFileEl.checked = false;
    }
    if (modalDeleteDownload) {
      lastFocusedBeforeModal = document.activeElement || null;
      modalDeleteDownload.classList.add("open");
    }
    if (btnCancelDeleteModal && typeof btnCancelDeleteModal.focus === "function") {
      btnCancelDeleteModal.focus();
    }
  }

  function closeDeleteModal() {
    if (modalDeleteDownload) {
      modalDeleteDownload.classList.remove("open");
    }
    pendingDeleteTaskId = null;
    if (checkboxDeleteFileEl) {
      checkboxDeleteFileEl.checked = false;
    }
    restoreModalFocus();
  }

  if (btnCloseDeleteModal) {
    btnCloseDeleteModal.addEventListener("click", closeDeleteModal);
  }
  if (btnCancelDeleteModal) {
    btnCancelDeleteModal.addEventListener("click", closeDeleteModal);
  }
  if (modalDeleteDownload) {
    modalDeleteDownload.addEventListener("click", (e) => {
      if (e.target === modalDeleteDownload) closeDeleteModal();
    });
  }

  if (btnConfirmDelete) {
    btnConfirmDelete.addEventListener("click", async () => {
      if (!pendingDeleteTaskId) return;
      const taskId = pendingDeleteTaskId;
      const deleteFile = Boolean(checkboxDeleteFileEl && checkboxDeleteFileEl.checked);
      btnConfirmDelete.disabled = true;
      try {
        const result = await deleteDownload(taskId, deleteFile);
        if (!result.ok) {
          showToast(result.error, "error");
        } else {
          closeDeleteModal();
        }
      } catch (err) {
        showToast("Error al eliminar la descarga: " + err.message, "error");
      } finally {
        btnConfirmDelete.disabled = false;
      }
    });
  }

  // --- 11. MODAL NUEVA DESCARGA (ÚNICO + LOTE) ---
  if (checkboxAutoCategorize) {
    checkboxAutoCategorize.checked = localStorage.getItem("aether-auto-categorize") === "true";
    checkboxAutoCategorize.addEventListener("change", () => {
      localStorage.setItem("aether-auto-categorize", checkboxAutoCategorize.checked ? "true" : "false");
    });
  }

  function setModalMode(mode) {
    modalMode = mode === "batch" ? "batch" : "single";
    const isBatch = modalMode === "batch";
    if (tabModeSingle) {
      tabModeSingle.classList.toggle("active", !isBatch);
      tabModeSingle.setAttribute("aria-selected", String(!isBatch));
    }
    if (tabModeBatch) {
      tabModeBatch.classList.toggle("active", isBatch);
      tabModeBatch.setAttribute("aria-selected", String(isBatch));
    }
    setElementVisible(panelSingleUrl, !isBatch);
    setElementVisible(panelBatchUrls, isBatch);
    if (inputUrl) {
      inputUrl.required = !isBatch;
      if (isBatch && typeof inputUrl.removeAttribute === "function") {
        inputUrl.removeAttribute("required");
      } else if (!isBatch) {
        inputUrl.setAttribute("required", "");
      }
    }
    if (btnSubmitDownloadLabel) {
      btnSubmitDownloadLabel.textContent = isBatch ? "Acelerar Lote" : "Acelerar y Descargar";
    }
    if (isBatch) {
      syncBatchUrlCount();
    }
  }

  if (tabModeSingle) {
    tabModeSingle.addEventListener("click", () => {
      setModalMode("single");
      inputUrl?.focus();
    });
  }
  if (tabModeBatch) {
    tabModeBatch.addEventListener("click", () => {
      setModalMode("batch");
      inputBatchUrls?.focus();
    });
  }
  if (inputBatchUrls) {
    inputBatchUrls.addEventListener("input", syncBatchUrlCount);
  }
  if (btnPasteBatch && inputBatchUrls) {
    btnPasteBatch.addEventListener("click", async () => {
      try {
        if (!navigator.clipboard || !navigator.clipboard.readText) {
          showToast("Portapapeles no disponible. Pega manualmente con Ctrl+V.", "warning");
          return;
        }
        const text = await navigator.clipboard.readText();
        if (text) {
          const existing = (inputBatchUrls.value || "").trim();
          inputBatchUrls.value = existing ? `${existing}\n${text.trim()}` : text.trim();
          syncBatchUrlCount();
          inputBatchUrls.focus();
        }
      } catch (_) {
        showToast("Por favor permite el acceso al portapapeles o pega con Ctrl+V.", "warning");
      }
    });
  }

  function openNewModal(pastedUrl = "", mode = "single") {
    lastFocusedBeforeModal = document.activeElement || null;
    modalNewDownload?.classList.add("open");
    setModalMode(mode);
    if (inputDir && !inputDir.value) {
      inputDir.value = localStorage.getItem("aether-dir") || defaultDownloadDir;
    }
    if (mode === "batch") {
      if (pastedUrl && inputBatchUrls) {
        inputBatchUrls.value = pastedUrl;
        syncBatchUrlCount();
      }
      const focusTarget = pastedUrl && btnSubmitDownload && !btnSubmitDownload.disabled
        ? btnSubmitDownload
        : inputBatchUrls;
      focusTarget?.focus();
      return;
    }
    if (pastedUrl && inputUrl) inputUrl.value = pastedUrl;
    const focusTarget = pastedUrl && btnSubmitDownload && !btnSubmitDownload.disabled
      ? btnSubmitDownload
      : inputUrl;
    focusTarget?.focus();
  }

  function closeNewModal() {
    if (modalNewDownload) {
      modalNewDownload.classList.remove("open");
    }
    restoreModalFocus();
  }

  if (btnOpenModal) {
    btnOpenModal.addEventListener("click", () => {
      openNewModal("", "single");
      if (navigator.clipboard && navigator.clipboard.readText && inputUrl) {
        const originalValue = inputUrl.value;
        navigator.clipboard
          .readText()
          .then((text) => {
            const trimmed = text ? text.trim() : "";
            const batchUrls = extractBatchUrls(trimmed);
            if (batchUrls.length >= 2 && document.activeElement === inputUrl && inputUrl.value === originalValue) {
              setModalMode("batch");
              if (inputBatchUrls) {
                inputBatchUrls.value = batchUrls.join("\n");
                syncBatchUrlCount();
              }
              return;
            }
            if (document.activeElement === inputUrl && inputUrl.value === originalValue &&
                /^https?:\/\//.test(trimmed)) {
              inputUrl.value = trimmed;
            }
          })
          .catch(() => {});
      }
    });
  }

  document.addEventListener("paste", (e) => {
    const focused = document.activeElement;
    if (e.defaultPrevented || focused?.isContentEditable ||
        ["INPUT", "TEXTAREA", "SELECT"].includes(focused?.tagName?.toUpperCase()) ||
        modalNewDownload?.classList.contains("open") ||
        modalDeleteDownload?.classList.contains("open") ||
        modalScheduler?.classList.contains("open")) return;

    const rawText = e.clipboardData?.getData("text").trim();
    if (!rawText || !modalNewDownload || !inputUrl) return;
    const batchUrls = extractBatchUrls(rawText);
    if (batchUrls.length >= 2 && inputBatchUrls) {
      e.preventDefault();
      openNewModal(batchUrls.join("\n"), "batch");
      return;
    }
    if (!/^https?:\/\//.test(rawText)) return;
    e.preventDefault();
    openNewModal(rawText, "single");
  });

  if (btnCloseModal) btnCloseModal.addEventListener("click", closeNewModal);
  if (btnCancelModal) btnCancelModal.addEventListener("click", closeNewModal);
  if (modalNewDownload) {
    modalNewDownload.addEventListener("click", (e) => {
      if (e.target === modalNewDownload) closeNewModal();
    });
  }

  wireClipboardPaste(btnPaste, inputUrl, false);
  wireQuickFolderSelect(quickFolders, inputDir);

  if (formNewDownload) {
    formNewDownload.addEventListener("submit", async (e) => {
      e.preventDefault();
      const autoCategorize = Boolean(checkboxAutoCategorize && checkboxAutoCategorize.checked);
      if (modalMode === "batch") {
        await submitBatchDownloadRequest({
          rawUrlsText: inputBatchUrls ? inputBatchUrls.value : "",
          threads: selectThreads ? selectThreads.value : "8",
          speedLimit: selectSpeedLimit ? selectSpeedLimit.value : "0",
          customDir: inputDir ? inputDir.value : "",
          autoCategorize,
          submitBtn: btnSubmitDownload,
          onSuccess: () => {
            closeNewModal();
            if (inputBatchUrls) {
              inputBatchUrls.value = "";
              syncBatchUrlCount();
            }
          },
        });
        return;
      }
      await submitDownloadRequest({
        url: inputUrl ? inputUrl.value : "",
        threads: selectThreads ? selectThreads.value : "8",
        speedLimit: selectSpeedLimit ? selectSpeedLimit.value : "0",
        filename: inputFilename ? inputFilename.value : "",
        customDir: inputDir ? inputDir.value : "",
        autoCategorize,
        submitBtn: btnSubmitDownload,
        onSuccess: () => {
          closeNewModal();
          if (inputUrl) inputUrl.value = "";
          if (inputFilename) inputFilename.value = "";
        },
      });
    });
  }

  // --- 12. MODAL PROGRAMADOR HORARIO (SCHEDULER) ---
  function openSchedulerModal() {
    lastFocusedBeforeModal = document.activeElement || null;
    if (checkboxSchedulerEnabled) checkboxSchedulerEnabled.checked = Boolean(currentSchedule.enabled);
    if (inputScheduleStart) inputScheduleStart.value = currentSchedule.start_time || "23:00";
    if (inputScheduleStop) inputScheduleStop.value = currentSchedule.stop_time || "07:00";
    modalScheduler?.classList.add("open");
    (checkboxSchedulerEnabled || inputScheduleStart)?.focus();
  }

  function closeSchedulerModal() {
    if (modalScheduler) {
      modalScheduler.classList.remove("open");
    }
    restoreModalFocus();
  }

  if (btnOpenScheduler) btnOpenScheduler.addEventListener("click", openSchedulerModal);
  if (btnCloseScheduler) btnCloseScheduler.addEventListener("click", closeSchedulerModal);
  if (btnCancelScheduler) btnCancelScheduler.addEventListener("click", closeSchedulerModal);
  if (modalScheduler) {
    modalScheduler.addEventListener("click", (e) => {
      if (e.target === modalScheduler) closeSchedulerModal();
    });
  }

  if (formScheduler) {
    formScheduler.addEventListener("submit", async (e) => {
      e.preventDefault();
      const enabled = Boolean(checkboxSchedulerEnabled && checkboxSchedulerEnabled.checked);
      const startTime = (inputScheduleStart && inputScheduleStart.value) || "23:00";
      const stopTime = (inputScheduleStop && inputScheduleStop.value) || "07:00";
      if (btnSaveScheduler) btnSaveScheduler.disabled = true;
      try {
        const result = await apiRequest(
          "/api/system/schedule",
          {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({
              enabled,
              start_time: startTime,
              stop_time: stopTime,
            }),
          },
          "No se pudo guardar el programador horario."
        );
        if (!result.ok) {
          showToast(result.error, "error");
        } else {
          if (result.data && result.data.schedule) {
            syncScheduleUI(result.data.schedule);
          }
          closeSchedulerModal();
          showToast(
            enabled
              ? `Programador activo (${startTime}–${stopTime}).`
              : "Programador desactivado.",
            "success"
          );
        }
      } catch (err) {
        showToast("Error al guardar programador: " + err.message, "error");
      } finally {
        if (btnSaveScheduler) btnSaveScheduler.disabled = false;
      }
    });
  }

  // Hotkeys: Escape para cerrar modales o limpiar búsqueda, / para buscar, Ctrl/Cmd+N nueva descarga
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape") {
      if (modalScheduler && modalScheduler.classList.contains("open")) {
        e.preventDefault();
        closeSchedulerModal();
        return;
      }
      if (modalDeleteDownload && modalDeleteDownload.classList.contains("open")) {
        e.preventDefault();
        closeDeleteModal();
        return;
      }
      if (modalNewDownload && modalNewDownload.classList.contains("open")) {
        e.preventDefault();
        closeNewModal();
        return;
      }
      if (inputQueueSearch && document.activeElement === inputQueueSearch && inputQueueSearch.value) {
        e.preventDefault();
        inputQueueSearch.value = "";
        searchQuery = "";
        syncQueueControls();
        return;
      }
    }
    if (
      e.key === "/" &&
      !e.ctrlKey &&
      !e.metaKey &&
      !e.altKey &&
      inputQueueSearch &&
      !(modalNewDownload && modalNewDownload.classList.contains("open")) &&
      !(modalDeleteDownload && modalDeleteDownload.classList.contains("open")) &&
      !(modalScheduler && modalScheduler.classList.contains("open"))
    ) {
      const focused = document.activeElement;
      const inEditable =
        focused?.isContentEditable ||
        ["INPUT", "TEXTAREA", "SELECT"].includes(focused?.tagName?.toUpperCase());
      if (!inEditable) {
        e.preventDefault();
        inputQueueSearch.focus();
        return;
      }
    }
    if ((e.ctrlKey || e.metaKey) && e.key && e.key.toLowerCase() === "n") {
      e.preventDefault();
      if (btnOpenModal) btnOpenModal.click();
    }
  });

  // Inicializar estado visual y WebSocket
  updateLiveStatus(false);
  downloadsListEl?.querySelector(".empty-state")?.remove();
  syncDownloadsList();
  syncQueueControls();
  connectWebSocket();
});
