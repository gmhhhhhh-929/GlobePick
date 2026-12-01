"""持久评测队列；API 重启不丢任务，不自动重放已开始的模型调用。"""
import json
import time
import uuid
from app.infrastructure.extension_store import ExtensionConflict


class ExtensionJobs:
    def __init__(self,store):
        self.store=store

    def enqueue(self,buyer,identity,revision):
        with self.store.transaction() as db:
            row=self.store._get(db,buyer,identity);self.store._cas(row,revision)
            db.execute("UPDATE extension_evaluations SET status='interrupted' WHERE status='running' AND lease_until<?",(time.time(),))
            if db.execute("SELECT 1 FROM extension_evaluations WHERE status IN ('queued','running')").fetchone():
                raise ExtensionConflict('已有完整评测排队或运行，请稍后再试')
            job=uuid.uuid4().hex
            db.execute("INSERT INTO extension_evaluations VALUES(?,?,?,?,?,'queued',0,'{}')",(job,buyer,identity,revision,row['hash']))
            return job

    def claim(self):
        with self.store.transaction() as db:
            db.execute("UPDATE extension_evaluations SET status='interrupted' WHERE status='running' AND lease_until<?",(time.time(),))
            if db.execute("SELECT 1 FROM extension_evaluations WHERE status='running'").fetchone():
                return None
            task=db.execute("SELECT * FROM extension_evaluations WHERE status='queued' ORDER BY rowid LIMIT 1").fetchone()
            if task is None:
                return None
            try:
                current=self.store._get(db,task['buyer'],task['id']);self.store._cas(current,task['revision'])
                if current['hash']!=task['hash']:
                    raise ValueError('扩展版本变化')
                item=self.store._decode(current)
            except (ValueError,LookupError):
                db.execute("UPDATE extension_evaluations SET status='interrupted',result=? WHERE job_id=?",(json.dumps({'reason':'扩展已更新或移除'}),task['job_id']))
                return None
            db.execute("UPDATE extension_evaluations SET status='running',lease_until=? WHERE job_id=?",(time.time()+90,task['job_id']))
            return task['job_id'],{**item,'buyer':task['buyer']}

    def cancel(self,buyer,identity,job):
        with self.store.transaction() as db:
            cursor=db.execute("UPDATE extension_evaluations SET status='cancelled',result=? WHERE buyer=? AND id=? AND job_id=? AND status IN ('queued','running')",(json.dumps({'reason':'用户已停止评测'}),buyer,identity,job))
            return cursor.rowcount==1
