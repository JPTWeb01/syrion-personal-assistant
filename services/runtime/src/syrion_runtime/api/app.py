"""FastAPI application factory."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Literal

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel

from syrion_runtime import __version__
from syrion_runtime.api import approvals as approvals_api
from syrion_runtime.api import auth as auth_api
from syrion_runtime.api import chat as chat_api
from syrion_runtime.api import stop as stop_api
from syrion_runtime.api import system as system_api
from syrion_runtime.api import usage as usage_api
from syrion_runtime.api.dashboard import DashboardFiles, SecurityHeadersMiddleware
from syrion_runtime.api.security import LocalOnlyMiddleware
from syrion_runtime.auth import PasskeyApprovalVerifier, PasskeyAuth
from syrion_runtime.chat import ChatStore
from syrion_runtime.chat.cloud import CloudChat
from syrion_runtime.gateway import EmergencyStops, PermissionGateway, ToolRegistry
from syrion_runtime.llm.factory import create_local_ai
from syrion_runtime.settings import Settings, get_settings
from syrion_runtime.storage.database import (
    create_db_engine,
    database_ok,
    ensure_data_dir,
    upgrade_to_head,
)
from syrion_runtime.tools.cloud import CloudLink, cloud_tools
from syrion_runtime.tools.cloud_usage import CloudUsageLedger
from syrion_runtime.tools.files import file_tools
from syrion_runtime.tools.paths import PathPolicy
from syrion_runtime.tools.roots import RootStore


class HealthResponse(BaseModel):
    status: Literal["ok", "degraded"]
    version: str
    database: Literal["ok", "down"]


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or get_settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        ensure_data_dir(settings.data_dir)
        upgrade_to_head(settings.database_url)
        engine = create_db_engine(settings.database_url)
        app.state.engine = engine
        auth = PasskeyAuth(engine, rp_id=settings.rp_id, origins=settings.webauthn_origins)
        app.state.auth = auth
        roots = RootStore(engine, protected=[settings.data_dir])
        app.state.roots = roots
        policy = PathPolicy(roots.views, protected=roots.protected)
        verifier = PasskeyApprovalVerifier(auth)
        app.state.stops = EmergencyStops(engine, verifier=verifier)
        # No HTTP route proposes or executes. The one agent so far, the chat, proposes cloud.chat
        # in-process and runs it after the owner's passkey approval (ADR-0022).
        cloud = CloudLink()
        app.state.gateway = PermissionGateway(
            engine,
            registry=ToolRegistry([*file_tools(policy), *cloud_tools(cloud)]),
            verifier=verifier,
        )
        # The hardware monitor, the resource guard and the router (ADR-0019). The router sends to
        # the cloud only what the gateway has just consumed for cloud.chat.
        app.state.local_ai = create_local_ai(settings, engine, cloud_gate=cloud.gate)
        # Every cloud send is counted against the model's limits first (ADR-0023).
        app.state.cloud_usage = CloudUsageLedger(engine, app.state.local_ai.router.registry)
        cloud.attach(
            router=app.state.local_ai.router,
            gateway=app.state.gateway,
            usage=app.state.cloud_usage,
        )
        app.state.cloud_chat = CloudChat(app.state.gateway, engine, app.state.cloud_usage)
        # Dashboard chat history, kept until the owner deletes it (ADR-0020).
        app.state.chat = ChatStore(engine)
        try:
            yield
        finally:
            app.state.local_ai.close()
            engine.dispose()

    app = FastAPI(
        title="Syrion Runtime",
        version=__version__,
        lifespan=lifespan,
        # Interactive docs would be one more page reachable from the browser; the OpenAPI schema
        # is exported to packages/contracts instead.
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )
    app.state.post_origins = frozenset(o.lower().rstrip("/") for o in settings.effective_origins)
    if settings.allowed_origins:
        # Only explicitly configured origins (the dashboard dev server). The runtime's own origin
        # is same-origin and needs no CORS. Credentials let the dev server use the session cookie.
        app.add_middleware(
            CORSMiddleware,
            allow_origins=settings.allowed_origins,
            allow_methods=["GET", "POST"],
            allow_headers=["content-type"],
            allow_credentials=True,
        )
    app.add_middleware(SecurityHeadersMiddleware)
    # Added last so it runs first: foreign Host/Origin is rejected before anything else.
    app.add_middleware(
        LocalOnlyMiddleware,
        allowed_hosts=settings.allowed_hosts,
        allowed_origins=settings.effective_origins,
    )

    @app.get("/api/health", response_model=HealthResponse, operation_id="getHealth")
    def health(request: Request) -> HealthResponse:
        db = "ok" if database_ok(request.app.state.engine) else "down"
        return HealthResponse(
            status="ok" if db == "ok" else "degraded", version=__version__, database=db
        )

    auth_api.install(app)
    approvals_api.install(app)
    stop_api.install(app)
    system_api.install(app)
    usage_api.install(app)
    chat_api.install(app)
    dashboard = settings.dashboard_path
    if dashboard is not None:
        # Mounted last, so every /api route above wins.
        app.mount("/", DashboardFiles(dashboard, settings.port), name="dashboard")
    return app
