"""本机进程间协调。锁文件保留，避免重建文件时产生两把独立的锁。"""
from __future__ import annotations

import json
import os
import pathlib
import tempfile
from contextlib import contextmanager

ROOT = pathlib.Path(__file__).resolve().parent
CONFIG_PATH = ROOT / "config.json"
PID_PATH = ROOT / "monitor.pid"
LOG_PATH = ROOT / "monitor.log"
STATE_DIR = ROOT / ".oncall"


class BusyError(RuntimeError):
    """另一个进程正在操作同一份资源。"""


@contextmanager
def exclusive(name: str):
    STATE_DIR.mkdir(mode=0o700, exist_ok=True)
    path = STATE_DIR / (name + ".lock")
    with path.open("a+b") as file:
        if os.name == "nt":
            import msvcrt
            file.seek(0)
            try:
                msvcrt.locking(file.fileno(), msvcrt.LK_NBLCK, 1)
            except OSError as exc:
                raise BusyError("另一个任务正在运行，请稍后重试") from exc
        else:
            import fcntl
            try:
                fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as exc:
                raise BusyError("另一个任务正在运行，请稍后重试") from exc
        yield


def write_json(path: pathlib.Path, data: object) -> None:
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(dir=path.parent, prefix="." + path.name + ".")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as output:
            json.dump(data, output, ensure_ascii=False, indent=2, allow_nan=False)
            output.write("\n")
            output.flush()
            os.fsync(output.fileno())
        os.replace(name, path)
    finally:
        pathlib.Path(name).unlink(missing_ok=True)
