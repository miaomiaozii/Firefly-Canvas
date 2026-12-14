// #219 canvas-generation-tasks.js 行为单元测试（#199 轨道 4 续：轨道 1 接口化后自由外部名
// 从 42 降到 22，已低于 canvas-undo.js 29 / canvas-connections.js 28 的「可测」线，
// ADR 0020 判据解锁补测）。
//
// canvas-generation-tasks.js 是画布生成任务生命周期模块（#154 从 smart-canvas.js 抽离）：
// 生成提交（firefly-canvas-v1 项目 API 路径）、#189 预生成 flush 失败后的持久化续跑
// （idempotency_key 服务端去重）、#197 四道保存关卡的 pending-action 队列
// （queue→mirror→clear-on-send→seed 恢复）、#198 重放失败的有界重试写回、
// 失败任务取回/重试（retryFailedGeneration）与任务轮询。
// 本文件顶层只有声明（window.__fc* 可观测句柄除外），加载期不触碰外部名。
//
// 依赖面实测（tests/test_canvas_core_layer.py 棘轮口径：独立外部名，总数/自由/接口）：
// **42 个来自 smart-canvas.js 的名字**（自由 22 名 35 处 + 接口 20 名 78 处）
// + **13 个来自 canvas-media-history.js** + **1 个来自 canvas-image-editor.js**。
// 其中：
//   - 13 个由**加载真实模块**满足（不桩）：
//       canvas-core.js       → canvas(let 绑定) / settings(let) / tr / uid / nowMs / toast /
//                              smartGenerationSubmissions / resultMediaUrls /
//                              MEDIA_GROUP_DEFAULT_SCALE / MEDIA_GROUP_PREVIOUS_DEFAULT_SCALE /
//                              smartPendingActionPersister / smartPendingActionRebuilderFor
//                              （register* 两个真实注册函数供测试侧接入 persister/rebuilder）
//       canvas-state.js      → canvasState
//       canvas-node-types.js → NODE_TYPE_PROMPT
//   - 26 个手写桩（全部来自不可独立加载的宿主脚本 smart-canvas.js /
//     canvas-media-history.js / canvas-image-editor.js，按真实契约最小化）：
//       smart-canvas.js 自由名 9 个（22 个里的已测路径子集；其余 13 个在
//       video/RunningHub/LLM/prompt-node 路径，本轮不桩、不测）：
//       - apiErrorMessage / trf / parseSizeAspect / parseSizePair / reducedAspectRatio /
//         copyMediaSizeFields —— 单行契约镜像（分别对应 smart-canvas.js:717-733 /
//         314-316 / 1550-1558 / 875-878 / 879-885 与 copyMediaSizeFields 的字段覆盖语义）
//       - apiImageUsesExplicitResolution / imageRefsOnly / sizeForRun /
//         flushProjectCanvasBeforeGeneration / requestSmartEdgeReveal
//         —— 零逻辑数据驱动/记录器
//       canvasCore 接口成员 12 个（真实 canvasCore Proxy 运行期按名解析到这些全局属性）：
//       - render / scheduleSave / saveCanvas / requestSmartEdgeReveal 之外：
//         acceptProjectGenerationRegistration / importProjectMediaReference /
//         mediaNodeDefaultScale / smartGroupContainingNode / canvasId —— 零逻辑
//         记录器/数据；trf / copyMediaSizeFields / stripImageGenerationMeta 见上
//       canvas-media-history.js 9 个（该模块 98 处反向引用，不可独立加载）：
//       - beginSmartPendingHistoryLog（记录器，返回固定 id）/ smartPendingHistoryId（'') /
//         ensureSmartPendingHistoryLogs（记录器）/ failSmartPendingHistoryLog（记录器）/
//         cleanHistoryImages（恒等，测试只喂空数组或已成形媒体项）
//       - hydrateProjectMediaReferences（恒等）/ smartHistoryTaskId、smartPendingHistoryTaskId
//         （纯数据访问器）/ mergeSmartHistoryRecordLists（拼接）/ smartHistoryModal（元素桩）
//         —— cancel/重试终态落账路径依赖；曾缺桩导致假时钟回调里 ReferenceError 吞进
//         promise 链 → 测试永挂（#287）
//       canvas-core.js 1 个：nowMs（忠实时钟访问器）；scheduleSmartHistoryWindowRender no-op/ hydrateProjectMediaReferences（恒等）/
//       smartHistoryTaskId、smartPendingHistoryTaskId（纯数据访问器，与真实实现同语义）
//       canvas-image-editor.js 1 个：
//       - validOutpaintSize（零逻辑返回 null；测试节点不设置 outpaintSize）
//   - 浏览器全局：fetch 换成测试内记录器（桩掉 harness 默认的抛错 fetch），
//     document.getElementById('toast') 显式注册元素（供真实 canvas-core toast 运行）。
// ADR 0020 判据「桩要开始重新实现产品逻辑就停」：26 个手写桩里 20 个零逻辑
// （记录器/数据驱动/恒等），6 个单行契约镜像（逐字对应上述真实实现的行为分支，
// 测试路径触达的分支全部一致）。
//
// 防的回归（全部断言可观察输出/副作用，不是「不抛错就算过」）：
//   - #197 pending-action 时序：queue 写内存 Map + 节点 pendingActionResumes 镜像 +
//     scheduleSave；clear-on-send（persister 返回 true 才发 fetch，且发前从 Map 删除
//     ——single-shot）；persister 未落盘（返回 false）时 entry 与节点标记都必须保留，
//     下一次 save settle 再放；节点被删 → dropped-node-gone；刷新后（Map 为空）从节点
//     持久化标记 seed + 经真实 registerSmartPendingActionRebuilder 重建 replay 闭包；
//     seed 时重试预算已耗尽（replayAttempts>=3）→ 标记从节点删除、不再发请求。
//   - #198 重放失败：fetch 前标记已从盘上清除，失败必须把标记**写回**节点（带
//     replayAttempts 与 nextRetryAt），backoff 60000/180000ms 内不重放，预算 3 次
//     耗尽后永久删除并落 dropped-retry-exhausted；每次写回 dispatch pagehide
//     （pagehide crash-recovery flush 立刻把写回标记存盘）。
//   - #189 队列/幂等：upsert/clearSmartGenerationSubmission 按 idempotencyKey 去重与
//     pending 计数；runApiGeneration 预生成 flush 失败 → 不取消请求，标记进
//     smartPendingPersistenceKeys，save settle 后 resumeSmartPersistencePendingTasks
//     用**同一个 idempotency_key** 重放（服务端按 key 去重）；重放 409 → 清标记，
//     500×2 unknown → 保留标记；queueSmartGenerationRegistration 按节点串行化、
//     前一个失败不影响后一个、完成后清队列 Map；postProjectImageTaskWithReplay 的
//     2 次重试语义（<500 立即拒绝不重试 / 5xx 重试一次 / 耗尽 → smartSubmissionUnknown
//     且携带 payload.idempotency_key）。
//   - 纯函数：aspectRatioForRun 预设/custom/source 三分支（含 reducedAspectRatio 链路）、
//     projectVideoSizeForRun 尺寸矩阵、extractUpstreamTaskId 正则、projectImageTaskUrl
//     路由矩阵、smartPendingActionReplaySucceeded 的 local-edit output_asset_id 判定。
//
// 判为**本轮单测不覆盖**的行为（不是「永远绿的假断言」，是预算/边界外的真实路径）：
//   - runPromptLLMNode / runRunningHubGeneration / runApiVideoGeneration：依赖
//     smart-canvas.js 13 个自由名（LLM 输入收集、RunningHub 节点构造、视频参考处理），
//     本轮 22 名预算只覆盖图像路径；这些路径由浏览器 runner 兜底。
//   - pollSmartCanvasTask（900×2s）的长轮询循环本身：
//     单测只覆盖单次状态迁移（succeeded/cancelled/failed/timeout），
//     分钟级真实轮询无法在单测层有意义地验证。

import assert from 'node:assert/strict';
import test from 'node:test';
import { readFileSync } from 'node:fs';
import { createCanvasContext, loadModules, globalFunction, evaluate, fromContext } from './harness.mjs';

// 宿主侧微任务排空：被测代码里的 fire-and-forget（void async）用宿主 tick 等它落定。
// 不触碰 ctx 的 harness 定时器——那些必须由测试显式 advanceTimers() 驱动。
const tick = () => new Promise(resolve => setTimeout(resolve, 0));

function loadHostFunctions(ctx, source, names){
    for(const name of names){
        const declaration = source.match(new RegExp(`^(?:async )?function ${name}\\(`, 'm'));
        assert.ok(declaration, name);
        const start = declaration.index;
        const lineEnd = source.indexOf('\n', start);
        const firstLine = source.slice(start, lineEnd);
        evaluate(ctx, /}\s*$/.test(firstLine) ? firstLine : source.slice(start, source.indexOf('\n}', start) + 2));
    }
}

test('#544 video transport replays the same unacknowledged intent after a lost response', async () => {
    const {ctx, harness} = loadGenerationTasksModule();
    ctx.sleep = async () => {};
    const bodies = [];
    harness.fetchResponder = (_url, options) => {
        bodies.push(JSON.parse(options.body));
        if(bodies.length === 1) throw new Error('response lost');
        return fakeResponse({data:{task_id:'project_vid_existing', status:'running'}});
    };
    const result = await globalFunction(ctx, 'postProjectVideoTask')('proj-1', {idempotency_key:'same-intent'});
    assert.equal(result.task_id, 'project_vid_existing');
    assert.deepEqual(bodies, [{idempotency_key:'same-intent'}, {idempotency_key:'same-intent'}]);
});

for(const choice of [false, true]) test(`#544 unknown submission acknowledgement: ${choice}`, async () => {
    const {ctx, harness} = loadGenerationTasksModule();
    const bodies = [];
    const confirms = [];
    const detail = {code:'video_submission_unknown', task_id:'project_vid_original', can_recover:true};
    harness.fetchResponder = (_url, options) => {
        bodies.push(JSON.parse(options.body));
        return bodies.length === 1 ? fakeResponse({ok:false,status:409,data:{detail}})
            : fakeResponse({data:{task_id:'project_vid_new', status:'queued'}});
    };
    const run = globalFunction(ctx, 'postProjectVideoTask')('proj-1', {idempotency_key:'same-intent'}, {
        confirmCharge:async receipt => { confirms.push(receipt); return choice; }
    });
    if(choice) assert.equal((await run).task_id, 'project_vid_new');
    else await assert.rejects(run, error => error.smartVideoNotSubmitted === true);
    assert.deepEqual(confirms, [detail]);
    assert.deepEqual(bodies, choice ? [{idempotency_key:'same-intent'}, {idempotency_key:'same-intent', acknowledge_possible_charge:true}]
        : [{idempotency_key:'same-intent'}]);
});

test('#544 active submission never enters the charge dialog', async () => {
    const {ctx, harness} = loadGenerationTasksModule();
    harness.fetchResponder = () => fakeResponse({ok:false,status:409,data:{detail:{code:'video_generation_node_active'}}});
    const run = globalFunction(ctx, 'postProjectVideoTask')('proj-1', {idempotency_key:'busy'}, {
        confirmCharge:() => assert.fail('must not prompt for an active node')
    });
    await assert.rejects(run, {message:'smart.projectVideoAlreadyRunning'});
    assert.equal(harness.fetchLog.length, 1);
});

function loadImageSizing(ctx, source){
    for(const name of ['IMAGE_RATIO_PRESETS', 'SIZE_MAP', 'RES_LONG_SIDE', 'RES_PIXEL_LIMIT']){
        const declaration = source.match(new RegExp(`^const ${name} = [\\s\\S]*?;`, 'm'));
        assert.ok(declaration, name);
        evaluate(ctx, declaration[0]);
    }
    ctx.modelSpecs = {};
    loadHostFunctions(ctx, source, ['parseSizeValue', 'parseRatioValue', 'ratioLog', 'apiImageAllowedAspectRatios',
        'alignRatioToModel', 'apiImageUsesExplicitResolution', 'apiImageSize', 'isGptImageAutoSizeModel',
        'defaultSmartApiResolution', 'sizeForRun']);
}

// 加载真实底层模块 + 被测模块（按 HTML 相对顺序，harness 会排序）：
// canvas-node-types.js → canvas-core.js → canvas-state.js → canvas-generation-tasks.js。
// 外部名在 loadModules 之前用全局属性桩好即可（canvasCore Proxy 是惰性解析，
// 运行期才按名解析）。
function loadGenerationTasksModule({ nodes = [], canvasPayload = null } = {}) {
    const { ctx, harness } = createCanvasContext();
    const calls = [];
    const source = readFileSync('static/js/smart-canvas.js', 'utf8');
    loadHostFunctions(ctx, source, ['imageProviders', 'primaryProviderId', 'volcengineProvider', 'orderedProviderModels',
        'apiProviderById', 'imageProviderSelection', 'imageGenerationSelectionError', 'isApiLikeEngine',
        'apiImageModelSpec', 'apiImageOutputFormat', 'apiImageBackgroundParam', 'apiImageBackground', 'apiImageBackgroundConflict',
        'selectedGenerationMedia', 'generationRequestFingerprint', 'generationMediaIdentity', 'assertSavedGenerationMedia',
        'apiImageBoundedCapability', 'isLegacySoonSeedream4k', 'boundedImageRatioPair', 'assertH3RunRatio', 'assertH3RunRatioBeforeReferences',
        'generationOutpaintSize', 'prepareGenerationRequest', 'liveNode', 'projectVideoFailure',
        'applyApiVideoGenerationResult', 'resumeSavedProjectVideo']);
    ctx.AbortSignal = AbortSignal;
    ctx.modelSpecs = {};
    loadHostFunctions(ctx, readFileSync('static/js/canvas-media-history.js', 'utf8'), ['mediaReferenceSource']);
    ctx.apiProviders = [{id:'p1', image_models:['m1']}];
    // --- 数据驱动注册表：测试显式喂数据，桩零逻辑（防「第二套假核心」） ---
    harness.flushResult = true;                 // flushProjectCanvasBeforeGeneration 返回值
    harness.imageRefs = [];                     // imageRefsOnly(refs) 返回值
    harness.sizeForRunResult = '1024x768';      // sizeForRun(settings) 返回值
    harness.explicitResolution = false;         // apiImageUsesExplicitResolution 返回值
    harness.pendingHistoryLogs = [];            // beginSmartPendingHistoryLog 记录
    harness.ensureHistoryCalls = [];            // ensureSmartPendingHistoryLogs 记录
    harness.failHistoryCalls = [];              // failSmartPendingHistoryLog 记录
    harness.acceptedResults = [];               // canvasCore.acceptProjectGenerationRegistration 记录
    harness.alignCalls = [];                    // canvasCore.alignRatioToModel 记录（零逻辑桩，只记录入参）
    harness.rebuilderCalls = [];                // 测试注册的 rebuilder 记录
    harness.replayFired = [];                   // 测试 replay 闭包触发记录
    harness.persisterCalls = [];                // 测试 persister 记录
    harness.fetchLog = [];                      // fetch(url, options) 记录
    harness.fetchResponder = null;              // (url, options) => Response 替身

    const toastEl = harness.element('toast');   // 真实 canvas-core toast 需要 #toast 元素

    // --- canvasCore 接口成员（真实 canvasCore Proxy 运行期按名解析到这些全局属性） ---
    ctx.render = () => calls.push('render');
    ctx.scheduleSave = () => calls.push('scheduleSave');
    ctx.canvasId = 'cv-1';
    ctx.canvasProjectGone = false;
    loadHostFunctions(ctx, source, ['canvasProjectDeleted']);
    ctx.saveCanvas = async () => { calls.push('saveCanvas'); return true; };
    ctx.acceptProjectGenerationRegistration = async (result) => {
        harness.acceptedResults.push(result);
        return true;
    };
    ctx.importProjectMediaReference = async (ref) => ref;
    ctx.mediaNodeDefaultScale = () => 1;
    ctx.smartGroupContainingNode = () => null;
    ctx.stripImageGenerationMeta = (item) => item;  // 恒等：测试只验证 url/kind/name 成形
    // 单行契约镜像（copyMediaSizeFields 的字段覆盖语义：fields 覆盖 item 同名字段）。
    ctx.copyMediaSizeFields = (item, fields) => ({ ...item, ...fields });
    // #199 轨道 4：两条发图路径生成前都要把残留比例收敛到模型能力内。
    // 桩只记录入参（收敛算法本身由 tests/test_canvas_ratio_model_alignment.py 钉）。
    ctx.alignRatioToModel = (settings) => { harness.alignCalls.push(settings); };
    // --- smart-canvas.js 自由名桩（22 个里的 9 个：已测路径子集） ---
    // 单行契约镜像（smart-canvas.js:717-733 触达分支：null/string/detail 字符串/JSON 兜底；
    // 数组 detail 的 pydantic 校验错误分支不在测试路径里）。
    ctx.apiErrorMessage = (data, fallback = 'fallback') => {
        if (!data) return fallback;
        if (typeof data === 'string') return data || fallback;
        const detail = data.detail ?? data.error ?? data.message;
        if (typeof detail === 'string') return detail || fallback;
        try { return JSON.stringify(data); } catch (e) { return fallback; }
    };
    ctx.apiImageUsesExplicitResolution = () => harness.explicitResolution;
    ctx.imageRefsOnly = () => harness.imageRefs;
    ctx.sizeForRun = () => harness.sizeForRunResult;
    ctx.flushProjectCanvasBeforeGeneration = async () => harness.flushResult;
    ctx.requestSmartEdgeReveal = (node) => calls.push('edgeReveal:' + (node?.id || ''));
    // 单行契约镜像（smart-canvas.js:1550-1558）：尺寸串/比例串 → {w,h}。
    ctx.parseSizeAspect = (sizeText) => {
        const text = String(sizeText || '').trim();
        const dims = text.match(/(\d+)\s*[x×]\s*(\d+)/i);
        if (dims) return { w: Math.max(1, Number(dims[1])), h: Math.max(1, Number(dims[2])) };
        const ratio = text.match(/(\d+)\s*[:：]\s*(\d+)/);
        if (ratio) return { w: Math.max(1, Number(ratio[1])), h: Math.max(1, Number(ratio[2])) };
        return { w: 1, h: 1 };
    };
    // 单行契约镜像（smart-canvas.js:875-878）。
    ctx.parseSizePair = (value) => {
        const m = String(value || '').match(/(\d+)\s*x\s*(\d+)/i);
        return m ? { width: Number(m[1]), height: Number(m[2]) } : null;
    };
    // 单行契约镜像（smart-canvas.js:879-885）：gcd 约分比例。
    ctx.reducedAspectRatio = (width, height) => {
        let w = Math.max(1, Math.round(Number(width) || 1));
        let h = Math.max(1, Math.round(Number(height) || 1));
        let a = w, b = h;
        while (b) { const r = a % b; a = b; b = r; }
        return `${w / a}:${h / a}`;
    };

    // --- canvas-media-history.js 9 个桩（该模块不可独立加载） ---
    ctx.beginSmartPendingHistoryLog = (node, defaults) => {
        const id = `ph-${harness.pendingHistoryLogs.length + 1}`;
        harness.pendingHistoryLogs.push({ node: node?.id || '', defaults });
        return id;
    };
    ctx.smartPendingHistoryId = () => '';
    ctx.ensureSmartPendingHistoryLogs = (node, tasks, defaults) => {
        harness.ensureHistoryCalls.push({ node: node?.id || '', tasks, defaults });
    };
    ctx.failSmartPendingHistoryLog = (taskId, error) => {
        harness.failHistoryCalls.push({ taskId, error });
    };
    ctx.cleanHistoryImages = (images = []) => (images || []);
    // hydrateProjectMediaReferences：恒等桩。真实实现重写媒体引用 URL，测试喂的
    // 都是已成形媒体项（与 cleanHistoryImages 同约定）；缺这个桩会让 cancel 终态
    // 路径在假时钟回调里抛 ReferenceError，promise 链被假时钟吞掉 → 进程永挂（#287）。
    ctx.hydrateProjectMediaReferences = (value) => value;
    // 纯数据访问器（与 canvas-media-history.js 真实实现同语义，无业务逻辑）：
    ctx.smartHistoryTaskId = (log) => String(log?.task_id || log?.request?.task_id || log?.request?.taskId || '').trim();
    ctx.smartPendingHistoryTaskId = (log) => {
        const request = log?.request || {};
        return String(request.task_id || request.taskId || '').trim();
    };
    // 拼接桩：真实实现按 key 去重合并；测试只喂单边列表，拼接即可满足断言。
    ctx.mergeSmartHistoryRecordLists = (localLogs, remoteLogs) => [...(localLogs || []), ...(remoteLogs || [])];
    // 终态落账路径的 UI/时钟依赖（忠实时钟访问器 + 无状态渲染 no-op + 弹窗元素）：
    ctx.nowMs = () => Date.now();
    ctx.scheduleSmartHistoryWindowRender = () => {};
    ctx.smartHistoryModal = harness.element('smartHistoryModal');

    // --- canvas-image-editor.js 1 个桩 ---
    ctx.validOutpaintSize = () => null;  // 测试节点不设置 outpaintSize

    // --- fetch 记录器（替换 harness 默认的抛错 fetch） ---
    ctx.fetch = async (url, options) => {
        harness.fetchLog.push({ url, options });
        if (harness.fetchResponder) return harness.fetchResponder(url, options);
        throw new Error(`harness: unrecorded fetch ${url}`);
    };

    loadModules(ctx, ['canvas-node-types.js', 'canvas-core.js', 'canvas-state.js', 'canvas-generation-tasks.js']);

    // 单行契约镜像（smart-canvas.js:314-316），用真实 tr（canvas-core.js 加载后才存在；
    // 无 StudioI18n 时 tr 返回 key 本身，测试断言基于 key）。
    const trReal = globalFunction(ctx, 'tr');
    ctx.trf = (key, values = {}) =>
        Object.entries(values).reduce((text, [name, value]) => text.replaceAll(`{${name}}`, String(value)), trReal(key));

    // 运行期状态：canvas 是 canvas-core.js 的词法 let 绑定（不是全局对象属性），必须用
    // evaluate 赋值；canvasState 是 window.canvasState 对象，宿主侧直接改属性即可。
    const payload = canvasPayload || {
        id: 'cv-1',
        format: 'firefly-canvas-v1',
        project_id: 'proj-1',
        revision: 7,
        nodes,
        history: [],
    };
    ctx.__canvasPayload = payload;
    evaluate(ctx, 'canvas = __canvasPayload');
    ctx.canvasState.nodes = nodes;
    void toastEl;
    return { ctx, harness, calls };
}

function observeImageCompletion(ctx, harness){
    const messages = [];
    ctx.StudioI18n = {t:key => {
        if(key !== 'smart.generationCompletedImages') return key;
        messages.push(key);
        return '已生成 {n} 张';
    }};
    return {messages, toastEl:harness.element('toast')};
}

test('#614 image completion counts task slots after a broadcast and notifies only once off-node', async () => {
    const taskId = 'project_img_same_asset';
    const node = {id:'result', images:[], pending:8, pendingTasks:[{taskId, kind:'image', count:8}]};
    const {ctx, harness} = loadGenerationTasksModule({nodes:[node]});
    const {messages, toastEl} = observeImageCompletion(ctx, harness);
    ctx.canvasState.selectedId = 'unrelated-node';
    const url = '/api/project-library/proj-1/media/a';
    const image = {url, asset_id:'a', kind:'image'};
    const image_items = [
        {...image, output_id:'a-first'}, {...image, output_id:'a-first'},
        {...image, output_id:'a-second'},
        {...image, output_order:0}, {...image, output_order:0}, {...image, output_order:1},
    ];
    const history_record = {id:'record', task_id:taskId, type:'online-image', status:'succeeded',
        outputs:image_items.map(({url, ...slot}) => slot)};
    const result = {image_items, images:image_items.map(slot => slot.url), history_record, history_recorded:true,
        result_node_id:node.id, final_node:{images:[image, {url:'/old.png'}], pendingTasks:[]}};
    harness.fetchResponder = () => fakeResponse({data:{status:'succeeded', type:'project-online-image', result}});
    const poll = globalFunction(ctx, 'pollSmartCanvasTask');
    const waiter = poll(taskId);
    const secondWaiter = poll(taskId);
    // A websocket snapshot can remove the pending card before the active owner's GET settles.
    globalFunction(ctx, 'absorbProjectGenerationResult')(result, taskId);
    globalFunction(ctx, 'resumeSmartPendingTasks')();
    assert.equal(toastEl.classList.contains('show'), false, 'snapshot adoption alone is silent');
    harness.advanceTimers();
    await Promise.all([waiter, secondWaiter]);
    assert.equal(harness.fetchLog.length, 1);
    assert.equal(ctx.canvasState.selectedId, 'unrelated-node');
    assert.equal(toastEl.textContent, '已生成 4 张');
    assert.equal(toastEl.classList.contains('show'), true);
    const repeat = poll(taskId);
    harness.advanceTimers();
    await repeat;
    assert.equal(messages.length, 1, 'a later repeat terminal cannot replay the toast');
    assert.equal(toastEl.classList.contains('show'), false);
});

test('#614 opening a canvas with historical successful images is silent', async () => {
    const taskId = 'project_img_historic';
    const image = {asset_id:'old', kind:'image', url:'/api/project-library/proj-1/media/old'};
    const node = {id:'result', images:[image]};
    const history = [{id:'historic', task_id:taskId, type:'online-image', status:'succeeded', outputs:[image]}];
    const {ctx, harness} = loadGenerationTasksModule({nodes:[node], canvasPayload:{format:'firefly-canvas-v1', project_id:'proj-1', history}});
    const {messages, toastEl} = observeImageCompletion(ctx, harness);
    globalFunction(ctx, 'resumeSmartPendingTasks')();
    harness.advanceTimers();
    await tick();
    assert.equal(harness.fetchLog.length, 0);
    assert.equal(messages.length, 0);
    assert.equal(toastEl.classList.contains('show'), false);
});

for(const recoverFirst of [true, false]) test(`#614 manual recovery and owner poll dedupe (recover first: ${recoverFirst})`, async () => {
    const taskId = 'project_img_recovery_race';
    const node = {id:'result', images:[], pending:1, pendingTasks:[{taskId, kind:'image', recoverTaskId:'upstream'}]};
    const {ctx, harness} = loadGenerationTasksModule({nodes:[node]});
    const {messages, toastEl} = observeImageCompletion(ctx, harness);
    const result = {image_items:[{url:'/recovered.png', kind:'image'}]};
    let respond;
    harness.fetchResponder = url => url.endsWith('?recover=1') ? new Promise(resolve => { respond = resolve; })
        : fakeResponse({data:{status:'succeeded', result}});
    const pending = globalFunction(ctx, 'pollSmartCanvasTask')(taskId);
    const recovered = globalFunction(ctx, 'querySmartImageTaskNow')(node.id, taskId);
    const settleQuery = () => respond(fakeResponse({data:{status:'succeeded', result}}));
    if(recoverFirst){
        settleQuery();
        await recovered;
    }
    harness.advanceTimers();
    await pending;
    if(!recoverFirst){
        settleQuery();
        await recovered;
    }
    assert.equal(toastEl.textContent, '已生成 1 张');
    assert.equal(messages.length, 1);
});

for(const [name, taskId, status, result] of [
    ['failed with retained result', 'project_img_failed', 'failed', {images:['/partial.png']}],
    ['cancelled with retained result', 'project_img_cancelled', 'cancelled', {images:['/partial.png']}],
    ['timed out with retained result', 'project_img_timeout', 'timeout', {images:['/partial.png']}],
    ['video with image preview', 'project_vid_video', 'succeeded', {images:['/preview.png']}],
    ['unverified slots and old node images', 'project_img_empty', 'succeeded', {
        image_items:[{output_id:'missing'}, {url:' ', kind:'image'}, {url:'/result.mp4', kind:'video'}],
        final_node:{images:[{url:'/previous.png'}]},
    }],
]) test(`#614 no image completion for ${name}`, async () => {
    const {ctx, harness} = loadGenerationTasksModule();
    const {messages, toastEl} = observeImageCompletion(ctx, harness);
    harness.fetchResponder = () => fakeResponse({data:{status, result}});
    const settled = globalFunction(ctx, 'pollSmartCanvasTask')(taskId);
    harness.advanceTimers();
    if(status === 'succeeded') await settled;
    else await assert.rejects(settled);
    assert.equal(messages.length, 0);
    assert.equal(toastEl.classList.contains('show'), false);
});

test('#684 local receipt failure from an active poll is terminal without provider confirmation', async () => {
    const taskId = 'project_img_unsent';
    const message = '本地任务回执保存失败，请求未发出，不会扣费。';
    const {ctx, harness} = loadGenerationTasksModule();
    harness.fetchResponder = () => fakeResponse({data:{status:'failed', error:message,
        can_recover:false, submission_unknown:false, bound_image_poll:false,
        result:{history_recorded:true, history_record:{id:'local-failure', task_id:taskId, type:'online-image',
            status:'failed', error:message, failure:{code:'IMAGE_SUBMIT_NOT_SENT', message}, outputs:[]}}}});
    const settled = globalFunction(ctx, 'pollSmartCanvasTask')(taskId);
    harness.advanceTimers();
    await assert.rejects(settled, error => {
        assert.equal(error.message, message);
        assert.equal(error.providerFailure, true, 'a local failure is still terminal, not a poll transport failure');
        assert.equal(error.confirmedImageFailure, undefined);
        return true;
    });
});

