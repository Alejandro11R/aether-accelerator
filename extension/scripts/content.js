/**
 * AETHER DOWNLOAD ACCELERATOR — CONTENT SCRIPT
 * Detector inteligente de vídeos y streams (IDM Video Grabber Style)
 */

(() => {
  if (!document.body) return;

  const svgNamespace = "http://www.w3.org/2000/svg";
  const processedVideos = new WeakSet();

  function scanForVideos() {
    const videos = document.querySelectorAll("video");
    videos.forEach(attachGrabberToVideo);
  }

  function attachGrabberToVideo(video) {
    const parent = video.parentElement;
    if (!parent || processedVideos.has(video)) return;
    processedVideos.add(video);

    const parentStyle = window.getComputedStyle(parent);
    if (parentStyle.position === "static") {
      parent.style.position = "relative";
    }
    parent.classList.add("aether-video-wrapper");

    // Crear botón flotante
    const grabberBtn = document.createElement("button");
    grabberBtn.type = "button";
    grabberBtn.className = "aether-video-grabber-btn";

    const icon = document.createElementNS(svgNamespace, "svg");
    icon.setAttribute("class", "aether-grabber-icon");
    icon.setAttribute("viewBox", "0 0 24 24");
    icon.setAttribute("fill", "none");
    icon.setAttribute("stroke", "currentColor");
    icon.setAttribute("stroke-width", "2.5");
    icon.setAttribute("aria-hidden", "true");
    const polygon = document.createElementNS(svgNamespace, "polygon");
    polygon.setAttribute("points", "13 2 3 14 12 14 11 22 21 10 12 10 13 2");
    icon.appendChild(polygon);

    const label = document.createElement("span");
    const defaultLabel = "Descargar con Aether";
    label.textContent = defaultLabel;
    label.setAttribute("aria-live", "polite");
    grabberBtn.append(icon, label);

    let feedbackTimer;
    let sending = false;

    function showFeedback(message) {
      label.textContent = message;
      feedbackTimer = setTimeout(() => {
        label.textContent = defaultLabel;
      }, 2500);
    }

    grabberBtn.addEventListener("click", (e) => {
      e.preventDefault();
      e.stopPropagation();
      if (sending) return;
      clearTimeout(feedbackTimer);

      const videoUrl = getVideoSrc(video);
      if (!videoUrl) {
        showFeedback("Enlace de vídeo no disponible");
        return;
      }

      sending = true;
      grabberBtn.setAttribute("aria-disabled", "true");
      label.textContent = "Enviando a Aether…";

      function finishDownload(success) {
        sending = false;
        grabberBtn.removeAttribute("aria-disabled");
        showFeedback(success ? "Enviado a Aether" : "No se pudo enviar a Aether");
      }

      try {
        chrome.runtime.sendMessage({
          action: "DOWNLOAD_VIDEO",
          url: videoUrl,
          title: document.title || "video"
        }, (response) => {
          const messageError = chrome.runtime.lastError;
          finishDownload(!messageError && response?.success === true);
        });
      } catch {
        finishDownload(false);
      }
    });

    parent.appendChild(grabberBtn);
  }

  function getVideoSrc(video) {
    const isHttpUrl = (url) => /^https?:\/\//.test(url);
    if (isHttpUrl(video.currentSrc)) return video.currentSrc;
    if (isHttpUrl(video.src)) return video.src;

    const sourceUrl = video.querySelector("source[src]")?.src;
    return isHttpUrl(sourceUrl) ? sourceUrl : null;
  }

  // Escaneo inicial
  scanForVideos();

  let scanTimer;
  const observer = new MutationObserver((mutations) => {
    const addedVideo = mutations.some(({ addedNodes }) => Array.from(addedNodes).some((node) =>
      node.nodeType === Node.ELEMENT_NODE && (node.matches("video") || node.querySelector("video"))
    ));
    if (!addedVideo) return;

    clearTimeout(scanTimer);
    scanTimer = setTimeout(scanForVideos, 250);
  });
  observer.observe(document.body, { childList: true, subtree: true });
})();
