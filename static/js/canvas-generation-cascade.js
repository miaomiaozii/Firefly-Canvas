// 画布级联与循环生成调度：生成输出项、下游目标解析、并行上限与停止请求（从 smart-canvas.js 抽离，#154）。
// invariant: classic script，按 HTML 顺序先于 smart-canvas.js 加载；本文件顶层只有声明，
// 初始化器只取空容器或字面量，不读其他模块的状态。函数声明整体提升，实际调用都发生在
// 主脚本初始化之后。跨模块可变状态一律走 canvasState（window.canvasState），不要引用裸 nodes/selectedId。

let smartCascadeSilentSelection = false;

let smartRunStateToken = 0;

const smartNodeRunTokens = new Map();

function nextOutputPositionForSource(sourceNode, pendingBox, options={}){
    const sourceRect = canvasCore.nodeRect(sourceNode);
    const x = (sourceRect.x || 0) + sourceRect.width + 80;
    const gap = 28;
    const outputs = outgoingConnectionsFor(sourceNode, ['input','flow'])
        .map(conn => canvasState.nodes.find(n => n.id === conn.to))
        .filter(n => isSmartImageNode(n))
        .map(n => canvasCore.nodeRect(n))
        .filter(rect => Math.abs((rect.x || 0) - x) < Math.max(320, (pendingBox?.w || 260) + 120))
        .sort((a, b) => (a.y || 0) - (b.y || 0));
    if(!outputs.length) return {x, y:sourceRect.y || 0};
    let y = sourceRect.y || 0;
    for(const rect of outputs){
        const bottom = (rect.y || 0) + (rect.height || 0) + gap;
        if(y < bottom) y = bottom;
    }
    return {x, y};
}

function createPendingOutputFromSource(sourceNode, expectedCount, meta, options={}){
    const pendingBox = pendingBoxSize(expectedCount, {sourceNode, refs:options.refs || meta?.promptRefs || []});
    const pos = nextOutputPositionForSource(sourceNode, pendingBox);
    const output = canvasCore.smartNewNodeOwnership({
        id:uid('smart'),
        type:NODE_TYPE_IMAGE,
        x:pos.x,
        y:pos.y,
        title:'Image',
        images:[],
        pending:Math.max(1, Number(expectedCount) || 1),
        _batchTotal:Math.max(1, Number(expectedCount) || 1),
        runStartedAt:nowMs(),
        runTimerHidden:false,
        w:pendingBox.w,
        h:pendingBox.h,
        scale:canvasCore.MEDIA_NODE_DEFAULT_SCALE
    });
    output._selectAfterRunId = options.selectOutput ? output.id : sourceNode.id;
    canvasState.nodes.push(output);
    if(options.connectSource === false) addConnection(sourceNode.id, output.id, 'flow');
    else connectInputNode(sourceNode.id, output.id);
    canvasCore.attachRunMeta(output, options.stripInputMeta ? stripRunInputMeta(meta) : meta);
    canvasState.selectedId = sourceNode.id;
    canvasState.selectedImage = {nodeId:'', index:-1};
    return output;
}

function loopOutputSlotsForRoot(rootNode){
    if(!rootNode?.id) return [];
    return downstreamNodesForId(rootNode.id)
        .filter(n => isSmartImageNode(n) && !isHistoryGroupNode(n))
        .sort((a, b) => {
            const ax = Number(a.x) || 0, bx = Number(b.x) || 0;
            if(ax !== bx) return ax - bx;
            return (Number(a.y) || 0) - (Number(b.y) || 0);
        });
}

function loopOutputSlotForRound(rootNode, loopNode, roundIndex, slotIndex){
    if(!rootNode?.id) return null;
    const candidates = loopOutputSlotsForRoot(rootNode)
        .filter(node => node.sourceNodeId === rootNode.id)
        .filter(node => !loopNode?.id || !node.loopSourceId || node.loopSourceId === loopNode.id);
    const untagged = candidates.filter(node => !Number.isFinite(Number(node.loopRoundIndex)) && !Number.isFinite(Number(node.loopSlotIndex)));
    return candidates.find(node => Number(node.loopRoundIndex) === Number(roundIndex))
        || candidates.find(node => Number(node.loopSlotIndex) === Number(slotIndex))
        || untagged[Math.max(0, Number(slotIndex) || 0)]
        || null;
}

function tagLoopOutputSlot(output, rootNode, loopNode, roundIndex, slotIndex){
    if(!output) return output;
    output.sourceNodeId = rootNode?.id || output.sourceNodeId || '';
    output.loopSourceId = loopNode?.id || output.loopSourceId || '';
    output.loopRootId = rootNode?.id || output.loopRootId || '';
    output.loopRoundIndex = Number(roundIndex) || 0;
    output.loopSlotIndex = Math.max(0, Number(slotIndex) || 0);
    return output;
}

function createLoopOutputSlot(rootNode, roundIndex, roundOffset=0, options={}){
    const rootRect = canvasCore.nodeRect(rootNode);
    const output = canvasCore.smartNewNodeOwnership(cloneSmartNode(rootNode, 0, 0));
    output.id = uid('smart');
    output.type = NODE_TYPE_IMAGE;
    output.x = (Number(rootNode.x) || 0) + (Number(rootRect.width) || 260) + 80;
    output.title = `Image ${roundIndex}`;
    output.images = [];
    output.pending = options.pending ? Math.max(1, Number(options.pending) || 1) : 0;
    output.running = Boolean(options.pending);
    output.queued = Boolean(options.queued);
    if(options.pending){
        output.runStartedAt = nowMs();
        output.runTimerHidden = false;
    }
    delete output.w;
    delete output.h;
    delete output.historyFor;
    delete output.isHistoryGroup;
    delete output.sourceNodeId;
    delete output.runAt;
    delete output.runPrompt;
    delete output.runModelPrompt;
    delete output.runPromptRefs;
    delete output.runInputRefs;
    delete output.runFinishedAt;
    delete output.runElapsedMs;
    // 同 createParallelLoopOutputNode：清空克隆带来的 inputNodeIds，否则输出槽虽只用 flow
    // 连接到 root，却会因继承 root 的 inputNodeIds 而误显示上游提示词输入。
    output.inputNodeIds = [];
    delete output.blockedInputRefs;
    delete output.manualInputRefs;
    tagLoopOutputSlot(output, rootNode, options.loopNode || null, roundIndex, options.slotIndex ?? roundOffset);
    const slots = loopOutputSlotsForRoot(rootNode).map(canvasCore.nodeRect);
    let y = (Number(rootNode.y) || 0) + roundOffset * ((Number(rootRect.height) || 180) + 28);
    slots.forEach(rect => {
        if((Number(rect.x) || 0) >= (Number(output.x) || 0) - 24){
            y = Math.max(y, (Number(rect.y) || 0) + (Number(rect.height) || 0) + 28);
        }
    });
    output.y = y;
    canvasState.nodes.push(output);
    addConnection(rootNode.id, output.id, 'flow');
        const runPath = smartCascadePathForCtx(options.ctx || options.runState);
        if(runPath?.states) runPath.states[`${rootNode.id}->${output.id}`] = 'wait';
    return output;
}

function finalizePendingNode(pendingNode, urls, meta, kind='image'){
    if(!pendingNode) return;
    pendingNode = canvasCore.liveSmartNode(pendingNode);
    const ext = kind === 'video' ? 'mp4' : kind === 'audio' ? 'mp3' : kind === 'text' ? 'txt' : 'png';
    const imgs = cleanHistoryImages(urls.map((item, i) => {
        const url = typeof item === 'string' ? item : item?.url || '';
        const itemKind = (typeof item === 'object' && item.kind) || kind;
        return canvasCore.copyMediaSizeFields(item, {url, name:(typeof item === 'object' && item.name) || `output-${i + 1}.${ext}`, kind:itemKind, generatedResult:true, ...(typeof item === 'object' && item.mime_type ? {mime_type:item.mime_type} : {})});
    }).filter(img => img.url));
    pendingNode.images = imgs;
    canvasCore.markSmartNodeComplete(pendingNode, meta, true);
    pendingNode.outputKind = kind;
    if(imgs.length > 1) pendingNode.title = kind === 'video' ? 'Videos' : kind === 'audio' ? 'Audios' : kind === 'text' ? 'Texts' : 'Group';
    else pendingNode.title = kind === 'video' ? 'Video' : kind === 'audio' ? 'Audio' : kind === 'text' ? 'Text' : kind === 'file' ? 'File' : 'Image';
    pendingNode.scale = canvasCore.mediaNodeDefaultScale(pendingNode);
    if(!layoutFrameContainingNode(pendingNode.id)){
        delete pendingNode.w;
        delete pendingNode.h;
    }
    const metaTarget = pendingNode._runMetaTargetId ? canvasState.nodes.find(n => n.id === pendingNode._runMetaTargetId) : pendingNode;
    if(metaTarget) canvasCore.attachRunMeta(metaTarget, meta);
    pendingNode.images = (pendingNode.images || []).map(img => canvasCore.stripImageGenerationMeta(img));
    canvasCore.clearSourceBusyStateIfDownstreamDone(canvasState.nodes.find(n => n.id === meta?.sourceNodeId));
    // 生成完成不抢占选择:仅当用户仍停留在该生成节点上(或当前无选择)时才切换选择;
    // 否则保留用户当前选择 —— 支持并发生成时去调整/编辑别的卡片,A 节点的参数栏不被打断。
    const afterRunSelection = pendingNode._selectAfterRunId || pendingNode.id;
    if(!canvasState.selectedId || canvasState.selectedId === pendingNode.id) canvasState.selectedId = afterRunSelection;
    delete pendingNode._runMetaTargetId;
    delete pendingNode._selectAfterRunId;
    if(canvasState.activeComposerSubject?.id && canvasState.selectedId === canvasState.activeComposerSubject.id) canvasState.lastComposerNodeId = `${canvasState.selectedId}:node`;
    canvasState.selectedImage = {nodeId:'', index:-1};
    const group = canvasCore.smartGroupContainingNode(pendingNode.id);
    if(group && !isSmartLayoutFrame(group)){
        canvasCore.arrangeSmartGroupMembers(group, {skipUndo:true});
        canvasCore.scheduleSave();
    }
}

