---
status: accepted
date: 2026-09-10
---

# 服务重启后重轮询已付费任务（不重复提交）

本 ADR 记录 issue #80（生图）/ #82（视频）落地时的决策：服务重启后，对**已提交到在线服务商但尚未完成**的任务，按持久化的 provider task ID **重新轮询原任务**取回结果，而不是终止任务或重新提交。

## 背景

修复前（2026-08-31 生图流程专项审计，`docs/archive/generation-flow-review.md`）：

- 服务重启时，durable 状态为 pending 的任务被 `fail_image_generation` 终止，错误文案「服务重启后无法确认任务是否已调用在线模型；为避免重复计费，任务已终止，请显式重试」（`app/routers/api_project_library.py` 旧 :1098-1100）。
- 根因：**provider 任务 ID 未持久化**，重启后无法向 provider 查询原任务。
- 后果不对称：防重复计费的代价由用户承担——「付了钱，重启就没了」；显式重试 = 新的 provider 调用 = 再付一次钱。

#82 给出三个方案：**a** 持久化 provider task ID + 重启重轮询；**b** 维持现状仅加人工核对标注；**c** wontfix。最终选 **a**（#80 生图、#82 视频同构实现，均已合入 main 并关闭）。

## 决策

1. **提交成功即持久化**：provider 提交返回任务标识后，立即写入内存 registry **和** canvas `pendingTasks`（随快照落盘，durable）。入口：`app/routers/api_project_library.py:1526` 附近；存储辅助：`firefly_projects.py:2137`（「用于服务重启后按 provider task id 重新轮询（避免重复计费，#82）」）。
2. **重启恢复 = 重轮询，绝不重新提交**：pending 任务带 provider task ID → 后台向 provider 查询/轮询原任务（`_resume_project_video_generation`，`app/routers/api_project_library.py:2293`；图片侧同构）。成功 → 归档 + `complete_media_generation` 落账；provider 侧失败 / 任务不存在 / 轮询超时 → 终态 fail，**错误文案必须携带 provider task ID** 供人工查询。
3. **降级路径（都走终态 fail，不静默丢失）**：
   - provider 已从 API 设置移除 → fail，提示「请在 API 设置恢复该服务商后手动重试」；
   - 无 provider task ID（专属适配器，或提交前中断）→ fail，「无法重轮询，请手动重试」（`app/routers/api_project_library.py:2331`）。
4. **并发防双重恢复**：`resuming` 标志在 `CANVAS_TASK_LOCK` 锁内先置位，防并发 GET 双起重启恢复（`app/routers/api_project_library.py:2435` 注释）。
5. **崩溃窗口规则**：crash 发生在「两次快照写之间」时，以终态历史（durable commit 标记）为准——**已付费成功不得合成成重启失败**（`durable_project_video_task` 的 docstring 约定，图片/视频同约定）。
6. **registry 丢失重建**：内存 registry 与 canvas 不一致时，从 canvas 的 durable 记录重建任务状态（`app/routers/api_project_library.py:2371`，「与图片 recover 同构，#80/#82」）。

## #543：画布生图恢复

画布在线生图在进入候选适配器前落盘 `dispatching`，共享查询路径在第一次 GET 前落盘每个候选的任务 ID、模型、服务商绑定摘要和截止时间。服务重启后只在同源查询时恢复，且只复查绑定仍相同的原任务，不补发任何候选。运行中的部分输出不是终态，已持久化的终态仍优先。

查询网络故障、非 JSON、408/425/429/5xx 均在原截止时间内退避重查；服务商明确失败仍为终态。已开始提交但没有 ID、绑定变化或等待超时，不能证明未计费：保留历史并提示「可能已扣费」，重新提交必须显式确认。未进入提交阶段的旧孤儿仍按原规则清理。fal 同样持久化受理 ID 和实际使用的同源 status/result URL（含合法查询串），重启时核对原模型、通道和凭证后，原样 GET 已保存的两个端点；其中任一段的瞬时错误均受同一个截止时间约束，查询不跟随重定向。RunningHub 暂只保护 `dispatching`，不恢复其专用查询；不改变 POST 429 处理。

画布失败卡使用任务 API 的 `can_recover`，仅对仍有原任务收据的未知结果提供「取回」。一次手动取回查询每个未结清槽位；仍在生成不写盘，明确失败只结清该槽，完成才归档。fal 每槽先查状态，确认完成才读取原结果端点。取消写盘失败不代表服务商已终止：保留原收据和「可能已扣费」，禁用无确认重提，仍允许手动取回。

## #544：视频提交和恢复边界

视频提交只在能证明原候选未受理时使用下一个端点：请求在建立连接前失败，或返回不含受理迹象的 404/405。无法解析的响应等不能证明未受理；任务提示「可能已扣费」，不会自动补发。

