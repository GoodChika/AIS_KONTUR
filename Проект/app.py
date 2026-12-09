import sys

# Не создаём служебные папки с байт-кодом внутри проекта.
sys.dont_write_bytecode = True

import hmac
import logging
from collections import defaultdict, deque
from contextlib import asynccontextmanager
from datetime import date
from time import monotonic
from typing import Any
from uuid import UUID, uuid4

import psycopg
import uvicorn
from database import (
    COOKIE_SECURE,
    HOST,
    PORT,
    ROOT,
    SESSION_HOURS,
    account_dto,
    authenticate,
    create_session,
    get_user,
    passwords,
    pool,
    report,
    require_role,
    session_user,
    snapshot,
    token_hash,
    transaction,
)
from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.encoders import jsonable_encoder
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from operations import email, execute_command, fail, preview, record_check
from pydantic import BaseModel, ConfigDict, Field

# Формат запросов браузера


class Login(BaseModel):
    model_config = ConfigDict(extra="forbid")
    email: str = Field(min_length=3, max_length=180)
    password: str = Field(min_length=1, max_length=128)


class Registration(Login):
    name: str = Field(min_length=3, max_length=100)
    phone: str = Field(min_length=5, max_length=40)
    repeat: str = Field(min_length=8, max_length=128)
    consent: bool


