"use strict";

const rounded = (value) => Math.round(Number(value) * 1000) / 1000;

function validDate(value) {
    if (typeof value !== "string" || !/^\d{4}-\d{2}-\d{2}$/.test(value)) return false;
    const parsed = new Date(value + "T12:00:00Z");
    return Number.isFinite(parsed.getTime()) && parsed.toISOString().slice(0, 10) === value;
}

// Предварительные проверки помогают заполнить форму. Окончательные выполняет сервер.
function validatePeriod(from, to) {
    if (!validDate(from) || !validDate(to) || nights(from, to) < 1 || nights(from, to) > 366)
        throw Error("Проверьте период проживания: от 1 до 366 ночей");
}

function roomAvailable(room, from, to, excludedId = "") {
    return (
        room &&
        !["MAINTENANCE", "OUT_OF_SERVICE"].includes(room.status) &&
        !(room.periods || []).some(
            (period) => period.id !== excludedId && from < period.date_to && to > period.date_from,
        )
    );
}

function invoiceAmount(booking) {
    return booking.charges.reduce((sum, charge) => sum + Number(charge.amount), 0);
}

function validateBooking(data, room, excludedId = "") {
    validatePeriod(data.checkin, data.checkout);
    const people = Number(data.people);
    if (!Number.isInteger(people) || people < 1 || people > room?.capacity)
        throw Error("Проверьте количество гостей");
    if (!roomAvailable(room, data.checkin, data.checkout, excludedId))
        throw Error("Номер занят или недоступен на выбранные даты");
}

function bookingPrice(room, from, to) {
    let total = 0;
    for (let index = 0; index < nights(from, to); index++) {
        const day = new Date(from + "T12:00:00Z");
        day.setUTCDate(day.getUTCDate() + index);
        const date = day.toISOString().slice(0, 10);
        const rules = room.pricing || {};
        total += Number(
            rules.seasonFrom && rules.seasonFrom <= date && date <= rules.seasonTo
                ? rules.seasonPrice
                : room.price,
        );
    }
    return total;
}

function expectedCash(day) {
    return Number(day.expectedCash);
}
function auditPreview(day) {
    return day.preview || day.result;
}

async function recordAuditCheck(id, actualCash) {
    return apiRequest("/api/audits/" + encodeURIComponent(id) + "/check", {
        method: "POST",
        body: JSON.stringify({ id, data: { actualCash }, request_id: crypto.randomUUID() }),
    });
}

async function submitForm(action, id, fields, requestId) {
    if (action === "audit-view") {
        closeDialog();
        return;
    }
    const data = Object.fromEntries(fields);
    if (["check-in", "check-out", "close-day"].includes(action))
        data.verified = fields.has("verified");
    if (action === "new-group") data.rooms = fields.getAll("rooms");
    return performCommand(action, id, data, requestId);
}

function updateGroupRooms(form) {
    const hotel = Number(form.elements.hotel.value);
    const target = form.querySelector("#group-room-options");
    target.innerHTML = state.rooms
        .filter((room) => room.hotel === hotel)
        .map(
            (room) => `
        <label class="room-check"><input type="checkbox" name="rooms" value="${room.id}">
        <span>${roomName(room.id)} · ${escapeHtml(room.category)}</span>
        <small>до ${room.capacity} гостей</small></label>`,
        )
        .join("");
}
