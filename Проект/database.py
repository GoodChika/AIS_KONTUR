

import hashlib
import os
import secrets
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError
from fastapi import HTTPException
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

ROOT = Path(__file__).resolve().parent
HOST = "127.0.0.1"
PORT = 8007
SESSION_HOURS = 8
COOKIE_SECURE = False


def stored_connection():
    if os.name != "nt":
        return ""
    import ctypes
    from ctypes import wintypes as w

    class Credential(ctypes.Structure):
        _fields_ = [
            ("Flags", w.DWORD),
            ("Type", w.DWORD),
            ("TargetName", w.LPWSTR),
            ("Comment", w.LPWSTR),
            ("LastWritten", w.FILETIME),
            ("CredentialBlobSize", w.DWORD),
            ("CredentialBlob", ctypes.POINTER(ctypes.c_ubyte)),
            ("Persist", w.DWORD),
            ("AttributeCount", w.DWORD),
            ("Attributes", ctypes.c_void_p),
            ("TargetAlias", w.LPWSTR),
            ("UserName", w.LPWSTR),
        ]

    api = ctypes.WinDLL("Advapi32.dll", use_last_error=True)
    api.CredReadW.argtypes = [
        w.LPCWSTR,
        w.DWORD,
        w.DWORD,
        ctypes.POINTER(ctypes.POINTER(Credential)),
    ]
    api.CredReadW.restype = w.BOOL
    api.CredFree.argtypes = [ctypes.c_void_p]
    credential = ctypes.POINTER(Credential)()
    if not api.CredReadW("Contour/hotel_db", 1, 0, ctypes.byref(credential)):
        return ""
    try:
        return ctypes.string_at(
            credential.contents.CredentialBlob, credential.contents.CredentialBlobSize
        ).decode("utf-16-le")
    finally:
        api.CredFree(credential)


DATABASE_URL = os.getenv("DATABASE_URL") or stored_connection()

# Слой доступа к PostgreSQL

if not DATABASE_URL:
    raise RuntimeError(
        "Задайте DATABASE_URL или учётные данные Contour/hotel_db в диспетчере учётных данных Windows"
    )

pool = ConnectionPool(
    conninfo=DATABASE_URL,
    min_size=1,
    max_size=8,
    open=False,
    kwargs={
        "row_factory": dict_row,
        "options": "-c search_path=hotel_labs,public -c statement_timeout=15000 -c lock_timeout=5000",
    },
)


class Repository:
    def __init__(self, connection):
        self.connection = connection

    def all(self, query, values=()):
        return self.connection.execute(query, values).fetchall()

    def one(self, query, values=()):
        return self.connection.execute(query, values).fetchone()

    def execute(self, query, values=()):
        return self.connection.execute(query, values)

    def scalar(self, query, values=()):
        row = self.one(query, values)
        return next(iter(row.values())) if row else None

    def actor(self, user_id):
        self.execute("SELECT set_config('hotel_labs.actor_id', %s, true)", (str(user_id),))

    def lock_hotel(self, hotel_id):
        self.execute("SELECT pg_advisory_xact_lock(7007, %s::integer)", (hotel_id,))


@contextmanager
def transaction(user_id=None, readonly=False):
    with pool.connection() as connection:
        with connection.transaction():
            repo = Repository(connection)
            if readonly:
                repo.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
            if user_id is not None:
                repo.actor(user_id)
            yield repo


# Вход, сессии и права пользователей

passwords = PasswordHasher()
ROLE_CODES = {
    "guest": "GUEST",
    "reception": "RECEPTIONIST",
    "manager": "HOTEL_MANAGER",
    "housekeeping": "HOUSEKEEPER",
    "engineer": "ENGINEER",
    "procurement": "BUYER",
    "accountant": "ACCOUNTANT",
    "network": "NETWORK_MANAGER",
    "admin": "SYSTEM_ADMIN",
}
ROLE_KEYS = {value: key for key, value in ROLE_CODES.items()}