test('#614 RunningHub App completion counts returned images but not generic video or opaque outputs', async () => {
    const {ctx, harness} = loadGenerationTasksModule();
    const {messages, toastEl} = observeImageCompletion(ctx, harness);
    Object.assign(ctx, {
        selectedRunningHubRef:()=>({id:'app', kind:'app'}), rhActiveFields:()=>['input'],
        rhMediaForRun:()=>({}), rhBuildNodeInfoList:async()=>[],
    });
    const image_items = [
        {url:'https://example.invalid/output.png', kind:'image'},
        {url:'https://example.invalid/output.mp4?token=stub#video', kind:'image'},
        {url:'https://example.invalid/opaque', kind:'image'},
    ];
    harness.fetchResponder = url => fakeResponse({data:url.endsWith('/submit')
        ? {taskId:'app-task'} : {status:'SUCCESS', image_items, urls:image_items.map(item=>item.url)}});
    const run = globalFunction(ctx, 'runRunningHubGeneration')('test', []);
    await tick();
    harness.advanceTimers();
    const urls = await run;
    assert.equal(urls.length, 3, 'feedback cannot change RunningHub writeback');
    assert.equal(toastEl.textContent, '已生成 1 张');
    assert.equal(messages.length, 1);
});

// Exercise the actual foreground caller with the real polling and resume functions.
// The server responses are fixtures: they test frontend history ownership, not
// whether the real server persists exactly one foreground history record.
for (const scenario of [
    {name:'server recorded image failure', server:true},
    {name:'server recorded recoverable failure', server:true, upstream:true},
    {name:'unrecorded recoverable failure', upstream:true, legacy:1},
    {name:'failure with old image is not success', server:true, old:true},
    {name:'group branch failure keeps retry state', server:true, group:true},
    {name:'group branch partial failure keeps output and retry state', server:true, group:true, partial:true},
    {name:'server recorded video failure', server:true, kind:'video'},
    {name:'server recorded timeout', server:true, timeout:true},
    {name:'unrecorded failure without pending history', legacy:1},
    {name:'unrecorded failure converts pending history', pending:true},
    {name:'server failure with partial output', server:true, partial:true},
    {name:'mixed failed and successful tasks', server:true, mixed:true},
    {name:'user cancellation with partial output', server:true, partial:true, cancelled:true},
    {name:'user cancellation without output', server:true, cancelled:true},
    {name:'video cancellation with partial output', server:true, kind:'video', partial:true, cancelled:true},
    {name:'video cancellation without output', server:true, kind:'video', cancelled:true},
    {name:'group image source restored on cancellation', server:true, group:true, source:true, cancelled:true},
    {name:'group image source restored on video cancellation', server:true, group:true, source:true, kind:'video', cancelled:true},
    {name:'uses the aligned ratio for pending geometry and persisted run metadata', retry:true, align:true},
    {name:'transient network error retries to success', retry:true},
    {name:'transient network error retries to terminal failure', retry:true, retryFail:true},
]) test(`foreground ${scenario.name}`, async () => {
    const node = {id:'n1', images:scenario.source ? [{url:'/source.png'}] : []};
    const {ctx, harness} = loadGenerationTasksModule({nodes:[node]});
    const history = [], restores = [], clears = [];
    let recoverableChecks = 0;
    Object.assign(ctx, {
        selectedNode:()=>node, buildPromptRequest:()=>({prompt:'test', displayPrompt:'test', refs:[]}),
        smartNodeInFlight:()=>false, cloneSmartSettings:s=>({...s}), smartSettingsForNode:()=>({engine:'api', apiKind:scenario.kind || 'image', provider_id:'p1', count:1}),
        smartRunNeedsPrompt:()=>true, isApiLikeEngine:e=>e === 'api', snapshotRunMeta:()=>({}),
        smartRunSnapshot:()=>({}), rememberRecentSmartSettings:()=>{}, isSmartGroupNode:()=>!!scenario.group,
        isSmartImageNode:()=>!!scenario.source, imagesForNode:()=>node.images, stripRunInputMeta:meta=>meta,
        restoreSourceVisualState:(source, state)=>restores.push({source, state}),
        createPendingOutputFromSource:()=>{ const branch = {id:'branch', images:[]}; ctx.canvasState.nodes.push(branch); return branch; },
        smartImageUsesWorkflowInput:()=>false, pushUndo:()=>{}, pendingBoxSize:()=>({w:100,h:100}),
        attachRunMeta:()=>{}, coolNodeRunningState:()=>{}, syncRunButtonState:()=>{},
        acceptProjectGenerationRegistration:async()=>true, liveNode:n=>n,
        smartRecoverableImageTask:()=>{ recoverableChecks++; return false; }, addSmartGenerationHistory:entry=>history.push(entry),
        clearPromptInput:options=>clears.push(options), smartLoopContext:null,
    });
    ctx.sleep = async()=>{};
    if(scenario.pending){
        ctx.smartPendingHistoryId = id=>`pending-${id}`;
        ctx.smartHistoryLogTimestamp = ()=>0;
        ctx.sortSmartHistoryLogs = logs=>logs;
        ctx.uid = ()=>'converted-failure';
        evaluate(ctx, "canvas.history.push({id:'pending-task-1', status:'pending'})");
        const media = readFileSync('static/js/canvas-media-history.js', 'utf8');
        const start = media.indexOf('function failSmartPendingHistoryLog(');
        const end = media.indexOf('\n}', start) + 2;
        assert.ok(start >= 0 && end > start);
        evaluate(ctx, media.slice(start, end));
    }
    ctx.__taskIds = scenario.mixed ? ['task-1', 'task-2'] : ['task-1'];
    evaluate(ctx, "settings = {engine:'api', apiKind:'image', count:1}; runApiGeneration = async () => ({taskIds:__taskIds, count:1}); runApiVideoGeneration = runApiGeneration;");
    const source = readFileSync('static/js/smart-canvas.js', 'utf8');
    let originalRunSettings;
    if(scenario.align){
        loadImageSizing(ctx, source);
        ctx.promptPlainText = () => 'test';
        ctx.promptInput = {innerHTML:'test'};
        ctx.promptHtmlWithMentionTokens = () => '';
        ctx.stripImageGenerationMeta = image => image;
        evaluate(ctx, source.slice(source.indexOf('function snapshotRunMeta('), source.indexOf('function stripRunInputMeta(')));
        ctx.apiProviders[0].image_model_capabilities = {m1:{aspect_ratios:['1:1', '9:21'], resolutions:['1k']}};
        originalRunSettings = {engine:'api', apiKind:'image', provider_id:'p1', model:'m1', ratio:'portrait14', resolution:'1k'};
        node.runSettings = originalRunSettings;
        ctx.smartSettingsForNode = () => ({...node.runSettings});
        ctx.pendingBoxSize = (_count, {node:pendingNode}) => {
            assert.deepEqual(fromContext(pendingNode._generationAspect), {w:544, h:1280});
            return {w:100, h:100};
        };
    }
    const start = source.indexOf('async function runGeneration(){');
    const end = source.indexOf('function updateSelectionBox(', start);
    assert.ok(start >= 0 && end > start);
    ctx.usesServerImageReferences = () => false;
    evaluate(ctx, source.slice(start, end));
    let polls = 0;
    harness.fetchResponder = url => {
        polls++;
        if(scenario.retry && polls === 1) throw new Error('connection lost');
        const second = scenario.mixed && url.endsWith('/task-2');
        const status = (scenario.retry && !scenario.retryFail) || second ? 'succeeded' : scenario.cancelled ? 'cancelled' : scenario.timeout ? 'timeout' : 'failed';
        const images = scenario.partial || (scenario.retry && !scenario.retryFail) || second ? [{url:'/partial.png', kind:'image'}] : [];
        return fakeResponse({data:{status, error:'provider failed', upstream_task_id:scenario.upstream ? 'upstream-1' : '', cancelled_by_user:!!scenario.cancelled, result:{
            history_recorded:!!scenario.server || !!scenario.retry,
            history_record:{id:second ? 'server-history-2' : 'server-history', status}, result_node_id:scenario.group ? 'branch' : 'n1',
            final_node:{id:scenario.group ? 'branch' : 'n1', images:scenario.old ? [{url:'/old.png'}] : images, pending:0, pendingTasks:[]}
        }}});
    };
    let settled = false;
    const promise = globalFunction(ctx, 'runGeneration')().finally(()=>{settled = true;});
    for(let i=0; i<20 && !settled; i++){ harness.advanceTimers(); await tick(); }
    assert.ok(settled, 'foreground run settled');
    await promise;
    if(scenario.kind === 'video' && !scenario.group){
        for(let i=0; i<4; i++){ harness.advanceTimers(); await tick(); }
    }
    if(scenario.align){
        assert.equal(node.runSettings.ratio, 'ultratall', 'real attachRunMeta persists the aligned run ratio');
        assert.equal(node.runSettings.provider_id, 'p1');
        assert.equal(node.runSettings.model, 'm1');
        assert.equal(node.runSettings.resolution, '1k');
        assert.notEqual(node.runSettings, originalRunSettings, 'run metadata replaces rather than mutates the input settings');
        assert.deepEqual(originalRunSettings, {engine:'api', apiKind:'image', provider_id:'p1', model:'m1', ratio:'portrait14', resolution:'1k'});
    }
    assert.equal(harness.fetchLog.length, scenario.retry || scenario.mixed ? 2 : 1, 'real poll reached');
    const resultNode = scenario.group ? ctx.canvasState.nodes.find(item=>item.id === 'branch') : node;
    assert.ok(resultNode, 'foreground result node survives');
    assert.equal(resultNode.failedGenerationTasks?.length || 0, scenario.upstream || scenario.cancelled || (scenario.retry && !scenario.retryFail) ? 0 : 1, 'retry UI only for ordinary failure');
    if(scenario.upstream) assert.equal(resultNode.recoveredGenerationTasks?.length, 1);
    assert.equal(fromContext(evaluate(ctx, 'canvas.history')).length, scenario.mixed ? 2 : scenario.server || scenario.pending || scenario.retry ? 1 : 0);
    assert.equal(history.length, scenario.legacy || 0, 'exactly one owner records the failure');
    assert.equal(resultNode.images.length, scenario.old || scenario.partial || (scenario.retry && !scenario.retryFail) || scenario.mixed ? 1 : 0, 'partial/success output retained');
    if(scenario.cancelled){
        assert.equal(recoverableChecks, 0, 'cancellation does not query recoverable task state');
        assert.equal(clears.length, 1, 'prompt draft cleanup runs once');
        assert.equal(clears[0].preserveDraft, true);
        assert.equal(restores.length, scenario.source ? 1 : 0, 'source visual state restored once');
        if(scenario.source) assert.equal(restores[0].state.images[0].url, '/source.png');
    }
    if(scenario.group && !scenario.cancelled){
        // 归档结果应直接取回，不能重新提交付费任务。
        harness.fetchResponder = () => fakeResponse({data:{status:'failed', result:{history_record:{outputs:[{asset_id:'a1', kind:'image'}]}}}});
        await globalFunction(ctx, 'retryFailedGeneration')('branch');
        assert.equal(resultNode.failedGenerationTasks.length, 0);
        assert.ok(resultNode.images.some(image=>image.url === '/api/project-library/proj-1/media/a1'));
        assert.equal(harness.fetchLog.length, 2);
    }
});

test('#560: Run admission is per node and releases before provider completion', async () => {
    const nodes = [{id:'a', images:[]}, {id:'b', images:[]}];
    const {ctx, harness} = loadGenerationTasksModule({nodes});
    const source = readFileSync('static/js/smart-canvas.js', 'utf8');
    evaluate(ctx, source.slice(source.indexOf('async function runGeneration(){'), source.indexOf('function updateSelectionBox(')));
    let selected = nodes[0];
    let time = 0;
    const admissions = [];
    const completions = [];
    const messages = [];
    Object.assign(ctx, {
        selectedNode:()=>selected, buildPromptRequest:()=>({prompt:'test', displayPrompt:'test', refs:[]}),
        smartNodeInFlight:()=>true, smartNodeAllowsOverlappingRun:()=>true,
        cloneSmartSettings:value=>({...value}), smartSettingsForNode:()=>({engine:'api', apiKind:'image', provider_id:'p1', count:1}),
        smartRunNeedsPrompt:()=>true, smartRunSnapshot:()=>({}), snapshotRunMeta:()=>({}),
        rememberRecentSmartSettings:()=>{}, isSmartGroupNode:()=>false, smartImageUsesWorkflowInput:()=>false,
        usesServerImageReferences:()=>false, smartLoopContext:null, pushUndo:()=>{}, pendingBoxSize:()=>({w:100, h:100}),
        attachRunMeta:()=>{}, coolNodeRunningState:()=>{}, syncRunButtonState:()=>{}, liveNode:node=>node,
        smartRecoverableImageTask:()=>false, clearPromptInput:()=>{}, addSmartGenerationHistory:()=>{},
        toast:message=>messages.push(message),
        __submit:(_prompt, _refs, _settings, node, {pendingHistoryId})=>new Promise((resolve,reject)=>admissions.push({id:node.id, pendingHistoryId, resolve, reject})),
        __poll:node=>new Promise(resolve=>completions.push({id:node.id, resolve})),
    });
    ctx.performance.now = () => time;
    evaluate(ctx, 'runApiGeneration = __submit; resumeSmartPendingNode = __poll;');
    const click = globalFunction(ctx, 'runGeneration');
    const a = click();
    await tick();
    time = 700;
    const duplicate = click();
    await tick();
    selected = nodes[1];
    const b = click();
    await tick();
    assert.deepEqual(admissions.map(entry=>entry.id), ['a', 'b']);
    assert.equal(harness.pendingHistoryLogs.length, 2);
    assert.deepEqual(messages, ['smart.runSubmitting']);
    admissions[0].resolve({taskIds:['a-first'], count:1});
    admissions[1].resolve({taskIds:['b-first'], count:1});
    await tick();
    assert.deepEqual(completions.map(entry=>entry.id), ['a', 'b']);
    time = 1299;
    await click();
    assert.equal(admissions.length, 2, 'fast acceptance must not end the 600 ms cooldown early');
    time = 1300;
    const overlap = click();
    await tick();
    assert.deepEqual(admissions.map(entry=>entry.id), ['a', 'b', 'b'], 'admitted work still polling does not own the Run lock');
    admissions[2].resolve({taskIds:['b-second'], count:1});
    await tick();
    assert.deepEqual(Array.from(nodes[1].pendingTasks, task=>task.taskId), ['b-first', 'b-second']);
    nodes.forEach(node=>{ node.images = [{url:'/done.png'}]; });
    completions.forEach(entry=>entry.resolve({succeeded:true}));
    await Promise.all([a, b, duplicate, overlap]);

    selected = nodes[0];
    const deferred = click();
    await tick();
    selected.generationSubmissions = [{idempotencyKey:'saved-intent', pendingHistoryId:admissions[3].pendingHistoryId}];
    admissions[3].reject(Object.assign(new Error('waiting for save'), {smartSavePendingResume:true}));
    await deferred;
    time = 2100;
    assert.equal(globalFunction(ctx, 'runSubmissionIsBusy')(selected), true);
    await click();
    assert.equal(admissions.length, 4, 'a saved replay still owns the unresolved admission');
    selected.generationSubmissions = [{idempotencyKey:'another-intent', pendingHistoryId:'other'}];
    const afterReplay = click();
    await tick();
    assert.equal(admissions.length, 5, 'a different replay marker does not prolong the completed admission');
    admissions[4].resolve({taskIds:['a-second'], count:1});
    await tick();
    selected.images = [{url:'/done.png'}];
    completions.at(-1).resolve({succeeded:true});
    await afterReplay;
});

test('foreground resolution cannot write a pending run after the live graph changes', async () => {
    const node = {id:'live', images:[{url:'/original.png'}]};
    const {ctx, harness} = loadGenerationTasksModule({nodes:[node]});
    const smart = readFileSync('static/js/smart-canvas.js', 'utf8');
    const start = smart.indexOf('function imageReferenceInput(');
    const end = smart.indexOf('function updateSelectionBox(', start);
    evaluate(ctx, 'let canvasUsesConnections = true');
    evaluate(ctx, smart.slice(start, end));
    const messages = [];
    Object.assign(ctx, {
        selectedNode:()=>node, smartNodeInFlight:()=>false, isSmartLayoutFrame:()=>false,
        smartSettingsForNode:()=>({engine:'api', apiKind:'image', provider_id:'p1'}), isApiLikeEngine:e=>e === 'api',
        promptInput:{innerHTML:'initial prompt'}, smartLoopContext:null, syncRunButtonState:()=>{},
        toast:message=>messages.push(message),
        buildPromptRequest:()=>assert.fail('project image must use server refs'),
        pushUndo:()=>assert.fail('stale resolution cannot write pending state')
    });
    evaluate(ctx, "settings = {engine:'api', apiKind:'image'};");
    let release;
    harness.fetchResponder = (url, options) => {
        assert.match(url, /image-reference-resolution$/);
        const prompt = JSON.parse(options.body).prompt_html;
        if(prompt !== 'initial prompt') return fakeResponse({data:{prompt, refs:[]}});
        return new Promise(resolve => { release = resolve; });
    };
    const run = globalFunction(ctx, 'runGeneration')();
    ctx.promptInput.innerHTML = 'edit while resolving';
    release(fakeResponse({data:{prompt:'initial prompt', refs:[]}}));
    await run;
    assert.deepEqual(messages, ['smart.generationInputChanged']);
    assert.deepEqual(node.images, [{url:'/original.png'}]);
    assert.equal(harness.fetchLog.length, 2);
});

for(const change of ['extra slot', 'different reference', 'different project', 'deleted project']) test(`#550: re-resolution distinguishes ${change}`, async () => {
    const {ctx, harness} = loadGenerationTasksModule();
    let input = JSON.stringify({asset:'original', nodes:[]});
    let release;
    ctx.imageRefsOnly = refs => refs;
    ctx.mediaKindForItem = ref => ref.kind;
    ctx.fetchImageReferenceResolution = async (_project, snapshot) => ({prompt:'unchanged',
        refs:[{asset_id:JSON.parse(snapshot).asset, kind:'image'}]});
    harness.fetchResponder = url => {
        assert.equal(url, '/api/project-library/proj-1/media');
        return new Promise(resolve => { release = resolve; });
    };
    const prepare = globalFunction(ctx, 'prepareGenerationRequest');
    const run = prepare(() => input, {engine:'api', apiKind:'image'}, () => true, {server:true});
    await tick();
    evaluate(ctx, 'canvas = {...canvas, revision:canvas.revision + 1}');
    if(change === 'different project') evaluate(ctx, "canvas = {...canvas, project_id:'another-project'}");
    if(change === 'deleted project') ctx.canvasProjectGone = true;
    input = JSON.stringify({asset:change === 'different reference' ? 'replacement' : 'original', nodes:['new slot']});
    release(fakeResponse({data:{items:[{asset_id:'original'}, {asset_id:'replacement'}]}}));
    if(change === 'extra slot') assert.equal((await run).refs[0].asset_id, 'original');
    else await assert.rejects(run, /smart\.generationInputChanged/);
});

for(const scenario of ['archived', 'stopped', 'timeout']) test(`#550: selected upload wait ${scenario}`, async () => {
    const {ctx, harness} = loadGenerationTasksModule();
    const waiting = new Map();
    let time = 0;
    let current = true;
    let polls = 0;
    ctx.mediaKindForItem = ref => ref.kind;
    ctx.smartCanvasPendingState = () => ({mediaAttempts:waiting});
    ctx.trf = (key, {name}) => `${key}: ${name}`;
    ctx.Date = class extends Date { static now(){ return time; } };
    ctx.importProjectMediaReference = async (_ref, receipt, deadline) => {
        assert.equal(deadline, 30000);
        polls++;
        receipt.taskId ||= 'import-1';
        assert.equal(receipt.taskId, 'import-1');
        receipt.due = time + 4000;
        if(scenario === 'archived' && polls > 1) return {asset_id:'saved'};
        return null;
    };
    harness.fetchResponder = url => {
        assert.equal(url, '/api/project-library/proj-1/media');
        return fakeResponse({data:{items:[{asset_id:'saved'}]}});
    };
    const receiptMap = new Map();
    const p = globalFunction(ctx, 'assertSavedGenerationMedia')([{url:'/raw.png', name:'fresh.png', kind:'image'}],
        {receipts:receiptMap, isCurrent:() => current});
    const result = scenario === 'archived' ? p : assert.rejects(p, scenario === 'stopped'
        ? /smart\.generationInputChanged/ : /smart\.generationMediaStillSaving: fresh\.png/);
    await tick();
    if(scenario === 'stopped') current = false;
    time = scenario === 'timeout' ? 30000 : 4000;
    assert.equal(harness.advanceTimers(), 1, 'pending receipt is polled again only after the wait');
    if(scenario === 'archived'){
        assert.deepEqual(Array.from(await result), ['saved']);
        assert.deepEqual([...receiptMap.values()], ['saved']);
        assert.equal([...waiting.values()][0].due, 0, 'the registration flush can consume the completed receipt immediately');
        assert.equal(harness.fetchLog.length, 1);
        assert.equal(polls, 2);
    } else {
        await result;
        assert.equal(harness.fetchLog.length, 0);
        assert.equal(polls, 1);
    }
    assert.equal([...waiting.values()][0].generationWaiters, 0);
});

// #441：真实调用链必须保留逐任务归属，完成顺序不能决定谁消费占位。
for(const taskPending of [true, false, 'legacy', 'conflicting']) for(const successFirst of [false, true])
    test(`mixed unrecorded failure real ledger taskPending=${taskPending} successFirst=${successFirst}`, async () => {
    const node = {id:'mixed-ledger', images:[]};
    const {ctx, harness} = loadGenerationTasksModule({nodes:[node]});
    loadModules(ctx, ['canvas-media-history.js']);
    evaluate(ctx, "apiProviders = [{id:'p1', image_models:['m1']}]");
    Object.assign(ctx, {
        selectedNode:()=>node, buildPromptRequest:()=>({prompt:'test', displayPrompt:'test', refs:[]}),
        smartNodeInFlight:()=>false, cloneSmartSettings:s=>({...s}),
        smartSettingsForNode:()=>({engine:'api', apiKind:'image', provider_id:'p1', count:1}),
        smartRunNeedsPrompt:()=>true, isApiLikeEngine:e=>e === 'api', snapshotRunMeta:()=>({}),
        smartRunSnapshot:()=>({nodeId:node.id, prompt:'test'}), rememberRecentSmartSettings:()=>{},
        isSmartGroupNode:()=>false, smartImageUsesWorkflowInput:()=>false, pushUndo:()=>{},
        pendingBoxSize:()=>({w:100,h:100}), attachRunMeta:()=>{}, coolNodeRunningState:()=>{},
        syncRunButtonState:()=>{}, acceptProjectGenerationRegistration:async()=>true, liveNode:n=>n,
        smartRecoverableImageTask:()=>false, clearPromptInput:()=>{}, smartLoopContext:null,
        smartRunPlatformLabel:()=>'', smartRunTaskLabel:()=>'', smartRunRequestMeta:()=>({}),
        playGenerationCompleteSound:()=>{}, recoverStuckLoopOutputsFromHistory:()=>false,
        cleanHistoryImages:images=>images,
    });
    const foreign = [
        {id:'foreign-task', status:'pending', nodeId:node.id, task_id:'other-task', request:{task_id:'other-task'}, run_id:'other-run', outputs:[]},
        {id:'foreign-run', status:'pending', nodeId:node.id, run_id:'other-run', outputs:[]},
    ];
    ctx.__foreign = foreign;
    evaluate(ctx, 'canvas.history.push(...__foreign)');
    ctx.__ids = successFirst ? ['task-2', 'task-1'] : ['task-1', 'task-2'];
    evaluate(ctx, "settings = {engine:'api', apiKind:'image', count:1}; runApiGeneration = async () => ({taskIds:__ids, count:1});");
    const source = readFileSync('static/js/smart-canvas.js', 'utf8');
    const start = source.indexOf('async function runGeneration(){');
    const end = source.indexOf('function updateSelectionBox(', start);
    assert.ok(start >= 0 && end > start);
    ctx.usesServerImageReferences = () => false;
    evaluate(ctx, source.slice(start, end));
    let seeded = false, sameRunPending, conflictingPending;
    harness.fetchResponder = url => {
        if(!seeded){
            seeded = true;
            const runId = node.pendingTasks[0].run_id;
            sameRunPending = {id:'same-run-sibling', status:'pending', nodeId:node.id, run_id:runId,
                task_id:'still-pending', request:{task_id:'still-pending'}, outputs:[]};
            ctx.__sameRunPending = sameRunPending;
            evaluate(ctx, 'canvas.history.push(__sameRunPending)');
            if(taskPending === 'legacy'){
                ctx.__legacy = {id:node.pendingTasks[0].pendingHistoryId, status:'pending', nodeId:node.id, run_id:runId, outputs:[]};
                evaluate(ctx, "canvas.history = canvas.history.filter(log => !['task-1','task-2'].includes(smartHistoryTaskId(log))); canvas.history.push(__legacy)");
            } else if(taskPending === 'conflicting'){
                const entry = evaluate(ctx, "canvas.history.find(log => smartHistoryTaskId(log) === 'task-1')");
                entry.task_id = 'different-task';
                delete entry.request;
                conflictingPending = fromContext(entry);
            } else if(!taskPending){
                evaluate(ctx, "canvas.history = canvas.history.filter(log => smartHistoryTaskId(log) !== 'task-1')");
            }
        }
        return url.endsWith('/task-1')
            ? fakeResponse({data:{status:'failed', error:'provider failed', result:{history_recorded:false}}})
            : fakeResponse({data:{status:'succeeded', result:{history_recorded:false, images:[{url:'/ok.png', kind:'image'}]}}});
    };
    let settled = false;
    const promise = globalFunction(ctx, 'runGeneration')().finally(()=>{settled = true;});
    for(let i=0; i<20 && !settled; i++){ harness.advanceTimers(); await tick(); }
    assert.ok(settled, 'foreground run settled');
    await promise;
    assert.equal(harness.fetchLog.length, 2);
    const history = fromContext(evaluate(ctx, 'canvas.history'));
    assert.equal(history.length, conflictingPending ? 6 : 5, JSON.stringify(history));
    const expectedPending = [...foreign, sameRunPending, ...(conflictingPending ? [conflictingPending] : [])];
    assert.deepEqual(history.filter(entry=>entry.status === 'pending').sort((a,b)=>a.id.localeCompare(b.id)),
        expectedPending.sort((a,b)=>a.id.localeCompare(b.id)));
    const failed = history.find(entry=>entry.status === 'failed');
    const success = history.find(entry=>entry.status === 'success');
    assert.ok(failed, JSON.stringify(history));
    assert.ok(success, JSON.stringify(history));
    assert.equal(failed.error, 'provider failed');
    assert.equal(failed.task_id || failed.request?.task_id, 'task-1');
    assert.equal(success.task_id || success.request?.task_id, 'task-2');
    assert.ok(failed.run_id);
    assert.equal(success.run_id, failed.run_id);
    assert.deepEqual(failed.outputs, []);
    assert.deepEqual(success.outputs.map(output=>output.url), ['/ok.png']);
    assert.deepEqual(fromContext(node.images.map(image=>image.url)), ['/ok.png']);
    assert.equal(node.failedGenerationTasks.length, 1);
    assert.equal(node.failedGenerationTasks[0].taskId, 'task-1');
    assert.equal(history.filter(entry=>(entry.task_id || entry.request?.task_id) === 'task-1').length, 1);
    assert.equal(history.filter(entry=>(entry.task_id || entry.request?.task_id) === 'task-2').length, 1);
});

for(const foreground of [true, false]) test(`legacy recovered tasks claim only their explicit run placeholder once foreground=${foreground}`, async () => {
    const node = {id:'legacy-reload', images:[], pending:2, _pendingHistoryId:'owned-run',
        pendingTasks:[{taskId:'legacy-a', count:1}, {taskId:'legacy-b', count:1}]};
    const {ctx, harness} = loadGenerationTasksModule({nodes:[node]});
    loadModules(ctx, ['canvas-media-history.js']);
    Object.assign(ctx, {smartSettingsForNode:()=>({}), smartRunPlatformLabel:()=>'', smartRunTaskLabel:()=>'',
        smartRunRequestMeta:()=>({}), playGenerationCompleteSound:()=>{}, recoverStuckLoopOutputsFromHistory:()=>false});
    evaluate(ctx, "canvas.history = [{id:'foreign-run', nodeId:'legacy-reload', status:'pending', run_id:'foreign'}, {id:'owned-run', nodeId:'legacy-reload', status:'pending'}]");
    globalFunction(ctx, 'ensureSmartPendingHistoryLogs')(node);
    harness.fetchResponder = url=>fakeResponse({data:url.endsWith('legacy-a')
        ? {status:'succeeded', result:{images:[{url:'/legacy-a.png'}]}}
        : {status:'failed', error:'legacy failure', result:{history_recorded:false}}});
    let settled = false;
    const promise = globalFunction(ctx, 'resumeSmartPendingNode')(node, foreground ? {run:{nodeId:node.id}} : {})
        .finally(()=>{settled = true;});
    for(let i=0; i<20 && !settled; i++){ harness.advanceTimers(); await tick(); }
    assert.ok(settled);
    await promise;
    const history = fromContext(evaluate(ctx, 'canvas.history'));
    assert.equal(history.length, 3);
    assert.deepEqual(history.filter(log=>log.status === 'pending'),
        [{id:'foreign-run', nodeId:'legacy-reload', status:'pending', run_id:'foreign'}]);
    assert.equal(history.filter(log=>log.task_id === 'legacy-a').length, 1);
    assert.equal(history.filter(log=>log.task_id === 'legacy-b').length, 1);
});

test('#545: generation recovery ignores a server-owned local-edit marker', async () => {
    const marker = {taskId:'local-edit-receipt', kind:'local-edit', count:1};
    const node = {id:'edit', type:'local-edit', images:[], pending:1, pendingTasks:[marker]};
    const {ctx, harness, calls} = loadGenerationTasksModule({nodes:[node]});
    ctx.sleep = async()=>{};
    globalFunction(ctx, 'resumeSmartPendingTasks')();
    for(let i=0; i<8; i++){ harness.advanceTimers(); await tick(); }
    assert.deepEqual(harness.fetchLog, [], 'a local-edit receipt is not a generation status ID');
    assert.equal(harness.element('toast').textContent, '');
    assert.equal(node.failedGenerationTasks, undefined);
    assert.ok(!calls.includes('scheduleSave'));
});

