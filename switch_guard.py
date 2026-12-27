"""根据 Selector 拓扑规划写入，检测并发操作并尽可能恢复已写入的层级。"""
from __future__ import annotations

from collections import deque
from dataclasses import dataclass

from mihomo_client import MihomoError


class SelectionConflict(MihomoError):
    """策略组或用户选择已变，放弃本轮操作。"""


@dataclass(frozen=True)
class Change:
    group: str
    before: str
    after: str


def plan_changes(proxies: dict, root: str, target: str) -> list[Change]:
    """优先选直接成员。仅允许调整本组独占的下级组，避免连带修改其他业务。"""
    parents: dict[str, set[str]] = {}
    for name, item in proxies.items():
        if name == "GLOBAL" and root != "GLOBAL":
            continue
        for child in item.get("all", []):
            parents.setdefault(child, set()).add(name)
    queue = deque([(root, ())])
    visited = set()
    while queue:
        name, path = queue.popleft()
        if name in visited:
            continue
        visited.add(name)
        item = proxies.get(name, {})
        if item.get("type") != "Selector":
            continue
        current = item.get("now", "")
        if current and current not in item.get("all", []):
            continue
        if name != root and not current:
            continue
        for member in item.get("all", []):
            child = proxies.get(member, {})
            step = path if member == current else (*path, Change(name, current, member))
            if member == target and child and "all" not in child:
                if child.get("type", "").casefold() not in {"direct", "reject", "pass", "compatible"}:
                    return list(reversed(step))
            if child.get("type") == "Selector" and parents[member] == {name}:
                queue.append((member, step))
    raise MihomoError(f"{root} 中没有通往 {target} 的独占可写路径")


def _snapshot(proxies: dict, root: str) -> dict:
    """只关注本组可达的路径，忽略探测导致的健康状态变化。"""
    pending, result = [root], {}
    while pending:
        name = pending.pop()
        if name in result:
            continue
        item = proxies.get(name, {})
        members = tuple(item.get("all", ()))
        result[name] = (item.get("type"), item.get("provider-name"), members, item.get("now"))
        pending.extend(members)
    return result


def apply_selection(client, group, target, initial, verify, can_write=lambda: True):
    """调用方持有进程间锁。即使写请求超时也先对账，绝不覆盖外部改选。"""
    changes = plan_changes(initial, group, target)
    if not changes:
        raise SelectionConflict("目标已被选中，未执行写入")
    expected = _snapshot(initial, group)
    completed = []
    success = False

    def check():
        live = client.proxies()
        if not can_write() or _snapshot(live, group) != expected:
            raise SelectionConflict("配置、策略组或手动选择已变化，本轮取消")
        return live

    try:
        for index, change in enumerate(changes):
            live = check()
            if plan_changes(live, group, target) != changes[index:]:
                raise SelectionConflict("下级组引用发生变化")
            previous = expected[change.group]
            expected[change.group] = (*previous[:-1], change.after)
            try:
                client.select(change.group, change.after)
            except Exception:
                actual = _snapshot(client.proxies(), group)
                if actual.get(change.group) == previous:
                    expected[change.group] = previous
                elif actual == expected:
                    completed.append(change)
                raise
            completed.append(change)
        live = check()
        current, _ = client.selector_group_snapshot(group, proxies=live)
        if current != target:
            raise SelectionConflict("切换后实际节点与目标不一致")
        verify()
        check()
        success = True
    finally:
        if not success:
            for change in reversed(completed):
                live = client.proxies()
                if _snapshot(live, group) != expected:
                    raise SelectionConflict("检测到其他改动，已停止恢复，请核对策略组")
                if not change.before:
                    raise SelectionConflict("策略组原来为空，无法自动恢复，请核对选择")
                try:
                    client.select(change.group, change.before)
                except MihomoError as exc:
                    raise SelectionConflict(f"恢复 {change.group} 失败，请核对选择") from exc
                expected[change.group] = (*expected[change.group][:-1], change.before)
                if _snapshot(client.proxies(), group) != expected:
                    raise SelectionConflict("未能确认原选择已恢复")