function restoreFromExtraction(node, extracted){
    if(!node || !extracted) return;
    node.images = extracted.images.slice();
    if(Number.isFinite(Number(extracted.w))) node.w = extracted.w;
    if(Number.isFinite(Number(extracted.h))) node.h = extracted.h;
    canvasState.nodes = canvasState.nodes.filter(n => n.id !== extracted.id); if(canvas) canvas.nodes = canvasState.nodes;
    canvas.connections = (canvas.connections || []).filter(c => !(c.from === extracted.id && c.to === node.id));
    if(Array.isArray(node.inputNodeIds)){
        node.inputNodeIds = node.inputNodeIds.filter(id => id !== extracted.id);
    }
}

function restoreSourceVisualState(node, state){
    if(!node || !state) return;
    node.images = (state.images || []).map(img => ({...img}));
    node.title = state.title || (node.images.length > 1 ? 'Group' : 'Image');
    ['w','h','scale','outputKind'].forEach(key => {
        if(state[key] === undefined) delete node[key];
        else node[key] = state[key];
    });
}

function finishLoopTargetPreviewState(node){
    if(!node) return;
    node = canvasCore.liveSmartNode(node);
    canvasCore.markSmartNodeComplete(node);
    if((node.images || []).some(img => img?.url)){
        node.title = node.images.length > 1 ? 'Group' : 'Image';
        node.scale = node.images.length > 1 ? MEDIA_GROUP_DEFAULT_SCALE : canvasCore.MEDIA_NODE_DEFAULT_SCALE;
        node.outputKind = canvasCore.mediaKindForUrls(node.images || [], (node.images || []).some(isVideoMediaItem) ? 'video' : 'image');
        if(!layoutFrameContainingNode(node.id)){
            delete node.w;
            delete node.h;
        }
    }
}

function refsForDirectLoopRound(loopNode, loopIndex, total){
    if(!loopNode?.imageInput) return [];
    return outputImagesForNode(loopNode, true, {index:loopIndex, total, nodeId:loopNode.id})
        .filter(ref => ref?.url)
        .map((ref, index) => ({
            ...ref,
            role:ref.role || `image_${index + 1}`,
            name:ref.name || canvasCore.trf('canvas.loopImageLabel', {n:loopIndex + index})
        }));
}

function showDirectLoopRoundPreview(loopNode, target, refs, loopIndex, total){
    if(!loopNode?.imageInput || !isSmartImageNode(target)) return false;
    const cleanRefs = (refs || []).filter(ref => ref?.url);
    if(!cleanRefs.length) return false;
    const preview = cleanRefs.map((ref, index) => canvasCore.stripImageGenerationMeta({
        asset_id:ref.asset_id || '',
        url:ref.url || '',
        name:ref.name || canvasCore.trf('canvas.loopImageLabel', {n:loopIndex + index}),
        kind:ref.kind || (isVideoMediaItem(ref) ? 'video' : 'image'),
        nodeId:ref.nodeId || '',
        imageIndex:ref.imageIndex ?? '',
        loopInputPreview:true
    })).filter(ref => ref.url);
    if(!preview.length) return false;
    target.images = preview;
    target.pending = 0;
    target.running = true;
    target.runStartedAt = nowMs();
    delete target.runFinishedAt;
    delete target.runElapsedMs;
    target.runTimerHidden = false;
    target.runInputRefs = cleanRefs.map(ref => ({
        asset_id:ref.asset_id || '',
        url:ref.url || '',
        name:ref.name || '',
        nodeId:ref.nodeId || '',
        imageIndex:ref.imageIndex ?? '',
        kind:ref.kind || ''
    })).filter(ref => ref.url);
    target.outputKind = canvasCore.mediaKindForUrls(preview, preview.some(isVideoMediaItem) ? 'video' : 'image');
    target.scale = preview.length > 1 ? MEDIA_GROUP_DEFAULT_SCALE : canvasCore.MEDIA_NODE_DEFAULT_SCALE;
    target.title = total > 1 ? `Image ${loopIndex}/${total}` : (target.title || 'Image');
    delete target.w;
    delete target.h;
    canvasCore.render();
    return true;
}

function directImageInputsFor(node){
    const upstream = smartImageUsesWorkflowInput(node) ? workflowInputNodesFor(node) : canvasCore.inputNodesFor(node);
    return upstream
        .filter(n => isSmartImageNode(n) && !isHistoryGroupNode(n) && (n.images || []).some(img => img?.url))
        .sort((a, b) => {
            const ax = Number(a.x) || 0, bx = Number(b.x) || 0;
            if(ax !== bx) return bx - ax;
            return (Number(a.y) || 0) - (Number(b.y) || 0);
        });
}

function directImageInputsForKinds(node, kinds=['input']){
    const upstream = upstreamNodesForKinds(node, kinds);
    return upstream
        .filter(n => isSmartImageNode(n) && !isHistoryGroupNode(n) && (n.images || []).some(img => img?.url))
        .sort((a, b) => {
            const ax = Number(a.x) || 0, bx = Number(b.x) || 0;
            if(ax !== bx) return bx - ax;
            return (Number(a.y) || 0) - (Number(b.y) || 0);
        });
}

function primaryImageInputFor(node, options={}){
    const direct = options.includeFlow
        ? directImageInputsForKinds(node, ['input', 'flow'])[0]
        : directImageInputsFor(node)[0];
    if(direct) return direct;
    const inputs = options.includeFlow ? upstreamNodesForKinds(node, ['input', 'flow']) : (smartImageUsesWorkflowInput(node) ? workflowInputNodesFor(node) : canvasCore.inputNodesFor(node));
    const loop = inputs.find(n => n?.type === NODE_TYPE_LOOP);
    if(loop?.imageInput){
        const upstream = upstreamNodesForKinds(loop, options.includeFlow ? ['input', 'flow'] : ['input']).find(n => isSmartImageNode(n) && (n.images || []).some(img => img?.url));
        if(upstream) return upstream;
    }
    return null;
}

function hasDownstreamImageNode(node){
    return downstreamNodesForId(node?.id).some(n => isSmartImageNode(n) && !isHistoryGroupNode(n));
}

function isGeneratedOutputForNode(sourceNode, targetNode){
    return Boolean(sourceNode?.id && targetNode?.sourceNodeId === sourceNode.id);
}

function downstreamWorkflowImageTargetsFor(node){
    return downstreamImageTargetsFor(node).filter(target => !isGeneratedOutputForNode(node, target));
}

function hasDownstreamWorkflowImageNode(node){
    return downstreamWorkflowImageTargetsFor(node).length > 0;
}

function smartImageChainTo(nodeId, options={}){
    const tail = canvasState.nodes.find(n => n.id === nodeId);
    if(!isSmartImageNode(tail) || isHistoryGroupNode(tail)) return [];
    const chain = [];
    const seen = new Set();
    let cur = tail;
    while(cur && !seen.has(cur.id)){
        seen.add(cur.id);
        chain.unshift(cur);
        cur = primaryImageInputFor(cur, options);
    }
    return chain;
}

function upstreamNodesForId(nodeId, kinds=['input']){
    const result = [];
    const seen = new Set([nodeId]);
    const walk = id => {
        upstreamNodesForKinds(canvasState.nodes.find(n => n.id === id), kinds).forEach(input => {
            if(seen.has(input.id)) return;
            seen.add(input.id);
            walk(input.id);
            result.push(input);
        });
    };
    walk(nodeId);
    return result;
}

function resolveSmartCascadeLoop(nodeId){
    const loops = upstreamNodesForId(nodeId, ['input', 'flow']).filter(n => n.type === NODE_TYPE_LOOP);
    if(!loops.length) return null;
    const loop = loops[loops.length - 1];
    return {node:loop, count:smartLoopCount(loop), mode:loop.mode === 'parallel' ? 'parallel' : 'serial'};
}

function relayLoopPromptNodesForEdge(sourceNode, targetNode){
    if(!sourceNode?.id || !targetNode?.id) return [];
    const directLoopIds = new Set(promptInputNodesFor(targetNode).filter(n => n?.type === NODE_TYPE_LOOP && n.showPrompt).map(n => n.id));
    return canvasCore.inputNodesFor(sourceNode)
        .filter(n => n?.type === NODE_TYPE_LOOP && n.showPrompt && !directLoopIds.has(n.id));
}

function relayLoopPromptNodesForTarget(node){
    if(!node?.id) return [];
    return canvasCore.inputNodesFor(node).filter(n => n?.type === NODE_TYPE_LOOP && n.showPrompt);
}

function downstreamNodesForId(nodeId){
    const result = [];
    const seen = new Set([nodeId]);
    const walk = id => {
        (canvas?.connections || [])
            .filter(conn => conn.from === id && ['input','flow'].includes(conn.kind || 'flow'))
            .map(conn => canvasState.nodes.find(n => n.id === conn.to))
            .filter(Boolean)
            .forEach(next => {
                if(seen.has(next.id)) return;
                seen.add(next.id);
                result.push(next);
                walk(next.id);
            });
    };
    walk(nodeId);
    return result;
}

function downstreamImageTargetsFor(node){
    if(!node?.id) return [];
    return (canvas?.connections || [])
        .filter(conn => conn.from === node.id && ['input','flow'].includes(conn.kind || 'flow'))
        .map(conn => canvasState.nodes.find(n => n.id === conn.to))
        .filter(n => isSmartImageNode(n) && !isHistoryGroupNode(n))
        .sort((a, b) => {
            const ax = Number(a.x) || 0, bx = Number(b.x) || 0;
            if(ax !== bx) return ax - bx;
            return (Number(a.y) || 0) - (Number(b.y) || 0);
        });
}

