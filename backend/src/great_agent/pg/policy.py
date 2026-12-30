"""Rehearsal boundaries, also enforced by domain services and CLI entry points."""

from sqlalchemy.exc import DBAPIError
from sqlalchemy.exc import TimeoutError as PoolTimeout
from starlette.responses import JSONResponse

from .runtime import PermitLost, failure


def unavailable(code, message, status=503):
    headers = {"Cache-Control": "no-store"}
    if status == 503:
        headers["Retry-After"] = "30"
    return JSONResponse(
        {"error": {"code": code, "message": message}}, status, headers=headers
    )


def install(app, settings):
    async def database_failure(request, exc):
        kind = failure(exc)
        if isinstance(exc, PoolTimeout):
            settings.store.metrics.record("pool.timeout")
        if kind in {"busy", "timeout", "unknown_commit", "retry_transaction"}:
            return unavailable(
                "DATABASE_UNAVAILABLE", "暂时无法确认操作结果，请先查询当前状态。"
            )
        conflicts = {
            "unique:uq_connector_devices_2": (
                "TOKEN_ALREADY_BOUND",
                "此凭据已绑定另一设备。",
            ),
            "unique:uq_account_1": ("USERNAME_TAKEN", "用户名已存在，请换一个用户名。"),
            "unique:uq_registration_phone_2": (
                "ACCOUNT_PHONE_BOUND",
                "该账号已绑定手机号，请勿重复绑定。",
            ),
            "unique:registration_phone_pkey": (
                "PHONE_BOUND",
                "该手机号已绑定账号，请使用原账号登录。",
            ),
        }
        if kind in conflicts:
            return unavailable(*conflicts[kind], status=409)
        if kind == "cancelled":
            return unavailable("CANCELLED", "操作已取消。", 409)
        return unavailable("DATABASE_ERROR", "数据操作失败。", 500)

    async def paused(request, exc):
        return unavailable("MAINTENANCE", "本站尚未取得写入许可。")

    app.add_exception_handler(PermitLost, paused)
    app.add_exception_handler(DBAPIError, database_failure)
    app.add_exception_handler(PoolTimeout, database_failure)

    class Boundary:
        def __init__(self, app):
            self.app = app

        async def __call__(self, scope, receive, send):
            if scope["type"] == "http":
                path = scope["path"].rstrip("/")
                if scope["method"] not in ("GET", "HEAD", "OPTIONS"):
                    if path.startswith("/api/v1/research"):
                        return await unavailable("RESEARCH_PAUSED", "科研执行已暂停。")(
                            scope, receive, send
                        )
                    if path.startswith("/api/v1/tasks/") or (
                        path.startswith("/api/v1/experiments/")
                        and path.split("/")[-1]
                        in {
                            "run",
                            "execution-preview",
                            "validate",
                            "stop",
                            "confirm",
                            "retry",
                        }
                    ):
                        return await unavailable(
                            "SOLVER_DISABLED", "本站仅保留历史解算结果。", 403
                        )(scope, receive, send)
            if scope["type"] != "http":
                return await self.app(scope, receive, send)
            # Authentication and usage middleware execute outside FastAPI's
            # endpoint exception handlers. Do not emit two responses for SSE.
            started = False

            async def forward(message):
                nonlocal started
                started |= message["type"] == "http.response.start"
                await send(message)

            try:
                return await self.app(scope, receive, forward)
            except (PermitLost, DBAPIError, PoolTimeout) as exc:
                if started:
                    raise
                handler = paused if isinstance(exc, PermitLost) else database_failure
                response = await handler(None, exc)
                return await response(scope, receive, send)

    app.add_middleware(Boundary)
