"""Unpack the ZIP, launch its actual executable, then probe the public and protected HTTP routes."""
import argparse
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import time
from urllib.error import HTTPError
from urllib.request import build_opener, ProxyHandler
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from companion.brand import SLUG, VERSION


def smoke(archive, render):
    with archive.open("rb") as stream:
        actual = hashlib.file_digest(stream, "sha256").hexdigest()
    expected = archive.with_suffix(".zip.sha256").read_text(encoding="ascii").split()[0]
    if expected != actual:
        raise RuntimeError("ZIP 校验值不匹配")
    with tempfile.TemporaryDirectory(prefix="studio-check-") as temp:
        extraction = Path(temp)
        with ZipFile(archive) as z:
            names = z.namelist()
            for member in names:
                parts = Path(member).parts
                if not parts or parts[0] != SLUG or ".." in parts or ":" in member:
                    raise RuntimeError("ZIP 目录结构无效")
                if len(parts) > 1 and parts[1] in ("data", "backups", ".git"):
                    raise RuntimeError("ZIP 包含持久数据目录")
            z.extractall(extraction)
        app = extraction / SLUG
        profile = extraction / "isolated"
        profile.mkdir()
        exe = app / (SLUG + ".exe")
        proc = subprocess.Popen([str(exe), "--smoke-dir", str(profile), *(["--render-check"] if render else [])],
                                cwd=app, creationflags=subprocess.CREATE_NO_WINDOW)
        try:
            limit = time.monotonic() + 65
            while not (profile / "readiness.json").exists():
                if proc.poll() is not None or time.monotonic() > limit:
                    why = profile / "failure.txt"
                    raise RuntimeError(why.read_text(encoding="utf-8") if why.is_file() else "应用未就绪")
                time.sleep(.15)
            ready = json.loads((profile / "readiness.json").read_text(encoding="utf-8"))
            url = f"http://127.0.0.1:{int(ready['port'])}"
            client = build_opener(ProxyHandler({}))
            with client.open(url + "/health", timeout=5) as res:
                health = json.load(res)
                if not health["ok"] or health["version"] != VERSION:
                    raise RuntimeError("健康状态错误")
            assets = ("/", "/static/app.js", "/static/styles.css", "/static/charts.js",
                      "/static/setup.html", "/static/setup.js", "/static/style.css")
            for path in assets:
                with client.open(url + path, timeout=5) as res:
                    if res.status != 200 or not res.read(1):
                        raise RuntimeError("缺少页面资产 " + path)
            try:
                client.open(url + "/api/state", timeout=5).close()
            except HTTPError as e:
                if e.code != 401:
                    raise
            else:
                raise RuntimeError("未登录访问获得了控制台数据")
            if render and not (ready.get("rendered") and ready.get("renderer") == "edgechromium" and ready.get("live_svg")):
                raise RuntimeError("WebView2 未渲染向导和实时思维流")
            if not (profile / "data" / "companion.db").is_file():
                raise RuntimeError("SQLite 数据库未初始化")
            print(json.dumps({"health":health,"assets":len(assets),"unauthenticated":401,
                              "webview2":ready.get("rendered",False),"controls":ready.get("controls"),
                              "dashboard_tabs":ready.get("dashboard_tabs"),"live_svg":ready.get("live_svg")}))
        finally:
            (profile / "stop").touch()
            try:
                code = proc.wait(15)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()
                raise RuntimeError("应用未正常退出")
        if code != 0:
            raise RuntimeError(f"应用退出码 {code}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("zip", type=Path, nargs="?", default=ROOT / "release" / f"{SLUG}-v{VERSION}-win64.zip")
    parser.add_argument("--render", action="store_true", help="在已安装 WebView2 的桌面验证真实向导渲染")
    arguments = parser.parse_args()
    smoke(arguments.zip.resolve(), arguments.render)
