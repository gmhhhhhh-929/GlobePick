# Agent Core 拆分迁移与双工程验收清单

日期：2026-10-18，Asia/Shanghai。状态：**执行计划待审核；以下测试与模型命令本轮均未执行**。

关联：[技术方案](2026-10-18-agent-core-技术实现方案.md)、[核心数据](2026-10-18-agent-core-核心功能与数据设计.md)。当前盘点不是行为基线；此前历史通过数不能作为拆分后的验收结果。

## 1. 验收对象与放行原则

必须独立验收四个对象：公共包、Globex、Voyager、两份洁净源码交付物。电商数据联通是后续独立批次，不能把技术包抽取完成写成订单/库存已经联通。

| 层次 | 必须证明 | 不足以证明完成的情况 |
| --- | --- | --- |
| 公共合同 | 协议、usage、权限、版本、上下文/工具配对、取消/恢复等 | 仅导入成功或复制了同名文件 |
| 产品回归 | 原全量后端、前端、类型检查与构建，业务路径保持 | 只跑公共包测试 |
| 真实模型 | 两项目各自迁移前后同条件，原场景/断言完整，实际账本与证据一致 | 只跑模型连接探针、注入假响应、只重跑失败题 |
| 源码交付 | 单包空库启动、完整初始化、修改底座实际生效 | 作者当前目录/旧venv/已有数据库正常 |
| 生态业务 | 同一订单和库存权威、并发/重试/取消/出库守恒 | 只让两个项目读取同一商品JSON |

功能质量/安全验收与收益发布分开。机械搬迁不启用新模型、预算、缓存、检索权重或Prompt策略；需要改变默认策略时按原release门禁验收，不能把原未通过的收益项目宣布通过。

## 2. P0：先修验收覆盖，再建立基线

### 2.1 冻结材料

产品分别保存：工作区源码快照、公共包快照、锁文件、AgentScope/Python/Node版本、固定教学数据、模型/网关指纹、实际温度与思考设置、有效Prompt/Skill/工具/策略、场景与评分器。只使用隔离数据库，不修改作者运行库或复制真实用户记录做评测。

当前有未提交修改，Git HEAD不足以定位被测代码。基线与候选分别在可保留的隔离源码目录运行，验证时对照各自源码；跨版本比较允许源码变更，但模型、网关、输入数据、任务、断言、次数和有效策略保持可比。

### 2.2 SourceManifest升级

现状：Globex app/runtime指纹及评测source manifest、Voyager `source_fingerprint(backend/voyager)`均未覆盖未来公共包。拟新增版本化有效源码清单，至少包含：

- 产品源码与参与验收的前端、适配器、测试。
- `packages/agent-core/src`、所执行的公共测试、包内运行资源/迁移。
- `agent-core.lock.json`、pyproject/uv.lock、前端包与锁文件。
- Harness脚本、题集、断言/评分器、有效Prompt/Skill/策略引用。
- 如采用UI/commerce包，同步纳入其实际源码与资源。

不扫描`.env`、vault、真实运行库、缓存、虚拟环境、node_modules。运行数据集单独做受控逻辑hash，凭据只记录不可逆版本引用或服务身份指纹。额外记录公共模块实际导入路径与代码树hash，防止误用作者机器另一份已安装包。

P0新增回归：只改公共包一字节/删除文件，旧verify必须失败；只改被执行的评分器/题集/Prompt也必须失配；报告缺场景、非真实模型、失败门禁或未完成请求不能因退出码0被视为通过。新算法先在尚未搬迁的两工程上建立基线，旧算法证据保留而不改写。

### 2.3 独立初始化材料

Voyager当前`CatalogSource`默认向上寻找Globex目录，这是本轮核实的实际交付缺口。P0把版本化教学catalog、来源/哈希和导入合同随Voyager本项目交付；默认只读本地材料，首次真实写入SQLite，已有库不被重置。源库存/售价仍不算商家资产。

