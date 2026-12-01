# Agent Core 技术实现方案

日期：2026-10-18，Asia/Shanghai。状态：**待用户审核的技术设计，尚未执行运行代码拆分**。

本轮需求是先把拆分边界、核心功能和核心数据讲清楚供审核。源码与数据库迁移、双工程全量测试及真实模型复验在审核后执行。历史测试报告只作追溯，不作为本次拆分验收结果。

## 1. 目标与四项设计决策

1. 内部维持三个工程目录：公共工程、Globex、Voyager。现有两个产品路径保留，不搬动课程工程目录。
2. 公共工程分包：`agent-core` 是技术能力；`commerce-core` 是后续共同商品、订单、库存业务；可选 `agent-core-ui` 复用前端逻辑。业务数据不混入技术包。
3. 每个产品交付完整源码副本，采用本工程内部相对路径可编辑安装；单买一门课程可以独立安装、初始化、运行、测试与修改。
4. 先保持既有行为抽取技术机制，通过现存储适配器兼容数据；共同电商数据联通单独分阶段执行。技术抽取阶段不改变交易、库存、付款、权限或默认模型策略。

公共机制在公共工程维护一个实现。两个产品中的副本由固定版本源码分发维护，不靠人工分别修两份。产品可以采用不同底座版本，升级逐项目验证。

## 2. 当前工程事实与优先缺口

本轮只读盘点覆盖 Globex 513 个、Voyager 128 个源码/测试/依赖及随代码资源文件。精确清单和哈希见[源码盘点](research/2026-10-18-current-source-inventory.json)。这是工作区快照，不代表仅靠 Git HEAD 可以复原现状；实施前须重新冻结。

| 范围 | Globex 当前实现 | Voyager 当前实现 | 拆分处理 |
| --- | --- | --- | --- |
| 基础技术 | Python 3.11–3.13、AgentScope 2.0.8、React 18、TypeScript/Vite | 同版本 AgentScope，同类前后端技术 | 首轮保持已锁依赖，不夹带升级 |
| 模型 | 档案修订、Fernet 凭据、实测票据、流式协议、计数、缓存、恢复 | 档案/角色/实测、环境或 0600 本机凭据、真实请求账本 | 共用协议/计量；分别保留凭据与存储适配 |
| 数据库 | 业务 SQLAlchemy 表、多个技术 SQLite、Qdrant、Redis 与文件资源 | SQLite 聚合 envelope，多类技术/业务表同库 | 共用逻辑合同，首轮兼容原物理存储 |
| 上下文 | CommerceContext、会话 revision/fence、治理、归档、原生 Agent 状态 | 商家上下文、投影、原始检查点、摘要、归档分页回查 | 共用治理机制，领域状态由应用注入 |
| Prompt/Skill | 版本、灰度/分配/撤销、私有技能及扩展桥接 | 四类 Prompt、不可变版本/回滚、六类技能及权限范围 | 保留能力并集，不简化成单一 latest 或固定角色 |
| UI 与事件 | 官方 AG-UI、持久运行日志与断线恢复 | 现有助手 API、运行记录、`voyager.agui/1` 声明式业务卡片 | HTTP、事件名称与卡片语义先保留，适配通用逻辑 |
| 检索 | 商品/知识分开，BM25、向量、多语言、多模态、重排与缓存 | 数据库文档/版本/分块/trace，BM25 和可配置混合检索 | 分批提机制，保留各产品原能力与降级说明 |
| 扩展能力 | MCP、私有 Agent/Skill、容器沙箱、自动化、学习发布 | 业务工具、按需只读 fork 与确认计划 | 可选模块渐进迁移；当前未迁入的实现继续工作 |

必须先解决的三个交付/验收缺口：

