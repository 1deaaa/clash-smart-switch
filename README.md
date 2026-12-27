# Clash OnCall · 节点守护

Clash Verge Rev / Mihomo 节点守护工具。并行检测你常用的网站，当前节点可用时保持不变，故障时自动切换。支持 Windows 桌面、Linux 后台运行和 Google AI Studio 网页复核。

比如你每天都要访问 GitHub 和 Docker Hub。把这两个网址填入「测试网址」，选好备用节点，Clash OnCall 就会定期检查两站的连通性。哪怕另一个节点快了 50 ms，只要当前节点还能通过检查，后台就会继续用它。

[安装与启动](#安装与启动) · [第一次使用](#第一次使用) · [切换规则](#切换规则) · [技术文档](docs.md)

## 安装与启动

准备 Python 3.10 或更高版本，并启动 Clash Verge Rev。以下命令均在项目目录执行。升级时可以继续用原来的 `clash-auto-switch.pyw`、`config.json` 和 systemd 服务名。

### Windows

在 PowerShell 中运行

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\pythonw.exe app.py
```

以后只需运行最后一行。若启动失败，将 `pythonw.exe` 换成 `python.exe` 查看错误。程序支持 Clash Verge Rev 的本地命名管道，通常无需开启 TCP 控制端口。

### Linux 桌面

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python app.py
```

如果系统缺少 `venv`，Debian / Ubuntu 用户可先安装 `python3-venv`。程序会尝试发现本机 Mihomo 的 Unix Socket。

### Linux 服务器

后台进程不需要图形环境。创建虚拟环境后，安装 PyYAML 即可运行普通网址检测。

```bash
python3 -m venv .venv
.venv/bin/python -m pip install "PyYAML>=6,<7"
```

在项目目录新建 `config.json`。将下面的组名、节点名和 Socket 路径替换为本机实际值。这个示例会自动切换节点。

```json
{
  "group": "开发工具",
  "candidates": ["节点甲", "节点乙"],
  "test_urls": ["https://github.com/"],
  "controller_socket": "/path/to/mihomo.sock",
  "failure_threshold": 2
}
```

用 `.venv/bin/python monitor_service.py` 前台运行。确认日志中的策略组和节点符合预期后，再按[后台部署说明](docs.md#7-linux-后台运行)配置 systemd。运行用户需要能访问控制接口，并能在项目目录写入日志和 PID 文件。

## 第一次使用

1. **选测试网址。** 只填需要同时可用的站点，用英文逗号分隔。默认包含 AI Studio、Docker Hub 和 GitHub。只需普通网页检测时，先移除 `https://aistudio.google.com`，可以保留严格状态判定。
2. **选策略组。** 选择目标应用实际使用的 `Selector`，建议先用直接包含节点的组。点击「测试当前节点」确认结果。
3. **选备用节点。** 点击「查看节点」，可按订阅筛选。「立即测试」会检查整组可选节点，包括未勾选的节点。测试本身不改变选择，已启动的后台服务仍会独立工作。
4. **保存并启动。** 点击「保存配置」和「启动服务」。关闭窗口后，后台仍可继续运行。Linux 桌面在用户级 systemd 可用时会启用登录自启，「停止服务」只停止本次运行。

> **启用 AI Studio 复核前请留意登录数据。** 默认网址包含 AI Studio，严格状态判定默认开启。两者同时启用时，复核可能自动读取本机已有的 Playwright 登录态，或把浏览器 Cookie 和本地存储复制到临时目录。移除该网址即可跳过这项复核。请勿在反馈中上传登录态、控制密钥或未经脱敏的日志。

## 切换规则

| 场景 | 程序行为 |
| --- | --- |
| 日常监控 | 默认每 60 秒开始一轮，最多 8 个线程，单个网址探测超时参数为 5 秒。所有网址通过才算成功，显示其中最大延迟。 |
| 严格状态判定 | 普通网址向内核传入预期状态 2xx 或 3xx，AI Studio 根地址改测 `/welcome` 并指定 2xx。内核返回延迟只代表初筛结果，无法确认最终页面。 |
| AI Studio 复核 | 对当前节点和实际切入的候选额外检查登录接口或网页。识别到登录失效时会暂停本次复核，详见[复核条件](docs.md#36-ai-studio-网页复核)。 |
| 当前节点失败 | 默认失败 1 轮就尝试切换。优先使用 90 秒内的成功记录，没有可用缓存时等待本轮结果。网络容易抖动时可将失败阈值调到 2。 |
| 手动「立即切换」 | 优先使用界面中的近期成功记录，否则并行探测，在有可用候选时尝试切换。 |
| 未勾选节点或订阅变化 | 空选表示使用全组。已选节点缺失或原组消失时，后台可能改用节点更多的组并扩大候选范围。订阅更新后请核对选择。 |

**测速通过，应用仍连不上？** 指定节点测试由 Mihomo 发起。请打开 Clash 的连接列表，重新访问目标，检查新连接命中的规则、策略组和节点。切换后，应用已有的连接可能仍在使用原节点。更多排查方法见[常见错误](docs.md#8-常见错误)。
