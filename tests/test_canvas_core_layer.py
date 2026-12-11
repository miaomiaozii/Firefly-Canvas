"""#173 核心下沉层守卫。

实测背景（见 issue #173 评论）：#154 的 A–E 批次把约 9.4K 行代码移出
`smart-canvas.js`，但那些代码依赖的东西全留在原地。11 个已拆出模块反向引用
`smart-canvas.js` 的顶层定义共 229 个名字 / 1836 处，其中 `canvas-media-history.js`
一个文件就回调 721 次。模块看着独立，实际每个都往核心打上百个洞。

本测试锁两件事：
1. 纯工具与共享状态必须住在最早加载的 `canvas-core.js`，而不是 `smart-canvas.js`；
2. 反向引用总数只能降不能升（棘轮）。
"""
from __future__ import annotations

import random
import re
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
JS_DIR = ROOT / "static" / "js"
HTML = ROOT / "static" / "smart-canvas.html"

# 必须住在 canvas-core.js 的名字：无状态工具 + 跨模块共享的可变状态。
CORE_NAMES = (
    "smartGenerationSubmissions",
    "tr",
    "trf",
    "imageBackgroundPriceText",
    "escapeHtml",
    "escapeAttr",
    "uid",
    "nowMs",
    "selectedNode",
    "isSmartImageNode",
    "isSmartGroupNode",
    "nodeScale",
    "MEDIA_GROUP_DEFAULT_SCALE",
    "MEDIA_GROUP_PREVIOUS_DEFAULT_SCALE",
    "cloneSmartSettings",
    "resultMediaUrls",
    "canvas",
    "settings",
    "params",
    "toast",
)

# 必须住在自己模块里的名字：模块自己的状态，不该留在核心。
MODULE_OWNED = {
    "canvas-media-history.js": (
        "smartHistoryModal",
        "smartHistoryList",
        "smartHistoryCollapse",
        "smartHistoryPurgeTrash",
        "smartHistoryVirtualState",
        # #200 从 smart-canvas.js 搬回的寄居名字（只被本模块引用、核心不调用）：
        "SMART_HISTORY_DOM_LIMIT",
        "SMART_HISTORY_OVERSCAN",
        "SMART_HISTORY_RENDER_BUFFER",
        "apiProviders",
        "playGenerationCompleteSound",
        "usedCanvasOutputUrls",
        "successfulRecentGenerationLogOutputs",
        "smartTrashBackdrop",
        "smartTrashList",
        "smartTrashPurgeBtn",
        "setupSimpleImageStage",
        "smartUnusedBackdrop",
        "smartRunTaskLabel",
        "outputUrlLooksVideo",
        "syncCuratedFromMarks",
        "smartRunPlatformLabel",
        "smartRunRequestMeta",
        "normalizedSizeLabel",
        "normalizedResolutionTier",
        "smartOutputAtPreservedPosition",
        "openSmartCanvasLog",
    ),
    "canvas-connections.js": (
        "connectionEraseState",
        # #200 从 smart-canvas.js 搬回（只被本模块引用、核心不调用）：
        "loopInsertPreview",
        "lastMouseWorld",
        "smartCascadeEdgeState",
        "smartGroupScopeId",
        "moveSmartNodeAtom",
        "shellPoint",
    ),
    # #200 从 smart-canvas.js 搬回（只被本模块引用、核心不调用）：
    "canvas-image-editor.js": (
        "previewPanDrag",
        "previewCompareDrag",
        "previewNavState",
        "exceedsFourKStandard",
        "updateImagePreviewMarkButton",
        "textItemFont",
        "beginTextEditChange",
        "selectInlineEditorText",
        "inlineEditorText",
        "autosizeEditTextInlineEditor",
        "previewCompareOn",
        "previewCompareIndex",
        "resetPreviewTransform",
        "editCanvasHasPixels",
        "drawNumberLabel",
        "updatePreviewNavButtons",
        "replaceEditedImage",
        "drawImageCover",
        "setPromptDraftForNode",
    ),
    # #200 从 smart-canvas.js 搬回（只被本模块引用、核心不调用）：
    "canvas-generation-tasks.js": (
        "SMART_REFERENCE_IMAGE_MAX",
        "persistedCoreSnapshot",
        "promptNodeLLMInputText",
        "videoProviderPlatform",
        "rhMediaForRun",
        "applyUploadedUrlsToSmartRefs",
        "manualSmartMediaLinks",
        "applySmartTaskProgress",
        "aspectRatioForRun",
        "sleep",
    ),
    # #200 从 smart-canvas.js 搬回（只被本模块引用、核心不调用）：
    "canvas-generation-cascade.js": (
        "composer",
        "runBtn",
        "smartCascadePathForCtx",
        "smartLoopRoundSettings",
        "selfReferenceImagesForNode",
        "upstreamLoopPromptNodesFor",
        "rememberRoundOutputs",
    ),
    # #200 从 smart-canvas.js 搬回（只被本模块引用、核心不调用）：
    "canvas-node-ops.js": (
        "createMenuPoint",
        "SMART_GROUP_MAX_VISIBLE_ROWS",
        "scheduleInteractionLayerRefresh",
        "LOCAL_EDIT_NODE_W",
        "LOCAL_EDIT_NODE_H",
        "addCreatedNodeToMenuGroup",
    ),
    # #200 从 smart-canvas.js 搬回（只被本模块引用、核心不调用）：
    "canvas-agent-tui.js": (
        "getChatModels",
        "renderMarkdown",
    ),
}