- **独立初始化**：Voyager `CatalogSource` 当前默认向上寻找 Globex 的 `data/catalog-v3.jsonl`。现有库已复制商品，因此日常运行正常，但单独交付的空库可能导入零条。P0 将版本化教学快照、来源与哈希随 Voyager 交付，默认从本项目读取；跨工程导入只保留为显式开发操作。
- **公共代码指纹**：现有 Harness 的扫描范围未包含未来 `packages/agent-core`。P0 将产品、公共包、运行资源、锁文件、评测器和题集纳入版本化清单；只改公共包也必须使旧报告失配。
- **门禁判断**：现有 compare/verify 的进程退出成功不总表示质量门禁通过。P0 增加报告结构、完整场景、完成状态、安全/质量、源码与实际导入路径的联合校验。

## 3. 工程、包与交付结构

以下是拟定目录，当前仅创建本文档与盘点目录：

```text
公共工程/agent-core/
├── packages/
│   ├── agent-core/          # Python 技术包；首轮实现
│   │   ├── pyproject.toml
│   │   ├── src/agent_core/
│   │   ├── tests/
│   │   └── README.md
│   ├── agent-core-ui/       # 通用前端逻辑；后续批次
│   └── commerce-core/             # 电商业务包；数据联通批次
├── contracts/                    # DTO/Schema、兼容与测试向量
├── tools/                        # 源码分发、差异、升级与洁净验证
├── examples/                     # 模块最小例子
└── docs/
```

两个产品各自包含 `packages/agent-core/`，后续按采用情况携带 UI 或 commerce 包。包内源码、测试、接口说明和模块导读均提供给学员；依赖声明、锁文件、初始化材料、脚本和 Docker 构建同步更新。交付物不带作者运行库、真实用户记录、凭据、缓存或虚拟环境。

Python 消费方式拟为：

```toml
[project]
dependencies = ["agent-core==0.1.0"]

[tool.uv.sources]
agent-core = { path = "packages/agent-core", editable = true }
```

此段是拟议配置，不是当前已修改配置。公共包需具有正常构建元数据；学员源码修改通过可编辑安装被实际导入，服务重启后生效。保留产品现有 workspace root。UI 包采用产品目录内的本地包，类型、导出、构建与 Vite 读取路径一并验证。

公共包基础依赖保持轻量。Qdrant、Redis、本地向量、MCP、沙箱、遥测等作为可选适配，不因共用底座强制 Voyager 安装整个 Globex 技术栈。

## 4. 核心功能拆分矩阵

| 模块 | 底座负责的机制 | 产品侧保留 | 批次 |
| --- | --- | --- | --- |
| Model Gateway | 对话/流式/JSON/工具协议、取消、参数能力、真实响应模型识别 | 模型选择策略、回退策略、网关配置、鉴权与档案界面 | P2 |
| Model Registry | 不可变配置引用、能力票据合同、角色选择接口、运行冻结 | 原表/vault、默认角色、用户管理权限 | P2–P3 |
| Usage/Cost | 请求生命周期、真实 usage、估算分列、费用和币种、配置指纹 | 价格输入与应用账本适配、页面 | P2 |
| Budget/Resilience | 共享预算、超时、重试计量、取消关闭、重复/无进展检测 | 各应用默认阈值、故障展示、业务步骤顺序 | P2–P3 |
| Tool | Schema 注册与校验、权限接口、调用/回执关联、限额与证据 | 工具实现、业务确认事务、可用动作、业务字段与参数 | P3 |
| Session/Run | 所有权合同、revision/fence、检查点与恢复、分支关联、持久事件接口 | 原存储、业务会话状态、现有编排与传输协议 | P3 |
| Context | 窗口/输出预留、成对保护、投影、可回查归档、真实摘要与明确降级 | 购物/商家状态贡献器、待确认业务计划、领域事实校验 | P3 |
| Prompt | 不可变版本、模板渲染合同、发布/分配/灰度/撤销/回滚、版本冻结 | Prompt 正文、角色列表、安全业务规则、发布授权 | P3 |
| Skill | 元数据解析、版本、按需加载、运行快照、工具权限收窄 | 技能内容、购物/经营步骤、允许的工具及执行授权 | P3 |
| Memory | 确认/撤销/过期、归属、检索合同、记忆版本和向量来源 | 偏好语义、商家经营记忆、原存储与 UI | P3–P4 |
| RAG | 分块、BM25/融合/向量/重排接口、索引来源、引用回查与 trace | 商品排序约束、资料正文、领域有效性判断、知识发布权限 | P4 |
| Cache/Index | 内容/配置/空间版本键、失效与缓存命中计量、可选后端 | 购物危险语句、经营数据新鲜度与可缓存范围 | P4 |
| Harness | 守卫、源码/数据/题集指纹、真实请求证据、分档门禁与报告 | 原题目、领域断言、业务工具及各自基线 | P0、P2–P5 |
| Events/UI | 运行状态机、事件序号、取消/恢复和用量 DTO、无样式通用逻辑 | AG-UI/现有 API 适配、业务卡片构造、品牌、页面和写入按钮 | P3–P4 |
| Extensions | 扩展描述/版本、MCP/沙箱/网络授权端口、可选连接器 | 当前扩展执行策略、容器/进程适配、既有管理页 | P4 后独立批次，原功能保留 |
| Queue/Automation/Telemetry | 持久任务/租约/事件与观测端口，已存在机制按稳定边界抽取 | 定时业务、购物/ERP执行步骤、学习发布与部署配置 | 后续批次，首轮保留原实现 |