test('#545: inbound nodes discard only the local-edit marker and its pending count', () => {
    const {ctx} = loadGenerationTasksModule();
    loadHostFunctions(ctx, readFileSync('static/js/smart-canvas.js', 'utf8'), ['normalizeLegacySmartNode']);
    const normalize = globalFunction(ctx, 'normalizeLegacySmartNode');
    const marker = {taskId:'local-edit-receipt', kind:'local-edit', count:1};
    const justEdit = normalize({id:'edit', type:'local-edit', pending:1, pendingTasks:[marker]});
    assert.deepEqual(fromContext(justEdit.pendingTasks), []);
    assert.equal(justEdit.pending, 0);

    const generation = [{taskId:'legacy-id'}, {taskId:'project_img_test', kind:'image', count:3},
        {taskId:'project_vid_test', kind:'video', count:2}];
    const mixed = normalize({id:'mixed', type:'local-edit', pending:7, pendingTasks:[marker, ...generation]});
    assert.deepEqual(fromContext(mixed.pendingTasks), generation);
    assert.deepEqual(fromContext(globalFunction(ctx, 'smartPendingTasks')(mixed)), generation);
    assert.equal(mixed.pending, 6);

    const submissions = [{idempotencyKey:'submission-a'}, {idempotencyKey:'submission-b'}];
    const withSubmissions = normalize({id:'submitting', type:'local-edit', pending:2, pendingTasks:[marker],
        generationSubmissions:submissions});
    assert.equal(withSubmissions.pending, 2);
    assert.deepEqual(fromContext(withSubmissions.generationSubmissions), submissions);
});

test('retry of one task does not finalize its still-polling sibling twice', async () => {
    const node = {id:'multi', images:[], pending:3, pendingTasks:[{taskId:'a', count:1}, {taskId:'b', count:1}, {taskId:'c', count:1}]};
    const {ctx, harness} = loadGenerationTasksModule({nodes:[node]});
    ctx.sleep = async()=>{};
    let resolveB, aPolls = 0;
    const held = new Promise(resolve=>{ resolveB = resolve; });
    harness.fetchResponder = url => {
        if(url.endsWith('/a') && ++aPolls === 1) throw new Error('connection lost');
        if(url.endsWith('/b')) return held;
        if(url.endsWith('/c')) return new Promise(()=>{});
        return fakeResponse({data:{status:'succeeded', result:{images:[{url:'/a.png'}]}}});
    };
    const promise = globalFunction(ctx, 'resumeSmartPendingNode')(node, {taskIds:['a','b']});
    for(let i=0; i<5; i++){ harness.advanceTimers(); await tick(); }
    resolveB(fakeResponse({data:{status:'succeeded', result:{images:[{url:'/b.png'}]}}}));
    for(let i=0; i<5; i++){ harness.advanceTimers(); await tick(); }
    await promise;
    assert.equal(node.pending, 1, 'unscoped sibling still pending');
    assert.deepEqual(fromContext(node.pendingTasks.map(task=>task.taskId)), ['c']);
});

test('background recovery retries network errors and resolves ordinary failures', async () => {
    for(const retry of [false, true]){
        const node = {id:'bg', images:[], pending:1, pendingTasks:[{taskId:'task-1', count:1}]};
        const {ctx, harness} = loadGenerationTasksModule({nodes:[node]});
        ctx.sleep = async()=>{};
        let polls = 0;
        harness.fetchResponder = () => {
            polls++;
            if(retry && polls === 1) throw new Error('connection lost');
            return fakeResponse({data:{status:retry ? 'succeeded' : 'failed', error:'provider failed',
                result:{history_recorded:true, history_record:{id:'server', status:retry ? 'succeeded' : 'failed'},
                    result_node_id:'bg', final_node:{id:'bg', images:retry ? [{url:'/ok.png'}] : [], pending:0, pendingTasks:[]}}}});
        };
        let settled = false;
        const promise = globalFunction(ctx, 'resumeSmartPendingNode')(node).finally(()=>{settled = true;});
        for(let i=0; i<20 && !settled; i++){ harness.advanceTimers(); await tick(); }
        assert.ok(settled);
        const outcome = await promise;
        assert.equal(polls, retry ? 2 : 1);
        assert.equal(!!outcome.succeeded, retry);
        assert.equal(!!outcome.failure, !retry);
        assert.equal(node.failedGenerationTasks?.length || 0, retry ? 0 : 1);
    }
});

// Real history ledger: the poller either absorbs the server record, converts a
// pending entry, or writes one legacy record. Recoverable failures obey the same rule.
for(const server of [false, true]) for(const upstream of [false, true]) for(const pending of [false, true])
    test(`real history server=${server} upstream=${upstream} pending=${pending}`, async () => {
    const node = {id:'ledger', images:[], pending:1, pendingTasks:[{taskId:'task-1', count:1}]};
    const {ctx, harness} = loadGenerationTasksModule({nodes:[node]});
    loadModules(ctx, ['canvas-media-history.js', 'canvas-generation-cascade.js']);
    Object.assign(ctx, {
        hydrateProjectMediaReferences:value=>value, cloneSmartSettings:s=>({...s}),
        smartRunPlatformLabel:()=>'', smartRunTaskLabel:()=>'', smartRunRequestMeta:()=>({}),
    });
    if(pending) evaluate(ctx, "canvas.history.push({id:smartPendingHistoryId('task-1'), status:'pending', createdAt:1})");
    harness.fetchResponder = () => fakeResponse({data:{status:'failed', error:'provider failed',
        upstream_task_id:upstream ? 'upstream-1' : '', result:server ? {
            history_recorded:true, history_record:{id:'server', status:'failed', task_id:'task-1'},
            result_node_id:'ledger', final_node:{id:'ledger', images:[], pending:0, pendingTasks:[]}
        } : {}}});
    let settled = false;
    const promise = globalFunction(ctx, 'resumeSmartPendingNode')(node, {run:{nodeId:'ledger'}, taskIds:['task-1']})
        .finally(()=>{settled = true;});
    for(let i=0; i<20 && !settled; i++){ harness.advanceTimers(); await tick(); }
    assert.ok(settled);
    const outcome = await promise;
    assert.equal(outcome.failure?.smartGenerationLogged, true);
    assert.equal(!!outcome.recoverable, upstream);
    const history = fromContext(evaluate(ctx, 'canvas.history'));
    assert.equal(history.length, 1);
    assert.equal(history[0].status, 'failed');
    if(server) assert.equal(history[0].id, 'server');
});

test('direct cascade poll propagates server history ownership', async () => {
    const node = {id:'direct', images:[]};
    const {ctx, harness} = loadGenerationTasksModule({nodes:[node]});
    loadModules(ctx, ['canvas-generation-cascade.js']);
    Object.assign(ctx, {isApiLikeEngine:e=>e === 'api', mergeSmartPendingTaskLists:(a,b)=>[...a,...b]});
    evaluate(ctx, "runApiGeneration = async () => ({taskIds:['project_img_1'], count:1, projectRevision:1})");
    const source = readFileSync('static/js/smart-canvas.js', 'utf8');
    const start = source.indexOf('async function pollGenerationTaskResultForNode(');
    const end = source.indexOf('\nfunction pendingBoxSize(', start);
    assert.ok(start >= 0 && end > start);
    evaluate(ctx, source.slice(start, end));
    harness.fetchResponder = () => fakeResponse({data:{status:'failed', error:'provider failed', result:{
        history_recorded:true, history_record:{id:'server', status:'failed'}, result_node_id:'direct',
        final_node:{id:'direct', images:[], pending:0, pendingTasks:[]}
    }}});
    let settled = false;
    const promise = globalFunction(ctx, 'generateUrlsForCurrentSettings')(node, 'test', [], {engine:'api', apiKind:'image'})
        .then(value=>({value}), error=>({error})).finally(()=>{settled = true;});
    for(let i=0; i<20 && !settled; i++){ harness.advanceTimers(); await tick(); }
    assert.ok(settled);
    const {error} = await promise;
    assert.equal(error?.message, 'provider failed');
    assert.equal(error.smartGenerationLogged, true);
    assert.equal(fromContext(evaluate(ctx, 'canvas.history')).length, 1);
});

function loadCascadeResurrectionFixture(engine='api', kind='image'){
    const node = {id:'cascade-result', type:'smart-image', images:[], promptDraftText:'target prompt', run_id:'target-run'};
    const sourceNode = {id:'cascade-source', type:'smart-image', images:[]};
    const runSettings = {engine, apiKind:kind, count:1};
    const loaded = loadGenerationTasksModule({nodes:[sourceNode, node]});
    const {ctx, harness} = loaded;
    harness.element('composer');
    harness.element('runBtn');
    loadModules(ctx, ['canvas-placement.js', 'canvas-generation-cascade.js']);
    const host = readFileSync('static/js/smart-canvas.js', 'utf8');
    loadHostFunctions(ctx, host, ['liveSmartNode', 'clearSmartNodeBusyState', 'markSmartNodeComplete']);
    const start = host.indexOf('async function pollGenerationTaskResultForNode(');
    const end = host.indexOf('\nfunction pendingBoxSize(', start);
    assert.ok(start >= 0 && end > start);
    evaluate(ctx, host.slice(start, end));
    loadHostFunctions(ctx, readFileSync('static/js/canvas-media-history.js', 'utf8'),
        ['isHistoryGroupNode', 'historyGroupForNode', 'positionHistoryGroupForNode', 'ensureHistoryGroupForNode', 'replaceOutputsToNodeWithHistory']);
    const legacyLogs = [];
    Object.assign(ctx, {
        isApiLikeEngine:e=>e === 'api', smartSettingsForNode:()=>runSettings,
        smartRunNeedsPrompt:()=>true, smartRunSnapshot:()=>({nodeId:sourceNode.id, run_id:'cascade-run'}),
        rememberRecentSmartSettings:()=>{}, mergeSmartPendingTaskLists:(a,b)=>[...a,...b],
        runningHubSelectedModel:()=> 'rh-model', runningHubModelApiSettings:s=>s, modelscopeImageModels:()=>['ms-model'],
        mediaKindForUrls:(_urls, fallback)=>fallback, nodeRect:n=>({x:n.x || 0, y:n.y || 0, width:100, height:100}),
        layoutFrameContainingNode:()=>null, smartNewNodeOwnership:n=>n,
        attachRunMeta:()=>{}, clearSourceBusyStateIfDownstreamDone:()=>{},
        addSmartGenerationHistory:entry=>legacyLogs.push(entry),
    });
    evaluate(ctx, "runApiGeneration = async () => ({taskIds:['project_img_491'], count:1, projectRevision:8}); runApiVideoGeneration = runApiGeneration;");
    const run = (loopContext={nodeId:'loop-491'}) => globalFunction(ctx, 'runCascadeStepIntoNode')(
        sourceNode, node, [], loopContext, async()=>({prompt:'test', displayPrompt:'test', refs:[]}));
    const settle = async promise => {
        let settled = false;
        const outcome = promise.then(value=>({value}), error=>({error})).finally(()=>{settled = true;});
        for(let i=0; i<20 && !settled; i++){ loaded.harness.advanceTimers(); await tick(); }
        assert.ok(settled, 'real foreground poll settles');
        return outcome;
    };
    return {...loaded, node, sourceNode, runSettings, run, settle, legacyLogs};
}

test('#614 successful cascade leaves image completion visible before the loop summary', async () => {
    const {ctx, harness, node, sourceNode, settle} = loadCascadeResurrectionFixture();
    const {messages, toastEl} = observeImageCompletion(ctx, harness);
    Object.assign(ctx, {
        canRunSmartCascade:()=>true, savePromptDraftForCurrent:()=>{}, resolveSmartCascadeLoop:()=>null,
        smartCascadeAnyRunning:()=>false, scheduleConnectionLayerRefresh:()=>{},
        smartCascadeGraphForTail:()=>({root:sourceNode, path:[sourceNode, node],
            edges:[{key:`${sourceNode.id}->${node.id}`}], children:new Map([[sourceNode.id, [node]]])}),
        upstreamLoopPromptNodesFor:()=>[], relayLoopPromptNodesForTarget:()=>[], relayLoopPromptNodesForEdge:()=>[],
        defaultReferenceImagesFor:()=>[], cascadeRefsFromOutputs:()=>[],
        smartCascadeRuns:new Map(), promptInput:harness.element('promptInput'),
        updateComposer:()=>{}, syncRunButtonState:()=>{}, pushUndo:()=>{},
    });
    const output = {url:'/produced.png', kind:'image'};
    harness.fetchResponder = () => fakeResponse({data:{status:'succeeded', result:{image_items:[output],
        result_node_id:node.id, history_recorded:true, history_record:{id:'new', status:'succeeded'},
        final_node:{id:node.id, images:[output]},
    }}});
    const run = globalFunction(ctx, 'runSmartCascade')(node, async()=>({prompt:'test', displayPrompt:'test', refs:[]}));
    assert.equal((await settle(run)).error, undefined);
    assert.deepEqual(fromContext(node.images), [output]);
    assert.equal(toastEl.textContent, '已生成 1 张');
    assert.equal(toastEl.classList.contains('show'), true);
    assert.equal(messages.length, 1);
    harness.advanceTimers();
    assert.equal(toastEl.textContent, 'smart.loopRunDone');
});

for(const engine of ['api', 'modelscope', 'runninghub', 'video']) for(const mode of ['canonical B', 'canonical empty', 'node replaced']) for(const append of [false, true])
    test(`#491 cascade ${engine}: ${mode} is authoritative over stale A+B (append=${append})`, async () => {
    const kind = engine === 'video' ? 'video' : 'image';
    const fixture = loadCascadeResurrectionFixture(engine === 'video' ? 'api' : engine, kind);
    const {ctx, harness, node, run, settle, legacyLogs} = fixture;
    const item = letter => ({url:`/${letter}.${kind === 'video' ? 'mp4' : 'png'}`, kind, output_id:letter, asset_id:`asset-${letter}`});
    const canonical = mode === 'canonical empty' ? [] : [item('B')];
    let current = node;
    harness.fetchResponder = () => {
        if(mode === 'node replaced'){
            current = {...node, images:[], promptDraftText:'new target prompt', run_id:'replacement-run'};
            ctx.canvasState.nodes = [fixture.sourceNode, current];
        }
        return fakeResponse({data:{status:'succeeded', result:{
            history_recorded:true, history_record:{id:'server-491', status:'succeeded', task_id:'project_img_491', run_id:'server-run'},
            result_node_id:node.id, final_node:{id:node.id, images:canonical, pending:0, pendingTasks:[], title:'canonical title', outputKind:kind},
            [kind === 'video' ? 'video_items' : 'image_items']:[item('A'), item('B')],
            [kind === 'video' ? 'videos' : 'images']:[item('A'), item('B')],
        }}});
    };
    const loopContext = {nodeId:'loop-491', appendLoopOutputs:append, runState:{}};
    const {value, error} = await settle(run(loopContext));
    assert.equal(error, undefined, 'authoritative empty success is not a fabricated no-output failure');
    assert.deepEqual(fromContext(current.images), canonical, 'deleted A must not return, including via loop append');
    assert.equal(current.title, 'canonical title', 'the server-applied node is not rewritten');
    assert.deepEqual(fromContext(value), canonical, 'only current canonical outputs feed the next step');
    assert.deepEqual(fromContext(loopContext.roundOutputs.get(node.id)), canonical);
    assert.equal(current.promptDraftText, mode === 'node replaced' ? 'new target prompt' : 'target prompt');
    assert.equal(current.run_id, mode === 'node replaced' ? 'replacement-run' : 'target-run');
    assert.equal(ctx.canvasState.nodes.length, 2, 'no redundant history pool is created');
    assert.equal(legacyLogs.length, 0, 'the poller owns the server history record');
    assert.deepEqual(fromContext(evaluate(ctx, 'canvas.history')).map(log=>[log.id, log.task_id, log.run_id]),
        [['server-491', 'project_img_491', 'server-run']]);
});

for(const engine of ['modelscope', 'runninghub', 'video']) for(const empty of [false, true])
    test(`#491 loop slot ${engine}: server-applied outputs are not replayed (empty=${empty})`, async () => {
    const kind = engine === 'video' ? 'video' : 'image';
    const {ctx, harness, node, sourceNode, settle, legacyLogs} = loadCascadeResurrectionFixture(engine === 'video' ? 'api' : engine, kind);
    const canonical = empty ? [] : [{url:'/B', kind, output_id:'B'}];
    harness.fetchResponder = () => fakeResponse({data:{status:'succeeded', result:{history_recorded:true,
        history_record:{id:'server-loop-491', status:'succeeded'}, result_node_id:node.id,
        final_node:{id:node.id, images:canonical, pending:0, pendingTasks:[], title:'canonical loop'},
        [kind === 'video' ? 'video_items' : 'image_items']:[{url:'/A', kind}, {url:'/B', kind}]}}});
    const {value, error} = await settle(globalFunction(ctx, 'runLoopRoundIntoSlot')(
        {id:'loop-491'}, sourceNode, node, 1, {nodeId:'loop-491'},
        async()=>({prompt:'test', displayPrompt:'test', refs:[]})));
    assert.equal(error, undefined);
    assert.deepEqual(fromContext(node.images), canonical);
    assert.deepEqual(fromContext(value), canonical);
    assert.equal(node.title, 'canonical loop');
    assert.equal(ctx.canvasState.nodes.length, 2, 'no duplicate archive of canonical output');
    assert.equal(legacyLogs.length, 0);
    assert.equal(fromContext(evaluate(ctx, 'canvas.history')).length, 1);
});

for(const kind of ['image', 'video']) test(`#491 cascade ${kind}: legacy settled fallback is preserved`, async () => {
    const {harness, node, run, settle, legacyLogs} = loadCascadeResurrectionFixture('api', kind);
    const output = {url:`/legacy.${kind === 'video' ? 'mp4' : 'png'}`, kind};
    harness.fetchResponder = () => fakeResponse({data:{status:'succeeded', result:{history_recorded:false,
        [kind === 'video' ? 'video_items' : 'image_items']:[output]}}});
    const {value, error} = await settle(run());
    assert.equal(error, undefined);
    assert.deepEqual(fromContext(value).map(item=>item.url), [output.url]);
    assert.deepEqual(fromContext(node.images).map(item=>item.url), [output.url]);
    assert.equal(legacyLogs.length, 1);
    assert.equal(legacyLogs[0].run.run_id, 'cascade-run');
});

test('#491 cascade legacy settlement does not replace a foreign node with the same id', async () => {
    const {ctx, harness, node, sourceNode, run, settle, legacyLogs} = loadCascadeResurrectionFixture();
    const foreign = {id:node.id, type:'smart-image', images:[{url:'/foreign.png'}], promptDraftText:'foreign prompt', run_id:'foreign-run'};
    harness.fetchResponder = () => {
        ctx.canvasState.nodes = [sourceNode, foreign];
        return fakeResponse({data:{status:'succeeded', result:{images:[{url:'/legacy.png'}]}}});
    };
    const {value, error} = await settle(run());
    assert.equal(error, undefined);
    assert.deepEqual(fromContext(foreign.images), [{url:'/foreign.png'}]);
    assert.equal(foreign.promptDraftText, 'foreign prompt');
    assert.equal(foreign.run_id, 'foreign-run');
    assert.deepEqual(fromContext(value), [], 'a detached run has no current outputs to forward');
    assert.equal(legacyLogs.length, 1, 'the completed legacy task still gets its own record');
});

for(const engine of ['modelscope', 'runninghub', 'video'])
    test(`#491 loop slot ${engine}: legacy completion cannot replace a foreign node`, async () => {
    const kind = engine === 'video' ? 'video' : 'image';
    const {ctx, harness, node, sourceNode, settle, legacyLogs} = loadCascadeResurrectionFixture(engine === 'video' ? 'api' : engine, kind);
    const foreign = {id:node.id, type:'smart-image', images:[{url:'/foreign', output_id:'foreign'}], title:'foreign title'};
    harness.fetchResponder = () => {
        ctx.canvasState.nodes = [sourceNode, foreign];
        return fakeResponse({data:{status:'succeeded', result:{[kind === 'video' ? 'video_items' : 'image_items']:[{url:'/legacy', kind}]}}});
    };
    const {value, error} = await settle(globalFunction(ctx, 'runLoopRoundIntoSlot')(
        {id:'loop-491'}, sourceNode, node, 1, {nodeId:'loop-491'},
        async()=>({prompt:'test', displayPrompt:'test', refs:[]})));
    assert.equal(error, undefined);
    assert.deepEqual(fromContext(foreign.images), [{url:'/foreign', output_id:'foreign'}]);
    assert.equal(foreign.title, 'foreign title');
    assert.deepEqual(fromContext(value), []);
    assert.equal(legacyLogs.length, 1);
});

test('#491 cascade uses the current store when the poller rejects an older final_node revision', async () => {
    const {ctx, harness, node, settle, runSettings} = loadCascadeResurrectionFixture();
    const canonical = [{url:'/B.png', kind:'image', output_id:'B'}];
    node.images = canonical;
    evaluate(ctx, "smartGenerationNodeRevisions.set('cascade-result', 12)");
    harness.fetchResponder = () => fakeResponse({data:{status:'succeeded', result:{history_recorded:true, project_revision:11,
        history_record:{id:'older-server-491', status:'succeeded'}, result_node_id:node.id,
        final_node:{id:node.id, images:[{url:'/A.png'}, ...canonical]}, image_items:[{url:'/A.png'}, ...canonical]}}});
    const {value, error} = await settle(globalFunction(ctx, 'generateUrlsForCurrentSettings')(node, 'test', [], runSettings));
    assert.equal(error, undefined);
    assert.equal(value.serverApplied, true, 'ownership does not depend on URL count');
    assert.deepEqual(fromContext(value.urls), canonical);
    assert.deepEqual(fromContext(node.images), canonical);
});

for(const server of [false, true]) test(`#491 cascade retains genuine errors (server=${server})`, async () => {
    const {harness, node, settle, run, legacyLogs} = loadCascadeResurrectionFixture();
    harness.fetchResponder = () => fakeResponse({data:server ? {status:'failed', error:'provider rejected this request', result:{
        history_recorded:true, history_record:{id:'failed-server-491', status:'failed'},
        result_node_id:node.id, final_node:{id:node.id, images:[{url:'/old.png'}], pending:0, pendingTasks:[]}
    }} : {status:'succeeded', result:{images:[]}}});
    const {error} = await settle(run());
    assert.equal(error?.message, server ? 'provider rejected this request' : 'smart.errNoOutImages');
    assert.equal(legacyLogs.length, server ? 0 : 1, 'no duplicate server failure history');
    if(server) assert.equal(error.smartGenerationLogged, true);
});

for(const statuses of [['succeeded'], ['succeeded', 'succeeded'], ['failed', 'succeeded'], ['failed', 'failed']])
    test(`legacy API loop records only owned tasks: ${statuses.join(',')}`, async () => {
    const node = {id:'loop-history-slot', images:[]};
    const {ctx, harness} = loadGenerationTasksModule({nodes:[node], canvasPayload:{id:'legacy-loop', nodes:[node], history:[]}});
    loadModules(ctx, ['canvas-media-history.js', 'canvas-generation-cascade.js']);
    const runSettings = {engine:'api', apiKind:'image', provider_id:'p1', model:'m1', count:statuses.length};
    Object.assign(ctx, {
        cloneSmartSettings:s=>({...s}), liveSmartNode:n=>n,
        smartSettingsForNode:()=>runSettings, isApiLikeEngine:e=>e === 'api', outputImagesForNode:()=>[],
        buildPromptRequestForNode:()=>({prompt:'loop prompt', displayPrompt:'loop prompt', refs:[]}),
        smartRunNeedsPrompt:()=>true, smartRunSnapshot:()=>({nodeId:node.id, prompt:'loop prompt', settings:runSettings}),
        acceptProjectGenerationRegistration:async()=>true, smartRecoverableImageTask:()=>false,
        attachRunMeta:()=>{}, markSmartNodeComplete:()=>{}, clearSourceBusyStateIfDownstreamDone:()=>{},
        smartRunPlatformLabel:()=>'', smartRunTaskLabel:()=>'', smartRunRequestMeta:()=>({}),
        playGenerationCompleteSound:()=>{}, cleanHistoryImages:images=>images,
    });
    ctx.__loopSettings = runSettings;
    evaluate(ctx, "settings = __loopSettings; apiProviders = [{id:'p1', image_models:['m1']}] ");
    let submitted = 0, foreign;
    harness.fetchResponder = (url, options) => {
        if(options?.method === 'POST') return fakeResponse({data:{task_id:`loop-task-${submitted++}`}});
        if(!foreign){
            const runId = evaluate(ctx, "canvas.history.find(log => log.status === 'pending')?.run_id");
            foreign = [
                {id:'foreign-loop-pending', task_id:'foreign-loop-task', request:{task_id:'foreign-loop-task'}, status:'pending', nodeId:node.id, run_id:'foreign-run', outputs:[]},
                {id:'sibling-loop-pending', task_id:'sibling-loop-task', request:{task_id:'sibling-loop-task'}, status:'pending', nodeId:node.id, run_id:runId, outputs:[]},
            ];
            ctx.__loopForeign = foreign;
            evaluate(ctx, 'canvas.history.push(...__loopForeign)');
        }
        const index = Number(url.match(/loop-task-(\d+)$/)[1]);
        return fakeResponse({data:{status:statuses[index], error:statuses[index] === 'failed' ? `loop failure ${index}` : '',
            result:{history_recorded:false, images:statuses[index] === 'succeeded' ? [{url:`/loop-${index}.png`, kind:'image'}] : []}}});
    };
    let settled = false;
    const promise = globalFunction(ctx, 'runLoopRoundIntoSlot')({id:'loop'}, {id:'root'}, node, 1, {})
        .then(value=>({value}), error=>({error})).finally(()=>{settled = true;});
    for(let i=0; i<20 && !settled; i++){ harness.advanceTimers(); await tick(); }
    assert.ok(settled);
    const result = await promise;
    assert.equal(result.error?.message, statuses.every(status=>status === 'failed') ? 'loop failure 0' : undefined);
    const history = fromContext(evaluate(ctx, 'canvas.history'));
    assert.deepEqual(history.filter(log=>log.status === 'pending').sort((a,b)=>a.id.localeCompare(b.id)),
        structuredClone(foreign).sort((a,b)=>a.id.localeCompare(b.id)));
    const terminal = history.filter(log=>log.status !== 'pending');
    assert.equal(terminal.length, statuses.length, 'one terminal per actual task; no aggregate success');
    assert.equal(new Set(terminal.map(log=>log.run_id)).size, 1, 'one loop invocation shares a run');
    assert.ok(terminal.every(log=>log.run_id));
    for(const [index, status] of statuses.entries()){
        const log = terminal.find(item=>item.task_id === `loop-task-${index}`);
        assert.ok(log, `missing exact task ${index}`);
        assert.equal(log.status, status === 'failed' ? 'failed' : 'success');
        assert.deepEqual(log.outputs.map(item=>item.url), status === 'failed' ? [] : [`/loop-${index}.png`]);
        if(status === 'failed') assert.equal(log.error, `loop failure ${index}`);
    }
    assert.equal(submitted, statuses.length);
    assert.equal(node.images.length, statuses.filter(status=>status === 'succeeded').length);
});

test('#574 project loop reads only the original successful receipt from the current slot', async () => {
    const loop={id:'loop'}, root={id:'root'}, slot={id:'slot',images:[]};
    const {ctx} = loadGenerationTasksModule({nodes:[loop,root,slot], canvasPayload:{id:'proj-1', project_id:'proj-1', format:'firefly-canvas-v1', history:[]}});
    loadModules(ctx, ['canvas-generation-cascade.js']);
    Object.assign(ctx, {
        cloneSmartSettings:s=>({...s}), liveSmartNode:n=>n,
        smartRunNeedsPrompt:()=>true, smartRunSnapshot:()=>({}),
        cleanHistoryImages:images=>images, scheduleConnectionLayerRefresh:()=>{},
        clearSourceBusyStateIfDownstreamDone:()=>{}, attachRunMeta:()=>{}, markSmartNodeComplete:()=>{},
        smartRecoverableImageTask:()=>false,
        acceptProjectGenerationRegistration:async()=>true,
        __registered:{id:'slot',images:[],pendingTasks:[{taskId:'project_img_own'}]},
        __completed:{id:'slot',images:[{url:'/own.png',asset_id:'own'},{url:'/other.png',asset_id:'other'}]},
    });
    evaluate(ctx, `runApiGeneration = async () => {
        canvasState.nodes.splice(2,1,__registered);
        return {taskIds:['project_img_own'], projectRevision:5};
    }; resumeSmartPendingNode = async () => {
        canvasState.nodes.splice(2,1,__completed);
        return {succeeded:true, completed:[{taskId:'project_img_own', result:{result_node_id:'slot', history_record:{task_id:'project_img_own',status:'succeeded', outputs:[{asset_id:'own'}]}}}]};
    };`);
    const value = await globalFunction(ctx, 'runLoopRoundIntoSlot')(loop, root, slot, 1, {}, null,
        {request:{prompt:'loop',displayPrompt:'loop',refs:[]}, runSettings:{engine:'api',apiKind:'image'}});
    assert.deepEqual(fromContext(value), [{url:'/own.png',asset_id:'own'}]);
    assert.deepEqual(ctx.__completed.images.map(image=>image.asset_id), ['own','other']);
});

