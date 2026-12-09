"use strict";

const ROLES = {
    guest: {
        title: "Гость",
        person: "Александр Морозов",
        tag: "Гость",
        email: "guest@example.test",
    },
    reception: {
        title: "Администратор стойки",
        person: "Мария Соколова",
        tag: "Администратор стойки",
        email: "reception@example.test",
    },
    manager: {
        title: "Менеджер гостиницы",
        person: "Елена Волкова",
        tag: "Менеджер гостиницы",
        email: "manager@example.test",
    },
    housekeeping: {
        title: "Служба номерного фонда",
        person: "Ольга Климова",
        tag: "Служба номерного фонда",
        email: "cleaning@example.test",
    },
    engineer: {
        title: "Инженерная служба",
        person: "Илья Орлов",
        tag: "Инженерная служба",
        email: "engineer@example.test",
    },
    procurement: {
        title: "Снабженец",
        person: "Денис Романов",
        tag: "Снабженец",
        email: "procurement@example.test",
    },
    accountant: {
        title: "Бухгалтер",
        person: "Анна Сергеева",
        tag: "Бухгалтер",
        email: "accounting@example.test",
    },
    network: {
        title: "Управляющий сетью",
        person: "Виктор Петров",
        tag: "Управляющий сетью",
        email: "network@example.test",
    },
    admin: {
        title: "Администратор системы",
        person: "Павел Фёдоров",
        tag: "Администратор системы",
        email: "admin@example.test",
    },
};

const NAV = {
    guest: [
        ["catalog", "Поиск номера", "search"],
        ["bookings", "Мои бронирования", "calendar-days"],
        ["loyalty", "Бонусы", "gift"],
        ["services", "Услуги", "concierge-bell"],
        ["profile", "Профиль", "user-round"],
    ],
    reception: [
        ["bookings", "Бронирования", "calendar-days"],
        ["groups", "Групповые брони", "users-round"],
        ["folios", "Счета гостей", "receipt"],
        ["rooms", "Номерной фонд", "bed-double"],
    ],
    manager: [
        ["overview", "Показатели", "layout-dashboard"],
        ["rooms", "Номерной фонд", "bed-double"],
        ["tariffs", "Тарифы", "tags"],
        ["reports", "Отчётность", "chart-no-axes-combined"],
    ],
    housekeeping: [
        ["cleaning", "Задания на уборку", "sparkles"],
        ["rooms", "Номерной фонд", "bed-double"],
    ],
    engineer: [
        ["maintenance", "Ремонты", "wrench"],
        ["assets", "Оснащение", "package-check"],
        ["rooms", "Номерной фонд", "bed-double"],
    ],
    procurement: [
        ["requests", "Заявки на закупку", "clipboard-list"],
        ["orders", "Заказы поставщикам", "truck"],
        ["inventory", "Склад", "boxes"],
    ],
    accountant: [
        ["payments", "Платежи", "wallet-cards"],
        ["folios", "Счета гостей", "receipt"],
        ["night-audit", "Ночной аудит", "moon-star"],
    ],
    network: [
        ["hotels", "Гостиницы", "building-2"],
        ["reports", "Отчётность", "chart-no-axes-combined"],
    ],
    admin: [
        ["users", "Пользователи и роли", "users-round"],
        ["integrations", "Интеграции", "plug-zap"],
        ["events", "Журнал действий", "scroll-text"],
    ],
};

function emptyState() {
    return {
        hotels: [],
        rooms: [],
        bookings: [],
        services: [],
        serviceOrders: [],
        cleaning: [],
        maintenance: [],
        assets: [],
        requests: [],
        orders: [],
        stock: [],
        tariffs: [],
        payments: [],
        loyalty: [],
        audits: [],
        users: [],
        integrations: [],
        events: [],
        groups: [],
        damages: [],
        stockMovements: [],
        nightlyCharges: [],
        contracts: [],
    };
}
