"""FastAPI application factory."""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any, Literal

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel

from syrion_runtime import __version__, credentials
from syrion_runtime.agents.registry import AgentRegistry
from syrion_runtime.agents.tracing import force_tracing_off
from syrion_runtime.api import agents as agents_api
from syrion_runtime.api import approvals as approvals_api
from syrion_runtime.api import apps as apps_api
from syrion_runtime.api import auth as auth_api
from syrion_runtime.api import backup as backup_api
from syrion_runtime.api import brief as brief_api
from syrion_runtime.api import calendar as calendar_api
from syrion_runtime.api import career as career_api
from syrion_runtime.api import chat as chat_api
from syrion_runtime.api import developer as developer_api
from syrion_runtime.api import expenses as expenses_api
from syrion_runtime.api import insights as insights_api
from syrion_runtime.api import jobs as jobs_api
from syrion_runtime.api import learning as learning_api
from syrion_runtime.api import mail as mail_api
from syrion_runtime.api import notes as notes_api
from syrion_runtime.api import receipts as receipts_api
from syrion_runtime.api import relay as relay_api
from syrion_runtime.api import research as research_api
from syrion_runtime.api import search as search_api
from syrion_runtime.api import sources as sources_api
from syrion_runtime.api import stop as stop_api
from syrion_runtime.api import system as system_api
from syrion_runtime.api import tasks as tasks_api
from syrion_runtime.api import usage as usage_api
from syrion_runtime.api import voice as voice_api
from syrion_runtime.api import wake as wake_api
from syrion_runtime.api import websites as websites_api
from syrion_runtime.api.chat import ChatConnection
from syrion_runtime.api.dashboard import DashboardFiles, SecurityHeadersMiddleware
from syrion_runtime.api.security import LocalOnlyMiddleware
from syrion_runtime.auth import MultiRPApprovalVerifier, PasskeyAuth
from syrion_runtime.auth.service import system_clock
from syrion_runtime.brief.permission import BriefPermission
from syrion_runtime.brief.sections import readers as brief_readers
from syrion_runtime.brief.service import BriefService
from syrion_runtime.calendar_agent.service import CalendarService
from syrion_runtime.calendar_agent.tools import calendar_tools, connector
from syrion_runtime.career_agent import CareerAgent
from syrion_runtime.chat import ChatStore
from syrion_runtime.chat.cloud import CloudChat
from syrion_runtime.developer_agent import DeveloperAgent
from syrion_runtime.expenses.service import ExpensesService
from syrion_runtime.gateway import EmergencyStops, PermissionGateway, ToolRegistry
from syrion_runtime.insights_agent import InsightsAgent
from syrion_runtime.jobs_agent import JobsAgent
from syrion_runtime.learning_agent import LearningAgent
from syrion_runtime.llm.factory import create_local_ai
from syrion_runtime.mail.service import MailService
from syrion_runtime.mail.store import MailStore
from syrion_runtime.mail.summarise import RuntimeModels
from syrion_runtime.notes_agent import NotesAgent
from syrion_runtime.productivity_agent import ProductivityAgent
from syrion_runtime.receipts.service import ReceiptsService
from syrion_runtime.relay_client import config as relay_config
from syrion_runtime.relay_client.calendar import RemoteCalendar
from syrion_runtime.relay_client.client import RelayClient
from syrion_runtime.relay_client.devices import DeviceStore
from syrion_runtime.relay_client.dispatch import Dispatcher, RelaySocket
from syrion_runtime.relay_client.http import RelayHttp
from syrion_runtime.relay_client.integrity import Fetcher, IntegrityMonitor
from syrion_runtime.relay_client.jobs import RemoteJobs
from syrion_runtime.relay_client.pairing import PairingService
from syrion_runtime.relay_client.policy import RelayPolicy
from syrion_runtime.relay_client.receipts import RemoteReceipts
from syrion_runtime.relay_client.voice import RemoteVoice
from syrion_runtime.research_agent import ResearchAgent
from syrion_runtime.search.indexer import VaultReader
from syrion_runtime.search.jobs import JobsSource
from syrion_runtime.search.service import create_chat_search
from syrion_runtime.settings import Settings, get_settings
from syrion_runtime.sources import SOURCES, Sources
from syrion_runtime.storage.backup import BackupService, protected_dirs
from syrion_runtime.storage.database import (
    create_db_engine,
    database_ok,
    ensure_data_dir,
    upgrade_to_head,
)
from syrion_runtime.tools.apps import AppsStore, installed_browsers
from syrion_runtime.tools.career import applications_section, career_tools
from syrion_runtime.tools.cloud import CloudLink, cloud_tools
from syrion_runtime.tools.cloud_usage import CloudUsageLedger
from syrion_runtime.tools.files import file_tools
from syrion_runtime.tools.interview_prep import prep_tools, stack_prep_tools
from syrion_runtime.tools.job_finder import JobFinderStore, job_finder_tools
from syrion_runtime.tools.job_finder_run import JobFinderRun, job_finder_run_tools
from syrion_runtime.tools.note_backups import NoteBackups
from syrion_runtime.tools.notes import note_tools
from syrion_runtime.tools.paths import PathPolicy
from syrion_runtime.tools.project_repo import ProjectsStore, project_tools
from syrion_runtime.tools.project_review import review_tools
from syrion_runtime.tools.repo_status import repo_status_tools
from syrion_runtime.tools.roots import RootStore
from syrion_runtime.tools.study_gaps import study_tools
from syrion_runtime.tools.study_progress import progress_tools
from syrion_runtime.tools.tasks import task_tools
from syrion_runtime.tools.vault import VaultStore
from syrion_runtime.voice import VoiceService
from syrion_runtime.voice.wake import WakeListener, open_app_window
from syrion_runtime.websites.service import WebsiteService