# 棘轮上限：模块 -> smart-canvas.js 的反向引用处数，按模块记。只能降。
# 2026-10-15 实测：下沉前 1836；#173 三步下沉后 654（降 64%）。
# 按模块记是为了让回归可归因：以前只有一个全局单值，红了也不知道是谁。
# 口径（见 reverse_references）：去注释行，且排除该模块自己声明过的名字。
# 不去掉后者会在 smart-canvas.js 新增一个常见顶层名时凭空打红：
# 实测只加一行 `let node = null;`、不改任何模块，计数就从 686 到 1504。
# 剩下的主要是 render / scheduleSave / shell / world 这类行为枢纽与 DOM 节点，
# 它们本来就该被模块调用；要继续降，得先判明哪些该注入、哪些该留在核心。
# 2026-10-17 实测：#189 四道关卡把 canvas-generation-tasks.js 顶到 126（超当时上限 124，
# 守卫当时是红的）；把共享提示条 toast 下沉到 canvas-core.js 后全表重测，收紧到下列值。
# 2026-10-19 实测：#200 把工具判定 movable 的 71 个寄居名字（只被 1 个模块引用、核心从不调用）
# 搬回 owning module（每模块一个提交）；其中状态/DOM 名字核心可能仍有引用（经典脚本共享
# 全局词法作用域，模块先于核心加载，运行期引用安全），对应上限同步降，名字另进 MODULE_OWNED 防回流。
#
# #201 轨道 1（ADR 0020）口径说明：共享服务改写成 `canvasCore.NAME` 接口引用后，
# 本表计**不变**——`canvasCore.render` 仍算作对 render 的反向引用（正则 \brender\b
# 匹配点号后的名字，陷阱 2 的守卫在 tests/test_canvas_coupling_report.py）。真实进展
# 看下面 FREE_GLOBAL_REFERENCE_CEILINGS（自由全局侧，只许降）。
REVERSE_REFERENCE_CEILINGS = {
    # 2026-10-19 全部上调：不是放宽棘轮，是修正测量。
    # 旧正则漏 `async function`，smart-canvas.js 里 89 个 async 顶层函数从未计入。
    # 括号里是「旧（少算） -> 修正后」。每个增量都能归因到正则修正，无一个是真回归：
    # cascade +8、media-history +15、generation-tasks +10、image-editor +2、undo +1，
    # node-ops / connections / agent-tui 实测不变（它们不引用 async 核心名字）。
    # #453：trf 下沉到 canvas-core，六个模块按实测净值收紧。
    "canvas-generation-cascade.js": 182,  # #574: re-resolve the live slot after asynchronous canvas merges.
    # 147 -> 155 -> 153 -> 152：#236 即梦退役删
    # cascade 里即梦相关发图路径引用，净 -1 核心引用（2026-10-29 实测，棘轮随之收紧）。
    # #465：API 复用走模型策略接口，其他引擎刷新输入面板，不从历史模块读取选择器内部状态。
    "canvas-media-history.js": 102,  # #638: history opens independently of the asset panel.
    "canvas-generation-tasks.js": 108,  # #641: repaint partial results and retry controls through the existing interface.
    # jimeng 发图/发视频/轮询/取回整块（-15 核心引用，2026-10-29 实测），棘轮随之收紧。
    # 101 -> 103：#237 stop≠error 中性终态在本模块新增 scheduleStateSave/scheduleSave/
    # render/trf 引用 +17，#236 合入后净 -15，结算 103（origin/main 实测 2026-10-29，
    # 棘轮同步——de4e9c5 定 101 后 #237/db2e81f 合入未同步，main 存量红）。
    # 1 处对核心 alignRatioToModel() 的调用（生成前先收敛到模型能力内的比例），已改走
    # canvasCore 接口（自由侧仍 34，接口引用 +2）。
    # 等 #203 把比例簇（IMAGE_RATIO_PRESETS / ratioLog /
    # apiImageAllowedAspectRatios / alignRatioToModel）整簇从核心抽出后应回落。
    "canvas-image-editor.js": 70,  # 87 -> 89 -> 87：#236 即梦退役删 jimengImageEditMode 等
    # 即梦编辑态引用，净 -2 核心引用（2026-10-29 实测），棘轮随之收紧。
    "canvas-node-ops.js": 74,  # #520：停用对话节点的构造路径，减少两处接口引用。
    # 新增核心引用 +8，方向为「核心调模块」。棘轮不能低于实测。2026-10-29 实测 68->71：#246 freeSpot
    # 落点接线（createNodeFromMenu 扫描锚点 + 碰撞盒），canvasCore.mediaNodeDefaultScale×1 /
    # canvasCore.nodeRect×2 接口引用净 +3，全走 canvasCore 接口，无新自由全局。
    "canvas-connections.js": 42,  # #547：移动旧组框按实际显示原点计算位移。
    # #223 新建下载层：不引用 smart-canvas.js 的任何顶层名（只依赖 canvas-core.js 的 tr）。
    "canvas-download.js": 0,
    # #255 新建分数坐标骨架：纯函数模块，不引用 smart-canvas.js 的任何顶层名。
    "canvas-geometry.js": 0,
    # #246 新建 freeSpot 落点扫描：纯函数模块（UMD IIFE 无顶层声明名），
    # 不引用 smart-canvas.js 的任何顶层名；核心接线（smart-canvas.js 调
    # CanvasPlacement.rowSpots）属「核心调模块」方向——UMD IIFE 无顶层声明名，
    # reverse_coupling 口径（模块顶层名 × 核心引用）天然不覆盖，钉值不飘。
    "canvas-placement.js": 0,
    # #255 新建 ComfyArt vectorPath.ts MIT 移植：纯函数模块，不引用 smart-canvas.js 的任何顶层名。
    "canvas-vector-path.js": 0,
    # #255 新建图像分层 + 图层面板：纯函数移植 + 面板，引用 smart-canvas.js 的 currentEditImage×2（取当前编辑图元）。
    "canvas-layers.js": 2,
    # #253 新建拖拽对齐吸附：纯函数模块，不引用 smart-canvas.js 的任何顶层名（DOM 层由调用方传 container）。
    "canvas-snap.js": 0,
    # #253 新建就地快速重命名：纯函数 + DOM 层，不引用 smart-canvas.js 的任何顶层名（回调由接线方传入）。
    "canvas-quick-edit.js": 0,
    # #272 新建画布批注层：实测 3 处全是 `getElementById('world')` 字符串字面量（棘轮口径的误计，
    # 真实自由全局耦合为 0——本模块只依赖 canvas-core 的 tr/escapeHtml 与 canvas-undo 的
    # pushUndo/undoStack，核心只调 renderAnnotationLayer/restorePersistedAnnotations 两处接线）。
    # 钉 3 是防未来出现真·smart-canvas.js 顶层名引用而漏计。
    "canvas-annotations.js": 3,
    "canvas-undo.js": 12,  # #611 reuses the restore latch at the authority boundary during media undo.
    "canvas-agent-tui.js": 37,  # #535 dock clicks no longer invoke canvas selection rendering.
    "canvas-agent-navigation.js": 0,  # #421 新模块，核心总引用实测为 0。
    "canvas-agent-activity.js": 0,  # #410 callback-only activity painter.
    "canvas-agent-completion.js": 0,  # #413 explicit lazy DI only.
    "canvas-result-retrieval.js": 0,  # #493 receives host capabilities; no private core references.
    "canvas-agent-chat.js": 0,  # #415 project/owner identity is injected; no canvas operations.
    "canvas-agent-viewport.js": 2,  # #485 measured property-name matches: options.world + options.applyViewport; no core globals.
    # #324 新建跨项目搜索面板（#359 补登记）：实测 2 处均来自同一行 `window.focusAndSelectNode`
    # 的 typeof 守卫 + 调用——那是 smart-canvas.js 经 window 暴露的契约，不是裸词法全局引用；
    # 本模块自带 escapeHtml，零 canvasCore 接口引用。钉 2 是防日后出现真·核心顶层名引用而漏计。
    "canvas-search.js": 2,
    "canvas-chat-capture.js": 0,  # #515: the canvas supplies only the capabilities needed for manual capture.
    "canvas-toolbar-tooltips.js": 0,
    "canvas-image-toolbar.js": 0,  # #514: the toolbar and color dialog receive capabilities from the host.
    "canvas-image-color.js": 0,
    "canvas-state.js": 0,
    "project-canvas-mutations.js": 0,
    "canvas-layout-utils.js": 0,
    # canvas-core.js 是最早加载的那层，它不该反向引用任何东西；0 是设约束，不是实测巧合。
    "canvas-core.js": 0,
    # #184 新增的节点类型常量层：只声明常量，不引用 smart-canvas.js 的任何顶层名；
    # 必须紧跟 canvas-core.js 之后加载（见 test_canvas_core_is_loaded_first_among_canvas_scripts）。
    "canvas-node-types.js": 0,
}

