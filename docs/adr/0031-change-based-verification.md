# ADR 0031：按改动选测试，分四层验证

状态：接受（#694）。

## 背景

每张票合入前跑两套全量（非 Agent 约 13 分钟、Agent 约 8 分钟），提交前跑 fast 门禁（约 25 秒）。fast 门禁是固定的 9 步，和改了什么无关；#685、#676、#697、#700 都是 fast 门禁全绿、全量才红。

## 决策

### 依赖图

- 插桩全量记录每条测试实际用到的东西：Python 函数（`sys.monitoring`）、文件读取和目录枚举（audit hook）、子进程命令行、Node 模块和 `fs` 读取（`module.registerHooks`）、浏览器旅程经服务端读到的静态文件。子进程的记录并入起它的那条测试。
- 图放在 `git rev-parse --git-common-dir` 下的 `tia/graph.json.gz`，所有工作树共用，不入库。`.pyc` 统一写到同目录的 `pycache`（`PYTHONPYCACHEPREFIX`），工作树里不留 `.pyc`。
- 改动映射：`.py` 用 AST 比对到函数（装饰器、类体、模块级代码改动算整个模块）；`app/data/model_specs.json` 按条目比对；其他文件按「谁读过、谁枚举过它的目录」选。
- 选择器宁多勿漏。拿不准时退回全量，不猜。

### 四层

| 层 | 触发 | 跑什么 | 时间 |
|---|---|---|---|
| L0 提交 | `tools/hooks/pre-commit` 调 `tools/tia/run_selected.py --layer L0` | 改动文件的逐文件检查（node-check、py-compile、json-parse、utf8-lf，改 static 下的 js/html 时加 i18n-validate，改文档时加 doc-link-check）；图选中的 fast 门禁测试；其他快档测试在 8 秒预算内按「改到的测试文件优先、再按耗时从小到大」填；计费级的 AST 沙箱哨兵；命中的整仓扫描守卫 | 中位 ≤12 秒；#745 给重名、术语、浏览器启动守卫加缓存，L0 改 3 进程后，30 个提交回放中位 10.9 秒 |
| L1 合入前 | 每张票合入前 `run_selected.py --layer L1`（默认 8 个 worker，和全量分片数相同）；合入后 `merge_graph.py` 并图 | 图选中的全部测试（含选中的浏览器旅程和 Agent 套件）加风险级别的强制套件和命中的整仓扫描守卫，插桩运行；串行估计超过全量一半时改跑分片全量 | 中位约 2 分钟 |
| L2 合入后安全网 | main 每 5 张票或每天一次，先到者为准；命中回退规则、合入前没用 `l2_full.py --no-install` 跑全量的提交，合入后立即跑 | `tools/tia/l2_full.py`：两套插桩全量，顺带重建依赖图 | 约 21 分钟，后台跑 |
| L3 发版 | 发版、打便携包 | 两套全量、`tools/verify_portable.py`、经用户授权的少量真实付费冒烟 | 全量加人工 |

- 只改文档或注释（`.py` 的 AST 不变）的提交只跑 L0。
- 成本档按 `tools/fullpytest_durations.json` 的文件耗时自动划分：快档 <5 秒，慢档 >60 秒（含浏览器旅程），其余中档。慢档只在 L1 被选中时跑，或者在 L2 跑。

### 风险级别

- 规则在 `tools/tia/risk_rules.json`，按路径匹配，取第一条命中的规则。一次提交取最高级别。可以用 `--raise` 调高，不能调低。没有命中任何规则的文件按 high 处理并告警。
- low（纯样式、文案、i18n 数据、文档）：免掉后端强制套件，**不免依赖图选择**；加受影响页面的截图冒烟旅程。#685、#676 都是只改 CSS，却让读 CSS 源码的契约测试变红。
- medium（单个前端功能或后端接口）：只靠依赖图选择。
- high-计费（模型规格、生成、服务商、计费路由等）：加计费套件和 `tools/validate_model_specs.py`；`tests/test_*_493.py` 这类用 AST 把函数抠进沙箱的测试在 L0 也必跑（新加的模块级 helper 不在沙箱里时会 NameError，图看不出来）。另出「建议真机冒烟」清单，只列不跑。
- high-持久化（全局设置、项目存储、迁移、启停保存、备份）：加持久化套件。
- release（版本号、打包、依赖、启动脚本）：两套全量加便携自检。