function downstreamCascadeTargetsFor(node){
    if(!node?.id) return [];
    return (canvas?.connections || [])
        .filter(conn => conn.from === node.id && ['input','flow'].includes(conn.kind || 'flow'))
        .map(conn => canvasState.nodes.find(n => n.id === conn.to))
        .filter(n => n && !isHistoryGroupNode(n) && (isSmartImageNode(n) || n.type === NODE_TYPE_LOOP))
        .sort((a, b) => {
            const ax = Number(a.x) || 0, bx = Number(b.x) || 0;
            if(ax !== bx) return ax - bx;
            return (Number(a.y) || 0) - (Number(b.y) || 0);
        });
}

function directLoopRunTargets(loop){
    if(!loop?.id) return [];
    return downstreamImageTargetsFor(loop)
        .filter(node => !hasDownstreamWorkflowImageNode(node));
}

function smartCascadeGraphForTail(tail){
    const path = smartImageChainTo(tail?.id, {includeFlow:true}).filter(n => isSmartImageNode(n) && !isHistoryGroupNode(n));
    if(!path.length) return {root:null, path:[], edges:[], children:new Map()};
    const loop = resolveSmartCascadeLoop(tail?.id);
    const loopRoots = loop?.node?.id ? downstreamImageTargetsFor(loop.node) : [];
    const loopRoot = loopRoots.find(n => path.some(p => p.id === n.id));
    const root = loopRoot || path[0];
    const edges = [];
    const children = new Map();
    const seenEdges = new Set();
    const visiting = new Set();
    const walk = node => {
        if(!node?.id || visiting.has(node.id)) return;
        visiting.add(node.id);
        const targets = downstreamCascadeTargetsFor(node);
        children.set(node.id, targets);
        targets.forEach(target => {
            const key = `${node.id}->${target.id}`;
            if(!seenEdges.has(key)){
                seenEdges.add(key);
                edges.push({source:node, target, key});
            }
            walk(target);
        });
        visiting.delete(node.id);
    };
    walk(root);
    return {root, path, edges, children};
}

function cascadeTailForLoop(loopId){
    const loop = canvasState.nodes.find(n => n.id === loopId && n.type === NODE_TYPE_LOOP);
    const directTargets = directLoopRunTargets(loop);
    if(directTargets.length) return directTargets[directTargets.length - 1];
    const directImages = downstreamImageTargetsFor({id:loopId});
    const directIds = new Set(directImages.map(n => n.id));
    const candidates = downstreamNodesForId(loopId)
        .filter(n => isSmartImageNode(n))
        .filter(n => !isHistoryGroupNode(n))
        .filter(n => canRunSmartCascade(n));
    if(!candidates.length) return null;
    return candidates.sort((a, b) => {
        const ad = directIds.has(a.id) ? 1 : 0;
        const bd = directIds.has(b.id) ? 1 : 0;
        if(ad !== bd) return ad - bd;
        const ax = Number(a.x) || 0, bx = Number(b.x) || 0;
        if(ax !== bx) return bx - ax;
        return (Number(b.y) || 0) - (Number(a.y) || 0);
    })[0];
}

function canRunSmartCascade(node){
    if(!isSmartImageNode(node) || isHistoryGroupNode(node)) return false;
    const graph = smartCascadeGraphForTail(node);
    const loop = resolveSmartCascadeLoop(node.id);
    if(loop && isDirectLoopTargetRun(loop, node, graph)) return true;
    if(hasDownstreamImageNode(node)) return false;
    if(graph.edges.length) return true;
    return Boolean(loop);
}

function isDirectLoopTargetRun(loop, tail, graph){
    if(!loop?.node?.id || !tail?.id) return false;
    if(graph?.root?.id !== tail.id) return false;
    if(hasDownstreamWorkflowImageNode(tail)) return false;
    return downstreamImageTargetsFor(loop.node).some(node => node.id === tail.id);
}

function coolNodeRunningState(node, ms=2000){
    if(!node) return 0;
    const token = ++smartRunStateToken;
    smartNodeRunTokens.set(node.id, token);
    node.running = true;
    setTimeout(() => {
        if(smartNodeRunTokens.get(node.id) !== token) return;
        smartNodeRunTokens.delete(node.id);
        const current = canvasState.nodes.find(n => n.id === node.id);
        if(current){
            current.running = false;
            canvasCore.render();
        }
    }, ms);
    return token;
}

function clearNodeRunningState(node){
    if(!node) return;
    smartNodeRunTokens.delete(node.id);
    node.running = false;
}

function pushRightSideNodes(sourceNode, delta){
    const shift = Math.ceil(Number(delta) || 0);
    if(!sourceNode || shift <= 0 || layoutFrameContainingNode(sourceNode.id)) return;
    const sourceRect = canvasCore.nodeRect(sourceNode);
    const sourceRight = sourceRect.x + sourceRect.width - shift;
    const downstreamIds = new Set(downstreamNodesForId(sourceNode.id).map(n => n.id));
    canvasState.nodes.forEach(n => {
        // #397: the generation spacing heuristic must not break the saved frame layout.
        if(!n || n.id === sourceNode.id || isSmartLayoutFrame(n) || layoutFrameContainingNode(n.id)) return;
        const r = canvasCore.nodeRect(n);
        const shouldShift = downstreamIds.has(n.id) || (Number(r.x) > sourceRight && Math.abs(r.y - sourceRect.y) < 520);
        if(shouldShift) n.x = (Number(n.x) || 0) + shift;
    });
}

function cascadeOutputTitle(kind='image', count=1){
    if(Number(count) > 1) return kind === 'video' ? 'Videos' : kind === 'audio' ? 'Audios' : kind === 'text' ? 'Texts' : 'Group';
    return kind === 'video' ? 'Video' : kind === 'audio' ? 'Audio' : kind === 'text' ? 'Text' : kind === 'file' ? 'File' : 'Image';
}

function nonPreviewOutputImages(images=[]){
    return (images || []).filter(img => img?.url && !img.loopInputPreview);
}

function candidatePoolAnchor(rect){
    return {x:Math.round(rect.x + rect.width + 80), y:Math.round(rect.y)};
}

function candidatePoolPosition(node, estW, estH){
    const r = canvasCore.nodeRect(node);
    // #246 freeSpot 落点扫描（canvas-placement.js）：锚点 = 原右侧列位置；静态碰撞盒 =
    // 除自身与本节点历史池外的全部节点（排除口径与旧实现一致）。碰撞则向右推进到
    // 碰撞盒 maxX + 40，200 步上限；用尽仍碰撞则回退旧的「源正下方居中」（防池彻底飞出视野）。
    const boxes = canvasState.nodes
        .filter(n => n && n.id !== node.id && !(n.isHistoryGroup && n.historyFor === node.id))
        .map(n => canvasCore.nodeRect(n))
        .filter(Boolean);
    const spot = CanvasPlacement.findFreeSpot(
        candidatePoolAnchor(r),
        { w: estW, h: estH }, boxes);
    if(!spot.exhausted) return { x: Math.round(spot.x), y: Math.round(spot.y) };
    return {x:Math.round(r.x + Math.max(0, (r.width - estW) / 2)), y:Math.round(r.y + r.height + 56)};
}

function appendOutputsToNode(node, additions, kind='image', options={}){
    if(!node || !additions?.length) return [];
    node = canvasCore.liveSmartNode(node);
    const before = canvasCore.nodeRect(node);
    const beforeRight = before.x + before.width;
    const existing = cleanHistoryImages(node.images || []);
    const seen = new Set(existing.map(img => `${img.kind || ''}|${img.url || ''}`));
    const next = cleanHistoryImages(additions).filter(img => {
        const key = `${img.kind || ''}|${img.url || ''}`;
        if(seen.has(key)) return false;
        seen.add(key);
        return true;
    });
    if(!next.length) return [];
    node.images = [...existing, ...next];
    canvasCore.markSmartNodeComplete(node, undefined, true);
    node.outputKind = kind;
    node.title = node.images.length > 1 ? (kind === 'video' ? 'Videos' : kind === 'audio' ? 'Audios' : kind === 'text' ? 'Texts' : 'Group') : (kind === 'video' ? 'Video' : kind === 'audio' ? 'Audio' : kind === 'text' ? 'Text' : kind === 'file' ? 'File' : 'Image');
    if(!layoutFrameContainingNode(node.id)){
        delete node.w;
        delete node.h;
    }
    const after = canvasCore.nodeRect(node);
    const afterRight = after.x + after.width;
    const skipShift = options.skipShift || Boolean(canvasCore.smartLoopContext?.nodeId);
    if(!skipShift) pushRightSideNodes(node, afterRight - beforeRight + 36);
    return next;
}

function appendLoopOutputsToNode(node, additions, kind='image', ctx=canvasCore.smartLoopContext){
    if(!node || !additions?.length) return [];
    const runState = ctx?.runState;
    if(runState && !runState.loopAppendInitialized) runState.loopAppendInitialized = new Set();
    const initialized = runState?.loopAppendInitialized;
    if(initialized && !initialized.has(node.id)){
        initialized.add(node.id);
        const existing = cleanHistoryImages(node.images || []);
        if(existing.length){
            const history = ensureHistoryGroupForNode(node);
            history.images = cleanHistoryImages([...existing, ...(history.images || [])]);
            history.title = tr('smart.historyGroupTitle');
            history.outputKind = kind;
            history.scale = MEDIA_GROUP_DEFAULT_SCALE;
            delete history.w;
            delete history.h;
        }
        node.images = [];
    }
    return appendOutputsToNode(node, additions, kind, {skipShift:true});
}

function promptDraftHtmlForNode(node){
    const draftHtml = String(node?.promptDraftHtml || '');
    if(draftHtml){
        if(draftHtml.includes('mention-image-token')) return draftHtml;
        return promptHtmlWithMentionTokens(node.promptDraftText || node.runPrompt || '', node.runPromptRefs || []) || draftHtml;
    }
    const prompt = node?.promptDraftText || node?.runPrompt || (node?.promptDraftHtml == null ? (node?.prompt || node?.text || '') : '');
    return promptHtmlWithMentionTokens(prompt, node?.runPromptRefs || []) || escapeHtml(prompt);
}

