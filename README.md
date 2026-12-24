# Hermes Gateway (`astrbot_plugin_hermes_api`)







基于 `aiohttp` 直连 **Hermes Agent 1.0.8+ 原生 Gateway API Server** 的 AstrBot 插件。让你在 AstrBot 接入的任意聊天平台上，直接驱动 Hermes 执行任务、管理多会话、追踪实时进度，并完成审批、澄清与运行中纠偏。

## 核心特性

- **原生 Gateway 直连与多 Profile 路由**：通过 Bearer 鉴权直连 `/v1/*` 与 `/api/sessions` 接口，原生支持 `gateway.multiplex_profiles`（自动路由至 `/p/<profile>`）。
- **双入口交互体验**：既支持 `/hermes` 指令组与 `>` 快捷前缀，也内置 5 个 AstrBot LLM 工具，可直接用自然语言委派任务、查询进度或切换模型。
- **实时 SSE 进度与断点续传**：自动合并高频工具进度并支持空闲心跳；SSE 断线后携带 `Last-Event-ID` 自动退避重连（1s / 2s / 4s）并按序号去重。
- **严谨的审批与澄清闭环**：支持单次 / 会话 / 永久授权与拒绝，以及多待办编号区分；自然语言调用时强制校验用户原文意图与可见编号，防止模型代选或静默放大权限。
- **安全与隔离设计**：按网关地址摘要、Profile 与聊天窗口（`unified_msg_origin`）三重隔离会话状态；回复前自动脱敏 API Key 与常见敏感凭证字段，传输层禁用重定向与 Cookie Jar。

> [!WARNING]
> **部署前请务必配置白名单**
> - `allowed_users` 默认为空列表 `[]`，**留空时所有能触达机器人的用户均可发起任务、查看及删除会话**。在群聊或公开环境中，请务必先填写允许使用的发送者 ID。
> - `api_key` 具备目标 Profile 的调用权限，请勿在截图或日志中泄露。
> - `allow_read_external_sessions` 默认关闭，仅在确认需要跨会话只读查询同 Profile 下其他历史记录时再开启。

---

## 快速开始

### 环境要求

- **AstrBot**：4.x
- **Python**：3.10 及以上（运行依赖仅 `aiohttp>=3.9,<4`）
- **Hermes Agent**：1.0.8 及以上（需启用原生 Gateway API Server）

### 第 1 步：开启 Hermes Gateway API Server

在 Hermes 宿主机上编辑 `$HERMES_HOME/.env`，添加或合并以下配置：

```env
API_SERVER_ENABLED=true
API_SERVER_HOST=127.0.0.1
API_SERVER_PORT=8642
API_SERVER_KEY=替换为你的强随机密钥
```

**如需启用多 Profile（Multiplex Profiles）：**

1. 在 Hermes 的 `config.yaml` 中开启多 Profile 复用：

   ```yaml
   gateway:
     multiplex_profiles: true
   ```

2. 为目标 Profile 单独配置密钥：编辑 `$HERMES_HOME/profiles/<profile_name>/.env`，设置独立的 `API_SERVER_KEY`。

> [!TIP]
> 在 Windows PowerShell 中，`$HERMES_HOME` 通常位于 `$env:LOCALAPPDATA\hermes` 或自定义目录；在 Linux / macOS 中通常位于 `~/.hermes`。修改完成后请重启 Hermes Gateway 使配置生效。

### 第 2 步：安装插件

任选以下一种方式安装：

