# astrbot_plugin_hermes_api

在 QQ、微信、Telegram 等 AstrBot 聊天窗口使用 Hermes Agent 1.0.8+。插件用 aiohttp 直连原生 Gateway API Server，支持命名 Profile、会话切换、工具进度、交互审批、澄清、纠偏与中断。MIT 许可。

> **先设置白名单。** Gateway 可以执行终端命令并访问文件。默认 `allowed_users` 为空时，任何能联系机器人的用户都能发起任务、查看当前窗口历史和删除本窗口会话。群聊的消息和工具预览对群成员可见。建议先在专用私聊测试。

## 开启 Hermes Gateway

先确保 Hermes 已配置可用的模型和原生工具审批策略。以下操作在运行 Hermes 的账户下执行，已有服务请按部署方式安排配置生效时间，避免重复启动。参考 [Hermes API Server 官方指南](https://hermesagent.com/docs/user-guide/features/api-server)。

1. 找到 Hermes 配置根目录。有自定义 `HERMES_HOME` 时以其为准。Linux 通常是 `~/.hermes`，Windows 原生安装常见于 `%LOCALAPPDATA%\hermes` 或 `%USERPROFILE%\.hermes`。WSL 在发行版内按 Linux 处理。确认编辑的是 Gateway 实际使用的目录。

   Windows PowerShell 示例

   ```powershell
   $root = if ($env:HERMES_HOME) { $env:HERMES_HOME } elseif (Test-Path "$env:LOCALAPPDATA\hermes\config.yaml") { "$env:LOCALAPPDATA\hermes" } else { "$HOME\.hermes" }
   notepad "$root\.env"
   ```

   Linux 示例

   ```bash
   root="${HERMES_HOME:-$HOME/.hermes}"
   nano "$root/.env"
   ```

2. 在现有 `.env` 合并下面的变量。用密码管理器生成独立随机密钥替换占位内容，建议至少 32 个随机字符。不要将密钥发到聊天或提交到 Git。

   ```dotenv
   API_SERVER_ENABLED=true
   API_SERVER_HOST=127.0.0.1
   API_SERVER_PORT=8642
   API_SERVER_KEY=<替换为独立随机密钥>
   ```

3. 使用多个 Profile 时，先在 Hermes 中创建并配置目标 Profile。例如已存在 `atri` 时，在默认根目录的 `config.yaml` 合并以下设置，并在 `profiles/atri/.env` 配置它自己的 `API_SERVER_KEY`。每个命名 Profile 使用独立密钥，共享一个监听端口。

   ```yaml
   gateway:
     multiplex_profiles: true
   ```

4. 两个平台均可在终端执行 `hermes gateway` 前台启动一个尚未启动的网关。已托管的服务由其管理器加载配置。确认监听正常后，在插件中配置根地址和目标 Profile 的密钥。默认 Profile 留空，命名 Profile 填 `atri` 即可访问 `/p/atri/...`。每份插件配置选择一个目标，更换目标后会话注册表独立。

## 安装与配置

使用 AstrBot 4.x 和 Python 3.10+。从 [GitHub Releases](https://github.com/Shad0L/astrbot_plugin_hermes_api/releases/latest) 下载插件 ZIP，在 AstrBot 插件管理页上传，或将源码放到 `data/plugins/astrbot_plugin_hermes_api/`，确保其中直接包含 `main.py` 和 `metadata.yaml`。依赖见 `requirements.txt`。通过插件配置页填写参数，确认 AstrBot 的指令唤醒前缀包含 `/`，随后发送 `/hermes health`。

容器中的 127.0.0.1 指向容器自身。跨主机优先使用可信隧道或受控 HTTPS 反向代理，保留 Authorization 和 Last-Event-ID 请求头，关闭 SSE 缓冲。不要把网关直接暴露到公网。

| 项目 | 默认值 | 用途 |
| --- | --- | --- |
| api_base_url | http://127.0.0.1:8642 | 根地址，不附加 /v1 和 Profile 路径 |
| profile | 空 | 单个命名 Profile |
| api_key | 空 | 对应 Profile 的 API_SERVER_KEY，必填 |
| allowed_users | [] | 发送者 ID 字符串列表，非空时限制所有入口。不同平台可能有相同 ID |
| quick_prefix | `>` | 启动任务的前缀，空值关闭 |
| auto_create_session | true | 首个任务自动新建会话 |
| steer_on_busy | false | 忙时将新任务文本转成纠偏 |
| request_timeout | 30 | 普通请求总超时、SSE 建连超时，秒 |
| approval_timeout | 120 | 本地交互等待上限，秒，受服务端截止时间约束 |
| progress_enabled | true | 工具进度和空闲心跳，关闭后仍推送交互与终态 |
| progress_interval | 8 | 工具步骤合并间隔，秒 |
| idle_heartbeat | 60 | 空闲心跳间隔，秒，0 关闭 |
| max_reply_length | 1500 | 每段字符上限，优先在换行处分割 |

## 聊天速查

| 输入 | 效果 |
| --- | --- |
| `/hermes help`、`/hermes health` | 查看帮助、验证鉴权并列出模型 |
| `/hermes new 旅行计划` | 创建并切换会话，标题可省略 |
| `/hermes list`、`/hermes sw 2` | 查看本窗口登记的会话，按 1 起始的序号切换 |
| `/hermes del 2` | 删除对应远端会话及本地记录，执行前核对序号 |
| `/hermes history 10` | 读取当前会话消息，默认 10 条，顺序遵循服务端 |
| `> 帮我整理行程` | 在当前会话启动任务 |
| `/hermes status` | 查看会话、运行状态与待交互数 |
| `/hermes steer 改为三天` | 向当前任务补充指示 |
| `/hermes abort` | 请求中断，等待服务端终态 |

运行期间不能新建、切换或删除会话。只有发起人或白名单成员能控制当前运行和回复交互。要避免误批，请使用提示中的编号，如 `1 y`。同类型存在多个可选请求时必须带编号。仅匹配服务端允许的选项。

| 范围 | 逐字匹配的口令 |
| --- | --- |
| 仅本次 | y、yes、确认、once |
| 整个会话 | s、session、会话 |
| 永久 | a、always、永久 |
| 拒绝 | n、no、拒绝、deny |

**谨慎选择永久授权。** 审批超时自动尝试 deny 并通知结果。澄清使用 `r 蓝色` 或 `2 r 蓝色`，超时清理本地等待项，不代用户回答。等待期间暂停心跳。普通聊天和其他插件指令放行。

## 实现与排障

```mermaid
flowchart LR
  Chat[QQ / 微信 / Telegram] <--> A[main.py · AstrBot]
  A <--> S[service.py · 窗口与任务调度]
  S <--> DB[state_store.py · 原子 JSON]
  S <--> P[progress_tracker.py · 节流与心跳]
  S <--> I[interaction_manager.py · 交互与超时]
  S <--> C[api_client.py · aiohttp]
  I --> C
  C <-->|HTTP / SSE| G[Hermes Gateway]
```

插件按网关地址、Profile 和 unified_msg_origin 隔离本地会话，只使用自己创建的会话 ID。默认存储在 AstrBot 的 `data/plugin_data/astrbot_plugin_hermes_api/<地址摘要>/state.json`。标题、窗口和会话 ID 以明文持久化，请限制目录访问权限。单进程使用，避免多实例共享同一文件。交互队列与运行状态仅驻留内存，卸载会关闭本地连接和计时器，远端任务可能继续运行。计划卸载时可先请求中断。

- 401 检查目标 Profile 的 .env 与插件配置。404 检查资源是否存在、目标是否启用以及 multiplex_profiles。
- 409 的过期请求会清理，通道占用时用 `/hermes new`。429 等待服务端并发额度恢复。
- SSE 未收到终态即断开时，按 1、2、4 秒退避，携带最后成功解析的 Last-Event-ID。重连耗尽后检查网关和历史，避免重复执行任务。普通写请求不自动重试。

开发、测试与打包见 [CONTRIBUTING.md](https://github.com/Shad0L/astrbot_plugin_hermes_api/blob/main/CONTRIBUTING.md)。
