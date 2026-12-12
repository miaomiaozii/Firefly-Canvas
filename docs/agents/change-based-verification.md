# 按改动验证（#694）

规则和理由见 [ADR 0031](../adr/0031-change-based-verification.md)。这里只写怎么用。

## 提交（L0）

- `git commit` 自动跑 `tools/hooks/pre-commit`：把工作树（含未暂存改动）写成临时 tree，交给 `tools/tia/run_selected.py --layer L0`。
- 退出码：0 通过；1 有检查或测试红；3 选择器不敢选（缺图、图过期、环境不符、命中回退规则），hook 自动改跑 `python tools/quality_gate.py fast`。
- 返回 3 之前，L0 先跑这次改动命中的整仓扫描守卫（输出里的 `repo_scan`，如 #471 重名守卫），fast 档不含它们；红了返回 1，不再跑 fast。重名守卫、术语守卫和浏览器启动守卫按文件内容哈希缓存（#745），缓存热时三条合计约 3 秒，冷时约 16 秒。L0 默认 3 个进程，目标中位 ≤12 秒（r18 的 30 个提交回放中位 10.9 秒）。
- 规划超过 5 秒（大的计费或持久化改动）时，L0 只做逐文件检查，然后同样用退出码 3 退回 fast；输出里的 `full` 写着原因。
- 一次性跳过：`FIREFLY_SKIP_PRECOMMIT=1 git commit ...`，和原来一样。
- 退回旧的 fast 档（不跑 L0）：这一次 `FIREFLY_PRECOMMIT_GATE=fast git commit ...`；这个克隆 `git config firefly.precommitGate fast`（`--unset` 恢复）；所有人：把 `tools/hooks/pre-commit` 里的 `default_gate=l0` 改成 `fast` 提交合入。L0 误拦或卡住时先用这个。
- fast 档超过 30 秒只在 stderr 打 `[warning]`，退出码只看测试结果；300 秒才按卡死 kill，返回 124。
- 输出里 `run.known_red.failed` 是已知红清单里的红，不算失败；`went_green` 非空说明票修好了，删掉 `tools/tia/known_red.json` 里的条目再提交。
- 只看会跑什么、不执行：`python -B tools/tia/plan.py --graph "$(git rev-parse --git-common-dir)/tia/graph.json.gz" --head HEAD`。
- 不给 `--base` 时，差异从依赖图记录的提交算起。每次合入后都并图（见下文），这个提交就是你开分支时的 main；有人合入后没并图，差异会多含他的改动，只多选。

## 合入前（L1）

```
python -B tools/tia/run_selected.py --layer L1 --head HEAD --out <仓库外目录>
```

- `--workers` 默认 8，和全量分片数一样（L0 默认 3）。

- 不要给 `--base <合并基>`：图之后、合并基之前 main 上的改动图里没有，只看本票的差异会漏掉它们引入的新依赖。

- L1 默认插桩（约 2% 开销），`--out` 目录要留到合入后并图。`--no-instrument` 不插桩，但这次合入就并不了图。
- 直接执行到改动函数的测试文件（计划里的 `isolate`）各在新进程里跑，`--out` 里每个进程一份 `select-<名>.txt` 和日志。只在隔离进程里红、混跑时绿，说明有顺序依赖（如 #699 的共享 TLS 上下文），按红处理。
- 选中的串行估计超过全量一半时，输出里有 `sharded_full`，脚本自己改跑 `l2_full.py <工作树> --output-dir <out>/full --no-install`（日志 `<out>/l2_full.log`，约 16 分钟，工作树要干净、LF）。合入后并图用 `--from <out>/full`。理由见 ADR 0031「L1 选中过半改跑分片全量」。退出码 75 是磁盘余量不足、全量没有运行（#746），腾出空间后重跑，不能当通过。
- 0 才能合入。1 按红用例修。3 跑两套全量：`python -B tools/tia/l2_full.py <本票工作树> --output-dir <仓库外目录> --no-install`（工作树要干净、LF），退出码 0 才能合入；它和后台 L2 共用一把锁，同一时间只跑一个全量。
- release 级（版本、打包、依赖、启动脚本）一律两套全量，再跑 `python tools/verify_portable.py`。
- 觉得规则判低了，用 `--raise high` 或 `--raise release` 调高；不能调低。
- `risk_rules.json` 的 `l2_only` 用例选中了也不跑，列在输出的 `l2_only_deferred`，并图时记进图里，由 L2 补跑。改到它们所在的测试文件时照常在 L1 跑。
- 输出里的 `smoke_checklist` 是计费类改动的「建议真机冒烟」，只列不跑；要真跑必须经用户授权。
- L2 有没处理完的红时，禁止 push。

