"""Правила бронирования, обслуживания, закупок и закрытия суток."""

import hashlib
import json
import re
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation
from typing import Annotated, Literal

from database import ROLE_CODES, hotel_access, operation_actor, passwords
from fastapi import HTTPException
from fastapi.encoders import jsonable_encoder
from psycopg.types.json import Jsonb
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, ValidationError

# Проверки введённых значений

FIELD_LABELS = {
    "name": "имя или название",
    "guest": "гость",
    "contact": "контактное лицо",
    "email": "электронная почта",
    "phone": "телефон",
    "password": "пароль",
    "checkin": "дата заезда",
    "checkout": "дата выезда",
    "from": "дата заезда",
    "to": "дата выезда",
    "rooms": "номера",
    "room": "номер",
    "hotel": "гостиница",
    "people": "количество гостей",
    "guests": "участники",
    "contract": "договор",
    "amount": "сумма",
    "method": "способ расчёта",
    "reason": "основание",
    "verified": "подтверждение проверки",
    "actualCash": "фактическая касса",
    "documentType": "вид документа",
    "documentNumber": "номер документа",
    "booking": "бронирование",
    "description": "описание",
    "quantity": "количество",
    "payer": "плательщик",
    "status": "состояние",
    "assignee": "исполнитель",
    "type": "вид работы",
    "priority": "приоритет",
    "asset": "оборудование",
    "work": "результат работ",
    "item": "складская позиция",
    "unit": "единица измерения",
    "minimum": "минимальный остаток",
    "cost": "учётная цена",
    "title": "назначение",
    "lines": "состав потребности",
    "comment": "комментарий",
    "supplier": "поставщик",
    "delivery": "дата поставки",
    "price": "цена",
    "role": "роль",
    "category": "категория",
    "refundable": "возвратность",
    "prepay": "предоплата",
    "seasonFrom": "начало сезона",
    "seasonTo": "конец сезона",
    "seasonPrice": "сезонная цена",
    "dynamicRule": "правило по загрузке",
}


def fail(message, status=400):
    raise HTTPException(status, message)


def text(data, key, maximum=250, optional=False):
    raw = data.get(key, "")
    if not isinstance(raw, str):
        fail(f"Проверьте поле «{FIELD_LABELS.get(key, 'данные формы')}»")
    value = raw.strip()
    if (not value and not optional) or len(value) > maximum:
        fail(f"Проверьте поле «{FIELD_LABELS.get(key, 'данные формы')}»")
    return value


def number(value, label="сумму", zero=False, places=2):
    try:
        result = Decimal(str(value))
        if (
            not result.is_finite()
            or result < 0
            or (not zero and result == 0)
            or result > Decimal("1000000000")
        ):
            raise ValueError()
        if result != result.quantize(Decimal(10) ** -places):
            raise ValueError()
        return result
    except (ValueError, InvalidOperation):
        fail(f"Проверьте {label}")


def integer(value, label="количество", minimum=1, maximum=100000):
    result = number(value, label, zero=minimum == 0, places=0)
    if not minimum <= result <= maximum:
        fail(f"Проверьте {label}")
    return int(result)


def identifier(value, prefix=None):
    raw = str(value)
    if prefix:
        if not raw.startswith(prefix + "-"):
            fail("Некорректный идентификатор")
        raw = raw[len(prefix) + 1 :]
    if not raw.isdigit() or len(raw) > 15 or int(raw) < 1:
        fail("Некорректный идентификатор")
    return int(raw)


def period(start, end):
    try:
        start, end = date.fromisoformat(start), date.fromisoformat(end)
        if not 1 <= (end - start).days <= 366:
            raise ValueError()
        return start, end
    except (ValueError, TypeError):
        fail("Проверьте период проживания: от 1 до 366 ночей")


def email(value):
    value = str(value).strip().lower()
    if len(value) > 180 or not re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+", value):
        fail("Проверьте электронную почту")
    return value


# Типизированные данные каждой операции. Неизвестные поля и null не принимаются.
Name = Annotated[str, Field(min_length=1, max_length=150)]
LongText = Annotated[str, Field(min_length=1, max_length=4000)]
Money = Annotated[
    Decimal, Field(gt=0, le=1000000000, max_digits=12, decimal_places=2, allow_inf_nan=False)
]
Quantity = Annotated[
    Decimal, Field(gt=0, le=100000, max_digits=9, decimal_places=3, allow_inf_nan=False)
]
RecordId = str | int
Method = Literal["Банковская карта", "Наличные", "Банковский перевод"]