logger = logging.getLogger(__name__)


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
        # The data folder and the backup folder (ADR-0052): never a root, never read by a tool.
        roots = RootStore(engine, protected=protected_dirs(settings.data_dir, engine))
        app.state.roots = roots
        policy = PathPolicy(roots.views, protected=roots.protected)
        # The relay (ADR-0025) is configured only by ``syrion relay enable``. Its host name is the
        # RP ID of the paired devices' passkeys, which sign approvals sent through it.
        relay = relay_config.load(engine)
        secrets = credentials.default_secret_store()
        remote = (
            PasskeyAuth(engine, rp_id=relay.rp_id, origins=[relay.origin])
            if relay is not None
            else None
        )
        app.state.remote_auth = remote
        app.state.devices = DeviceStore(engine, secrets, clock=system_clock)
        verifier = MultiRPApprovalVerifier(auth, *([remote] if remote is not None else []))
        app.state.stops = EmergencyStops(engine, verifier=verifier)
        # The switches for the vault and each cloud provider, and the vault on top of roots
        # (ADR-0029). A provider without a switch is off.
        sources = Sources(engine)
        app.state.sources = sources
        vaults = VaultStore(engine, roots)
        app.state.vaults = vaults
        # Copies of notes before Syrion changes them, outside the vault (ADR-0030).
        backups = NoteBackups(settings.data_dir)
        backups.prune()
        # Job Finder's clone, read through git and never changed (ADR-0031).
        jobfinder = JobFinderStore(engine, protected=(str(settings.data_dir),))
        app.state.jobfinder = jobfinder
        # Starting a fresh Job Finder run on GitHub, approved on this PC only (ADR-0045).
        jobfinder_run = JobFinderRun(engine, jobfinder, sources)
        app.state.jobfinder_run = jobfinder_run
        # The folder of code projects whose repositories refresh project notes (ADR-0035).
        projects = ProjectsStore(engine, protected=(str(settings.data_dir),))
        app.state.projects = projects

        def provider_on(provider: str) -> bool:
            return provider in SOURCES and sources.enabled(provider)

        # No HTTP route proposes or executes. The agents, the chat (cloud.chat, ADR-0022) and the
        # notes agent (obsidian.*, ADR-0029), propose in-process and run what the owner approved.
        cloud = CloudLink(provider_on)
        # Every agent and the tools it may propose; the gateway refuses the rest (ADR-0036).
        agents = AgentRegistry()
        app.state.agents = agents
        vault_reader = VaultReader(policy, vaults, sources)
        app.state.vault_reader = vault_reader
        app.state.gateway = PermissionGateway(
            engine,
            registry=ToolRegistry(
                [
                    *file_tools(policy),
                    *cloud_tools(cloud),
                    *note_tools(policy, vaults, sources, backups),
                    *job_finder_tools(jobfinder, sources),
                    *job_finder_run_tools(jobfinder_run),
                    *project_tools(projects, sources),
                    *review_tools(projects, sources, vault_reader),
                    *repo_status_tools(projects, sources, vault_reader),
                    *career_tools(vaults, vault_reader),
                    *task_tools(vaults, vault_reader),
                    *progress_tools(vaults, vault_reader),
                    *study_tools(jobfinder, sources),
                    *prep_tools(jobfinder, sources, vault_reader),
                    *stack_prep_tools(jobfinder, sources, vault_reader),
                    *calendar_tools(engine, secrets),
                ]
            ),
            verifier=verifier,
            agents=agents,
        )
        app.state.notes_agent = NotesAgent(app.state.gateway, vaults, backups, projects)
        app.state.jobs_agent = JobsAgent(app.state.gateway, jobfinder)
        # The state of the owner's repositories, read offline after a passkey on this PC (ADR-0046).
        app.state.developer_agent = DeveloperAgent(app.state.gateway, projects)
        # Each project's Next list on the Tasks page; Done is a passkey note edit (ADR-0047).
        app.state.productivity_agent = ProductivityAgent(
            app.state.gateway, vaults, vault_reader, backups
        )
        # Study progress and a quiz from a note; ticking a step is a passkey edit (ADR-0050).
        app.state.learning_agent = LearningAgent(app.state.gateway, vaults, vault_reader, backups)
        # Job applications as notes, written only after a passkey on this PC (ADR-0041).
        app.state.career_agent = CareerAgent(
            app.state.gateway, vaults, vault_reader, backups, jobfinder
        )
        # The hardware monitor, the resource guard and the router (ADR-0019). The router sends to
        # the cloud only what the gateway has just consumed for cloud.chat.
        app.state.local_ai = create_local_ai(settings, engine, cloud_gate=cloud.gate)
        # Project notes are drafted by the local model only (ADR-0035).
        app.state.notes_agent.attach_router(app.state.local_ai.router)
        # The weekly study plan is written by the local model only (ADR-0042).
        app.state.career_agent.attach_router(app.state.local_ai.router)
        # The quiz is written by the local model only (ADR-0050).
        app.state.learning_agent.attach_router(app.state.local_ai.router)
        # Every cloud send is counted against the model's limits first (ADR-0023).
        app.state.cloud_usage = CloudUsageLedger(engine, app.state.local_ai.router.registry)
        cloud.attach(
            router=app.state.local_ai.router,
            gateway=app.state.gateway,
            usage=app.state.cloud_usage,
        )
        app.state.cloud_chat = CloudChat(
            app.state.gateway, engine, app.state.cloud_usage, enabled=provider_on
        )
        # Dashboard chat history, kept until the owner deletes it (ADR-0020).
        app.state.chat = ChatStore(engine)
        # Apps and websites the owner listed, opened from their own "open X" (ADR-0056/0057).
        app.state.apps = AppsStore(engine, stopped=lambda: app.state.stops.status() is not None)
        # Chat search over the sources the owner allowed, kept in a local index (ADR-0033).
        search = create_chat_search(
            engine=engine,
            policy=policy,
            vaults=vaults,
            sources=sources,
            chats=app.state.chat,
            stops=app.state.stops,
            provider=app.state.local_ai.ollama,
            embed_model=settings.search_embed_model,
            jobfinder=jobfinder,
            projects=projects,
            mail=MailStore(engine),
        )
        app.state.search = search
        app.state.retriever = search.retriever
        app.state.search_activity = search.activity
        if settings.search_worker:
            search.indexer.start()
        # A question answered from your own data by the local model; the cloud gets only the
        # question after its own card, and saving is a passkey note card (ADR-0048).
        app.state.research_agent = ResearchAgent(
            app.state.gateway,
            vaults,
            vault_reader,
            CloudChat(
                app.state.gateway,
                engine,
                app.state.cloud_usage,
                enabled=provider_on,
                agent="research",
            ),
            stopped=lambda: app.state.stops.status() is not None,
        )
        app.state.research_agent.attach(
            app.state.local_ai.router, search.retriever, search.activity
        )
        # The morning brief, read under its own switches and built on the first open each day
        # (ADR-0036). LangSmith tracing, which comes with LangGraph, is forced off first.
        force_tracing_off()
        # The owner's public sites, checked from the PC on their own timers (ADR-0039).
        stopped = lambda: app.state.stops.status() is not None  # noqa: E731
        websites = WebsiteService(engine, stopped=stopped)
        app.state.websites = websites
        # The decoy Gmail account, read-only, checked every 15 minutes while its source is on;
        # sorted and summarised by a local model only (ADR-0064).
        mail = MailService(
            engine,
            secrets,
            stopped=stopped,
            source_on=lambda: sources.enabled("mail"),
            models=RuntimeModels(app.state.local_ai),
            on_new=search.indexer.request,
        )
        app.state.mail = mail
        # Receipts uploaded on the PC or a paired phone, read by a local vision model only and
        # confirmed by the owner (ADR-0065).
        receipts = ReceiptsService(
            engine, stopped=stopped, models=RuntimeModels(app.state.local_ai)
        )
        app.state.receipts = receipts
        # What was spent in a day, week, pay period or month, from confirmed receipts (ADR-0066).
        app.state.expenses = ExpensesService(engine)
        # Events on the Syrion calendar in the decoy Google account, each one only after the
        # owner approves its card; suggestions read by a local model only (ADR-0067).
        calendar = CalendarService(
            engine,
            secrets,
            app.state.gateway,
            connector(engine, secrets),
            stopped=stopped,
            models=RuntimeModels(app.state.local_ai),
        )
        app.state.calendar = calendar
        app.state.insights_agent = InsightsAgent(
            app.state.gateway,
            engine,
            vaults,
            vault_reader,
            sites=websites,
            career=app.state.career_agent,
            reviews=app.state.notes_agent,
            stopped=stopped,
        )
        app.state.brief = BriefService(
            engine,
            BriefPermission(engine, sources),
            brief_readers(
                JobsSource(jobfinder, sources),
                vault_reader,
                app.state.notes_agent.suggested,
                websites.summary,
                app.state.notes_agent.review_brief,
                lambda today: applications_section(vault_reader, today),
                app.state.career_agent.plan_brief,
                app.state.developer_agent.repos_brief,
                mail.brief_section,
            ),
            stopped=stopped,
        )
        # Push-to-talk and spoken replies on this PC; the models are fetched by `syrion voice setup`
        # and load on first use (ADR-0051).
        app.state.voice = VoiceService(settings.data_dir, settings.voice_model, stopped=stopped)
        # "Syrion" near the PC opens Chat, when the owner turned it on with a passkey (ADR-0058).
        app.state.wake = WakeListener(
            engine,
            app.state.voice,
            open_chat=lambda: open_app_window(
                f"http://localhost:{settings.port}/chat/?wake=1",
                installed_browsers(),
                app.state.apps.browser(),
            ),
            stopped=stopped,
            busy=search.activity.busy,
        )
        if settings.wake_listener:
            app.state.wake.start()
        app.state.pairing = None
        app.state.relay_client = None
        app.state.site_monitor = None
        relay_task: asyncio.Task[None] | None = None
        site_task: asyncio.Task[None] | None = None
        websites_task: asyncio.Task[None] | None = (
            asyncio.create_task(websites.run()) if settings.website_timer else None
        )
        data_backups = BackupService(engine, settings.database_path)
        app.state.backups = data_backups
        backup_task: asyncio.Task[None] | None = (
            asyncio.create_task(data_backups.run()) if settings.backup_timer else None
        )
        mail_task: asyncio.Task[None] | None = (
            asyncio.create_task(mail.run()) if settings.mail_timer else None
        )
        receipts_task: asyncio.Task[None] | None = (
            asyncio.create_task(receipts.run()) if settings.receipts_reader else None
        )
        calendar_task: asyncio.Task[None] | None = (
            asyncio.create_task(calendar.run()) if settings.calendar_timer else None
        )
        http: RelayHttp | None = None
        fetcher: Fetcher | None = None
        if relay is not None and remote is not None:
            app.state.pairing = PairingService(
                engine,
                local=auth,
                remote=remote,
                relay_origin=relay.origin,
                secrets=secrets,
                clock=system_clock,
                on_paired=lambda: _relay_changed(app),
            )
            token = secrets.get(relay_config.TOKEN_SECRET)
            if token is None:
                logger.warning("relay: no device token; run `syrion relay setup`")
            else:
                http = RelayHttp(relay.url, token)
                # Remote approvals wait for the site's first integrity check (ADR-0027).
                relay_policy = RelayPolicy(engine, system_clock)
                fetcher = Fetcher()
                monitor = IntegrityMonitor(
                    site=relay.url, fetcher=fetcher, clock=system_clock, record=relay_policy.record
                )
                relay_policy.attach(monitor)
                app.state.site_monitor = monitor
                client = _relay_client(app, engine, http, remote, relay_policy)
                app.state.relay_client = client
                relay_task = asyncio.create_task(client.run())
                site_task = asyncio.create_task(monitor.run(lambda: _relay_enabled(engine)))
        try:
            yield
        finally:
            for task in (
                relay_task,
                site_task,
                websites_task,
                backup_task,
                mail_task,
                receipts_task,
                calendar_task,
            ):
                if task is not None:
                    task.cancel()
                    with contextlib.suppress(asyncio.CancelledError):
                        await task
            if http is not None:
                http.close()
            if fetcher is not None:
                fetcher.close()
            search.indexer.close()
            app.state.wake.close()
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
    relay_api.install(app)
    notes_api.install(app)
    jobs_api.install(app)
    career_api.install(app)
    sources_api.install(app)
    search_api.install(app)
    brief_api.install(app)
    agents_api.install(app)
    websites_api.install(app)
    mail_api.install(app)
    receipts_api.install(app)
    expenses_api.install(app)
    calendar_api.install(app)
    developer_api.install(app)
    tasks_api.install(app)
    research_api.install(app)
    insights_api.install(app)
    learning_api.install(app)
    voice_api.install(app)
    backup_api.install(app)
    apps_api.install(app)
    wake_api.install(app)
    dashboard = settings.dashboard_path
    if dashboard is not None:
        # Mounted last, so every /api route above wins.
        app.mount("/", DashboardFiles(dashboard, settings.port), name="dashboard")
    return app