// The loop caller must propagate the original marked failure rather than fabricate
// a new no-output error; cancellation remains a neutral empty round.
for(const mode of ['failure', 'recoverable', 'cancelled', 'cancelled-partial']) test(`loop slot preserves ${mode}`, async () => {
    const cancelled = mode.startsWith('cancelled');
    const partial = mode === 'cancelled-partial';
    const node = {id:'slot', images:[]}, loop = {id:'loop'}, root = {id:'root'};
    const {ctx, harness} = loadGenerationTasksModule({nodes:[node,loop,root]});
    loadModules(ctx, ['canvas-generation-cascade.js']);
    const legacy = [];
    Object.assign(ctx, {
        cloneSmartSettings:s=>({...s}), liveSmartNode:n=>n,
        smartSettingsForNode:()=>({engine:'api', apiKind:'image', count:1}),
        isApiLikeEngine:e=>e === 'api', outputImagesForNode:()=>[],
        buildPromptRequestForNode:()=>({prompt:'test', displayPrompt:'test', refs:[]}),
        smartRunNeedsPrompt:()=>true, smartRunSnapshot:()=>({}),
        acceptProjectGenerationRegistration:async()=>true,
        addSmartGenerationHistory:entry=>legacy.push(entry), smartRecoverableImageTask:()=>false,
    });
    evaluate(ctx, "settings = {engine:'api', apiKind:'image', count:1}; runApiGeneration = async () => ({taskIds:['task-1'], count:1});");
    harness.fetchResponder = () => fakeResponse({data:{status:cancelled ? 'cancelled' : 'failed',
        cancelled_by_user:cancelled, upstream_task_id:mode === 'recoverable' ? 'upstream-1' : '', error:'provider failed', result:{history_recorded:true,
            history_record:{id:'server-history', task_id:'task-1', status:cancelled ? 'cancelled' : 'failed',
                outputs:partial ? [{asset_id:'partial'}] : []},
            result_node_id:'slot', final_node:{id:'slot', images:partial ? [{url:'/partial.png',asset_id:'partial'}] : [], pending:0, pendingTasks:[]}}}});
    let settled = false;
    const promise = globalFunction(ctx, 'runLoopRoundIntoSlot')(loop, root, node, 1, {})
        .then(value=>({value}), error=>({error})).finally(()=>{settled = true;});
    for(let i=0; i<20 && !settled; i++){ harness.advanceTimers(); await tick(); }
    assert.ok(settled);
    const result = await promise;
    assert.equal(harness.fetchLog.length, 1);
    if(cancelled || mode === 'recoverable') assert.deepEqual(fromContext(result.value), partial ? [{url:'/partial.png',asset_id:'partial'}] : []);
    else {
        assert.equal(result.error?.message, 'provider failed');
        assert.equal(result.error?.smartGenerationLogged, true);
        assert.equal(node.failedGenerationTasks.length, 1);
    }
    assert.equal(legacy.length, 0);
    assert.equal(fromContext(evaluate(ctx, 'canvas.history')).length, 1);
});

// 构造一个 Response 替身（postProjectImageTaskWithReplay 只用 ok/status/json）。
function fakeResponse({ ok = true, status = 200, data = {} } = {}) {
    return { ok, status, json: async () => data, text: async () => (typeof data === 'string' ? data : JSON.stringify(data)) };
}

test('loads canvas-generation-tasks.js standalone: all lifecycle functions exist, observability handles published', () => {
    const { ctx } = loadGenerationTasksModule();
    // 顶层 function 都在（模块加载成功且无 SyntaxError 的前置证据）。
    for (const name of [
        'runPromptLLMNode', 'queueSmartGenerationRegistration', 'upsertSmartGenerationSubmission',
        'clearSmartGenerationSubmission', 'postProjectImageTaskWithReplay', 'runApiGeneration',
        'runRunningHubGeneration', 'projectVideoSizeForRun', 'runApiVideoGeneration',
        'smartPendingTasks', 'projectImageTaskUrl', 'extractUpstreamTaskId',
        'providerIdForSmartTask',
        'fetchImageTaskQuery', 'querySmartImageTaskNow',
        'pollSmartCanvasTask', 'absorbProjectGenerationResult', 'finalizeSmartPendingTask',
        'resumeSmartPendingNode', 'retryFailedGeneration', 'retryFailedGenerationInner',
        'resumeSmartGenerationSubmission', 'resumeSmartPendingTasks', 'resumeSmartPersistencePendingTasks',
        'queueSmartPendingActionResume', 'mirrorPendingActionToStorage', 'clearPendingActionFromStorage',
        'smartPendingActionReplaySucceeded', 'schedulePendingActionRetryTimer',
        'handlePendingActionReplayFailure', 'hasSmartPendingActionResume', 'resumeSmartPendingActionResumes',
        'promptNodeLLMInputText', 'videoProviderPlatform', 'rhMediaForRun', 'applyUploadedUrlsToSmartRefs',
        'manualSmartMediaLinks', 'applySmartTaskProgress', 'aspectRatioForRun', 'sleep',
    ]) globalFunction(ctx, name);
    // class 声明只落在全局词法环境（不在 window 上），用表达式探测。
    assert.equal(evaluate(ctx, 'typeof ImageTaskRecoverSignal'), 'function', 'ImageTaskRecoverSignal 类已声明');
    // 词法 let/const 绑定可读写（模块私有状态，#197/#198 的账本都在这里）。
    assert.equal(evaluate(ctx, 'smartPendingActionResumes.size'), 0, 'pending-action 队列初始为空');
    assert.equal(evaluate(ctx, 'smartPendingPersistenceKeys.size'), 0, '#189 持久化键集初始为空');
    assert.equal(evaluate(ctx, 'SMART_PENDING_ACTION_MAX_REPLAY_ATTEMPTS'), 3, '#198 重试预算');
    assert.deepEqual(fromContext(evaluate(ctx, 'SMART_PENDING_ACTION_RETRY_BACKOFF_MS')), [60000, 180000], '#198 backoff 表');
    assert.equal(evaluate(ctx, 'SMART_REFERENCE_IMAGE_MAX'), 20);
    // #197 可观测句柄：只暴露本模块自己的状态（发布到 window，测试侧直接读）。
    assert.equal(evaluate(ctx, 'window.__fcPendingActionResumes === smartPendingActionResumes'), true, '__fcPendingActionResumes 指向真实 Map');
    assert.equal(evaluate(ctx, 'Array.isArray(window.__fcPendingActionResumeLog)'), true, '__fcPendingActionResumeLog 是数组');
    // 真实底层模块就位。
    assert.equal(evaluate(ctx, 'NODE_TYPE_PROMPT'), 'smart-prompt', 'NODE_TYPE_PROMPT 来自真实 canvas-node-types.js');
    assert.equal(evaluate(ctx, 'canvas && canvas.id'), 'cv-1', 'canvas let 绑定已被 evaluate 赋值');
    assert.equal(evaluate(ctx, 'typeof canvasCore.acceptProjectGenerationRegistration'), 'function', 'canvasCore Proxy 解析接口成员');
});

test('queueSmartGenerationRegistration: per-node serialization, failure isolation, queue cleanup', async () => {
    const { ctx } = loadGenerationTasksModule();
    const queue = globalFunction(ctx, 'queueSmartGenerationRegistration');
    const order = [];
    // 同节点两个操作必须串行（后一个等前一个完成），且返回各自的结果。
    const p1 = queue('n1', async () => { order.push('a-start'); await Promise.resolve(); order.push('a-end'); return 'result-a'; });
    const p2 = queue('n1', async () => { order.push('b-start'); return 'result-b'; });
    const [ra, rb] = await Promise.all([p1, p2]);
    assert.equal(ra, 'result-a');
    assert.equal(rb, 'result-b');
    assert.deepEqual(order, ['a-start', 'a-end', 'b-start'], '同节点操作串行，b 在 a 完全结束后才开始');
    // 完成后队列 Map 清空（不泄漏悬挂 Promise）。
    assert.equal(evaluate(ctx, 'smartGenerationRegistrationQueues.size'), 0, '完成后队列 Map 已清理');

    // 前一个失败不能污染后一个（previous.catch(() => {}) 隔断了链上的 rejection）。
    const q2 = async () => { throw new Error('boom'); };
    const p3 = queue('n2', q2);
    const p4 = queue('n2', async () => 'ok-after-failure');
    await assert.rejects(p3, /boom/, '前一个操作自身的 rejection 仍透传给调用方');
    assert.equal(await p4, 'ok-after-failure', '前一个失败后，后一个照常执行');
    assert.equal(evaluate(ctx, 'smartGenerationRegistrationQueues.size'), 0);

    // 不同节点的队列互不影响。
    const p5 = queue('n3', async () => 'n3-ok');
    assert.equal(await p5, 'n3-ok');
});

test('upsert/clearSmartGenerationSubmission: idempotencyKey dedupe, pending accounting, empty removal', () => {
    const { ctx } = loadGenerationTasksModule({ nodes: [{ id: 'img-1' }] });
    const node = ctx.canvasState.nodes[0];
    const upsert = globalFunction(ctx, 'upsertSmartGenerationSubmission');
    const clear = globalFunction(ctx, 'clearSmartGenerationSubmission');
    const submissions = globalFunction(ctx, 'smartGenerationSubmissions');  // 真实 canvas-core 函数

    // 无 idempotencyKey → 拒绝登记（返回 null，节点不变）。
    assert.equal(upsert(node, { requestPayload: {} }), null, '缺 idempotencyKey 不登记');
    assert.equal(node.generationSubmissions, undefined);

    // 首次登记：outcome 固化为 unknown，node.pending 跟随标记数。
    const saved = upsert(node, { idempotencyKey: 'k1', requestPayload: { prompt: 'p1' }, count: 2, prompt: 'p1', createdAt: 1 });
    assert.equal(saved.outcome, 'unknown', '新登记固化为 unknown');
    assert.equal(node.generationSubmissions.length, 1);
    assert.equal(node.pending, 1, 'pending = max(旧值, 标记数)');

    // 同 key 再登记 → 去重替换（不出现两条同 key 记录），pending 不涨。
    upsert(node, { idempotencyKey: 'k1', requestPayload: { prompt: 'p1-again' }, count: 2, prompt: 'p1-again', createdAt: 2 });
    assert.equal(node.generationSubmissions.length, 1, '同 idempotencyKey 去重（#189：服务端按 key 去重的前提）');
    assert.equal(node.generationSubmissions[0].requestPayload.prompt, 'p1-again', '去重是替换而不是追加');
    assert.equal(node.pending, 1);

    // 不同 key → 追加，pending 涨。
    upsert(node, { idempotencyKey: 'k2', requestPayload: { prompt: 'p2' }, count: 1, prompt: 'p2', createdAt: 3 });
    assert.equal(node.generationSubmissions.length, 2);
    assert.equal(node.pending, 2);

    // 真实 canvas-core 的 smartGenerationSubmissions 过滤无 key 项。
    node.generationSubmissions.push({ requestPayload: {} });
    assert.equal(submissions(node).length, 2, 'smartGenerationSubmissions 只认带 idempotencyKey 的标记');

    // clear：删一条留一条；删完删属性本身（不留空数组）。
    clear(node, 'k1');
    assert.deepEqual(fromContext(submissions(node).map(s => s.idempotencyKey)), ['k2']);
    clear(node, 'k2');
    assert.equal(node.generationSubmissions, undefined, '清空后删除 generationSubmissions 属性');
    clear(node, 'missing');  // 未知 key：no-op，不抛错
    assert.equal(node.generationSubmissions, undefined);
});

test('postProjectImageTaskWithReplay: 2xx pass-through, <500 rejected no-retry, 5xx one retry, unknown carries idempotency_key', async () => {
    const { ctx, harness } = loadGenerationTasksModule();
    const post = globalFunction(ctx, 'postProjectImageTaskWithReplay');
    // 定时编排：postProjectImageTaskWithReplay 的 5xx 路径不抛错而是落回循环尾的
    // `await sleep(250)`（受控 harness 定时器），所以每次 5xx 之后要
    // tick（让下一发 fetch 的微任务落定）+ advanceTimers（放行 sleep）再来一次 tick。

    // 200 → 直接透传 body，只发一次请求。
    harness.fetchResponder = (url) => {
        assert.equal(url, '/api/project-library/proj-1/image-generation-tasks');
        return fakeResponse({ data: { task_id: 'project_img_1' } });
    };
    harness.fetchLog.length = 0;
    const data = await post('proj-1', { prompt: 'p', idempotency_key: 'key-a' });
    assert.equal(data.task_id, 'project_img_1');
    assert.equal(harness.fetchLog.length, 1);

    // 409（<500，服务端明确拒绝）→ smartSubmissionRejected，绝不重试（重试 = 重复计费风险）。
    harness.fetchResponder = () => fakeResponse({ ok: false, status: 409, data: { detail: 'already registered' } });
    harness.fetchLog.length = 0;
    await assert.rejects(
        post('proj-1', { prompt: 'p', idempotency_key: 'key-b' }),
        (e) => e.smartSubmissionRejected === true && e.message === 'already registered',
    );
    assert.equal(harness.fetchLog.length, 1, '<500 拒绝不重试');

    // 503 然后 200 → 重试一次成功。
    let n = 0;
    harness.fetchResponder = () => fakeResponse(n++ === 0 ? { ok: false, status: 503, data: {} } : { data: { task_id: 'project_img_2' } });
    harness.fetchLog.length = 0;
    const pRetry = post('proj-1', { prompt: 'p', idempotency_key: 'key-c' });
    await tick();
    harness.advanceTimers();  // 放行 sleep(250)，第二发 fetch 的微任务在 await 中落定
    assert.deepEqual(await pRetry, { task_id: 'project_img_2' });
    assert.equal(harness.fetchLog.length, 2, '5xx 重试一次');
    assert.ok(harness.timers.some(t => t.ms === 250), '重试前 sleep(250) 走受控定时器');

    // 500 然后 500 → 耗尽 → smartSubmissionUnknown，且错误携带 payload.idempotency_key
    // （#189：unknown 结果必须保留标记，后续用同一个 key 续跑，服务端去重）。
    // 两次 500 各落回一次 sleep（最后一次尝试后的 sleep 是无效等待但真实存在）。
    harness.fetchResponder = () => fakeResponse({ ok: false, status: 500, data: { detail: 'down' } });
    harness.fetchLog.length = 0;
    const pUnknown = post('proj-1', { prompt: 'p', idempotency_key: 'key-d' });
    await tick();
    harness.advanceTimers();
    await tick();
    harness.advanceTimers();
    await assert.rejects(
        pUnknown,
        (e) => e.smartSubmissionUnknown === true && e.idempotencyKey === 'key-d',
        'unknown 错误必须携带 idempotency_key',
    );
    assert.equal(harness.fetchLog.length, 2);

    // AbortError → 立即中止（catch 里 break，无 sleep）。
    harness.fetchResponder = () => { const e = new Error('aborted'); e.name = 'AbortError'; throw e; };
    harness.fetchLog.length = 0;
    const pAbort = post('proj-1', { prompt: 'p', idempotency_key: 'key-e' });
    await assert.rejects(pAbort, (e) => e.smartSubmissionUnknown === true && e.idempotencyKey === 'key-e');
    assert.equal(harness.fetchLog.length, 1, 'AbortError 不重试');

    // 500 然后 400：第一次是服务端故障，第二次是明确拒绝 →
    // 抛 rejected 而不是 unknown（用户输入问题不该进 unknown 续跑路径）。
    let m = 0;
    harness.fetchResponder = () => fakeResponse(m++ === 0 ? { ok: false, status: 500, data: {} } : { ok: false, status: 400, data: { detail: 'bad prompt' } });
    harness.fetchLog.length = 0;
    const pMixed = post('proj-1', { prompt: 'p', idempotency_key: 'key-f' });
    // 创建时立即挂 handler：400 的 rejection 会在后续 tick 期间落定，
    // 晚挂 handler 会触发 unhandledRejection。
    const mixedSettled = assert.rejects(pMixed, (e) => e.smartSubmissionRejected === true && e.message === 'bad prompt');
    await tick();
    harness.advanceTimers();
    await tick();
    await mixedSettled;
    assert.equal(harness.fetchLog.length, 2);
});

// 5xx 双发节奏：postProjectImageTaskWithReplay 的 5xx 路径各落回一次 sleep(250)
// （受控定时器），「tick 让 fetch 微任务落定 + advanceTimers 放行 sleep」共两轮。
async function drainTwoAttempts(harness) {
    await tick();
    harness.advanceTimers();
    await tick();
    harness.advanceTimers();
    await tick();
}

for(const routingMode of ['auto', 'manual']) test(`#465 project image wire keeps explicit provider/model (${routingMode})`, async () => {
    const node = {id:'img-465'};
    const {ctx, harness} = loadGenerationTasksModule({nodes:[node]});
    ctx.apiProviders = [{id:'other', primary:true, image_models:['old']}, {id:'p1', image_models:['m1']}];
    harness.fetchResponder = () => fakeResponse({data:{task_id:'fake-465', route:{provider_id:'p1', model:'m1'}}});
    const saved = {engine:'api', apiKind:'image', routingMode, provider_id:' P1 ', model:'m1'};
    const before = {...saved};
    await globalFunction(ctx, 'runApiGeneration')('test', [], saved, node);
    assert.deepEqual(saved, before);
    assert.equal(harness.fetchLog.length, 1);
    const payload = JSON.parse(harness.fetchLog[0].options.body);
    assert.deepEqual([payload.routing_mode, payload.provider_id, payload.model], [routingMode, 'p1', 'm1']);
    assert.equal(harness.alignCalls[0].model, 'm1');
});

for(const {format, routingMode, model = ''} of [
    {format:'firefly-canvas-v1', routingMode:'auto', model:'m1'},
    {format:'firefly-canvas-v1', routingMode:'manual', model:'m1'},
    {format:'classic', routingMode:'auto'},
]) test(`image send derives dimensions from the aligned ratio (${format}, ${routingMode})`, async () => {
    const node = {id:'img-465', runSettings:{engine:'api', apiKind:'image', routingMode,
        provider_id:' P1 ', model, ratio:'portrait14', resolution:'1k'}};
    const {ctx, harness} = loadGenerationTasksModule({nodes:[node]});
    evaluate(ctx, `canvas.format = ${JSON.stringify(format)}`);
    loadImageSizing(ctx, readFileSync('static/js/smart-canvas.js', 'utf8'));
    ctx.apiProviders = [
        {id:'other', primary:true, image_models:['m1'], image_model_capabilities:{m1:{aspect_ratios:['1:4']}}},
        {id:'p1', image_models:['m1'], image_model_capabilities:{m1:{aspect_ratios:['1:1','9:21'], resolutions:['1k']}}},
    ];
    harness.fetchResponder = () => fakeResponse({data:{task_id:'task-465', route:{provider_id:'p1', model:'m1'}}});
    const before = structuredClone(node.runSettings);
    await globalFunction(ctx, 'runApiGeneration')('test', [], node.runSettings, node);

    assert.deepEqual(node.runSettings, before);
    assert.equal(harness.fetchLog.length, 1);
    const [{url, options}] = harness.fetchLog;
    const body = JSON.parse(options.body);
    assert.deepEqual([body.provider_id, body.model, body.size], ['p1', 'm1', '544x1280']);
    if(format === 'classic') assert.equal(url, '/api/canvas-image-tasks');
    else {
        assert.equal(url, '/api/project-library/proj-1/image-generation-tasks');
        assert.deepEqual([body.aspect_ratio, body.width, body.height, body.routing_mode], ['9:21', '544', '1280', routingMode]);
    }
});

test('image sizing does not borrow the primary provider ratio rules for an unbound node', () => {
    const {ctx} = loadGenerationTasksModule();
    loadImageSizing(ctx, readFileSync('static/js/smart-canvas.js', 'utf8'));
    ctx.apiProviders = [{id:'p1', primary:true, image_models:['m1'], image_model_capabilities:{m1:{aspect_ratios:['1:1']}}}];
    const saved = {engine:'api', apiKind:'image', model:'m1', ratio:'portrait14'};
    assert.equal(ctx.alignRatioToModel(saved), '');
    assert.equal(saved.ratio, 'portrait14');
});

test('normal image run button requires a nonblank prompt and clears its disabled state when filled', () => {
    const node = {id:'image', runSettings:{engine:'api', apiKind:'image', provider_id:'p1', model:'m1'}};
    const {ctx, harness} = loadGenerationTasksModule({nodes:[node]});
    loadHostFunctions(ctx, readFileSync('static/js/smart-canvas.js', 'utf8'), ['smartRunNeedsPrompt', 'syncRunButtonState']);
    // 输入面板可能仍绑定其他节点，按钮必须读取当前节点设置。
    evaluate(ctx, "settings = {engine:'runninghub'};");
    const runBtn = harness.element('runBtn');
    runBtn.removeAttribute = name => { delete runBtn[name]; };
    let prompt = '';
    Object.assign(ctx, {runBtn, selectedNode:()=>node, isSmartRunnableNode:n=>n === node,
        smartSettingsForNode:n=>n.runSettings, smartNodeInFlight:()=>false, smartCascadeIsLoopRunning:()=>false,
        runningHubRunNeedsPrompt:()=>false, buildPromptRequestForNode:(subject, refs)=>{
            assert.equal(subject, node);
            assert.equal(refs, null);
            return {prompt};
        }});
    for(const value of ['', ' \t\n ']){
        prompt = value;
        ctx.syncRunButtonState();
        assert.equal(runBtn.disabled, true);
        assert.equal(runBtn.title, 'smart.toastNeedPrompt');
    }
    prompt = 'make a cat';
    ctx.syncRunButtonState();
    assert.equal(runBtn.disabled, false);
    assert.equal(runBtn.title, undefined);
});

test('#615 Run with no image provider offers settings without submitting or touching the node', async () => {
    const node = {id:'img-615', runSettings:{engine:'api', apiKind:'image'}};
    const {ctx, harness} = loadGenerationTasksModule({nodes:[node]});
    ctx.apiProviders = [];
    const source = readFileSync('static/js/smart-canvas.js', 'utf8');
    const start = source.indexOf('async function runGeneration(');
    const end = source.indexOf('\nfunction suppressRepeatedRunKey(', start);
    assert.ok(start >= 0 && end > start);
    evaluate(ctx, source.slice(start, end));
    loadHostFunctions(ctx, source, ['smartRunNeedsPrompt', 'syncRunButtonState']);
    const routes = [];
    const notices = [];
    const runBtn = harness.element('runBtn');
    Object.assign(ctx, {runBtn, selectedNode:()=>node, isSmartRunnableNode:()=>true,
        smartSettingsForNode:n=>n.runSettings, smartNodeInFlight:()=>false, smartCascadeIsLoopRunning:()=>false,
        buildPromptRequestForNode:()=>({prompt:'Ready'}), openSmartSettings:panel=>routes.push(panel)});
    ctx.window.ffToast = {info:(message, options)=>notices.push({message, options})};
    const before = structuredClone(node);
    ctx.syncRunButtonState();
    assert.equal(runBtn.disabled, false);
    assert.equal(runBtn.title, 'smart.imageProviderRequired');
    await globalFunction(ctx, 'runGeneration')();
    assert.equal(notices.length, 1);
    assert.equal(notices[0].message, 'smart.imageProviderRequired');
    assert.equal(notices[0].options.action.label, 'smart.configureImageProvider');
    assert.deepEqual(routes, []);
    notices[0].options.action.run();
    assert.deepEqual(routes, ['providers']);
    assert.deepEqual(node, before);
    assert.equal(harness.fetchLog.length, 0);
    assert.equal(harness.pendingHistoryLogs.length, 0);
});

for(const [saved, error] of [
    [{provider_id:'p1', model:'old'}, 'smart.imageModelSwitchProvider'],
    [{provider_id:'empty'}, 'smart.imageProviderNoModels'],
    [{model:'old'}, 'smart.imageProviderRequired'],
    [{provider_id:'  ', model:'m1', routingMode:'manual'}, 'smart.imageProviderRequired']
]) test(`#465 invalid selection blocks all image request entry points (${error})`, async () => {
    const node = {id:'img-465', runSettings:{engine:'api', apiKind:'image', ...saved}};
    const {ctx, harness} = loadGenerationTasksModule({nodes:[node]});
    ctx.apiProviders = [{id:'p1', image_models:['m1']}, {id:'empty', primary:true, image_models:[]}, {id:'other', image_models:['old']}];
    Object.assign(ctx, {selectedNode:()=>node, smartSettingsForNode:()=>node.runSettings, smartNodeInFlight:()=>false,
        pushUndo:()=>assert.fail('blocked generation wrote graph state')});
    const source = readFileSync('static/js/smart-canvas.js', 'utf8');
    const workflowStart = source.indexOf('async function resolveWorkflowImageRequest(');
    const workflowEnd = source.indexOf('\nfunction updateSelectionBox(', workflowStart);
    assert.ok(workflowStart >= 0 && workflowEnd > workflowStart);
    evaluate(ctx, source.slice(workflowStart, workflowEnd));
    loadHostFunctions(ctx, source, ['smartRunNeedsPrompt', 'syncRunButtonState']);
    Object.assign(ctx, {runBtn:harness.element('runBtn'), isSmartRunnableNode:()=>true,
        buildPromptRequestForNode:()=>({prompt:'Ready'}), smartCascadeIsLoopRunning:()=>false});
    const before = structuredClone(node);
    ctx.syncRunButtonState();
    assert.equal(ctx.runBtn.disabled, true);
    assert.equal(ctx.runBtn.title, error);
    await globalFunction(ctx, 'runGeneration')();
    assert.equal(harness.element('toast').textContent, error);
    await assert.rejects(globalFunction(ctx, 'resolveWorkflowImageRequest')(node, {runSettings:node.runSettings}), new RegExp(error));
    await assert.rejects(globalFunction(ctx, 'runApiGeneration')('test', [], node.runSettings, node), new RegExp(error));
    assert.deepEqual(node, before);
    assert.equal(harness.fetchLog.length, 0);
    assert.equal(harness.pendingHistoryLogs.length, 0);
});

for (const status of [404, 503, 'network-error', 200]) test(`#576 saved marker only looks up original submission on load (${status})`, async () => {
    const key = 'browser:proj-1:ph-old';
    const marker = {idempotencyKey:key, requestPayload:{prompt:'old image', n:1}, createdAt:1};
    const node = {id:'img-old', type:'smart-image', pending:1, running:true, generationSubmissions:[marker]};
    const {ctx, harness} = loadGenerationTasksModule({nodes:[node]});
    harness.fetchResponder = () => {
        if(status === 'network-error') throw new TypeError('lookup connection lost');
        return fakeResponse({ok:status === 200, status, data:{task_id:'project_img_original', idempotency_key:key}});
    };
    globalFunction(ctx, 'resumeSmartPendingTasks')();
    await tick();
    assert.equal(harness.fetchLog.filter(item => item.options?.method === 'POST').length, 0);
    const lookup = harness.fetchLog.find(item => item.url.includes('/by-idempotency?'));
    assert.ok(lookup, 'project open must verify the original key without registering a task');
    const params = new URL(lookup.url, 'http://localhost').searchParams;
    assert.equal(params.get('idempotency_key'), key);
    assert.equal(params.get('result_node_id'), node.id);
    if (status === 200) {
        assert.equal(node.pendingTasks[0].taskId, 'project_img_original');
        assert.equal(node.generationSubmissions, undefined);
    } else {
        assert.equal(node.generationSubmissions[0].idempotencyKey, key);
    }
});

test('#576 a fresh cross-tab 404 waits and reads again after the submit window', async () => {
    const key = 'peer-key';
    const node = {id:'img', generationSubmissions:[{idempotencyKey:key, createdAt:1000, requestPayload:{prompt:'old'}}]};
    const {ctx, harness} = loadGenerationTasksModule({nodes:[node]});
    ctx.nowMs = () => 2000;
    harness.fetchResponder = () => fakeResponse({ok:false, status:404});
    await globalFunction(ctx, 'lookupSavedImageSubmission')(node.id, key);
    assert.equal(globalFunction(ctx, 'savedImageSubmissionState')(node.id, key), 'waiting');
    await globalFunction(ctx, 'resolveSavedImageSubmission')(node.id, key, 'retry');
    ctx.nowMs = () => 62000;
    harness.advanceTimers();
    await tick();
    assert.equal(globalFunction(ctx, 'savedImageSubmissionState')(node.id, key), 'unverified');
    assert.equal(harness.fetchLog.length, 2);
    assert.ok(harness.fetchLog.every(entry => entry.options?.method !== 'POST'));
});

test('#576 a late lookup cannot forget a marker retired during rebase', async () => {
    const key = 'peer-rejected';
    const marker = {idempotencyKey:key, requestPayload:{prompt:'old'}};
    const node = {id:'img', generationSubmissions:[marker]};
    const {ctx, harness} = loadGenerationTasksModule({nodes:[node]});
    let respond;
    harness.fetchResponder = () => new Promise(resolve => { respond = resolve; });
    const lookup = globalFunction(ctx, 'lookupSavedImageSubmission')(node.id, key);
    globalFunction(ctx, 'rememberRemovedImageSubmissions')({nodes:[{id:node.id,generationSubmissions:[marker]}]}, [{id:node.id}]);
    delete node.generationSubmissions;
    respond(fakeResponse({ok:false, status:404}));
    await lookup;
    assert.equal(globalFunction(ctx, 'savedImageSubmissionState')(node.id, key), 'retired');
    assert.equal(harness.fetchLog.length, 1);
});

test('#576 a definitive foreground rejection retires the exact marker', async () => {
    const node = {id:'img', type:'smart-image'};
    const {ctx, harness} = loadGenerationTasksModule({nodes:[node]});
    harness.flushResult = true;
    harness.fetchResponder = () => fakeResponse({ok:false, status:409});
    await assert.rejects(globalFunction(ctx, 'runApiGeneration')('test', [], {provider_id:'p1', model:'m1'}, node),
        error => error.smartSubmissionRejected === true);
    const key = JSON.parse(harness.fetchLog[0].options.body).idempotency_key;
    assert.equal(globalFunction(ctx, 'savedImageSubmissionState')(node.id, key), 'retired');
    assert.equal(node.generationSubmissions, undefined);
    assert.equal(harness.fetchLog.length, 1);
});

