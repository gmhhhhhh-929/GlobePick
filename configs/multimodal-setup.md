# 以图搜索启动与素材导入

从工程根目录运行。该功能默认关闭，不替换文字向量模型。已验证平台为 macOS Apple Silicon + Docker Desktop；生产运行需要签名买家身份与 runsc/kata 隔离环境。

## 1. 独立模型环境

```bash
uv venv .research/multimodal/.venv --python 3.11
uv pip install --python .research/multimodal/.venv/bin/python -r configs/requirements-multimodal.lock
.research/multimodal/.venv/bin/python - <<'PY'
import json
from huggingface_hub import snapshot_download
manifest = json.load(open("configs/embeddinggemma2-files.json"))
snapshot_download(manifest["repo"], revision=manifest["revision"],
                  allow_patterns=[item["file"] for item in manifest["files"]],
                  local_dir=".research/multimodal/model")
PY
```

遵守官方模型许可。模型启动会验证每个文件 SHA256、固定 revision 和预处理版本；不会执行远程模型代码。当前为 768 维、float32、图像预算 280、归一化向量；修改这些参数须更换 embedding key 并重建索引，不能混用旧向量。

创建私有服务密钥（已存在则保留）：

```bash
.venv/bin/python - <<'PY'
from pathlib import Path
import os, secrets
target = Path("data/multimodal-token")
target.parent.mkdir(parents=True, exist_ok=True)
if not target.exists():
    fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w") as handle:
        handle.write(secrets.token_urlsafe(32))
PY
.research/multimodal/.venv/bin/python -m scripts.multimodal_server --token-file data/multimodal-token --device mps
```

Linux 可使用 `--device cuda`，无加速设备可用 `--device cpu`；这些平台尚未做性能验收。服务监听本机 8032，业务后端用文件中的密钥调用；不向前端发放密钥或开放公网推理入口。

## 2. 解码隔离与业务配置

本机试用：

```bash
.venv/bin/python -m scripts.setup_image_decoder --data-dir data --local-demo
```

生产应使用 `--runtime runsc` 或 `--runtime kata-runtime`，不传 `--local-demo`。安装、验证对应运行时后才接收不可信公网上传。每张图在无网络、无宿主目录挂载、只读根文件系统、受限内存和 CPU 的一次性容器中解码；异常时直接失败，不回退宿主解码。脚本固定镜像 ID，后续更新 Pillow 需重新构建并验证。

后端启动环境设置：

```dotenv
MULTIMODAL_SEARCH_ENABLED=true
MULTIMODAL_DEMO=false
MULTIMODAL_BASE_URL=http://127.0.0.1:8032
MULTIMODAL_MIN_SCORE=0.75
```

密钥默认位于 `DATA_DIR/multimodal-token`，可用 `MULTIMODAL_TOKEN_FILE` 指定。沿用 README 的后端和前端启动方式。公开服务须配置 `IDENTITY_MODE=hmac`；演示身份只允许本机图片访问。`0.75` 是联调参数，未经真实商品留出集校准，不能据此宣称同款准确率。

新数据目录会初始化当前 Prompt/工具版本。升级既有目录时，新增工具会触发 Prompt 合同检查：先用 `scripts.prompt_release import` 导入，再按工程发布流程评测并发布；不要删除注册表绕过检查。仅隔离本机验证可用 `PROMPT_PIN_VERSION` 固定新导入的版本并新建会话，保留旧数据及原分配。本文功能开关不代表已经通过生产发布门禁。

## 3. 导入图库

复制 `configs/product-images.example.json` 到素材目录，填写照片来源、授权、商品/SKU 绑定；审核完成才将 `approved` 设为 true。文件路径必须位于清单目录内；不接受用户提交的远程 URL。每张图最多 8 MB，JPG/PNG/WebP 静态格式、最多 1600 万像素。

```bash
.venv/bin/python -m scripts.import_product_images --data-dir data --manifest /绝对路径/素材目录/manifest.json
```

媒体表与编码任务在同一事务中写入。后端 worker 异步编码、幂等更新；失败最多尝试 5 次，状态见 `GET /commerce/image-search/status?buyer_id=买家标识`。修复故障后可运行 `.venv/bin/python -m scripts.import_product_images --data-dir data --retry-failed`，示意模式另加 `--demo`；索引为空时启动会重建。当前图片 Qdrant 为本地单进程模式，同一目录只启动一个 API 实例。

撤回图片：

```bash
.venv/bin/python -m scripts.import_product_images --data-dir data --remove wanderlite-front
```

撤回后目录验证立即拒绝返回该媒体，worker 随后删除向量。价格、库存、配送取当前商品仓库，图片索引不作为交易事实；绑定 SKU 的实图按该规格过滤与报价，SPU 图不宣称命中具体规格。

只验证交互流程时，可在独立 DATA_DIR 中设置 `MULTIMODAL_DEMO=true`，生成并导入工程自有示意素材：

```bash
.research/multimodal/.venv/bin/python -m scripts.prepare_image_demo
.venv/bin/python -m scripts.import_product_images --data-dir data --manifest .research/multimodal/demo-catalog/manifest.json --demo
```

准备素材脚本需要 Pillow（可直接用已安装 Pillow 的模型虚拟环境运行）。示意与实图使用独立集合；当前示意清单有 34 个绑定商品的素材，不是 34 张真实商品照片。

## 4. 存储与回滚

- 用户图片仅保存规范化 JPEG，不保存原文件名、原始上传文件或 EXIF；单买家最多 250 张、25 MiB，未发送草稿 24 小时过期。已发送图片可在消息缩略图上删除。
- `DATA_DIR/media.db` 保存私有附件、已审核目录媒体及索引任务，文件权限 0600；`image-qdrant/` 保存独立图片索引。备份须保护相同的买家权限。
- 多图视为同一目标商品的不同参考角度，各自编码后合并取最高相似度；不会将不兼容的向量平均。文字预算/配送是硬条件，未实现自然语言细粒度视觉重排。
- 回滚设置 `MULTIMODAL_SEARCH_ENABLED=false` 并重启后端，上传入口和图片工具关闭；文字检索保留。不要删除原订单、会话或文字向量数据。再次启用须保持模型身份与索引一致。
- 当前没有完成真实商品 600 条效果集、并发吞吐及生产强隔离环境验收。