# #201 轨道 1 新增棘轮：模块对 smart-canvas.js 的**自由全局**引用处数（只许降）。
# 自由全局 = 裸引用，即还没改走 canvasCore 接口的那部分；总数 - 接口引用 = 自由全局。
# ADR 0020：轨道 1 的收益是「单测要桩的独立外部名字数」下降，它由自由侧的独立名字数
# 驱动，不由总数驱动（总数在接口化前后不变，见上）。2026-10-19（#201 开始）实测初值
# 等于当时的反向引用总数（尚无接口引用）；每接口化一个模块就收紧一次。
FREE_GLOBAL_REFERENCE_CEILINGS = {
    # 同上：2026-10-19 数值上调是修正测量，不是放宽。括号里是「旧（少算） -> 修正后」。
    "canvas-generation-cascade.js": 50,  # #550: use live canvasState membership after async verification.
    # #201 接口化 147->42；正则修正 42->50（+8 个之前隐形的 async 名字）
    "canvas-media-history.js": 49,  # #638: open history without reading or closing assets.
    "canvas-generation-tasks.js": 35,  # #641 keeps free references at the #637/#638 baseline.
    # 2026-10-28 实测：#254 新增 EACH_RUN_RESULT_GAP/expandEachRuns/runEachImageGeneration 顶层名（+3）
    # 与既有内联回收抵消后 34->35；#252 imeComposing 在 smart-canvas.js 自有作域。
    # #219：reducedAspectRatio 也改走 canvasCore 接口（35->34，接口 78->79）；源码契约按
    # 99453da 模式放宽为 (?:canvasCore\.)? 前缀（tests/test_project_image_generation_ui.py:97）
    "canvas-image-editor.js": 43,  # #201 接口化 87->41；正则修正 41->43（+2）
    "canvas-node-ops.js": 24,  # #201 接口化 60->17；2026-10-28 实测 17->23（#260 批量重命名自由侧新增）
    "canvas-connections.js": 12,  # #201 接口化：自由侧 41 -> 12（9 个共享名字 29 处改走 canvasCore 接口）
    "canvas-download.js": 0,  # #223 新建：零自由全局（tr 来自 canvas-core.js）
    "canvas-geometry.js": 0,  # #255 新建：零自由全局（纯函数，无模块依赖）
    "canvas-placement.js": 0,  # #246 新建：零自由全局（纯函数，无模块依赖）
    "canvas-vector-path.js": 0,  # #255 新建：零自由全局（纯函数，无模块依赖）
    "canvas-layers.js": 2,  # #255 新建：currentEditImage×2（自由全局）
    # #253 新建拖拽对齐吸附：零自由全局（纯函数，无模块依赖）。
    "canvas-snap.js": 0,
    # #253 新建就地快速重命名：零自由全局（纯函数 + 回调式 DOM 层）。
    "canvas-quick-edit.js": 0,
    # #272 新建画布批注层：同 REVERSE_REFERENCE_CEILINGS 注释——3 处为字符串字面量误计，
    # 真实自由全局为 0；钉 3 防真·自由全局引用增长。
    "canvas-annotations.js": 3,
    "canvas-undo.js": 9,  # #551 checks in-flight archive and save ownership.
    "canvas-agent-tui.js": 33,
    "canvas-agent-navigation.js": 0,  # #421 新模块，自由全局引用实测为 0。
    "canvas-agent-activity.js": 0,  # #410 no free canvas globals.
    "canvas-agent-completion.js": 0,  # #413 no free canvas globals.
    "canvas-result-retrieval.js": 0,  # #493 no free canvas globals.
    "canvas-agent-chat.js": 0,  # #415 GET-only reader, no free canvas globals.
    "canvas-agent-viewport.js": 2,  # #485 same injected-property false positives as the reverse-reference count.
    # #324 新建跨项目搜索面板：同上 2 处 `window.focusAndSelectNode`（未接口化，自由侧等于反向侧）。
    "canvas-search.js": 2,
    "canvas-chat-capture.js": 0,
    "canvas-toolbar-tooltips.js": 0,
    "canvas-image-toolbar.js": 0,
    "canvas-image-color.js": 0,
    "canvas-state.js": 0,
    "project-canvas-mutations.js": 0,
    "canvas-layout-utils.js": 0,
    "canvas-core.js": 0,
    "canvas-node-types.js": 0,
}


