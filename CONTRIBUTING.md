# 参与开发

欢迎为 `astrbot_plugin_hermes_api` 提交问题报告、代码改进或文档完善。开始开发前，请先阅读 [AGENTS.md](AGENTS.md)。

## 提交问题（Issue）

提交 Bug 报告前，请尽量提供以下信息以加快定位：

- **环境版本**：插件版本、AstrBot 版本、Hermes Agent 版本、Python 版本
- **复现信息**：最短复现步骤、期望结果与实际结果

> [!WARNING]
> **提交前请务必脱敏**：移除 `Authorization: Bearer` 请求头、API Key / 密钥、会话 ID、真实聊天内容以及包含用户名的本机路径。
> 若发现密钥泄露、权限绕过等安全漏洞，请优先通过 GitHub Security Advisories 私下报告，不要直接提交公开 Issue。

## 本地开发环境与验证

在仓库根目录使用 Python 3.10+ 创建并激活虚拟环境：

- **Windows PowerShell**：`.venv\Scripts\Activate.ps1`
- **Linux / macOS**：`source .venv/bin/activate`

```sh
python -m venv .venv
# 激活虚拟环境后继续
python -m pip install -e ".[dev]"
ruff format .          # 推荐：提交前统一代码格式（当前 CI 未强制校验格式）
ruff check .
python scripts/check.py
pytest -q
python scripts/package.py
```

CI（`.github/workflows/ci.yml`）会在 `ubuntu-latest` 的 Python `3.10`、`3.12`、`3.13` 矩阵上自动执行 `ruff check .`、`python scripts/check.py`、`pytest -q` 与 `python scripts/package.py`。

## 开发与测试规范

- **测试先行（TDD）**：修改行为或修复缺陷时，先补充能够复现问题的失败测试，再修改对应模块。
- **保持核心模块解耦**：核心业务与传输模块禁止导入 AstrBot；单元测试使用本地 `aiohttp` 测试服务器和轻量 AstrBot 替身，不依赖真实网络与凭据。
- **协议夹具维护**：`tests/events.sse` 由本机安装（标记为 1.0.8）的 Hermes `_run_event` 与 `_sse_frame` 编码生成，使用固定时间、编号与示例内容，未录制真实用户会话。更新协议时请同步核对事件名、序号、响应嵌套结构及交互体的精确键集。
- **同步打包白名单**：`scripts/package.py` 采用显式文件白名单生成发布 ZIP（当前固定包含 `__init__.py`、`main.py`、`service.py`、`api_client.py`、`state_store.py`、`interaction_manager.py`、`progress_tracker.py`、`_conf_schema.json`、`requirements.txt`、`metadata.yaml`、`LICENSE`、`README.md`、`CHANGELOG.md`）。**如新增运行时模块或配置文件，必须同步更新 `scripts/package.py` 白名单**，否则测试虽可通过但发布包会缺失文件。

## 可选网关回归测试

> [!CAUTION]
> - 仅在**隔离的测试 Profile** 上运行集成测试。
> - 测试会向真实网关发起一次模型请求并消费 SSE，**可能产生 API 调用费用**。
> - 请通过系统环境变量或密钥管理器注入凭据，**切勿将真实密钥写入命令历史或提交到仓库**。

| 环境变量 | 是否必填 | 说明 |
| :--- | :--- | :--- |
| `HERMES_API_URL` | 必填 | Hermes Gateway 根地址（不含 `/v1` 或 `/p/<profile>`） |
| `HERMES_API_KEY` | 必填 | 对应测试 Profile 的 `API_SERVER_KEY` |
| `HERMES_PROFILE` | 可选 | 启用多 Profile 路由时指定目标 Profile 名称 |

```sh
pytest -q -m integration
```

默认 `pytest` 会自动跳过 `integration` 标记；若缺少必填环境变量，集成测试也会自动跳过。运行时会依次访问模型与会话列表、新建临时会话、读取历史、发起一次模型请求并消费 SSE，最后尝试删除该临时会话。

## 提交 Pull Request

- 从 `main` 分支切出独立的功能或修复分支，单个 PR 尽量聚焦单一改动。
- 提交前确认本地验证命令全部通过，并在 PR 描述中简要说明变更原因、测试结果以及是否涉及配置项或打包白名单调整。

## 变更与发布（维护者）

1. 提交前同步更新 `pyproject.toml`、`metadata.yaml` 和 `CHANGELOG.md` 中的版本号（格式示例：`0.2.0` 与 `v0.2.0`）。
2. 在本地校验版本号与目标标签并生成白名单 ZIP：

   ```sh
   python scripts/package.py vX.Y.Z
   ```

   该脚本会先调用 `scripts/check.py` 校验 `pyproject.toml`、`metadata.yaml`、`_conf_schema.json` 及标签一致性，再在 `dist/` 下生成归档并验证 ZIP 完整性。
3. 仅在维护者明确授权后推送 `v*` 标签。`.github/workflows/release.yml` 仅接受与代码版本一致的 `v*` 标签，通过检查后会自动创建 GitHub Release 并上传 `dist/*.zip`（使用 `CHANGELOG.md` 作为发布说明）。
