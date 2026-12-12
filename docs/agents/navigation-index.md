# 导航索引（Navigation Index）

仓库内可搜索的领域导航入口：把六条发布关键旅程与核心领域术语连接到稳定公共符号、最相关测试与权威 ADR。
维护者和智能体按本文的推荐调查顺序定位代码，不必通读大模块。

## 推荐调查顺序（按此顺序，最后才读整个大模块）

1. **领域文档**：先读根目录 `CONTEXT.md`（领域术语与 _Avoid_ 同义词表）与 `docs/agents/domain.md`（术语规则：issue、测试名、代码设计必须使用 CONTEXT.md 术语）。
2. **ADR**：`docs/adr/` 中与当前工作有关的架构决策；与已有 ADR 冲突必须显式指出并说明重新讨论理由，不得静默覆盖（见 `docs/agents/domain.md`「ADR 冲突」）。
3. **工作树状态**：`git status` / `git diff`。共享脏工作树时，用精确 hunk 隔离本票改动，绝不 reset/clean/checkout。
4. **符号搜索**：从本索引的「稳定公共符号」列出发 grep 符号名，或用 `Select-String -Path <dir>\* -Pattern ...` 限定子目录搜索（仓库根有名为 NUL 的文件，根级 grep 会报错）。
5. **邻近调用链**：`read` 符号周围上下文，沿调用链读，不整文件通读。
6. **领域测试**：跑/读本索引指出的最相关测试（测试名即行为契约；先看红/绿）。
7. 以上都失效时才通读整个大模块。

## 六条发布关键旅程

| 旅程 | 浏览器证据入口 | 证据校验器 | 最相关测试 | 稳定公共符号 | 权威 ADR | 已知不变量 |
| --- | --- | --- | --- | --- | --- | --- |
| 1. 项目往返持久化（T05 #25） | `tests/core_surface_browser.py:763` `run_project_roundtrip` | `tools/quality_gate.py:1996` `validate_native_browser_artifacts`（roundtrip 断言） | `tests/test_project_store.py`、`tests/test_project_api.py`、`tests/test_project_entry_ui.py` | `firefly_projects.py` `ProjectStore`（`create_project`:514、`open_project`:1098、`apply_mutations`:2372、`import_media`:1125）；API 在 `app/routers/api_project_library.py` | 0003、0010、0011 | 重开身份按 `asset_id`（内容 sha256）判定，不靠文件名/URL；revision 单调递增；复制/导出/回收/恢复互不污染；未引用但用户导入的媒体仍归项目 |
| 2. 图片无损组织（T06 #26） | `tests/core_surface_browser.py:160` `run_image_organization` | `tools/quality_gate.py:1996`（image_organization 断言） | `tests/test_core_surface_browser.py`、`tests/test_native_browser.py` | 同旅程 1；媒体字节走 `firefly_projects.py` `import_media`:1125 | 0001、0007、0014 | import/drag/group/resize/ungroup 不重编码、不覆盖、不降质原件（`media_before == media_after` 内容 sha256）；源宽高比保留（容差 0.03）；ungroup 后位置尺寸可解释；五种窗口 `controls_reachable` 且无页面级水平溢出 |
| 3. 精确 provider 路由（T03/T04 #23/#24） | 合同驱动，无独立浏览器旅程 | `tests/provider_contract.py`（`load_provider_contract`、`normalize_captured_request`、`ProviderContractCapture`） | `tests/test_provider_contract_template.py`、`tests/test_provider_contract_registry.py`、`tests/test_provider_contract_families.py`；hard-deny 证明 `tests/test_quality_gate.py:683` | `firefly_generation.py:378` `route_image_generation`；`app/core.py:4244` `route_openai_image_request`；`app/services/generation.py` `generate_ai_image`（provider span wrapper） | 0006、0004 | 路由只选执行模型、不改用户参数；tier alias 发现与使用保留用户比例/尺寸/有序重复 reference；不兼容组合在 executor 执行前 400 `code=no_compatible_image_model`；每族 fixture 记录来源 URL+检索日期+final_request_golden；fixture base_url 用 `.invalid` 域名不可路由 |
| 4. 提示词节点连接输入（T11 #31） | `tests/project_linked_generation_native_browser.py` | `tools/project_linked_generation_evidence.py` `validate_project_linked_generation_artifacts` | `tests/test_project_image_generation.py:1223-1267`（公开端点拒绝项目媒体/跨项目 404） | `app/routers/api_project_library.py` `create_project_image_task`/`run_project_image_task`/`project_image_references`；`app/services/media.py:51` `reference_to_data_url`；`app/services/conversation.py:119` `gemini_reference_part` | 0002、0012 | 连接文本+项目媒体 save/close/reopen 后仍关联同一节点；媒体属于当前项目的校验发生在 provider 边界前；引用转有界 data URL（max_size=1536）；出站请求保留连接文本/参数/有序重复 reference；无项目作用域 handle 继续拒绝 |
| 5. 任务并发/取消/重试/下载（T09 #29） | `tests/generation_lifecycle_browser.py` | gate 的 `browser-tracer`/`browser-harness-contract` 步骤 | `tests/test_project_history.py`、`tests/test_project_video_generation.py` | `firefly_projects.py` `begin_media_generation`:1984、`_end_media_generation`:2050、`fail_media_generation`:2129、`cancel_media_generation`:2146、`complete_media_generation`:2212；任务路由在 `app/routers/api_project_library.py`（CANVAS_TASKS 内存+durable 恢复） | 0010 | 任务状态卡是活动投影：服务端持久化记录与本地活动任务投影按身份合并，不得整体覆盖瞬态；幂等重放命中 202、不匹配 409 |
| 6. 生成-删除-恢复全生命周期（T08/T10/T15/T16 #28/#30/#35/#36） | `tests/generation_lifecycle_browser.py` + cleanup 证据在 `tests/core_surface_browser.py`（cleanup-preview/cleanup-confirm） | `tools/generation_lifecycle_evidence.py`、`tools/native_browser_evidence.py` | `tests/test_generation_log_reuse_ui.py`、`tests/test_history_deletion_isolation.py`、`tests/test_project_store.py`（cleanup 组） | `firefly_projects_deletion.py` `delete_generated_original`:577、`restore_deleted_original`:1116（及 `_project_wide` 变体）、`_ensure_output_occurrence_ids`:53；`firefly_projects.py` `delete_history_record`:1750、`_is_generated_original`:1448、`_safe_project_path`:221；`firefly_projects_cleanup.py` `preview_project_cleanup`:23、`execute_project_cleanup`:332、`delete_media_if_unreferenced`:446 | 0005（已被 0014 取代）、0013、0014 | 生成输出项拥有独立身份（ADR-0014），删除单项不级联下游；清理只移除失败/临时来源且可证明不被引用的孤立媒体，须 `revision+ownership_proof` 双重证明、`CleanupDrift` 时拒绝执行且不撤销；项目范围删除进回收区、七天可恢复 |

