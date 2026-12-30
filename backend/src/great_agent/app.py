from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from great_agent import __version__
from great_agent.frontend_delivery import FrontendStaticFiles
from great_agent.public_site import install_public_site
from contextlib import asynccontextmanager, suppress
import asyncio
import mimetypes

from great_agent.cloud_models import CloudModelRegistry, CloudModelError
from great_agent.api.admin_models import router as admin_models_router
from great_agent.api.dependencies import AppServices
from great_agent.api.conversations import router as conversations_router
from great_agent.api.chat import router as chat_router
from great_agent.api.events import router as events_router
from great_agent.api.experiments import router as experiments_router
from great_agent.api.tasks import router as tasks_router
from great_agent.api.monitor import router as monitor_router
from great_agent.api.knowledge import router as knowledge_router
from great_agent.api.diagnostics import router as diagnostics_router
from great_agent.config import AppSettings
from great_agent.errors import (
    ExperimentNotFoundError,
    ExecutionReviewError,
    PlanFrozenError,
    PendingProposalError,
    PlanValidationError,
    ProposalNotFoundError,
    PlanNotFrozenError,
    PreflightError,
    RevisionConflictError,
    TaskStateError,
    UnsafePathError,
)
from great_agent.adapters.model_provider import MODEL_ERROR_MESSAGES, ModelProposalError
from great_agent.research.errors import ResearchError
from great_agent.skills.errors import SkillError