function buildPromptRequestForNode(node, defaultImages, ctx=canvasCore.smartLoopContext){
    // Button-state checks run on every keystroke. Build against a detached root
    // so IME composition, selection, and the caret in the live editor are never
    // interrupted by a temporary draft load/restore cycle.
    const promptRoot = document.createElement('div');
    promptRoot.innerHTML = promptDraftHtmlForNode(node);
    return buildPromptRequest(node, defaultImages, false, ctx, promptRoot);
}

async function pollCascadeGenerationResult(node, taskResult, kind='image'){
    const settled = await pollGenerationTaskResultForNode(node, taskResult, kind);
    const serverApplied = settled.some(result => result?.history_recorded || result?.project_node_applied);
    if(serverApplied){
        // #491: settled media can predate a deletion; even an empty current node is authoritative.
        const currentNode = canvasState.nodes.find(item => item.id === node?.id);
        const urls = (currentNode?.images || []).filter(item => item?.url);
        return {urls, kind:canvasCore.mediaKindForUrls(urls, kind), serverApplied:true};
    }
    const appliedUrls = kind === 'video' ? resultMediaUrls(node?.images || []) : [];
    const urls = appliedUrls.length ? appliedUrls : settled.flatMap(result => {
        const items = kind === 'video'
            ? (result?.video_items?.length ? result.video_items : (result?.videos?.length ? result.videos : result))
            : (result?.image_items?.length ? result.image_items : (result?.images?.length ? result.images : result));
        return resultMediaUrls(items);
    }).filter(Boolean);
    return {urls, kind:canvasCore.mediaKindForUrls(urls, kind), serverApplied:false};
}

async function generateUrlsForCurrentSettings(node, prompt, refs, runSettings=settings){
    const activeSettings = runSettings || settings;
    if(activeSettings.engine === 'runninghub' && runningHubSelectedModel(activeSettings)){
        const taskResult = await runApiGeneration(prompt, refs, runningHubModelApiSettings(activeSettings), node);
        const taskIds = Array.isArray(taskResult?.taskIds) ? taskResult.taskIds : [];
        if(taskIds.length) return pollCascadeGenerationResult(node, taskResult);
        const urls = resultMediaUrls(taskResult);
        return {urls, kind:canvasCore.mediaKindForUrls(urls, 'image')};
    }
    if(canvasCore.isApiLikeEngine(activeSettings.engine) && activeSettings.apiKind === 'video'){
        const taskResult = await runApiVideoGeneration(prompt, refs, activeSettings, node);
        if(Array.isArray(taskResult?.taskIds) && taskResult.taskIds.length){
            return pollCascadeGenerationResult(node, taskResult, 'video');
        }
        return {urls:resultMediaUrls(taskResult), kind:'video'};
    }
    if(canvasCore.isApiLikeEngine(activeSettings.engine)){
        const taskResult = await runApiGeneration(prompt, refs, activeSettings, node);
        const taskIds = Array.isArray(taskResult?.taskIds) ? taskResult.taskIds : [];
        if(taskIds.length) return pollCascadeGenerationResult(node, taskResult);
        const urls = resultMediaUrls(taskResult);
        return {urls, kind:canvasCore.mediaKindForUrls(urls, 'image')};
    }
    if(activeSettings.engine === 'modelscope'){
        const routed = {
            ...activeSettings,
            engine:'api',
            apiKind:'image',
            routingMode:'manual',
            provider_id:'modelscope',
            model:activeSettings.msCustomModel || modelscopeImageModels()[0] || ''
        };
        const taskResult = await runApiGeneration(prompt, refs, routed, node);
        const taskIds = Array.isArray(taskResult?.taskIds) ? taskResult.taskIds : [];
        if(taskIds.length) return pollCascadeGenerationResult(node, taskResult);
        const urls = resultMediaUrls(taskResult);
        return {urls, kind:canvasCore.mediaKindForUrls(urls, 'image')};
    }
    return {urls:[], kind:'image'};
}

async function runCascadeStepIntoNode(sourceNode, targetNode, inputRefs, ctx=canvasCore.smartLoopContext, resolveImageRequest=null){
    if(!sourceNode || !targetNode) return [];
    let requestNode = sourceNode.type === NODE_TYPE_LOOP ? targetNode : sourceNode;
    const runSettings = smartLoopRoundSettings({...cloneSmartSettings(settings), ...cloneSmartSettings(canvasCore.smartSettingsForNode(requestNode) || {})}, ctx);
    const outpaintSize = validOutpaintSize(requestNode);
    let request = resolveImageRequest && await resolveImageRequest(requestNode, {ctx, runSettings, resultNode:targetNode, sourceNode,
        draftHtml:promptDraftHtmlForNode,
        selfSourceId:sourceNode?.type === NODE_TYPE_LOOP ? null : sourceNode.id, cascadeFallback:inputRefs || []});
    throwIfSmartCascadeStopRequested(ctx?.runState);
    const previousSettings = cloneSmartSettings(settings);
    if(!request){
        const project = canvas;
        const assemble = () => {
            const before = settings;
            settings = runSettings;
            try {
                const live = canvasCore.liveSmartNode(requestNode);
                const selfRefs = sourceNode.type === NODE_TYPE_LOOP ? [] : selfReferenceImagesForNode(canvasCore.liveSmartNode(sourceNode), false, ctx);
                const defaults = selfRefs.length ? selfRefs : defaultReferenceImagesFor(live, false, ctx);
                return buildPromptRequestForNode(live, defaults.length ? defaults : (inputRefs?.length ? inputRefs : null), ctx);
            } finally { settings = before; }
        };
        const nodeSettings = JSON.stringify(canvasCore.smartSettingsForNode(canvasCore.liveSmartNode(requestNode)));
        request = project?.format === 'firefly-canvas-v1'
            ? await canvasCore.prepareGenerationRequest(assemble, runSettings, () => !ctx?.runState?.stopRequested
                && [sourceNode,targetNode].every(node => canvasState.nodes.some(n => n.id === node.id))
                && JSON.stringify(canvasCore.smartSettingsForNode(canvasCore.liveSmartNode(requestNode))) === nodeSettings)
            : assemble();
    }
    throwIfSmartCascadeStopRequested(ctx?.runState);
    sourceNode = canvasCore.liveSmartNode(sourceNode);
    targetNode = canvasCore.liveSmartNode(targetNode);
    requestNode = sourceNode.type === NODE_TYPE_LOOP ? targetNode : sourceNode;
    const outputNode = targetNode;
    settings = runSettings;
    const prompt = (request.prompt || '').trim();
    const displayPrompt = (request.displayPrompt || '').trim();
    if((!prompt || !displayPrompt) && smartRunNeedsPrompt(runSettings)){
        settings = previousSettings;
        throw new Error(tr('smart.chainNodeMissingPrompt'));
    }
    const meta = {
        prompt,
        displayPrompt:request.displayPrompt || '',
        promptRefs:(request.refs || []).map(ref => ({asset_id:ref.asset_id || '', url:ref.url || '', name:ref.name || '', nodeId:ref.nodeId || '', imageIndex:ref.imageIndex ?? ''})).filter(ref => ref.url),
        inputRefs:(request.refs || []).map(ref => ({asset_id:ref.asset_id || '', url:ref.url || '', name:ref.name || '', nodeId:ref.nodeId || '', imageIndex:ref.imageIndex ?? '', kind:ref.kind || ''})).filter(ref => ref.url),
        sourceNodeId:sourceNode.id,
        settings:JSON.parse(JSON.stringify(runSettings)),
        createdAt:Date.now()
    };
    if(requestNode.promptDraftHtml != null){
        meta.promptHtml = requestNode.promptDraftHtml;
        meta.promptText = requestNode.promptDraftText || request.displayPrompt || '';
    }
    const logKind = canvasCore.isApiLikeEngine(runSettings.engine) && runSettings.apiKind === 'video' ? 'video' : 'image';
    const runLog = smartRunSnapshot(requestNode, prompt, request.refs || [], logKind);
    const runLogStart = nowMs();
    const targetPromptState = {
        promptDraftHtml:targetNode.promptDraftHtml,
        promptDraftText:targetNode.promptDraftText,
        runPrompt:targetNode.runPrompt,
        runModelPrompt:targetNode.runModelPrompt,
        runPromptRefs:targetNode.runPromptRefs ? targetNode.runPromptRefs.map(ref => ({...ref})) : undefined,
        runInputRefs:targetNode.runInputRefs ? targetNode.runInputRefs.map(ref => ({...ref})) : undefined,
        runSettings:targetNode.runSettings ? cloneSmartSettings(targetNode.runSettings) : undefined,
        sourceNodeId:targetNode.sourceNodeId,
        runAt:targetNode.runAt
    };
    outputNode.running = true;
    outputNode.runStartedAt = nowMs();
    delete outputNode.runFinishedAt;
    delete outputNode.runElapsedMs;
    outputNode.runTimerHidden = false;
    rememberRecentSmartSettings(runSettings, requestNode);
    canvasCore.render();
    settings = previousSettings;
    try {
        const result = await generateUrlsForCurrentSettings(outputNode, prompt, request.refs || [], runSettings);
        throwIfSmartCascadeStopRequested(ctx?.runState);
        if(result.serverApplied){
            const currentNode = canvasState.nodes.find(item => item.id === outputNode.id);
            if(currentNode) delete currentNode._serverGenerationHistoryRecorded;
            if(outpaintSize && canvasState.nodes.includes(requestNode)) delete requestNode.outpaintSize;
            canvasCore.render();
            return rememberRoundOutputs(ctx, currentNode || outputNode, result.urls);
        }
        if(!result.urls?.length) throw new Error(result.kind === 'video' ? tr('smart.errNoOutVideos') : tr('smart.errNoOutImages'));
        if(!outputNode._serverGenerationHistoryRecorded) addSmartGenerationHistory({run:{...runLog, kind:result.kind || logKind}, outputs:result.urls, runMs:nowMs() - runLogStart});
        delete outputNode._serverGenerationHistoryRecorded;
        // A legacy completion owns its history, not a replacement node that reused the id.
        if(!canvasState.nodes.includes(outputNode)) return rememberRoundOutputs(ctx, outputNode, []);
        if(outpaintSize && canvasState.nodes.includes(requestNode)) delete requestNode.outpaintSize;
        const ext = result.kind === 'video' ? 'mp4' : result.kind === 'audio' ? 'mp3' : result.kind === 'text' ? 'txt' : 'png';
        const additions = result.urls.map((item, i) => {
            const url = typeof item === 'string' ? item : item?.url || '';
            return canvasCore.stripImageGenerationMeta(canvasCore.copyMediaSizeFields(item, {url, name:(typeof item === 'object' && item.name) || `output-${i + 1}.${ext}`, kind:(typeof item === 'object' && item.kind) || result.kind, generatedResult:true, ...(typeof item === 'object' && item.mime_type ? {mime_type:item.mime_type} : {})}));
        }).filter(item => item.url);
        if(ctx?.appendLoopOutputs) {
            appendLoopOutputsToNode(outputNode, additions, result.kind, ctx);
        } else {
            replaceOutputsToNodeWithHistory(outputNode, additions, result.kind, null, {skipShift:Boolean(ctx?.nodeId)});
        }
        outputNode.runPrompt = targetPromptState.runPrompt;
        outputNode.runModelPrompt = targetPromptState.runModelPrompt;
        outputNode.runPromptRefs = targetPromptState.runPromptRefs || [];
        outputNode.runInputRefs = targetPromptState.runInputRefs || [];
        outputNode.runSettings = targetPromptState.runSettings;
        outputNode.sourceNodeId = targetPromptState.sourceNodeId;
        outputNode.runAt = targetPromptState.runAt;
        if(targetPromptState.promptDraftHtml === undefined) delete outputNode.promptDraftHtml;
        else outputNode.promptDraftHtml = targetPromptState.promptDraftHtml;
        if(targetPromptState.promptDraftText === undefined) delete outputNode.promptDraftText;
        else outputNode.promptDraftText = targetPromptState.promptDraftText;
        ['runPrompt','runModelPrompt','runSettings','sourceNodeId','runAt'].forEach(key => {
            if(targetPromptState[key] === undefined) delete outputNode[key];
        });
        settings = previousSettings;
        canvasCore.render();
        return rememberRoundOutputs(ctx, outputNode, additions);
    } catch(e) {
        settings = previousSettings;
        if(canvas?.versionRestoreRequiresReload) throw smartCascadeAbortError();
        outputNode.running = false;
        if(!e?.smartGenerationLogged) addSmartGenerationHistory({run:runLog, outputs:[], runMs:nowMs() - runLogStart, error:e.message || String(e)});
        canvasCore.render();
        throw e;
    }
}

