# 参与开发

请先阅读 [AGENTS.md](AGENTS.md)。问题报告请附插件、AstrBot、Hermes 和 Python 版本、最短复现步骤、期望和实际结果。移除 Bearer 头、密钥、会话 ID、聊天内容和本机路径。

## 本地验证

在仓库根目录使用 Python 3.10+ 创建虚拟环境。Windows PowerShell 执行 `.venv\Scripts\Activate.ps1`，Linux 执行 `source .venv/bin/activate`。

```sh
python -m venv .venv
# 激活环境后继续
python -m pip install -e ".[dev]"
ruff format .
ruff check .
python scripts/check.py
pytest -q
python scripts/package.py
```

先补充能够复现问题的失败测试，再修改对应模块。核心模块禁止导入 AstrBot。单测使用本地 aiohttp 测试服务器和轻量 AstrBot 替身，不依赖真实凭据。事件夹具 `tests/events.sse` 用本机安装标记为 1.0.8 的 Hermes 的 `_run_event` 与 `_sse_frame` 编码，固定时间、编号和示例内容，未录制真实用户会话。更新协议时请检查事件名、序号、响应嵌套和交互体的精确键集。

## 可选网关回归

仅在隔离的测试 Profile 上运行。通过环境或密钥管理器注入 `HERMES_API_URL`（根地址）、`HERMES_API_KEY`（对应密钥），需要命名路由时另设 `HERMES_PROFILE`。不要把真实密钥写入命令历史。执行 `pytest -q -m integration`。缺少必要变量时跳过。测试会访问模型和会话列表、新建临时会话、读取历史、发起一次模型请求并消费 SSE，最终尝试删除该会话，可能产生费用。默认测试不执行此流程。

## 变更与发布

提交前同步 pyproject.toml、metadata.yaml 和 CHANGELOG.md。版本示例为 0.1.0 和 v0.1.0。运行 `python scripts/package.py v0.1.0` 可本地核对标签并在 dist 生成白名单 ZIP。只有维护者明确授权后才能推送标签。Release 工作流只接受与版本一致的 v 标签。