test('#576 an original terminal receipt clears the saved marker’s busy state', async () => {
    const key = 'browser:proj-1:ph-old';
    const taskId = 'project_img_original';
    const node = {id:'img-old', pending:1, running:true,
        generationSubmissions:[{idempotencyKey:key, requestPayload:{prompt:'old'}}]};
    const {ctx, harness} = loadGenerationTasksModule({nodes:[node]});
    harness.fetchResponder = url => url.includes('/by-idempotency?')
        ? fakeResponse({data:{task_id:taskId, idempotency_key:key}})
        : fakeResponse({data:{status:'succeeded', result:{history_recorded:true, result_node_id:node.id,
            history_record:{id:'generation-original', task_id:taskId, idempotency_key:key, status:'succeeded'},
            final_node:{id:node.id, images:[{url:'/original.png', kind:'image'}], pending:1, running:true}}}});
    let done = false;
    const lookup = globalFunction(ctx, 'lookupSavedImageSubmission')(node.id, key).finally(() => { done = true; });
    for(let i = 0; i < 20 && !done; i++){
        await tick();
        harness.advanceTimers();
    }
    assert.ok(done, 'original task status should settle');
    await lookup;
    assert.equal(node.pending, 0);
    assert.equal(node.running, false);
    assert.equal(node.generationSubmissions, undefined);
    assert.equal(node.images[0].url, '/original.png');
    assert.ok(harness.fetchLog.every(entry => entry.options?.method !== 'POST'));
});

test('#606 waits for explicit consent, deduplicates clicks and revalidates the original marker', async () => {
    const marker = {idempotencyKey:'original', requestPayload:{prompt:'original'}};
    const node = {id:'img', pending:1, generationSubmissions:[marker]};
    const {ctx, harness} = loadGenerationTasksModule({nodes:[node]});
    harness.flushResult = true;
    harness.fetchResponder = () => fakeResponse({ok:false, status:404});
    let answer;
    const dialogs = [];
    ctx.ffDialog = {ask:options => { dialogs.push(options); return new Promise(resolve => { answer = resolve; }); }};
    const resolve = globalFunction(ctx, 'resolveSavedImageSubmission');
    await globalFunction(ctx, 'lookupSavedImageSubmission')(node.id, marker.idempotencyKey);
    const retry = resolve(node.id, marker.idempotencyKey, 'retry');
    await resolve(node.id, marker.idempotencyKey, 'abandon');
    assert.equal(dialogs.length, 1);
    assert.equal(dialogs[0].message, 'smart.retryUnknownCharge');
    assert.equal(node.generationSubmissions[0].idempotencyKey, marker.idempotencyKey);
    assert.ok(harness.fetchLog.every(entry => entry.options?.method !== 'POST'));
    answer(false);
    await retry;
    assert.equal(node.pending, 1);
    const abandon = resolve(node.id, marker.idempotencyKey, 'abandon');
    assert.equal(dialogs[1].message, 'smart.abandonUnknownCharge');
    node.generationSubmissions = [];
    answer(true);
    await abandon;
    assert.equal(node.pending, 1, 'the canvas may settle the original while the prompt is open');
    assert.ok(harness.fetchLog.every(entry => entry.options?.method !== 'POST'));
});

test('#576 abandon retires only the chosen saved marker without a POST', async () => {
    const first = {idempotencyKey:'first', requestPayload:{prompt:'first'}};
    const second = {idempotencyKey:'second', requestPayload:{prompt:'second'}};
    const node = {id:'img-old', pending:2, generationSubmissions:[first, second]};
    const {ctx, harness} = loadGenerationTasksModule({nodes:[node]});
    harness.fetchResponder = () => fakeResponse({ok:false, status:404});
    globalFunction(ctx, 'resumeSmartPendingTasks')();
    await tick();
    const resolve = globalFunction(ctx, 'resolveSavedImageSubmission');
    const review = globalFunction(ctx, 'savedImageSubmissionReview');
    ctx.ffDialog = {ask:async () => false};
    await resolve(node.id, first.idempotencyKey, 'abandon');
    assert.equal(node.pending, 2);
    assert.equal(review(node).abandoned, false);
    assert.equal(review(node).unverified.length, 2);
    ctx.ffDialog = {ask:async () => true};
    await resolve(node.id, first.idempotencyKey, 'abandon');
    assert.deepEqual(node.generationSubmissions.map(marker => marker.idempotencyKey), ['second']);
    assert.equal(node.pending, 1);
    assert.equal(review(node).abandoned, true);
    assert.equal(review(node).unverified.length, 1);
    await resolve(node.id, '', 'dismiss');
    assert.equal(review(node).abandoned, false);
    assert.equal(review(node).unverified.length, 1);
    assert.ok(harness.fetchLog.every(entry => entry.options?.method !== 'POST'));
});

test('#576 a lost resubmission response cannot cause a second POST', async () => {
    const marker = {idempotencyKey:'old', requestPayload:{prompt:'old', n:1}};
    const node = {id:'img-old', pending:1, generationSubmissions:[marker]};
    const {ctx, harness} = loadGenerationTasksModule({nodes:[node]});
    harness.flushResult = true;
    harness.fetchResponder = (_url, options) => {
        if(options?.method === 'POST') throw new Error('lost response');
        return fakeResponse({ok:false, status:503});
    };
    const resume = globalFunction(ctx, 'resumeSmartPendingTasks');
    resume();
    await tick();
    ctx.ffDialog = {ask:async () => true};
    await globalFunction(ctx, 'resolveSavedImageSubmission')(node.id, marker.idempotencyKey, 'retry');
    assert.equal(harness.element('toast').textContent, 'smart.submissionUnconfirmed');
    resume();
    await tick();
    const posts = harness.fetchLog.filter(entry => entry.options?.method === 'POST');
    assert.equal(posts.length, 1);
    const newKey = JSON.parse(posts[0].options.body).idempotency_key;
    assert.notEqual(newKey, marker.idempotencyKey);
    assert.equal(node.generationSubmissions[0].idempotencyKey, newKey);
    assert.ok(harness.fetchLog.some(entry => entry.url.includes(encodeURIComponent(newKey))));
});

test('runApiGeneration: flush failure keeps the marker, save-settle replay reuses the SAME idempotency_key (#189)', async () => {
    const node = { id: 'img-1', type: 'smart-image' };
    const nodes = [node];
    const { ctx, harness } = loadGenerationTasksModule({ nodes });
    const run = globalFunction(ctx, 'runApiGeneration');
    const settle = globalFunction(ctx, 'resumeSmartPersistencePendingTasks');

    // 预生成 flush 失败 → 不取消请求：标记持久化在节点上 + 抛 smartSavePendingResume，不发 POST。
    harness.flushResult = false;
    const pending = run('make a cat', [], { provider_id: 'p1', model: 'm1', quality: 'auto' }, node, {});
    await assert.rejects(pending, (e) => e.smartSavePendingResume === true && /canvasSavePendingResume/.test(e.message));
    assert.equal(harness.fetchLog.length, 0, 'flush 失败：不发任何请求');
    assert.equal(node.generationSubmissions.length, 1, '提交标记先于 flush 持久化（upsert 在 flush 之前）');
    const key = node.generationSubmissions[0].idempotencyKey;
    assert.match(key, /^browser:proj-1:ph-1$/, 'idempotency_key = browser:<projectId>:<pendingHistoryId>');
    assert.equal(node.generationSubmissions[0].outcome, 'unknown');
    const payload = node.generationSubmissions[0].requestPayload;
    assert.equal(payload.result_node_id, 'img-1');
    assert.equal(payload.base_revision, 7);
    assert.equal(payload.media_type, 'image');
    assert.equal(payload.n, 1);
    assert.equal(payload.aspect_ratio, '1:1');
    assert.equal(payload.output_format, '', '未声明 output_format 的模型发空串（适配器缺省）');
    assert.equal(node.pending, 1);
    assert.equal(evaluate(ctx, `smartPendingPersistenceKeys.has(${JSON.stringify(key)})`), true, '#189 键集记录待重放 key');

    // 模拟 save settle（autosave 完成 → markAutosaveSaved → resumeSmartPersistencePendingTasks）：
    // 用同一个 idempotency_key 重新提交（服务端按 key 去重，一次点击只产生一个任务）。
    harness.fetchResponder = (url) => {
        if (url === '/api/project-library/proj-1/image-generation-tasks') {
            return fakeResponse({ data: { task_id: 'project_img_9', route: { provider_id: 'p1', model: 'm1' }, project_revision: 8, registered_node: { id: 'img-1' }, idempotency_key: key } });
        }
        if (url === '/api/project-library/proj-1/image-generation-tasks/project_img_9') {
            return fakeResponse({ data: { status: 'succeeded', result: {} } });
        }
        throw new Error('unexpected fetch ' + url);
    };
    evaluate(ctx, 'canvas.revision = 8');
    settle(nodes);
    await tick();
    assert.equal(harness.fetchLog.length, 1, 'save settle 触发重放 POST');
    const postBody = JSON.parse(harness.fetchLog[0].options.body);
    assert.equal(postBody.idempotency_key, key, '重放必须使用同一个 idempotency_key');
    assert.equal(postBody.result_node_id, 'img-1');
    assert.deepEqual(postBody, {...fromContext(payload), base_revision:8}, 'replay preserves the durable request except for the current revision');
    assert.equal(node.generationSubmissions, undefined, '注册成功清除提交标记');
    assert.equal(harness.acceptedResults.length, 1);
    assert.deepEqual(fromContext(harness.acceptedResults[0].taskIds), ['project_img_9']);
    assert.equal(harness.acceptedResults[0].idempotencyKey, key);
    assert.equal(node.pendingTasks.length, 1);
    assert.equal(node.pendingTasks[0].taskId, 'project_img_9');

    // 驱动轮询到终态（2000ms 是受控定时器）：succeeded → finalize 清 pending。
    harness.advanceTimers();
    await tick();
    assert.equal(harness.fetchLog.length, 2, '轮询拉取任务结果');
    assert.equal(harness.fetchLog[1].url, '/api/project-library/proj-1/image-generation-tasks/project_img_9');
    assert.equal(node.pending, 0, 'finalize 递减 pending');
    assert.equal(node.pendingTasks, undefined, '全部完成 → 删除 pendingTasks');
    assert.ok(typeof node.runFinishedAt === 'number', '终态写入 runFinishedAt');

    // 下一次 settle：标记已清 → 不再发请求，陈旧 key 从 #189 键集清理。
    settle(nodes);
    await tick();
    assert.equal(harness.fetchLog.length, 2, '二次 settle 不重放（标记已清）');
    assert.equal(evaluate(ctx, 'smartPendingPersistenceKeys.size'), 0, '陈旧 key 在下次 settle 清理');
});

test('runApiGeneration: flush success sends exactly one POST with the durable payload and resets run timers', async () => {
    const node = { id: 'img-2', type: 'smart-image', runStartedAt: 111, runFinishedAt: 222, runElapsedMs: 111, runTimerHidden: true };
    const nodes = [node];
    const { ctx, harness } = loadGenerationTasksModule({ nodes });
    const run = globalFunction(ctx, 'runApiGeneration');
    harness.flushResult = true;
    harness.fetchResponder = (url) => {
        if (url === '/api/project-library/proj-1/image-generation-tasks') {
            return fakeResponse({ data: { task_id: 'project_img_5', route: { provider_id: 'p1', model: 'm1' }, project_revision: 8, registered_node: { id: 'img-2' }, idempotency_key: 'browser:proj-1:ph-1' } });
        }
        throw new Error('unexpected fetch ' + url);
    };

    const result = await run('make a cat', [], { provider_id: 'p1', model: 'm1', quality: 'auto', outputFormat: 'webp' }, node, {});

    assert.deepEqual(fromContext(result.taskIds), ['project_img_5']);
    assert.equal(result.idempotencyKey, 'browser:proj-1:ph-1');
    assert.equal(result.projectRevision, 8);
    assert.equal(result.pendingHistoryId, 'ph-1');
    assert.equal(harness.pendingHistoryLogs.length, 1, 'pendingHistoryId 只在外层调用生成一次（内层复用）');
    // 生成前必须先过比例收敛（否则节点上残留的模型外比例会直接进请求）。
    assert.equal(harness.alignCalls.length, 1, 'runApiGeneration 必须在构造载荷前调 canvasCore.alignRatioToModel');
    assert.equal(harness.fetchLog.length, 1);
    const body = JSON.parse(harness.fetchLog[0].options.body);
    assert.equal(body.prompt, 'make a cat');
    assert.equal(body.run_id, 'ph-1');
    assert.equal(body.idempotency_key, 'browser:proj-1:ph-1');
    assert.equal(body.result_node_id, 'img-2');
    assert.equal(body.base_revision, 7);
    assert.equal(body.media_type, 'image');
    assert.equal(body.aspect_ratio, '1:1');
    assert.equal(body.output_format, 'webp', '节点「格式」控件值进入请求（#330 MiniMax H3）');
    assert.equal(node.generationSubmissions, undefined, 'POST 成功清除标记');
    // 旧时间戳不能让新运行的计时器无限增长。
    assert.ok(node.runStartedAt > 111, 'runStartedAt 重置为当前时间');
    assert.equal(node.runFinishedAt, undefined);
    assert.equal(node.runElapsedMs, undefined);
    assert.equal(node.runTimerHidden, false);
});

test('#550: a foreground registration owns its marker through a later stale rebase', async () => {
    const node = {id:'img', type:'smart-image'};
    const {ctx, harness} = loadGenerationTasksModule({nodes:[node]});
    let marker, release;
    const run = globalFunction(ctx, 'runApiGeneration');
    const resume = globalFunction(ctx, 'resumeSmartGenerationSubmission');
    ctx.flushProjectCanvasBeforeGeneration = async () => {
        marker = fromContext(node.generationSubmissions[0]);
        await resume(node, marker);
        return true;
    };
    harness.fetchResponder = () => new Promise(resolve => { release = resolve; });
    const pending = run('image', [], {provider_id:'p1', model:'m1'}, node);
    await tick();
    assert.equal(harness.fetchLog.length, 1);
    release(fakeResponse({data:{task_id:'project_img_receipt'}}));
    assert.deepEqual(fromContext((await pending).taskIds), ['project_img_receipt']);
    await resume({...node, generationSubmissions:[marker]}, marker);
    assert.equal(harness.fetchLog.length, 1, 'the known receipt suppresses the stale marker, not registered retry');
});

for(const receipt of ['pending', 'terminal', 'other-node']) test(`#574: reload handles a ${receipt} registration receipt`, async () => {
    const marker = {idempotencyKey:'original-key', requestPayload:{prompt:'original'}};
    const node = {id:'output', generationSubmissions:[marker], pending:1};
    if(receipt === 'pending') node.pendingTasks = [{taskId:'project_img_original', idempotencyKey:'original-key'}];
    const {ctx, harness} = loadGenerationTasksModule({nodes:[node]});
    if(receipt !== 'pending'){
        evaluate(ctx, `canvas.history = ${JSON.stringify([{type:'online-image', status:'succeeded', task_id:'project_img_original',
            result_node_id:receipt === 'terminal' ? 'output' : 'other', idempotency_key:'original-key'}])}`);
    }
    const hub = readFileSync(new URL('../../static/js/smart-canvas.js', import.meta.url), 'utf8');
    for (const name of ['terminalSmartGenerationTaskIds', 'mergeSmartSubmissionLists', 'pruneRegisteredSmartSubmissions']) {
        evaluate(ctx, hub.match(new RegExp(`^function ${name}\\([^]*?^}`, 'm'))[0]);
    }
    harness.fetchResponder = url => url.includes('/by-idempotency?')
        ? fakeResponse({ok:false, status:404})
        : fakeResponse({data:{status:'running'}});
    // Match the load/merge order: project the authoritative receipts before resuming.
    evaluate(ctx, 'pruneRegisteredSmartSubmissions(canvasState.nodes[0], terminalSmartGenerationTaskIds(canvas.history || []))');
    globalFunction(ctx, 'resumeSmartPendingTasks')();
    harness.advanceTimers();
    await tick();
    const requests = harness.fetchLog.map(({url, options}) => [url, options?.method || 'GET']);
    if(receipt === 'pending') assert.deepEqual(requests, [
        ['/api/project-library/proj-1/image-generation-tasks/project_img_original', 'GET']
    ]);
    if(receipt === 'terminal') assert.deepEqual(requests, []);
    if(receipt === 'other-node') assert.deepEqual(requests, [
        ['/api/project-library/proj-1/image-generation-tasks/by-idempotency?idempotency_key=original-key&result_node_id=output', 'GET']
    ]);
});

test('resumeSmartGenerationSubmission: rejected(409) clears the marker, unknown(500x2) keeps it, double-fire guard', async () => {
    // 409：服务端明确拒绝 → 标记失去意义，清除。
    {
        const node = { id: 'img-3', type: 'smart-image', generationSubmissions: [{ idempotencyKey: 'k-3', requestPayload: { prompt: 'p', n: 1 }, prompt: 'p', count: 1, pendingHistoryId: 'ph-3' }] };
        const nodes = [node];
        const { ctx, harness } = loadGenerationTasksModule({ nodes });
        const resume = globalFunction(ctx, 'resumeSmartGenerationSubmission');
        harness.fetchResponder = () => fakeResponse({ ok: false, status: 409, data: { detail: 'already registered' } });
        await resume(node, node.generationSubmissions[0]);
        assert.equal(harness.fetchLog.length, 1);
        assert.equal(node.generationSubmissions, undefined, '明确拒绝 → 清标记');
    }
    // 500x2：结果 unknown（请求可能已生效）→ 必须保留标记，后续用同一 key 重试（服务端去重）。
    {
        const node = { id: 'img-4', type: 'smart-image', generationSubmissions: [{ idempotencyKey: 'k-4', requestPayload: { prompt: 'p', n: 1 }, prompt: 'p', count: 1, pendingHistoryId: 'ph-4' }] };
        const nodes = [node];
        const { ctx, harness } = loadGenerationTasksModule({ nodes });
        const resume = globalFunction(ctx, 'resumeSmartGenerationSubmission');
        harness.fetchResponder = () => fakeResponse({ ok: false, status: 500, data: { detail: 'down' } });
        const p = resume(node, node.generationSubmissions[0]);  // 内部吞错（catch + toast），正常 resolve
        await drainTwoAttempts(harness);
        await p;
        assert.equal(harness.fetchLog.length, 2, 'unknown 走了两次尝试');
        assert.equal(node.generationSubmissions.length, 1, 'unknown 结果 → 保留标记');
        assert.equal(node.generationSubmissions[0].idempotencyKey, 'k-4');
    }
    // 防连发：重放在途时同一 node+key 的第二次触发立即返回（activeSmartSubmissionRecoveries）。
    {
        const node = { id: 'img-5', type: 'smart-image', generationSubmissions: [{ idempotencyKey: 'k-5', requestPayload: { prompt: 'p', n: 1 }, prompt: 'p', count: 1, pendingHistoryId: 'ph-5' }] };
        const nodes = [node];
        const { ctx, harness } = loadGenerationTasksModule({ nodes });
        const resume = globalFunction(ctx, 'resumeSmartGenerationSubmission');
        harness.fetchResponder = () => fakeResponse({ ok: false, status: 500, data: { detail: 'down' } });
        const sub = node.generationSubmissions[0];
        const [p1, p2] = [resume(node, sub), resume(node, sub)];
        await drainTwoAttempts(harness);
        await Promise.all([p1, p2]);
        assert.equal(harness.fetchLog.length, 2, '双重触发只发一轮（2 次尝试），不是两轮（4 次）');
        assert.equal(node.generationSubmissions.length, 1);
    }
});

test('aspectRatioForRun: preset mapping, custom ratio pass-through, source size fallback via reducedAspectRatio', () => {
    const { ctx, harness } = loadGenerationTasksModule();
    const aspectRatioForRun = globalFunction(ctx, 'aspectRatioForRun');
    // 预设表（#200 从 smart-canvas.js 搬回本模块的函数，必须保持同一映射）。
    assert.equal(aspectRatioForRun({}), '1:1', '缺省 ratio 走 square');
    assert.equal(aspectRatioForRun({ ratio: 'square' }), '1:1');
    assert.equal(aspectRatioForRun({ ratio: 'portrait' }), '2:3');
    assert.equal(aspectRatioForRun({ ratio: 'landscape' }), '3:2');
    assert.equal(aspectRatioForRun({ ratio: 'portrait43' }), '3:4');
    assert.equal(aspectRatioForRun({ ratio: 'landscape43' }), '4:3');
    assert.equal(aspectRatioForRun({ ratio: 'story' }), '9:16');
    assert.equal(aspectRatioForRun({ ratio: 'wide' }), '16:9');
    assert.equal(aspectRatioForRun({ ratio: 'ultrawide' }), '21:9');
    assert.equal(aspectRatioForRun({ ratio: 'ultratall' }), '9:21');
    assert.equal(aspectRatioForRun({ ratio: 'bogus' }), '1:1', '未知预设回退 1:1');
    // custom：显式 customRatio 直出。
    assert.equal(aspectRatioForRun({ ratio: 'custom', customRatio: '3:4' }), '3:4');
    // custom/source：无 customRatio 时从尺寸串推导比例（parseSizePair → reducedAspectRatio 链路）。
    harness.sizeForRunResult = '1024x768';
    assert.equal(aspectRatioForRun({ ratio: 'custom' }), '4:3', '1024x768 约分为 4:3');
    assert.equal(aspectRatioForRun({ ratio: 'custom', customRatio: '   ' }), '4:3', '空白 customRatio 等同缺失');
    assert.equal(aspectRatioForRun({ ratio: 'source' }), '4:3');
    harness.sizeForRunResult = '1000x1000';
    assert.equal(aspectRatioForRun({ ratio: 'custom' }), '1:1');
    // 尺寸串无法解析 → 空串（调用方决定兜底），不是 undefined/抛错。
    harness.sizeForRunResult = '';
    assert.equal(aspectRatioForRun({ ratio: 'source' }), '');
});

test('projectVideoSizeForRun: ratio x resolution size matrix', () => {
    const { ctx } = loadGenerationTasksModule();
    const sizeForVideo = globalFunction(ctx, 'projectVideoSizeForRun');
    assert.deepEqual(fromContext(sizeForVideo({})), { width: 1280, height: 720, size: '1280x720' }, '缺省 16:9/720p');
    assert.deepEqual(fromContext(sizeForVideo({ videoAspect: '9:16', videoResolution: '1080p' })), { width: 1080, height: 1920, size: '1080x1920' });
    assert.deepEqual(fromContext(sizeForVideo({ videoAspect: '1:1', videoResolution: '480p' })), { width: 480, height: 480, size: '480x480' });
    assert.deepEqual(fromContext(sizeForVideo({ videoAspect: 'bogus' })), { width: 1280, height: 720, size: '1280x720' }, '未知比例回退 16:9');
    assert.deepEqual(fromContext(sizeForVideo({ videoResolution: 'BOGUS' })), { width: 1280, height: 720, size: '1280x720' }, '未知档位按 720p 原尺寸');
});

test('extractUpstreamTaskId: regex extraction from error text (task_id / taskId / task id, = or : or full-width :)', () => {
    const { ctx } = loadGenerationTasksModule();
    const extract = globalFunction(ctx, 'extractUpstreamTaskId');
    assert.equal(extract('upstream task_id: abc123'), 'abc123');
    assert.equal(extract('provider says taskId=XYZ-1 done'), 'XYZ-1');
    assert.equal(extract('task id：abc_1.x'), 'abc_1.x');
    assert.equal(extract('TASK_ID: upper-case-key'), 'upper-case-key');
    assert.equal(extract('no id here'), '');
    assert.equal(extract(''), '');
    assert.equal(extract(null), '');
});

test('projectImageTaskUrl: v1 project task ids route to project-library endpoints, others to legacy', () => {
    const node = { id: 'img-1' };
    const { ctx } = loadGenerationTasksModule({ nodes: [node] });
    const url = globalFunction(ctx, 'projectImageTaskUrl');
    // firefly-canvas-v1 + project_img_/project_vid_ 前缀 → 项目库端点（projectId 走 encodeURIComponent）。
    assert.equal(url('project_img_A'), '/api/project-library/proj-1/image-generation-tasks/project_img_A');
    assert.equal(url('project_vid_B'), '/api/project-library/proj-1/video-generation-tasks/project_vid_B');
    // 无前缀 → 旧端点。
    assert.equal(url('img_x'), '/api/canvas-image-tasks/img_x');
    assert.equal(url(''), '/api/canvas-image-tasks/');
    // projectId 兜底：canvas 无 project_id/project 时用 canvasCore.canvasId。
    evaluate(ctx, 'canvas = { id: "cv-1", format: "firefly-canvas-v1", nodes: __canvasPayload.nodes, history: [] }');
    assert.equal(url('project_img_C'), '/api/project-library/cv-1/image-generation-tasks/project_img_C');
    // 旧 canvas（无 format）一律走旧端点。
    evaluate(ctx, 'canvas = { id: "cv-1", nodes: __canvasPayload.nodes, history: [] }');
    assert.equal(url('project_img_A'), '/api/canvas-image-tasks/project_img_A');
    // 特殊字符 projectId 必须编码。
    evaluate(ctx, 'canvas = { id: "cv-1", format: "firefly-canvas-v1", project_id: "proj 1", nodes: __canvasPayload.nodes, history: [] }');
    assert.equal(url('project_img_D'), '/api/project-library/proj%201/image-generation-tasks/project_img_D');
});

// ---------- #197：pending-action 队列（video / local-edit / photoshop / conversation 四道保存关卡） ----------

test('queueSmartPendingActionResume: in-memory entry + node mirror + scheduleSave; missing-node guard', () => {
    const node = { id: 'n1', type: 'smart-video' };
    const nodes = [node];
    const { ctx, calls } = loadGenerationTasksModule({ nodes });
    const queue = globalFunction(ctx, 'queueSmartPendingActionResume');
    const mirror = globalFunction(ctx, 'mirrorPendingActionToStorage');
    const has = globalFunction(ctx, 'hasSmartPendingActionResume');
    const replay = async () => {};

    const actionId = queue('video', 'n1', replay, { prompt: 'p', refs: [] });
    assert.equal(actionId, 'action-video-1', '首个 entry 编号 action-video-1');
    assert.equal(evaluate(ctx, 'smartPendingActionResumes.size'), 1);
    // 节点镜像是持久化账本（#197：增量保存只带节点字段，顶层 canvas 字段不进 mutation 快照）。
    const marks = fromContext(node.pendingActionResumes);
    assert.equal(marks.length, 1);
    assert.equal(marks[0].actionId, 'action-video-1');
    assert.equal(marks[0].kind, 'video');
    assert.deepEqual(marks[0].payload, { prompt: 'p', refs: [] });
    assert.ok(typeof marks[0].enqueuedAt === 'number');
    assert.ok(calls.includes('scheduleSave'), '入队即触发保存（失败的 flush 把画布弄脏了）');
    // 内存 entry 携带不可序列化的 replay 闭包（镜像里只有 payload）。
    const entry = ctx.__fcPendingActionResumes.get(actionId);
    assert.equal(typeof entry.replay, 'function');
    assert.equal(entry.kind, 'video');
    assert.equal(entry.nodeId, 'n1');
    // hasSmartPendingActionResume 按 kind+nodeId 精确判定。
    assert.equal(has('video', 'n1'), true);
    assert.equal(has('video', 'n2'), false);
    assert.equal(has('local-edit', 'n1'), false);

    // 第二个 entry：seq 递增；同 actionId 重复 mirror 不重复追加。
    assert.equal(queue('video', 'n1', replay, { prompt: 'p2' }), 'action-video-2');
    assert.equal(node.pendingActionResumes.length, 2);
    mirror(entry);
    assert.equal(node.pendingActionResumes.length, 2, '同 actionId 的 mirror 是 no-op（去重）');

    // 无节点句柄不入队；内部调用方自己的 replay 闭包不做静默 typeof 兜底。
    assert.equal(queue('video', '', replay, {}), null);
    assert.equal(evaluate(ctx, 'smartPendingActionResumes.size'), 2);

    // 节点不存在：内存 entry 仍建（权威），mirror 尽力而为（best-effort）。
    assert.equal(queue('video', 'ghost-node', replay, {}), 'action-video-3');
    assert.equal(evaluate(ctx, 'smartPendingActionResumes.size'), 3);

    assert.deepEqual(fromContext(ctx.__fcPendingActionResumeLog).map(e => e.event), ['queued', 'queued', 'queued'], '守卫调用不产生日志事件');
});

test('resumeSmartPendingActionResumes: clear-on-send fires exactly once (single-shot), persister lands before the fetch', async () => {
    const node = { id: 'n1', type: 'smart-video' };
    const nodes = [node];
    const { ctx, harness } = loadGenerationTasksModule({ nodes });
    const queue = globalFunction(ctx, 'queueSmartPendingActionResume');
    const resume = globalFunction(ctx, 'resumeSmartPendingActionResumes');
    let fired = 0;
    const actionId = queue('video', 'n1', async () => { fired++; }, { prompt: 'p' });
    // 真实 core 的 persister 注册口（smart-canvas.js 在运行期注册把「标记已清」状态写盘的 persister）。
    globalFunction(ctx, 'registerSmartPendingActionPersister')(async (entry) => {
        harness.persisterCalls.push(entry.actionId);
        return true;  // clear-on-send：「标记已清」落盘成功
    });

    await resume(nodes);
    await tick();
    assert.equal(fired, 1, '重放恰好发一次');
    assert.equal(harness.persisterCalls.length, 1);
    assert.equal(harness.persisterCalls[0], actionId, 'persister 在 fetch 前提交「标记已清」');
    assert.equal(evaluate(ctx, 'smartPendingActionResumes.size'), 0, 'entry 在重放前从 Map 删除（single-shot：之后的 settle 不可能再发）');
    assert.deepEqual(fromContext(ctx.__fcPendingActionResumeLog).map(e => e.event), ['queued', 'replayed']);

    // 第二次 settle（persister 已把标记清盘，节点上不再有标记）：无事发生。
    node.pendingActionResumes = [];
    await resume(nodes);
    await tick();
    assert.equal(fired, 1, '标记清盘后绝不重放');
    assert.equal(harness.persisterCalls.length, 1);
});

