# Agent Core 核心功能与数据设计

日期：2026-10-18，Asia/Shanghai。状态：**拟议逻辑合同，待审核**。下列逻辑实体名称不表示已创建同名 SQL 表。首轮通过适配器读写原存储，不借抽取底座重建两个产品的运行数据库。

关联：[总方案](2026-10-18-agent-core-技术实现方案.md)、[迁移与验收](2026-10-18-agent-core-拆分迁移与双工程验收清单.md)。

## 1. 数据分层与所有权

| 数据层 | 所有者 | 共用方式 |
| --- | --- | --- |
| 技术运行数据 | 各产品安装环境/工作空间/有权操作者 | 共用 Schema 与存储接口；会话、记忆、凭据不默认跨产品共享 |
| 电商主数据与业务事实 | standalone 的本项目业务核心，或 ecosystem 的唯一业务中心 | 同一商品身份、渠道 Offer、订单行、库存台账；两端保留各自视图 |
| 检索/页面投影 | 各产品读取模型 | 可重建，带主数据版本；不成为第二个库存或订单写入权威 |
| 教学初始化材料 | 版本化数据集 | 同一版本来源维护，完整快照随产品交付；初始化真实入库，后续业务操作不被种子重置 |
| 验收证据 | 每次隔离评测目录 | 原始报告不覆盖；源码、模型、数据、题集分别固定 |

共同电商事实不等于把买家聊天、商家私有规则、模型密钥或全部知识库公开给另一端。身份映射、字段可见性与业务访问权由可信鉴权决定。

## 2. 通用身份、引用与版本合同

拟定 Scope：

```text
DataScope:
  installation_id             # 安装环境身份
  application_id              # globex / voyager
  workspace_id                # 产品实际工作空间
  owner_type, owner_id        # 资源归属；workspace级资源可无个人owner

Principal:
  principal_type, principal_id
  granted_permissions         # 来自产品鉴权，不能来自模型自由文本

RunScope:
  data_scope, actor, session_id, run_id
  parent_run_id, branch_id, correlation_id
```

映射：Globex 使用可信 `buyer_id` 作为 buyer 主体，安装环境作为 workspace；Voyager 使用认证会话中的 `tenant_id` 作为 workspace、`actorId` 作为 merchant_operator。两边相同字符串（例如 owner）不意味着同一身份。Prompt/模型可以是授权的工作空间级资源，私人会话与记忆仍按所有者隔离。

拟定不可变引用：

```text
ArtifactRef:
  kind, namespace, id, revision
  schema_version
  hash_algorithm, hash_version, content_hash
  source_system, legacy_ref
```

不同 hash 用途单独命名：源码树、请求、配置、原始消息、工具结果、文档正文、数据集和报告不互相冒充。新合同固定 canonical JSON 规则、UTF-8、有限数值与字段顺序；旧引用保存原 hash 和 `legacy_hash_kind`，不重算后冒充历史同一引用。

每次运行冻结：公共包版本与实际源码树、AgentScope/StateCodec版本、模型修订与配置 hash、Prompt 发布/分配、工具集合、已载入 Skill、知识/索引来源、上下文与 Harness 策略。资源后续修改只影响后续选择与运行。

## 3. Foundation 核心逻辑数据字典

以下合同可以映射为现有 SQL、JSON envelope、文件或向量库；不要求首轮统一物理表。