def create_app(
    settings: AppSettings, *, services: AppServices | None = None, model_registry: CloudModelRegistry | None = None
) -> FastAPI:
    # Windows registry associations can override Python's .mjs MIME as plain
    # text. ES module workers require JavaScript, including self-hosted PDF.js.
    mimetypes.add_type('text/javascript', '.mjs')
    @asynccontextmanager
    async def lifespan(app):
        knowledge = getattr(services, 'knowledge_service', None) if services else None
        knowledge_chat = getattr(services, 'knowledge_chat_service', None) if services else None
        knowledge_translation = getattr(services, 'knowledge_translation_service', None) if services else None
        cleanup = None
        imports = None
        if settings.database:
            await asyncio.to_thread(settings.store.acquire_api)
        try:
            if knowledge is not None:
                await knowledge.start()
            start_indexing = getattr(knowledge_chat, 'start_indexing', None)
            if start_indexing is not None:
                start_indexing()
            if services is not None:
                from great_agent.api.connectors import cleanup_loop
                cleanup = asyncio.create_task(cleanup_loop(settings.store))
            if knowledge is not None:
                from great_agent.connectors.operations import SourceImportRunner
                from great_agent.api.knowledge import parser_registry
                runner = SourceImportRunner(app.state.connector_repository, knowledge, parser_registry(knowledge, services))
                imports = asyncio.create_task(runner.run())
            yield
        finally:
            if imports is not None:
                imports.cancel()
                with suppress(asyncio.CancelledError):
                    await imports
            if cleanup is not None:
                cleanup.cancel()
                with suppress(asyncio.CancelledError):
                    await cleanup
            try:
                if knowledge_translation is not None:
                    await knowledge_translation.close()
                if knowledge_chat is not None:
                    await knowledge_chat.close()
            finally:
                try:
                    if knowledge is not None:
                        await knowledge.stop()
                finally:
                    if settings.database:
                        await asyncio.to_thread(settings.store.release_api)

    app = FastAPI(title="GREAT Agent", version=__version__, lifespan=lifespan)
    app.state.settings = settings
    from great_agent.monitoring.usage import UsageStore, UsageMiddleware
    app.state.usage_store = UsageStore(settings.store)
    from great_agent.tools.store import ToolStore
    app.state.tool_store = ToolStore(settings.store)
    from great_agent.api.connectors import repository as connector_repository
    connector_repository(Request({'type': 'http', 'app': app}))
    from great_agent.knowledge.access import initialize as initialize_access, AccessMiddleware
    initialize_access(settings.store)
    from great_agent.knowledge.creation import initialize as initialize_creation
    initialize_creation(settings.store)
    app.add_middleware(AccessMiddleware,settings=settings)
    if services is not None and getattr(services,'knowledge_chat_service',None) is not None:
        services.knowledge_chat_service.tool_store = app.state.tool_store
    app.add_middleware(UsageMiddleware, store=app.state.usage_store)
    frontend_dist = (settings.release_root or settings.project_root) / "frontend" / "dist"
    public_paths = install_public_site(app, frontend_dist, settings.project_root / "data" / "releases", direct_only=bool(settings.database))
    if settings.web_auth_enabled:
        from great_agent.web_auth import install_web_auth

        install_web_auth(
            app, settings.project_root,
            database_path=settings.store if settings.database else settings.database_path.with_name("web_auth.db"),
            local_port=settings.port,
            public_paths=public_paths,
            registration_enabled=settings.web_registration_enabled,
            registration_sms=settings.registration_sms,
        )
    app.include_router(diagnostics_router)
    from great_agent.api.usage import router as usage_router
    app.include_router(usage_router)
    app.state.cloud_model_registry = model_registry or CloudModelRegistry(settings.store, settings.model)
    app.include_router(admin_models_router)
    from great_agent.api.solver_configurations import router as solver_configurations_router
    from great_agent.solver_config.store import ConfigurationStore
    limits = settings.solver_configuration
    app.state.solver_configuration_store = ConfigurationStore(
        settings.run_root / "_solver_configurations", max_file_bytes=limits.max_file_bytes,
        max_files=min(200,limits.max_files) if settings.database else limits.max_files,
        max_total_bytes=limits.max_total_bytes,
        **(dict(owner_limit=512*1024**2,station_limit=2*1024**3,reserve_bytes=6*1024**3)
           if settings.database else {}),
    )
    app.include_router(solver_configurations_router)
    if services is not None:
        app.state.services = services
        app.include_router(experiments_router)
        app.include_router(tasks_router)
        app.include_router(events_router)
        app.include_router(monitor_router)
        app.include_router(chat_router)
        app.include_router(conversations_router)
        app.include_router(knowledge_router)
        from great_agent.api.knowledge_chat import router as knowledge_chat_router
        app.include_router(knowledge_chat_router)
        from great_agent.api.knowledge_translation import router as knowledge_translation_router
        app.include_router(knowledge_translation_router)
        from great_agent.api.research import router as research_router
        app.include_router(research_router)
        from great_agent.api.skills import router as skills_router
        app.include_router(skills_router)
        from great_agent.api.tool_services import router as tool_services_router
        app.include_router(tool_services_router)
        from great_agent.api.tool_mcp import router as tool_mcp_router
        from great_agent.api.tool_sync import router as tool_sync_router
        app.include_router(tool_mcp_router)
        app.include_router(tool_sync_router)
        from great_agent.api.tool_bridge import router as tool_bridge_router
        app.include_router(tool_bridge_router)
        from great_agent.api.connectors import router as connectors_router, jobs_router
        from great_agent.api.service_instances import router as service_instances_router
        from great_agent.api.sources import router as sources_router, imports_router
        from great_agent.api.connector_distribution import router as connector_distribution_router, device_router as connector_update_router
        app.include_router(connectors_router)
        app.include_router(jobs_router)
        app.include_router(service_instances_router)
        app.include_router(sources_router)
        app.include_router(imports_router)
        app.include_router(connector_distribution_router)
        app.include_router(connector_update_router)

    from great_agent.tools.zotero import ToolError
    from fastapi.exceptions import RequestValidationError
    from fastapi.exception_handlers import request_validation_exception_handler

    @app.exception_handler(RequestValidationError)
    async def validation_error(request: Request, error: RequestValidationError):
        if request.url.path.startswith('/api/v1/admin/models'):
            return error_response(422, 'invalid_model_input', '模型参数格式有误，请检查必填项、版本号及参数范围。')
        if request.url.path.startswith(('/api/v1/connectors/', '/api/v1/service-instances', '/api/v1/sources')):
            return JSONResponse(status_code=422, content={'detail': {
                'code': 'INVALID_CONNECTOR_INPUT', 'message': '连接参数格式有误，请检查后重试。'}},
                headers={'Cache-Control': 'no-store'})
        if request.url.path.startswith('/api/v1/tool-services'):
            # Pydantic error.input can contain the original secret, even for SecretStr.
            return JSONResponse(status_code=422, content={'error': {
                'code': 'invalid_tool_input', 'message': '工具参数格式有误，请检查连接配置或导入选择。'}},
                headers={'Cache-Control': 'no-store'})
        return await request_validation_exception_handler(request, error)

    from great_agent.knowledge.access import KnowledgeForbidden
    @app.exception_handler(KnowledgeForbidden)
    async def library_forbidden(request: Request, error: KnowledgeForbidden):
        return JSONResponse(status_code=403,content={'detail':str(error)},headers={'Cache-Control':'no-store'})

    @app.exception_handler(ToolError)
    async def tool_error(request: Request, error: ToolError):
        headers = {'Cache-Control': 'no-store'}
        if error.retry_after: headers['Retry-After'] = str(error.retry_after)
        return JSONResponse(status_code=error.status,
            content={'error': {'code': error.code, 'message': error.message}}, headers=headers)

    def error_response(status_code: int, code: str, message: str, details=None):
        return JSONResponse(
            status_code=status_code,
            content={
                "error": {
                    "code": code,
                    "message": message,
                    "details": details or [],
                }
            },
        )

    @app.exception_handler(CloudModelError)
    async def cloud_model_error(request: Request, error: CloudModelError):
        return error_response(error.status_code, error.code, error.message)

    @app.exception_handler(ResearchError)
    async def research_error(request: Request, error: ResearchError):
        return error_response(error.status_code, error.code, error.message, error.details)

    @app.exception_handler(SkillError)
    async def skill_error(request: Request, error: SkillError):
        return error_response(error.status_code, error.code, error.message)

    @app.exception_handler(ExperimentNotFoundError)
    async def experiment_not_found(request: Request, error: ExperimentNotFoundError):
        del request
        return error_response(404, "not_found", str(error))

    @app.exception_handler(ExecutionReviewError)
    async def execution_review(request: Request, error: ExecutionReviewError):
        return error_response(409, error.code, str(error))

    @app.exception_handler(ProposalNotFoundError)
    async def proposal_not_found(request: Request, error: ProposalNotFoundError):
        return error_response(404, "not_found", str(error))

    @app.exception_handler(PlanValidationError)
    async def plan_validation(request: Request, error: PlanValidationError):
        return error_response(422, "plan_validation_error", str(error))

    @app.exception_handler(PendingProposalError)
    async def pending_proposal(request: Request, error: PendingProposalError):
        return error_response(409, "pending_proposal", str(error))

    @app.exception_handler(RevisionConflictError)
    async def revision_conflict(request: Request, error: RevisionConflictError):
        del request
        return error_response(409, "revision_conflict", str(error))

    @app.exception_handler(PlanFrozenError)
    async def plan_frozen(request: Request, error: PlanFrozenError):
        del request
        return error_response(409, "plan_frozen", str(error))

    @app.exception_handler(PlanNotFrozenError)
    async def plan_not_frozen(request: Request, error: PlanNotFrozenError):
        del request
        return error_response(409, "plan_not_frozen", str(error))

    @app.exception_handler(TaskStateError)
    async def task_state(request: Request, error: TaskStateError):
        del request
        return error_response(409, "task_state_error", str(error))

    @app.exception_handler(PreflightError)
    async def preflight_error(request: Request, error: PreflightError):
        del request
        details = [
            {
                "kind": item.kind,
                "year": item.date.year,
                "doy": item.date.doy,
                "station": item.station,
                "path": str(item.path),
                "state": item.state,
            }
            for item in error.missing
        ]
        return error_response(409, "preflight_error", str(error), details)

    @app.exception_handler(UnsafePathError)
    async def unsafe_path(request: Request, error: UnsafePathError):
        del request
        return error_response(500, "unsafe_result_path", str(error))

    @app.exception_handler(ModelProposalError)
    async def model_proposal(request: Request, error: ModelProposalError):
        del request
        return JSONResponse(status_code=502, content={"error": {
            "code": "model_proposal_error",
            "message": MODEL_ERROR_MESSAGES[error.category],
            "details": [],
            "category": error.category,
            "request_id": error.request_id,
        }})

    @app.get("/api/v1/health")
    def health() -> dict[str, str]:
        return {"status": "ok", "mode": settings.profile}

    if frontend_dist.is_dir():
        app.mount("/", FrontendStaticFiles(directory=frontend_dist, html=True, home=bool(public_paths)), name="frontend")

    if settings.database:
        from great_agent.pg.policy import install
        install(app, settings)
    return app
