"""EmbeddingGemma 2 独立验证服务；只检索示意素材，不接入商品业务或用户历史。

依赖安装在 .research/multimodal/.venv，模型放 .research/multimodal/model。
先运行 --output <新证据目录>，再加 --serve 可保留本地查询服务。
"""
from __future__ import annotations

import argparse
import hashlib
import io
import json
import platform
import resource
import threading
import time
import uuid
import warnings
from pathlib import Path

import numpy as np
import torch
from PIL import Image, ImageOps, UnidentifiedImageError
from fastapi import Request
from qdrant_client import QdrantClient, models
from sentence_transformers import SentenceTransformer

ROOT = Path(__file__).resolve().parents[1]
MODEL_ID = "google/embeddinggemma-2"
REVISION = "914f7f89142e33e77833254d9c9b90c3cef7303b"
COLLECTION = "globex_illustration_probe_only"
MAX_BYTES = 8 * 1024 * 1024
Image.MAX_IMAGE_PIXELS = 16_000_000


def checked_image(raw: bytes) -> Image.Image:
    """按实际图片内容解码；只在内存中处理，不信任文件名和 MIME。"""
    if not raw or len(raw) > MAX_BYTES:
        raise ValueError("请上传不超过 8 MB 的图片")
    with warnings.catch_warnings():
        warnings.simplefilter("error", Image.DecompressionBombWarning)
        with Image.open(io.BytesIO(raw)) as source:
            if source.format not in {"PNG", "JPEG", "WEBP"} or getattr(source, "n_frames", 1) != 1:
                raise ValueError("仅支持静态 PNG、JPEG、WebP")
            if source.width * source.height > Image.MAX_IMAGE_PIXELS:
                raise ValueError("图片最多 1600 万像素")
            source.load()
            image = ImageOps.exif_transpose(source).convert("RGB")
    image.thumbnail((1600, 1600))
    image.info.clear()
    return image


