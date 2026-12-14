# 20. 画布前端继续拆分：以可测性为目标，不以反向引用数为目标

日期：2026-10-19
状态：已接受

关联：#154（拆分起点）、#173（核心下沉层，建立棘轮守卫）、#162（已否决 ES 模块改造）、
#194（模块独立单测）、`docs/adr/0001-smart-canvas-as-product-core.md`。

## 背景

#154 起把画布代码从 `static/js/smart-canvas.js` 往外拆，#173 又建了「核心下沉层」
`static/js/canvas-core.js`，并用 `tests/test_canvas_core_layer.py` 锁住每个模块对
`smart-canvas.js` 的反向引用处数（只许降不许升）。

反向引用从 1836 降到 606。但**这个指标开始误导**：它把「模块调用共享服务」和
「模块寄居在核心里的自己的代码」算成同一种东西，于是「继续降 606」听起来像进展，
实际可能只是在改数字。

`tests/test_canvas_core_layer.py:62` 早就记下这个待决项：

> 剩下的主要是 render / scheduleSave / shell / world 这类行为枢纽与 DOM 节点，
> 它们本来就该被模块调用；要继续降，得先判明哪些该注入、哪些该留在核心。

本 ADR 用 `tools/canvas_coupling_report.py`（本决策同时签进仓库）把构成测清楚，
据此定拆分策略。

## 实测构成（`python tools/canvas_coupling_report.py`，总数 606，与棘轮上限之和完全一致）

按核心里的声明形态：

| 形态 | 处数 | 占比 |
|---|---|---|
| `function` | 505 | 83.3% |
| `const` | 37 | 6.1% |
| `dom-ref` | 34 | 5.6% |
| `let` | 30 | 5.0% |

按「这个核心名字被几个模块引用」：

| | 名字数 | 处数 | 占比 |
|---|---|---|---|
| 只被 1 个模块引用 | 138 | 138 | 22.8% |
| 被 ≥2 个模块引用 | 39 | 468 | 77.2% |

按「这个核心名字被几个模块引用」（`--names` 输出；这是比声明形态更可行动的切分）：

| | 名字数 | 处数 | 占比 |
|---|---|---|---|
| 只被 1 个模块引用（该模块自己的代码寄居在核心） | 161 | 269 | 44.4% |
| 被 ≥2 个模块引用（真共享服务） | 39 | 337 | 55.6% |

只被 1 个模块引用的 161 个名字里：

- **71 个核心自己不调用** → 可以纯搬家，不造新依赖，共 122 处。分布：
  `canvas-media-history.js` 21、`canvas-image-editor.js` 19、`canvas-generation-tasks.js` 10、
  `canvas-generation-cascade.js` 7、`canvas-connections.js` 6、`canvas-node-ops.js` 6、
  `canvas-agent-tui.js` 2。
- **90 个核心自己也调用** → 搬走会造出「核心 → 模块」的反向依赖。
  核心内调用最多的：`renderAssetLibrary` 20、`activeComposerNode` 17、`renderDynamicParams` 14、
  `screenToWorld` 13、`selectedNodeIds` 9、`smartPreviewImgHtml` 9、`positionComposerForNode` 9、
  `savePromptDraftForCurrent` 9。

被 ≥2 个模块引用的 39 个共享服务里，`render` 62 处、`scheduleSave` 46 处，两个就占 108 处（17.8%）。
这 39 个已全部在 `CATEGORY_BY_NAME` 里人工分类（`hub` 327 处 / `state` 58 / `dom` 45 / `util` 2）；
剩下 174 处未分类的全是 solo 名字——它们不需要人工分类，`scope` 字段已经客观判出归属。

## 决策

### 目标重述：不是「降 606」，是「每个模块能独立测」+「核心不反向依赖模块」

理由：#194 已实测证明**独立可测性取决于模块要桩多少个不同的外部名字，不取决于引用处数**。
`canvas-undo.js` 29 个依赖名 → 15 个手写桩就能测，且有真实可观察行为；
`canvas-media-history.js` 210 个依赖名 → 就算处数降一半也测不动。
所以拿 606 当 KPI 会优化错的东西。

### 轨道 1（最高杠杆）：把 39 个共享服务变成显式接口

`canvas-core.js` 暴露一个明确的接口对象（例如 `canvasCore`），模块调
`canvasCore.render()` 而不是抓全局 `render`。

39 个自由全局名字 → 1 个接口对象。单测桩数量因此与「名字数」解耦：
以前每个自由名字要一个桩，现在一个接口对象就够。

**关键：这个改进在现有棘轮上几乎不可见**（还是 606 处，只是写法变成 `canvasCore.render`）。
所以必须同时给守卫加一个新指标：**自由全局引用数 vs 接口引用数**，
并让前者只许降。否则做完了看不出进展，会被误判为白干。

### 轨道 2（先做，建立机制）：搬走 71 个安全寄居名字

核心不调用、只被一个模块用 → 纯搬家，行为不变，不造新依赖。共 122 处（20.1%）。
**价值不在数字，在于建立「搬家 + 守卫验证」的流程和信心**，为轨道 3 铺路。

搬家顺序必须是「先确认目标模块在引用方之前加载」——classic script 的顶层
`function` 声明在该脚本执行时才建立全局绑定，跨脚本调用发生在运行期，
所以只要定义方脚本已加载就安全；但**加载期就使用**的情况要先查。

### 轨道 3（真正的结构债，长期）：解掉「核心也调用」的寄居函数

这些说明**核心不是叶子层**：它调用着本该属于模块的功能。
逐个判定，不能批量做：

- 是核心职责 → 留在核心（并把名字进 `CATEGORY_BY_NAME` 标 `hub`）；
- 是模块职责 → 先让核心改走事件或接口，再搬。

#### 轨道 3 的前提被实测推翻（2026-10-19，轨道 2 进行中）

本 ADR 初稿写的是「90 个 / 206 处」。**错**，两个原因：

1. 当时把「核心内部调用数 > 0」等同于「核心也调用」，没排除**模块自己调用自己定义的东西**；
2. 轨道 2 已把 40 个名字搬走，数字在变。

轨道 2 进行中重测（总数 542 / 161 名字）：

| 类 | 名字 | 引用 | 占比 |
|---|---|---|---|
| 真共享服务（≥2 模块引用，核心不调用） | 40 | 352 | 64.9% |
| 真共享服务（核心也调用） | 1 | 1 | 0.2% |
| 合法寄居（单 owner，核心不调用） | 31 | 49 | 9.0% |
| **真结构债（单 owner，核心也调用）** | **17** | **40** | **7.4%** |
| 已搬走 | 40 | 82 | 15.1% |
| 未分类 | 32 | 18 | 3.3% |

**结论：轨道 3 的规模是 17 个名字 / 40 处，不是 90 / 206。** 真结构债只占 7.4%。

#### 但上面的 17 / 40 无法从工具重现，轨道 3 的实际范围已重测（2026-10-21）

后来人（包括我）拿着「17 / 40」去排期时发现：**跑 `python tools/canvas_coupling_report.py` 得不出这两个数**。
查下去：

- `coupling()` / `summarize()` 的 `owners` 语义是「某模块引用了**声明在核心里**的名字」——方
  向刚好跟轨道 3 相反。它的 `blocked`（当前 108 个名字）全部 `declared_in_core_as: function`，
  即「核心自己的函数恰好被 1 个模块用了一次」——**#202 已经据此判完并关闭了轨道 3**
  （结论：全部留在核心，搬走会造出核心→模块正向依赖）。
- 本 ADR 那句「17 个已逐个列在 #202 评论里」是**空指针**：#202 评论里只有 97 / 160 和
  40 / 352 两组数，从没有 17 / 40。这两个数来自当时一个已丢的临时脚本。

重测（新增 `tools/canvas_coupling_report.py:reverse_coupling()`，已钉进
`tests/test_canvas_coupling_report.py:test_reverse_coupling_is_measurable_and_pinned`）：

| 口径 | 名字 | 核心侧引用处 |
|---|---|---|
| 核心引用模块声明的名字（反向总面） | **241** | **950** |
| 其中核心用得比 owner 模块自己还多（「搬早了」信号） | **170** | **798** |

（从 231/933/163/784 上漂：全部来自 #223 新建的 `canvas-download.js`——下载层从 smart-canvas.js
抽成模块后，核心改为按名调它的 4 个函数（downloadCanvasArchive / canvasReceiveBlob /
canvasSaveBlobAsFile / canvasDownloadSkipSummary）。这是 #154 要求的「核心调模块」方向，不是新债，
但口径就是口径，上漂就必须同步这里。）

（再到 236/940/167/790：#224 让素材抽屉的名字格改调 `canvas-media-history.js` 的
`markedItemDisplayName`（smart-canvas.js 两处：可见文本 + title）。同样是「核心调模块」方向，
目的是避免两处显示名逻辑分叉（回填后素材名全是 generated-N 这类默认名，直接拼 item.name 会一排重复）。）

（再到 237/941/168/791：#228 给已标记面板加「下载记录」入口，核心调 `canvas-download.js` 的
`canvasDownloadRecordsHtml`——记录存在下载模块那一侧，核心只负责把面板打开。方向不变。）

再到 237/940/167/789（#224 第三轮）：素材抽屉名字格原本在渲染行里内联调两次
`markedItemDisplayName`（可见文本 + title），换成一次整列级 `markedDisplayNames`——
同批同名同分钟的占位名（generated-N）单看一条分不出谁是谁，去歧义必须看整列。
核心引用少 1、「核心用得比 owner 多」的名字少 1（`markedItemDisplayName` 回到模块
内部调用）；`canvas-media-history.js` 的 owner 计数 59→60。

再到 241/950/170/798（#238 缩放自适应缩略图）：核心 `singleMediaHtml`/`applyViewport` 改调
`canvas-media-history.js` 的档位层（`smartNodePreviewTier` / `setPreviewUrlWidth` /
`mediaPreviewTierFor` / `isRealPreviewEndpoint`）——预览档位逻辑住在模块（紧邻
`smartMediaPreviewUrl`），核心只做接线。方向仍是「核心调模块」，不是新债；同时
smartVideoPreviewHtml/smartVideoFallbackHtml 从宿主上移到模块（与档位逻辑同居），
模块反向引用 98→99（+1，`displayMediaUrl` 经 canvasCore 接口）。

再到 241/948/170/797（wave1-live 合并态）：#249 Escape 栈迁移把 2 处核心内联 Escape 处理
结算进 `static/js/escape-stack.js`（dd67bdc 同因 -2），与 #238 的 +10 叠加后净 950→948、798→797。
合并树上的实测钉值以 `tests/test_canvas_coupling_report.py` 为准。