# 顶层名提取。必须含 `async function`：早期版本只写 `function`，导致
# smart-canvas.js 里 89 个 async 顶层函数对守卫完全隐形——而且正是最关键的
# 一批（saveProjectCanvasUntilSettled / saveCanvas / importProjectMediaReference /
# materializeProjectMediaReferences / flushProjectCanvasBeforeGeneration /
# settleProjectCanvasBeforeOriginalMutation / runGeneration / loadCanvas）。
# 后果：反向引用棘轮上限始终按少算的数定（实测 575 被当成 539），
# 这 89 个名字被模块引用时完全不计入预算。见 test_top_level_names_recognizes_async_function。
TOP_LEVEL_NAME_RE = re.compile(
    r"^(?:async\s+function|function|const|let|var|class)\s+([A-Za-z_$][\w$]*)", re.M
)


def _top_level_names(text: str) -> set[str]:
    return {m.group(1) for m in TOP_LEVEL_NAME_RE.finditer(text)}


def _is_canvas_script(name: str) -> bool:
    from tests.canvas_frontend_sources import is_canvas_module

    return is_canvas_module(name)


def _script_order() -> list[str]:
    return [
        Path(src).name
        for src in re.findall(r'<script src="/static/js/([^"?]+)', HTML.read_text(encoding="utf-8"))
    ]