提取的是机制，不按文件名直接搬整个类。例如 Globex 的协议校验有 `product_search_tool` 特例、缓存有购物语句策略、Prompt 有固定角色合同；它们要先形成应用策略接口，再迁移通用部分。Voyager 的订单时效校验、声明式经营卡片和确认计划同样保留在产品层。

公共包不定义 Supervisor–Worker 或购物固定岗位。Voyager 保持父会话按需 fork 的同引擎只读子会话；Globex 保持原编排。协作权限与业务执行权不因抽包扩大。

## 5. 调用链与扩展方式

```mermaid
flowchart TD
    UI[产品页面/助手接口] --> AUTH[产品鉴权与业务上下文]
    AUTH --> APP[产品 Agent 编排与工具]
    APP --> F[Foundation 模型/上下文/资源/守卫]
    F --> SDK[AgentScope 2.0.8 / 模型协议适配]
    F --> PORT[小粒度存储与能力接口]
    PORT --> ADAPTER[Globex 或 Voyager 适配器]
    ADAPTER --> STORE[各产品现有技术存储]
    APP --> BUSINESS[原购物或 ERP 业务服务]
```

一次运行由产品提供可信身份、权限、模型/Prompt/Skill 引用、业务状态贡献器和工具注册表。底座冻结版本，预算计入父/子会话和摘要/修正等辅助请求；工具结果经应用合同转换成证据。原始会话、投影、摘要与 UI 展示分别保存或传输。

公共 `ModelClient`、`CredentialProvider`、`RequestLedger`、`ContextArchive`、`ResourceRepository` 等以所需方法定义接口，避免万能 CRUD 或全局单例。纯计算接口保持同步；I/O 端口按调用需要异步适配。Voyager 的 SQLite 事务整体保留在适配器中，不把一个事务拆成多个独立线程/await 写入。

导入公共包不能自动创建数据库、初始化数据、访问网络或启动服务。初始化由产品入口显式装配。业务实体、原 HTTP DTO、现有错误码、事件/卡片版本保留；边界适配器转换公共 DTO，降低课程阅读与迁移成本。

扩展方式采用明确接口和组合：模型协议、凭据、存储、索引、领域状态、授权、最终回答校验均可替换。学员从公开扩展点修改实现，不需要改另一工程；首次版本不建设复杂插件框架。

### 5.1 Python包内部模块与公共接口

拟定 `src/agent_core/` 按功能分为 `contracts/`、`models/`、`usage/`、`runtime/`、`context/`、`tools/`、`prompts/`、`skills/`、`memory/`、`retrieval/`、`harness/`；可选引擎/网络/向量适配位于 `adapters/`。按P1–P4逐批提供实现，不先创建大量只有空类的目录。

