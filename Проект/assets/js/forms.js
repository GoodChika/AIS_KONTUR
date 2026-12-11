"use strict";

function field(label, name, type = "text", value = "", required = true) {
    const id = "field-" + name;
    const autocomplete =
        {
            name: "name",
            email: "email",
            phone: "tel",
            password: "new-password",
            repeat: "new-password",
        }[name] || "off";
    const input =
        type === "textarea"
            ? /* HTML */ `
                  <textarea id="${id}" name="${name}" rows="3" ${required ? "required" : ""}>
${escapeHtml(value)}</textarea>
              `
            : /* HTML */ `
                  <input
                      id="${id}"
                      name="${name}"
                      type="${type}"
                      value="${escapeHtml(value)}"
                      autocomplete="${autocomplete}"
                      ${type === "number" ? 'step="any" min="0"' : ""}
                      ${required ? "required" : ""}
                  />
              `;
    return /* HTML */ `
        <div class="field">
            <label for="${id}">${label}</label>
            ${input}
        </div>
    `;
}

function selectField(label, name, items, selected = "") {
    const options = items.map((item) => {
        const [value, text] = Array.isArray(item) ? item : [item, item];
        return /* HTML */ `
            <option
                value="${escapeHtml(value)}"
                ${String(value) === String(selected) ? "selected" : ""}
            >
                ${escapeHtml(text)}
            </option>
        `;
    });
    return /* HTML */ `
        <div class="field">
            <label for="field-${name}">${label}</label>
            <select id="field-${name}" name="${name}">
                ${options.join("")}
            </select>
        </div>
    `;
}

function bookingFields(booking) {
    const rooms = state.rooms.filter((room) => room.hotel === booking.hotel);
    return `
        ${field("Заезд", "checkin", "date", booking.checkin)}
        ${field("Выезд", "checkout", "date", booking.checkout)}
        ${selectField(
            "Номер",
            "room",
            rooms.map((room) => [room.id, roomName(room.id) + " · " + room.category]),
            booking.room,
        )}
        ${field("Гостей", "people", "number", booking.people)}`;
}

function openDialog(title, form, id, body, submit = "Сохранить") {
    dialogOrigin = document.activeElement;
    document.getElementById("dialog-layer")?.remove();
    const layer = document.createElement("div");
    layer.id = "dialog-layer";
    layer.className = "modal-backdrop";
    layer.innerHTML = /* HTML */ `
        <div class="modal" role="dialog" aria-modal="true" aria-labelledby="dialog-title">
            <div class="modal-head">
                <h2 id="dialog-title">${escapeHtml(title)}</h2>
                ${button("×", "dialog-close", "", "modal-close")}
            </div>
            <form data-form="${form}" data-id="${escapeHtml(id)}">
                <div class="modal-body">${body}</div>
                <div class="modal-foot">
                    ${button("Отмена", "dialog-close")}
                    <button type="submit" class="btn primary">${submit}</button>
                </div>
            </form>
        </div>
    `;
    document.body.append(layer);
    document.body.classList.add("dialog-open");
    layer.querySelector("input,select,textarea,button")?.focus();
}

function closeDialog() {
    document.getElementById("dialog-layer")?.remove();
    document.body.classList.remove("dialog-open");
    dialogOrigin?.focus();
    dialogOrigin = null;
}

