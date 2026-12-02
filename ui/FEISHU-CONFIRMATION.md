# 8772 提交确认（2026-11-13）

## 成功条件与链路

`POST /api/evals/{id}` → `Runtime.act` → `client_job.py` → Router result API →
`Store.confirm`（Router 去重确认，state=router_confirmed）→ `report_feishu_loop` →
`feishu_reporting.submit` → `yam_feishu_sender.submit_feishu` → 飞书表单记录写入确认 →
持久化 `ui-feishu.json` verified receipt → 列表/详情的统一状态投影 → 页面成功提示。

仅当记录写入响应 HTTP 2xx、整数业务码 code=0、data 中存在非空 record_id / recordId /
record.record_id / record.id，并且表单显示明确提交成功时，才生成 verified receipt。
只接受 bitable 记录或 form/submit 接口的 POST 响应；消息通知、附件上传、页面成功文字、
布尔 True、旧的 sent 标记均不能单独证明记录成功。实际表单响应不符合该协议时保持待核实，不能放宽为假成功。

Router 的 confirmed_at 和上游 manifest.submitted 是既有 Router 协议/防重标记，不代表飞书成功。
保留它们避免重新提交 Router；新 ledger 在 Router 确认后写 router_confirmed，只有严格飞书回执后写 submitted。
历史 ledger 原值保留用于审计；页面/API 的 state 始终通过飞书回执再判定。
统计中的 confirmed A/B pairs 仍是 Router 工作量统计，飞书成功数单独列出。

## 失败与重试

- 准备阶段失败：error，可仅重试飞书，不重复提交 Router。
- 点击提交后超时/HTTP 或业务失败/缺少确认：unknown，不自动重放；先核查飞书表格无记录，再明确重试。
- 旧 sent 回执无严格确认：unknown，不能当成功，也不自动重发。旧全局 receipt 不会被静默删除或覆盖。
  若旧记录缺少照片或全局回执仍不可验证，需人工核实/补齐数据，不能盲目重发。
- 每个评测使用文件锁；已有严格回执直接复用，避免重复记录。
- 前端刷新加载 busy 时恢复轮询；每评测只有一条轮询，请求串行。
  查询超时 15 秒；失败后 6–30 秒退避重试并提示，正常轮询间隔 3 秒。

## 离线验证

```sh
/home/ai/colosseum-client/.venv/bin/python -m unittest discover -s tests -v
node tests/test_polling.cjs
```

Python 7 项测试包含模拟浏览器完整发送路径、业务失败、HTTP 失败、超时、无响应、
成功文字无记录 ID、通知响应排除、回执防重、旧回执、未配置，以及 Runtime 列表/详情一致性。
Node 覆盖刷新恢复、轮询去重、临时网络/HTTP 失败、挂起请求超时恢复、飞书终态成功门槛。
测试不访问真实表单、不写真实外部记录、不发送消息。

## 部署限制

本次检查发现现场从 idle 开始了真实录制；不得在 recording=true 或存在 Router/飞书提交进程时重启。
服务为 **用户级** `systemctl --user ... yam2-web.service`，不是系统级服务。
网页由磁盘动态读取，修改立即可见；Runtime/Store 在常驻 worker 中，需要安全重启后才完整生效。
重启前须同时检查 `/api/state` recording/phase、全部评测 busy、client_job/feishu_reporting 进程，
以及已确认评测的 queued/preparing/sending 状态；重启可能自动处理已有 queued，不能将其当作无副作用验收。

真实飞书端到端未执行。历史全局回执的 responses 为空，无法从本地样本确认当前表单的响应协议；
实际端到端兼容性仍待获准的真实业务提交验证。不得把 mock 通过等同于真实飞书写入成功。