### 回退规则（`run_selected.py` 退出码 3）

L0 收到 3 时退回 `tools/quality_gate.py fast`，所以 L0 不会比原来的 fast 门禁弱。L0 在返回 3 之前，先跑这次改动命中的整仓扫描守卫（见下文），红了直接返回 1。L1 收到 3 时跑两套全量。触发条件：

- 图缺失、读不出来、记录的提交不在当前历史里、落后超过 50 个提交、距上次整图重建超过 50 个提交、构图时的 Python 或 Node 版本和本机不同、图标记为不完整。
- 改到 `pytest.ini`、任何 `conftest.py`、`tests/stubs/`、`tools/quality_gate.py`、`tools/fullpytest_par.py`、`tools/tia/`、`tools/process_tree.py`、`requirements*`、`package*.json`、`jsconfig.json`、`packages/`、`.python-version`、`.nvmrc`、`tools/python_version_guard.py`、`sitecustomize.py`。
- 一次改动超过 200 个文件。
- 改到原生脚本（`.ps1`、`.bat`、`.cmd`、`.vbs`、`.sh`、`.cs`）：探针看不到它们读了什么。
- 改到图里从没有测试读过的文件类型，且不属于文档类：退回全量并告警。
- 只对 L0：规划超过 5 秒（`run_selected.PLAN_BUDGET_SECONDS`）。这时只做逐文件检查，再退回 fast，不退回全量；输出里写明原因。L1 本身要跑几分钟，规划不设上限。来源：#690 的合入（4a9dcabe）规划曾要 77.65 秒，优化后 7.09 秒；回放 44 个 main 提交，满载下仍有 6 个超过 5 秒，全是 high 级。

另有五条显式名单补探针的盲区。它们不退回全量，只把名单里的测试加进选择：

- 整仓扫描守卫（`risk_rules.json` 的 `repo_scan`，见下文），含 #471 重名守卫。
- 改到后端指纹实现或增删后端 `.py` 时，选指纹相关测试（#488）。
- 只要不是只改文档，就选所有用 `python -I` 或 `-E` 起子进程的测试文件（`select_tests.ISOLATED_PYTHON`，在 head 上用 `git grep` 现扫）。这类子进程不读 `PYTHONPATH`，guard 的 sitecustomize 和探针都加载不进去，图里只有父进程那一侧的依赖。来源：#694 阶段 3 的变异批量全量里，`tests/test_image_adapter_wire_571.py`（#571）变红了，但依赖图没有选中它。
- 改到 `extensions/chat-dock/`、`static/js/chat-dock-client.js` 或 `static/img/firefly-logo.*` 时（`risk_rules.json` 的 `chat-dock` 规则，medium），`extensions/chat-dock/tests/` 下 4 个纯 vm 的 `node --test` 脚本进 L0（约 1 秒），4 个 Playwright 脚本进 L1（约 64 秒）。这些脚本不在 pytest 里，插桩全量从来没跑过它们，图里没有边。来源：#694 阶段 3 的孤儿脚本清单；8 个变异里 7 个改代码的全部被这组脚本抓到（5 个在 L0，2 个在 L1），改 README 的只跑 L0。

- 改到分片权重表 `tools/fullpytest_durations.json`（`select_tests.SHARD_WEIGHTS`）时，选 `tests/test_fullpytest_durations_694.py`：用 `fullpytest_par.read_shard_weights` 和 `cost_tiers.load` 两个真读取方读仓库里的表，校验键是测试文件路径、值有限非负、能装进 8 个分片。这张表只决定全量怎么分片、L1 怎么分成本档，不改变任何测试的行为，所以不回退全量；分片变化可能暴露的顺序依赖由 L2 兜底。两个读取方都在 pytest 外运行，图里只记到整仓扫描的术语守卫，所以要名单。改 `tools/fullpytest_par.py` 本身仍回退。来源：裁定 2230 第 15 轮追加第 3 条。只刷新权重的 3107aee8 原来要跑两套全量；按新规则（图 @240ea2f0）L1 选 47 条，串行估 126.5 秒。

