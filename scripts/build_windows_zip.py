"""Build a portable x64 folder and a release ZIP from a clean staging directory."""
import argparse
import hashlib
from importlib import metadata
import os
from pathlib import Path
import re
import shutil
import struct
import subprocess
import sys
import tempfile
from zipfile import ZIP_DEFLATED, ZipFile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from companion.brand import TITLE, SLUG, VERSION


def licenses(folder):
    folder.mkdir()
    shutil.copy2(ROOT / "LICENSE", folder.parent / "LICENSE")
    shutil.copy2(Path(sys.base_prefix) / "LICENSE.txt", folder / "Python.txt")
    shutil.copytree(ROOT / "scripts" / "notices" / "webview2-sdk", folder / "WebView2-SDK")
    # Collect wheel notices for the runtime and build toolchain. Do not copy
    # package metadata wholesale: direct_url.json may contain workstation paths.
    from packaging.requirements import Requirement
    pending = [
        Requirement(line.strip()).name
        for path in ("requirements.txt", "requirements-build.txt")
        for line in (ROOT / path).read_text("utf-8").splitlines()
        if line.strip() and not line.lstrip().startswith(("#", "-r "))
    ]
    seen = set()
    index = []
    while pending:
        package = metadata.distribution(pending.pop())
        name = package.metadata["Name"]
        if name in seen:
            continue
        seen.add(name)
        for dep in package.requires or []:
            req = Requirement(dep)
            if not req.marker or req.marker.evaluate():
                pending.append(req.name)
        dest = folder / name
        dest.mkdir()
        for path in package.files or []:
            if not any(segment.endswith(".dist-info") for segment in path.parts):
                continue
            if path.name.upper().startswith(("LICEN", "COPYING", "NOTICE", "AUTHOR")):
                target = dest / Path(*path.parts[1:])
                target.parent.mkdir(exist_ok=True, parents=True)
                shutil.copy2(package.locate_file(path), target)
        index.append(f"{name} {package.version}")
        if not any(dest.iterdir()):
            message = package.metadata.get("License-Expression") or package.metadata.get("License") or ""
            (dest / "NOTICE.txt").write_text(
                f"{name} {package.version}\n{message}\n{package.metadata.get('Home-page', '')}\n",
                encoding="utf-8")
    # The published proxy_tools wheel has its upstream copyright attribution
    # in the source header and a separate license declaration in its metadata.
    proxy = metadata.distribution("proxy_tools")
    shutil.copy2(proxy.locate_file("proxy_tools/__init__.py"), folder / "proxy_tools" / "original-source.py")
    (folder / "DISTRIBUTIONS.txt").write_text("\n".join(sorted(index)) + "\n", encoding="utf-8")


def assemble(stage, tag):
    from desktop import icon_image
    build = ROOT / "build"
    icon = build / "studio.ico"
    icon_image().save(icon, sizes=[(16,16), (24,24), (32,32), (48,48), (64,64), (128,128)])
    # Ensure local data, credentials and development fixtures never enter the bundle.
    subprocess.run([sys.executable, "-m", "PyInstaller", "--noconfirm", "--onedir", "--windowed",
        "--name", SLUG, "--distpath", str(stage), "--workpath", str(build / "pyinstaller"),
        "--specpath", str(build), "--icon", str(icon),
        "--additional-hooks-dir", str(ROOT / "scripts" / "hooks"),
        "--add-data", str(ROOT / "companion" / "console_static") + os.pathsep + "companion/console_static",
        "--hidden-import", "webview.platforms.winforms", "--hidden-import", "webview.platforms.edgechromium",
        "--exclude-module", "tkinter", "--exclude-module", "PyQt5", "--exclude-module", "PyQt6",
        "--exclude-module", "PySide6", "--exclude-module", "webview.platforms.cef",
        str(ROOT / "desktop.py")], cwd=ROOT, check=True)
    built = stage / SLUG
    licenses(built / "licenses")
    tools = built / "tools"
    tools.mkdir()
    (tools / "README.txt").write_text(
        "可选语音转码：将 Windows x64 版 ffmpeg.exe 放在本目录，或将 FFmpeg 加入系统 PATH。\n",
        encoding="utf-8-sig")
    if (ROOT / "tools" / "ffmpeg.exe").is_file():
        shutil.copy2(ROOT / "tools" / "ffmpeg.exe", tools / "ffmpeg.exe")
        for notice in (ROOT / "tools").glob("*.txt"):
            if notice.name != "README.txt":
                shutil.copy2(notice, tools / notice.name)
    shutil.copytree(ROOT / "docs", built / "docs")
    shutil.copy2(ROOT / "README.md", built / "README.md")
    exe = built / (SLUG + ".exe")
    if not exe.is_file() or not (built / "_internal" / "companion" / "console_static" / "index.html").is_file():
        raise RuntimeError("便携目录缺少启动文件或控制台资源")
    if not (built / "_internal" / "pystray" / "_win32.py").is_file():
        raise RuntimeError("托盘库的可替换源文件缺失")
    releases = ROOT / "release"
    releases.mkdir(exist_ok=True)
    archive = releases / f"{SLUG}-{tag}-win64.zip"
    partial = stage / archive.name
    with ZipFile(partial, "w", ZIP_DEFLATED, compresslevel=6) as z:
        for path in sorted(built.rglob("*")):
            if path.is_file():
                z.write(path, path.relative_to(stage))
    checksum = digest(partial)
    # Update only files built by this run. Preserve existing portable profiles
    # and tools a developer may have placed in the dist directory.
    output = ROOT / "dist" / SLUG
    output.mkdir(exist_ok=True, parents=True)
    if output.resolve() != ROOT / "dist" / SLUG or not stage.resolve().is_relative_to(ROOT / "build"):
        raise RuntimeError("打包目标目录不在当前项目内")
    for child in built.iterdir():
        if child.name == "_internal":
            target = output / child.name
            if target.is_symlink() or target.is_junction():
                raise RuntimeError("运行库目标不能是符号链接")
            previous = stage / "previous-runtime"
            if target.exists():
                target.rename(previous)
            try:
                child.rename(target)
            except OSError:
                if previous.exists():
                    previous.rename(target)
                raise
        elif child.is_dir():
            shutil.copytree(child, output / child.name, dirs_exist_ok=True)
        else:
            shutil.copy2(child, output / child.name)
    os.replace(partial, archive)
    archive.with_suffix(".zip.sha256").write_text(f"{checksum}  {archive.name}\n", encoding="ascii")
    print(archive, archive.stat().st_size, checksum)
    return archive


def digest(path):
    with path.open("rb") as file:
        return hashlib.file_digest(file, "sha256").hexdigest()


def main():
    args = argparse.ArgumentParser(description="构建 " + TITLE + " 的 Windows 便携发行包")
    args.add_argument("--tag", default="v" + VERSION)
    tag = args.parse_args().tag
    if not re.fullmatch(r"v[0-9A-Za-z][0-9A-Za-z._-]{0,63}", tag):
        args.error("标签须以 v 开头并使用字母、数字、下划线、连字符或点")
    if sys.platform != "win32" or struct.calcsize("P") != 8:
        args.error("打包需要 Windows 10/11 x64 及 64 位 Python")
    build = ROOT / "build"
    build.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="portable-", dir=build) as temp:
        assemble(Path(temp), tag)


if __name__ == "__main__":
    main()
