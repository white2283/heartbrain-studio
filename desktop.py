"""Portable Windows shell. All application state belongs to the executable's data directory."""
import argparse
import asyncio
import contextlib
import ctypes
from concurrent.futures import Future
import json
import multiprocessing
import os
from pathlib import Path
import struct
import sys
import threading
import time
import webbrowser

from PIL import Image, ImageDraw
from companion.brand import CHINESE, SLUG, TITLE
from companion.console import Studio


def portable_home():
    entry = Path(sys.executable) if getattr(sys, "frozen", False) else Path(__file__)
    return entry.resolve().parent


@contextlib.contextmanager
def single_instance(home):
    import msvcrt
    folder = home / "data"
    folder.mkdir(parents=True, exist_ok=True)
    # Lock ownership lives with the open handle, including after an unclean shutdown.
    with (folder / "companion.lock").open("a+b") as lock:
        lock.seek(0)
        try:
            msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError as exc:
            raise RuntimeError("这个目录的工作台已打开，请从系统托盘打开窗口。") from exc
        try:
            yield
        finally:
            lock.seek(0)
            msvcrt.locking(lock.fileno(), msvcrt.LK_UNLCK, 1)


class Runtime:
    def __init__(self, home):
        self.home = home
        self.ready = Future()
        self.thread = threading.Thread(target=self.run, name="studio-runtime")

    def run(self):
        try:
            asyncio.run(self.serve())
        except BaseException as exc:
            if not self.ready.done():
                self.ready.set_exception(exc)
            else:
                raise

    async def serve(self):
        self.loop = asyncio.get_running_loop()
        self.shutdown = asyncio.Event()
        self.app = Studio(self.home)
        await self.app.start()
        self.ready.set_result(self.app.port)
        try:
            await self.shutdown.wait()
        finally:
            await self.app.stop()

    def start(self):
        self.thread.start()
        return self.ready.result(timeout=30)

    def stop(self):
        if self.thread.is_alive():
            self.loop.call_soon_threadsafe(self.shutdown.set)
            self.thread.join()

    def ticket(self):
        async def create():
            return self.app.launch_url()
        return asyncio.run_coroutine_threadsafe(create(), self.loop).result(8)

    def toggle(self):
        async def change():
            await self.app.save({"paused": not self.app.settings.value["paused"]})
        asyncio.run_coroutine_threadsafe(change(), self.loop).result(20)


def icon_image():
    # Supersample the original circuit-and-heart mark for high-DPI tray/EXE icons.
    image = Image.new("RGBA", (192, 192))
    d = ImageDraw.Draw(image)
    d.rounded_rectangle((6, 6, 186, 186), radius=44, fill="#203D53")
    d.ellipse((31, 43, 101, 114), fill="#B3EADD")
    d.ellipse((76, 43, 152, 114), fill="#B3EADD")
    d.polygon([(35,91),(146,91),(91,150)], fill="#B3EADD")
    d.line([(48,98),(70,98),(80,76),(94,115),(106,92),(144,92)], fill="#244B55", width=7)
    for x,y in ((48,98),(144,92)):
        d.ellipse((x-5,y-5,x+5,y+5),fill="#244B55")
    return image


def native_available():
    import winreg
    # Evergreen WebView2 registers this product at either user or machine scope.
    client = r"SOFTWARE\Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}"
    for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
        for view in (winreg.KEY_WOW64_32KEY, winreg.KEY_WOW64_64KEY):
            try:
                with winreg.OpenKey(hive, client, 0, winreg.KEY_READ | view) as key:
                    if int(winreg.QueryValueEx(key, "pv")[0].split(".")[0]) >= 86:
                        return True
            except (OSError, ValueError):
                continue
    return False


class Shell:
    def __init__(self, runtime):
        import pystray
        self.runtime = runtime
        self.window = None
        self.quitting = threading.Event()
        self.tray = pystray.Icon(SLUG, icon_image(), CHINESE, pystray.Menu(
            pystray.MenuItem("打开工作台", self.show, default=True),
            pystray.MenuItem(lambda _: "恢复全部自动回复" if runtime.app.settings.value["paused"] else "暂停全部自动回复",
                             self.toggle),
            pystray.MenuItem("打开 data 数据目录", lambda: os.startfile(runtime.home / "data")),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("彻底退出", self.quit),
        ))

    def toggle(self):
        self.runtime.toggle()
        self.tray.update_menu()

    def show(self):
        if self.window:
            self.window.show()
            self.window.restore()
        else:
            webbrowser.open(self.runtime.ticket())

    def quit(self):
        self.quitting.set()
        if self.window:
            self.window.destroy()

    def closing(self):
        if self.quitting.is_set():
            return True
        self.window.hide()
        return False

    def run(self):
        self.tray.run_detached()
        try:
            if native_available():
                try:
                    import webview
                    webview.settings["ALLOW_DOWNLOADS"] = True
                    self.window = webview.create_window(TITLE, self.runtime.ticket(),
                        width=1160, height=800, min_size=(700, 520), background_color="#F4F7F8")
                    self.window.events.closing += self.closing
                    webview.start(gui="edgechromium", private_mode=True)
                    if self.quitting.is_set():
                        return
                except Exception:
                    pass
                finally:
                    self.window = None
            self.show()
            self.quitting.wait()
        finally:
            self.tray.stop()