### 整仓扫描守卫（repo_scan）

有一类守卫的输入是文件树本身：`git ls-files`、`rglob`、`glob`、`os.walk` 列出文件，再逐个读或做 AST。探针只记下守卫读了列表里当时有的文件，新文件、新函数和它们没有边，依赖图选不到这类守卫。

- 来源：#730 的 eb525322 在 `tests/fault_injection/` 新加了顶层函数 `_encode`、`_run_adapter`、`_submit`、`_wait`，和仓库里已有的函数重名，#471 重名守卫变红。作者跑了 fast 档（9/9 通过），审查只跑了相关文件，到全量才发现。那个提交还改了 `tools/fullpytest_durations.json`，当时它在回退规则里，L0 退回 fast，而 fast 档不含这个守卫。
- 名单在 `tools/tia/risk_rules.json` 的 `repo_scan`：每条有 nodeid、触发路径 glob、秒数、why、source。改动路径命中触发 glob 就必选，不看依赖图，图缺失、规划超预算、命中回退规则时都照样算。
- 单条不超过 15 秒（`plan.REPO_SCAN_L0_SECONDS`）进 L0，不占 L0 的 8 秒预算；更慢的只进 L1。L0 要退回 fast 时，先跑命中的守卫（fast 档自己会跑的跳过），红了返回 1，绿了再返回 3。
- 盘点（#694 阶段 3 第 15 轮）：在 `tests/` 里搜 `rglob`、`glob`、`os.walk`、`os.listdir`、`git ls-files`/`ls-tree`、对仓库文件的 `ast.parse`，再对照依赖图里枚举过目录的测试，去掉只扫临时目录、夹具仓库、固定文件的。现有 24 条，串行共约 35 秒，最慢的是 #471 重名守卫，约 11.6 秒。
- 新写的守卫只要会列目录，就要加进名单；`tests/test_tia_selection_694.py` 会核对名单里的每条 nodeid 在仓库里存在。

### L1 选中过半改跑分片全量

L1 的串行估计超过全量串行的 50%（`plan.L1_FULL_SHARE`）时，计划里的 `L1.sharded_full` 写明原因，`run_selected.py --layer L1` 改跑 `l2_full.py <工作树> --output-dir <out>/full --no-install`（两套插桩全量，各 8 个分片），合入后照常用 `merge_graph.py --from <out>/full` 换成整图。

- 理由：L1 和全量都是 8 个进程，L1 的墙钟大约是选中比例乘全量墙钟（240ea2f0 的两套全量共约 980 秒）。过半时 L1 最多省约 490 秒，选中比例越高省得越少；而全量不受依赖图盲区的影响，合入后还能直接换整图，重置「距上次整图重建 50 个提交」的期限，清掉增量并图积累的偏差。
- 选中过半的都是大改动：第 14 轮按图 @240ea2f0 预演，35bd02f3..09b61544 占 47%、09b61544..68f00da0 占 42%、68f00da0..1f0e8405 占 64%，三个都是 high 级。
- l2_full 的退出码 0、1 原样交回；2（前置条件不满足，如工作树不干净）按 3 交回，由调用方跑两套全量；75 原样交回（见下节）。

### L2 与依赖图的替换