| 实体 | 核心字段 | 约束/生命周期 |
| --- | --- | --- |
| ModelProfileVersion | profile_id, revision, provider, model, kind, endpoint, context_window, output_limit, temperature, thinking, credential_ref, credential_revision, pricing_ref, config_hash, enabled | 历史修订可定位；公开 DTO 不含密钥 |
| ModelBinding | scope, purpose/role, profile_ref, revision | 经营/购物、翻译、摘要、embedding/rerank分别绑定，运行时固定 |
| ModelProbe | probe_id, profile_ref, config_hash, requested_capabilities, results, observed_model, status, created_at, expires_at | config变化失效；真实 chat/tool/JSON/向量结果与异常分别记录 |
| CredentialReference | provider, opaque_ref, revision, storage_kind, revoked_at | 底座调用运行时解析接口；值不进快照/日志；旧运行的引用按保留策略解析 |
| RequestRecord | request_id, scope, session/run/branch, purpose, attempt, model_ref, request_hash, status, started/ended_at, latency, error_code | STARTED→COMPLETED/FAILED/CANCELLED；终态一次收口，断流关闭也结算 |
| UsageRecord | input/output/total_tokens, cache_read/write_tokens, provider_fields, actual_source, estimated_input, estimator_ref, completeness | 未知为null并说明；SDK默认0不冒充供应商报告0 |
| PriceSchedule/Cost | pricing_ref, currency, unit_rates, effective_at, source; amount, calculation_basis, completeness | Decimal精确计算；不同币种分列，缺价不算总费用 |
| Session | session_id, owner_scope, title, archived, revision, engine, state_codec_version, model/skill_selection | 清空/归档/恢复为明确操作；鉴权先于读取 |
| Message | message_id, session_id, role, content_blocks, sequence, tool_call_id, created_at, source_ref | 原始内容保留；调用/回执ID稳定；不能用摘要覆盖原文 |
| Run | run_id, parent_run_id, session_id, branch_id, status, budget_ref, frozen_refs, error, created/ended_at | queued/running/terminal明确；分支不能自行扩权或追加独立无限预算 |
| RunEvent | run_id, sequence, type, payload_schema, payload_ref, created_at | run+sequence唯一；持久化成功后可对外确认，保留原传输适配 |
| SessionWriteClaim | session_id, owner_token, revision, fence, expires_at, capabilities | 必须CAS；多实例部署要求持久fencing。Voyager首轮保留单实例能力，未提供的能力不得虚称支持 |
| Checkpoint | checkpoint_id, session/run, engine_version, state_schema_version, revision/fence, state_payload, source_hash | StateCodec显式转换；不兼容不静默丢字段或清会话 |
| ToolDefinition | name, schema_version, input/output_schema_hash, read_only, capability_requirements, executor_ref | 参数合同与实际注册相同；超时/限额与权限可核对 |
| ToolReceipt | call_id, definition_ref, argument_hash, result_ref, status, observed_at, source_versions | 结果指向实际业务/知识来源；UI与模型消费同一受控事实 |
| PromptVersion | prompt_id, role_key, revision, body/schema, content_hash, toolset_hash, safety_contract_ref | role列表由应用提供；固定不可覆盖安全底座 |
| PromptDeployment/Assignment | deployment_id, baseline/candidate_refs, rollout_bps, evidence_ref, scope/会话分配, revoked_at | 保留Globex灰度/会话分配能力；Voyager可只使用激活/回滚子集 |
| SkillVersion/Head | skill_id, revision, manifest, body, hash, allowed_tools, execution_kind, enabled, builtin_base_hash, head_ref | 按需加载；仅收窄权限；instruction与可执行沙箱扩展分开 |
| CapabilityGrant | resource/version, subject_scope, allowed_operations, approval_ref, revision, expires_at | 目录可见不等于授权；MCP/脚本/自定义Agent各自检查 |
| KnowledgeDocumentVersion | document_id, revision, title, content/artifact_ref, source_hash, platform/category, effective/expiry, source_kind, visibility | 历史原文与当前head分开；业务有效性由产品策略判断 |
| KnowledgeChunk | chunk_id, document_ref, start/end, text_hash, chunker_version, terms, media_ref | 稳定来源与偏移；分块版本变化须重建索引 |
| IndexRevision | index_id, document/data_refs, embedding_provider/model/config_hash/dimension, chunker_version, status | 向量空间/配置绑定；不混旧向量；失败索引不标完成 |
| RetrievalTrace/Evaluation | query_hash/受控query_ref, scope/filter, hits, stage_scores, document/index_refs, rerank_ref, cases/metrics | 词法/向量/重排分数来源明确；无结果、过期、降级有状态 |
| ContextProjection/Archive | snapshot_id, session/run, original_hash, projected_hash, policy_ref, original/投影refs, archived_call_ids, budget_audit | 保留系统/当前目标/未完成工具配对；大回执省略明确可回查 |
| ContextSummary | summary_id, archive_hash, coverage, included/omitted信息, real_request_id, content, status, extraction_version | MODEL_SUMMARY或明确DEGRADED；真摘要占预算；不把容器repr当正文 |
| MemoryFact/Vector | fact_id, owner_scope, category, content_ref, source/confirmed_at, revision, expires/revoked_at, embedding_provenance | 明确确认或应用既有授权流程；事实/向量一致提交，撤销与删除审计不保留已删正文 |
| HarnessReport | report_id, profile, suite/scenario_hash, effective_source_manifest, dataset/model/provider/config_refs, matrix, raw_requests_ref, gates | contracts、真实smoke、功能回归、收益release分开；缺场景不通过 |
| ResourceAudit/Artifact | actor, action, target_ref, before/after_refs, time; blob_id, owner_scope, content_hash, mime, retention | 附件/归档/报告可回查，访问由身份控制；不复制秘密到审计 |

