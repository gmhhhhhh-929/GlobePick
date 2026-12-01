"""扩展版本与授权账本；草稿、检查、评测和启用分开保存。"""
from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timezone
import json
import hashlib
from pathlib import Path
import sqlite3
import uuid
import time

from app.domain.extensions import ExtensionManifest, content_hash


class ExtensionConflict(ValueError):
    pass


class ExtensionStore:
    MAX_ACCOUNT_BYTES = 100 * 1024 * 1024
    MAX_ACCOUNT_VERSIONS = 1000
    def __init__(self, path):
        self.path = Path(path)

    @contextmanager
    def transaction(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        db = sqlite3.connect(self.path, timeout=15)
        db.row_factory = sqlite3.Row
        try:
            db.execute("BEGIN IMMEDIATE")
            db.execute("""CREATE TABLE IF NOT EXISTS extension_versions (
                buyer TEXT NOT NULL,id TEXT NOT NULL,version INTEGER NOT NULL,payload TEXT NOT NULL,
                hash TEXT NOT NULL,created_at TEXT NOT NULL,package BLOB,
                PRIMARY KEY(buyer,id,version))""")
            db.execute("""CREATE TABLE IF NOT EXISTS extension_heads (
                buyer TEXT NOT NULL,id TEXT NOT NULL,version INTEGER NOT NULL,revision INTEGER NOT NULL,
                active_version INTEGER,removed INTEGER NOT NULL DEFAULT 0,grants TEXT NOT NULL DEFAULT '[]',
                PRIMARY KEY(buyer,id))""")
            db.execute("""CREATE TABLE IF NOT EXISTS extension_checks (
                buyer TEXT NOT NULL,id TEXT NOT NULL,version INTEGER NOT NULL,hash TEXT NOT NULL,
                report TEXT NOT NULL,created_at TEXT NOT NULL,PRIMARY KEY(buyer,id,version))""")
            db.execute("""CREATE TABLE IF NOT EXISTS extension_audit (
                buyer TEXT NOT NULL,id TEXT NOT NULL,revision INTEGER NOT NULL,action TEXT NOT NULL,
                created_at TEXT NOT NULL)""")
            db.execute("""CREATE TABLE IF NOT EXISTS extension_evaluations (
                job_id TEXT PRIMARY KEY,buyer TEXT NOT NULL,id TEXT NOT NULL,revision INTEGER NOT NULL,
                hash TEXT NOT NULL,status TEXT NOT NULL,lease_until REAL NOT NULL,result TEXT NOT NULL DEFAULT '{}')""")
            db.execute("""CREATE TABLE IF NOT EXISTS extension_script_runs (
                id TEXT PRIMARY KEY,buyer TEXT NOT NULL,extension TEXT NOT NULL,revision INTEGER NOT NULL,
                status TEXT NOT NULL,expires REAL NOT NULL,result TEXT NOT NULL DEFAULT '{}')""")
            db.execute("""CREATE TABLE IF NOT EXISTS extension_component_switches (
                buyer TEXT NOT NULL,parent TEXT NOT NULL,version INTEGER NOT NULL,component TEXT NOT NULL,
                enabled INTEGER NOT NULL,PRIMARY KEY(buyer,parent,version,component))""")
            yield db
            db.commit()
        except BaseException:
            db.rollback()
            raise
        finally:
            db.close()

    @staticmethod
    def now():
        return datetime.now(timezone.utc).isoformat()

    @staticmethod
    def _get(db, buyer, identity):
        row = db.execute("""SELECT h.*,v.payload,v.hash,v.created_at,v.package,c.report FROM extension_heads h
            JOIN extension_versions v USING(buyer,id,version)
            LEFT JOIN extension_checks c USING(buyer,id,version)
            WHERE h.buyer=? AND h.id=? AND h.removed=0""", (buyer, identity)).fetchone()
        if row is None:
            raise LookupError("扩展不存在或不属于当前账号")
        return row

    @staticmethod
    def _decode(row):
        doc = json.loads(row["payload"])
        if ExtensionStore.version_hash(doc, row["package"]) != row["hash"]:
            raise ValueError("扩展内容校验失败")
        return {"id": row["id"], "version": row["version"], "revision": row["revision"],
                "active_version": row["active_version"], "manifest": doc, "content_hash": row["hash"],
                "updated_at": row["created_at"], "permissions": ExtensionManifest.model_validate(doc).permissions(),
                "grants": json.loads(row["grants"]), "check": json.loads(row["report"]) if row["report"] else None,
                "source": "private"}

    @staticmethod
    def version_hash(doc, package=None):
        return content_hash({"manifest": doc, "package_sha256": hashlib.sha256(package).hexdigest() if package is not None else None})

    @staticmethod
    def _cas(row, expected_revision):
        if expected_revision != row["revision"]:
            raise ExtensionConflict("扩展已更新，请刷新后重试")

    def list(self, buyer):
        with self.transaction() as db:
            ids = db.execute("SELECT id FROM extension_heads WHERE buyer=? AND removed=0 ORDER BY rowid DESC", (buyer,)).fetchall()
            return [self._decode(self._get(db, buyer, r["id"])) for r in ids]

    def get(self, buyer, identity):
        with self.transaction() as db:
            return self._decode(self._get(db, buyer, identity))

    def save(self, buyer, manifest: ExtensionManifest, *, identity=None, expected_revision=None, package=None, retain_package=True):
        doc = manifest.model_dump(mode="json")
        with self.transaction() as db:
            if identity:
                row = self._get(db, buyer, identity)
                self._cas(row, expected_revision)
                if json.loads(row["payload"])["kind"] != doc["kind"]:
                    raise ValueError("修改不能改变扩展类型")
                # 表单只修改声明，原上传包仍是该版本的一部分，不能静默丢失脚本文件。
                if package is None and retain_package:
                    package = row["package"]
                version, revision = row["version"] + 1, row["revision"] + 1
            else:
                count = db.execute("SELECT count(*) FROM extension_heads WHERE buyer=? AND removed=0", (buyer,)).fetchone()[0]
                if count >= 100:
                    raise ValueError("每个账号最多保存 100 个扩展")
                identity, version, revision = "ext-" + uuid.uuid4().hex, 1, 1
            components = manifest.components or [manifest]
            entries = [path for c in components for path in ([c.entrypoint] if c.entrypoint else []) + [s.entrypoint for s in c.scripts]]
            if entries:
                if package is None:
                    raise ValueError("程序入口必须通过上传包提供")
                from app.infrastructure.extension_import import inspect_extension_zip
                _, files = inspect_extension_zip(package)
                if any(path not in files for path in entries):
                    raise ValueError("程序入口不在当前上传包中")
            payload = json.dumps(doc, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
            usage = db.execute("SELECT count(*),coalesce(sum(length(CAST(payload AS BLOB))+coalesce(length(package),0)),0) FROM extension_versions WHERE buyer=?", (buyer,)).fetchone()
            if usage[0] >= self.MAX_ACCOUNT_VERSIONS or usage[1] + len(payload.encode()) + len(package or b"") > self.MAX_ACCOUNT_BYTES:
                raise ValueError("扩展历史存储额度已满，请联系管理员归档历史版本")
            db.execute("INSERT INTO extension_versions VALUES(?,?,?,?,?,?,?)", (buyer, identity, version,
                payload, self.version_hash(doc, package), self.now(), package))
            db.execute("""INSERT INTO extension_heads(buyer,id,version,revision) VALUES(?,?,?,?)
                ON CONFLICT(buyer,id) DO UPDATE SET version=excluded.version,revision=excluded.revision""", (buyer, identity, version, revision))
            db.execute("INSERT INTO extension_audit VALUES(?,?,?,?,?)", (buyer, identity, revision, "save_draft", self.now()))
            return self._decode(self._get(db, buyer, identity))

    def record_check(self, buyer, identity, *, expected_revision, report):
        """仅由服务端验证器调用；HTTP 合同不接受用户提交检查分数。"""
        with self.transaction() as db:
            row = self._get(db, buyer, identity)
            self._cas(row, expected_revision)
            db.execute("INSERT OR REPLACE INTO extension_checks VALUES(?,?,?,?,?,?)", (buyer, identity, row["version"],
                row["hash"], json.dumps({**report, "content_hash": row["hash"]}, ensure_ascii=False), self.now()))
            return self._decode(self._get(db, buyer, identity))

    def set_enabled(self, buyer, identity, *, expected_revision, enabled, granted_permissions):
        with self.transaction() as db:
            row = self._get(db, buyer, identity)
            self._cas(row, expected_revision)
            doc = self._decode(row)
            if enabled:
                check = doc["check"] or {}
                if check.get("content_hash") != row["hash"] or check.get("release_ready") is not True:
                    raise ValueError("当前版本尚未通过完整评测与运行条件检查，不能启用")
                receipt = db.execute("SELECT * FROM extension_evaluations WHERE job_id=? AND buyer=? AND id=? AND hash=? AND status='passed'", (check.get("evaluation_job_id"), buyer, identity, row["hash"])).fetchone()
                if receipt is None or json.loads(receipt["result"]) != check:
                    raise ValueError("缺少服务端完整评测凭证")
                from scripts.eval.harness.contracts import source_manifest
                if check.get("code_hash") != source_manifest()["sha256"]:
                    raise ValueError("代码已变化，请重新评测当前版本")
                security=check.get('extension_security',{})
                from scripts.eval.extensions_matrix import SUITE
                if (security.get('passed') is not True or security.get('cases')!=600
                        or security.get('real_container_cases')!=100 or security.get('code_hash')!=check.get('code_hash')
                        or security.get('dataset_hash')!=content_hash(json.loads(SUITE.read_text()))):
                    raise ValueError('缺少当前版本的完整扩展安全评测')
                if set(granted_permissions) != set(doc["permissions"]):
                    raise ValueError("请核对并授权当前版本申请的权限")
                manifest = ExtensionManifest.model_validate(doc["manifest"])
                for component in manifest.components or [manifest]:
                    if component.kind == 'agent' and component.agent:
                        for kind,pins in [('skill',component.agent.skills),('connector',component.agent.connectors)]:
                            for pin in pins:
                                parent,_,key=pin.id.rpartition('-')
                                dep=db.execute('''SELECT v.payload,v.package,v.hash,h.grants FROM extension_heads h
                                    JOIN extension_versions v ON v.buyer=h.buyer AND v.id=h.id AND v.version=h.active_version
                                    WHERE h.buyer=? AND h.id=? AND h.removed=0 AND h.active_version=?''',(buyer,parent,int(pin.version))).fetchone()
                                payload=json.loads(dep['payload']) if dep else {}
                                candidate=next((c for c in payload.get('components') or [payload]
                                    if c.get('kind')==kind and content_hash({'kind':c['kind'],'name':c['name']})[:12]==key),None)
                                switch=db.execute('SELECT enabled FROM extension_component_switches WHERE buyer=? AND parent=? AND version=? AND component=?',(buyer,parent,int(pin.version),key)).fetchone()
                                if (not dep or not candidate or self.version_hash(payload,dep['package'])!=dep['hash']
                                        or content_hash(candidate)!=pin.content_hash or switch is not None and not switch['enabled']
                                        or not set(ExtensionManifest.model_validate(candidate).permissions())<=set(json.loads(dep['grants']))):
                                    raise ValueError('角色绑定的扩展已更新或停用，请重新配置与评测')
                    if component.kind=='connector':
                        from app.infrastructure.extension_connectors import ConnectorStore, ConnectorGateway
                        ConnectorStore.schema(db)
                        key=content_hash({'kind':component.kind,'name':component.name})[:12]
                        digest=content_hash(component.model_dump(mode='json'))
                        binding=db.execute('SELECT * FROM extension_connectors WHERE buyer=? AND parent=? AND component=? AND hash=?',(buyer,identity,key,digest)).fetchone()
                        fingerprint=next((f for f in check.get('connector_fingerprints',[]) if f['component']==key),None)
                        if (binding is None or fingerprint is None or not json.loads(binding['approved'])
                                or fingerprint['binding_revision']!=binding['revision'] or fingerprint['catalog_hash']!=binding['catalog_hash']
                                or not set(json.loads(binding['approved']))<=ConnectorGateway(self).allowed_tools(component)):
                            raise ValueError('连接器授权或工具目录已变化，请重新评测')
                if any(c.scripts for c in manifest.components or [manifest]):
                    from app.infrastructure.extension_sandbox import SandboxConfig
                    config = SandboxConfig.load(self.path.parent)
                    if (check.get("script_tests_passed") is not True or check.get("sandbox_policy") != "docker-isolated-v1"
                            or not config.enabled or check.get("sandbox_image") != config.image
                            or check.get("sandbox_runtime", "") != config.runtime):
                        raise ValueError("缺少当前版本脚本的真实沙箱评测")
            db.execute("UPDATE extension_heads SET active_version=?,revision=revision+1,grants=? WHERE buyer=? AND id=?",
                (row["version"] if enabled else None, json.dumps(sorted(granted_permissions) if enabled else []), buyer, identity))
            db.execute("INSERT INTO extension_audit VALUES(?,?,?,?,?)", (buyer, identity, row["revision"] + 1, "enable" if enabled else "disable", self.now()))
            return self._decode(self._get(db, buyer, identity))

    def remove(self, buyer, identity, *, expected_revision):
        with self.transaction() as db:
            row = self._get(db, buyer, identity)
            self._cas(row, expected_revision)
            db.execute("UPDATE extension_heads SET removed=1,active_version=NULL,revision=revision+1,grants='[]' WHERE buyer=? AND id=?", (buyer, identity))
            db.execute("INSERT INTO extension_audit VALUES(?,?,?,?,?)", (buyer, identity, row["revision"] + 1, "remove", self.now()))

    def active_components(self, buyer, *, kind=None):
        """每次读取核对当前授权，不能根据历史快照恢复已经撤销的能力。"""
        with self.transaction() as db:
            rows = db.execute("""SELECT h.id,h.revision,h.grants,v.version,v.payload,v.hash,v.package FROM extension_heads h
                JOIN extension_versions v ON v.buyer=h.buyer AND v.id=h.id AND v.version=h.active_version
                WHERE h.buyer=? AND h.removed=0""", (buyer,)).fetchall()
            result = []
            for row in rows:
                doc = json.loads(row["payload"])
                if self.version_hash(doc, row["package"]) != row["hash"]:
                    raise ValueError("扩展内容校验失败")
                manifest = ExtensionManifest.model_validate(doc)
                for component in manifest.components or [manifest]:
                    if kind is not None and component.kind != kind:
                        continue
                    if not set(component.permissions()) <= set(json.loads(row["grants"])):
                        continue
                    key = content_hash({"kind": component.kind, "name": component.name})[:12]
                    switch = db.execute("SELECT enabled FROM extension_component_switches WHERE buyer=? AND parent=? AND version=? AND component=?", (buyer,row["id"],row["version"],key)).fetchone()
                    if switch is not None and not switch["enabled"]:
                        continue
                    result.append({"id": row["id"] + "-" + key, "parent_id": row["id"], "version": str(row["version"]),
                        "manifest": component.model_dump(mode="json"), "content_hash": content_hash(component.model_dump(mode="json")),
                        "grant_revision": row["revision"]})
            from app.infrastructure.context import CommerceContext
            context = CommerceContext.current()
            if context and context.buyer_id == buyer and context.extension_snapshot is not None:
                pins = {(x["id"],str(x["version"]),x["content_hash"]) for x in context.extension_snapshot}
                result = [r for r in result if (r["id"],r["version"],r["content_hash"]) in pins]
            return result

    def versions(self, buyer, identity):
        with self.transaction() as db:
            self._get(db,buyer,identity)
            rows = db.execute("SELECT version,payload,hash,created_at FROM extension_versions WHERE buyer=? AND id=? ORDER BY version DESC",(buyer,identity)).fetchall()
            return [{"version":r["version"],"manifest":json.loads(r["payload"]),"content_hash":r["hash"],"created_at":r["created_at"]} for r in rows]

    def restore_draft(self,buyer,identity,revision,version):
        # 回滚为新草稿，不能借回滚复活旧授权或过期评测。
        with self.transaction() as db:
            row = self._get(db,buyer,identity)
            self._cas(row,revision)
            old = db.execute("SELECT * FROM extension_versions WHERE buyer=? AND id=? AND version=?",(buyer,identity,version)).fetchone()
            if old is None:
                raise LookupError("版本不存在")
            if self.version_hash(json.loads(old["payload"]),old["package"]) != old["hash"]:
                raise ValueError("历史版本内容校验失败")
            manifest,package = ExtensionManifest.model_validate_json(old["payload"]),old["package"]
        return self.save(buyer,manifest,identity=identity,expected_revision=revision,package=package,retain_package=False)

    def export(self,buyer,identity,revision):
        import io
        import zipfile
        with self.transaction() as db:
            row = self._get(db,buyer,identity)
            self._cas(row,revision)
            self._decode(row)
            payload,package = row["payload"],row["package"]
        files = {}
        if package:
            from app.infrastructure.extension_import import inspect_extension_zip
            _,files = inspect_extension_zip(package)
        files.pop("globex.plugin.json",None)
        files["globex-extension.json"] = payload.encode()
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer,"w",compression=zipfile.ZIP_DEFLATED) as archive:
            for name,data in files.items():
                archive.writestr(name,data)
        return buffer.getvalue()

    def set_component(self,buyer,identity,revision,key,enabled):
        with self.transaction() as db:
            row = self._get(db,buyer,identity)
            self._cas(row,revision)
            if row["active_version"] is None:
                raise ValueError("请先启用整个插件")
            version = db.execute("SELECT payload FROM extension_versions WHERE buyer=? AND id=? AND version=?",(buyer,identity,row["active_version"])).fetchone()
            manifest = ExtensionManifest.model_validate_json(version["payload"])
            keys = {content_hash({"kind":c.kind,"name":c.name})[:12] for c in manifest.components}
            if key not in keys:
                raise ValueError("组件不在已启用插件中")
            db.execute("INSERT OR REPLACE INTO extension_component_switches VALUES(?,?,?,?,?)",(buyer,identity,row["active_version"],key,int(enabled)))
            db.execute("UPDATE extension_heads SET revision=revision+1 WHERE buyer=? AND id=?",(buyer,identity))
            db.execute("INSERT INTO extension_audit VALUES(?,?,?,?,?)",(buyer,identity,revision+1,"component_enable" if enabled else "component_disable",self.now()))
            return self._decode(self._get(db,buyer,identity))

    def history(self,buyer,identity):
        with self.transaction() as db:
            self._get(db,buyer,identity)
            return {"audit":[dict(r) for r in db.execute("SELECT revision,action,created_at FROM extension_audit WHERE buyer=? AND id=? ORDER BY rowid DESC LIMIT 50",(buyer,identity))],
                "runs":[dict(r) | {"result":json.loads(r["result"])} for r in db.execute("SELECT id,status,result FROM extension_script_runs WHERE buyer=? AND extension=? ORDER BY rowid DESC LIMIT 20",(buyer,identity))]}

    def execution_package(self, buyer, identity, *, expected_revision, active=False, expected_image=None):
        """只有可信服务调用；返回不可变版本及内存包，绝不返回宿主文件路径。"""
        with self.transaction() as db:
            row = self._get(db, buyer, identity)
            self._cas(row, expected_revision)
            if active:
                if row["active_version"] is None or "sandbox:execute" not in json.loads(row["grants"]):
                    raise ValueError("脚本授权已失效")
                version = db.execute("SELECT * FROM extension_versions WHERE buyer=? AND id=? AND version=?", (buyer, identity, row["active_version"])).fetchone()
                payload, package, digest = version["payload"], version["package"], version["hash"]
                check = db.execute("SELECT report FROM extension_checks WHERE buyer=? AND id=? AND version=?", (buyer, identity, row["active_version"])).fetchone()
                report = json.loads(check["report"]) if check else {}
                from app.infrastructure.extension_sandbox import SandboxConfig
                config = SandboxConfig.load(self.path.parent)
                if (report.get("script_tests_passed") is not True or report.get("sandbox_policy") != "docker-isolated-v1"
                        or report.get("sandbox_image") != expected_image or report.get('sandbox_runtime','') != config.runtime):
                    raise ValueError("沙箱或脚本评测条件已变化，请重新评测")
            else:
                payload, package, digest = row["payload"], row["package"], row["hash"]
            if package is None or self.version_hash(json.loads(payload), package) != digest:
                raise ValueError("扩展包缺失或内容校验失败")
            from app.infrastructure.extension_import import inspect_extension_zip
            _, files = inspect_extension_zip(package)
            return ExtensionManifest.model_validate_json(payload), files

    def start_script_run(self, buyer, identity, revision):
        with self.transaction() as db:
            self._cas(self._get(db, buyer, identity), revision)
            db.execute("UPDATE extension_script_runs SET status='interrupted' WHERE status='running' AND expires<?", (time.time(),))
            if db.execute("SELECT 1 FROM extension_script_runs WHERE status='running'").fetchone():
                raise ExtensionConflict("已有沙箱任务运行，请稍后重试")
            run = uuid.uuid4().hex
            db.execute("INSERT INTO extension_script_runs VALUES(?,?,?,?,'running',?,'{}')", (run, buyer, identity, revision, time.time() + 150))
            return run

    def finish_script_run(self, run, result):
        with self.transaction() as db:
            db.execute("UPDATE extension_script_runs SET status=?,result=? WHERE id=?", (result["status"], json.dumps(result, ensure_ascii=False), run))
            # 每个账号保留最近 100 次试运行；不保存请求数据和未脱敏的宿主异常。
            db.execute("""DELETE FROM extension_script_runs WHERE buyer=(SELECT buyer FROM extension_script_runs WHERE id=?)
                AND status!='running' AND id NOT IN (SELECT id FROM extension_script_runs
                WHERE buyer=(SELECT buyer FROM extension_script_runs WHERE id=?) ORDER BY rowid DESC LIMIT 100)""", (run, run))

    def artifact(self,buyer,identity,run,name):
        with self.transaction() as db:
            self._get(db,buyer,identity)
            row=db.execute("SELECT result FROM extension_script_runs WHERE buyer=? AND extension=? AND id=? AND status='completed'",(buyer,identity,run)).fetchone()
            if row is None:
                raise LookupError('产物不存在或不属于当前账号')
            artifact=next((a for a in json.loads(row['result']).get('artifacts',[]) if a['name']==name),None)
            if artifact is None:
                raise LookupError('产物不存在')
            return artifact

    def start_evaluation(self, buyer, identity, expected_revision):
        with self.transaction() as db:
            row = self._get(db, buyer, identity)
            self._cas(row, expected_revision)
            db.execute("UPDATE extension_evaluations SET status='interrupted' WHERE status='running' AND lease_until<?", (time.time(),))
            if db.execute("SELECT 1 FROM extension_evaluations WHERE status='running'").fetchone():
                raise ExtensionConflict("已有完整评测在运行，请稍后再试")
            job = uuid.uuid4().hex
            db.execute("INSERT INTO extension_evaluations VALUES(?,?,?,?,?,'running',?,'{}')", (job, buyer, identity, expected_revision, row["hash"], time.time() + 90))
            return job

    def renew_evaluation(self, job):
        with self.transaction() as db:
            cursor = db.execute("UPDATE extension_evaluations SET lease_until=? WHERE job_id=? AND status='running' AND lease_until>?", (time.time() + 90, job, time.time()))
            if cursor.rowcount != 1:
                raise ExtensionConflict("评测执行租约已失效")

    def finish_evaluation(self, job, status, report):
        with self.transaction() as db:
            task = db.execute("SELECT * FROM extension_evaluations WHERE job_id=?", (job,)).fetchone()
            if task is None or task["status"] != "running" or task["lease_until"] <= time.time():
                raise ExtensionConflict("评测执行租约已失效")
            row = self._get(db, task["buyer"], task["id"])
            self._cas(row, task["revision"])
            if row["hash"] != task["hash"]:
                raise ExtensionConflict("扩展版本已变化")
            result = {**report, "content_hash": row["hash"], "evaluation_job_id": job}
            db.execute("INSERT OR REPLACE INTO extension_checks VALUES(?,?,?,?,?,?)", (task["buyer"], task["id"], row["version"], row["hash"], json.dumps(result, ensure_ascii=False), self.now()))
            db.execute("UPDATE extension_evaluations SET status=?,result=? WHERE job_id=?", (status, json.dumps(result, ensure_ascii=False), job))

    def fail_evaluation(self, job, reason):
        with self.transaction() as db:
            db.execute("UPDATE extension_evaluations SET status='interrupted',result=? WHERE job_id=? AND status='running'", (json.dumps({"reason": reason}, ensure_ascii=False), job))

    def evaluations(self, buyer):
        with self.transaction() as db:
            db.execute("UPDATE extension_evaluations SET status='interrupted' WHERE status='running' AND lease_until<?", (time.time(),))
            return [dict(row) | {"result": json.loads(row["result"])} for row in db.execute("SELECT job_id,id,status,result FROM extension_evaluations WHERE buyer=? ORDER BY rowid DESC LIMIT 20", (buyer,)).fetchall()]

    def evaluation(self, buyer, identity, job):
        with self.transaction() as db:
            row = db.execute("SELECT job_id,id,status,result FROM extension_evaluations WHERE buyer=? AND id=? AND job_id=?", (buyer, identity, job)).fetchone()
            if row is None:
                raise LookupError("评测记录不存在或不属于当前账号")
            return dict(row) | {"result": json.loads(row["result"])}
