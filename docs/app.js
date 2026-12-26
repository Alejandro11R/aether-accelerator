(() => {
  "use strict";

  const ALLOWED_THEMES = new Set(["obsidian", "cyber", "oled"]);
  const RELEASE_API = "https://api.github.com/repos/Alejandro11R/aether-accelerator/releases/latest";

  const FALLBACK_RELEASE = {
    tag: "v1.5.0",
    url: "https://github.com/Alejandro11R/aether-accelerator/releases/tag/v1.5.0",
    assets: {
      linux: {
        label: "Linux x64",
        size: "23.9 MB",
        url: "https://github.com/Alejandro11R/aether-accelerator/releases/download/v1.5.0/aether-linux-x64",
      },
      windows: {
        label: "Windows x64",
        size: "10.5 MB",
        url: "https://github.com/Alejandro11R/aether-accelerator/releases/download/v1.5.0/aether-windows-x64.exe",
      },
      macos: {
        label: "macOS ARM64",
        size: "9.7 MB",
        url: "https://github.com/Alejandro11R/aether-accelerator/releases/download/v1.5.0/aether-macos-arm64",
      },
      extension: {
        label: "Extensión MV3",
        size: "13.4 KB",
        url: "https://github.com/Alejandro11R/aether-accelerator/releases/download/v1.5.0/aether-extension-v1.5.0.zip",
      },
    },
  };

  let releaseState = JSON.parse(JSON.stringify(FALLBACK_RELEASE));

  // --- 1. Toasts accesibles (DOM puro) ---
  const toastContainer = document.getElementById("toast-container");
  function showToast(message) {
    if (!toastContainer) return;
    const el = document.createElement("div");
    el.className = "toast";
    el.setAttribute("role", "status");
    el.textContent = message;
    toastContainer.appendChild(el);
    window.setTimeout(() => {
      if (el.parentNode) el.parentNode.removeChild(el);
    }, 2600);
  }

  // --- 2. Selector de temas Static-Glass ---
  const dialButtons = document.querySelectorAll(".dial-btn");
  function applyTheme(theme) {
    const safeTheme = ALLOWED_THEMES.has(theme) ? theme : "obsidian";
    document.documentElement.setAttribute("data-theme", safeTheme);
    try {
      localStorage.setItem("aether-site-theme", safeTheme);
    } catch (_) {}
    dialButtons.forEach((btn) => {
      const active = btn.dataset.setTheme === safeTheme;
      btn.classList.toggle("active", active);
      btn.setAttribute("aria-pressed", String(active));
    });
  }

  let initialTheme = "obsidian";
  try {
    initialTheme = localStorage.getItem("aether-site-theme") || "obsidian";
  } catch (_) {}
  applyTheme(initialTheme);

  dialButtons.forEach((btn) => {
    btn.addEventListener("click", () => applyTheme(btn.dataset.setTheme));
  });

  // --- 3. Detección automática de SO ---
  function detectOS() {
    const uaDataPlatform = (navigator.userAgentData && navigator.userAgentData.platform) || "";
    const raw = (uaDataPlatform || navigator.platform || navigator.userAgent || "").toLowerCase();
    if (raw.includes("win")) return "windows";
    if (raw.includes("mac") || raw.includes("darwin")) return "macos";
    if (raw.includes("linux") || raw.includes("x11") || raw.includes("cros")) return "linux";
    return "linux";
  }

  const currentOs = detectOS();

  function formatBytesShort(bytes) {
    const num = Number(bytes);
    if (!Number.isFinite(num) || num <= 0) return "";
    if (num >= 1024 * 1024) return (num / (1024 * 1024)).toFixed(1) + " MB";
    return (num / 1024).toFixed(1) + " KB";
  }

  function syncReleaseUI() {
    const tag = releaseState.tag;
    const headerVer = document.getElementById("header-version");
    const dlVer = document.getElementById("downloads-version");
    const heroBadge = document.getElementById("hero-release-badge");
    const heroBadgeText = document.getElementById("hero-release-text");
    const heroBtn = document.getElementById("hero-download-btn");
    const heroLabel = document.getElementById("hero-download-label");
    const heroSub = document.getElementById("hero-download-sub");

    if (headerVer) headerVer.textContent = tag;
    if (dlVer) dlVer.textContent = tag;
    if (heroBadge) heroBadge.href = releaseState.url;
    if (heroBadgeText) heroBadgeText.textContent = `Nuevo · Aether ${tag} disponible`;

    const primaryAsset = releaseState.assets[currentOs] || releaseState.assets.linux;
    if (heroBtn && primaryAsset) heroBtn.href = primaryAsset.url;
    if (heroLabel && primaryAsset) heroLabel.textContent = `Descargar para ${primaryAsset.label}`;
    if (heroSub && primaryAsset) {
      heroSub.textContent = `${tag} · ${primaryAsset.size} · Licencia MIT · Sin telemetría`;
    }

    Object.entries(releaseState.assets).forEach(([key, asset]) => {
      const btn = document.querySelector(`[data-asset="${key}"]`);
      const sizeEl = document.querySelector(`[data-size="${key}"]`);
      if (btn) btn.href = asset.url;
      if (sizeEl && asset.size) sizeEl.textContent = asset.size;
    });

    document.querySelectorAll(".download-card").forEach((card) => {
      const isMatch = card.dataset.os === currentOs;
      card.classList.toggle("is-detected", isMatch);
      const badge = card.querySelector(".os-match-badge");
      if (badge) badge.hidden = !isMatch;
    });
  }

  syncReleaseUI();

  // Actualización opcional desde GitHub API (no bloqueante, con fallback estático)
  if (typeof fetch === "function") {
    fetch(RELEASE_API, { headers: { Accept: "application/vnd.github+json" } })
      .then((res) => (res.ok ? res.json() : null))
      .then((data) => {
        if (!data || !data.tag_name || !Array.isArray(data.assets)) return;
        const nextAssets = { ...releaseState.assets };
        data.assets.forEach((asset) => {
          const name = String(asset.name || "");
          const size = formatBytesShort(asset.size);
          if (!asset.browser_download_url) return;
          if (name === "aether-linux-x64") {
            nextAssets.linux = { ...nextAssets.linux, url: asset.browser_download_url, size: size || nextAssets.linux.size };
          } else if (name === "aether-windows-x64.exe") {
            nextAssets.windows = { ...nextAssets.windows, url: asset.browser_download_url, size: size || nextAssets.windows.size };
          } else if (name.startsWith("aether-macos-")) {
            nextAssets.macos = { ...nextAssets.macos, url: asset.browser_download_url, size: size || nextAssets.macos.size };
          } else if (name.startsWith("aether-extension-") && name.endsWith(".zip")) {
            nextAssets.extension = { ...nextAssets.extension, url: asset.browser_download_url, size: size || nextAssets.extension.size };
          }
        });
        releaseState = {
          tag: data.tag_name,
          url: data.html_url || releaseState.url,
          assets: nextAssets,
        };
        syncReleaseUI();
      })
      .catch(() => {});
  }

  // --- 4. Simulador interactivo de descarga + TailRacer ---
  const segBand = document.getElementById("sim-segment-band");
  const simSpeedEl = document.getElementById("sim-speed");
  const simBytesEl = document.getElementById("sim-bytes");
  const simProgressEl = document.getElementById("sim-progress");
  const simEtaEl = document.getElementById("sim-eta");
  const simStatusBadge = document.getElementById("sim-status-badge");
  const simRacerNote = document.getElementById("sim-racer-note");
  const simRacerText = document.getElementById("sim-racer-text");
  const simSparkLine = document.getElementById("sim-spark-line");
  const simSparkArea = document.getElementById("sim-spark-area");
  const simToggleBtn = document.getElementById("sim-toggle-btn");
  const simRestartBtn = document.getElementById("sim-restart-btn");

  const TOTAL_GB = 5.7;
  const SEG_COUNT = 8;
  const segCells = [];
  const segFills = [];
  let segProgress = new Array(SEG_COUNT).fill(0);
  let sparkHistory = new Array(24).fill(0);
  let simRunning = !window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  let simDone = false;

  if (segBand) {
    for (let i = 0; i < SEG_COUNT; i += 1) {
      const cell = document.createElement("div");
      cell.className = "segment-cell";
      const fill = document.createElement("div");
      fill.className = "segment-fill";
      cell.appendChild(fill);
      segBand.appendChild(cell);
      segCells.push(cell);
      segFills.push(fill);
    }
  }

  function resetSim(initialSnapshot = false) {
    if (initialSnapshot) {
      segProgress = [100, 100, 100, 100, 100, 100, 100, 62];
      sparkHistory = [12, 28, 46, 62, 74, 82, 86, 81, 88, 92, 89, 85, 84, 87, 91, 88, 86, 84, 89, 87, 83, 82, 85, 86];
    } else {
      segProgress = [6, 12, 4, 9, 14, 7, 11, 2];
      sparkHistory = new Array(24).fill(0);
    }
    simDone = false;
    renderSim(84.6, true);
  }

  function drawSimSparkline() {
    if (!simSparkLine || !simSparkArea) return;
    const width = 240;
    const height = 46;
    const maxVal = Math.max(...sparkHistory, 100);
    const step = width / (sparkHistory.length - 1);
    const pts = sparkHistory.map((val, idx) => {
      const x = (idx * step).toFixed(1);
      const y = (height - (val / maxVal) * (height - 6) - 3).toFixed(1);
      return `${x},${y}`;
    });
    simSparkLine.setAttribute("d", `M ${pts.join(" L ")}`);
    simSparkArea.setAttribute("d", `M 0,${height} L ${pts.join(" L ")} L ${width},${height} Z`);
  }

  function renderSim(speedMbps, racingHint = false) {
    const sum = segProgress.reduce((a, b) => a + b, 0);
    const avg = sum / SEG_COUNT;
    const downloadedGb = (TOTAL_GB * avg) / 100;
    const completedCount = segProgress.filter((p) => p >= 100).length;
    const lastActiveIdx = segProgress.findIndex((p) => p < 100);
    const tailRacing = !simDone && completedCount >= SEG_COUNT - 1 && lastActiveIdx !== -1 && (racingHint || segProgress[lastActiveIdx] > 45);

    for (let i = 0; i < SEG_COUNT; i += 1) {
      const val = Math.min(100, Math.max(0, segProgress[i]));
      segFills[i].style.width = `${val.toFixed(1)}%`;
      segCells[i].classList.toggle("completed", val >= 100);
      segCells[i].classList.toggle("racing", tailRacing && i === lastActiveIdx);
    }

    if (simSpeedEl) simSpeedEl.textContent = simDone ? "0.0" : speedMbps.toFixed(1);
    if (simBytesEl) simBytesEl.textContent = `${downloadedGb.toFixed(2)} GB / ${TOTAL_GB.toFixed(2)} GB`;
    if (simProgressEl) simProgressEl.textContent = `${avg.toFixed(1)}%`;

    if (simDone) {
      if (simEtaEl) simEtaEl.textContent = "SHA-256 ✔";
      if (simStatusBadge) {
        simStatusBadge.textContent = "completed";
        simStatusBadge.className = "status-pill badge-completed";
      }
      if (simRacerNote) simRacerNote.classList.remove("racing");
      if (simRacerText) simRacerText.textContent = "Integridad verificada · OriginMarker aplicado";
    } else if (!simRunning) {
      if (simEtaEl) simEtaEl.textContent = "En pausa";
      if (simStatusBadge) {
        simStatusBadge.textContent = "paused";
        simStatusBadge.className = "status-pill badge-paused";
      }
    } else {
      const remMb = ((TOTAL_GB - downloadedGb) * 1024);
      const etaSec = speedMbps > 0 ? Math.max(1, Math.round(remMb / speedMbps)) : 0;
      if (simEtaEl) simEtaEl.textContent = `ETA: 0m ${String(etaSec).padStart(2, "0")}s`;
      if (simStatusBadge) {
        simStatusBadge.textContent = "downloading";
        simStatusBadge.className = "status-pill badge-downloading";
      }
      if (tailRacing) {
        if (simRacerNote) simRacerNote.classList.add("racing");
        if (simRacerText) simRacerText.textContent = "TailRacer activo · Acelerando cola final";
      } else {
        if (simRacerNote) simRacerNote.classList.remove("racing");
        if (simRacerText) {
          const activeThreads = Math.max(1, SEG_COUNT - completedCount);
          simRacerText.textContent = `${activeThreads} hilos TCP activos · Balanceo dinámico`;
        }
      }
    }
    drawSimSparkline();
  }

  const prefersReduced = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  resetSim(prefersReduced);
  if (simToggleBtn) {
    simToggleBtn.textContent = simRunning ? "Pausar" : "Reanudar";
    simToggleBtn.addEventListener("click", () => {
      if (simDone) {
        resetSim(false);
        simRunning = true;
      } else {
        simRunning = !simRunning;
      }
      simToggleBtn.textContent = simRunning ? "Pausar" : "Reanudar";
      renderSim(simRunning ? 82.4 : 0);
    });
  }

  if (simRestartBtn) {
    simRestartBtn.addEventListener("click", () => {
      resetSim(false);
      simRunning = true;
      if (simToggleBtn) simToggleBtn.textContent = "Pausar";
    });
  }

  window.setInterval(() => {
    if (!simRunning || simDone || document.hidden) return;
    let totalBoost = 0;
    const completedBefore = segProgress.filter((p) => p >= 100).length;
    for (let i = 0; i < SEG_COUNT; i += 1) {
      if (segProgress[i] >= 100) continue;
      // El hilo 7 es intencionalmente más lento para mostrar TailRacer en vivo
      const isSlowTail = i === SEG_COUNT - 1;
      const baseStep = isSlowTail ? (completedBefore >= SEG_COUNT - 1 ? 8.5 : 1.9) : 4.2 + (i % 3) * 1.1;
      segProgress[i] = Math.min(100, segProgress[i] + baseStep);
      totalBoost += baseStep;
    }
    const speedMbps = Math.min(112, Math.max(18, totalBoost * 2.4 + (completedBefore >= SEG_COUNT - 1 ? 26 : 0)));
    sparkHistory.shift();
    sparkHistory.push(speedMbps);

    if (segProgress.every((p) => p >= 100)) {
      simDone = true;
      sparkHistory.push(0);
      sparkHistory.shift();
      renderSim(0);
      window.setTimeout(() => {
        if (simRunning && simDone) resetSim(false);
      }, 2600);
      return;
    }
    renderSim(speedMbps);
  }, 420);

  // --- 5. Tabs accesibles de instalación ---
  const tabBtns = document.querySelectorAll(".tab-btn");
  const tabPanels = document.querySelectorAll(".tab-panel");

  tabBtns.forEach((btn) => {
    btn.addEventListener("click", () => {
      const target = btn.dataset.tab;
      tabBtns.forEach((b) => {
        const active = b === btn;
        b.classList.toggle("active", active);
        b.setAttribute("aria-selected", String(active));
      });
      tabPanels.forEach((panel) => {
        panel.hidden = panel.id !== `panel-${target}`;
      });
    });
  });

  // --- 6. Copiar snippets ---
  document.querySelectorAll("[data-copy-target]").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const codeEl = document.getElementById(btn.dataset.copyTarget);
      if (!codeEl) return;
      const text = codeEl.textContent || "";
      try {
        await navigator.clipboard.writeText(text);
        const prev = btn.textContent;
        btn.textContent = "Copiado";
        showToast("Comando copiado al portapapeles.");
        window.setTimeout(() => {
          btn.textContent = prev;
        }, 1800);
      } catch (_) {
        showToast("Selecciona el código y pulsa Ctrl+C.");
      }
    });
  });
})();
