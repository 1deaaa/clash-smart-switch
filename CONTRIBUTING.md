# 参与开发

## 如何复现问题

请提供操作系统、Clash Verge Rev / Mihomo 版本、启动方式、预期行为和实际结果。节点异常时，说明是初筛失败、网页复核未通过，还是切换后应用仍沿用旧连接。可以附上脱敏的 `clash_switch.py check --json` 片段。

请勿公开订阅地址、控制密钥、登录态、含令牌的 URL、原始日志或整个配置目录。提交前请检查截图中的节点名、策略组和域名。

## 在本地验证修改

按 [README](README.md) 安装桌面依赖并激活虚拟环境，在项目根目录运行以下命令。测试使用模拟控制器与离屏 Qt，无需运行真实代理或登录网站。

```sh
python -B -m unittest discover -q
python clash_switch.py --help
```

| 修改范围 | 建议验证 |
| --- | --- |
| 站点规则 | 在 `site_rules.py` 维护站点预设。在 `test_site_rules.py` 添加成功和误判用例，包含相对跳转、域名边界或回跳参数。 |
| 切换与恢复 | 用 `test_switch_guard.py` 和 `test_monitor_recovery.py` 验证中途失败、用户手动改选、回滚和订阅变化。 |
| 后台调度 | 在 `test_scheduler.py` 使用模拟时间和请求数，检查暂停、超时与并发。 |
| 界面 | 在 `test_desktop.py` 验证关键操作。布局变化时也请检查小窗口和高缩放下的长节点名。 |

## 构建 Windows 便携版

建议使用标准 64 位 CPython 和独立虚拟环境。在 PowerShell 运行以下命令。

```powershell
python -m venv build/portable-env
.\build\portable-env\Scripts\python.exe -m pip install -r requirements.txt "PyInstaller>=6.12,<7"
.\build\portable-env\Scripts\python.exe build_windows.py
```

构建会运行离屏桌面自检和命令行帮助，在 `dist` 生成 ZIP 与 SHA-256 校验文件。分发前请解压到新的可写目录，确认界面能启动且没有用户配置。可选 Chromium 检查仅支持源码运行。

## 字体

[Outfit](https://github.com/google/fonts/tree/main/ofl/outfit) 和 [Noto Sans SC](https://github.com/google/fonts/tree/main/ofl/notosanssc) 来自 Google Fonts。使用 fontTools 的 `varLib.instancer` 固定字重为 400 和 600，以便在不同系统的 Qt 中保持一致。更新字体时保留 `assets/fonts` 中对应的 OFL 授权文件。
