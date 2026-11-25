"""Local Web demo. Workflows and durable state live in the shared application service."""

import asyncio
import json
import logging
from pathlib import Path
from typing import Literal

from pydantic import Field, ValidationError
from starlette.applications import Starlette
from starlette.middleware import Middleware
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.middleware.trustedhost import TrustedHostMiddleware
from starlette.requests import Request
from starlette.responses import FileResponse, JSONResponse
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles

from it_helpdesk.accounts import ADMIN, USERNAME_PATTERN, Accounts
from it_helpdesk.config import Settings
from it_helpdesk.contracts import DomainError, StrictModel
from it_helpdesk.helpdesk import AskRequest, Helpdesk
from it_helpdesk.services import BusinessService
from it_helpdesk.storage import TaskStore, initialize_databases
from it_helpdesk.task_memory import MAX_QUESTION_CHARS
from it_helpdesk.vpn_followup import DEMO_QUESTION, RECONNECT, RECOVERED
from it_helpdesk.web_auth import COOKIE, SESSION_SECONDS, AccountCreation, DemoSessions, Login

ASSETS = Path(__file__).with_name("web_assets")
ASK_TIMEOUT_SECONDS = 240
log = logging.getLogger(__name__)


class Confirmation(StrictModel):
    draft_id: str = Field(pattern=r"^draft_[a-f0-9]{32}$")
    simulate_lost_reply: bool = False


class AccountSelection(StrictModel):
    user: str = Field(pattern=USERNAME_PATTERN, max_length=32)


class AccountStatus(AccountSelection):
    active: bool = Field(strict=True)


class Regeneration(StrictModel):
    turn_id: int = Field(strict=True, ge=1, le=2**63 - 1)
    latest_turn_id: int | None = Field(default=None, strict=True, ge=1, le=2**63 - 1)
    question: str | None = Field(default=None, min_length=1, max_length=MAX_QUESTION_CHARS)


async def read_json(request: Request):
    origin = request.headers.get("origin")
    if origin and origin != f"{request.url.scheme}://{request.url.netloc}":
        raise DomainError("ORIGIN_NOT_ALLOWED")
    if request.headers.get("content-type", "").split(";", 1)[0].strip() != "application/json":
        raise DomainError("JSON_REQUIRED")
    try:
        return await request.json()
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise DomainError("INVALID_REQUEST") from exc


async def web_errors(request, call_next):
    try:
        response = await call_next(request)
    except Exception as exc:
        # Keep provider error text and user payloads out of the HTTP body and server logs.
        log.warning("Web request failed (%s)", type(exc).__name__)
        response = JSONResponse({"error_code": "REQUEST_FAILED"}, status_code=503)
    if request.url.path.startswith("/api/"):
        response.headers["Cache-Control"] = "no-store"
    return response


