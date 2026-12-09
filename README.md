# GlobePick · AI 智能导购助手

GlobePick 是面向跨境购物场景的多 Agent 导购应用。用户可以用自然语言描述用途、预算和收货地，由智能体完成需求澄清、商品检索、候选比较与订单操作，并在同一界面查看商品卡片、执行进度和交易确认信息。

项目基于 **AgentScope、FastAPI、React 与 AG-UI** 构建，围绕复杂购物任务提供上下文治理、工具执行护栏、长期偏好和可追溯的操作流程。当前本地体验使用合成商品目录及模拟支付、退款，不接入真实电商供给、支付或物流。

## 主要能力

| 能力 | 说明 |
| --- | --- |
| 多 Agent 协作 | 主 Agent 处理对话与任务规划，简单任务直接执行，复杂任务按需委派搜索或交易子 Agent；支持并行处理与独立子任务上下文。 |
| 上下文治理 | 将较早的大体积工具结果归档为可回查证据，按需压缩历史，保留当前约束、候选商品与待办状态，支持持续多轮选购。 |
| 工具执行护栏 | 检查操作前置条件和返回结构，识别重复调用且无新增信息的循环，结合迭代预算、超时与熔断约束执行过程。 |
| 长期偏好 | 管理用户明确表达的喜好与排斥条件，按当前需求召回相关偏好，支持修改、删除和持久化；Agent 发起的偏好变更需用户确认。 |
| 商品与知识检索 | 基于 Embedding 与 Qdrant 召回商品和知识证据，支持配置混合召回与重排；价格、库存及配送条件由 Commerce 服务核验。 |
| 交易确认 | 将订单准备、用户确认和最终提交分开，校验确认内容及有效性，并通过幂等处理约束重复提交。 |
| AG-UI 交互 | 通过 SSE 流式展示回答、工具进度、商品卡片与确认状态，持久化运行事件，支持会话恢复与执行记录查看。 |
| 运行观测 | 使用 OpenTelemetry 关联接口、Agent、模型和工具调用，可对接 Langfuse 查看调用耗时、Token 用量及异常。 |

一次典型的选购流程：

> 描述需求 → 澄清条件 → 检索与比较 → 核验商品信息 → 用户确认 → 提交操作

## 技术栈

| 模块 | 技术 |
| --- | --- |
| Agent 与服务 | Python 3.11–3.13、AgentScope 2.x、FastAPI |
| 前端与交互 | React 18、TypeScript、Vite、AG-UI、SSE |
| 数据与检索 | SQLAlchemy、SQLite、Qdrant、Embedding |
| 可观测性 | OpenTelemetry／OTLP、Langfuse |
| 本地开发 | uv、Node.js、npm |

## 快速开始

准备 **Python 3.11–3.13、uv、Node.js 22 和 npm**。聊天模型需支持 OpenAI 兼容的工具调用与流式输出，向量模型需支持 Embeddings 接口。以下步骤使用独立本地演示环境，无需先启动 Redis 或 Qdrant 服务。

### 1. 获取项目并初始化

```bash
git clone https://github.com/gmhhhhhh-929/GlobePick.git
cd GlobePick

uv sync --frozen --extra local
npm --prefix frontend ci
uv run --frozen --extra local python scripts/dev.py init --demo
```

初始化会在 `runtime/local/` 创建演示数据和私有服务配置；根目录没有 `.env` 时，会根据 [配置模板](.env.example) 创建文件。同一模式下重复初始化会保留已有数据与配置。

### 2. 填写模型配置

编辑根目录 `.env`。下面是仓库模板中的配置示例，请填写自己的密钥，并根据已开通的服务调整地址、模型和向量维度：

```dotenv
LLM_BASE_URL=https://dashscope.aliyuncs.com/compatible-mode/v1
LLM_API_KEY=
LLM_MODEL=qwen3-max
EMBEDDING_MODEL=text-embedding-v4
EMBEDDING_DIM=1024
```

向量模型使用独立服务时，额外配置 `EMBEDDING_BASE_URL` 和 `EMBEDDING_API_KEY`。首次启动会调用向量模型构建商品索引；AI 选购需要有效模型凭据，调用费用按所用服务计算。

### 3. 检查并启动服务

```bash
uv run --frozen --extra local python scripts/dev.py check
uv run --frozen --extra local python scripts/dev.py start
```

启动器依次运行 Commerce（`8003`）、Knowledge（`8004`）和 GlobePick API（`8000`）。保持终端打开，按 `Ctrl+C` 停止本次启动的服务，运行数据会保留。

`check` 检查依赖、目录和必填配置；模型密钥是否有效及完整选购流程是否可用，需要在启动后实际验证。

### 4. 打开前端

另开终端，在项目根目录执行：

```bash
npm --prefix frontend run dev -- --host 127.0.0.1 --port 5173 --strictPort
```

访问 **[http://127.0.0.1:5173](http://127.0.0.1:5173)**，尝试发送：

> 预算 300 元以内，帮我找一个能寄到中国的轻便背包，并说明推荐理由。

服务状态和接口文档：

```bash
uv run --frozen --extra local python scripts/dev.py status
```

- [API 健康检查](http://127.0.0.1:8000/health)
- [API 文档](http://127.0.0.1:8000/docs)

## 配置与扩展

- 默认本地体验使用远程 Embedding 和本地 Qdrant 存储；BM25／RRF 混合召回与重排需要按配置启用。
- Knowledge 服务初始化为空库，完整知识问答需要导入、审核并发布资料。
- 支持通过个人 Skill 与 MCP 扩展选购能力，参见 [扩展示例](examples/extensions/README.md)。
- 以图搜索和语音输入按需配置，参见 [图片检索配置](configs/multimodal-setup.md) 与 [语音配置](configs/speech-setup.md)。

模型、检索与运行参数的完整选项见 [.env.example](.env.example)。
