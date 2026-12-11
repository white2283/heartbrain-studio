import asyncio
import ipaddress
import json
import re
import socket
from html.parser import HTMLParser
from urllib.parse import urlencode, urljoin, urlsplit, parse_qs

import httpx
from defusedxml import ElementTree


async def public_ips(host, port):
    rows = await asyncio.get_running_loop().getaddrinfo(host, port, type=socket.SOCK_STREAM)
    addresses = list(dict.fromkeys(ipaddress.ip_address(r[4][0]) for r in rows))
    if not addresses or any(not ip.is_global or ip.is_multicast or ip.is_reserved
                            or getattr(ip, "ipv4_mapped", None) or ip.is_link_local for ip in addresses):
        raise ValueError("地址不属于公网")
    return sorted(addresses, key=lambda ip: ip.version)


async def public_read(url, limit, timeout=8):
    """每跳先解析，再对选中的地址建立独立连接，TLS 验证原主机名。"""
    async with asyncio.timeout(timeout):
        for hop in range(4):
            target = httpx.URL(url)
            if target.scheme not in ("http", "https") or target.userinfo or not target.host:
                raise ValueError("只接受公开 HTTP(S) 地址")
            port = target.port or (443 if target.scheme == "https" else 80)
            ips = await public_ips(target.host, port)
            headers = {"Host": target.netloc.decode("ascii"), "Accept-Encoding": "identity"}
            timing = httpx.Timeout(timeout,connect=min(2.,timeout)) if len(ips)>1 else timeout
            async with httpx.AsyncClient(trust_env=False, timeout=timing) as client:
                for index,ip in enumerate(ips):
                    try:
                        async with client.stream("GET",target.copy_with(host=str(ip)),headers=headers,
                                                 extensions={"sni_hostname":target.raw_host.decode("ascii")}) as resp:
                            if resp.is_redirect:
                                if hop==3 or "location" not in resp.headers:
                                    raise ValueError("重定向超限")
                                url=urljoin(str(target),resp.headers["location"])
                                break
                            resp.raise_for_status()
                            if resp.headers.get("content-encoding","identity").lower() not in ("","identity"):
                                raise ValueError("服务端未接受有界的原始字节传输")
                            if int(resp.headers.get("content-length") or 0)>limit:
                                raise ValueError("文件过大")
                            body=bytearray()
                            async for chunk in resp.aiter_raw(chunk_size=16384):
                                body.extend(chunk)
                                if len(body)>limit:
                                    raise ValueError("文件过大")
                            return bytes(body),str(target)
                    except (httpx.ConnectTimeout,httpx.ConnectError):
                        if index==len(ips)-1:
                            raise


class Page(HTMLParser):
    def __init__(self):
        super().__init__()
        self.hidden = 0
        self.words = []
        self.anchors = {}
        self.links = []
        self.result = None

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if attrs.get("id") and tag == "dt":
            self.anchors[attrs["id"].casefold()] = len(self.words)
        if tag in ("style", "script", "noscript"):
            self.hidden += 1
        if tag == "a" and "result__a" in attrs.get("class", "").split():
            self.result = [attrs.get("href", ""), []]

    def handle_endtag(self, tag):
        if tag in ("style", "script", "noscript"):
            self.hidden = max(0, self.hidden - 1)
        if tag == "a" and self.result:
            href, title = self.result
            href = parse_qs(urlsplit(href).query).get("uddg", [href])[0]
            self.links.append({"title": " ".join(title), "url": href})
            self.result = None

    def handle_data(self, data):
        if not self.hidden and data.strip():
            self.words.append(data.strip())
            if self.result:
                self.result[1].append(data.strip())


def public_query(query):
    if (not isinstance(query,str) or not query.strip() or len(query)>180 or
            re.search(r"\d{5,}|[\w.+-]+@[\w.-]+|(?:api[_ -]?key|bearer|token|密钥|群号|QQ号)\s*[:=： ]|[A-Za-z0-9_-]{32,}",query,re.I)):
        raise ValueError("检索词含私人标识或无效")
    return query.strip()