- `tools/tia/l2_full.py` 要求干净的 LF 工作树，进度写到输出目录的 `progress`，最后一行总是 `end`。
- 磁盘余量不足时 `fullpytest_par.py` 拒绝启动，退出码 75，不写 `.done`（#746）。l2_full 把它记成「没有运行」：不跑另一套，不记红也不记绿（`decision.json` 只有 `not_run` 和 `reasons`），不装图，自己也返回 75。不按 3 交回，因为两套全量会被同一块盘拒掉；75 也不和 0（通过）、1（保留旧图）混用。对这样的目录用 `--reuse` 也返回 75：它不重跑，被拒的那套仍然没有结果。
- 两套全量都给出结论、复跑后仍红的用例全部归因到票，才替换共享图（旧图留作 `graph.prev.json.gz`）。否则保留旧图，未归因清单写进 `decision.json`。
- 全量里红、单独重跑通过的用例记为 loadonly（只在满载时出现），不算漏检，不挡换图，也不禁止 push；清单写进 `decision.json`，并入稳定性票（12-11 的 591 4k-browser、396 deadline 并入 #691）。
- 「单独重跑」指每条在新进程里各跑一次（`l2_full.rerun_alone`），仍红的按红处理、要归因（`decision.json` 的 `red_alone`）。`fullpytest_par.py` 自己的复跑把同一分片的红用例放在一个进程里，前面的用例可能把共享状态预热，后面的就绿了。来源：#699 的共享 TLS 上下文。240ea2f0 的 L2 里 `tests/test_comfly_seedream_wire_583.py` 红 9 条，复跑后 7 条被记成 loadonly，单独跑全红。
- L2 的红不阻塞合入，但没处理完之前禁止下一次 push。处理是指：归因到具体票，并且补上依赖图的盲区（探针或显式名单）或回退规则，让同类改动下次在 L0/L1 就被选中。

### 合入后增量并图

合入后用 `tools/tia/merge_graph.py --commit <合入提交> --from <目录>` 把这次合入跑出的依赖并进共享图，图的提交号前移到合入提交。下一张票的 diff 只含它自己的改动，不再背着「上次 L2 之后 main 上的全部合入」。

- L1 默认插桩（开销约 2%），输出目录里留 `tia/` 和 `tia-run.json`。并图时，重跑过的测试换成新边；没重跑的测试保留旧边；删掉的测试文件、不再收集的用例从图里去掉；子进程、模块收集这类共享上下文取并集。
- L1 命中回退规则时，两套全量用 `tools/tia/l2_full.py <合入前的工作树> --output-dir <目录> --no-install` 跑：只建图不安装，合入后用同一个 `merge_graph.py --from <目录>` 换成整图。要求测过的树和合入提交的树相同。
- 只改文档或注释、不跑 L1 的合入：`merge_graph.py --commit <合入提交>`，不给 `--from`，只前移提交号。
- 拒绝并图、图原样不动的情况：图已被别的合入前移（L1 是按旧图选的）、L1 的 diff 不是从图的提交算的、测过的树和合入的树不同、L1 没过或没插桩、Python 或 Node 版本不符。拒绝后下一次 diff 从旧提交算，只多选，L2 重建时归位。

论证：一条测试没被选中，说明按图它没执行到任何改动的函数，也没读到、没枚举到任何改动的文件。它执行和读取的东西这次都没变，所以它的旧边仍然有效。被选中的测试重跑后拿到新边，包括这次新调用的函数和新读的文件。

边界：这个论证只覆盖探针看得见的依赖。动态派发到图里没有记录的实现、原生脚本、`python -I` 子进程、浏览器里执行的 JS、随时间或随机数变化的分支，都不在论证里，靠回退规则和显式名单兜底。增量只修改重跑过的测试，偏差会累积，所以整图仍由 L2 重建和校准：图里记着上次整图重建的提交（`meta.full_commit`），增量不延长这个期限，超过 50 个提交照样退回全量。L2 装图时，如果共享图已被增量前移到更新的提交，L2 的图提交号会更早，之后几次的 diff 会多含几次合入，只多选不漏选。

### 顺序依赖

L1 里直接执行到改动函数的测试文件（`plan.py` 的 `L1.isolate`）各起一个新进程跑，其余测试照常装箱。同一进程里排在前面的测试会预热共享状态，把只在冷启动时出现的红盖住。