class InputData(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class BookingData(InputData):
    guest: Name = "Гость"
    email: str = ""
    checkin: date
    checkout: date
    people: Annotated[int, Field(ge=1, le=20)]
    room: RecordId | None = None


class ExtensionData(InputData):
    checkout: date


class GroupData(InputData):
    name: Name
    contact: Name
    email: Name
    contract: str = "Без договора"
    hotel: int | None = None
    from_: date = Field(alias="from")
    to: date
    guests: LongText
    rooms: Annotated[list[RecordId], Field(min_length=1, max_length=30)]


class PaymentData(InputData):
    amount: Money
    method: Method


class RefundData(PaymentData):
    reason: Annotated[str, Field(min_length=1, max_length=1000)]


class ArrivalData(InputData):
    documentType: Literal["Паспорт РФ", "Заграничный паспорт"]
    documentNumber: Annotated[str, Field(min_length=1, max_length=40)]
    verified: bool


class CheckoutData(InputData):
    verified: bool


class CloseDayData(CheckoutData):
    actualCash: Annotated[
        Decimal, Field(ge=0, le=1000000000, decimal_places=2, allow_inf_nan=False)
    ]


class ProfileData(InputData):
    name: Annotated[str, Field(min_length=3, max_length=100)]
    email: Name
    phone: Annotated[str, Field(min_length=5, max_length=40)]


class ServiceData(InputData):
    booking: RecordId
    quantity: Annotated[int, Field(ge=1, le=20)]


class DamageData(InputData):
    description: LongText
    amount: Money
    payer: Literal["Гость", "Гостиница"]


class RoomStatusData(InputData):
    status: Literal["READY", "OCCUPIED", "CLEANING", "MAINTENANCE", "OUT_OF_SERVICE"]


class CleaningData(InputData):
    room: RecordId
    assignee: Name
    type: Literal["После выезда", "Текущая", "Плановая"]
    priority: Literal["Обычный", "Высокий"]


class CleaningStatusData(InputData):
    status: Literal["NEW", "IN_PROGRESS", "DONE"]


class RepairData(InputData):
    room: RecordId
    asset: Name
    description: LongText
    priority: Literal["Обычный", "Высокий"]


class RepairDoneData(InputData):
    work: LongText


class StockItemData(InputData):
    hotel: RecordId
    name: Name
    unit: Literal["шт.", "компл.", "л", "кг", "м"]
    minimum: Annotated[Decimal, Field(ge=0, le=100000, decimal_places=3, allow_inf_nan=False)] = (
        Decimal(0)
    )
    cost: Annotated[Decimal, Field(ge=0, le=1000000000, decimal_places=2, allow_inf_nan=False)] = (
        Decimal(0)
    )


class RequestData(InputData):
    item: RecordId
    quantity: Quantity
    amount: Money
    title: Name
    lines: LongText


class DecisionData(InputData):
    status: Literal["APPROVED", "REJECTED"]
    comment: Annotated[str, Field(min_length=1, max_length=1000)]


class OrderData(InputData):
    supplier: Name
    delivery: date
    item: RecordId
    quantity: Quantity
    price: Money


class StaffData(InputData):
    name: Annotated[str, Field(min_length=3, max_length=100)]
    email: Name
    password: Annotated[
        str, StringConstraints(strip_whitespace=False, min_length=8, max_length=128)
    ]
    role: Name
    hotel: Name


class TariffData(InputData):
    name: Name
    category: Name
    price: Money
    refundable: bool
    prepay: Annotated[Decimal, Field(ge=0, le=100, decimal_places=2, allow_inf_nan=False)]
    dynamicRule: str = "Без корректировки"
    seasonFrom: str = ""
    seasonTo: str = ""
    seasonPrice: str = ""


INPUT_MODELS = {
    "new-booking": BookingData,
    "edit-booking": BookingData,
    "extend-stay": ExtensionData,
    "new-group": GroupData,
    "payment": PaymentData,
    "refund": RefundData,
    "check-in": ArrivalData,
    "check-out": CheckoutData,
    "close-day": CloseDayData,
    "profile": ProfileData,
    "service": ServiceData,
    "complete-service": InputData,
    "damage": DamageData,
    "room-status": RoomStatusData,
    "new-cleaning": CleaningData,
    "cleaning-status": CleaningStatusData,
    "new-repair": RepairData,
    "finish-repair": RepairDoneData,
    "new-request": RequestData,
    "new-stock-item": StockItemData,
    "repair-purchase": RequestData,
    "request-decision": DecisionData,
    "new-order": OrderData,
    "new-user": StaffData,
    "tariff": TariffData,
    "cancel-booking": InputData,
    "toggle-user": InputData,
}


def validate_command(action, data):
    if action == "receive-order":
        if not data or any(k != "comment" and not re.fullmatch(r"received_\d+", k) for k in data):
            fail("Проверьте поля приёмки")
        result = {k: number(v, "количество", True, 3) for k, v in data.items() if k != "comment"}
        result["comment"] = text(data, "comment", 1000, True)
        return result
    model = INPUT_MODELS.get(action)
    if model is None:
        fail("Операция не найдена", 404)
    try:
        result = model.model_validate(data).model_dump(by_alias=True, exclude_none=True)
    except ValidationError as error:
        fields = ", ".join(
            FIELD_LABELS.get(str(e["loc"][0]), "данные формы")
            for e in error.errors(include_input=False)
        )
        fail("Проверьте обязательные поля и типы данных: " + fields)
    for key in ["checkin", "checkout", "from", "to", "delivery"]:
        if isinstance(result.get(key), date):
            result[key] = result[key].isoformat()
    return result


def execute_command(repo, user, action, value, data, request_id):
    if action not in ROLES:
        fail("Операция не найдена", 404)
    user = operation_actor(user, *ROLES[action])
    data = validate_command(action, data)
    canonical = json.dumps(
        {"action": action, "id": value, "data": jsonable_encoder(data)},
        sort_keys=True,
        ensure_ascii=False,
    )
    digest = hashlib.sha256(canonical.encode()).hexdigest()
    cache_key = f"command:{user['user_id']}:{request_id}"
    repo.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", (cache_key,))
    previous = repo.one(
        """SELECT details FROM audit_events WHERE entity_type='ui_command'
        AND actor_user_id=%s AND details->>'request_id'=%s ORDER BY event_id DESC LIMIT 1""",
        (user["user_id"], str(request_id)),
    )
    authorization = {"role": user["role"], "hotels": user["hotels"]}
    if previous:
        if previous["details"].get("authorization", authorization) != authorization:
            fail("Права на ранее выполненную операцию изменились", 403)
        if previous["details"]["hash"] != digest:
            fail("Этот идентификатор уже использован для другой операции", 409)
        return previous["details"]["result"]
    result = dispatch(repo, user, action, value, data, request_id)
    # Ошибочная проверка аудита сохраняется, но не закрепляет request_id успешной команды.
    if not result.get("_error"):
        repo.execute(
            """INSERT INTO audit_events(actor_user_id,entity_type,action,details)
            VALUES(%s,'ui_command','COMMAND',%s)""",
            (
                user["user_id"],
                Jsonb({"request_id": str(request_id), "hash": digest, "result": result,
                       "authorization": authorization}),
            ),
        )
    return result


# Бронирования, группы, проживание и оплата


def booking(repo, user, value, lock=False):
    rrid = identifier(value, "BR")
    query = """SELECT rr.*,r.hotel_id,r.category_id,r.operational_status,b.guest_id,b.contract_id,
        b.booking_type,f.folio_id,f.status folio_status,u.full_name,u.email,
        COALESCE((b.notes->'terms'->rr.reservation_room_id::text->>'refundable')::boolean,t.refundable) refundable
        FROM reservation_rooms rr JOIN reservations b USING(reservation_id)
        JOIN rooms r USING(room_id) JOIN users u ON u.user_id=b.guest_id
        JOIN folios f USING(reservation_room_id) JOIN tariffs t USING(tariff_id) WHERE rr.reservation_room_id=%s"""
    row = repo.one(query, (rrid,))
    if not row:
        fail("Бронирование не найдено", 404)
    if user["role"] == "guest" and row["guest_id"] != user["user_id"]:
        fail("Бронирование не найдено", 404)
    hotel_access(user, row["hotel_id"])
    if lock:
        repo.lock_hotel(row["hotel_id"])
        row = repo.one(query + " FOR UPDATE OF rr,f", (rrid,))
    return row


def calendar_date(repo, hotel):
    """Дата гостиницы не зависит от очереди незакрытых аудитов."""
    today = repo.scalar(
        "SELECT (statement_timestamp() AT TIME ZONE timezone)::date FROM hotels WHERE hotel_id=%s",
        (hotel,),
    )
    if today is None:
        fail("Гостиница не найдена", 404)
    return today


def room_and_tariff(repo, user, room_id, start, end, people):
    row = repo.one(
        """SELECT r.*,c.capacity,t.tariff_id,t.base_price,t.sales_rules,t.refundable,t.prepay_percent FROM rooms r
        JOIN room_categories c USING(category_id)
        JOIN LATERAL(SELECT * FROM tariffs WHERE category_id=r.category_id AND hotel_id=r.hotel_id AND active ORDER BY tariff_id LIMIT 1)t ON true
        WHERE r.room_id=%s FOR UPDATE OF r""",
        (room_id,),
    )
    if not row:
        fail("Номер или действующий тариф не найден", 404)
    hotel_access(user, row["hotel_id"])
    if row["operational_status"] in ["MAINTENANCE", "OUT_OF_SERVICE"]:
        fail("Номер выведен из продажи", 409)
    if people > row["capacity"]:
        fail("Количество гостей превышает вместимость номера")
    row["prices"], row["total"] = price_nights(start, end, row)
    return row


def price_nights(start, end, tariff, versions=()):
    prices, total = [], Decimal(0)
    for index in range((end - start).days):
        day = start + timedelta(days=index)
        label = day.isoformat()
        version = next((v for v in versions if v["valid_from"] <= day < v["valid_to"]), None)
        price = version["nightly_price"] if version else tariff["base_price"]
        rules = (version["pricing_policy"] if version else None) or tariff["sales_rules"]
        if rules.get("seasonFrom") and rules["seasonFrom"] <= label <= rules.get("seasonTo", ""):
            price = number(rules["seasonPrice"], "сезонную цену")
        total += price
        prices.append({"date": label, "price": float(price)})
    return prices, total


def guest_user(repo, user, data):
    if user["role"] == "guest":
        return user["user_id"]
    address = email(data.get("email"))
    existing = repo.one("SELECT user_id FROM users WHERE lower(email)=%s", (address,))
    if existing:
        if not repo.scalar(
            "SELECT 1 FROM users u JOIN role_assignments a USING(user_id) WHERE u.user_id=%s AND u.active AND a.role_code='GUEST' AND a.revoked_at IS NULL",
            (existing["user_id"],),
        ):
            fail("Эта почта не принадлежит действующей учётной записи гостя")
        return existing["user_id"]
    uid = repo.scalar(
        "INSERT INTO users(full_name,email) VALUES(%s,%s) RETURNING user_id",
        (text(data, "guest", 100), address),
    )
    repo.execute("INSERT INTO role_assignments(user_id,role_code) VALUES(%s,'GUEST')", (uid,))
    return uid


def insert_room(repo, reservation, room, start, end, people, members):
    rrid = repo.scalar(
        """INSERT INTO reservation_rooms(reservation_id,room_id,tariff_id,date_from,date_to,guests_count,price_total,nightly_prices,status)
        VALUES(%s,%s,%s,%s,%s,%s,%s,%s,'CONFIRMED') RETURNING reservation_room_id""",
        (
            reservation,
            room["room_id"],
            room["tariff_id"],
            start,
            end,
            people,
            room["total"],
            Jsonb(room["prices"]),
        ),
    )
    for member in members:
        repo.execute(
            "INSERT INTO reservation_guests(reservation_room_id,full_name) VALUES(%s,%s)",
            (rrid, member),
        )
    save_terms(repo, reservation, rrid, room)
    return rrid


def save_terms(repo, reservation, rrid, room):
    terms = {"refundable": room["refundable"], "prepay_percent": float(room["prepay_percent"])}
    repo.execute(
        """UPDATE reservations SET notes=notes||jsonb_build_object('terms',
        COALESCE(notes->'terms','{}'::jsonb)||jsonb_build_object(%s::text,%s::jsonb)) WHERE reservation_id=%s""",
        (str(rrid), Jsonb(terms), reservation),
    )


def create_booking(repo, user, data, room_value, request_id):
    start, end = period(data.get("checkin"), data.get("checkout"))
    room_id, people = identifier(room_value), integer(data.get("people"), maximum=20)
    hotel = repo.scalar("SELECT hotel_id FROM rooms WHERE room_id=%s", (room_id,))
    if not hotel:
        fail("Номер не найден", 404)
    repo.lock_hotel(hotel)
    if start < calendar_date(repo, hotel):
        fail("Нельзя создать бронирование на прошедшие календарные даты")
    reference = f"LR7:{user['user_id']}:{request_id}"
    existing = repo.scalar(
        "SELECT rr.reservation_room_id FROM reservations b JOIN reservation_rooms rr USING(reservation_id) WHERE external_reference=%s",
        (reference,),
    )
    if existing:
        return {"target": f"booking/BR-{existing}"}
    room = room_and_tariff(repo, user, room_id, start, end, people)
    owner = guest_user(repo, user, data)
    reservation = repo.scalar(
        "INSERT INTO reservations(guest_id,status,external_reference) VALUES(%s,'CONFIRMED',%s) RETURNING reservation_id",
        (owner, reference),
    )
    rrid = insert_room(
        repo,
        reservation,
        room,
        start,
        end,
        people,
        [user["full_name"] if user["role"] == "guest" else text(data, "guest", 100)],
    )
    return {"target": f"booking/BR-{rrid}", "message": "Бронирование сохранено в базе"}


def edit_booking(repo, user, value, data):
    row = booking(repo, user, value, True)
    if row["status"] != "CONFIRMED":
        fail("Изменение доступно до заезда", 409)
    start, end = period(data.get("checkin"), data.get("checkout"))
    if start < calendar_date(repo, row["hotel_id"]):
        fail("Новая дата заезда уже прошла")
    people = integer(data.get("people"), maximum=20)
    if row["booking_type"] != "INDIVIDUAL" and people != row["guests_count"]:
        fail("Число участников должно соответствовать списку группы")
    room = room_and_tariff(repo, user, identifier(data.get("room")), start, end, people)
    if room["hotel_id"] != row["hotel_id"]:
        fail("Выберите номер той же гостиницы")
    repo.execute(
        """UPDATE reservation_rooms SET room_id=%s,tariff_id=%s,date_from=%s,date_to=%s,guests_count=%s,price_total=%s,nightly_prices=%s
        WHERE reservation_room_id=%s""",
        (
            room["room_id"],
            room["tariff_id"],
            start,
            end,
            people,
            room["total"],
            Jsonb(room["prices"]),
            row["reservation_room_id"],
        ),
    )
    return {"target": "booking/" + value, "message": "Изменения сохранены"}


def extend_stay(repo, user, value, data):
    row = booking(repo, user, value, True)
    rrid = row["reservation_room_id"]
    stay_id = repo.scalar(
        "SELECT stay_id FROM stays WHERE reservation_room_id=%s AND status='ACTIVE' FOR UPDATE",
        (rrid,),
    )
    if row["status"] != "OCCUPIED" or not stay_id or row["folio_status"] != "OPEN":
        fail("Продлить можно только активное проживание с открытым счётом", 409)

    old_end = row["date_to"]
    new_end = date.fromisoformat(data["checkout"])
    if new_end <= old_end or new_end <= calendar_date(repo, row["hotel_id"]):
        fail("Новая дата выезда должна быть позже текущей даты выезда и сегодняшней даты")
    period(row["date_from"].isoformat(), data["checkout"])
    if repo.scalar(
        """SELECT 1 FROM operational_days
        WHERE hotel_id=%s AND status='CLOSED' AND business_date >= %s AND business_date < %s""",
        (row["hotel_id"], old_end, new_end),
    ):
        fail("Дополнительный период затрагивает уже закрытые операционные сутки", 409)

    status = repo.scalar(
        "SELECT operational_status FROM rooms WHERE room_id=%s FOR UPDATE", (row["room_id"],)
    )
    if status in ("MAINTENANCE", "OUT_OF_SERVICE"):
        fail("Номер выведен из эксплуатации. Продление недоступно", 409)

    tariff = repo.one("SELECT base_price,sales_rules FROM tariffs WHERE tariff_id=%s", (row["tariff_id"],))
    versions = repo.all(
        """SELECT valid_from,valid_to,nightly_price,pricing_policy FROM tariff_versions
        WHERE tariff_id=%s AND superseded_at IS NULL AND valid_to>%s AND valid_from<%s""",
        (row["tariff_id"], old_end, new_end),
    )
    prices, extra = price_nights(old_end, new_end, tariff, versions)
    # GiST EXCLUDE проверяет пересечение при записи, в том числе с параллельной бронью.
    repo.execute(
        """UPDATE reservation_rooms SET date_to=%s,price_total=price_total+%s,
        nightly_prices=nightly_prices||%s WHERE reservation_room_id=%s""",
        (new_end, extra, Jsonb(prices), rrid),
    )
    repo.execute(
        """INSERT INTO audit_events(hotel_id,actor_user_id,entity_type,entity_id,action,details)
        VALUES(%s,%s,'reservation_rooms',%s,'EXTEND_STAY',%s)""",
        (row["hotel_id"], user["user_id"], rrid,
         Jsonb({"stay_id": stay_id, "old_checkout": old_end.isoformat(),
                "new_checkout": new_end.isoformat(), "additional_amount": str(extra)})),
    )
    return {"target": f"booking/BR-{rrid}", "message": f"Проживание продлено до {new_end:%d.%m.%Y}"}


def create_group(repo, user, data, request_id):
    start, end = period(data.get("from"), data.get("to"))
    room_ids = [identifier(value) for value in data.get("rooms", [])]
    if not room_ids or len(set(room_ids)) != len(room_ids) or len(room_ids) > 30:
        fail("Выберите номера без повторений")
    hotel_ids = repo.all(
        "SELECT room_id,hotel_id FROM rooms WHERE room_id=ANY(%s) ORDER BY room_id", (room_ids,)
    )
    if len(hotel_ids) != len(room_ids) or len({r["hotel_id"] for r in hotel_ids}) != 1:
        fail("Выберите номера одной гостиницы")
    hotel = hotel_ids[0]["hotel_id"]
    if data.get("hotel") is not None and data["hotel"] != hotel:
        fail("Выбранные номера относятся к другой гостинице")
    hotel_access(user, hotel)
    repo.lock_hotel(hotel)
    if start < calendar_date(repo, hotel):
        fail("Дата заезда уже прошла")
    reference = f"LR7:{user['user_id']}:{request_id}"
    existing = repo.scalar(
        "SELECT reservation_id FROM reservations WHERE external_reference=%s", (reference,)
    )
    if existing:
        return {"target": f"group/GR-{existing}"}
    members = [name.strip() for name in text(data, "guests", 4000).splitlines() if name.strip()]
    rooms = [room_and_tariff(repo, user, rid, start, end, 1) for rid in sorted(room_ids)]
    if not len(rooms) <= len(members) <= sum(r["capacity"] for r in rooms):
        fail("Проверьте число участников и вместимость номеров")
    owner = guest_user(repo, user, {"email": data.get("email"), "guest": data.get("contact")})
    contract_value = str(data.get("contract", "Без договора"))
    contract = identifier(contract_value, "CT") if contract_value.startswith("CT-") else None
    reservation = repo.scalar(
        """INSERT INTO reservations(guest_id,contract_id,booking_type,status,group_reference,external_reference,notes)
        VALUES(%s,%s,%s,'CONFIRMED',%s,%s,%s) RETURNING reservation_id""",
        (
            owner,
            contract,
            "CORPORATE" if contract else "GROUP",
            str(request_id),
            reference,
            Jsonb({"name": text(data, "name", 150), "contact": text(data, "contact", 100)}),
        ),
    )
    cursor = 0
    for index, room in enumerate(rooms):
        count = min(room["capacity"], len(members) - cursor - (len(rooms) - index - 1))
        insert_room(repo, reservation, room, start, end, count, members[cursor : cursor + count])
        cursor += count
    return {
        "target": f"group/GR-{reservation}",
        "message": "Группа и все брони сохранены одной транзакцией",
    }


def due_amount(repo, row):
    other = repo.scalar(
        "SELECT COALESCE(sum(signed_amount),0) FROM folio_entries WHERE folio_id=%s AND operation_kind<>'LODGING'",
        (row["folio_id"],),
    )
    return (Decimal(0) if row["status"] in ["NO_SHOW", "CANCELLED"] else row["price_total"]) + other


def post_all_lodging(repo, row, actor):
    for price in row["nightly_prices"]:
        if not repo.scalar(
            "SELECT 1 FROM folio_entries WHERE folio_id=%s AND operation_kind='LODGING' AND service_date=%s",
            (row["folio_id"], price["date"]),
        ):
            amount = Decimal(str(price["price"]))
            if amount > 0:
                repo.execute(
                    "INSERT INTO folio_entries(folio_id,operation_kind,signed_amount,service_date,posted_by,reason) VALUES(%s,'LODGING',%s,%s,%s,'Проживание по договорному периоду')",
                    (row["folio_id"], amount, price["date"], actor),
                )


def stay_action(repo, user, value, data, arrival):
    row = booking(repo, user, value, True)
    today = calendar_date(repo, row["hotel_id"])
    if arrival:
        if today < row["date_from"]:
            fail(
                f"Заезд доступен с {row['date_from']:%d.%m.%Y}. Сегодня в гостинице {today:%d.%m.%Y}"
            )
        if today >= row["date_to"]:
            fail("Срок бронирования истёк. Измените даты до оформления заезда")
        if not data.get("verified"):
            fail("Подтвердите проверку документа")
        repo.execute(
            "UPDATE reservation_guests SET document_kind=%s,document_number=%s WHERE reservation_room_id=%s",
            (
                text(data, "documentType", 80),
                text(data, "documentNumber", 40),
                row["reservation_room_id"],
            ),
        )
        repo.execute(
            "INSERT INTO stays(reservation_room_id,assigned_by,checkin_details) VALUES(%s,%s,%s)",
            (
                row["reservation_room_id"],
                user["user_id"],
                Jsonb(
                    {
                        "verified": True,
                        "calendar_date": today.isoformat(),
                    }
                ),
            ),
        )
    else:
        if row["status"] != "OCCUPIED":
            fail("Гость не проживает", 409)
        if not data.get("verified"):
            fail("Подтвердите возврат ключей и проверку номера")
        if abs(due_amount(repo, row)) > Decimal("0.005"):
            fail("Перед выездом полностью закройте расчёты по счёту", 409)
        post_all_lodging(repo, row, user["user_id"])
        repo.execute(
            "UPDATE folios SET status='CLOSED',closed_at=now() WHERE folio_id=%s",
            (row["folio_id"],),
        )
        repo.execute(
            "UPDATE stays SET status='CLOSED',checked_out_at=now(),checkout_details=%s WHERE reservation_room_id=%s AND status='ACTIVE'",
            (
                Jsonb(
                    {
                        "verified": True,
                        "calendar_date": today.isoformat(),
                    }
                ),
                row["reservation_room_id"],
            ),
        )
    return {
        "target": "booking/" + value,
        "message": "Заезд оформлен" if arrival else "Выезд завершён, задание уборки создано базой",
    }


def payment(repo, user, value, data, request_id):
    row = booking(repo, user, value, True)
    existing = repo.scalar(
        "SELECT payment_id FROM payment_transactions WHERE provider='MANUAL' AND provider_transaction_id=%s",
        (str(request_id),),
    )
    if existing:
        previous = repo.one(
            "SELECT p.*,e.posted_by FROM payment_transactions p JOIN folio_entries e ON e.entry_id=p.folio_entry_id WHERE p.payment_id=%s",
            (existing,),
        )
        if (
            previous["folio_id"] != row["folio_id"]
            or previous["posted_by"] != user["user_id"]
            or previous["amount"] != number(data.get("amount"))
            or previous["payment_kind"] != "SALE"
        ):
            fail("Идентификатор оплаты уже использован", 409)
        return {"message": "Оплата уже зарегистрирована"}
    if row["folio_status"] != "OPEN" or row["status"] in ["CANCELLED", "NO_SHOW"]:
        fail("Счёт недоступен для оплаты", 409)
    amount = number(data.get("amount"))
    if amount > due_amount(repo, row):
        fail("Сумма превышает остаток по счёту")
    methods = {
        "Банковская карта": "CARD",
        "Наличные": "CASH",
        "Банковский перевод": "BANK_TRANSFER",
    }
    if data.get("method") not in methods:
        fail("Выберите способ оплаты")
    entry = repo.scalar(
        "INSERT INTO folio_entries(folio_id,operation_kind,signed_amount,service_date,posted_by,reason) VALUES(%s,'PAYMENT',%s,%s,%s,%s) RETURNING entry_id",
        (
            row["folio_id"],
            -amount,
            calendar_date(repo, row["hotel_id"]),
            user["user_id"],
            data["method"],
        ),
    )
    pid = repo.scalar(
        "INSERT INTO payment_transactions(folio_id,folio_entry_id,payment_kind,provider,provider_transaction_id,payment_method,amount,status) VALUES(%s,%s,'SALE','MANUAL',%s,%s,%s,'SUCCEEDED') RETURNING payment_id",
        (row["folio_id"], entry, str(request_id), methods[data["method"]], amount),
    )
    repo.execute("INSERT INTO fiscal_receipts(payment_id,receipt_kind) VALUES(%s,'SALE')", (pid,))
    return {"message": "Оплата зарегистрирована в базе"}


# Закупки и приёмка


def refund(repo, user, value, data, request_id):
    row = booking(repo, user, value, True)
    if row["folio_status"] != "OPEN":
        fail("Возврат разрешён по открытому счёту", 409)
    paid = -repo.scalar(
        "SELECT COALESCE(sum(signed_amount),0) FROM folio_entries WHERE folio_id=%s AND operation_kind IN ('PAYMENT','REFUND')",
        (row["folio_id"],),
    )
    extras = repo.scalar(
        "SELECT COALESCE(sum(signed_amount),0) FROM folio_entries WHERE folio_id=%s AND operation_kind NOT IN ('LODGING','PAYMENT','REFUND')",
        (row["folio_id"],),
    )
    limit = (
        min(paid, max(Decimal(0), paid - extras))
        if row["status"] == "CONFIRMED" and row["refundable"]
        else max(Decimal(0), -due_amount(repo, row))
    )
    amount = number(data.get("amount"))
    if amount > limit:
        fail("Возврат превышает доступную сумму", 409)
    methods = {
        "Банковская карта": "CARD",
        "Наличные": "CASH",
        "Банковский перевод": "BANK_TRANSFER",
    }
    method = methods[data["method"]]
    method_balance = repo.scalar(
        """SELECT COALESCE(sum(CASE WHEN payment_kind='REFUND' THEN -amount ELSE amount END),0)
        FROM payment_transactions WHERE folio_id=%s AND status='SUCCEEDED' AND payment_kind IN ('SALE','CAPTURE','REFUND') AND payment_method=%s""",
        (row["folio_id"], method),
    )
    if amount > method_balance:
        fail("Выберите способ, которым была внесена возвращаемая сумма", 409)
    entry = repo.scalar(
        """INSERT INTO folio_entries(folio_id,operation_kind,signed_amount,service_date,posted_by,reason)
        VALUES(%s,'REFUND',%s,%s,%s,%s) RETURNING entry_id""",
        (
            row["folio_id"],
            amount,
            calendar_date(repo, row["hotel_id"]),
            user["user_id"],
            text(data, "reason", 1000),
        ),
    )
    payment_id = repo.scalar(
        """INSERT INTO payment_transactions(folio_id,folio_entry_id,payment_kind,provider,provider_transaction_id,payment_method,amount,status)
        VALUES(%s,%s,'REFUND','MANUAL',%s,%s,%s,'SUCCEEDED') RETURNING payment_id""",
        (row["folio_id"], entry, str(request_id), method, amount),
    )
    repo.execute(
        "INSERT INTO fiscal_receipts(payment_id,receipt_kind) VALUES(%s,'REFUND')", (payment_id,)
    )
    return {"message": "Возврат зарегистрирован, остаток счёта пересчитан"}


def item_quantity(item, value, zero=False):
    quantity = number(value, "количество", zero=zero, places=3)
    if item["unit"] in ["шт.", "компл."] and quantity != quantity.to_integral_value():
        fail("Количество штучного товара должно быть целым")
    return quantity


def create_order(repo, user, value, data):
    request_id = identifier(value, "PR")
    request = repo.one("SELECT * FROM purchase_requests WHERE request_id=%s", (request_id,))
    if not request:
        fail("Заявка не найдена", 404)
    hotel_access(user, request["hotel_id"])
    repo.lock_hotel(request["hotel_id"])
    request = repo.one(
        "SELECT * FROM purchase_requests WHERE request_id=%s FOR UPDATE", (request_id,)
    )
    if request["status"] != "APPROVED":
        fail("Заявка не согласована", 409)
    if repo.scalar(
        "SELECT 1 FROM purchase_orders WHERE request_id=%s AND status<>'CANCELLED'", (request_id,)
    ):
        fail("По заявке уже есть заказ", 409)
    item = repo.one(
        "SELECT * FROM stock_items WHERE item_id=%s AND NOT archived",
        (identifier(data.get("item"), "ST"),),
    )
    if not item or item["hotel_id"] != request["hotel_id"]:
        fail("Выберите позицию склада этой гостиницы")
    quantity = item_quantity(item, data.get("quantity"))
    price = number(data.get("price"), "цену")
    requested = sum(
        Decimal(str(line["quantity"]))
        for line in request["lines"]
        if line["item_id"] == item["item_id"]
    )
    if not requested or quantity > requested:
        fail("Позиция и количество должны соответствовать согласованной заявке")
    total = quantity * price
    if total > request["estimated_total"]:
        fail("Заказ превышает согласованную сумму")
    supplier = text(data, "supplier", 150)
    sid = repo.scalar(
        "SELECT supplier_id FROM suppliers WHERE name=%s AND active ORDER BY supplier_id LIMIT 1",
        (supplier,),
    )
    if not sid:
        sid = repo.scalar(
            "INSERT INTO suppliers(name) VALUES(%s) RETURNING supplier_id", (supplier,)
        )
    try:
        delivery = date.fromisoformat(data.get("delivery", ""))
    except ValueError:
        fail("Проверьте дату поставки")
    oid = repo.scalar(
        """INSERT INTO purchase_orders(request_id,supplier_id,ordered_by,status,order_lines,total_amount,ordered_at,claims)
        VALUES(%s,%s,%s,'ORDERED',%s,%s,now(),%s) RETURNING order_id""",
        (
            request_id,
            sid,
            user["user_id"],
            Jsonb(
                [
                    {
                        "item_id": item["item_id"],
                        "quantity": float(quantity),
                        "unit_price": float(price),
                    }
                ]
            ),
            total,
            Jsonb([{"planned_delivery": delivery.isoformat()}]),
        ),
    )
    return {"target": "orders", "message": f"Заказ PO-{oid} сохранён"}


def receive(repo, user, value, data, request_id):
    oid = identifier(value, "PO")
    order = repo.one(
        "SELECT o.*,r.hotel_id FROM purchase_orders o JOIN purchase_requests r USING(request_id) WHERE order_id=%s",
        (oid,),
    )
    if not order:
        fail("Заказ не найден", 404)
    hotel_access(user, order["hotel_id"])
    repo.lock_hotel(order["hotel_id"])
    order = repo.one("SELECT * FROM purchase_orders WHERE order_id=%s FOR UPDATE", (oid,))
    allowed_fields = {"comment"} | {f"received_{i}" for i in range(len(order["order_lines"]))}
    if set(data) - allowed_fields:
        fail("В приёмке есть неизвестная позиция")
    if any(delivery.get("request_id") == str(request_id) for delivery in order["deliveries"]):
        return {"message": "Поставка уже принята"}
    if order["status"] not in ["ORDERED", "PARTIAL"]:
        fail("Заказ уже получен или недоступен для приёмки", 409)
    prepared = []
    for index, line in enumerate(order["order_lines"]):
        item = repo.one("SELECT * FROM stock_items WHERE item_id=%s FOR UPDATE", (line["item_id"],))
        if not item:
            fail("Позиция склада не найдена")
        already = sum(
            Decimal(str(delivery_line["quantity"]))
            for delivery in order["deliveries"]
            for delivery_line in delivery.get("lines", [])
            if delivery_line["line_index"] == index
        )
        quantity = item_quantity(item, data.get(f"received_{index}"), True)
        if quantity + already > Decimal(str(line["quantity"])):
            fail("Принято больше непоставленного количества")
        prepared.append((index, line, item, quantity, already))
    if not any(row[3] > 0 for row in prepared):
        fail("Укажите количество хотя бы одной позиции")
    delivery = {
        "request_id": str(request_id),
        "date": date.today().isoformat(),
        "comment": text(data, "comment", 1000, True),
        "lines": [],
    }
    for index, line, item, quantity, already in prepared:
        if not quantity:
            continue
        repo.execute(
            """INSERT INTO stock_movements(item_id,movement_kind,signed_qty,unit_cost,purchase_order_id,performed_by,external_key)
            VALUES(%s,'RECEIPT',%s,%s,%s,%s,%s)""",
            (
                item["item_id"],
                quantity,
                line["unit_price"],
                oid,
                user["user_id"],
                f"{request_id}:{index}",
            ),
        )
        delivery["lines"].append(
            {"line_index": index, "item_id": item["item_id"], "quantity": float(quantity)}
        )
    status = (
        "RECEIVED"
        if all(row[3] + row[4] == Decimal(str(row[1]["quantity"])) for row in prepared)
        else "PARTIAL"
    )
    repo.execute(
        "UPDATE purchase_orders SET status=%s,deliveries=%s WHERE order_id=%s",
        (status, Jsonb(order["deliveries"] + [delivery]), oid),
    )
    return {
        "message": "Поставка принята полностью"
        if status == "RECEIVED"
        else "Частичная поставка принята, остаток сохранён"
    }


# Проверка и закрытие операционных суток


def get_day(repo, user, value, lock=False):
    day = repo.one("SELECT * FROM operational_days WHERE day_id=%s", (identifier(value, "NA"),))
    if not day:
        fail("Операционный день не найден", 404)
    hotel_access(user, day["hotel_id"])
    if lock:
        repo.lock_hotel(day["hotel_id"])
        day = repo.one(
            "SELECT * FROM operational_days WHERE day_id=%s FOR UPDATE", (day["day_id"],)
        )
    return day


def preview(repo, user, day, actual=None):
    hotel_access(user, day["hotel_id"])
    if day["status"] == "CLOSED" and day["report_snapshot"].get("audit_result"):
        return day["report_snapshot"]["audit_result"]
    h, d = day["hotel_id"], day["business_date"]
    opening = Decimal(str(day["cash_reconciliation"].get("opening_cash", 0)))
    cash = repo.scalar(
        """SELECT COALESCE(sum(CASE WHEN p.payment_kind='REFUND' THEN -p.amount ELSE p.amount END),0) FROM payment_transactions p JOIN folios f USING(folio_id)
        JOIN reservation_rooms rr USING(reservation_room_id) JOIN rooms r USING(room_id)
        JOIN folio_entries e ON e.entry_id=p.folio_entry_id
        WHERE r.hotel_id=%s AND p.payment_method='CASH' AND p.status='SUCCEEDED' AND e.service_date=%s""",
        (h, d),
    )
    expected = opening + cash
    try:
        actual_amount = number(
            actual if actual is not None else day["cash_reconciliation"].get("actual", expected),
            "фактическую кассу",
            True,
        )
    except HTTPException:
        actual_amount = None
    checks = []
    today = calendar_date(repo, h)

    def check(label, valid, message):
        checks.append(
            {
                "label": label,
                "valid": bool(valid),
                "message": "Проверка пройдена" if valid else message,
            }
        )

    overdue = repo.scalar(
        "SELECT count(*) FROM stays s JOIN reservation_rooms rr USING(reservation_room_id) JOIN rooms r USING(room_id) WHERE r.hotel_id=%s AND s.status='ACTIVE' AND rr.date_to<=%s",
        (h, d),
    )
    check("Дата аудита", d <= today, "Нельзя закрыть будущий календарный день")
    if overdue and d < today:
        checks.append(
            {
                "label": "Просроченные выезды",
                "valid": True,
                "severity": "warning",
                "message": f"Незавершённых выездов: {overdue}. Оформите выезд отдельно. Закрытие прошлого дня его не выполняет и не продлевает проживание",
            }
        )
    else:
        check(
            "Просроченные выезды",
            not overdue,
            "Есть проживающие с наступившей датой выезда. Оформите выезд перед закрытием текущего дня",
        )
    previous = repo.scalar(
        "SELECT count(*) FROM operational_days WHERE hotel_id=%s AND business_date<%s AND status<>'CLOSED'",
        (h, d),
    )
    check("Предыдущие сутки", not previous, "Сначала закройте предыдущий операционный день")
    blocked = repo.scalar(
        "SELECT count(*) FROM stays s JOIN reservation_rooms rr USING(reservation_room_id) JOIN rooms r USING(room_id) WHERE r.hotel_id=%s AND s.status='ACTIVE' AND r.operational_status<>'READY'",
        (h,),
    )
    check(
        "Состояния проживающих номеров",
        not blocked,
        "Номер с проживающим гостем недоступен для эксплуатации",
    )
    duplicate = repo.scalar(
        """SELECT count(*) FROM (SELECT e.folio_id,e.service_date FROM folio_entries e JOIN folios f USING(folio_id)
        JOIN reservation_rooms rr USING(reservation_room_id) JOIN rooms r USING(room_id)
        WHERE r.hotel_id=%s AND e.operation_kind='LODGING' GROUP BY e.folio_id,e.service_date HAVING count(*)>1)x""",
        (h,),
    )
    check("Уникальность начислений", not duplicate, "Есть повторные начисления за одни сутки")
    negative = repo.scalar(
        "SELECT count(*) FROM v_stock_balances WHERE hotel_id=%s AND quantity<0", (h,)
    )
    check("Складские остатки", not negative, "Обнаружен отрицательный складской остаток")
    discrepancy = None if actual_amount is None else actual_amount - expected
    check(
        "Кассовая сверка",
        discrepancy == 0,
        "Укажите корректную кассу"
        if discrepancy is None
        else f"Кассовое расхождение {discrepancy:,.2f} ₽",
    )
    rows = repo.all(
        """SELECT rr.*,f.folio_id,t.base_price FROM stays s JOIN reservation_rooms rr USING(reservation_room_id)
        JOIN rooms r USING(room_id) JOIN hotels h ON h.hotel_id=r.hotel_id
        JOIN folios f USING(reservation_room_id) JOIN tariffs t USING(tariff_id)
        WHERE r.hotel_id=%s AND rr.date_from<=%s AND rr.date_to>%s
        AND COALESCE((s.checkin_details->>'calendar_date')::date,(s.checkin_details->>'business_date')::date,
            (s.checked_in_at AT TIME ZONE h.timezone)::date)<=%s
        AND (s.checked_out_at IS NULL OR COALESCE((s.checkout_details->>'calendar_date')::date,
            (s.checkout_details->>'business_date')::date,(s.checked_out_at AT TIME ZONE h.timezone)::date)>%s)""",
        (h, d, d, d, d),
    )
    charges = []
    for row in rows:
        price = next(
            (p["price"] for p in row["nightly_prices"] if p["date"] == d.isoformat()),
            row["base_price"],
        )
        if price == 0:
            continue
        posted = bool(
            repo.scalar(
                "SELECT 1 FROM folio_entries WHERE folio_id=%s AND operation_kind='LODGING' AND service_date=%s",
                (row["folio_id"], d),
            )
        )
        charges.append(
            {
                "booking": f"BR-{row['reservation_room_id']}",
                "amount": price,
                "alreadyPosted": posted,
            }
        )
    no_shows = repo.all(
        """SELECT rr.reservation_room_id,rr.price_total,t.no_show_percent,u.full_name,
        COALESCE(-sum(e.signed_amount) FILTER(WHERE e.operation_kind IN ('PAYMENT','REFUND')),0) paid
        FROM reservation_rooms rr JOIN reservations b USING(reservation_id) JOIN users u ON u.user_id=b.guest_id
        JOIN rooms r USING(room_id) JOIN tariffs t USING(tariff_id) JOIN folios f USING(reservation_room_id)
        LEFT JOIN folio_entries e USING(folio_id)
        WHERE r.hotel_id=%s AND rr.status='CONFIRMED' AND rr.date_from<=%s
          AND NOT EXISTS(SELECT 1 FROM stays s WHERE s.reservation_room_id=rr.reservation_room_id)
        GROUP BY rr.reservation_room_id,t.no_show_percent,u.full_name""",
        (h, d),
    )
    candidates = []
    for row in no_shows:
        penalty = (row["price_total"] * row["no_show_percent"] / 100).quantize(Decimal("0.01"))
        candidates.append(
            {
                "booking": f"BR-{row['reservation_room_id']}",
                "guest": row["full_name"],
                "penalty": penalty,
                "refundBalance": max(Decimal(0), row["paid"] - penalty),
            }
        )
    return jsonable_encoder(
        {
            "date": d,
            "hotel": h,
            "expectedCash": expected,
            "actualCash": actual_amount,
            "discrepancy": discrepancy,
            "charges": charges,
            "noShows": candidates,
            "checks": checks,
            "errors": [c["message"] for c in checks if not c["valid"]],
        }
    )


def record_check(repo, user, value, actual):
    day = get_day(repo, user, value, True)
    if day["status"] == "CLOSED":
        fail("День уже закрыт", 409)
    result = preview(repo, user, day, actual)
    steps = [
        {
            "name": c["label"],
            "status": "COMPLETED" if c["valid"] else "FAILED",
            "message": c["message"],
        }
        for c in result["checks"]
    ]
    reconciliation = {
        **day["cash_reconciliation"],
        "expected": result["expectedCash"],
        "actual": result["actualCash"],
        "difference": result["discrepancy"],
        "status": "MATCHED" if result["discrepancy"] == 0 else "MISMATCHED",
    }
    repo.execute(
        "UPDATE operational_days SET status=%s,audit_steps=%s,cash_reconciliation=%s,discrepancies=%s WHERE day_id=%s",
        (
            "FAILED" if result["errors"] else "AUDITING",
            Jsonb(steps),
            Jsonb(reconciliation),
            Jsonb(result["errors"]),
            day["day_id"],
        ),
    )
    return day, result


def record_snapshot(repo, hotel, day):
    # Учитываются календарные даты пребывания; старые записи сохраняют прежнюю дату.
    result = repo.one(
        """SELECT
        (SELECT count(*) FROM rooms WHERE hotel_id=%s AND operational_status NOT IN ('MAINTENANCE','OUT_OF_SERVICE')) AS available_room_nights,
        (SELECT count(DISTINCT rr.room_id) FROM stays s JOIN reservation_rooms rr USING(reservation_room_id)
          JOIN rooms r USING(room_id) JOIN hotels h ON h.hotel_id=r.hotel_id
          WHERE r.hotel_id=%s AND rr.date_from<=%s AND rr.date_to>%s
          AND COALESCE((s.checkin_details->>'calendar_date')::date,(s.checkin_details->>'business_date')::date,(s.checked_in_at AT TIME ZONE h.timezone)::date)<=%s
          AND (s.checked_out_at IS NULL OR COALESCE((s.checkout_details->>'calendar_date')::date,(s.checkout_details->>'business_date')::date,(s.checked_out_at AT TIME ZONE h.timezone)::date)>%s)) AS occupied_room_nights,
        (SELECT COALESCE(sum(e.signed_amount),0) FROM folio_entries e JOIN folios f USING(folio_id)
          JOIN reservation_rooms rr USING(reservation_room_id) JOIN rooms r USING(room_id)
          WHERE r.hotel_id=%s AND e.operation_kind='LODGING' AND e.service_date=%s) AS lodging_revenue""",
        (hotel, hotel, day, day, day, day, hotel, day),
    )
    repo.execute(
        "UPDATE operational_days SET report_snapshot=%s WHERE hotel_id=%s AND business_date=%s AND status<>'CLOSED'",
        (Jsonb(jsonable_encoder(result)), hotel, day),
    )


def close_day(repo, user, value, data):
    day, result = record_check(repo, user, value, data.get("actualCash"))
    if result["errors"]:
        return {"_error": "День не закрыт: устраните ошибки проверки", "audit": result}
    if not data.get("verified"):
        return {"_error": "Подтвердите проверку результатов", "audit": result}
    h, d = day["hotel_id"], day["business_date"]
    # Проводим именно проверенные исторические ночи, а не все текущие ACTIVE stays.
    for charge in result["charges"]:
        if not charge["alreadyPosted"]:
            repo.execute(
                """INSERT INTO folio_entries(folio_id,operation_kind,signed_amount,service_date,posted_by,reason)
                SELECT f.folio_id,'LODGING',%s,%s,%s,'Суточное начисление'
                FROM folios f WHERE f.reservation_room_id=%s AND f.status='OPEN'
                AND NOT EXISTS(SELECT 1 FROM folio_entries e WHERE e.folio_id=f.folio_id
                    AND e.operation_kind='LODGING' AND e.service_date=%s)""",
                (charge["amount"], d, user["user_id"], identifier(charge["booking"], "BR"), d),
            )
    repo.execute("SELECT process_no_shows(%s,%s)", (h, d))
    repo.execute(
        """UPDATE service_orders SET status='CANCELLED' WHERE status='REQUESTED' AND reservation_room_id IN
        (SELECT rr.reservation_room_id FROM reservation_rooms rr JOIN rooms r USING(room_id) WHERE r.hotel_id=%s AND rr.status='NO_SHOW')""",
        (h,),
    )
    record_snapshot(repo, h, d)
    snapshot = repo.scalar(
        "SELECT report_snapshot FROM operational_days WHERE day_id=%s", (day["day_id"],)
    )
    for charge in result["charges"]:
        charge["alreadyPosted"] = True
    snapshot["audit_result"] = result
    repo.execute(
        "UPDATE operational_days SET status='CLOSED',closed_at=now(),report_snapshot=%s WHERE day_id=%s",
        (Jsonb(snapshot), day["day_id"]),
    )
    repo.execute(
        "INSERT INTO operational_days(hotel_id,business_date,cash_reconciliation) VALUES(%s,%s,%s) ON CONFLICT(hotel_id,business_date) DO NOTHING",
        (
            h,
            d + timedelta(days=1),
            Jsonb({"opening_cash": result["actualCash"], "actual": result["actualCash"]}),
        ),
    )
    return {"message": "Операционные сутки закрыты. Начисления, неявки и следующие сутки сохранены"}


# Обработка действий пользователя

ROLES = {
    "new-booking": ["guest", "reception"],
    "edit-booking": ["guest", "reception"],
    "extend-stay": ["reception"],
    "new-group": ["reception"],
    "cancel-booking": ["guest", "reception"],
    "check-in": ["reception"],
    "check-out": ["reception"],
    "payment": ["guest", "reception", "accountant"],
    "refund": ["reception", "accountant"],
    "profile": ["guest"],
    "damage": ["reception"],
    "service": ["guest"],
    "complete-service": ["reception"],
    "room-status": ["manager", "housekeeping"],
    "new-cleaning": ["housekeeping"],
    "cleaning-status": ["housekeeping"],
    "new-repair": ["engineer"],
    "finish-repair": ["engineer"],
    "repair-purchase": ["engineer"],
    "new-request": ["procurement"],
    "new-stock-item": ["procurement"],
    "request-decision": ["procurement"],
    "new-order": ["procurement"],
    "receive-order": ["procurement"],
    "close-day": ["accountant"],
    "tariff": ["manager"],
    "new-user": ["admin"],
    "toggle-user": ["admin"],
}


def room_scope(repo, user, value):
    room = repo.one("SELECT * FROM rooms WHERE room_id=%s", (identifier(value),))
    if not room:
        fail("Номер не найден", 404)
    hotel_access(user, room["hotel_id"])
    repo.lock_hotel(room["hotel_id"])
    room = repo.one("SELECT * FROM rooms WHERE room_id=%s FOR UPDATE", (room["room_id"],))
    return room


def dispatch(repo, user, action, value, data, request_id):
    if action not in ROLES:
        fail("Операция не найдена", 404)
    repo.actor(user["user_id"])
    if action == "new-booking":
        return create_booking(repo, user, data, value, request_id)
    if action == "edit-booking":
        return edit_booking(repo, user, value, data)
    if action == "extend-stay":
        return extend_stay(repo, user, value, data)
    if action == "new-group":
        return create_group(repo, user, data, request_id)
    if action == "payment":
        return payment(repo, user, value, data, request_id)
    if action in ["check-in", "check-out"]:
        return stay_action(repo, user, value, data, action == "check-in")
    if action == "refund":
        return refund(repo, user, value, data, request_id)
    if action == "new-order":
        return create_order(repo, user, value, data)
    if action == "receive-order":
        return receive(repo, user, value, data, request_id)
    if action == "close-day":
        return close_day(repo, user, value, data)
    if action == "cancel-booking":
        row = booking(repo, user, value, True)
        if row["status"] != "CONFIRMED":
            fail("Отмена доступна только до заезда", 409)
        if repo.scalar(
            "SELECT COALESCE(sum(signed_amount),0) FROM folio_entries WHERE folio_id=%s AND operation_kind<>'LODGING'",
            (row["folio_id"],),
        ):
            fail("Перед отменой оплаченной брони необходимо урегулировать возврат средств", 409)
        repo.execute(
            "UPDATE reservation_rooms SET status='CANCELLED' WHERE reservation_room_id=%s",
            (row["reservation_room_id"],),
        )
        repo.execute(
            "UPDATE reservations SET status='CANCELLED',cancelled_at=now() WHERE reservation_id=%s AND NOT EXISTS(SELECT 1 FROM reservation_rooms WHERE reservation_id=%s AND status<>'CANCELLED')",
            (row["reservation_id"], row["reservation_id"]),
        )
    elif action == "profile":
        repo.execute(
            "UPDATE users SET full_name=%s,email=%s,phone=%s WHERE user_id=%s",
            (
                text(data, "name", 100),
                email(data.get("email")),
                text(data, "phone", 40),
                user["user_id"],
            ),
        )
    elif action == "service":
        row = booking(repo, user, data.get("booking"), True)
        service = repo.one(
            "SELECT * FROM service_catalog WHERE service_id=%s AND active", (identifier(value),)
        )
        if not service or service["hotel_id"] != row["hotel_id"]:
            fail("Услуга недоступна для этой гостиницы")
        if row["status"] not in ["CONFIRMED", "OCCUPIED"]:
            fail("Нужно действующее бронирование", 409)
        quantity = integer(data.get("quantity"), maximum=20)
        repo.execute(
            "INSERT INTO service_orders(reservation_room_id,service_id,ordered_by,quantity,unit_price) VALUES(%s,%s,%s,%s,%s)",
            (
                row["reservation_room_id"],
                service["service_id"],
                user["user_id"],
                quantity,
                service["price"],
            ),
        )
    elif action == "complete-service":
        order_id = identifier(value, "SO")
        order = repo.one(
            "SELECT reservation_room_id FROM service_orders WHERE service_order_id=%s", (order_id,)
        )
        if not order:
            fail("Заказ услуги не найден", 404)
        row = booking(repo, user, f"BR-{order['reservation_room_id']}", True)
        updated = repo.execute(
            """UPDATE service_orders SET status='COMPLETED'
            WHERE service_order_id=%s AND status IN ('REQUESTED','IN_PROGRESS')""",
            (order_id,),
        )
        if not updated.rowcount:
            fail("Заказ услуги уже завершён или отменён", 409)
        return {"target": f"booking/BR-{row['reservation_room_id']}", "message": "Услуга оказана"}
    elif action == "damage":
        row = booking(repo, user, value, True)
        if row["folio_status"] != "OPEN" or row["status"] in ["CANCELLED", "NO_SHOW"]:
            fail("Счёт закрыт или бронирование отменено", 409)
        amount = number(data.get("amount"))
        description = text(data, "description", 1000)
        if data.get("payer") not in ["Гость", "Гостиница"]:
            fail("Выберите плательщика")
        mid = repo.scalar(
            "INSERT INTO maintenance_requests(room_id,reported_by,description,damage_assessment,responsible_guest_id,additional_cost) VALUES(%s,%s,%s,%s,%s,%s) RETURNING maintenance_id",
            (
                row["room_id"],
                user["user_id"],
                description,
                Jsonb({"confirmed": True, "payer": data["payer"], "amount": float(amount)}),
                row["guest_id"] if data["payer"] == "Гость" else None,
                amount,
            ),
        )
        if data["payer"] == "Гость":
            repo.execute(
                "INSERT INTO folio_entries(folio_id,operation_kind,signed_amount,maintenance_id,posted_by,reason,service_date) VALUES(%s,'DAMAGE',%s,%s,%s,%s,%s)",
                (
                    row["folio_id"],
                    amount,
                    mid,
                    user["user_id"],
                    description,
                    calendar_date(repo, row["hotel_id"]),
                ),
            )
    elif action == "room-status":
        room = room_scope(repo, user, value)
        status = data.get("status")
        occupied = bool(
            repo.scalar(
                "SELECT 1 FROM stays s JOIN reservation_rooms rr USING(reservation_room_id) WHERE rr.room_id=%s AND s.status='ACTIVE'",
                (room["room_id"],),
            )
        )
        if occupied:
            if status != "OCCUPIED":
                fail("В номере проживает гость", 409)
        else:
            if status not in ["READY", "CLEANING", "MAINTENANCE", "OUT_OF_SERVICE"]:
                fail("Состояние «Занят» определяется проживанием")
            repo.execute(
                "UPDATE rooms SET operational_status=%s WHERE room_id=%s", (status, room["room_id"])
            )
    elif action == "new-cleaning":
        room = room_scope(repo, user, data.get("room"))
        assignee = repo.scalar(
            "SELECT u.user_id FROM users u JOIN role_assignments a USING(user_id) WHERE u.full_name=%s AND u.active AND a.role_code='HOUSEKEEPER' AND a.revoked_at IS NULL AND (a.hotel_id IS NULL OR a.hotel_id=%s) LIMIT 1",
            (text(data, "assignee", 100), room["hotel_id"]),
        )
        if not assignee:
            fail("Укажите сотрудника службы номерного фонда этой гостиницы")
        kinds = {"После выезда": "CHECKOUT", "Текущая": "DAILY", "Плановая": "DEEP"}
        if data.get("type") not in kinds:
            fail("Выберите вид уборки")
        repo.execute(
            "INSERT INTO housekeeping_tasks(room_id,assigned_to,task_type,priority) VALUES(%s,%s,%s,%s)",
            (
                room["room_id"],
                assignee,
                kinds[data["type"]],
                3 if data.get("priority") == "Высокий" else 2,
            ),
        )
    elif action == "cleaning-status":
        task = repo.one(
            "SELECT t.*,r.hotel_id FROM housekeeping_tasks t JOIN rooms r USING(room_id) WHERE housekeeping_id=%s",
            (identifier(value, "HK"),),
        )
        if not task:
            fail("Задание не найдено", 404)
        hotel_access(user, task["hotel_id"])
        repo.lock_hotel(task["hotel_id"])
        task = repo.one(
            "SELECT t.*,r.hotel_id FROM housekeeping_tasks t JOIN rooms r USING(room_id) WHERE housekeeping_id=%s FOR UPDATE OF t",
            (task["housekeeping_id"],),
        )
        if task["status"] in ["DONE", "CANCELLED"]:
            fail("Завершённое задание нельзя изменить", 409)
        status = data.get("status")
        if status not in ["NEW", "IN_PROGRESS", "DONE"]:
            fail("Неизвестное состояние задания")
        repo.execute(
            "UPDATE housekeeping_tasks SET status=%s,assigned_to=COALESCE(assigned_to,%s),result=%s,completed_at=CASE WHEN %s='DONE' THEN now() ELSE NULL END WHERE housekeeping_id=%s",
            (
                status,
                user["user_id"],
                "Уборка выполнена" if status == "DONE" else None,
                status,
                task["housekeeping_id"],
            ),
        )
    elif action == "new-repair":
        room = room_scope(repo, user, data.get("room"))
        blocking = data.get("priority") == "Высокий"
        if blocking and repo.scalar(
            "SELECT 1 FROM stays s JOIN reservation_rooms rr USING(reservation_room_id) WHERE rr.room_id=%s AND s.status='ACTIVE'",
            (room["room_id"],),
        ):
            fail("Сначала завершите проживание перед блокировкой номера", 409)
        repo.execute(
            "INSERT INTO maintenance_requests(room_id,reported_by,assigned_to,description,priority,blocking) VALUES(%s,%s,%s,%s,%s,%s)",
            (
                room["room_id"],
                user["user_id"],
                user["user_id"],
                text(data, "asset", 150) + ": " + text(data, "description", 2000),
                "HIGH" if blocking else "NORMAL",
                blocking,
            ),
        )
    elif action == "finish-repair":
        repair = repo.one(
            "SELECT m.*,r.hotel_id FROM maintenance_requests m JOIN rooms r USING(room_id) WHERE maintenance_id=%s",
            (identifier(value, "MR"),),
        )
        if not repair:
            fail("Ремонт не найден", 404)
        hotel_access(user, repair["hotel_id"])
        repo.lock_hotel(repair["hotel_id"])
        repair = repo.one(
            "SELECT m.*,r.hotel_id FROM maintenance_requests m JOIN rooms r USING(room_id) WHERE maintenance_id=%s FOR UPDATE OF m",
            (repair["maintenance_id"],),
        )
        if repair["status"] in ["DONE", "CANCELLED"]:
            fail("Ремонт уже завершён", 409)
        repo.execute(
            "UPDATE maintenance_requests SET status='DONE',completed_at=now(),work_log=%s WHERE maintenance_id=%s",
            (
                Jsonb(
                    repair["work_log"]
                    + [{"text": text(data, "work", 2000), "actor": user["user_id"]}]
                ),
                repair["maintenance_id"],
            ),
        )
    elif action == "new-stock-item":
        hotel = identifier(data["hotel"])
        hotel_access(user, hotel)
        repo.lock_hotel(hotel)
        if not repo.scalar("SELECT 1 FROM hotels WHERE hotel_id=%s", (hotel,)):
            fail("Гостиница не найдена", 404)
        name = " ".join(text(data, "name", 150).split())
        if repo.scalar(
            """SELECT 1 FROM stock_items WHERE hotel_id=%s
            AND lower(regexp_replace(btrim(name),'[[:space:]]+',' ','g'))=lower(%s)""",
            (hotel, name),
        ):
            fail("Позиция с таким названием уже есть в этой гостинице", 409)
        minimum = item_quantity({"unit": data["unit"]}, data["minimum"], True)
        repo.execute(
            "INSERT INTO stock_items(hotel_id,name,unit,min_qty,cost_per_unit) VALUES(%s,%s,%s,%s,%s)",
            (hotel, name, data["unit"], minimum, data["cost"]),
        )
        return {
            "target": "inventory",
            "message": "Позиция создана. Остаток пополняется при приёмке закупки",
        }
    elif action in ["new-request", "repair-purchase"]:
        item = repo.one(
            "SELECT * FROM stock_items WHERE item_id=%s AND NOT archived",
            (identifier(data.get("item"), "ST"),),
        )
        if not item:
            fail("Выберите позицию склада")
        hotel_access(user, item["hotel_id"])
        repo.lock_hotel(item["hotel_id"])
        quantity = item_quantity(item, data.get("quantity"))
        amount = number(data.get("amount"))
        maintenance = identifier(value, "MR") if action == "repair-purchase" else None
        if maintenance and not repo.scalar(
            "SELECT 1 FROM maintenance_requests m JOIN rooms r USING(room_id) WHERE m.maintenance_id=%s AND r.hotel_id=%s",
            (maintenance, item["hotel_id"]),
        ):
            fail("Ремонт и склад относятся к разным гостиницам")
        repo.execute(
            "INSERT INTO purchase_requests(hotel_id,maintenance_id,requested_by,status,lines,estimated_total) VALUES(%s,%s,%s,'SUBMITTED',%s,%s)",
            (
                item["hotel_id"],
                maintenance,
                user["user_id"],
                Jsonb(
                    [
                        {
                            "item_id": item["item_id"],
                            "quantity": float(quantity),
                            "description": text(data, "title", 150),
                            "notes": text(data, "lines", 2000),
                        }
                    ]
                ),
                amount,
            ),
        )
    elif action == "request-decision":
        request = repo.one(
            "SELECT * FROM purchase_requests WHERE request_id=%s", (identifier(value, "PR"),)
        )
        if not request:
            fail("Заявка не найдена", 404)
        hotel_access(user, request["hotel_id"])
        repo.lock_hotel(request["hotel_id"])
        request = repo.one(
            "SELECT * FROM purchase_requests WHERE request_id=%s FOR UPDATE",
            (request["request_id"],),
        )
        if request["status"] not in ["SUBMITTED", "IN_APPROVAL"]:
            fail("Решение уже принято", 409)
        if data.get("status") not in ["APPROVED", "REJECTED"]:
            fail("Выберите решение")
        approvals = request["approvals"] + [
            {
                "actor": user["user_id"],
                "status": data["status"],
                "comment": text(data, "comment", 1000),
            }
        ]
        repo.execute(
            "UPDATE purchase_requests SET status=%s,approved_by=%s,approved_at=now(),approvals=%s WHERE request_id=%s",
            (data["status"], user["user_id"], Jsonb(approvals), request["request_id"]),
        )
    elif action == "new-user":
        role = data.get("role")
        if role not in ROLE_CODES or role == "guest":
            fail("Выберите роль сотрудника")
        password = text(data, "password", 128)
        if len(password) < 8:
            fail("Пароль должен содержать от 8 символов")
        hotel = repo.scalar("SELECT hotel_id FROM hotels WHERE name=%s", (data.get("hotel"),))
        if data.get("hotel") != "Вся сеть" and not hotel:
            fail("Гостиница не найдена")
        hotel_access(user, hotel)
        uid = repo.scalar(
            "INSERT INTO users(full_name,email,user_kind,password_hash) VALUES(%s,%s,'STAFF',%s) RETURNING user_id",
            (text(data, "name", 100), email(data.get("email")), passwords.hash(password)),
        )
        repo.execute(
            "INSERT INTO role_assignments(user_id,hotel_id,role_code) VALUES(%s,%s,%s)",
            (uid, hotel, ROLE_CODES[role]),
        )
    elif action == "toggle-user":
        uid = identifier(value, "U")
        if uid == user["user_id"]:
            fail("Нельзя заблокировать свою учётную запись")
        if user["hotels"] is not None:
            assignments = repo.all(
                "SELECT hotel_id FROM role_assignments WHERE user_id=%s AND revoked_at IS NULL", (uid,)
            )
            if not assignments:
                fail("Нет доступа к этой учётной записи", 403)
            for assignment in assignments:
                hotel_access(user, assignment["hotel_id"])
        active = repo.scalar(
            "UPDATE users SET active=NOT active WHERE user_id=%s RETURNING active", (uid,)
        )
        if active is None:
            fail("Пользователь не найден", 404)
        if not active:
            repo.execute(
                "UPDATE app_security.sessions SET revoked_at=now() WHERE user_id=%s AND revoked_at IS NULL",
                (uid,),
            )
    elif action == "tariff":
        return save_tariff(repo, user, value, data)
    return {"message": "Изменения сохранены в PostgreSQL"}


def save_tariff(repo, user, value, data):
    existing = (
        repo.one("SELECT * FROM tariffs WHERE tariff_id=%s", (identifier(value, "TR"),))
        if value
        else None
    )
    hotel = (
        existing["hotel_id"]
        if existing
        else (
            user["hotels"][0] if user["hotels"] else repo.scalar("SELECT min(hotel_id) FROM hotels")
        )
    )
    hotel_access(user, hotel)
    repo.lock_hotel(hotel)
    if existing:
        existing = repo.one(
            "SELECT * FROM tariffs WHERE tariff_id=%s FOR UPDATE", (existing["tariff_id"],)
        )
    category = repo.scalar(
        "SELECT category_id FROM room_categories WHERE hotel_id=%s AND name=%s",
        (hotel, data.get("category")),
    )
    if not category:
        fail("Категория не найдена")
    if (
        existing
        and category != existing["category_id"]
        and repo.scalar(
            "SELECT 1 FROM reservation_rooms WHERE tariff_id=%s", (existing["tariff_id"],)
        )
    ):
        fail("Нельзя менять категорию уже использованного тарифа")
    price = number(data.get("price"))
    prepay = number(data.get("prepay"), "предоплату", True)
    if prepay > 100:
        fail("Предоплата должна быть от 0 до 100%")
    rules = {
        key: str(data.get(key, ""))
        for key in ["seasonFrom", "seasonTo", "seasonPrice", "dynamicRule"]
    }
    if rules["seasonFrom"] or rules["seasonTo"]:
        try:
            if date.fromisoformat(rules["seasonFrom"]) > date.fromisoformat(rules["seasonTo"]):
                raise ValueError()
        except ValueError:
            fail("Проверьте период сезона")
        number(rules["seasonPrice"], "сезонную цену")
    values = (
        category,
        text(data, "name", 100),
        price,
        data.get("refundable") is True,
        prepay,
        Jsonb(rules),
    )
    if existing:
        tid = existing["tariff_id"]
        repo.execute(
            "UPDATE tariffs SET category_id=%s,name=%s,base_price=%s,refundable=%s,prepay_percent=%s,sales_rules=%s WHERE tariff_id=%s",
            values + (tid,),
        )
    else:
        tid = repo.scalar(
            "INSERT INTO tariffs(category_id,name,base_price,refundable,prepay_percent,sales_rules,hotel_id) VALUES(%s,%s,%s,%s,%s,%s,%s) RETURNING tariff_id",
            values + (hotel,),
        )
    start = calendar_date(repo, hotel)
    version = repo.one(
        "SELECT * FROM tariff_versions WHERE tariff_id=%s AND superseded_at IS NULL AND valid_from<=%s AND valid_to>%s FOR UPDATE",
        (tid, start, start),
    )
    end = version["valid_to"] if version else repo.scalar(
        """SELECT min(valid_from) FROM tariff_versions
        WHERE tariff_id=%s AND superseded_at IS NULL AND valid_from>%s""",
        (tid, start),
    ) or date(2100, 1, 1)
    if version and version["valid_from"] == start:
        repo.execute(
            "UPDATE tariff_versions SET superseded_at=statement_timestamp() WHERE version_id=%s",
            (version["version_id"],),
        )
    elif version:
        repo.execute(
            "UPDATE tariff_versions SET valid_to=%s WHERE version_id=%s",
            (start, version["version_id"]),
        )
    repo.execute(
        """INSERT INTO tariff_versions(tariff_id,valid_from,valid_to,nightly_price,
        changed_by,pricing_policy,change_reason) VALUES(%s,%s,%s,%s,%s,%s,%s)""",
        (tid, start, end, price, user["user_id"], Jsonb(rules), "Изменение тарифа через интерфейс"),
    )
    return {"message": "Тариф и история изменения цены сохранены"}