## 合入后并图

合入 main 后马上跑，秒级，不跑测试：

```
python -B tools/tia/merge_graph.py --commit <合入后的 main> --from <L1 的 --out 目录，或 l2_full --no-install 的目录>
python -B tools/tia/merge_graph.py --commit <合入后的 main>    # 只改文档、没跑 L1 的票
```

- 退出码 0 已前移。3 拒绝，图原样不动，原因在输出的 `refused` 里。常见原因：别的票先并了图（你的 L1 是按旧图选的）、合入时又变基过（测过的树和合入的树不同）。被拒不用补跑：下一次选择只会多选，L2 重建时归位。
- 为什么安全、哪些依赖不在论证里，见 ADR 0031「合入后增量并图」。

## 合入后安全网（L2）

main 上每 5 张票或每天一次，先到者为准。命中回退规则、合入前却没用 `l2_full.py --no-install` 跑全量的提交，合入后立即跑。在一个干净的 main 检出上：

```
python -B tools/tia/l2_full.py <main 工作树> --output-dir <仓库外目录> --background
```

- 进度看 `<目录>/progress`，最后一行是 `end`。退出码 0 表示依赖图已替换；1 表示保留旧图，原因在 `decision.json`；75 表示磁盘余量不足、全量没有运行（#746），不算红也不算绿，腾出空间后重跑。
- `risk_rules.json` 里标了 `"l2": true` 的套件命令 L2 也跑（目前只有计费套件的 `tools/validate_model_specs.py`），日志在 `<目录>/commands/`；红了保留旧图，原因写进 `decision.json` 的 `reasons`。路径套件和便携版自检不标。
- 只有 loadonly（全量红、单独重跑通过）时不用归因：图照常替换，把用例记进稳定性票（如 #691）。脚本会把 fullpytest 判的 loadonly 逐条在新进程里再跑一次，仍红的列在 `decision.json` 的 `red_alone`，和 `.new` 一样要归因。重跑时回到 xfail 标记判出的失败也算通过（#750）：认的是标记的判定，写了 `raises` 时异常必须匹配，没写时任何异常都算，不要求 `strict`；用例体里调 `pytest.xfail()` 不算。分片里 XPASS、重跑回到缺口的也判 loadonly。重跑 XPASS、抛别的异常、skip、xfail 之后 teardown 报错或照旧失败仍是红。缺口真修好时重跑同样 XPASS、判 new，所以 #730「缺口修好后会变红」不受影响。
- 有红时（`.new` 非空）：在最近 5 张票里二分（用 `run_selected.py --layer L1 --base <票前> --head <票后>` 看那条红用例有没有被选中），归因到票，写进归因文件 `{"<nodeid>": "#票号 说明"}`，然后：

```
python -B tools/tia/l2_full.py <main 工作树> --output-dir <同一目录> --reuse --attributed <归因文件>
```

