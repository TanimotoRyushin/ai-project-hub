import logging
import secrets
from threading import Event, Thread
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from datetime import date
from typing import Annotated, Literal, TypeVar
from uuid import UUID, uuid4

from fastapi import Body, Depends, FastAPI, Header, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, RedirectResponse
from fastmcp import FastMCP
from fastmcp.server.auth.providers.jwt import StaticTokenVerifier
from fastmcp.server.dependencies import get_access_token
from starlette.middleware.trustedhost import TrustedHostMiddleware
from urllib.parse import urlsplit

from . import assets, integrity, knowledge, recurring
from .config import Config, read_secret
from .jobs import JobKind, JobRequest, verify as verify_job
from starlette.concurrency import run_in_threadpool
from .google import fingerprint
from .sheets_auth import SESSION_TTL, SheetsAuth, unauthenticated
from .demo import DEMO_USER, DemoStorage
from .models import CreateWorkspace, HubError, Principal, StorageUnavailable, User
from .oauth import STATE_TTL, OAuthStorage
from .password import FirebasePasswords, PasswordLogin, PasswordReset
from .service import WorkspaceService
from .mcp_tools import register as register_tools, tool_error
from .bulk import BulkCommit, BulkPreview
from .custom_fields import CreateField, FieldType, PatchField
from .imports import ImportedTask
from .reports import EditReport, Kind, LogTime, SaveReport
from .dashboard import Dashboard
from .dependencies import CreateDependency, Direction
from .projects import CreateProject, PatchProject, Status
from .tasks import CreateTask, PatchTask, TaskAction, WorkspaceSettings
from .tags import CreateTag, PatchTag, Row

T = TypeVar("T")
SCHEDULE_SECONDS = 3600
logger = logging.getLogger("hub")


def payload(data: T) -> dict[str, T]:
    return {"data": data}


