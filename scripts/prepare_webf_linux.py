"""Ensure the overridden WebF package has Linux prebuilt libraries.

The CPF-Flutter Git fork used for OHOS support omits the `linux/*.so` files,
while its Linux CMakeLists.txt installs them, so Linux desktop builds fail with
"cannot find libwebf.so". The official pub.dev package of the same version ships
those libraries; copy them into the fork when they are missing.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import sys
from pathlib import Path
from urllib.parse import unquote, urlparse

ROOT_DIR = Path(__file__).resolve().parents[1]
DESKTOP_DIR = ROOT_DIR / "LKM-desktop"
PACKAGE_CONFIG = DESKTOP_DIR / ".dart_tool" / "package_config.json"
LIB_FILES = ("libwebf.so", "libc++.so.1", "libc++abi.so.1", "libunwind.so.1")


def hint(message: str) -> None:
    print(f"[lkm:hint] {message}", file=sys.stderr)


def find_webf_root() -> Path | None:
    if not PACKAGE_CONFIG.is_file():
        return None
    data = json.loads(PACKAGE_CONFIG.read_text(encoding="utf-8"))
    base = PACKAGE_CONFIG.parent
    for package in data.get("packages", []):
        if package.get("name") != "webf":
            continue
        root_uri = package.get("rootUri", "")
        parsed = urlparse(root_uri)
        if parsed.scheme == "file":
            return Path(unquote(parsed.path))
        return (base / unquote(root_uri)).resolve()
    return None


def read_version(webf_root: Path) -> str | None:
    pubspec = webf_root / "pubspec.yaml"
    if not pubspec.is_file():
        return None
    text = pubspec.read_text(encoding="utf-8")
    match = re.search(r"^version:\s*(\S+)\s*$", text, re.MULTILINE)
    return match.group(1) if match else None


def main() -> int:
    if sys.platform != "linux":
        return 0
    webf_root = find_webf_root()
    if webf_root is None:
        hint("未在 LKM-desktop/.dart_tool/package_config.json 中找到 webf（先运行 flutter pub get）。")
        return 1
    lib_dir = webf_root / "linux"
    if not lib_dir.is_dir():
        hint(f"webf 包缺少 linux 目录：{lib_dir}")
        return 1
    if (lib_dir / "libwebf.so").is_file():
        return 0
    version = read_version(webf_root)
    if version is None:
        hint(f"无法读取 {webf_root / 'pubspec.yaml'} 的 version。")
        return 1
    cache_root = Path(os.environ.get("PUB_CACHE", Path.home() / ".pub-cache"))
    official = cache_root / "hosted" / "pub.dev" / f"webf-{version}" / "linux"
    missing = [name for name in LIB_FILES if not (official / name).is_file()]
    if missing:
        hint(f"webf {version} 缺少 Linux 预编译库，本地 pub cache 也无官方同版本包：{official}")
        hint(f"请运行：dart pub cache add webf --version {version}")
        return 1
    print(f"[lkm] 补齐 webf Linux 预编译库 (webf {version}) ...")
    for name in LIB_FILES:
        shutil.copy2(official / name, lib_dir / name)
    print("[lkm] webf Linux 预编译库已就绪。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
