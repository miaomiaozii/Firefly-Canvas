(function(root, factory){
    const api = factory(root ? root.FireflyNodeTypes : undefined);
    if(typeof module === 'object' && module.exports) module.exports = api;
    if(root) root.FireflyProjectCanvasMutations = api;
})(typeof globalThis !== 'undefined' ? globalThis : this, function(nodeTypes){
    'use strict';

    // #184: this module runs as a classic script (canvas-node-types.js loads first in
    // static/smart-canvas.html and puts the shared constants on globalThis) AND under
    // Node's require() from tests, where those globals do not exist. Bare NODE_TYPE_*
    // identifiers throw ReferenceError in the Node context, so resolve them once here.
    const types = nodeTypes || require('./canvas-node-types.js');

    function clone(value){
        if(value === undefined) return undefined;
        return JSON.parse(JSON.stringify(value));
    }

    function equal(left, right){
        return JSON.stringify(left) === JSON.stringify(right);
    }

    function isObject(value){
        return Boolean(value) && typeof value === 'object' && !Array.isArray(value);
    }

    function keyedArray(value){
        return Array.isArray(value)
            && value.every(item => isObject(item) && (item.output_id || item.id || item.request_id || item.asset_id || collectionSource(item)));
    }

    function scalarArray(value){
        return Array.isArray(value) && value.every(item => typeof item === 'string' || typeof item === 'number');
    }

    function conversationMessageKey(item){
        const requestId = String(item?.request_id || '');
        const role = String(item?.role || '');
        return requestId && (role === 'user' || role === 'assistant')
            ? `conversation-message:${requestId}:${role}`
            : '';
    }

    function collectionSource(item){
        return ['url', 'src', 'output', 'output_url', 'outputUrl', 'path', 'uri']
            .map(key => item?.[key]).find(value => typeof value === 'string' && value.trim()) || '';
    }

    function itemKey(item, collections){
        if(typeof item === 'string' || typeof item === 'number') return `${typeof item}:${item}`;
        const messageKey = conversationMessageKey(item);
        if(messageKey) return messageKey;
        for(const key of ['output_id', 'id', 'request_id', 'asset_id']){
            if(!item?.[key]) continue;
            if(key === 'asset_id' && collections.some(items => items.filter(value => value?.asset_id === item.asset_id).length > 1)) continue;
            return `${key}:${item[key]}`;
        }
        const source = collectionSource(item);
        if(source && collections.every(items => items.filter(value => collectionSource(value) === source).length <= 1)) return `url:${source}`;
        return '';
    }

    function collectionConflict(field=''){
        const error = new Error('媒体或成员集合身份不明确，合并冲突；已保留本地更改，请确认冲突后重试保存');
        error.name = 'CanvasCollectionConflict';
        if(field) error.field = field;
        return error;
    }

    function hasNodeCollectionIdentity(field){
        return field === 'failedGenerationTasks' || field === 'generationSubmissions'
            || field === 'deletedOutputTombstones' || field === 'deletedInputTombstones';
    }

    function nodeCollectionKey(item, collections, field){
        const hasId = key => typeof item?.[key] === 'string' && item[key].trim() !== '';
        if(!isObject(item)) return '';
        if(field === 'failedGenerationTasks') return hasId('taskId') ? `taskId:${item.taskId}` : '';
        if(field === 'generationSubmissions') return hasId('idempotencyKey') ? `idempotencyKey:${item.idempotencyKey}` : '';
        if(hasId('deletion_id')) return `deletion_id:${item.deletion_id}`;
        if(hasId('deleted_output_id')) return `deleted_output_id:${item.deleted_output_id}`;
        // #588: a legacy asset ID identifies a deletion only when each version has at most one occurrence.
        if(hasId('deleted_asset_id') && collections.every(items => items.filter(row => row?.deleted_asset_id === item.deleted_asset_id).length <= 1)){
            return `deleted_asset_id:${item.deleted_asset_id}`;
        }
        return '';
    }

    function mergeKeyedArray(base, local, remote, identityField=''){
        const collections = [base || [], local || [], remote || []];
        const keyFor = identityField ? item => nodeCollectionKey(item, collections, identityField) : item => itemKey(item, collections);
        for(const items of collections){
            const keys = items.map(keyFor);
            if(keys.includes('') || new Set(keys).size !== keys.length) throw collectionConflict(identityField);
        }
        const baseItems = new Map((base || []).map(item => [keyFor(item), item]));
        const localItems = new Map((local || []).map(item => [keyFor(item), item]));
        const remoteItems = new Map((remote || []).map(item => [keyFor(item), item]));
        const baseOrder = (base || []).map(keyFor).filter(key => localItems.has(key));
        const localOrder = (local || []).map(keyFor);
        // Prepending/inserting or moving a base member expresses placement.
        // Merely appending new entries keeps the existing remote-first policy,
        // so successive journal actions do not reorder earlier remote inserts.
        const lastBaseIndex = localOrder.reduce((last, key, index) => baseItems.has(key) ? index : last, -1);
        const locallyReordered = !equal(baseOrder, localOrder.slice(0, lastBaseIndex + 1));
        const preferred = locallyReordered ? local : remote;
        const remaining = locallyReordered ? remote : local;
        const order = [...new Set([...(preferred || []), ...(remaining || [])].map(keyFor))];
        return order.flatMap(key => {
            const baseHas = baseItems.has(key);
            const localHas = localItems.has(key);
            const remoteHas = remoteItems.has(key);
            if(baseHas && !localHas) return [];
            if(!localHas) return remoteHas ? [clone(remoteItems.get(key))] : [];
            if(!remoteHas) return baseHas ? [] : [clone(localItems.get(key))];
            if(!baseHas && conversationMessageKey(localItems.get(key))){
                return [clone(remoteItems.get(key))];
            }
            return [mergeThreeWay(
                baseHas ? baseItems.get(key) : undefined,
                localItems.get(key),
                remoteItems.get(key),
            )];
        });
    }

    function isAgentTerminalStatus(value){
        return ['succeeded', 'failed', 'completed', 'uncertain'].includes(String(value || ''));
    }

    function isAgentTransientStatus(value){
        return ['planned', 'awaiting_confirmation', 'queued', 'running', 'confirmed'].includes(String(value || ''));
    }

    function mergeAgentTerminalState(result, local, remote){
        if(!isObject(local) || !isObject(remote)) return result;
        const remoteType = String(remote.type || '');
        const localType = String(local.type || '');
        const remoteStatus = remoteType === types.NODE_TYPE_AGENT
            ? String(remote.agent_plan?.status || '')
            : remoteType === types.NODE_TYPE_IMAGE && remote.generationState ? String(remote.generationState) : String(remote.status || '');
        const localStatus = localType === types.NODE_TYPE_AGENT
            ? String(local.agent_plan?.status || '')
            : localType === types.NODE_TYPE_IMAGE && local.generationState ? String(local.generationState) : String(local.status || '');
        if(!isAgentTerminalStatus(remoteStatus) || !isAgentTransientStatus(localStatus)) return result;
        if(remoteType === types.NODE_TYPE_AGENT && remote.agent_plan) result.agent_plan = clone(remote.agent_plan);
        if(remoteType === types.NODE_TYPE_TASK || localType === types.NODE_TYPE_TASK){
            ['status', 'error', 'result', 'completed_at', 'uncertain', 'dispatch_state'].forEach(key => {
                if(Object.prototype.hasOwnProperty.call(remote, key)) result[key] = clone(remote[key]);
            });
        }
        if(remoteType === types.NODE_TYPE_IMAGE && remote.generationState){
            // images are durable collection edits, not task runtime state.
            // Their three-way result already retains terminal additions.
            ['pending', 'running', 'generationState', 'error', 'updated_at'].forEach(key => {
                if(Object.prototype.hasOwnProperty.call(remote, key)) result[key] = clone(remote[key]);
            });
        }
        return result;
    }

    function mergeThreeWay(base, local, remote, field=''){
        // Identical accepted intent needs no identity matching (e.g. lost ack
        // followed by a 409/no-op on an old anonymous media collection).
        if(equal(local, remote)) return clone(local);
        if(equal(local, base)) return clone(remote);
        if(equal(remote, base)) return clone(local);
        if(hasNodeCollectionIdentity(field)){
            // Restore and receipt admission remove the field when retiring its last entry (#588);
            // absence is an empty collection, not a wholesale replacement.
            if(![base, local, remote].every(value => value === undefined || Array.isArray(value))) throw collectionConflict(field);
            return mergeKeyedArray(base, local, remote, field);
        }
        if(remote === undefined) return clone(local);
        if(Array.isArray(local)){
            if((keyedArray(local) && keyedArray(remote || []) && keyedArray(base || []))
                || (['items','inputNodeIds'].includes(field) && scalarArray(local) && scalarArray(remote || []) && scalarArray(base || []))){
                return mergeKeyedArray(base || [], local, remote || []);
            }
            // Both sides changed a structured collection, but at least one
            // entry cannot be located. Replacing the whole array would silently
            // discard remote additions (or guessing by index would edit a peer).
            if(local.some(isObject) || (Array.isArray(remote) && remote.some(isObject))) throw collectionConflict();
            return clone(local);
        }
        if(!isObject(local) || !isObject(remote)) return clone(local);
        const baseObject = isObject(base) ? base : {};
        const result = clone(remote) || {};
        const keys = new Set([...Object.keys(baseObject), ...Object.keys(local)]);
        keys.forEach(key => {
            if(!Object.prototype.hasOwnProperty.call(local, key)){
                if(!Object.prototype.hasOwnProperty.call(baseObject, key)) return;
                if(hasNodeCollectionIdentity(key)){
                    const remaining = mergeThreeWay(baseObject[key], undefined, remote[key], key);
                    if(remaining?.length){
                        result[key] = remaining;
                        return;
                    }
                }
                delete result[key];
                return;
            }
            result[key] = mergeThreeWay(baseObject[key], local[key], remote[key], key);
        });
        return mergeAgentTerminalState(result, local, remote);
    }

    function parse(encoded, fallback){
        if(typeof encoded !== 'string') return clone(encoded ?? fallback);
        try { return JSON.parse(encoded); } catch(_) { return clone(fallback); }
    }

    function entityId(value){
        if(value?.id) return String(value.id);
        const source = value?.from ?? value?.source ?? value?.fromNode ?? value?.sourceNodeId ?? '';
        const target = value?.to ?? value?.target ?? value?.toNode ?? value?.targetNodeId ?? '';
        const sourcePort = value?.fromPort ?? value?.sourcePort ?? '';
        const targetPort = value?.toPort ?? value?.targetPort ?? '';
        return `${source}->${target}:${sourcePort}:${targetPort}`;
    }

    function normalizeEdge(edge){
        if(!edge || edge.id) return edge;
        return {...edge, id: entityId(edge)};
    }

    function nodeForPersistence(node){
        if(!node?.pendingTasks?.some?.(task => task && Object.hasOwn(task, 'pendingHistoryId'))) return node;
        // Pending history links belong to the local card, not the server's task list.
        return {...node, pendingTasks:node.pendingTasks.map(task => {
            if(!task || !Object.hasOwn(task, 'pendingHistoryId')) return task;
            const {pendingHistoryId, ...receipt} = task;
            return receipt;
        })};
    }

    function snapshotFromCanvas(canvas){
        return {
            nodes:Object.fromEntries((canvas?.nodes || []).filter(node => node?.id).map(node => [String(node.id), JSON.stringify(nodeForPersistence(node))])),
            edges:Object.fromEntries((canvas?.connections || []).map(edge => [entityId(edge), JSON.stringify(normalizeEdge(edge))])),
            meta:JSON.stringify({
                title:canvas?.title || '',
                icon:canvas?.icon || 'sparkles',
                history:canvas?.history || [],
            }),
        };
    }

    // Runtime task flags make the node repaint while a request is queued or
    // polling. They are useful in the live editor, but should not start an
    // autosave window by themselves. Keep them out of the durable comparison;
    // the normal save payload still retains them when a real content edit is
    // being persisted.
    const TRANSIENT_NODE_KEYS = [
        'running', 'pending', 'queued', 'pendingTasks',
        'runStartedAt', 'runFinishedAt', 'runElapsedMs', 'runTimerHidden',
        '_runMetaTargetId', 'conversationSending', 'agentPlanning', 'agentExecuting'
    ];

    function durableMediaItem(value){
        const clean = clone(value);
        if(!clean || typeof clean !== 'object' || Array.isArray(clean)) return clean;
        delete clean._naturalSizeLoading;
        // These values come from the rendered preview element and can change
        // after a successful save without changing the user's content.
        delete clean.layout_w;
        delete clean.layout_h;
        return clean;
    }

    function durableNode(node){
        const clean = clone(node || {});
        TRANSIENT_NODE_KEYS.forEach(key => delete clean[key]);
        if(Array.isArray(clean.images)) clean.images = clean.images.map(durableMediaItem);
        if(clean.inputImage) clean.inputImage = durableMediaItem(clean.inputImage);
        return clean;
    }

    function durableSnapshotFromCanvas(canvas){
        const clean = clone(canvas || {});
        clean.nodes = (clean.nodes || []).map(durableNode);
        // #772: a partial batch mirrors the pending task's progress in history.
        // Polls during a save are not edits; outputs and submission markers still are.
        for(const record of clean.history || []){
            if(record?.status === 'running' && record.task_id) delete record.progress;
        }
        return snapshotFromCanvas(clean);
    }

    function mutationsFromCanvas(canvas, previousSnapshot){
        const next = snapshotFromCanvas(canvas);
        const previous = previousSnapshot || {nodes:{}, edges:{}, meta:''};
        const mutations = [];
        Object.entries(next.nodes).forEach(([id, encoded]) => {
            if(previous.nodes?.[id] !== encoded) mutations.push({op:'upsert_node', node:parse(encoded, {})});
        });
        Object.keys(previous.nodes || {}).forEach(id => {
            if(!(id in next.nodes)) mutations.push({op:'remove_node', node_id:id});
        });
        Object.entries(next.edges).forEach(([id, encoded]) => {
            if(previous.edges?.[id] !== encoded){
                const edge = parse(encoded, {});
                if(!edge.id) edge.id = id;
                mutations.push({op:'upsert_edge', edge});
            }
        });
        Object.keys(previous.edges || {}).forEach(id => {
            if(!(id in next.edges)) mutations.push({op:'remove_edge', edge_id:id});
        });
        if(previous.meta !== next.meta) mutations.push({op:'set_canvas_meta', ...parse(next.meta, {})});
        return {mutations, next};
    }

    function upsert(values, incoming){
        const id = entityId(incoming);
        const result = clone(values || []);
        const index = result.findIndex(item => entityId(item) === id);
        if(index >= 0) result[index] = clone(incoming);
        else result.push(clone(incoming));
        return result;
    }

    function applyMutation(canvas, mutation){
        const next = canvas;
        if(mutation.op === 'upsert_node') next.nodes = upsert(next.nodes, mutation.node);
        else if(mutation.op === 'remove_node'){
            const id = String(mutation.node_id || '');
            next.nodes = (next.nodes || []).filter(node => String(node.id) !== id);
            next.connections = (next.connections || []).filter(edge => {
                const source = String(edge.from ?? edge.source ?? edge.fromNode ?? edge.sourceNodeId ?? '');
                const target = String(edge.to ?? edge.target ?? edge.toNode ?? edge.targetNodeId ?? '');
                return source !== id && target !== id;
            });
        } else if(mutation.op === 'upsert_edge') next.connections = upsert(next.connections, mutation.edge);
        else if(mutation.op === 'remove_edge') next.connections = (next.connections || []).filter(edge => entityId(edge) !== String(mutation.edge_id || ''));
        // Viewport is application UI state and is intentionally not part of
        // project mutations. Keep accepting the old operation as a no-op so a
        // stale client cannot reintroduce it during conflict replay.
        else if(mutation.op === 'set_canvas_meta'){
            ['title','icon','history'].forEach(key => {
                if(Object.prototype.hasOwnProperty.call(mutation, key)) next[key] = clone(mutation[key]);
            });
        }
        return next;
    }

    function projectCanvasWithMutations(canvas, mutations){
        return mutations.reduce(applyMutation, clone(canvas));
    }

    function rebaseProjectCanvasMutations(serverCanvas, baseline, mutations){
        const working = clone(serverCanvas);
        working.nodes = Array.isArray(working.nodes) ? working.nodes : [];
        working.connections = Array.isArray(working.connections) ? working.connections : [];
        const rebased = [];
        for(const mutation of mutations || []){
            let nextMutation = clone(mutation);
            if(mutation.op === 'upsert_node'){
                const id = String(mutation.node?.id || '');
                const base = parse(baseline?.nodes?.[id], undefined);
                const remote = working.nodes.find(node => String(node.id) === id);
                if(base !== undefined && remote === undefined) continue;
                let node;
                try {
                    const local = clone(mutation.node);
                    if(remote?.type === types.NODE_TYPE_IMAGE || remote?.type === 'image'){
                        // Registered tasks belong to Store. UI-local decorations are not concurrent edits.
                        if(base && Object.hasOwn(base, 'pendingTasks')) local.pendingTasks = base.pendingTasks;
                        else delete local.pendingTasks;
                    }
                    node = mergeThreeWay(base, local, remote);
                } catch(error){
                    if(error?.name === 'CanvasCollectionConflict' && error.field) error.nodeId = id;
                    throw error;
                }
                if(equal(node, remote)) continue;
                nextMutation = {op:'upsert_node', node};
            } else if(mutation.op === 'remove_node'){
                if(!working.nodes.some(node => String(node.id) === String(mutation.node_id || ''))) continue;
            } else if(mutation.op === 'upsert_edge'){
                const id = entityId(mutation.edge || {});
                const base = parse(baseline?.edges?.[id], undefined);
                const remote = working.connections.find(edge => entityId(edge) === id);
                if(base !== undefined && remote === undefined) continue;
                const edge = mergeThreeWay(base, mutation.edge, remote);
                if(equal(edge, remote)) continue;
                nextMutation = {op:'upsert_edge', edge};
            } else if(mutation.op === 'remove_edge'){
                if(!working.connections.some(edge => entityId(edge) === String(mutation.edge_id || ''))) continue;
            } else if(mutation.op === 'set_viewport'){
                // A viewport mutation from an older client is UI-only. Drop it
                // instead of carrying it into the project revision.
                continue;
            } else if(mutation.op === 'set_canvas_meta'){
                const base = parse(baseline?.meta, {});
                const remote = {
                    title:working.title || '', icon:working.icon || 'sparkles',
                    history:working.history || [],
                };
                const local = {...base};
                ['title','icon','history'].forEach(key => {
                    if(Object.prototype.hasOwnProperty.call(mutation, key)) local[key] = mutation[key];
                });
                const meta = mergeThreeWay(base, local, remote);
                nextMutation = {op:'set_canvas_meta'};
                ['title','icon','history'].forEach(key => {
                    if(!equal(meta[key], remote[key])) nextMutation[key] = meta[key];
                });
                if(Object.keys(nextMutation).length === 1) continue;
            }
            rebased.push(nextMutation);
            applyMutation(working, nextMutation);
        }
        return {canvas:working, mutations:rebased};
    }

    function rebaseProjectCanvasResponse(serverCanvas, baseline, localCanvas){
        // A delayed response from another tab must never roll the current
        // canvas back to an older revision.  Applying it would also replace
        // the local message list and silently discard newer conversation
        // turns before any save can be scheduled.
        const serverRevision = Number(serverCanvas?.revision || 0);
        const localRevision = Number(localCanvas?.revision || 0);
        if(Number.isFinite(serverRevision) && Number.isFinite(localRevision) && serverRevision < localRevision){
            return {
                ignored:true,
                canvas:clone(localCanvas),
                mutations:[],
                baseline:clone(baseline),
                serverSnapshot:snapshotFromCanvas(serverCanvas),
                localSnapshot:snapshotFromCanvas(localCanvas),
            };
        }
        const localChanges = mutationsFromCanvas(localCanvas, baseline);
        const rebased = rebaseProjectCanvasMutations(serverCanvas, baseline, localChanges.mutations);
        const serverSnapshot = snapshotFromCanvas(serverCanvas);
        return {
            ignored:false,
            canvas:rebased.canvas,
            mutations:rebased.mutations,
            baseline:serverSnapshot,
            serverSnapshot,
            localSnapshot:localChanges.next,
        };
    }

    function originalDeletionReadSet(canvas, {assetId, historyId='', outputId='', outputIndex=null}){
        if(!assetId || !Array.isArray(canvas?.nodes) || !Array.isArray(canvas?.history)) return null;
        // Deliberately a superset of Store._collect_asset_ids: unknown nested
        // reference fields and tombstones must fail closed, not escape a rebase.
        const references = value => typeof value === 'string' ? value.trim() === assetId
            : Boolean(value && typeof value === 'object' && Object.values(value).some(references));
        const ownerId = record => String(record?.result_node_id || record?.resultNodeId || record?.nodeId || record?.node_id || '').trim();
        const history = canvas.history.filter(record => references(record) || (historyId && record?.id === historyId));
        if(historyId){
            const targets = canvas.history.filter(record => record?.id === historyId);
            if(targets.length !== 1 || !Array.isArray(targets[0].outputs)) return null;
            const outputs = targets[0].outputs;
            if(!Number.isInteger(outputIndex) || outputs[outputIndex]?.asset_id !== assetId
                || outputs[outputIndex]?.output_id !== outputId
                || outputs.filter(output => output?.output_id === outputId).length !== 1) return null;
        }
        const owners = new Set(history.map(ownerId).filter(Boolean));
        const nodes = canvas.nodes.filter(node => references(node) || owners.has(String(node?.id || '')));
        if([...owners].some(id => nodes.filter(node => String(node?.id || '') === id).length > 1)) return null;
        const targetOwner = historyId ? ownerId(history.find(record => record?.id === historyId)) : '';
        if(targetOwner && !nodes.some(node => String(node?.id || '') === targetOwner)) return null;
        // Compare complete affected owners, not only the selected output. A new
        // output/reference or a target edit changes the destructive intent.
        const stable = value => Array.isArray(value) ? value.map(stable)
            : isObject(value) ? Object.fromEntries(Object.keys(value).sort().map(key => [key, stable(value[key])])) : value;
        const others = Object.fromEntries(Object.entries(canvas).filter(([key, value]) =>
            !['nodes','history','revision','updated_at'].includes(key) && references(value)));
        return JSON.stringify(stable({nodes, history, others}));
    }

    async function flushProjectCanvasMutations(options){
        const send = options?.send;
        if(typeof send !== 'function') throw new Error('mutation sender is required');
        let canvas = clone(options.canvas || {});
        let baseline = clone(options.baseline || snapshotFromCanvas(canvas));
        let mutations = clone(options.mutations || []);
        const maxConflictRetries = Math.max(0, Number(options.maxConflictRetries ?? 2));
        let conflictRetries = 0;
        while(true){
            if(!mutations.length) return {saved:true, canvas, mutations:[], conflictRetries, confirmedWithoutWrite:true};
            const response = await send(Number(canvas.revision || 0), clone(mutations));
            const status = Number(response?.status || 0);
            if(status >= 200 && status < 300){
                mutations.forEach(mutation => applyMutation(canvas, mutation));
                canvas.revision = response.revision ?? canvas.revision;
                canvas.updated_at = response.updated_at ?? canvas.updated_at;
                let saved = response.saved !== false;
                if(!saved && typeof options?.confirmSaved === 'function'){
                    saved = await options.confirmSaved(response, clone(canvas)) === true;
                }
                return {accepted:true, saved, canvas, mutations, conflictRetries, response};
            }
            if(status !== 409 || !response?.canvas) return {saved:false, canvas, mutations, conflictRetries, response};
            const latest = clone(response.canvas);
            if(options?.shouldRebase?.(latest) === false){
                return {saved:false, canvas, serverCanvas:latest, baseline, mutations, conflictRetries, response};
            }
            const rebased = rebaseProjectCanvasMutations(latest, baseline, mutations);
            canvas = rebased.canvas;
            mutations = rebased.mutations;
            baseline = snapshotFromCanvas(latest);
            if(conflictRetries >= maxConflictRetries){
                return {
                    saved:false,
                    canvas,
                    serverCanvas:latest,
                    baseline,
                    mutations,
                    conflictRetries,
                    response,
                    conflictLimitReached:true,
                };
            }
            conflictRetries += 1;
            if(!mutations.length){
                // A 409 proves in-memory acceptance, not disk durability (the
                // original PATCH acknowledgement may have been lost). Without
                // an adapter, retain the library's legacy no-write contract.
                let saved = true;
                if(typeof options?.confirmSaved === 'function'){
                    saved = await options.confirmSaved({
                        ...response, revision:latest.revision, updated_at:latest.updated_at,
                    }, clone(canvas)) === true;
                }
                return {accepted:true, saved, canvas, serverCanvas:latest, baseline, mutations, conflictRetries, response, confirmedWithoutWrite:true};
            }
        }
    }

    // Match ProjectStore._collect_asset_ids, not arbitrary strings (prompts can contain IDs).
    // Only direct input fields are removable. Nested requests and result metadata are evidence.
    function missingMediaReferences(mutations, assetId){
        const sites = [];
        if(!assetId) return sites;
        const scalar = new Set(['asset_id','original_asset_id','originalAssetId','input_asset_id','inputAssetId',
            'output_asset_id','outputAssetId','model_input_asset_id','modelInputAssetId','model_result_asset_id',
            'modelResultAssetId','selection_asset_id','selectionAssetId','mask_asset_id','maskAssetId']);
        const list = new Set(['asset_ids','assetIds','reference_asset_ids','referenceAssetIds',
            'image_reference_asset_ids','imageReferenceAssetIds','video_reference_asset_ids','videoReferenceAssetIds',
            'audio_reference_asset_ids','audioReferenceAssetIds']);
        function inspect(record, scope){
            if(!record || typeof record !== 'object') return;
            const node = scope === 'nodes';
            const active = record.running || record.pending || record.pendingTasks?.length || record.generationSubmissions?.length
                || ['running','pending','queued','generated_pending_download'].includes(record.status);
            const editable = record.id && !active && !record.task_id && !record.taskId;
            function add(path, field){
                sites.push({scope, id:record.id, nodeId:node ? record.id : record.result_node_id,
                    path, field:editable && field || null});
            }
            function visit(value, prefix){
                if(!value || typeof value !== 'object') return;
                if(value.asset_id && value.edit?.op === 'color' && value.edit.algo_version === 1 && value.edit.source_asset_id === assetId){
                    add((prefix ? prefix+'.' : '')+'edit.source_asset_id',null);
                }
                for(const [key,child] of Object.entries(value)){
                    const path = Array.isArray(value) ? prefix+'['+key+']' : (prefix ? prefix+'.' : '')+key;
                    if(typeof child === 'string' && child.trim() === assetId && scalar.has(key)){
                        const input = node && /^images\[\d+\]\.asset_id$/.test(path) && child === assetId
                            && !value.output_id && !value.outputId && !value.task_id && !value.taskId && !value.edit
                            && !Object.keys(value).some(name => (name !== 'asset_id' && scalar.has(name)) || list.has(name));
                        add(path, input ? 'images' : null);
                    }
                    if(Array.isArray(child) && list.has(key)){
                        child.forEach((item,index)=>{
                            if(typeof item === 'string' && item.trim() === assetId) add(path+'['+index+']', prefix ? null : key);
                        });
                    }
                    if(child && typeof child === 'object') visit(child,path);
                }
            }
            visit(record,'');
        }
        for(const mutation of mutations){
            if(mutation.op === 'upsert_node') inspect(mutation.node,'nodes');
            if(mutation.op === 'set_canvas_meta') for(const row of mutation.history || []) inspect(row,'history');
        }
        return sites;
    }

    return {
        missingMediaReferences,
        mergeCanvasValue:mergeThreeWay,
        originalDeletionReadSet,
        projectCanvasWithMutations,
        flushProjectCanvasMutations,
        rebaseProjectCanvasMutations,
        rebaseProjectCanvasResponse,
        mutationsFromCanvas,
        nodeForPersistence,
        snapshotFromCanvas,
        durableSnapshotFromCanvas,
    };
});
