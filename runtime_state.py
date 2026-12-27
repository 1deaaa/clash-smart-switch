"""本机进程间协调。锁文件保留，避免重建文件时产生两把独立的锁。"""
from __future__ import annotations

import json
import os
import pathlib
import sys
import tempfile
import time
import hashlib
from contextlib import contextmanager

ROOT = pathlib.Path(sys.executable if getattr(sys, "frozen", False) else __file__).resolve().parent
CONFIG_PATH = ROOT / "config.json"
STOP_PATH = ROOT / ".oncall" / "stop"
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


def is_running():
    try:
        with exclusive("monitor"):
            return False
    except BusyError:
        return True


def _file(group, name):
    key = hashlib.sha256(group.encode()).hexdigest()[:24]
    return STATE_DIR / f"{name}-{key}.json"


def pause(group, minutes):
    write_json(_file(group, "pause"), time.time() + minutes * 60 if minutes else 0)


def paused_until(group):
    try:
        until = float(json.loads(_file(group, "pause").read_text(encoding="utf-8")))
        return until if until > time.time() else 0
    except FileNotFoundError:
        return 0


def status(group):
    try:
        return json.loads(_file(group, "status").read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}


def publish(group, result):
    """只持久化少量事件和脱敏后的主机结果，避免记录 URL 参数或响应正文。"""
    current = {k: v for k, v in result.items() if k not in {"nodes", "delays", "history"}}
    current.update(time=time.time(), group=group, sampled=len(result.get("nodes", {})))
    try:
        history = status(group).get("history", [])
    except ValueError:
        history = []
    event = {k: current[k] for k in ("time", "status", "current", "selected", "delay", "error") if k in current}
    current["history"] = [event, *history[:49]]
    write_json(_file(group, "status"), current)