class Command(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str = Field(default="", max_length=50)
    data: dict[str, Any] = Field(default_factory=dict)
    request_id: UUID = Field(default_factory=uuid4)


# HTTP-запросы и выдача интерфейса

failures = defaultdict(deque)


@asynccontextmanager
async def lifespan(app):
    pool.open(wait=True)
    try:
        yield
    finally:
        pool.close()


app = FastAPI(
    title="Контур – интерфейс и слой доступа к данным",
    version="1.0.0",
    lifespan=lifespan,
    docs_url=None,
    redoc_url=None,
)


@app.middleware("http")
async def security_headers(request, call_next):
    if request.method not in ["GET", "HEAD", "OPTIONS"]:
        origin = request.headers.get("origin")
        if origin and origin != str(request.base_url).rstrip("/"):
            return JSONResponse({"detail": "Недопустимый источник запроса"}, 403)
    response = await call_next(request)
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Referrer-Policy"] = "same-origin"
    response.headers["Content-Security-Policy"] = (
        "default-src 'self'; img-src 'self' data:; style-src 'self' 'unsafe-inline'; script-src 'self'; frame-ancestors 'none'; form-action 'self'"
    )
    if request.url.path.startswith("/api/"):
        response.headers["Cache-Control"] = "no-store"
    return response


@app.exception_handler(psycopg.Error)
async def database_error(request, error):
    if error.sqlstate == "23P01":
        message, status = "Номер уже занят на выбранные даты", 409
    elif error.sqlstate == "23505":
        message, status = "Такая запись уже существует; повторная операция отклонена", 409
    elif error.sqlstate == "23503":
        message, status = "Связанная запись не найдена", 400
    elif error.sqlstate in ["40001", "40P01", "55P03"]:
        message, status = "Запись изменяется другим пользователем. Повторите действие", 409
    elif error.sqlstate in ["P0001", "23514"]:
        message, status = (error.diag.message_primary or "Нарушено правило данных")[:240], 409
    else:
        logging.error("Database request failed: %s", type(error).__name__)
        message, status = "Не удалось выполнить операцию с базой данных", 503
    return JSONResponse({"detail": message}, status)


def current(repo, request, write=False):
    user = session_user(repo, request.cookies.get("contour_session"))
    if write and not hmac.compare_digest(request.headers.get("X-CSRF-Token", ""), user["csrf"]):
        fail("Проверка безопасности запроса не пройдена. Обновите страницу", 403)
    return user


@app.get("/api/health")
def health():
    with transaction(readonly=True) as repo:
        return {
            "status": "ok",
            "database": repo.scalar("SELECT current_database()"),
            "schema": "hotel_labs",
            "tables": repo.scalar(
                "SELECT count(*) FROM information_schema.tables WHERE table_schema='hotel_labs' AND table_type='BASE TABLE'"
            ),
            "views": repo.scalar(
                "SELECT count(*) FROM information_schema.views WHERE table_schema='hotel_labs'"
            ),
        }


@app.post("/api/auth/login")
def login(body: Login, request: Request, response: Response):
    key = (request.client.host, body.email.strip().lower())
    now = monotonic()
    while failures[key] and failures[key][0] < now - 60:
        failures[key].popleft()
    if len(failures[key]) >= 8:
        fail("Слишком много попыток. Повторите через минуту", 429)
    with transaction() as repo:
        try:
            user = authenticate(repo, body.email, body.password)
        except HTTPException:
            failures[key].append(now)
            raise
        failures.pop(key, None)
        old = request.cookies.get("contour_session")
        if old:
            repo.execute(
                "UPDATE app_security.sessions SET revoked_at=now() WHERE token_hash=%s",
                (token_hash(old),),
            )
        token, csrf = create_session(repo, user["user_id"])
        result = {"account": account_dto(repo, user), "csrf": csrf}
    response.set_cookie(
        "contour_session",
        token,
        max_age=SESSION_HOURS * 3600,
        httponly=True,
        secure=COOKIE_SECURE,
        samesite="strict",
        path="/",
    )
    return result


@app.post("/api/auth/register", status_code=201)
def register(body: Registration, response: Response):
    if len(body.name.strip()) < 3:
        fail("Укажите имя длиной от 3 символов")
    if not body.consent or body.password != body.repeat or len(body.password) < 8:
        fail("Проверьте согласие и совпадение паролей (от 8 символов)")
    with transaction() as repo:
        uid = repo.scalar(
            "INSERT INTO users(full_name,email,phone,password_hash) VALUES(%s,%s,%s,%s) RETURNING user_id",
            (
                body.name.strip(),
                email(body.email),
                body.phone.strip(),
                passwords.hash(body.password),
            ),
        )
        repo.actor(uid)
        repo.execute("INSERT INTO role_assignments(user_id,role_code) VALUES(%s,'GUEST')", (uid,))

        user = get_user(repo, uid)
        token, csrf = create_session(repo, uid)
        result = {"account": account_dto(repo, user), "csrf": csrf}
    response.set_cookie(
        "contour_session",
        token,
        max_age=SESSION_HOURS * 3600,
        httponly=True,
        secure=COOKIE_SECURE,
        samesite="strict",
        path="/",
    )
    return result


@app.get("/api/auth/me")
def me(request: Request):
    with transaction(readonly=True) as repo:
        user = current(repo, request)
        return {"account": account_dto(repo, user), "csrf": user["csrf"]}


@app.post("/api/auth/logout")
def logout(request: Request, response: Response):
    with transaction() as repo:
        current(repo, request, True)
        repo.execute(
            "UPDATE app_security.sessions SET revoked_at=now() WHERE token_hash=%s",
            (token_hash(request.cookies["contour_session"]),),
        )
    response.delete_cookie("contour_session", path="/")
    return {"message": "Вы вышли из системы"}


@app.get("/api/state")
def state(request: Request):
    with transaction(readonly=True) as repo:
        user = current(repo, request)
        return {"state": snapshot(repo, user, preview), "account": account_dto(repo, user)}


@app.post("/api/commands/{action}")
def command(action: str, body: Command, request: Request):
    with transaction() as repo:
        user = current(repo, request, True)
        result = execute_command(repo, user, action, body.id, body.data, body.request_id)
    if result.get("_error"):
        return JSONResponse(
            jsonable_encoder({"detail": result["_error"], "audit": result["audit"]}), 409
        )
    # Запись уже подтверждена. Ошибка чтения не должна сообщать, что операция не выполнена.
    try:
        with transaction(readonly=True) as repo:
            user = current(repo, request)
            return {
                **result,
                "requestId": str(body.request_id),
                "state": snapshot(repo, user, preview),
                "account": account_dto(repo, user),
            }
    except Exception as error:
        logging.error("Command committed; state refresh failed: %s", type(error).__name__)
        return {**result, "requestId": str(body.request_id), "refreshRequired": True}


@app.post("/api/audits/{day_id}/check")
def check_audit(day_id: str, body: Command, request: Request):
    with transaction() as repo:
        user = current(repo, request, True)
        require_role(user, "accountant")
        repo.actor(user["user_id"])
        _, result = record_check(repo, user, day_id, body.data.get("actualCash"))
        return result


@app.get("/api/reports")
def reports(start: str, end: str, request: Request):
    # Правая граница интерфейсного периода включительна.

    try:
        first, last = date.fromisoformat(start), date.fromisoformat(end)
        if not 0 <= (last - first).days <= 366:
            raise ValueError()
    except ValueError:
        fail("Проверьте период отчёта")
    with transaction(readonly=True) as repo:
        user = current(repo, request)
        require_role(user, "manager", "network")
        return {"hotels": report(repo, user, first, last), "start": first, "end": last}


app.mount("/assets", StaticFiles(directory=ROOT / "assets"), name="assets")


@app.get("/")
@app.get("/index.html")
def index():
    return FileResponse(ROOT / "index.html")


if __name__ == "__main__":
    uvicorn.run(app, host=HOST, port=PORT, access_log=False)