## 核心领域条目

### 生成身份（generation identity）

- 稳定符号：`firefly_projects_deletion.py` `_ensure_output_occurrence_ids`:53；`firefly_projects.py` `delete_history_record`:1750、`begin_media_generation`:1984、`complete_media_generation`:2212。
- 最相关测试：`tests/test_history_deletion_isolation.py`（删无关记录保留 ≥2 活动任务卡）、`tests/test_generation_log_reuse_ui.py`、`tests/test_project_store.py`。
- 权威 ADR：0014「生成输出项拥有独立身份」（取代 0005）。
- 不变量：任务状态卡、生成记录、生成任务、结果节点、生成原件各自独立；pendingTasks 按 `task_id` 身份合并，客户端不能捏造或整体覆盖；删除历史记录不触碰节点投影。

### 项目媒体所有权（project media ownership）

- 稳定符号：`firefly_projects.py` `import_media`:1125（内容寻址，`asset_id=sha256(content)`，重复内容返回既有记录）、`media_record`:1247；服务端所有权校验 `app/routers/api_project_library.py` `create_project_image_task`（逐 `reference_asset_id` 验 `media_record`）。
- 最相关测试：`tests/test_project_image_generation.py:1223-1267`（跨项目 asset 404、公开端点拒绝项目媒体 handle）、`tests/test_project_store.py`。
- 权威 ADR：0003「项目是自包含的数据归属边界」。
- 不变量：节点只存 `asset_id`（`_invalid_project_media_value` 拒绝 url/src/path/preview_url 等外部键）；不属于当前项目的 asset_id 一律拒绝且不触发出站请求；媒体字节不落日志（`firefly_diagnostics.py` 脱敏）。

### 删除与恢复域（deletion & recovery domain）

- 稳定符号：`firefly_projects_deletion.py` `ProjectDeletionMixin`（`delete_generated_original`:577、`delete_generated_original_project_wide`、`restore_deleted_original`:1116、`restore_deleted_original_project_wide`、`purge_deleted_media`:1302、`cleanup_expired_deleted_media`、`_ensure_output_occurrence_ids`:53）；路径遏制设施 `_safe_project_path` 在 `firefly_projects.py`:221；清理域 `firefly_projects_cleanup.py` `ProjectCleanupMixin`（`preview_project_cleanup`:23、`execute_project_cleanup`:332、`delete_media_if_unreferenced`:446）。
- 最相关测试：`tests/test_history_deletion_isolation.py`、`tests/test_project_store.py`（cleanup/deletion 组）。
- 权威 ADR：0005（已被 0014 取代）、0013、0014。
- 不变量：删除/恢复按稳定输出项身份（`output_id`+`output_order`+`deletion_id`）fail-closed，缺失/错配拒绝整个事务；项目范围删除/恢复是独立显式操作；仍被引用的原件留活动区，逻辑删除项进七天可恢复记录；模块级 helper/错误/常量经 `_store` 引用以保持测试 patch 契约。

### Provider contract

- 稳定符号：`tests/provider_contract.py`（`load_provider_contract`、`normalize_captured_request`、`ProviderContractCapture`）；fixtures `tests/fixtures/provider_contracts/openai-comfly-banana-image.json`、`supported-image-request-families.json`。
- 最相关测试：`tests/test_provider_contract_template.py`、`tests/test_provider_contract_registry.py`、`tests/test_provider_contract_families.py`。
- 权威 ADR：0006「模型路由不得修改用户生成参数」。
- 不变量：出站前捕获最终 payload 与 final_request_golden 逐字节契约相等（无静默改写）；fixture 记录 provider/model family/请求响应 shape/primary doc URL+检索日期；测试进程复用门禁的 sitecustomize（默认拒绝非 loopback 连接与真实 provider 可执行文件）。

### ComfyUI 服务商连接与任务真相

