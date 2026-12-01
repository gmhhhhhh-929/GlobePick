# -*- coding: utf-8 -*-
"""装配容器（Composition Root）

API 进程与 worker 进程共用同一份接线，避免两处各自 new 一套导致行为漂移。
洋葱由内向外装配：infrastructure → application → （presentation 在 server.py）。

所有外部依赖都是可选的，按「不配就降级」设计：
    DATABASE_URL 未配 → SQLite；= "file" → JSON 文件存储
    REDIS_URL    未配 → 无缓存、无队列、无跨进程事件背板
    QUEUE_ENABLED=0  → 不入队，请求在 API 进程内直接跑（三期行为）
"""
from __future__ import annotations

import hashlib
import os
import asyncio
import logging
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

from app.application.agents.main_agent import MainAgentFactory, SessionRegistry
from app.application.agents.orchestrator import MainAgentOrchestrator
from app.application.agents.search_agent import SearchAgentFactory
from app.application.agents.trade_agent import TradeAgentFactory
from app.application.harness.assertions import SequencingTracker
from app.application.harness.drift_detector import DriftDetector
from app.application.harness.loop_detector import LoopDetector
from app.application.memory.preference_selector import PreferenceSelector
from app.infrastructure.buyer_skills import BuyerSkillStore
from app.application.usecases.catalog_search import CatalogSearchUseCase
from app.infrastructure.central_commerce import build_trade_services
from app.application.usecases.order_usecases import (
    CancelOrderUseCase,
    PlaceOrderUseCase,
    QueryOrderUseCase,
)
from app.domain.queue.ports.task_queue import TaskQueue
from app.infrastructure.cache.cached_embedding_client import CachedEmbeddingClient
from app.infrastructure.cache.redis_cache import RedisCache
from app.infrastructure.cache.semantic_cache import SemanticCache
from app.infrastructure.embedding.openai_embedding_client import OpenAIEmbeddingClient
from app.infrastructure.eventbus import TradeEventBus
from app.infrastructure.persistence.in_memory_repositories import (
    InMemoryProductRepository,
)
from app.infrastructure.persistence.json_file_stores import (
    JsonFileConversationStore,
    JsonFilePreferenceStore,
    JsonFileSessionStore,
)
from app.infrastructure.persistence.sql.repositories import (
    SqlConversationStore,
    SqlPreferenceStore,
    SqlSessionStore,
    bootstrap_schema,
    create_engine,
)
from app.infrastructure.queue.redis_stream_queue import (
    RedisEventBackplane,
    RedisStreamTaskQueue,
)
from app.infrastructure.rag.category_knowledge import (
    bootstrap_category_knowledge,
    build_category_knowledge_base,
)
from app.infrastructure.rerank.http_reranker import HttpReranker
from app.infrastructure.resilience import CircuitBreakerRegistry
from app.infrastructure.settings import Settings, load_settings
from app.infrastructure.identity import IdentityPolicy
from app.infrastructure.prompt_registry import PromptRegistry, toolset_contract
from app.infrastructure.shared_breaker import SharedCircuitBreakerRegistry
from app.infrastructure.throttle import GatewayThrottle
from app.infrastructure.shared_throttle import RedisGatewayThrottle
from app.infrastructure.tracing import setup_tracing, shutdown_tracing
from app.infrastructure.ag_ui_journal import AGUIJournal
from app.infrastructure.queue.archive import QueueArchive
from app.infrastructure.capability_registry import CapabilityRegistry
from app.presentation.ag_ui_runtime import AGUIRuntime
from app.infrastructure.runtime_version import app_source_fingerprint
from app.infrastructure.vector.index_bootstrap import bootstrap_product_index
from app.infrastructure.vector.embedding_identity import embedding_identity
from app.infrastructure.vector.qdrant_product_index import QdrantProductIndex

logger = logging.getLogger(__name__)


def _prompt_fingerprint() -> str:
    """提示词文件指纹，用作语义缓存 namespace 的一部分。

    prompt 一改，旧缓存的回复就不再代表当前 Agent 行为，必须作废。
    读不到文件时返回固定值，不因此阻断启动。
    """
    path = Path(__file__).resolve().parent / "application" / "prompts" / "globex.yml"
    try:
        return hashlib.sha256(path.read_bytes()).hexdigest()[:8]
    except OSError:
        return "noprompt"