def create_app(settings: Settings, *, backend: Literal["fake", "live"] | None = None, allow_faults=False):
    settings.initialize()
    initialize_databases(settings.app_data_dir)
    accounts = Accounts(settings.app_data_dir)
    sessions = DemoSessions(
        accounts,
        admin=settings.demo_admin_password.get_secret_value(),
        alice=settings.demo_alice_password.get_secret_value(),
        bob=settings.demo_bob_password.get_secret_value(),
    )

    def require_user(request):
        user = sessions.user(request.cookies.get(COOKIE))
        if user is None:
            raise DomainError("LOGIN_REQUIRED")
        return user

    def require_member(request):
        user = require_user(request)
        if user == ADMIN:
            raise DomainError("MEMBER_REQUIRED")
        return user

    def service(request):
        return Helpdesk(settings, require_member(request))

    def require_admin(request):
        if require_user(request) != ADMIN:
            raise DomainError("ADMIN_REQUIRED")

    mode = backend or ("live" if settings.model_configured else "fake")

    async def home(request):
        return FileResponse(ASSETS / "index.html")

    async def session(request):
        user = sessions.user(request.cookies.get(COOKIE))
        return JSONResponse({"login_enabled": sessions.enabled, "user": user, "admin": user == ADMIN})

    async def login(request):
        payload = Login.model_validate(await read_json(request))
        version = await asyncio.to_thread(sessions.verify, payload)
        token = sessions.start(payload.user, version, request.cookies.get(COOKIE))
        response = JSONResponse({"user": payload.user})
        response.set_cookie(
            COOKIE,
            token,
            max_age=SESSION_SECONDS,
            httponly=True,
            samesite="strict",
            secure=request.url.scheme == "https",
        )
        return response

    async def logout(request):
        await read_json(request)
        sessions.end(request.cookies.get(COOKIE))
        response = JSONResponse({"ok": True})
        response.delete_cookie(COOKIE)
        return response

    async def manage_accounts(request):
        require_admin(request)
        if request.method == "POST":
            payload = AccountCreation.model_validate(await read_json(request))
            await asyncio.to_thread(accounts.create, payload.user, payload.password.get_secret_value())
            return JSONResponse({"user": payload.user, "active": True}, status_code=201)
        return JSONResponse({"accounts": await asyncio.to_thread(accounts.list)})

    async def deactivate_account(request):
        require_admin(request)
        payload = AccountSelection.model_validate(await read_json(request))
        await asyncio.to_thread(accounts.set_active, payload.user, False)
        return JSONResponse({"user": payload.user, "active": False})

    async def set_account_status(request):
        require_admin(request)
        payload = AccountStatus.model_validate(await read_json(request))
        await asyncio.to_thread(accounts.set_active, payload.user, payload.active)
        return JSONResponse(payload.model_dump())

    def load_account_details(user):
        account = accounts.get(user)
        if account is None:
            raise DomainError("ACCOUNT_NOT_FOUND")
        return {
            "user": user,
            "active": bool(account["active"]),
            "admin": user == ADMIN,
            "questions": TaskStore(settings.app_data_dir).recent_questions(user),
        }

    async def account_details(request):
        require_admin(request)
        return JSONResponse(await asyncio.to_thread(load_account_details, request.path_params["user"]))

    async def tasks(request):
        helpdesk = service(request)
        if request.method == "POST":
            await read_json(request)
            return JSONResponse(helpdesk.new_task(), status_code=201)
        return JSONResponse(
            {
                "tasks": helpdesk.tasks(),
                "backend": mode,
                "demo_faults": allow_faults,
                "vpn_demo": {"question": DEMO_QUESTION, "reconnect_step": RECONNECT, "recovered": RECOVERED},
            }
        )

    def ticket_service(request):
        return BusinessService(settings.app_data_dir, require_member(request))

    async def tickets(request):
        business = ticket_service(request)
        rows = await asyncio.to_thread(business.list_tickets)
        return JSONResponse(
            {
                "tickets": [
                    {
                        "ticket_id": row["ticket_id"],
                        "status": row["status"],
                        "title": row["payload"]["title"],
                        "category": row["payload"]["category"],
                    }
                    for row in rows
                ]
            }
        )

    async def ticket(request):
        business = ticket_service(request)
        return JSONResponse(await asyncio.to_thread(business.get_ticket, request.path_params["ticket_id"]))

    async def task(request):
        helpdesk = service(request)
        return JSONResponse(helpdesk.task(request.path_params["task_id"], history=True))

    async def answer_response(operation):
        try:
            async with asyncio.timeout(ASK_TIMEOUT_SECONDS):
                return JSONResponse(await operation)
        except TimeoutError as exc:
            raise DomainError("TASK_TIMEOUT") from exc

    async def ask(request):
        helpdesk = service(request)
        payload = AskRequest.model_validate(await read_json(request))
        return await answer_response(helpdesk.ask(request.path_params["task_id"], payload, backend=mode))

    async def regenerate(request):
        helpdesk = service(request)
        payload = Regeneration.model_validate(await read_json(request))
        return await answer_response(
            helpdesk.regenerate(
                request.path_params["task_id"],
                payload.turn_id,
                backend=mode,
                question=payload.question,
                latest_turn_id=payload.latest_turn_id,
            )
        )

    async def confirm(request):
        helpdesk = service(request)
        payload = Confirmation.model_validate(await read_json(request))
        if payload.simulate_lost_reply and not allow_faults:
            raise DomainError("DEMO_FAULT_DISABLED")
        result = await helpdesk.write(
            request.path_params["task_id"],
            draft_id=payload.draft_id,
            fault="after-commit" if payload.simulate_lost_reply else None,
        )
        return JSONResponse(result, status_code=200 if result["result"]["ok"] else 409)

    async def resume(request):
        helpdesk = service(request)
        await read_json(request)
        result = await helpdesk.write(request.path_params["task_id"])
        return JSONResponse(result, status_code=200 if result["result"]["ok"] else 409)

    async def domain_error(request, exc):
        statuses = {
            "ORIGIN_NOT_ALLOWED": 403,
            "LOGIN_REQUIRED": 401,
            "INVALID_CREDENTIALS": 401,
            "ADMIN_REQUIRED": 403,
            "MEMBER_REQUIRED": 403,
            "ACCOUNT_INACTIVE": 401,
            "ACCOUNT_NOT_FOUND": 404,
            "LOGIN_DISABLED": 404,
            "NOT_FOUND_OR_FORBIDDEN": 404,
            "JSON_REQUIRED": 415,
            "INVALID_REQUEST": 422,
            "MODEL_BUDGET_EXHAUSTED": 503,
            "TASK_TIMEOUT": 504,
        }
        return JSONResponse(
            {"error_code": exc.code, "retryable": exc.retryable}, status_code=statuses.get(exc.code, 409)
        )

    async def validation_error(request, exc):
        return JSONResponse({"error_code": "INVALID_REQUEST"}, status_code=422)

    return Starlette(
        routes=[
            Route("/", home),
            Route("/api/session", session),
            Route("/api/session/login", login, methods=["POST"]),
            Route("/api/session/logout", logout, methods=["POST"]),
            Route("/api/admin/accounts", manage_accounts, methods=["GET", "POST"]),
            Route("/api/admin/accounts/deactivate", deactivate_account, methods=["POST"]),
            Route("/api/admin/accounts/status", set_account_status, methods=["POST"]),
            Route("/api/admin/accounts/{user}", account_details),
            Route("/api/tasks", tasks, methods=["GET", "POST"]),
            Route("/api/tasks/{task_id}", task),
            Route("/api/tasks/{task_id}/ask", ask, methods=["POST"]),
            Route("/api/tasks/{task_id}/regenerate", regenerate, methods=["POST"]),
            Route("/api/tasks/{task_id}/confirm", confirm, methods=["POST"]),
            Route("/api/tasks/{task_id}/resume", resume, methods=["POST"]),
            Route("/api/tickets", tickets),
            Route("/api/tickets/{ticket_id}", ticket),
            Mount("/assets", StaticFiles(directory=ASSETS)),
        ],
        middleware=[
            Middleware(TrustedHostMiddleware, allowed_hosts=["localhost", "127.0.0.1"]),
            Middleware(BaseHTTPMiddleware, dispatch=web_errors),
        ],
        exception_handlers={
            DomainError: domain_error,
            ValidationError: validation_error,
        },
    )