- 稳定符号：`app/routers/api_providers.py` `comfyui_test_connection`（`POST /api/providers/test-connection`）；`app/services/generation.py` `generate_comfyui_provider_image`、`comfyui_wait_for_images`、`comfyui_upload_reference`、`comfyui_cancel_prompt`（返回撤单状态与说明）。
- 最相关测试：`tests/test_comfyui_connection_472.py`、`tests/test_comfyui_generation_472.py`、`tests/test_comfyui_h3_image.py`、`tests/test_comfyui_canvas_payload.py`。
- 权威 ADR：0025「本地 ComfyUI 作为独立生图协议接入」。
- 不变量：探测失败不阻止保存或自动禁用服务商；可选 Bearer 只发给服务商同源 API，参考图下载不携带该鉴权；合法空 history 仍等待，错误响应及时报错；撤单失败或未知不冒称成功、不打断其他任务；已受理后不因查询或取图失败自动重提。

### UI 完整性

- 证据校验：`tools/native_browser_evidence.py`（五种窗口、可信输入和首个失败诊断）。
- 最相关测试：`tests/test_ui_integrity_contract.py`（产品静态契约）、`tests/native_browser.py`（原生输入 harness）。
- 权威 ADR：0001（智能画布产品核心）、0013（历史抽屉）。
- 不变量：五种窗口关键控件可达、无页面级水平溢出；原生输入记录全部 `trusted=true` 且带坐标/owner 链；失败证据自包含且 passed 证据不得残留 first_failure。

### 质量门（quality gates）