- 已知红清单里的红自动按条目的票号归因，不用写进归因文件。`decision.json` 的 `known_red.went_green` 非空就去删条目，`problems` 非空（如票已关）就修清单。
- `l2_only` 的用例红了：`decision.json` 的 `l2_only_suspects` 列出推迟过它的合入，从里面找票归因。
- 归因后必须补盲区：被漏选的红要么补探针记录，要么在 `tools/tia/select_tests.py` 或 `tools/tia/risk_rules.json`（`repo_scan` 等）加显式名单或回退规则，并在 `tests/test_tia_selection_694.py` 加一条用例。

## 依赖图

- 位置：`git rev-parse --git-common-dir` 下的 `tia/graph.json.gz`，所有工作树共用，不入库；旧图 `graph.prev.json.gz`。
- 每次装图（L2 或并图）还另存一份 `tia/graphs/<提交>.json.gz`，只留最近 8 份（约 10 MB，#768）。L0/L1 先用当前图；它读不出或不是 HEAD 的祖先（分支落后 main），就改用这些图里最新的、是祖先的那份，diff 从那份图的提交算，下一条的两个期限也对它算。输出里的 `graph_commit`、`graph` 写着用的是哪份。基于的图已被挤出 8 份（main 之后又装了 8 次以上）才退成全量，这时先变基到新 main。显式 `--graph` 和 `--replay` 不换图。按旧图跑的插桩 L1 合入后并图会被拒（见上节），不用补跑。
- 图的提交落后超过 50 个提交，或距上次整图重建（L2 或回退全量）超过 50 个提交，即视为过期，L0/L1 都退回全量。增量并图不重置后一个期限，所以 L2 停摆时提交仍会变慢。
- 成本档：`python -B tools/tia/cost_tiers.py` 打印每个测试文件的快/中/慢档，数据来自 `tools/fullpytest_durations.json`。刷新：用 L2 输出目录里的 `seed/durations.json` 替换后提交。改这张表不回退全量，会选 `tests/test_fullpytest_durations_694.py`（用 `fullpytest_par` 和 `cost_tiers` 各读一遍并校验）和图里读它的测试；改 `tools/fullpytest_par.py` 仍回退。

## 不进门禁的测试代码

L0–L2 都不跑的测试代码只有下面两类，都靠手动跑（#716 盘点后登记）。新写的测试脚本要么进门禁（被 pytest 收集、列进 `tests/test_browser_runner_journeys.py` 的 `CASES` 或 `tests/browser_manifest_journeys.py` 的 `MANIFEST_CASES`、由收集到的测试拉起、或者挂进 `tools/tia/risk_rules.json` 的路径套件），要么登记到这里并写明理由，否则删掉。

路径套件只在 L1 跑，而且只在改到套件规则列出的路径时跑，L2 不跑：`floating-panels-638`、`history-partial-641`（Playwright 无头）和 `settings-browser`（三个设置页 runner，离线、假 pi）。规则路径要和脚本实际读的文件一致，`tests/test_tia_selection_694.py` 会核对。#716 删掉的浏览器 runner 从 git 历史取回：`git show 85b9af51:tests/<文件名>`。

- `tools/e2e/*.sh`、`tools/e2e/scenario_preamble.js`、`tools/e2e_qa.sh`、`tools/e2e_shot_diff.py`：#360 的真浏览器验收，起隔离的 31xx 实例，用 Tabbit 发真实指针事件。只在 L3 或改到对应交互时手动跑：`python tests/tabbit_e2e_evidence.py --suite tools/e2e_qa.sh`（场景脚本同理），截图对比用 `python tools/e2e_shot_diff.py`。驱动 `tests/tabbit_e2e_evidence.py` 和夹具 `tools/e2e/e2e_harness.py` 本身由 `tests/test_tabbit_e2e_runner.py` 覆盖。
- `tests/eval/agent_plan/tool_cases.py`：真实附件 → 对话 → REST/MCP 工具评测，要库外夹具，文件名不带 `test_`，默认不收集。用法见 `tests/eval/agent_plan/README.md`。

## 常见坑