def token_hash(token):
    return hashlib.sha256(token.encode()).hexdigest()


def get_user(repo, user_id):
    user = repo.one(
        "SELECT user_id, full_name, email, phone, active FROM users WHERE user_id=%s", (user_id,)
    )
    if not user or not user["active"]:
        raise HTTPException(401, "Учётная запись неактивна")
    assignments = repo.all(
        "SELECT role_code,hotel_id FROM role_assignments WHERE user_id=%s AND revoked_at IS NULL ORDER BY assignment_id",
        (user_id,),
    )
    valid = [a for a in assignments if a["role_code"] in ROLE_KEYS]
    if not valid:
        raise HTTPException(403, "У учётной записи нет действующей роли")
    scopes = {}
    for assignment in valid:
        role = ROLE_KEYS[assignment["role_code"]]
        hotel = assignment["hotel_id"]
        hotels = scopes.setdefault(role, set())
        if hotel is None:
            scopes[role] = None
        elif hotels is not None:
            hotels.add(hotel)
    user["role_scopes"] = {
        role: None if hotels is None else sorted(hotels) for role, hotels in scopes.items()
    }
    return select_role(user, next(iter(scopes)))


def authenticate(repo, email, password):
    row = repo.one(
        "SELECT user_id,password_hash FROM users WHERE lower(email)=%s", (email.strip().lower(),)
    )
    try:
        valid = row and row["password_hash"] and passwords.verify(row["password_hash"], password)
    except (VerificationError, InvalidHashError):
        valid = False
    if not valid:
        raise HTTPException(401, "Проверьте почту и пароль")
    return get_user(repo, row["user_id"])


def create_session(repo, user_id):
    token, csrf = secrets.token_urlsafe(40), secrets.token_urlsafe(32)
    repo.execute(
        "INSERT INTO app_security.sessions(token_hash,user_id,csrf_token,expires_at) VALUES(%s,%s,%s,%s)",
        (
            token_hash(token),
            user_id,
            csrf,
            datetime.now(timezone.utc) + timedelta(hours=SESSION_HOURS),
        ),
    )
    return token, csrf


def select_role(user, role):
    if role not in user["role_scopes"]:
        raise HTTPException(403, "У учётной записи нет выбранной роли")
    return {**user, "role": role, "hotels": user["role_scopes"][role]}


def operation_actor(user, *roles):
    scopes = user["role_scopes"]
    granted = [role for role in scopes if role in roles]
    if not granted:
        raise HTTPException(403, "Операция недоступна для вашей роли")
    selected = user["role"]
    if selected == "guest" and "guest" in granted:
        return select_role(user, "guest")
    staff = [role for role in granted if role != "guest"]
    if not staff:
        return select_role(user, "guest")
    allowed = [scopes[role] for role in staff]
    hotels = None if any(scope is None for scope in allowed) else sorted(
        {hotel for scope in allowed for hotel in scope}
    )
    return {**user, "role": selected if selected in staff else staff[0], "hotels": hotels}


def session_user(repo, token):
    if not token:
        raise HTTPException(401, "Войдите в систему")
    session = repo.one(
        """UPDATE app_security.sessions SET last_seen_at=statement_timestamp()
        WHERE token_hash=%s AND revoked_at IS NULL AND expires_at > statement_timestamp()
          AND coalesce(last_seen_at,created_at) > statement_timestamp() - interval '30 minutes'
        RETURNING user_id,csrf_token""",
        (token_hash(token),),
    )
    if not session:
        raise HTTPException(401, "Сессия завершена. Войдите повторно")
    user = get_user(repo, session["user_id"])
    user["csrf"] = session["csrf_token"]
    return user


def hotel_access(user, hotel_id):
    if user["role"] == "guest":
        return
    if user["hotels"] is not None and hotel_id not in user["hotels"]:
        raise HTTPException(403, "Нет доступа к этой гостинице")