- 稳定符号：`tools/quality_gate.py` 的 `MODE_BUDGETS`（fast 30 秒，提示预算）、`MODE_HANG_LIMITS`（fast 300 秒，卡死上限）、`MODE_STEPS`（九步）、`execution_groups`（#661 的并行组）、`GUARD_SOURCE`（硬拒绝）、`build_severity_findings`（S0/S1/S2/S3）、`RETRY_POLICY` 与 `main`。
- 最相关测试：`tests/test_quality_gate.py`（外连拒绝、重试不能转绿、首败保留、预算和子树回收、写入隔离与归属）。
- 权威依据：MISSION.md 与 issue #21/#39/#655。
- #370：没到卡死上限就继续跑后续步骤；`report["steps"]` 和 stderr 都保留逐步结果。退出码累积最严重值：124 卡死 > 2 前置不成立 > 1 步骤红。
- #694：超出 30 秒提示预算只告警（stderr `[warning]`、`termination.mode_budget_exceeded`、摘要 `budget_exceeded`），不 kill、不改退出码；到 `MODE_HANG_LIMITS` 才 kill 步骤并返回 124。理由：负载高时 fast 28–32 秒，机器忙不该挡提交（#694 裁定）。
- 提交前 hook（#370、#694）：`tools/hooks/pre-commit` 跑按改动选的 L0（`tools/tia/run_selected.py --layer L0`），选择器退出码 3 时退回 `python tools/quality_gate.py fast`（模式是位置参数不是 `--mode`），分层见 `docs/agents/change-based-verification.md` 和 ADR 0031；一次性绕过 `FIREFLY_SKIP_PRECOMMIT=1 git commit ...`；安装/检查：`python tools/install_git_hooks.py`（= `git config core.hooksPath tools/hooks`，`--check` / `--uninstall`）。hook 文件跟着代码走，不要往 `.git/hooks/` 拷副本。
- 最相关测试（#370）：`tests/test_quality_gate.py::test_fast_mode_keeps_running_later_steps_after_an_early_failure`、`::test_fast_mode_reports_every_failing_step_not_just_the_first`、`ContinueOnFailureExitCodeTests`；`tests/test_pre_commit_hook.py`（真 `git commit` 被红门拦住 / 绿门放行 / 幂等安装 / 缺 hook 文件时拒绝安装）。
- Windows 进程回收（#361）：`tools/process_tree.py` 的 `ProcessJob` 负责门级兜底；`kill_process_tree` 在启动器先退出时从原始进程句柄取得生存窗口，`select_orphan_children(children, root_started_at, root_exited_at)` 筛选该窗口内创建的候选。回收证据不足的进程会有误杀风险，因此不做猜测。
- 不变量：证据目录必须在仓库外；任何 guard 阻断事件或 retry 证据事件即判失败；首次失败永久保留不被重试覆盖；卡死上限 exit 124，超出提示预算只告警；不能靠超时/跳过/重试制造绿色；dirty worktree 保留并在报告记录。
- #497：共享拒绝代理无法识别调用者，不能按发生时间归给正在运行的步骤。共享阻断仍是门级 S0（没有失败步骤时显示 `boundary-events`）；既有可忽略的控制面噪声分类不变。
- #512：`report.json` 的 `termination` 独立记录超出提示预算（`mode_budget_exceeded`，#694 起只告警）、未完成步骤及原因（`incomplete_steps`），以及实际失败、前置条件、S0、retry 与工作树变化。同一轮可有多个原因，`first_failure` 与退出码仍是原有契约。
- 全量 pytest 磁盘护栏（#746）：`tools/fullpytest_par.py` 启动时先回收同一 `--output-dir` 下中断残留的 `<label>/work-*`，再检查 output-dir 盘和系统临时目录盘的剩余空间。任一盘不足时以退出码 75（`EXIT_LOW_DISK`，sysexits 的 EX_TEMPFAIL；不写 `.done`）拒绝启动，stderr 写明盘符、剩余和所需。不用 3：3 是 pytest 的 INTERNAL_ERROR，也是 #694 `tools/tia` 的 `EXIT_FULL`、`EXIT_REFUSED`；runner 其余退出码为 0 通过、1 有红或策略违规、2 不完整或用法错误，分片超时记 124。阈值优先级为 `--min-free-gb` > `FIREFLY_FULLPYTEST_MIN_FREE_GB` > `DEFAULT_MIN_FREE_GB`（10 GiB：验收全量实测单套峰值约 1.3 GiB，留出两套并发和 env、源码快照的余量，依据见常量旁注释），非法值退出码 2。持有者判定见 `tools/disk_guard.py`：run 在 work 目录写 `fullpytest-owner.json`（pid、进程创建时间、主机）；只有持有进程已退出或 PID 被复用才回收，没有可用记录的目录 24 小时未变才回收，持有进程仍在的目录永不删除。work-* 整棵删除：其中只有各分片的 runtime/home/temp 根目录、缓存、receipt、事件日志和 pytest basetemp，正常结束时 TemporaryDirectory 也整删，日志和结果写在 output-dir。测试：`tests/test_fullpytest_disk_guard_746.py`。
- 绝对墙钟预算的用例（#764）：标 `@pytest.mark.solo`（`pytest.ini` 登记）。`tools/fullpytest_par.py` 的分片 worker 收集后用 `_fullpytest_leave_solo` 把它们从 items 拿掉（不 deselect），写进 worker 目录的 `solo.txt`；`run_suite` 在所有分片结束后按精确 nodeid 起 `<label>-solo` 一个进程，同一 `--limit`，结果并进 `.failed`/`.new`/`.loadonly`，`.done` 多 `solo=N`，收集数对不上判 broken。`tools/tia/run_selected.py` 的 `run_pytest` 同样处理（多于一个并发槽时才让出，装箱按 0 秒，`solo_marked` 只作 AST 估算）。规则见 ADR 0031「断言绝对墙钟预算的用例」，测试：`tests/test_fullpytest_solo_764.py`。
- QA 盘回收（#746）：`tools/qa_reclaim.py` 默认只列不删，加 `--apply` 才删。工作树按内容判断是否已合入：`git merge-tree --write-tree <main> HEAD` 的树等于 `<main>^{tree}`（默认 origin/main，不在这里 fetch）。祖先和 patch-id 只写在理由里，不作为放行条件，因为 cherry-pick 后又 revert、只差空白的提交 patch-id 也相同。合入后还要满足：`git status --porcelain --ignored=matching --untracked-files=all` 没有改动和未跟踪文件（命令行显式传 `--untracked-files=all`，覆盖 `status.showUntrackedFiles=no`）；被忽略的路径全部在 `REBUILDABLE_IGNORED_*` 白名单里（`__pycache__`、`*.pyc`、`.pytest_cache`、`node_modules`、venv、`*.pid`、`tools/.vendor/` 等，每项注明可重建的理由），否则整棵保留（`.env`、`API/.env`、`data/`、`tmp/`、`python/Lib/` 等都不在白名单，因为 `git worktree remove` 不加 --force 也会静默删除被忽略的文件）；`git ls-files -v` 里没有标了 skip-worktree（`S`）或 assume-unchanged（小写标记）的文件，否则整棵保留，因为 status 看不到这些文件的改动；24 小时内没动过（根目录及直接条目、HEAD、index、reflog 的 mtime）；没有这棵树自己的私有 ref（`refs/worktree/`、`refs/bisect/`、`refs/rewritten/`，在树内 `git for-each-ref` 列出），否则整棵保留，因为删树会连这些 ref 一起删，而树内的 `rev-list --all` 又把它们算作可达，只靠它们到达的提交既不会备份也挡不住删除。删除前先建备份 ref：`refs/qa-reclaimed/<目录名>` 指向 HEAD（detached 也建）；该树 HEAD reflog 里任何 ref 都到不了的提交（`git rev-list --stdin --not --all`），每个建一个 `refs/qa-reclaimed-reflog/<与 HEAD 备份同名>/<短 sha>`，因为删工作树会连 reflog 一起删，gc 后这些提交就没了。放在单独的命名空间，是因为 git 不能在已存在的 ref（`refs/qa-reclaimed/<目录名>`）下面再建 ref，而并列的 `<目录名>-reflog/` 又会和名为 `<目录名>-reflog` 的树的 HEAD 备份撞名。任一备份失败，这一项就不删，failed 收据列出失败前已建好的 ref。全部备份好之后，再执行不带 `--force` 的 `git worktree remove`；命令成功但目录还在（例如删不掉的 junction），收据记 partial。QA 目录只认 `--qa-root` 顶层目录名里的票号：`[a|ui|review|visual][-]<N>[-<N>...]`，后接 `-` 或结尾，N 为 3–4 位且无前导零。认不出的目录不打开。顶层目录的创建时间（st_birthtime，Windows 旧版用 st_ctime，不退回 mtime）早于名字里任一票的创建时间，或取不到创建时间，判 SKIP。**日期目录命名约定**：按日期命名的 QA 目录要用不会被解析成票号的前缀，例如 `day-MMDD<x>`（`day-1212b`）；`review-1211`、`review-0105` 这类名字只能靠上面的创建时间规则和无前导零规则避开误认，不要再新建。名字里的票全部关闭，才回收其中任意深度的 `tmp/`、`source/`、`env/`、`work-*`、`pinned-source.tar`。子树里有 `.git`（目录或文件，不分大小写，Windows 上 `.GIT` 也算）、裸仓库（HEAD、`objects/`、`refs/` 并列）或注册工作树的，整项保留并写明原因；sweep 进入每个子目录前会再查一次。一小时内有改动的整项保留。证据永远保留：`DELIVERY*`/`REVIEW*`/`RULING*` 开头，以及 `.log .out .txt .md .png .jpg .jpeg .webp .gif .webm .mp4 .zip .har .html .htm .xml .csv .json .jsonl .patch .diff .bundle`。`--apply` 在删除每一项前重新判定：工作树重判注册、合入、status、标记文件、24 小时窗口、私有 ref，并重新列出要备份的 reflog 提交；QA 项重判 checkout 和一小时窗口（票状态不重查）。收据为 JSON 行：删前写 `"result":"started"`，删后写结果（removed/partial/failed），判定已变则写 skipped；工作树记录还写 `backup_ref`、`reflog_backups`（备份了几个 reflog 提交）和 `reflog_refs`；中断的项只有 started 一行。票状态和 createdAt 由同一次 `gh issue list` 取回，查询失败什么都不删、退出码 2。测试：`tests/test_qa_reclaim_746.py`（离线，票状态用假数据注入）。