def smoke(runtime, folder, render):
    """A bounded release check using an isolated profile and the normal server."""
    import pystray
    import webview
    from companion import providers
    if not icon_image().getbbox() or not pystray.Icon or not providers.Providers:
        raise RuntimeError("桌面依赖加载失败")
    signal = folder / "stop"
    def report(**extra):
        temp = folder / "readiness.tmp"
        temp.write_text(json.dumps(dict(port=runtime.app.port, **extra)), encoding="utf-8")
        temp.replace(folder / "readiness.json")
    def bind_test_profile():
        # The smoke entry point accepts only a newly created empty test directory.
        # Pause before binding the synthetic owner so no network transport starts.
        change = runtime.app.save({"finished":True,"paused":True,"owner":str(10**5),
                                   "provider":"Ollama","chat_model":"local-fixture",
                                   "base_url":"http://127.0.0.1:1/v1"})
        asyncio.run_coroutine_threadsafe(change, runtime.loop).result(10)
    if not render:
        bind_test_profile()
        report()
        deadline = time.monotonic() + 65
        while not signal.exists() and time.monotonic() < deadline:
            time.sleep(.1)
        return
    if not native_available():
        raise RuntimeError("此机器缺少 WebView2 Runtime")
    window = webview.create_window(TITLE, runtime.ticket(), hidden=True)
    def observe():
        deadline = time.monotonic() + 45
        controls = None
        try:
            while time.monotonic() < deadline:
                if signal.exists():
                    break
                result = window.evaluate_js("""({title:document.title,
                    wizard:document.querySelector('.wizard h1')?.textContent,
                    controls:document.querySelectorAll('input,select,button').length,
                    ready:document.querySelector('#studio')?.hidden===false,
                    tabs:document.querySelectorAll('#tabs [data-tab]').length,
                    pipeline:document.querySelector('#view svg')!==null})""")
                if result and controls is None and result.get("wizard")=="连接本地 NapCat":
                    controls=result["controls"]
                    bind_test_profile()
                    window.load_url(runtime.ticket())
                elif result and controls and result["ready"] and result["tabs"]>=6 and result["pipeline"]:
                    report(rendered=True, renderer=webview.renderer, title=result["title"], controls=controls,
                           dashboard_tabs=result["tabs"], live_svg=True)
                    while not signal.exists() and time.monotonic() < deadline:
                        time.sleep(.1)
                    break
                time.sleep(.2)
        finally:
            window.destroy()
    webview.start(observe, gui="edgechromium", private_mode=True)


def main():
    parser = argparse.ArgumentParser(prog=SLUG)
    parser.add_argument("--smoke-dir", type=Path, help=argparse.SUPPRESS)
    parser.add_argument("--render-check", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args()
    if sys.platform != "win32" or struct.calcsize("P") != 8:
        raise RuntimeError("需要 Windows x64。")
    if args.smoke_dir:
        # Never run a test against an initialized profile.
        home = args.smoke_dir.resolve(strict=True)
        if any(home.iterdir()):
            raise ValueError("打包验证需要全新的空目录")
    else:
        home = portable_home()
    try:
        with single_instance(home):
            runtime = Runtime(home)
            runtime.start()
            try:
                if args.smoke_dir:
                    smoke(runtime, home, args.render_check)
                else:
                    Shell(runtime).run()
            finally:
                runtime.stop()
    except Exception as exc:
        if args.smoke_dir:
            (home / "failure.txt").write_text(type(exc).__name__ + ": " + str(exc), encoding="utf-8")
            return 1
        ctypes.windll.user32.MessageBoxW(None, str(exc), CHINESE, 0x10)
        return 1
    return 0


if __name__ == "__main__":
    multiprocessing.freeze_support()
    raise SystemExit(main())
