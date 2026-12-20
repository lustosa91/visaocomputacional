/* JS global: CSRF, WebSocket com reconexão (backoff até 30s), Toast + som opcional */

(function () {
    "use strict";

    let soundEnabled = false;
    let audioCtx = null;

    function getCsrfToken() {
        const meta = document.querySelector('meta[name="csrf-token"]');
        return meta ? meta.getAttribute("content") || "" : "";
    }

    window.apiFetch = async function (url, options = {}) {
        const method = (options.method || "GET").toUpperCase();
        const headers = new Headers(options.headers || {});
        if (method !== "GET" && method !== "HEAD") {
            headers.set("X-CSRF-Token", getCsrfToken());
        }
        if (options.body && !(options.body instanceof FormData) && !headers.has("Content-Type")) {
            headers.set("Content-Type", "application/json");
        }
        const resp = await fetch(url, { ...options, headers, credentials: "same-origin" });
        if (!resp.ok) {
            let msg = `Erro HTTP ${resp.status}`;
            try {
                const data = await resp.json();
                if (data && data.detail) msg = data.detail;
            } catch (_) {}
            throw new Error(msg);
        }
        const ct = resp.headers.get("content-type") || "";
        return ct.includes("application/json") ? resp.json() : resp.text();
    };

    function playAlertBeep() {
        if (!soundEnabled || !audioCtx) return;
        try {
            const osc = audioCtx.createOscillator();
            const gain = audioCtx.createGain();
            osc.type = "sine";
            osc.frequency.setValueAtTime(880, audioCtx.currentTime);
            gain.gain.setValueAtTime(0.15, audioCtx.currentTime);
            gain.gain.exponentialRampToValueAtTime(0.001, audioCtx.currentTime + 0.35);
            osc.connect(gain);
            gain.connect(audioCtx.destination);
            osc.start();
            osc.stop(audioCtx.currentTime + 0.35);
        } catch (_) {}
    }

    function initSoundButtons() {
        document.querySelectorAll("[data-sound-toggle]").forEach((btn) => {
            btn.addEventListener("click", () => {
                if (!audioCtx) {
                    const AudioCtx = window.AudioContext || window.webkitAudioContext;
                    if (AudioCtx) audioCtx = new AudioCtx();
                }
                if (audioCtx && audioCtx.state === "suspended") {
                    audioCtx.resume();
                }
                soundEnabled = !soundEnabled;
                document.querySelectorAll("[data-sound-toggle]").forEach((b) => {
                    b.innerHTML = soundEnabled
                        ? '<i class="bi bi-volume-up-fill"></i> Som ativo'
                        : '<i class="bi bi-volume-mute"></i> Ativar som';
                    b.classList.toggle("btn-success", soundEnabled);
                    b.classList.toggle("btn-outline-light", !soundEnabled);
                });
            });
        });
    }

    function showAlertToast(title, body, linkHref) {
        const container = document.getElementById("toast-container");
        if (!container || typeof bootstrap === "undefined") return;
        const el = document.createElement("div");
        el.className = "toast align-items-center text-bg-danger border-0";
        el.setAttribute("role", "alert");
        el.innerHTML = `
            <div class="d-flex">
                <div class="toast-body">
                    <strong>${title}</strong><br>
                    <span>${body}</span>
                    ${linkHref ? `<div class="mt-1"><a href="${linkHref}" class="btn btn-sm btn-light">Ver evento</a></div>` : ""}
                </div>
                <button type="button" class="btn-close btn-close-white me-2 m-auto" data-bs-dismiss="toast"></button>
            </div>
        `;
        container.appendChild(el);
        const toast = new bootstrap.Toast(el, { delay: 8000 });
        toast.show();
        el.addEventListener("hidden.bs.toast", () => el.remove());
    }

    function connectWebSocket() {
        if (!document.body.dataset.authenticated) return;
        const proto = location.protocol === "https:" ? "wss:" : "ws:";
        let backoffMs = 1000;

        function start() {
            const ws = new WebSocket(`${proto}//${location.host}/ws/eventos`);
            ws.onopen = () => {
                backoffMs = 1000;
            };
            ws.onmessage = (evt) => {
                let msg = null;
                try {
                    msg = JSON.parse(evt.data);
                } catch (_) {
                    return;
                }
                if (msg.type === "camera_status") {
                    document.dispatchEvent(new CustomEvent("cameraStatusUpdate", { detail: msg }));
                } else if (msg.type === "evento") {
                    if (msg.tipo === "desconhecido" && msg.should_notify) {
                        showAlertToast(
                            "Pessoa não reconhecida",
                            `${msg.camera_nome || msg.camera || "Câmera"} · Modo ${msg.modo || "dia"}`,
                            `/eventos/${msg.id}`
                        );
                        playAlertBeep();
                    }
                    const feed = document.getElementById("live-recent-events");
                    if (feed && window.htmx) {
                        htmx.ajax("GET", "/ui/eventos/recentes", { target: "#live-recent-events", swap: "innerHTML" });
                    }
                }
            };
            ws.onclose = () => {
                setTimeout(start, backoffMs);
                backoffMs = Math.min(30000, backoffMs * 2);
            };
        }

        start();
    }

    document.addEventListener("DOMContentLoaded", () => {
        initSoundButtons();
        connectWebSocket();
    });
})();