### Agent 方案应用（#475）

- 入口：`app/routers/api_agent_plan.py` 的 `plan_core` 在原 scope 核验后交给 `_apply_agent_preview`；后者复用 `app/services/agent_confirmation.py` 的 `resumable`，只让 apply 跨越同步回包窗口。
- 确认与日志：`app/routers/api_agent_tools.py` 的 `request_confirmation_core` 可转交 `waiting_guard`；`app/services/agent_ops_store.py` 的 `retain_turn` / `release_turn` 让待决执行保留已准入的外部显式轮次，不为省略轮次的请求创建身份。
- #531 只为真实 hosted 受保护布局门启用 `LayoutApproval`：`app/services/agent_host.py` 记录原响应结束，`app/routers/api_agent_tools.py` 在 start 广播后、CAS 前再核，`tests/test_agent_layout_lifetime_531.py` 覆盖 Pi/Codex 边界及并行卡。不要把此规则扩到 #475/#487。
- 测试：`tests/test_agent_plan_resumable*_475.py`；权威合同见 ADR 0022「#475」，人工应用仍遵循「#482 / #484」。
- #405 有界预览：`app/routers/api_mcp.py` `_tools_call` 的模型视图与原文本分流；`app/services/agent_plan.py` `compact_preview` / `bounded_preview_read`；真实 MCP/REST 回归 `tests/test_agent_plan_compact_405.py`，契约见 ADR 0022「#405」。

### 托管 Agent 读取与媒体复用（#538）

- `app/routers/api_mcp.py` 的 `_HOSTED_STORE_READ_TOOLS` 仅放行显式项目的无标签页存储读取；新工具不能仅凭不在 `WRITE_TOOLS` 就进白名单。协议/路由回归见 `tests/test_mcp_endpoint.py`；视口就绪合同见 ADR 0022。
- `app/services/agent_host.py` 的共享提示区分资源库与画布节点，用列表加节点详情核对 `images[].asset_id`；不在写入口去重。媒体导入边界见 `tests/test_agent_media_tools.py`；layout 的 OTHER_AGENT 仍由 `app/services/agent_layout.py` 跳过。

### 托管 Codex 用量（#542）

- `app/services/agent_host.py` 在原生轮次干净退出后才交给 `app/services/agent_codex_usage.py` 判断差值；基线只在当前 session 内。见 ADR 0024 和 `tests/test_agent_codex_usage_542.py` 的原生 JSONL → 项目用量 API 回归。

### 结构化诊断日志（T17 #37）

- 稳定符号：`firefly_diagnostics.py`（`STABLE_LEVELS` 11 个事件名、`emit`、`clear`、`read_events`）。
- 最相关测试：`tests/test_diagnostics.py`。
- 不变量：prompt→prompt_sha256、API key/媒体字节/完整本地路径脱敏；仅本地、100MB/7 天轮转、用户可清空、永不自动上传（模块不导入任何 HTTP 客户端）。

### 服务器文本日志（#364）

- 稳定符号：`firefly_server_log.py`（`log_dir`、`server_log_path`、`ServerLogHandler`、`prune_boot_logs`、`configure_server_logging`）；调用点 `main.py:17`（`__main__` 守卫内，必须在 `from app.services.system_trust import` 之前）；三个启动器写 `logs/boot-<UTC 时间戳>.(stdout|stderr).log`。
- 最相关测试：`tests/test_server_logging.py`（重启追加不覆盖、UTF-8 中文、100MB 轮转、7 天清理、boot 日志体积上限、启动器与便携包清单守卫）。
- 不变量：日志落 `<FIREFLY_RUNTIME_ROOT>/logs/`（与 `firefly_diagnostics.py` 同一个根），追加写不覆盖上一次启动；文本一律 UTF-8（启动器给子进程 `PYTHONUTF8=1`）；`httpx` logger 降到 WARNING；测试里 `import main` 不往仓库写文件。uvicorn 自己的 access/error 流仍在 boot 日志里（不进 `server.log`），由 `prune_boot_logs` 按 7 天 / 100MB 收。

### 启动失败可见性（#363）

