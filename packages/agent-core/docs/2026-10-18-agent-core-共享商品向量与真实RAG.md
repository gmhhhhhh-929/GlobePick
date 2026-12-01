# 共享商品向量与真实 RAG

商品向量由一个独立进程持有。Globex 与 Voyager 通过 HTTP 读取同一集合，客户端不会同时打开 Qdrant Local 目录，也不会复制第二份索引。知识文档向量仍按产品资料范围分别管理。

## 已有商品向量的复用

当前复用 Globex `data/product-vectors-multilingual/qdrant` 中的 `full_products_multilingual_minilm`：3700 条、384 维。模型为 `sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2`，编码版本为 `mean-pooling-onnx-q-content-chunks-128-v1`，权重及编码资源指纹为 `206c0293736a2f43ff876e3c86171a8577db10dda7a1852175293aaf7b045174`。

旧 `data/qdrant/globex_products` 的 500 条向量缺少模型身份，且维度为 1024。它们保持原样，不被冒充成此次已验证的数据。

共享服务启动先检查每个商品的模型身份、文本 SHA-256、维度与距离类型。默认只复用，不补建。查询再复查召回记录的身份与文本指纹。模型、维度、版本、目录或文本不一致会报错，不会把 BM25 降级当成成功。

## 生态模式启动

在 Globex 工程目录执行，使用工程自己的可编辑 `packages/agent-core`：

```bash
uv sync --frozen --extra retrieval
uv run --extra retrieval python -m agent_core.retrieval.local_models \
  --embedding-cache .cache/multilingual-models \
  --reranker-cache .cache/retrieval-models --port 18081
```

另一个终端启动唯一向量所有者：

```bash
uv run --extra retrieval python -m scripts.shared_catalog_server \
  --catalog data/catalog-v3.jsonl \
  --index-dir data/product-vectors-multilingual/qdrant \
  --model-cache .cache/multilingual-models --port 18082
```

两个服务默认只监听 `127.0.0.1`。第一个服务运行真实 ONNX Embedding 与 Cross Encoder，没有聊天模型接口。第二个进程独占已有商品索引，通过 `/health` 与 `/v1/catalog/manifest` 暴露不含凭据的版本、目录与存储身份。

Globex 显式配置 `AGENT_SHARED_CATALOG_URL=http://127.0.0.1:18082`，以及同版本本地 Embedding 与 Rerank 配置。Voyager 配置 `VOYAGER_SHARED_CATALOG_URL=http://127.0.0.1:18082`。商品原始文件的指纹必须一致。Globex 的查询模型、维度、版本、endpoint 也必须匹配服务清单。启用后两个工程都不直接打开共享向量目录。

## 单独购买某个项目

每个产品都携带 `agent-core` 完整源码和 `scripts/shared_catalog_server.py`。学员不需要另一个产品工程。模型权重不放进源码交付包；第一次启动本地模型服务时，FastEmbed 从模型仓库下载真实权重到本工程 `.cache`。已有缓存可离线复用，资源 hash 会进入 Embedding 版本身份。

先安装本项目的 `retrieval` 依赖并启动本地模型服务，再执行：

```bash
uv run --extra retrieval python -m scripts.shared_catalog_server \
  --catalog data/catalog-v3.jsonl \
  --index-dir data/shared-product-vectors/qdrant \
  --model-cache .cache/multilingual-models --build --port 18082
```

`--build` 仅用于独立课程环境第一次创建本地索引，或显式维护变更商品。后续去掉该参数，默认验证并复用。生态共享环境继续使用上面的已有目录，不能在两个产品里各执行建库来声称“共享”。同一目录的第二个所有者会被 Qdrant 文件锁拒绝。

首次下载需要访问模型仓库。自建商品、订单等业务数据始终来自本项目数据库/版本化资料，不调用外部电商平台。可替换为其他真实专用模型服务，但必须建立与新模型匹配的新向量空间，不能直接复用不兼容旧向量。

## 实际检索链路

1. 真实 MiniLM 编码查询，长文本按真实 Tokenizer 分块并加权池化，不丢弃尾部。
2. 查询共享 Qdrant 商品向量，与 BM25 候选做 RRF 融合。
3. 真实 `Xenova/bge-reranker-base-int8` Cross Encoder 对候选评分；去重相同文本后恢复原候选映射，缺失分数或非有限值直接拒绝。
4. 长文档按真实 512 Token 查询文档窗口完整分块，取最相关段落得分；所有分块真实输入消耗计入 usage。
5. 返回原商品 ID、文本 hash、模型与存储身份、各阶段候选数和真实请求账本，未知输出 token 保留 `null`。

知识 RAG 的证据有效期、版本引用和原文回查仍由各产品负责，底座不把教学资料包装成真实平台政策。

## 验证与回滚

Globex 可重复执行：

```bash
uv run python -m scripts.verify_shared_rag --output eval/verification/<新目录>
```

脚本强制验证完整纯向量加精排、混合加精排、全量 3700 条复用且新增商品向量为零、错模型及错目录返回 409。真实初次验收证据为 Globex `eval/verification/2026-10-18-agent-core-shared-rag-v1/report.json`。

公共协议与所有者的确定性测试在 `tests/test_retrieval_protocols.py`、`tests/test_shared_catalog_client.py`、`tests/test_shared_vector_owner.py`。测试覆盖乱序响应恢复、向量/分数非法值、不完整精排拒绝、只复用不建库、文本变更拒绝与单所有者文件锁。

回滚时停止两个检索服务，撤销显式共享 URL 与本地检索模型配置，恢复原模型/集合配置。已有 3700 条商品向量及旧 500 条集合均未被此次迁移重写。知识模型切换需要使用独立的新集合，不能覆盖原 1024 维知识向量。

## 失败计量与运行版本核验

共享检索不把失败当成功。Embedding 成功、重排失败时，HTTP 503 的安全错误详情仍携带实际发生的两个阶段回执：保留已知 Embedding 输入消耗；重排 HTTP 失败但没有 usage 时保持未知。模型返回了 usage 但向量形状、身份或评分协议非法时，失败阶段同样保留已知消耗。本地索引查询失败仅保留此前发生的 Embedding 回执，不伪造未执行的重排调用。供应商响应原文、请求正文和认证头不会进入错误详情。

客户端异常保存结构化 `stage_receipts`；产品依照实际回执记账。客户端连共享服务都无法连通时，供应商执行情况未知，不编造 Embedding 或重排调用。

Embedding 适配器核对响应显式提供的 `model` 与 `model_version`；即使向量维度相同，返回不同模型或权重版本也会拒绝复用。响应没有身份元数据时保持兼容，但 `modelObserved`、`versionObserved` 明确为 `false`，配置值不冒充观测结果。

Globex 第一次加载共享清单时使用异步锁固定目录指纹，后续请求和响应均核对该指纹。即使共享服务继续使用相同 Embedding key，更换商品目录也不会让客户端把新向量与旧商品展示信息混在一起。

两服务在模块导入时冻结实际底座源码 hash，健康回执不会在运行途中读取磁盘新文件来虚报版本。正式验证脚本记录实际底座导入路径与完整 Python 源码指纹，并核对模型服务和共享索引服务的运行时指纹一致。
