document.addEventListener("DOMContentLoaded", () => {
  const statusDot = document.getElementById("status-dot");
  const statusLabel = document.getElementById("status-label");
  const statusSub = document.getElementById("status-sub");
  const toggleIntercept = document.getElementById("toggle-intercept");
  const selectThreads = document.getElementById("select-threads");
  const selectMinFileSize = document.getElementById("select-min-file-size");
  const btnRefresh = document.getElementById("btn-refresh");
  const btnOpenDashboard = document.getElementById("btn-open-dashboard");

  let activePort = 8765;

  // Cargar preferencias
  chrome.storage.local.get({ enabled: true, threads: 8, primaryPort: 8765, minFileSizeMB: 0 }, (cfg) => {
    toggleIntercept.checked = cfg.enabled;
    selectThreads.value = cfg.threads.toString();
    const minFileSize = String(cfg.minFileSizeMB);
    if (![...selectMinFileSize.options].some((option) => option.value === minFileSize)) {
      selectMinFileSize.add(new Option(minFileSize + " MB", minFileSize));
    }
    selectMinFileSize.value = minFileSize;
    activePort = cfg.primaryPort;
    checkStatus();
  });

  // Guardar cambio en toggle
  toggleIntercept.addEventListener("change", () => {
    chrome.storage.local.set({ enabled: toggleIntercept.checked });
  });

  // Guardar cambio en hilos
  selectThreads.addEventListener("change", () => {
    chrome.storage.local.set({ threads: parseInt(selectThreads.value, 10) });
  });

  selectMinFileSize.addEventListener("change", () => {
    chrome.storage.local.set({ minFileSizeMB: Number(selectMinFileSize.value) });
  });

  // Refrescar estado del motor
  btnRefresh.addEventListener("click", () => {
    statusDot.className = "status-dot";
    statusLabel.textContent = "Verificando...";
    checkStatus();
  });

  // Abrir panel en el navegador
  btnOpenDashboard.addEventListener("click", () => {
    chrome.tabs.create({ url: `http://127.0.0.1:${activePort}` });
  });

  function checkStatus() {
    chrome.runtime.sendMessage({ action: "CHECK_ENGINE_STATUS" }, (response) => {
      const messageError = chrome.runtime.lastError;
      if (!messageError && response?.online) {
        activePort = response.port;
        statusDot.className = "status-dot online";
        statusLabel.textContent = "Motor Acelerador Activo";
        statusSub.textContent = `127.0.0.1:${response.port} (${response.info?.active_tasks || 0} activas)`;
      } else {
        statusDot.className = "status-dot offline";
        statusLabel.textContent = "Motor Fuera de Línea";
        statusSub.textContent = messageError ? "Vuelve a comprobar la conexión" : "Inicia Aether con ./aether";
      }
    });
  }
});