再到 246/957/173/803（2026-10-28 #260 切片）：批量重命名（`canvas-node-ops.js` 反向 60→68、
自由 17→23）+ Upscale 2K/4K/8K 档位菜单（`canvas-media-history.js` 反向 99→103、自由 51→54）。
两笔都是模块按名调核心的既有方向，非新债。

再到 246/959/174/806（2026-10-28 #256 图片节点右键「提取文字」）：核心 `smart-canvas.js`
新增 `createPromptNodeFromOcr`，调 `canvas-node-ops.js` 的 `createPromptNode`（1→2）与
`canvas-node-types.js` 的 `NODE_TYPE_IMAGE`（15→16）。方向是「核心调模块」，非新债；
`createPromptNode` 核心用次（2）超过 owner 自用处（1）进 core_dominant 口径（173→174），
调用点仅 2 处，不构成「搬早了」信号。

再到 246/964/174/811（2026-10-29 #253 交互套件）：`smart-canvas.js` 接线拖拽吸附
（canvas-snap.js）、就地快编（canvas-quick-edit.js）、tidy/快捷键扩表，新增 5 处
「核心调模块」引用，同名入 core_dominant（+5 调用点），方向非新债。

再到 247/965/175/812（2026-10-29 #251 undo 栈跨刷新持久化）：`smart-canvas.js`
loadCanvas 接线 `canvas-undo.js` 的 `restorePersistedUndoStack()`（1 处引用，
owner 分布 canvas-undo.js 15→16），方向「核心调模块」，非新债——
持久化/恢复逻辑全在 canvas-undo.js 内，核心只接线。

owner 分布：`canvas-media-history.js` 60、`canvas-image-editor.js` 54、`canvas-connections.js` 21、
`canvas-layout-utils.js` 16、`canvas-undo.js` 16、`canvas-generation-cascade.js` 15、
`canvas-node-ops.js` 13、`canvas-node-types.js` 8、`canvas-agent-tui.js` 7、`canvas-generation-tasks.js` 24、
`canvas-download.js` 5。
（`canvas-core.js` 已排除：核心调它是合法下层依赖。）

**两个口径都不是「债」的判定，只是证据。** 核心是 UI 编排层，调模块功能本身合法（正常组合关系）。
典型误判例：`NODE_TYPE_*` 常量核心用 24-28 处、owner 模块用 2 处——常量本来就是给全仓用的，
不是债。所以 167 这个数不能直接当工作量。

**轨道 3 现行结论：保持 #202 的判定（不搬）。** 若将来要重开，必须先逐名过一遍上表的
 `core_dominant_rows`，并区分「常量/工具——应共享」与「行为——可能真搬错了」。

其中 17 个有 12 个（27 处）集中在 `canvas-media-history.js`，而该模块有 210 个外部依赖名、
ADR 已判定不该写单测——**所以轨道 3 不能排在补测前面**。
（这句里的 17 / 12 / 27 同属下面被推翻的那组数，保留只为记录当时的推理。）

**修订后的顺序**：轨道 1（39-40 个共享服务显式化，占 65%）→ 轨道 4（补测）→ 轨道 3（17 个）。
轨道 3 的 17 个已逐个列在 #202 评论里，含建议分类。
（这句指针是空的——见下一节。#202 评论里没有 17 这个数字，而 #202 本身已关闭。）

### 轨道 1 完成后的实测结果：口径必须分清（2026-10-19）

**接口化不改变反向引用总数。** 调用还在，只是从裸全局名改成走 `canvasCore` 接口。
所以拿「反向引用总数」衡量轨道 1 会得到 0 收益的错误结论——这个坑我踩过一次。

`tools/canvas_coupling_report.py` 实测（`FREE_GLOBAL_REFERENCE_CEILINGS` 之和 = `free_total`，
`REVERSE_REFERENCE_CEILINGS` 之和 = `grand_total`，两个守卫测试强制对齐）：

| 口径 | 轨道 1 前 | 轨道 1 后 |
|---|---|---|
| 反向引用总数（`grand_total`） | 539 | **539（不变，设计如此）** |
| 自由全局引用（`free_total`） | 539 | **269（−50.1%）** |
| 接口引用（`interface_total`） | 0 | 270 |

按模块的自由侧变化：`canvas-generation-cascade.js` 147→42、`canvas-media-history.js` 83→36、
`canvas-image-editor.js` 87→41、`canvas-node-ops.js` 60→17、`canvas-connections.js` 41→12。

#### 轨道 1 完成：`canvas-generation-tasks.js`（2026-10-20，#199）

它是最后一个「自由侧 == 总数」的模块，即轨道 1 收益为 0 的唯一一块。实测：

| 口径 | 接口化前 | 接口化后 |
|---|---|---|
| 反向引用总数 | 113 | **113（不变，设计如此）** |
| 自由全局引用 | 113 | **35** |
| 独立外部自由名 | 42 | **22** |

20 个共享名字 / 78 处改走 `canvasCore`（提交 `c94f7c5`→`07836bf`）。棘轮 `FREE_GLOBAL_REFERENCE_CEILINGS["canvas-generation-tasks.js"]` 降到实测 35。
一个名字 `reducedAspectRatio` **回退保持裸引用**（`07836bf`）：接口化它触发了 `tests/test_project_image_generation_ui.py:97` 的源码契约断言（该断言钉死字面量 `return reducedAspectRatio(parsed.width, parsed.height)`），全量 1189 中 1 个失败。 worker 当时文件白名单不包含该测试文件，所以选择回退而不是跨范围改契约——**这是正确的边界行为，不是技术失败**。棘轮因此是实测 35 而非 34。
后续应按 `99453da`（#201 `isApiLikeEngine` 契约改成 `(?:canvasCore.)?` 前缀）的既有模式放宽该契约，再把这个名字接口化。轨道 1 的**技术**停止条件（“必须复制产品逻辑才能接口化就停”）**未命中**：21 个名字全部纯接口化，零逻辑副本。

**轨道 1 到此结束。** 剩下的自由引用集中在 `canvas-generation-cascade.js`(50) 和 `canvas-media-history.js`(51)，两者已在轨道 2/201 处理过，剩余部分是 ADR 判定不该搬的宿主耦合。

**轨道 1 真正的收益是「单测要桩的独立外部名字数」下降**，它由自由侧的独立名字数驱动，
不由总数驱动。棘轮因此拆成两套：`REVERSE_REFERENCE_CEILINGS`（总数）+
`FREE_GLOBAL_REFERENCE_CEILINGS`（自由侧），后者才是轨道 1 的执行机制。

### 轨道 4：按依赖面从小到大补测

