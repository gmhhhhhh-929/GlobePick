# 本地语音输入

输入框右下角麦克风使用自部署 Paraformer 中文流式模型。录音文字先预览，点击完成后填入草稿，由用户自行编辑、发送。音频不会交给聊天模型，也不调用付费 ASR。

## 首次安装

以下命令在 GlobePick 工程根目录执行。模型推理使用独立 Python 3.11 环境，避免与 AgentScope 主环境的 Torch、Transformers 依赖冲突。

```bash
uv venv --python 3.11 .venv-speech
uv pip install --python .venv-speech/bin/python -r configs/requirements-speech.txt
python3 scripts/setup_speech.py
```

下载 [Paraformer-zh-streaming](https://huggingface.co/funasr/paraformer-zh-streaming/tree/apache-2.0-20260804) 的固定提交和 Apache-2.0 许可文件，权重约 881 MB。下载器对每个固定文件核对长度与 SHA-256，不执行模型仓库代码。默认缓存位于 `~/.cache/globex/asr/paraformer-zh-streaming`；可用 `--model-dir` 指定路径。已存在但校验失败的文件不会被静默覆盖。

`configs/requirements-speech.lock` 保留本次 macOS arm64 / Python 3.11 的完整依赖快照；跨平台先按直接依赖文件安装并验证，不能把 macOS 快照当作所有平台都已验收。

## 启动

终端一运行本地识别服务：

```bash
LC_ALL=en_US.UTF-8 LANG=en_US.UTF-8 ASR_CPU_THREADS=1 \
  .venv-speech/bin/python scripts/speech_server.py --host 127.0.0.1 --port 18086
```

模型在启动时加载并预热，识别阶段离线运行。默认使用 CPU 单线程；本机 M4 Pro 的小样本测试中，多线程反而更慢。设备和线程可以调整，但必须重新测量目标机器。MPS 参数入口存在，本次没有做 MPS 验收。

在已有 GlobePick 后端配置中补充以下变量，然后用原来的启动方式重启后端：

```dotenv
ASR_ENABLED=true
ASR_INTERNAL_ENDPOINT=http://127.0.0.1:18086
ASR_ALLOWED_ORIGINS=http://127.0.0.1:5173,http://localhost:5173
ASR_MAX_DURATION_SECONDS=120
ASR_DAILY_SECONDS_PER_BUYER=600
ASR_MAX_CONCURRENT=1
```

`ASR_ALLOWED_ORIGINS` 必须和浏览器实际地址一致；使用 5178 时改为 5178，不接受通配。保留已有模型、交易、知识服务凭据、Prompt 版本和数据目录，语音配置不能绕过主项目的启动校验。独立识别服务不自动加载 GlobePick 的 `.env`，其 `ASR_MODEL_DIR`、`ASR_DEVICE`、`ASR_CPU_THREADS` 和可选 `ASR_INTERNAL_TOKEN` 需直接注入进程环境。

前端 Vite 已代理 `/commerce` 的 WebSocket；不需要把识别服务地址或内部令牌暴露给浏览器。麦克风需要 HTTPS 或 localhost 安全上下文，普通局域网 HTTP 地址不可用。

## 验证与使用

```bash
curl --fail http://127.0.0.1:18086/health
curl --fail 'http://127.0.0.1:8000/commerce/speech/capabilities?buyer_id=pao-coder'
uv run python -m pytest tests/test_speech_routes.py tests/test_speech_limits.py tests/test_speech_worker.py
npm --prefix frontend test -- --run
npm --prefix frontend run build
```

健康接口须返回 `ready: true`。第二条命令只适用于本机 demo 身份；正式身份需要应用已有认证。

点击麦克风，允许浏览器权限，看到“正在听”再开始讲话。再次点击麦克风或“完成”结束；Escape、取消、切换会话、页面进入后台都会停止采音。录音期间禁用发送，取消不改草稿。识别时如果手动编辑草稿，结束后保留预览，由用户点击“插入末尾”；超过 4000 字不会截断或覆盖原文。

单次最多 120 秒，单买家同时一路，默认每天累计 600 秒、部署同时一路。后端根据剩余额度收紧本次时长。识别较慢或网络拥塞会结束本次并提示，不能无限堆积音频。

## 部署边界

- 浏览器使用 30 秒一次性票据，绑定身份、会话或新草稿以及 Origin。票据在 WebSocket 首帧传入，不进入 URL 日志；连接复验会话归属。
- `IDENTITY_MODE=hmac` 必须使用 Redis 保存原子票据、并发租约与时长预算；Redis 不可用时拒绝录音。无 Redis 仅允许 loopback 单进程 demo，重启会重置当天额度，不适合对外部署。
- 推理服务默认只监听 loopback，并拒绝带 Origin 的浏览器直连。跨主机使用固定内网 IP、HTTPS 和两端一致的 `ASR_INTERNAL_TOKEN`，由服务端 Secret 注入；不能使用公网端点或任意客户端 URL。
- ASR 服务与模型子进程分别隔离，推理超时或中途取消会回收推理进程并重新加载，不让失控推理继续占用下一条录音。
- 音频和转写正文只在本次链路内存中处理，服务不写入日志或音频库；浏览器草稿合并为普通用户消息前不进入会话、RAG、长期记忆或训练回流。
- 生产反向代理需支持 WebSocket Upgrade、保持原始 Origin；例如 Nginx 的 `proxy_http_version 1.1`、`Upgrade $http_upgrade`、`Connection "upgrade"`，连接读超时至少 150 秒，并限制最大帧与连接数量。多实例 BFF 共享 Redis，单个 worker 仍只处理一路；增加吞吐需增加 worker 池，不能仅提高 BFF 配额。

## 回滚与验收范围

设置 `ASR_ENABLED=false` 并重启后端，再停止识别服务，即可停用语音。文字输入、图片、Skill、对话和原有数据库无需迁移或删除。清理模型缓存和独立虚拟环境是可选操作。

本次完成公开样本在线识别与协议、草稿保护回归。普通话口音、品牌型号、数字单位、噪声、长音频及真实设备 p95 尚未完成系统验收；不能用一条样本推断生产识别率。模型大小和运行内存也不同：本机模型进程 RSS 约 2.5 GiB，实际容量以部署机器测量为准。
