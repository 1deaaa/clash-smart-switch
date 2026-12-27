"""无桌面环境使用的入口，诊断与单次检查绝不写策略组。"""
from __future__ import annotations

import argparse
import json
import sys
from dataclasses import replace

from mihomo_client import ControllerSettings, MihomoClient, MihomoError
from monitor_service import Monitor, check_websites
from runtime_state import CONFIG_PATH, is_running, pause, paused_until, status
from settings import MonitorConfig
from site_rules import TARGETS, host_of, rule_for

DIAGNOSTICS = {
    "docker": [TARGETS["Docker Registry"], TARGETS["Docker Hub"]],
    "github": [TARGETS["GitHub"], "https://api.github.com/"],
    "ai": [TARGETS["Google AI Studio"]],
}


def client_for(config):
    return MihomoClient(ControllerSettings(url=config.controller_url, socket_path=config.controller_socket,
                                          pipe_path=config.controller_pipe))


def diagnose(client, config, target="configured"):
    urls = DIAGNOSTICS.get(target, config.test_urls)
    cfg = replace(config, test_urls=urls, advanced_web_probe=True)
    result = {"version": client.version(), "port": client.proxy_port(), "connections": []}
    result["checks"] = check_websites(client, cfg)
    hosts = {host_of(url) for url in urls}
    if target == "docker":
        hosts.add("auth.docker.io")
        result["note"] = "入口认证挑战只代表可达。拉取失败请核对 Docker daemon、构建器的代理和认证服务。"
    if target == "github":
        hosts.update({"release-assets.githubusercontent.com", "objects.githubusercontent.com"})
        result["note"] = "首页和 API 通过后，仍需分别确认下载地址、仓库权限及 SSH 路径。"
    for host in list(hosts):
        hosts.update(rule_for(host, cfg.site_rules).api_hosts)
    try:
        connections = client.request("GET", "/connections").get("connections") or []
    except MihomoError:
        result["note"] = result.get("note", "") + "无法读取活动连接。"
        return result
    seen = set()
    for conn in connections:
        host = str(conn.get("metadata", {}).get("host", "")).lower().rstrip(".")
        if host not in hosts:
            continue
        key = (host, tuple(conn.get("chains") or ()), conn.get("rule"))
        if key not in seen:
            result["connections"].append({"host": host, "chains": list(key[1]), "rule": key[2]})
            seen.add(key)
    if not seen:
        result["note"] = result.get("note", "") + "未观测到匹配的活动连接，无法确认应用路径。"
    return result


def summary(config):
    record = status(config.group)
    record.pop("history", None)
    return {**record, "group": config.group, "observe_only": config.observe_only,
            "paused_until": paused_until(config.group), "running": is_running()}


def parser():
    command = argparse.ArgumentParser(description="Clash 节点自动切换 | Clash Auto Failover")
    commands = command.add_subparsers(dest="command", required=True)
    for name, help_text in (
        ("init", "生成只观察的初始配置"), ("groups", "列出可选策略组"),
        ("status", "查看后台状态"), ("check", "仅检查，不切换"), ("doctor", "诊断网站和活动连接"),
        ("pause", "暂时停止自动切换"), ("resume", "取消暂停"), ("run", "前台运行监控"),
    ):
        sub = commands.add_parser(name, help=help_text)
        if name == "run":
            continue
        sub.add_argument("--json", action="store_true", help="输出 JSON")
        sub.add_argument("--group", required=name == "init", help="指定策略组")
        if name in ("groups", "init"):
            source = sub.add_mutually_exclusive_group()
            source.add_argument("--controller", help="本机 HTTP 控制器")
            source.add_argument("--socket", help="Unix Socket")
        if name == "init":
            sub.add_argument("--url", action="append", help="测试网址，可重复")
            sub.add_argument("--candidate", action="append", help="候选名称，可重复")
        if name == "check":
            sub.add_argument("--dry-run", action="store_true", help="兼容选项，单次检查始终只读")
        if name == "doctor":
            sub.add_argument("target", choices=["configured", *DIAGNOSTICS], nargs="?", default="configured")
        if name == "pause":
            sub.add_argument("minutes", type=int, nargs="?", default=30)
    return command


def execute(args):
    config = MonitorConfig.load()
    if args.command in ("init", "groups"):
        if args.controller or args.socket:
            config.controller_url = args.controller or ""
            config.controller_socket = args.socket or ""
            config.controller_pipe = ""
        if args.command == "groups":
            graph = client_for(config).selector_groups()
            return [{"group": name, "current": g.get("now"), "members": g.get("all", [])}
                    for name, g in graph.items() if not args.group or name == args.group]
        if CONFIG_PATH.exists():
            raise ValueError("配置已存在，未覆盖")
        config.group = args.group
        config.candidates = args.candidate or []
        config.test_urls = args.url or config.test_urls
        config.save()
        return [{"group": args.group, "observe_only": True, "status": "已创建 config.json"}]

    profiles = [p for p in config.profiles() if not args.group or p.group == args.group]
    if not profiles or (not profiles[0].group and args.command != "doctor"):
        raise ValueError("未找到配置组，请先运行 init 或核对 --group")
    if args.command == "doctor":
        cfg = profiles[0]
        return [diagnose(client_for(cfg), cfg, args.target)]
    output = []
    for cfg in profiles:
        if args.command == "check":
            report = Monitor(cfg).check_once(allow_switch=False)
            report.pop("nodes", None)
            report.pop("delays", None)
            output.append({"group": cfg.group, **report})
        else:
            if args.command == "pause":
                if not 1 <= args.minutes <= 1440:
                    raise ValueError("暂停时长应为 1 至 1440 分钟")
                pause(cfg.group, args.minutes)
            elif args.command == "resume":
                pause(cfg.group, 0)
            output.append(summary(cfg))
    return output


def main(argv=None):
    args = parser().parse_args(argv)
    if args.command == "run":
        from monitor_service import main as service
        service()
        return 0
    try:
        data = execute(args)
    except (ValueError, OSError, RuntimeError) as exc:
        if args.json:
            print(json.dumps({"error": str(exc)}, ensure_ascii=False))
        else:
            print(f"操作失败：{exc}", file=sys.stderr)
        return 2
    if args.json:
        print(json.dumps(data, ensure_ascii=False))
    else:
        for entry in data:
            print("  ".join(f"{key}={value}" for key, value in entry.items() if key != "checks"))
            for site, result in entry.get("checks", {}).items():
                print(f"  {site}  {result['message']}")
    if args.command == "check" and any(x.get("status") != "ok" for x in data):
        return 1
    if args.command == "doctor" and any(item["kind"] != "ok" for item in data[0]["checks"].values()):
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