- 稳定符号：`tools/check_dependencies.py`（`REQUIRED` 依赖表、`--names-only`、`--probe`、`--extra-modules`、退出码 0/1）；`tools/show-firefly-failure.ps1`（`Get-FireflyBootLogTail`、`Show-FireflyFailure`）；调用点 `run.bat`、`tools/launch-firefly.ps1`、`tools/wait-for-local-server.ps1`。
- 不停机刷新（#458）：`tools/refresh-cache.ps1` 调用 `tools/refresh_cache.py` 清理源码目录的字节码、在 `app/asset_cache.py` 发布运行时版本；`app/static_pages.py` 在下次 HTML 响应中读取。失败通过 `[REFRESH] RESULT` 和非零退出码报告，不启动或终止服务。
- 最相关测试：`tests/test_dependency_preflight.py`（缺依赖逐个点名、给 PowerShell 的名单纯 ASCII、可选项缺失不算致命、真跑一遍 run.bat 与 安装依赖.bat 的失败路径、带中文的 .ps1 必须 BOM、run.bat 必须 CRLF 且除文件名外全 ASCII）。
- 不变量：PowerShell 5.1 按 OEM（本机 GBK）码页解码子进程输出，所以**给它的名单只能 ASCII**；中文文案只能由 Python 子进程（`PYTHONUTF8=1`）或带 BOM 的 .ps1 字面量出。`run.bat` 与 `安装依赖.bat` 保持 CRLF 行尾（LF 会被 cmd 砸成碎片）且自身全 ASCII；`安装依赖.bat` 要显示中文缺项清单得先 `chcp 65001`。体检用 stdlib `importlib.util.find_spec`，不用 `pkg_resources`（便携包的 `python310._pth` 下它连 `__file__` 都没有）；`--extra-modules` 的可选依赖缺失不阻断启动。

## ADR 索引

| 编号 | 标题 | 一句话 |
| --- | --- | --- |
| 0001 | 以智能画布作为产品核心 | 核心画布是产品演进中心，经典画布仅兼容迁移 |
| 0002 | 对话节点与提示词节点严格分离 | 消息不自动成为生图提示词，提取不建连线 |
| 0003 | 项目是自包含的数据归属边界 | 项目内容共同保存/复制/导出/回收/恢复 |
| 0004 | 保留在线多媒体生成并移除本地运行时 | 生成经远程 provider（HTTP 或 CLI 桥接） |
| 0005 | 删除原图在项目范围内生效 | **已被 ADR-0014 取代** |
| 0006 | 模型路由不得修改用户生成参数 | 路由只选执行模型，参数逐字节保留 |
| 0007 | 局部图片编辑由本地画布完成合成 | 局部修改/局部保留由本地合成拼回 |
| 0008 | Photoshop 返回结果始终创建新节点 | 不覆盖原图，保留来源关系 |
| 0009 | 萤火画布使用独立发布渠道 | 发布节奏与渠道独立 |
| 0010 | 以增量传输和 JSON 快照保存项目 | revision+快照持久化模型 |
| 0011 | 使用 .fly 作为项目交换文件 | 单文件导出/备份/分享，导入解包为新项目 |
| 0012 | Agent 使用独立节点 | 工具调用在画布上产生可观察任务或结果 |
| 0013 | 生成历史使用避让缩略图的底部抽屉 | 可折叠调高的历史抽屉 |
| 0014 | 生成输出项拥有独立身份 | 输出项/记录/任务/原件独立，删除单项不级联 |
| 0031 | 按改动验证 | 提交跑 L0、合入前跑 L1（依赖图选测 + 风险级强制套件），main 后台 L2 全量兜底 |

## 旧对话卡（#520、#523）

`tests/conversation_browser.py` 的 `browser-tracer` 从合成的已保存历史验证旧卡只读、媒体、Dock 及提示词提取。禁止新发送不等于停掉已有任务：`tests/test_conversation_ownership_392.py` 与 `tests/test_conversation_nodes.py` 通过生产挂载的状态 GET 验证历史回执恢复，不经过旧的发送受理接口。

## 画布前端模块地图（#154 渐进拆分）

画布前端是 classic `<script>`（非 ES module），按 `static/smart-canvas.html` 的 `<script src>` 顺序加载，
共享同一全局词法作用域。拆出的模块**只含顶层函数/类/状态声明，不含顶层可执行代码**，因此可以先于
`smart-canvas.js` 加载；最先加载的是 `canvas-node-types.js`（节点类型常量，因为 `canvas-core.js`
也要读它），其次是 `canvas-core.js`，它承载无状态工具与跨模块共享的
可变状态（`canvas`、`settings`、`params`、`selectedNode`）；`canvas-state.js` 的
`window.canvasState` 是状态容器属性，不是词法绑定。
按源码文本断言画布前端行为的测试，一律通过 `tests/canvas_frontend_sources.py::canvas_source()` 读取全部模块，
不要只读 `smart-canvas.js`；新增模块时同步 `CANVAS_SCRIPTS`，`tests/test_canvas_frontend_sources.py` 会守住它与 HTML 顺序一致。