def illustration_samples() -> list[tuple[str, Image.Image]]:
    manifest = json.loads((ROOT / "app/presentation/assets/product-media-v1.json").read_text())
    samples = []
    for key, asset in manifest["assets"].items():
        path = ROOT / "frontend/public" / asset["url"].lstrip("/")
        with Image.open(path) as source:
            image = source.convert("RGB")
        if "cell" in asset:
            # 与网页显示的图集单元一致；只在内存拆分，完整图集不能当单个商品。
            cols, rows, cell = asset["columns"], asset["rows"], asset["cell"]
            col, row = cell % cols, cell // cols
            image = image.crop((col * image.width // cols, row * image.height // rows,
                                (col + 1) * image.width // cols, (row + 1) * image.height // rows))
        samples.append((key, image))
    return samples


class Probe:
    def __init__(self, model_dir: Path, device: str):
        self.device = device
        self.lock = threading.Lock()
        started = time.perf_counter()
        self.model = SentenceTransformer(
            str(model_dir), device=device, local_files_only=True, trust_remote_code=False,
            config_kwargs={"audio_config": None}, model_kwargs={"dtype": torch.float32},
        )
        self.model.eval()
        self.load_seconds = time.perf_counter() - started
        self.qdrant = QdrantClient(":memory:")
        self.qdrant.create_collection(COLLECTION, vectors_config=models.VectorParams(size=768, distance=models.Distance.COSINE))
        self.count = 0

    def embed(self, value: dict | str, *, text_query=False) -> tuple[np.ndarray, float]:
        with self.lock, torch.inference_mode():
            started = time.perf_counter()
            vector = self.model.encode(value, show_progress_bar=False, normalize_embeddings=True,
                                       prompt_name="SearchQuery" if text_query else None,
                                       processing_kwargs={"image": {"max_soft_tokens": 280}})
            vector = np.asarray(vector, dtype=np.float32)
            if vector.shape != (768,) or not np.isfinite(vector).all() or not np.isclose(np.linalg.norm(vector), 1, atol=1e-4):
                raise ValueError("模型返回的向量维度、有限值或归一化校验失败")
            return vector, time.perf_counter() - started

    def search(self, vector: np.ndarray, top_k=5) -> tuple[list[dict], float]:
        started = time.perf_counter()
        hits = self.qdrant.query_points(COLLECTION, query=vector.tolist(), limit=top_k).points
        return [{"asset_id": hit.payload["asset_id"], "cosine_similarity": round(hit.score, 6),
                 "image_kind": "illustration", "is_product_match": False} for hit in hits], time.perf_counter() - started

    def run(self, output: Path):
        output.mkdir(parents=True, exist_ok=True)
        samples = illustration_samples()
        timings = []
        for name, image in samples:
            vector, elapsed = self.embed({"image": image})
            timings.append(elapsed)
            self.qdrant.upsert(COLLECTION, [models.PointStruct(
                id=str(uuid.uuid5(uuid.NAMESPACE_URL, "globex/poc/" + name)), vector=vector.tolist(),
                payload={"asset_id": name, "image_kind": "illustration"},
            )])
            self.count += 1
            print(json.dumps({"indexed": name, "seconds": round(elapsed, 3)}), flush=True)
        cases = []
        for name, image in samples:
            # 轻微裁剪后检索，仅检验素材检索稳定性，不能冒充真实同款留出集。
            w, h = image.size
            query = image.crop((int(w * .08), int(h * .08), int(w * .92), int(h * .92)))
            vector, elapsed = self.embed({"image": query})
            hits, query_seconds = self.search(vector)
            cases.append({"asset_id": name, "transformation": "center_crop_84_percent",
                          "embedding_seconds": elapsed, "qdrant_seconds": query_seconds, "hits": hits,
                          "same_asset_top1": hits[0]["asset_id"] == name})
        text_cases = []
        for query, expected in [("双肩背包", "backpack"), ("头戴式耳机", "headphones"), ("玻璃饭盒", "glass-container")]:
            vector, elapsed = self.embed(query, text_query=True)
            hits, query_seconds = self.search(vector)
            text_cases.append({"query": query, "expected_asset": expected, "hits": hits,
                               "embedding_seconds": elapsed, "qdrant_seconds": query_seconds})
        result = {"purpose": "示意素材的本机可行性验证，不是商品效果验收", "model": MODEL_ID,
                  "revision": REVISION, "device": self.device, "dtype": "float32", "audio_enabled": False,
                  "parameters": sum(p.numel() for p in self.model.parameters()), "dimension": 768,
                  "vision_soft_tokens": 280, "platform": platform.platform(), "load_seconds": self.load_seconds,
                  "max_rss_bytes": resource.getrusage(resource.RUSAGE_SELF).ru_maxrss * (1 if platform.system() == "Darwin" else 1024),
                  "asset_count": len(samples), "first_image_seconds": timings[0],
                  "warm_image_p50_seconds": float(np.percentile(timings[1:], 50)),
                  "warm_image_p95_seconds": float(np.percentile(timings[1:], 95)),
                  "same_asset_crop_top1": sum(x["same_asset_top1"] for x in cases),
                  "cases": cases, "text_cases": text_cases}
        (output / "results.json").write_text(json.dumps(result, ensure_ascii=False, indent=2))
        print(json.dumps({k: v for k, v in result.items() if k not in {"cases", "text_cases"}}, ensure_ascii=False), flush=True)
        return result


def serve(probe: Probe, port: int):
    from fastapi import FastAPI, HTTPException
    from starlette.responses import JSONResponse
    import uvicorn

    # 无文件路径或 URL 输入，无商品/买家数据；仅本机实验，不是生产上传接口。
    app = FastAPI(title="Globex 图片检索独立验证", description="仅检索 35 份示意素材，不返回商品或 SKU。")

    @app.middleware("http")
    async def local_only(request: Request, call_next):
        allowed = {f"127.0.0.1:{port}", f"localhost:{port}"}
        if request.headers.get("host") not in allowed or request.headers.get("origin") not in {None, *["http://" + h for h in allowed]}:
            return JSONResponse({"detail": "仅允许本机同源请求"}, status_code=403)
        return await call_next(request)

    @app.get("/health")
    def health():
        return {"ready": True, "model": MODEL_ID, "revision": REVISION, "device": probe.device,
                "dimension": 768, "assets": probe.count, "scope": "illustration_poc_only"}

    @app.post("/v1/images/{operation}")
    async def image_request(operation: str, request: Request):
        """请求体是原始图片字节；避免传 URL 触发服务器代取。"""
        if operation not in {"embeddings", "search"}:
            raise HTTPException(404, "不存在的操作")
        raw = bytearray()
        async for chunk in request.stream():
            if len(raw) + len(chunk) > MAX_BYTES:
                raise HTTPException(413, "图片超过 8 MB")
            raw.extend(chunk)
        try:
            image = checked_image(bytes(raw))
        except (ValueError, UnidentifiedImageError, OSError, Image.DecompressionBombError, Image.DecompressionBombWarning) as exc:
            raise HTTPException(422, "图片无效或超出大小限制") from exc
        from starlette.concurrency import run_in_threadpool
        vector, elapsed = await run_in_threadpool(probe.embed, {"image": image})
        result = {"model": MODEL_ID, "dimension": 768, "embedding_seconds": elapsed,
                  "input_sha256": hashlib.sha256(raw).hexdigest(), "scope": "illustration_poc_only"}
        if operation == "embeddings":
            result["embedding"] = vector.tolist()
        else:
            result["hits"], result["qdrant_seconds"] = probe.search(vector)
        return result

    uvicorn.run(app, host="127.0.0.1", port=port, access_log=False)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model-dir", type=Path, default=ROOT / ".research/multimodal/model")
    parser.add_argument("--device", choices=["cpu", "mps"], default="cpu")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--serve", action="store_true")
    parser.add_argument("--port", type=int, default=8031)
    args = parser.parse_args()
    if (args.output / "results.json").exists():
        parser.error("使用新的证据目录，避免覆盖旧结果")
    torch.set_num_threads(4)
    if args.device == "mps" and not torch.backends.mps.is_available():
        parser.error("当前环境不可用 MPS")
    probe = Probe(args.model_dir, args.device)
    probe.run(args.output)
    if args.serve:
        serve(probe, args.port)


if __name__ == "__main__":
    main()
