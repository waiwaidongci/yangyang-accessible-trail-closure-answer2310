# HTTP 接口

| 方法 | 路径 | 响应 |
| --- | --- | --- |
| GET | /health | 数据库就绪状态与 WAL 模式 |
| GET | /v1/actions | 可执行的业务动作名 |
| POST | /v1/actions/{action} | 执行 JSON 对象并返回 result 及 replayed |
| GET | /v1/audit?limit=25 | 最近已提交动作，limit 可取 1–100 |

POST 请求使用 application/json 和固定 Content-Length，最多 256 KiB。错误返回
`{"error":{"code":"…","message":"…"}}`。400 表示请求格式错误，404 表示路由或动作
不存在，409 表示状态冲突，422 表示业务参数非法，503 表示暂时不可用。

只有明确声明可重放的动作才使用 Idempotency-Key。业务读取始终重新读取状态或权限。
审计接口只返回动作、时间和输入摘要。

## 入口地标问答动作

| 动作 | 作用 |
| --- | --- |
| `define-entrance-scenario` | 登记入口、来客权重和可见地标，整体修订替换（可重放） |
| `entrance-tree-metrics` | 回读问到底的平均问数、最多问数和总权重 |
| `open-question-session` | 开启一次问答会话并返回首个推荐问题（可重放） |
| `next-entrance-question` | 回读当前该问的地标，等待回话不计数 |
| `record-landmark-answer` | 记录一次是/否回答，相同回答为重试不计数（可重放） |
| `correct-landmark-answer` | 迟到更正，按原问题顺序重判入口，问数不变（可重放） |
| `question-session-status` | 回读已问地标、回答、计数与当前判定状态 |
| `close-question-session` | 结束并删除会话（可重放） |

会话状态为 `ask`（附带 `landmark`）、`identified`（附带 `entrance` 与 `route`）或
`handoff`（附带 `indistinguishable` 入口列表）。每次响应都内嵌当前场景 `tree` 指标。
