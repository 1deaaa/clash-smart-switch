# Clash 节点自动切换 | 技术文档

本文档记录本项目使用的 Clash Verge Rev / Mihomo 控制方式、节点切换 API、配置参数和 Linux 部署注意事项。资料核对日期：2026-07-12。

## 1. 版本与控制方式

- 资料核对时的 Clash Verge Rev 版本：`2.5.1`。
- 本机实测内置 Mihomo：`v1.19.25`。
- 节点读取、连通性探测和切换实际由 Mihomo REST API 完成。
- Clash Verge Rev 新版本默认使用本地 IPC 与 Mihomo 通信，外部 TCP 控制器默认可关闭。
- Windows 默认 IPC：`\\.\pipe\verge-mihomo`。
- Linux 常见 IPC：`/tmp/verge/verge-mihomo.sock`。
- 外部控制器示例：`http://127.0.0.1:9097`。只有在 Clash Verge Rev 中开启“外部控制”后才会监听。

本项目的连接优先级：

1. Windows 通常在有 HTTP 控制地址时使用该地址，否则使用命名管道，默认路径为 `\\.\pipe\verge-mihomo`。
2. Linux 使用配置中的 Unix Socket，或自动查找 Clash Verge Service 当前用户 Socket（也兼容 `/tmp/verge/verge-mihomo.sock`）。
3. 自动发现时 Linux 同时有 Socket 和 HTTP 地址时优先使用 Socket，连接失败时可回退到 HTTP。传输错误会触发重新发现和一次重试。

> 注意：Mihomo REST API 是官方接口；Clash Verge Rev 的内部 IPC 路径是当前版本实现细节，官方讨论明确表示不会将内部 IPC 作为面向用户的稳定接口文档。若未来版本改变 IPC 路径，可开启仅监听 `127.0.0.1` 的外部控制器，并填写 `controller_url`。

## 2. 鉴权

Mihomo 配置中的控制密钥：

```yaml
secret: your-secret
```

HTTP 请求头：

```http
Authorization: Bearer your-secret
```

显式指定控制器时请优先通过环境变量 `CLASH_SWITCH_SECRET` 提供密钥。项目不会把密钥写入 `config.json`，而是从本机 Clash Verge Rev 的 `config.yaml` 读取。控制器只接受本机回环地址。Socket、管道与 HTTP 地址只选一项。网页复核需要本机 Mihomo。

## 3. 项目使用的 Mihomo API

### 3.1 查询版本

```http
GET /version
```

典型响应：

```json
{"meta": true, "version": "v1.19.25"}
```

### 3.2 查询运行配置

```http
GET /configs
```

可读取 `mode`、`mixed-port`、`tun.enable` 等实际运行参数。它反映内核当前状态，不应只依赖订阅源文件推断运行状态。

### 3.3 查询策略组与节点

```http
GET /proxies
```

响应主体的 `proxies` 是以名称为键的对象。项目重点使用以下字段：

| 字段 | 含义 |
| --- | --- |
| `type` | 节点或策略组类型，例如 `Selector`、`URLTest`、`VMess` |
| `now` | 策略组当前选中的节点或下级策略组 |
| `all` | 策略组包含的全部成员名称 |
| `alive` | Mihomo 当前记录的存活状态 |
| `history` | 历史延迟记录 |
| `provider-name` | 节点所属代理提供者；内联节点可能没有该字段 |

GUI 只把 `type=Selector` 的对象列为可切换策略组，并从其 `all` 数组提取真实节点。`Selector`、`URLTest`、`Fallback`、`LoadBalance`、`DIRECT` 和 `REJECT` 不作为最终候选节点。

### 3.4 测试指定节点访问目标网址

```http
GET /proxies/{节点名称}/delay?url={网址}&timeout={毫秒}
```

参数：

| 参数 | 必填 | 含义 |
| --- | --- | --- |
| `url` | 是 | 由该节点实际访问的 HTTP/HTTPS 网址 |
| `timeout` | 是 | 单个节点探测超时，单位毫秒 |
| `expected` | 否 | 期望状态码，例如 `200`、`200/204`、`200-299` |

成功响应：

```json
{"delay": 308}
```

节点名称和查询参数必须进行 URL 编码。该接口由 Mihomo 自己通过指定节点发起请求，不要求运行 Python 的进程走系统代理，也不要求开启 TUN。

### 3.5 切换 Selector 策略组

```http
PUT /proxies/{策略组名称}
Content-Type: application/json

{"name": "目标节点名称"}
```

