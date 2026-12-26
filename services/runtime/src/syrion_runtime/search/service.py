"""Chat search's parts, put together once at start-up (ADR-0033)."""

from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy import Engine

from syrion_runtime.chat.store import ChatStore
from syrion_runtime.gateway import EmergencyStops
from syrion_runtime.mail.store import MailStore
from syrion_runtime.search.code import CodeSource
from syrion_runtime.search.index import SearchIndex
from syrion_runtime.search.indexer import Activity, Embedder, EmbedProvider, Indexer, VaultReader
from syrion_runtime.search.jobs import JobsSource
from syrion_runtime.search.permission import ChatSearchPermission
from syrion_runtime.search.retrieve import Retriever
from syrion_runtime.sources import Sources
from syrion_runtime.tools.job_finder import JobFinderReader, JobFinderStore
from syrion_runtime.tools.paths import PathPolicy
from syrion_runtime.tools.project_repo import ProjectsStore, RepoReader
from syrion_runtime.tools.vault import VaultStore


@dataclass(frozen=True, slots=True)
class ChatSearch:
    permission: ChatSearchPermission
    index: SearchIndex
    indexer: Indexer
    retriever: Retriever
    activity: Activity


def create_chat_search(
    *,
    engine: Engine,
    policy: PathPolicy,
    vaults: VaultStore,
    sources: Sources,
    chats: ChatStore,
    stops: EmergencyStops,
    provider: EmbedProvider,
    embed_model: str,
    jobfinder: JobFinderStore | None = None,
    jobfinder_reader: JobFinderReader | None = None,
    projects: ProjectsStore | None = None,
    repo_reader: RepoReader | None = None,
    mail: MailStore | None = None,
) -> ChatSearch:
    permission = ChatSearchPermission(engine, sources)
    index = SearchIndex(engine)
    reader = VaultReader(policy, vaults, sources)
    embedder = Embedder(provider, embed_model)
    activity = Activity()
    indexer = Indexer(
        engine=engine,
        index=index,
        permission=permission,
        reader=reader,
        chats=chats,
        embedder=embedder,
        stopped=lambda: stops.status() is not None,
        activity=activity,
        jobs=None if jobfinder is None else JobsSource(jobfinder, sources, jobfinder_reader),
        code=None if projects is None else CodeSource(projects, sources, reader, repo_reader),
        mail=mail,
    )
    retriever = Retriever(
        engine=engine,
        index=index,
        indexer=indexer,
        permission=permission,
        reader=reader,
        embedder=embedder,
    )
    return ChatSearch(permission, index, indexer, retriever, activity)