共同数据集可由公共工程维护同一发行版本，两个课程分别携带副本。缺文件、同版本hash变化、导入中断等明确报错/恢复；现有库3700记录不能替代空库验证。

## 3. P1–P4：抽取与接线

| 批次 | 具体动作 | 每批必要检查 |
| --- | --- | --- |
| P1 建包/分发 | 正常Python构建元数据、产品内源码路径、editable、锁文件、`test-foundation`；导出allowlist | 导入无副作用；删除中央仓库/兄弟工程仍安装；公共测试实际执行 |
| P2 模型与计量 | 按纯协议、usage、成本、配置hash、预算/循环边界提机制；产品留store/vault/policy | 原探针/流式/取消/未知usage/缓存语义保持；实际请求计量对应 |
| P3 运行与资源 | session/context/tool/prompt/skill/memory各自最小接口；兼容导入、旧StateCodec和历史引用 | 多轮/停止/恢复、会话并发、原文不覆盖、分支只读、版本固定、Prompt灰度/撤销保留 |
| P4 RAG/UI/可选适配 | 检索/索引/来源合同、namespace/cache/通用前端逻辑；保持原协议与业务卡片 | 原过滤/时效/多语言/多模态/来源/扩展仍有覆盖，真实链路状态分别列出 |

每批先保留行为再移动实现，不通过修改预算、题目、阈值或断言“适应”新结果。旧import可做兼容转发，公共机制实际执行只有一个实现；不使用跨项目sys.path补丁/软链接假装独立交付。

旧存储继续由产品adapter处理。必要schema/状态变更单列迁移、备份、dry-run和回滚；模型密钥、运行库、买家记录不进入公共源码同步。

## 4. 现有测试入口（已核对命令，尚未执行）

分别在两个产品根目录操作。每次安装使用本项目锁文件，记录实际依赖，避免父仓库workspace或旧环境污染。

Globex当前入口：

```bash
uv sync --frozen --group dev
npm --prefix frontend ci
uv run --frozen python -m pytest -q
npm --prefix frontend test
npm --prefix frontend run build
```

Voyager当前入口：

```bash
uv sync --frozen --group dev
npm --prefix frontend ci
make check
```

拟新增：`make test-foundation`并纳入两产品`check`/CI。现有Globex `testpaths=tests`、Voyager `testpaths=backend/tests`不会自动执行嵌套公共包测试，必须显式接入。前端公共包也需独立执行其测试和类型检查。

全量报告分别记录passed/failed/skipped、退出码、原始日志和环境。关键安全/业务/交付合同不允许以skip放行；可选未启用组件的跳过须与基线对照并说明，不把跳过计为通过。测试应隔离遥测与外部服务，不外发真实买家内容；有运行环境要求的Redis/沙箱测试明确报告是否执行。

## 5. 双工程真实模型：范围与前后对照

### 5.1 Globex

当前 `make eval-harness` 的实际范围是确定性契约与 **6个smoke场景×current/candidate两策略**。不能写成48场景全量验收。原完整套件48题由15个dev和33个holdout构成，原重复次数分别为2和3。

现有smoke命令，基线与候选各用全新目录：

```bash
make eval-harness HARNESS_RUN_DIR=eval/verification/foundation-BASE_OR_CANDIDATE-smoke HARNESS_PYTHON='uv run --frozen python'
```

当前已有dev和release执行入口：

```bash
uv run --frozen python -m scripts.eval.harness run --profile dev --strategies current,candidate --output eval/verification/foundation-BASE_OR_CANDIDATE-dev
uv run --frozen python -m scripts.eval.harness run --profile release --strategies current,candidate --output eval/verification/foundation-BASE_OR_CANDIDATE-holdout
```

上述命令有既有发布/收益规则，必须按真实报告解释。为了明确“代码抽取的48题功能回归”和“策略收益启用”，P0拟新增独立`regression`档：**逐字引用原48题、原断言、原dev/holdout重复次数和完整策略矩阵**，只验证功能/安全/证据完整及前后可比；原`release`与收益规则保留。新档位本轮未实现，其完整矩阵校验本身要有合同测试，不能删难题或放松原质量断言。