test('#545 a handled local-edit replay failure never sends another paid request', async () => {
    const node = {id:'n1', type:'local-edit'};
    const {ctx} = loadGenerationTasksModule({nodes:[node]});
    const queue = globalFunction(ctx, 'queueSmartPendingActionResume');
    const resume = globalFunction(ctx, 'resumeSmartPendingActionResumes');
    let calls = 0;
    queue('local-edit', node.id, async () => { calls++; return false; }, {projectId:'p',idempotencyKey:'intent'});
    const has = globalFunction(ctx, 'hasSmartPendingActionResume');
    assert.equal(has('local-edit', node.id,'p'),true);
    assert.equal(has('local-edit', node.id,'other'),false);
    globalFunction(ctx, 'registerSmartPendingActionPersister')(async () => {
        node.pendingActionResumes = [];
        return true;
    });
    await resume([node]);
    await tick();
    await resume([node]);
    assert.equal(calls,1);
    assert.equal(has('local-edit', node.id,'p'),false);
    assert.deepEqual(node.pendingActionResumes,[]);
});

test('#544 a declined video replay is consumed, not retried on another save', async () => {
    const node = {id:'n1', type:'smart-video'};
    const nodes = [node];
    const {ctx} = loadGenerationTasksModule({nodes});
    const queue = globalFunction(ctx, 'queueSmartPendingActionResume');
    const resume = globalFunction(ctx, 'resumeSmartPendingActionResumes');
    let calls = 0;
    queue('video', node.id, async () => { calls++; return false; }, {idempotency_key:'original'});
    globalFunction(ctx, 'registerSmartPendingActionPersister')(async () => {
        node.pendingActionResumes = [];
        return true;
    });

    await resume(nodes);
    await tick();
    await resume(nodes);
    await tick();
    assert.equal(calls, 1);
    assert.equal(evaluate(ctx, 'smartPendingActionResumes.size'), 0);
    assert.deepEqual(fromContext(ctx.__fcPendingActionResumeLog).map(entry => entry.event), ['queued','not-admitted']);
});

test('resumeSmartPendingActionResumes: persister not landed keeps entry AND node mark until the next settle (#197 window)', async () => {
    const node = { id: 'n1', type: 'smart-video' };
    const nodes = [node];
    const { ctx, harness } = loadGenerationTasksModule({ nodes });
    const queue = globalFunction(ctx, 'queueSmartPendingActionResume');
    const resume = globalFunction(ctx, 'resumeSmartPendingActionResumes');
    let fired = 0;
    queue('video', 'n1', async () => { fired++; }, { prompt: 'p' });
    let persisterResult = false;
    globalFunction(ctx, 'registerSmartPendingActionPersister')(async () => {
        harness.persisterCalls.push(1);
        return persisterResult;
    });

    // persister 未落盘：entry 留在 Map、节点标记保留——这个窗口内刷新页面照样能重放。
    await resume(nodes);
    await tick();
    assert.equal(fired, 0, 'persister 未落盘 → 不发请求');
    assert.equal(evaluate(ctx, 'smartPendingActionResumes.size'), 1, 'entry 留在内存 Map');
    assert.equal(node.pendingActionResumes.length, 1, '节点标记保留（刷新账本还在）');
    assert.deepEqual(fromContext(ctx.__fcPendingActionResumeLog).map(e => e.event), ['queued', 'clear-persist-pending']);

    // 下一次 save settle，persister 落盘 → 恰好发一次。
    persisterResult = true;
    await resume(nodes);
    await tick();
    assert.equal(fired, 1);
    assert.equal(evaluate(ctx, 'smartPendingActionResumes.size'), 0);
    assert.ok(ctx.__fcPendingActionResumeLog.some(e => e.event === 'replayed'));
});

test('resumeSmartPendingActionResumes: node deleted → dropped-node-gone', async () => {
    const node = { id: 'n1', type: 'smart-video' };
    const nodes = [node];
    const { ctx } = loadGenerationTasksModule({ nodes });
    const queue = globalFunction(ctx, 'queueSmartPendingActionResume');
    const resume = globalFunction(ctx, 'resumeSmartPendingActionResumes');
    let fired = 0;
    queue('video', 'n1', async () => { fired++; }, { prompt: 'p' });
    assert.equal(node.pendingActionResumes.length, 1);
    // 节点被删除（用户删节点；刷新后画布里没有该节点）。
    ctx.canvasState.nodes.length = 0;
    await resume([]);
    await tick();
    assert.equal(fired, 0);
    assert.equal(evaluate(ctx, 'smartPendingActionResumes.size'), 0, '节点没了 → entry 丢弃');
    assert.deepEqual(fromContext(ctx.__fcPendingActionResumeLog).map(e => e.event), ['queued', 'dropped-node-gone']);
});

test('resumeSmartPendingActionResumes: reload seeding from node marks, replay rebuilt via registered rebuilder', async () => {
    const node = {
        id: 'n1', type: 'smart-video',
        pendingActionResumes: [{ actionId: 'action-video-7', kind: 'video', payload: { prompt: 'p7' }, enqueuedAt: 111, replayAttempts: 0, nextRetryAt: 0 }],
    };
    const nodes = [node];
    const { ctx, harness } = loadGenerationTasksModule({ nodes });
    // 全新 context：内存 Map 为空（刷新后活闭包没了），节点上的持久化标记就是「未发送」账本。
    assert.equal(evaluate(ctx, 'smartPendingActionResumes.size'), 0);
    // 经真实 core 的 registerSmartPendingActionRebuilder 重建 replay（从可序列化 payload）。
    globalFunction(ctx, 'registerSmartPendingActionRebuilder')('video', (entry, live) => {
        harness.rebuilderCalls.push([entry.actionId, live.id]);
        return async () => { harness.replayFired.push(entry.actionId); };
    });
    await globalFunction(ctx, 'resumeSmartPendingActionResumes')(nodes);
    await tick();
    assert.deepEqual(harness.rebuilderCalls, [['action-video-7', 'n1']], 'rebuilder 拿到 entry 与活节点');
    assert.deepEqual(harness.replayFired, ['action-video-7'], '重建的 replay 被触发');
    assert.deepEqual(fromContext(ctx.__fcPendingActionResumeLog).map(e => e.event), ['seeded', 'replayed']);
    assert.equal(ctx.__fcPendingActionResumeLog[0].attempts, 0, 'seed 事件记录预算消耗');
});

test('resumeSmartPendingActionResumes: seeded mark with exhausted budget is dropped; no rebuilder → entry waits', async () => {
    // 边界：replayAttempts=2（预算 3 未耗尽）→ seed 且照发。
    {
        const node = { id: 'n1', type: 'smart-video', pendingActionResumes: [{ actionId: 'action-video-1', kind: 'video', payload: { prompt: 'p' }, enqueuedAt: 1, replayAttempts: 2, nextRetryAt: 0 }] };
        const nodes = [node];
        const { ctx, harness } = loadGenerationTasksModule({ nodes });
        globalFunction(ctx, 'registerSmartPendingActionRebuilder')('video', (entry) => async () => { harness.replayFired.push(entry.actionId); });
        await globalFunction(ctx, 'resumeSmartPendingActionResumes')(nodes);
        await tick();
        assert.deepEqual(harness.replayFired, ['action-video-1'], '2 次尝试 < 预算 3 → 还有最后机会');
    }
    // replayAttempts=3 → 标记是死重：从节点删除（下次保存落盘移除），绝不发请求。
    {
        const node = { id: 'n1', type: 'smart-video', pendingActionResumes: [{ actionId: 'action-video-1', kind: 'video', payload: { prompt: 'p' }, enqueuedAt: 1, replayAttempts: 3, nextRetryAt: 0 }] };
        const nodes = [node];
        const { ctx, harness } = loadGenerationTasksModule({ nodes });
        globalFunction(ctx, 'registerSmartPendingActionRebuilder')('video', () => { throw new Error('rebuilder 不应被调用'); });
        await globalFunction(ctx, 'resumeSmartPendingActionResumes')(nodes);
        await tick();
        assert.equal(harness.replayFired.length, 0);
        assert.deepEqual(fromContext(node.pendingActionResumes), [], '耗尽的标记从节点删除');
        assert.deepEqual(fromContext(ctx.__fcPendingActionResumeLog).map(e => e.event), ['dropped-retry-exhausted']);
        assert.equal(ctx.__fcPendingActionResumeLog[0].attempts, 3);
        assert.equal(evaluate(ctx, 'smartPendingActionResumes.size'), 0);
    }
    // 未注册 rebuilder 的 kind：single-shot 已从 Map 删除，rebuild 失败 → 记
    // replay-missing-rebuilder 后**不再回队列**（entry 丢弃；持久化标记由关卡自身的
    // 恢复路径处理——本模块不假装能恢复自己无法重建的请求）。
    {
        const node = { id: 'n1', type: 'smart-video', pendingActionResumes: [{ actionId: 'action-video-9', kind: 'photoshop', payload: {}, enqueuedAt: 1, replayAttempts: 0, nextRetryAt: 0 }] };
        const nodes = [node];
        const { ctx, harness } = loadGenerationTasksModule({ nodes });
        await globalFunction(ctx, 'resumeSmartPendingActionResumes')(nodes);
        await tick();
        assert.equal(harness.replayFired.length, 0);
        assert.deepEqual(fromContext(ctx.__fcPendingActionResumeLog).map(e => e.event), ['seeded', 'replay-missing-rebuilder']);
        assert.equal(evaluate(ctx, 'smartPendingActionResumes.size'), 0, '无 rebuilder → entry 不回队列（single-shot 删除已发生）');
        assert.equal(node.pendingActionResumes.length, 1, '节点标记未动（没有 persister 参与，清盘从未发生）');
    }
});

// ---------- #198：重放失败的有界重试写回（clear-on-send 之后失败，标记必须写回，不能永久丢失） ----------

test('handlePendingActionReplayFailure via dispatcher: mark written back with budget, backoff honored, exhaustion drops (#198)', async () => {
    const node = { id: 'n1', type: 'smart-video' };
    const nodes = [node];
    const { ctx, harness } = loadGenerationTasksModule({ nodes });
    const queue = globalFunction(ctx, 'queueSmartPendingActionResume');
    const resume = globalFunction(ctx, 'resumeSmartPendingActionResumes');
    let failures = 0;
    const actionId = queue('video', 'n1', async () => {
        failures++;
        throw new Error('net down ' + failures);
    }, { prompt: 'p' });
    globalFunction(ctx, 'registerSmartPendingActionPersister')(async () => { harness.persisterCalls.push(1); return true; });

    // ---- 第 1 次重放失败：标记写回节点（带 replayAttempts + nextRetryAt），backoff 60000 ----
    await resume(nodes);
    await tick();
    assert.equal(failures, 1);
    const entry = ctx.__fcPendingActionResumes.get(actionId);
    assert.equal(entry, undefined || ctx.__fcPendingActionResumes.get(actionId), 'entry 仍在 Map（重新入队）');
    assert.equal(ctx.__fcPendingActionResumes.get(actionId).replayAttempts, 1);
    assert.ok(ctx.__fcPendingActionResumes.get(actionId).nextRetryAt > Date.now() && ctx.__fcPendingActionResumes.get(actionId).nextRetryAt <= Date.now() + 61000, 'backoff = 60000ms');
    // 写回的节点标记（#198 核心：刷新恢复的账本必须带预算计数器与重试截止时间）。
    assert.equal(node.pendingActionResumes.length, 1, '标记写回节点');
    const mark = node.pendingActionResumes[0];
    assert.equal(mark.actionId, actionId);
    assert.equal(mark.replayAttempts, 1);
    assert.equal(mark.nextRetryAt, ctx.__fcPendingActionResumes.get(actionId).nextRetryAt, '写回标记与内存 entry 同一 backoff');
    let log = fromContext(ctx.__fcPendingActionResumeLog);
    assert.deepEqual(log.map(e => e.event), ['queued', 'replay-failed', 'replay-scheduled-retry']);
    assert.equal(log[1].error, 'net down 1', 'replay-failed 记录错误详情');
    assert.equal(log[2].attempt, 1);
    assert.ok(log[2].retryInMs >= 59000 && log[2].retryInMs <= 60000);
    // 写回后立即 dispatch pagehide（crash-recovery flush 马上把标记存盘）。
    assert.equal(harness.dispatchedEvents.filter(ev => ev.type === 'pagehide').length, 1, '写回触发 pagehide 持久化');
    // 重试定时器挂上（delay≈60000，harness 受控、不真等）。
    assert.ok(harness.timers.some(t => !t.fired && !t.cancelled && t.ms >= 59000 && t.ms <= 60000), 'backoff 定时器已挂');

    // ---- backoff 窗口内的 settle：绝不重放、也不消耗 persister ----
    await resume(nodes);
    await tick();
    assert.equal(failures, 1, 'backoff 窗口内不重放（写回触发的 autosave settle 不能二次触发）');
    assert.equal(harness.persisterCalls.length, 1, 'backoff 窗口内不走 persister（entry 在 Map 里但被 nextRetryAt 拦住）');

    // ---- 到点第 2 次失败：backoff 180000 ----
    ctx.__fcPendingActionResumes.get(actionId).nextRetryAt = 0;
    await resume(nodes);
    await tick();
    assert.equal(failures, 2);
    assert.equal(ctx.__fcPendingActionResumes.get(actionId).replayAttempts, 2);
    const next2 = ctx.__fcPendingActionResumes.get(actionId).nextRetryAt;
    assert.ok(next2 > Date.now() && next2 <= Date.now() + 181000, '第二次 backoff = 180000ms');
    log = fromContext(ctx.__fcPendingActionResumeLog);
    assert.equal(log.filter(e => e.event === 'replay-scheduled-retry').length, 2);
    assert.equal(log.filter(e => e.event === 'replay-failed').length, 2);
    assert.equal(harness.dispatchedEvents.filter(ev => ev.type === 'pagehide').length, 2, '每次写回都触发一次 pagehide');

    // ---- 第 3 次失败：预算耗尽 → 永久丢弃（Map + 节点标记都清），不再 pagehide ----
    ctx.__fcPendingActionResumes.get(actionId).nextRetryAt = 0;
    await resume(nodes);
    await tick();
    assert.equal(failures, 3, '预算 3 次全部用完');
    assert.equal(evaluate(ctx, 'smartPendingActionResumes.size'), 0, '预算耗尽 → entry 永久丢弃');
    assert.deepEqual(fromContext(node.pendingActionResumes), [], '节点标记清除（下次保存落盘移除）');
    log = fromContext(ctx.__fcPendingActionResumeLog);
    const dropped = log.filter(e => e.event === 'dropped-retry-exhausted');
    assert.equal(dropped.length, 1);
    assert.equal(dropped[0].attempts, 3, '丢弃日志记录耗尽预算');
    assert.equal(harness.dispatchedEvents.filter(ev => ev.type === 'pagehide').length, 2, '耗尽分支不 dispatch pagehide（没有要持久化的写回了）');
    assert.equal(harness.persisterCalls.length, 3, '每次实际重放前都先过 persister（clear-on-send）');

    // ---- 丢弃后的 settle：无事发生 ----
    await resume(nodes);
    await tick();
    assert.equal(failures, 3);
});

test('smartPendingActionReplaySucceeded: local-edit 以 output_asset_id 变化为成功判据，其余 kind 解析即成功', () => {
    const { ctx } = loadGenerationTasksModule();
    const fn = globalFunction(ctx, 'smartPendingActionReplaySucceeded');
    assert.equal(fn('local-edit', 'old-asset', { output_asset_id: 'new-asset' }), true, 'local-edit：output_asset_id 变了 = 成功');
    assert.equal(fn('local-edit', 'old-asset', { output_asset_id: 'old-asset' }), false, 'local-edit：未变 = 失败（提交吞了 fetch 错误，必须看可观察效果）');
    assert.equal(fn('local-edit', '', {}), false, 'local-edit：从无 asset 到无 asset = 失败');
    assert.equal(fn('local-edit', 'old-asset', null), false);
    assert.equal(fn('video', 'anything', {}), true, '非 local-edit：replay 闭包自己抛错表失败，解析即成功');
    assert.equal(fn('conversation', '', null), true);
});

for (const scenario of ['no outputs', 'cancelled', 'http error', 'network error']) test(`unavailable retry preserves failure card: ${scenario}`, async () => {
    const failures = [{taskId:'failed-1', error:'provider failed', at:123}];
    const node = {id:'branch', type:'smart-image', images:[], failedGenerationTasks:failures};
    const {ctx, harness} = loadGenerationTasksModule({nodes:[node]});
    const card = bindFailedImageCard(ctx, harness, node);
    let rendered = '';
    ctx.render = () => { rendered = card().html; };
    ctx.render();
    const before = rendered;
    assert.match(before, /data-image-task-retry="branch"/);
    assert.match(before, /provider failed/);
    harness.fetchResponder = () => {
        if(scenario === 'network error') throw new Error('network down');
        if(scenario === 'http error') return fakeResponse({ok:false, status:503});
        return fakeResponse({data:{status:scenario === 'cancelled' ? 'cancelled' : 'failed', result:{}}});
    };
    await globalFunction(ctx, 'retryFailedGeneration')('branch');
    assert.deepEqual(fromContext(node.failedGenerationTasks), failures);
    assert.equal(rendered, before, 'render retains the failure and retry actions');
    assert.equal(harness.element('toast').textContent, 'smart.noRetryableRequest');
    assert.equal(node._retryInFlight, false);
    assert.equal(harness.fetchLog.length, 1);
    assert.ok(harness.fetchLog.every(entry => !entry.options || !entry.options.method || entry.options.method === 'GET'), 'no POST without a submission');
});

function bindFailedImageCard(ctx, harness, node){
    const source = readFileSync('static/js/smart-canvas.js', 'utf8');
    loadHostFunctions(ctx, source, ['nodeBodyHtml', 'failedGenerationBodyHtml', 'smartRecoverableImageTask',
        'projectImageRecoveryButtonHtml', 'projectImageRecoveryActionsHtml', 'imageTaskRecoverBodyHtml', 'bindNodeEvents',
        'deriveImageNodeState', 'imageNodeRetrieval', 'readImageNodeState', 'generationTimeMs', 'latestGenerationByNode',
        'projectGenerationTaskInfo', 'projectVideoFailure']);
    loadHostFunctions(ctx, readFileSync('static/js/canvas-media-history.js', 'utf8'), [
        'imageFormatWarningText', 'imageFormatWarningHtml',
    ]);
    const el = harness.makeElement();
    el.dataset.id = node.id;
    Object.assign(ctx, {
        isSmartAgentTaskNode:()=>false, isSmartConversationNode:()=>false, isSmartAgentNode:()=>false,
        isSmartGroupNode:()=>false, isSmartImageNode:()=>true, promptNodeFlowView:{},
        imageForDisplay:image=>image, escapeHtml:String, escapeAttr:String, ico:()=>'',
        mediaKindForItem:image=>image.kind, singleMediaHtml:image=>image.url,
        imageNameBadgeHtml:()=>'', imageResolutionBadgeHtml:()=>'', imageTransparencyNoticeHtml:()=>'', imageRecoveredNoticeHtml:()=>'', imageMarkButtonHtml:()=>'',
        world:{querySelectorAll:selector=>selector === '.image-node' ? [el] : []},
    });
    const render = globalFunction(ctx, 'nodeBodyHtml');
    const bind = globalFunction(ctx, 'bindNodeEvents');
    return () => {
        const html = render(node, {width:100, height:100});
        const buttons = [...html.matchAll(/<button\b[^>]*>/g)].map(([tag]) => {
            const button = harness.makeElement('button');
            for(const [,name,value] of tag.matchAll(/data-([\w-]+)="([^"]*)"/g)){
                button.dataset[name.replace(/-([a-z])/g, (_, c)=>c.toUpperCase())] = value;
            }
            button.disabled = /\bdisabled\b/.test(tag);
            return button;
        });
        el.querySelectorAll = selector => {
            const match = /^\[data-([\w-]+)\]$/.exec(selector);
            if(!match) return [];
            const key = match[1].replace(/-([a-z])/g, (_, c)=>c.toUpperCase());
            return buttons.filter(button => key in button.dataset);
        };
        bind();
        const click = (selector, taskId) => {
            const button = el.querySelectorAll(selector).find(item => !taskId || item.dataset.taskId === taskId);
            assert.ok(button && !button.disabled, selector);
            button.dispatchEvent({type:'click', preventDefault(){}, stopPropagation(){}});
        };
        return {html, click};
    };
}

test('#543 return3: manual URL clears the real history-derived failure card without losing its original', async () => {
    const taskId = 'project_img_original';
    const node = {id:'img', type:'smart-image', images:[]};
    const history = [{task_id:taskId, result_node_id:node.id, status:'failed', submission_unknown:true, error:'history-only failure'}];
    const {ctx, harness} = loadGenerationTasksModule({nodes:[node], canvasPayload:{format:'firefly-canvas-v1',
        project_id:'proj-1', revision:7, nodes:[node], history}});
    const card = bindFailedImageCard(ctx, harness, node);
    Object.assign(ctx, {
        ffDialog:{input:async()=>'/replacement.png'}, File,
        uploadProjectMedia:async()=>({id:'replacement', url:'/replacement.png'}),
    });
    harness.fetchResponder = url => url === '/replacement.png'
        ? {ok:true, blob:async()=>new Blob(['fixture'])}
        : fakeResponse({data:{status:'failed', can_recover:true, submission_unknown:true}});
    const resume = globalFunction(ctx, 'resumeSmartPendingTasks');
    resume();
    await tick();
    assert.match(card().html, /generation-failed-panel/);
    assert.match(card().html, /smart\.submissionUnconfirmed/);
    assert.equal(globalFunction(ctx, 'smartProjectImageRecoveries')(node)[0].error, 'history-only failure');
    assert.equal(node.failedGenerationTasks, undefined, 'the displayed failure came from history, not the node');
    card().click('[data-image-task-url]');
    await tick();
    assert.deepEqual(fromContext(node.failedGenerationTasks), [], 'real manual URL handler cleared the node');
    assert.equal(harness.element('toast').textContent, 'smart.imageWrittenToCanvas', 'the actual clear path completed');
    evaluate(ctx, 'canvas = {...canvas, revision:8}');
    resume();
    await tick();
    const after = card().html;
    assert.doesNotMatch(after, /generation-failed-panel/, `history-derived cleared card returned: ${after}`);
    assert.match(after, /data-task-id="project_img_original"/, 'clearing the card did not discard the original recovery');
    assert.equal(harness.fetchLog.filter(({url})=>url.endsWith('?recover=0')).length, 1);
});

for(const completed of [true, false]) test(`#682: history failure with ${completed ? 'a completed' : 'an unconfirmed'} slot and no charge warning`, async () => {
    const taskId = 'project_img_retrieval';
    const node = {id:'img', type:'smart-image', images:[]};
    const retrieval = '原图已生成，取回失败，可重新取回（不会重新生成、不扣费）';
    const slot = {task_id:'up-1', ...(completed ? {completed:true} : {})};
    const history = [{task_id:taskId, result_node_id:node.id, type:'online-image', status:'failed',
        submission_unknown:false, bound_image_poll:true, upstream_task_id:'up-1', error:retrieval, outputs:[],
        image_poll:{kind:'image-poll-v1', history_id:'generation-1', slots:{0:slot}}}];
    const {ctx, harness} = loadGenerationTasksModule({nodes:[node], canvasPayload:{format:'firefly-canvas-v1',
        project_id:'proj-1', revision:7, nodes:[node], history}});
    const card = bindFailedImageCard(ctx, harness, node);
    harness.fetchResponder = () => fakeResponse({data:{status:'failed', submission_unknown:false,
        bound_image_poll:true, can_recover:completed, error:retrieval}});
    globalFunction(ctx, 'resumeSmartPendingTasks')();
    await tick();
    const html = card().html;
    assert.doesNotMatch(html, /smart\.submissionUnconfirmed/);
    if(!completed){
        // Without the provider's completion marker this stays the bound terminal failure it was before #682.
        assert.doesNotMatch(html, /data-image-task-query/);
        assert.equal(harness.fetchLog.length, 0);
        return;
    }
    assert.match(html, /data-image-task-query="img"/, html);
    const [recovery] = globalFunction(ctx, 'smartProjectImageRecoveries')(node);
    assert.equal(recovery.canRecover, true);
    assert.equal(recovery.error, retrieval);
    assert.equal(harness.fetchLog.filter(({url})=>url.endsWith(`${taskId}?recover=0`)).length, 1);
});

test('#727: a cold partial timeout keeps the original paid slot available without submitting again', async () => {
    const taskId = 'project_img_partial_timeout';
    const output = {output_id:'output-1', url:'/archived.png', candidate_index:0};
    const node = {id:'img', type:'smart-image', images:[output]};
    const record = {task_id:taskId, result_node_id:node.id, type:'online-image', status:'partial_failed',
        partial_generation:true, submission_unknown:true, bound_image_poll:true, outputs:[output], request_payload:{n:2},
        candidate_outcomes:[{candidate_index:0, status:'succeeded', output_ids:[output.output_id]},
            {candidate_index:1, status:'unknown', possible_charge:true, retry_eligible:false, output_ids:[]}]};
    const {ctx, harness} = loadGenerationTasksModule({nodes:[node], canvasPayload:{format:'firefly-canvas-v1',
        project_id:'proj-1', revision:7, nodes:[node], history:[record]}});
    harness.fetchResponder = (_url, options) => {
        assert.notEqual(options?.method, 'POST');
        return fakeResponse({data:{status:'partial_failed', submission_unknown:true, can_recover:true}});
    };
    globalFunction(ctx, 'resumeSmartPendingTasks')();
    await tick();
    const url = `/api/project-library/proj-1/image-generation-tasks/${taskId}`;
    assert.deepEqual(harness.fetchLog.map(item=>item.url), [`${url}?recover=0`]);
    const batch = globalFunction(ctx, 'smartPartialBatch')(node);
    assert.equal(batch.recovery?.canRecover, true);
    assert.equal(batch.retryCount, 0);
    assert.deepEqual(fromContext(batch.slots.map(slot=>slot.imageIndex)), [0, -1]);
    await globalFunction(ctx, 'actOnSmartPartialBatch')(node.id, taskId, 'recover');
    assert.deepEqual(harness.fetchLog.map(item=>item.url), [`${url}?recover=0`, `${url}?recover=1`]);
});

for(const check of ['concurrency', 'eligibility', 'deduplication']) test(`#543 return3: 200 history failures: ${check}`, async () => {
    const node = {id:'img', type:'smart-image', images:[]};
    const history = Array.from({length:200}, (_, i) => ({task_id:`project_img_${i}`, result_node_id:node.id,
        status:'failed', submission_unknown:i % 2 === 0, bound_image_poll:true, completed_at:i+1}));
    const {ctx, harness} = loadGenerationTasksModule({nodes:[node], canvasPayload:{format:'firefly-canvas-v1',
        project_id:'proj-1', revision:7, nodes:[node], history}});
    const pending = [];
    harness.fetchResponder = () => new Promise(resolve => pending.push(resolve));
    const resume = globalFunction(ctx, 'resumeSmartPendingTasks');
    resume();
    const peakAtOpen = pending.length;
    if(check === 'deduplication'){
        evaluate(ctx, 'canvas = {...canvas, revision:8}');
        resume();
        assert.equal(harness.fetchLog.length, peakAtOpen, 'a mid-scan revision must not enqueue duplicate requests');
    }
    for(let rounds = 0; pending.length && rounds < history.length; rounds++){
        for(const resolve of pending.splice(0)) resolve(fakeResponse({data:{status:'failed', submission_unknown:true, can_recover:true}}));
        await tick();
        if(check === 'concurrency') assert.ok(pending.length <= 4, `later batch in flight: ${pending.length}`);
    }
    const firstRead = harness.fetchLog.map(({url})=>url);
    if(check === 'concurrency') assert.ok(peakAtOpen <= 4, `opening got ${peakAtOpen} in-flight GETs`);
    if(check === 'eligibility'){
        const expected = history.filter(item=>item.submission_unknown).map(item=>item.task_id).sort();
        assert.deepEqual(firstRead.map(url=>/\/([^/]+)\?recover=0$/.exec(url)?.[1]).sort(), expected);
        assert.equal(globalFunction(ctx, 'smartFailedGenerationTasks')(node).length, 1);
    }
    if(check === 'deduplication'){
        assert.equal(new Set(firstRead).size, 100);
        assert.equal(firstRead.length, 100);
        evaluate(ctx, 'canvas = {...canvas, revision:9}');
        resume();
        assert.equal(harness.fetchLog.length, firstRead.length, 'remote revision must not cause any more GETs');
    }
});

test('#543 return4: only current unknown history can show a failure or retry its status read', async () => {
    const node = {id:'img', type:'smart-image', images:[]};
    const history = ['unknown', 'confirmed', 'unavailable'].map((name, index) => ({task_id:`project_img_${name}`,
        result_node_id:node.id, status:'failed', submission_unknown:true, completed_at:index+1}));
    const {ctx, harness} = loadGenerationTasksModule({nodes:[node], canvasPayload:{format:'firefly-canvas-v1',
        project_id:'proj-1', revision:7, nodes:[node], history}});
    const card = bindFailedImageCard(ctx, harness, node);
    harness.fetchResponder = url => {
        if(url.includes('unavailable')) return fakeResponse({ok:false, status:503});
        return fakeResponse({data:{status:'failed', ...(url.includes('confirmed') ? {} : {submission_unknown:true})}});
    };
    const resume = globalFunction(ctx, 'resumeSmartPendingTasks');
    resume();
    await tick();
    assert.match(card().html, /data-image-task-retry="img" data-task-id="project_img_unknown"/);
    evaluate(ctx, 'canvas = {...canvas, revision:8, history:canvas.history.map(record => ({...record, submission_unknown:false}))}');
    resume();
    assert.doesNotMatch(card().html, /generation-failed-panel/);
    harness.advanceTimers();
    await tick();
    assert.equal(harness.fetchLog.length, 3, 'no retry once the task is no longer a candidate');
});

