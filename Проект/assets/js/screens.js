"use strict";

function brand() {
    return `
        <span class="brand-symbol">К</span>
        <span>
            <span class="brand-title">Контур</span>
            <span class="brand-sub">Гостиницы и путешествия</span>
        </span>
    `;
}

function render() {
    if (!account) {
        document.body.className = "auth-page";
        app.innerHTML = location.hash === "#/register" ? registrationScreen() : loginScreen();
        return;
    }
    const [requestedRole, ...parts] = location.hash.replace(/^#\/?/, "").split("/");
    const role = currentRole();
    route = parts.join("/") || NAV[role][0][0];
    const details = {
        guest: ["booking", "booking-edit"],
        reception: [
            "booking",
            "booking-edit",
            "check-in",
            "check-out",
            "folio",
            "group",
            "catalog",
        ],
        engineer: ["repair"],
        procurement: ["request"],
        accountant: ["folio"],
    };
    const screen = route.split("/")[0];
    if (
        requestedRole !== role ||
        ![...NAV[role].map((item) => item[0]), ...(details[role] || [])].includes(screen)
    ) {
        navigate();
        return;
    }
    let page;
    try {
        page = getScreen(route);
    } catch (error) {
        page = { title: error.message, html: link("Вернуться", NAV[role][0][0]) };
    }
    document.title = page.title + " · Контур";
    document.body.className = "role-" + role;
    app.innerHTML = `
        <div class="sidebar-backdrop" data-action="menu-close"></div>
        <div class="app">
            <aside class="sidebar">
                <a class="brand" href="#/${role}/${NAV[role][0][0]}">${brand()}</a>
                <div class="nav-title">
                    ${can("guest") ? "Личный кабинет" : "Рабочее пространство"}
                </div>
                <nav class="nav-list" aria-label="Основное меню">
                    ${NAV[role]
                        .map(
                            ([target, label, icon]) => `
                                <a
                                    class="navlink ${screen === target ? "active" : ""}"
                                    href="#/${role}/${target}"
                                >
                                    ${ico(icon)} ${label}
                                </a>
                            `,
                        )
                        .join("")}
                </nav>
                <div class="sidebar-bottom">
                    <div class="user-mini">
                        <span class="avatar">
                            ${escapeHtml(
                                account.name
                                    .split(" ")
                                    .map((word) => word[0])
                                    .join(""),
                            )}
                        </span>
                        <span>
                            <strong>${escapeHtml(account.name)}</strong>
                            <small>${ROLES[role].title}</small>
                        </span>
                    </div>
                    ${(account.roles || []).filter((key) => key !== role).map((key) =>
                        button(ROLES[key].title, "switch-role", key, "navlink"),
                    ).join("")}
                    ${button(ico("log-out") + " Выйти", "logout", "", "navlink")}
                </div>
            </aside>
            <main class="main">
                <header class="topbar">
                    <div class="crumb">
                        ${button(ico("menu"), "menu-open", "", "round-btn mobile-menu")}
                        <span>Контур / ${ROLES[role].title}</span>
                        ${ico("chevron-right")}
                        <strong>${page.title}</strong>
                    </div>
                    <span class="clock">${new Date().toLocaleDateString("ru-RU")}</span>
                </header>
                <div class="content">
                    <div class="page-head">
                        <div>
                            <p class="eyebrow">${ROLES[role].title}</p>
                            <h1>${page.title}</h1>
                            <p class="subtext">${page.subtitle || ""}</p>
                        </div>
                        <div class="page-actions">${page.actions || ""}</div>
                    </div>
                    ${page.html}
                </div>
            </main>
        </div>
    `;
}

function authArt() {
    return `
        <section class="login-art">
            <a class="login-logo" href="#/">${brand()}</a>
            <div class="art-copy">
                <span class="eyebrow">Санкт-Петербург · Калининград · Казань</span>
                <h1>
                    Место, куда
                    <br />
                    хочется вернуться.
                </h1>
                <p>
                    Три города. Ваш ритм.
                    <br />
                    Знакомое чувство комфорта.
                </p>
            </div>
            <span class="login-foot">КОНТУР / ГОСТИНИЦЫ</span>
        </section>
    `;
}

function loginScreen() {
    document.title = "Вход · Контур";
    const email = localStorage.getItem("contour-last-email") || ROLES.guest.email;
    return `
        <main class="login">
            ${authArt()}
            <section class="login-main">
                <div class="login-box">
                    <p class="eyebrow">С возвращением</p>
                    <h2>Войти в кабинет</h2>
                    <p class="desc">Бронирования, услуги и ваши привилегии.</p>
                    <form id="login-form" action="index.html" method="post" autocomplete="on">
                        ${selectField(
                            "Учётная запись",
                            "account",
                            Object.entries(ROLES).map(([key, meta]) => [
                                meta.email,
                                meta.person + " · " + meta.title,
                            ]),
                            email,
                        )}
                        <div class="field">
                            <label for="username">Электронная почта</label>
                            <input
                                id="username"
                                name="username"
                                type="email"
                                autocomplete="username"
                                value="${escapeHtml(email)}"
                                required
                            />
                        </div>
                        <div class="field">
                            <label for="password">Пароль</label>
                            <input
                                id="password"
                                name="password"
                                type="password"
                                autocomplete="current-password"
                                required
                            />
                        </div>
                        <div id="auth-error" class="form-error" role="alert"></div>
                        <button type="submit" class="btn primary wide">
                            Войти ${ico("arrow-right")}
                        </button>
                    </form>
                    <div class="signup-shortcut">
                        <span>Ещё нет аккаунта?</span>
                        <a class="signup-link" href="#/register">Зарегистрироваться</a>
                    </div>
                </div>
            </section>
        </main>
    `;
}

function registrationScreen() {
    document.title = "Регистрация · Контур";
    return `
        <main class="login">
            ${authArt()}
            <section class="login-main">
                <div class="login-box">
                    <p class="eyebrow">Ваши новые впечатления</p>
                    <h2>Создать аккаунт</h2>
                    <form id="register-form" autocomplete="on">
                        ${field("Как к вам обращаться", "name")}${field("Электронная почта", "email", "email")}${field("Телефон", "phone", "tel")}
                        <div class="form-grid">
                            ${field("Пароль", "password", "password", "")}${field("Повторите пароль", "repeat", "password", "")}
                        </div>
                        <label class="checkrow">
                            <input type="checkbox" name="consent" required />
                            <span>
                                Согласен на обработку данных для ведения аккаунта и бронирования.
                            </span>
                        </label>
                        <div id="auth-error" class="form-error" role="alert"></div>
                        <button class="btn primary wide" type="submit">Зарегистрироваться</button>
                    </form>
                    <a href="#/" class="back-to-login">${ico("arrow-left")} Уже есть аккаунт</a>
                </div>
            </section>
        </main>
    `;
}

function getScreen(path) {
    const [screen, id] = path.split("/");
    const pages = {
        catalog: catalogScreen,
        bookings: bookingsScreen,
        rooms: roomsScreen,
        groups: groupsScreen,
        tariffs: tariffsScreen,
        overview: managerScreen,
        reports: reportsScreen,
        loyalty: loyaltyScreen,
        services: servicesScreen,
        profile: profileScreen,
        "night-audit": auditScreen,
    };
    if (pages[screen]) return pages[screen]();
    switch (screen) {
        case "booking":
            return bookingScreen(ownedBooking(id));
        case "booking-edit":
            return bookingEditScreen(ownedBooking(id));
        case "check-in":
            return stayScreen(ownedBooking(id), true);
        case "check-out":
            return stayScreen(ownedBooking(id), false);
        case "folio":
            return folioScreen(ownedBooking(id));
        case "group":
            return groupScreen(id);
        case "repair":
            return repairScreen(id);
        case "request":
            return requestScreen(id);
        default:
            return registerScreen(screen);
    }
}

function registerScreen(screen) {
    // Простые реестры задаются колонками; сложные формы вынесены в отдельные функции.
    const registers = {
        folios: [
            "Счета гостей",
            ["Бронь", "Гость", "Начислено", "Оплачено", ""],
            state.bookings.map((b) =>
                tableRow(
                    b.id,
                    escapeHtml(b.guest),
                    money(invoiceAmount(b)),
                    money(b.paid),
                    link("Открыть", "folio/" + b.id),
                ),
            ),
        ],
        hotels: [
            "Гостиницы сети",
            ["Гостиница", "Город", "Номеров", "Загрузка", "ADR"],
            state.hotels.map((h) =>
                tableRow(
                    escapeHtml(h.name),
                    escapeHtml(h.city),
                    h.rooms,
                    h.occupancy + "%",
                    money(h.adr),
                ),
            ),
        ],
        cleaning: [
            "Задания на уборку",
            ["Задание", "Номер", "Тип", "Исполнитель", "Статус", ""],
            state.cleaning.map((t) =>
                tableRow(
                    t.id,
                    roomName(t.room),
                    escapeHtml(t.type),
                    escapeHtml(t.assignee),
                    badge(t.status),
                    button("Изменить", "cleaning-status", t.id, "sm"),
                ),
            ),
            button("Новое задание", "new-cleaning", "", "primary"),
        ],
        maintenance: [
            "Ремонтные заявки",
            ["Заявка", "Номер", "Оборудование", "Статус", ""],
            state.maintenance.map((t) =>
                tableRow(
                    t.id,
                    roomName(t.room),
                    escapeHtml(t.asset),
                    badge(t.status),
                    link("Открыть", "repair/" + t.id),
                ),
            ),
            button("Создать заявку", "new-repair", "", "primary"),
        ],
        assets: [
            "Оснащение",
            ["Инвентарный №", "Наименование", "Номер", "Состояние"],
            state.assets.map((t) =>
                tableRow(
                    escapeHtml(t.inventory),
                    escapeHtml(t.name),
                    roomName(t.room),
                    escapeHtml(t.state),
                ),
            ),
        ],
        requests: [
            "Заявки на закупку",
            ["Заявка", "Назначение", "Сумма", "Статус", ""],
            state.requests.map((t) =>
                tableRow(
                    t.id,
                    escapeHtml(t.title),
                    money(t.amount),
                    badge(t.status),
                    link("Открыть", "request/" + t.id),
                ),
            ),
            button("Новая заявка", "new-request", "", "primary"),
        ],
        orders: [
            "Заказы поставщикам",
            ["Заказ", "Поставщик", "Сумма", "Заказано / принято / осталось", "Статус", ""],
            state.orders.map((t) =>
                tableRow(
                    t.id,
                    escapeHtml(t.supplier),
                    money(t.amount),
                    (t.lines || [])
                        .map(
                            (line) =>
                                `${escapeHtml(state.stock.find((item) => item.id === line.item)?.name)}: ${line.quantity} / ${line.received} / ${rounded(line.quantity - line.received)}`,
                        )
                        .join("<br>"),
                    badge(t.status),
                    ["SENT", "PARTIAL"].includes(t.status)
                        ? button("Принять позиции", "receive-order", t.id, "sm")
                        : "–",
                ),
            ),
        ],
        inventory: [
            "Склад",
            ["Позиция", "Единица", "Остаток", "Минимум"],
            state.stock.map((t) => tableRow(escapeHtml(t.name), escapeHtml(t.unit), t.qty, t.min)),
            can("procurement") ? button("Новая позиция", "new-stock-item", "", "primary") : "",
        ],
        payments: [
            "Платежи",
            ["Платёж", "Бронь", "Способ / назначение", "Сумма", "Статус"],
            state.payments.map((t) =>
                tableRow(t.id, t.booking, escapeHtml(t.kind), money(t.amount), badge(t.status)),
            ),
        ],
        users: [
            "Пользователи и роли",
            ["Пользователь", "Почта", "Роль", "Доступ", "Статус", ""],
            state.users.map((t) =>
                tableRow(
                    escapeHtml(t.name),
                    escapeHtml(t.email),
                    ROLES[t.role].title,
                    escapeHtml(t.hotel),
                    badge(t.status),
                    t.id !== account.id
                        ? button(
                              t.status === "ACTIVE" ? "Блокировать" : "Разблокировать",
                              "toggle-user",
                              t.id,
                              "sm",
                          )
                        : "–",
                ),
            ),
            button("Добавить сотрудника", "new-user", "", "primary"),
        ],
        integrations: [
            "Интеграции",
            ["Сервис", "Направление", "Состояние", "Очередь", "Последний обмен"],
            state.integrations.map((t) =>
                tableRow(
                    escapeHtml(t.name),
                    escapeHtml(t.kind),
                    badge(t.status),
                    t.queue,
                    escapeHtml(t.last),
                ),
            ),
        ],
        events: [
            "Журнал действий",
            ["Дата", "Пользователь", "Действие", "Объект"],
            state.events.map((t) =>
                tableRow(
                    escapeHtml(t.date),
                    escapeHtml(t.actor),
                    escapeHtml(t.action),
                    escapeHtml(t.object),
                ),
            ),
        ],
    };
    if (!registers[screen]) throw Error("Экран не найден");
    const [title, headers, rows, actions] = registers[screen];
    return { title, actions, html: panel(title, table(headers, rows)) };
}

function catalogScreen() {
    const rooms = state.rooms.filter(
        (room) =>
            (filters.hotel === "all" || room.hotel === Number(filters.hotel)) &&
            room.capacity >= filters.people &&
            roomAvailable(room, filters.from, filters.to),
    );
    return {
        title: "Найдите своё место",
        subtitle: "Выберите город, даты и комфорт, который подходит вам.",
        html: `
            <form id="catalog-form" class="filterbar">
                ${selectField("Гостиница", "hotel", [["all", "Все направления"], ...state.hotels.map((h) => [h.id, h.city + " · " + h.name])], filters.hotel)}
                ${field("Заезд", "from", "date", filters.from)}${field("Выезд", "to", "date", filters.to)}${selectField("Гости", "people", [1, 2, 3, 4], filters.people)}
                <button type="submit" class="btn primary">Найти номера</button>
            </form>
            <p class="result-count">Найдено вариантов: ${rooms.length}</p>
            <div class="grid cols3">
                ${rooms
                    .map(
                        (room) => `
                            <article class="card room-card">
                                <div class="room-photo ${room.photo}">
                                    <span class="photo-city">
                                        ${escapeHtml(hotelName(room.hotel))}
                                    </span>
                                </div>
                                <div class="room-body">
                                    <h3>${escapeHtml(room.category)}</h3>
                                    <p>До ${room.capacity} гостей · номер ${room.number}</p>
                                    <div class="amenities">
                                        ${room.amenities
                                            .map(
                                                (item) => `
                                                    <span>${escapeHtml(item)}</span>
                                                `,
                                            )
                                            .join("")}
                                    </div>
                                    <div class="flex between">
                                        <div class="price">
                                            ${money(bookingPrice(room, filters.from, filters.to))}
                                            <small>за весь период</small>
                                        </div>
                                        ${button("Выбрать", "new-booking", room.id, "primary")}
                                    </div>
                                </div>
                            </article>
                        `,
                    )
                    .join("")}
            </div>
        `,
    };
}

function bookingsScreen() {
    const bookings = state.bookings.filter(
        (b) =>
            (!can("guest") || b.email === account.email) &&
            (filters.bookingStatus === "all" || b.status === filters.bookingStatus),
    );
    const tabs = can("reception")
        ? [
              ["all", "Все"],
              ["CONFIRMED", "Ожидают заезда"],
              ["CHECKED_IN", "Проживают"],
              ["CHECKED_OUT", "Завершены"],
          ]
              .map(([value, label]) =>
                  button(
                      label,
                      "booking-filter",
                      value,
                      filters.bookingStatus === value ? "primary" : "",
                  ),
              )
              .join("")
        : "";
    return {
        title: can("guest") ? "Мои бронирования" : "Бронирования",
        actions: link("Новое бронирование", "catalog", "primary"),
        html: `
            <div class="quick-links">${tabs}</div>
            <div class="section-space">
                ${panel(
                    "Реестр бронирований",
                    table(
                        ["Бронь", "Гость", "Номер", "Период", "Статус", ""],
                        bookings.map((b) =>
                            tableRow(
                                b.id,
                                escapeHtml(b.guest),
                                roomName(b.room),
                                `${formatDate(b.checkin)}<small>до ${formatDate(b.checkout)}</small>`,
                                badge(b.status),
                                link("Открыть", "booking/" + b.id),
                            ),
                        ),
                    ),
                )}
            </div>
        `,
    };
}

function bookingScreen(booking) {
    const actions = [link("Все бронирования", "bookings")];
    if (booking.status === "CONFIRMED") {
        actions.push(
            link("Изменить", "booking-edit/" + booking.id),
            button("Отменить", "cancel-booking", booking.id, "danger"),
        );
        if (can("reception"))
            actions.push(link("Оформить заезд", "check-in/" + booking.id, "primary"));
    }
    if (can("reception") && booking.status === "CHECKED_IN") {
        actions.push(
            button("Продлить проживание", "extend-stay", booking.id),
            link("Оформить выезд", "check-out/" + booking.id, "primary"),
        );
    }
    return {
        title: "Бронирование " + booking.id,
        subtitle: booking.guest + " · " + hotelName(booking.hotel),
        actions: actions.join(""),
        html:
            panel(
                "Размещение",
                table(
                    ["Параметр", "Значение"],
                    [
                        tableRow("Гость", escapeHtml(booking.guest)),
                        tableRow("Номер", roomName(booking.room)),
                        tableRow(
                            "Заезд / выезд",
                            formatDate(booking.checkin) + " – " + formatDate(booking.checkout),
                        ),
                        tableRow("Гостей", booking.people),
                        tableRow("Стоимость", money(booking.total)),
                        tableRow("Статус", badge(booking.status)),
                    ],
                ),
            ) +
            `
                <div class="section-space">
                    ${can("guest") ? compactBill(booking) : link("Счёт гостя", "folio/" + booking.id)}
                </div>
            ` + serviceCompletionPanel(booking),
    };
}

function serviceCompletionPanel(booking) {
    if (!can("reception")) return "";
    const orders = state.serviceOrders.filter((order) => order.booking === booking.id);
    if (!orders.length) return "";
    return panel("Заказанные услуги", table(["Услуга", "Количество", "Статус", "Действие"],
        orders.map((order) => tableRow(
            escapeHtml(state.services.find((service) => service.id === order.service)?.name || order.id),
            order.quantity,
            badge(order.status),
            ["NEW", "IN_PROGRESS"].includes(order.status)
                ? button("Подтвердить оказание", "complete-service", order.id, "sm")
                : "",
        ))));
}

function bookingEditScreen(booking) {
    if (booking.status !== "CONFIRMED") throw Error("Изменение доступно до заезда");
    return {
        title: "Изменить бронирование",
        subtitle: booking.id + " · " + booking.guest,
        actions: link("Отмена", "booking/" + booking.id),
        html: panel(
            "Условия размещения",
            `
                <form data-form="edit-booking" data-id="${booking.id}" class="form-grid">
                    ${bookingFields(booking)}
                    <div class="full quote-preview" id="booking-price">
                        Стоимость: ${money(booking.total)}
                    </div>
                    <div class="full quick-links section-space">
                        ${button("Пересчитать", "calculate-booking")}
                        <button type="submit" class="btn primary">Сохранить</button>
                    </div>
                </form>
            `,
        ),
    };
}

function stayScreen(booking, arrival) {
    if (booking.status !== (arrival ? "CONFIRMED" : "CHECKED_IN"))
        throw Error("Операция недоступна для этого состояния брони");
    const body = arrival
        ? `
              <div class="form-grid">
                  ${selectField("Документ", "documentType", ["Паспорт РФ", "Заграничный паспорт"])}${field("Номер документа", "documentNumber")}
              </div>
              <label class="checkrow">
                  <input name="verified" type="checkbox" required />
                  <span>Документ и сведения гостя проверены</span>
              </label>
          `
        : `
        ${compactBill(booking)}<div class="section-space">${button("Зафиксировать ущерб", "damage", booking.id)}</div>
        <label class="checkrow"><input name="verified" type="checkbox" required><span>Ключи и состояние номера проверены</span></label>`;
    return {
        title: arrival ? "Регистрация заезда" : "Оформление выезда",
        subtitle: booking.id + " · " + booking.guest,
        actions: link("К бронированию", "booking/" + booking.id),
        html: panel(
            "Размещение " + roomName(booking.room),
            `
                <form data-form="${arrival ? "check-in" : "check-out"}" data-id="${booking.id}">
                    ${body}
                    <button type="submit" class="btn primary section-space">Подтвердить</button>
                </form>
            `,
        ),
    };
}

function compactBill(booking) {
    const amount = invoiceAmount(booking);
    return (
        panel(
            "Счёт гостя",
            table(
                ["Начислено", "Оплачено", "Остаток"],
                [
                    tableRow(
                        money(amount),
                        money(booking.paid),
                        money(Math.max(0, amount - booking.paid)),
                    ),
                ],
            ),
        ) +
        (booking.paid > amount
            ? `<p>Переплата к возврату: <strong>${money(booking.paid - amount)}</strong></p>`
            : "") +
        (can("reception", "accountant") && booking.refundLimit > 0
            ? `<div class="section-space">${button("Оформить возврат", "refund", booking.id)}</div>`
            : "") +
        (amount > booking.paid &&
        !["CANCELLED", "NO_SHOW"].includes(booking.status) &&
        (booking.status !== "CHECKED_OUT" || (booking.postpay && can("reception", "accountant")))
            ? `
                  <div class="section-space">
                      ${button("Оплатить", "payment", booking.id, "primary")}
                  </div>
              `
            : "")
    );
}

function folioScreen(booking) {
    return {
        title: "Счёт " + booking.id,
        subtitle: booking.guest,
        actions: link("Все счета", "folios"),
        html:
            panel(
                "Детализация",
                table(
                    ["Начисление", "Сумма"],
                    booking.charges.map((item) =>
                        tableRow(escapeHtml(item.name), money(item.amount)),
                    ),
                ),
            ) +
            `
                <div class="section-space">${compactBill(booking)}</div>
            `,
    };
}

function groupsScreen() {
    return {
        title: "Групповые брони",
        actions: button("Оформить группу", "new-group", "", "primary"),
        html: panel(
            "Группы",
            table(
                ["Группа", "Контакт", "Период", "Номеров", "Статус", ""],
                state.groups.map((g) =>
                    tableRow(
                        escapeHtml(g.name),
                        escapeHtml(g.contact),
                        formatDate(g.from) + " – " + formatDate(g.to),
                        g.rooms.length,
                        badge(g.status || "CONFIRMED"),
                        link("Открыть", "group/" + g.id),
                    ),
                ),
            ),
        ),
    };
}

function groupScreen(id) {
    const group = state.groups.find((item) => item.id === id);
    if (!group) throw Error("Группа не найдена");
    return {
        title: group.name,
        subtitle: group.id + " · " + group.contact,
        actions: link("Все группы", "groups"),
        html:
            (group.validationError
                ? `<p class="form-error">${escapeHtml(group.validationError)}</p>`
                : "") +
            panel(
                "Условия размещения",
                `<p>${escapeHtml(group.contract)}</p><p>${formatDate(group.from)} – ${formatDate(group.to)}</p><p>${escapeHtml(group.guests).replace(/\n/g, "<br>")}</p>` +
                    table(
                        ["Гостиница", "Номер", "Категория"],
                        group.rooms.map((id) => {
                            const room = findRoom(id);
                            return tableRow(
                                escapeHtml(hotelName(room.hotel)),
                                roomName(id),
                                escapeHtml(room.category),
                            );
                        }),
                    ),
            ) +
            `<div class="section-space">${panel(
                "Связанные бронирования",
                table(
                    ["Бронь", "Участники", "Номер", "Стоимость", "Статус", ""],
                    (group.bookingIds || [])
                        .map((id) => state.bookings.find((booking) => booking.id === id))
                        .filter(Boolean)
                        .map((booking) =>
                            tableRow(
                                booking.id,
                                escapeHtml(booking.guest),
                                roomName(booking.room),
                                money(booking.total),
                                badge(booking.status),
                                link("Открыть", "booking/" + booking.id),
                            ),
                        ),
                ),
            )}</div>`,
    };
}

function roomsScreen() {
    return {
        title: "Номерной фонд",
        subtitle: "Категории, вместимость и состояния.",
        html: panel(
            "Номера",
            table(
                ["Гостиница", "Номер", "Категория", "Гостей", "Статус", ""],
                state.rooms.map((r) =>
                    tableRow(
                        escapeHtml(hotelName(r.hotel)),
                        roomName(r.id),
                        escapeHtml(r.category),
                        r.capacity,
                        badge(r.status),
                        can("manager", "housekeeping")
                            ? button("Изменить", "room-status", r.id, "sm")
                            : "–",
                    ),
                ),
            ),
        ),
    };
}

function tariffsScreen() {
    return {
        title: "Тарифы",
        subtitle: "Базовые условия и параметры сезонных цен.",
        actions: button("Добавить тариф", "tariff", "", "primary"),
        html: panel(
            "Тарифные планы",
            table(
                ["Тариф", "Гостиница", "Категория", "Цена / ночь", "Сезон", ""],
                state.tariffs.map((t) =>
                    tableRow(
                        escapeHtml(t.name),
                        escapeHtml(hotelName(t.hotel)),
                        escapeHtml(t.category),
                        money(t.price),
                        t.seasonFrom
                            ? `${formatDate(t.seasonFrom)} – ${formatDate(t.seasonTo)}`
                            : "–",
                        button("Изменить", "tariff", t.id, "sm"),
                    ),
                ),
            ),
        ),
    };
}

function managerScreen() {
    const hotel = state.hotels[0];
    return {
        title: "Показатели гостиницы",
        subtitle: hotel.name,
        html: `
            <div class="grid cols3">
                ${metric("Загрузка", hotel.occupancy + "%")}${metric("ADR", money(hotel.adr))}${metric("RevPAR", money((hotel.adr * hotel.occupancy) / 100))}
            </div>
            <div class="section-space">
                ${panel("Номерной фонд", table(["Готовы", "Уборка", "Ремонт"], [tableRow(...["READY", "CLEANING", "MAINTENANCE"].map((status) => state.rooms.filter((r) => r.hotel === hotel.id && r.status === status).length))]))}
            </div>
        `,
    };
}

function reportsScreen() {
    return {
        title: can("network") ? "Аналитика сети" : "Отчётность",
        html: `
            <form id="report-form" class="filterbar">
                ${field("Начало периода", "from", "date", "2026-11-01")}${field("Конец периода", "to", "date", "2026-11-11")}
                <button type="submit" class="btn primary">Показать</button>
            </form>
            <div class="section-space">
                ${panel(
                    "Показатели закрытых операционных суток",
                    table(
                        ["Гостиница", "Загрузка", "ADR", "RevPAR", "Выручка"],
                        (state.reportHotels || state.hotels).map((h) =>
                            tableRow(
                                escapeHtml(h.name),
                                h.occupancy + "%",
                                money(h.adr),
                                money((h.adr * h.occupancy) / 100),
                                money(h.revenue),
                            ),
                        ),
                    ),
                    "01.11.2026 – 11.11.2026",
                )}
            </div>
        `,
    };
}

function loyaltyScreen() {
    const items = state.loyalty.filter((item) => item.guest === account.name);
    return {
        title: "Бонусы",
        subtitle: "Баланс и история программы лояльности.",
        html: `
            <div class="grid cols2">
                ${metric("Ваш баланс", items.reduce((sum, item) => sum + item.points, 0) + " баллов")}
            </div>
            <div class="section-space">
                ${panel(
                    "История операций",
                    table(
                        ["Дата", "Основание", "Баллы"],
                        items.map((item) =>
                            tableRow(escapeHtml(item.date), escapeHtml(item.kind), item.points),
                        ),
                    ),
                )}
            </div>
        `,
    };
}

function servicesScreen() {
    const orders = state.serviceOrders.filter((order) =>
        state.bookings.some((b) => b.id === order.booking && b.email === account.email),
    );
    return {
        title: "Дополнительные услуги",
        html: `
            <div class="grid cols3">
                ${state.services
                    .map((s) =>
                        panel(
                            escapeHtml(s.name),
                            `
                                <p>${money(s.price)} · ${escapeHtml(s.unit)}</p>
                                ${button("Заказать", "service", s.id, "primary")}
                            `,
                        ),
                    )
                    .join("")}
            </div>
            <div class="section-space">
                ${panel(
                    "Ваши заказы",
                    table(
                        ["Заказ", "Услуга", "Количество", "Статус"],
                        orders.map((o) =>
                            tableRow(
                                o.id,
                                escapeHtml(state.services.find((s) => s.id === o.service)?.name),
                                o.quantity,
                                badge(o.status),
                            ),
                        ),
                    ),
                )}
            </div>
        `,
    };
}

function profileScreen() {
    return {
        title: "Профиль",
        html: panel(
            "Личные данные",
            `
                <form data-form="profile" class="form-grid">
                    ${field("Как к вам обращаться", "name", "text", account.name)}${field("Электронная почта", "email", "email", account.email)}${field("Телефон", "phone", "tel", account.phone || "")}
                    <div class="full">
                        <button type="submit" class="btn primary">Сохранить</button>
                    </div>
                </form>
            `,
        ),
    };
}

function repairScreen(id) {
    const item = state.maintenance.find((item) => item.id === id);
    if (!item) throw Error("Заявка не найдена");
    return {
        title: "Ремонт " + id,
        subtitle: item.asset + " · " + roomName(item.room),
        actions: link("Все ремонты", "maintenance"),
        html: panel(
            "Неисправность",
            `
                <p>${escapeHtml(item.description)}</p>
                <p>Исполнитель: ${escapeHtml(item.assignee)}</p>
                <p>${badge(item.status)}</p>
                ${
                    item.work
                        ? `
                              <p>Результат: ${escapeHtml(item.work)}</p>
                          `
                        : ""
                }
                <div class="quick-links section-space">
                    ${item.status !== "DONE" ? button("Завершить", "finish-repair", id, "primary") : ""}${button("Заявка в снабжение", "repair-purchase", id)}
                </div>
            `,
        ),
    };
}

function requestScreen(id) {
    const item = state.requests.find((item) => item.id === id);
    if (!item) throw Error("Заявка не найдена");
    const actions =
        item.status === "PENDING"
            ? button("Решение по заявке", "request-decision", id, "primary")
            : item.status === "APPROVED"
              ? button("Заказ поставщику", "new-order", id, "primary")
              : "";
    return {
        title: "Заявка " + id,
        subtitle: item.title,
        actions: link("Все заявки", "requests"),
        html: panel(
            "Потребность",
            `
                <p>${escapeHtml(item.lines)}</p>
                <p>Инициатор: ${escapeHtml(item.by)}</p>
                <p>Сумма: ${money(item.amount)} · ${badge(item.status)}</p>
                ${
                    item.comment
                        ? `
                              <p>${escapeHtml(item.comment)}</p>
                          `
                        : ""
                }
                <div class="section-space">${actions}</div>
            `,
        ),
    };
}

function auditScreen() {
    return {
        title: "Ночной аудит",
        subtitle: "Начисления, неявки, кассовая сверка и результаты проверок.",
        html: panel(
            "Операционные дни",
            table(
                [
                    "Дата",
                    "Гостиница",
                    "Начисления / неявки",
                    "Ожидаемая касса",
                    "Фактическая касса",
                    "Расхождение",
                    "Проверка",
                    "Статус",
                    "",
                ],
                state.audits.map((day) =>
                    tableRow(
                        formatDate(day.date),
                        escapeHtml(hotelName(day.hotel)),
                        `${money((day.result || auditPreview(day)).charges.reduce((sum, charge) => sum + charge.amount, 0))} / ${(day.result || auditPreview(day)).noShows.length}`,
                        money(day.result?.expectedCash ?? expectedCash(day)),
                        money(day.actualCash),
                        day.lastCheck?.discrepancy === null
                            ? "Ошибка суммы"
                            : money(day.lastCheck?.discrepancy || 0),
                        day.lastCheck
                            ? day.lastCheck.errors.length ||
                              day.lastCheck.checks.some((check) => check.severity === "warning")
                                ? badge("WARNING")
                                : badge("SUCCESS")
                            : "Не выполнена",
                        badge(day.status),
                        button(
                            day.status === "OPEN" ? "Проверить" : "Результаты",
                            "close-day",
                            day.id,
                            "sm",
                        ),
                    ),
                ),
            ),
        ),
    };
}