async def field_guide(scientific_name):
    if not re.fullmatch(r"[A-Z][a-z]+ [a-z]+",scientific_name):
        return []
    path = "/accounts/"+scientific_name.replace(" ","_")+"/"
    raw,_ = await public_read("https://animaldiversity.org/search/?"+urlencode({"q":scientific_name}),600_000)
    # Only offer a species account actually linked by the site's live search.
    if re.search(r"""href=["']"""+re.escape(path)+r"""["']""",raw.decode("utf-8","replace"),re.I):
        return [{"title":scientific_name,"url":"https://animaldiversity.org"+path}]
    return []


async def web_search(query, *, engines=None):
    query = public_query(query)
    # For an explicitly versioned Python lookup, search the upstream document
    # directory. Every hit corresponds to an actual file in that release branch.
    version = re.search(r"\b3\.\d{1,2}\b",query)
    if version and "python" in query.casefold():
        branch = version.group()
        catalog = "https://api.github.com/repos/python/cpython/contents/Doc/library?ref="+branch
        try:
            body, _ = await public_read(catalog,1_200_000)
            terms = set(re.findall(r"[a-z0-9_]+",query.casefold()))
            hits = []
            for entry in json.loads(body):
                name = entry["name"]
                module = name.removesuffix(".rst")
                if name.endswith(".rst") and module in terms:
                    hits.append({"title":f"Python {branch} · {module}",
                                 "url":f"https://docs.python.org/{branch}/library/{module}.html",
                                 "snippet":f"CPython {branch} 源文档 · Doc/library/{name}",
                                 "source":entry["html_url"]})
            if hits:
                return hits[:5]
        except (ValueError, KeyError, TypeError, OSError, httpx.HTTPError):
            pass
    args = urlencode({"q": query[:180], "format": "rss", "setlang": "en-us" if query.isascii() else "zh-cn"})
    for host in ("cn.bing.com","www.bing.com"):
        if engines is not None:
            engines.append(host)
        try:
            body, _ = await public_read("https://"+host+"/search?" + args, 600_000)
            root = ElementTree.fromstring(body, forbid_dtd=True)
            items = [{"title": item.findtext("title"), "url": item.findtext("link"),
                      "snippet": (item.findtext("description") or "")[:240]} for item in root.findall(".//item")[:5]
                     if item.findtext("link")]
            if items:
                return items
        except (ValueError, OSError, httpx.HTTPError, TimeoutError, ElementTree.ParseError):
            continue
    if engines is not None:
        engines.append("html.duckduckgo.com")
    body, _ = await public_read("https://html.duckduckgo.com/html/?" + urlencode({"q": query[:180]}), 600_000)
    page = Page()
    page.feed(body.decode("utf-8", "replace"))
    return page.links[:5]


async def web_fetch(url, find=""):
    limit = 2_000_000
    try:
        body, source = await public_read(url, limit)
    except (TimeoutError, httpx.TransportError, httpx.HTTPStatusError):
        target = urlsplit(url)
        doc = re.fullmatch(r"/(?:[a-z]{2}(?:-[a-z]+)?/)?(3\.\d+)/(library|reference|tutorial|howto)/([a-z0-9_-]+)\.html",target.path)
        if target.netloc != "docs.python.org" or not doc:
            raise
        version, section, page_name = doc.groups()
        path = f"Doc/{section}/{page_name}.rst"
        try:
            body, source = await public_read(f"https://raw.githubusercontent.com/python/cpython/{version}/{path}",limit)
        except (TimeoutError, httpx.TransportError, httpx.HTTPStatusError):
            body, source = await public_read(f"https://cdn.jsdelivr.net/gh/python/cpython@{version}/{path}",limit)
    content = body.decode("utf-8","replace")
    needle = find or urlsplit(url).fragment
    if urlsplit(source).path.endswith(".rst"):
        plain = content
        member = needle.rsplit(".",1)[-1]
        definition = re.search(r"^\s*\.\. (?:attribute|method|function|class|data)::\s+"+re.escape(member)+r"\b",
                               plain,re.M|re.I) if member else None
        position = definition.start() if definition else plain.casefold().find(needle.casefold())
    else:
        page = Page()
        page.feed(content)
        key = needle.strip().casefold()
        anchor = next((index for name,index in page.anchors.items()
                       if key and (name==key or name.endswith("."+key))),None)
        if anchor is not None:
            return {"source":source,"text":" ".join(page.words[anchor:])[:3000]}
        plain = " ".join(page.words)
        position = plain.casefold().find(needle.casefold())
    start = max(0,position-300)
    return {"source": source, "text": plain[start:start + 3000]}