1. **AstrBot 官方插件源（推荐）**：在 AstrBot 管理后台进入「插件市场」，搜索 `Hermes Gateway` 或 `astrbot_plugin_hermes_api` 直接安装。
2. **WebUI 上传 ZIP**：前往 [GitHub Releases](https://www.google.com/search?q=https%3A%2F%2Fgithub.com%2FShad0L%2Fastrbot_plugin_hermes_api%2Freleases) 下载最新 ZIP 包，在 AstrBot 管理后台的插件管理页手动上传安装。
3. **手动部署**：将仓库克隆或解压至 AstrBot 插件目录，然后重启 AstrBot：

   ```bash
   git clone https://github.com/Shad0L/astrbot_plugin_hermes_api.git data/plugins/astrbot_plugin_hermes_api
   ```

### 第 3 步：完成最小配置

在 AstrBot 插件配置页中，先填写以下 4 项核心配置即可跑通：

| 配置项 | 推荐值 / 示例 | 说明 |
| :--- | :--- | :--- |
| `api_base_url` | `http://127.0.0.1:8642` | Gateway 根地址，**不要**包含 `/v1` 或 `/p/<profile>` |
| `profile` | 留空或填 Profile 名 | 使用默认 Profile 请留空；多 Profile 时填目标名称 |
| `api_key` | `<目标 Profile 的 API_SERVER_KEY>` | 与所选 Profile 对应的鉴权密钥 |
| `allowed_users` | `["你的发送者ID"]` | 强烈建议立即配置，防止未授权调用 |

配置保存后，在聊天窗口发送 `/hermes health` 验证连通性。

---

## 使用指南

### 1. 快捷入口（日常推荐）

插件注册了高优先级快捷过滤器（`ShortcutFilter`），普通聊天与其他插件指令不受影响：

- **快捷发任务**：以 `>`（由 `quick_prefix` 控制）开头直接向 Hermes 下发任务，例如：
  ```text
  > 帮我整理今天的工作日志并检查待办事项
  ```
- **审批快捷口令（逐字匹配）**：当 Hermes 触发敏感操作审批时，直接发送以下任意口令即可响应（多条待审批项可在口令前加编号，或使用 `/approve` / `/deny`）：

| 授权级别 | 支持的逐字口令 | 作用 |
| :--- | :--- | :--- |
| `once` | `y`、`yes`、`确认`、`once` | 仅本次允许 |
| `session` | `s`、`session`、`会话` | 当前会话内允许 |
| `always` | `a`、`always`、`永久` | 永久允许 |
| `deny` | `n`、`no`、`拒绝`、`deny` | 拒绝本次操作 |

- **澄清快捷回复**：当 Hermes 发起提问（Clarify）时，使用 `r <回答>` 回复当前待澄清项；存在多个待处理项时，使用 `<编号> r <回答>` 指定目标，例如：
  ```text
  r 蓝色
  2 r 优先使用方案 B
  ```

### 2. 指令速查

| 分类 | 指令 | 说明 |
| :--- | :--- | :--- |
| **状态与帮助** | `/hermes help` | 查看指令帮助 |
| | `/hermes health` | 检查 Gateway 连通性与鉴权状态，列出兼容入口 |
| | `/hermes status` | 查看当前窗口的活跃会话与运行状态 |
| **会话管理** | `/hermes new [标题]` | 新建并切换至新会话（可选标题） |
| | `/hermes list` | 列出当前窗口绑定的本地会话列表 |
| | `/hermes sw <序号>` | 切换当前窗口的活跃会话 |
| | `/hermes del <序号>` | 删除指定会话 |
| | `/hermes history [条数]` | 查看当前会话的历史消息（受 `history_max_chars` 裁剪） |
| **运行控制** | `/hermes steer <文本>` | 向正在运行中的任务发送纠偏指令 |
| | `/hermes abort` | 中断当前正在运行的任务 |
| **模型切换** | `/hermes model`、`/hermes model list` | 查看当前窗口设置、模型目录及服务端路由别名 |
| | `/hermes model current` | 只读本地窗口偏好，无法据此确认实际运行模型 |
| | `/hermes model <名称或 ID> [low\|medium\|high]` | 设置模型及可选推理强度，省略强度时恢复默认强度 |
| | `/hermes model --provider nous openai/gpt-6.3-astra low` | 指定提供商，亦可写作 `/hermes model nous::openai/gpt-6.3-astra low`。示例需要对应模型权限 |
| | `/hermes model high` | 单独调整已有窗口覆盖的推理强度 |
| | `/hermes model reset` | 清除当前窗口的模型、提供商和推理强度覆盖 |
| **审批指令** | `/approve [编号] [once\|session\|always]` | 批准指定待审批项（默认级别为 `once`） |
| | `/deny [编号]` | 拒绝指定待审批项 |

配置的 `model_aliases` 简称优先。含 `/` 的完整 ID 只做精确或忽略大小写的精确匹配。短名还支持唯一子串匹配，以及忽略空格、连字符、点号和下划线的查找。多个候选命中时保留原设置，请复制提示中的命令指定提供商。

插件通过 `/api/model/options` 查询模型目录，通过 `/v1/models` 补充静态路由别名。仅当目录接口不受支持且兼容入口查询成功时，才允许保存未验证的覆盖。鉴权失败、Profile 不存在或网络故障时保留原设置。

窗口偏好随下次任务发送，已有 Hermes 会话的模型设置可能优先生效。推理强度的实际效果取决于模型与提供商。回滚旧版前，请在已设置推理强度的窗口执行 `/hermes model reset`。

### 3. 自然语言与 LLM 工具调用

开启 `enable_llm_tools`（默认开启）后，插件会向 AstrBot 的主 LLM 注册 5 个工具，并在存在待审批/待澄清项且发送者在白名单内时，通过 `on_llm_request` 自动注入待交互摘要。

**两种委派模式（`llm_tool_mode`）：**
- `explicit_only`（默认）：仅当用户明确提到交由 Hermes 处理、查看 Hermes 状态或回复 Hermes 审批时才触发工具调用。
- `proactive`：允许 AstrBot 的主 LLM 在判断任务更适合由 Hermes 执行时主动委派。

**内置 LLM 工具列表：**

| 工具名 | 关键参数 | 功能说明 |
| :--- | :--- | :--- |
| `hermes_run_task` | `task`, `new_session` | 异步向 Hermes 提交新任务，可选新开会话 |
| `hermes_control` | `action` (`status`/`abort`/`steer`/`list`/`switch`/`history`), `arg` | 查询状态、中断、运行中纠偏、列举/切换会话或读取历史 |
| `hermes_model` | `action` (`list`/`current`/`set`/`reset`), `model`, `provider`, `reasoning_effort` | 查询目录、查看或调整当前窗口的模型与推理强度 |
| `hermes_respond` | `decision` (`once`/`session`/`always`/`deny`/`clarify`), `number`, `answer` | 代用户回复待审批或待澄清项 |
| `hermes_read_sessions` | `action` (`list_all`/`read_history`), `session_id`, `limit` | 只读查询同 Profile 下其他会话与历史（需开启 `allow_read_external_sessions`） |

**自然语言交互安全约束：**
- `hermes_respond` 会严格校验用户原文意图与可见编号，**不会**替用户猜测编号，也**不会**在用户含糊表达时自动升级权限。
- 若需通过自然语言授予永久权限（`always`），必须包含明确表述（如“永久同意”“永久允许”或 `always`）。

---

## 完整配置参考

插件全部 18 个配置项均定义于 `_conf_schema.json`，可在 AstrBot WebUI 中直接可视化编辑。

### 连接与权限

| 配置项 | 类型 | 默认值 | 说明 |
| :--- | :--- | :--- | :--- |
| `api_base_url` | `string` | `http://127.0.0.1:8642` | Hermes Gateway API 根地址（不含 `/v1` 或 `/p/<profile>`） |
| `profile` | `string` | `""` | 命名 Profile；使用默认 Profile 时留空 |
| `api_key` | `string` | `""` | 目标 Profile 的 `API_SERVER_KEY` |
| `allowed_users` | `list` | `[]` | 允许使用的发送者 ID 白名单；留空表示允许所有人 |

### 交互与会话行为

| 配置项 | 类型 | 默认值 | 说明 |
| :--- | :--- | :--- | :--- |
| `quick_prefix` | `string` | `>` | 直接发起任务的快捷前缀；留空可关闭快捷入口 |
| `auto_create_session` | `bool` | `true` | 当前窗口尚无会话时，首次发任务自动创建 |
| `steer_on_busy` | `bool` | `false` | 当前会话有任务运行时，是否将新发消息自动转为纠偏（`steer`） |
| `approval_timeout` | `int` | `120` | 审批与澄清的最长等待时间（秒） |
| `max_reply_length` | `int` | `1500` | 单条回复的最大字符数，超长时自动分段发送 |

### LLM 委派与历史查询

| 配置项 | 类型 | 默认值 | 说明 |
| :--- | :--- | :--- | :--- |
| `enable_llm_tools` | `bool` | `true` | 是否注册 AstrBot LLM 工具并注入待交互摘要 |
| `llm_tool_mode` | `string` | `explicit_only` | 委派模式，可选 `explicit_only` 或 `proactive` |
| `model_aliases` | `string` | `"{}"` | 模型简称 JSON 映射，如 `{"gemini": "google/gemini-2.5-pro"}`，也支持 `provider:model` |
| `allow_read_external_sessions` | `bool` | `false` | 是否允许通过工具只读查询同 Profile 下的其他会话及消息 |
| `history_max_chars` | `int` | `4000` | 读取历史记录时的最大字符上限（优先保留最新内容） |

### 网络与进度推送

| 配置项 | 类型 | 默认值 | 说明 |
| :--- | :--- | :--- | :--- |
| `request_timeout` | `int` | `30` | 普通 HTTP 请求与 SSE 建连超时时间（秒） |
| `progress_enabled` | `bool` | `true` | 是否向聊天窗口推送工具执行进度与空闲心跳 |
| `progress_interval` | `int` | `8` | 工具进度消息的合并推送间隔（秒） |
| `idle_heartbeat` | `int` | `60` | 长时间无新进度时的空闲心跳间隔（秒，设 `0` 关闭） |

---

## 架构与实现概览

```mermaid
flowchart LR
    User["聊天用户 / 平台消息"] --> Main["main.py<br/>指令组 / ShortcutFilter / LLM 工具"]
    Main --> Service["service.py<br/>HermesService 业务编排 & 窗口锁"]
    Service --> Interact["interaction_manager.py<br/>审批 / 澄清 & 意图校验"]
    Service --> Progress["progress_tracker.py<br/>进度合并 & 空闲心跳"]
    Service --> Store["state_store.py<br/>本地状态持久化"]
    Service --> Client["api_client.py<br/>aiohttp 传输层 & SSE 重连"]
    Client --> Gateway["Hermes Gateway API<br/>/v1/runs · /api/sessions · /p/<profile>"]
```

### 模块职责

| 模块 | 职责说明 |
| :--- | :--- |
| `main.py` | AstrBot 插件入口，负责 `/hermes`、`/approve`、`/deny` 指令、高优先级快捷过滤器、5 个 LLM 工具注册、`on_llm_request` 上下文注入以及消息脱敏与分段。 |
| `service.py` | 框架无关的核心编排层，维护 `HermesService`、窗口级并发锁（`WeakValueDictionary`）、模型别名/子串解析、历史裁剪以及 Run 全生命周期管理。 |
| `api_client.py` | Hermes Gateway HTTP / SSE 客户端，封装 Bearer 鉴权、多 Profile 路径拼接、终态事件识别（`run.completed`/`failed`/`interrupted`/`cancelled`）、错误映射与 SSE 断线续传。 |
| `interaction_manager.py` | 审批与澄清状态机，维护逐字口令表、自然语言授权意图校验以及常见敏感字段脱敏正则。 |
| `progress_tracker.py` | 工具执行进度节流合并与空闲心跳调度。 |
| `state_store.py` | 本地会话映射持久化。状态文件按 `sha256(base_url)`、Profile 与 `unified_msg_origin` 隔离存储于 `data/plugin_data/astrbot_plugin_hermes_api/<地址摘要>/state.json`。 |

---

## 故障排查

| 现象 / 错误码 | 可能原因 | 排查建议 |
| :--- | :--- | :--- |
| **HTTP 401** | `api_key` 无效或填错 Profile 密钥 | 核对目标 Profile 的 `.env` 中 `API_SERVER_KEY`；多 Profile 模式下确认密钥来自 `profiles/<name>/.env` 而非根目录 `.env`。 |
| **HTTP 404 / `profile_unknown`** | Gateway 地址错误、会话不存在或 Profile 未启用 | 检查 `api_base_url` 是否误带了 `/v1` 或 `/p/<profile>`；确认 `config.yaml` 已启用 `gateway.multiplex_profiles: true` 且 Profile 名称拼写一致。 |
| **HTTP 409 (`admission_conflict`)** | 当前会话已有任务正在执行 | 等待当前任务结束，或使用 `/hermes steer <文本>` 纠偏、`/hermes abort` 中断，或开启 `steer_on_busy`。 |
| **HTTP 409 (`stale_generation` / `*_not_pending`)** | 审批或澄清请求已过期或已被处理 | 使用 `/hermes status` 确认当前是否仍有待处理交互，无需重复回复旧编号。 |
| **HTTP 429** | 触发 Hermes Gateway 并发上限 | 等待其他活跃任务完成后重试，或检查 Hermes 侧并发限制配置。 |
| **SSE 进度中断** | 网络波动或反向代理超时 | 插件内置 `Last-Event-ID` 断点续传与 1s / 2s / 4s 指数退避重连；如经由 Nginx 等反代访问，请确保已关闭代理缓冲（`proxy_buffering off`）。 |

---

## 本地开发与测试

本项目使用 `pyproject.toml` 管理构建与开发依赖，并配备了完整的单元测试与可选集成测试套件（`tests/`）：

```bash
# 安装开发依赖（pytest, pytest-asyncio, ruff, PyYAML 等）
pip install -e ".[dev]"

# 运行默认单元测试（自动跳过 integration 标记）
pytest

# 运行真实 Hermes Gateway 集成测试（需本地或远程 Gateway 可用）
pytest -m integration

# 代码风格与静态检查
ruff check .
```

更多协作规范与版本变更记录请参阅 [CONTRIBUTING.md](CONTRIBUTING.md) 与 [CHANGELOG.md](CHANGELOG.md)。

## 开源协议

本项目基于 [MIT License](https://www.google.com/search?q=LICENSE) 开源。
