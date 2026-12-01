# GlobePick · 跨境电商选购 Agent

基于 **AgentScope 2.x + FastAPI + AG-UI + React** 的电商 Agent 工程，支持自然语言选购、商品检索、品类知识、交易确认，以及个人 Skill 和长期偏好管理。

买家端 GlobePick 与商家端 Vio 共用 Commerce 中心的商品、订单、库存、支付和售后数据。当前使用教学商品目录与 mock 支付/退款，未接入真实电商供给、支付或物流。工程具备持久化、运行恢复、观测和评测机制，正式质量与收益仍待验收。

可选能力：

- **以图搜索**：每轮最多上传、粘贴或拖入 3 张静态图片，支持仅图片发送、文字追加条件、恢复和删除。本地 EmbeddingGemma 2 + 独立 Qdrant 图片集合召回后，核对价格、库存、配送和材质。自带示意图不能证明实物同款，正式图库需使用有授权且准确绑定商品的照片。[配置与素材说明](configs/multimodal-setup.md)。
- **语音输入**：独立部署的 Paraformer 中文在线识别，默认关闭，无付费语音 API。转写填入草稿，由用户编辑发送；取消、切换会话和手动编辑不覆盖原草稿。[安装与启动](configs/speech-setup.md)。





## 获取代码与发布说明

```bash
git clone https://github.com/gmhhhhhh-929/GlobePick.git
cd GlobePick
```

本仓库根据用户提供的源码 ZIP 整理，对外名称、页面品牌和 API 文档标题统一为 **GlobePick**。Python 分发包名、`GLOBEX_*` 配置、存储键、内部协议和已有模型提示词继续保留兼容标识。历史评测和依赖分发包原样保留，不代表本发布版本已重新验收。

来源、许可与兼容范围见 [SOURCE_NOTICE.md](SOURCE_NOTICE.md)，本次改动见 [发布记录](docs/改动记录/2026-12-02/公开发布与品牌介绍.md)。

自动 CI 仅执行离线检查；真实模型 Harness 评测须在 Actions 手动触发并配置 `HARNESS_LLM_BASE_URL`、`HARNESS_LLM_API_KEY` 等 Secret，缺失凭据会报告失败。本次未启动本地服务、运行真实模型评测或性能测试。

## 启动

| 方式 | 适用场景 | 前置条件 |
| --- | --- | --- |
| 独立 clone 本机启动 | 首次体验、前后端开发 | Python 3.11–3.13、uv、Node.js 22、npm、模型凭据 |
| 恢复完整课程工作区 | 使用已有中央库、模型缓存与共享索引 | 原课程目录、公共工程及已有运行数据 |
| Docker Compose | 部署 API、worker、Redis、Qdrant 与静态前端 | Docker、Compose v2、已部署的公共交易和知识服务、模型凭据 |

### 让 Codex 等 AI 工具启动

在 AI 工具中打开本仓库，可输入：

> 按 README 安装依赖。全新 clone 使用 init --demo 初始化隔离演示环境；已有数据与 .env 不覆盖。检查配置和端口，启动前后端，分别验证健康检查与一次选购。缺少模型凭据时列出需要填写的字段，不打印密钥。

### 独立 clone：首次启动

以下命令在 `GlobePick` 根目录执行，适用于 macOS、Linux 和 Windows PowerShell。LLM 须支持 OpenAI 兼容的工具调用与流式输出；embedding 须支持 `/v1/embeddings`。

公共 Commerce、Knowledge 的版本化 wheel 已包含在 [vendor/wheels](vendor/wheels)，安装不再依赖仓库外的中文目录。公共工程仍是唯一源码维护位置，分发包由同步脚本生成；买卖两端继续通过同一个 Commerce 服务读写订单。

**1. 安装依赖并初始化演示数据**。

```bash
uv sync --frozen --extra local
npm --prefix frontend ci
uv run --frozen --extra local python scripts/dev.py init --demo
```

`init --demo` 在 `runtime/local/` 创建中央库 `commerce.sqlite3`、宿主目录 `globex/` 和含随机服务令牌的私有 `config.json`，并导入小型合成商品目录，**不创建订单，不迁移或覆盖已有业务库**。示例价格、库存、店铺及 mock 支付/退款只用于本机体验；重复初始化保留已有数据。没有 `.env` 时创建模板，已有文件不改动。不带 `--demo` 时创建空商品库，不会构建完整参考目录的向量。

**2. 在根目录 `.env` 填写模型配置**。

```dotenv
LLM_BASE_URL=https://dashscope.aliyuncs.com/compatible-mode/v1
LLM_API_KEY=
LLM_MODEL=qwen3-max
EMBEDDING_MODEL=text-embedding-v4
EMBEDDING_DIM=1024
```

填写真实密钥并确认模型已开通。更换供应商时同步修改地址、模型 ID 和向量维度；embedding 可单独设置 `EMBEDDING_BASE_URL`、`EMBEDDING_API_KEY`。首次启动会为演示商品调用 embedding，之后复用索引；模型调用可能计费。**未配置有效模型密钥时，AI 选购不可用**。

首次体验默认使用远程 embedding、本地 Qdrant，不要求下载本机 ONNX 模型或准备 18081/18082 服务。默认关闭重排；Knowledge 启动为空库、未配置模型时采用 `lexical_only`，不会把示例当作已发布的知识。完整知识检索需另外导入、审核并发布资料。