async function prepareLoopRoundRequest(loopNode, rootNode, ctx, resolveImageRequest, outputSlot, hold=false){
    const runSettings = smartLoopRoundSettings({...cloneSmartSettings(settings), ...cloneSmartSettings(canvasCore.smartSettingsForNode(rootNode) || {})}, ctx);
    // The runtime round determines its references; a saved loop's defaults do not.
    const loopIntent = canvas?.format === 'firefly-canvas-v1' && canvasCore.isApiLikeEngine(runSettings.engine)
        && runSettings.apiKind !== 'video';
    let request = resolveImageRequest && await resolveImageRequest(rootNode, {ctx, runSettings, resultNode:outputSlot,
        draftHtml:promptDraftHtmlForNode, loopSourceId:loopNode.id, sourceNode:loopNode, hold, loopIntent});
    if(!request){
        const project = canvas;
        const assemble = () => {
            const before = settings;
            settings = runSettings;
            try {
                const refs = outputImagesForNode(canvasCore.liveSmartNode(loopNode), true, ctx).filter(img => img?.url);
                return buildPromptRequestForNode(canvasCore.liveSmartNode(rootNode), refs.length ? refs : null, ctx);
            } finally { settings = before; }
        };
        const nodeSettings = JSON.stringify(canvasCore.smartSettingsForNode(canvasCore.liveSmartNode(rootNode)));
        request = project?.format === 'firefly-canvas-v1'
            ? await canvasCore.prepareGenerationRequest(assemble, runSettings, () => !ctx?.runState?.stopRequested
                && [rootNode,loopNode,outputSlot].filter(Boolean).every(node => canvasState.nodes.some(n => n.id === node.id))
                && JSON.stringify(canvasCore.smartSettingsForNode(canvasCore.liveSmartNode(rootNode))) === nodeSettings, {hold})
            : assemble();
    }
    const value = hold ? request.request : request;
    if((!value.prompt?.trim() || !value.displayPrompt?.trim()) && smartRunNeedsPrompt(runSettings)) throw new Error(tr('smart.chainNodeMissingPrompt'));
    return hold ? {...request, runSettings} : {request, runSettings};
}