@dataclass
class Container:
    settings: Settings
    bus: TradeEventBus
    orchestrator: MainAgentOrchestrator
    cache: RedisCache
    semantic_cache: SemanticCache
    task_queue: Optional[TaskQueue]
    backplane: Optional[RedisEventBackplane]
    query_order: QueryOrderUseCase
    cancel_order: CancelOrderUseCase
    product_repo: InMemoryProductRepository
    embedder: Any
    vector_index: QdrantProductIndex
    knowledge_base: Any
    db_engine: Any
    confirmations: Any = None
    trade_store: Any = None
    trade_db_engine: Any = None
    runtime: dict = field(default_factory=dict)
    ag_ui_runtime: Any = None
    session_store: Any = None
    identity_policy: Any = None
    prompt_registry: Any = None
    context_service: Any = None
    model_registry: Any = None
    model_service: Any = None
    automation_service: Any = None
    automation_task: Any = None
    image_search: Any = None

    async def startup(self) -> None:
        """先核验统一交易中心，再启动会话和检索能力；交易不可降级。"""
        if self.trade_store is None or not getattr(self.trade_store, "remote", False):
            raise RuntimeError("运行服务需要统一交易中心，禁止回退本地订单或目录库存")
        await self.trade_store.ready()
        self.product_repo.bind_offers(self.trade_store.get_offers)
        if self.image_search is not None:
            await self.image_search.start()
        if self.context_service is not None:
            await self.context_service.startup()
        if self.ag_ui_runtime is not None:
            await self.ag_ui_runtime.startup()
            from app.infrastructure.automation_store import AutomationStore
            from app.application.automation import AutomationService
            store = AutomationStore(self.ag_ui_runtime.journal.path)
            await store.initialize()
            self.automation_service = AutomationService(store, self.ag_ui_runtime, self.model_registry, self.session_store)
        if self.db_engine is not None and (self.trade_store is None or self.db_engine is not self.trade_db_engine):
            try:
                await bootstrap_schema(self.db_engine)
            except Exception as err:  # noqa: BLE001
                logger.warning("数据库建表失败，持久化能力不可用：%s", err)
        if isinstance(self.task_queue, RedisStreamTaskQueue):
            try:
                await self.task_queue.ensure_group()
            except Exception as err:  # noqa: BLE001
                logger.warning("队列消费者组创建失败：%s", err)
        index_ready = await bootstrap_product_index(self.product_repo, self.embedder, self.vector_index)
        if getattr(self.vector_index, 'required', False) and not index_ready:
            raise RuntimeError('显式共享商品向量未通过身份/文本核验，拒绝把 BM25 降级当作 RAG 已接通')
        if getattr(self.settings, "category_knowledge_mode", "shared") == "fixture":
            await bootstrap_category_knowledge(self.knowledge_base)
        mode = self.settings.automation_worker_mode
        if mode not in {"embedded", "external", "off"}:
            raise ValueError("AUTOMATION_WORKER_MODE 只支持 embedded、external、off")
        if mode == "embedded" and self.automation_service is not None:
            from app.application.automation import AutomationWorker
            self.automation_task = asyncio.create_task(AutomationWorker(self.automation_service).run(), name="automation-worker")

    async def shutdown(self) -> None:
        if self.automation_task is not None:
            self.automation_task.cancel()
            await asyncio.gather(self.automation_task, return_exceptions=True)
        if self.context_service is not None:
            await self.context_service.shutdown()
        if self.ag_ui_runtime is not None:
            await self.ag_ui_runtime.shutdown()
        if isinstance(self.session_store, JsonFileSessionStore):
            await self.session_store.close()
        for session in list(getattr(self.orchestrator._sessions, "_agents", {})):
            await self.orchestrator._sessions.invalidate(session)
        if self.image_search is not None:
            await self.image_search.close()
        if getattr(self.trade_store, "remote", False):
            await self.trade_store.client.close()
        await self.vector_index.close()
        await self.cache.close()
        if self.trade_db_engine is not None and self.trade_db_engine is not self.db_engine:
            await self.trade_db_engine.dispose()
        if self.db_engine is not None:
            await self.db_engine.dispose()
        await asyncio.to_thread(shutdown_tracing)


