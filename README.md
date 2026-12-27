# Clash 节点自动切换 | Clash Auto Failover

Clash Verge Rev / Mihomo 节点守护工具。并行检测你常用的网站，当前节点可用时保持不变，故障时自动切换。支持 Windows 桌面、Linux 后台运行和 Google AI Studio 网页复核。

比如你每天都要访问 GitHub 和 Docker Hub。把这两个网址填入「测试网址」，选好备用节点，程序就会定期检查两站的连通性。哪怕另一个节点快了 50 ms，只要当前节点还能通过检查，后台就会继续用它。

[安装与启动](#安装与启动) · [第一次使用](#第一次使用) · [切换规则](#切换规则) · [技术文档](docs.md) · [参与开发与打包](CONTRIBUTING.md)

![运行概览，使用模拟数据](assets/overview.png)

## 安装与启动

桌面程序内置 [Noto Sans SC](assets/fonts/NotoSansSC-OFL.txt) 和 [Outfit](assets/fonts/Outfit-OFL.txt)，Windows 与 Linux 均无需单独安装字体。

源码运行请准备 Python 3.10 或更高版本，并启动 Clash Verge Rev 或本机 Mihomo。以下命令均在项目目录执行。升级时可以继续用原来的 `clash-auto-switch.pyw`、`config.json` 和 systemd 服务名。

### Windows

**便携版**　解压完整的 `Clash-Auto-Failover-Windows.zip` 后，在可写目录双击 `Clash-Auto-Failover.exe`，命令行入口是 `clash_switch.exe`。请保留同目录的 `_internal`。便携版支持 HTTP 和 HTML 检查，需要执行 JavaScript 时请使用源码版并安装可选的 Playwright。

**源码版**　在 PowerShell 中运行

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

用命令行选择组并先做只读检查。请替换示例组名。没有 Clash Verge Rev 时，可在 `groups` 和 `init` 后分别加上 `--controller http://127.0.0.1:9090`，通过环境变量 `CLASH_SWITCH_SECRET` 提供控制密钥。

```bash
.venv/bin/python clash_switch.py groups
.venv/bin/python clash_switch.py init --group "开发工具" --url https://github.com/
.venv/bin/python clash_switch.py check --json
.venv/bin/python clash_switch.py doctor docker
.venv/bin/python clash_switch.py run
```

`init` 不覆盖已有配置。新配置默认只观察，确认选择后在 `config.json` 将 `observe_only` 改为 `false` 启用自动切换。后台支持热加载。更多命令与[部署说明](docs.md#7-linux-后台运行)见技术文档。

## 第一次使用

1. 在顶部选择一个包含实际节点的 `Selector`。在「运行概览」检查当前节点，确认该组确实服务于目标应用。
2. 进入「站点检查」，每行填写一个网址，或从下拉列表添加常用目标。点击「诊断网站」查看响应、跳转和当前活动连接。
3. 在「候选节点」点击「全组测速」。默认跟随整组，如需限制范围，请关闭「跟随整组」，再按名称或订阅来源筛选勾选。
4. 在「监控设置」调整阈值。新组默认仅观察，取消勾选后才会自动切换。保存并启动服务。需要同时守护另一个组时，选择新组并保存，原组仍在监控。
5. 开会或下载前可在概览中「暂停切换」。关闭窗口不停止服务。Linux 桌面在用户级 systemd 可用时会启用登录自启，可在「监控设置」取消。

> **升级提示**　默认使用无凭据请求，已移除个人浏览器配置自动查找和复制。原来的全局跳转白名单和关键词不再生效，请按[站点规则](docs.md)分别配置。旧版 Node.js 浏览器探测已改为可选的 Python Playwright。原 `oncall.py` 命令仍可使用。

## 切换规则

| 场景 | 程序行为 |
| --- | --- |
| 日常监控 | 默认每 60 秒一轮。自动模式通常复测 2 个备用节点，每 5 轮再抽查 5 个。进程内最多 8 个并发测速任务。所有网址通过才算成功，显示其中最大延迟。 |
| 节点初筛 | 通过 Mihomo 指定节点检测目标。延迟值仅代表初筛，不保证最终页面可用。 |
| 网页复核 | 检查当前代理路径的响应、跳转、标题或接口结果。登录、授权、人机验证、限流和访问受限时暂停轮换。 |
| 当前节点失败 | 新配置默认连续失败 2 轮就尝试切换。仅使用本轮探测成功的候选，切换后从顶层组核实实际节点。旧版已保存的阈值继续生效。升级前请先停止旧版服务。 |
| 手动「立即切换」 | 并行复测已选候选，在有可用候选时尝试切换。 |
| 未勾选节点或订阅变化 | 界面需至少选一个节点。旧配置中的空数组仍表示使用全组。订阅变化时只用仍在原组的已选候选，组消失则暂停。 |

**测速通过，应用仍连不上？** 指定节点测试由 Mihomo 发起。请打开 Clash 的连接列表，重新访问目标，检查新连接命中的规则、策略组和节点。切换后，应用已有的连接可能仍在使用原节点。更多排查方法见[常见错误](docs.md#8-常见错误)。
