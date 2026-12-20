(() => {
    const panel = document.getElementById("live-alert-panel");
    const status = document.getElementById("live-alert-status");
    const picker = document.getElementById("alert-pause-picker");
    const resume = document.getElementById("resume-alerts");
    const settings = document.getElementById("alert-settings");
    const errorArea = document.getElementById("pause-error");
    const buttons = [...panel.querySelectorAll("[data-pause-minutes], #resume-alerts")];
    let expiryTimer;
    let saving = false;

    function render(state) {
        clearTimeout(expiryTimer);
        const message = state.estado === "pausados" ? "Alertas pausados até " + state.ate
            : state.estado === "desativados" ? "Alertas desativados"
            : panel.dataset.galleryReady === "true" ? "Alertas ativos" : "Alertas aguardando cadastro de rostos";
        if (status.textContent.trim() !== message) status.textContent = message;
        if (picker) picker.hidden = state.estado !== "ativos";
        if (resume) resume.hidden = state.estado !== "pausados";
        if (settings) settings.hidden = state.estado !== "desativados";
        if (state.estado === "pausados") {
            expiryTimer = setTimeout(refresh, Math.max(250, state.segundos_restantes * 1000 + 200));
        }
    }

    async function refresh() {
        if (saving) return;
        try {
            const state = await window.apiFetch("/api/config/alertas", {cache: "no-store"});
            if (!saving) render(state);
        } catch (_) {
            // A próxima consulta periódica recupera o estado após uma falha de conexão.
        }
    }

    async function changePause(minutes) {
        if (saving) return;
        saving = true;
        buttons.forEach(button => button.disabled = true);
        errorArea.hidden = true;
        try {
            render(await window.apiFetch("/api/config/alertas/pausa", {
                method: "PATCH", body: JSON.stringify({minutos: minutes}),
            }));
            picker.open = false;
            (minutes === null ? picker.querySelector("summary") : resume).focus();
        } catch (error) {
            errorArea.textContent = error.message;
            errorArea.hidden = false;
        } finally {
            saving = false;
            buttons.forEach(button => button.disabled = false);
        }
    }

    buttons.forEach(button => button.addEventListener("click", () => {
        changePause(button === resume ? null : Number(button.dataset.pauseMinutes));
    }));
    render(JSON.parse(panel.dataset.initialState));
    setInterval(() => { if (!document.hidden) refresh(); }, 15000);
    document.addEventListener("visibilitychange", () => { if (!document.hidden) refresh(); });
})();