def _strip_comment_lines(text: str) -> str:
    return "\n".join(
        line
        for line in text.splitlines()
        if not line.strip().startswith(("//", "/*", "*"))
    )


_DECL = re.compile(r"(?:const|let|var|class|function)\s+([A-Za-z_$][\w$]*)")
_ARROW_ARG = re.compile(r"([A-Za-z_$][\w$]*)\s*=>")
_FUNC_PARAMS = re.compile(r"function\s*[A-Za-z_$][\w$]*\s*\(([^)]*)\)")
_ARROW_PARAMS = re.compile(r"\(([^()]*)\)\s*=>")


def _locally_declared_names(text: str) -> set[str]:
    """一个文件里任何位置声明过的名字（顶层、局部、函数参数、箭头参数）。"""
    names: set[str] = set()
    for rx in (_DECL, _ARROW_ARG):
        names.update(m.group(1) for m in rx.finditer(text))
    for rx in (_FUNC_PARAMS, _ARROW_PARAMS):
        for m in rx.finditer(text):
            for word in m.group(1).split(","):
                word = word.strip().split("=")[0].strip()
                if word:
                    names.add(word)
    return names


def _reference_counts(text: str, core: set[str], local: set[str], *, interface: bool = False) -> dict[str, int]:
    """Count exactly like the original per-name regex, including unusual JS names.

    Word-only names can be counted in one scan; names containing non-word
    characters need the original regex because Python's word boundaries can
    split them in surprising places (notably `$`).
    """
    candidates = core - local
    from collections import Counter
    if interface:
        tokens = Counter()
        last_end: dict[str, int] = {}
        for match in re.finditer(r"(?=canvasCore\.(\w+)\b)", text):
            name = match.group(1)
            # Separate per-name findall calls do not overlap with themselves,
            # but matches for different names can overlap.
            if match.start() >= last_end.get(name, 0):
                tokens[name] += 1
                last_end[name] = match.start() + len("canvasCore.") + len(name)
    else:
        tokens = Counter(re.findall(r"\b\w+\b", text))
    counts = {}
    for name in core:
        if name not in candidates:
            continue
        if name and re.fullmatch(r"\w+", name):
            count = tokens[name]
        else:
            prefix = r"canvasCore\." if interface else r"\b"
            count = len(re.findall(prefix + re.escape(name) + r"\b", text))
        if count:
            counts[name] = count
    return counts


