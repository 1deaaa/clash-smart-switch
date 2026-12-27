"""配置版本与迁移。第一组保留旧配置的字段布局，其余组只保存各自的监控策略。"""
from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field, replace

from runtime_state import CONFIG_PATH, STATE_DIR, exclusive, write_json
from site_rules import host_of, rule_for

CONNECTION = {"controller_url", "controller_pipe", "controller_socket"}
GLOBAL = CONNECTION | {"additional_groups", "version"}


@dataclass(slots=True)
class MonitorConfig:
    version: int = 2
    group: str = ""
    candidates: list[str] = field(default_factory=list)
    test_urls: list[str] = field(default_factory=lambda: ["https://github.com/"])
    interval_seconds: int = 60
    timeout_ms: int = 5000
    failure_threshold: int = 2
    advanced_web_probe: bool = True
    observe_only: bool = False
    standby_count: int = 2
    manual_hold_minutes: int = 30
    site_rules: dict = field(default_factory=dict)
    controller_url: str = ""
    controller_socket: str = ""
    controller_pipe: str = ""
    additional_groups: list[dict] = field(default_factory=list)

    @classmethod
    def from_dict(cls, data):
        if not isinstance(data, dict):
            raise ValueError("配置根节点必须是对象")
        data = data.copy()
        if data.get("version", 1) not in (1, 2):
            raise ValueError("配置版本不受支持")
        if data.get("version", 1) == 1:
            data["version"] = 2
            data.pop("allowed_redirect_hosts", None)
            data.pop("blocked_url_keywords", None)
            data.setdefault("failure_threshold", 1)
        if set(data) - set(cls.__dataclass_fields__):
            raise ValueError("存在未知配置字段，请对照配置文档检查")
        cfg = cls(**data)
        cfg.validate()
        return cfg

    @classmethod
    def load(cls):
        if not CONFIG_PATH.exists():
            return cls(observe_only=True)
        return cls.from_dict(json.loads(CONFIG_PATH.read_text(encoding="utf-8-sig")))

    def profiles(self):
        yield replace(self, additional_groups=[])
        for data in self.additional_groups:
            if not isinstance(data, dict) or set(data) & GLOBAL or set(data) - set(self.__dataclass_fields__):
                raise ValueError("附加组只能指定组名、候选和探测策略")
            yield MonitorConfig(**data, **{key: getattr(self, key) for key in CONNECTION})

    @classmethod
    def combine(cls, profiles):
        extra = [{k: v for k, v in asdict(p).items() if k not in GLOBAL} for p in profiles[1:]]
        return replace(profiles[0], additional_groups=extra)

    def validate(self):
        if not isinstance(self.additional_groups, list):
            raise ValueError("additional_groups 必须是数组")
        groups = set()
        for cfg in self.profiles():
            cfg.validate_group()
            if cfg.group in groups:
                raise ValueError("同一个策略组只能配置一次")
            groups.add(cfg.group)

    def validate_group(self):
        if not isinstance(self.group, str) or not self.group.strip():
            raise ValueError("请指定策略组")
        if any(not isinstance(getattr(self, key), str) for key in CONNECTION):
            raise ValueError("控制地址应为字符串")
        if sum(bool(getattr(self, key)) for key in CONNECTION) > 1:
            raise ValueError("请只指定一个控制接口")
        for key, low, high in [
            ("interval_seconds", 5, 86400), ("timeout_ms", 500, 30000),
            ("failure_threshold", 1, 20), ("standby_count", 0, 32), ("manual_hold_minutes", 0, 1440),
        ]:
            value = getattr(self, key)
            if type(value) is not int or not low <= value <= high:
                raise ValueError(f"{key} 需要是 {low} 到 {high} 的整数")
        if type(self.advanced_web_probe) is not bool or type(self.observe_only) is not bool:
            raise ValueError("观察模式与网页复核必须填写布尔值")
        for values in (self.test_urls, self.candidates):
            if not isinstance(values, list) or any(not isinstance(v, str) or not v.strip() for v in values):
                raise ValueError("测试网址与候选需要填写字符串数组")
        if not 1 <= len(self.test_urls) <= 12:
            raise ValueError("每组需要 1 到 12 个测试网址")
        for url in self.test_urls:
            host_of(url)
        if not isinstance(self.site_rules, dict):
            raise ValueError("site_rules 必须是按主机名索引的对象")
        for host in self.site_rules:
            if host_of("https://" + host) != host:
                raise ValueError("规则键只填写小写主机名")
            rule_for(host, self.site_rules)

    def save(self):
        self.validate()
        with exclusive("config"):
            if CONFIG_PATH.exists():
                old = json.loads(CONFIG_PATH.read_text(encoding="utf-8-sig"))
                write_json(STATE_DIR / "previous.json", old)
            write_json(CONFIG_PATH, asdict(self))
