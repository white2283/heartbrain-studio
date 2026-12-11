"""Windows x64 WebView2 assets for the supported desktop renderer."""
from PyInstaller.utils.hooks import collect_data_files, get_package_paths
from pathlib import Path

_, package = get_package_paths("webview")
lib = Path(package) / "lib"
datas = collect_data_files("webview", subdir="js")
binaries = [
    (str(lib / name), "webview/lib")
    for name in ("Microsoft.Web.WebView2.Core.dll", "Microsoft.Web.WebView2.WinForms.dll")
]
# The WinForms backend resolves each SDK loader directory when it imports,
# before WebView2 selects the native loader for the current process.
for native in sorted((lib / "runtimes").glob("win-*/native/WebView2Loader.dll")):
    relative = native.parent.relative_to(lib).as_posix()
    datas.append((str(native), "webview/lib/" + relative))
