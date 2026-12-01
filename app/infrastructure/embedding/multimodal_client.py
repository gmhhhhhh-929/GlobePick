"""独立图片编码服务合同。权重与预处理一起固定，绝不混用文字向量。"""
import asyncio
import hashlib
import json
import math
from pathlib import Path

import httpx

MODEL = "google/embeddinggemma-2"
REVISION = "914f7f89142e33e77833254d9c9b90c3cef7303b"
IDENTITY = {"model":MODEL,"revision":REVISION,"dimension":768,"visual_budget":280,
            "processor":"transformers-5.19.0","pooling":"model-default","normalize":True,
            "prompt_policy":"image-none","preprocess":"globex-jpeg-960-v1"}
EMBEDDING_KEY = hashlib.sha256(json.dumps(IDENTITY,sort_keys=True).encode()).hexdigest()


def validate_vector(vector):
    if not isinstance(vector,list) or len(vector)!=768 or any(type(v) not in (int,float) or not math.isfinite(v) for v in vector):
        raise ValueError("图片模型返回非法向量")
    if not math.isclose(sum(v*v for v in vector),1,abs_tol=.001):
        raise ValueError("图片向量未归一化")
    return vector


class MultimodalClient:
    key = EMBEDDING_KEY

    def __init__(self, url: str, token_file: Path):
        self.url = url.rstrip("/")
        self.token_file = token_file
        self._semaphore = asyncio.Semaphore(1)

    async def embed(self, data):
        if not data.startswith(b"\xff\xd8") or len(data)>80*1024:
            raise ValueError("图片模型只接受平台规范化图片")
        token = self.token_file.read_text().strip()
        if len(token)<32:
            raise ValueError("图片模型服务密钥未配置")
        async with self._semaphore, httpx.AsyncClient(timeout=30,trust_env=False,follow_redirects=False) as client:
            response = await client.post(self.url+"/v1/images/embeddings",content=data,
                headers={"Authorization":"Bearer "+token,"Content-Type":"image/jpeg"})
            response.raise_for_status()
            result=response.json()
            if result.get("embedding_key")!=self.key:
                raise ValueError("图片模型版本与索引不一致")
            return validate_vector(result.get("embedding"))