缓存、队列、媒体、扩展、自动化与学习发布是可选技术合同：保留 namespace/TTL、job lease/fence、connector catalog hash/审批、附件归属与有效期、outbox来源及审核版本。首轮尚未抽入的实现继续在 Globex 工作，不因“公共包暂未提供”删除能力。

## 4. 存储端口与现实现映射

首批接口按实际需要拆小：`ModelClient`、`CredentialProvider`、`ModelProfileStore`、`RequestLedger`、`SessionStore`、`ContextArchive`、`PromptRepository`、`SkillRepository`、`KnowledgeRepository/VectorIndex`、`MemoryStore`、`EventSink`、`AuthorizationPolicy`、`ArtifactStore`。不能一个万能Repository暴露任意业务表。

| 数据 | Globex现存储/关键表 | Voyager现存储/关键表 |
| --- | --- | --- |
| 模型/票据/默认值 | models.sqlite3：model_profiles/model_secrets/model_validation_tickets/model_buyer_defaults | agent_model_profiles/probes/roles，环境引用或本机vault |
| 请求计量 | ContextVar sink、遥测与评测真实请求证据；不默认持久保存所有买家提示词 | agent_model_requests逐请求账本 |
| 会话/状态 | conversation_sessions/messages/events、agent_session_states | agent_sessions/agent_messages/agent_runs |
| 写入领取/模型切换 | session_write_claims、session_model_bindings/runs、context_checkpoints/operations | 聚合revision与BEGIN IMMEDIATE、现有运行队列/互斥 |
| 事件/恢复 | ag_ui_runs.db：agui_sessions/runs/events，持久seq与lease | run_events、fork_runs及运行检查点 |
| Prompt | prompts/registry.sqlite3：prompt_versions/deployments/assignments/revocations | agent_prompt_versions/releases |
| 技能/能力 | buyer_skills.db版本/heads、capabilities.db审核/会话策略，extensions桥接 | agent_skills/skill_versions，builtin版本保护 |
| 知识 | knowledge Markdown/manifest、Qdrant知识集合；当前不是完整历史原文版本库 | knowledge_documents/versions/chunks/indexes、retrieval_traces/evaluations |
| 记忆 | buyer_memory.db：memory_facts/migrations/audit，事实+向量同事务 | agent_memories，按actor确认/过期/撤销 |
| 归档/上下文 | context_evidence.db、SQL检查点与全量state | agent_context_snapshots、session checkpoint |
| 扩展/连接器 | extensions.db版本/head/grants/checks/evaluations/script_runs/connectors | 当前instruction skill和产品tool，不假设已有同款MCP执行 |
| 媒体 | media.db附件/商品媒体/embedding jobs | 当前商品媒体与业务附件适配 |
| 自动化/学习 | ag_ui_runs.db同库相关表，终态事务写learning outbox | 不为抽包新增自动化/学习业务 |
| 业务订单/库存 | orders/order_items/trade_sku_inventory等 | business_orders/merchant_products/inventory_movements等 |

最后一行属于commerce域，不能通过共享SQLAlchemy Base或Voyager Repo把它们纳入技术底座所有权。Globex AGUI日志与learning outbox当前存在同事务边界，抽事件接口时保留该原子性；Redis at-least-once任务不能声明业务exactly-once。

Voyager技术聚合物理结构是 `tenant_id,id,revision,data_json,updated_at`，主键 `(tenant_id,id)`，业务字段在JSON内。Globex存在规范SQL表、多技术SQLite、文件/向量/Redis。第一轮由适配器转换DTO，历史记录不要求批量新增所有规范化列。

