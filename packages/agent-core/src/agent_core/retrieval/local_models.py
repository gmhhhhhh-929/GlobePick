"""独立真实检索模型服务；沿用 Globex 已验证的 ONNX 权重与编码版本。"""
import asyncio
import hashlib
import json
from pathlib import Path
from .runtime import runtime_metadata

_IMPLEMENTATION_RUNTIME = runtime_metadata(__file__)

EMBEDDING_MODEL = 'sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2'
RERANKER_MODEL = 'Xenova/bge-reranker-base-int8'
ENCODING_VERSION = 'mean-pooling-onnx-q-content-chunks-128-v1'


def model_files(cache_dir: Path) -> dict[str, str]:
    files = {str(p.relative_to(cache_dir)): hashlib.sha256(p.read_bytes()).hexdigest()
             for p in sorted(cache_dir.rglob('*')) if p.is_file() and p.suffix in ('.onnx', '.json')}
    if not any(name.endswith('.onnx') for name in files):
        raise ValueError('未找到本地模型文件，先准备模型缓存')
    return files


def model_version(cache_dir: Path) -> str:
    digest = hashlib.sha256(json.dumps(model_files(cache_dir), sort_keys=True).encode()).hexdigest()
    return f'{ENCODING_VERSION}:{digest}'


class LocalMultilingualEmbedding:
    def __init__(self, cache_dir: Path):
        from fastembed import TextEmbedding
        self.model = TextEmbedding(EMBEDDING_MODEL, cache_dir=str(cache_dir), threads=4)
        self.model.model.tokenizer.no_truncation()
        self.input_texts, self.encoded_chunks, self.input_tokens = 0, 0, 0

    async def embed(self, text: str):
        return (await self.embed_batch([text]))[0]

    async def embed_batch(self, texts):
        if not texts:
            return []
        def encode():
            import numpy as np
            tokenizer = self.model.model.tokenizer
            def split(text):
                if len(tokenizer.encode(text).ids) <= 128:
                    return [text]
                middle = len(text) // 2
                if middle == 0:
                    raise ValueError('单个字符超过模型分块限制')
                return split(text[:middle]) + split(text[middle:])
            groups = [split(text) for text in texts]
            flat = [part for group in groups for part in group]
            weights = [len(tokenizer.encode(part).ids) for part in flat]
            vectors = list(self.model.embed(flat, batch_size=16))
            result, offset = [], 0
            for group in groups:
                size = len(group)
                value = np.average(vectors[offset:offset + size], axis=0, weights=weights[offset:offset + size])
                norm = float(np.linalg.norm(value))
                if not np.isfinite(value).all() or norm == 0:
                    raise ValueError('本地模型返回无效向量')
                result.append((value / norm).tolist())
                offset += size
            self.input_texts += len(texts)
            self.encoded_chunks += len(flat)
            self.input_tokens += sum(weights)
            return result
        return await asyncio.to_thread(encode)