新的视频 pending 收据保留上游任务 ID 和服务商、模型、端点绑定，不把服务商 URL 写进画布。重启后按当前配置重建并验证原轮询目标，只发 GET 且不跟随重定向。旧收据的 URL 只用于与配置精确比对，不能决定请求目的地；普通画布保存也不能改写服务端收据。

视频任务编号按单个 URL 路径段编码，实时和重启查询使用同一组端点。设置不匹配、服务商或 Key 缺失、编号不可查时，`status=failed` 表示本地尝试停止，不代表服务商已经失败：任务返回 `submission_unknown=true`、`code=video_submission_unknown`，保留原收据并解除节点的活动占用。`bound_video_poll` 与 `can_recover` 表示仍有原任务收据；普通状态 GET 不因恢复设置而擅自查询。显式 `GET …/video-generation-tasks/{task_id}?recover=1` 仍须同源，重新验证原绑定后只查询，不提交；确认成功归档到原节点并退役收据。

## #575：已受理的视频任务不因本地查询中断而丢失

通用视频查询在原总时限内重试 GET，不重发 POST。两轮所有候选都明确不存在才提前结束等待；瞬态不改变这个计数，有效的非不存在回复清零。查询被拒绝、超时或连续不存在都不是服务商确认失败。

项目视频在首次查询前写入并刷新原受理收据；写盘故障记录脱敏诊断，不能因此放弃已受理任务。实时和自动恢复的本地查询遇到不确定结果或被用户取消时，保留原绑定并允许显式取回；未经确认不得重新提交。正常关停保留 pending 收据，并等待实际 worker 停止后再关闭 Store。直接 `/api/canvas-video` 与仅共享查询器的专用适配器不因此增加跨重启取回能力。

视频创建的幂等键按项目生效；同一键重放原任务，修改请求内容则返回 409。节点已有活动视频任务时，即使换键或不传键，也不会再提交一笔任务。最近的视频提交结果未知时，一个新请求须显式传 `acknowledge_possible_charge=true` 才能提交；否则返回 409 与同一未知状态码。准入登记失败或遗留的明确未发送占位可在后续准入回收，不需先查询；已标记进入提交却未获得收据不能认作未发送。节点在登记后、开始发送前被删时，结清为 `video_registration_unsent`，不恢复原节点，也不影响重建的同 ID 节点。

取消手动取回只停本次查询；「可能已扣费」的历史和收据保持原样，可再次查询。查询结束后不打断已经进入的结算。画布 PATCH 的冲突快照和打开项目一样，不向浏览器返回历史中的内部取回收据；浏览器回存历史不覆盖服务端收据。

## #576：页面重开不补发保存的生图请求

画布 `generationSubmissions` 保存的是客户端意图，不是服务端已受理的证据。重开时按项目、结果节点和原幂等键只读查找；匹配服务端原任务才接续状态查询，不能用 POST 查重。未确认时保留原意图供用户决定；放弃只删除本地意图，不取消上游任务。明确点击「重新提交（可能扣费）」才换新键，先保存再发一次请求；响应丢失仍走只读查找。本页 #189 保存失败后的继续提交仍使用原键，不适用于重新打开的画布。

## #578：Agent 批量生图逐候选恢复

已准入的 Agent 批量生图在第一次查询前保存每个已受理候选的原任务收据和原操作归属。重启后，结果下载续传不能把仍有未结清候选的批次标成成功。Agent 状态查询最多接续原绑定的 GET；无法确认时保留已归档项和可查询收据，提示「可能已扣费」。之后的显式取回仍只查询原任务，不提交新候选。

结算在原 Agent 操作及撤销归属下写入；网络查询结束后重新核对收据和原卡片，不能借取回恢复已撤销的操作、已删除的卡片或输出。可取回的未知结果保留原卡片，普通确知失败不因此改变清理规则。

## 不做什么

- 不自动向 provider 重新提交任务（重复计费风险，用户显式重试才是重新提交）。
- 不自动退款 / 自动客服工单；人工兜底 = 错误文案里的 provider task ID + 手动重试。
- 不为「提交前中断」的任务做恢复（无 provider task ID，本来就没有付费事实）。

## 实现索引

| 位置 | 内容 |
|---|---|
| `app/routers/api_project_library.py:1526` | 提交成功即持久化 provider 任务标识（内存 + canvas pendingTasks） |
| `firefly_projects.py:2137` | durable 持久化辅助（重启后按 provider task id 重轮询） |
| `app/routers/api_project_library.py:2293` | `_resume_project_video_generation`：重启重轮询（视频） |
| `app/routers/api_project_library.py:2371` | registry 丢失后从 canvas 重建任务状态 |
| `app/routers/api_project_library.py:2435` | resuming 锁内标志，防并发双重恢复 |

关联：issue #80、#82；`docs/archive/generation-flow-review.md`。
