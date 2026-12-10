"use strict";

let csrfToken = "";

async function apiRequest(path, options = {}) {
    const response = await fetch(path, {
        credentials: "same-origin",
        ...options,
        headers: {
            "Content-Type": "application/json",
            ...(csrfToken ? { "X-CSRF-Token": csrfToken } : {}),
            ...(account ? { "X-Contour-Role": account.role } : {}),
            ...options.headers,
        },
    });
    const data = await response.json().catch(() => ({}));
    if (!response.ok) {
        const error = new Error(
            typeof data.detail === "string" ? data.detail : "Проверьте заполнение полей",
        );
        error.status = response.status;
        error.audit = data.audit;
        if (response.status === 401 && account && !path.includes("/auth/login")) {
            account = null;
            csrfToken = "";
            state = emptyState();
            closeDialog();
            render();
        }
        throw error;
    }
    return data;
}

function applyResponse(data) {
    if (data.state) state = data.state;
    if (data.account) account = data.account;
    if (data.csrf) csrfToken = data.csrf;
}

async function refreshState() {
    applyResponse(await apiRequest("/api/state"));
}

async function performCommand(action, id, data, requestId = crypto.randomUUID()) {
    const result = await apiRequest("/api/commands/" + encodeURIComponent(action), {
        method: "POST",
        body: JSON.stringify({ id: String(id || ""), data, request_id: requestId }),
    });
    applyResponse(result);
    if (result.refreshRequired) {
        try {
            await refreshState();
        } catch {
            closeDialog();
            notify("Операция сохранена. Обновите страницу для получения данных.");
            return;
        }
    }
    closeDialog();
    if (result.target) navigate(result.target);
    else render();
    notify(result.message || "Изменения сохранены");
}

async function bootstrapApplication() {
    try {
        applyResponse(await apiRequest("/api/auth/me"));
        await refreshState();
    } catch (error) {
        if (error.status !== 401) {
            app.innerHTML = `<main class="login-main"><p>Не удалось подключиться к серверу. Запустите приложение и обновите страницу.</p></main>`;
            return;
        }
    }
    render();
}