def reverse_references() -> dict[str, int]:
    """每个已拆出模块引用 smart-canvas.js 顶层定义的处数。

    只算真耦合：去掉注释行，并且排除该模块自己声明过的同名标识符。
    不排除同名局部变量时，这个指标会把模块内部的 `node`/`item` 之类
    误计成对核心的耦合。
    """
    core = _top_level_names((JS_DIR / "smart-canvas.js").read_text(encoding="utf-8"))
    counts: dict[str, int] = {}
    for module in _canvas_modules():
        path = JS_DIR / module
        if not path.exists():
            counts[module] = 0
            continue
        text = _strip_comment_lines(path.read_text(encoding="utf-8"))
        local = _locally_declared_names(text)
        counts[module] = sum(_reference_counts(text, core, local).values())
    return counts


def interface_references() -> dict[str, int]:
    """每个已拆出模块走 `canvasCore.NAME` 接口引用的处数（按名字归到核心）。

    口径与 reverse_references 同步（去注释行、排除同名局部），并且是它的子集：
    `canvasCore.render` 既计入 render 的反向引用（正则 \brender\b 匹配点号后），
    也计入接口引用。所以 总数 = 自由全局 + 接口，接口化不改变总数。
    """
    core = _top_level_names((JS_DIR / "smart-canvas.js").read_text(encoding="utf-8"))
    counts: dict[str, int] = {}
    for module in _canvas_modules():
        path = JS_DIR / module
        if not path.exists():
            counts[module] = 0
            continue
        text = _strip_comment_lines(path.read_text(encoding="utf-8"))
        local = _locally_declared_names(text)
        counts[module] = sum(_reference_counts(text, core, local, interface=True).values())
    return counts


def free_references() -> dict[str, int]:
    """自由全局引用 = 反向引用总数 - 接口引用（模块还没接口化的那部分）。"""
    reverse = reverse_references()
    iface = interface_references()
    return {module: reverse[module] - iface[module] for module in reverse}


def _canvas_modules() -> tuple[str, ...]:
    """已拆出模块清单，从 `CANVAS_SCRIPTS` 推导，不再手拄。

    以前 `MODULES` 是手写的，与 `canvas_frontend_sources.is_canvas_module` 之间
    没有任何一致性守卫：新增一个模块只改了 HTML 和 `CANVAS_SCRIPTS`，
    就会静默地不参与反向引用计数。
    """
    from tests.canvas_frontend_sources import CANVAS_SCRIPTS

    return tuple(name for name in CANVAS_SCRIPTS if name != "smart-canvas.js")