| 模块 | 职责 | 最相关测试 |
| --- | --- | --- |
| `canvas-core.js` | 最早加载的核心层：无状态工具（`tr`/`escapeHtml`/`uid`/`nowMs` 等）与跨模块共享状态（`canvas`/`settings`/`params`） | `tests/test_canvas_core_layer.py` |
| `canvas-node-types.js` | 节点类型常量（8 种 NODE_TYPE_*，与 app/constants.py 逐值对齐；最先加载，因为 `canvas-core.js` 也要读它） | `tests/test_node_type_constants.py` |
| `canvas-state.js` | 跨模块可变状态容器（`window.canvasState`） | `tests/test_project_canvas_mutation_client.py` |
| `project-canvas-mutations.js` | 项目画布 mutation 客户端封装 | `tests/test_project_canvas_mutation_client.py` |
| `canvas-layout-utils.js` | 布局计算纯函数 | `tests/canvas_boundaries_browser.py` |
| `canvas-connections.js` | 连线创建、兼容校验与渲染 | `tests/edge_compatibility_browser.py`、`tests/canvas_module_units/test-canvas-connections.mjs` |
| `canvas-download.js` | 下载层：接收响应 blob、与 Content-Length 对账、落盘与按体积给撤销窗口（#223 不再静默产出 0 字节包；#225 回执回传） | `tests/canvas_module_units/test-canvas-download.mjs` |
| `canvas-media-history.js` | 项目媒体与历史抽屉 | `tests/history_drawer_browser.py`、`tests/test_creative_history_experience.py` |
| `canvas-undo.js` | 撤销/重做 | `tests/canvas_module_units/test-canvas-undo.mjs`、`tests/test_project_undo_stack.py` |
| `canvas-annotations.js` | 画布批注层（issue #272；#259 产品决策：批注=可持久画布对象）：图片节点批注钉/气泡/编辑器，锚定 node_id + 节点内归一化坐标 x/y∈[0,1]（随画板走）；持久化走 ops.db anno_* 租户（刷新恢复、可撤销——annotations 进 undo 快照）；孤儿批注（节点已删）隐藏不删库 | `tests/canvas_module_units/test-canvas-annotations.mjs` |
| `canvas-node-ops.js` | 节点增删、替换、分组等单节点操作 | `tests/canvas_module_units/test-canvas-node-ops.mjs` |
| `canvas-geometry.js` | 分数坐标（0..1 公共坐标）骨架：像素↔分数互转、矩形归一化、even-odd 点-多边形命中（自研；#255 票面所引 ComfyArt `utils.ts` 在参考仓库中不存在） | `tests/canvas_module_units/test-canvas-geometry.mjs` |
| `canvas-placement.js` | #246 freeSpot 落点扫描纯函数：从锚点向右扫描首个无碰撞空位（碰撞 → x = 碰撞盒 maxX + GAP(40)，200 步上限）+ 批量行排 `rowSpots`（ComfyArt `src/jobs.ts:231-243/:115-119` 算法移植）；createNodeFromMenu/候选池/素材粘贴的落点接线 | `tests/canvas_module_units/test-canvas-placement.mjs` |
| `canvas-vector-path.js` | ComfyArt `vectorPath.ts` MIT 移植：`scalePath`（归一化路径→像素）与 `nodesToPath`（贝塞尔节点→0..1 路径） | `tests/canvas_module_units/test-canvas-vector-path.mjs` |
| `canvas-image-toolbar.js` | 图片工具槽、常驻和键盘导航 | `tests/canvas_module_units/test-canvas-image-toolbar-514.mjs` |
| `canvas-image-color.js` | 浏览器调色 LUT、采样和非破坏性预览 | `tests/canvas_module_units/test-canvas-image-color-514.mjs` |
| `canvas-image-editor.js` | 图片编辑器：裁剪、旋转、预览导航与对比 | `tests/canvas_module_units/test-canvas-image-editor.mjs` |
| `canvas-layers.js` | 图像分层 + 图层面板：ComfyArt `layers.ts` 纯函数 MIT 移植（measure/overlap/crop/分区/掩膜合成）、图层 store、离屏 canvas 按层序合成导出 PNG | `tests/canvas_module_units/test-canvas-layers.mjs` |
| `canvas-snap.js` | 拖拽对齐吸附纯函数（`computeSnap` center/edge 阈值吸附 + 参考线坐标）与参考线 overlay（`FireflySnapUI`，调用方传容器，随视口变换） | `tests/canvas_module_units/test-canvas-snap.mjs` |
| `canvas-quick-edit.js` | 节点就地快速重命名（`openQuickEdit` 回调式 DOM 层）+ 右键操作卡可见性纯函数（`operationCardVisibility`/`quickEditRenameTarget`） | `tests/canvas_module_units/test-canvas-quick-edit.mjs` |
| `canvas-generation-cascade.js` | 级联与循环生成调度（生成输出项、下游目标、并行上限与停止） | `tests/node_flow_browser.py`、`tests/video_failure_browser.py` |
| `canvas-generation-tasks.js` | 生成任务提交、待恢复状态查询与失败重试；重开时旧生图意图只读查找 | `tests/generation_lifecycle_browser.py`、`tests/test_project_image_generation_ui.py`、`tests/test_project_video_generation_ui.py`（ADR-0017） |
| `canvas-agent-navigation.js` | #421 用户消息刻度：注入式导航、压缩命中、阅读段定位、键盘与摘要浮卡；`createAgentMessageNavigation` 提供 refresh/update/destroy | `tests/canvas_module_units/test-agent-navigation-421.mjs` |
| `canvas-agent-activity.js` | #410 临时节点活动描边、确认目标和默认关闭的跟随视角；`window.canvasAgentActivity` 注入依赖，不保存节点字段。D7 调 `setDiffMarks(projectId, [{node_id, kind:'added'或'modified', op_id, turn_id?}])` 替换权威差异标记（空列表清除，同节点最后一项生效）；仅点击标记派发 `studio-canvas-agent-diff-reveal`，detail 为 `{project_id, ...mark}`，不推断轮次或操作成功 | `tests/canvas_module_units/test-canvas-agent-activity-410.mjs` |
| `canvas-agent-completion.js` | #413 响应结束卡、按 entity/id/path 配对的操作差异、安全行内改词、操作及全部后代 / 真实逻辑轮撤销；`window.canvasAgentCompletion` 由 TUI 和核心惰性注入视图、确认、权威刷新与 D4 标记接口。未知轮次、保留日志和读取上限不冒充完整改动；无法确认的图片总数不显示，撤销生成节点的媒体保留在资源库和历史、不进回收区；历史 reducer 不执行写入 | `tests/canvas_module_units/test-canvas-agent-completion-413.mjs` |
| `canvas-agent-chat.js` | #415 本画布会话列表与消息搜索、独立只读正文定位；`window.canvasAgentChat` 由核心注入项目、TUI 注入节点/宿主生命周期。显式 node+host GET（含已删除 Agent），以真实 message_id/seq/turn_id 核验目标，只滚动阅读器；分页、扫描截断、旧轮未知和目标不可用均显式提示，不改活跃宿主、草稿、画布或视口。body portal 跨 TUI 重建保留搜索输入；close/forget/dispose 中止旧请求及监听 | `tests/canvas_module_units/test-canvas-agent-chat-415.mjs` |
| `canvas-result-retrieval.js` | #493 按权威项目/历史/单项身份取回已有结果；顶栏按次汇总、节点/历史逐格及全部取回、Agent 已有原结果卡。宿主能力显式注入，不发生成请求，不读核心私有全局；跨入口、项目切换及已保存资产身份由同一投影维护 | `tests/canvas_module_units/test-canvas-result-retrieval.mjs`、`tests/canvas_module_units/test-canvas-result-retrieval-ui4-493.mjs` |
| `canvas-agent-viewport.js` | #485 显式 viewport RPC：按实际 WS/项目/代次隔离；加载恢复后 ready，focus/zoom 绘制回执与新鲜 state，不改文档或输入焦点。`app/services/canvas_viewport.py` 的 `request_viewport/receive/invalidate_project` 承载候选、单 pending、3000ms unknown 和项目失效；校验中握手同样参与退役 | `tests/canvas_module_units/test-agent-viewport-485.mjs`、`tests/test_canvas_viewport_485.py` |
| `canvas-agent-tui.js` | Agent TUI 会话节点：WebSocket 事件、每宿主设置/只读历史、输入框工具条、消息导航与卡片渲染 | `tests/canvas_module_units/test-canvas-agent-tui.mjs`、`tests/agent_node_settings_browser.py` |
| `canvas-search.js` | #324 跨项目搜索面板（ADR-0026）：顶栏按钮开合、输入防抖 250ms 调 `GET /api/search/projects`、结果按项目分组；当前项目命中就地 `focusAndSelectNode`，其他项目跳转其画布 | `tests/test_cross_project_search.py`（后端 API） |
| `static/css/studio-foundation.css` | 三页共用的基础样式表（只它被所有页面 link）。#346：全局 `[hidden]{display:none !important}`——作者样式的 `display:flex/grid` 会赢掉浏览器 UA 的 `[hidden]`，这条把 hidden 语义钉回来 | `tests/test_canvas_hidden_attribute_semantics.py`（纯文本，走 unit-contract 分片与全量 pytest） |
| `canvas-chat-capture.js` | #515 普通 AI 对话标签页的手动采集接收层：同窗消息校验、提示词撤销、原图上传及视口落点；宿主能力显式注入 | `extensions/chat-dock/tests/`（扩展协议与浏览器中继） |
| `canvas-toolbar-tooltips.js` | #621 委托工具栏按钮的悬停、焦点气泡；复用按钮现有定位与动态文案，不依赖画布状态 | `tests/canvas_module_units/test-toolbar-tooltips-621.mjs` |
| `smart-canvas.js` | 主脚本：节点体渲染、提示词构建、`runGeneration` 编排与启动初始化 | 其余画布浏览器测试 |