function imageHistoryFixture(taskCount=1){
    const node = {id:'img', type:'smart-image', images:[]};
    const history = Array.from({length:taskCount}, (_, i) => ({task_id:`project_img_original_${i}`,
        result_node_id:node.id, status:'failed', submission_unknown:true, completed_at:i+1, error:'original unknown'}));
    const {ctx, harness, calls} = loadGenerationTasksModule({nodes:[node], canvasPayload:{format:'firefly-canvas-v1',
        project_id:'proj-1', revision:7, nodes:[node], history}});
    ctx.scheduleStateSave = () => calls.push('scheduleStateSave');
    let time = 0;
    ctx.performance.now = () => time;
    const setTimeout = ctx.setTimeout;
    ctx.setTimeout = (fn, ms, ...args) => {
        const id = setTimeout(fn, ms, ...args);
        harness.timers.find(timer => timer.id === id).due = time + ms;
        return id;
    };
    const advance = async ms => {
        time += ms;
        for(const timer of harness.timers.filter(item => !item.cancelled && !item.fired && item.due <= time)){
            timer.fired = true;
            timer.fn(...timer.args);
        }
        await tick();
    };
    const resume = globalFunction(ctx, 'resumeSmartPendingTasks');
    const revise = () => { evaluate(ctx, 'canvas = {...canvas, revision:canvas.revision + 1}'); resume(); };
    const taskId = history[0].task_id;
    return {ctx, node, harness, calls, advance, resume, revise, taskId,
        url:`/api/project-library/proj-1/image-generation-tasks/${taskId}`,
        card:bindFailedImageCard(ctx, harness, node)};
}

function historyReceiptFixture(specs){
    const f = imageHistoryFixture(specs.length);
    const records = Array.from(evaluate(f.ctx, 'canvas.history'), (row, i) => ({...row,
        id:`receipt-${i}`, type:'online-image', outputs:[], download_generation:`first-${i}`, ...specs[i]}));
    let server = {...evaluate(f.ctx, 'canvas'), history:records};
    const adopt = (history, {acceptedDeletedHistoryIds, ...fields} = {}) => {
        const nextCanvas = {...server, history, revision:server.revision + 1, ...fields};
        const view = {...nextCanvas, nodes:[f.node]};
        f.ctx.__receiptView = view;
        evaluate(f.ctx, 'canvas = __receiptView');
        globalFunction(f.ctx, 'reconcileSmartImageHistory')({view, projectId:'proj-1', previousCanvas:server,
            nextCanvas, acceptedDeletedHistoryIds});
        server = nextCanvas;
        return view;
    };
    f.ctx.__receiptView = server;
    evaluate(f.ctx, 'canvas = __receiptView');
    return {...f, records, adopt};
}

const receiptStatus = error => fakeResponse({data:{status:'failed', submission_unknown:true, can_recover:true, error}});

test('#639 R04a: accepted deletion clears only the matching card/cache and rejects late manual recovery after Undo', async () => {
    const {ctx, node, harness, calls, card, records:[target, sibling], adopt} = historyReceiptFixture([{}, {}]);
    const standalone = {taskId:'project_img_standalone', error:'standalone failure', at:100};
    const charge = {taskId:target.task_id, error:'possible charge', submissionUnknown:true, at:1};
    node.failedGenerationTasks = [standalone, charge];
    node.generationSubmissions = [{idempotencyKey:'independent-paid-intent'}];
    let finishOld, finishRestored;
    harness.fetchResponder = (url) => {
        if(url.endsWith('?recover=0')) return receiptStatus(url.includes(sibling.task_id) ? 'sibling' : 'current receipt');
        return new Promise(resolve => {
            if(!finishOld) finishOld = resolve;
            else finishRestored = resolve;
        });
    };
    const scan = () => globalFunction(ctx, 'resumeSmartProjectImageFailures')();
    const recoveries = () => globalFunction(ctx, 'smartProjectImageRecoveries')(node);
    scan();
    await tick();
    card().click('[data-image-task-query]', target.task_id);
    await tick();
    assert.ok(finishOld);
    adopt([sibling], {acceptedDeletedHistoryIds:[target.id]});
    assert.deepEqual(Array.from(recoveries(), item => item.taskId), [sibling.task_id], 'only the retired receipt loses its recovery');
    assert.deepEqual(node.failedGenerationTasks, [standalone, charge]);
    assert.equal(node.generationSubmissions[0].idempotencyKey, 'independent-paid-intent');
    assert.match(card().html, /standalone failure/);
    adopt([{...target, download_generation:'restored'}, sibling]);
    scan();
    await tick();
    assert.equal(harness.fetchLog.filter(({url}) => url.includes(sibling.task_id)).length, 1, 'preserve sibling checked cache');
    assert.equal(harness.fetchLog.filter(({url}) => url.endsWith(`${target.task_id}?recover=0`)).length, 2);
    card().click('[data-image-task-query]', target.task_id);
    await tick();
    assert.ok(finishRestored);
    const before = calls.length;
    finishOld(fakeResponse({data:{status:'succeeded', result:{history_recorded:true, result_node_id:node.id,
        history_record:target, final_node:{id:node.id, images:[{url:'/old-aba.png'}]}}}}));
    await tick();
    assert.equal(calls.length, before, 'late recovery must not render or save');
    assert.equal(node.images.length, 0);
    assert.equal(recoveries().find(item => item.taskId === target.task_id).querying, true, 'old finally cannot clear replacement');
    finishRestored(receiptStatus('restored response'));
    await tick();
    assert.equal(recoveries().find(item => item.taskId === target.task_id).error, 'restored response');
});

test('#639 R04b: contiguous uncapped deletion cancels only its backoff and ignores stale status JSON after Undo', async () => {
    const {ctx, node, harness, advance, records:[target, sibling], adopt, resume} = historyReceiptFixture([{}, {}]);
    let finishOld;
    harness.fetchResponder = url => url.includes(sibling.task_id)
        ? fakeResponse({ok:false, status:503})
        : harness.fetchLog.filter(({url:read}) => read.includes(target.task_id)).length === 1
            ? {ok:true, json:() => new Promise(resolve => { finishOld = resolve; })}
            : receiptStatus('restored authoritative response');
    resume();
    await tick();
    assert.ok(finishOld);
    const siblingTimer = harness.timers.find(timer => timer.due === 1000);
    assert.ok(siblingTimer);
    adopt([sibling]);
    adopt([{...target, download_generation:'restored'}, sibling]);
    resume();
    await tick();
    finishOld({status:'failed', submission_unknown:true, can_recover:true, error:'stale JSON'});
    await tick();
    const [recovery] = globalFunction(ctx, 'smartProjectImageRecoveries')(node);
    assert.equal(recovery.error, 'restored authoritative response');
    assert.equal(siblingTimer.cancelled, false);
    await advance(1000);
    assert.equal(harness.fetchLog.filter(({url}) => url.includes(sibling.task_id)).length, 2);
    assert.equal(harness.fetchLog.filter(({url}) => url.includes(target.task_id)).length, 2);
});

test('#639 R04b: cancel precisely the retired receipt backoff; preserve capped, unavailable and skipped-revision absence', async () => {
    const {ctx, harness, records:[target, sibling], adopt, resume} = historyReceiptFixture([{}, {}]);
    harness.fetchResponder = () => fakeResponse({ok:false, status:503});
    resume();
    await tick();
    const retries = harness.timers.filter(timer => timer.due === 1000);
    assert.equal(retries.length, 2);
    const capped = Array.from({length:5000}, (_, i) => ({id:`unrelated-${i}`}));
    adopt(capped);
    adopt([], {history_unavailable:true});
    adopt([target, sibling], {history_unavailable:false});
    adopt([sibling], {revision:15});
    assert.equal(retries.filter(timer => timer.cancelled).length, 0);
    adopt([sibling], {acceptedDeletedHistoryIds:[target.id]});
    assert.equal(retries.filter(timer => timer.cancelled).length, 1, 'explicit acknowledgement still resolves a previously seen receipt');
    assert.equal(evaluate(ctx, 'projectImageFailureScope().reads.size'), 1);
});

test('#639 R04a: an approval for an old normal failure cannot authorize retry after same-ID Undo', async () => {
    const {ctx, node, harness, card, records:[target, sibling], adopt, resume} = historyReceiptFixture([
        {submission_unknown:false, can_recover:false, completed_at:4}, {submission_unknown:false, can_recover:false},
    ]);
    const ordinary = {taskId:target.task_id, error:'normal projection', at:9};
    const other = {taskId:sibling.task_id, error:'sibling projection', at:1};
    node.failedGenerationTasks = [ordinary, other];
    let approve;
    ctx.ffDialog = {ask:() => new Promise(resolve => { approve = resolve; })};
    harness.fetchResponder = () => fakeResponse({data:{status:'failed', can_recover:false,
        request_payload:{result_node_id:node.id, prompt:'test'}}});
    resume();
    await tick();
    card().click('[data-image-task-retry]', target.task_id);
    await tick();
    assert.ok(approve);
    adopt([target, sibling], {nodes:[{...node, failedGenerationTasks:[ordinary, other]}]});
    adopt([sibling], {acceptedDeletedHistoryIds:[target.id], nodes:[{...node, failedGenerationTasks:[other]}]});
    assert.deepEqual(Array.from(node.failedGenerationTasks), [other]);
    node.failedGenerationTasks = [ordinary, other];
    adopt([{...target, download_generation:'restored'}, sibling], {nodes:[{...node, failedGenerationTasks:[ordinary, other]}]});
    resume();
    await tick();
    approve(true);
    await tick();
    assert.deepEqual(harness.fetchLog.map(({options}) => options?.method ?? 'GET'), ['GET']);
});

for(const [name, fail] of [
    ['503', () => fakeResponse({ok:false, status:503})],
    ['network', () => { throw new TypeError('offline fixture'); }],
    ['non-JSON', () => ({ok:true, status:200, json:async()=>{ throw new SyntaxError('HTML fixture'); }})],
    ['JSON without status', () => fakeResponse({data:{detail:'proxy error'}})],
]) test(`#543 return4: ${name} retries with backoff without a remote save`, async () => {
    const {harness, advance, resume, revise, url, card} = imageHistoryFixture();
    harness.fetchResponder = () => harness.fetchLog.length < 3 ? fail()
        : fakeResponse({data:{status:'failed', submission_unknown:true, can_recover:true}});
    resume();
    await tick();
    assert.doesNotMatch(card().html, /generation-failed-panel|data-image-task-query/);
    revise();
    await advance(999);
    assert.equal(harness.fetchLog.length, 1, 'revision and early clock must not bypass first backoff');
    await advance(1);
    assert.equal(harness.fetchLog.length, 2, 'second attempt independently fires at 1s');
    await advance(1999);
    assert.equal(harness.fetchLog.length, 2, 'third attempt backs off for a further 2s');
    await advance(1);
    assert.match(card().html, /generation-failed-panel/);
    assert.match(card().html, /data-image-task-query/);
    revise();
    await advance(60_000);
    assert.deepEqual(harness.fetchLog.map(({url: read, options})=>[read, options?.method ?? 'GET']),
        Array.from({length:3}, () => [`${url}?recover=0`, 'GET']));
});

test('#543 return4: 404 is a valid answer even with no JSON body', async () => {
    const {harness, advance, resume, revise, card} = imageHistoryFixture();
    let parsed = 0;
    harness.fetchResponder = () => ({ok:false, status:404, json:async()=>{ parsed++; throw new SyntaxError(); }});
    resume();
    await tick();
    revise();
    await advance(60_000);
    assert.equal(parsed, 0);
    assert.equal(harness.fetchLog.length, 1);
    assert.doesNotMatch(card().html, /generation-failed-panel|data-image-task-query/);
});

test('#543 return4: all retries share four in-flight slots and exhaust at three reads per original', async () => {
    const {harness, advance, resume, revise, card} = imageHistoryFixture(9);
    const inFlight = [];
    harness.fetchResponder = () => new Promise(resolve => inFlight.push(resolve));
    const fail = () => {
        assert.ok(inFlight.length > 0 && inFlight.length <= 4, `${inFlight.length} in-flight reads`);
        for(const resolve of inFlight.splice(0)) resolve(fakeResponse({ok:false, status:503}));
    };
    resume();
    assert.equal(inFlight.length, 4);
    fail();
    await tick();
    assert.equal(inFlight.length, 4);
    await advance(1000);
    revise();
    assert.equal(inFlight.length, 4, 'eligible retries wait for a slot instead of starting a separate queue');
    for(let step = 0; step < 15; step++){
        if(inFlight.length) fail();
        await advance(1000);
    }
    const reads = Object.groupBy(harness.fetchLog, ({url})=>url);
    assert.equal(Object.keys(reads).length, 9);
    for(const [url, requests] of Object.entries(reads)){
        assert.match(url, /\?recover=0$/);
        assert.equal(requests.length, 3, url);
    }
    assert.match(card().html, /generation-failed-panel/);
});

for(const hasImage of [false, true]) test(`#543 return4: exhausted reads visibly warn and only allow manual original GET (${hasImage ? 'existing image' : 'empty node'})`, async () => {
    const {ctx, node, harness, calls, advance, resume, revise, taskId, url, card} = imageHistoryFixture();
    if(hasImage) node.images.push({url:'/existing.png', kind:'image'});
    let confirmations = 0;
    ctx.ffDialog = {ask:async()=>{ confirmations++; return true; }};
    harness.fetchResponder = (requestUrl, options) => {
        assert.equal(options?.method ?? 'GET', 'GET');
        if(requestUrl === `${url}?recover=0`) return fakeResponse({ok:false, status:503});
        assert.equal(requestUrl, `${url}?recover=1`);
        return fakeResponse({data:{status:'failed', submission_unknown:true, can_recover:true, recover:{status:'running'}}});
    };
    resume();
    await tick();
    await advance(1000);
    await advance(2000);
    revise();
    await advance(60_000);
    assert.equal(harness.fetchLog.length, 3);
    const fallback = card();
    assert.match(fallback.html, /smart\.queryFailed/);
    assert.doesNotMatch(fallback.html, /data-image-task-retry/, 'unreadable status is not a paid retry authorization');
    if(hasImage) assert.match(fallback.html, /\/existing\.png/);
    else assert.match(fallback.html, /generation-failed-panel/);
    fallback.click('[data-image-task-query]', taskId);
    await tick();
    assert.deepEqual(harness.fetchLog.map(({url:read})=>read), [`${url}?recover=0`, `${url}?recover=0`, `${url}?recover=0`, `${url}?recover=1`]);
    assert.equal(confirmations, 0);
    assert.equal(harness.element('toast').textContent, 'smart.taskStillGenerating');
    assert.deepEqual(calls.filter(call=>/Save/.test(call)), [], 'status checks and an unfinished manual GET do not persist the canvas');
    assert.equal(node.failedGenerationTasks, undefined);
});

test('#543 return4: switching projects cancels backoff and suppresses stale in-flight writes', async () => {
    const {ctx, node, harness, calls, advance, resume, taskId} = imageHistoryFixture(2);
    let finishOld;
    harness.fetchResponder = url => url.includes(taskId)
        ? new Promise(resolve => { finishOld = resolve; })
        : fakeResponse({ok:false, status:503});
    resume();
    await tick();
    const retry = harness.timers.find(timer => !timer.cancelled && !timer.fired && timer.due === 1000);
    assert.ok(retry, 'old project really had a backoff pending');
    const newNode = {id:node.id, type:node.type, images:[]};
    ctx.__newNode = newNode;
    evaluate(ctx, 'canvas = {...canvas, project_id:"proj-2", nodes:[__newNode], history:[]}; canvasState.nodes = canvas.nodes;');
    resume();
    assert.equal(retry.cancelled, true);
    finishOld(fakeResponse({data:{status:'failed', submission_unknown:true, can_recover:true}}));
    await advance(60_000);
    assert.equal(harness.fetchLog.length, 2, 'neither an old GET nor a GET against the new project was scheduled');
    assert.deepEqual(calls, [], 'old callback did not render or write the new project');
    assert.deepEqual(newNode, {id:node.id, type:node.type, images:[]});
    assert.equal(globalFunction(ctx, 'smartProjectImageRecoveries')(newNode).length, 0);
});

