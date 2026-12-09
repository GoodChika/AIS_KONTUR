"use strict";

const app = document.getElementById("app");
let state = emptyState();
let account = null;
let route = "";
let dialogOrigin = null;
let filters = {
    hotel: "all",
    from: new Date().toLocaleDateString("en-CA"),
    to: new Date(Date.now() + 3 * 86400000).toLocaleDateString("en-CA"),
    people: 2,
    bookingStatus: "all",
};

function escapeHtml(value) {
    return String(value ?? "").replace(
        /[&<>"']/g,
        (char) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[char],
    );
}

const money = (value) => `${Number(value || 0).toLocaleString("ru-RU")} ₽`;
const formatDate = (value) =>
    value ? new Date(value + "T12:00:00").toLocaleDateString("ru-RU") : "–";
const hotelName = (id) => state.hotels.find((hotel) => hotel.id === Number(id))?.name || "–";
const findRoom = (id) => state.rooms.find((room) => room.id === Number(id));
const roomName = (id) => `№ ${findRoom(id)?.number || "–"}`;
const nights = (from, to) => Math.round((Date.parse(to) - Date.parse(from)) / 86400000);
const currentRole = () => account?.role;
const can = (...roles) => roles.includes(currentRole());

const STATES = {
    PARTIAL: ["Частично получено", "warn"],
    NO_SHOW: ["Неявка", "bad"],
    NEEDS_REVIEW: ["Требует проверки", "warn"],
    CONFIRMED: ["Подтверждено", "good"],
    CHECKED_IN: ["Проживает", "neutral"],
    CHECKED_OUT: ["Завершено", "neutral"],
    CANCELLED: ["Отменено", "bad"],
    READY: ["Готов", "good"],
    OCCUPIED: ["Занят", "neutral"],
    CLEANING: ["Уборка", "warn"],
    MAINTENANCE: ["Ремонт", "bad"],
    OUT_OF_SERVICE: ["Недоступен", "bad"],
    NEW: ["Новая", "neutral"],
    IN_PROGRESS: ["В работе", "warn"],
    DONE: ["Выполнено", "good"],
    PENDING: ["Ожидает решения", "warn"],
    APPROVED: ["Согласовано", "good"],
    REJECTED: ["Отклонено", "bad"],
    SENT: ["Отправлено", "neutral"],
    RECEIVED: ["Получено", "good"],
    ACTIVE: ["Активен", "good"],
    BLOCKED: ["Заблокирован", "bad"],
    OPEN: ["Открыт", "warn"],
    CLOSED: ["Закрыт", "good"],
    SUCCESS: ["Успешно", "good"],
    OK: ["Работает", "good"],
    WARNING: ["Требует внимания", "warn"],
};

function badge(value) {
    const [label, color] = STATES[value] || [value, "neutral"];
    return /* HTML */ ` <span class="status ${color}">${escapeHtml(label)}</span> `;
}

function button(label, action, value = "", style = "") {
    return /* HTML */ `
        <button
            type="button"
            class="btn ${style}"
            data-action="${action}"
            data-value="${escapeHtml(value)}"
        >
            ${label}
        </button>
    `;
}

const link = (label, target, style = "sm") => button(label, "navigate", target, style);
const tableRow = (...cells) => /* HTML */ `
    <tr>
        ${cells.map((cell) => /* HTML */ ` <td>${cell}</td> `).join("")}
    </tr>
`;

function table(headers, rows) {
    return /* HTML */ `
        <div class="table-wrap">
            <table>
                <thead>
                    <tr>
                        ${headers.map((label) => /* HTML */ ` <th>${label}</th> `).join("")}
                    </tr>
                </thead>
                <tbody>
                    ${
                        rows.join("") ||
                        /* HTML */ `
                            <tr>
                                <td colspan="${headers.length}">Нет записей</td>
                            </tr>
                        `
                    }
                </tbody>
            </table>
        </div>
    `;
}

function panel(title, body, description = "") {
    return /* HTML */ `
        <section class="panel">
            <div class="panel-head">
                <div>
                    <h2>${title}</h2>
                    ${description ? /* HTML */ ` <p>${description}</p> ` : ""}
                </div>
            </div>
            ${body}
        </section>
    `;
}

function metric(label, value, note = "") {
    return /* HTML */ `
        <article class="stat">
            <div class="stat-label">${label}</div>
            <div class="stat-num">${value}</div>
            <div class="stat-note">${note}</div>
        </article>
    `;
}

function notify(message) {
    document.querySelector(".toast")?.remove();
    const toast = document.createElement("div");
    toast.className = "toast";
    toast.role = "status";
    toast.textContent = message;
    document.getElementById("notifications").append(toast);
    setTimeout(() => toast.remove(), 3500);
}

function navigate(target = NAV[currentRole()][0][0]) {
    const hash = `#/${currentRole()}/${target}`;
    closeDialog();
    if (location.hash === hash) render();
    else location.hash = hash;
}

function ownedBooking(id) {
    const booking = state.bookings.find((item) => item.id === id);
    if (!booking || (can("guest") && booking.email !== account.email))
        throw Error("Бронирование не найдено");
    return booking;
}

const paths = {
    "layout-dashboard":
        '<rect x="3" y="3" width="7" height="9"/><rect x="14" y="3" width="7" height="5"/><rect x="14" y="12" width="7" height="9"/><rect x="3" y="16" width="7" height="5"/>',
    search: '<circle cx="11" cy="11" r="7"/><path d="m20 20-4-4"/>',
    "calendar-days":
        '<rect x="3" y="5" width="18" height="16" rx="2"/><path d="M16 3v4M8 3v4M3 10h18"/>',
    "calendar-check":
        '<rect x="3" y="5" width="18" height="16" rx="2"/><path d="M16 3v4M8 3v4M3 10h18m5 5 2 2 4-4"/>',
    "bed-double": '<path d="M2 4v16M22 4v16M2 8h20v9H2zm0 3h20M6 8v3m12-3v3"/>',
    gift: '<rect x="3" y="8" width="18" height="13" rx="2"/><path d="M12 8v13M3 12h18M12 8C8 8 5 7 5 4a3 3 0 0 1 6-1l1 5Zm0 0c4 0 7-1 7-4a3 3 0 0 0-6-1l-1 5Z"/>',
    "concierge-bell": '<path d="M3 19h18M5 16a7 7 0 0 1 14 0H5ZM12 9V6m-2 0h4"/>',
    "user-round": '<circle cx="12" cy="8" r="4"/><path d="M4 21a8 8 0 0 1 16 0"/>',
    receipt: '<path d="M4 3h16v18l-4-2-4 2-4-2-4 2V3zm4 5h8m-8 4h8m-8 4h5"/>',
    "chart-no-axes-combined": '<path d="M3 3v18h18M6 16l5-6 4 3 5-8"/>',
    "users-round":
        '<circle cx="9" cy="7" r="3"/><path d="M3 19v-2a6 6 0 0 1 12 0v2M17 4a3 3 0 0 1 0 6m4 9v-2a5 5 0 0 0-4-5"/>',
    sparkles: '<path d="m12 3 2 7 7 2-7 2-2 7-2-7-7-2 7-2 2-7ZM4 3v3m-2-1h4"/>',
    wrench: '<path d="M14 7a5 5 0 0 0-6 6L3 18a2 2 0 0 0 3 3l5-5a5 5 0 0 0 6-6l-3 3-3-3 3-3Z"/>',
    "package-check":
        '<path d="m12 2 9 5v10l-9 5-9-5V7l9-5ZM3 7l9 5 9-5M12 12v10m4-17-9 5m6 7 2 2 4-4"/>',
    "clipboard-list":
        '<rect x="4" y="4" width="16" height="18" rx="2"/><path d="M9 4V2h6v2M8 10h8M8 14h8M8 18h5"/>',
    truck: '<path d="M2 5h12v12H2zm12 5h4l4 4v3h-8M5 17a2 2 0 1 0 4 0 2 2 0 0 0-4 0m12 0a2 2 0 1 0 4 0 2 2 0 0 0-4 0"/>',
    boxes: '<rect x="2" y="3" width="9" height="9"/><rect x="13" y="3" width="9" height="9"/><rect x="7" y="13" width="10" height="9"/>',
    "wallet-cards": '<rect x="2" y="5" width="20" height="15" rx="2"/><path d="M2 9h20M16 14h3"/>',
    "moon-star":
        '<path d="M18 18a8 8 0 1 1-11-11 8 8 0 0 0 11 11ZM18 3l1 2 2 1-2 1-1 2-1-2-2-1 2-1 1-2Z"/>',
    "building-2":
        '<rect x="3" y="2" width="12" height="20"/><path d="M15 10h6v12H3M7 6h4M7 10h4M7 14h4M7 18h4m11-4h2m-2 4h2"/>',
    "plug-zap": '<path d="M8 2v6m8-6v6M5 8h14v4a7 7 0 0 1-14 0V8Zm7 11v3m2-8-3 4 2-4"/>',
    "scroll-text":
        '<path d="M7 4h13v15a3 3 0 0 1-3 3H6a3 3 0 0 1-3-3V6a2 2 0 0 1 4 0v13a2 2 0 0 0 4 0m0-11h5m-5 4h5"/>',
    settings:
        '<circle cx="12" cy="12" r="3"/><path d="M12 2v3m0 14v3M2 12h3m14 0h3M4.9 4.9 7 7m10 10 2.1 2.1M19.1 4.9 17 7M7 17l-2.1 2.1"/>',
    "arrow-right": '<path d="M5 12h14m-6-6 6 6-6 6"/>',
    "chevron-right": '<path d="m9 18 6-6-6-6"/>',
    "arrow-left": '<path d="M19 12H5m6 6-6-6 6-6"/>',
    "log-out": '<path d="M9 21H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h4m8 4 4 5-4 5m4-5H9"/>',
    plus: '<path d="M12 5v14M5 12h14"/>',
    check: '<path d="m4 12 5 5L20 6"/>',
    "alert-circle": '<circle cx="12" cy="12" r="9"/><path d="M12 7v6m0 4h.01"/>',
    "rotate-ccw": '<path d="M3 11a9 9 0 1 1 3 7M3 3v8h8"/>',
    filter: '<path d="M3 4h18l-7 8v6l-4 3v-9L3 4Z"/>',
    "circle-help":
        '<circle cx="12" cy="12" r="10"/><path d="M9 9a3 3 0 0 1 6 1c0 2-3 2-3 4m0 4h.01"/>',
    coffee: '<path d="M4 6h13v8a6 6 0 0 1-6 6H10a6 6 0 0 1-6-6V6Zm13 2h2a3 3 0 0 1 0 6h-2M8 2v2m5-2v2"/>',
    "car-front": '<path d="M5 17 6 7h12l1 10m-14-5h14M3 17h18v3H3v-3Zm3 3v2m12-2v2"/>',
    "clock-3": '<circle cx="12" cy="12" r="9"/><path d="M12 6v6h5"/>',
    waves: '<path d="M2 8q3-3 6 0t6 0t6 0m-18 6q3-3 6 0t6 0t6 0m-18 6q3-3 6 0t6 0t6 0"/>',
    "parking-circle": '<circle cx="12" cy="12" r="9"/><path d="M9 17V7h4a3 3 0 0 1 0 6H9"/>',
    "calendar-clock":
        '<rect x="3" y="4" width="18" height="17" rx="2"/><path d="M3 9h18m-5-7v4M8 2v4m4 7v4l3 2"/>',
    "file-text": '<path d="M5 2h10l5 5v15H5V2Zm10 0v5h5M8 12h9M8 16h9"/>',
    download: '<path d="M12 3v12m-4-4 4 4 4-4M4 17v4h16v-4"/>',
    info: '<circle cx="12" cy="12" r="9"/><path d="M12 11v6m0-9h.01"/>',
    menu: '<path d="M4 6h16M4 12h16M4 18h16"/>',
    eye: '<path d="M2 12s4-7 10-7 10 7 10 7-4 7-10 7-10-7-10-7Zm10-3a3 3 0 1 0 0 6 3 3 0 0 0 0-6"/>',
};
const ico = (n) => /* HTML */ `
    <svg class="ic" viewBox="0 0 24 24" aria-hidden="true">${paths[n] || paths.info}</svg>
`;
