"""私有聊天附件与审核后的商品媒体。SQLite 原子保存规范化图，不保存原始上传。"""
from __future__ import annotations

from contextlib import asynccontextmanager
import hashlib
import json
from pathlib import Path
import re
import time
import uuid

import aiosqlite


class MediaError(ValueError):
    def __init__(self, message, status=422):
        super().__init__(message)
        self.status = status


def attachment_ids(value):
    if not isinstance(value, list) or len(value) > 3 or any(
        not isinstance(v, str) or not re.fullmatch(r"img_[0-9a-f]{32}", v) for v in value
    ) or len(set(value)) != len(value):
        raise MediaError("每轮最多 3 张图片，只接受上传后的附件编号")
    return tuple(value)


class MediaStore:
    def __init__(self, path: Path):
        self.path = path

    @asynccontextmanager
    async def db(self):
        async with aiosqlite.connect(self.path, timeout=15) as db:
            db.row_factory = aiosqlite.Row
            await db.execute("PRAGMA secure_delete=ON")
            await db.execute("PRAGMA foreign_keys=ON")
            yield db

    async def initialize(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        async with self.db() as db:
            await db.executescript("""
                CREATE TABLE IF NOT EXISTS media_assets (
                    id TEXT PRIMARY KEY, buyer TEXT NOT NULL, session TEXT NOT NULL,
                    data BLOB NOT NULL, sha256 TEXT NOT NULL, width INTEGER NOT NULL, height INTEGER NOT NULL,
                    created REAL NOT NULL, expires REAL, deleted INTEGER NOT NULL DEFAULT 0,
                    run_id TEXT, message_id TEXT, sent INTEGER NOT NULL DEFAULT 0);
                CREATE INDEX IF NOT EXISTS media_owner ON media_assets(buyer,session,created);
                CREATE TABLE IF NOT EXISTS product_image_media (
                    id TEXT PRIMARY KEY, product_id TEXT NOT NULL, sku_id TEXT, canonical_id TEXT NOT NULL,
                    kind TEXT NOT NULL, source TEXT NOT NULL, license TEXT NOT NULL, approved INTEGER NOT NULL,
                    sha256 TEXT NOT NULL, data BLOB NOT NULL, version INTEGER NOT NULL,
                    active INTEGER NOT NULL DEFAULT 1);
                CREATE TABLE IF NOT EXISTS media_embedding_jobs (
                    media_id TEXT NOT NULL, embedding_key TEXT NOT NULL, version INTEGER NOT NULL,
                    status TEXT NOT NULL DEFAULT 'pending', attempts INTEGER NOT NULL DEFAULT 0,
                    lease_until REAL NOT NULL DEFAULT 0, error TEXT,
                    PRIMARY KEY(media_id,embedding_key));
            """)
            columns = await (await db.execute("PRAGMA table_info(media_assets)")).fetchall()
            if "sent" not in {row[1] for row in columns}:
                await db.execute("ALTER TABLE media_assets ADD COLUMN sent INTEGER NOT NULL DEFAULT 0")
                await db.execute("UPDATE media_assets SET sent=1 WHERE expires IS NULL AND run_id IS NOT NULL")
            await db.commit()
        self.path.chmod(0o600)

    async def add(self, buyer, session, data, width, height):
        await self.cleanup()
        resource = "img_" + uuid.uuid4().hex
        async with self.db() as db:
            await db.execute("BEGIN IMMEDIATE")
            row = await (await db.execute("SELECT COUNT(*),COALESCE(SUM(length(data)),0) FROM media_assets WHERE buyer=? AND deleted=0", (buyer,))).fetchone()
            if row[0] >= 250 or row[1] + len(data) > 25 * 1024 * 1024:
                raise MediaError("图片存储已满，请删除不再需要的对话图片", 429)
            await db.execute("INSERT INTO media_assets(id,buyer,session,data,sha256,width,height,created,expires) VALUES(?,?,?,?,?,?,?,?,?)",
                (resource, buyer, session, data, hashlib.sha256(data).hexdigest(), width, height, time.time(), time.time()+86400))
            await db.commit()
        return {"id": resource, "width": width, "height": height}

    async def get(self, resource, buyer, session=None):
        async with self.db() as db:
            row = await (await db.execute("SELECT * FROM media_assets WHERE id=? AND buyer=?", (resource, buyer))).fetchone()
        # 对不存在和越权返回相同信息，不能探测别人是否上传了某张图。
        if not row or (session is not None and row["session"] != session):
            raise MediaError("图片不存在或不可访问", 404)
        if row["deleted"] or (row["expires"] is not None and row["expires"] < time.time()):
            raise MediaError("图片已删除或过期，请重新上传", 410)
        return dict(row)

    async def bind(self, ids, buyer, session, run_id, message_id):
        attachment_ids(list(ids))
        async with self.db() as db:
            await db.execute("BEGIN IMMEDIATE")
            for resource in ids:
                row = await (await db.execute("SELECT * FROM media_assets WHERE id=? AND buyer=? AND session=? AND deleted=0", (resource,buyer,session))).fetchone()
                if not row or (row["expires"] is not None and row["expires"] < time.time()):
                    raise MediaError("图片不存在或不可访问", 404)
                if row["run_id"] and (row["run_id"] != run_id or row["message_id"] != message_id):
                    raise MediaError("图片已绑定其他消息，请重新上传", 409)
                # 暂保留 24 小时 TTL，直到实际开始执行；被拒绝的请求不会永久占用空间。
                await db.execute("UPDATE media_assets SET run_id=?,message_id=? WHERE id=?", (run_id,message_id,resource))
            await db.commit()

    async def retain(self, ids, buyer, session):
        async with self.db() as db:
            for resource in ids:
                await self.get(resource, buyer, session)
                await db.execute("UPDATE media_assets SET expires=NULL,sent=1 WHERE id=? AND run_id IS NOT NULL", (resource,))
            await db.commit()

    async def latest(self, buyer, session):
        async with self.db() as db:
            row = await (await db.execute("SELECT run_id FROM media_assets WHERE buyer=? AND session=? AND sent=1 ORDER BY created DESC LIMIT 1", (buyer,session))).fetchone()
            if not row:
                return ()
            rows = await (await db.execute("SELECT id FROM media_assets WHERE buyer=? AND session=? AND run_id=? AND deleted=0 ORDER BY created", (buyer,session,row[0]))).fetchall()
            return tuple(r[0] for r in rows)

    async def delete(self, resource, buyer):
        async with self.db() as db:
            row = await (await db.execute("SELECT buyer FROM media_assets WHERE id=?",(resource,))).fetchone()
            if not row or row[0] != buyer:
                raise MediaError("图片不存在或不可访问",404)
            await db.execute("UPDATE media_assets SET data=x'',sha256='',deleted=1,expires=NULL WHERE id=?",(resource,))
            await db.commit()

    async def cleanup(self):
        async with self.db() as db:
            await db.execute("UPDATE media_assets SET data=x'',sha256='',deleted=1,expires=NULL WHERE expires<? AND deleted=0",(time.time(),))
            await db.commit()

    async def catalog_put(self, record, data, embedding_key):
        """仅供管理员离线导入；浏览器没有写入商品图库的接口。"""
        resource = record["id"]
        if not re.fullmatch(r"[a-zA-Z0-9_-]{1,80}", resource):
            raise MediaError("商品媒体编号无效")
        if record["kind"] not in {"product_photo", "illustration"} or not record.get("source") or not record.get("license") or record.get("approved") is not True:
            raise MediaError("商品图片需要明确类型、来源、授权和审核")
        digest = hashlib.sha256(data).hexdigest()
        identity = json.dumps({k:record.get(k) for k in ("product_id","sku_id","canonical_id","kind","source","license")},sort_keys=True)
        async with self.db() as db:
            await db.execute("BEGIN IMMEDIATE")
            old = await (await db.execute("SELECT * FROM product_image_media WHERE id=?", (resource,))).fetchone()
            unchanged = old and old["active"] and old["sha256"] == digest and identity == json.dumps({k:old[k] for k in ("product_id","sku_id","canonical_id","kind","source","license")},sort_keys=True)
            version = old["version"] if unchanged else (old["version"]+1 if old else 1)
            await db.execute("INSERT OR REPLACE INTO product_image_media VALUES(?,?,?,?,?,?,?,?,?,?,?,1)",
                (resource,record["product_id"],record.get("sku_id"),record["canonical_id"],record["kind"],record["source"],record["license"],1,digest,data,version))
            await db.execute("INSERT INTO media_embedding_jobs(media_id,embedding_key,version) VALUES(?,?,?) ON CONFLICT(media_id,embedding_key) DO UPDATE SET version=excluded.version,status='pending',attempts=0,lease_until=0 WHERE version!=excluded.version",(resource,embedding_key,version))
            await db.commit()

    async def catalog_remove(self, resource):
        async with self.db() as db:
            await db.execute("UPDATE product_image_media SET active=0,data=x'',version=version+1 WHERE id=?",(resource,))
            await db.execute("UPDATE media_embedding_jobs SET status='pending',lease_until=0,attempts=0,version=(SELECT version FROM product_image_media WHERE id=media_id) WHERE media_id=?",(resource,))
            await db.commit()

    async def catalog(self, resource):
        async with self.db() as db:
            row = await (await db.execute("SELECT * FROM product_image_media WHERE id=? AND active=1 AND approved=1",(resource,))).fetchone()
        return dict(row) if row else None

    async def claim(self, key):
        now = time.time()
        async with self.db() as db:
            await db.execute("BEGIN IMMEDIATE")
            row = await (await db.execute("SELECT * FROM media_embedding_jobs WHERE embedding_key=? AND status!='ready' AND attempts<5 AND lease_until<? ORDER BY attempts,media_id LIMIT 1",(key,now))).fetchone()
            if row:
                await db.execute("UPDATE media_embedding_jobs SET status='running',lease_until=?,attempts=attempts+1 WHERE media_id=? AND embedding_key=?",(now+120,row["media_id"],key))
            await db.commit()
        return dict(row) if row else None

    async def finish(self, job, error=None):
        async with self.db() as db:
            await db.execute("UPDATE media_embedding_jobs SET status=?,error=?,lease_until=? WHERE media_id=? AND embedding_key=? AND version=?",
                ("failed" if error else "ready",error,time.time()+30 if error else 0,job["media_id"],job["embedding_key"],job["version"]))
            await db.commit()
