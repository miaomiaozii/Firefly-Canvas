// @ts-check

/** @typedef {{present: boolean, value?: any}} AgentDiffState */
/** @typedef {{entity: string, id: string, path: string[], before: AgentDiffState, after: AgentDiffState}} AgentDiff */
/** @typedef {{op_id: string, turn_id: string | null, agent_node_id: string, tool: string, before: any[], after: any[], touched_node_ids: string[], irreversible_effects: any[], undone: boolean}} AgentDiffOperation */
/** @typedef {{turnId: string | null, stopped?: boolean, operations: AgentDiffOperation[], phase: string, notice: string, conflictDetails?: string, capped: boolean, foreign: boolean, request: number, expanded: Set<string>, busy: boolean}} AgentCompletionCard */
/** @typedef {{getProjectId: () => string, getView: (id: string) => any, getViews: () => [string, any][], hasNode: (id: string) => boolean, nodeLabels: () => Map<string, string>, refreshView: (id: string) => void, append: (state: any, message: any) => void, locked: (state: any) => boolean, ask: (text: string) => Promise<boolean>, reload: (project: string) => Promise<boolean>, revealRow: (state: any, body: HTMLElement, row: Element) => void, marks: (project: string, marks: any[]) => void}} AgentCompletionDependencies */

var canvasAgentCompletion = (function () {
    /** @type {Partial<AgentCompletionDependencies>} */
    let deps = {};
    let listening = false;
    /** @type {Set<string>} */
    const writing = new Set();
    /** @type {WeakMap<AgentCompletionCard, () => boolean>} */
    const loads = new WeakMap();
    /** @type {{nodeId: string, opId: string, turnId: string | null, current: () => boolean} | null} */
    let revealTarget = null;
    const labels = {added: 'Added', frames: 'Frames', prompts: 'Prompts', moves: 'Moves', generation: 'Generation', other: 'Other'};

    /** @param {string} name @param {Record<string, string | number>} [values] */
    function t(name, values) {
        const key = `smart.agentCompletion${name}`;
        const localWindow = /** @type {Window & {StudioI18n?: {t: (key: string) => string}}} */ (window);
        const text = localWindow.StudioI18n?.t(key) ?? key;
        return values ? text.replace(/\{(\w+)\}/g, (match, slot) => String(values[slot] ?? match)) : text;
    }

    /** @param {unknown} value */
    function safe(value) {
        return String(value ?? '').replace(/[&<>"']/g, ch => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[ch] || ch));
    }
    /** @param {unknown} value @returns {string | null} */
    function identity(value) { return typeof value === 'string' && value.trim() ? value : null; }
    /** @param {any} value */
    function display(value) { return typeof value === 'string' ? value : JSON.stringify(value) ?? t('NoValue'); }
    /** @param {AgentDiffState} state */
    function stateText(state) { return state.present ? display(state.value) : t('Absent'); }
    /** @param {any} effect */
    function isMediaExport(effect) { return effect?.kind === 'media_export'; }

    /** @param {AgentCompletionCard} card @param {any} state */
    function renderExports(card, state) {
        const project = identity(state.projectId);
        if (!project || /[^a-z0-9_-]/i.test(project) || project !== deps.getProjectId?.()) return '';
        let items = '';
        for (const op of card.operations) for (const effect of op.irreversible_effects) {
            if (!isMediaExport(effect)) continue;
            const id = identity(effect.export_id), filename = identity(effect.filename);
            if (!id || id.length > 64 || /[^0-9a-f]/i.test(id) || !filename || !Number.isSafeInteger(effect.entry_count)
                || effect.entry_count < 0 || !Number.isSafeInteger(effect.total_bytes) || effect.total_bytes < 0) continue;
            // Exact equality excludes URL spellings that a browser might normalize into a different request.
            const path = `/api/projects/${project}/agent/media/exports/${id}/download`;
            if (effect.download_url !== path) continue;
            const stats = t('ExportTotals', {count: effect.entry_count, bytes: effect.total_bytes.toLocaleString()});
            items += `<li><div class="agent-completion-export-info"><strong>${safe(filename)}</strong><span>${safe(stats)}</span></div>`
                + `<a href="${safe(path)}" download aria-label="${safe(t('ExportDownloadFile', {filename}))}">`
                + `<svg class="ico" aria-hidden="true"><use href="#i-download"/></svg>${safe(t('ExportDownload'))}</a></li>`;
        }
        return items ? `<ul class="agent-completion-exports" aria-label="${safe(t('Exports'))}">${items}</ul>` : '';
    }

    /** @param {string} before @param {string} after */
    function inlineDiff(before, after) {
        let start = 0, end = 0;
        const old = Array.from(before), next = Array.from(after);
        while (start < old.length && start < next.length && old[start] === next[start]) start++;
        while (end < old.length - start && end < next.length - start && old[old.length - 1 - end] === next[next.length - 1 - end]) end++;
        const removed = old.slice(start, old.length - end).join('');
        const added = next.slice(start, next.length - end).join('');
        return safe(old.slice(0, start).join('')) + (removed ? `<del>${safe(removed)}</del>` : '')
            + (added ? `<ins>${safe(added)}</ins>` : '') + safe(end ? old.slice(-end).join('') : '');
    }

    /** @param {AgentDiffOperation} operation @returns {AgentDiff[]} */
    function deltas(operation) {
        const key = (/** @type {any} */ entry) => JSON.stringify([entry.entity, entry.id, entry.path]);
        const valid = (/** @type {any} */ entry, /** @type {string} */ side) => entry && typeof entry.entity === 'string'
            && identity(entry.id) && Array.isArray(entry.path) && entry.path.every((/** @type {any} */ p) => typeof p === 'string')
            && entry[side] && typeof entry[side].present === 'boolean';
        if (!Array.isArray(operation.before) || !Array.isArray(operation.after)) throw new Error(t('InvalidDiff'));
        const after = new Map(operation.after.map(entry => {
            if (!valid(entry, 'after')) throw new Error(t('InvalidDiff'));
            return [key(entry), entry];
        }));
        if (after.size !== operation.after.length || operation.before.length !== after.size) throw new Error(t('IncompleteDiff'));
        const seen = new Set();
        return operation.before.map(entry => {
            if (!valid(entry, 'before')) throw new Error(t('InvalidDiff'));
            const id = key(entry), next = after.get(id);
            if (!next || seen.has(id)) throw new Error(t('IncompleteDiff'));
            seen.add(id);
            return {entity: entry.entity, id: entry.id, path: entry.path, before: entry.before, after: next.after};
        });
    }

    /** @param {AgentDiff} change @returns {keyof typeof labels} */
    function category(change) {
        if (change.entity === 'node') {
            if (!change.path.length && !change.before.present && change.after.present) return change.after.value?.type === 'smart-group' ? 'frames' : 'added';
            if (change.path.some(part => /^(text|prompt|base_prompt|overlay_prompt|promptVariants|promptSegments)$/.test(part))) return 'prompts';
            if (change.path.length === 1 && change.path[0] === 'runSettings'
                && [change.before, change.after].some(side => side.present && side.value && Object.hasOwn(side.value, 'prompt'))) return 'prompts';
            if (change.path.length === 1 && ['x', 'y'].includes(change.path[0])) return 'moves';
            if (['agentStatus', 'lastFailure'].includes(change.path[0])) return 'generation';
        }
        return 'other';
    }

    /** @param {AgentDiffOperation[]} operations */
    function aggregate(operations) {
        /** @type {Record<keyof typeof labels, {op: AgentDiffOperation, change: AgentDiff}[]>} */
        const groups = {added: [], frames: [], prompts: [], moves: [], generation: [], other: []};
        for (const op of operations) for (const change of deltas(op)) groups[category(change)].push({op, change});
        return groups;
    }

    /** @param {string} nodeId @param {any} state @param {AgentCompletionCard} card */
    function capture(nodeId, state, card) {
        const project = state.projectId, host = state.viewHost, epoch = state.viewEpoch, generation = state._timelineGeneration || 0;
        return {project, current: () => Boolean(project && deps.getProjectId?.() === project && deps.getView?.(nodeId) === state
            && deps.hasNode?.(nodeId) && !state.closing && state.projectId === project && state.viewHost === host
            && state.viewEpoch === epoch && (state._timelineGeneration || 0) === generation
            && state.messages.some((/** @type {any} */ message) => message.completion === card))};
    }

    function publishMarks() {
        const project = deps.getProjectId?.();
        if (!project) return;
        /** @type {any[]} */
        const marks = [];
        for (const [, state] of deps.getViews?.() || []) {
            if (state.projectId !== project || state.viewHost !== state.activeHost || state.closing) continue;
            for (const message of state.messages) {
                const card = message.completion;
                if (!card || card.phase !== 'ready') continue;
                // ops.list is newest-first; the painter keeps the last mark for a node.
                for (const op of [...card.operations].reverse()) if (!op.undone) for (const change of deltas(op)) {
                    if (change.entity === 'node' && change.after.present) marks.push({node_id: change.id,
                        kind: !change.path.length && !change.before.present ? 'added' : 'modified', op_id: op.op_id, turn_id: card.turnId});
                }
            }
        }
        deps.marks?.(project, marks);
    }

    /** @param {string} nodeId @param {any} state @param {AgentCompletionCard} card */
    async function load(nodeId, state, card) {
        if (!card.turnId) return;
        const context = capture(nodeId, state, card);
        if (!context.current()) return;
        const request = ++card.request;
        loads.set(card, context.current);
        card.phase = 'loading';
        try {
            const response = await fetch(`/api/projects/${encodeURIComponent(context.project)}/ops?turn_id=${encodeURIComponent(card.turnId)}&limit=1000`);
            const data = await response.json();
            if (!context.current() || request !== card.request) return;
            if (!response.ok || !Array.isArray(data.operations)) throw new Error(t('ReadFailed'));
            card.capped = data.operations.length >= 1000;
            card.foreign = data.operations.some((/** @type {AgentDiffOperation} */ op) => op.agent_node_id !== nodeId || op.turn_id !== card.turnId);
            card.operations = data.operations.filter((/** @type {AgentDiffOperation} */ op) => op.agent_node_id === nodeId && op.turn_id === card.turnId);
            if (new Set(card.operations.map(op => op.op_id)).size !== card.operations.length) throw new Error(t('DuplicateOperation'));
            for (const op of card.operations) {
                if (!identity(op.op_id) || !Array.isArray(op.irreversible_effects) || typeof op.undone !== 'boolean') throw new Error(t('InvalidLog'));
                deltas(op);
            }
            card.phase = 'ready';
        } catch (error) {
            if (!context.current() || request !== card.request) return;
            card.phase = 'error';
            card.operations = [];
            card.notice = t('ReadError', {reason: error instanceof Error ? error.message : String(error)});
        }
        if (!context.current() || request !== card.request) return;
        publishMarks();
        deps.refreshView?.(nodeId);
    }

    /** @param {string} nodeId @param {any} state @param {any} event */
    function complete(nodeId, state, event, nativeAborted = false) {
        const watchdog = event.type === 'error' && event.code === 'PI_ABORT_TIMEOUT' && event.runtime_stopped === true;
        if ((!watchdog && event.type !== 'agent_end') || event.willRetry === true || (event.host || 'pi') !== state.viewHost
            || (event.node_id && event.node_id !== nodeId) || (event.project_id && event.project_id !== state.projectId)) return;
        const stopped = watchdog || nativeAborted;
        const turnId = identity(event.turn_id);
        let card = turnId && state.messages.find((/** @type {any} */ message) => message.completion?.turnId === turnId)?.completion;
        if (!card) {
            /** @type {AgentCompletionCard} */
            const next = {turnId, stopped, operations: [], phase: turnId ? 'idle' : 'legacy', notice: '', capped: false, foreign: false,
                request: 0, expanded: new Set(), busy: false};
            card = next;
            deps.append?.(state, {role: 'completion', text: '', completion: card});
        } else if (stopped) card.stopped = true;
        // Older-page reducers have no project context. They may create rows, never issue effects.
        if (state.projectId && turnId) void load(nodeId, state, card);
    }

    /** @param {any} state @param {AgentCompletionCard} card */
    function canWrite(state, card) {
        return state.viewHost === state.activeHost && !state._applyingReplay && !state._batchHistory && !state.composing
            && !deps.locked?.(state) && !writing.has(state.projectId) && card.phase === 'ready' && !card.busy;
    }

    /** @param {any[]} conflicts */
    function describeUndoConflicts(conflicts) {
        const fieldLabels = new Map([['x', 'Position'], ['y', 'Position'], ['w', 'Size'], ['h', 'Size'],
            ['label', 'Title'], ['title', 'Title'], ['text', 'Prompt'], ['runSettings.prompt', 'Prompt'], ['images', 'Images']]);
        const lines = [];
        for (const conflict of conflicts.slice(0, 5)) {
            const id = identity(conflict?.node_id) || identity(conflict?.id);
            if (!id) continue;
            const path = Array.isArray(conflict.path) ? conflict.path.filter(identity).join('.') : '';
            const fields = (path ? [path] : Array.isArray(conflict.changed_fields) ? conflict.changed_fields : [])
                .filter(identity).map((/** @type {string} */ field) => {
                    const label = fieldLabels.get(field);
                    return label ? t(`ConflictField${label}`) : field;
                });
            lines.push(t(conflict.entity === 'connection' ? 'ConflictConnection' : 'ConflictNode', {
                id, fields: [...new Set(fields)].join(t('ConflictFieldSeparator')) || t('ConflictWholeEntity'),
            }));
        }
        if (conflicts.length > 5) lines.push(t('ConflictMore', {count: conflicts.length - 5}));
        return lines;
    }

    /** @param {string} nodeId @param {any} state @param {AgentCompletionCard} card @param {string | null} opId */
    async function undo(nodeId, state, card, opId) {
        const context = capture(nodeId, state, card);
        if (!context.current() || !canWrite(state, card)) return;
        const op = opId ? card.operations.find(item => item.op_id === opId && !item.undone) : null;
        if (opId ? !op : !card.turnId || card.capped || card.foreign || !card.operations.some(item => !item.undone)) return;
        const includesExport = (op ? [op] : card.operations).some(item => !item.undone && item.irreversible_effects.some(isMediaExport));
        const text = [t(op ? 'ConfirmOperation' : 'ConfirmTurn'), t('ConfirmEffects'), t('ConfirmConflicts'),
            `${t('ConfirmExternal')} ${t('MediaRetention')}`, ...(includesExport ? [t('ExportRetention')] : []),
            t('ConfirmTrash'), t('ConfirmLog')].join('\n');
        writing.add(context.project);
        card.busy = true;
        try {
            const approved = await deps.ask?.(text);
            if (!approved || !context.current() || state.viewHost !== state.activeHost || state.composing || deps.locked?.(state)) return;
            card.conflictDetails = '';
            const payload = opId ? {op_id: opId} : {turn_id: card.turnId};
            const response = await fetch(`/api/projects/${encodeURIComponent(context.project)}/ops/undo`, {method: 'POST',
                headers: {'Content-Type': 'application/json', 'X-Agent-Project': context.project}, body: JSON.stringify(payload)});
            const result = await response.json();
            if (!context.current()) return;
            if (!response.ok) {
                const detail = result.detail || result;
                const conflicts = detail.details?.conflicts;
                const summary = t(response.status === 409 ? 'UndoConflict' : response.status === 404 ? 'UndoUnavailable' : 'UndoUnconfirmed',
                    {reason: display(detail.message || detail.code || `HTTP ${response.status}`)});
                const rows = Array.isArray(conflicts) ? conflicts : [];
                card.notice = [summary, ...describeUndoConflicts(rows)].join('\n');
                if (rows.length) card.conflictDetails = JSON.stringify(rows, null, 2);
                return;
            }
            if (!['reverted', 'already_reverted'].includes(result.status) || result.error !== null
                || !Array.isArray(result.reverted) || !Array.isArray(result.already_reverted) || !Array.isArray(result.irreversible_effects)
                || !Array.isArray(result.conflicts) || result.conflicts.length) {
                card.notice = t('UndoInvalidReceipt');
                return;
            }
            card.notice = t(result.status === 'already_reverted' ? 'UndoAlready' : 'UndoAccepted');
            const otherEffects = result.irreversible_effects.filter((/** @type {any} */ entry) => !isMediaExport(entry?.effect));
            if (otherEffects.length) card.notice += `\n${t('ExternalRemains', {effects: display(otherEffects)})}`;
            if (includesExport || otherEffects.length !== result.irreversible_effects.length) card.notice += `\n${t('ExportRetention')}`;
            const merged = await deps.reload?.(context.project);
            if (!context.current()) return;
            card.notice += `\n${t(merged ? 'ReloadAccepted' : 'ReloadUnconfirmed')}`;
            // An op may own descendants in another displayed card. Re-query every loaded logical turn.
            const cards = state.messages.map((/** @type {any} */ message) => message.completion).filter(Boolean);
            await Promise.all(cards.map((/** @type {AgentCompletionCard} */ item) => load(nodeId, state, item)));
        } catch (error) {
            if (context.current()) card.notice = t('UndoError', {reason: error instanceof Error ? error.message : String(error)});
        } finally {
            writing.delete(context.project);
            card.busy = false;
            if (context.current()) deps.refreshView?.(nodeId);
        }
    }

    /** @param {AgentCompletionCard} card @param {string} disabled */
    function renderChanges(card, disabled) {
        let body = '';
        const groups = aggregate(card.operations);
        const undone = ` · ${safe(t('Undone'))}`;
        for (const name of /** @type {(keyof typeof labels)[]} */ (Object.keys(labels))) {
            const rows = groups[name];
            if (!rows.length) continue;
            const count = new Set(rows.map(row => `${row.change.entity}:${row.change.id}`)).size;
            body += `<details data-completion-group="${name}"${card.expanded.has(name) ? ' open' : ''}><summary>${safe(t('Group', {label: t(labels[name]), count}))}</summary>`;
            for (const {op, change} of rows) {
                const diff = name === 'prompts' ? inlineDiff(stateText(change.before), stateText(change.after))
                    : `${safe(stateText(change.before))} → ${safe(stateText(change.after))}`;
                body += `<div class="agent-completion-delta" data-completion-op="${safe(op.op_id)}"><b>${safe(change.id)}</b> <span>${safe(change.path.join('.') || t('Entity'))} · ${safe(op.op_id)}${op.undone ? undone : ''}</span><div>${diff}</div></div>`;
            }
            body += '</details>';
        }
        for (const op of card.operations) {
            const otherEffects = op.irreversible_effects.filter(effect => !isMediaExport(effect));
            body += `<div class="agent-completion-operation"><span>${safe(op.tool)} · ${safe(op.op_id)}${op.undone ? undone : ''}</span>`
                + `<button type="button" data-completion-undo="${safe(op.op_id)}"${op.undone ? ' disabled' : disabled}>${safe(t('UndoOperation'))}</button>`
                + (otherEffects.length ? `<p>${safe(t('Irreversible', {effects: display(otherEffects)}))}</p>` : '')
                + (otherEffects.length !== op.irreversible_effects.length ? `<p>${safe(t('ExportRetention'))}</p>` : '') + '</div>';
        }
        const limits = [card.capped ? t('Capped') : '', card.foreign ? t('Foreign') : '', t('Limits'), t('MediaRetention')].filter(Boolean);
        return body + `<p class="agent-completion-limits">${safe(limits.join(' '))}</p>`;
    }

    /** @param {AgentCompletionCard} card */
    function renderStoppedActions(card) {
        const liveNames = deps.nodeLabels?.();
        const localWindow = /** @type {Window & {StudioI18n?: {t: (key: string) => string}}} */ (window);
        let items = '';
        for (const op of card.operations) {
            const key = `smart.agentToolLabel.${op.tool}`;
            const localized = localWindow.StudioI18n?.t(key);
            const action = localized && localized !== key ? localized : op.tool;
            /** @type {Map<string, {id: string, entity: string, label?: string}>} */
            const targets = new Map();
            for (const {entity, id, path, before, after} of deltas(op)) {
                const key = JSON.stringify([entity, id]);
                const target = targets.get(key) || {id, entity};
                if (entity === 'node') {
                    if (!path.length) target.label ??= identity(after.value?.label) || identity(after.value?.title)
                        || identity(before.value?.label) || identity(before.value?.title) || undefined;
                    else if (path.length === 1 && (path[0] === 'label' || path[0] === 'title')) {
                        target.label ??= identity(after.value) || identity(before.value) || undefined;
                    }
                }
                targets.set(key, target);
            }
            for (const {entity, id, label} of targets.values()) {
                const name = label || (entity === 'node' && liveNames?.get(id)) || id;
                items += `<li data-completion-stopped-action="${safe(op.op_id)}">${safe(name)} · ${safe(action)}${op.undone ? ` · ${safe(t('Undone'))}` : ''}</li>`;
            }
        }
        return items ? `<ul aria-label="${safe(t('StoppedChanges'))}">${items}</ul>` : '';
    }

    /** @param {AgentCompletionCard} card @param {any} state */
    function html(card, state) {
        const ready = card.phase === 'ready';
        const partial = card.capped || card.foreign;
        const hasDetails = ready && (card.operations.length > 0 || partial);
        const expanded = card.expanded.has('card');
        const disabled = canWrite(state, card) ? '' : ' disabled';
        const result = ready ? hasDetails ? t(partial ? 'PartialCount' : 'Count', {count: card.operations.length}) : t('Empty')
            : card.phase === 'legacy' ? t(card.stopped ? 'StoppedUnknown' : 'Legacy') : card.phase === 'error' ? card.notice : t('Loading');
        const summary = card.stopped ? `${t('Stopped')} · ${result}` : result;
        const undoTurn = ready && !partial && card.operations.some(op => !op.undone)
            ? `<button type="button" data-completion-turn${disabled}>${safe(t('UndoTurn'))}</button>` : '';
        const disclosure = hasDetails ? `<button type="button" data-completion-disclosure aria-expanded="${expanded}">${safe(t(expanded ? 'Collapse' : 'Expand'))}</button>` : '';
        const refresh = card.turnId ? `<button type="button" data-completion-refresh title="${safe(t('Refresh'))}" aria-label="${safe(t('Refresh'))}"><svg class="ico" aria-hidden="true"><use href="#i-refresh-cw"/></svg></button>` : '';
        const status = card.notice && card.phase !== 'error' ? `<p role="status">${safe(card.notice)}</p>` : '';
        const conflicts = status && card.conflictDetails ? `<details data-completion-conflicts><summary>${safe(t('ConflictDetails'))}</summary><pre>${safe(card.conflictDetails)}</pre></details>` : '';
        return `<section class="agent-completion" data-agent-completion="${safe(card.turnId || '')}" aria-label="${safe(t(card.stopped ? 'StoppedChanges' : 'Label'))}">`
            + `<div class="agent-completion-row"><span class="agent-completion-summary" title="${safe(summary)}">${safe(summary)}</span>${undoTurn}${disclosure}${refresh}</div>`
            + (ready && card.stopped ? renderStoppedActions(card) : '') + (ready ? renderExports(card, state) : '')
            + (hasDetails ? `<div data-completion-body${expanded ? '' : ' hidden'}>${renderChanges(card, disabled)}</div>` : '') + status + conflicts + '</section>';
    }

    /** @param {HTMLElement} root @param {string} nodeId @param {any} state */
    function bind(root, nodeId, state) {
        if (revealTarget && !revealTarget.current()) revealTarget = null;
        root.querySelectorAll('[data-agent-completion]').forEach(section => {
            const card = state.messages.find((/** @type {any} */ message) => message.completion
                && (message.completion.turnId || '') === section.getAttribute('data-agent-completion'))?.completion;
            if (!card) return;
            for (const type of ['mousedown', 'pointerdown', 'dblclick']) section.addEventListener(type, event => event.stopPropagation());
            section.addEventListener('click', event => event.stopPropagation());
            const disclosure = section.querySelector('[data-completion-disclosure]');
            const details = /** @type {HTMLElement | null} */ (section.querySelector('[data-completion-body]'));
            disclosure?.addEventListener('click', () => {
                if (!details || state.composing) return;
                const expanded = !card.expanded.has('card');
                if (expanded) card.expanded.add('card'); else card.expanded.delete('card');
                // Expansion changes no timeline content and keeps focus on the same button.
                details.hidden = !expanded;
                disclosure.setAttribute('aria-expanded', String(expanded));
                disclosure.textContent = t(expanded ? 'Collapse' : 'Expand');
            });
            section.querySelectorAll('[data-completion-group]').forEach(detail => detail.addEventListener('toggle', () => {
                const name = detail.getAttribute('data-completion-group');
                if (/** @type {HTMLDetailsElement} */ (detail).open) card.expanded.add(name); else card.expanded.delete(name);
            }));
            section.querySelectorAll('[data-completion-undo], [data-completion-turn], [data-completion-refresh]').forEach(button => button.addEventListener('click', event => {
                event.stopPropagation();
                if (state.composing) return;
                if (button.hasAttribute('data-completion-refresh')) void load(nodeId, state, card);
                else void undo(nodeId, state, card, button.getAttribute('data-completion-undo'));
            }));
            if (card.phase === 'idle' || (card.phase === 'loading' && !loads.get(card)?.())) void load(nodeId, state, card);
            if (revealTarget?.nodeId === nodeId && card.turnId === revealTarget.turnId && !state.composing) {
                const target = Array.from(section.querySelectorAll('[data-completion-op]')).find(row => row.getAttribute('data-completion-op') === revealTarget?.opId);
                if (target) {
                    const body = root.querySelector('[data-agent-tui-body]');
                    if (body) deps.revealRow?.(state, /** @type {HTMLElement} */ (body), target);
                    revealTarget = null;
                }
            }
        });
        publishMarks();
    }

    /** @param {any} detail */
    function reveal(detail) {
        if (!detail || detail.project_id !== deps.getProjectId?.() || !identity(detail.op_id)) return;
        for (const [nodeId, state] of deps.getViews?.() || []) {
            if (state.projectId !== detail.project_id || state.viewHost !== state.activeHost || state.closing) continue;
            const card = state.messages.find((/** @type {any} */ message) => message.completion?.phase === 'ready'
                && message.completion.turnId === detail.turn_id && message.completion.operations.some((/** @type {AgentDiffOperation} */ op) => op.op_id === detail.op_id
                    && deltas(op).some(change => change.entity === 'node' && change.id === detail.node_id)))?.completion;
            if (!card) continue;
            const op = card.operations.find((/** @type {AgentDiffOperation} */ item) => item.op_id === detail.op_id);
            const context = capture(nodeId, state, card);
            if (!context.current()) return;
            card.expanded.add('card');
            for (const change of deltas(op)) card.expanded.add(category(change));
            revealTarget = {nodeId, opId: detail.op_id, turnId: card.turnId, current: context.current};
            deps.refreshView?.(nodeId);
            return;
        }
    }

    /** @param {Partial<AgentCompletionDependencies>} next */
    function configure(next) {
        deps = {...deps, ...next};
        if (!listening) {
            window.addEventListener('studio-canvas-agent-diff-reveal', event => reveal(/** @type {CustomEvent} */ (event).detail));
            listening = true;
        }
    }
    function invalidate() {
        if (revealTarget && !revealTarget.current()) revealTarget = null;
        publishMarks();
    }
    return {configure, complete, html, bind, load, undo, inlineDiff, deltas, aggregate, reveal,
        fingerprint: (/** @type {AgentCompletionCard} */ card) => [card.turnId, card.phase, card.operations, card.notice], invalidate};
})();