| 对外接口组（拟定） | 方法语义 | 主要现实现来源 |
| --- | --- | --- |
| ModelGateway / ProbeService | request、stream、embed、rerank、check_capabilities；返回实际响应/usage和版本身份 | Globex model_protocol/stream/connection/counting；Voyager agent_models |
| UsageNormalizer / RequestLedger | normalize、start、finish、summarize；未知保留、终态收口、原币费用 | 两边context_usage/model_counting与agent_usage |
| RunLifecycle / BudgetGuard | claim、checkpoint、cancel、finish与共享预算/循环检查；应用拥有具体Agent编排 | Globex AGUIRuntime/session_store/budget/harness；Voyager runtime/control/context |
| ContextProjector / ContextArchive / SummaryProvider | project、put/read_slice、summarize；真实原文与投影分层、按hash回查 | 两边context治理/归档/摘要 |
| PromptRegistry / SkillCatalog | resolve_version、publish/assign/revoke/rollback、list/load/set_head | 两边Prompt/Skill发布与版本存储 |
| ToolRuntime | register、validate、authorize、invoke；不定义订单/库存动作 | Globex middleware/tool合同；Voyager SCHEMAS/dispatch |
| RetrievalPipeline / MemoryService | search、read_source_version、index；recall、confirm、revoke | Globex rag/vector/semantic_memory与Voyager agent_knowledge/context |
| HarnessManifest / GateEvaluator | snapshot、verify、compare与完整矩阵门禁 | 两产品现Harness及证据清单 |

以上是待审核公共合同，不是当前已有SDK方法名。每组接口有输入/输出Schema、异常码、权限与取消语义、版本兼容和端到端例子。产品适配保留旧导入与HTTP合同；测试可调整patch入口但不删原业务断言。CI检查公共纯核心不能import `app`、`voyager` 或扫描兄弟工程；产品装配层显式传入实现。

## 6. 核心数据与版本原则

详见[核心功能与数据设计](2026-10-18-agent-core-核心功能与数据设计.md)。核心原则如下：

- 技术数据按应用、工作空间与资源归属隔离；认证由产品提供，页面或模型传入的 tenant/actor 字符串不构成授权。
- 模型配置、Prompt、Skill、知识与上下文均使用明确版本引用。运行冻结当轮引用，管理页后续修改不污染在途运行。
- 原始消息/回执和完整检查点保留，投影与派生摘要另存；旧 hash 算法保留标识，不因标准化重新计算后冒充旧证据。
- 实际 usage 与估算分列；未知费用/缓存命中不填零。凭据只保留引用，Globex 加密存储和 Voyager 本机受限存储首轮各自适配。
- 首轮采用逻辑合同与旧表映射，不合并运行库、不清库重建、不搬用户数据。技术表规范化是后续可独立回滚的迁移事项。

## 7. 共同电商数据与两种运行方式

`commerce-core` 独立拥有商品主档、规格、商家货品、渠道 Offer、订单行、库存预留/流水和履约合同。商品资料、货权、售价、库存是不同对象；订单确认、付款和履约是不同状态。

| 模式 | 电商业务数据 | 技术数据 | 学员安装要求 |
| --- | --- | --- | --- |
| standalone，默认 | 产品内嵌业务包与自己的本地数据库 | 本项目会话、模型、知识等 | 单个课程工程完整可运行 |
| ecosystem，显式启用 | 两产品调用同一个业务中心，统一业务事实与写入权威 | 两端按原身份与用途隔离 | 生态环境额外运行共同业务中心 |

共同中心失败时明确报错，禁止隐式切回本地写出另一份订单。产品可保留可重建的查询投影，但中心订单/库存只有一个写入权威。Globex 作为一个自建销售渠道接入，保留渠道、店铺、外部单号映射。

当前 Globex 确认下单直接减库存，Voyager 出库同时减在库与预留。技术拆分阶段保持现状；数据联通阶段再共同设计预留/释放/出库迁移，处理旧订单、余额和价格快照。不能只改成同一个 SQLite 地址。

联通第一条闭环：泡商家维护商品并采购入库 → Globex 展示 Offer/可用库存 → 买家确认下单形成预留 → Voyager 处理原订单并出库 → Globex 查到包裹与物流。取消、部分履约、售后及重复通知纳入同批验收。

