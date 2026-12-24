# astrbot_plugin_hermes_api

在 QQ、微信、Telegram 等 AstrBot 聊天窗口使用 Hermes Agent 1.0.8+。插件用 aiohttp 直连原生 Gateway API Server，支持命名 Profile、会话切换、工具进度、交互审批、澄清、纠偏与中断。MIT 许可。

> **先设置白名单。** Gateway 可以执行终端命令并访问文件。默认 `allowed_users` 为空时，任何能联系机器人的用户都能发起任务、查看和删除本窗口会话。外部历史查询默认关闭。开启 `allow_read_external_sessions` 后，授权用户还可查询同一 Profile 下其他窗口、CLI 和其他渠道的聊天记录。查询结果会进入 AstrBot 所用模型的上下文，群聊回复对群成员可见。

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
| enable_llm_tools | true | 注册五个 LLM 工具，待交互时向模型提供摘要。关闭后仍可使用固定命令和精确口令 |
| llm_tool_mode | explicit_only | 默认要求本轮提及 Hermes。设为 `proactive` 可主动委派终端、文件、代码和多步任务 |
| model_aliases | `{}` | JSON 字符串，如 `{"gemini":"google/gemini-2.5-pro","fast":"google:gemini-flash"}`。冒号前为 provider，斜杠保留在模型 ID 中 |
| allow_read_external_sessions | false | 默认仅能读取本窗口已登记会话。开启后允许只读查询同 Profile 的会话列表和历史 |
| history_max_chars | 4000 | 历史文本字符上限，超限优先保留最近的完整消息，并标出截断 |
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
| `/hermes model`、`/hermes model gemini`、`/hermes model reset` | 查看、切换或清除本窗口的模型覆盖，下次任务生效 |
| `/approve [编号] [once或session或always]`、`/deny [编号]` | 默认只同意本次，或拒绝指定审批 |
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

### 自然语言调用

在支持工具调用的 AstrBot 对话中，可以说“用 Hermes 帮我检查代码”或“把 Hermes 模型改成 gemini”。开启外部历史查询后，还可以说“查看 Hermes 最近的 CLI 会话”。任务提交后会立即回执，进度和结果直接推送到原窗口。模型选择依次匹配简称、完整 ID、忽略大小写的唯一子串，出现多个候选时保持原设置。

有待交互时，`hermes_respond` 会核对本轮用户原文、可见编号和当前仍在等待的请求。主动模式只放宽任务委派条件，审批规则保持一致。

| 意图 | 可用表达 | 限制 |
| --- | --- | --- |
| 仅本次 | “好的，同意”“可以，执行吧”“没问题，继续” | 单独说“可以”“嗯”或仅仅提问不会批准 |
| 整个会话 | “这次会话都允许”“我同意本次会话” | 需要同时明确授权和会话范围 |
| 永久授权 | “永久同意”“永久允许”“always” | 仅可另带前置编号和末尾标点。“以后都不用问我了”会要求再次确认 |
| 拒绝 | “我不同意这个操作”“别执行”“算了，别跑了” | “要拒绝吗？”等问题不会提交 |
| 澄清 | “蓝色”“选蓝色就行”“回复 蓝色” | 去掉编号和可选的“回复”前缀后，回答必须与原文一致 |

同类请求有多个时请在开头写明编号并用空格分隔，例如“#2 可以，执行吧”或“1 回复 蓝色”。模型不能替用户选编号或批量批准。自然语言入口依赖 AstrBot 触发 LLM 和工具调用，未触发时可使用上述固定命令和精确口令。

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

插件按网关地址、Profile 和 unified_msg_origin 隔离本地会话。只有本窗口由插件创建的会话可以切换、写入和删除。外部查询不会登记会话或改变当前会话。默认存储在 AstrBot 的 `data/plugin_data/astrbot_plugin_hermes_api/<地址摘要>/state.json`。标题、窗口、会话 ID 和模型设置以明文持久化，请限制目录访问权限。单进程使用，避免多实例共享同一文件。交互队列与运行状态仅驻留内存，卸载会关闭本地连接和计时器，远端任务可能继续运行。计划卸载时可先请求中断。

- 401 检查目标 Profile 的 .env 与插件配置。404 检查资源是否存在、目标是否启用以及 multiplex_profiles。
- 409 的过期请求会清理，通道占用时用 `/hermes new`。429 等待服务端并发额度恢复。
- SSE 未收到终态即断开时，按 1、2、4 秒退避，携带最后成功解析的 Last-Event-ID。重连耗尽后检查网关和历史，避免重复执行任务。普通写请求不自动重试。

开发、测试与打包见 [CONTRIBUTING.md](https://github.com/Shad0L/astrbot_plugin_hermes_api/blob/main/CONTRIBUTING.md)。