- 来源：#699。L1 选中了 `tests/test_comfly_seedream_wire_583.py`，但同一进程里排在它前面的 `tests/test_bailian_qwen_image_provider.py` 先用了共享 TLS 上下文，L1 全绿。L2 的分片顺序不同，才红。按 #699 的改动跑这两个文件：同进程 11 条全过，隔离后 wire_583 红 9 条。
- 代价（回放 30 个 main 提交，估算）：额外墙钟中位 0 秒、P90 58.5 秒、最大 61.9 秒。直接触达的文件多时，才会多出这么多。
- 没选逆序或随机种子重跑：wire_583 逆序时前面仍有 9 个触达 TLS 的文件；200 个随机种子只有 12 个（6%）能让它排在这些文件前面。

### 已知红清单

main 上已知会红、有开着的票在修的用例，列在 `tools/tia/known_red.json`，跟代码一起评审（`tools/tia/known_red.py` 校验）。

- 每条写精确 nodeid（具体到用例和参数，不能是文件、类或通配符）、开着的票号、来源（在哪次运行里红的）和同意人。加条目要评审同意。最多 5 条，超过就整张清单作废。
- 清单里的测试照常跑。L0、L1 和并图不把它们的红算失败，在输出的 `run.known_red` 和 `tia-run.json` 的 `known_red` 里单列。
- 跑了没红（转绿）判不通过，要求删条目。worker 崩溃时不判转绿。
- 票关了条目还在，清单检查判红。L1 和 L2 用 `gh` 查票的状态，查不到也判红；L0 不联网，只查格式、条数和 nodeid 是否在依赖图里。有问题的条目不豁免任何红。
- L2 照样报告它们：红按条目的票号归因，转绿和清单问题写进 `decision.json` 的 `known_red`。
- 来源：#725 修好前，`tests/test_comfly_seedream_wire_583.py` 的 2 条在每次 L0 都红（图的 `not_passed` 每次都选中它们），每次提交都要绕过。

### 只在 L2 跑的用例

`tools/tia/risk_rules.json` 的 `l2_only` 列出几条慢用例（精确到参数），它们不进 L0/L1，只在 L2 的两套全量里跑。

- 代价：它们守的回归最多晚 5 张票（L2 的周期）发现。
- 归因：L1 选中却推迟的用例记进 `tia-run.json` 的 `l2_only_deferred`，并图时写进 `meta.increments`。L2 里它们红了，`decision.json` 的 `l2_only_suspects` 列出推迟过它的合入，红必须归因到其中一张票，和其他红一样挡换图。
- 改到用例所在的测试文件时不推迟：改测试的人要当场看到结果。
- 整文件或整类被选中时，运行时由 `select_plugin.py` 按计划里的 `exclude` 剔掉这几条，同文件的其他用例照跑。
- 当前 8 条（图 @240ea2f0 秒数）：#553 的 `[video-60s]`/`[image-60s]` 约 65/63 秒（`[*-12s]` 留在 L1 守同一路径）；#579 `restart_twice` 的 `n2-last`/`n3-first`/`n3-last` 各约 24 秒（`n2-first`、`n3-second` 留在 L1）；eval 轨迹 stub_check 约 52 秒；`test_agent_cli_boundary` 的子进程审计约 27 秒；#594 64 条删除上限约 27 秒。来源：#694 PHASE3 §15.7 第 7–11 项。
- 加条目要评审同意，写明 why 和 source。

### 断言绝对墙钟预算的用例（solo）

`pytest.ini` 的 `solo` 标记给断言绝对墙钟预算的用例。`tools/fullpytest_par.py` 和 `tools/tia/run_selected.py` 把它们从并行 worker 里拿出来，等所有 worker 结束后，在一个进程里按精确 nodeid 串行跑。

