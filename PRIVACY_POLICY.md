# Privacy Policy — Aether Download Accelerator Integration

**Last Updated:** December 2026

This privacy policy applies to the **Aether Download Accelerator Integration** browser extension ("the Extension") created by Alejandro11R.

## 1. Data Collection and Usage
The Extension does **NOT** collect, sell, monitor, or transmit any personally identifiable information (PII), browsing history, or personal data to external servers or third parties.

## 2. Permissions Justification
The Extension requests the following permissions strictly for functional integration with the local Aether desktop engine:

*   **`downloads`**: Required to intercept native browser file downloads and forward the download URL to the local Aether accelerator engine (`http://127.0.0.1:8765`).
*   **`cookies`**: Required to support authenticated or session-protected downloads. The Extension reads cookies on demand, exclusively for the URL the user is downloading. It holds those cookies in memory and sends them only to the local Aether engine over loopback (`http://127.0.0.1`), with no persistent storage or transmission to third parties.
*   **`contextMenus`**: Allows users to right-click on web links and media files to trigger accelerated downloads via the "Descargar con Aether" action.
*   **`storage`**: Used exclusively on the user's local machine to persist user preferences (e.g., active thread count, automatic interception toggle, and minimum file size for interception).
*   **`activeTab`**: Used only when the user interacts with the extension to access the active tab context for media detection and download handoff.
*   **`alarms`**: Clears the temporary extension badge after a download handoff, including when the service worker has been suspended.
*   **`http://127.0.0.1/*`** and **`http://localhost/*`**: Allow the extension to check the local Aether engine's status and hand off downloads over the loopback interface.
*   **`<all_urls>`**: Allows the content script to detect HTML5 `<video>` and `<source>` media elements across websites and display the optional floating download button.

## 3. Data Transmission
All communication occurs strictly locally between the extension and the local loopback interface (`http://127.0.0.1:8765` or `http://localhost`). No data leaves the user's local device.

## 4. Contact
For questions regarding this privacy policy or the open-source codebase, visit:  
https://github.com/Alejandro11R/aether-accelerator