def build_api(
    config: Config, service: WorkspaceService, verify: Callable[[str], str] | None = None,
    oauth: OAuthStorage | None = None, demo: DemoStorage | None = None,
    verify_account: Callable[[str], None] | None = None,
    passwords: FirebasePasswords | None = None, sheets_auth: SheetsAuth | None = None,
    mcp_user: Callable[[], User] | None = None, scheduler: Callable[[], None] | None = None,
) -> FastAPI:
    job_secret = read_secret(config.job_secret_path) if config.job_secret_path else ""
    mcp_app = None
    # Demo: fixed demo user. Local Google mode: a personal token file, the installation Owner, loopback only.
    mcp_token = config.demo_mcp_token if config.mode == "demo" else (
        read_secret(config.local_mcp_token_file) if config.local_mcp_token_file else "")
    if mcp_token and (config.mode == "demo" or mcp_user is not None):
        verifier = StaticTokenVerifier({mcp_token: {
            "client_id": "hub-local", "scopes": ["hub.read", "hub.write", "hub.admin"],
        }})
        mcp = FastMCP("AI Project Hub", auth=verifier, mask_error_details=True)

        def mcp_principal() -> Principal:
            token = get_access_token()
            if token is None:
                raise tool_error("unauthenticated", "認証してください")
            try:
                user = DEMO_USER if mcp_user is None else mcp_user()
            except HubError as exc:
                raise tool_error(exc.code, exc.message) from None
            except StorageUnavailable:
                raise tool_error("retry_later", "保存先に接続できません") from None
            return Principal(
                environment=config.environment, user=user, source="mcp", scopes=frozenset(token.scopes),
            )

        register_tools(mcp, service, mcp_principal)

        mcp_app = mcp.http_app(
            path="/mcp", stateless_http=True, json_response=True,
            allowed_hosts=["localhost", "127.0.0.1", "[::1]"], allowed_origins=[config.base_url],
        )

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        stop = Event()
        worker = None
        if scheduler is not None:
            def loop() -> None:
                # First run shortly after start, then hourly. Each run is idempotent per local date.
                while not stop.wait(5 if worker_runs[0] == 0 else SCHEDULE_SECONDS):
                    worker_runs[0] += 1
                    try:
                        scheduler()
                    except Exception as exc:  # keep the API alive; details may contain upstream text
                        logger.warning("scheduled job failed: %s", type(exc).__name__)
            worker_runs = [0]
            worker = Thread(target=loop, name="hub-scheduler", daemon=True)
            worker.start()
        try:
            if mcp_app is None:
                yield
            else:
                async with mcp_app.lifespan(mcp_app):
                    yield
        finally:
            stop.set()
            if worker is not None:
                worker.join(timeout=5)

    app = FastAPI(
        title="AI Project Hub", lifespan=lifespan,
        docs_url=None, redoc_url=None, openapi_url=None,
    )
    hosts = [urlsplit(config.base_url).hostname or "localhost", "localhost", "127.0.0.1", "[::1]", "backend"]
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=hosts)

    def error(code: str, status: int, message: str, retry_after: int | None = None) -> JSONResponse:
        headers = {"Cache-Control": "no-store"}
        if status == 401 and sheets_auth is None:
            headers["WWW-Authenticate"] = "Bearer"
        if status == 503:
            headers["Retry-After"] = "5"
        if retry_after is not None:
            headers["Retry-After"] = str(retry_after)
        return JSONResponse(
            {"error": {"code": code, "message": message, "request_id": str(uuid4())}},
            status_code=status, headers=headers,
        )

    @app.exception_handler(HubError)
    def hub_error(_: Request, exc: HubError) -> JSONResponse:
        return error(exc.code, exc.status, exc.message, exc.retry_after)

    @app.exception_handler(RequestValidationError)
    def invalid_input(_: Request, exc: RequestValidationError) -> JSONResponse:
        return error("invalid_input", 422, "入力内容を確認してください")

    @app.exception_handler(StorageUnavailable)
    def storage_error(_: Request, exc: StorageUnavailable) -> JSONResponse:
        return error("storage_unavailable", 503, "保存結果を確認できませんでした")

    @app.middleware("http")
    async def no_cache(request: Request, call_next: Callable) -> object:
        response = await call_next(request)
        if request.url.path.startswith("/api/"):
            response.headers["Cache-Control"] = "no-store"
        return response

    def resolve_user(uid: str) -> User:
        user = service.registry.user_for_uid(uid)
        if user is None or not user.active:
            raise HubError("unauthenticated", 401, "認証してください")
        return user

    session_cookie = "__Host-hub_session" if config.is_https else "hub_session"

    def check_origin(request: Request) -> None:
        if request.headers.get("origin") != config.base_url:
            raise HubError("forbidden", 403, "アプリの画面から操作してください")

    def login_peer(request: Request) -> str:
        check_origin(request)
        return request.client.host if request.client else "unknown"

    def check_session(request: Request, auth: SheetsAuth) -> str:
        if request.method != "GET":
            check_origin(request)
        token = request.cookies.get(session_cookie, "")
        session = auth.session(token)
        csrf = request.headers.get("x-csrf-token", "")
        if not csrf.isascii() or not secrets.compare_digest(csrf, session.csrf):
            raise HubError("forbidden", 403, "画面を再読み込みしてください")
        return token

    def credentials(request: Request, authorization: Annotated[str | None, Header()] = None) -> tuple[str, Principal]:
        if sheets_auth is not None:
            token = check_session(request, sheets_auth)
            user = sheets_auth.verify(token)
            return fingerprint(token), Principal(environment=config.environment, user=user, source="rest")
        if verify is None:
            raise unauthenticated()
        scheme, _, token = (authorization or "").partition(" ")
        if scheme.lower() != "bearer" or not token or len(token) > 8192:
            raise HubError("unauthenticated", 401, "認証してください")
        uid = verify(token)
        return uid, Principal(environment=config.environment, user=resolve_user(uid), source="rest")

    def principal(session: Annotated[tuple[str, Principal], Depends(credentials)]) -> Principal:
        return session[1]

    @app.get("/health/live")
    def live() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/health/ready")
    def ready() -> dict[str, str]:
        return {"status": "ready"}

    @app.get("/api/v1/auth/me")
    def me(actor: Annotated[Principal, Depends(principal)]) -> dict[str, User]:
        return payload(actor.user)

    if sheets_auth is not None:
        @app.post("/api/v1/auth/password")
        def sheets_login(data: PasswordLogin, request: Request) -> JSONResponse:
            token, csrf = sheets_auth.login(data, login_peer(request), request.cookies.get(session_cookie, ""))
            response = JSONResponse(payload({"csrf_token": csrf}))
            response.set_cookie(session_cookie, token, max_age=SESSION_TTL, secure=config.is_https,
                                httponly=True, samesite="lax", path="/")
            return response

        @app.get("/api/v1/auth/session")
        def current_session(request: Request) -> dict[str, dict[str, str]]:
            session = sheets_auth.session(request.cookies.get(session_cookie, ""))
            return payload({"csrf_token": session.csrf})

        @app.post("/api/v1/auth/logout")
        def logout(request: Request) -> JSONResponse:
            sheets_auth.logout(check_session(request, sheets_auth))
            response = JSONResponse(payload({"logged_out": True}))
            response.delete_cookie(session_cookie, path="/", secure=config.is_https, httponly=True, samesite="lax")
            return response

    elif passwords is not None:
        @app.post("/api/v1/auth/password")
        def password_login(data: PasswordLogin, request: Request) -> dict[str, str]:
            return {"custom_token": passwords.login(data, login_peer(request))}

        @app.post("/api/v1/auth/password-reset", status_code=202)
        def password_reset(data: PasswordReset, request: Request) -> dict[str, bool]:
            passwords.reset(data, login_peer(request))
            return {"accepted": True}

    @app.get("/api/v1/workspaces")
    def list_workspaces_rest(actor: Annotated[Principal, Depends(principal)]) -> dict[str, object]:
        return {"data": service.list(actor), "next_cursor": None}

    @app.post("/api/v1/workspaces", status_code=202)
    def create_workspace_rest(
        data: CreateWorkspace, actor: Annotated[Principal, Depends(principal)],
        idempotency_key: Annotated[str | None, Header()] = None,
    ) -> dict[str, object]:
        validate_key(idempotency_key)
        assert idempotency_key is not None
        return payload(service.create(actor, data, idempotency_key).public())

    @app.get("/api/v1/workspaces/{workspace_id}")
    def get_workspace(workspace_id: UUID, actor: Annotated[Principal, Depends(principal)]) -> dict[str, object]:
        return payload(service.get(actor, workspace_id))

    @app.get("/api/v1/workspaces/{workspace_id}/operations/{operation_id}")
    def get_operation(
        workspace_id: UUID, operation_id: UUID, actor: Annotated[Principal, Depends(principal)],
    ) -> dict[str, object]:
        return payload(service.operation(actor, workspace_id, operation_id).public())

    @app.get("/api/v1/workspaces/{workspace_id}/initialization")
    def initialization(
        workspace_id: UUID, actor: Annotated[Principal, Depends(principal)],
    ) -> dict[str, object]:
        return payload(service.initialization(actor, workspace_id).public())

    @app.post("/api/v1/workspaces/{workspace_id}/operations/{operation_id}/resume")
    def resume(
        workspace_id: UUID, operation_id: UUID, actor: Annotated[Principal, Depends(principal)],
    ) -> dict[str, object]:
        return payload(service.resume(actor, workspace_id, operation_id).public())

    @app.get("/api/v1/workspaces/{workspace_id}/dashboard")
    def dashboard(workspace_id: UUID, actor: Annotated[Principal, Depends(principal)]) -> dict[str, Dashboard]:
        return payload(service.dashboard(actor, workspace_id))

    @app.get("/api/v1/workspaces/{workspace_id}/settings")
    def settings(workspace_id: UUID, actor: Annotated[Principal, Depends(principal)]) -> dict[str, WorkspaceSettings]:
        return payload(service.settings(actor, workspace_id))

    tasks_path = "/api/v1/workspaces/{workspace_id}/tasks"

    projects_path = "/api/v1/workspaces/{workspace_id}/projects"

    @app.post(projects_path, status_code=201)
    def create_project(workspace_id: UUID, data: CreateProject, actor: Annotated[Principal, Depends(principal)],
                       idempotency_key: Annotated[str | None, Header()] = None) -> dict[str, object]:
        validate_key(idempotency_key)
        return payload(service.save_project(actor, workspace_id, data, key=idempotency_key))

    @app.get(projects_path)
    def list_projects(workspace_id: UUID, actor: Annotated[Principal, Depends(principal)], status: Status | None = None,
                      q: str = "", archived: bool = False, limit: Annotated[int, Query(ge=1, le=100)] = 25,
                      cursor: str | None = None) -> dict[str, object]:
        return service.list_records(actor, workspace_id, "Projects", q, archived,
                                    {"status": status} if status else {}, limit, cursor)

    @app.get(projects_path + "/{project_id}")
    def get_project(workspace_id: UUID, project_id: UUID, actor: Annotated[Principal, Depends(principal)]) -> dict[str, object]:
        return payload(service.project(actor, workspace_id, project_id))

    @app.patch(projects_path + "/{project_id}")
    def patch_project(workspace_id: UUID, project_id: UUID, data: PatchProject, actor: Annotated[Principal, Depends(principal)],
                      if_match: Annotated[str | None, Header()] = None) -> dict[str, object]:
        return payload(service.save_project(actor, workspace_id, data, project_id=project_id, match=if_match))

    @app.get(tasks_path)
    def list_tasks(workspace_id: UUID, actor: Annotated[Principal, Depends(principal)], q: str = "",
                   archived: bool = False, project_id: UUID | None = None, parent_id: UUID | None = None,
                   status_key: str | None = None, priority_key: str | None = None, ready: bool | None = None,
                   due_from: date | None = None, due_to: date | None = None, completed: bool | None = None,
                   tag_ids: Annotated[list[UUID] | None, Query(max_length=100)] = None,
                   limit: Annotated[int, Query(ge=1, le=100)] = 25, cursor: str | None = None) -> dict[str, object]:
        filters = {k: v for k, v in {"project_id": str(project_id) if project_id else None,
                   "parent_id": str(parent_id) if parent_id else None, "status_key": status_key,
                   "priority_key": priority_key, "ready": ready, "completed": completed}.items() if v is not None}
        return service.list_records(actor, workspace_id, "Tasks", q, archived, filters, limit, cursor,
                                    tuple(sorted({str(tag) for tag in tag_ids or []})), due_from, due_to)

    @app.post(tasks_path, status_code=201)
    def create_task(workspace_id: UUID, data: CreateTask, actor: Annotated[Principal, Depends(principal)],
                    idempotency_key: Annotated[str | None, Header()] = None) -> dict[str, object]:
        validate_key(idempotency_key)
        return payload(service.save_task(actor, workspace_id, data, key=idempotency_key))

    work_base = "/api/v1/workspaces/{workspace_id}"

    @app.get(work_base + "/task-options")
    def task_options(workspace_id: UUID, actor: Annotated[Principal, Depends(principal)]) -> dict[str, object]:
        return payload(service.task_options(actor, workspace_id))

    @app.post(tasks_path + "/import/preview")
    def preview_import(workspace_id: UUID, content: Annotated[str, Body()],
                       actor: Annotated[Principal, Depends(principal)]) -> dict[str, object]:
        return payload(service.preview_import(actor, workspace_id, content))

    @app.post(tasks_path + "/import")
    def import_tasks(workspace_id: UUID, data: dict[str, ImportedTask],
                     actor: Annotated[Principal, Depends(principal)]) -> dict[str, object]:
        return payload(service.import_tasks(actor, workspace_id, data))


    @app.get(work_base + "/reports/context")
    def report_context(workspace_id: UUID, kind: Kind, start_date: date,
                       actor: Annotated[Principal, Depends(principal)]) -> dict[str, object]:
        return payload(service.report_context(actor, workspace_id, kind, start_date))

    @app.patch(work_base + "/reports/{report_id}")
    def edit_report(workspace_id: UUID, report_id: UUID, data: EditReport,
                    actor: Annotated[Principal, Depends(principal)],
                    if_match: Annotated[str | None, Header()] = None) -> dict[str, Row]:
        return payload(service.edit_report(actor, workspace_id, report_id, data, if_match))

    @app.get(work_base + "/reports")
    def list_reports(workspace_id: UUID, actor: Annotated[Principal, Depends(principal)], kind: Kind | None = None,
                     start_date: date | None = None, end_date: date | None = None,
                     limit: Annotated[int, Query(ge=1, le=100)] = 25, cursor: str | None = None) -> dict[str, object]:
        return service.reports_filtered(actor, workspace_id, kind, start_date, end_date, limit, cursor)

    @app.post(work_base + "/reports", status_code=201)
    def create_reports(workspace_id: UUID, data: SaveReport, actor: Annotated[Principal, Depends(principal)],
                    idempotency_key: Annotated[str | None, Header()] = None) -> dict[str, object]:
        validate_key(idempotency_key)
        assert idempotency_key is not None
        return payload(service.save_work(actor, workspace_id, data, idempotency_key))

    @app.get(work_base + "/time-entries")
    def list_entries(workspace_id: UUID, actor: Annotated[Principal, Depends(principal)],
                     start_date: date | None = None, end_date: date | None = None, project_id: UUID | None = None,
                     task_id: UUID | None = None, user_id: UUID | None = None,
                     limit: Annotated[int, Query(ge=1, le=100)] = 25, cursor: str | None = None) -> dict[str, object]:
        return service.time_entries(actor, workspace_id, start_date, end_date, project_id, task_id, user_id,
                                    limit, cursor)

    @app.post(work_base + "/time-entries", status_code=201)
    def create_entries(workspace_id: UUID, data: LogTime, actor: Annotated[Principal, Depends(principal)],
                    idempotency_key: Annotated[str | None, Header()] = None) -> dict[str, object]:
        validate_key(idempotency_key)
        assert idempotency_key is not None
        return payload(service.save_work(actor, workspace_id, data, idempotency_key))

    @app.post(tasks_path + "/bulk/preview")
    def preview_tasks(workspace_id: UUID, data: BulkPreview, actor: Annotated[Principal, Depends(principal)],
                      idempotency_key: Annotated[str | None, Header()] = None) -> dict[str, object]:
        validate_key(idempotency_key)
        assert idempotency_key is not None
        return payload(service.preview_tasks(actor, workspace_id, data, idempotency_key))

    @app.post(tasks_path + "/bulk/commit")
    def commit_tasks(workspace_id: UUID, data: BulkCommit, actor: Annotated[Principal, Depends(principal)],
                     idempotency_key: Annotated[str | None, Header()] = None) -> dict[str, object]:
        validate_key(idempotency_key)
        assert idempotency_key is not None
        return payload(service.commit_tasks(actor, workspace_id, data.preview_token, idempotency_key))

    @app.get(tasks_path + "/{task_id}")
    def get_task(workspace_id: UUID, task_id: UUID, actor: Annotated[Principal, Depends(principal)]) -> dict[str, object]:
        return payload(service.task(actor, workspace_id, task_id))

    @app.patch(tasks_path + "/{task_id}")
    def patch_task(workspace_id: UUID, task_id: UUID, data: PatchTask, actor: Annotated[Principal, Depends(principal)],
                   if_match: Annotated[str | None, Header()] = None) -> dict[str, object]:
        return payload(service.save_task(actor, workspace_id, data, task_id=task_id, match=if_match))

    @app.post(tasks_path + "/{task_id}/{action}")
    def change_task_state(
        workspace_id: UUID, task_id: UUID, action: TaskAction, actor: Annotated[Principal, Depends(principal)],
        if_match: Annotated[str | None, Header()] = None,
        idempotency_key: Annotated[str | None, Header()] = None,
        body: dict[str, object] | None = None,
    ) -> dict[str, object]:
        validate_key(idempotency_key)
        if body:
            raise HubError("invalid_input", 422, "状態変更には本文を指定しないでください")
        return payload(service.save_task(actor, workspace_id, action, key=idempotency_key,
                                         task_id=task_id, match=if_match))

    dependency_path = "/api/v1/workspaces/{workspace_id}/task-dependencies"

    @app.post(dependency_path, status_code=201)
    def add_dependency(workspace_id: UUID, data: CreateDependency, actor: Annotated[Principal, Depends(principal)],
                       idempotency_key: Annotated[str | None, Header()] = None) -> dict[str, Row]:
        validate_key(idempotency_key)
        return payload(service.save_dependency(actor, workspace_id, data, key=idempotency_key))

    @app.get(dependency_path)
    def list_dependencies(workspace_id: UUID, actor: Annotated[Principal, Depends(principal)],
                          task_id: UUID | None = None, direction: Direction = "both",
                          limit: Annotated[int, Query(ge=1, le=100)] = 25, cursor: str | None = None) -> dict[str, object]:
        return service.dependencies(actor, workspace_id, task_id, direction, limit, cursor)

    @app.delete(dependency_path + "/{dependency_id}")
    def remove_dependency(workspace_id: UUID, dependency_id: UUID, actor: Annotated[Principal, Depends(principal)],
                          if_match: Annotated[str | None, Header()] = None) -> dict[str, Row]:
        return payload(service.save_dependency(actor, workspace_id, None, dependency_id=dependency_id, match=if_match))

    fields_path = "/api/v1/workspaces/{workspace_id}/custom-fields"

    @app.get(fields_path)
    def list_fields(workspace_id: UUID, actor: Annotated[Principal, Depends(principal)],
                    kind: Annotated[FieldType | None, Query(alias="type")] = None, archived: bool = False,
                    limit: Annotated[int, Query(ge=1, le=100)] = 25, cursor: str | None = None) -> dict[str, object]:
        return service.custom_fields(actor, workspace_id, kind, archived, limit, cursor)

    @app.post(fields_path, status_code=201)
    def create_field(workspace_id: UUID, data: CreateField, actor: Annotated[Principal, Depends(principal)],
                     idempotency_key: Annotated[str | None, Header()] = None) -> dict[str, object]:
        validate_key(idempotency_key)
        return payload(service.save_field(actor, workspace_id, data, key=idempotency_key))

    @app.patch(fields_path + "/{field_id}")
    def patch_field(workspace_id: UUID, field_id: UUID, data: PatchField, actor: Annotated[Principal, Depends(principal)],
                    if_match: Annotated[str | None, Header()] = None) -> dict[str, object]:
        return payload(service.save_field(actor, workspace_id, data, field_id=field_id, match=if_match))

    tags_path = "/api/v1/workspaces/{workspace_id}/tags"

    @app.get(tags_path)
    def list_tags(workspace_id: UUID, actor: Annotated[Principal, Depends(principal)],
                  q: str = "", archived: bool = False, limit: Annotated[int, Query(ge=1, le=100)] = 25,
                  cursor: str | None = None) -> dict[str, object]:
        return service.tags(actor, workspace_id, q, archived, limit, cursor)

    @app.post(tags_path, status_code=201)
    def create_tag(workspace_id: UUID, data: CreateTag, actor: Annotated[Principal, Depends(principal)],
                   idempotency_key: Annotated[str | None, Header()] = None) -> dict[str, Row]:
        validate_key(idempotency_key)
        return payload(service.save_tag(actor, workspace_id, data, key=idempotency_key))

    @app.get(tags_path + "/{tag_id}")
    def get_tag(workspace_id: UUID, tag_id: UUID, actor: Annotated[Principal, Depends(principal)]) -> dict[str, Row]:
        return payload(service.tag(actor, workspace_id, tag_id))

    @app.patch(tags_path + "/{tag_id}")
    def update_tag(workspace_id: UUID, tag_id: UUID, data: PatchTag, actor: Annotated[Principal, Depends(principal)],
                   if_match: Annotated[str | None, Header()] = None) -> dict[str, Row]:
        return payload(service.save_tag(actor, workspace_id, data, tag_id=tag_id, match=if_match))

    # Phase 5: project knowledge ------------------------------------------------
    @app.get(projects_path + "/{project_id}/context")
    def project_context(workspace_id: UUID, project_id: UUID, actor: Annotated[Principal, Depends(principal)],
                        level: knowledge.Level = "standard", limit: Annotated[int, Query(ge=1, le=50)] = 25,
                        max_chars: Annotated[int, Query(ge=500, le=16000)] = 16000) -> dict[str, object]:
        return payload(service.project_context(actor, workspace_id, project_id, level, limit, max_chars))

    @app.get(projects_path + "/{project_id}/instructions")
    def get_instructions(workspace_id: UUID, project_id: UUID,
                         actor: Annotated[Principal, Depends(principal)]) -> dict[str, object]:
        return payload(service.instructions(actor, workspace_id, project_id))

    @app.patch(projects_path + "/{project_id}/instructions")
    def patch_instructions(workspace_id: UUID, project_id: UUID, data: knowledge.EditInstructions,
                           actor: Annotated[Principal, Depends(principal)],
                           if_match: Annotated[str | None, Header()] = None) -> dict[str, object]:
        return payload(service.save_instructions(actor, workspace_id, project_id, data, if_match))

    @app.post(projects_path + "/{project_id}/projection")
    def project_projection(workspace_id: UUID, project_id: UUID,
                           actor: Annotated[Principal, Depends(principal)]) -> dict[str, object]:
        return payload(service.project_projection(actor, workspace_id, project_id))

    decisions_path = work_base + "/decisions"

    @app.get(decisions_path)
    def list_decisions(workspace_id: UUID, project_id: UUID, actor: Annotated[Principal, Depends(principal)],
                       status: knowledge.DecisionStatus | None = None,
                       limit: Annotated[int, Query(ge=1, le=100)] = 25, cursor: str | None = None) -> dict[str, object]:
        return service.decisions(actor, workspace_id, project_id, status, limit, cursor)

    @app.post(decisions_path, status_code=201)
    def create_decision(workspace_id: UUID, data: knowledge.CreateDecision,
                        actor: Annotated[Principal, Depends(principal)],
                        idempotency_key: Annotated[str | None, Header()] = None) -> dict[str, object]:
        validate_key(idempotency_key)
        assert idempotency_key is not None
        return payload(service.save_decision(actor, workspace_id, data, idempotency_key))

    @app.patch(decisions_path + "/{decision_id}")
    def patch_decision(workspace_id: UUID, decision_id: UUID, data: knowledge.PatchDecision,
                       actor: Annotated[Principal, Depends(principal)],
                       if_match: Annotated[str | None, Header()] = None) -> dict[str, object]:
        return payload(service.change_decision(actor, workspace_id, decision_id, data, if_match))

    handoffs_path = work_base + "/handoffs"

    @app.get(handoffs_path)
    def list_handoffs(workspace_id: UUID, project_id: UUID, actor: Annotated[Principal, Depends(principal)],
                      limit: Annotated[int, Query(ge=1, le=100)] = 25, cursor: str | None = None) -> dict[str, object]:
        return service.handoffs(actor, workspace_id, project_id, limit, cursor)

    @app.post(handoffs_path, status_code=201)
    def create_handoff(workspace_id: UUID, data: knowledge.CreateHandoff,
                       actor: Annotated[Principal, Depends(principal)],
                       idempotency_key: Annotated[str | None, Header()] = None) -> dict[str, object]:
        validate_key(idempotency_key)
        assert idempotency_key is not None
        return payload(service.save_handoff(actor, workspace_id, data, idempotency_key))

    links_path = work_base + "/external-links"

    @app.get(links_path)
    def list_links(workspace_id: UUID, project_id: UUID, actor: Annotated[Principal, Depends(principal)],
                   archived: bool = False, limit: Annotated[int, Query(ge=1, le=100)] = 25,
                   cursor: str | None = None) -> dict[str, object]:
        return service.links(actor, workspace_id, project_id, archived, limit, cursor)

    @app.post(links_path, status_code=201)
    def create_link(workspace_id: UUID, data: knowledge.CreateLink, actor: Annotated[Principal, Depends(principal)],
                    idempotency_key: Annotated[str | None, Header()] = None) -> dict[str, object]:
        validate_key(idempotency_key)
        return payload(service.save_link(actor, workspace_id, data, key=idempotency_key))

    @app.patch(links_path + "/{link_id}")
    def patch_link(workspace_id: UUID, link_id: UUID, data: knowledge.PatchLink,
                   actor: Annotated[Principal, Depends(principal)],
                   if_match: Annotated[str | None, Header()] = None) -> dict[str, object]:
        return payload(service.save_link(actor, workspace_id, data, identifier=link_id, match=if_match))

    @app.get(work_base + "/activity-logs")
    def activity_logs(workspace_id: UUID, actor: Annotated[Principal, Depends(principal)], since: str | None = None,
                      project_id: UUID | None = None, entity_type: str | None = None, action: str | None = None,
                      limit: Annotated[int, Query(ge=1, le=100)] = 25, cursor: str | None = None) -> dict[str, object]:
        try:
            moment = integrity.parse_since(since)
        except ValueError:
            raise HubError("invalid_input", 422, "since の日時を確認してください") from None
        return service.activity(actor, workspace_id, moment, project_id, entity_type, action, limit, cursor)

    assets_path = work_base + "/assets"

    @app.get(assets_path)
    def list_assets(workspace_id: UUID, actor: Annotated[Principal, Depends(principal)], project_id: UUID | None = None,
                    q: str = "", availability: assets.Availability | None = None, archived: bool = False,
                    limit: Annotated[int, Query(ge=1, le=100)] = 25, cursor: str | None = None) -> dict[str, object]:
        return service.assets(actor, workspace_id, project_id, q, availability, archived, limit, cursor)

    @app.post(assets_path, status_code=201)
    def create_asset(workspace_id: UUID, data: assets.RegisterAsset | assets.CreateAsset,
                     actor: Annotated[Principal, Depends(principal)],
                     idempotency_key: Annotated[str | None, Header()] = None) -> dict[str, object]:
        validate_key(idempotency_key)
        assert idempotency_key is not None
        return payload(service.save_asset(actor, workspace_id, data, idempotency_key))

    @app.get(assets_path + "/{asset_id}")
    def get_asset(workspace_id: UUID, asset_id: UUID, actor: Annotated[Principal, Depends(principal)]) -> dict[str, object]:
        return payload(service.asset(actor, workspace_id, asset_id))

    @app.patch(assets_path + "/{asset_id}")
    def patch_asset(workspace_id: UUID, asset_id: UUID, data: assets.PatchAsset,
                    actor: Annotated[Principal, Depends(principal)],
                    if_match: Annotated[str | None, Header()] = None) -> dict[str, object]:
        return payload(service.change_asset(actor, workspace_id, asset_id, data, if_match))

    @app.get(assets_path + "/{asset_id}/content")
    def asset_content(workspace_id: UUID, asset_id: UUID, actor: Annotated[Principal, Depends(principal)],
                      offset: Annotated[int, Query(ge=0)] = 0,
                      limit: Annotated[int, Query(ge=1, le=assets.MAX_READ)] = 20000) -> dict[str, object]:
        return payload(service.asset_content(actor, workspace_id, asset_id, offset, limit))

    # Phase 6: recurring tasks, time and reports --------------------------------
    recurring_path = work_base + "/recurring-tasks"

    @app.get(recurring_path)
    def list_recurring(workspace_id: UUID, actor: Annotated[Principal, Depends(principal)], enabled: bool | None = None,
                       limit: Annotated[int, Query(ge=1, le=100)] = 25, cursor: str | None = None) -> dict[str, object]:
        return service.recurring(actor, workspace_id, enabled, limit, cursor)

    @app.post(recurring_path, status_code=201)
    def create_recurring(workspace_id: UUID, data: recurring.CreateRecurring,
                         actor: Annotated[Principal, Depends(principal)],
                         idempotency_key: Annotated[str | None, Header()] = None) -> dict[str, object]:
        validate_key(idempotency_key)
        return payload(service.save_recurring(actor, workspace_id, data, key=idempotency_key))

    @app.post(recurring_path + "/generate")
    def generate_recurring(workspace_id: UUID, actor: Annotated[Principal, Depends(principal)],
                           target_date: date | None = None,
                           idempotency_key: Annotated[str | None, Header()] = None) -> dict[str, object]:
        validate_key(idempotency_key)
        assert idempotency_key is not None
        return payload(service.generate_recurring(actor, workspace_id, target_date, idempotency_key))

    @app.get(recurring_path + "/{recurring_id}")
    def get_recurring(workspace_id: UUID, recurring_id: UUID,
                      actor: Annotated[Principal, Depends(principal)]) -> dict[str, object]:
        return payload(service.recurring_rule(actor, workspace_id, recurring_id))

    @app.patch(recurring_path + "/{recurring_id}")
    def patch_recurring(workspace_id: UUID, recurring_id: UUID, data: recurring.PatchRecurring,
                        actor: Annotated[Principal, Depends(principal)],
                        if_match: Annotated[str | None, Header()] = None) -> dict[str, object]:
        return payload(service.save_recurring(actor, workspace_id, data, identifier=recurring_id, match=if_match))

    @app.get(work_base + "/time-entries/summary")
    def time_summary(workspace_id: UUID, start_date: date, end_date: date,
                     actor: Annotated[Principal, Depends(principal)], group_by: recurring.GroupBy = "day",
                     project_id: UUID | None = None, task_id: UUID | None = None) -> dict[str, object]:
        return payload(service.time_summary(actor, workspace_id, start_date, end_date, group_by, project_id, task_id))

    @app.patch(work_base + "/time-entries/{entry_id}")
    def patch_time(workspace_id: UUID, entry_id: UUID, data: recurring.PatchTime,
                   actor: Annotated[Principal, Depends(principal)],
                   if_match: Annotated[str | None, Header()] = None) -> dict[str, object]:
        return payload(service.edit_time(actor, workspace_id, entry_id, data, if_match))

    @app.get(work_base + "/reports/{report_id}")
    def get_report(workspace_id: UUID, report_id: UUID, actor: Annotated[Principal, Depends(principal)]) -> dict[str, object]:
        return payload(service.report(actor, workspace_id, report_id))

    # Phase 7: integrity and repair --------------------------------------------
    @app.post(work_base + "/reconcile")
    def reconcile(workspace_id: UUID, actor: Annotated[Principal, Depends(principal)], dry_run: bool = True,
                  idempotency_key: Annotated[str | None, Header()] = None) -> dict[str, object]:
        validate_key(idempotency_key)
        assert idempotency_key is not None
        return payload(service.reconcile(actor, workspace_id, dry_run, idempotency_key))

    @app.get(work_base + "/sync-conflicts")
    def list_conflicts(workspace_id: UUID, actor: Annotated[Principal, Depends(principal)],
                       status: Literal["open", "resolved"] | None = "open", entity_type: str | None = None,
                       limit: Annotated[int, Query(ge=1, le=100)] = 25, cursor: str | None = None) -> dict[str, object]:
        return service.conflicts(actor, workspace_id, status, entity_type, limit, cursor)

    @app.get(work_base + "/sync-conflicts/{conflict_id}")
    def get_conflict(workspace_id: UUID, conflict_id: UUID,
                     actor: Annotated[Principal, Depends(principal)]) -> dict[str, object]:
        return payload(service.conflict(actor, workspace_id, conflict_id))

    @app.post(work_base + "/sync-conflicts/{conflict_id}/resolve")
    def resolve_conflict(workspace_id: UUID, conflict_id: UUID, data: integrity.Resolve,
                         actor: Annotated[Principal, Depends(principal)]) -> dict[str, object]:
        return payload(service.resolve_conflict(actor, workspace_id, conflict_id, data))

    if job_secret:
        @app.post("/api/v1/internal/jobs/{kind}")
        async def run_job(kind: JobKind, request: Request,
                          x_hub_timestamp: Annotated[str | None, Header()] = None,
                          x_hub_signature: Annotated[str | None, Header()] = None) -> dict[str, object]:
            body = await request.body()
            try:
                job = JobRequest.model_validate_json(body)
            except ValueError:
                raise HubError("invalid_input", 422, "ジョブの入力を確認してください") from None
            verify_job(job_secret, config.environment, kind, job.workspace_id, x_hub_timestamp, x_hub_signature, body)
            return payload(await run_in_threadpool(service.run_job, job.workspace_id, kind, job.run_id,
                                                   job.target_date))

    callback_path = "/api/v1/auth/storage/callback"
    cookie_name = "hub_oauth_session"

    @app.post("/api/v1/workspaces/{workspace_id}/storage/oauth/start")
    def start_oauth(
        workspace_id: UUID, session: Annotated[tuple[str, Principal], Depends(credentials)],
    ) -> JSONResponse:
        uid, actor = session
        service.owner(actor, workspace_id)
        if demo is not None:
            demo.connected.add(workspace_id)
            return JSONResponse(payload({"connected": True}))
        if oauth is None:
            raise StorageUnavailable()
        url, cookie = oauth.start(uid, workspace_id)
        response = JSONResponse(payload({"authorization_url": url}))
        response.set_cookie(
            cookie_name, cookie, max_age=STATE_TTL, path=callback_path, secure=config.is_https,
            httponly=True, samesite="lax",
        )
        return response

    @app.get(callback_path)
    def finish_oauth(
        request: Request, state: str = "", code: str = "",
    ) -> RedirectResponse:
        target = f"{config.base_url}/?storage=error"
        browser = request.cookies.get(cookie_name, "")
        if oauth and 1 <= len(state) <= 128 and 1 <= len(browser) <= 128:
            try:
                uid, workspace_id, verifier = oauth.consume(state, browser)
                if 1 <= len(code) <= 4096:
                    if sheets_auth is not None:
                        token = request.cookies.get(session_cookie, "")
                        if uid != fingerprint(token):
                            raise unauthenticated()
                        user = sheets_auth.verify(token)
                    else:
                        if verify_account:
                            verify_account(uid)
                        user = resolve_user(uid)
                    actor = Principal(environment=config.environment, user=user, source="rest")
                    with service.lock:
                        service.owner(actor, workspace_id)
                        oauth.complete(workspace_id, actor.user.id, code, verifier)
                    target = f"{config.base_url}/?storage=connected"
            except (HubError, StorageUnavailable):
                pass
        response = RedirectResponse(target, status_code=303, headers={"Referrer-Policy": "no-referrer"})
        response.delete_cookie(
            cookie_name, path=callback_path, secure=config.is_https, httponly=True, samesite="lax",
        )
        return response

    if mcp_app is not None:
        app.mount("/", mcp_app)
    return app


def validate_key(value: str | None) -> None:
    if value is None:
        raise HubError("precondition_required", 428, "Idempotency-Key が必要です")
    if not 1 <= len(value) <= 128 or not value.isascii() or not value.isprintable() or value.strip() != value:
        raise HubError("invalid_input", 422, "Idempotency-Key を確認してください")