async function runLoopRoundIntoSlot(loopNode, rootNode, outputSlot, loopIndex, ctx, resolveImageRequest=null, prepared=null){
    if(!loopNode || !rootNode || !outputSlot) return [];
    const startedProject = canvas?.format === 'firefly-canvas-v1' ? canvasCore.canvasId : null;
    const {request, runSettings} = prepared || await prepareLoopRoundRequest(loopNode, rootNode, ctx, resolveImageRequest, outputSlot);
    throwIfSmartCascadeStopRequested(ctx?.runState);
    const projectId = canvasCore.isApiLikeEngine(runSettings.engine) && runSettings.apiKind !== 'video' ? startedProject : null;
    const slotId = outputSlot.id;
    const rootId = rootNode.id;
    const loopId = loopNode.id;
    const resolveSlot = () => {
        throwIfSmartCascadeStopRequested(ctx?.runState);
        const live = canvasState.nodes.find(node => node.id === slotId);
        if(!live || canvasCore.canvasId !== projectId || ![rootId, loopId].every(id => canvasState.nodes.some(node => node.id === id))){
            throw smartCascadeAbortError();
        }
        return live;
    };
    const refreshSlot = () => {
        throwIfSmartCascadeStopRequested(ctx?.runState);
        return projectId !== null ? resolveSlot() : canvasCore.liveSmartNode(outputSlot);
    };
    const edgeKey = `${rootId}->${slotId}`;
    outputSlot = refreshSlot();
    let taskHistoryOwned = false;
    const previousSettings = cloneSmartSettings(settings);
    try {
        settings = runSettings;
        const prompt = (request.prompt || '').trim();
        const displayPrompt = (request.displayPrompt || '').trim();
        if((!prompt || !displayPrompt) && smartRunNeedsPrompt(runSettings)) throw new Error(tr('smart.chainNodeMissingPrompt'));
        const meta = {
            prompt,
            displayPrompt:request.displayPrompt || '',
            promptRefs:(request.refs || []).map(ref => ({asset_id:ref.asset_id || '', url:ref.url || '', name:ref.name || '', nodeId:ref.nodeId || '', imageIndex:ref.imageIndex ?? ''})).filter(ref => ref.url),
            inputRefs:(request.refs || []).map(ref => ({asset_id:ref.asset_id || '', url:ref.url || '', name:ref.name || '', nodeId:ref.nodeId || '', imageIndex:ref.imageIndex ?? '', kind:ref.kind || ''})).filter(ref => ref.url),
            sourceNodeId:rootNode.id,
            settings:JSON.parse(JSON.stringify(runSettings)),
            createdAt:Date.now()
        };
        const logKind = canvasCore.isApiLikeEngine(runSettings.engine) && runSettings.apiKind === 'video' ? 'video' : 'image';
        const runLog = {...smartRunSnapshot(rootNode, prompt, request.refs || [], logKind), run_id:uid('run')};
        const runLogStart = nowMs();
        const expectedCount = canvasCore.isApiLikeEngine(runSettings.engine) && runSettings.apiKind !== 'video'
            ? Math.max(1, Math.min(8, Number(runSettings.count || 1)))
            : 1;
        outputSlot.queued = false;
        outputSlot.running = true;
        outputSlot.pending = expectedCount;
        outputSlot.runStartedAt = nowMs();
        delete outputSlot.runFinishedAt;
        delete outputSlot.runElapsedMs;
        outputSlot.runTimerHidden = false;
        const runPath = smartCascadePathForCtx(ctx);
        if(runPath?.states) {
            runPath.states[edgeKey] = 'active';
            scheduleConnectionLayerRefresh();
        }
        canvasCore.render();
        settings = previousSettings;
        let result;
        if(canvasCore.isApiLikeEngine(runSettings.engine) && runSettings.apiKind !== 'video'){
            const existing = cleanHistoryImages(outputSlot.images || []);
            let archiveRollback = null;
            if(existing.length){
                const previousHistory = historyGroupForNode(outputSlot);
                const previousHistorySnapshot = previousHistory ? JSON.parse(JSON.stringify(previousHistory)) : null;
                const history = ensureHistoryGroupForNode(outputSlot);
                archiveRollback = {
                    projectId:canvasId,
                    outputImages:JSON.parse(JSON.stringify(outputSlot.images))
                };
                history.images = cleanHistoryImages([...existing, ...(history.images || [])]);
                history.title = tr('smart.historyGroupTitle');
                history.outputKind = 'image';
                history.scale = MEDIA_GROUP_DEFAULT_SCALE;
                delete history.w;
                delete history.h;
                outputSlot.images = [];
                archiveRollback.archivedHistory = JSON.parse(JSON.stringify(history));
                archiveRollback.delta = canvasCore.smartCanvasActionDelta({nodes:[
                    {id:outputSlot.id, images:archiveRollback.outputImages},
                    ...(previousHistorySnapshot ? [previousHistorySnapshot] : [])
                ]}, {nodes:[{id:outputSlot.id, images:[]}, history]});
                archiveRollback.archivedHistoryConnections = JSON.parse(JSON.stringify(
                    (canvas.connections || []).filter(connection =>
                        connection.from === history.id || connection.to === history.id
                    )
                ));
            }
            let taskResult;
            try {
                taskResult = await runApiGeneration(prompt, request.refs || [], runSettings, outputSlot, {
                    run_id:runLog.run_id,
                    ...(projectId !== null ? {resolveResultNode:resolveSlot, loopIntent:request.loopIntent} : {})
                });
                outputSlot = refreshSlot();
                if(!Array.isArray(taskResult?.taskIds) || !taskResult.taskIds.length) throw new Error(tr('smart.errRunFailed'));
            } catch(submitError) {
                if(canvas?.versionRestoreRequiresReload) throw smartCascadeAbortError();
                if(projectId !== null){
                    resolveSlot();
                    if(submitError?.smartSubmissionRejected) submitError.loopRoundFailed = true;
                }
                const restoreArchive = () => {
                    if(!archiveRollback) return true;
                    if(canvasId !== archiveRollback.projectId){
                        toast('生成回退目标项目已变化，请回到原项目检查结果。');
                        return false;
                    }
                    // Compensate only the automatic archive delta. Concurrent
                    // metadata is never replaced with a pre-await node snapshot.
                    const changes = archiveRollback.delta.changes.flatMap(change => {
                        const live = canvasState.nodes.find(item => item.id === change.path[1].id);
                        if(!live) return []; // A concurrent deletion wins over automatic compensation.
                        if(change.path.length === 2){
                            const connections = canvas.connections.filter(connection =>
                                connection.from === live.id || connection.to === live.id);
                            const snapshot = items => items.map(item => JSON.stringify(item)).sort();
                            if(canvasCore.smartCanvasDataEqual(live, change.after)
                                && canvasCore.smartCanvasDataEqual(snapshot(connections), snapshot(archiveRollback.archivedHistoryConnections))) return [change];
                            // A new pool adopted by another action must survive;
                            // reverse its archived images through the same collection merger.
                            return [{path:['nodes', {id:live.id}, 'images'], beforePresent:true, before:[],
                                afterPresent:true, after:archiveRollback.archivedHistory.images}];
                        }
                        const key = change.path[2];
                        return Array.isArray(change.after) || Array.isArray(change.before)
                            || canvasCore.smartCanvasDataEqual(live[key], change.after) ? [change] : [];
                    });
                    const restored = canvasCore.applySmartCanvasDelta({nodes:canvasState.nodes}, {version:1, changes}, {
                        direction:'backward', mergeValue:window.FireflyProjectCanvasMutations.mergeCanvasValue
                    });
                    if(restored.conflicts.length) toast(restored.conflicts[0].message);
                    for(const id of new Set(changes.map(change => change.path[1].id))){
                        const index = canvasState.nodes.findIndex(item => item.id === id);
                        const next = restored.canvas.nodes.find(item => item.id === id);
                        if(!next){ canvasState.nodes.splice(index, 1); continue; }
                        const live = canvasState.nodes[index];
                        for(const key of new Set(changes.filter(change => change.path[1].id === id && change.path.length > 2).map(change => change.path[2]))){
                            if(Object.prototype.hasOwnProperty.call(next, key)) live[key] = next[key];
                            else delete live[key];
                        }
                    }
                    return true;
                };
                if(!restoreArchive()) throw submitError;
                canvasCore.render();
                if(canvas?.format === 'firefly-canvas-v1'){
                    const restored = await saveCanvas();
                    if(restored === false){
                        if(!restoreArchive()) throw submitError;
                        canvasCore.render();
                        await saveCanvas();
                    }
                } else {
                    canvasCore.scheduleSave();
                }
                throw submitError;
            }
            const taskIds = taskResult.taskIds;
            if(projectId !== null){
                taskHistoryOwned = true;
                const outcome = await resumeSmartPendingNode(outputSlot, {run:runLog, runLogStart, taskIds, resolveNode:resolveSlot});
                outputSlot = resolveSlot();
                if(outcome?.recoverable){
                    outputSlot.queued = false;
                    return [];
                }
                const cancelled = outcome?.cancelled && !outcome.succeeded && !outcome.failure;
                if(!outcome?.succeeded && outcome?.failure){
                    if(outcome.failure.providerFailure) outcome.failure.loopRoundFailed = true;
                    throw outcome.failure;
                }
                // A merge can replace the slot while polling. Only this receipt's assets can complete this round.
                const ownedReceipts = (outcome?.completed || []).filter(({taskId, result}) => taskIds.includes(taskId)
                    && result?.result_node_id === slotId && result.history_record?.task_id === taskId
                    && result.history_record.status === (cancelled ? 'cancelled' : 'succeeded'));
                const assetIds = new Set(ownedReceipts.flatMap(({result}) => (result.history_record.outputs || [])
                    .map(item => item.asset_id).filter(Boolean)));
                const ownedImages = (outputSlot.images || []).filter(item => item?.url && assetIds.has(item.asset_id));
                if(cancelled){
                    outputSlot.queued = false;
                    return rememberRoundOutputs(ctx, outputSlot, ownedImages);
                }
                result = {urls:ownedImages, kind:'image', serverApplied:true};
                if(!result.urls.length) throw Object.assign(new Error(tr('smart.errNoOutImages')), {loopRoundFailed:true});
            } else {
                outputSlot.pendingTasks = taskIds.map(taskId => ({taskId, run_id:runLog.run_id, kind:'image', count:taskResult.count || 1, providerId:taskResult.providerId, model:taskResult.model}));
                ensureSmartPendingHistoryLogs(outputSlot, outputSlot.pendingTasks, {prompt, kind:'image', runSettings, run_id:runLog.run_id});
                outputSlot.pending = Math.max(taskIds.length, Number(outputSlot.pending || 0) || taskIds.length);
                outputSlot.running = false;
                canvasCore.render();
                if(!await acceptProjectGenerationRegistration(taskResult)){
                    canvasCore.scheduleSave();
                    await saveCanvas();
                }
                taskHistoryOwned = true;
                const generationOutcome = await resumeSmartPendingNode(outputSlot, {run:runLog, runLogStart});
                throwIfSmartCascadeStopRequested(ctx?.runState);
                if(generationOutcome?.cancelled && !generationOutcome.succeeded && !generationOutcome.failure){
                    outputSlot.queued = false;
                    return rememberRoundOutputs(ctx, outputSlot, (outputSlot.images || []).filter(img => img?.url));
                }
                if(!generationOutcome?.recoverable && !(outputSlot.images || []).length && generationOutcome?.failure) throw generationOutcome.failure;
                if(generationOutcome?.recoverable || canvasCore.smartRecoverableImageTask(outputSlot)){
                    outputSlot.queued = false;
                    return [];
                }
                result = {urls:(outputSlot.images || []).map(img => img?.url ? img : null).filter(Boolean), kind:'image'};
            }
        } else {
            result = await generateUrlsForCurrentSettings(outputSlot, prompt, request.refs || [], runSettings);
        }
        throwIfSmartCascadeStopRequested(ctx?.runState);
        if(!result.serverApplied && !result.urls?.length) throw new Error(result.kind === 'video' ? tr('smart.errNoOutVideos') : tr('smart.errNoOutImages'));
        if(!result.serverApplied && !canvasState.nodes.includes(outputSlot)){
            if(!taskHistoryOwned && !outputSlot._serverGenerationHistoryRecorded) addSmartGenerationHistory({run:{...runLog, kind:result.kind || logKind}, outputs:result.urls, runMs:nowMs() - runLogStart});
            return rememberRoundOutputs(ctx, outputSlot, []);
        }
        let additions;
        if(result.serverApplied){
            additions = result.urls;
        } else if(canvasCore.isApiLikeEngine(runSettings.engine) && runSettings.apiKind !== 'video'){
            additions = (outputSlot.images || []).map(img => canvasCore.stripImageGenerationMeta({...img})).filter(img => img?.url);
            if(meta) canvasCore.attachRunMeta(outputSlot, meta);
        } else {
            const ext = result.kind === 'video' ? 'mp4' : result.kind === 'audio' ? 'mp3' : result.kind === 'text' ? 'txt' : 'png';
            additions = result.urls.map((item, i) => {
                const url = typeof item === 'string' ? item : item?.url || '';
                return canvasCore.stripImageGenerationMeta(canvasCore.copyMediaSizeFields(item, {url, name:(typeof item === 'object' && item.name) || `output-${i + 1}.${ext}`, kind:(typeof item === 'object' && item.kind) || result.kind, generatedResult:true, ...(typeof item === 'object' && item.mime_type ? {mime_type:item.mime_type} : {})}));
            }).filter(item => item.url);
            outputSlot = canvasCore.liveSmartNode(outputSlot);
            outputSlot.images = nonPreviewOutputImages(outputSlot.images);
            replaceOutputsToNodeWithHistory(outputSlot, additions, result.kind, meta, {skipShift:Boolean(ctx?.nodeId)});
        }
        outputSlot = refreshSlot();
        if(!result.serverApplied) canvasCore.markSmartNodeComplete(outputSlot, meta, true);
        canvasCore.clearSourceBusyStateIfDownstreamDone(canvasCore.liveSmartNode(rootNode));
        if(runPath?.states) {
            runPath.states[edgeKey] = 'done';
            scheduleConnectionLayerRefresh();
        }
        // #441：轮询已逐任务结算，循环再写整轮记录会重复记账并误消费其他任务的占位。
        if(!taskHistoryOwned && !result.serverApplied && !outputSlot._serverGenerationHistoryRecorded) addSmartGenerationHistory({run:{...runLog, kind:result.kind || logKind}, outputs:result.urls, runMs:nowMs() - runLogStart});
        delete outputSlot._serverGenerationHistoryRecorded;
        return rememberRoundOutputs(ctx, outputSlot, additions);
    } catch(e) {
        if(!e?.smartCascadeStopped){
            outputSlot = refreshSlot();
            outputSlot.queued = false;
            outputSlot.pending = 0;
            outputSlot.running = false;
        }
        throw e;
    } finally {
        if(projectId === null || canvasCore.canvasId === projectId) settings = previousSettings;
    }
}

