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

## 换版回访动作

| 动作 | 作用 |
| --- | --- |
| open_callback_ticket | 登记未结回访工单，可挂接同机型诊断会话以沿用已答观察 |
| close_callback_ticket | 结单，结单后不再进入候选或预约 |
| revisit_candidates | 按同机型同报码列出两版处置可能不同的未结单与差别回读 |
| open_callback_slot | 开出一个回访时段 |
| reserve_callback_slot | 按 foreman/technician 策略或指定工单预约，约成时按现行手册复核 |
| join_callback_waitlist | 时段已占用时进入候补，退约后按序递补并重新校验资格 |
| cancel_callback_booking | 退约并释放时段，触发候补递补 |
| callback_slot_status | 查看时段占用与候补队列 |

预约是易变动作：即使带 Idempotency-Key 也会重新读取现行手册与时段状态，
不回放旧回执；同一工单重试只返回既有占用，不会重复占用时段。