成功返回 HTTP `204`，没有响应主体。切换后可再次调用 `GET /proxies`，确认该组的 `now` 已变为目标节点。

等价 HTTP 示例：

```bash
curl -X PUT \
  -H "Authorization: Bearer YOUR_SECRET" \
  -H "Content-Type: application/json" \
  -d '{"name":"Japan"}' \
  "http://127.0.0.1:9097/proxies/Proxy"
```

组名和节点名必须与 `/proxies` 返回值完全一致，包括空格、符号和大小写。

### 3.6 站点规则与复核

`/delay` 仅用于候选初筛。以 [Mihomo v1.19.25](https://github.com/MetaCubeX/mihomo/blob/v1.19.25/adapter/adapter.go#L156-L263) 为例，内核使用 HEAD，不跟随跳转。即使指定 expected，也不能仅凭返回的延迟确认最终 HTTP 状态。

开启 `advanced_web_probe` 后，当前路径和切换后的路径都会通过本机混合端口或 HTTP 端口额外发起 GET。页面检查最多跟随 6 次跳转，包括 HTTP Location、Refresh 和 HTML meta refresh。跨站必须显式允许，HTTPS 降级、循环、非预期响应、服务端错误或需要用户操作时停止本轮自动切换。网页检查反映 Mihomo 当前规则转发的请求，无法代表其他进程或未经过此入口的连接。

内置 AI Studio、Gemini、ChatGPT、Claude、GitHub、Google、YouTube、Docker Hub 和 Registry 等常用站点规则。AI Studio 会区分登录页、访问资格说明和普通页面。Registry 的 401 只有在 /v2/ 返回预期 Docker Bearer 认证挑战时才代表入口可达。检查通过不代表已登录、能生成内容或能拉取镜像。

在组配置中加入 `site_rules` 即可按小写主机名覆盖预设，数组整体替换。以下字段均可选。

```json
{
  "site_rules": {
    "example.org": {
      "hosts": ["www.example.org"],
      "login_hosts": ["login.example.org"],
      "login_paths": ["/signin"],
      "blocked_paths": ["/unavailable"],
      "blocked_titles": ["Access restricted"],
      "expected": [200],
      "title_contains": "Example"
    },
    "api.example.org": {"json_key": "data"},
    "aistudio.google.com": {"browser": true}
  }
}
```

路径按完整路径段前缀判断，支持 `#/signin`、`#!/signin` 等片段路由，忽略普通锚点和查询参数中的回跳地址。脚本执行后的地址变化需要浏览器复核。标题匹配忽略大小写，JSON 检查顶层字段。认证、拒绝、限流与服务异常优先于 expected。探测网址不要包含令牌、登录参数等私密信息。只使用可信的测试目标和规则。

**可选脚本页面检查**　在程序使用的环境运行 `python -m pip install playwright` 和 `python -m playwright install chromium`。明确配置 `browser: true` 后，程序在独立浏览器上下文中观察主页面导航、页内路由及 `api_hosts` 指定主机的关键接口错误。可以用 `ready_selector` 指定 Playwright 元素选择器。建议只在确实需要执行脚本的网站开启，会增加耗时和资源消耗。

程序不再搜索或复制个人浏览器数据。AI Studio 如需登录后验证，可主动将环境变量 `CLASH_SWITCH_STORAGE_STATE` 指向专用 Playwright 登录态文件。该文件只用于启用浏览器模式的 AI Studio。匿名检查如遇登录页，程序会在独立上下文中用该文件重新访问原网址，保留匿名请求的跳转记录。文件应放在项目以外并限制权限。不要分享该文件。原 Node.js、Camoufox 路径配置已停用。

### 3.7 查询代理提供者

```http
GET /providers/proxies
GET /providers/proxies/{提供者名称}
```

它们用于查询 provider 元数据及节点列表。本项目当前主要使用 `/proxies` 返回的 `provider-name` 展示订阅来源，因为 Clash Verge Rev 将订阅内联到运行配置时，节点可能没有 `provider-name`，GUI 会将其显示为“本地配置”。

## 4. `config.json` 参数

示例：

```json
{
  "test_urls": [
    "https://aistudio.google.com",
    "https://hub.docker.com/",
    "https://github.com/"
  ],
  "interval_seconds": 60,
  "timeout_ms": 5000,
  "failure_threshold": 2,
  "observe_only": true,
  "advanced_web_probe": true,
  "version": 2,
  "site_rules": {},
  "group": "🚀节点选择",
  "candidates": ["节点甲", "节点乙"],
  "controller_url": "",
  "controller_socket": "",
  "controller_pipe": ""
}
```

| 参数 | 类型 | 默认值 | 说明 |
| --- | --- | --- | --- |
| `test_urls` | 字符串数组 | GitHub | 每组 1 到 12 个 HTTP 或 HTTPS 网址 |
| `interval_seconds` | 整数 | 60 | 目标检查间隔，5 到 86400 秒 |
| `timeout_ms` | 整数 | 5000 | 单项目标超时参数，500 到 30000 毫秒 |
| `failure_threshold` | 整数 | 2 | 触发自动切换的连续失败轮数，1 到 20 |
| `advanced_web_probe` | 布尔值 | true | 启用实际网页检查 |
| `site_rules` | 对象 | {} | 按目标主机配置判定条件 |
| `group` | 字符串 | 空 | 要切换的 `Selector` 策略组名称 |
| `candidates` | 字符串数组 | 空 | 只在这些节点中自动选择，空数组表示全组，订阅变化后不会自动扩大指定范围 |
| `controller_url` | 字符串 | 空 | 外部控制地址，例如 `http://127.0.0.1:9097` |
| `controller_socket` | 字符串 | 空 | Linux 自定义 Unix Socket 路径 |
| `controller_pipe` | 字符串 | 空 | Windows 自定义命名管道路径；为空时自动读取 `external-controller-pipe` |

## 5. 自动切换算法

1. 从运行配置读取指定的 Selector，求已选候选和实时成员的交集。组不存在时暂停，避免改动无关策略组。
2. 仅采用本轮成功记录。达到失败阈值后从可写的候选中选择。
3. 获取切换锁，核对选择是否有变化。子组有其他业务组引用时跳过这条路径。
4. 从下往上执行写入，回读顶层实际节点并复核。失败时按相反次序恢复，遇到外部改选就停止恢复。

### 多组与运行模式

`observe_only` 为 true 时只记录当前节点状态。界面和 init 新建的组默认仅观察，旧配置保留自动模式。每组独立设置 `standby_count`（0 至 32，默认 2）和 `manual_hold_minutes`（0 至 1440，默认 30）。后台发现当前节点被外部改选后会暂停该组的自动切换。保存前的配置副本在 `.oncall/previous.json`，停止服务后可复制回项目目录并改名为 `config.json`。

```json
{
  "version": 2,
  "group": "开发工具",
  "observe_only": true,
  "test_urls": ["https://github.com/"],
  "additional_groups": [
    {"group": "容器", "test_urls": ["https://registry-1.docker.io/v2/"], "observe_only": true}
  ]
}
```

附加组使用相同的控制器，其他字段取各自的默认值。手写配置时请为每个组明确指定 observe_only，省略时允许自动切换。后台最多同时检查四组，各组共用八个测速线程。稳定时刷新备用池，每五轮额外抽查五个节点。故障达到阈值后最多初筛 32 个候选，按近期健康和冷却情况优先，同批优先低延迟，最多尝试三次切换。连续异常会延长间隔。

### 桌面操作

- 顶部策略组列表中标有「未保存」的组尚未加入监控。保存新组会追加配置。切换视图不改变实际节点。
- 候选页支持按名称搜索、按来源筛选、按延迟排序。全组测速不改变策略组，已在运行的监控服务仍会独立工作。跟随整组会包含后续订阅新加入的候选。
- 「立即切换」会从已选择的候选中尝试切换。「切换到选中行」仅针对指定候选。手动切换也会在仅观察或暂停状态下生效。
- 站点检查每行一个地址，「诊断网站」可独立运行。概览最多显示 50 条事件。延迟曲线按采样先后排列，断点表示没有成功延迟，悬停查看时间。Ctrl+1 到 Ctrl+4 切换页面，Ctrl+S 保存。后台状态和配置备份保存在项目目录的 `.oncall`。
- 「监控设置」可移除多余监控组。只剩最后一组时，可点击「停止服务」。托盘可用时支持最小化到托盘。

### 无桌面命令

运行 `python clash_switch.py --help`。除 run 外均支持 `--json`。日常管理命令可用 `--group` 指定单组。

| 命令 | 行为 |
| --- | --- |
| `groups` / `init --group 组名` | 列组或创建只观察配置，可用 --controller 或 --socket。init 支持多次 --candidate 和 --url |
| `check` | 不写入策略组的单次检查。成功退出 0，未通过退出 1，操作失败退出 2 |
| `doctor docker` / `doctor github` / `doctor ai` | 检查入口和服务响应，显示匹配的活动连接。省略目标时使用所选组的测试网址 |
| `status` | 查看最近结果、运行状态和暂停到期时间 |
| `pause 30` / `resume` | 暂停自动切换 30 分钟或恢复 |
| `run` | 前台运行监控，与 monitor_service.py 入口相同 |

## 6. TUN、系统代理与节点探测

- 节点探测和切换本身不依赖 TUN，也不依赖系统代理。
- TUN 用于透明接管 Linux 服务器上其他进程的网络流量。
- 系统代理用于让遵循系统代理设置的应用连接 Mihomo 的 `mixed-port`。
- 即使 TUN 和系统代理都关闭，Mihomo 仍能执行 `/delay` 测试和策略组切换。
- 切换策略组只影响引用该策略组的流量链路；不引用该组的规则或入站不会随之改变。

## 7. Linux 后台运行

### 7.1 桌面 GUI 自动启动

完成配置后点击 GUI 的“启动服务”，程序会创建 `$XDG_CONFIG_HOME/systemd/user/clash-verge-node-guard.service`（未设置 `XDG_CONFIG_HOME` 时为 `~/.config/systemd/user/`），并执行等价的用户级启用与启动操作。服务使用启动 GUI 的 Python 解释器和项目绝对路径，因此会继承项目虚拟环境。

该服务会在用户登录后自动启动，能够访问 Clash Verge Rev 同一桌面会话创建的 Unix Socket。GUI 根据本地单实例锁判断运行状态。GUI 中的“停止服务”只停止当前服务，自动启动仍保持启用状态。

用户级服务不能在没有登录该用户时可靠地访问桌面会话的 Mihomo Socket；不建议为这个场景启用 linger。需要在无桌面环境下运行时，使用下面的系统级服务方式，并改为稳定的外部控制器或确保 Socket 权限正确。

### 7.2 前台与系统级服务

前台运行：

```bash
cd /opt/ClashVergeAutoSwitch
.venv/bin/python monitor_service.py
```

建议使用 `systemd` 管理。示例 `/etc/systemd/system/clash-verge-node-guard.service`：

```ini
[Unit]
Description=Clash 节点自动切换 | Clash Auto Failover
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
User=YOUR_USER
WorkingDirectory=/opt/ClashVergeAutoSwitch
ExecStart=/opt/ClashVergeAutoSwitch/.venv/bin/python /opt/ClashVergeAutoSwitch/monitor_service.py
Restart=on-failure
RestartSec=5

[Install]
WantedBy=multi-user.target
```

启用：

```bash
sudo systemctl daemon-reload
sudo systemctl enable --now clash-verge-node-guard.service
systemctl status clash-verge-node-guard.service
journalctl -u clash-verge-node-guard.service -f
```

如果 Clash Verge Rev 由桌面用户会话启动，必须保证守护服务用户有权限访问 Mihomo Unix Socket。可用以下命令确认实际路径和权限：

```bash
ls -l /tmp/verge/verge-mihomo.sock
```

## 8. 常见错误

| 现象 | 原因与处理 |
| --- | --- |
| `无法连接 Mihomo Unix Socket` | Clash 重载期间 Socket 可能短暂消失；程序会重新发现路径并重试，持续失败时检查 Clash 是否运行和服务用户权限 |
| HTTP `401` | `secret` 不一致，检查 Clash 运行配置 |
| HTTP `404` | API 路径或 URL 编码错误 |
| HTTP `400` | 策略组不包含目标节点，或请求 JSON 不正确 |
| 节点全部超时 | 目标网址被节点出口阻断、DNS/证书问题或超时太短 |
| 切换成功但业务流量不变 | 业务规则未引用该 Selector，或业务流量未进入 Mihomo |
| 订阅更新后策略组不存在 | 后台会重新读取 `/proxies`，请在 GUI 和连接列表中核对生效的策略组 |
| 切换订阅后候选名称变化 | 若已保存候选不再匹配，请重新选择并保存 |

## 9. 资料来源

- [Clash Verge Rev 官方仓库](https://github.com/clash-verge-rev/clash-verge-rev)
- [Clash Verge Rev 2.5.1 运行日志实例](https://github.com/clash-verge-rev/clash-verge-rev/issues/7393)
- [Clash Verge Rev 内部 IPC 与外部控制器说明](https://github.com/clash-verge-rev/clash-verge-rev/discussions/6951)
- [Linux Unix Socket 日志与说明](https://github.com/clash-verge-rev/clash-verge-rev/discussions/5272)
- [Mihomo 官方 REST API](https://wiki.metacubex.one/en/api/)
- [Mihomo 通用配置：external-controller](https://wiki.metacubex.one/en/config/general/)