async def build_container() -> Container:
    source_fingerprint = app_source_fingerprint()
    settings = load_settings()
    bus = TradeEventBus()
    trade_store, confirmations = build_trade_services(settings, bus)
    identity_policy = IdentityPolicy.from_settings(settings)
    project_root = Path(__file__).resolve().parent.parent
    prompt_registry = PromptRegistry(settings.data_dir / "prompts" / "registry.sqlite3",
        toolset_contract(project_root, web_search_enabled=bool(settings.tavily_api_key)), pinned_version=settings.prompt_pin_version)
    await asyncio.to_thread(prompt_registry.bootstrap, project_root / "app/application/prompts/globex.yml")
    setup_tracing(settings)

    # ---- Infrastructure ----
    product_repo = InMemoryProductRepository()
    shared_catalog_url = os.getenv('AGENT_SHARED_CATALOG_URL', '').strip()
    if shared_catalog_url:
        from app.infrastructure.vector.shared_product_index import SharedProductVectorIndex
        vector_index = SharedProductVectorIndex(settings, shared_catalog_url)
    else:
        vector_index = QdrantProductIndex(settings)

    cache = RedisCache(settings.redis_url)
    raw_embedder = OpenAIEmbeddingClient(settings)
    embedder = (
        CachedEmbeddingClient(raw_embedder, cache, embedding_identity(settings))
        if cache.enabled
        else raw_embedder
    )
    semantic_cache = SemanticCache(
        cache,
        embedder,
        threshold=settings.semantic_cache_threshold,
        enabled=settings.semantic_cache_enabled,
        # 模型名 + 提示词指纹入 key：改 prompt 或换模型后旧回复自动失效
        namespace=f"{settings.llm_model}:{_prompt_fingerprint()}",
    )
    # 正式模式不构建或灌入本地合成知识索引，也不将它作为服务故障回退。
    knowledge_base = build_category_knowledge_base(settings) if settings.category_knowledge_mode == "fixture" else None

    # 队列与事件背板都依赖 Redis：没有 Redis 就退回单进程直跑
    task_queue: Optional[TaskQueue] = None
    backplane: Optional[RedisEventBackplane] = None
    if cache.enabled and settings.queue_enabled:
        task_queue = RedisStreamTaskQueue(cache.client, QueueArchive(settings.data_dir / "queue_archive.db"))
        backplane = RedisEventBackplane(cache.client)
        # 关键：worker 与 API 是两个进程，不接背板前端收不到 worker 产生的事件
        bus.attach_backplane(backplane)
        logger.info("队列已启用（Redis Stream），事件走跨进程背板")
    else:
        logger.info("队列未启用，意图在当前进程内直接执行")

    # 存储形态
    use_database = settings.database_url != "file"
    db_engine = create_engine(settings.database_url) if use_database else None
    if db_engine is not None:
        preference_store = SqlPreferenceStore(db_engine)
        session_store = SqlSessionStore(db_engine)
        conversation_store = SqlConversationStore(db_engine)
        logger.info("持久化形态：%s", db_engine.url.get_backend_name())
    else:
        preference_store = JsonFilePreferenceStore(settings.data_dir)
        session_store = JsonFileSessionStore(settings.data_dir)
        conversation_store = JsonFileConversationStore(settings.data_dir)
        logger.info("持久化形态：本地 JSON 文件（DATABASE_URL=file）")

    # 交易只有中央权威；本地数据库只用于会话等产品数据，不再读取或播种旧订单库。
    trade_db_engine = None

    # 熔断注册表：开 BREAKER_SHARED 且 Redis 可用时跨实例共享，否则进程内
    if settings.breaker_shared and cache.enabled:
        circuit_registry = SharedCircuitBreakerRegistry(
            cache,
            failure_threshold=settings.tool_failure_threshold,
            reset_seconds=settings.tool_circuit_reset_seconds,
        )
        logger.info("熔断状态：Redis 跨实例共享")
    else:
        circuit_registry = CircuitBreakerRegistry(
            failure_threshold=settings.tool_failure_threshold,
            reset_seconds=settings.tool_circuit_reset_seconds,
        )
    # 全进程唯一的网关配额闸门：三个 Agent 工厂共用，否则各限一份等于没限
    throttle = (
        RedisGatewayThrottle(
            cache.client,
            max_concurrency=settings.llm_max_concurrency,
            min_interval_seconds=settings.llm_min_interval_seconds,
            namespace=f"{settings.llm_base_url}\n{settings.llm_model}",
        ) if cache.enabled else GatewayThrottle(
            max_concurrency=settings.llm_max_concurrency,
            min_interval_seconds=settings.llm_min_interval_seconds,
        )
    )
    throttle_groups = {'current-gateway': throttle}
    def throttle_for(group):
        if group not in throttle_groups:
            throttle_groups[group] = (RedisGatewayThrottle(cache.client,
                max_concurrency=settings.llm_max_concurrency,
                min_interval_seconds=settings.llm_min_interval_seconds,
                namespace='model-quota:' + group) if cache.enabled else GatewayThrottle(
                max_concurrency=settings.llm_max_concurrency,
                min_interval_seconds=settings.llm_min_interval_seconds))
        return throttle_groups[group]

    from app.infrastructure.model_registry import ModelRegistry
    model_registry = ModelRegistry(settings) if hasattr(session_store, 'model_binding') else None
    if model_registry is not None:
        await model_registry.initialize()

    # 护栏判定器同样全进程唯一：按会话累积状态，需跨 Agent 实例与轮次共享
    sequencing_tracker = SequencingTracker()
    loop_detector = LoopDetector(repeat_threshold=settings.loop_repeat_threshold)
    # 漂移检测默认关：它会改变模型行为（并可选地额外调轻量模型），
    # 必须是显式开启的选择；关时注入 None，主链路零开销
    drift_detector = DriftDetector() if settings.drift_detect_enabled else None

    from app.infrastructure.rerank.factory import create_reranker
    reranker = create_reranker(settings, throttle=throttle, bus=bus)

    # ---- Application ----
    catalog_search = CatalogSearchUseCase(
        product_repo, embedder=embedder, vector_index=vector_index, reranker=reranker,
        hybrid_enabled=settings.hybrid_recall_enabled,
        hybrid_lexical_weight=settings.hybrid_lexical_weight,
        hybrid_vector_weight=settings.hybrid_vector_weight,
        recall_candidates=settings.recall_candidates,
    )
    place_order = PlaceOrderUseCase(confirmations)
    query_order = QueryOrderUseCase(trade_store)
    cancel_order = CancelOrderUseCase(confirmations)

    search_factory = SearchAgentFactory(
        settings, catalog_search, bus, knowledge_base, circuit_registry, throttle, throttle_factory=throttle_for,
    )
    image_search = None
    if settings.multimodal_search_enabled:
        import math
        if not math.isfinite(settings.multimodal_min_score) or not 0 <= settings.multimodal_min_score <= 1:
            raise ValueError("MULTIMODAL_MIN_SCORE 必须为 0 到 1 的有限值")
        from app.infrastructure.media_store import MediaStore
        from app.infrastructure.image_decoder import ImageDecoder
        from app.infrastructure.embedding.multimodal_client import MultimodalClient
        from app.infrastructure.vector.qdrant_image_index import QdrantImageIndex
        from app.application.usecases.image_search import ImageSearchService
        image_embedder=MultimodalClient(settings.multimodal_base_url,Path(settings.multimodal_token_file or settings.data_dir / "multimodal-token"))
        image_search=ImageSearchService(MediaStore(settings.data_dir / "media.db"),ImageDecoder(settings.data_dir),image_embedder,
            QdrantImageIndex(settings.data_dir / "image-qdrant",image_embedder.key,demo=settings.multimodal_demo),
            catalog_search,product_repo,threshold=settings.multimodal_min_score)
        search_factory.image_search=image_search
    trade_factory = TradeAgentFactory(
        settings, place_order, query_order, cancel_order, bus, circuit_registry, throttle, throttle_factory=throttle_for,
    )
    # 规范化事实与向量同库提交；默认长期记忆走语义检索。
    from app.infrastructure.semantic_memory import SemanticPreferenceStore, PreferenceDistiller
    from app.infrastructure.llm import create_chat_model
    async def distillation_model(buyer_id):
        from app.infrastructure.context import CommerceContext, CommerceContextSnapshot
        current = CommerceContext.current()
        if current is not None and current.model_runtime is not None:
            return create_chat_model(settings, stream=False, throttle=throttle, bus=bus, throttle_factory=throttle_for)
        token = CommerceContext.set(CommerceContextSnapshot('preference-editor', buyer_id, 'zh-CN', 'CNY'))
        try:
            if model_registry is not None:
                snapshot = await model_registry.resolve_default(buyer_id=buyer_id)
                CommerceContext.set_model(snapshot, model_registry.runtime(snapshot))
            return create_chat_model(settings, stream=False, throttle=throttle, bus=bus, throttle_factory=throttle_for)
        finally:
            CommerceContext.reset(token)

    preference_store = SemanticPreferenceStore(
        settings.data_dir / "buyer_memory.db", preference_store,
        PreferenceDistiller(model_factory=distillation_model),
        embedder, settings.embedding_model + ":" + str(settings.embedding_dim),
    )
    preference_selector = preference_store
    from app.infrastructure.shopping_forms import ShoppingFormStore
    main_factory = MainAgentFactory(
        settings, search_factory, trade_factory, bus, preference_store, circuit_registry, throttle,
        throttle_factory=throttle_for,
        sequencing=sequencing_tracker,
        loop_detector=loop_detector,
        preference_selector=preference_selector,
        capability_registry=CapabilityRegistry(settings.data_dir / "capabilities.db"),
        buyer_skill_store=BuyerSkillStore(settings.data_dir / "buyer_skills.db"),
        shopping_form_store=ShoppingFormStore(settings.data_dir / "shopping_forms.db"),
    )
    from app.infrastructure.extension_store import ExtensionStore
    from app.application.extension_service import ExtensionService
    main_factory.extension_service = ExtensionService(ExtensionStore(settings.data_dir / "extensions.db"), main_factory.buyer_skill_store)
    main_factory.extension_service.model_registry = model_registry
    from app.application.extension_agents import ExtensionAgentRunner
    main_factory.extension_service.trial_runner = ExtensionAgentRunner(main_factory.extension_service,search_factory,settings,bus,throttle,throttle_factory=main_factory._throttle_factory)
    main_factory.extension_service.agent_runners.add(main_factory.extension_service.trial_runner)
    main_factory.extension_service.allow_agent_scripts = settings.identity_mode == "hmac"
    from app.infrastructure.extension_skills import ExtensionSkillStore
    main_factory.buyer_skill_store = ExtensionSkillStore(main_factory.buyer_skill_store, main_factory.extension_service.store)
    sessions = SessionRegistry(main_factory, session_store, enforce_owner=settings.session_owner_binding, prompt_registry=prompt_registry, model_registry=model_registry)
    orchestrator = MainAgentOrchestrator(
        sessions, bus, preference_store, conversation_store, semantic_cache,
        output_guard_enabled=settings.output_guard_enabled,
        loop_detector=loop_detector,
        token_budget_total=settings.token_budget_total,
        drift_detector=drift_detector,
        preference_selector=preference_selector,
        preference_top_k=settings.preference_top_k,
        session_lease_factory=task_queue.session_lease if task_queue is not None else None,
        evidence_store=search_factory.evidence_store,
        trade_state_provider=confirmations.agent_state,
    )

    from app.application.agents.context_service import ContextService
    from app.application.agents.model_selection import ModelSelectionService
    orchestrator.image_search = image_search
    return Container(
        image_search=image_search,
        settings=settings,
        model_registry=model_registry,
        model_service=ModelSelectionService(model_registry, sessions, orchestrator, session_store) if model_registry else None,
        bus=bus,
        orchestrator=orchestrator,
        context_service=ContextService(orchestrator, session_store, search_factory.evidence_store, confirmations, settings),
        cache=cache,
        semantic_cache=semantic_cache,
        task_queue=task_queue,
        backplane=backplane,
        query_order=query_order,
        cancel_order=cancel_order,
        product_repo=product_repo,
        embedder=embedder,
        vector_index=vector_index,
        knowledge_base=knowledge_base,
        db_engine=db_engine,
        confirmations=confirmations,
        trade_store=trade_store,
        trade_db_engine=trade_db_engine,
        runtime={"app_source_sha256": source_fingerprint},
        ag_ui_runtime=AGUIRuntime(AGUIJournal(settings.data_dir / "ag_ui_runs.db",
            learning_enabled=settings.learning_capture_enabled,
            learning_versions={"source_sha256": source_fingerprint, "model": settings.llm_model}), orchestrator, confirmations),
        session_store=session_store,
        identity_policy=identity_policy,
        prompt_registry=prompt_registry,
    )