## 8. 迁移阶段与审核后的执行顺序

| 阶段 | 交付物 | 保持项与放行条件 |
| --- | --- | --- |
| P0 | 版本化源码/题集/数据清单、独立商品快照、公共依赖指纹、门禁核验 | 无公共包仍可完整运行；建立真实计量基线 |
| P1 | 可安装技术包、两产品源码副本、可编辑依赖、分发清单/测试入口 | 洁净环境单工程安装、导入路径命中工程内源码 |
| P2 | 模型协议、usage、成本、指纹、预算/循环等首批机制 | 两产品原行为与权限保持，专项与真实模型无回归 |
| P3 | 会话/上下文、工具、Prompt/Skill/Memory合同与适配 | 历史会话、取消/恢复、版本、分支和归档兼容 |
| P4 | RAG/缓存/索引与通用前端逻辑，可选扩展端口 | 保留原检索/多模态/扩展能力，逐项列实测状态 |
| P5 | 两产品完整回归、真实模型跨代码版本对照、洁净源码交付 | 验收矩阵全部有结果，关键缺失/失败不得交付为正常 |
| P6 | commerce-core 与生态联通，单独业务迁移版本 | 一笔订单贯通、唯一库存台账、两种模式均验收 |

本次审核覆盖整体设计。实施时先交付 P0–P2 作为首个可验证批次，再按本表完成后续技术批次。每批保留前后源码、失败及新报告；P6 的业务状态改变独立复核，不和机械抽取混为一次重构。

## 9. 独立交付、学生修改与升级

公共包发布固定版本/commit。产品 `agent-core.lock.json` 记录上游、版本、逐文件基线 hash、合同版本与分发工具版本。运行另外记录实际代码树 hash，学员改动可标记 `modified`，仍允许启动与测试，不强行覆盖其修改。

内部来源同步可用 `git subtree`，课程发行采用可校验的源码快照。更新采用 B（原版）、L（本地修改）、U（新上游）的三方比较，先预览冲突与删除/重命名，再生成候选目录并验证。两个版本都改且不同时保留本地文件，输出合并材料。共享目录不是不许修改的黑盒。

升级不写 `.env`、vault、用户数据库或运行历史。回滚同时恢复公共源码、产品适配器、锁文件和资源版本；有破坏性数据迁移时需一致性备份与明确恢复流程，不能仅降低包版本。

课程根目录提供安装/启动/测试与模块导读。公共包测试显式纳入产品 `check`，不依赖现有 testpaths 自动发现。源码发行包、已有 Docker 路径、中文/空格目录、全新环境和修改生效都要验证。

## 10. 验收、限制与审核重点

完整步骤见[迁移与双工程验收清单](2026-10-18-agent-core-拆分迁移与双工程验收清单.md)。必须分别验证：公共包、Globex、Voyager、两份独立源码交付物；真实模型比较是各产品迁移前后，不横比两种业务的 token。

当前已知边界：Voyager 真实向量接口此前未通过当前网关探测，现用 BM25；协议与单元测试不能替代真实向量/重排联通。新的技术方案不会把该边界改写成已通过。原已启用能力必须真实复验，未启用能力逐项保留状态。

本轮仅有只读盘点与文档检查，没有运行新的产品测试或真实模型；所有“拟新增”命令和包均为计划。文档自审与独立审查也不代表代码验收。

请优先审核四项：技术包与 commerce 业务包边界；首轮保留旧存储与原行为；默认独立模式、显式生态模式；每产品附完整可编辑源码并执行各自完整回归。审核后的第一步是 P0 的基线与独立交付修复。

## 11. 依据

- 两产品实际源码、依赖锁、Makefile、存储定义与只读文件清单。
- [uv 路径与可编辑依赖](https://docs.astral.sh/uv/concepts/projects/dependencies/#path)。
- [Git subtree 官方说明](https://github.com/git/git/blob/master/contrib/subtree/git-subtree.adoc)。
- [同一身份在不同领域模型中的表示](https://learn.microsoft.com/dotnet/architecture/microservices/microservice-ddd-cqrs-patterns/microservice-domain-model)。