- 来源：#764。d192f8db 的 L2 里，500 节点用例（ADR 0010 的 2 秒保存、3 秒打开）红了：`apply: 2.078 s CPU, 2.125 s wall`。单跑 0.9–1.3 秒。CPU 时间预算看不见锁、磁盘和 fsync 的等待：每次 upsert 多睡 2 ms，CPU 检查仍是绿的。所以改回墙钟。墙钟只在没有并发时有意义，所以单独跑。
- 分片里的 worker 收集完，把 solo 用例从 items 里拿掉，列表写进 worker 目录的 `solo.txt`。不走 deselect，worker 照样能证明自己收集完整。worker 被杀时，列表也已经交出来了。
- solo 阶段用同一个 `--limit`、同一套网络和子进程守卫。结果并进同一份 `.failed`/`.new`/`.loadonly`，`.done` 多一项 `solo=N`，报告多一个 `solo` 键。solo 进程超时或收集数对不上判 broken，不判绿。
- 不丢用例：各分片收集数加 solo 收集数，等于不排除时的收集数。`tests/test_fullpytest_solo_764.py` 锁住这一条。
- `run_selected.py` 只有一个并发槽、又不插桩时就地跑，不另起进程（没有自己人抢核）。装箱时 solo 用例按 0 秒算；AST 看到的标记只用来估算，跑哪些以 worker 里 pytest 解析出的标记为准。
- 证据：8 个忙进程压在 2 个核上，留在分片里的 500 节点用例红，`5.825 s wall`（CPU 1.438 秒）。同样负载下，solo 阶段在压力停止后跑，绿（call 1.12 秒），这套全量墙钟多 3.4 秒。apply 慢 2 倍的变异，solo 阶段 3/3 红（2.2–2.4 秒）。每次 upsert 睡 2 ms 的变异红，`4.204 s wall`（CPU 1.172 秒）。
- 只给断言绝对预算、在全量里被并发挤红过的用例加标记。其他时间断言（「超时生效」「不阻塞」类）见 #764 清单：先改成相对上限或事件判断，不加 solo。
- solo 只去掉分片之间的争抢。别的代理同时跑的全量照样能挤红它们，这种红按 loadonly 处理。
- 插桩运行（L2 构图、插桩的 L1）里，solo 进程的依赖探针不装审计钩子。审计钩子装上就卸不掉，每个审计事件都要调它。500 节点用例里 deepcopy 调 `id()` 约 590 万次，每次都抛 `builtins.id` 事件。只装一个空钩子，apply 就慢 1.5 倍；装探针的钩子慢 2 倍多，满载与否都红（023c772a 的 L1：solo 阶段 `apply: 2.375 s CPU, 2.386 s wall`）。solo 进程，以及复跑了 solo 用例的复跑进程，由 `FIREFLY_QUALITY_GATE_FULLPYTEST_SOLO=1` 标出（复跑进程装着钩子时，500 节点用例复跑也必红，永远进不了 loadonly）。这两种进程里，探针改为包住 `open`、`os.open`、`os.listdir`、`os.scandir`、`sqlite3.connect` 和 `sys.audit`（子进程事件），调同一套处理函数。代价：绕开这些入口的读取（直接用 `_io.FileIO`、探针启动前就绑走的 `open`）记不到，所以只在这两种串行进程里这样做。复跑进程里的其他用例在分片里已经带钩子记过一遍，构图时两份记录取并集，不会少。5 个文件 163 条用例两种模式各跑一遍，依赖逐条比对：只差 2 处函数记录（一处线程时序，一处失败时才调的报告函数），读文件、枚举目录和子进程记录完全一致。`tests/test_fullpytest_solo_764.py` 锁住两种模式记录一致、solo 模式不装钩子、复跑 solo 用例时也带标记。插桩运行只有一个并发槽时，solo 用例也另起进程。

### fast 门禁的 30 秒只告警

`tools/quality_gate.py` 的 `MODE_BUDGETS["fast"] = 30` 是提示预算：超了在 stderr 打 `[warning]`，报告记 `termination.mode_budget_exceeded`，摘要记 `budget_exceeded`，不 kill、不改退出码。只有到 `MODE_HANG_LIMITS["fast"] = 300` 才按卡死处理：kill 步骤、退出码 124。

