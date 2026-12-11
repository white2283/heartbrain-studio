"""Read-only OneBot connection probes used before a runtime is configured."""
import aiohttp

READ={"get_login_info","get_group_list"}
class OneBot:
    def __init__(self,http):
        self.http=http
    def headers(self,c):
        return {"Authorization":"Bearer "+c["bot_token"]} if c["bot_token"] else {}
    async def action(self,c,name,params=None):
        if name not in READ:raise ValueError("动作未放行")
        async with self.http.post(c["http_url"]+"/"+name,json=params or {},headers=self.headers(c),
                                  timeout=aiohttp.ClientTimeout(total=12),allow_redirects=False) as res:
            if res.status!=200:raise ValueError(f"OneBot HTTP {res.status}")
            d=await res.json(content_type=None)
            if d.get("retcode")!=0 or d.get("status")!="ok":raise ValueError("OneBot 未确认动作")
            return d.get("data")