function appendCascadeRefsToReceiver(node, refs, ctx=canvasCore.smartLoopContext){
    if(!node || !refs?.length) return [];
    const additions = refs
        .filter(ref => ref?.url)
        .map((ref, i) => canvasCore.stripImageGenerationMeta({
            asset_id:ref.asset_id || '',
            url:ref.url,
            name:ref.name || `output-${i + 1}.png`,
            kind:ref.kind || (isVideoMediaItem(ref) ? 'video' : 'image')
        }));
    if(!additions.length) return [];
    replaceOutputsToNodeWithHistory(node, additions, canvasCore.mediaKindForUrls(additions, additions.some(isVideoMediaItem) ? 'video' : 'image'), null, {skipShift:Boolean(ctx?.nodeId)});
    canvasCore.render();
    return rememberRoundOutputs(ctx, node, additions);
}

function cascadeRefsFromOutputs(outputs, targetNode){
    return (outputs || []).filter(img => img?.url).map((img, index) => ({
        asset_id:img.asset_id || '',
        url:img.url,
        name:img.name || `图${index + 1}`,
        kind:img.kind || 'image',
        role:`image_${index + 1}`,
        nodeId:targetNode?.id || '',
        imageIndex:targetNode ? (targetNode.images || []).length - outputs.length + index : index
    }));
}

function smartCascadeStopText(stopping=false){
    return stopping ? tr('smart.stopping') : tr('smart.stopRun');
}

function smartCascadeAbortError(){
    const err = new Error(tr('smart.oneClickStopped'));
    err.smartCascadeStopped = true;
    return err;
}

function throwIfSmartCascadeStopRequested(runState=null){
    if(runState?.stopRequested || (typeof canvas !== 'undefined' && canvas?.versionRestoreRequiresReload)) throw smartCascadeAbortError();
}

function requestSmartCascadeStop(loopId=''){
    const runState = loopId ? smartCascadeRunForLoop(loopId) : ([...canvasCore.smartCascadeRuns.values()].pop() || null);
    if(!runState) return;
    if(runState.stopRequested) return;
    runState.stopRequested = true;
    toast(tr('smart.stopRequested'));
    canvasCore.render();
}

function smartCascadeParallelLimit(chain=[]){
    return 6;
}

async function runSmartCascadeRoundsWithLimit(roundIndexes, limit, runner, runState=null){
    let next = 0;
    const workerCount = Math.max(1, Math.min(Number(limit) || 1, roundIndexes.length));
    const workers = Array.from({length:workerCount}, async () => {
        while(next < roundIndexes.length){
            if(runState?.stopRequested) break;
            const roundOffset = next++;
            const current = roundIndexes[roundOffset];
            try {
                await runner(current, roundOffset);
            } catch(e) {
                if(e?.smartCascadeStopped) break;
                throw e;
            }
        }
    });
    await Promise.all(workers);
}