- 来源：满载时 fast 实测 28–32 秒（走查 600804b4：30.95/31.69 秒 rc 124、28.18 秒 rc 0）。机器忙不该挡提交，退出码只反映测试结果。真正的提速另开票。

### 回退到旧的 fast 档

L0 接管 pre-commit 影响所有人。`tools/hooks/pre-commit` 有三级开关，都回到 #694 之前的行为（只跑 `python tools/quality_gate.py fast`）：

- 这一次：`FIREFLY_PRECOMMIT_GATE=fast git commit ...`。
- 这个克隆：`git config firefly.precommitGate fast`；`git config --unset firefly.precommitGate` 恢复。
- 所有人：把 hook 里的 `default_gate=l0` 改成 `default_gate=fast`，提交合入。一行改动，不删工具、不删图。

不认识的值按 fast 跑并告警。`FIREFLY_SKIP_PRECOMMIT=1` 仍是一次性跳过全部检查。

### 影子期

切换后的前 5 张票，父代理照常跑 L1，同时加跑两套全量。任何一条全量红而 L1 没有选中，就退回「每张票跑全量」的门禁，并开票补选择器。5 张票都没有这种情况才结束影子期。

## 代价

- 依赖图只认插桩全量见过的行为。探针看不到的读取（原生脚本、浏览器内部、`git ls-files` 列出后再读的新文件）靠显式名单和回退规则补，名单需要在 L2 出红时持续维护。
- 图落后时选择器会多选，不会少选；距上次整图重建超过 50 个提交直接退回全量，所以 L2 停摆会让 L0/L1 变慢。
- L1 里直接触达改动的文件各起进程，回放 P90 多约 1 分钟。L0 规划超预算的提交走 fast，约 30 秒。
- L1 要插桩，多约 2% 时间；合入后多一步并图（不跑测试，秒级）。并图被拒绝时这次合入的依赖要等下一次 L2 才进图，期间只多选。
- L0 只是子集，L0 绿不等于能合入；合入以 L1 为准。
- `l2_only` 的 8 条用例守的回归最多晚 5 张票发现；8 条全被选中时，L1 省下的串行时间按图 @240ea2f0 合计约 305 秒。
- 已知红清单里的用例在票修好之前不挡任何一层；靠条数上限、票必须开着、转绿即红来限制。
- 整仓扫描守卫让 L0 变慢：按最近 50 个 main 提交的改动路径算，每个提交都命中至少一条，38 个命中 #471 重名守卫；命中的 L0 守卫串行中位 28.4 秒，2 进程装箱后墙钟下限中位 14.4 秒、最大 16.7 秒。命中回退规则的提交，在 fast 档之前也要多跑这一段（eb525322 实测 16.7 秒）。正确性优先，L0 目标因此从中位 12 秒放宽到 ≤20 秒（第 15 轮追加裁定 1）。#745 按文件内容哈希缓存重名守卫的 AST 和术语守卫的命中：r18 的 30 个提交交替回放，L0 中位 20.1 → 17.3 秒，结论逐条一致。第二步给 `tests/test_browser_process.py` 的整仓扫描也加同样的缓存（冷 6.9 → 热 0.3 秒），L0 从 2 进程改 3 进程，装箱时整仓扫描守卫按 `risk_rules.json` 记的热缓存秒数算：同 30 个提交再回放，中位 16.2 → 10.9 秒，P90 23.4 → 16.2 秒，选中的测试 30/30 相同。代价是每个 L0 多一个 pytest 进程（约 4 秒启动和收集，和别的进程并行）。剩下的时间主要是关键进程的启动、收集（中位 4.0 秒）和进程外的规划、逐文件检查（中位 3.3 秒）。
- L1 选中刚过半时改跑全量，最多比只跑选中的多花约 490 秒墙钟。
- solo 用例在分片之后串行跑，每套全量多出它们本身的时间和一个进程的启动。当前 2 条：500 节点容量用例，和 `tests/test_soon_native_watchdog_726.py` 的 2 秒任务预算用例。只有前一条时，合成负载实测多 3.4 秒。
