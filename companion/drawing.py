from time import time
import httpx

from .media import MAX_BYTES, normalized
from .web import public_read

MODEL = "qwen-image-2.1-turbo"
ENDPOINT = "https://dashscope.aliyuncs.com/api/v1/services/aigc/multimodal-generation/generation"


class Drawings:
    def __init__(self, store, token, clock=time, *, enabled=True):
        self.db, self.token, self.clock, self.enabled = store.db, token, clock, enabled

    async def generate(self, key, prompt):
        if not self.enabled or not self.token:
            raise RuntimeError("生图功能已关闭")
        if not prompt.strip() or len(prompt)>2000:
            raise ValueError("需要简短的画面描述")
        now = self.clock()
        job = self.db.execute("INSERT INTO drawing_jobs(chat_key,status,created) VALUES(?,'generating',?)",(key,now)).lastrowid
        try:
            async with httpx.AsyncClient(timeout=180,trust_env=False) as client:
                response = await client.post(ENDPOINT, headers={"Authorization":"Bearer "+self.token},
                    json={"model":MODEL, "input":{"messages":[{"role":"user","content":[{"text":prompt}]}]},
                          "parameters":{"size":"1024*1024","watermark":False,"n":1}})
                response.raise_for_status()
                parts = response.json()["output"]["choices"][0]["message"]["content"]
            url = next(x["image"] for x in parts if "image" in x)
            image, _ = await public_read(url, MAX_BYTES)
            normalized(image)
        except Exception:
            self.db.execute("UPDATE drawing_jobs SET status='generation_failed' WHERE id=?",(job,))
            raise
        self.db.execute("UPDATE drawing_jobs SET status='ready',image=?,expires=? WHERE id=?",(image,self.clock()+3600,job))
        return job

    def resend(self, key):
        row = self.db.execute("""SELECT id FROM drawing_jobs WHERE chat_key=? AND image IS NOT NULL AND expires>?
            AND status IN ('delivery_failed','delivery_unknown','ready') ORDER BY id DESC LIMIT 1""",(key,self.clock())).fetchone()
        if not row:
            raise ValueError("这一小时没有待重发的画")
        return row[0]

    def ready(self,key,job):
        row = self.db.execute("SELECT image FROM drawing_jobs WHERE chat_key=? AND id=? AND expires>?",(key,job,self.clock())).fetchone()
        if not row or not row[0]:
            raise ValueError("画已过期")
        return row[0]

    def receipt(self,job,status):
        state = {"sent":"sent","failed":"delivery_failed","unknown":"delivery_unknown"}[status]
        self.db.execute("UPDATE drawing_jobs SET status=?,image=CASE WHEN ?='sent' THEN NULL ELSE image END WHERE id=?",
                        (state,status,job))