Globex知识旧版本若未保存完整正文，适配器明确返回历史原文不可用，不能回当前正文冒充旧版本；补齐版本库是单独明确的数据增强。与此类似，底座能力目录应声明适配器支持的合同，不能以空数组/成功占位补缺。

## 5. 不变式与生命周期

- 权限：可信Scope先建立；工具、归档、知识、会话与缓存都带范围；用户选择Skill不能扩大工具权限；业务确认仍由产品界面独立触发。
- 原文：消息/工具配对完整；全量state、归档、projection、summary分层；回查按source ref/hash定位，过往经营数量仍须重新查询。
- 预算：对话、fork、摘要、修正、翻译及同run向量/重排请求全计量；取消不遗留STARTED账本或悬挂stream。
- 证据：知识/业务/技能/工具结果区分，资料正文不能成为指令；商品卡/订单卡只由受控回执适配，模型不能生成可执行UI数据。
- 版本：模型探测、知识索引、能力授权与源码升级均校验对应配置；已开始的运行不读取管理员新head替换已冻结版本。
- 恢复：revision/fence保证原有会话不被旧worker覆盖；不支持持久租约的适配器不能启用多实例写模式。
- 密钥：Globex Fernet与Voyager 0600文件各自适配；不因抽取转成更弱存储；运行/评测不记录secret value。
- 行为：默认缓存、预算阈值、回退、模型、Prompt正文、业务顺序保持；新优化单独有基线和收益验收。

## 6. commerce-core核心数据（后续业务包）

下面是生态设计范围，不代表本轮已联通。standalone各产品本地权威；ecosystem使用同一个中心服务和业务数据库，禁止各自独立修改权威库存。

| 实体 | 核心字段 | 关系与约束 |
| --- | --- | --- |
| Ecosystem/Party/Access | ecosystem_id、buyer_id、merchant_id、operator_id、授权关系 | 买家、商家、操作者身份分开；不同学员环境不默认互通 |
| ProductMaster | product_id、canonical_ref、title、brand、category、attributes、provenance、revision | 通用SPU事实；来源相同不代表货权相同 |
| ProductVariant | variant_id、product_id、specifications | 商品规格身份 |
| MerchantSku | merchant_sku_id、merchant_id、variant_id、sku_code、cost/currency、物理属性、status | `(merchant_id,sku_code)`唯一；不能用人写SKU作跨商家全局ID |
| Shop/ChannelOffer | shop_id、channel、site；offer_id、merchant_sku_id、external_listing/sku、locale、currency、price、status | 同一货品可在多个渠道不同价销售 |
| CheckoutGroup/Order | checkout_group_id、order_id、buyer_id、merchant_id、shop_id、currency、trade/payment/fulfillment状态 | 跨商家或币种拆子单；订单确认不等于付款 |
| OrderLine | order_line_id、order_id、offer_id、merchant_sku_id、ordered/cancelled/refunded等数量、price/title/tax快照 | 稳定行ID；历史成交快照不随当前商品改写 |
| Payment/RefundFact | fact_id、order_id、amount、currency、status、provider/source_ref、evidence、version | 自建支付事实；真实资金交易不由教学服务推断 |
| InventoryBalance | merchant_sku_id、warehouse_id、sellable_on_hand、reserved、quarantined、revision | 首轮单主仓；available=sellable_on_hand-reserved，physical=sellable_on_hand+quarantined |
| InventoryReservation | reservation_id、order_line_id、inventory_key、quantity、committed/released数量、status、expires_at | 一份预留；审单/同步不重复预留；过期与履约竞争受事务控制 |
| InventoryMovement | movement_id、operation_id、stock/reserved/quarantine delta与余额、reference、actor、evidence | 追加不可变；入库/预留/释放/出库/退货均可追溯 |
| FulfillmentPackage/Allocation | package_id、order_id、line_id+quantity分配、carrier、tracking、label/outbound/platform状态 | 支持部分履约；出库、平台受理与确认分开 |
| ReturnCase/Disposition | return_id、line_id、quantity、received/disposition、refund_ref、evidence | 实收与退款分开；可售回库和隔离分别记账 |
| Purchase/Receipt | purchase_id、merchant_sku、quantity、currency/cost、receipt good/bad与凭据 | 保留Voyager采购收货事实，不能确认采购就加库存 |
| Settlement/BankReceipt | bill_id、order/shop、原币费用、expected/received/bank_fee、来源版本与采纳记录 | 销售、付款、利润、应结、到账各自独立 |
| ExternalIdentityMap | source_system、channel、shop、external_id/line_id、canonical_ref | 组合唯一；旧编号保留；不靠名称相似自动合单 |
| Idempotency/Outbox/Inbox | scope+operation key、request_hash、result；event_id、aggregate_id/version、payload_ref、consumer游标 | 重试不重复写；业务与outbox同事务，消费去重且拒绝旧版本覆盖 |
| Dataset/Migration | dataset_id/version/hash、imported_at、migration版本/审计 | 相同版本不同内容拒绝静默覆盖；种子只初始化明确空缺 |