function openForm(action, id) {
    const roomOptions = state.rooms.map((room) => [
        room.id,
        hotelName(room.hotel) + " · " + roomName(room.id),
    ]);
    let title,
        body,
        submit = "Сохранить";
    switch (action) {
        case "new-booking": {
            const room = findRoom(id);
            title = "Бронирование · " + room.category;
            body = /* HTML */ `
                <div class="form-grid">
                    ${field("Гость", "guest", "text", can("guest") ? account.name : "")}
                    ${field("Электронная почта", "email", "email", can("guest") ? account.email : "")}
                    ${field("Заезд", "checkin", "date", filters.from)}
                    ${field("Выезд", "checkout", "date", filters.to)}
                    ${field("Гостей", "people", "number", filters.people)}
                </div>
                <div class="quote-preview">
                    Базовая цена ${money(room.price)} за ночь ·
                    ${money(bookingPrice(room, filters.from, filters.to))} за выбранный период
                </div>
            `;
            submit = "Подтвердить бронирование";
            break;
        }
        case "new-group":
            title = "Групповое бронирование";
            body = /* HTML */ `
                <div class="form-grid">
                    ${field("Группа или организация", "name")}${field("Контактное лицо", "contact")}
                    ${field("Электронная почта", "email", "email")}
                    ${selectField(
                        "Гостиница",
                        "hotel",
                        state.hotels.map((h) => [h.id, h.name]),
                    )}
                    ${selectField("Договор", "contract", state.contracts)}
                    ${field("Заезд", "from", "date", filters.from)}${field("Выезд", "to", "date", filters.to)}
                </div>
                ${field("Участники, по одному на строку", "guests", "textarea")}
                <p>Номера для размещения</p>
                <div id="group-room-options">
                    ${state.rooms
                        .filter((room) => room.hotel === state.hotels[0]?.id)
                        .map(
                            (room) => /* HTML */ `
                                <label class="room-check">
                                    <input type="checkbox" name="rooms" value="${room.id}" />
                                    <span>${roomName(room.id)} · ${escapeHtml(room.category)}</span>
                                    <small>до ${room.capacity} гостей</small>
                                </label>
                            `,
                        )
                        .join("")}
                </div>
            `;
            break;
        case "extend-stay": {
            const booking = ownedBooking(id);
            if (!can("reception") || booking.status !== "CHECKED_IN")
                throw Error("Продлить можно только активное проживание");
            title = "Продлить проживание";
            body = `
                <p>${roomName(booking.room)} · текущий выезд ${formatDate(booking.checkout)}</p>
                ${field("Новая дата выезда", "checkout", "date")}
            `;
            submit = "Продлить";
            break;
        }
        case "cancel-booking":
            ownedBooking(id);
            title = "Отменить бронирование?";
            body = /* HTML */ ` <p>Бронирование ${escapeHtml(id)} получит статус «Отменено».</p> `;
            submit = "Отменить бронирование";
            break;
        case "refund": {
            const booking = ownedBooking(id);
            title = "Возврат по счёту " + id;
            body =
                field("Сумма возврата, ₽", "amount", "number", booking.refundLimit) +
                selectField("Способ возврата", "method", [
                    "Банковская карта",
                    "Наличные",
                    "Банковский перевод",
                ]) +
                field(
                    "Основание",
                    "reason",
                    "textarea",
                    "Возврат переплаты или предоплаты при отмене",
                );
            submit = "Зарегистрировать возврат";
            break;
        }
        case "payment": {
            const booking = ownedBooking(id);
            title = "Оплата счёта " + id;
            body = /* HTML */ `
                <div class="form-grid">
                    ${field("Сумма, ₽", "amount", "number", Math.max(0, invoiceAmount(booking) - booking.paid))}${selectField("Способ оплаты", "method", ["Банковская карта", "Наличные", "Банковский перевод"])}
                </div>
            `;
            submit = "Подтвердить оплату";
            break;
        }
        case "damage":
            title = "Фиксация ущерба";
            body = `${field("Описание", "description", "textarea")}<div class="form-grid">${field("Сумма, ₽", "amount", "number", 1500)}${selectField("Плательщик", "payer", ["Гость", "Гостиница"])}</div>`;
            break;
        case "service": {
            const bookings = state.bookings.filter(
                (b) =>
                    b.email === account.email &&
                    ["CONFIRMED", "CHECKED_IN"].includes(b.status) &&
                    b.hotel === state.services.find((service) => service.id === Number(id))?.hotel,
            );
            if (!bookings.length) throw Error("Для заказа услуги нужно активное бронирование");
            title = state.services.find((service) => service.id === Number(id)).name;
            body =
                selectField(
                    "Бронирование",
                    "booking",
                    bookings.map((b) => [b.id, b.id + " · " + hotelName(b.hotel)]),
                ) + field("Количество", "quantity", "number", 1);
            break;
        }
        case "room-status":
            title = "Состояние номера " + roomName(id);
            body = selectField(
                "Статус",
                "status",
                ["READY", "OCCUPIED", "CLEANING", "MAINTENANCE", "OUT_OF_SERVICE"].map((status) => [
                    status,
                    STATES[status][0],
                ]),
                findRoom(id).status,
            );
            break;
        case "new-cleaning":
            title = "Задание на уборку";
            body = /* HTML */ `
                <div class="form-grid">
                    ${selectField("Номер", "room", roomOptions)}${selectField("Тип уборки", "type", ["После выезда", "Текущая", "Плановая"])}${field("Исполнитель", "assignee", "text", account.name)}${selectField("Приоритет", "priority", ["Обычный", "Высокий"])}
                </div>
            `;
            break;
        case "cleaning-status":
            title = "Состояние задания " + id;
            body = selectField(
                "Статус",
                "status",
                ["NEW", "IN_PROGRESS", "DONE"].map((status) => [status, STATES[status][0]]),
                state.cleaning.find((task) => task.id === id).status,
            );
            break;
        case "new-repair":
            title = "Ремонтная заявка";
            body = /* HTML */ `
                <div class="form-grid">
                    ${selectField("Номер", "room", roomOptions)}${field("Оборудование", "asset")}${selectField("Приоритет", "priority", ["Обычный", "Высокий"])}
                </div>
                ${field("Неисправность", "description", "textarea")}
            `;
            break;
        case "finish-repair":
            title = "Завершение ремонта";
            body = field("Результат работ", "work", "textarea");
            break;
        case "new-stock-item":
            title = "Новая складская позиция";
            body =
                selectField(
                    "Гостиница",
                    "hotel",
                    state.hotels.map((hotel) => [hotel.id, hotel.name]),
                ) +
                field("Название позиции", "name") +
                selectField("Единица измерения", "unit", ["шт.", "компл.", "л", "кг", "м"]) +
                field("Минимальный остаток", "minimum", "number", 0) +
                field("Учётная цена за единицу, ₽", "cost", "number", 0) +
                "<p>Новая позиция создаётся с нулевым остатком. Поступление оформляется при приёмке закупки.</p>";
            break;
        case "new-request":
        case "repair-purchase": {
            const repair = state.maintenance.find((item) => item.id === id);
            title = "Заявка в снабжение";
            body =
                field(
                    "Назначение",
                    "title",
                    "text",
                    repair ? "Материалы для " + repair.asset : "",
                ) +
                field("Состав потребности", "lines", "textarea", repair?.parts || "") +
                selectField(
                    "Позиция склада",
                    "item",
                    state.stock.map((item) => [item.id, item.name]),
                ) +
                field("Количество", "quantity", "number", 1) +
                field("Ожидаемая сумма, ₽", "amount", "number", 0);
            break;
        }
        case "request-decision":
            title = "Решение по заявке " + id;
            body =
                selectField("Решение", "status", [
                    ["APPROVED", "Согласовать"],
                    ["REJECTED", "Отклонить"],
                ]) + field("Комментарий", "comment", "textarea");
            break;
        case "new-order":
            title = "Заказ поставщику";
            body =
                field("Поставщик", "supplier") +
                field("Срок поставки", "delivery", "date", "2026-11-20") +
                selectField(
                    "Позиция склада",
                    "item",
                    state.stock.map((item) => [item.id, item.name + " · " + item.unit]),
                ) +
                field("Количество", "quantity", "number", 1) +
                field("Цена за единицу, ₽", "price", "number", state.stock[0].cost);
            break;
        case "receive-order": {
            const order = state.orders.find((order) => order.id === id);
            if (!order || !["SENT", "PARTIAL"].includes(order.status))
                throw Error("Заказ недоступен для приёмки");
            title = "Приёмка " + order.id;
            body =
                table(
                    ["Позиция", "Заказано", "Принято", "Осталось"],
                    order.lines.map((line) =>
                        tableRow(
                            escapeHtml(state.stock.find((item) => item.id === line.item)?.name),
                            line.quantity,
                            line.received,
                            rounded(line.quantity - line.received),
                        ),
                    ),
                ) +
                order.lines
                    .map((line, index) =>
                        field(
                            state.stock.find((item) => item.id === line.item)?.name +
                                " · принять сейчас",
                            "received_" + index,
                            "number",
                            rounded(line.quantity - line.received),
                        ),
                    )
                    .join("") +
                field("Комментарий к поставке", "comment", "textarea", "", false);
            submit = "Принять на склад";
            break;
        }
        case "close-day":
            openAuditForm(id);
            return;
        case "new-user":
            title = "Новый сотрудник";
            body = /* HTML */ `
                <div class="form-grid">
                    ${field("Сотрудник", "name")}${field("Служебная почта", "email", "email")}${selectField(
                        "Роль",
                        "role",
                        Object.entries(ROLES)
                            .filter(([key]) => key !== "guest")
                            .map(([key, value]) => [key, value.title]),
                    )}${selectField("Область доступа", "hotel", ["Вся сеть", ...state.hotels.map((hotel) => hotel.name)])}
                    ${field("Первоначальный пароль", "password", "password")}
                </div>
            `;
            break;
        case "tariff": {
            const tariff = state.tariffs.find((item) => item.id === id) || {
                name: "",
                category: "Стандарт",
                price: 4800,
                prepay: 30,
                refundable: true,
            };
            title = id ? "Изменить тариф" : "Новый тариф";
            body = /* HTML */ `
                <div class="form-grid">
                    ${field("Название", "name", "text", tariff.name)}${selectField("Категория", "category", ["Стандарт", "Комфорт", "Люкс"], tariff.category)}
                    ${field("Цена за ночь, ₽", "price", "number", tariff.price)}${field("Предоплата, %", "prepay", "number", tariff.prepay)}
                    ${selectField(
                        "Возвратность",
                        "refundable",
                        [
                            ["true", "Возвратный"],
                            ["false", "Невозвратный"],
                        ],
                        String(tariff.refundable),
                    )}
                    ${selectField("Правило по загрузке", "dynamicRule", ["Без корректировки", "При загрузке от 80%", "При загрузке от 90%"], tariff.dynamicRule)}
                    ${field("Начало сезона", "seasonFrom", "date", tariff.seasonFrom, false)}${field("Конец сезона", "seasonTo", "date", tariff.seasonTo, false)}
                    ${field("Сезонная цена, ₽", "seasonPrice", "number", tariff.seasonPrice, false)}
                </div>
            `;
            break;
        }
        default:
            throw Error("Форма не найдена");
    }
    openDialog(title, action, id, body, submit);
}

