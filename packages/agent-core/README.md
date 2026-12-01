# Agent Core

公共 Agent 技术底座，发行名 `agent-core`，Python 包名 `agent_core`。本工程维护上游源码；Globex、Voyager 各自携带 `packages/agent-core` 完整源码，通过项目内部的 editable 相对路径安装。单个课程包不需要另外下载本工程，学员可直接修改包内源码。

## 核心能力

| 模块 | 职责 | 产品保留的职责 |
|---|---|---|
| context | CommerceContext、六维可信 scope、异步隔离、fork 元数据副本、运行模型/Prompt 快照 | 身份鉴权、业务字段、旧会话格式 |
| model_protocol | 工具权限响应校验、流式工具片段完整性与关闭 | 何时必须重新调用业务工具 |
| usage | 供应商实际 usage 归一化、未知状态、Decimal 原币费用 | 凭据库、请求账本、价格配置 |
| guards | 相同参数与结果的进展检查、失败重试、工具次数与输出预算 | 易变字段清单、产品错误合同 |
| skills | SKILL.md 解析、版本哈希、工具白名单、指令权限限制 | 技能内容、启停、修订与发布存储 |
| retrieval | 向量/重排协议校验、模型身份、真实 HTTP 模型、本地专用模型、统一商品索引入口 | 商品领域、知识权限与有效期、引用来源 |
| distribution | 源码指纹、三方升级预览、学员改动保护、文件替换失败回滚 | 交付包、课程初始化资源 |

已有 Prompt 发布、模型 vault、知识文档修订、上下文原文归档和长期记忆继续由产品适配器读写原有存储。公共包不合并买家与商家会话，也不把订单、库存、税费规则放进技术底座。

## 核心数据与运行方式

`CommerceScope` 明确 `app_id/workspace_id/principal_type/principal_id/roles/session_id`。产品决定可信身份，再绑定不可跨身份修改的上下文。运行使用固定模型、Prompt、Skill 和知识版本；压缩投影与原始检查点分别保存。

商品向量在生态模式由一个服务持有，两个产品使用同一个集合、模型身份与商品文本哈希。现有 Globex 的 3700 条多语向量可直接复用。每个独立课程包也包含初始化商品目录与检索服务源码；单独部署时显式建立自己的索引。共享模式连接失败不改为写入另一份索引。

其他商品、订单和库存的共同权威属于后续 `commerce-core` 业务边界，本轮保留各产品原事务和业务库。来源商品目录不自动成为商家的库存资产。

## 修改与升级

```bash
uv sync --group dev
uv run python -m pytest
```

在产品中修改 `packages/agent-core/src/agent_core/` 后，新进程直接执行该源码。`agent-core.lock.json` 记录上游逐文件哈希；同步使用上次上游、当前本地与新上游三方比较。双方同时修改同一文件时输出冲突，停止写入，保留学员修改。

## 方案与证据

- [技术实现方案](docs/2026-10-18-agent-core-技术实现方案.md)
- [核心功能与数据设计](docs/2026-10-18-agent-core-核心功能与数据设计.md)
- [迁移和验收清单](docs/2026-10-18-agent-core-拆分迁移与双工程验收清单.md)
- 原批准版本保存在 `docs/history/`，不改写历史设计审查哈希。

验收报告以两个产品 `eval/verification/agent-core-*` 新目录为准。单测、真实模型、RAG、源码交付和容器验证分别记录；未执行项不会写成通过。