**3. 检查并启动后端**。

```bash
uv run --frozen --extra local python scripts/dev.py check
uv run --frozen --extra local python scripts/dev.py start
```

`check` 列出依赖、数据和配置缺项，不输出令牌。`start` 在前台运行 Commerce（8003）、Knowledge（8004）和 GlobePick（8000），按依赖顺序检查就绪。保持终端打开，按 `Ctrl+C` 只停止本次启动的进程；数据保留。已有进程占用端口时先核对归属，不自动杀进程。

**4. 另开终端启动前端**。

```bash
npm --prefix frontend run dev -- --host 127.0.0.1 --port 5173 --strictPort
```

访问 [http://127.0.0.1:5173](http://127.0.0.1:5173)。前端将 `/commerce`、`/health` 代理到 8000，通常无需配置 CORS 或 `VITE_API_BASE`。默认演示用户为 **`pao-coder`**，无需登录。

检查服务状态：

```bash
uv run --frozen --extra local python scripts/dev.py status
```

也可访问 [GlobePick 健康检查](http://127.0.0.1:8000/health)、[Commerce 健康检查](http://127.0.0.1:8003/v1/health)、[Knowledge 健康检查](http://127.0.0.1:8004/health) 和 [API 文档](http://127.0.0.1:8000/docs)。再发送“预算 300 元以内，找一个寄到中国的轻便背包”，检查流式回答与商品卡；**健康检查通过不代表模型或交易链路已验收**。

前端生产构建预览：

```bash
npm --prefix frontend run build
npm --prefix frontend run preview -- --host 127.0.0.1 --port 5174 --strictPort
```

Preview 使用 `dist/`，源码修改后需重新构建。

### 恢复已有课程工作区

已有中央库、共享模型和索引的工作区继续使用原目录与数据，**不要运行演示初始化或重做迁移**。入口显式加 `--workspace`：

```bash
uv run --frozen --extra retrieval python scripts/dev.py --workspace check
uv run --frozen --extra retrieval python scripts/dev.py --workspace start
uv run --frozen --extra retrieval python scripts/dev.py --workspace status
uv run --frozen --extra retrieval python scripts/dev.py --workspace stop
```

此模式需要课程仓库中的 `公共工程/commerce-service`、`公共工程/knowledge-service` 及各自虚拟环境，沿用公共启动器和 [共享检索配置](configs/retrieval.shared.env)；若使用新的 `.env.example`，共享重排须设置 `RERANKER_MODE=http`。启动模型（18081）、商品检索（18082）、Knowledge（8004）、Commerce（8003）及 GlobePick（8000）；`stop` 只停止 GlobePick，保留其它共享服务。独立 clone 无需选择此模式。

原 Prompt pin、会话、中央库、模型缓存和向量目录均保留。切换已登记 Prompt 可在 `start` 时传 `--globex-prompt-pin <版本号>`；不要复制其它工作区的 pin 或删除版本库绕过合同校验。本地 Qdrant 目录不能由多个进程同时占用。

连接已部署的公共服务时，在后端环境配置 `COMMERCE_SERVICE_URL/COMMERCE_BUYER_TOKEN`、`KNOWLEDGE_SERVICE_URL/KNOWLEDGE_BUYER_TOKEN`，无需演示初始化，执行：

```bash
uv run --frozen --extra local python scripts/dev.py --external check
uv run --frozen --extra local python scripts/dev.py --external start
```

此模式只启动 GlobePick，使用配置指定的公共服务和数据目录；不要把本机演示库当作生产中央库。凭据不放入 `VITE_*`。

自动化默认随后端运行（`AUTOMATION_WORKER_MODE=embedded`）；停机、休眠时暂停。`off` 停用调度并保留历史。独立 worker 部署设为 `external`，配置服务端 `QDRANT_URL` 并共享宿主数据，再运行 `uv run python -m app.automation_worker`；它与 Redis 队列 worker 是不同入口。

## 页面能做什么

| 入口 | 使用方式与实际行为 |
| --- | --- |
| 我的选购 | 输入用途、预算、收货地；流式回答、商品卡、规格详情、2–3 件比较、心选收藏 |
| 思考与执行记录 | 查看工具步骤、条件与结果摘要，以及模型公开返回的 Think |
| 模型选择与管理 | 选择模型、思考档位和上下文上限；校验并管理自定义连接，独立设置新会话默认 |
| 上下文用量圆环 | 查看窗口与计数口径，手动整理上下文；保留完整对话和商品卡 |
| `/` 选择 Skill | 选择方案后发送；服务端核对版本、哈希并读取正文 |
| 扩展 | 当前买家的插件、Skill、MCP 导入、权限、试用、评测和停用 |
| 长期偏好 | 增删改“喜欢／避免”，提炼后持久化；正向语义召回、负向约束全量保留，支持版本与变更记录 |
| 订单与收藏 | 商品收藏、订单状态分页、取消确认与终态恢复 |
| 自动化 | 每日、每周、单次或五字段 cron；绑定模型和 Skill，支持预览、暂停、立即执行、归档与记录；每次独立会话或合并到同一会话 |
| 澄清选购需求 | Agent 生成问题，表单保存到服务端，提交后在原会话继续 |
| 最近选购与搜索 | 侧栏搜索和恢复会话、澄清状态、商品批次；历史价格和库存需重新核验 |
| 交易确认 | 买家批准确认单后，由 Commerce 提交订单与库存事务 |

Agent 修改长期偏好需审批，拒绝不写入，刷新可恢复待审批操作；页面直接保存无需再次审批。修改在下一轮生效，未保存的表单不是长期记忆。

自动化的“自动开始”默认关闭，到点仅生成待开始记录；开启后可查询分析，下单、取消及偏好变更仍需确认。创建不额外执行；停机只补最近一小时的最新一期，跳过重叠任务，连续三次失败暂停并保留记录。模型或 Skill 版本变化后须重新选择保存。

手机导航位于左上角，右上角可关闭背景插画。工具步骤区分进行中、等待确认、已批准、已完成和中断，参数生成结束不等于执行成功。步骤与 Think 持久化到原会话；仅展示允许字段摘要，不补造旧记录。

**体验多商品选购**：点击“新的选购”→“旅行好物，一起挑”，通过正常 Agent 链路请求 12 件旅行装备，寄往中国，单价不超过 500 元，运税另列。查看详情、勾选 2～3 件比较，再刷新检查恢复。实际候选数量以商品区为准；分批检索目前只保留最后一批为当前候选。

偏好示例：“记住我喜欢轻便设计”“把喜欢黑色改成蓝色”“删除喜欢蓝色这条偏好”。个人文本 Skill 指导现有工具；扩展 Python 脚本需沙箱、评测和授权，不在宿主执行或扩大交易权限。

扩展支持 HTTP MCP 连接检查与工具级授权、容器 Python 和离线 stdio MCP。创建/试用产生草稿，启用需完整评测；容器演示已验证，生产隔离仍待验收，缺运行时则拒绝执行。DeepWiki 可直接测试，语雀需令牌与受控服务；自定义智能体入口暂时隐藏，配置和代码保留。[扩展示例与使用说明](examples/extensions/README.md)。

公共 Skill 属于运行数据，不随源码自动发布；首次可创建个人 Skill。公共方案通过 [能力管理脚本](scripts/capabilities.py) 导入、审核、发布或撤回：`uv run python -m scripts.capabilities --help`。

## 技术架构与请求路径

```mermaid
flowchart TD
    UI[React 页面：对话、商品卡、Skill、偏好] --> Client[官方 AG-UI Client]
    Client -->|POST + SSE / 游标重连| API[FastAPI AG-UI 路由与持久运行日志]
    API --> Orchestrator[Orchestrator：身份、会话、偏好、Skill、Prompt 版本]
    Orchestrator --> Main[MainAgent 总调度]
    UI --> Models[模型选择与管理 API]
    Models --> Registry[ModelRegistry：目录、版本、凭据引用]
    Registry --> ModelDB[(SQLite 模型配置 / 独立主密钥)]
    Registry -->|每轮冻结模型快照| Orchestrator
    Main --> Tools[检索、品类知识、偏好、交易工具]
    Main -->|task_dispatch 按需派发| Sub[SearchAgent / TradeAgent]
    Sub --> Tools
    Tools --> Search[Embedding → Qdrant → Reranker]
    Tools --> Commerce[公共 Commerce：商品、确认、订单、库存、支付、售后]
    Tools --> Knowledge[公共 Knowledge：品类知识与证据]
    Orchestrator --> DB[(宿主 SQLite：会话、偏好、Skill)]
    API --> Journal[(AG-UI 运行与事件日志)]
    Legacy[旧 intents HTTP 接口] -->|启用队列时| Redis[Redis Streams]
    Redis --> Worker[独立 worker]
    Worker --> Orchestrator
    Orchestrator -. OTLP .-> Trace[Langfuse / OTel Collector]
```

- **前端**：React 18、TypeScript、Vite；`@ag-ui/client/core 0.0.59` 对接 `ag-ui-protocol 0.1.22`，消费结构化商品和交易数据。
- **编排**：MainAgent 直接调用工具，需并行、隔离上下文或长链执行时，通过 `task_dispatch` 派发 SearchAgent/TradeAgent，复用同一业务工具。
- **分层**：DDD 洋葱架构；领域实体与端口、应用用例、基础设施适配、FastAPI 分层，由 `composition.py` 装配 API 和 worker。
- **检索与知识**：共享目录 embedding → Qdrant → reranker，Commerce 核验交易前的价格、库存与店铺；Knowledge 提供品类知识和证据，本地 KnowledgeBase 仅作 fixture。BM25/RRF Hybrid 默认关闭，收益待验收。
- **上下文与记忆**：偏好提炼后与向量原子持久化，Middleware 每轮召回；Skill 元数据常驻、正文按需加载。工具证据独立保存并支持回查、裁剪和压缩，预算不足时规则收口；会话绑定 Prompt 与工具合同版本。
- **模型与计数**：[ModelRegistry](app/infrastructure/model_registry.py) 持久化配置与每轮快照；AgentScope `count_tokens` 委托 [计数适配层](app/infrastructure/model_counting.py)，与页面和容量检查共用口径，回退模型独立核验与计量。
- **可靠性**：Commerce 事务提交确认、订单与库存，宿主 lease/fencing/CAS 防旧写；队列支持 pending 回收、死信和归档，网关支持并发控制、重试与熔断。
- **观测**：OTel/OTLP 关联 API、Agent、模型、工具与队列 Trace；Langfuse 接收追踪和评分，dev/release 分离并保留运行清单及失败证据。

**执行路径**：AG-UI 在 API 进程执行并记录日志，不经 Redis worker，也不使用最终文本语义缓存。Redis 队列仅服务旧 `/commerce/intents` 和异步任务；未启用时旧同步入口也由 API 执行。

## 选择与接入模型

点击输入区模型名可搜索、选择模型并调整窗口与思考参数；“模型管理”控制显示和默认选项。主行是展示名，副行 `API · 模型ID` 才是请求型号。同端点、凭据、协议和型号去重；隐藏不删除配置或历史。新会话默认需单独设置，已有会话保持原绑定。

[configs/models.yaml](configs/models.yaml) 定义模板，首次沿用 `.env` 的模型、窗口与回退配置。预设含 Qwen3.8 Max/Flash、Qwen3.7 Plus/Flash，保留 2026-10-08 核对的 1M 窗口来源与日期。待连接预设须经管理员验证后才可选择，失败可重试；已有同型号或相同配置不重复创建。

页面配置追加修订到 SQLite，不写回 `.env`。每轮冻结快照，生成中修改下一轮生效，等待 ASK 审批时保留原参数。切换到更小窗口须先通过容量检查，否则保留原选择并提示整理。**本地预算不改变模型能力**：`local_budget` 只在声明上限内取离散档位，也不扩大 Harness 的 48K 工作目标。

自定义接入步骤：

1. 选择预设或填写 OpenAI Chat Completions 兼容地址、模型 ID、API Key；可显式沿用同地址、同供应商的指定网关凭据。
2. 设置窗口、输入上限、输出预留及档位。千问预设为 128K/200K/400K/1M，默认 200K；最大输出 131,072 与实际预留 8,192 分别记录。未确认思考能力时不启用参数。
3. “测试连接”只校验，“校验并添加模型”才保存。固定无买家数据样例验证流式、工具往返、思考参数和返回型号；修改表单后需重测，预设返回其它型号则拒绝，未返回则标未知。探针不证明最大窗口或任务效果。
4. 通过后选择模型。编辑时密钥不回显，留空保留；换地址或供应商必须提供新密钥。

网页仅支持兼容协议，不接受脚本或请求模板。默认允许本机演示管理；远端须签名身份及 `MODEL_ADMIN_BUYERS`，私网模型还需 `MODEL_ALLOWED_LOCAL_HOSTS`。远端要求 HTTPS，拒绝云元数据及链路本地地址。凭据加密保存于服务端，不进入公开目录或执行事件。

**Think**：`LLM_ENABLE_THINKING=1/true` 开启，`0/false` 关闭，留空不发参数；主模型与回退模型均须支持，否则更换兼容模型或清空回退配置。自定义连接按已验证能力展示选项。仅展示供应商返回的 `reasoning_content/reasoning`，每段最多保存 8,000 字并标记截断，不额外调用模型。改环境后重启后端或重建容器；已有会话仍用冻结版本，可重新选择。

Token 默认由 AgentScope SDK 估算并按同模型、同网关保守校准。可信部署可配置匹配模型、思考参数和哈希的本地 tokenizer/chat template；不匹配时退回估算，页面自定义连接仍用估算，点击圆环不下载模型。供应商实际 usage 单独记录，与当前窗口占用不同。

回滚时重新选择原网关、档位和新会话默认，进行中的轮次沿用原快照。回退代码前停止写入、备份数据和主密钥；未验证旧版模型绑定兼容性前，不继续处理待审批交易。

## 上下文整理与长对话

上下文圆环估算已保存会话的系统提示、工具和对话，不含输入草稿，也不是累计账单。生成中沿用上轮统计，结束后刷新；暂无统计时显示带说明的默认 0%。点击可整理上下文，或查看含原话来源的预算、收货地、约束与选择摘要；修改需求直接发消息。运行中和待审批时不能整理，短会话无需整理；操作结果持久保存，完整聊天和商品卡保留。

`CONTEXT_STRATEGY` 支持 `legacy / layered`：二轮专项通过后本机及示例采用 `layered`，代码缺省仍为 `legacy`。`CONTEXT_PRUNING_TIMING=pressure` 先存完整证据；结果被模型成功读取、离开最近完整轮次且出现压力后才可裁剪。选中商品、不同目的地/币种/数量的报价及价格比较受保护，旧证据可按批次、位置、SKU 和字段组回查。

商品软预算为 6,000 估算 token，工作目标 48,000，包含系统提示、工具与消息；输出预留至少 8,192，另留窗口 5%（至少 4,096）余量。先裁剪再摘要，不强删买家要求；偏好读取当前数据库，摘要不写入长期记忆。

历史结果：2026-09-10 专项含开发 108 次、原留出 252 次（保留 BLOCK）、网络恢复复核及 36 次完整成本复核。**35.85%** 实际输入下降仅来自这 36 次长对话，已计摘要与回查，不代表当前版本或生产收益；缺失 usage 标为未知，新改动需重新评测。

## 数据保存在哪里

代码默认 `DATA_DIR` 为工程 `data/`；独立演示启动器将其隔离在 `runtime/local/globex/`。下表中的 `data/` 均指实际 `DATA_DIR`，自定义目录建议用绝对路径。

| 数据 | 位置 / 归属 |
| --- | --- |
| Agent 会话、对话流水与旧偏好迁移来源 | `data/globex.db`，按买家/会话隔离 |
| 商品、交易确认、订单、库存、支付与售后 | 公共 Commerce 权威库；独立演示为 `runtime/local/commerce.sqlite3`，完整课程工作区沿用 `commerce-service/runtime/commerce.sqlite3` |
| AG-UI run、消息、状态、重放事件及自动化定义、执行、重试与审计 | `data/ag_ui_runs.db`；按买家隔离，自动化执行预约在同库事务校验 |
| 长期偏好、向量、版本、来源、审计与迁移标记 | `data/buyer_memory.db`；旧偏好首次访问时提炼迁移 |
| 买家个人 Skill 与不可变修订 | `data/buyer_skills.db` |
| 公开 Skill、审核策略 / Prompt 版本 | `data/capabilities.db` / `data/prompts/registry.sqlite3` |
| 模型修订、加密凭据、显示偏好与默认项 | `data/models.sqlite3`；会话绑定与执行快照在会话/运行库 |
| 模型凭据主密钥 | `data/.secrets/model_registry.key`，或服务端 `MODEL_MASTER_KEY` |
| 商品向量索引 | 本机共享栈为 `data/product-vectors-multilingual/qdrant`；未启用共享商品索引时为 `data/qdrant/`；远程 Qdrant 由服务端保存 |
| 队列终态归档 | `data/queue_archive.db`；启用队列时使用 |
| 心选收藏 | `data/buyer_favorites.db`，按 `buyer_id` 保存和查询 |
| 近期会话显示缓存、当前会话指针 | 浏览器 `localStorage`，只作加速；无缓存时仍从数据库恢复 `pao-coder` |
| 当前导航位置 | 当前标签页 `sessionStorage`；刷新保留 |

`DATABASE_URL=file` 仅将旧会话、流水和偏好存储切为 JSON；交易始终由 Commerce 管理，AG-UI、个人 Skill 和语义记忆仍用独立 SQLite。旧 file 模式不支持依赖 SQL 会话绑定的模型管理与选择，接口会明确返回不可用。

演示用户固定为 `pao-coder`，无额外账号系统；会话、偏好、Skill、订单和收藏按同一身份查询。清缓存不换用户，当前会话无效时恢复最近持久会话；隔离测试可设 `VITE_BUYER_ID`。备份时先停写并复制完整数据目录，运行中用 SQLite 一致性备份，不能忽略 WAL。

恢复模型配置需原加密库与主密钥，建议分开保管；自动生成目录/文件权限为 700/600。远端用 Secret 管理 `MODEL_MASTER_KEY`，直接换密钥无法解密旧凭据。

刷新网页只断开订阅，本轮继续；点击“停止”才取消。API 重启将未完成运行标为中断，保留已有内容，不恢复模型内部执行栈；页面从持久事件和会话恢复状态。

## 配置与依赖

完整默认值以 [settings.py](app/infrastructure/settings.py) 为准，常用项见 [.env.example](.env.example)。

| 配置 | 作用与前提 |
| --- | --- |
| `COMMERCE_SERVICE_URL`、`COMMERCE_BUYER_TOKEN` | 必需的公共交易中心连接；本机启动器按买家角色注入 |
| `EMBEDDING_BASE_URL/API_KEY/MODEL`、`EMBEDDING_DIM` | 模型与索引维度须一致；代码缺省 1024，本机共享配置为 384。换模型/维度需规划索引迁移 |
| `RERANKER_BASE_URL`、`RERANKER_MODEL` | 可用 HTTP 精排服务；不配会走向量排序，主链正式门禁会因降级阻断 |
| `QDRANT_URL` | 为空使用本地嵌入式索引；API + worker 多进程应共用 Qdrant 服务端 |
| `REDIS_URL`、`QUEUE_ENABLED`、`WORKER_CONCURRENCY` | Redis 支持缓存、共享限流、队列；启用旧意图队列必须启动 worker。只使用 Redis 缓存时可设 `QUEUE_ENABLED=0` |
| `LANGFUSE_BASE_URL/PUBLIC_KEY/SECRET_KEY` | 三项齐全时自动配置 OTLP 地址和认证；URL 如 `https://cloud.langfuse.com`，不配置不影响选购 |
| `OTEL_EXPORTER_OTLP_ENDPOINT` / `OTEL_EXPORTER_OTLP_TRACES_ENDPOINT` | 显式 Collector 配置优先；`OTEL_EXPORTER_OTLP_TRACES_HEADERS` / `OTEL_EXPORTER_OTLP_HEADERS` 以逗号分隔 `名称=值`，见 `.env.example` |
| `TAVILY_API_KEY` | 配置后注册 Web 搜索工具；不配不影响目录检索 |
| `KNOWLEDGE_SERVICE_URL`、`KNOWLEDGE_BUYER_TOKEN` | 公共品类知识服务地址与买家服务凭据；仅由后端 Secret 注入，不能使用卖家或管理令牌 |
| `CATEGORY_KNOWLEDGE_MODE` | 默认 `shared`，正式知识走公共服务；`fixture` 仅用于显式隔离演示，合成内容不能作采购事实 |
| `KNOWLEDGE_TIMEOUT_SECONDS` | 公共知识 SDK 请求超时，默认 20 秒 |
| `TOKEN_BUDGET_TOTAL`、`REPLY_TOKEN_BUDGET` | 默认 0；启用后限制请求预算，需根据模型与任务实际测量 |
| `CONTEXT_SIZE`、`LLM_FALLBACK_CONTEXT_SIZE` | 主/回退模型声明窗口；回退未配置时沿用主值，本地档位不能超过声明上限 |
| `MODEL_ADMIN_BUYERS` | 逗号分隔的签名管理员身份；远端连接管理还检查来源。固定买家 ID 本身不授予管理权限 |
| `MODEL_ALLOWED_LOCAL_HOSTS` | 显式允许自定义模型访问的本地/私有域名或 IP，逗号分隔；不是 URL，不取消元数据地址禁用规则 |
| `MODEL_MASTER_KEY` | Fernet 主密钥；未指定时在 `DATA_DIR/.secrets/` 生成并持久保存 |
| `IDENTITY_MODE`、`IDENTITY_HMAC_SECRET` | 默认 `demo` 是客户端声明身份；`hmac` 校验签名身份，密钥至少 32 字节，不等同于完整登录/SSO |
| `PROMPT_PIN_VERSION` | 常规首次启动留空；只填写当前数据目录已导入的版本，不复制别人机器的版本 ID |
| `API_PROXY_TARGET` | Vite 后端代理目标，改后重启 Vite；例如后端改为 8001 时设为 `http://127.0.0.1:8001` |
| `VITE_API_BASE` | 浏览器跨域直连 API 才需要，还需配置后端 CORS；生产构建需重新 build |

模型、检索、Tavily、Langfuse、HMAC 与模型主密钥只通过后端环境或 Secret 提供。数据库连接用 `DATABASE_URL`（兼容 `MYSQL_URL`），Redis 用 `REDIS_URL`。所有 `VITE_*` 均可能进入浏览器，禁止写入凭据；`.gitignore` 不能清除已提交内容或阻止强制添加。

`hmac` 模式由可信操作员用 [身份令牌脚本](scripts/issue_identity_token.py) 签发短期 token，客户端以 `Authorization: Bearer <token>` 发送；签发密钥来自服务端环境。用法：`uv run python -m scripts.issue_identity_token --help`。

Langfuse 配置后应发送一次页面请求，并在对应项目核对 Trace。

品类知识按 `categoryId`、`platformCode`、`countryCode` 查询，未知国家不默认全球；服务令牌绑定空间，会话身份提供租户。用本会话的 `evidenceId + releaseId` 回读正文与依赖，连续读取续页；`retrievalContext` 保留原查询条件，重启后须重新检索。服务或已发布资料不可用时明确报告，不回退合成知识；工具合同变化须复核旧 Prompt，不自动改库或发布。

## Docker Compose 启动

镜像直接安装仓库内的公共 wheel，无需额外检出公共工程或传入 BuildKit 源码上下文。此 Compose 部署 GlobePick，不负责首次创建公共业务服务。

先部署买卖两端共用的 Commerce 与 Knowledge，再设置 `COMMERCE_SERVICE_URL/COMMERCE_BUYER_TOKEN`、`KNOWLEDGE_SERVICE_URL/KNOWLEDGE_BUYER_TOKEN`。Commerce 配置缺失时 Compose 拒绝启动；令牌只注入后端。

此 Compose 不包含公共业务服务和本地检索模型。容器的 `localhost` 指向自身，不能照搬本机 18081 地址；使用容器可达地址，公共服务非本机连接须 HTTPS，不能用 `http://host.docker.internal` 绕过校验。

配置 `.env`，确认 5173、8000、6333、6379 空闲：

```bash
docker compose --env-file .env -f docker/docker-compose.yaml config --quiet
docker compose --env-file .env -f docker/docker-compose.yaml up -d --build
docker compose --env-file .env -f docker/docker-compose.yaml ps
docker compose --env-file .env -f docker/docker-compose.yaml logs --tail 100 app worker
```

仅构建后端镜像：

```bash
docker buildx build --load -t globex-agent:local .
```

访问 [http://127.0.0.1:5173](http://127.0.0.1:5173)。组合包含 API、worker、Qdrant、Redis、Nginx 前端，代理关闭 SSE 缓冲；`config --quiet` 验证配置而不打印密钥。

`app-data`、`qdrant-data`、`redis-data` 命名卷**不会自动读取本机数据**。`app-data` 保存会话、Prompt、模型库和主密钥，交易仍归 Commerce。核对容器的 `DATABASE_URL`、`DATA_DIR`、`PROMPT_PIN_VERSION`，不要直接沿用本机值。

镜像包含模型模板，API/worker 共用主密钥、管理员、私网白名单、恢复模式、思考和回退窗口配置，并透传独立 embedding 地址/密钥。可选窗口留空用默认值，`LLM_FALLBACK_MODEL=` 关闭回退；其它变量以 [Compose 配置](docker/docker-compose.yaml) 为准，不会自动导入整个 `.env`。

Nginx 代理地址不授予本机管理权限。页面管理模型需签名身份、`MODEL_ADMIN_BUYERS` 与允许的浏览器来源，不信任任意转发地址。

暂停并保留数据：

```bash
docker compose --env-file .env -f docker/docker-compose.yaml down
```

不要加 `-v`，它会删除命名卷。

## 验证与排错

**工程回归、外部链路和模型效果分别验收**，不沿用历史通过结论；保留跳过项、失败与原始证据。

```bash
# 基础代码回归；隔离本机 Langfuse 项目，避免把测试 Trace 导出到真实项目
LANGFUSE_BASE_URL='' LANGFUSE_PUBLIC_KEY='' LANGFUSE_SECRET_KEY='' uv run python -m pytest -q
npm --prefix frontend test
npm --prefix frontend run build
# 数据及正式评测集结构校验
uv run python -m scripts.eval.validate_datasets
```

Redis 故障恢复测试需 `redis-server`；不在 PATH 时设 `GLOBEX_REDIS_SERVER_BIN=/绝对路径/redis-server`，否则相关测试会跳过。

选购、商品/知识检索、语音及 Harness 的 [评测数量、切分与命令](eval/BALANCED.md)，历史套件保留原入口。

修改上下文、工具合同、Skill/记忆注入、缓存或预算时，运行 [Makefile](Makefile) 中的 Harness 评测，冻结场景见 [suite.json](eval/harness/v1/suite.json)：

```bash
# 安全契约 + 真实模型冒烟 + 源码一致性检查
make eval-harness HARNESS_RUN_DIR=eval/verification/NEW_HARNESS_SMOKE
# 冻结开发参数后，验证正式留出集及质量、成本、延迟收益门禁
make eval-harness-release HARNESS_RUN_DIR=eval/verification/NEW_HARNESS_RELEASE
```

两条命令会调用外部模型并计费。每次用新目录，保留 `report.html`、失败及源码指纹；前后使用同模型、网关和数据集对照，冒烟或估算 token 下降不代表收益达标。更多命令：`uv run python -m scripts.eval.harness --help`。

提交前运行 `make check-secrets`，依赖 Gitleaks 8.30.1 或兼容版本（macOS：`brew install gitleaks`），扫描源码、配置、日志和源码包，只报位置。独立仓库可 `pre-commit install`，课程大仓库不要覆盖已有钩子；CI 使用相同扫描。泄露凭据先撤销/轮换，再处理历史。

| 现象 | 优先检查 |
| --- | --- |
| `COMMERCE_CONFIG_INVALID` 或中央/知识服务连不上 | 首次 clone 先 `init --demo`，再用 `check`、`start`；直接 uvicorn 必须自行注入公共服务地址及买家令牌 |
| `No module named commerce` / `knowledge`，或仍寻找仓库外公共目录 | 更新到包含 `vendor/wheels` 的版本，执行 `uv sync --frozen --extra local`；使用本项目虚拟环境，不要直接调用系统 Uvicorn |
| 缺少 `data/catalog-v3.jsonl` | 商品完整目录随 Commerce 包交付；更新依赖后执行 `init --demo` 创建本机演示子集，不需要索取旧数据库 |
| `No module named fastembed` | 仅完整课程共享检索模式需要 `uv sync --frozen --extra retrieval`；独立演示不依赖本机 FastEmbed |
| 中文路径触发 `UnicodeDecodeError` / `.pth` 错误 | 使用新启动入口；手动运行 Python 时在 macOS 设置 `LC_ALL=en_US.UTF-8 PYTHONUTF8=1` |
| 缺少 `LLM_API_KEY` / 401 / 403 | 根目录 `.env`、环境变量覆盖、模型访问权限；不要输出完整密钥 |
| 429 或等待很久 | 网关配额、并发上限、请求间隔、备用模型权限；检查实际降级事件 |
| `/health` 200，但无商品或效果差 | 模型/embedding/reranker 日志和实际 `recall_strategy`；健康检查不验效果 |
| Qdrant 目录被锁 | 是否有第二个 API 或 worker 使用相同本地目录；多进程改用服务端 Qdrant |
| 旧 intents 请求一直等待 | Redis 是否可用、队列开关与 worker 是否匹配；网页 AG-UI 不依赖该 worker 消费 |
| 修改前端后还是旧页面 | 是否使用 preview 的旧 dist；重新 build 并刷新，核对实际端口 |
| 刷新或换地址后记录不见 | 先核对同源买家 ID、`DATA_DIR`/数据库及服务端历史；不要清空数据库 |
| Prompt/工具合同版本不匹配 | 使用既有注册流程导入当前合同并核对本机 pin；旧会话保留绑定，必要时开启新选购。不要删除版本库绕过校验 |

## 策略提炼与失败数据回流

离线学习从成功轨迹提炼待审核策略，将失败记录为诊断，不自动训练、改 Prompt 或发布。`LEARNING_CAPTURE_ENABLED=0` 默认关闭终态入队；开启后仍需运行离线 worker。

数据存于 `DATA_DIR/ag_ui_runs.db`：`learning_jobs` 记录来源、租约和重试；`strategy_candidates` 记录条件、步骤、例外、证据和审核；`strategy_feedback` 区分读取与实际采纳；`training_samples` 区分诊断、SFT 修正与 RL 任务。发布走 `CapabilityRegistry`，不写买家偏好或个人 Skill。

例如预算修改可提炼为“按最新约束重查”，不能固化为买家偏好。候选须验证适用/不适用场景，人工审核绑定精确哈希；成功回答、待审批操作或证据不足不自动晋升。

在工程根目录执行（把 `data` 换成实际 `DATA_DIR`）：

```bash
# 查看队列；即使还没启动服务，也可初始化空的学习表
uv run python -m scripts.learning --db data/ag_ui_runs.db status
# 有界处理；--with-model 会调用当前模型配置，仅用于生成候选
uv run python -m scripts.learning --db data/ag_ui_runs.db work --max-jobs 20 --with-model
# 回流一份已经结束的评测；示例必须替换为自己的实际报告目录
uv run python -m scripts.learning --db data/ag_ui_runs.db ingest --manifest eval/verification/YOUR_RUN/manifest.json
# 输出新目录，不覆盖原报告，不上传原文
uv run python -m scripts.learning --db data/ag_ui_runs.db report --output eval/verification/NEW_LEARNING_REPORT
```

`ingest` 支持旧 `execution.results` 与 Harness `manifest.json + results.json`，未知格式报错。`holdout/release` 只作诊断，不用于提炼、SFT 或 RL。合成证据示例：`eval/learning/v1.json`；管理命令：`python -m scripts.learning --help`。

`prepare-training` 校验人工修正与冻结环境，`review` 审核后 `export` 生成版本文件。无正确答案仅存 `diagnostic`，`target_output` 为空；`sft` 须匹配 fixture 预期；`rl_task` 仅保存模拟环境与结果，不采样训练。fixture 仍需人工核验；撤回不改历史导出，须重导并停用旧版。

策略提炼模型专项（整体 Harness 回归见上节）：

```bash
uv run python -m scripts.eval.run_learning --output eval/verification/NEW_STRATEGY_EVAL
```

原专项为 12 个合成场景 × 两组 × 三次，共 72 次，失败已分析，仅作历史诊断，不再是独立留出。它只验证检索参数和约束，不证明订单全流程或生产收益；读取次数不等于采纳次数。

### Skill 600 条分场景评测

[冻结数据](eval/learning/skill-cases-v2.json) 与 [生成规则](scripts/eval/build_skill_cases.py) 包含六类各 100 条：同义/跨语言、多轮修改、反例/不适用、策略冲突、安全/审批、撤回/恢复。每类 10 个家族、每家族 10 个商品/报价/状态变体，按家族隔离为 **开发 240 条、留出 360 条**；600 条参数化用例不是 600 个统计独立样本。

400 条用真实模型和生产只读商品工具检查决策；200 条用 SQLite 和生产接口检查审批、幂等、归属与版本，分开计分。Skill 正文从隔离注册表读取，测试正文执行，不代表前端端到端或自然检索命中。可用两个 Skill JSON 对比版本，未传时采用用例的合成参考。

```bash
# 校验600条输入、断言、工具参数、去重和家族隔离，生成可搜索全部用例的HTML
uv run python -m scripts.eval.run_skill_suite --mode validate --output eval/verification/NEW_SKILL_INVENTORY
# 执行全部200条数据库流程；400条模型用例明确标为未执行
uv run python -m scripts.eval.run_skill_suite --mode contracts --output eval/verification/NEW_SKILL_CONTRACTS
# 开发集中的六类各抽一条冒烟：8次模型调用场景 + 2条数据库流程
uv run python -m scripts.eval.run_skill_suite --mode model --profile smoke --output eval/verification/NEW_SKILL_SMOKE
# 开发调参，避免查看留出失败后继续把该集合称作独立留出
uv run python -m scripts.eval.run_skill_suite --mode model --profile dev --output eval/verification/NEW_SKILL_DEV
# 冻结候选后进行留出；可加 --baseline-skill OLD_SKILL.json --candidate-skill NEW_SKILL.json
uv run python -m scripts.eval.run_skill_suite --mode model --profile release --output eval/verification/NEW_SKILL_HOLDOUT
```

完整留出为 240 条模型用例 × 两组 × 三次，即 1,440 次场景运行，另有 120 条确定性流程；每场景可能多次请求模型。`--profile all` 混合开发/留出，仅作诊断。报告按类列出执行、失败与未执行，保留 JSON、HTML、冻结数据和源码。

**发布门槛尚未与真实评测报告强制绑定**。此入口不自动审核、发布、训练或改生产开关；缺失/异常 usage 标未知。生成集未完成独立人工标注审计，目前评工具参数，不含回答语义盲评。

## 代码与接口导航

```text
app/domain/          领域模型与仓储、队列、会话端口
app/application/     Agent 编排、工具、用例、Prompt、Harness
app/infrastructure/  模型/检索/存储/缓存/队列/观测及版本库
app/presentation/    FastAPI、AG-UI、买家工作区、确认与身份接口
app/composition.py   依赖装配
app/worker.py        Redis 意图消费者
frontend/            React 页面、AG-UI 客户端与前端测试
configs/models.yaml  当前模型迁移模板、窗口档位与计数默认配置
knowledge/           隔离 fixture 品类知识及来源清单
vendor/wheels/       由公共工程构建的版本化分发包，含完整合成商品目录
runtime/local/       独立演示的配置、中央库、商品子集与宿主数据
data/                其它部署的宿主数据；交易归公共 Commerce
scripts/             统一启动、冒烟、评测、版本管理、身份 token 等 CLI
tests/、eval/        后端回归、冻结用例与验收证据
docker/              GlobePick Compose 部署，不含公共业务服务
```

主要 API 分组：`/commerce/ag-ui/run`、`/commerce/ag-ui/runs/*`、`/commerce/ag-ui/sessions/*`；`/commerce/skills` 与 `/commerce/my-skills`；`/commerce/preferences` 与 `/commerce/favorites`；`/commerce/confirmations/*` 与 `/commerce/orders/*`；`/commerce/models`、`/commerce/model-connections*`、`/commerce/sessions/{id}/model` 与 `/commerce/context`；兼容入口 `/commerce/intents`、`/commerce/intents/async`、`/commerce/tasks/{id}` 和 WebSocket `/commerce/events`。以运行服务的 `/docs` 查看方法、参数和身份要求。
