"""在干净的 Windows 虚拟环境里构建便携包，不复制本地配置和运行状态。"""
from __future__ import annotations

import hashlib
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile


def main():
    if os.name != "nt":
        raise SystemExit("请在 Windows 上构建便携包")
    root = Path(__file__).resolve().parent
    output = root / "dist"
    output.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=output) as scratch:
        folder = Path(scratch)
        args = [
            sys.executable, "-m", "PyInstaller", "--noconfirm", "--noupx",
            "--log-level", "WARN", "--distpath", str(folder), "--specpath", str(folder),
            "--workpath", str(folder / "work"), "--icon", str(root / "assets/clash_switch.ico"),
            "--exclude-module", "playwright", "--disable-windowed-traceback",
        ]
        subprocess.run([*args, "--name", "Clash-Auto-Failover", "--windowed", "--onedir",
                        "--add-data", f"{root / 'assets'}:assets", "app.py"], cwd=root, check=True)
        subprocess.run([*args, "--name", "clash_switch", "--console", "--onefile", "clash_switch.py"], cwd=root, check=True)
        bundle = folder / "Clash-Auto-Failover"
        shutil.copy2(folder / "clash_switch.exe", bundle)
        for file in ("README.md", "docs.md", "CONTRIBUTING.md"):
            shutil.copy2(root / file, bundle)
        shutil.copytree(root / "assets", bundle / "assets", ignore=shutil.ignore_patterns("*.ttf"))
        subprocess.run([bundle / "Clash-Auto-Failover.exe", "--self-test"], cwd=bundle, timeout=45,
                       env={**os.environ, "QT_QPA_PLATFORM": "offscreen"}, check=True)
        subprocess.run([bundle / "clash_switch.exe", "--help"], cwd=bundle, timeout=45, check=True)
        archive = Path(shutil.make_archive(str(output / "Clash-Auto-Failover-Windows"), "zip", folder, bundle.name))
        checksum = hashlib.sha256()
        with archive.open("rb") as stream:
            for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                checksum.update(chunk)
        digest = checksum.hexdigest()
        archive.with_suffix(".sha256").write_text(f"{digest}  {archive.name}\n", encoding="ascii")
        print(archive, digest)


if __name__ == "__main__":
    main()
