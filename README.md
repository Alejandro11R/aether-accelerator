<div align="center">

<img src="docs/assets/aether-logo-512.png" width="128" height="128" alt="Aether Download Accelerator logo" />

# AETHER DOWNLOAD ACCELERATOR

**Acelerador de descargas concurrente multiplataforma de alta velocidad con interfaz Static-Glass.**

[![CI / Automated Testing](https://github.com/Alejandro11R/aether-accelerator/actions/workflows/ci.yml/badge.svg)](https://github.com/Alejandro11R/aether-accelerator/actions)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](https://opensource.org/licenses/MIT)
[![Python 3.9+](https://img.shields.io/badge/python-3.9+-00f2fe.svg)](https://www.python.org/)
[![Platform](https://img.shields.io/badge/platform-Linux%20%7C%20Windows%20%7C%20macOS-f43f5e.svg)](#plataformas-soportadas)
[![Hyprland Ready](https://img.shields.io/badge/Wayland-Hyprland%20Ready-00f2fe.svg)](#configuración-en-hyprland-linux)
[![Website](https://img.shields.io/badge/Website-GitHub%20Pages-4facfe.svg)](https://alejandro11r.github.io/aether-accelerator/)

<br/>

Aether es una alternativa de código abierto a gestores de descargas. Está construido sobre un motor asíncrono en Python con `aiohttp` y una interfaz web ligera de cristal estático (*Static-Glass*) pensada para **Linux (Hyprland / Wayland / X11)**, **Windows** y **macOS**.

</div>

---

## Características Principales

* **Segmentación Dinámica + `TailRacer`**: De 1 a 32 conexiones TCP simultáneas. Cuando un hilo termina antes, subdivide automáticamente los segmentos más lentos y, si la cola final es pequeña (`≤ 2 MB`), lanza un **`TailRacer` especulativo** para acelerar el último tramo sin riesgo de corrupción. Incluye validación estricta de rangos, comprobación de `ETag` / `Last-Modified` al reanudar y degradación automática a flujo lineal cuando el servidor no soporta `Accept-Ranges` o responde `200 OK`.
* **`LinkRefresher` Automático y Manual**: Re-resuelve automáticamente enlaces firmados caducados (`HTTP 403`/`410`) validando tamaño, `ETag` y `Last-Modified` antes de continuar, además del botón **Actualizar enlace** en la interfaz para pegar una URL nueva sin perder progreso.
* **Programador Horario (*Scheduler*), Límite Global y Notificaciones**: Configura ventanas automáticas diarias o nocturnas (ej. `23:00–07:00`) vía `POST /api/system/schedule` para reanudar/pausar la cola automáticamente, fija un **límite de velocidad global compartido** entre todas las descargas activas (`global_speed_limit_bps`), consulta estadísticas persistentes de transferencia y activa notificaciones nativas al completar o fallar una descarga.
* **Descargas por Lotes (*Batch*) y Categorías Automáticas**: Agrega hasta 100 URLs de golpe desde el modo **Lote** del modal (`POST /api/downloads/batch`) o pegando varias líneas con `Ctrl+V`. Activa la opción de **auto-categorización** para organizar archivos automáticamente en `Videos`, `Audio`, `Comprimidos`, `Documentos`, `Programas` o `Imágenes` incluso cuando el nombre se resuelve desde `Content-Disposition`.
* **Cola Persistente, Controles Globales, Búsqueda y Prioridad**: Persistencia atómica en `.aether-queue.json` con respaldo `.bak2` (sin guardar nunca cabeceras privadas como `Cookie`/`Referer`/`User-Agent`), botones globales **Pausar todo** / **Reanudar todo**, búsqueda en tiempo real en la cola (atajo `/`), reordenamiento de prioridad (`↑`/`↓`) para descargas en cola (`queued`), selector de máximo de descargas simultáneas (`1` a `10`) y detección de duplicados en 3 niveles.
* **Escritura Concurrente Segura y Resiliencia de Disco**: Pre-asignación de espacio y escritura posicional (`os.pwrite` en POSIX, bloqueo de E/S en Windows) con rollback de offset ante errores de disco (`OSError`), detección específica de **disco lleno (`ENOSPC` / `ERROR_DISK_FULL`)** preservando `.aether.json`, persistencia atómica de estado y reintentos acotados con backoff.
* **Interfaz Static-Glass de Bajo Consumo**: Diseño oscuro (`#05070e`) con degradados radiales estáticos, iconos SVG por tipo de archivo, barras de progreso diferenciadas por estado, acceso en 1 clic a **Abrir carpeta** en filas completadas, bordes biselados y relieve interior sin halos `blur(120px)` ni bucles de animación en reposo, optimizado para ventanas flotantes o media pantalla.
* **3 Diales de Tema en Vivo**: **Obsidian Glass**, **Cyber Neon** y **OLED Frost**.
* **Telemetría, Control en Tiempo Real y Verificador SHA-256 / MD5**: Franja compacta de actividad global y sparkline SVG por WebSocket (actualizado cada `500 ms` y pausado automáticamente cuando la pestaña está oculta), barra rápida de descarga desde el estado vacío, detalle expandible inline con banda segmentada por conexión, límite de velocidad en vivo, **verificador SHA-256/MD5 integrado**, apertura segura de carpeta nativa y modal accesible de confirmación.
* **Seguridad Local Endurecida + `OriginMarker`**: Validación de cabecera `Host` contra DNS-rebinding, verificación anti-CSRF (`Origin` y `Sec-Fetch-Site`), exigencia de `Content-Type: application/json`, sanitización de nombres remotos y reservados de Windows, confinamiento estricto de directorios de salida, marca de origen de internet del SO (`Zone.Identifier` en Windows, `com.apple.quarantine` en macOS, `user.xdg.origin.url` en Linux, sin credenciales) y renderizado DOM sin `innerHTML`.
* **Extensión para Navegadores (Manifest V3)**: Intercepta descargas de Chrome o Brave, agrega accesos en el menú contextual y detecta medios HTML5 para enviarlos al motor local en `http://127.0.0.1:8765`.

---

## Plataformas Soportadas

| Sistema Operativo | Modo de Ventana | Integración |
| :--- | :--- | :--- |
| **Linux** (Arch, CachyOS, Ubuntu, Fedora) | Wayland / X11 | Ventana independiente vía Brave/Chrome/Chromium con soporte para Hyprland, Sway, GNOME y KDE. |
| **Windows** (10, 11) | Ventana Nativa | Lanzamiento automático en modo aplicación vía Edge, Chrome o Brave (fallback al navegador predeterminado). |
| **macOS** (Apple Silicon / Intel) | App Mode | Lanzamiento en modo aplicación vía Brave o Chrome (fallback con `open`). |

---

## Instalación y Uso

### Opción 1: Ejecución con Python (Recomendada)

```bash
# 1. Clonar el repositorio
git clone https://github.com/Alejandro11R/aether-accelerator.git
cd aether-accelerator

# 2. Instalar dependencias
pip install -r requirements.txt

# 3. Iniciar el acelerador
python run.py
```

*(En Linux también puedes ejecutar directamente `./aether` o usar `--no-browser` para iniciar solo el servidor en `http://127.0.0.1:8765`).*

### Opción 2: Binarios Precompilados (Sin Python)

Descarga el ejecutable correspondiente desde la sección de **[Releases](https://github.com/Alejandro11R/aether-accelerator/releases)**:
* **Linux**: `aether-linux-x64` (`chmod +x aether-linux-x64 && ./aether-linux-x64`)
* **Windows**: `aether-windows-x64.exe`
* **macOS**: `aether-macos-arm64`

---

## Extensión del Navegador (Chrome / Brave)

1. Inicia el motor local de Aether (`python run.py` o `./aether`).
2. Abre `brave://extensions` o `chrome://extensions`.
3. Activa el **Modo de desarrollador** en la esquina superior derecha.
4. Haz clic en **Cargar descomprimida** (*Load unpacked*) y selecciona la carpeta `extension/` de este repositorio.
5. Desde el popup de la extensión puedes verificar el estado del motor (`127.0.0.1:8765`), ajustar los hilos por defecto y activar o pausar la intercepción automática.

---

## Configuración en Hyprland (Linux)

Para que Aether se abra como ventana flotante centrada en Hyprland, añade estas reglas a `~/.config/hypr/hyprland.conf`:

```ini
windowrulev2 = float, class:^(AetherAccelerator)$
windowrulev2 = size 1200 850, class:^(AetherAccelerator)$
windowrulev2 = center, class:^(AetherAccelerator)$
windowrulev2 = opacity 0.88 0.88, class:^(AetherAccelerator)$
```

---

## Suite de Pruebas Automatizadas

El proyecto cuenta con **127 pruebas en Python/Node** (unitarias, de integración, seguridad local, extensión MV3 y comportamiento DOM) y **16 pruebas en Rust** (`aether-core`), sin regresiones ni advertencias:

```bash
python -W default -m unittest discover -s tests -v
(cd aether-core && cargo test && cargo clippy --all-targets -- -D warnings)
```

Cobertura incluida:
* `tests/test_engine.py`: segmentación dinámica, limitador de velocidad agregado, pausa/reanudación, cambio de `ETag`, degradación a flujo único, manejo de `OSError` en disco, resolvers e integración HTTP.
* `tests/test_v16_features.py`: programador horario (ventanas diurnas/nocturnas y transiciones con reloj determinista), límite de velocidad global compartido, estadísticas persistentes, notificaciones y modal del programador en UI.
* `tests/test_v15_features.py`: descargas por lotes (`POST /api/downloads/batch`), auto-categorización desde `Content-Disposition` remoto, controles globales (`pause-all`/`resume-all`), reordenamiento de cola (`move`), búsqueda (`/`), iconos SVG por categoría y acceso rápido a carpeta.
* `tests/test_v14_features.py`: `OriginMarker`, `queue_store` atómico con recuperación `.bak2`, categorías automáticas, `ENOSPC`, `TailRacer`, `LinkRefresher` (auto y manual), persistencia de cola sin fuga de cabeceras, concurrencia, duplicados, `/verify`, `/refresh-link` y controles UI v1.4.0.
* `tests/test_resolvers.py`: resolvers estáticos para Google Drive, Dropbox, GitHub, OneDrive/SharePoint, MediaFire, HuggingFace, Pixeldrain y SourceForge.
* `tests/test_extension.py`: comportamiento del service worker MV3, handoff de sesión en memoria y consistencia de `PRIVACY_POLICY.md`.
* `tests/test_security.py`: validación de nombres personalizados/remotos, nombres reservados de Windows y confinamiento de directorios frente a traversal y symlinks.
* `tests/test_server.py`: middleware contra DNS-rebinding/CSRF, validación `Content-Type`, endpoints REST/WebSocket, apertura segura de carpetas y cierre limpio del servidor.
* `tests/test_ui_security.py`: pruebas en Node `vm` sobre `ui/index.html` y `ui/app.js` verificando renderizado DOM incremental seguro (cero `innerHTML`), bandas segmentadas, control de límite en vivo, modales accesibles y manejo de errores. *(Requiere `node` en el `PATH`).*

---

## Arquitectura del Sistema

```text
aether-accelerator/
├── .github/
│   └── workflows/
│       ├── ci.yml                  # Integración continua en Linux, Windows y macOS
│       └── release.yml             # Compilación de binarios con PyInstaller al crear tags v*
├── core/
│   ├── categories.py               # Clasificación automática de descargas por extensión
│   ├── engine.py                   # Motor asíncrono, TailRacer, LinkRefresher y detección ENOSPC
│   ├── manager.py                  # Cola persistente, concurrencia, duplicados y checksum SHA-256/MD5
│   ├── origin_marker.py            # Marca de origen de internet (Zone.Identifier / quarantine / xattr)
│   ├── queue_store.py              # Persistencia JSON atómica con fsync y respaldo .bak2
│   ├── scheduler.py                # Ventanas horarias diarias/nocturnas del programador
│   ├── resolvers/                  # Resolvers estáticos (Google Drive, Dropbox, GitHub, etc.)
│   ├── security.py                 # Sanitización de nombres, cabeceras, rutas y anti-escape
│   └── segment.py                  # Modelo de segmento, rangos de bytes y velocidad en ventana
├── server/
│   └── app.py                      # Servidor aiohttp, middleware de seguridad, API REST y WebSocket
├── docs/                           # Landing page Static-Glass publicada en GitHub Pages
├── ui/
│   ├── index.html                  # Dashboard Static-Glass (diales de tema, modales y barra rápida)
│   ├── style.css                   # Sistema visual Static-Glass (Obsidian, Cyber, OLED Frost)
│   └── app.js                      # Estado reactivo, DOM incremental, sparkline SVG y WS
├── extension/                      # Extensión de navegador Manifest V3 (popup, worker y content script)
├── tests/
│   ├── test_engine.py              # Pruebas del motor de descargas e integración HTTP mock
│   ├── test_extension.py           # Pruebas del service worker MV3 y política de privacidad
│   ├── test_resolvers.py           # Pruebas de resolvers multi-host
│   ├── test_security.py            # Pruebas de validación de rutas, nombres y symlinks
│   ├── test_server.py              # Pruebas del servidor HTTP/WS, CSRF, host check y sistema
│   ├── test_ui_security.py         # Pruebas de seguridad DOM y comportamiento de ui/app.js
│   ├── test_v14_features.py        # Pruebas v1.4.0 (TailRacer, LinkRefresher, cola, SHA-256, etc.)
│   ├── test_v15_features.py        # Pruebas v1.5.0 (Batch, categorías remotas, controles globales, UI)
│   └── test_v16_features.py        # Pruebas v1.6.0 (Scheduler, límite global, estadísticas, notificaciones)
├── aether-core/                    # CLI independiente en Rust (16 pruebas y 0 warnings de clippy)
├── aether                          # Lanzador directo en Unix
├── aether.spec                     # Configuración de PyInstaller
├── run.py                          # Punto de entrada CLI y lanzador multiplataforma
├── pyproject.toml                  # Metadatos del paquete y script `aether`
├── requirements.txt                # Dependencia de producción (`aiohttp>=3.9.0`)
├── requirements-dev.txt            # Dependencias de desarrollo y empaquetado
├── CONTRIBUTING.md                 # Guía de contribución y estándares de calidad
├── PRIVACY_POLICY.md               # Política de privacidad de la extensión
├── LICENSE                         # Licencia MIT
└── README.md                       # Documentación principal
```

---

## Licencia

Este proyecto es de código abierto bajo la licencia **[MIT](LICENSE)**.  
Desarrollado por [Alejandro11R](https://github.com/Alejandro11R).
