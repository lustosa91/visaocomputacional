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
                    b.setAttribute("aria-pressed", String(soundEnabled));
                    const iconOnly = b.hasAttribute("aria-label");
                    b.innerHTML = soundEnabled
                        ? '<i class="bi bi-volume-up-fill" aria-hidden="true"></i>' + (iconOnly ? "" : " Som desta aba ativo")
                        : '<i class="bi bi-volume-mute" aria-hidden="true"></i>' + (iconOnly ? "" : " Ativar som desta aba");
                    b.classList.toggle("btn-success", soundEnabled);
                    b.classList.toggle("btn-outline-light", !soundEnabled);
                });
            });
        });
    }

    function showAlertToast(title, body, linkHref, imgSrc) {
        const container = document.getElementById("toast-container");
        if (!container || typeof bootstrap === "undefined") return;
        const el = document.createElement("div");
        el.className = "toast align-items-center text-bg-danger border-0";
        el.setAttribute("role", "alert");
        el.innerHTML = `
            <div class="d-flex align-items-center">
                <img class="rounded ms-2 d-none" width="44" height="44" style="object-fit: cover;" alt="Desconhecido" data-toast-img>
                <div class="toast-body">
                    <strong data-toast-title></strong><br>
                    <span data-toast-body></span>
                    <div class="mt-1 d-none" data-toast-link-wrap><a class="btn btn-sm btn-light" data-toast-link>Ver evento</a></div>
                </div>
                <button type="button" class="btn-close btn-close-white me-2 m-auto" data-bs-dismiss="toast" aria-label="Fechar"></button>
            </div>
        `;
        el.querySelector("[data-toast-title]").textContent = String(title ?? "");
        el.querySelector("[data-toast-body]").textContent = String(body ?? "");
        if (typeof imgSrc === "string" && imgSrc.startsWith("/")) {
            const imgEl = el.querySelector("[data-toast-img]");
            imgEl.setAttribute("src", imgSrc);
            imgEl.classList.remove("d-none");
        }
        if (typeof linkHref === "string" && linkHref.startsWith("/")) {
            const linkWrap = el.querySelector("[data-toast-link-wrap]");
            const linkEl = el.querySelector("[data-toast-link]");
            linkEl.setAttribute("href", linkHref);
            linkWrap.classList.remove("d-none");
        }
        container.appendChild(el);
        const toast = new bootstrap.Toast(el, { delay: 8000 });
        toast.show();
        el.addEventListener("hidden.bs.toast", () => el.remove());
    }

    let badgeRefreshTimer = null;
    function refreshOnlineCameraBadges() {
        if (badgeRefreshTimer) clearTimeout(badgeRefreshTimer);
        badgeRefreshTimer = setTimeout(async () => {
            try {
                const cams = await window.apiFetch("/api/cameras");
                if (!Array.isArray(cams)) return;
                const total = cams.length;
                const online = cams.filter((c) => c.status === "online").length;
                document.querySelectorAll("[data-online-cameras-badge]").forEach((el) => {
                    el.textContent = `${online}/${total} online`;
                    el.classList.remove("text-bg-success", "text-bg-warning", "text-bg-secondary", "bg-secondary");
                    el.classList.add(
                        total > 0 && online === total
                            ? "text-bg-success"
                            : online > 0
                                ? "text-bg-warning"
                                : "text-bg-secondary"
                    );
                });
            } catch (_) {}
        }, 400);
    }

    function formatIsoTimes() {
        document.querySelectorAll("time[data-iso]").forEach((el) => {
            const raw = el.getAttribute("data-iso");
            if (!raw) return;
            const dt = new Date(raw);
            if (!Number.isNaN(dt.getTime())) {
                el.textContent = dt.toLocaleString("pt-BR");
            }
        });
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
                    refreshOnlineCameraBadges();
                } else if (msg.type === "evento") {
                    if (msg.tipo === "desconhecido" && msg.should_notify) {
                        const dt = new Date(msg.ocorrido_em || Date.now());
                        const hora = Number.isNaN(dt.getTime()) ? "" : dt.toLocaleTimeString("pt-BR");
                        const corpo = `${msg.camera_nome || msg.camera || "Câmera"} · Modo ${msg.modo || "dia"}${hora ? " · " + hora : ""}`;
                        showAlertToast(
                            "Pessoa não reconhecida",
                            corpo,
                            `/eventos/${msg.id}`,
                            msg.id ? `/api/eventos/${msg.id}/snapshot` : null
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
        formatIsoTimes();
        connectWebSocket();
        document.addEventListener("click", (e) => {
            const btn = e.target.closest("[data-select-local-folder]");
            if (btn && typeof window.selectLocalFolder === "function") {
                window.selectLocalFolder(btn.dataset.selectLocalFolder);
            }
        });
    });

    // ---------- Diálogos no padrão modal (substituem alert/confirm/prompt nativos) ----------
    const TIPOS_DIALOGO = {
        info: { icone: "bi-info-circle-fill", cor: "text-primary", titulo: "Aviso" },
        sucesso: { icone: "bi-check-circle-fill", cor: "text-success", titulo: "Pronto" },
        erro: { icone: "bi-exclamation-octagon-fill", cor: "text-danger", titulo: "Erro" },
        confirmar: { icone: "bi-question-circle-fill", cor: "text-primary", titulo: "Confirmar" },
        perigo: { icone: "bi-exclamation-triangle-fill", cor: "text-danger", titulo: "Atenção" },
    };
    let filaDialogos = Promise.resolve();

    function abrirDialogo(opts) {
        const exibir = () => new Promise((resolve) => {
            if (!window.bootstrap?.Modal) {
                // Sem Bootstrap (falha de CDN): cai no diálogo nativo para não travar o fluxo.
                if (opts.entrada) return resolve(window.prompt(opts.mensagem, opts.valorPadrao || ""));
                if (opts.cancelar) return resolve(window.confirm(opts.mensagem));
                window.alert(opts.mensagem);
                return resolve(true);
            }
            const tipo = TIPOS_DIALOGO[opts.tipo] || TIPOS_DIALOGO.info;
            const el = document.createElement("div");
            el.className = "modal fade";
            el.tabIndex = -1;
            el.setAttribute("role", "dialog");
            el.setAttribute("aria-modal", "true");
            el.innerHTML = `
                <div class="modal-dialog modal-dialog-centered">
                    <div class="modal-content">
                        <div class="modal-header">
                            <h5 class="modal-title d-flex align-items-center">
                                <i class="bi ${tipo.icone} ${tipo.cor} me-2" aria-hidden="true"></i><span data-titulo></span>
                            </h5>
                            <button type="button" class="btn-close" data-bs-dismiss="modal" aria-label="Fechar"></button>
                        </div>
                        <div class="modal-body">
                            <p class="mb-0" data-mensagem style="white-space:pre-line"></p>
                            ${opts.entrada ? '<input type="text" class="form-control mt-3" data-entrada>' : ""}
                        </div>
                        <div class="modal-footer">
                            ${opts.cancelar ? '<button type="button" class="btn btn-outline-secondary" data-cancelar></button>' : ""}
                            <button type="button" class="btn ${opts.tipo === "perigo" ? "btn-danger" : "btn-primary"}" data-ok></button>
                        </div>
                    </div>
                </div>`;
            // textContent: mensagens de erro e nomes nunca viram HTML.
            el.querySelector("[data-titulo]").textContent = opts.titulo || tipo.titulo;
            el.querySelector("[data-mensagem]").textContent = String(opts.mensagem ?? "");
            el.querySelector("[data-ok]").textContent = opts.botaoOk || "OK";
            const btnCancelar = el.querySelector("[data-cancelar]");
            if (btnCancelar) btnCancelar.textContent = opts.botaoCancelar || "Cancelar";
            const entrada = el.querySelector("[data-entrada]");
            if (entrada) {
                entrada.value = opts.valorPadrao || "";
                if (opts.placeholder) entrada.placeholder = opts.placeholder;
            }
            document.body.appendChild(el);

            const modal = new window.bootstrap.Modal(el);
            let resultado = opts.cancelar ? (opts.entrada ? null : false) : true;
            const confirmar = () => {
                resultado = entrada ? entrada.value : true;
                modal.hide();
            };
            el.querySelector("[data-ok]").addEventListener("click", confirmar);
            btnCancelar?.addEventListener("click", () => modal.hide());
            entrada?.addEventListener("keydown", (ev) => { if (ev.key === "Enter") { ev.preventDefault(); confirmar(); } });
            el.addEventListener("shown.bs.modal", () => (entrada || el.querySelector("[data-ok]")).focus());
            el.addEventListener("hidden.bs.modal", () => {
                modal.dispose();
                el.remove();
                resolve(resultado);
            });
            modal.show();
        });
        // Um diálogo por vez: os seguintes aguardam o anterior fechar.
        const p = filaDialogos.then(exibir, exibir);
        filaDialogos = p.catch(() => {});
        return p;
    }

    /** Aviso informativo. `tipo`: "info" | "sucesso". Resolve quando fechado. */
    window.uiAlerta = (mensagem, opts = {}) => abrirDialogo({ tipo: "info", ...opts, mensagem });
    /** Mensagem de erro (vermelha). */
    window.uiErro = (mensagem, opts = {}) => abrirDialogo({ ...opts, tipo: "erro", mensagem });
    /** Confirmação: resolve true/false. Use `{ perigo: true }` para ações destrutivas. */
    window.uiConfirmar = (mensagem, opts = {}) => abrirDialogo({
        ...opts,
        tipo: opts.perigo ? "perigo" : "confirmar",
        cancelar: true,
        botaoOk: opts.botaoOk || (opts.perigo ? "Excluir" : "Confirmar"),
        mensagem,
    });
    /** Pergunta com campo de texto: resolve a string digitada ou null se cancelado. */
    window.uiPerguntar = (mensagem, opts = {}) => abrirDialogo({
        tipo: "confirmar", ...opts, cancelar: true, entrada: true, mensagem,
    });

    /**
     * Exclui uma pessoa depois de mostrar exatamente o que será apagado (rostos e fotos de eventos).
     * Resolve true se excluiu.
     */
    window.excluirPessoaComAviso = async (id, nome) => {
        let impacto;
        try {
            impacto = await window.apiFetch(`/api/pessoas/${encodeURIComponent(id)}/impacto-exclusao`);
        } catch (err) {
            await window.uiErro(err.message);
            return false;
        }
        const linhas = [`Excluir ${nome} definitivamente?`, ""];
        linhas.push(`• ${impacto.rostos} rosto(s) saem da galeria e são apagados.`);
        if (impacto.eventos_apagados > 0) {
            linhas.push(`• ${impacto.eventos_apagados} evento(s) de ${nome} são apagados, com as fotos.`);
        }
        linhas.push("• As fotos do cadastro guiado são apagadas.");
        linhas.push("", "Não dá para desfazer. Se quer só parar de reconhecer, use o botão “Desativar” na lista de Pessoas (não apaga nada).");
        const ok = await window.uiConfirmar(linhas.join("\n"), { perigo: true, titulo: "Excluir pessoa" });
        if (!ok) return false;
        try {
            await window.apiFetch(`/api/pessoas/${encodeURIComponent(id)}`, { method: "DELETE" });
            return true;
        } catch (err) {
            await window.uiErro(err.message);
            return false;
        }
    };

    // Exclui eventos (admin) com aviso do que some junto. Devolve true se apagou.
    window.excluirEventosComAviso = async (ids) => {
        const corpo = (simular) => JSON.stringify({ evento_ids: ids, simular });
        const impacto = await window.apiFetch("/api/eventos/excluir-lote", { method: "POST", body: corpo(true) });
        const qtd = impacto.eventos === 1 ? "este evento" : `${impacto.eventos} eventos`;
        const linhas = [`Excluir ${qtd} definitivamente?`, "", "• A foto da cena e o recorte do rosto são apagados."];
        if (impacto.rostos_rotulados > 0) {
            linhas.push(`• ${impacto.rostos_rotulados} rosto(s) já vinculado(s) a uma pessoa saem do aprendizado do reconhecimento.`);
        }
        linhas.push("", "Não dá para desfazer.");
        const ok = await window.uiConfirmar(linhas.join("\n"), { perigo: true, titulo: "Excluir eventos" });
        if (!ok) return false;
        const r = await window.apiFetch("/api/eventos/excluir-lote", { method: "POST", body: corpo(false) });
        sessionStorage.setItem("event-batch-result", r.eventos === 1 ? "1 evento excluído." : `${r.eventos} eventos excluídos.`);
        return true;
    };
})();
