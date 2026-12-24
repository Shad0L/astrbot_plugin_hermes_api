# 维护指南

仅修改本仓库。未经明确授权禁止 git push、创建 PR、发版、重启 AstrBot 或 Hermes。禁止修改其他插件、读取或提交真实密钥、输出请求头、原始异常或未经脱敏的网关内容。禁止调用 CLI 或引入中转服务。

## 分层与验证

main.py 是唯一依赖 AstrBot 的适配层。按 api_client → state_store → interaction_manager → progress_tracker → main 顺序维护。先写失败测试，确认失败原因，最小实现，再重构。改动后执行 ruff check .、pytest -q 和 python scripts/check.py。真实网关测试必须显式选择且使用独立环境。

## Hermes Agent 1.0.8+

- Bearer 鉴权，命名路由 /p/{profile}。POST /api/sessions 读 session.id，兼容 id、session_id。仅操作当前网关、profile 和 origin 下本插件创建的会话。
- POST /v1/runs 在 JSON 传 input、session_id。events 仅限建连超时，以 Last-Event-ID 最多重连三次。终态停止。禁止重试有副作用的 POST。
- approval 和 clarify 仅传 request_id（prompt_id）、execution_generation 和 choice 或 answer，禁止额外字段。审批超时 deny，校验发起者或白名单。过期项及时清理。
- 仅消费明确的命令、快捷前缀及授权且严格匹配的待交互回复。卸载取消所有后台任务、计时器并关闭连接。