test('#543 return3: latest failure card and each original recovery have separate authority', async () => {
    const node = {id:'img', type:'smart-image', images:[]};
    const older = {task_id:'project_img_old', result_node_id:node.id, status:'failed', submission_unknown:true,
        error:'older recoverable error', completed_at:10};
    const recent = {...older, task_id:'project_img_recent', error:'recent recoverable error', completed_at:20};
    const latest = {taskId:'project_img_latest', error:'latest confirmed error', at:30};
    node.failedGenerationTasks = [latest];
    const {ctx, harness} = loadGenerationTasksModule({nodes:[node], canvasPayload:{format:'firefly-canvas-v1',
        project_id:'proj-1', revision:7, nodes:[node], history:[older, recent]}});
    const card = bindFailedImageCard(ctx, harness, node);
    const output = {url:'/recovered-old-original.png', kind:'image', output_id:'old-output'};
    const recovered = [];
    harness.fetchResponder = (url, options) => {
        assert.notEqual(options?.method, 'POST');
        const match = /\/(project_img_(?:old|recent))\?recover=([01])$/.exec(url);
        assert.ok(match, url);
        if(match[2] === '1'){
            recovered.push(match[1]);
            if(match[1] === older.task_id) return fakeResponse({data:{status:'succeeded', can_recover:false, result:{
                history_recorded:true, result_node_id:node.id, project_revision:8,
                final_node:{id:node.id, images:[output]}, image_items:[output],
            }}});
        }
        return fakeResponse({data:{status:'failed', submission_unknown:true, can_recover:true}});
    };
    globalFunction(ctx, 'resumeSmartPendingTasks')();
    await tick();
    assert.match(card().html, /generation-failed-error">latest confirmed error</);
    assert.doesNotMatch(card().html, /generation-failed-error">(?:older|recent) recoverable error</);
    card().click('[data-image-task-query]', older.task_id);
    await tick();
    assert.deepEqual(fromContext(node.images), [output], 'the older original can actually adopt its own result');
    assert.match(card().html, /\/recovered-old-original\.png/);
    assert.doesNotMatch(card().html, /generation-failed-panel|data-task-id="project_img_old"/);
    card().click('[data-image-task-query]', recent.task_id);
    await tick();
    assert.deepEqual(recovered, [older.task_id, recent.task_id]);
});

test('#543 return3: retry reads only the failure named by the current card', async () => {
    const latest = {taskId:'project_img_latest', error:'latest', at:30};
    const node = {id:'img', type:'smart-image', images:[], failedGenerationTasks:[{taskId:'project_img_old', at:10}, latest]};
    const {ctx, harness} = loadGenerationTasksModule({nodes:[node]});
    const card = bindFailedImageCard(ctx, harness, node);
    let confirmations = 0;
    ctx.ffDialog = {ask:async()=>{ confirmations++; return false; }};
    harness.fetchResponder = () => fakeResponse({data:{status:'failed', submission_unknown:true, can_recover:true,
        request_payload:{prompt:'p', result_node_id:node.id}}});
    const shown = card();
    shown.click('[data-image-task-retry]', latest.taskId);
    await tick();
    assert.deepEqual(harness.fetchLog.map(({url})=>url), [
        '/api/project-library/proj-1/image-generation-tasks/project_img_latest?recover=0',
    ]);
    assert.equal(confirmations, 1);
    node.failedGenerationTasks.push({taskId:'project_img_remote', at:40});
    shown.click('[data-image-task-retry]', latest.taskId);
    await tick();
    assert.equal(harness.fetchLog.length, 1, 'a stale button cannot retry a newer task');
    node.failedGenerationTasks.pop();
    assert.deepEqual(fromContext(node.failedGenerationTasks), [{taskId:'project_img_old', at:10}, latest]);
});

test('#639 R02 records the new failure on the canonical node even when the terminal broadcast replaced the polled node', async () => {
    const taskId = 'project_img_new_failure';
    const prior = {id:'result', type:'smart-image', images:[], resultDeleted:true, pendingTasks:[{taskId, kind:'image'}]};
    const canonical = {id:prior.id, type:prior.type, images:[], resultDeleted:true};
    const {ctx, harness} = loadGenerationTasksModule({nodes:[prior], canvasPayload:{format:'firefly-canvas-v1',
        project_id:'proj-1', revision:7, nodes:[prior], history:[]}});
    ctx.__terminalOwner = canonical;
    harness.fetchResponder = () => {
        evaluate(ctx, 'canvasState.nodes = canvas.nodes = [__terminalOwner]');
        return fakeResponse({data:{status:'failed', can_recover:false, error:'terminal refusal'}});
    };
    const settled = globalFunction(ctx, 'resumeSmartPendingNode')(prior);
    harness.advanceTimers();
    await settled;
    assert.equal(canonical.failedGenerationTasks?.[0]?.taskId, taskId);
    assert.equal(prior.failedGenerationTasks, undefined);
});

for(const mode of ['poll', 'reload', 'dispatching']) test(`#543 return2: ${mode} manual image recovery`, async () => {
    const taskId = 'project_img_original';
    const url = `/api/project-library/proj-1/image-generation-tasks/${taskId}`;
    const reload = mode === 'reload';
    const canRecover = mode !== 'dispatching';
    const node = {id:'img', type:'smart-image', images:[]};
    if(!reload) node.pendingTasks = [{taskId, kind:'image', count:1}];
    const history = {id:'h1', task_id:taskId, result_node_id:node.id, status:'failed', type:'online-image',
        bound_image_poll:true, submission_unknown:true, error:'paid, result unknown'};
    const {ctx, harness} = loadGenerationTasksModule({nodes:[node], canvasPayload:{format:'firefly-canvas-v1',
        project_id:'proj-1', revision:7, nodes:[node], history:reload ? [history] : []}});
    const card = bindFailedImageCard(ctx, harness, node);
    const confirmations = [];
    ctx.ffDialog = {ask:async ({message}) => { confirmations.push(message); return false; }};
    const failed = {status:'failed', error:history.error, bound_image_poll:true, submission_unknown:true,
        can_recover:canRecover, request_payload:{prompt:'original', result_node_id:node.id}, result:{
            history_recorded:true, history_record:history, result_node_id:node.id,
            final_node:{id:node.id, images:[]}, project_revision:7,
        }};
    const output = {url:'/archived.png', output_id:'out-1', kind:'image'};
    let queries = 0;
    harness.fetchResponder = (requestUrl, options) => {
        assert.notEqual(options?.method, 'POST');
        if(requestUrl === url || requestUrl === `${url}?recover=0`) return fakeResponse({data:failed});
        assert.equal(requestUrl, `${url}?recover=1`);
        if(++queries === 1) return fakeResponse({data:{...failed, recover:{status:'running'}}});
        return fakeResponse({data:{status:'succeeded', can_recover:false, result:{
            ...failed.result, history_record:{...history, status:'succeeded'}, project_revision:8,
            final_node:{id:node.id, images:[output]}, image_items:[output],
        }}});
    };
    if(reload){
        globalFunction(ctx, 'resumeSmartPendingTasks')();
        await tick();
        assert.deepEqual(harness.fetchLog.map(entry=>entry.url), [`${url}?recover=0`]);
    }else{
        const settled = globalFunction(ctx, 'resumeSmartPendingNode')(node);
        harness.advanceTimers();
        await settled;
        assert.equal(harness.fetchLog.length, 1);
    }
    assert.match(card().html, /generation-failed-panel/);
    assert.match(card().html, /smart\.submissionUnconfirmed/);
    assert.equal(card().html.includes('data-image-task-query'), canRecover);
    assert.equal(queries, 0, 'poll and reload must not query previously paid results');
    if(canRecover){
        card().click('[data-image-task-retry]');
        await tick();
        assert.deepEqual(confirmations, ['smart.retryUnknownChargeRecover']);
        confirmations.length = 0;
        const failedCard = card();
        failedCard.click('[data-image-task-query]');
        // The journal replaces the canvas object when applying a server broadcast.
        evaluate(ctx, 'canvas = {...canvas}');
        failedCard.click('[data-image-task-query]');
        await tick();
        assert.equal(queries, 1, 'double click emits one recovery GET');
        assert.equal(node.images.length, 0, 'running is not a completed result');
        assert.equal(harness.element('toast').textContent, 'smart.taskStillGenerating');
        card().click('[data-image-task-query]');
        await tick();
        assert.equal(queries, 2);
        assert.deepEqual(fromContext(node.images), [output]);
        assert.ok(!node.failedGenerationTasks?.length, 'paid result replaces the failure state');
    }
    assert.deepEqual(confirmations, [], 'manual query must not open paid confirmation');
    assert.equal(harness.fetchLog.filter(entry=>entry.options?.method === 'POST').length, 0);
});

test('#543: partial paid recovery keeps the remaining query, but an upstream diagnostic cannot grant it', async () => {
    const taskId = 'project_img_batch';
    const url = `/api/project-library/proj-1/image-generation-tasks/${taskId}`;
    const node = {id:'img', type:'smart-image', images:[], pendingTasks:[{taskId, kind:'image', count:2}]};
    const {ctx, harness} = loadGenerationTasksModule({nodes:[node]});
    const card = bindFailedImageCard(ctx, harness, node);
    const image = {url:'/partial.png', kind:'image', output_id:'partial'};
    const failed = {status:'failed', bound_image_poll:true, submission_unknown:true, can_recover:true,
        error:'task_id=upstream-diagnostic'};
    const result = {history_recorded:true, result_node_id:node.id, project_revision:8,
        final_node:{id:node.id, images:[image]}, image_items:[image]};
    let queries = 0;
    harness.fetchResponder = (requestUrl, options) => {
        assert.notEqual(options?.method, 'POST');
        if(requestUrl === url) return fakeResponse({data:failed});
        assert.equal(requestUrl, `${url}?recover=1`);
        return fakeResponse({data:{...failed, result, can_recover:++queries === 1,
            upstream_task_id:'upstream-diagnostic'}});
    };
    const settled = globalFunction(ctx, 'resumeSmartPendingNode')(node);
    harness.advanceTimers();
    await settled;
    card().click('[data-image-task-query]');
    await tick();
    assert.deepEqual(fromContext(node.images), [image]);
    assert.match(card().html, /\/partial\.png/);
    card().click('[data-image-task-query]');
    await tick();
    assert.deepEqual(fromContext(node.images), [image], 'canonical partial output is not duplicated');
    assert.doesNotMatch(card().html, /data-image-task-query/);
    assert.equal(queries, 2);
    assert.equal(harness.fetchLog.filter(entry=>entry.options?.method === 'POST').length, 0);
});

for(const partial of [false, true]) test(`#543 return5: a definitive retrieval failure preserves server detail (${partial ? 'partial' : 'empty'})`, async () => {
    const {ctx, harness, node} = imageHistoryFixture();
    const card = bindFailedImageCard(ctx, harness, node);
    const taskId = 'project_img_original_0';
    const url = `/api/project-library/proj-1/image-generation-tasks/${taskId}`;
    const error = partial ? '1/2 已写回画布' : '0/2 已写回画布';
    const history = {id:'h1', task_id:taskId, result_node_id:node.id, status:'failed',
        submission_unknown:false, error};
    const images = partial ? [{url:'/partial.png', kind:'image', output_id:'persisted'}] : [];
    const resume = globalFunction(ctx, 'resumeSmartPendingTasks');
    harness.fetchResponder = (requestUrl, options) => {
        assert.notEqual(options?.method, 'POST');
        if(requestUrl === `${url}?recover=0`) return fakeResponse({data:{status:'failed', submission_unknown:true, can_recover:true}});
        assert.equal(requestUrl, `${url}?recover=1`);
        if(!partial){
            evaluate(ctx, `canvas = {...canvas, revision:8, history:[${JSON.stringify(history)}]}`);
            resume();
        }
        return fakeResponse({data:{status:'failed', error, submission_unknown:false, can_recover:false,
            recover:{status:'failed', error:'provider failed'}, result:{image_items:images, final_node:{id:node.id, images},
                result_node_id:node.id, project_revision:8, history_recorded:true, history_record:history}}});
    };
    resume();
    await tick();
    card().click('[data-image-task-query]');
    await tick();
    if(partial){
        assert.match(card().html, /\/partial\.png/);
        assert.equal(harness.element('toast').textContent, error);
    }else{
        assert.match(card().html, /generation-failed-panel/);
        evaluate(ctx, `canvas = {...canvas, revision:9, history:[${JSON.stringify(history)}]}`);
        resume();
        await tick();
        assert.match(card().html, /generation-failed-panel/);
        assert.match(card().html, /0\/2 已写回画布/);
        assert.match(card().html, /data-image-task-retry="img"/);
        globalFunction(ctx, 'clearSmartFailedGenerationTasks')(node);
        assert.doesNotMatch(card().html, /generation-failed-panel/);
    }
    assert.doesNotMatch(card().html, /data-image-task-query/);
    assert.deepEqual(harness.fetchLog.map(entry=>entry.url), [`${url}?recover=0`, `${url}?recover=1`]);
});

for(const [reason, safe, evidence] of [
    ['服务商请求失败：HTTP 500：{"error":{"message":"secret-fixture https://private.invalid/run"}}', 'smart.confirmedImageProviderError'],
    ['本机桩 图片接口返回非 JSON 响应（状态 200）：secret-fixture https://private.invalid/run', 'smart.confirmedImageInvalidResponse'],
    ['生图接口没有返回图片数据', 'smart.confirmedImageEmptyResponse'],
    ['HTTP 402：{"message":"余额不足 secret-fixture"}', '服务商额度用尽。smart.imageFailureHintQuota',
        {failure:{code:'QUOTA_EXHAUSTED', message:'服务商额度用尽', hint:'请充值或更换服务商。'}}],
    ['生图任务失败：secret-fixture https://private.invalid/run', 'smart.confirmedImageProviderError',
        {submission_unknown:false, bound_image_poll:true, upstream_task_id:'provider-closed'}],
]) test(`#607: reload a confirmed image failure without exposing the provider response (${reason.split('：')[0]})`, async () => {
    const taskId = 'project_img_confirmed';
    const node = {id:'img', type:'smart-image', images:[]};
    const history = [{id:'generation-confirmed', type:'online-image', task_id:taskId,
        result_node_id:node.id, status:'failed', outputs:[], completed_at:800, error:reason, ...evidence}];
    const {ctx, harness} = loadGenerationTasksModule({nodes:[node], canvasPayload:{format:'firefly-canvas-v1',
        project_id:'proj-1', revision:7, nodes:[node], history}});
    const card = bindFailedImageCard(ctx, harness, node);
    globalFunction(ctx, 'resumeSmartPendingTasks')();
    await tick();
    const {html} = card();
    assert.match(html, /generation-failed-panel/);
    assert.ok(html.includes(safe), html);
    assert.match(html, /smart\.confirmedImageNoResult/);
    assert.match(html, /class="generation-failed-manual-url" data-image-task-url=/);
    assert.doesNotMatch(html, /secret-fixture|private\.invalid|data-image-task-query/);
    assert.equal(harness.fetchLog.length, 0, 'durable confirmed history needs no upstream or status request to display');
});

test('#607: known failure retries only the selected original after confirmation', async () => {
    const node = {id:'img', type:'smart-image', images:[], failedGenerationTasks:[
        {taskId:'project_img_confirmed', error:'provider failed'}]};
    const payload = {result_node_id:'img', prompt:'original'};
    const {ctx, harness} = loadGenerationTasksModule({nodes:[node]});
    const url = '/api/project-library/proj-1/image-generation-tasks/project_img_confirmed';
    let consent = false;
    let confirmations = 0;
    ctx.ffDialog = {ask: async ({message, confirmText, danger}) => {
        assert.equal(message, 'smart.retryConfirmedImageCharge');
        assert.equal(confirmText, 'smart.retryUnknownConfirm');
        assert.equal(danger, true);
        confirmations++;
        return consent;
    }};
    harness.fetchResponder = (requestUrl, options) => {
        if(requestUrl === `${url}?recover=0`) return fakeResponse({data:{status:'failed', request_payload:payload}});
        assert.equal(requestUrl, `${url}/retry`);
        assert.equal(options.method, 'POST');
        throw new Error('response lost');
    };
    const retry = globalFunction(ctx, 'retryFailedGeneration');
    await retry(node.id, 'project_img_confirmed');
    assert.equal(confirmations, 1);
    assert.equal(harness.fetchLog.filter(entry => entry.options?.method === 'POST').length, 0);
    consent = true;
    await Promise.all([retry(node.id, 'project_img_confirmed'), retry(node.id, 'project_img_confirmed')]);
    assert.equal(confirmations, 2);
    assert.deepEqual(harness.fetchLog.filter(entry => entry.options?.method === 'POST').map(entry => entry.url), [`${url}/retry`]);
});

// #720 S2（用户裁定）：已扣费取不回、用量没显示退回的两种卡片，确认框要说清「会再扣一次」，按钮同一说法（#752）；
// 其余失败沿用 #607 的通用确认和原按钮。取消零提交，确定后只提交一次原快照。
for(const [code, message, button] of [
    ['CHARGE_UNCERTAIN', 'smart.retryPossiblyCharged', 'smart.retryPossiblyChargedConfirm'],
    ['RESULT_EXPIRED', 'smart.retryPossiblyCharged', 'smart.retryPossiblyChargedConfirm'],
    ['UNKNOWN', 'smart.retryConfirmedImageCharge', 'smart.retryUnknownConfirm'],
    ['', 'smart.retryConfirmedImageCharge', 'smart.retryUnknownConfirm'],
]) test(`#720 S2: card retry of a ${code || 'plain'} failure asks ${message} before one POST`, async () => {
    const taskId = 'project_img_s2';
    const node = {id:'img', type:'smart-image', images:[], failedGenerationTasks:[{taskId, error:'failed'}]};
    const payload = {result_node_id:'img', prompt:'original'};
    const {ctx, harness} = loadGenerationTasksModule({nodes:[node]});
    const url = `/api/project-library/proj-1/image-generation-tasks/${taskId}`;
    const asked = [];
    let consent = false;
    ctx.ffDialog = {ask: async options => {
        asked.push(options.message);
        assert.equal(options.confirmText, button);
        return consent;
    }};
    harness.fetchResponder = (requestUrl, options) => {
        if(requestUrl === `${url}?recover=0`) return fakeResponse({data:{status:'failed', can_recover:false,
            submission_unknown:false, upstream_task_id:'ff-s2', bound_image_poll:true, request_payload:payload,
            result:{history_record:{status:'failed', outputs:[], ...(code ? {failure:{code, message:'m', hint:''}} : {})}}}});
        assert.equal(requestUrl, `${url}/retry`, 'only the original is replayed, without acknowledging an unknown submission');
        assert.equal(options.method, 'POST');
        throw new Error('response lost');
    };
    const posts = () => harness.fetchLog.filter(entry => entry.options?.method === 'POST').map(entry => entry.url);
    const retry = globalFunction(ctx, 'retryFailedGeneration');
    await retry(node.id, taskId);
    assert.deepEqual(asked, [message]);
    assert.deepEqual(harness.fetchLog.map(entry => entry.url), [`${url}?recover=0`], 'cancel sends no request after the read-only lookup');
    consent = true;
    await retry(node.id, taskId);
    assert.deepEqual(asked, [message, message]);
    assert.deepEqual(posts(), [`${url}/retry`]);
});

test('#438/#550: retry uses the registered request, even if the current graph has unsaved media', async () => {
    const failed = {taskId:'project_img_original', error:'provider failed'};
    const node = {id:'img', type:'smart-image', failedGenerationTasks:[failed],
        images:[{url:'blob:unsaved-now', name:'unsaved-now.png', kind:'image'}]};
    const original = {result_node_id:'img', prompt:'原提示词', size:'768x1024', n:2,
        reference_asset_ids:['original-saved-asset']};
    const {ctx, harness} = loadGenerationTasksModule({nodes:[node]});
    const url = '/api/project-library/proj-1/image-generation-tasks/project_img_original';
    ctx.ffDialog = {ask: async ({message}) => {
        assert.equal(message, 'smart.retryConfirmedImageCharge');
        return true;
    }};
    let posts = 0;
    harness.fetchResponder = (requestUrl, options) => {
        if(requestUrl === `${url}?recover=0`) return fakeResponse({data:{status:'failed', request_payload:original}});
        if(requestUrl === `${url}/retry`){
            assert.equal(options.method, 'POST');
            assert.equal(options.body, undefined, '服务端重放原快照，不用当前节点重建请求');
            if(++posts === 1) throw new Error('retry response lost');
            return fakeResponse({data:{task_id:'project_img_retry', idempotency_key:'retry:project_img_original'}});
        }
        assert.equal(requestUrl, '/api/project-library/proj-1/image-generation-tasks/project_img_retry');
        return fakeResponse({data:{status:'succeeded', result:{}}});
    };
    const retry = globalFunction(ctx, 'retryFailedGeneration');
    await Promise.all([retry('img'), retry('img')]);
    assert.equal(posts, 1, '重试在途时连点不重复发送');
    assert.deepEqual(fromContext(node.failedGenerationTasks), [failed], '未收到确认时保留失败卡片');
    const settled = retry('img');
    await tick();
    assert.equal(posts, 2);
    assert.equal(node.failedGenerationTasks.length, 0);
    assert.equal(node.pendingTasks[0].taskId, 'project_img_retry');
    assert.equal(node.pendingTasks[0].count, 2);
    assert.equal(node.pendingTasks[0].prompt, '原提示词');
    assert.equal(node.pendingTasks[0].idempotencyKey, 'retry:project_img_original');
    harness.advanceTimers();
    await tick();
    await settled;
    assert.equal(node.pendingTasks, undefined);
    assert.deepEqual(harness.fetchLog.map(entry => entry.url), [
        `${url}?recover=0`, `${url}/retry`, `${url}?recover=0`, `${url}/retry`,
        '/api/project-library/proj-1/image-generation-tasks/project_img_retry'
    ], 'retry must not resolve the live graph, check its media or submit a fresh generation');
});

for(const mode of ['decline', 'confirm', 'status-unavailable']) test(`#543: unknown paid retry ${mode}`, async () => {
    const taskId = 'project_img_unknown';
    const failed = {taskId, error:'可能已扣费'};
    const payload = {result_node_id:'img', prompt:'original'};
    const node = {id:'img', type:'smart-image', failedGenerationTasks:[failed],
        generationSubmissions:[{idempotencyKey:'existing', requestPayload:payload}]};
    const {ctx, harness} = loadGenerationTasksModule({nodes:[node]});
    const url = `/api/project-library/proj-1/image-generation-tasks/${taskId}`;
    let confirmations = 0;
    ctx.ffDialog = {ask: async ({activation, message, confirmText, cancelText, danger}) => {
        assert.equal(activation, 'background');
        assert.equal(message, 'smart.retryUnknownCharge');
        assert.equal(confirmText, 'smart.retryUnknownConfirm');
        assert.equal(cancelText, 'common.cancel');
        assert.equal(danger, true);
        confirmations++;
        return mode === 'confirm';
    }};
    harness.fetchResponder = (requestUrl, options) => {
        if(requestUrl === `${url}?recover=0`){
            if(mode === 'status-unavailable') return fakeResponse({ok:false, status:503});
            return fakeResponse({data:{status:'failed', submission_unknown:true, upstream_task_id:'original',
                request_payload:payload, result:{}}});
        }
        assert.equal(requestUrl, `${url}/retry?acknowledge_possible_charge=true`);
        assert.equal(options.method, 'POST');
        throw new Error('response lost');
    };
    const settled = globalFunction(ctx, 'retryFailedGeneration')('img');
    for(let i = 0; i < 8; i++){ await tick(); harness.advanceTimers(); }
    await settled;
    assert.equal(confirmations, mode === 'status-unavailable' ? 0 : 1);
    assert.deepEqual(harness.fetchLog.filter(entry => entry.options?.method === 'POST').map(entry => entry.url),
        mode === 'confirm' ? [`${url}/retry?acknowledge_possible_charge=true`] : []);
    assert.deepEqual(fromContext(node.failedGenerationTasks), [failed]);
});

test('retryFailedGeneration: 先取回归档，旧提交需要单独的计费确认入口', async () => {
    // ---- 路径 1：服务端已归档成功输出 → 直接取回，零 POST ----
    {
        const node = { id: 'img-1', type: 'smart-image', failedGenerationTasks: [{ taskId: 'project_img_1', error: 'boom' }] };
        const nodes = [node];
        const { ctx, harness, calls } = loadGenerationTasksModule({ nodes });
        harness.fetchResponder = (url) => {
            assert.equal(url, '/api/project-library/proj-1/image-generation-tasks/project_img_1?recover=0');
            return fakeResponse({ data: { status: 'failed', result: { history_record: { outputs: [{ asset_id: 'a1', kind: 'image' }] } } } });
        };
        await globalFunction(ctx, 'retryFailedGeneration')('img-1');
        assert.equal(harness.fetchLog.length, 1, '取回路径只发一次 GET，零 POST（不重复计费）');
        assert.deepEqual(fromContext(node.failedGenerationTasks), [], '取回成功后失败清单清空');
        assert.equal(node.images.length, 1);
        assert.equal(node.images[0].url, '/api/project-library/proj-1/media/a1', 'media url 按 projectId 构造');
        assert.equal(node.images[0].name, 'output-1.png', '归档输出无名时按序生成 output-N.png');
        assert.equal(node.images[0].kind, 'image');
        assert.equal(node.images[0].generatedResult, true);
        assert.equal(node.title, 'Image', '终态清理：单图节点标题');
        assert.equal(node.running, false);
        assert.equal(node.outputKind, 'image');
        assert.equal(node._retryInFlight, false, '防连点标志在 finally 清除');
        assert.ok(calls.some(c => c === 'edgeReveal:img-1'), '取回的图触发 edge reveal');
    }
    // #576：一个任务失败不等于授权提交另一个未经确认的旧标记。
    {
        const node = {
            id: 'img-2', type: 'smart-image',
            failedGenerationTasks: [{ taskId: 'project_img_1', error: 'boom' }],
            generationSubmissions: [{ idempotencyKey: 'k-old', requestPayload: { prompt: 'p', n: 1 }, count: 1, prompt: 'p', createdAt: 1 }],
        };
        const nodes = [node];
        const { ctx, harness } = loadGenerationTasksModule({ nodes });
        harness.fetchResponder = (url, options) => {
            if (url === '/api/project-library/proj-1/image-generation-tasks/project_img_1?recover=0') {
                return fakeResponse({ data: { status: 'failed', result: {} } });
            }
            if (url.includes('/by-idempotency?')) return fakeResponse({ok:false, status:404});
            if (url === '/api/project-library/proj-1/image-generation-tasks') {
                const body = JSON.parse(options.body);
                return fakeResponse({ data: { task_id: 'project_img_2', idempotency_key: body.idempotency_key, route: { provider_id: 'p1', model: 'm1' } } });
            }
            if (url === '/api/project-library/proj-1/image-generation-tasks/project_img_2') {
                return fakeResponse({ data: { status: 'succeeded', result: {} } });
            }
            throw new Error('unexpected url ' + url);
        };
        await globalFunction(ctx, 'retryFailedGeneration')('img-2');
        assert.equal(harness.fetchLog.filter(entry => entry.options?.method === 'POST').length, 0);
        let confirmations = 0;
        ctx.ffDialog = {ask:async () => { confirmations++; return true; }};
        const resolve = globalFunction(ctx, 'resolveSavedImageSubmission');
        const settled = resolve('img-2', 'k-old', 'retry');
        await resolve('img-2', 'k-old', 'retry');
        await tick();
        const postEntry = harness.fetchLog.find(f => f.url === '/api/project-library/proj-1/image-generation-tasks' && f.options.method === 'POST');
        assert.ok(postEntry, '重新生成发了 POST');
        assert.equal(confirmations, 1);
        const body = JSON.parse(postEntry.options.body);
        assert.match(body.idempotency_key, /^browser:proj-1:/);
        assert.equal(harness.fetchLog.filter(entry => entry.options?.method === 'POST').length, 1);
        assert.notEqual(body.idempotency_key, 'k-old');
        assert.equal(body.result_node_id, 'img-2');
        assert.equal(body.prompt, 'p');
        assert.equal(node.failedGenerationTasks[0].taskId, 'project_img_1', '旧失败属于另一笔任务');
        // 此刻 pending 任务已进节点、轮询在等 2000ms 受控定时器。
        assert.equal(node.pendingTasks.length, 1);
        assert.equal(node.pendingTasks[0].taskId, 'project_img_2');
        assert.equal(node.pendingTasks[0].idempotencyKey, body.idempotency_key);
        // 放行轮询（2000ms）→ 成功终态；retryFailedGeneration 在轮询结束后才 settle。
        harness.advanceTimers();
        await tick();
        await tick();
        await settled;
        assert.equal(node.pendingTasks, undefined, '任务完成后删除 pendingTasks');
        assert.equal(node.running, false);
        // 旧的失败提交标记已被清除（resumeSmartGenerationSubmission 成功后 clear）。
        assert.equal(node.generationSubmissions, undefined, '提交成功后 generationSubmissions 清空');
        // 防连点：重试在途时第二次调用直接返回。
        node.failedGenerationTasks = [{ taskId: 'project_img_9', error: 'boom' }];
        node._retryInFlight = true;
        harness.fetchLog.length = 0;
        await globalFunction(ctx, 'retryFailedGeneration')('img-2');
        assert.equal(harness.fetchLog.length, 0, '_retryInFlight 时不重复提交');
    }
});

test('pollSmartCanvasTask: terminal state transitions (cancelled/failed+recover/failed-bare/timeout/succeeded)', async () => {
    const cases = [
        {
            name: 'cancelled（用户主动停止）→ generationCancelled + providerFailure + cancelledByUser=true（stop≠error 中性终态标记）',
            task: { status: 'cancelled', error: '任务已取消', cancelled_by_user: true, result: {} },
            expect: (e) => e.generationCancelled === true && e.providerFailure === true && e.cancelledByUser === true && e.message === '任务已取消',
        },
        {
            name: 'cancelled（服务端 shutdown，无用户标记）→ cancelledByUser=false（仍按服务商失败终态，不能当网络错误重试）',
            task: { status: 'cancelled', error: '应用关闭，生成任务已明确终止', result: {} },
            expect: (e) => e.generationCancelled === true && e.providerFailure === true && e.cancelledByUser === false && e.message === '应用关闭，生成任务已明确终止',
        },
        {
            name: 'failed + upstream_task_id → ImageTaskRecoverSignal（失败取回信息）',
            task: { status: 'failed', upstream_task_id: 'up-1', provider_id: 'p1', kind: 'image', error: 'gen failed', result: {} },
            expect: (e) => e.imageTaskRecover === true && e.recoverTaskId === 'up-1' && e.taskId === 'project_img_X' && e.providerId === 'p1' && e.providerFailure === true && e.message === 'gen failed',
            expectFailLog: { taskId: 'project_img_X', error: 'gen failed' },
        },
        {
            name: 'failed 无 upstream → 普通 Error + providerFailure，且 failSmartPendingHistoryLog 落账',
            task: { status: 'failed', error: 'gen failed', result: {} },
            expect: (e) => e.imageTaskRecover === undefined && e.providerFailure === true && e.message === 'gen failed',
            expectFailLog: { taskId: 'project_img_X', error: 'gen failed' },
        },
        {
            name: 'timeout → generationTimedOut + providerFailure（#41 任务级硬超时是终态）',
            task: { status: 'timeout', error: 'timed out', result: {} },
            expect: (e) => e.generationTimedOut === true && e.providerFailure === true && e.message === 'timed out',
            expectFailLog: { taskId: 'project_img_X', error: 'timed out' },
        },
    ];
    for (const c of cases) {
        test(c.name, async () => {
            const { ctx, harness } = loadGenerationTasksModule();
            harness.fetchResponder = (url) => {
                assert.equal(url, '/api/project-library/proj-1/image-generation-tasks/project_img_X');
                return fakeResponse({ data: c.task });
            };
            const poll = globalFunction(ctx, 'pollSmartCanvasTask');
            const p = poll('project_img_X');
            const settled = assert.rejects(p, (e) => c.expect(e));
            harness.advanceTimers();  // 放行 2000ms 轮询间隔
            await tick();
            await tick();
            await settled;
            assert.equal(harness.fetchLog.length, 1, '终态只查一次');
            if (c.expectFailLog) {
                assert.equal(harness.failHistoryCalls.length, 1);
                assert.deepEqual(harness.failHistoryCalls[0], c.expectFailLog);
            } else {
                assert.equal(harness.failHistoryCalls.length, 0, 'cancelled 不落 fail 账');
            }
            assert.equal(evaluate(ctx, 'activeSmartTaskPolls.size'), 0, 'settled 后轮询去重 Map 清空');
        });
    }
    // succeeded：解析到 result，absorb 无 history_recorded 时是 no-op。
    test('succeeded → 返回 result，轮询 Map 清空', async () => {
        const { ctx, harness } = loadGenerationTasksModule();
        harness.fetchResponder = () => fakeResponse({ data: { status: 'succeeded', result: {} } });
        const poll = globalFunction(ctx, 'pollSmartCanvasTask');
        const p = poll('project_img_X');
        harness.advanceTimers();
        await tick();
        await tick();
        const result = await p;  // succeeded 永不 reject，直接 await
        assert.deepEqual(result, {});
        assert.equal(evaluate(ctx, 'activeSmartTaskPolls.size'), 0);
    });
});

for (const missingStatus of ['not_sent', 'failed']) test(`#641 ${missingStatus}: a partial image task settles in one poll and keeps its saved result`, async () => {
    const taskId = 'project_img_partial';
    const image = {url:'/api/project-library/proj-1/media/asset-ok', kind:'image', output_id:'output-ok'};
    const node = {id:'partial-node', type:'smart-image', running:true, pending:2, images:[], pendingTasks:[{taskId,count:2}]};
    const record = {id:'generation-partial', type:'online-image', status:'partial_failed', task_id:taskId,
        result_node_id:node.id, partial_generation:true, outputs:[image], retry_missing_count:1, candidate_outcomes:[
            {candidate_index:0, status:missingStatus, reason:'Rejected locally', possible_charge:false, retry_eligible:true, output_ids:[]},
            {candidate_index:1, status:'succeeded', possible_charge:false, retry_eligible:false, output_ids:['output-ok']},
        ]};
    const {ctx, harness} = loadGenerationTasksModule({nodes:[node]});
    harness.fetchResponder = () => fakeResponse({data:{status:'partial_failed', kind:'image', result:{
        history_recorded:true, history_record:record, result_node_id:node.id,
        final_node:{id:node.id, images:[image], pending:0, running:false},
    }}});
    let settled = false;
    const resumed = globalFunction(ctx, 'resumeSmartPendingNode')(node);
    resumed.then(() => { settled = true; }, () => { settled = true; });
    harness.advanceTimers();
    await tick();
    assert.ok(settled, 'a partial result is terminal, not another poll');
    await resumed;
    assert.equal(harness.fetchLog.length, 1);
    assert.equal(node.pending, 0);
    assert.equal(node.running, false);
    assert.equal(node.failedGenerationTasks, undefined);
    assert.equal(harness.failHistoryCalls.length, 0);
    assert.deepEqual(node.images, [image]);
    assert.deepEqual(fromContext(evaluate(ctx, 'canvas.history')), [record]);
});

function partial641Setup(unknown=false){
    const taskId = 'project_img_partial';
    const kept = {kind:'image', url:'/api/project-library/proj-1/media/shared', output_id:'kept', candidate_index:1};
    const node = {id:'result', images:[kept]};
    const record = {id:'partial', type:'online-image', task_id:taskId, result_node_id:node.id,
        status:unknown ? 'failed' : 'partial_failed', submission_unknown:unknown,
        partial_generation:true, request_payload:{n:2}, outputs:[kept], ...(unknown ? {} : {
            retry_missing_count:1, candidate_outcomes:[
                {candidate_index:0, status:'not_sent', reason:'Skipped before dispatch', possible_charge:false, retry_eligible:true, output_ids:[]},
                {candidate_index:1, status:'succeeded', possible_charge:false, retry_eligible:false, output_ids:['kept']}
            ]
        })};
    const {ctx, harness} = loadGenerationTasksModule({nodes:[node]});
    ctx.partial641Record = record;
    evaluate(ctx, 'canvas.history = [partial641Record]');
    return {ctx,harness,taskId,node,record,kept};
}

test('#641 confirmed remainder sends one original retry and keeps both occurrence positions on reopen', async () => {
    const {ctx,harness,taskId,node,record,kept} = partial641Setup();
    const describe = globalFunction(ctx, 'smartPartialBatch');
    const action = globalFunction(ctx, 'actOnSmartPartialBatch');
    const retry = {...kept, output_id:'added', candidate_index:0};
    const childId = 'project_img_retry';
    const retryKey = `retry:${taskId}`;
    const child = {id:'retry-history', type:'online-image', status:'succeeded', task_id:childId,
        result_node_id:node.id, idempotency_key:retryKey, outputs:[retry]};
    let accept;
    let dialogs = 0;
    ctx.window.ffDialog = {ask:() => { dialogs++; return new Promise(resolve => {accept = resolve;}); }};
    const requests = [];
    harness.fetchResponder = (url, options={}) => {
        requests.push([url, options.method || 'GET']);
        return url.endsWith('/retry')
            ? fakeResponse({data:{status:'succeeded', task_id:childId, idempotency_key:retryKey}})
            : fakeResponse({data:{status:'succeeded', result:{history_recorded:true, history_record:child,
                result_node_id:node.id, final_node:{id:node.id, images:[retry,kept], pending:0}}}});
    };
    assert.deepEqual(fromContext(describe(node).slots.map(slot => slot.imageIndex)), [-1,0]);
    const first = action(node.id,taskId,'retry');
    await action(node.id,taskId,'retry');
    assert.equal(dialogs, 1);
    assert.deepEqual(requests, []);
    accept(true);
    await tick();
    harness.advanceTimers();
    await first;
    assert.deepEqual(requests, [
        [`/api/project-library/proj-1/image-generation-tasks/${taskId}/retry`, 'POST'],
        [`/api/project-library/proj-1/image-generation-tasks/${childId}`, 'GET'],
    ]);
    assert.deepEqual(fromContext(node.images), [retry, kept]);
    assert.equal(describe(node).retryCount, 0);
    assert.deepEqual(fromContext(describe(node).slots.map(slot => slot.imageIndex)), [0,1]);
    const reopened = loadGenerationTasksModule({nodes:[node]}).ctx;
    reopened.histories641 = [child,record];
    evaluate(reopened, 'canvas.history = histories641');
    const result = globalFunction(reopened, 'smartPartialBatch')(node);
    assert.deepEqual(fromContext(result.slots.map(slot => slot.imageIndex)), [0,1]);
    assert.equal(result.retryCount, 0);
});

test('#641 possibly charged remainder never offers or sends a retry; abandonment keeps receipt and image', async () => {
    const {ctx,harness,taskId,node,record,kept} = partial641Setup(true);
    const action = globalFunction(ctx, 'actOnSmartPartialBatch');
    const describe = globalFunction(ctx, 'smartPartialBatch');
    assert.equal(describe(node).retryCount, 0);
    let prompts = 0;
    ctx.window.ffDialog = {ask:async () => { prompts++; return true; }};
    await action(node.id, taskId, 'retry');
    assert.equal(prompts, 0);
    await action(node.id, taskId, 'abandon');
    assert.equal(prompts, 1);
    assert.equal(describe(node).abandoned, true);
    assert.deepEqual(fromContext(evaluate(ctx, 'canvas.history')), [record]);
    assert.deepEqual(fromContext(node.images), [kept]);
    assert.equal(harness.fetchLog.length, 0);
});

// #237 停止语义精修（stop≠error、即时响应、partial 成品保留）：
// 用户主动停止后，轮询拿到 cancelled 终态快照（final_node + 含 partial outputs 的
// 取消历史 + cancelled_by_user 标记）——resumeSmartPendingNode 必须走中性终态：
// 不走服务商失败「失败/重试」UI（failedGenerationTasks）、不落 fail 账、
// partial 成品经 final_node 保留在节点上、pending 全部清理。
test('resumeSmartPendingNode: 用户主动 stop 是中性终态（stop≠error）——无失败 UI、无 fail 账、partial 成品保留', async () => {
    const node = {
        id: 'img-cancel-1',
        type: 'smart-image',
        running: true,
        pendingTasks: [{ taskId: 'project_img_cancel_1', count: 2 }],
        pending: 2,
        images: [],
        w: 1024,
        h: 1024,
    };
    const nodes = [node];
    const partialItem = { url: '/api/project-library/proj-1/media/asset-1', kind: 'image', name: 'partial-1.png' };
    const cancelledRecord = {
        id: 'generation-cancel-1',
        task_id: 'project_img_cancel_1',
        status: 'cancelled',
        error: '任务已取消',
        result_node_id: 'img-cancel-1',
        outputs: [partialItem],
    };
    const { ctx, harness } = loadGenerationTasksModule({ nodes });
    harness.fetchResponder = (url) => {
        assert.equal(url, '/api/project-library/proj-1/image-generation-tasks/project_img_cancel_1');
        return fakeResponse({ data: {
            status: 'cancelled',
            error: '任务已取消',
            cancelled_by_user: true,
            result: {
                history_recorded: true,
                history_record: cancelledRecord,
                project_id: 'proj-1',
                project_revision: 8,
                registered_revision: 7,
                result_node_id: 'img-cancel-1',
                final_node: { id: 'img-cancel-1', images: [partialItem], pendingTasks: [], pending: 0, running: false },
            },
        }});
    };
    const resume = globalFunction(ctx, 'resumeSmartPendingNode');
    let resumeSettled = false;
    const p = resume(node);
    p.then(() => { resumeSettled = true; }, () => { resumeSettled = true; });
    // 假时钟需要多轮放行（resume 内部可能链式调度多个 sleep）；有界泵避免死等
    for (let i = 0; i < 20 && !resumeSettled; i++) {
        harness.advanceTimers();
        await tick();
    }
    assert.ok(resumeSettled, 'resumeSmartPendingNode 在 20 轮假时钟内应落定');
    await p;
    await tick();

    assert.equal(node.pendingTasks, undefined, '该任务已从 pendingTasks 移除（节点不再「生成中」）');
    assert.equal(node.pending, 0);
    assert.equal(node.running, false);
    assert.equal(node.failedGenerationTasks, undefined, 'stop≠error：用户主动停止不登记「失败/重试」UI');
    assert.equal(harness.failHistoryCalls.length, 0, 'cancelled 不落 fail 账');
    assert.deepEqual(node.images, [partialItem], 'partial 成品经 final_node 写回保留');
    const history = fromContext(evaluate(ctx, 'canvas.history'));
    const record = history.find(r => String(r?.task_id || '') === 'project_img_cancel_1');
    assert.ok(record, '取消终态记录已进画布历史');
    assert.equal(record.status, 'cancelled');
    assert.equal(record.error, '任务已取消', '取消文案中性（interrupted vs error）');
    assert.deepEqual(record.outputs, [partialItem], 'partial 成品不被覆盖清除');
});

test('resumeSmartPendingNode: 服务端 shutdown 取消（无用户标记）仍走服务商失败终态', async () => {
    const node = {
        id: 'img-cancel-2',
        type: 'smart-image',
        running: true,
        pendingTasks: [{ taskId: 'project_img_cancel_2', count: 1 }],
        pending: 1,
        images: [],
    };
    const nodes = [node];
    const { ctx, harness } = loadGenerationTasksModule({ nodes });
    harness.fetchResponder = () => fakeResponse({ data: {
        status: 'cancelled',
        error: '应用关闭，生成任务已明确终止',
        result: { history_recorded: false },
    }});
    const resume = globalFunction(ctx, 'resumeSmartPendingNode');
    const p = resume(node);
    harness.advanceTimers();
    await p;
    await tick();
    // 非用户停止：保留旧语义——登记 failedGenerationTasks 让节点出现「重试」入口，
    // pending 仍被清理（不能永远「生成中」）。
    assert.ok(Array.isArray(node.failedGenerationTasks) && node.failedGenerationTasks.length === 1,
        'shutdown 取消仍登记失败任务（可重试入口）');
    assert.equal(node.failedGenerationTasks[0].taskId, 'project_img_cancel_2');
    assert.equal(node.pendingTasks, undefined);
    assert.equal(node.running, false);
});
