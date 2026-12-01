"""常驻 EmbeddingGemma 2 服务。仅消费业务后端已隔离解码的 JPEG，独立依赖环境运行。"""
import argparse
import asyncio
from contextlib import asynccontextmanager
import hashlib
import hmac
import io
import json
from pathlib import Path
import time

from fastapi import FastAPI, HTTPException, Request
from PIL import Image
import torch
from sentence_transformers import SentenceTransformer
import transformers
import uvicorn

from app.infrastructure.embedding.multimodal_client import IDENTITY, EMBEDDING_KEY, validate_vector


def create_app(model_dir, token_file, manifest_file, device):
    state={}
    gate=asyncio.Lock()
    @asynccontextmanager
    async def lifespan(app):
        manifest=json.loads(Path(manifest_file).read_text())
        if manifest["revision"]!=IDENTITY["revision"] or manifest["repo"]!=IDENTITY["model"]:
            raise RuntimeError("模型清单身份不符")
        if transformers.__version__!="5.19.0":
            raise RuntimeError("预处理依赖版本必须固定为 transformers 5.19.0")
        for item in manifest["files"]:
            with (Path(model_dir)/item["file"]).open("rb") as source:
                digest = hashlib.file_digest(source,"sha256").hexdigest()
            if digest != item["sha256"]:
                raise RuntimeError("本地权重或预处理文件与固定 revision 不符")
        state["token"]=Path(token_file).read_text().strip()
        if len(state["token"])<32:
            raise RuntimeError("需配置至少 32 字符的服务密钥")
        state["model"]=SentenceTransformer(str(model_dir),device=device,local_files_only=True,trust_remote_code=False,
            config_kwargs={"audio_config":None},model_kwargs={"dtype":torch.float32})
        state["model"].eval()
        yield
        state.clear()
    app=FastAPI(lifespan=lifespan,docs_url=None,redoc_url=None)

    @app.get("/health")
    async def health():
        return {"ready":"model" in state,"embedding_key":EMBEDDING_KEY,**IDENTITY,"device":device}

    @app.post("/v1/images/embeddings")
    async def embed(request: Request):
        if request.headers.get("origin") or not hmac.compare_digest(request.headers.get("authorization",""),"Bearer "+state["token"]):
            raise HTTPException(401,"仅允许授权后端调用")
        if gate.locked():
            raise HTTPException(429,"图片模型正在处理请求")
        async with gate:
            raw=bytearray()
            async with asyncio.timeout(10):
                async for chunk in request.stream():
                    raw.extend(chunk)
                    if len(raw)>80*1024:
                        raise HTTPException(413,"只接受规范化图片")
            def inference():
                with Image.open(io.BytesIO(raw)) as source:
                    if source.format!="JPEG" or max(source.size)>960 or source.getexif():
                        raise ValueError("只接受平台规范化 JPEG")
                    image=source.convert("RGB")
                with torch.inference_mode():
                    vector=state["model"].encode({"image":image},normalize_embeddings=True,show_progress_bar=False,
                        processing_kwargs={"image":{"max_soft_tokens":280}}).tolist()
                return validate_vector(vector)
            started=time.monotonic()
            task=asyncio.create_task(asyncio.to_thread(inference))
            try:
                vector=await asyncio.shield(task)
            except asyncio.CancelledError:
                # 断连不能释放锁让另一个请求与尚未结束的 GPU 推理重叠。
                await task
                raise
            except (ValueError,OSError):
                raise HTTPException(422,"图片格式无效") from None
            return {"embedding":vector,"embedding_key":EMBEDDING_KEY,"elapsed_ms":round((time.monotonic()-started)*1000)}
    return app


if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("--model-dir",type=Path,default=Path(".research/multimodal/model"))
    parser.add_argument("--token-file",type=Path,required=True)
    parser.add_argument("--manifest",type=Path,default=Path("configs/embeddinggemma2-files.json"))
    parser.add_argument("--device",choices=["mps","cpu","cuda"],default="mps")
    parser.add_argument("--port",type=int,default=8032)
    args=parser.parse_args()
    uvicorn.run(create_app(args.model_dir,args.token_file,args.manifest,args.device),host="127.0.0.1",port=args.port,access_log=False)
