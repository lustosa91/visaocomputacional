function selectLocalFolder(path) {
    const input = document.getElementById("local-path-input");
    input.value = path;
    const modal = document.getElementById("localBrowserModal");
    modal.addEventListener("hidden.bs.modal", () => input.focus(), {once: true});
    bootstrap.Modal.getInstance(modal).hide();
}

async function sourceRequest(url, options, message) {
    try {
        await window.apiFetch(url, options);
        sessionStorage.setItem("sources-changed", message);
        location.reload();
    } catch (error) {
        uiErro(error.message);
    }
}

function addSource(type, fieldId, replaceId, button) {
    const input = document.getElementById(fieldId);
    const value = input.value.trim();
    if (!value) {
        input.focus();
        return;
    }
    const replacement = document.getElementById(replaceId)?.value;
    const payload = {tipo: type, [type === "local" ? "caminho" : "url_ou_id"]: value};
    if (replacement) payload.substituir_fonte_id = Number(replacement);
    button.disabled = true;
    sourceRequest("/api/fontes", {method: "POST", body: JSON.stringify(payload)},
        replacement ? "Fonte de fotos substituída." : "Fonte de fotos adicionada.")
        .finally(() => button.disabled = false);
}

function addLocalSource(button) {
    addSource("local", "local-path-input", "local-replacement", button);
}

function addDriveSource(button) {
    addSource("drive", "drive-url-input", "drive-replacement", button);
}

function toggleSource(id, active) {
    return sourceRequest("/api/fontes/" + id, {
        method: "PATCH", body: JSON.stringify({ativo: active}),
    }, active ? "Fonte ativada." : "Fonte desativada.");
}

async function deleteSource(id) {
    if (!(await uiConfirmar("Remover esta fonte? Os rostos dela sairão da galeria.", {
        perigo: true, botaoOk: "Remover",
    }))) return;
    await sourceRequest("/api/fontes/" + id, {method: "DELETE"}, "Fonte removida.");
}

async function triggerSync(fonte_id) {
    try {
        const result = await window.apiFetch("/api/sync", {
            method: "POST", body: JSON.stringify({fonte_id}),
        });
        if (result.execucao_id && window.htmx) {
            htmx.ajax("GET", "/ui/sync/" + result.execucao_id + "/progresso", {
                target: "#config-sync-progress", swap: "innerHTML",
            });
        }
    } catch (error) {
        uiErro(error.message);
    }
}


document.addEventListener("click", async event => {
    const button = event.target.closest("[data-switch-to][data-switch-from]");
    if (!button) return;
    const group = button.closest("[data-source-list]");
    const buttons = [...group.querySelectorAll("button:not(:disabled)")];
    buttons.forEach(control => control.disabled = true);
    try {
        await window.apiFetch("/api/fontes/" + button.dataset.switchTo, {
            method: "PATCH",
            body: JSON.stringify({
                ativo: true,
                substituir_fonte_id: Number(button.dataset.switchFrom),
            }),
        });
        sessionStorage.setItem("sources-changed", "Fonte de fotos substituída.");
        location.reload();
    } catch (error) {
        buttons.forEach(control => control.disabled = false);
        uiErro(error.message);
    }
});

document.addEventListener("DOMContentLoaded", () => {
    const list = document.querySelector("[data-source-list]");
    const message = list ? sessionStorage.getItem("sources-changed") : null;
    if (!message) return;
    sessionStorage.removeItem("sources-changed");
    const status = document.createElement("p");
    status.className = "alert alert-success py-2";
    status.setAttribute("role", "status");
    status.textContent = message;
    list.before(status);
});