async function runSmartCascade(targetNode=null, resolveImageRequest=null){
    const tail = targetNode || selectedNode();
    if(!canRunSmartCascade(tail)){ toast(tr('smart.cascadeTailRequired')); return; }
    savePromptDraftForCurrent();
    const graph = smartCascadeGraphForTail(tail);
    const chain = graph.path;
    const loop = resolveSmartCascadeLoop(tail.id);
    const loopId = loop?.node?.id || '';
    if(loopId && smartCascadeIsLoopRunning(loopId)){ requestSmartCascadeStop(loopId); return; }
    if(!loopId && smartCascadeAnyRunning()){ requestSmartCascadeStop(); return; }
    const directLoopTargetRun = Boolean(loop && isDirectLoopTargetRun(loop, tail, graph));
    const singleNodeLoopRun = Boolean(loop && (chain.length === 1 || directLoopTargetRun));
    if(!graph.edges.length && !singleNodeLoopRun){ toast(tr('smart.loopNoChain')); return; }
    const originalSelected = canvasState.selectedId;
    const originalSettings = cloneSmartSettings(settings);
    const originalPromptHtml = canvasCore.promptInput.innerHTML;
    const runKey = loopId || `cascade-${Date.now()}-${Math.random().toString(36).slice(2, 8)}`;
    const runState = {runKey, loopId, stopRequested:false, runPath:null};
    canvasCore.smartCascadeRuns.set(runKey, runState);
    smartCascadeSilentSelection = true;
    runBtn.disabled = true;
    pushUndo();
    const totalRounds = loop?.count || 1;
    const startIndex = Math.max(1, Number(loop?.node?.loopStart) || 1);
    const batchSize = loop?.node?.imageInput ? Math.max(1, Math.min(100, Number(loop.node.imageBatchSize) || 1)) : 1;
    const endIndex = startIndex + (totalRounds - 1) * batchSize;
    const loopMode = loop?.mode === 'parallel' ? 'parallel' : 'serial';
    const parallelLimit = loopMode === 'parallel' && totalRounds > 1 ? smartCascadeParallelLimit(chain) : 1;
    const projectCanvas = canvas?.format === 'firefly-canvas-v1';
    const projectId = projectCanvas ? canvasCore.canvasId : null;
    const roundFailures = [];
    const requireLoopTarget = (existing=null) => {
        throwIfSmartCascadeStopRequested(runState);
        if(!projectCanvas || !singleNodeLoopRun) return;
        if(canvasCore.canvasId !== projectId || [tail, loop.node, existing].filter(Boolean)
            .some(node => !canvasState.nodes.some(live => live.id === node.id))) throw smartCascadeAbortError();
    };
    const precreateSingleSlots = !projectCanvas && singleNodeLoopRun && loopMode === 'parallel' && totalRounds > 1 && parallelLimit > 1;
    let singleLoopSlots = [];
    if(singleNodeLoopRun){
        runState.runPath = {states:{}};
    }
    if(singleNodeLoopRun){
        singleLoopSlots = Array.from({length:totalRounds}, (_, round) => {
            const loopIndex = startIndex + round * batchSize;
            const slot = loopOutputSlotForRound(tail, loop.node, loopIndex, round);
            return slot && !projectCanvas ? tagLoopOutputSlot(slot, tail, loop.node, loopIndex, round) : slot;
        });
        singleLoopSlots.filter(Boolean).forEach(slot => { runState.runPath.states[`${tail.id}->${slot.id}`] = 'wait'; });
        if(precreateSingleSlots){
            for(let slotOffset = 0; slotOffset < totalRounds; slotOffset++){
                if(singleLoopSlots[slotOffset]) continue;
                const loopIndex = startIndex + slotOffset * batchSize;
                singleLoopSlots[slotOffset] = createLoopOutputSlot(tail, loopIndex, slotOffset, {queued:true, loopNode:loop.node, slotIndex:slotOffset, runState});
            }
        }
        if(!projectCanvas) canvasCore.render();
    }
    if(!singleNodeLoopRun){
        const runStates = {};
        if(loop?.node?.id && graph.root?.id) runStates[`${loop.node.id}->${graph.root.id}`] = 'wait';
        graph.edges.forEach(edge => { runStates[edge.key] = 'wait'; });
        runState.runPath = {states:runStates};
        scheduleConnectionLayerRefresh();
        updateComposer();
    }
    try {
        const roundContext = loopIndex => loop
            ? {index:loopIndex, total:endIndex, nodeId:loop.node.id, forceWorkflow:chain.length > 1 && !singleNodeLoopRun, runState, roundOutputs:new Map()}
            : {runState, roundOutputs:new Map()};
        const runRound = async (loopIndex=startIndex, options={}) => {
            throwIfSmartCascadeStopRequested(runState);
            const ctx = options.ctx || roundContext(loopIndex);
            if(parallelLimit === 1) canvasCore.smartLoopContext = ctx;
            if(singleNodeLoopRun){
                const slotIndex = Math.max(0, Math.floor((loopIndex - startIndex) / batchSize));
                const existing = options.outputTarget || singleLoopSlots[slotIndex] || loopOutputSlotForRound(tail, loop.node, loopIndex, slotIndex);
                // A rejected round must not create or tag a placeholder; earlier rounds stand.
                requireLoopTarget(existing);
                const prepared = options.prepared || (projectCanvas ? await prepareLoopRoundRequest(loop.node, tail, ctx, resolveImageRequest, existing) : null);
                requireLoopTarget(existing);
                const root = canvasCore.liveSmartNode(tail);
                const loopNode = canvasCore.liveSmartNode(loop.node);
                const refs = refsForDirectLoopRound(loopNode, loopIndex, endIndex);
                if(directLoopTargetRun && parallelLimit === 1) showDirectLoopRoundPreview(loopNode, root, refs, loopIndex, endIndex);
                const outputTarget = tagLoopOutputSlot(canvasCore.liveSmartNode(existing) || createLoopOutputSlot(root, loopIndex, slotIndex, {loopNode, slotIndex, runState}),
                    root, loopNode, loopIndex, slotIndex);
                singleLoopSlots[slotIndex] = outputTarget;
                try {
                    await runLoopRoundIntoSlot(loopNode, root, outputTarget, loopIndex, ctx, resolveImageRequest, prepared);
                } catch(error){
                    if(!error?.loopRoundFailed) throw error;
                    roundFailures.push({index:loopIndex, message:error.message || tr('smart.errRunFailed')});
                    runState.runPath.states[`${root.id}->${outputTarget.id}`] = 'failed';
                    scheduleConnectionLayerRefresh();
                }
                return;
            }
            const producedRefs = new Map();
            const runBranch = async (source, incomingRefs=[]) => {
                throwIfSmartCascadeStopRequested(runState);
                let targets = graph.children.get(source.id) || [];
                const loopPrompts = isSmartImageNode(source) ? upstreamLoopPromptNodesFor(source) : [];
                const sourceLoopPrompts = isSmartImageNode(source) ? relayLoopPromptNodesForTarget(source) : [];
                if(runState.runPath && sourceLoopPrompts.length && source?.id){
                    sourceLoopPrompts.forEach(loopNode => {
                        runState.runPath.states[`${loopNode.id}->${source.id}`] = 'done';
                    });
                    scheduleConnectionLayerRefresh();
                }
                if(loopPrompts.length && targets.length > 1){
                    const firstLoop = loopPrompts[0];
                    const startBase = Math.max(1, Number(firstLoop.loopStart) || 1);
                    const currentIndex = Math.max(1, Number(ctx?.index || startBase) || startBase);
                    const selectedTarget = targets[(currentIndex - 1) % targets.length];
                    if(runState.runPath && firstLoop?.id && source?.id){
                        runState.runPath.states[`${firstLoop.id}->${source.id}`] = 'done';
                        scheduleConnectionLayerRefresh();
                    }
                    targets = [selectedTarget].filter(Boolean);
                }
                let sharedRefs = incomingRefs;
                for(let index = 0; index < targets.length; index++){
                    throwIfSmartCascadeStopRequested(runState);
                    const target = targets[index];
                    const edgeKey = `${source.id}->${target.id}`;
                    let outputs = [];
                    const targetChildren = (graph.children.get(target.id) || []).filter(child => child && child.type !== NODE_TYPE_LOOP);
                    const targetIsLeaf = target.type !== NODE_TYPE_LOOP && targetChildren.length === 0;
                    const relayLoops = isSmartImageNode(source) && isSmartImageNode(target)
                        ? relayLoopPromptNodesForEdge(source, target)
                        : [];
                    const stepCtx = relayLoops.length && isSmartImageNode(target)
                        ? {...(ctx || {}), appendLoopOutputs:Boolean(ctx?.nodeId && targetIsLeaf), relayPromptNodeIds:[...new Set([...(ctx?.relayPromptNodeIds || []), ...relayLoops.map(n => n.id)])]}
                        : {...(ctx || {}), appendLoopOutputs:Boolean(ctx?.nodeId && targetIsLeaf)};
                    try {
                        if(runState.runPath && relayLoops.length && source?.id && isSmartImageNode(target)){
                            relayLoops.forEach(loopNode => {
                                runState.runPath.states[`${loopNode.id}->${source.id}`] = 'done';
                            });
                            scheduleConnectionLayerRefresh();
                        }
                        if(runState.runPath){
                            runState.runPath.states[edgeKey] = 'active';
                            scheduleConnectionLayerRefresh();
                        }
                        if(target.type === NODE_TYPE_LOOP){
                            outputs = outputImagesForNode(source, true, ctx).filter(img => img?.url);
                            sharedRefs = cascadeRefsFromOutputs(outputs, source);
                        } else if(index === 0){
                            outputs = await runCascadeStepIntoNode(source, target, incomingRefs, stepCtx, resolveImageRequest);
                            sharedRefs = cascadeRefsFromOutputs(outputs, target);
                        } else {
                            outputs = appendCascadeRefsToReceiver(target, sharedRefs, stepCtx);
                        }
                    } catch(err) {
                        if(/缺少提示词|需要输入文本|need prompt/i.test(err.message || '') && incomingRefs.length){
                            outputs = appendCascadeRefsToReceiver(target, incomingRefs, stepCtx);
                            if(index === 0){
                                sharedRefs = cascadeRefsFromOutputs(outputs, target);
                            }
                        } else {
                            throw err;
                        }
                    }
                    if(runState.runPath){
                        runState.runPath.states[edgeKey] = 'done';
                        scheduleConnectionLayerRefresh();
                    }
                    const refs = target.type === NODE_TYPE_LOOP ? sharedRefs : (index === 0 ? sharedRefs : cascadeRefsFromOutputs(outputs, target));
                    producedRefs.set(target.id, refs);
                    throwIfSmartCascadeStopRequested(runState);
                    await runBranch(target, refs);
                }
            };
            const rootRefs = defaultReferenceImagesFor(graph.root, true, ctx).filter(img => img?.url);
            producedRefs.set(graph.root.id, rootRefs);
            await runBranch(graph.root, rootRefs);
        };
        const roundIndexes = Array.from({length:totalRounds}, (_, round) => startIndex + round * batchSize);
        if(loopMode === 'parallel' && totalRounds > 1){
            let roundContexts = [];
            let prepared = [];
            if(projectCanvas && singleNodeLoopRun){
                roundContexts = roundIndexes.map(roundContext);
                // A rejected round must leave no placeholders or submissions from this batch.
                prepared = await Promise.all(roundIndexes.map((index, offset) => prepareLoopRoundRequest(loop.node, tail,
                    roundContexts[offset], resolveImageRequest, singleLoopSlots[offset], true)));
                await Promise.all(prepared.map(round => round.verify()));
                requireLoopTarget();
                singleLoopSlots.forEach(requireLoopTarget);
                if(!prepared.every(round => round.isVerified())) throw new Error(tr('smart.generationInputChanged'));
                const root = canvasCore.liveSmartNode(tail);
                const loopNode = canvasCore.liveSmartNode(loop.node);
                singleLoopSlots = roundIndexes.map((index, offset) => {
                    const slot = canvasCore.liveSmartNode(singleLoopSlots[offset]);
                    return slot ? tagLoopOutputSlot(slot, root, loopNode, index, offset)
                        : createLoopOutputSlot(root, index, offset, {queued:true, loopNode, slotIndex:offset, runState});
                });
                canvasCore.render();
            }
            let fatalError;
            await runSmartCascadeRoundsWithLimit(roundIndexes, parallelLimit, async (loopIndex, roundOffset) => {
                try {
                    await runRound(loopIndex, {outputTarget:singleLoopSlots[roundOffset] || null,
                        ctx:roundContexts[roundOffset], prepared:prepared[roundOffset]});
                } catch(error){
                    if(!projectCanvas || !singleNodeLoopRun) throw error;
                    fatalError ??= error;
                    runState.stopRequested = true;
                }
            }, runState);
            if(fatalError) throw fatalError;
        } else {
            for(const loopIndex of roundIndexes){
                throwIfSmartCascadeStopRequested(runState);
                await runRound(loopIndex);
            }
        }
        throwIfSmartCascadeStopRequested(runState);
        if(parallelLimit === 1) canvasCore.smartLoopContext = null;
        canvasState.selectedId = '';
        canvasState.selectedIds = [];
        canvasState.selectedImage = {nodeId:'', index:-1};
        canvasState.activeComposerSubject = null;
        canvasState.lastComposerNodeId = '';
        composer.classList.remove('open');
        settings = originalSettings;
        canvasCore.promptInput.innerHTML = originalPromptHtml;
        canvasCore.scheduleSave();
        if(roundFailures.length){
            toast(canvasCore.trf('smart.loopSomeRoundsFailed', {n:roundFailures.length, total:totalRounds,
                index:roundFailures[0].index, message:roundFailures[0].message.slice(0, 100)}));
        }else{
            toastSmartCascadeSuccess(totalRounds > 1
                ? canvasCore.trf(loopMode === 'parallel' ? 'smart.loopParallelRoundsDone' : 'smart.loopRunRoundsDone', {n:totalRounds})
                : tr('smart.loopRunDone'));
        }
    } catch(e) {
        if(parallelLimit === 1 && canvasCore.smartLoopContext?.runState === runState) canvasCore.smartLoopContext = null;
        if(!canvas?.versionRestoreRequiresReload && (!projectCanvas || canvasCore.canvasId === projectId)){
            canvasState.selectedId = originalSelected;
            settings = originalSettings;
            canvasCore.promptInput.innerHTML = originalPromptHtml;
            toast(e?.smartCascadeStopped ? tr('smart.oneClickStopped') : (e.message || tr('smart.errRunFailed')).slice(0, 160));
        }
    } finally {
        if(canvasCore.smartCascadeRuns.get(runKey) === runState) canvasCore.smartCascadeRuns.delete(runKey);
        if(!projectCanvas || canvasCore.canvasId === projectId){
            smartCascadeSilentSelection = false;
            syncRunButtonState();
            if(directLoopTargetRun) finishLoopTargetPreviewState(tail);
            canvasCore.scheduleSave();
            canvasCore.render();
        }
    }
}

function runSmartCascadeFromLoop(loopId, resolveImageRequest){
    const loop = canvasState.nodes.find(n => n.id === loopId && n.type === NODE_TYPE_LOOP);
    if(!loop){ toast(tr('smart.loopNodeNotFound')); return; }
    const tail = cascadeTailForLoop(loop.id);
    if(!tail){ toast(tr('smart.loopNeedsTail')); return; }
    canvasState.selectedId = tail.id;
    canvasState.selectedIds = [];
    canvasState.selectedImage = {nodeId:'', index:-1};
    runSmartCascade(tail, resolveImageRequest);
}

// 这些名字本来属于本模块，#200 从 smart-canvas.js 搬回（核心不引用它们，纯搬家）。
const composer = document.getElementById('composer');
const runBtn = document.getElementById('runBtn');
function smartCascadePathForCtx(ctx=null){
    return ctx?.runState?.runPath || ctx?.runPath || null;
}
function smartLoopRoundSettings(runSettings, ctx=canvasCore.smartLoopContext){
    const next = {...(runSettings || {})};
    const imageCountEngine = canvasCore.isApiLikeEngine(next.engine)
        ? next.apiKind !== 'video'
        : next.engine === 'modelscope';
    if(ctx?.nodeId && imageCountEngine){
        next.count = 1;
    }
    return next;
}
function selfReferenceImagesForNode(node, consume=false, ctx=canvasCore.smartLoopContext){
    return outputImagesForNode(node, consume, ctx).filter(img => img?.url);
}
function upstreamLoopPromptNodesFor(node){
    return promptInputNodesFor(node).filter(input => input?.type === NODE_TYPE_LOOP && input.showPrompt);
}
function rememberRoundOutputs(ctx, node, outputs){
    if(!ctx || !node?.id || !Array.isArray(outputs)) return outputs || [];
    if(!ctx.roundOutputs || typeof ctx.roundOutputs.set !== 'function') ctx.roundOutputs = new Map();
    ctx.roundOutputs.set(node.id, outputs.filter(img => img?.url).map(img => ({...img})));
    return outputs;
}