- 新加的测试 helper、夹具文件、浏览器旅程，在下一次 L2 之前图里没有记录。改到的测试文件会被直接选中，但「被新文件读的旧文件」要等 L2 后才有边。
- 先列目录再逐个读的守卫（`git ls-files`、`rglob`、`glob`、`os.walk`，如 #471 重名守卫）对新增文件是盲的，靠 `tools/tia/risk_rules.json` 的 `repo_scan` 名单按路径触发（来源：#730 eb525322）。新写这类守卫要加一条：nodeid、触发 glob、实测秒数、why、source；超过 15 秒的只在 L1 跑。
- 重名守卫、术语守卫、浏览器启动守卫的缓存在 `<git-common-dir>/tia/dup-guard-ast-745.json`、`terminology-guard-745.json` 和 `browser-launch-745.json`，不进工作树。损坏、版本不符（Python 版本、守卫文件或 `tests/scan_guard_cache.py` 变了）时整体作废重扫。怀疑缓存时用 `FIREFLY_GUARD_CACHE=off` 跑一遍对照（直接跑 pytest、`quality_gate.py` 和 L0 都生效，门禁会把它透传给子进程），或直接删这三个文件。多个工作树共用同一个缓存文件，守卫版本不同的工作树轮流跑会互相作废，只影响速度。
- L0 装箱时，整仓扫描守卫按 `risk_rules.json` 里 `repo_scan` 记的秒数算，不按图里的秒数。图里的秒数是构图时满载、未缓存测出来的，偏大。守卫变快或变慢后要改这里的秒数。
- 断言绝对墙钟预算的用例（如 `tests/test_project_store.py` 的 500 节点容量用例、`tests/test_soon_native_watchdog_726.py` 的 2 秒任务预算用例）要标 `@pytest.mark.solo`。全量和 L0/L1 把它们从并行 worker 里拿出来，所有 worker 结束后在一个进程里跑，日志是 `<label>-solo.log`（L0/L1 是 `solo.log`，清单在 `select-solo.txt`）。结果和分片的一样计入红、绿和 loadonly，solo 进程超时或丢用例判 broken。只有一个并发槽时就地跑，插桩时除外。插桩运行里，solo 进程的依赖探针不装审计钩子，改为包住读文件和枚举目录的入口函数，因为审计钩子会让 500 节点用例慢一倍。「超时生效」「不阻塞」类的时间断言不要加这个标记，改成相对上限或事件判断（清单见 #764）。理由见 ADR 0031「断言绝对墙钟预算的用例」。
- 探针看不到原生脚本（`.ps1`、`.bat` 等）读了什么，改它们一律回退全量。
- L0 的逐文件检查只拦这次带进来的问题。这次把 LF 改成 CRLF 会判红（6ba24d15 对 `tests/tabbit_e2e_evidence.py` 就是这样，fast 档不查换行，没拦住）。base 上已经是 CRLF 的文件再改，不判红。`static/` 以外的 js 过不了 `node --check` 时，会再按异步函数体编译一次，Tabbit 任务脚本（`tests/tabbit_quiet_exit.js`）靠这一步通过；`static/` 下的不放宽。
- chat-dock 扩展的 `node --test` 脚本不在 pytest 里，图里没有它们。改 `extensions/chat-dock/`、`static/js/chat-dock-client.js`、`static/img/firefly-logo.*` 时由 `risk_rules.json` 的 `chat-dock` 规则强制跑：vm 脚本在 L0，Playwright 脚本在 L1。新增脚本要加进这个套件（`tests/test_tia_selection_694.py` 会核对套件和仓库里的 `*.test.cjs` 一致）。
- 用 `python -I` 或 `-E` 起的子进程不加载探针。这类测试由 `select_tests.ISOLATED_PYTHON` 在非文档改动时整文件选中（来源：#571 wire 测试的漏检）。新测试要是用别的写法起隔离子进程（比如参数先放进变量里），正则识别不到，要改正则。