function auditResultsMarkup(result) {
    return (
        panel(
            "Начисления за сутки",
            table(
                ["Бронь", "Сумма", "Состояние"],
                result.charges.map((charge) =>
                    tableRow(
                        escapeHtml(charge.booking),
                        money(charge.amount),
                        charge.alreadyPosted ? "Учтено" : "К проведению",
                    ),
                ),
            ),
            "Начисления по сохранённым ценам ночей. Ранее проведённые сутки повторно не начисляются.",
        ) +
        panel(
            "Неявки",
            table(
                ["Бронь", "Гость", "Удержание", "Переплата"],
                result.noShows.map((entry) =>
                    tableRow(
                        escapeHtml(entry.booking),
                        escapeHtml(entry.guest),
                        money(entry.penalty),
                        money(entry.refundBalance),
                    ),
                ),
            ),
            "Удержание рассчитывается по проценту неявки, установленному в тарифе.",
        ) +
        panel(
            "Результаты проверок",
            table(
                ["Проверка", "Результат", "Сообщение"],
                result.checks.map((check) =>
                    tableRow(
                        escapeHtml(check.label),
                        badge(check.severity === "warning" || !check.valid ? "WARNING" : "SUCCESS"),
                        escapeHtml(check.message),
                    ),
                ),
            ),
        ) +
        `<p>Ожидается в кассе: <strong>${money(result.expectedCash)}</strong> · Расхождение: <strong>${result.discrepancy === null ? "Проверьте сумму" : money(result.discrepancy)}</strong></p>`
    );
}

function updateAuditResults(result) {
    const container = document.getElementById("audit-results");
    if (container) container.innerHTML = auditResultsMarkup(result);
}

function openAuditForm(id) {
    const day = state.audits.find((day) => day.id === id);
    if (!day) throw Error("Операционный день не найден");
    const closed = day.status === "CLOSED";
    const preview = closed ? day.result || day.lastCheck || auditPreview(day) : auditPreview(day);
    const body =
        (closed
            ? ""
            : field("Фактическая сумма в кассе, ₽", "actualCash", "number", day.actualCash) +
              button("Проверить данные", "audit-check", day.id)) +
        `<div id="audit-results" class="section-space">${auditResultsMarkup(preview)}</div>` +
        (closed
            ? ""
            : `<label class="checkrow"><input type="checkbox" name="verified" required><span>Начисления, неявки и кассовая сверка проверены</span></label>`);
    openDialog(
        `${closed ? "Результат аудита" : "Проверка дня"} · ${formatDate(day.date)} · ${hotelName(day.hotel)}`,
        closed ? "audit-view" : "close-day",
        day.id,
        body,
        closed ? "Готово" : "Закрыть день",
    );
}
