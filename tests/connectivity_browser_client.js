(function(){
    'use strict';
    const query = new URLSearchParams(location.search);
    // #214：探针默认关闭（纯诊断，会显著拖慢 runner 并干扰时序）；需要取证时
    // 页面 URL 追加 ?probe214=1 即可重新启用全部包装/采样/trap。
    const probeEnabled = query.has('probe214');
    const projectId = query.get('project') || '';
    const browserRole = query.get('role') || 'probe';
    const result = {
        kind: 'final',
        role: browserRole,
        result_id: `connectivity-${Date.now().toString(36)}-${Math.random().toString(36).slice(2)}`,
        clientScriptLoaded: true,
        viewport: {width: innerWidth, height: innerHeight},
        assertions: [],
        errors: [],
        diagnostics: [],
        pass: false,
    };
    let posted = false;
    const sleep = ms => new Promise(resolve => setTimeout(resolve, ms));
    const assertion = (name, pass, actual) => result.assertions.push({name, pass:Boolean(pass), actual});
    const evalCanvas = () => { try { return eval('canvas'); } catch(_) { return null; } };
    const evalFn = name => { try { const f = eval(name); return typeof f === 'function' ? f : null; } catch(_) { return null; } };
    // #214 probe (diagnostics only, no behavior/assertion changes): wrap the app's
    // history-card creation and node-mutation entry points to identify (a) which
    // call path creates task-less failed history cards and (b) which path clears
    // gen-conn.images after the concurrent stage completes.
    const probe214 = {events: []};
    function probeInstall(){
        const t0 = performance.now();
        probe214.t0 = t0;
        const ts = () => Math.round(performance.now() - t0);
        const snap = () => {
            try {
                const c = evalCanvas();
                const n = (c?.nodes || []).find(x => x.id === 'gen-conn');
                return {
                    images: (n?.images || []).map(i => String(i.url || i.name || '').slice(-20)),
                    imagesFull: JSON.stringify((n?.images || []).map(i => Object.fromEntries(Object.entries(i || {}).filter(([k]) => ['url','name','asset_id','preview_url','status','kind'].includes(k))))).slice(0, 600),
                    pending: n?.pending ?? null,
                    pendingTasks: (n?.pendingTasks || []).map(p => String(p.taskId || '').slice(-8)),
                    pendingLogs: (c?.history || []).filter(l => l.status === 'pending').map(l => String(l.id || '').slice(-8) + ':' + String(l.request?.task_id || l.task_id || '-').slice(-8)),
                    history: (c?.history || []).map(l => String(l.status) + '|' + String(l.task_id || l.request?.task_id || '-').slice(-8) + '|' + String(l.prompt || '').slice(0, 12)),
                };
            } catch(_) { return null; }
        };
        const record = event => probe214.events.push(Object.assign({t: ts()}, event));
        const origAdd = evalFn('addSmartGenerationHistory');
        if (typeof origAdd === 'function') {
            window.addSmartGenerationHistory = function(opts = {}){
                const before = snap();
                const stack = (new Error().stack || '').split('\n').slice(2, 5).map(s => s.trim()).join(' <- ');
                record({type: 'addHistory', prompt: String(opts.run?.prompt || '').slice(0, 20), outputs: (opts.outputs || []).length, error: String(opts.error || '').slice(0, 80), stack, before});
                return origAdd.call(this, opts);
            };
        }
        const origAbsorb = evalFn('absorbProjectGenerationResult');
        if (typeof origAbsorb === 'function') {
            window.absorbProjectGenerationResult = function(result, taskId = ''){
                const before = snap();
                const out = origAbsorb.call(this, result, taskId);
                const after = snap();
                record({type: 'absorb', task: String(taskId || '').slice(-8), status: result?.status, recorded: Boolean(result?.history_recorded), revision: result?.project_revision, fnImages: (result?.final_node?.images || []).length, imgBefore: before?.images?.length, imgAfter: after?.images?.length, changed: (before?.images?.length) !== (after?.images?.length)});
                return out;
            };
        }
        const origMerge = evalFn('applyMergedServerCanvas');
        if (typeof origMerge === 'function') {
            window.applyMergedServerCanvas = function(serverCanvas){
                const before = snap();
                const out = origMerge.call(this, serverCanvas);
                const after = snap();
                record({type: 'merge', revision: serverCanvas?.revision, imgBefore: before?.images?.length, imgAfter: after?.images?.length, changed: (before?.images?.length) !== (after?.images?.length), images: after?.images});
                return out;
            };
        }
        const origSaveCore = evalFn('saveCoreCanvasIncrementally');
        if (typeof origSaveCore === 'function') {
            window.saveCoreCanvasIncrementally = async function(storageCanvas){
                const out = await origSaveCore.apply(this, arguments);
                try {
                    const n = ((storageCanvas || {}).nodes || []).find(x => x.id === 'gen-conn');
                    record({type: 'saveCore', sentImages: JSON.stringify((n?.images || []).map(i => ({url: String(i?.url || '').slice(-20), name: i?.name, asset_id: i?.asset_id}))).slice(0, 400)});
                } catch(_){}
                return out;
            };
        }
        const origMergeReload = evalFn('mergeReloadCanvasNow');
        if (typeof origMergeReload === 'function') {
            window.mergeReloadCanvasNow = async function(...args){
                record({type: 'mergeReload', args: JSON.stringify(args).slice(0, 120)});
                return origMergeReload.apply(this, args);
            };
        }
        const origFetch = window.fetch;
        window.fetch = async function(url, opts){
            const u = String(url);
            if(!/^\/api\//.test(u) && !u.startsWith('/__')) {
                const res = await origFetch.apply(this, arguments);
                return res;
            }
            record({type: 'api', url: u.slice(0, 90), method: opts?.method || 'GET'});
            return origFetch.apply(this, arguments);
        };
        const origSyncLive = evalFn('syncLiveProjectMediaReferences');
        if (typeof origSyncLive === 'function') {
            window.syncLiveProjectMediaReferences = function(storageCanvas, materializedCanvas){
                const node = ((canvasState?.nodes) || []).find(x => x.id === 'gen-conn');
                const before = JSON.stringify((node?.images || []).map(i => ({url: i?.url ? String(i.url).slice(-12) : null, keys: Object.keys(i || {}).sort()})));
                origSyncLive.apply(this, arguments);
                const afterNode = ((canvasState?.nodes) || []).find(x => x.id === 'gen-conn');
                const after = JSON.stringify((afterNode?.images || []).map(i => ({url: i?.url ? String(i.url).slice(-12) : null, keys: Object.keys(i || {}).sort()})));
                if (before !== after) record({type: 'syncLive', before, after, matKeys: JSON.stringify(Object.keys((node && materializedCanvas ? (materializedCanvas.nodes || []).find(x => x.id === 'gen-conn') : {}) || {}).sort()).slice(0, 200)});
            };
        }
        const origMergeImages = evalFn('mergeSmartImageLists');
        if (typeof origMergeImages === 'function') {
            window.mergeSmartImageLists = function(localImgs, remoteImgs){
                const out = origMergeImages.apply(this, arguments);
                if ((localImgs || []).length || (remoteImgs || []).length) {
                    record({type: 'mergeImages', out: JSON.stringify((out || []).map(i => ({url: i?.url ? String(i.url).slice(-12) : null, keys: Object.keys(i || {}).sort().join('.')})))});
                }
                return out;
            };
        }
        const origResumePersist = evalFn('resumeSmartPersistencePendingTasks');
        if (typeof origResumePersist === 'function') {
            window.resumeSmartPersistencePendingTasks = function(nodes){
                const keyCount = (typeof smartPendingPersistenceKeys !== 'undefined' && smartPendingPersistenceKeys) ? smartPendingPersistenceKeys.size : -1;
                const out = origResumePersist.apply(this, arguments);
                record({type: 'resumePersist', keys: keyCount, nodeImgs: JSON.stringify((((nodes || []).find(n => n.id === 'gen-conn') || {}).images || []).map(i => ({url: i?.url ? String(i.url).slice(-12) : null, keys: Object.keys(i || {}).sort().join('.')})))});
                return out;
            };
        }
        const origMarkAutosave = evalFn('markAutosaveSaved');
        if (typeof origMarkAutosave === 'function') {
            window.markAutosaveSaved = function(...args){
                const out = origMarkAutosave.apply(this, args);
                const node = ((canvasState?.nodes) || []).find(x => x.id === 'gen-conn');
                record({type: 'markAutosave', imgs: JSON.stringify((node?.images || []).map(i => ({url: i?.url ? String(i.url).slice(-12) : null, keys: Object.keys(i || {}).sort().join('.')})))});
                return out;
            };
        }
        const trap = evalFn(`(() => {
            const rawToProxy = new Map();
            const events = [];
            const t0 = performance.now();
            let lastArr = null;
            let lastLen = -1;
            function makeProxy(target, label){
                if(!target || typeof target !== 'object') return target;
                if(rawToProxy.has(target)) return rawToProxy.get(target);
                const p = new Proxy(target, {
                    get(t, k, r){ return Reflect.get(t, k, r); },
                    set(t, k, v, r){
                        const ks = String(k);
                        if(ks === 'url' || ks === 'preview_url' || ks === 'asset_id'){
                            events.push({op: 'set', label, key: ks, t: Math.round(performance.now() - t0), stack: String((new Error().stack || '').split('\\n').slice(1, 5)).join(' | ')});
                        }
                        return Reflect.set(t, k, v, r);
                    },
                    deleteProperty(t, k){
                        const ks = String(k);
                        if(ks === 'url' || ks === 'preview_url' || ks === 'asset_id' || ks === 'src'){
                            events.push({op: 'del', label, key: ks, t: Math.round(performance.now() - t0), stack: String((new Error().stack || '').split('\\n').slice(1, 5)).join(' | ')});
                        }
                        return Reflect.deleteProperty(t, k);
                    }
                });
                rawToProxy.set(target, p);
                return p;
            }
            const iv = setInterval(() => {
                try {
                    const nodes = (typeof canvasState !== 'undefined' && canvasState && canvasState.nodes) || [];
                    if(!Array.isArray(nodes)) return;
                    const node = nodes.find(n => n && n.id === 'gen-conn');
                    if(!node) return;
                    const arr = node.images;
                    if(arr !== lastArr){
                        events.push({op: 'arr-swap', t: Math.round(performance.now() - t0), fromLen: lastLen, toLen: Array.isArray(arr) ? arr.length : -1, keys: Array.isArray(arr) ? JSON.stringify(arr.map(i => Object.keys(i || {}).sort().join('.') || i)) : String(arr)});
                        lastArr = arr;
                        lastLen = Array.isArray(arr) ? arr.length : -1;
                    } else if(Array.isArray(arr) && arr.length !== lastLen){
                        events.push({op: 'arr-len', t: Math.round(performance.now() - t0), fromLen: lastLen, toLen: arr.length});
                        lastLen = arr.length;
                    }
                    (Array.isArray(arr) ? arr : []).forEach((img, i) => {
                        if(!img || typeof img !== 'object') return;
                        const w = makeProxy(img, 'gen-conn.img' + i);
                        if(w !== arr[i]) arr[i] = w;
                    });
                } catch(e){ events.push({op: 'err', t: Math.round(performance.now() - t0), error: String(e)}); }
            }, 10);
            const api = () => events;
            api.events = events;
            api.stop = () => { clearInterval(iv); };
            return api;
        })()`);
        if (trap && trap.stop) {
            const iv2 = setInterval(() => {
                try {
                    const evs = trap.events.splice(0, trap.events.length);
                    if (evs.length) record({type: 'trap', items: evs.slice(0, 40)});
                } catch(_){}
            }, 200);
            result.diagnostics.push('probe214v5_trap_installed=' + Boolean(trap));
        } else {
            result.diagnostics.push('probe214v5_trap_installed=false');
        }
        const origSave = evalFn('saveCanvas');
        if (typeof origSave === 'function') {
            window.saveCanvas = async function(...args){
                const before = snap();
                try {
                    const out = await origSave.apply(this, args);
                    record({type: 'save', imgAtSave: before?.images?.length});
                    return out;
                } catch(error){
                    record({type: 'save', imgAtSave: before?.images?.length, error: String(error?.message || error)});
                    throw error;
                }
            };
        }
        let lastSig = '';
        probe214.timer = setInterval(() => {
            const s = snap();
            if (!s) return;
            const sig = JSON.stringify(s);
            if (sig !== lastSig){ lastSig = sig; record({type: 'state', snap: s}); }
        }, 50);
    }
    async function waitFor(predicate, timeout=15000){
        const deadline = performance.now() + timeout;
        while(performance.now() < deadline){
            try { if(await predicate()) return true; } catch(_) {}
            await sleep(60);
        }
        return false;
    }
    async function postResult(){
        if(posted) return;
        posted = true;
        result.pass = result.errors.length === 0 && result.assertions.every(item => item.pass);
        await fetch('/__conversation_browser_results', {
            method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify(result)
        }).catch(error => result.errors.push(`result upload: ${error.message}`));
    }
    function smartSettings(){
        try { return eval('settings'); } catch(_) { return null; }
    }
    function nodeById(id){
        return (evalCanvas()?.nodes || []).find(n => n.id === id);
    }
    function pillText(controlClass){
        return document.querySelector(`#dynamicParams .${controlClass} .smart-pill span`)?.textContent?.trim() || '';
    }
    function clickPill(controlClass){
        const el = document.querySelector(`#dynamicParams .${controlClass} .smart-pill`);
        if(!el) return false;
        el.click();
        return true;
    }
    function clickParam(controlClass, param, value){
        const btn = [...document.querySelectorAll(`#dynamicParams .${controlClass} [data-smart-param="${param}"][data-smart-value="${value}"]`)][0];
        if(!btn) return false;
        btn.click();
        return true;
    }
    async function run(){
        if(!await waitFor(() => (evalCanvas()?.nodes || []).length >= 3, 20000)) return;
        if(browserRole === 'secondary'){
            await fetch('/__multiclient_ready', {method:'POST'});
            let observedTaskIds = [];
            const observedBothPending = await waitFor(() => {
                const current = nodeById('gen-conn');
                const pending = current?.pendingTasks || [];
                const logs = evalCanvas()?.history || [];
                const ids = pending.map(item => String(item.taskId || '')).filter(Boolean);
                if(ids.length < 2 || !ids.every(id => logs.some(log => log.status === 'pending' && String(log.request?.task_id || '') === id))) return false;
                observedTaskIds = ids;
                evalFn('openSmartCanvasLog')?.();
                return ids.every(id => document.querySelector(`[data-history-cancel-task="${CSS.escape(id)}"]`));
            }, 30000);
            assertion('second client renders one independent status card per overlapping task', observedBothPending, {
                observedTaskIds,
                pending:nodeById('gen-conn')?.pendingTasks || [],
                logs:(evalCanvas()?.history || []).filter(log => log.status === 'pending').map(log => ({id:log.id, task:log.request?.task_id})),
            });
            if(observedBothPending) await fetch('/__multiclient_observed', {method:'POST'});
            const observedIndependentTerminals = await waitFor(() => {
                if(observedTaskIds.length < 2) return false;
                const logs = evalCanvas()?.history || [];
                const states = observedTaskIds.map(id => logs.find(log => String(log.task_id || log.request?.task_id || '') === id)?.status || '');
                return states.includes('cancelled') && states.includes('succeeded');
            }, 60000);
            const terminalStates = observedTaskIds.map(id => {
                const log = (evalCanvas()?.history || []).find(item => String(item.task_id || item.request?.task_id || '') === id);
                return {taskId:id, status:log?.status || ''};
            });
            assertion('second client merges remote cancelled and succeeded records by task identity', observedIndependentTerminals, terminalStates);
            assertion('second client clears only terminal pending identities', !(nodeById('gen-conn')?.pendingTasks || []).some(item => observedTaskIds.includes(String(item.taskId || ''))), nodeById('gen-conn')?.pendingTasks || []);
            return;
        }
        if(sessionStorage.getItem('t09-submission-recovery-phase') === 'verify'){
            if (probeEnabled) probeInstall();
            const carried = JSON.parse(sessionStorage.getItem('t09-submission-recovery-result') || '{}');
            result.assertions.push(...(carried.assertions || []));
            result.errors.push(...(carried.errors || []));
            result.diagnostics.push(...(carried.diagnostics || []));
            const recoveredAfterReload = await waitFor(() => {
                const current = nodeById('gen-conn');
                const logs = evalCanvas()?.history || [];
                return !(current?.generationSubmissions || []).length
                    && logs.some(log => log.status === 'succeeded' && String(log.prompt || '').includes('RESPONSE_LOST_RECOVERY'));
            }, 60000);
            const recoveredCaptured = await (await fetch('/__captured_requests')).json();
            assertion('reload replays an unknown submission with the same durable key', recoveredAfterReload, {
                submissions:nodeById('gen-conn')?.generationSubmissions || [],
                matchingLogs:(evalCanvas()?.history || []).filter(log => String(log.prompt || '').includes('RESPONSE_LOST_RECOVERY')).map(log => ({task:log.task_id, status:log.status})),
            });
            assertion('response-loss recovery invokes the fake adapter only once', recoveredCaptured.filter(item => String(item.prompt || '').includes('RESPONSE_LOST_RECOVERY')).length === 1, recoveredCaptured.filter(item => String(item.prompt || '').includes('RESPONSE_LOST_RECOVERY')).length);
            if(probe214.timer) clearInterval(probe214.timer);
            result.diagnostics.push(`probe214-verify=${JSON.stringify(probe214.events)}`);
            sessionStorage.removeItem('t09-submission-recovery-phase');
            sessionStorage.removeItem('t09-submission-recovery-result');
            return;
        }
        const secondaryReady = await waitFor(async () => {
            const response = await fetch('/__multiclient_ready');
            return response.ok && Boolean((await response.json()).ready);
        }, 20000);
        assertion('second real browser client is ready before overlap begins', secondaryReady, secondaryReady);
        const settings = smartSettings();
        if (probeEnabled) probeInstall();
        assertion('settings loaded', Boolean(settings), Boolean(settings));

        const mergeNode = evalFn('mergeSmartNode');
        const mergedOverlap = mergeNode?.(
            {id:'merge-probe', type:'smart-image', images:[{url:'project-media://merge-probe/existing.png'}], runFinishedAt:20, pending:0},
            {id:'merge-probe', type:'smart-image', images:[], pending:1, pendingTasks:[{taskId:'remote-live-task', count:1, kind:'image'}]},
            new Set(),
        );
        assertion('server merge preserves remote overlapping task beside completed local output', Boolean(
            mergedOverlap?.images?.some(item => item.url === 'project-media://merge-probe/existing.png')
            && mergedOverlap?.pendingTasks?.some(item => item.taskId === 'remote-live-task')
            && Number(mergedOverlap?.pending || 0) === 1
        ), mergedOverlap);

        const applyMergedCanvas = evalFn('applyMergedServerCanvas');
        const absorbGeneration = evalFn('absorbProjectGenerationResult');
        const probeNode = {id:'revision-probe', type:'smart-image', images:[{url:'project-media://revision-probe/local.png'}], runFinishedAt:10, pending:0};
        try {
            eval('canvasState.nodes').push(probeNode);
            applyMergedCanvas?.({
                revision:40,
                updated_at:Date.now(),
                nodes:[{...probeNode, images:[{url:'project-media://revision-probe/newest.png'}], runFinishedAt:40}],
                connections:[],
                logs:[],
            });
            await absorbGeneration?.({
                project_id:projectId,
                project_revision:39,
                registered_revision:38,
                result_node_id:'revision-probe',
                final_node:{...probeNode, images:[{url:'project-media://revision-probe/stale.png'}], runFinishedAt:39},
                history_record:{id:'revision-probe-history', task_id:'revision-probe-task', status:'succeeded', outputs:[]},
            });
            const revisionProbe = nodeById('revision-probe');
            assertion('delayed lower-revision generation response cannot overwrite merged newer node', Boolean(
                revisionProbe?.images?.some(item => item.url === 'project-media://revision-probe/newest.png')
                && !revisionProbe?.images?.some(item => item.url === 'project-media://revision-probe/stale.png')
            ), revisionProbe?.images);
        } finally {
            eval('canvasState.nodes').splice(0, eval('canvasState.nodes').length, ...eval('canvasState.nodes').filter(item => item.id !== 'revision-probe'));
            evalCanvas().nodes = eval('canvasState.nodes');
            evalCanvas().history = (evalCanvas().history || []).filter(item => item.id !== 'revision-probe-history');
        }

        const ref = nodeById('img-ref');
        assertion('img-ref node has reference image', Boolean(ref?.images?.length), JSON.stringify(ref?.images || []));

        document.querySelector('[data-id="prompt-conn"]')?.click();
        const promptNodeEditorReady = await waitFor(() => Boolean(document.querySelector('[data-id="prompt-conn"] .prompt-node-text')), 8000);
        const promptNodeEditor = document.querySelector('[data-id="prompt-conn"] .prompt-node-text');
        assertion('LLM prompt output remains directly editable', promptNodeEditorReady && promptNodeEditor?.readOnly === false, {ready:promptNodeEditorReady, readOnly:promptNodeEditor?.readOnly});
        if(promptNodeEditor){
            promptNodeEditor.value = 'edited prompt output';
            promptNodeEditor.dispatchEvent(new Event('input', {bubbles:true}));
        }
        assertion('editing the LLM prompt output updates the node text', nodeById('prompt-conn')?.text === 'edited prompt output', nodeById('prompt-conn')?.text);

        const genNode = document.querySelector('[data-id="gen-conn"]');
        genNode?.click();
        const composerOpen = await waitFor(() => document.querySelector('#composer')?.classList?.contains('open'), 8000);
        const paramsRendered = await waitFor(() => Boolean(document.querySelector('#dynamicParams .model-control .smart-pill')), 8000);
        await waitFor(() => Boolean(document.querySelector('#composer')?.style?.left && document.querySelector('#composer')?.style?.top), 1200);
        assertion('select gen-conn opens composer', composerOpen, composerOpen);
        assertion('dynamic params render model control', paramsRendered, paramsRendered);

        const shell = document.getElementById('shell');
        const toolbar = document.querySelector('.smart-toolbar');
        const minimap = document.getElementById('minimap');
        const shellBackground = getComputedStyle(shell).backgroundImage;
        // #598：画布去点阵，背景只剩 --page 底色。
        assertion('workspace keeps a flat page background', shellBackground === 'none', shellBackground);
        const toolbarChildren = [...(toolbar?.children || [])];
        const toolbarGroups = toolbarChildren.filter(child => child.classList.contains('smart-toolbar-group'));
        const toolbarDividers = toolbarChildren.filter(child => child.classList.contains('smart-toolbar-divider'));
        // #598：工具栏直接子元素只剩分组容器与分隔线（分隔线 = 组数 - 1）。
        assertion('workspace chrome remains one toolbar plus visible minimap', toolbarGroups.length >= 1 && toolbarDividers.length === toolbarGroups.length - 1 && toolbarChildren.every(child => child.classList.contains('smart-toolbar-group') || child.classList.contains('smart-toolbar-divider')) && [...document.querySelectorAll('.smart-back,.smart-undo,.smart-redo,.smart-settings,.smart-save,.smart-shortcut-toggle,.smart-log-toggle,.asset-toggle,#smartArrangeBtn,#smartExcelExportBtn,#smartMarkedToggle')].every(control => control.closest('.smart-toolbar') === toolbar) && getComputedStyle(minimap).display !== 'none', {toolbar:toolbarChildren.length, groups:toolbarGroups.length, minimap:getComputedStyle(minimap).display});

        const composer = document.getElementById('composer');
        const composerRect = composer.getBoundingClientRect();
        const selectedNodeRect = document.querySelector('[data-id="gen-conn"]')?.getBoundingClientRect();
        const shellRect = shell.getBoundingClientRect();
        const composerCssWidth = Number.parseFloat(getComputedStyle(composer).width || '0');
        const visibleParamControls = [...document.querySelectorAll('#dynamicParams > *')].filter(control => {
            const rect = control.getBoundingClientRect();
            return rect.width > 0 && rect.height > 0;
        });
        const paramRects = visibleParamControls.map(control => control.getBoundingClientRect());
        const mainControlEls = [...document.querySelectorAll('#dynamicParams .smart-pill,#dynamicParams .setting-check,#dynamicParams .trusted-src-pill,#dynamicParams .num-with-dice,#dynamicParams .num-compact,#dynamicParams .inline-fields')].filter(control => {
            const rect = control.getBoundingClientRect();
            return rect.width > 0 && rect.height > 0;
        });
        const mainControlGeometry = mainControlEls.map(control => {
            const rect = control.getBoundingClientRect();
            return {className:control.className, height:rect.height, font:getComputedStyle(control).fontSize};
        });
        const runRect = document.getElementById('runBtn').getBoundingClientRect();
        const promptRect = document.getElementById('promptInput').getBoundingClientRect();
        const layoutViewportWidth = document.documentElement.clientWidth;
        const expectedComposerWidth = Math.min(720, layoutViewportWidth - 36);
        const mobileWidthPasses = composerCssWidth <= layoutViewportWidth - 24 + 1 && composerCssWidth >= layoutViewportWidth - 48;
        const composerWidthContract = composer.style.width === '' && (layoutViewportWidth < 760 ? mobileWidthPasses : Math.abs(composerCssWidth - expectedComposerWidth) <= 1);
        assertion('image composer uses a fixed desktop width and a viewport-safe mobile width', composerWidthContract, {viewport:innerWidth, layoutViewport:layoutViewportWidth, inlineWidth:composer.style.width, cssWidth:composerCssWidth, expectedComposerWidth, mobileWidthPasses});
        assertion('composer stays inside the viewport', composerRect.left >= shellRect.left - 1 && composerRect.right <= shellRect.right + 1 && composerRect.top >= shellRect.top - 1 && composerRect.bottom <= shellRect.bottom + 1, {composer:{left:composerRect.left, right:composerRect.right, top:composerRect.top, bottom:composerRect.bottom}, shell:{left:shellRect.left, right:shellRect.right, top:shellRect.top, bottom:shellRect.bottom}});
        const centeredLeft = selectedNodeRect.left + (selectedNodeRect.width - composerRect.width) / 2;
        const canCenterHorizontally = centeredLeft >= shellRect.left + 8 && centeredLeft + composerRect.width <= shellRect.right - 8;
        const canFitBelow = selectedNodeRect.bottom + 8 + composerRect.height <= shellRect.bottom - 8;
        const composerPlacementPasses = (!canCenterHorizontally || Math.abs((composerRect.left + composerRect.width / 2) - (selectedNodeRect.left + selectedNodeRect.width / 2)) <= 2)
            && (!canFitBelow || composerRect.top >= selectedNodeRect.bottom + 8);
        assertion('composer stays centered below the selected node when the viewport has room', composerPlacementPasses, {canCenterHorizontally, canFitBelow, composer:{left:composerRect.left, top:composerRect.top, width:composerRect.width, height:composerRect.height}, node:{left:selectedNodeRect.left, bottom:selectedNodeRect.bottom, width:selectedNodeRect.width}});
        assertion('composer prompt uses 13px body typography', getComputedStyle(document.getElementById('promptInput')).fontSize === '13px', getComputedStyle(document.getElementById('promptInput')).fontSize);
        assertion('composer uses the compact prompt height by default', promptRect.height >= 72 && promptRect.height <= 90, promptRect.height);
        assertion('composer parameter controls share 30-32px geometry and 12px typography', mainControlGeometry.length >= 4 && mainControlGeometry.every(item => item.height >= 30 && item.height <= 32.5 && Number.parseFloat(item.font) >= 12) && runRect.height >= 30 && runRect.height <= 32.5 && getComputedStyle(document.getElementById('runBtn')).fontSize === '12px', {controls:mainControlGeometry, run:{height:runRect.height, font:getComputedStyle(document.getElementById('runBtn')).fontSize}});
        const controlsStayInsideComposer = paramRects.length >= 4
            && paramRects.every(rect => rect.left >= composerRect.left - 1 && rect.right <= composerRect.right + 1)
            && runRect.left >= composerRect.left - 1 && runRect.right <= composerRect.right + 1;
        assertion('composer keeps wrapped parameter controls inside its fixed width', controlsStayInsideComposer, {viewport:innerWidth, composer:{left:composerRect.left, right:composerRect.right}, controls:paramRects.map(rect => ({left:rect.left, right:rect.right, top:rect.top})), run:{left:runRect.left, right:runRect.right, top:runRect.top}});
        const composerOverflowX = getComputedStyle(composer).overflowX;
        assertion('composer does not create a horizontal scrollbar', !['auto', 'scroll'].includes(composerOverflowX), {overflowX:composerOverflowX, scrollWidth:composer.scrollWidth, clientWidth:composer.clientWidth});

        const defaultModel = smartSettings()?.model;
        assertion('default model is browser-image-model', defaultModel === 'browser-image-model', defaultModel);

        clickPill('model-control');
        const optionsShown = await waitFor(() => document.querySelectorAll('#dynamicParams [data-model-option]').length >= 2, 8000);
        const modelOptionIds = [...document.querySelectorAll('#dynamicParams [data-model-option]')].map(el => String(el.dataset.modelOption || ''));
        const expectedModels = ['browser-image-model', 'browser-image-model-2'];
        assertion('model popover lists only models checked for the selected provider', optionsShown && JSON.stringify(modelOptionIds) === JSON.stringify(expectedModels), {modelOptionIds, expectedModels});
        const modelPopoverRect = document.querySelector('#dynamicParams .model-control .smart-popover')?.getBoundingClientRect();
        assertion('composer popover stays inside the viewport without horizontal overflow', Boolean(modelPopoverRect) && modelPopoverRect.left >= 8 && modelPopoverRect.right <= layoutViewportWidth - 8, modelPopoverRect ? {left:modelPopoverRect.left, right:modelPopoverRect.right, viewport:layoutViewportWidth} : 'missing');

        const second = [...document.querySelectorAll('#dynamicParams [data-model-option]')].find(o => (o.dataset.modelOption || o.textContent || '').includes('browser-image-model-2'));
        second?.click();
        const switched = await waitFor(() => smartSettings()?.model === 'browser-image-model-2', 8000);
        assertion('model switch updates settings.model', switched, smartSettings()?.model);
        assertion('model pill text updates', pillText('model-control') === 'browser-image-model-2', pillText('model-control'));

        const ratioClicked = clickPill('size-picker-control');
        const ratioPicked = await waitFor(() => clickParam('size-picker-control', 'ratio', 'portrait'), 8000);
        const ratioSet = await waitFor(() => smartSettings()?.ratio === 'portrait', 8000);
        assertion('ratio switch to portrait', ratioClicked && ratioPicked && ratioSet, smartSettings()?.ratio);

        const resClicked = clickPill('size-picker-control');
        const resPicked = await waitFor(() => clickParam('size-picker-control', 'resolution', '2k'), 8000);
        const resSet = await waitFor(() => smartSettings()?.resolution === '2k', 8000);
        assertion('resolution switch to 2k', resClicked && resPicked && resSet, smartSettings()?.resolution);

        const qClicked = clickPill('quality-control');
        const qPicked = await waitFor(() => clickParam('quality-control', 'quality', 'high'), 8000);
        const qSet = await waitFor(() => smartSettings()?.quality === 'high', 8000);
        assertion('quality switch to high', qClicked && qPicked && qSet, smartSettings()?.quality);
        const parameterLabels = [...document.querySelectorAll('#dynamicParams .smart-pill')]
            .filter(element => element.textContent.trim() && getComputedStyle(element).display !== 'none');
        const clippedParameterLabels = parameterLabels
            .filter(element => element.scrollWidth > element.clientWidth + 1)
            .map(element => ({text:element.textContent.trim(), scrollWidth:element.scrollWidth, clientWidth:element.clientWidth}));
        assertion('image composer keeps every visible parameter label readable', parameterLabels.length >= 4 && clippedParameterLabels.length === 0, {labels:parameterLabels.map(element => element.textContent.trim()), clipped:clippedParameterLabels});

        const promptEl = document.querySelector('#composer [data-prompt-text], #composer textarea, #composer [contenteditable="true"], #promptInput');
        if(promptEl){
            promptEl.textContent = '连通性测试提示词';
            promptEl.dispatchEvent(new Event('input', {bubbles:true}));
            promptEl.dispatchEvent(new InputEvent('input', {bubbles:true, inputType:'insertText', data:'连通性测试提示词'}));
        }
        await sleep(300);
        const expectedSize = (() => {
            try { return eval('apiImageSize(smartSettings().ratio, smartSettings().resolution)'); } catch(_) { return ''; }
        })();
        result.diagnostics.push(`expected size = ${expectedSize}`);

        const runBtn = document.querySelector('#runBtn');
        const runClickable = await waitFor(() => !runBtn?.disabled, 10000);
        assertion('run button enabled', runClickable, runBtn?.disabled);
        const setGenerationCount = async value => {
            const opened = clickPill('count-control');
            const picked = await waitFor(() => clickParam('count-control', 'count', String(value)), 3000);
            return opened && picked;
        };
        const firstCountSelected = await setGenerationCount(3);
        const firstCountApplied = await waitFor(() => Number(smartSettings()?.count || 0) === 3, 3000);
        assertion('first cancellable task requests three outputs', firstCountSelected && firstCountApplied, smartSettings()?.count);
        const historyCountBeforeRun = (evalCanvas()?.history || []).length;
        runBtn?.click();
        await sleep(120);
        const firstPendingNode = document.querySelector('[data-id="gen-conn"]');
        // #214: for n>1 batches the spinner + stage progress live in the node-bottom
        // .batch-statusbar (the #84 batch UI dropped the per-cell status panel); the
        // placeholder grid still renders one .generation-placeholder cell per output.
        const firstBatchStack = firstPendingNode?.querySelector('.pending-batch-stack');
        const firstPlaceholderSpinner = firstBatchStack?.querySelector('.batch-statusbar .generation-placeholder-spinner');
        const firstBatchCells = firstBatchStack?.querySelectorAll('.generation-placeholder-grid .generation-placeholder') || [];
        assertion('first generation shows a result placeholder', Boolean(firstPlaceholderSpinner) && firstBatchCells.length === 3, {
            spinner:Boolean(firstPlaceholderSpinner),
            cells:firstBatchCells.length,
            statusbar:firstBatchStack?.querySelector('.batch-statusbar')?.className || 'missing',
        });
        const firstNodeProgress = firstPendingNode?.querySelector('.generation-stage-progress');
        assertion('node placeholder shows six honest generation stages without a fake percent', Boolean(firstNodeProgress) && firstNodeProgress.querySelectorAll('.generation-stage-segment').length === 6 && !firstNodeProgress.textContent.includes('%'), firstNodeProgress?.outerHTML || 'missing');
        document.getElementById('smartHistoryToggle')?.click();
        const pendingHistoryVisible = await waitFor(() => Boolean(document.querySelector('#smartHistoryList .log-item.pending .log-history-placeholder')), 5000);
        const pendingHistoryCard = document.querySelector('#smartHistoryList .log-item.pending');
        const pendingHistoryPlaceholder = pendingHistoryCard?.querySelector('.log-history-placeholder');
        assertion('history immediately shows the running task as the newest pending card', pendingHistoryVisible && document.querySelector('#smartHistoryList .log-item') === pendingHistoryCard, pendingHistoryCard?.dataset?.canvasHistoryId || 'missing');
        assertion('history pending card has an animated placeholder', Boolean(pendingHistoryPlaceholder) && getComputedStyle(pendingHistoryPlaceholder).animationName !== 'none', pendingHistoryPlaceholder ? {className:pendingHistoryPlaceholder.className, animation:getComputedStyle(pendingHistoryPlaceholder).animationName} : 'missing');
        const firstHistoryProgress = pendingHistoryCard?.querySelector('.generation-stage-progress');
        assertion('history placeholder shows the same six generation stages', Boolean(firstHistoryProgress) && firstHistoryProgress.querySelectorAll('.generation-stage-segment').length === 6 && !firstHistoryProgress.textContent.includes('%'), firstHistoryProgress?.outerHTML || 'missing');
        // #214: sample the node/history phases throughout the window so a failure shows
        // exactly which tick the 2s poller landed on instead of only the final state.
        const livePhaseSamples = [];
        const sampleLivePhase = () => {
            const nodeProgress = document.querySelector('[data-id="gen-conn"] .generation-stage-progress');
            const historyProgress = document.querySelector('#smartHistoryList .log-item.pending .generation-stage-progress');
            return {node:nodeProgress?.dataset?.phase || '', history:historyProgress?.dataset?.phase || ''};
        };
        const livePhaseSynced = await waitFor(() => {
            const sample = sampleLivePhase();
            livePhaseSamples.push(sample);
            return sample.node === 'provider_generating' && sample.history === sample.node;
        }, 7000);
        result.diagnostics.push(`livePhaseSamples=${JSON.stringify(livePhaseSamples)}`);
        assertion('node and history progress advance to the same live provider stage', livePhaseSynced, {
            node:sampleLivePhase().node,
            history:sampleLivePhase().history,
            samples:livePhaseSamples,
        });
        const concurrentRunEnabled = await waitFor(() => !runBtn?.disabled, 3000);
        assertion('run button stays enabled while the current generation is pending', concurrentRunEnabled, runBtn?.disabled);
        if(promptEl){
            promptEl.textContent = '并发微调提示词';
            promptEl.dispatchEvent(new Event('input', {bubbles:true}));
            promptEl.dispatchEvent(new InputEvent('input', {bubbles:true, inputType:'insertText', data:'并发微调提示词'}));
        }
        assertion('prompt remains editable while generation is pending', promptEl?.getAttribute('contenteditable') !== 'false' && promptEl?.textContent === '并发微调提示词', {
            contenteditable:promptEl?.getAttribute('contenteditable'),
            text:promptEl?.textContent || '',
        });
        const secondCountSelected = await setGenerationCount(1);
        const secondCountApplied = await waitFor(() => Number(smartSettings()?.count || 0) === 1, 3000);
        assertion('overlapping survivor requests one output', secondCountSelected && secondCountApplied, smartSettings()?.count);
        runBtn?.click();
        const concurrentPendingVisible = await waitFor(() => document.querySelectorAll('#smartHistoryList .log-item.pending').length >= 2, 5000);
        assertion('a second run creates an independent pending history card', concurrentPendingVisible, document.querySelectorAll('#smartHistoryList .log-item.pending').length);
        const firstPendingLog = (evalCanvas()?.history || []).find(log => log.status === 'pending' && String(log.prompt || '').includes('连通性测试提示词'));
        const firstPendingCard = firstPendingLog ? document.querySelector(`[data-canvas-history-id="${firstPendingLog.id}"]`) : null;
        const firstCancelButton = firstPendingCard?.querySelector('[data-history-cancel-task]');
        assertion('each project pending card exposes a task-scoped cancel control', Boolean(firstCancelButton), firstPendingCard?.outerHTML || 'missing');
        const secondClientObservedOverlap = await waitFor(async () => {
            const response = await fetch('/__multiclient_observed');
            return response.ok && Boolean((await response.json()).ready);
        }, 15000);
        assertion('second real browser observes both task cards before cancellation', secondClientObservedOverlap, secondClientObservedOverlap);
        firstCancelButton?.click();
        const firstCancelled = await waitFor(() => {
            const logs = evalCanvas()?.history || [];
            const cancelled = logs.find(log => log.status === 'cancelled' && String(log.prompt || '').includes('连通性测试提示词'));
            const remaining = logs.filter(log => log.status === 'pending');
            return Boolean(cancelled) && remaining.length === 1;
        }, 5000);
        assertion('cancelling the first task preserves the overlapping second task', firstCancelled, (evalCanvas()?.history || []).map(log => ({task:log.task_id || log.request?.task_id, status:log.status, prompt:log.prompt})));
        const cancelledCountReconciled = await waitFor(() => {
            const current = nodeById('gen-conn');
            return Number(current?.pending || 0) === 1 && (current?.pendingTasks || []).length === 1;
        }, 5000);
        assertion('cancelling an n>1 task recomputes pending from the one surviving task', cancelledCountReconciled, {
            pending:nodeById('gen-conn')?.pending,
            tasks:(nodeById('gen-conn')?.pendingTasks || []).map(task => ({taskId:task.taskId, count:task.count})),
        });
        await sleep(2500);
        const toastText = document.querySelector('#toast, .toast, [class*="toast"]')?.textContent?.trim() || '';
        const diagNode = nodeById('gen-conn');
        result.diagnostics.push(`toast=${toastText}`);
        result.diagnostics.push(`nodeState=${JSON.stringify({pending: diagNode?.pending, images: (diagNode?.images || []).length, runFinishedAt: diagNode?.runFinishedAt, title: diagNode?.title})}`);
        const completed = await waitFor(() => {
            const n = nodeById('gen-conn');
            return Boolean(n?.images?.length && n.images.some(i => i.url) && !n.pending && n.runFinishedAt);
        }, 60000);
        assertion('generation completes on gen-conn', completed, JSON.stringify(nodeById('gen-conn')?.images?.map(i => i.url) || []));
        // #214 产品契约（已对 static/js 代码核实）：一次运行结束时节点没有图片，
        // 除了就地升级的卡片（cancelled/failed，保留 task 身份）外，主流程
        // errNoOutImages（smart-canvas.js:13878）→ 外层 catch（!smartGenerationLogged）
        // → addSmartGenerationHistory 会再新增一条无 task 身份的 failed 记录。
        // 因此被取消的运行（连通性测试提示词）留下 2 张卡（cancelled + failed），
        // 出图的运行（并发微调提示词）留下 1 张 succeeded 卡，共 3 张。
        const historyTaskId = log => String(log?.task_id || log?.request?.task_id || '');
        const pendingHistoryReplaced = await waitFor(() => {
            const logs = evalCanvas()?.history || [];
            const cancelledRun = logs.filter(log => String(log.prompt || '').includes('连通性测试提示词'));
            const survivorRun = logs.filter(log => String(log.prompt || '').includes('并发微调提示词'));
            return logs.length === historyCountBeforeRun + 3
                && cancelledRun.length === 2
                && cancelledRun.some(log => log.status === 'cancelled' && historyTaskId(log).startsWith('project_img_'))
                && cancelledRun.some(log => log.status === 'failed' && !historyTaskId(log))
                && survivorRun.length === 1
                && survivorRun[0].status === 'succeeded'
                && !logs.some(log => log.status === 'pending')
                && Boolean(document.querySelector('#smartHistoryList .log-item:not(.pending) .log-history-image'));
        }, 8000);
        assertion('cancelled and completed tasks replace only their own history placeholders', pendingHistoryReplaced, {before:historyCountBeforeRun, after:(evalCanvas()?.history || []).length, statuses:(evalCanvas()?.history || []).map(log => log.status)});
        assertion('completed node no longer renders the stage progress placeholder', !document.querySelector('[data-id="gen-conn"] .generation-stage-progress'), document.querySelector('[data-id="gen-conn"] .generation-stage-progress')?.outerHTML || 'removed');
        result.diagnostics.push(`genImagesReadAt=${Math.round(performance.now() - (probe214.t0 || 0))} imgCount=${(nodeById('gen-conn')?.images || []).length} archived=${JSON.stringify((evalCanvas()?.history || []).filter(l => !l.status).map(l => ({images:(l.images||[]).length, title:l.title})))}`);
        const genImages = nodeById('gen-conn')?.images || [];
        // #214 产品契约：项目媒体自动保存往返后以 asset_id 为规范引用
        // （canvasForStorage → mediaItemForStorage 剥离瞬态 url 键；显示/水合层
        // hydrateProjectMediaReferences/displayMediaUrl 从 asset_id 重建
        // projectMediaUrl(asset_id)）。内存对象可能只保留 asset_id，两种形态都合法。
        const effectiveMediaUrl = item => item?.url || (item?.asset_id && projectId
            ? `/api/project-library/${encodeURIComponent(projectId)}/media/${encodeURIComponent(item.asset_id)}`
            : '');
        const urlImage = genImages.find(item => effectiveMediaUrl(item)) || genImages[0] || null;
        const genImageUrl = urlImage ? effectiveMediaUrl(urlImage) : '';
        assertion('generated image has url', Boolean(genImageUrl), genImageUrl || JSON.stringify(genImages));

        const captured = await (await fetch('/__captured_requests')).json();
        const last = [...captured].reverse().find(item => String(item.prompt || '').includes('并发微调提示词')) || {};
        result.diagnostics.push(`captured=${JSON.stringify(captured)}`);
        assertion('at least one request captured', captured.length >= 1, captured.length);
        assertion('payload model is switched model', last.model === 'browser-image-model-2', last.model);
        assertion('second payload carries the edited prompt', String(last.prompt || '').includes('并发微调提示词'), last.prompt);
        assertion('payload size matches ratio/resolution', last.size === expectedSize, `${last.size} vs ${expectedSize}`);
        assertion('payload quality is high', last.quality === 'high', last.quality);
        assertion('payload provider is browser-image', last.provider_id === 'browser-image', last.provider_id);
        const refs = last.references || [];
        assertion('reference image forwarded', refs.length >= 1 && refs.some(u => String(u).includes('/media/')), JSON.stringify(refs));

        const downloadResult = await (async () => {
            try {
                const res = await fetch(genImageUrl, {cache: 'no-store'});
                if(!res.ok) return {ok: false, size: 0, status: res.status};
                const buf = await res.arrayBuffer();
                const bytes = new Uint8Array(buf);
                const isPng = bytes.length >= 8 && bytes[0] === 0x89 && bytes[1] === 0x50 && bytes[2] === 0x4E && bytes[3] === 0x47;
                return {ok: true, size: buf.byteLength, status: res.status, png: isPng};
            } catch (err) {
                return {ok: false, size: 0, status: String(err)};
            }
        })();
        assertion('generated image downloadable', downloadResult.ok && downloadResult.size >= 60 && downloadResult.png, JSON.stringify(downloadResult));

        // #214 屏障：上一个 run（并发微调）的主流程会迟到结算——轮询续体在任务完成后
        // ~0.7-2.5s 才执行，迟到的 absorb 会把该 run 的图回写进画布（卡片早已
        // succeeded 之后）。若在此之前启动下一个 run，回写会落进新 run 的占位窗口，
        // 污染「占位替换」与「完成判定」。等 gen-conn 节点状态（images/pending/
        // runFinishedAt）稳定 2s 再启动自动路由 run。
        const nodeSettleSig = (() => {
            let lastSig = '';
            let lastChange = performance.now();
            return () => {
                const n = nodeById('gen-conn') || {};
                const sig = JSON.stringify({
                    i:(n.images || []).map(x => ({u:x.url, a:x.asset_id, n:x.name})),
                    p:n.pending, t:(n.pendingTasks || []).length, f:n.runFinishedAt,
                });
                if(sig !== lastSig){ lastSig = sig; lastChange = performance.now(); }
                return performance.now() - lastChange >= 2000;
            };
        })();
        const nodeSettled = await waitFor(nodeSettleSig, 30000);
        result.diagnostics.push(`nodeSettledBeforeAutoRun=${nodeSettled}`);

        const autoReset = await evalFn(`(p) => {
            const n = canvasState.nodes.find(n => n.id === 'gen-conn');
            if(!n) return false;
            n.pending = false;
            n.queued = false;
            delete n.runFinishedAt;
            n.runSettings = {engine: 'api', apiKind: 'image', model: 'legacy-unchecked-model', routingMode: 'auto', ratio: 'square', resolution: '1k', quality: 'auto', count: 1};
            return true;
        }`)();
        const reSelect = await evalFn(`(p) => {
            const n = canvasState.nodes.find(n => n.id === 'gen-conn');
            if(!n) return false;
            canvasState.selectedId = n.id;
            canvasState.lastComposerNodeId = '';
            updateComposer();
            renderDynamicParams();
            return true;
        }`)();
        await sleep(300);
        const missingNotice = document.querySelector('#dynamicParams .image-provider-notice')?.textContent || '';
        const legacySettings = nodeById('gen-conn')?.runSettings;
        assertion('provider-less node requires a choice and preserves saved settings',
            missingNotice.includes('请先选择服务商') && !document.querySelector('#dynamicParams [data-model-option]')
                && !Object.hasOwn(legacySettings || {}, 'provider_id') && legacySettings?.model === 'legacy-unchecked-model',
            {missingNotice, legacySettings});
        const promptEl2 = document.querySelector('#composer [data-prompt-text], #composer textarea, #composer [contenteditable="true"], #promptInput');
        if(promptEl2){
            promptEl2.textContent = '自动路由测试提示词';
            promptEl2.dispatchEvent(new Event('input', {bubbles:true}));
            promptEl2.dispatchEvent(new InputEvent('input', {bubbles:true, inputType:'insertText', data:'自动路由测试提示词'}));
        }
        await sleep(300);
        const runBtn2 = document.querySelector('#runBtn');
        const beforeBlocked = (await (await fetch('/__captured_requests')).json()).length;
        assertion('provider-less Run is disabled with prompt present', runBtn2?.disabled, runBtn2?.title);
        runBtn2?.click();
        await sleep(100);
        const afterBlocked = (await (await fetch('/__captured_requests')).json()).length;
        assertion('blocked click never reaches the image adapter', beforeBlocked === afterBlocked, {beforeBlocked, afterBlocked});
        document.querySelector('#dynamicParams [data-smart-param="provider_id"][data-smart-value="browser-image"]')?.click();
        const autoRunClickable = await waitFor(() => !runBtn2?.disabled, 10000);
        assertion('auto run button enabled', autoReset && reSelect && autoRunClickable, {autoReset, reSelect, disabled: runBtn2?.disabled});
        runBtn2?.click();
        await sleep(120);
        const rerunNode = document.querySelector('[data-id="gen-conn"]');
        const rerunPlaceholder = rerunNode?.querySelector('.generation-placeholder');
        const rerunPlaceholderSpinner = rerunPlaceholder?.querySelector('.generation-placeholder-spinner');
        assertion('rerunning a node with an old image replaces it visually with the placeholder', Boolean(rerunPlaceholderSpinner) && !rerunNode?.querySelector('.node-img'), rerunPlaceholderSpinner ? {className:rerunPlaceholderSpinner.className, oldImageVisible:Boolean(rerunNode?.querySelector('.node-img'))} : 'missing');
        const autoDone = await waitFor(() => {
            const n = nodeById('gen-conn');
            return Boolean(n?.images?.length && !n.pending && n.runFinishedAt);
        }, 60000);
        assertion('auto routing generation completes', autoDone, JSON.stringify(nodeById('gen-conn')?.images?.map(i => i.url) || []));
        const captured2 = await (await fetch('/__captured_requests')).json();
        const autoEntry = captured2[captured2.length - 1] || {};
        assertion('auto routing selects provider', autoEntry.provider_id === 'browser-image', autoEntry.provider_id);
        assertion('auto routing selects model', Boolean(autoEntry.model), autoEntry.model);
        assertion('auto routing forwards prompt', String(autoEntry.prompt || '').includes('自动路由测试提示词'), autoEntry.prompt);
        const autoHistorySettled = await waitFor(() => {
            const matching = (evalCanvas()?.history || []).filter(log => String(log.prompt || '').includes('自动路由测试提示词'));
            return matching.some(log => log.status === 'succeeded') && !matching.some(log => log.status === 'pending');
        }, 15000);
        assertion('auto routing history settles before the failure journey begins', autoHistorySettled, (evalCanvas()?.history || []).filter(log => String(log.prompt || '').includes('自动路由测试提示词')).map(log => log.status));

        const historyCountBeforeFailure = (evalCanvas()?.history || []).length;
        const failedCountBefore = (evalCanvas()?.history || []).filter(log => log.status === 'failed').length;
        const promptEl3 = document.querySelector('#composer [data-prompt-text], #composer textarea, #composer [contenteditable="true"], #promptInput');
        if(promptEl3){
            promptEl3.textContent = 'FORCE_HISTORY_FAILURE';
            promptEl3.dispatchEvent(new Event('input', {bubbles:true}));
            promptEl3.dispatchEvent(new InputEvent('input', {bubbles:true, inputType:'insertText', data:'FORCE_HISTORY_FAILURE'}));
        }
        await sleep(120);
        const failedRunBtn = document.querySelector('#runBtn');
        const failedRunClickable = await waitFor(() => !failedRunBtn?.disabled, 10000);
        assertion('forced failure run button enabled', failedRunClickable, failedRunBtn?.disabled);
        failedRunBtn?.click();
        const failedPendingVisible = await waitFor(() => {
            const card = document.querySelector('#smartHistoryList .log-item.pending');
            const placeholder = card?.querySelector('.log-history-placeholder');
            return Boolean(card && placeholder && getComputedStyle(placeholder).animationName !== 'none');
        }, 5000);
        assertion('failing generation first appears as an animated history placeholder', failedPendingVisible, document.querySelector('#smartHistoryList .log-item.pending')?.dataset?.canvasHistoryId || 'missing');
        // #214 产品契约（已核实）：无图运行结束时留下恰好 2 张 failed 卡——
        // 就地升级的占位卡（保留 project_img_ 任务身份）+ 主流程 catch 新增的
        // 一条无任务身份 failed 记录（errNoOutImages）。不再用全局条数断言：
        // 上一段（自动路由）的主流程迟到记录可能落进本窗口（探针运行实测），
        // 按 prompt 精确拆分才是稳定且同样严格的契约。
        const failedHistoryResolved = await waitFor(() => {
            const logs = evalCanvas()?.history || [];
            const matching = logs.filter(log => log.status === 'failed' && String(log.prompt || '').includes('FORCE_HISTORY_FAILURE'));
            const inPlace = matching.filter(log => historyTaskId(log).startsWith('project_img_'));
            const newRecords = matching.filter(log => !historyTaskId(log));
            return matching.length === 2
                && inPlace.length === 1
                && newRecords.length === 1
                && !logs.some(log => log.status === 'pending');
        }, 60000);
        assertion('failed result replaces the history placeholder without adding a duplicate', failedHistoryResolved, {
            before: historyCountBeforeFailure,
            after: (evalCanvas()?.history || []).length,
            pending: (evalCanvas()?.history || []).filter(log => log.status === 'pending').length,
            failed: (evalCanvas()?.history || []).filter(log => log.status === 'failed').length - failedCountBefore,
        });
        // #214：取就地升级的 failed 卡（保留任务身份，才有停止阶段 progress 与
        // 重试按钮 canvas-media-history.js: failed && projectTask），而不是
        // 主流程新增的无任务身份记录。
        const failedLog = (evalCanvas()?.history || []).find(log => log.status === 'failed' && String(log.prompt || '').includes('FORCE_HISTORY_FAILURE') && historyTaskId(log).startsWith('project_img_'));
        evalFn('renderSmartCanvasLog')?.();
        const failedStageProgress = failedLog ? document.querySelector(`[data-canvas-history-id="${CSS.escape(String(failedLog.id || ''))}"] .generation-stage-progress.is-failed`) : null;
        assertion('failed history keeps the stage where generation stopped', failedStageProgress?.dataset?.phase === 'provider_generating', failedStageProgress?.outerHTML || failedLog?.progress || 'missing');
        const failedTaskId = failedLog?.task_id || failedLog?.request?.task_id || '';
        const retryButton = failedLog ? document.querySelector(`[data-canvas-history-id="${failedLog.id}"] [data-history-retry-task]`) : null;
        assertion('failed project task exposes an explicit retry control', Boolean(retryButton) && retryButton.dataset.historyRetryTask === failedTaskId, retryButton?.outerHTML || 'missing');
        retryButton?.click();
        const retryPending = await waitFor(() => {
            const retryLog = (evalCanvas()?.history || []).find(log => log.status === 'pending' && String(log.prompt || '').includes('FORCE_HISTORY_FAILURE'));
            const retryTaskId = retryLog?.task_id || retryLog?.request?.task_id || '';
            return retryTaskId && retryTaskId !== failedTaskId;
        }, 5000);
        assertion('retry creates a distinct pending task identity', retryPending, (evalCanvas()?.history || []).map(log => ({task:log.task_id || log.request?.task_id, status:log.status, prompt:log.prompt})));
        const retryCompleted = await waitFor(() => {
            const matching = (evalCanvas()?.history || []).filter(log => String(log.prompt || '').includes('FORCE_HISTORY_FAILURE'));
            return matching.some(log => log.status === 'failed')
                && matching.some(log => log.status === 'succeeded')
                && !matching.some(log => log.status === 'pending');
        }, 60000);
        assertion('explicit retry preserves the failed record and completes the new task', retryCompleted, (evalCanvas()?.history || []).filter(log => String(log.prompt || '').includes('FORCE_HISTORY_FAILURE')).map(log => ({task:log.task_id || log.request?.task_id, status:log.status})));
        const capturedAfterRetry = await (await fetch('/__captured_requests')).json();
        assertion('explicit retry invokes the fake adapter exactly once more', capturedAfterRetry.filter(item => String(item.prompt || '').includes('FORCE_HISTORY_FAILURE')).length === 2, capturedAfterRetry.filter(item => String(item.prompt || '').includes('FORCE_HISTORY_FAILURE')).length);

        const types = ['conversation', 'agent', 'local-edit', 'loop'];
        const beforeCount = (evalCanvas()?.nodes || []).length;
        const createdOk = {};
        for(const type of types){
            document.querySelector('#createMenuButton, [data-create-menu]')?.click?.();
            const card = [...document.querySelectorAll('[data-create-type]')].find(c => c.dataset.createType === type);
            card?.click?.();
            const appeared = await waitFor(() => (evalCanvas()?.nodes || []).length > beforeCount + Object.values(createdOk).filter(Boolean).length, 8000);
            createdOk[type] = appeared;
            await sleep(120);
        }
        assertion('other node types create (conversation/agent/local-edit/loop)', Object.values(createdOk).every(Boolean), JSON.stringify(createdOk));
        const finalCount = (evalCanvas()?.nodes || []).length;
        assertion('node count grew by 4', finalCount === beforeCount + 4, `${beforeCount} -> ${finalCount}`);

        const recoverySelected = await evalFn(`() => {
            const n = canvasState.nodes.find(n => n.id === 'gen-conn');
            if(!n) return false;
            canvasState.selectedId = n.id;
            n.runSettings = {...(n.runSettings || {}), engine:'api', apiKind:'image', routingMode:'auto', count:1};
            updateComposer();
            renderDynamicParams();
            return true;
        }`)();
        await sleep(250);
        const recoveryPrompt = document.querySelector('#composer [data-prompt-text], #composer textarea, #composer [contenteditable="true"], #promptInput');
        if(recoveryPrompt){
            recoveryPrompt.textContent = 'RESPONSE_LOST_RECOVERY';
            recoveryPrompt.dispatchEvent(new Event('input', {bubbles:true}));
            recoveryPrompt.dispatchEvent(new InputEvent('input', {bubbles:true, inputType:'insertText', data:'RESPONSE_LOST_RECOVERY'}));
        }
        const originalFetch = window.fetch.bind(window);
        let droppedSubmissionResponses = 0;
        window.fetch = async (input, init={}) => {
            const url = typeof input === 'string' ? input : String(input?.url || '');
            const isTarget = String(init?.method || 'GET').toUpperCase() === 'POST'
                && url.includes('/image-generation-tasks')
                && String(init?.body || '').includes('RESPONSE_LOST_RECOVERY');
            const response = await originalFetch(input, init);
            if(isTarget && droppedSubmissionResponses < 2){
                droppedSubmissionResponses += 1;
                throw new TypeError('simulated response loss after server accepted request');
            }
            return response;
        };
        const recoveryRunReady = await waitFor(() => !document.querySelector('#runBtn')?.disabled, 10000);
        assertion('response-loss recovery run is ready', recoverySelected && recoveryRunReady, {recoverySelected, disabled:document.querySelector('#runBtn')?.disabled});
        document.querySelector('#runBtn')?.click();
        const durableUnknownSubmission = await waitFor(() => {
            const submissions = nodeById('gen-conn')?.generationSubmissions || [];
            return droppedSubmissionResponses === 2 && submissions.some(item => item.idempotencyKey && item.requestPayload?.prompt === 'RESPONSE_LOST_RECOVERY');
        }, 15000);
        window.fetch = originalFetch;
        assertion('paid POST response loss leaves a durable unknown submission marker', durableUnknownSubmission, {
            droppedSubmissionResponses,
            submissions:nodeById('gen-conn')?.generationSubmissions || [],
        });
        if(probe214.timer) clearInterval(probe214.timer);
        result.diagnostics.push(`probe214=${JSON.stringify(probe214.events)}`);
        sessionStorage.setItem('t09-submission-recovery-result', JSON.stringify({assertions:result.assertions, errors:result.errors, diagnostics:result.diagnostics}));
        sessionStorage.setItem('t09-submission-recovery-phase', 'verify');
        location.reload();
        await new Promise(() => {});
    }
    window.addEventListener('error', event => {
        if(event?.error?.message) result.errors.push(event.error.message);
    });
    window.addEventListener('unhandledrejection', event => result.errors.push(String(event.reason?.message || event.reason || 'unhandled rejection')));
    run().catch(error => result.errors.push(error?.stack || String(error))).finally(postResult);
})();
