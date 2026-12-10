"use strict";

async function login(form) {
    const data = new FormData(form);
    const email = String(data.get("username")).trim().toLowerCase();
    applyResponse(
        await apiRequest("/api/auth/login", {
            method: "POST",
            body: JSON.stringify({ email, password: data.get("password") }),
        }),
    );
    localStorage.setItem("contour-last-email", email);
    if (window.PasswordCredential && navigator.credentials)
        navigator.credentials.store(new PasswordCredential(form)).catch(() => {});
    await refreshState();
    filters.bookingStatus = "all";
    navigate();
}

async function register(form) {
    const data = Object.fromEntries(new FormData(form));
    applyResponse(
        await apiRequest("/api/auth/register", {
            method: "POST",
            body: JSON.stringify({ ...data, consent: Boolean(data.consent) }),
        }),
    );
    await refreshState();
    navigate();
}

async function logout() {
    await apiRequest("/api/auth/logout", { method: "POST" });
    closeDialog();
    account = null;
    csrfToken = "";
    state = emptyState();
    location.hash = "#/";
    render();
}

function calculateBooking(form) {
    const data = Object.fromEntries(new FormData(form));
    const booking = ownedBooking(form.dataset.id);
    const room = findRoom(data.room);
    validateBooking(data, room, booking.id);
    form.querySelector("#booking-price").textContent =
        "Новая стоимость: " + money(bookingPrice(room, data.checkin, data.checkout));
}

async function handleAction(action, value, element) {
    switch (action) {
        case "navigate":
            navigate(value);
            return;
        case "logout":
            await logout();
            return;
        case "dialog-close":
            closeDialog();
            return;
        case "menu-open":
            document.querySelector(".sidebar")?.classList.add("show");
            document.querySelector(".sidebar-backdrop")?.classList.add("show");
            return;
        case "menu-close":
            document.querySelector(".sidebar")?.classList.remove("show");
            document.querySelector(".sidebar-backdrop")?.classList.remove("show");
            return;
        case "booking-filter":
            filters.bookingStatus = value;
            render();
            return;
        case "calculate-booking":
            calculateBooking(element.closest("form"));
            return;
        case "audit-check": {
            const form = element.closest("form");
            form.querySelector(".operation-error")?.remove();
            const result = await recordAuditCheck(value, new FormData(form).get("actualCash"));
            updateAuditResults(result);
            return;
        }
        case "switch-role":
            applyResponse(await apiRequest("/api/state", { headers: { "X-Contour-Role": value } }));
            closeDialog();
            filters.bookingStatus = "all";
            navigate();
            return;
        case "complete-service":
            await performCommand("complete-service", value, {});
            return;
        case "toggle-user":
            await performCommand("toggle-user", value, {});
            return;
        default:
            openForm(action, value);
    }
}

async function handleSubmit(event) {
    const form = event.target;
    const id = form.getAttribute("id");
    if (
        !form.dataset.form &&
        !["login-form", "register-form", "catalog-form", "report-form"].includes(id)
    )
        return;
    event.preventDefault();
    form.querySelector(".operation-error")?.remove();
    const buttons = [...form.querySelectorAll('button[type="submit"]')];
    buttons.forEach((button) => (button.disabled = true));
    form.dataset.requestId ||= crypto.randomUUID();
    try {
        switch (id) {
            case "login-form":
                await login(form);
                return;
            case "register-form":
                await register(form);
                return;
            case "catalog-form": {
                const data = Object.fromEntries(new FormData(form));
                validatePeriod(data.from, data.to);
                Object.assign(filters, data, { people: Number(data.people) });
                render();
                return;
            }
            case "report-form": {
                const data = Object.fromEntries(new FormData(form));
                if (data.from > data.to) throw Error("Проверьте период отчёта");
                const report = await apiRequest(
                    "/api/reports?" + new URLSearchParams({ start: data.from, end: data.to }),
                );
                state.reportHotels = report.hotels;
                render();
                document.querySelector('#report-form [name="from"]').value = data.from;
                document.querySelector('#report-form [name="to"]').value = data.to;
                document.querySelector(".panel-head p").textContent =
                    formatDate(data.from) + " – " + formatDate(data.to);
                notify("Отчёт сформирован по данным PostgreSQL");
                return;
            }
            default:
                await submitForm(
                    form.dataset.form,
                    form.dataset.id || "",
                    new FormData(form),
                    form.dataset.requestId,
                );
        }
    } catch (error) {
        if ([400, 409, 422].includes(error.status)) delete form.dataset.requestId;
        if (error.audit) updateAuditResults(error.audit);
        const output = document.getElementById("auth-error");
        if (output) output.textContent = error.message;
        else {
            let inline = form.querySelector(".operation-error");
            if (!inline) {
                inline = document.createElement("p");
                inline.className = "form-error operation-error";
                inline.setAttribute("role", "alert");
                (form.querySelector(".modal-body") || form).append(inline);
            }
            inline.textContent = error.message;
            notify(error.message);
        }
    } finally {
        buttons.forEach((button) => (button.disabled = false));
    }
}

document.addEventListener("click", async (event) => {
    const element = event.target.closest("[data-action]");
    if (!element) return;
    event.preventDefault();
    try {
        await handleAction(element.dataset.action, element.dataset.value || "", element);
    } catch (error) {
        notify(error.message);
    }
});

document.addEventListener("submit", handleSubmit);
document.addEventListener("change", (event) => {
    if (event.target.name === "hotel" && event.target.closest('form[data-form="new-group"]'))
        updateGroupRooms(event.target.closest("form"));
    if (event.target.name === "account")
        document.getElementById("username").value = event.target.value;
    if (event.target.name === "item" && event.target.closest('form[data-form="new-order"]')) {
        const item = state.stock.find((item) => item.id === event.target.value);
        if (item) event.target.closest("form").querySelector('[name="price"]').value = item.cost;
    }
});

document.addEventListener("keydown", (event) => {
    const dialog = document.querySelector("#dialog-layer .modal");
    if (!dialog) return;
    if (event.key === "Escape") {
        closeDialog();
        return;
    }
    if (event.key !== "Tab") return;
    const controls = [...dialog.querySelectorAll("button,input,select,textarea")].filter(
        (control) => !control.disabled,
    );
    const first = controls[0],
        last = controls[controls.length - 1];
    if (event.shiftKey && document.activeElement === first) {
        event.preventDefault();
        last.focus();
    } else if (!event.shiftKey && document.activeElement === last) {
        event.preventDefault();
        first.focus();
    }
});

window.addEventListener("hashchange", () => {
    closeDialog();
    render();
});
bootstrapApplication();