`static/js/excel-import.js` 是独立 Excel 页面入口；#552 的确认键、原子追加和定向撤销见 `tests/test_excel_reimport_552.py`、`tests/excel_import_browser.py`。

## 注释规范

生产代码注释只用于解释以下六类内容，其余意图由命名、测试名与 ADR 表达：

1. **invariant**：必须长期成立的不变量及其破坏后果（例：`apply_mutations` 中 pendingTasks 服务端所有权合并）。
2. **race**：并发/时序竞争条件及其防护（例：`_lock` 保护、`RevisionConflict` 语义）。
3. **compatibility**：兼容性保留理由（例：`begin_image_generation` 委托 `begin_media_generation` 的向后兼容说明）。
4. **external side effect**：外部可观察副作用（例：`execute_project_cleanup` 不可撤销）。
5. **paid boundary**：付费/计费边界（例：真实 provider 调用点）。
6. **非显然 escaped defect cause**：曾经逃逸的缺陷根因（例：`.button` 的 `display:inline-flex` 覆盖 UA `[hidden]` 导致的 CSS 显隐缺陷）。

不在上述范围的一律不写注释；发现无注释难以理解时优先改名或补测试，而不是加注释。

## 模块拆分触发条件与拆分票原则

满足任一条件时，创建**独立 behavior-preserving 拆分票**（不混入功能改动）：

- 单文件 ≥ 约 2000 行，且内部存在清晰、可测试的领域边界（如存储核心按媒体/生成/清理/恢复子域切分）；
- 同一领域职责被 ≥ 3 个调用方以复制粘贴方式重复；
- 稳定公共符号跨领域混用导致本索引无法给出单一入口。

拆分票原则：只移动代码、不改行为、不新增功能、不顺手重构；先有红绿测试保护（领域测试先绿，拆分后仍绿）；每一步可独立 review。生产模块的重构/拆分不得搭车在本类文档票或其他功能票中完成。

## 本票边界声明

本票只新增本文档（`docs/agents/navigation-index.md`），未改动任何生产模块；自动化验证不访问真实或付费 provider。
