# 个人扩展：创建、试用与启用

侧栏“扩展”当前展示插件、技能和 MCP 连接器；智能体标签、新建和模板入口暂时收起，已有配置和后台执行能力保留。上传内容保存到 GlobePick 服务端，仅当前账号可用；不会安装到访问者电脑。保存产生草稿，试用不代表启用，导出包不包含凭据。

## 最快体验

| 类型 | 操作 | 可验证的结果 |
| --- | --- | --- |
| 文本 Skill | 添加 → 上传扩展，选择 [travel-light/SKILL.md](travel-light/SKILL.md) | 检查正文、权限和版本；通过完整评测后才可启用 |
| Python Skill | 将 [budget-calculator](budget-calculator/) 的内容打包，根目录包含清单 | 在独立容器计算报价，查看结果和执行记录 |
| 公开 MCP | 添加连接器，地址填写 `https://mcp.deepwiki.com/mcp` | 检查连接 → 选择并授权 `read_wiki_structure` → 试用参数 `{"repoName":"openai/codex"}` |
| stdio MCP | 将 [offline-mcp](offline-mcp/) 的内容打包 | 容器内启动真实 MCP 程序，枚举并调用 `unit_price`，结束销毁容器 |
| 插件 | 添加插件，组合已经保存的组件，或上传完整 ZIP | 统一版本管理；组件可独立停用或复制成新草稿 |

页面外部执行要求 HMAC 签名身份；本机演示必须由管理员显式开启 `local_demo`，且请求来自回环地址。第一次测试可以使用 DeepWiki，不需要任何账号密钥。其他服务必须先加入管理员维护的精确地址/工具策略，用户的只读勾选不能替代平台授权。

## 包格式

ZIP 根目录使用 `globex-extension.json`，声明中直接包含组件正文：

```json
{
  "schema_version": 1,
  "kind": "skill",
  "name": "轻装出行",
  "description": "按重量和预算比较旅行装备",
  "body": "遵守本轮用户约束，只引用查到的商品资料，未知参数明确标注。",
  "tags": ["旅行"]
}
```

`kind: plugin` 的 `components` 为技能、连接器、智能体声明数组，不能嵌套插件。Python 脚本写在具体 Skill 的 `scripts` 中，必须包含包内入口和输入/预期输出示例；见报价计算器清单。不要在包中填写 API Key、安装命令、Hook、自报分数或授权。

也支持路径式根清单 `globex.plugin.json`：

```json
{
  "schema_version": 1,
  "name": "travel-pack",
  "description": "旅行选购方法与专家",
  "version": "1.0.0",
  "components": {
    "skills": ["skills/travel/SKILL.md"],
    "connectors": [],
    "agents": ["agents/comparer.json"]
  }
}
```

两个根清单不能同时存在。Agent/连接器 JSON 使用对应的完整 `ExtensionManifest` 字段；`SKILL.md` 使用名称、描述元数据与正文。导入限制：压缩包 10 MiB、展开 50 MiB、500 个文件、压缩比 150；拒绝路径穿越、链接、重复路径及嵌套包。

## 智能体和协作（当前页面入口已收起）

模型可继承当前会话，也可绑定已有模型的精确配置版本。`fresh` 从独立上下文开始；`fork` 复制父会话中完整的消息前缀，不改原历史、不复制交易确认票据或提高权限。原试用接口只读取输入的测试任务，不读取其他会话。

主 Agent 通过 `discover_extensions` 发现已启用能力，通过 `invoke_extension_agent` 委派；`invoke_extension_team` 最多安排 6 个任务、并发 3，支持前置依赖与共享预算。专家最多 8 轮、180 秒，不递归派生。当前实现是有界协作，不包含自由消息箱 swarm。

Skill/MCP 引用锁定版本与内容哈希；每轮冻结可用能力，执行中复核撤销。自动化保存时冻结扩展，老任务不会自动获得后来安装的能力。版本恢复产生新草稿；检查和授权未通过时不会替换活动版本。

## 沙箱与 MCP 运行边界

工程复用 AgentScope `DockerBackend`、`MCPClient` 和原生 Agent。上传程序仅进入沙箱：固定镜像、非 root、只读根文件系统、无宿主目录挂载、禁网、256 MiB 内存、0.5 CPU、32 个进程，并限制输出和存活时间。程序文件临时复制到沙箱且初始只读；这不是宿主包目录挂载。

本机已知示例可显式准备 Docker 演示环境：

```bash
uv run python -m scripts.setup_extension_sandbox --data-dir data --local-demo
```

生产执行需要已安装的 `runsc` 或 `kata-runtime`，用 `--runtime runsc` 或 `--runtime kata-runtime` 配置；缺失时拒绝执行，不回退到宿主。当前配置工具仅支持本机 Unix socket。普通 Docker 演示不代表强隔离生产验收，不能用于开放接收恶意上传。

HTTP MCP 支持公开服务或专用 Bearer，凭据加密保存；仅访问策略允许的公共 HTTPS 地址，冻结工具目录/Schema，精确授权后调用，目录漂移需重新检查。当前没有 OAuth 浏览器授权。stdio 仅支持固定镜像已有依赖、无网络、无永久凭据的程序，不执行 `npx` 下载或包内安装命令。

[语雀官方 MCP](https://github.com/yuque/yuque-mcp-server) 需要 `YUQUE_TOKEN` 且要访问语雀网络；不能原样装进当前离线 stdio 沙箱。接入真实语雀需专用账号令牌和另行验证的受控服务桥接。本轮真实公共链路使用 DeepWiki，未声称语雀已接通。

## 启用门禁与验收

“运行完整评测”提交持久队列，由独立 worker 执行并生成 HTML 与逐条证据；可取消，API 重启会恢复排队任务，进程崩溃后的模型执行不会自动重放。

1. 扩展安全 6 类各 100 条，共 600 条，其中 100 条实际运行容器；缺少环境或任一失败都不能通过。
2. 再验证脚本示例、连接器当前目录/授权、智能体精确依赖。
3. 选购正文质量 600 场景，默认共 2,400 次模型对照与 200 项合同；指定模型单独跑，不能借用其他模型分数。总分至少 95、每组至少 90、不劣于基线，约束冲突必须全部通过。
4. 服务端校验内容/代码/数据集指纹与结果，用户核对权限后启用。客户端不能提交“已通过”分数。

上述正文质量分不等于任意 MCP 业务或全部原生角色任务均已验收。工程专项、功能冒烟、完整质量和生产收益分别报告。当前示例只完成试用，未跑完整质量矩阵，保持草稿。
