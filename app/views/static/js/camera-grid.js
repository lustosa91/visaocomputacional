/* Grade ao vivo: snapshots a cada 1s na grade e MJPEG apenas no modal ampliado (§5.5) */

(function () {
    "use strict";

    const COLS_KEY = "visao_grid_cols";

    function applyGridCols(cols) {
        const grid = document.getElementById("camera-grid");
        if (!grid) return;
        grid.className = `row g-3 row-cols-1 row-cols-md-2 row-cols-xl-${cols}`;
        localStorage.setItem(COLS_KEY, String(cols));
        document.querySelectorAll("[data-grid-cols]").forEach((btn) => {
            btn.classList.toggle("active", btn.dataset.gridCols === String(cols));
        });
    }

    function refreshSnapshots() {
        document.querySelectorAll("[data-cam-snapshot]").forEach((img) => {
            const camId = img.dataset.camSnapshot;
            const card = img.closest("[data-cam-card]");
            const offlinePh = card ? card.querySelector("[data-cam-offline]") : null;
            const loader = new Image();
            loader.onload = () => {
                img.src = loader.src;
                img.classList.remove("d-none");
                if (offlinePh) offlinePh.classList.add("d-none");
            };
            loader.onerror = () => {
                img.classList.add("d-none");
                if (offlinePh) offlinePh.classList.remove("d-none");
            };
            loader.src = `/api/cameras/${camId}/snapshot?t=${Date.now()}`;
        });
    }

    window.openCameraZoom = function (camId, camName, trigger = null) {
        const modalEl = document.getElementById("cameraZoomModal");
        const titleEl = document.getElementById("cameraZoomTitle");
        const imgEl = document.getElementById("cameraZoomStream");
        const linkEl = document.getElementById("cameraZoomEventsLink");
        if (!modalEl || !imgEl) return;

        titleEl.textContent = camName;
        imgEl.src = `/stream/${camId}.mjpeg`;
        if (linkEl) linkEl.href = `/eventos?camera_id=${camId}`;

        const modal = bootstrap.Modal.getOrCreateInstance(modalEl);
        modal.show(trigger);
        if (trigger) {
            modalEl.addEventListener("hidden.bs.modal", () => trigger.focus(), {once: true});
        }
    };

    document.addEventListener("DOMContentLoaded", () => {
        const saved = localStorage.getItem(COLS_KEY) || "2";
        applyGridCols(saved);

        document.querySelectorAll("[data-grid-cols]").forEach((btn) => {
            btn.addEventListener("click", () => applyGridCols(btn.dataset.gridCols));
        });

        document.addEventListener("click", (e) => {
            const target = e.target.closest("[data-zoom-cam-id]");
            if (target) {
                window.openCameraZoom(parseInt(target.dataset.zoomCamId, 10), target.dataset.zoomCamName || "Câmera", target);
            }
        });

        const modalEl = document.getElementById("cameraZoomModal");
        if (modalEl) {
            modalEl.addEventListener("hidden.bs.modal", () => {
                const imgEl = document.getElementById("cameraZoomStream");
                if (imgEl) imgEl.src = "";
            });
        }

        document.addEventListener("cameraStatusUpdate", (evt) => {
            const d = evt.detail;
            const card = document.querySelector(`[data-cam-card="${d.camera_id}"]`);
            if (!card) return;
            const stBadge = card.querySelector("[data-cam-status-badge]");
            if (stBadge) {
                stBadge.textContent = d.status;
                stBadge.className = `badge ${d.status === "online" ? "text-bg-success" : d.status === "reconectando" ? "text-bg-warning" : "text-bg-danger"}`;
            }
            const modeBadge = card.querySelector("[data-cam-mode-badge]");
            if (modeBadge) {
                modeBadge.textContent = d.modo === "noite" ? "Noite" : "Dia";
            }
            const anBadge = card.querySelector("[data-cam-analyzing-badge]");
            if (anBadge) {
                anBadge.textContent = d.analisando ? "Analisando" : "Em espera";
                anBadge.className = `badge ${d.analisando ? "text-bg-primary" : "text-bg-secondary"}`;
            }
            const states = [...document.querySelectorAll("[data-cam-status-badge]")]
                .map(badge => badge.textContent.trim());
            const online = states.filter(state => state === "online").length;
            const offline = states.filter(state => !["online", "desabilitada"].includes(state)).length;
            const summary = document.getElementById("live-camera-summary");
            if (summary) {
                const text = `${online}/${states.length} online${offline ? ` · ${offline} offline` : ""}`;
                if (summary.textContent.trim() !== text) summary.textContent = text;
            }
        });

        if (document.querySelector("[data-cam-snapshot]")) {
            refreshSnapshots();
            setInterval(refreshSnapshots, 1000);
        }
    });
})();