# Данные для экранных форм и отчётов

EMPTY_KEYS = [
    "hotels",
    "rooms",
    "bookings",
    "services",
    "serviceOrders",
    "cleaning",
    "maintenance",
    "assets",
    "requests",
    "orders",
    "stock",
    "tariffs",
    "payments",
    "loyalty",
    "audits",
    "users",
    "integrations",
    "events",
    "groups",
    "damages",
    "stockMovements",
    "nightlyCharges",
    "contracts",
]
RR_STATUS = {"HELD": "CONFIRMED", "OCCUPIED": "CHECKED_IN", "COMPLETED": "CHECKED_OUT"}
ROLE_TITLES = {
    "guest": "Гость",
    "reception": "Администратор стойки",
    "manager": "Менеджер гостиницы",
    "housekeeping": "Служба номерного фонда",
    "engineer": "Инженерная служба",
    "procurement": "Снабженец",
    "accountant": "Бухгалтер",
    "network": "Управляющий сетью",
    "admin": "Администратор системы",
}


def account_dto(repo, user):
    return {
        "id": f"U-{user['user_id']}",
        "name": user["full_name"],
        "email": user["email"],
        "phone": user["phone"] or "",
        "role": user["role"],
        "roles": list(user["role_scopes"]),
        "hotel": "Вся сеть"
        if user["hotels"] is None
        else ", ".join(
            r["name"]
            for r in repo.all("SELECT name FROM hotels WHERE hotel_id=ANY(%s)", (user["hotels"],))
        ),
        "status": "ACTIVE",
    }


def report(repo, user, start, end):
    rows = repo.all(
        """SELECT h.hotel_id id,h.name,COALESCE(h.settings->>'city','') city,
        (SELECT count(*) FROM rooms WHERE hotel_id=h.hotel_id) rooms,
        COALESCE(sum(k.lodging_revenue),0) revenue,
        COALESCE(round(100*sum(k.occupied_room_nights)/NULLIF(sum(k.available_room_nights),0),2),0) occupancy,
        COALESCE(round(sum(k.lodging_revenue)/NULLIF(sum(k.occupied_room_nights),0),2),0) adr,
        COALESCE(round(sum(k.lodging_revenue)/NULLIF(sum(k.available_room_nights),0),2),0) revpar
        FROM hotels h LEFT JOIN v_daily_kpis k ON k.hotel_id=h.hotel_id AND k.business_date BETWEEN %s AND %s
        WHERE h.active AND (%s OR h.hotel_id=ANY(%s)) GROUP BY h.hotel_id ORDER BY h.hotel_id""",
        (start, end, user["hotels"] is None, user["hotels"] or []),
    )
    return rows