`canvas-undo.js`(29，已完成) → `canvas-core.js`(已完成) → `canvas-connections.js`(已完成) → `canvas-generation-tasks.js`(#219，已完成) → `canvas-node-ops.js`(已完成) → `canvas-agent-tui.js`(已完成) → `canvas-image-editor.js`(纯计算核心，已完成)。

**轨道 1 完成后被解锁的下一块**：`canvas-generation-tasks.js` 现在独立外部自由名 = **22**，已经低于两个已判定「可测」的模块（`canvas-undo.js` 29 → 15 个手写桩、`canvas-connections.js` 28 → 15 个手写桩）。按本 ADR 的判据它现在进入可测范围，而它是 #197（刷新后恢复）与 #198（重放失败丢用户动作）两个真 bug 的所在地，当前无单测。

#### 该块已完成（2026-10-21，#219）

`tests/canvas_module_units/test-canvas-generation-tasks.mjs`：`node --test` → **tests 27 / pass 27 / fail 0 / skipped 0**；
全量 `Ran 1190 tests, OK`；门 `trial` → `verdict: passed`。
**有效性证据（不是「写了测试」就算）**：在 worktree 里把 `handlePendingActionReplayFailure` 的写回
分支禁用（`if(node)` → `if(false && node)`）→ **恰好 1 个 #198 用例变红**（`undefined !== 1`），
其余 26 个绿。这说明该用例真在盯那个行为，不是自我断言。
桩预算（文件头有清单）：13 个外部自由名由加载真实模块满足；26 个手写桩（20 零逻辑记录器 /
6 单行契约镜像）。
明确判为单测盖不住（没写假测试）：`runPromptLLMNode` / `runRunningHubGeneration` /
`runApiVideoGeneration`（依 smart-canvas.js 13 个未桩自由名，靠浏览器 runner 兜）；
`startJimengPoll` / `pollSmartCanvasTask` 的分钟级长轮询循环本身（只覆盖单次终态迁移）；
服务端 `idempotency_key` 去重（API 层负责）。

#### 该块已完成（2026-10-21，#199 轨道 4）：`canvas-agent-tui.js`

（顺序说明：它在 `canvas-node-ops.js` 之后做，不是按“从小到大”排；选它的理由就是下面那个
实测自由面——当时未测模块里最小的一块。）

选它的依据是实测自由面 **9 名 / 12 处**（全部是 `smart-canvas.js` 顶层声明），是当时全部未测
画布模块里最小的一块（对比 `canvas-node-ops.js` 17/14、`canvas-connections.js` 12/9）。

`tests/canvas_module_units/test-canvas-agent-tui.mjs`：`node --test` → **tests 54 / pass 54 / fail 0 / skipped 0**；
`tests.test_canvas_module_units` → **Ran 13 tests, OK**（该 runner 按 `test-*.mjs` 动态发现，新增文件
不用登记，以 12→13 的计数验证）；全量 **`Ran 1193 tests, OK`**。提交 `af2a862`/`1922d79`/`7849882`/`a790ef9`/`48bc7ac`。

**有效性证据（不是「写了测试」就算）**：worktree 里把 `handleAgentEvent` 的 `process_exited` 分支
`state.status = 'crashed'` 改成 `'dead'` → **恰好 1 个用例红**，其余 53 绿。另有 4 处独立变异，
各自只打红对应用例：删 `agentCardStatusHtml` 的 `disconnected` 分支 → 1 红；去掉
`cleanupAgentTuiState` 的 `agentTuiState.delete(nodeId)` → 2 红（两个 cleanup 用例）；
`message_update` 丢掉 `last.streaming` 判定 → 1 红；`renderMarkdown` 协议白名单去掉 `mailto:` → 1 红。

**桩预算：9 个外部自由名全部手写，复制产品逻辑的个数 = 0 → 停止条件未命中。**
1 个值传递记录器（`trf`）、2 个状态（`canvasId`/`sourceProjectId`）、4 个零逻辑记录器
（`imageLayout`/`nodeBodyHtml`/`render`/`centerViewportOnWorldPoint`）、2 个数据驱动
（`chatApiProviders`/`providerChatModels`）。`NODE_TYPE_AGENT`/`NODE_TYPE_TASK`、`canvas`/`tr`/
`escapeHtml`/`escapeAttr`/`nodeScale`、`canvasState` 由**加载真实模块**满足；`WebSocket`/`fetch`/
`prompt`/`console` 算浏览器表面积桩，不计入依赖面。
`trf` 故意不用 `smart-canvas.js:314-316` 的逐字镜像：假 `StudioI18n.t` 返回 `'i18n:'+key`、
里面没有 `{kind}` 占位符，逐字版会把代入值丢掉，所以做成记录器（把被代入的值拼回返回值），
这样才断言得出调用方真的传了 `kind`。

**顺带查出 3 个产品缺陷，已建单（本块只钉现状，未修）**：
**#220** `agentCardStatusHtml` 只分支 busy/connecting/error/disconnected，`retrying`/`crashed` 落到默认
「空闲」，而同文件 `agentNodeBodyHtml` 显示「重试中/已崩溃」——同一节点头部与正文互相矛盾；
**#221** `sendAgentCommand` 的 HTTP 回退路径 `fetch(...); return;`，`onSuccess`/`renderAgentNode` 只在
WS 路径执行 → WS 断开时点 abort，请求发出去了但 `state.status` 仍是 `busy`、控制按钮保持 `disabled`；
**#222** `turn_end` 从不把 `streaming: true` 的消息收尾（该标记只在追加增量时写入、无处清除）→
相邻两轮回复粘连（实测 `He`+`llo`+空 content 的 turn_end+`Next` ⇒ 仍是 1 条 `HelloNext`），
或同段文本被 `turn_end` 再推一条造成重复。

**单测盖不住（没写假测试）**：WebSocket 真实服务端行为（握手/断线重连/服务端事件时序）；
`showForkPicker` 的完整选择器 UI（真实实现就是 `window.prompt`，源码注释自陈 "In a full
implementation, this would be a UI picker"）；fork / switch-branch / model / autonomy / prompt 端点的
真实网络往返（fetch 是数据驱动桩，只验请求形态与本地状态）；渲染 HTML 的实际布局与 CSS。

**并发教训（流程层面）**：本块被两个 agent 各写了一遍。判活要看
`acp-delegate/del_*.activity` 的 mtime，**不能看 `.out`** —— `.out` 只在进程退出时写，我因此把一个
仍在跑的 worker 误判成零交付、自己写了一份，两边在同一文件上撞了一次（`af2a862` 一度把另一版
缩到 3 个用例）。最终由 worker 把那版 41 用例合并为基、补到 54，并逐个 `test(` 名比对确认零丢失。
以后同一模块的单测只派一个 worker。另外 worker 纠正了我两处误判：`trf` 桩的分类描述与实现不符；
我误判 `bindAgentNodeControls` 「单测盖不住」——`harness.makeElement` 支持按实例覆写 `querySelector`，
`test-canvas-connections.mjs` 的 `wireWorldQueries` 早就证了同法可行。

#### 该块已完成（2026-10-21）：`canvas-node-ops.js`

选它的依据是实测自由面 `17 处 / 14 名`（`canvas-node-ops.js 60 / 27 自由 17 / 14 可注入 11`），
低于已证可测的 `canvas-connections.js`，但它是唯一没单测的核心行为模块。

`tests/canvas_module_units/test-canvas-node-ops.mjs`（807 行）：`node --test` → **tests 25 / pass 25 / fail 0 / skipped 0**；
`tests.test_canvas_module_units + test_canvas_core_layer + test_canvas_coupling_report` → **Ran 32 tests, OK**；
全量 **`Ran 1192 tests, OK`**；门 `trial` → **`verdict: passed`, `final_exit_code: 0`**（200.1s）。
提交 `8242e81` / `a88b5ce` / `8700a7e`。

**有效性证据**：worktree 里移除 `deleteNodeFromButton` 的 #65「生成中禁删」守卫
→ **恰好 1 个用例红**（`deleteNodeFromButton: 生成中节点禁止删除（#65）`），其余 24 个绿。
浏览器 runner `node_flow_browser.py` / `node_e2e_browser.py` 均 EXIT=0（两者不收命令行参数，
内部用 `tempfile.TemporaryDirectory`，天然全新目录）。

**停止条件：数值阈值越线、实质判据未越线。** 我派的 brief 写了「桩数明显超过
`canvas-connections.js` 的 15 个就停」，实测 **20 个手写桩**，超了；但它们**全部是零逻辑
记录器（9）/ 数据驱动（8）/ 单行契约镜像（3），复制产品逻辑的个数 = 0**。7 个外部自由名
由**加载真实模块**满足（包含 `canvas-undo.js` 真实深快照撤销栈、`canvas-media-history.js`
的 #217 真实归档登记、`canvas-agent-tui.js` 真实 Map 清理）。所以 ADR 的实质判据（
「桩要开始重新实现产品逻辑就停」）**未命中**，本块保留。以后写 brief 时不要把桩个数当硬阈，
实质判据是「有没有第二套实现」。

**`canvas-core.js` 的「54」是错的**（本 ADR 初稿口径有误，#203 实测纠正）：按「不同外部自由名」
口径实测为 **18**，且对最近 4 个历史版本实测均为 14–18，从未到过 54。其中 9 个是 JS 内建、
6 个是 `harness.mjs` 已提供的浏览器全局、3 个是可直接加载真实模块的跨模块名——
**手写函数桩 0 个**（`043ab0a`，18 个 `node:test` 用例）。它是全部画布模块里最适合单测的一个。

#### 该块已完成（2026-10-21，#199 轨道 4）：`canvas-image-editor.js` —— 只测纯计算核心

**这块的难点不是自由名，是渲染。** 自由面只有 22 名（全部未测模块里最小的），但模块真实规模是
**2301 行 / 139 个顶层 function**（不是耦合报告里的 `89 / 39`——那是引用数/名字数，我一开始把它
当行数写进 brief，导致第一个 worker 按「小模块」做，烧掉 300 分钟零提交）。
脚本实测：**65 个顶层函数的自身函数体不碰 DOM/canvas**；真正的障碍是大量
`document.getElementById` + canvas 2D context + `ImageData` + `getBoundingClientRect`。

**因此本块主动限定范围，而不是去造假 DOM。** 给一个 2300 行的编辑器伪造 DOM + canvas 2D +
`ImageData`，那份脚手架本身就是「第二套假核心」——跟下面 `canvas-media-history.js` 不做单测是
同一个理由。渲染/DOM/像素路径写进「盖不住清单」，由浏览器 runner 兜。

`tests/canvas_module_units/test-canvas-image-editor.mjs`（1239 行）：`node --test` →
**tests 34 / pass 34 / fail 0 / skipped 0**；`tests.test_canvas_module_units` → **Ran 14 tests, OK**；
全量 **`Ran 1194 tests in 519.533s, OK`**；门 `trial` → **`verdict: passed`, `final_exit_code: 0`,
28 步全绿, 206.0s**。提交 `91ac16b`/`bdf081f`/`9e3576a`/`2e0ea51`/`df6c5d3`。

测的是参数整形/钳位（`validOutpaintSize`、`withOutpaintDisplaySettings`、
`stripOutpaintDisplaySettings`、`applyOutpaintSizeToSmartParams`、`clampCrop`/`clampOutpaint`/
`fitCropRectToAspect`/`cropRatioFromPreset`/`clampAspectCropToBounds`/`resizeCropFromDrag`/
`clampImageResizeScale`/`exceedsFourKStandard`/`textItemFont`）、宫格数学（`groupImageGridLayout`、
`gridJoinAutoDims`/`NaturalSize`/`BaseCellSize`/`ItemDisplaySize`/`VisualOrder`/`DragTarget`、
`gridSplitRects`、`gridLayoutFromRects`）、文本项与历史栈（`createEditTextItem`、`setBrushTool`、
`pushEditDrawHistory` 的 `EDIT_DRAW_HISTORY_MAX = 40` 截断、undo/redo 栈转移）。
其中 `groupImageGridLayout` 源码注释自陈「完美网格优先：整除且行数不超可见上限（8→4×2 / 2×4、
6→3×2、9→3×3），避免 3×2+2 这类缺角布局」——**这条注释之前没有任何测试锁着**。

**有效性证据**：4 处独立变异，每处只打红预期用例（红后回滚复绿）：评分向量去掉 `perfect` 项 →
1 红（完美网格用例）；`gridJoinDragTarget` 的 `*0.55` 改成 `*0.99` → 1 红；
`EDIT_DRAW_HISTORY_MAX` 40→41 → 1 红；`validOutpaintSize` 的 `w <= 0` 改成 `w < 0` → 2 红
（null 门 + 下游）。

**桩预算：`canvasCore.*` 等 hub 名字全是零逻辑记录器 → 复制产品逻辑个数 = 0，停止条件未命中。**
`reducedAspectRatio` / `isApiLikeEngine` / `MEDIA_GROUP_MAX_VISIBLE_ROWS` / `imageForDisplay` /
`mediaKindForItem` 定义在 hub `smart-canvas.js`（harness 加载不了 hub），所以用
`(w,h) => \`R(${w},${h})\`` 这类记录器断言「确实调了它 + 传的是取整后的 w/h」，
**不断言化简结果**；白名单正则 `/^\d+\s*:\s+\d+$/`（去空格）是模块自己的逻辑，直接断言
`'4 : 3'` → `'4:3'`；`cloneSmartSettings` 在真模块 `canvas-core.js` 里，加载真模块拿。

**顺带修了一个 harness 自己骗人的地方（正是本 ADR 要防的那类）**：`harness.mjs` 的
`classList.toggle` 不支持 DOM 标准的 `force` 参数，产品代码 `toggle('primary', active)` 被静默
当成单参翻转——假桩与真核心行为不一致。已按 DOM 语义补齐（`toggle(c)` 翻转、
`toggle(c, force)` 强制设置），全套件回归绿。

#### 不做 `canvas-media-history.js`（204 个跨模块自由标识符，实测）

**口径对账（重要，两个数字不是矛盾）**：耦合报告行里的 `自由 51 / 34 名字` 是**可注入自由名**
这个窄口径；210 这个老数字是**去重后由 hub 或其他 canvas 模块定义的自由标识符数**，
今天实测为 **204**（同文件另测：去重自由标识符总面 734）——所以旧数字站得住，
只是必须写清口径。本块的“不做”判断用的是 204 那个宽口径。
它自己需要维护——**真正要付出的代价是一份 200 多个名字、需要跟人一起维护的桩文件，
而且假核心跟真核心行为不一致时测试会骗人**（本块已经实际撞上一次：`harness.mjs` 的
`classList.toggle` 不支持 `force` 参数，产品代码被静默当成单参翻转）。
这才是真正的代价，不是做不到。

## 明确不做

- **ES 模块改造**：已由 #162 否决并实测理由——这套前端的协作完全建立在 classic script
  共享单一全局词法作用域之上（`canvas-core.js` 声明 `let settings`，
  `canvas-media-history.js` 直接读）。1502 个顶层声明全部停止共享，
  169 处跨文件类型比较 + 654 处反向引用 + 191 处正向引用都要改成 import/export，
  加载顺序语义同时变。真正想要的「依赖方向」已经用低成本拿到并有守卫锁住。
- **把 606 当 KPI 去降**：见上。55.6% 是对 39 个真共享服务的合法调用。
- **为了降数字把共享服务复制进各模块**：会造出多份实现，行为漂移不可测。

## 后果

- `tools/canvas_coupling_report.py` 成为拆分工作的入口工具；它的 `CATEGORY_BY_NAME`
  是人给的分类决定，工具会列出所有未分类名字，所以分类不完整时**可见**，不会悄悄退化。
  新增名字进核心时必须在这里补一行。
- 棘轮守卫保留，但**不再是唯一指标**；轨道 1 必须配一个新指标才有效。
- 「拆得越多越好」这个隐含假设被否掉：拆分的收益边界由「该模块能否独立测」判定。

再到 247/967/174/812（2026-10-29 #246 freeSpot 接线，叠于 #251 之上）：素材粘贴行排新增
NODE_TYPE_IMAGE 核心引用 +2；createPromptNode owner 侧 +1 退出核心主导体（175→174）；
core_dominant_core_refs +2/-2 对冲净 0。均系落点扫描接线的「核心调模块」方向，非新债。

再到 242/959/170/805（2026-10-29 #236 即梦服务商全量退役）：smart-canvas.js 删即梦模型
过滤/pill 区块与视频命令映射、canvas-generation-tasks.js 删 jimeng 发图/发视频/轮询/取回
整块（setNodeJimengPending、startJimengPoll、resumeJimengPendingNodes 等 9 个顶层名 +
JimengPendingSignal）、canvas-image-editor.js 删 jimengImageEditMode 等编辑态引用。四口径
全降（reverse_names -5、reverse_core_refs -8、core_dominant_names -4、
core_dominant_core_refs -7），每模块棘轮同步收紧（generation-tasks 116→101、
cascade 153→152、image-editor 89→87）。纯还债，无新耦合。

### #392 A2 2b-1：反向行显式分类，不改计数（2026-11-17）

A2 2a 相对之前的 253 个反向名字净增 2，到 a3fbcc4 为 255。保留真实职责：

| 名字 | owner | 分类与理由 |
|---|---|---|
| `finalizePendingCanvasUndo` | `canvas-undo.js` | `hub`：撤销动作封口，不能为减数搬进纯 core |
| `reconcileCanvasDeltaMediaReferences` | `canvas-media-history.js` | `util`：媒体物化身份到动作差量的纯变换 |
| `refreshProjectMediaLibraryItems` | `canvas-undo.js` | `hub`：刷新权威项目媒体列表，有 I/O |

`reverse_rows` 增加可见的 `category`；未分类仍明示 `unclassified`。分类不参与筛选、
分组或计数，既有 `reverse_names`、引用总数及 pinned/棘轮断言均不改。
**reverse 255，比 a3fbcc4 之前的 253 多 2，已分类，未消除。** 存量 pinned 漂移不在 A2 修。

四个 Agent 设置响应通过 `receiveAgentSettingsCanvas`（`hub`）进入既有权威接收和 pending
重放，不另造合并算法。该接口增加的引用按原口径计数，不因走 `canvasCore` 或已分类而豁免。

### #418：244→257 的逐名对账与 fast 守卫

以 3146f38 为旧钉值、936655c 为新值：244→257 是 **14 个新增、1 个消失**，
不是 13 个新增。以下分类仅标职责，不排除或折减任何引用；`hub` 为有状态/界面
行为服务，`state` 为配置。调用方向为核心编排模块，不能仅凭数量认定结构债。

| 新出现的反向名字（owner） | 分类和职责 |
|---|---|
| `agentHeadActionButtonsHtml`（agent-tui） | hub：Agent 菜单渲染（#407） |
| `bindAgentHeadControls`（agent-tui） | hub：Agent 头部 DOM 操作绑定（#407） |
| `normalizeAgentDockNodes`（agent-tui） | hub：维护唯一停靠节点（#407） |
| `syncAgentDock`（agent-tui） | hub：同步停靠 DOM 与布局（#407） |
| `rebuildMarkedAssetIdsFromNodeFlags`（media-history） | hub：从节点标记重建共享索引（#392 D3，review 接受） |
| `reconcileCanvasDeltaMediaReferences`（media-history） | util：动作差量媒体身份变换（#392） |
| `toggleGroupRefFrame`（node-ops） | hub：变更组参考框并记录历史（#323） |
| `UNDO_LIMIT`（undo） | state：撤销栈容量配置 |
| `canvasUndoConversationIntentsAllowed`（undo） | hub：恢复历史前校验实时会话意图（#392 D3，review 接受） |
| `finalizePendingCanvasUndo`（undo） | hub：撤销动作封口（#392） |
| `pushAgentHostSettingsUndo`（undo） | hub：记录已确认的 Agent 设置历史（#392） |
| `refreshProjectMediaLibraryItems`（undo） | hub：刷新权威媒体列表（#392） |
| `scheduleUndoStackPersist`（undo） | hub：防抖保存撤销栈 |
| `snapshotForUndo`（undo） | hub：读取画布状态生成快照 |

消失：`mergeSmartConnections`（connections）不再由核心引用；并不表示实现或所有
耦合消失。完整旧/新逐行对账以 `reverse_coupling()` 的 owner、名字及引用数为准。
`resumeSmartPendingActionResumes` 的核心引用 **2→3**（#392 A2 2b-2c，review
明确接受 +1）仍计入。以相同 #418 报告口径测隔离源码：#431 前 `fbb6299` 为
**257 / 961 / 172 / 783**；main 基线 `936655c` 为 **257 / 965 / 171 / 785**，
依次是名字、核心引用、核心主导名字、核心主导引用。见 #418 原票和两条 review 评论。

`e4f1095`（#431）净增四处，均在 `static/js/smart-canvas.js`：
`sortSmartHistoryLogs` 3→4（5263 行，owner `canvas-media-history.js`）；
`removeProjectOriginalUndoTokens` 2→3（6226 行，owner `canvas-undo.js`）；
`pushUndo` 31→32（6624 行，owner `canvas-undo.js`）；
`renderSmartCanvasHistory` 7→8（6625 行，owner `canvas-media-history.js`）。
同一提交还把 `mergeSmartHistoryRecordLists` 的 owner 自引从 0 增至 1，核心引用仍为 1，
不再满足核心引用严格多于 owner 的条件，因此核心主导名字 172→171、主导引用净增
3−1=2（783→785）；`sortSmartHistoryLogs` 从 3/5 到 4/4，仍不属主导集合。
后续 `8e54c0e`（#431）及 `936655c`（#432）未再改变这四项；这些是词频口径，
并非断言每个名字的所有出现都一定是运行时调用。

模块→核心棘轮按真实数重核（总数/自由侧；未列模块不变）：cascade 152/50→154/52，
media-history 103/54→105/55，node-ops 71/23→78/26，connections 41/12→42/12，
undo 7/7→8/7，agent-tui 12/12→43/39，image-editor 87/43→77/43。Agent 增长
来自停靠/导航及状态同步，非计数器误差；未分类的 `focusRevealNode`、
`isNodeSelected`、`focusAndSelectNode`、`hideRunTimerForNode`、`syncSelectionUi`
均为核心状态/界面服务，现按 hub 分类，8 处仍全计数。全表 **617 = 276 自由 + 341 接口**。

fast 运行完整核心层和报告套件；保留 30 秒预算，不豁免任何引用。对普通词字符名
采用单次词频扫描，含 `$` 等边界特殊名回退原正则，重叠接口引用逐名保持原语义；
合成边界及原始报告对账用于防止优化改口径。fast 中只把 JS 语法检查、离线类型
检查和耦合守卫并行（类型检查只向隔离工作区的 node_modules 解包，不修改源码），
使用已有每步骤独立事件流与失败聚合。一次串行实测 29.219 秒；三步并行的
fast 实测 23.953 秒（同机原基线 26.422 秒）；均不是跨机器耗时保证。隔离夹具给
模块添加一处 `render()` 后，真实逐模块棘轮报告 2 > 1；将该失败暴露给三步并行
fast 时整门 exit 1，恢复后通过，具体证据见本次 QA 记录。

### #395：并行 input 连线

相对 `9f4e294`，模块→核心总数 **617→616**（connections 42→41）；核心→模块
四项 **257 / 965 / 171 / 785 → 261 / 983 / 174 / 802**。核心新用
`disconnectConnections` 1、`isManagedAgentReference` 9、`managedAgentReferenceOrder` 2、
`smartConnectionDedupeKey` 4 次，统一拖拽、去重、保存和渲染所用的连线身份；
`rerouteSmartConnections` 2→3，节点合并复用重映射逻辑；媒体接线
`hydrateProjectMediaReferences` 7→8、`projectMediaUrl` 5→6，`NODE_TYPE_LOOP` 26→25。
新名字中除断开接口外，其他三个进入核心主导集合。这些是词频而非运行时调用数。

### #397：显式排版框

相对 `e97cf6a`，核心→模块四项 **261 / 983 / 174 / 802 → 261 / 992 / 174 / 811**。
独立批量卡按框内保存的几何渲染，复用 `BATCH_THUMB`（22→30）、
`BATCH_NODE_PAD_H`（3→4）、`BATCH_NODE_PAD_V`（3→4）、`BATCH_STATUSBAR_H`（2→3），
核心中直接引用 `NODE_TYPE_GROUP` 17→15。没有增加反向依赖的名字。

### #465：生图按所选服务商预检

相对 `671a20d`，核心→模块四项 **261 / 992 / 174 / 811 → 261 / 990 / 174 / 809**。
核心复用已勾选模型列表，直接引用 `canvas-media-history.js` 的 `apiProviders` 从 11 次减为 9 次。
模块→核心复用同一预检入口、合并两个路由分支的比例归一化，棘轮上限不变。

### #441：逐任务生成记录

核心→模块四项 **261 / 990 / 174 / 809 → 261 / 988 / 174 / 807**。
`runGeneration` 不再为图片、视频任务各额外汇总一条成功记录；
`addSmartGenerationHistory` 的核心引用 5→3，由任务续跑处按自身输出记账。
任务记录共享请求的 `run_id`，显式重试沿用原请求分组但取得新任务身份；
终态只能消费自身的占位，不能按同节点或同分组消费兄弟任务。旧无任务身份请求保留兼容语义。
模块→核心棘轮上限不变。

### #410：Agent 画布活动适配器

相对 `a6964cf`，核心→模块四项 **261 / 988 / 174 / 807 → 262 / 990 / 175 / 809**。
`smart-canvas.js` 读取一次公开适配器 `canvasAgentActivity`，通过 `configure` 注入项目、节点、元素和视口定位能力；
新模块不读取核心私有全局，模块→核心棘轮保持 0。核心另将 `isSmartAgentTaskNode` 注入适配器，引用 4→5。
公开适配器按真实编排职责分类为 `hub`，仍计入反向实测；精确总数和逐名守卫同步，不过滤引用、不提高棘轮上限。

### #413：响应结束、差异与撤销适配器

相对 `a648499` 全部 reverse_rows 对账，四项 **262 / 990 / 175 / 809 → 263 / 991 / 176 / 810**。
唯一新增核心引用是公开 `canvasAgentCompletion`（owner `canvas-agent-completion.js`，核心 1 / owner 0）；
核心仅惰性注入当前项目读口，TUI 注入视图生命周期、确认、既有权威画布刷新和 D4 标记回调。
按界面编排职责分类为 `hub`，不将私有状态搬进纯 core。其余行唯一变化为
`isSmartAgentNode` 的 owner 自引用 **7→8**（验证异步响应目标仍为存活 Agent），核心仍为 5，
不进入核心主导集合。没有其它 reverse 行计数变化。
新模块对核心总引用 / 自由引用均为 **0 / 0**，TUI 仍为 **40 / 36**；仅登记新模块零上限，
既有 REVERSE_REFERENCE_CEILINGS / FREE_GLOBAL_REFERENCE_CEILINGS、计数逻辑和分类统计口径不放宽。
逐名精确断言与四项实测同步；操作撤销不实现整画布快照回退，成功后仍走现有权威接收及 pending 重放。

#413 用户裁定方案 1（2026-11-21，issuecomment-7064538008）明确产品边界：无法证明完整、已结算的图片张数时不显示生成 / 失败总数；
`agent_end` 只标记响应结束。逐项撤销是操作及其全部后代，不是节点 / 字段选择；撤销生成节点后媒体保留在资源库和历史里，不进入 7 天回收区。
卡片及确认文案直接说明这些后果；不为补齐旧约定拼装计数、调用额外媒体删除接口，或绕过服务器的进行中 / 人工改动冲突检查。

### #415：本画布对话历史只读阅读器

相对 `95a880a`，核心→模块四项 **263 / 991 / 176 / 810 → 264 / 992 / 177 / 811**。
唯一新增核心引用为公开 `canvasAgentChat`（owner `canvas-agent-chat.js`，核心 1 / owner 0），
在既有界面编排入口注入项目身份；TUI 仅注入存活 Agent、宿主视图与生命周期读口。
按编排职责分类为 `hub`，不把模块私有状态塞进纯 core，不过滤引用。
`isSmartAgentNode` 的 owner 自引用 **8→10**（分别核验承载节点及会话是否仍在画布），核心仍为 5。
新模块总 / 自由引用上限 **0 / 0**；既有模块棘轮不变（TUI **40 / 36**）。
精确反向实测、逐名断言及模块加载登记同步，计数规则和既有上限均不放宽。
阅读器只调用 #457 的项目 GET：已删除节点仍显式指定 host，不切换活跃宿主、不创建节点。
独立 body portal 保留搜索输入且不重建实时输入区；TUI 注入输入元素读句柄，在同一项目 / 节点 / 宿主 / generation 下
仅把已卸载输入框的最后选区和内部滚动位置交还其替代元素，不改正文或强夺焦点；`renderAgentNode` 同样保留未聚焦输入框的选区，
避免用户搜索时实时事件重建输入区造成选区丢失。消息定位须用 message_id、seq、真实 turn_id 核验权威正文，
只滚动阅读器，无法读取 / 截断 / 旧轮未知不伪称完整历史或成功跳转。

### #406 与 D 系列卡片共存

`answerAgentPresentation` 必须再次核验承载节点仍是当前宿主的存活 Agent，不能因 D 系列接入而删除该身份检查。
`436324b` 的这处调用与上述 D 系列调用共存时，`isSmartAgentNode` 的 owner 自引用精确为 **11**，核心仍为 **5**；
原来的 **10** 对应不含此 #406 调用的基线。逐名断言按真实调用同步，不改变计数口径、分类或任何棘轮上限。
呈现回执与完成卡各自保留内容指纹；呈现卡的更新不能被完成卡的临时 UI 状态覆盖。

### #494：手动新建空生图节点先写入有效初始选择

初始设置只在人工新建的图片节点上建立，使用既有 `NODE_TYPE_IMAGE` 常量识别节点，不能用字符串副本绕开类型合同。
该名字的核心引用实测 **17→18**，owner 自引用仍为 **1**：核心→模块总引用和核心主导总引用各增加 **1**，名字数不变。
精确总数与逐名断言同步；不改计数口径、分类或任何模块→核心上限。复制节点、已有空设置和 Agent 创建路径不因此获得浏览器记忆。

### #489：按删除目标读集重基，保留后台生成

相对 `ef98b42`（已含 #494）的逐行实测，核心→模块四项 **264 / 993 / 177 / 812 → 264 / 994 / 177 / 813**。
唯一变化是 `mediaReferencesForStorage` 的核心引用 **5→6**，owner 自引用仍为 **3**：
原图删除请求必须用既有媒体存储转换器建立本地读集，不能用含临时界面字段的对象与权威画布比较。
纯读集比较留在 `project-canvas-mutations.js`；核心只接线。精确总数及这一个名字的逐项断言同步，
不改计数规则、分类或任何模块→核心棘轮上限。

重基仅容许删除原图、指定历史输出及全部受影响引用均未改变的冲突；目标变化必须重新核对，
后台无关生成写入则保留。服务端 revision CAS、删除事务、单次输出身份及项目切换守卫均不放宽。

### #495：批量尺寸与旧卡片兼容迁移

192×144、gap 12、padding 20 只改变批量默认格。单图与解组卡片保留原有参数；排版框内独立卡片继续用旧的 136 上限、gap 9 和 32/64 padding 拟合，不能被默认值放大。旧尺寸迁移必须同时匹配同张数旧算法的完整宽高对，且排除排版框成员；不能移动节点、改手调尺寸或扩大单图。

按相同计数器逐行实测，核心→模块四项 **264 / 994 / 177 / 813 → 264 / 990 / 178 / 817**。七项完整变化如下，未列出的行不变：

| owner / name | core 旧→新 | owner 旧→新 |
| --- | --- | --- |
| canvas-layout-utils.js / BATCH_NODE_PAD_H | 4→3 | 0→0 |
| canvas-layout-utils.js / BATCH_STATUSBAR_H | 3→5 | 0→0 |
| canvas-layout-utils.js / BATCH_THUMB | 30→23 | 4→3 |
| canvas-layout-utils.js / SINGLE_IMAGE_LAYOUT | 1→1 | 2→4 |
| canvas-layout-utils.js / SMART_GROUP_LAYOUT | 8→8 | 8→7 |
| canvas-layout-utils.js / getBatchThumbGridSize | 7→8 | 0→0 |
| canvas-node-ops.js / SMART_GROUP_MAX_VISIBLE_ROWS | 5→6 | 1→1 |

旧框兼容路径不再引用新批量常量，而迁移新增状态栏、网格与可见行引用。单图与解组改用自己的参数，使 SMART_GROUP_LAYOUT 的 owner 自引用下降，核心引用不变，因此该名字进入核心主导集合；不能只看引用总数下降就宣称拆分收益。精确四项与七个名字的双向计数同步锁定，不改提取器、分类、排除规则或任何模块→核心棘轮上限。原始逐行前后及源哈希保留于 `C:/ff-qa/495-parent-3e0697ce925c453a9d6f21cc2f93e900/COUPLING-ATTRIBUTION.json`。


保存格的高度计算与网格共同采用 12px 间距，避免第二行被内部滚动条裁切；8px 只保留为其他缩略图调用的兼容默认值。相同静态计数器对仅含 #495 的暂存树实测四项为 **264 / 991 / 178 / 818**，`BATCH_THUMB` 核心 **24** / owner **3**；相对上面的参数迁移，唯一新增引用是格高调用的显式间距，不改分类、排除或棘轮上限。逐行结果在 `C:/ff-qa/495-index-proof-b301dedabd5841ac8eb48a10444cd8ee/reverse.json`。

### #493：原结果取回适配器

相对已包含 #495 最终格高计算的基线，使用同一个 `reverse_coupling()` 对完整逐行结果实测，核心→模块四项 **264 / 991 / 178 / 818 → 265 / 997 / 179 / 823**。新增 `canvasResultRetrieval`（owner `canvas-result-retrieval.js`）为核心 **5** / owner **0**：配置与同步、节点内容、渲染同步、世界事件绑定均属于 UI 编排，分类为 `hub`。`scheduleSmartHistoryWindowRender` 的核心引用 **2→3**、owner 仍 **7**，来自注入后的历史视图刷新；其余行不变。

新适配器的项目、节点、画布接收及定位能力由宿主注入；状态与 HTTP/逐项进度逻辑留在模块，可用真实模块独立测。模块→核心总引用及自由引用均为 **0 / 0**，登记两个零上限，既有模块棘轮一项也不提高。精确四项与两行归属断言同步，不改计数器、不过滤引用，不以复制共享服务或删除接线降数字。渲染仍先派发原有 selection-sync，再同步取回视图，保留导航模块的事件边界。

#### #493 R1：取回布局与计时接线的精确对账

相对提交 `76281e6`，同一计数器逐行实测四项 **265 / 997 / 179 / 823 → 265 / 1000 / 179 / 826**。
唯一变化为 `canvas-result-retrieval.js` 的 `canvasResultRetrieval`：核心 **5→8**、owner **0→0**、分类仍为 `hub`；其余 reverse 行（含 owner 自引用）全部不变。三个新增词频位置均是真实公开适配器调用：

| 核心函数 / 分支 | 新增引用 | 职责 |
| --- | --- | --- |
| `imageLayout` 的无图片或 pending 批量分支 | `canvasResultRetrieval.batchHeight(node, grid)` | 取回状态区使用模块提供的高度，排版框成员仍走原路径 |
| `imageLayout` 的已有图片批量分支 | `canvasResultRetrieval.batchHeight(node, genGrid)` | 同一取回高度策略覆盖完成或部分结果；与上一分支互斥，不是重复执行 |
| `runTimePillHtml` | `canvasResultRetrieval.nodeGroup(node)` | 耗时不足一秒时查询取回归属，决定是否隐藏计时徽标 |

这沿用本 ADR 的既有裁定：核心是 UI 编排层，调用模块公开行为本身合法；反向四项是必须如实同步的精确测量，不是模块→核心的只降棘轮。高度策略和取回身份仍由模块持有，不能为少算三处而复制策略、删除接线或改成接口别名。本次只同步精确总数及该行断言，不修改产品 JS，也不新增架构例外或认可尚待产品 review 的具体界面行为。

模块→核心实测仍为 **598 = 263 自由 + 335 接口**，取回模块为 **0 / 0**，未分类引用为 **0**；计数器、分类、排除规则和所有棘轮上限不变。完整原始红灯、全部实际行、基线行、唯一变化行与源哈希见 `C:/ff-qa/493-r1-coupling-8d2bcbb320e34fb991325a706f2607c9/` 的 `original-red.log`、`actual-report.json`、`baseline-76281e6-reverse.json`、`attribution.json`。

### #505：生图参数布局

相对 `fe497ac`，相同计数器实测 **265 / 1000 / 179 / 826 → 265 / 1007 / 179 / 833**。唯一变化是 `canvas-generation-cascade.js` 的 `composer`（`dom`），核心 **59→66**，owner 仍为 **2**。新增三处 DOM 引用用于切换布局状态、侦测尺寸与按视口定位；词频口径也计入四处 `image-params-composer` 类名。其余反向行、分类、计数器和模块→核心棘轮不变。

### #515：手动对话采集

新增接收模块只使用核心注入的能力，不持有画布状态，也不直接引用核心全局；模块→核心仍为 **598 = 263 自由 + 335 接口**，采集模块为 **0 / 0**。反向四项由 **265 / 1007 / 179 / 833** 成为 **266 / 1012 / 180 / 839**：核心适配器复用 `pushUndo`、`NODE_TYPE_IMAGE`、`SMART_LOG_PREVIEW_NODE_ID`、`createPromptNode` 和 `createNode`，各加一处；`createNode` 新增反向行，`createPromptNode` 从持平变为核心主用。保留这些接线是为了让采集走既有撤销、节点创建与放置规则，而不是另建写路径。

### #513：节点级图片工具

相对 `26e02c9`，同一提取器实测模块→核心 **598（263 自由 + 335 接口）→592（260 自由 + 332 接口）**，变化全部来自 `canvas-image-editor.js`（**76→70**）；编辑器不再通过原节点的作图与对比界面刷新扩图结果。反向 **266 / 1012 / 180 / 839 → 266 / 1013 / 178 / 824**。预览下载复用 `canvasReceiveBlob` 和 `canvasSaveBlobAsFile`（各 **2→3**）；编辑器遮罩层 DOM 引用 **17→16**，编辑器和局部编辑尺寸的 owner 引用变化随会话隔离及放置策略计入。保持分类和计数规则不变，收紧编辑器棘轮并同步反向精确断言。

### #516：画布修饰键手势

相对 `46bb517`，模块→核心仍为 **592（260 自由 + 332 接口）**；反向实测 **266 / 1013 / 178 / 824 → 266 / 1017 / 178 / 828**。Alt 复制只在越过拖动阈值后捕获撤销，复制与放置共用一个快照：`pushUndo` **33→32**，`capturePendingUndo` **6→7**，`commitPendingUndo` **7→8**。Shift 锁比例沿用节点类型与实时尺寸回写（`NODE_TYPE_IMAGE` **19→20**，`updateNodeElementDuringResize` **12→13**）；修饰键选区沿用运行中选区可见性（`smartCascadeSilentSelection` **3→4**）。计数器、分类及各棘轮上限不变。

#### 图片工具条与非破坏性调色（#514）

工具条与调色浮层只接收宿主提供的能力，两个模块均为 **0 / 0**。模块→核心仍是 **592**（自由侧 **260→259**，接口侧 **332→333**），编辑器总计仍为 **70**。项目会话识别归 `state`，工具条所选图片解析归 `hub`。核心→模块实测 **266 / 1017 / 178 / 828 → 275 / 1029 / 182 / 835**：新增九个编辑器接线名用于共享目标识别、打开或定位调色、翻转和恢复；预览详情复用 `imageEditModal` **16→19**，`NODE_TYPE_IMAGE` **20→19**。保持计数器和既有棘轮上限。

#### 旧对话节点只读（#520）

同一提取器对 `e02230f` 与候选实测，模块→核心 **592（259 自由 + 333 接口）→ 590（259 + 331）**。只有 `canvas-node-ops.js` **76→74**：去掉旧对话节点构造路径的 `render` 与 `scheduleSave` 接口调用，收紧该模块棘轮。核心→模块 **275 / 1029 / 182 / 835 → 275 / 1026 / 182 / 832**：移除旧输入区的 `composer` 词项一次，移除新发和重放旧 POST 的 `queueSmartPendingActionResume`、`resumeSmartPendingActionResumes` 各一次；已受理回执的恢复以及其他节点的队列调用保留。提取与分类规则不变。

#### 失败生图取回入口（#543）

失败卡使用 `canvas-generation-tasks.js` 的 `smartFailedGenerationTasks` 投影，避免核心猜测后台收据；同节点只展示最新失败卡，仍保留逐单取回入口。核心通过 `clearSmartFailedGenerationTasks` 和 `smartProjectImageRecoveries` 使用同一投影，避免清空本地卡后由历史重新挂回。这三行均按 `hub` 计数，核心／owner 引用分别为 **1/1、2/3、1/0**。用同一提取器对含 #547 的 `026d19cf` 与候选实测，反向 **276 / 1028 / 182 / 833 → 279 / 1032 / 183 / 834**，正向仍为 **588 = 256 自由 + 332 接口**。

#### 页面 Excel 导入撤销（#552）

导入模块经 `excelImportCanvas` 端口请求保存和接收权威回执。核心只按回执列出的节点与连线记录一次局部撤销，不能以两次画布快照的差异代替，否则会撤掉别的写入。相对 `02f99971`，`pushUndo` **33→34**、`undoSuppressed` **11→12**，反向 **279 / 1032 / 183 / 834 → 279 / 1034 / 183 / 836**，正向仍为 **588 = 256 自由 + 332 接口**。

#### 画布焦点与 Agent 停靠选择（#535）

停靠面板不是画布选择目标：点击不再触发 `syncSelectionUi`、`updateComposer` 和 `render`，模块→核心 **590（259 自由 + 331 接口）→ 587（256 + 331）**，仅 `canvas-agent-tui.js` **40→37**。画布观察世界节点和 `composer` 是否离开 `shell`，让离屏控件退出 Tab 顺序；一处新增 `composer` 引用使核心→模块 **275 / 1026 / 182 / 832 → 275 / 1027 / 182 / 833**。提取与分类规则不变。

#### 仅显式整理时迁移旧组（#547）

整理动作在收图前记录一次全画布撤销，让图片、原卡和重接的连线能一起恢复。相对 `b2b7598`，模块→核心仍为 **587（256 自由 + 331 接口）**；核心→模块 **275 / 1027 / 182 / 833 → 275 / 1028 / 182 / 834**。该提交唯一变化是 `canvas-undo.js` 的 `pushUndo` 从 **32→33**。复审后的修复分开计算组框外观与全组图片来源：模块→核心仍为 **587（256 + 331）**，核心→模块 **275 / 1028 / 182 / 834 → 276 / 1025 / 182 / 830**。`SMART_GROUP_LAYOUT` **8→9** 用于无尺寸旧组的显示包围盒；`previewNavState` **19→14** 因预览切图复用组序列入口；`gridJoinGroupId` 新增一个核心写入，用真实成员图打开编辑器后保留整组拼接来源。旧组框移动按显示矩形计算位移，`canvas-connections.js` 增加一次 `canvasCore.nodeRect` 调用，模块→核心 **587（256 + 331）→ 588（256 + 332）**；独立图卡组只缩放框，核心额外调用一次 `updateNodeElementDuringResize`，核心→模块 **276 / 1025 / 182 / 830 → 276 / 1026 / 182 / 831**。Ctrl 拖动的预判和松手复用同一目标判定，以免无尺寸框跟随图卡扩张并拦截组外命中；`canAutoConnectDraggedNode` **2→3**，`connectInputNode` **5→6**，核心→模块 **276 / 1026 / 182 / 831 → 276 / 1028 / 182 / 833**。提取和分类规则不变。

#### 媒体归档隔离（#550）

部分保存和付费前检查共用媒体来源语义，避免把失败素材当成已落盘引用。核心复用 `mediaReferencesForStorage` **6→7**、`mediaReferenceSource` **0→7**；复用 `rhMediaForRun` **0→1**，使检查所选素材与 RunningHub 字段组装一致。相对含 #543 的 `a527e67d`，核心→模块 **279 / 1032 / 183 / 834 → 281 / 1041 / 184 / 842**。

模块→核心 **588（256 自由 + 332 接口）→ 602（257 + 345）**。级联 **148→156**（自由侧 **49** 不变）与逐图生成 **98→104**（自由侧 **34→35**）共用校验入口 `assertSavedGenerationMedia`（`hub`）及请求快照 `generationRequestFingerprint`（`util`），以防异步查验期间修改了实际引用。逐图额外读取实时 `canvasState`，确认输入仍属于原画布；`selectedGenerationMedia` 是按引擎选择实际入参的入口。用同一提取器实测，未改计数规则。

第二次复核把验证统一到 `prepareGenerationRequest`（`hub`）：等待实际选中的媒体归档，并行批次核验完才建槽，避免自己的槽改变其他轮输入。相对 `599033bf`，模块→核心 **602（257 自由 + 345 接口）→613（258 + 355）**：级联 **156→171**（自由 **49→50**，用实时节点集合排除已删节点），逐图 **104→100**（自由 **35** 不变）。反向 **281 / 1041 / 184 / 842 → 281 / 1043 / 184 / 844**；核心复用 `projectMediaUrl` **6→7**（使用归档回执替换定位符）和 `SMART_REFERENCE_IMAGE_MAX` **4→5**（按实际提交上限选图）。从合入 #555 的 `02f99971` 复测，基线仍是 **588（256 + 332）** 与 **279 / 1032 / 183 / 834**，未改提取器计数规则。

第三次复核在 #552 的 `1d227e69` 上重测：基线仍是 **588（256 + 332）**，反向 **279 / 1034 / 183 / 836**。修正前后均为 **613（258 + 355）** 与 **281 / 1045 / 184 / 846**，没有新增跨层引用。归档请求与部分保存分别使用自己的等待预算，避免保存超时丢掉同一份入库回执；本轮提交只因项目或实际输入改变而取消，不以自动保存后替换的画布对象为准。

#544 C 以 `ac1e70d8` 为基线：模块→核心 **613（258 自由 + 355 接口）→611（257 + 354）**，其中视频所在的任务模块 **100→98**、自由引用 **35→34**。前台和保存后重放复用 `resumeSavedProjectVideo`（`hub`），保存原意图但不保存付费确认。反向 **281 / 1045 / 184 / 846 → 283 / 1052 / 186 / 853**；核心复用任务 URL、轮询等待和挂起查询，避免取回走图像恢复接口或重复登记。

#560 A 相对 `9db3fd5e`，模块→核心仍为 **611（257 自由 + 354 接口）**。反向 **283 / 1052 / 186 / 853 → 283 / 1054 / 186 / 855**；唯一变化是核心对 `runBtn`（`canvas-generation-cascade.js`，`dom`）的引用 **6→8**，用于提交文字和重复按键拦截。

#### 局部编辑收据不参与生图轮询（#545）

载入画布时复用 `smartPendingTasks` 计算仍可轮询的任务数，避免服务端专用的局部编辑占位被显示为生图失败。相对 `8aab836e`，该调用 **29→30**，反向 **281 / 1045 / 184 / 846 → 281 / 1046 / 184 / 847**，正向仍为 **613（258 自由 + 355 接口）**。合入 `291c71e0`（#560 A 之后）时重测：该调用 **31→32**，反向 **283 / 1054 / 186 / 855 → 283 / 1055 / 186 / 856**，正向仍为 **611（257 自由 + 354 接口）**。

#546 以 `291c71e0` 为基线：模块→核心仍为 **611（257 自由 + 354 接口）**；反向 **283 / 1054 / 186 / 855 → 283 / 1048 / 185 / 843**。核心对 `undoSuppressed`（`canvas-undo.js`）的引用 **12→6**，低于所有者的 8 处。复合操作通过显式 `deferCommit` 延迟提交，避免中间保存封口撤销，不改变撤销模块的行为。合入 `30ff9236`（#545 之后）时重测：反向 **283 / 1055 / 186 / 856 → 283 / 1049 / 185 / 844**，`smartPendingTasks` 仍为 32，`undoSuppressed` 为 6。

#574 以 `c51503ae` 为基线：正向 **611（257 自由 + 354 接口）→625（257 + 368）**；循环和任务模块分别 **171→182**、**98→101**，自由引用不变。循环每次等待后用当前项目和槽 ID 重新取得活对象，任务模块用原回执确认该槽的输出。反向 **283 / 1049 / 185 / 844 → 283 / 1048 / 185 / 843**；服务端影子复用已有序列化路径，不让本地 `pendingHistoryId` 进入持久状态。

相对 `6e389cf3`，正向仍为 **625（257 + 368）**，反向为 **283 / 1048 / 185 / 843 → 283 / 1051 / 185 / 846**。`smartPendingTasks` **32→35**：合并两侧的登记回执和清理后的待办计数使用同一个读取器，不让局部编辑的占位充当生成回执。终态回执的键匹配位于两侧共享的 `canvas-core.js`。

#573 以 `638d3b63` 为基线：正向 **625（257 自由 + 368 接口）→626（257 + 369）**，撤销模块 **8→9**（自由引用仍为 **7**）。撤销快照和保存共用拖动模块的已提交几何投影；保存回执替换节点时，指针预览保留在活对象，且不进入已落盘状态。反向仍为 **283 / 1051 / 185 / 846**。

#576 将旧生图意图的查找和人工处置留在生成任务模块，核心只负责重基、渲染与点击入口。相对 `638d3b63`，模块→核心 **625（257 自由 + 368 接口）→630（259 + 371）**，增长都在 `canvas-generation-tasks.js`（101→106，自由 34→36）；反向 **283 / 1051 / 185 / 846 → 286 / 1055 / 187 / 849**。新增三个 `hub` 分别负责已处置意图去重、决策卡投影、显式选择；`smartPendingTasks` **35→36**，以免决策卡盖住当前任务。合并意图时沿用 #574 的节点与回执键配对，已登记或由用户处置的意图不再由远端画布重建。退回修订以 `1b6a7e04` 为基线：明确拒绝从画布移除提交标记；另一窗口在合并和重放前识别这次权威移除，不让旧副本重新入盘。提交窗口内查不到回执时仅显示等待。两项通过生成任务模块的 `hub` 接入，核心／所有者引用均为 **1/0**。模块→核心 **630（259 + 371）→626（259 + 367）**，生成任务模块 **106→102**；反向 **286 / 1055 / 187 / 849 → 288 / 1057 / 189 / 851**。

#573、#563 与 #576 在 `9d6ee47c` 上合并后实测：模块→核心 **627（259 自由 + 368 接口）**，即 #576 单独的 626 加 #573 的 +1；反向 **288 / 1057 / 189 / 851**，与 #576 单独测得的一致。

#551 以 `9d6ee47c` 为基线：正向 **626（257 自由 + 369 接口）→630（259 + 371）**，撤销模块 **9→11**、媒体历史模块 **102→104**。撤销等同项目、同素材的在途归档完成，再用已加载的目录判定是否需要恢复；尚未保存的删除若无在途保存或归档，仍可即时撤销。归档回执不能修改另一个项目的目录。反向 **283 / 1051 / 185 / 846 → 283 / 1051 / 186 / 847**：保存自愈只清理服务端指明且目录确认缺失的媒体。

#551 与 #576 在 `b6a65a01` 上合并后实测：模块→核心 **631（261 自由 + 370 接口）**，即合并前的 627 加 #551 的 +4；反向 **288 / 1057 / 190 / 852**，即 #576 后的 288 / 1057 / 189 / 851 加 #551 的 +1 / +1。

#545 前端锁从 `cdb25b2c` 实测：正向仍为 **631（261 自由 + 370 接口）**；反向 **288 / 1057 / 190 / 852 → 288 / 1060 / 190 / 855**。这三处分别复用节点类型、保存后重放队列和媒体 URL 构造（`NODE_TYPE_LOCAL_EDIT`、`hasSmartPendingActionResume`、`projectMediaUrl` 各 +1）。锁在宿主按项目与节点维护，只读服务端在途标记不进入生图模块，画布替换节点对象时不会丢锁。

#581 以 `68bf58a9` 为基线：正向仍为 **631（261 自由 + 370 接口）**；反向 **288 / 1060 / 190 / 855 → 288 / 1062 / 190 / 857**。`canvasResultRetrieval` 的核心引用 **8→10**：复用已验证的原结果归属解析和下载卡片，在生成网格内按候选槽展示，不另建一套取回动作或重算几何。

#568 以 `8458c8bd` 为基线：正向仍为 **631（261 自由 + 370 接口）**；反向 **288 / 1062 / 190 / 857 → 289 / 1063 / 191 / 858**。`syncProjectMarkedMediaView`（`hub`，核心／所有者 **1/0**）在项目回执和本地意图重放后从输出标记重建星标视图；不写入 `curated`，也不重放已落盘的星标操作。

#594 A 以 `f86d50ef` 为基线：正向仍为 **631（261 自由 + 370 接口）**，反向 **289 / 1063 / 191 / 858 → 289 / 1068 / 191 / 863**。撤销采用权威画布并保留活动任务日志（`smartActiveHistoryTaskLogs` **3→4**），成功及冲突后刷新历史视图（`renderSmartCanvasHistory` **8→10**）。确认对话框返回后再次检查删除是否仍在途（`smartHistoryDeletingBusy` **3→4**），防止并行提交。撤销成功后复用原结果取回模块（`canvasResultRetrieval` **10→11**），不复制取回请求或扩大恢复权限。提取规则和正向棘轮不变。

#611 以 `d19bc0ae` 为基线，正向 **631（260 自由 + 371 接口）→ 632（260 + 372）**。撤销媒体恢复读取权威回执时，通过 `canvasCore.requireCanvasVersionReload` 复用只读锁，避免在回滚后的修订上重试恢复。反向 **289 / 1068 / 191 / 863 → 290 / 1073 / 193 / 880**：锁定时丢弃未完成的撤销捕获（`discardPendingUndo`）、停止媒体归档（`cancelPendingMediaArchives`），复用清理连线擦除迹线及状态和裁剪拖拽状态；不增加自由全局引用。

#612 以 `98b13391` 为基线：正向仍为 **631（260 自由 + 371 接口）**；反向 **288 / 1068 / 190 / 863 → 288 / 1071 / 190 / 866**。端口拒绝沿用托管连线判定和未完成撤销丢弃（`isManagedAgentReference`、`discardPendingUndo` 各 +1），外部文件拖拽高亮避开现有 `composer`（+1）。撤销动作名称由原有快照推导，不保存到历史记录。

#613 以 `45fc49c9` 为基线：正向仍为 **632（260 自由 + 372 接口）**；反向 **289 / 1078 / 193 / 886 → 289 / 1080 / 193 / 887**。`buildPromptRequestForNode` 和 `smartProjectImageRecoveries` 各增加一次核心引用：扣费确认绑定当前提示词和参考图，已有可取回结果时不发起新单。

#614 以 `5039da87` 为基线：正向 **632（260 自由 + 372 接口）→ 636（260 + 376）**。生成任务模块新增四次 `canvasCore.canvasId` 读引用，异步完成提示及随后显示的级联摘要不能串到另一个项目。反向 **289 / 1080 / 193 / 887 → 289 / 1081 / 193 / 888**，仅新增一次 `smartPendingTasks`：取消绑定实际点击的挂起任务，不以随后重绘的首项代替。

#616 正向不变，反向 **289 / 1081 / 193 / 888 → 290 / 1084 / 194 / 889**。核心复用 `isSmartAgentNode` 查找当前或已有的 Agent 节点，把展开停靠面板和输入焦点交给 `focusAgentPanelInput`；打开入口不创建节点或发送消息。

#638 以 `6d8a6364` 为基线：正向 **636（260 自由 + 376 接口）→ 634（258 + 376）**，反向 **290 / 1084 / 194 / 889 → 290 / 1083 / 194 / 889**。CSS 为历史和浮动面板划定互不相交的区域，因此打开历史不必读取 `assetLibraryOpen` 或调用 `toggleAssetLibrary`，打开素材也不必查询 `smartHistoryModal`。

#637 C 以 `819818d5` 为基线：正向不变，反向 **290 / 1084 / 194 / 889 → 290 / 1093 / 194 / 898**。与 #638 合并后在 `43ba8570` 上实测反向核心引用为 **1092**（#638 少 1 次）。出图后的批量节点按图片自然宽高比排版时复用同一批共享几何常量（`BATCH_NODE_PAD_H` **3→5**、`BATCH_NODE_PAD_V` **4→7**、`BATCH_THUMB` **24→26**）和已验证的 `canvasResultRetrieval.batchHeight`（**12→14**），让生成中与完成态共用同一套内边距和状态栏高度，不在分支里另写一份数字；保留原框的节点用同一批常量反算框内可容纳的缩略图尺寸。提取规则和正向棘轮不变。

#637 C（做法 2 + 毛玻璃）以 `94d5f18e` 为基线：正向不变，反向 **290 / 1093 / 194 / 898 → 290 / 1095 / 194 / 900**。用户裁定「只缩不放」后，来源不明的旧框仍用同一批批量内边距常量把内容缩进原框并反算框尺寸（`BATCH_NODE_PAD_H` **5→6**、`BATCH_NODE_PAD_V` **7→8**），不在分支里另写一份数字；`BATCH_THUMB`、`batchNaturalGrid`、`nodeGrowthBlocked` 各 +1/−1，净引用不变。提取规则和正向棘轮不变。与 #638 合并后实测反向核心引用为 **1094**。

#641 合到 #637/#638 后以 `7b52d8bd` 为基线，正向 **634（258 自由 + 376 接口）→ 636（258 + 378）**，新增两处 `canvasCore.render` 重绘部分完成和补生成控制，未新增自由引用。反向 **290 / 1094 / 194 / 900 → 292 / 1097 / 194 / 901**：`smartPartialBatch` 与 `actOnSmartPartialBatch` 是投影与人工处置两个 `hub`，核心／所有者引用 **1/1、1/0**；重放快照清理已结束挂起项新增一次 `smartPendingTasks`。缺位沿用原批次第一张有效输出的自然格尺寸；补入不同比例的图后，在原格内等比适配，保持 #637 的排版框、组框、手动尺寸和旧框只缩不放约束。

#639 以 `d9bce610` 为基线，正向仍为 **636（258 自由 + 378 接口）**，反向 **292 / 1097 / 194 / 901 → 294 / 1092 / 195 / 895**。核心合入服务端画布前由生成任务模块的 `reconcileSmartImageHistory`（`hub`，核心／所有者 **1/0**）作废旧收据；模块保有失效与迟到响应的所有权。渲染与重试共用 `latestSmartImageFailure`（`hub`，**1/1**）判断失败来源，渲染共用一份状态投影，减少了重复查询 `smartPendingTasks`、`smartFailedGenerationTasks` 与 `canvasResultRetrieval`。

#705 正向仍为 **636（258 自由 + 378 接口）**，反向 **294 / 1092 / 195 / 895 → 295 / 1097 / 196 / 900**。画布生成中、取回及完成结果调用媒体历史模块的 `imageFormatWarningHtml`（`hub`，核心／所有者 **5/1**），复用按已核验原图格式显示提示的规则，不用请求参数或扩展名猜测。

#704 以 `fb763a9d` 为基线，正向仍为 **636（258 自由 + 378 接口）**，反向仍为 **295 / 1097 / 196 / 900**。局部编辑节点的蒙版模式要复用编辑器的遮罩笔刷和二值导出；`MASK_BRUSH_ALPHA`、`clampMaskBrushAlpha`、`maskCanvasFromDrawCanvas` 与 `paintLocalEditMask` 不读编辑器状态，下沉到 `canvas-core.js` 供两边调用，而不是让核心反向引用编辑器。带颜色字面量的 `MASK_BRUSH_COLOR` 留在编辑器，色彩预算（#378/#417）不变。

#710 正向不变，反向 **295 / 1097 / 196 / 900 → 295 / 1098 / 196 / 901**。删格时复用 `smartPartialBatch`（`hub`，核心／所有者 **3/1**）判断是否受补生成布局约束，避免把真实的未完成候选与主动删除的输出混为一谈。

#717 以 `600804b4` 为基线，正向仍为 **636（258 自由 + 378 接口）**，反向 **295 / 1098 / 196 / 901 → 298 / 1102 / 195 / 892**。端口落点和实际写边由连线模块共用 `localEditConnectionRole`、`localEditConnectionImage`（`hub`，核心／所有者 **1/1、1/2**），避免预览或重连解析出与提交不同的素材。保存回放复用 `isLocalEditMaskConnection`（`hub`，**1/4**），不为已保存的蒙版绑定补媒体 URL，避免画布持续误判为未保存。明确选图也要经过相同的边识别、局部编辑节点筛选和撤销入口：焦点可以丢，已选的蒙版绑定不能丢。为此 `isLocalEditMaskConnection` 变为 **2/4**，`NODE_TYPE_LOCAL_EDIT` 和 `pushUndo` 各加一处反向引用，反向最终 **298 / 1105 / 195 / 894**，自由全局、接口和新增名字均不增加。预览复用项目媒体取图（`projectMediaUrl` **8→9**）；连线模块的 `isManagedAgentReference` 自引用 **8→11**，排除托管引用后计算蒙版边与输入节点。

#727 正向不变，反向 **298 / 1105 / 195 / 894 → 298 / 1107 / 195 / 895**。核心布局复用 `smartPendingTasks`（核心／所有者 **36/24**）读活动批次的候选总数，复用 `smartHistoryTaskId`（**2/7**）确认终态批次的输出归属；不从旧的占位数猜任务身份。

#738 将 `persistedCoreSnapshot` 收回保存所有者。终态模块只经 `canvasCore.requireSmartCanvasAuthority` 请求整份快照，不能再改保存基线；正向 **636 → 637（258 自由 + 379 接口）**。确认服务端回退时，旧的 `smartGenerationNodeRevisions` 也必须回收，避免遮蔽新锚点的节点数据；反向最终为 **297 / 1106 / 196 / 900**（之前 **298 / 1107 / 195 / 895**）。两类快照和回退的区分见 [ADR 0035](0035-canvas-authoritative-revision.md)。

#718 正向仍为 **637（258 自由 + 379 接口）**，反向 **297 / 1106 / 196 / 900 → 298 / 1111 / 197 / 905**。智能分组只决定层序和导出参数。PSD 附件由 `canvas-download.js` 的 `downloadCanvasLayerPsd`（核心／所有者 **1/0**）校验和落盘，避免绕开截断检查和下载记录。PNG 包复用 `downloadCanvasArchive`、`canvasDownloadSkipSummary`，原图地址复用 `projectMediaUrl`、`smartOriginalMediaUrl`，各增加一处核心引用，不导出缩略图。

#721 正向仍为 **637（258 自由 + 379 接口）**，反向 **298 / 1111 / 197 / 905 → 300 / 1116 / 198 / 908**。拆分确认和已核对的重新提交共用 `canvas-generation-tasks.js` 的 `submitApprovedImageGeneration`（核心／所有者 **1/1**），以同一条路径保存占位、限制为一次提交、失联后只读查证。对话框跨越项目切换时不能沿用旧授权，因此调用 `canvas-image-editor.js` 的 `imageToolScopeIsCurrent`（**1/2**）。`imageToolScope`、`getSingleImageLayoutSize`、`createNode` 各增加一处引用，不复制项目范围和节点布局逻辑。

#681 AI 放大正向 **637 → 638（258 自由 + 380 接口）**。保存后发费前再核对确认的图片和请求，失效时由 `canvas-generation-tasks.js` 撤掉占位并经 `canvasCore.render` 刷新，不能让人误以为已提交。反向 **300 / 1116 / 198 / 908 → 300 / 1118 / 198 / 910**：`projectMediaUrl` **10→11** 取归档原图尺寸判断 8K 门槛，不能用缩略图；`connectInputNode` **6→7** 复用画布连线约束，每步保留从实际输入到新结果的边。

#681 分层 SVG 正向仍为 **638（258 自由 + 380 接口）**，反向 **300 / 1118 / 198 / 910 → 301 / 1119 / 197 / 905**。`canvas-download.js` 的 `downloadCanvasSvg`（核心／所有者 **1/0**）只接收项目附件，核对响应类型与下载方式，复用 `canvasReceiveBlob` 和 `canvasSaveBlobAsFile`（均 **3/2 → 3/3**）；不能让主画布把附件当图片渲染或跳转。

#773 正向仍为 **638（258 自由 + 380 接口）**，反向 **301 / 1119 / 197 / 905 → 301 / 1120 / 197 / 906**。用户确认移除一组失效引用时，节点图片和历史引用应作为同一次操作记录，复用 `canvas-undo.js` 的 `pushUndo`（核心／所有者 **35/2 → 36/2**）。仅收到缺失响应时不改本地内容，也不压入撤销栈。

#775 正向 **638（258 自由 + 380 接口 → 256 自由 + 382 接口）**，反向仍为 **301 / 1120 / 197 / 906**。`canvas-undo.js` 用 `smartProjectId` 统一媒体目录请求与异步返回后的作用域校验，保留旧文档回退；缺失图片不能恢复时，按目标快照里的排版框归属调用 `reflowImageRemoval`，与确认移除、拖出及删除使用同一套槽位与尺寸规则。`smartProjectId` 归状态接口，`reflowImageRemoval` 归画布中枢；不再直接读取 `sourceProjectId` 和 `canvasId`。

#778 正向仍为 **638（256 自由 + 382 接口）**，反向 **301 / 1120 / 197 / 906 → 301 / 1119 / 197 / 905**。缩略图脱离和拖到落点是同一手势，沿用松手时的 `commitPendingUndo`（`canvas-undo.js`，核心／所有者 **8/0 → 7/0**）。脱离瞬间不再提交，否则中途保存会把临时坐标封进新节点的重做记录。

#782 正向仍为 **638（256 自由 + 382 接口）**，反向 **301 / 1119 / 197 / 905 → 301 / 1115 / 196 / 900**。画布按显示格位收集原图，和历史栏共用 `canvas-media-history.js` 的 `imageFormatWarnings`（核心／所有者 **1/1**），取代五处逐图插入 `imageFormatWarningHtml` 的调用。提示合并到状态点，不覆盖原图或历史张数。