def create_app(embedding_cache: Path, reranker_cache: Path):
    # 重依赖仅在显式启动本地模型服务时加载，产品 HTTP 客户端无需安装模型运行时。
    from contextlib import asynccontextmanager
    from fastapi import FastAPI, HTTPException
    from pydantic import BaseModel, Field, ConfigDict
    from .protocols import validate_embedding_vectors, validate_scores

    class EmbeddingRequest(BaseModel):
        model_config = ConfigDict(extra='forbid')
        model: str
        input: list[str] = Field(min_length=1, max_length=32)
        encoding_format: str = 'float'
        dimensions: int | None = None

    class RerankRequest(BaseModel):
        model_config = ConfigDict(extra='forbid')
        model: str
        query: str = Field(min_length=1, max_length=1024)
        documents: list[str] = Field(min_length=1, max_length=128)
        top_n: int | None = Field(default=None, ge=1, le=128)

    @asynccontextmanager
    async def lifespan(app):
        def load():
            from fastembed.rerank.cross_encoder import TextCrossEncoder
            from fastembed.common.model_description import ModelSource
            if RERANKER_MODEL not in {m['model'] for m in TextCrossEncoder.list_supported_models()}:
                TextCrossEncoder.add_custom_model(model=RERANKER_MODEL,
                    sources=ModelSource(hf='Xenova/bge-reranker-base'), model_file='onnx/model_int8.onnx',
                    license='mit', description='BGE 中文/英文专用 cross-encoder，ONNX int8')
            embedding = LocalMultilingualEmbedding(embedding_cache)
            reranker = TextCrossEncoder(RERANKER_MODEL, cache_dir=str(reranker_cache), threads=4)
            reranker.model.tokenizer.no_truncation()
            return embedding, reranker
        app.state.embedding, app.state.reranker = await asyncio.to_thread(load)
        app.state.lock = asyncio.Lock()
        app.state.embedding_version = model_version(embedding_cache)
        yield

    app = FastAPI(title='Agent Core 真实检索模型', lifespan=lifespan)

    @app.get('/health')
    async def health():
        return {'status': 'ok', 'runtime': dict(_IMPLEMENTATION_RUNTIME), 'embedding': EMBEDDING_MODEL, 'dimension': 384,
                'embeddingVersion': app.state.embedding_version, 'reranker': RERANKER_MODEL,
                'rerankerVersion': 'cross-encoder-int8-full-chunks-512-max-v1', 'chat_model': False}

    @app.post('/v1/embeddings')
    async def embeddings(req: EmbeddingRequest):
        if req.model != EMBEDDING_MODEL or req.dimensions not in (None, 384) or req.encoding_format != 'float':
            raise HTTPException(400, '模型、维度或编码格式不匹配')
        if sum(len(t) for t in req.input) > 32768:
            raise HTTPException(413, '单批向量文本超过32768字符，请分页')
        async with app.state.lock:
            model = app.state.embedding
            before = model.input_tokens
            vectors = await model.embed_batch(req.input)
            body = {'model': EMBEDDING_MODEL, 'data': [{'index': i, 'embedding': v} for i, v in enumerate(vectors)],
                    'usage': {'prompt_tokens': model.input_tokens - before, 'total_tokens': model.input_tokens - before},
                    'model_version': app.state.embedding_version}
            validate_embedding_vectors(body, len(req.input), 384)
            return body

    @app.post('/v1/rerank')
    async def rerank(req: RerankRequest):
        if req.model != RERANKER_MODEL:
            raise HTTPException(400, '未配置该专用重排模型')
        if sum(len(t) for t in req.documents) > 65536:
            raise HTTPException(413, '单批精排文档超过65536字符，请分页')
        async with app.state.lock:
            model, tokenizer = app.state.reranker, app.state.reranker.model.tokenizer
            if len(tokenizer.encode(req.query).ids) > 480:
                raise HTTPException(413, '查询超过精排窗口，请缩短查询')
            def split(text):
                if len(tokenizer.encode(req.query, pair=text).ids) <= 512:
                    return [text]
                middle = len(text) // 2
                if not middle:
                    raise HTTPException(413, '查询文档对无法安全分块')
                return split(text[:middle]) + split(text[middle:])
            groups = [split(doc) for doc in req.documents]
            flat = [part for group in groups for part in group]
            tokens = sum(len(tokenizer.encode(req.query, pair=t).ids) for t in flat)
            scores = await asyncio.to_thread(lambda: list(model.rerank(req.query, flat, batch_size=8)))
            validate_scores([{'index': i, 'score': float(s)} for i, s in enumerate(scores)], len(flat))
            restored, offset = [], 0
            for group in groups:
                restored.append(max(float(s) for s in scores[offset:offset + len(group)]))
                offset += len(group)
            results = sorted([{'index': i, 'relevance_score': s} for i, s in enumerate(restored)],
                             key=lambda row: -row['relevance_score'])
            return {'model': RERANKER_MODEL, 'results': results[:req.top_n or len(results)],
                    'usage': {'input_tokens': tokens}, 'chunk_counts': [len(g) for g in groups]}

    return app


def main():
    import argparse
    import uvicorn
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--embedding-cache', type=Path, default=Path('.cache/multilingual-models'))
    parser.add_argument('--reranker-cache', type=Path, default=Path('.cache/retrieval-models'))
    parser.add_argument('--port', type=int, default=18081)
    args = parser.parse_args()
    uvicorn.run(create_app(args.embedding_cache, args.reranker_cache), host='127.0.0.1', port=args.port)


if __name__ == '__main__':
    main()