def snapshot(repo, user, audit_preview):
    state = {key: [] for key in EMPTY_KEYS}
    role = user["role"]
    scope = user["hotels"]
    hotels = repo.all("SELECT * FROM hotels WHERE active ORDER BY hotel_id")
    allowed = [h["hotel_id"] for h in hotels if scope is None or h["hotel_id"] in scope]
    if role == "guest":
        allowed = [h["hotel_id"] for h in hotels]
    for h in hotels:
        if h["hotel_id"] not in allowed:
            continue
        hotel = {
            "id": h["hotel_id"],
            "name": h["name"],
            "city": h["settings"].get("city", ""),
            "address": h["address"],
            "rooms": repo.scalar("SELECT count(*) FROM rooms WHERE hotel_id=%s", (h["hotel_id"],)),
        }
        if role in ["manager", "network", "accountant"]:
            active = repo.one(
                """SELECT count(*) n,COALESCE(avg(rr.price_total/(rr.date_to-rr.date_from)),0) adr
                FROM stays s JOIN reservation_rooms rr USING(reservation_room_id) JOIN rooms r USING(room_id)
                WHERE s.status='ACTIVE' AND r.hotel_id=%s""",
                (h["hotel_id"],),
            )
            occupancy = round(100 * active["n"] / hotel["rooms"], 2) if hotel["rooms"] else 0
            hotel.update(
                occupancy=occupancy,
                adr=active["adr"],
                revpar=active["adr"] * Decimal(str(occupancy)) / 100,
                revenue=repo.scalar(
                    "SELECT COALESCE(sum(lodging_revenue),0) FROM v_daily_kpis WHERE hotel_id=%s",
                    (h["hotel_id"],),
                ),
            )
        state["hotels"].append(hotel)
    rooms = repo.all(
        """SELECT r.*,c.name category,c.capacity,c.amenities,c.photos,
        COALESCE((SELECT base_price FROM tariffs WHERE category_id=r.category_id AND active ORDER BY tariff_id LIMIT 1),0) price,
        (SELECT sales_rules FROM tariffs WHERE category_id=r.category_id AND active ORDER BY tariff_id LIMIT 1) pricing,
        EXISTS(SELECT 1 FROM stays s JOIN reservation_rooms rr USING(reservation_room_id) WHERE s.status='ACTIVE' AND rr.room_id=r.room_id) occupied
        FROM rooms r JOIN room_categories c USING(category_id) WHERE r.hotel_id=ANY(%s) ORDER BY r.hotel_id,r.room_number""",
        (allowed,),
    )
    if role not in ["network", "admin"]:
        for r in rooms:
            periods = repo.all(
                """SELECT CASE WHEN %s OR b.guest_id=%s THEN 'BR-'||rr.reservation_room_id END AS id,
                rr.date_from,rr.date_to FROM reservation_rooms rr JOIN reservations b USING(reservation_id)
                WHERE rr.room_id=%s AND rr.status IN ('HELD','CONFIRMED','OCCUPIED')""",
                (role != "guest", user["user_id"], r["room_id"]),
            )
            periods = [{k: v for k, v in period.items() if v is not None} for period in periods]
            state["rooms"].append(
                {
                    "id": r["room_id"],
                    "hotel": r["hotel_id"],
                    "number": r["room_number"],
                    "category": r["category"],
                    "capacity": r["capacity"],
                    "price": r["price"],
                    "status": "OCCUPIED" if r["occupied"] else r["operational_status"],
                    "photo": r["photos"][0]
                    if r["photos"] and r["photos"][0] in ["standard", "comfort", "suite"]
                    else "standard",
                    "amenities": r["amenities"],
                    "periods": periods,
                    "pricing": r["pricing"],
                }
            )
    booking_roles = ["guest", "reception", "accountant"]
    if role in booking_roles:
        rows = repo.all(
            """SELECT rr.*,r.hotel_id,b.guest_id,b.booking_type,b.contract_id,b.notes,u.full_name,u.email,f.folio_id,f.status folio_status,
            COALESCE((b.notes->'terms'->rr.reservation_room_id::text->>'refundable')::boolean,t.refundable) refundable
            FROM reservation_rooms rr JOIN rooms r USING(room_id) JOIN reservations b USING(reservation_id)
            JOIN users u ON u.user_id=b.guest_id JOIN folios f USING(reservation_room_id) JOIN tariffs t USING(tariff_id)
            WHERE r.hotel_id=ANY(%s) AND (%s OR b.guest_id=%s) ORDER BY rr.reservation_room_id DESC""",
            (allowed, role != "guest", user["user_id"]),
        )
        for row in rows:
            entries = repo.all(
                "SELECT * FROM folio_entries WHERE folio_id=%s ORDER BY entry_id",
                (row["folio_id"],),
            )
            paid = -sum(
                e["signed_amount"] for e in entries if e["operation_kind"] in ["PAYMENT", "REFUND"]
            )
            total = (
                sum(e["signed_amount"] for e in entries if e["operation_kind"] == "NO_SHOW")
                if row["status"] == "NO_SHOW"
                else row["price_total"]
            )
            if row["status"] == "CANCELLED":
                total = Decimal(0)
            others = [
                {
                    "name": e["reason"]
                    or {
                        "SERVICE": "Услуга",
                        "DAMAGE": "Ущерб",
                        "DISCOUNT": "Скидка",
                        "REFUND": "Возврат",
                    }.get(e["operation_kind"], "Корректировка"),
                    "amount": e["signed_amount"],
                }
                for e in entries
                if e["operation_kind"] not in ["LODGING", "NO_SHOW", "PAYMENT", "REFUND"]
            ]
            members = repo.all(
                "SELECT full_name FROM reservation_guests WHERE reservation_room_id=%s ORDER BY reservation_guest_id",
                (row["reservation_room_id"],),
            )
            names = ", ".join(m["full_name"] for m in members) or row["full_name"]
            state["bookings"].append(
                {
                    "id": f"BR-{row['reservation_room_id']}",
                    "reservationId": row["reservation_id"],
                    "guest": names,
                    "email": row["email"],
                    "hotel": row["hotel_id"],
                    "room": row["room_id"],
                    "people": row["guests_count"],
                    "checkin": row["date_from"],
                    "checkout": row["date_to"],
                    "status": RR_STATUS.get(row["status"], row["status"]),
                    "paid": paid,
                    "refundLimit": (
                        min(paid, max(Decimal(0), paid - sum(c["amount"] for c in others)))
                        if row["status"] == "CONFIRMED" and row["refundable"]
                        else max(Decimal(0), paid - total - sum(c["amount"] for c in others))
                    )
                    if row["folio_status"] == "OPEN"
                    else 0,
                    "total": total,
                    "charges": [
                        {
                            "name": "Удержание за неявку"
                            if row["status"] == "NO_SHOW"
                            else "Проживание по тарифу",
                            "amount": total,
                        }
                    ]
                    + others,
                    "group": f"GR-{row['reservation_id']}"
                    if row["booking_type"] != "INDIVIDUAL"
                    else "",
                    "ledgerBalance": sum(e["signed_amount"] for e in entries),
                    "source": row["booking_type"],
                }
            )
        if role == "reception":
            groups = repo.all(
                """SELECT b.*,u.email,c.customer_name FROM reservations b JOIN users u ON u.user_id=b.guest_id
                LEFT JOIN corporate_contracts c USING(contract_id) WHERE b.booking_type IN ('GROUP','CORPORATE') AND EXISTS
                (SELECT 1 FROM reservation_rooms rr JOIN rooms r USING(room_id) WHERE rr.reservation_id=b.reservation_id AND r.hotel_id=ANY(%s)) ORDER BY b.reservation_id DESC""",
                (allowed,),
            )
            for g in groups:
                parts = [b for b in state["bookings"] if b["reservationId"] == g["reservation_id"]]
                state["groups"].append(
                    {
                        "id": f"GR-{g['reservation_id']}",
                        "name": g["notes"].get("name") or g["customer_name"] or "Группа",
                        "contact": g["notes"].get("contact") or "",
                        "email": g["email"],
                        "from": min(p["checkin"] for p in parts),
                        "to": max(p["checkout"] for p in parts),
                        "rooms": [p["room"] for p in parts],
                        "guests": "\n".join(p["guest"] for p in parts),
                        "contract": f"CT-{g['contract_id']}"
                        if g["contract_id"]
                        else "Без договора",
                        "status": g["status"],
                        "bookingIds": [p["id"] for p in parts],
                    }
                )
    if role in ["guest", "reception"]:
        state["services"] = [
            {
                "id": r["service_id"],
                "hotel": r["hotel_id"],
                "name": r["name"],
                "department": r["department"],
                "price": r["price"],
                "unit": "за услугу",
            }
            for r in repo.all(
                "SELECT * FROM service_catalog WHERE active AND hotel_id=ANY(%s) ORDER BY service_id",
                (allowed,),
            )
        ]
        ids = [int(b["id"][3:]) for b in state["bookings"]]
        state["serviceOrders"] = [
            {
                "id": f"SO-{r['service_order_id']}",
                "booking": f"BR-{r['reservation_room_id']}",
                "service": r["service_id"],
                "quantity": r["quantity"],
                "status": {"REQUESTED": "NEW", "COMPLETED": "DONE"}.get(r["status"], r["status"]),
            }
            for r in repo.all(
                "SELECT * FROM service_orders WHERE reservation_room_id=ANY(%s)", (ids,)
            )
        ]
    if role == "guest":
        state["loyalty"] = [
            {
                "id": r["loyalty_entry_id"],
                "guest": user["full_name"],
                "date": r["occurred_at"].strftime("%d.%m.%Y"),
                "kind": r["reason"],
                "points": r["points"],
            }
            for r in repo.all(
                "SELECT * FROM loyalty_ledger WHERE guest_id=%s ORDER BY occurred_at DESC",
                (user["user_id"],),
            )
        ]
    if role in ["manager", "housekeeping"]:
        state["cleaning"] = [
            {
                "id": f"HK-{r['housekeeping_id']}",
                "room": r["room_id"],
                "type": {
                    "CHECKOUT": "После выезда",
                    "DAILY": "Текущая",
                    "DEEP": "Плановая",
                    "AFTER_REPAIR": "После ремонта",
                }[r["task_type"]],
                "assignee": r["full_name"] or "Не назначен",
                "status": r["status"],
                "priority": r["priority"],
            }
            for r in repo.all(
                "SELECT t.*,u.full_name FROM housekeeping_tasks t JOIN rooms r USING(room_id) LEFT JOIN users u ON u.user_id=t.assigned_to WHERE r.hotel_id=ANY(%s) ORDER BY housekeeping_id DESC",
                (allowed,),
            )
        ]
    if role == "engineer":
        state["maintenance"] = [
            {
                "id": f"MR-{r['maintenance_id']}",
                "room": r["room_id"],
                "asset": r["asset_name"] or "Оборудование номера",
                "description": r["description"],
                "priority": r["priority"],
                "assignee": r["full_name"] or "Не назначен",
                "status": "NEW" if r["status"] == "OPEN" else r["status"],
                "parts": "Материалы для ремонта",
                "work": "\n".join(e.get("text", "") for e in r["work_log"]),
            }
            for r in repo.all(
                "SELECT m.*,a.name asset_name,u.full_name FROM maintenance_requests m JOIN rooms r USING(room_id) LEFT JOIN room_assets a USING(asset_id) LEFT JOIN users u ON u.user_id=m.assigned_to WHERE r.hotel_id=ANY(%s) ORDER BY maintenance_id DESC",
                (allowed,),
            )
        ]
        state["assets"] = [
            {
                "id": r["asset_id"],
                "room": r["room_id"],
                "name": r["name"],
                "inventory": r["inventory_number"] or "–",
                "state": r["condition"],
            }
            for r in repo.all(
                "SELECT a.* FROM room_assets a JOIN rooms r USING(room_id) WHERE r.hotel_id=ANY(%s)",
                (allowed,),
            )
        ]
    if role in ["procurement", "engineer"]:
        state["stock"] = [
            {
                "id": f"ST-{r['item_id']}",
                "hotel": r["hotel_id"],
                "name": r["name"],
                "unit": r["unit"],
                "qty": r["quantity"],
                "min": r["min_qty"],
                "cost": r["cost_per_unit"],
            }
            for r in repo.all(
                "SELECT v.*,i.cost_per_unit FROM v_stock_balances v JOIN stock_items i USING(item_id) WHERE v.hotel_id=ANY(%s) AND NOT i.archived ORDER BY v.item_id",
                (allowed,),
            )
        ]
    if role == "procurement":
        requests = repo.all(
            "SELECT p.*,u.full_name FROM purchase_requests p LEFT JOIN users u ON u.user_id=p.requested_by WHERE p.hotel_id=ANY(%s) ORDER BY request_id DESC",
            (allowed,),
        )
        state["requests"] = [
            {
                "id": f"PR-{r['request_id']}",
                "hotel": r["hotel_id"],
                "title": r["lines"][0].get("description", "Потребность в материалах"),
                "lines": "; ".join(
                    f"ST-{line['item_id']} – {line['quantity']}" for line in r["lines"]
                ),
                "amount": r["estimated_total"],
                "by": r["full_name"],
                "status": "PENDING"
                if r["status"] in ["SUBMITTED", "IN_APPROVAL", "DRAFT"]
                else r["status"],
                "comment": r["approvals"][-1].get("comment", "") if r["approvals"] else "",
            }
            for r in requests
        ]
        orders = repo.all(
            "SELECT o.*,s.name supplier_name FROM purchase_orders o JOIN purchase_requests p USING(request_id) JOIN suppliers s USING(supplier_id) WHERE p.hotel_id=ANY(%s) ORDER BY order_id DESC",
            (allowed,),
        )
        ordered = {
            f"PR-{order['request_id']}" for order in orders if order["status"] != "CANCELLED"
        }
        for request in state["requests"]:
            if request["id"] in ordered:
                request["status"] = "SENT"
        for row in orders:
            lines = []
            for index, line in enumerate(row["order_lines"]):
                received = sum(
                    Decimal(str(v["quantity"]))
                    for d in row["deliveries"]
                    for v in d.get("lines", [])
                    if v["line_index"] == index
                )
                lines.append(
                    {
                        "item": f"ST-{line['item_id']}",
                        "quantity": line["quantity"],
                        "received": received,
                        "price": line["unit_price"],
                    }
                )
            state["orders"].append(
                {
                    "id": f"PO-{row['order_id']}",
                    "supplier": row["supplier_name"],
                    "amount": row["total_amount"],
                    "status": "SENT" if row["status"] == "ORDERED" else row["status"],
                    "lines": lines,
                    "receipts": row["deliveries"],
                }
            )
    if role == "manager":
        state["tariffs"] = [
            {
                "id": f"TR-{r['tariff_id']}",
                "hotel": r["hotel_id"],
                "category": r["category_name"],
                "name": r["name"],
                "price": r["base_price"],
                "refundable": r["refundable"],
                "prepay": r["prepay_percent"],
                **{
                    key: r["sales_rules"].get(key, "")
                    for key in ["seasonFrom", "seasonTo", "seasonPrice", "dynamicRule"]
                },
            }
            for r in repo.all(
                "SELECT t.*,c.name category_name FROM tariffs t JOIN room_categories c USING(category_id) WHERE t.hotel_id=ANY(%s) AND t.active ORDER BY tariff_id",
                (allowed,),
            )
        ]
    if role == "accountant":
        state["payments"] = [
            {
                "id": f"PM-{r['payment_id']}",
                "booking": f"BR-{r['reservation_room_id']}",
                "kind": {
                    "CARD": "Банковская карта",
                    "CASH": "Наличные",
                    "BANK_TRANSFER": "Банковский перевод",
                }.get(r["payment_method"], "Другое"),
                "amount": -r["amount"] if r["payment_kind"] == "REFUND" else r["amount"],
                "status": "SUCCESS" if r["status"] == "SUCCEEDED" else r["status"],
            }
            for r in repo.all(
                "SELECT p.*,f.reservation_room_id FROM payment_transactions p JOIN folios f USING(folio_id) JOIN reservation_rooms rr USING(reservation_room_id) JOIN rooms r USING(room_id) WHERE r.hotel_id=ANY(%s) ORDER BY payment_id DESC",
                (allowed,),
            )
        ]
        for day in repo.all(
            "SELECT * FROM operational_days WHERE hotel_id=ANY(%s) ORDER BY business_date DESC,hotel_id",
            (allowed,),
        ):
            result = audit_preview(repo, user, day)
            state["audits"].append(
                {
                    "id": f"NA-{day['day_id']}",
                    "hotel": day["hotel_id"],
                    "date": day["business_date"],
                    "status": "CLOSED" if day["status"] == "CLOSED" else "OPEN",
                    "preview": result,
                    "result": result if day["status"] == "CLOSED" else None,
                    "lastCheck": result if day["audit_steps"] else None,
                    "actualCash": day["cash_reconciliation"].get("actual", result["expectedCash"]),
                    "expectedCash": result["expectedCash"],
                }
            )
    if role in ["admin", "guest"]:
        users = (
            repo.all(
                """SELECT u.user_id,u.full_name,u.email,u.phone,u.active FROM users u
                WHERE %s OR (
                    EXISTS (SELECT 1 FROM role_assignments a WHERE a.user_id=u.user_id AND a.revoked_at IS NULL)
                    AND NOT EXISTS (SELECT 1 FROM role_assignments a WHERE a.user_id=u.user_id
                        AND a.revoked_at IS NULL AND (a.hotel_id IS NULL OR NOT (a.hotel_id=ANY(%s))))
                ) ORDER BY u.user_id""", (scope is None, scope or []),
            )
            if role == "admin"
            else [user]
        )
        for u in users:
            assignments = repo.all(
                "SELECT a.*,h.name hotel_name FROM role_assignments a LEFT JOIN hotels h USING(hotel_id) WHERE a.user_id=%s AND revoked_at IS NULL ORDER BY assignment_id",
                (u["user_id"],),
            )
            if not assignments:
                continue
            state["users"].append(
                {
                    "id": f"U-{u['user_id']}",
                    "name": u["full_name"],
                    "email": u["email"],
                    "phone": u["phone"] or "",
                    "role": ROLE_KEYS.get(assignments[0]["role_code"], "guest"),
                    "hotel": assignments[0]["hotel_name"] or "Вся сеть",
                    "status": "ACTIVE" if u["active"] else "BLOCKED",
                }
            )
    if role == "admin":
        state["events"] = [
            {
                "id": r["event_id"],
                "date": r["occurred_at"].strftime("%d.%m.%Y %H:%M"),
                "actor": r["full_name"] or "Система",
                "action": r["action"],
                "object": f"{r['entity_type']}:{r['entity_id']}",
            }
            for r in repo.all(
                """SELECT e.*,u.full_name FROM audit_events e LEFT JOIN users u ON u.user_id=e.actor_user_id
                WHERE %s OR e.hotel_id=ANY(%s) ORDER BY event_id DESC LIMIT 200""",
                (scope is None, scope or []),
            )
        ]
        state["integrations"] = [
            {
                "id": r["provider"],
                "name": r["provider"],
                "kind": r["direction"],
                "status": "WARNING" if r["failed_count"] or r["pending_count"] else "OK",
                "queue": r["pending_count"],
                "last": r["last_success"].isoformat() if r["last_success"] else "Обмена не было",
            }
            for r in (repo.all("SELECT * FROM v_integration_health ORDER BY provider") if scope is None else [])
        ]
    if role == "reception":
        state["contracts"] = ["Без договора"] + [
            f"CT-{r['contract_id']}"
            for r in repo.all(
                "SELECT contract_id FROM corporate_contracts WHERE status='ACTIVE' AND (hotel_id IS NULL OR hotel_id=ANY(%s))",
                (allowed,),
            )
        ]
    state["businessDate"] = repo.scalar(
        "SELECT min(business_date) FROM operational_days WHERE status<>'CLOSED' AND hotel_id=ANY(%s)",
        (allowed,),
    )
    if role in ["manager", "network"] and state["businessDate"]:
        state["reportHotels"] = report(
            repo, user, state["businessDate"] - timedelta(days=30), state["businessDate"]
        )
    return state
