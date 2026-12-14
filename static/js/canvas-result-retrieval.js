// #493: private queue DTOs describe retrieval, never media assets or generation inputs.
var canvasResultRetrieval = (function () {
    'use strict';
    let services = {}, project = '', epoch = 0, version = 0, timer = null, loading = null;
    let groups = new Map(), pending = new Set(), chains = new Map(), notices = new Map(), incarnations = new Map();
    let listError = '', panelOpen = false, paintedKey = '', unverifiedLabel = '', paintedHistory;
    const working = new Set(['downloading', 'retrying', 'recovering']);
    const originalItems = new WeakMap();
    // #665：节点卡里开着的「失败说明」及其滚动位置，键是节点 + 生成记录 + 原图。原图序号会缺失或重复（#614），不用它。
    const disclosures = new Map();
    const phaseCopy = new Map([
        ['pending', ['StatusPending', '待取回', 'Pending retrieval']],
        ['failed', ['StatusFailed', '取回失败，可重试', 'Retrieval failed']],
        ['downloading', ['StatusDownloading', '下载中', 'Downloading']],
        ['retrying', ['StatusRetrying', '重试下载中', 'Retrying download']],
        ['recovering', ['StatusRecovering', '查询原结果中', 'Recovering original']],
        ['expired', ['StatusExpired', '链接已过期', 'Link expired']],
        ['unavailable', ['StatusUnavailable', '已确认无法取回', 'Confirmed unavailable']],
        ['succeeded', ['StatusSaved', '已保存', 'Saved']],
    ]);
    const esc = value => String(value ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
    const en = () => window.StudioI18n?.lang() === 'en';
    const text = (zh, english) => en() ? english : zh;
    function retrievalText(suffix, zh, english) {
        const key = `smart.retrieval${suffix}`;
        const translated = window.StudioI18n?.t?.(key);
        return translated && translated !== key ? translated : text(zh, english);
    }
    const task = log => String(log?.task_id || log?.taskId || log?.request?.task_id || '');
    const owner = log => String(log?.result_node_id || log?.nodeId || '');
    const key = (history, id) => `${history}:${id}`;
    const current = (p, e) => services.getProjectId?.() === p && project === p && epoch === e;
    function historyGroup(log, images = log?.outputs?.filter(output => output?.asset_id) || []) {
        const group = groups.get(String(log?.id || ''));
        if (!group || group.project_id !== project || group.task_id !== task(log) || group.node_id !== owner(log)) return null;
        const deleted = new Set((log.deletedOutputTombstones || []).map(item => item.deleted_output_id || item.output_id).filter(Boolean));
        // Indexes describe presentation, not ownership. Only an exact archived output can settle a stale queue item.
        const saved = new Set(images.map(image => image?.output_id).filter(Boolean));
        if (!deleted.size && !group.items.some(item => item.status !== 'succeeded' && saved.has(item.output_id))) return group;
        const items = group.items.filter(item => !deleted.has(item.output_id)).map(item => saved.has(item.output_id)
            ? {...item, status:'succeeded', can_retrieve:false} : item);
        const visible = {...group, items};
        originalItems.set(visible, group.items);
        return visible;
    }
    function valid(group) {
        if (!group || group.project_id !== project || typeof group.history_id !== 'string' || !group.task_id || !group.node_id || !Array.isArray(group.items)) return false;
        // A bad display index cannot invalidate siblings; item IDs still have to identify a unique action.
        const ids = new Set();
        return group.items.every(item => item && typeof item.id === 'string' && item.id && !ids.has(item.id) && ids.add(item.id)
            && typeof item.can_retrieve === 'boolean' && typeof item.status === 'string');
    }
    function originalIndex(group, item) {
        // #614: the queue's output index is independent of candidate cells and must stay unambiguous before tombstone filtering.
        const {index} = item;
        if (!Number.isSafeInteger(index) || index < 0 || index >= Number.MAX_SAFE_INTEGER) return null;
        const items = originalItems.get(group) ?? group.items;
        return items.some(sibling => sibling.id !== item.id && sibling.index === index) ? null : index;
    }
    function listedGroups(logs) {
        return [...groups.values()].map(group => {
            const log = logs.find(entry => entry.id === group.history_id);
            return log ? historyGroup(log) : group;
        }).filter(Boolean);
    }
    function nodeGroup(node, taskId = '') {
        const tasks = node?.pendingTasks || [];
        // Canonical reloads drop pendingTasks; the trusted listing and canonical history own the result.
        // A still-present task list must agree, so an in-flight replacement cannot inherit old actions.
        return (services.getHistory?.() || []).map(log => historyGroup(log, node?.images)).find(group => group && group.node_exists !== false && group.node_id === node?.id
            && (!taskId || group.task_id === taskId)
            && (!tasks.length || tasks.some(item => item.taskId === group.task_id && item.download?.history_id === group.history_id))) || null;
    }
    const actionable = group => group.items.filter(item => item.status !== 'succeeded' && item.can_retrieve && !working.has(item.status) && !pending.has(key(group.history_id, item.id)));
    const missing = group => group.items.filter(item => item.status !== 'succeeded');
    const terminal = item => item.status === 'unavailable' || (item.status === 'expired' && !item.can_retrieve);
    const remaining = group => missing(group).filter(item => !terminal(item) && (item.can_retrieve || working.has(item.status) || pending.has(key(group.history_id,item.id))));
    const unavailable = group => missing(group).filter(item => !remaining(group).includes(item) && ['unavailable','expired'].includes(item.status));
    function ttl(item) {
        if (!Number.isFinite(item.remaining_seconds)) return text('有效期未知', 'Expiry unknown');
        const seconds = Math.max(0, Math.floor(item.remaining_seconds));
        if (seconds < 60) return text('即将过期', 'Expiring soon');
        const minutes = Math.ceil(seconds / 60);
        return seconds >= 3600
            ? text(`剩余约 ${Math.floor(minutes / 60)} 小时 ${minutes % 60} 分`, `About ${Math.floor(minutes / 60)} hours ${minutes % 60} minutes remaining`)
            : text(`剩余 ${minutes} 分钟`, `${minutes} minute${minutes === 1 ? '' : 's'} remaining`);
    }
    function phase(group, item) {
        if (pending.has(key(group.history_id, item.id)) && item.status !== 'succeeded' && !terminal(item) && !working.has(item.status)) return retrievalText('StatusRetrieving', '取回中', 'Retrieving');
        if (item.status === 'expired' && item.can_retrieve) return retrievalText('StatusExpiredRecoverable', '链接已过期，仍可查询原结果', 'Link expired; original recoverable');
        return retrievalText(...(phaseCopy.get(item.status) || ['StatusUnknown', '等待状态更新', 'Awaiting status']));
    }
    // 不可拆开的一段；只有 Agent 任务卡给它加 nowrap（#665，不出现单字行）。
    const segment = html => `<span class="retrieval-seg">${html}</span>`;
    function actionHtml(button) {
        return `<span class="retrieval-action">${button}<span class="retrieval-no-charge">${text('不扣费','No charge')}</span></span>`;
    }
    function button(group, item) {
        return actionHtml(`<button type="button" data-retrieval-history="${esc(group.history_id)}" data-retrieval-item="${esc(item.id)}" ${actionable(group).includes(item) ? '' : 'disabled'} title="${text('只取回原结果，不会重新生成、不扣费','Retrieve original only; no generation or charge')}"><svg class="ico" aria-hidden="true"><use href="#i-download"/></svg>${text('重新取回','Retrieve again')}</button>`);
    }
    function slotHtml(group, item, style = '') {
        const index = originalIndex(group,item);
        const ordinal = index === null ? '' : retrievalText('OriginalOrdinal', '第 {n} 张原图', 'Original image {n}').replace('{n}', String(index + 1));
        const label = ordinal || retrievalText('Original', '原结果', 'Original result');
        // The group already names the ordinal, so live announcements only repeat a changed phase.
        const status = `<span>${ordinal ? `<span aria-hidden="true">${esc(ordinal)} · </span>` : ''}<span role="status">${esc(phase(group,item))}</span></span>`;
        const mb = value => `${(Number(value) / (1024 * 1024)).toFixed(1)} MB`;
        const bytes = Number.isFinite(item.downloaded_bytes) ? `${mb(item.downloaded_bytes)}${Number.isFinite(item.total_bytes) ? ` / ${mb(item.total_bytes)}` : ''}` : '';
        const estimate = item.total_bytes == null && item.estimated_bytes && (item.status === 'downloading' || item.status === 'retrying')
            ? receiveEstimateHtml(item.downloaded_bytes, item.estimated_bytes) : '';
        const settled = terminal(item) || item.status === 'succeeded';
        const actions = settled ? '' : `${button(group,item)}<small>${esc(ttl(item)).replace(/\d+ 小时 \d+ 分$/, segment('$&'))}</small>`;
        return `<div class="retrieval-slot" style="${esc(style)}" data-retrieval-slot="${esc(item.id)}" data-retrieval-slot-history="${esc(group.history_id)}" role="group" aria-label="${esc(label)}">${status}${actions}${estimate || (bytes ? `<small>${esc(bytes)}</small>` : '')}${item.error ? `<details><summary>${text('失败说明','Error details')}</summary><span>${esc(item.error)}</span></details>` : ''}</div>`;
    }
    function batchHtml(group, offerSingle) {
        const n = remaining(group).length;
        const label = n === 1 ? text('取回','Retrieve') : `${text('全部取回','Retrieve all')}（${n}）`;
        return n >= (offerSingle ? 1 : 2) ? actionHtml(`<button type="button" data-retrieval-history="${esc(group.history_id)}" data-retrieval-all="1" ${actionable(group).length ? '' : 'disabled'} title="${text('只取回原结果，不会重新生成、不扣费','Retrieve original only; no generation or charge')}">${label}</button>`) : '';
    }
    function generatedText(group) {
        return remaining(group).length ? text('原图已生成，待取回','Original generated; awaiting retrieval') : text('原图已生成','Original generated');
    }
    // offerSingle 只给画布上的批量和排版框节点：它们的窄格藏掉了格内按钮（#668）。别处每格都有按钮，再给就是重复入口（review 1252）。
    function summaryHtml(group, compact = false, offerSingle = false) {
        if (!group || !missing(group).length) return '';
        const n = remaining(group).length, terminal = unavailable(group).length;
        const saved = group.items.length - missing(group).length, unresolved = missing(group).length - n - terminal;
        const lead = esc(text('原图已生成','Original generated'));
        const counts = [n ? `${n} ${text('张待取回','awaiting retrieval')}` : '', saved ? `${saved} ${text('张已保存','saved')}` : '', terminal ? `${terminal} ${text('张无法取回','unavailable')}` : '', unresolved ? `${unresolved} ${text('张等待状态确认','awaiting status')}` : ''].filter(Boolean);
        const parts = counts.join(' · ');
        // 「·」跟在前一段末尾，换行时不会出现在行首。
        const full = [lead, ...counts].map((part, i) => segment(i < counts.length ? `${part} ·` : part)).join(' ');
        // #645：批量节点和排版框节点的汇总条放不下完整文案，会折行、末行只剩一个字（#665）；
        // 视觉上只留状态段，完整文案留给 title 与读屏保留的 lead（review 1104、1259）。
        const label = compact ? `<span class="retrieval-summary-lead">${lead} · </span>${parts}` : full;
        const strongAttr = compact ? ` class="retrieval-summary-compact" title="${lead} · ${parts}"` : '';
        return `<div class="retrieval-summary" role="status"><strong${strongAttr}>${label}</strong>${batchHtml(group, offerSingle)}<small>${text('只取回原结果，不会重新生成、不扣费','Original results only; no generation or charge')}</small>${notices.has(group.history_id) ? `<span role="alert">${esc(notices.get(group.history_id))}</span>` : ''}</div>`;
    }
    function slots(group, outputs) {
        const used = new Set();
        const result = group.items.map(item => {
            const index = originalIndex(group,item);
            const outputIndex = outputs.findIndex((output, i) => !used.has(i) && (item.output_id ? output.output_id === item.output_id : index !== null && output.output_order === index));
            if (outputIndex < 0) return {index, item};
            used.add(outputIndex);
            return {index, output:outputs[outputIndex], outputIndex};
        });
        outputs.forEach((output, index) => { if (!used.has(index)) result.push({index:Number.isInteger(output.output_order) ? output.output_order : result.length, output, outputIndex:index}); });
        return result.sort((a,b) => (a.index ?? Infinity) - (b.index ?? Infinity));
    }
    function activeSlots(node, taskId, total) {
        const group = nodeGroup(node, taskId);
        const history = (services.getHistory?.() || []).find(log => task(log) === taskId && owner(log) === node.id);
        const images = node.images || [];
        const rows = new Map();
        const inGrid = index => Number.isInteger(index) && index >= 0 && index < total;
        const savedRow = id => {
            const outputIndex = id ? images.findIndex(output => output.output_id === id) : -1;
            return outputIndex < 0 ? null : {output:images[outputIndex], outputIndex};
        };
        // #581: a provable candidate index takes priority over arrival order and legacy aliases.
        const items = [...(group?.items || []).map(item => ({record:item, fallback:originalIndex(group,item), item})),
            ...(history?.outputs || []).map(output => ({record:output, fallback:output.output_order}))];
        const displayed = new Set();
        for(const explicit of [true, false]){
            for(const {record, fallback, item} of items){
                const index = explicit ? record.candidate_index : fallback;
                if((record.candidate_index != null) !== explicit || !inGrid(index)) continue;
                const saved = savedRow(record.output_id);
                if(saved && !displayed.has(saved.outputIndex) && (!rows.has(index) || (explicit && !rows.get(index).output))){
                    rows.set(index, saved);
                    displayed.add(saved.outputIndex);
                } else if(!rows.has(index) && item && item.status !== 'succeeded'){
                    rows.set(index, {item});
                }
            }
        }
        return {group, rows};
    }
    function nodeView(node) {
        const group = nodeGroup(node);
        if (!group) return null;
        const tasks = node.pendingTasks || [];
        // A download marker can outlive generation. It never suppresses a different live task on the node.
        const retiredTaskId = (group.generation_active ?? !['download_failed', 'unavailable'].includes(group.status)) === false
            ? group.task_id : '';
        const active = tasks.some(task => task.taskId !== retiredTaskId);
        const settled = (!node.pending && !node.queued) || (retiredTaskId && !active);
        return {group, retiredTaskId, settled: Boolean(settled), hasMissing:missing(group).length > 0};
    }
    function nodeHtml(node, layout, renderSaved, group = nodeView(node)?.settled ? nodeGroup(node) : null) {
        if (!group || !missing(group).length) return '';
        const rows = slots(group, node.images || []);
        // A singleton shares the image's inner viewport, not the padded outer node box (#493).
        const width = layout.thumb;
        const height = layout.batchThumbHeight || Math.round(width * 3 / 4);
        const style = layout.single ? 'width:100%;height:100%' : `--thumb-w:${width}px;--thumb-h:${height}px;width:${width}px;height:${height}px`;
        const batchCard = !layout.single || Boolean(layout.batchThumbHeight);
        return `<div class="retrieval-node pending-batch-stack${layout.single ? ' retrieval-single' : ''}${layout.batchThumbHeight ? ' retrieval-frame' : ''}">${summaryHtml(group, batchCard, batchCard).replace('class="retrieval-summary"','class="retrieval-summary batch-statusbar"')}<div class="thumb-grid" data-thumb-scroll="1" style="--thumb-cols:${layout.cols};--thumb-size:${width}px;--thumb-max-height:${layout.gridHeight || height}px;gap:${layout.batchGap ?? 12}px">${rows.map((row, position) => row.output ? renderSaved(row.output,row.outputIndex,style,position) : slotHtml(group,row.item,style)).join('')}</div></div>`;
    }
    function batchHeight(node, grid) {
        const view = nodeView(node);
        // The settled retrieval footer replaces the generation status area, not the active grid.
        return view?.settled && view.hasMissing && view.group.items.length > 1
            ? grid.gridH + SMART_GROUP_LAYOUT.PADDING * 2 + BATCH_STATUSBAR_H : 0;
    }
    function viewKey(list) {
        return JSON.stringify([...list.values()].map(group => ({...group, remaining_seconds:undefined,
            items:group.items.map(item => ({...item, remaining_seconds:ttl(item)}))})));
    }
    function groupHeading(group, index) {
        const log = (services.getHistory?.() || []).find(entry => entry.id === group.history_id);
        const label = String(log?.displayPrompt || log?.prompt || log?.title || '').trim();
        return label && label !== group.history_id ? label : `${text('生成记录', 'Generation record ')}${index + 1}`;
    }
    function paint() { paintedKey = viewKey(groups); paintToolbar(); services.repaint?.(); }
    function panelIdentity(control) {
        const history = control.closest('[data-retrieval-group]')?.dataset.retrievalGroup ?? '';
        const item = control.closest('[data-retrieval-slot]')?.dataset.retrievalSlot ?? '';
        const kind = control.hasAttribute('data-retrieval-close') ? 'close'
            : control.hasAttribute('data-retrieval-refresh') ? 'refresh'
            : control.hasAttribute('data-retrieval-all') ? 'all' : control.tagName;
        // Item IDs are only unique within a history; tuple encoding also avoids delimiter collisions.
        return JSON.stringify([history, item, kind]);
    }
    function togglePanel(badge, focus) {
        panelOpen = !panelOpen;
        paintToolbar();
        if(panelOpen){
            if(focus) document.getElementById('smartRetrievalPanel')?.querySelector('[data-retrieval-close]')?.focus({preventScroll:true});
            void refresh();
        } else if(focus) badge.focus({preventScroll:true});
    }
    document.addEventListener('keydown', event => {
        if(event.key?.toLowerCase() !== 'r' || !event.altKey || event.shiftKey || event.ctrlKey || event.metaKey
            || event.defaultPrevented || event.repeat || event.isComposing || event.keyCode === 229) return;
        const target = event.target;
        if(target?.isContentEditable || target?.closest?.('input, textarea, select, [role="textbox"]')
            || window.FireflyEscapeStack?.size || document.querySelector('dialog[open]') || services.writeLocked?.()) return;
        const badge = document.getElementById('smartRetrievalToggle');
        if(!badge || badge.hidden || badge.disabled || !project || !document.getElementById('smartRetrievalPanel')) return;
        // Alt+R must not also arm the canvas's bare-R gesture.
        event.preventDefault();
        event.stopPropagation();
        togglePanel(badge, true);
    });
    function paintToolbar() {
        const badge = document.getElementById('smartRetrievalToggle');
        if (!badge) return;
        paintedHistory = services.getHistory?.();
        const listed = listedGroups(paintedHistory || []);
        const n = listed.reduce((sum,group) => sum + remaining(group).length, 0);
        // Local submission markers are not authoritative original slots and cannot change that count.
        unverifiedLabel = services.getUnverifiedSubmissionLabel?.() || '';
        const originals = listError ? text('取回列表读取失败','Retrieval list unavailable')
            : n ? `${n} ${text('张待取回','awaiting retrieval')}` : '';
        const label = [originals, unverifiedLabel].filter(Boolean).join(' · ');
        // #646：面板开着时入口不隐藏。最后一张原图取回成功或确认取不回，用户要先在面板里看到这次的结果；
        // 关掉面板后入口才消失。
        badge.hidden = !label && !panelOpen;
        let count = document.getElementById('smartRetrievalCount') || badge.querySelector('.retrieval-count');
        if (!count) {
            count = document.createElement('span');
            count.className = 'retrieval-count';
            badge.appendChild(count);
        }
        count.textContent = label;
        badge.title = [label, retrievalText('ShortcutHint', '取回面板（Alt+R）', 'Retrieval panel (Alt+R)')].filter(Boolean).join(' · ');
        badge.setAttribute('aria-label',label);
        badge.setAttribute('aria-keyshortcuts','Alt+R');
        badge.setAttribute('aria-expanded', String(panelOpen));
        badge.onclick = () => togglePanel(badge, false);
        const panel = document.getElementById('smartRetrievalPanel');
        if (!panel) return;
        const focused = !panel.hidden && document.activeElement && panel.contains(document.activeElement) ? panelIdentity(document.activeElement) : null;
        panel.hidden = !panelOpen;
        if (!panelOpen) return;
        const expanded = new Set([...panel.querySelectorAll('details')].filter(details => details.open).map(panelIdentity));
        const scrollTop = panel.scrollTop;
        panel.innerHTML = `<header><strong>${text('本项目待取回','Project retrievals')}</strong><button type="button" data-retrieval-close aria-label="${text('关闭','Close')}">×</button></header>${unverifiedLabel ? `<p role="status">${esc(unverifiedLabel)}</p>` : ''}${listError ? `<p role="alert">${esc(listError)}</p><button type="button" data-retrieval-refresh>${text('重新读取','Reload')}</button>` : ''}${listed.filter(group => missing(group).length).map((group,index) => `<section data-retrieval-group="${esc(group.history_id)}"><h3>${esc(groupHeading(group,index))}</h3>${summaryHtml(group)}<div class="retrieval-project-slots">${group.items.map(item => slotHtml(group,item)).join('')}</div></section>`).join('') || `<p>${text('没有待取回原件','No pending originals')}</p>`}`;
        panel.querySelector('[data-retrieval-close]').onclick = () => { panelOpen=false; paintToolbar(); badge.focus(); };
        const retry = panel.querySelector('[data-retrieval-refresh]');
        if(retry) retry.onclick = () => void refresh();
        panel.onkeydown = event => { if(event.key === 'Escape') {panelOpen=false; paintToolbar(); badge.focus();} };
        bind(panel, true);
        panel.querySelectorAll('details').forEach(details => { details.open = expanded.has(panelIdentity(details)); });
        // Polls may replace controls, but must not take focus from outside or revive a closed panel.
        if (focused) {
            const target = [...panel.querySelectorAll('button, summary')].find(control => panelIdentity(control) === focused && !control.disabled);
            (target || panel.querySelector('[data-retrieval-close]')).focus({preventScroll:true});
        }
        panel.scrollTop = scrollTop;
    }
    async function request(url, options = {}) {
        const response = await (services.fetch || window.fetch)(url, {credentials:'same-origin', ...options});
        const data = await response.json();
        if (!response.ok) throw new Error(typeof data.detail === 'string' ? data.detail : `HTTP ${response.status}`);
        return data;
    }
    function base(p) { return `/api/project-library/${encodeURIComponent(p)}/image-result-downloads`; }
    async function refresh() {
        syncProject();
        if (!project) return;
        if (loading) return loading;
        const p=project, e=epoch, v=version;
        const run = (async () => {
            try {
                const data = await request(base(p));
                if (!current(p,e) || version !== v) return;
                if (!Array.isArray(data.groups) || !data.groups.every(valid)) throw new Error(text('取回列表身份或结构无效','Invalid retrieval identity or schema'));
                const incoming = new Map(data.groups.map(group => [group.history_id,group]));
                const archiveChanged = [...groups.values()].some(before => {
                    const after = incoming.get(before.history_id);
                    return !after || after.items.some(item => item.status === 'succeeded' && before.items.some(old => old.id === item.id && old.status !== 'succeeded'));
                });
                if(archiveChanged && !await services.adoptCanonical?.(p)) throw new Error(text('原件状态已更新，画布同步未确认','Original state updated; canvas synchronization not confirmed'));
                if(!current(p,e) || version !== v) return;
                const changed = listError || paintedKey !== viewKey(incoming);
                groups = incoming; listError='';
                if (changed) paint();
                else if (!document.getElementById('smartRetrievalToggle')?.onclick) paintToolbar();
            } catch(error) {
                if(current(p,e) && version === v) {listError=String(error.message || error); paintToolbar();}
            } finally { if(current(p,e)) {loading=null; schedule();} }
        })();
        loading=run; return run;
    }
    function schedule() {
        clearTimeout(timer);
        timer=setTimeout(() => {timer=null; void refresh();}, [...groups.values()].some(group => group.items.some(item => working.has(item.status))) || pending.size ? 1000 : 10000);
    }
    function syncProject() {
        const p=services.getProjectId?.() || '';
        if(p === project) return;
        project=p; epoch++; version++; groups=new Map(); pending=new Set(); chains=new Map(); notices=new Map(); incarnations=new Map(); loading=null; listError=''; panelOpen=false; paintedKey=''; disclosures.clear(); clearTimeout(timer); timer=null; paintToolbar();
    }
    function retireHistory(projectId, historyIds) {
        if(project !== projectId) return;
        for(const historyId of historyIds){
            incarnations.set(historyId, (incarnations.get(historyId) || 0) + 1);
            groups.delete(historyId);
            notices.delete(historyId);
            for(const id of pending){ if(id.startsWith(`${historyId}:`)) pending.delete(id); }
        }
        // Retain chains: #594 Undo must wait for requests on the retired lease to settle.
        version++;
    }
    function sync() {
        syncProject();
        if((services.getUnverifiedSubmissionLabel?.() || '') !== unverifiedLabel
            || (groups.size && services.getHistory?.() !== paintedHistory)) paintToolbar();
        if(project && !loading && !timer) void refresh();
    }
    async function resumeRestoredHistory(projectId, historyId, generation, isCurrent) {
        syncProject();
        const e=epoch;
        const restored = () => {
            if(!current(projectId,e) || !isCurrent()) return null;
            const log=(services.getHistory?.() || []).find(entry => entry.id === historyId);
            return log?.download_restored === true && log.download_generation === generation ? log : null;
        };
        const log=restored(), receipt=log?.download;
        const matches=group => valid(group) && group.history_id === historyId && group.task_id === task(log) && group.node_id === owner(log);
        if(!generation || !matches(receipt)) return;
        const ids=new Set(receipt.items.filter(item => item.status === 'pending' && item.can_retrieve).map(item => item.id));
        if(!ids.size) return;
        // The prior request may be unwinding the deleted queue. Consult its replacement only after that chain settles (#594).
        while(restored()) {
            const previous=chains.get(historyId);
            await previous;
            if(!restored()) return;
            if(chains.get(historyId) !== previous) continue;
            try {
                const queue=await request(`${base(projectId)}/${encodeURIComponent(historyId)}`);
                if(!restored()) return;
                if(chains.get(historyId) !== previous) continue;
                if(!matches(queue)) return;
                const selected=queue.items.filter(item => item.status === 'pending' && item.can_retrieve && ids.has(item.id)).map(item => item.id);
                if(!selected.length) return;
                groups.set(historyId,queue);
                return retrieve(historyId,selected,false,{isCurrent,restored});
            } catch(error) {
                if(restored()) {notices.set(historyId,String(error.message || error));paint();}
                return;
            }
        }
    }
    async function retrieve(historyId, ids, projectList = false, restore = null) {
        if(services.writeLocked?.()) return;
        syncProject();
        const readLog=()=>(services.getHistory?.() || []).find(entry => entry.id === historyId);
        const log=readLog();
        const group=log ? historyGroup(log) : groups.get(historyId), p=project, e=epoch;
        const incarnation=incarnations.get(historyId);
        const sameIncarnation = () => current(p,e) && incarnations.get(historyId) === incarnation;
        // Server-listed groups outlive the client's bounded history window; canonical tombstones still veto every surface.
        if(!group || !valid(group) || (!projectList && !log)) return;
        const allowed=new Set(actionable(group).map(item => item.id));
        const selected=[...new Set(ids)].filter(id => allowed.has(id));
        if(!selected.length) return;
        selected.forEach(id => pending.add(key(historyId,id))); version++; paint(); schedule();
        const previous=chains.get(historyId) || Promise.resolve();
        const run=previous.then(async () => {
            // #594: a queued selection for a retired generation must not drive its replacement.
            const sameView = () => sameIncarnation() && !services.writeLocked?.()
                && (!log?.download_generation || readLog()?.download_generation === log.download_generation)
                && (!restore || (restore.isCurrent() && restore.restored()));
            try {
                if(!sameView()) return;
                const result=await request(`${base(p)}/${encodeURIComponent(historyId)}/redownload`, {method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({item_ids:selected})});
                if(!sameView()) return;
                if(result.history_id !== historyId || (result.items && (!valid(result) || result.task_id !== group.task_id || result.node_id !== group.node_id))) throw new Error(text('取回响应身份不匹配','Retrieval response identity mismatch'));
                if(!await services.adoptCanonical?.(p, sameView)) throw new Error(text('原件状态已更新，画布同步未确认；请稍后刷新','Original state updated; canvas synchronization not confirmed'));
                if(!sameView()) return;
                if(result.items) groups.set(historyId,result);
                else if(result.status === 'succeeded') groups.delete(historyId);
                else throw new Error(text('取回响应缺少逐项状态','Retrieval response lacks item states'));
                notices.delete(historyId);
            } catch(error) { if(sameView()) notices.set(historyId,String(error.message || error)); }
            finally { if(sameIncarnation()) {selected.forEach(id => pending.delete(key(historyId,id))); version++; paint(); schedule();} }
        });
        chains.set(historyId,run); return run;
    }
    // 画布每次重画都整段换掉节点卡（轮询数据变化、点中节点都会走到），不记住的话说明会自己收起。
    function keepDisclosures(world) {
        const present = new Set();
        world.querySelectorAll('.retrieval-slot details').forEach(details => {
            const slot = details.closest('[data-retrieval-slot]');
            const id = JSON.stringify([details.closest('.image-node')?.dataset.id, slot.dataset.retrievalSlotHistory, slot.dataset.retrievalSlot]);
            const body = details.querySelector('span');
            present.add(id);
            if (disclosures.has(id)) { details.open = true; body.scrollTop = disclosures.get(id); }
            // toggle 是异步派发的，可能晚于下一次重画：只记开合，不覆盖已记下的滚动位置。
            details.ontoggle = () => {
                if (!details.open) disclosures.delete(id);
                else if (!disclosures.has(id)) disclosures.set(id, body.scrollTop);
            };
            // 已换下的元素读出来的 scrollTop 是 0。
            body.onscroll = () => { if (body.isConnected && disclosures.has(id)) disclosures.set(id, body.scrollTop); };
        });
        for (const id of disclosures.keys()) if (!present.has(id)) disclosures.delete(id);
    }
    function bind(root, projectList = false) {
        // 只认画布：取回面板自己保留展开状态，生成历史不在这里记，它们重绑也不能清掉画布的记录。
        if (root?.id === 'world') keepDisclosures(root);
        // 节点拖拽听的是 mousedown：按在「失败说明」上不拦，就会开始拖节点，click 落不到 summary，鼠标展不开。
        // click 也不上传：节点被点中会当场重绘，这一下的展开动作就落在已经换掉的元素上。槽位其余位置照旧可以拖动、选中节点。
        const keepDisclosure = event => { if(event.target?.closest?.('summary')) event.stopPropagation(); };
        root?.querySelectorAll?.('.retrieval-slot, .retrieval-summary').forEach(element => {
            element.onpointerdown = event => event.stopPropagation();
            element.ondblclick = event => event.stopPropagation();
            element.onmousedown = keepDisclosure;
            element.onclick = keepDisclosure;
        });
        root?.querySelectorAll?.('[data-retrieval-history]').forEach(button => {
            button.onpointerdown = event => event.stopPropagation();
            button.onclick = event => {
                event.stopPropagation();
                const group=groups.get(button.dataset.retrievalHistory);
                if(group) return retrieve(group.history_id, button.dataset.retrievalAll ? actionable(group).map(item => item.id) : [button.dataset.retrievalItem], projectList);
            };
        });
    }
    return {configure(next) {services={...services,...next};}, sync, refresh, retrieve, retireHistory, resumeRestoredHistory, bind, historyGroup, nodeGroup, nodeView, activeSlots, nodeHtml, batchHeight, slotHtml, slots, summaryHtml, generatedText};
})();