拟新增入口：

```bash
uv run --frozen python -m scripts.eval.harness run --profile regression --strategies current,candidate --output eval/verification/foundation-BASE_OR_CANDIDATE-regression
```

smoke和完整回归均为实施后的验收要求。完整矩阵会产生较多真实请求，执行前冻结预期场景/重复/策略清单与限额；实际请求数、token、失败和费用以ledger为准，不在设计阶段编造成本。

跨代码版本比较采用相同策略，例如基线current对候选current；候选策略同理：

```bash
uv run --frozen python -m scripts.eval.harness compare --baseline <迁移前目录> --candidate <迁移后目录> --baseline-strategy current --candidate-strategy current --output <新比较目录>
uv run --frozen python -m scripts.eval.harness verify <本源码对应目录>
```

比较还须读取报告中的质量/安全矩阵、失败变化、模型/网关/数据/环境/配置可比性，不能只看compare返回0。若修改默认策略、阈值、模型或启用显式缓存，额外按原 `make eval-harness-release` 通过收益门禁；纯源码搬迁不声称节省token或启用新策略。

### 5.2 Voyager

现有入口，基线与候选分别运行：

```bash
uv run --frozen python scripts/eval_harness.py contracts --output eval/verification/foundation-BASE_OR_CANDIDATE-contracts
uv run --frozen python scripts/eval_harness.py smoke --suite parity --dataset <冻结parity数据集.sqlite3> --output eval/verification/foundation-BASE_OR_CANDIDATE-parity
uv run --frozen python scripts/eval_harness.py smoke --suite capabilities --dataset <已含固定RAG资料的能力数据集.sqlite3> --output eval/verification/foundation-BASE_OR_CANDIDATE-capabilities
```

parity固定3题，capabilities固定8题；多轮包含各自原追问。能力数据集须在冻结前生成固定资料，不能传未含资料的新库导致测的不是同一数据集。候选可使用原`--baseline <同suite基线/report.json>`，仍保留独立报告与请求账本。

```bash
uv run --frozen python scripts/eval_harness.py compare --baseline <基线/report.json> --candidate <候选/report.json> --output <新比较目录>
uv run --frozen python scripts/eval_harness.py verify <本源码对应目录>
```

当前verify主要比较源码，P0将增加联合门禁或由发行核验器补齐，失败报告不得因sourceMatches=true放行。新抽取基线必须重新获得完整实际usage，不能用旧usage未知报告证明费用/调用改善。

### 5.3 长上下文与真实外部能力

Voyager旧长上下文证据仅作为历史材料；当前`scripts/`没有标准化独立长上下文入口。P3拟新增：

```bash
uv run --frozen python scripts/eval_context.py --suite eval/context/foundation-long-v1.json --dataset <冻结数据库> --output <新目录>
```

固定原7对长历史、原问题与输入hash。核对真实摘要且实际送模、编号/原币约束、原始历史、工具成对、分页归档hash、未确认计划、同预算、请求账本及业务无写入；追加大工具回执、取消摘要与跨轮恢复。新增题独立编号，不替换旧题。

Globex保留其现有上下文专项和完整Harness题集中的相关场景；额外共同合同验证两边StateCodec/记忆/Prompt/模型固定的差异。

原已启用的embedding/rerank/Redis/MCP/沙箱/多模态能力按原适配配置做专项实测；未启用或不可用单列状态。Voyager当前向量网关此前未通过，不能用协议单测或BM25结果声明向量链路通过。没有凭据/网络时保留失败或未执行记录，不能静默跳过后宣称全部验证正常。

## 6. P5产品业务回归清单

Globex至少覆盖：搜索/过滤/比较、真实价格库存回查、确认创建/取消订单、幂等/并发、表单、历史与断线恢复、模型切换、Prompt分配/撤销、记忆/个人Skill、扩展/MCP既有权限、自动化与学习发布既有路径、多模态和缓存原启用状态。