拟定唯一库存命令：`receive/reserve/release/commit_outbound/return_disposition/adjust`。调用均检查身份、幂等键、对象版本、数量守恒与凭据，在一个库存事务中记录余额、预留和不可变流水。两个应用都调用此入口；不存在两个独立扣减方。

未来共同数据关系：

```mermaid
erDiagram
    PRODUCT_MASTER ||--o{ PRODUCT_VARIANT : contains
    PRODUCT_VARIANT ||--o{ MERCHANT_SKU : supplied_as
    MERCHANT_SKU ||--o{ CHANNEL_OFFER : sold_as
    ORDER ||--|{ ORDER_LINE : contains
    CHANNEL_OFFER ||--o{ ORDER_LINE : purchased_as
    ORDER_LINE ||--o{ INVENTORY_RESERVATION : reserves
    MERCHANT_SKU ||--o{ INVENTORY_MOVEMENT : changes
    ORDER_LINE ||--o{ PACKAGE_ALLOCATION : fulfilled_by
```

## 7. 两工程业务数据迁移约束

- Globex现 `orders/order_items`、`trade_sku_inventory`与Voyager现 `local_platform_orders`、`business_orders`、`merchant_products`先保持。目录首次复制不是实时共同主库。
- 3700来源SPU是教学资料，不直接建立“泡”的货权、资产、成本和可售库存；只有核对的MerchantSku及期初/采购事实进库存账。
- Globex确认订单目前直接减stock，Voyager出库减stock与reserved。联通前明确旧余额表示及旧订单占用，先生成迁移预览、映射与盘点差异；不凭目录种子猜回真实余额。
- Globex金额为minor整数，Voyager为Decimal字符串；依据版本化币种小数位表精确转换，保留源值、币种和价格快照，禁止float互转或未知币种默认USD。
- 交易/支付/审单/履约分开；未有付款证据保留未知，不把CONFIRMED映射PAID。
- 原始平台观察、ERP工作单和中心主单用稳定关系关联；商品/订单查询投影可重建，外部单号不能单列全局唯一。
- 技术抽取与业务合库分别迁移。后者先只接一个泡商家、一个Globex自建渠道，再扩展；不顺带接真实Amazon等外部店铺。

## 8. 状态迁移、兼容与回滚

首轮由 `StateCodec(engine_version,state_schema_version)` 读取旧checkpoint；旧引用、原数据与旧错误语义保留。公共DTO增加字段采用默认兼容或sidecar元数据，不能重新初始化既有会话、模型或库存。

每个存储适配器声明支持的原子性、CAS/fence、历史版本与索引能力。异常显式返回，不以“成功但空结果”代替未实现。跨多个技术库的资源变更不伪装成一个全局事务，按原子边界和补偿/发布记录处理。

必要schema迁移先做一致性备份、dry-run与前后数量/引用/hash核对；产品分别有迁移版本。升级与回滚同时考虑源码、adapter、依赖、StateCodec和资源引用；破坏性迁移不能仅降代码版本。

交付教材中提供数据字典、存储映射、一次模型请求/知识检索/压缩回查的完整链路。学员从根目录测试底座，修改会影响自己的工程；源码hash标明本地修改，但不因此禁止运行。