class CanvasCoreLayerTests(unittest.TestCase):
    def test_counting_matches_per_name_regex_at_word_boundaries(self):
        names = {"a", "ab", "0", "_", "é", "$a", "a$", "a$b", "canvasCore"}
        rng = random.Random(418)
        samples = ["canvasCore.canvasCore.canvasCore.a canvasCore.a$ canvasCore.$a"]
        samples += ["".join(rng.choices("ab_0$é. ", k=200)) for _ in range(200)]
        for text in samples:
            for interface in (False, True):
                prefix = r"canvasCore\." if interface else r"\b"
                expected = {name: count for name in names
                            if (count := len(re.findall(prefix + re.escape(name) + r"\b", text)))}
                self.assertEqual(expected, _reference_counts(text, names, set(), interface=interface))
                self.assertEqual({k: v for k, v in expected.items() if k != "a"},
                                 _reference_counts(text, names, {"a"}, interface=interface))

    def test_one_new_reference_breaks_the_real_per_module_ratchet(self):
        with tempfile.TemporaryDirectory() as directory:
            js = Path(directory)
            (js / "smart-canvas.js").write_text("function render() {}\n", encoding="utf-8")
            module = js / "canvas-fixture.js"
            module.write_text("render();\n", encoding="utf-8")
            with (mock.patch.object(sys.modules[__name__], 'JS_DIR', js),
                  mock.patch.object(sys.modules[__name__], '_canvas_modules', return_value=(module.name,)),
                  mock.patch.dict(REVERSE_REFERENCE_CEILINGS, {module.name: 1}, clear=True)):
                case = CanvasCoreLayerTests('test_reverse_reference_count_does_not_grow')
                before = unittest.TestResult()
                case.run(before)
                self.assertTrue(before.wasSuccessful())
                module.write_text("render();\nrender();\n", encoding="utf-8")
                after = unittest.TestResult()
                case.run(after)
                self.assertEqual(len(after.failures), 1)
                self.assertIn('canvas-fixture.js: 2 > 1', after.failures[0][1])

    def test_top_level_names_recognizes_async_function(self):
        # 守卫自己的回归测试。旧正则只写 `function`，smart-canvas.js 里 89 个
        # async 顶层函数对两个棘轮完全隐形——它们被模块引用时不计入预算。
        # 这批名字恰好是最关键的行为枢纽，所以这个盲点不是边角案例。
        core = _top_level_names(_strip_comment_lines((JS_DIR / "smart-canvas.js").read_text(encoding="utf-8")))
        for name in (
            "saveProjectCanvasUntilSettled",
            "saveCanvas",
            "importProjectMediaReference",
            "materializeProjectMediaReferences",
            "flushProjectCanvasBeforeGeneration",
            "settleProjectCanvasBeforeOriginalMutation",
            "runGeneration",
            "loadCanvas",
        ):
            self.assertIn(name, core, f"async 顶层函数 {name} 未被 TOP_LEVEL_NAME_RE 识别")
        # 下限守卫：棘轮只防「涨」，不防「提取器塌了」。提取到的名字数
        # 突然大幅下降意味着正则坏了，而不是代码变好了。
        self.assertGreaterEqual(len(core), 1000, f"顶层名提取数量异常（{len(core)}）——检查 TOP_LEVEL_NAME_RE")

    def test_module_ceilings_cover_exactly_the_derived_module_set(self):
        # 新增模块时，这里会先红，逼你显式给它记一个上限，而不是静默少计。
        modules = sorted(_canvas_modules())
        self.assertEqual(modules, sorted(REVERSE_REFERENCE_CEILINGS))
        self.assertEqual(modules, sorted(FREE_GLOBAL_REFERENCE_CEILINGS))

    def test_canvas_core_is_loaded_first_among_canvas_scripts(self):
        order = _script_order()
        canvas_scripts = [name for name in order if _is_canvas_script(name)]
        self.assertIn("canvas-core.js", canvas_scripts)
        # canvas-node-types.js 是唯一可以排在它前面的脚本：canvas-core.js 里的
        # isSmartImageNode/isSmartGroupNode 要读 NODE_TYPE_*（见 test_node_type_constants）。
        self.assertEqual(
            canvas_scripts[:canvas_scripts.index("canvas-core.js")],
            [n for n in canvas_scripts[:canvas_scripts.index("canvas-core.js")] if n == "canvas-node-types.js"],
            "only canvas-node-types.js may load before canvas-core.js; got: %r" % canvas_scripts)
        self.assertEqual(canvas_scripts[-1], "smart-canvas.js")

    def test_canvas_core_is_first_in_the_test_aggregator(self):
        from tests.canvas_frontend_sources import CANVAS_SCRIPTS

        canvas_scripts = [name for name in CANVAS_SCRIPTS if name.startswith("canvas-")]
        self.assertIn(canvas_scripts[0], ("canvas-core.js", "canvas-node-types.js"))
        self.assertEqual(canvas_scripts[1], "canvas-core.js")

    def test_shared_helpers_live_in_canvas_core_not_smart_canvas(self):
        core_text = (JS_DIR / "canvas-core.js").read_text(encoding="utf-8")
        core_names = _top_level_names(core_text)
        smart_names = _top_level_names((JS_DIR / "smart-canvas.js").read_text(encoding="utf-8"))
        missing = sorted(name for name in CORE_NAMES if name not in core_names)
        still_in_smart_canvas = sorted(name for name in CORE_NAMES if name in smart_names)
        self.assertEqual([], missing)
        self.assertEqual([], still_in_smart_canvas)

    def test_module_owned_state_lives_in_its_own_module(self):
        smart_names = _top_level_names((JS_DIR / "smart-canvas.js").read_text(encoding="utf-8"))
        for module, names in MODULE_OWNED.items():
            owned = _top_level_names((JS_DIR / module).read_text(encoding="utf-8"))
            missing = sorted(name for name in names if name not in owned)
            self.assertEqual([], missing, f"{module} 缺少自己的状态定义")
            leaked = sorted(name for name in names if name in smart_names)
            self.assertEqual([], leaked, f"{module} 的状态仍留在 smart-canvas.js")

    def test_no_top_level_name_is_declared_twice_across_loaded_scripts(self):
        # classic 脚本共享同一个全局词法作用域：同一个 `let`/`const` 名字在两个文件里
        # 各声明一次，不会在 Python 侧报错，而是整份 smart-canvas.js 解析失败，
        # 表现是画布一个节点都不渲染。#173 下沉过程中实测踩过这个坑。
        # 扫描面是 smart-canvas.html 加载的全部脚本，不只画布模块：
        # 跟 i18n.js 这类非画布脚本撞名，坏法一模一样。
        seen: dict[str, list[str]] = {}
        for name in _script_order():
            path = JS_DIR / name
            if not path.exists():
                continue
            for m in TOP_LEVEL_NAME_RE.finditer(path.read_text(encoding="utf-8")):
                seen.setdefault(m.group(1), []).append(name)
        duplicates = {name: files for name, files in seen.items() if len(files) > 1}
        self.assertEqual({}, duplicates)

    def test_reverse_reference_count_does_not_grow(self):
        counts = reverse_references()
        self.assertEqual(sorted(REVERSE_REFERENCE_CEILINGS), sorted(counts))
        regressions = [
            f"{module}: {counts[module]} > {REVERSE_REFERENCE_CEILINGS[module]}"
            for module in sorted(counts)
            if counts[module] > REVERSE_REFERENCE_CEILINGS[module]
        ]
        self.assertEqual(
            [],
            regressions,
            "模块反向引用 smart-canvas.js 的处数上升；按功能继续拆分之前，"
            "先把被回调的名字下沉到 canvas-core.js。",
        )

    def test_free_global_reference_count_does_not_grow(self):
        # #201 轨道 1 的真实进展指标（ADR 0020）：自由全局引用只许降。
        # 改写成 canvasCore.NAME 后总数不变（本表不松），自由侧才降——
        # 自由侧的独立名字数决定模块独立单测要桩多少个外部名字。
        free = free_references()
        self.assertEqual(sorted(FREE_GLOBAL_REFERENCE_CEILINGS), sorted(free))
        regressions = [
            f"{module}: {free[module]} > {FREE_GLOBAL_REFERENCE_CEILINGS[module]}"
            for module in sorted(free)
            if free[module] > FREE_GLOBAL_REFERENCE_CEILINGS[module]
        ]
        self.assertEqual(
            [],
            regressions,
            "模块对 smart-canvas.js 的自由全局引用上升；新增裸引用前，"
            "先让新名字走 canvasCore 接口或下沉到 canvas-core.js。",
        )


if __name__ == "__main__":
    unittest.main()