Voyager至少覆盖：商品资料/来源认领/配对、发布草稿/真模型翻译/确认发布回查、平台订单导入同步/修复/审单/预留、采购合格隔离收货、拆包/报价/面单/打印/出库/平台回查、售后、结算先后到账/采纳/人工对账、税费/FX、来源资料维护、七页面与助手卡片、多轮/fork/停止/资源管理。

业务数量守恒、原币金额、确认边界、版本/幂等、权限、失败回查等原断言保持。保留空库闭环独立脚本，在当前源码重新运行；历史临时脚本归整成可重放入口后记录自己的hash。

## 7. P5–P6洁净交付与学员修改

拟新增发行核验入口，当前未实现：

```bash
uv run --frozen python scripts/verify_delivery.py --archive <课程源码包.zip> --workspace <全新临时目录>
```

两个源码包分别执行：

1. 解压到不含兄弟工程/中央公共仓库的目录；使用新的虚拟环境，清除继承PYTHONPATH等隐式项目路径。
2. 从本项目锁文件安装，确认底座不访问私有Git/npm/PyPI源；正常第三方依赖和真实模型配置仍按项目要求准备。
3. 用随包材料建立空库；核对来源商品、经营订单/库存、知识/技能/Prompt与数据版本。模型真实回复不使用假服务。
4. 从根目录启动，健康接口、主要页面、业务闭环与一次真实模型对话均可工作。
5. 记录 `agent_core.__file__` 及实际树hash，要求命中该工程的 `packages/agent-core/src`。
6. 在受控示例扩展点修改底座，运行底座测试、重启并实际请求，证明行为改变；恢复源码后行为恢复。源码显示modified，系统仍可学习使用。
7. 构造上游升级与本地改同一文件/删除/改名，验证三方冲突检测保留学员代码；回滚锁与源树后复测。
8. 改到中文/空格路径安装，排除作者绝对路径。若沿用Docker交付，则执行其原构建/启动路径。

Globex Dockerfile现先COPY pyproject/uv.lock再安装依赖；引入path包后必须在依赖安装前提供包元数据及源码，运行镜像也保留editable目标。不能只在作者本机安装成功。

发行包包含源码、公共测试、模块导读、锁文件、初始化材料/manifest、迁移、来源与许可说明、验收报告摘要；排除`.git/.env`、vault/主密钥、真实运行库、.venv、node_modules和缓存。

## 8. 升级、回滚与失败处理

源码更新采用三方比较：B为上次上游原版、L为本地、U为新上游。L=B可更新；U=B保留L；L=U已一致；双方不同改动输出冲突不覆盖。删除/重命名同样处理，先预览与临时树验证，保留旧锁、patch与上版源树。

回滚同时恢复公共源码、产品adapter、依赖锁、资源版本及必要的StateCodec；技术抽取优先不做破坏性schema迁移。涉及数据变更时使用各产品一致性备份、版本化迁移与明确恢复步骤，不把复制作者运行库当成初始化。

任一关键阶段失败则停止扩大迁移范围，保留失败目录、真正原因与修复，新目录完整复测。禁止删失败、改旧report、只跑单题或扩大预算掩盖回归。源码在评测后变化则重新执行受影响档位，文档排版变化除外。

## 9. 最终交付记录格式

最终报告逐产品包含：

- 当前代码/公共包/依赖/题集/模型/数据指纹，配置已脱敏。
- 后端、前端、公共包、构建的真实数量与原始日志。
- contracts/smoke/完整回归/长context各自完整矩阵、请求账本、前后对照与源码verify。
- 纯抽取的行为验收结论，以及未执行/失败/原未启用/外部不可用的明确清单。
- 两个独立课程包的文件清单/hash、空库初始化、底座修改生效、升级冲突、回滚与部署证据。
- 如执行P6，补同一订单贯通与库存并发、取消/发货竞争、重复事件/部分履约守恒证据；否则明确生态业务尚未迁移。

本轮文档只定义以上要求，所有运行通过数待实施实际取得。