def _relay_changed(app: FastAPI) -> None:
    client: RelayClient | None = getattr(app.state, "relay_client", None)
    if client is not None:
        client.changed()


def _relay_enabled(engine: Any) -> bool:
    config = relay_config.load(engine)
    return config is not None and config.enabled


def _relay_client(
    app: FastAPI, engine: Any, http: RelayHttp, remote: PasskeyAuth, policy: RelayPolicy
) -> RelayClient:
    state = app.state

    def chat(socket: RelaySocket, check: Any, device: str) -> Any:
        return ChatConnection(
            socket,
            local_ai=state.local_ai,
            cloud=state.cloud_chat,
            store=state.chat,
            stops=state.stops,
            auth=check,
            token=device,
            retriever=state.retriever,
            activity=state.search_activity,
            remote=True,
            apps=state.apps,
        ).run()

    def on_status(device: str) -> None:
        client.status_changed(device)

    dispatcher = Dispatcher(
        gateway=state.gateway,
        stops=state.stops,
        remote=remote,
        devices=state.devices,
        chat_factory=chat,
        policy=policy,
        on_status=on_status,
        jobs=RemoteJobs(state.jobs_agent, state.jobfinder, state.sources),
        brief=state.brief,
        voice=RemoteVoice(state.voice),
        receipts=RemoteReceipts(state.receipts),
        expenses=state.expenses,
        calendar=RemoteCalendar(state.calendar),
    )

    client = RelayClient(
        http=http,
        devices=state.devices,
        remote=remote,
        dispatcher=dispatcher,
        pairing=state.pairing,
        clock=system_clock,
        enabled=lambda: _relay_enabled(engine),
    )
    return client
