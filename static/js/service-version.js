// @ts-check
(() => {
    const storageKey = 'firefly.backendRestartNotice.v1';
    const recoveryLimit = 60000;
    const workTypes = /** @type {const} */ (['generation', 'retrieval', 'agent', 'upload']);
    /** @typedef {{loaded: string, instance: string}} BackendIdentity */
    /** @typedef {Record<typeof workTypes[number], number>} WorkCounts */
    /** @typedef {{title: string, message: string, confirmText: string, cancelText: string, danger: boolean}} DialogOptions */
    /** @type {'stale' | 'legacy' | null} */
    let restart = null;
    /** @type {HTMLElement | null} */
    let notice = null;
    let checking = false;
    let available = false;
    let backendIdentity = {loaded: '', instance: ''};
    /** @type {BackendIdentity | null} */
    let backendAtOpen = null;
    let updated = false;
    let discovering = false;
    /** @type {boolean | null} */
    let restartSupported = null;
    let requestingRestart = false;
    /** @type {{baseline: BackendIdentity, deadline: number, timer: number, autoReload: boolean} | null} */
    let recovery = null;
    /** @type {'requestFailed' | 'timedOut' | null} */
    let restartFailure = null;
    /** @type {'unknown' | 'unreadable' | null} */
    let diagnostic = null;
    /** @type {number | null} */
    let failedSince = null;
    /** @type {number | undefined} */
    let retryTimer;
    let lastRendered = '';
    // The UI is Chinese-only (#365); entries avoids t()'s storage write when storage is denied.
    const page = /** @type {{StudioI18n: {entries: () => {zh: Record<string, string>}}, ffDialog?: {ask: (opts: DialogOptions) => Promise<boolean>}}} */ (/** @type {unknown} */ (window));
    const messages = page.StudioI18n.entries().zh;
    const tr = (/** @type {string} */ key) => messages[key];
    try {
        const saved = localStorage.getItem(storageKey);
        if (saved === 'stale' || saved === 'legacy') restart = saved;
    } catch (error) {
        // #348: storage denial must not hide an in-memory service warning.
        console.warn('[service-version] Cannot read saved notice', error);
    }

    function canRestart() {
        return restart && available && restartSupported && page.ffDialog && !restartFailure && !requestingRestart && !recovery;
    }

    function render() {
        const phase = recovery ? 'restarting' : requestingRestart ? 'checking' : restartFailure;
        const state = phase || restart || diagnostic || (updated ? 'updated' : null);
        const key = `${state}:${available}:${diagnostic}:${restartSupported}:${recovery?.autoReload}`;
        if (key === lastRendered) return;
        lastRendered = key;
        if (!state) {
            if (notice) notice.hidden = true;
            return;
        }
        if (!notice) {
            notice = document.createElement('section');
            notice.id = 'serviceVersionNotice';
            notice.className = 'service-version-notice';
            notice.setAttribute('role', 'alert');
            document.body.appendChild(notice);
        }
        const title = document.createElement('strong');
        title.textContent = tr(phase ? `serviceVersion.${phase}Title`
            : restart ? 'serviceVersion.restartTitle' : state === 'updated'
                ? 'serviceVersion.updatedTitle' : 'serviceVersion.unknownTitle');
        const message = document.createElement('span');
        message.textContent = tr(recovery?.autoReload === false ? 'serviceVersion.alreadyRestarting' : `serviceVersion.${state}`);
        if (restartFailure || (!phase && restart && !canRestart())) {
            message.textContent += ` ${tr('serviceVersion.manualRestart')}`;
        }
        if (!phase && restart && diagnostic) message.textContent += ` ${tr(`serviceVersion.${diagnostic}`)}`;
        // Only localized text is rendered; endpoint/error/storage content is never HTML.
        const actions = document.createElement('div');
        actions.className = 'service-version-actions';
        const busy = requestingRestart || Boolean(recovery);
        if (busy || canRestart()) {
            const button = document.createElement('button');
            button.type = 'button';
            button.className = 'service-version-restart';
            button.textContent = tr('serviceVersion.restartAction');
            button.disabled = busy;
            button.addEventListener('click', () => { void requestRestart(); });
            actions.appendChild(button);
        }
        if (available || busy) {
            const refresh = document.createElement('button');
            refresh.type = 'button';
            refresh.textContent = tr('serviceVersion.refresh');
            refresh.disabled = busy;
            refresh.addEventListener('click', () => {
                if (!refresh.disabled && available && !requestingRestart && !recovery) window.location.reload();
            });
            actions.appendChild(refresh);
        }
        notice.replaceChildren(title, message, actions);
        notice.hidden = false;
    }

    function readCounts(/** @type {unknown} */ value) {
        if (!value || typeof value !== 'object') throw new Error('restart_invalid_counts');
        const counts = /** @type {WorkCounts} */ (value);
        if (!workTypes.every(type => Number.isSafeInteger(counts[type]) && counts[type] >= 0)) {
            throw new Error('restart_invalid_counts');
        }
        return counts;
    }

    async function restartRequest(/** @type {boolean | undefined} */ confirmed = undefined,
        /** @type {string | undefined} */ discardToken = undefined) {
        const controller = new AbortController();
        const timeout = window.setTimeout(() => controller.abort(), 4000);
        try {
            const options = {cache: /** @type {const} */ ('no-store'), signal: controller.signal};
            const response = confirmed === undefined
                ? await fetch('/api/service/restart/preflight', options)
                : await fetch('/api/service/restart', {...options, method: 'POST',
                    headers: {'Content-Type': 'application/json'},
                    body: JSON.stringify({confirmed, discard_token: discardToken})});
            const {status} = response;
            const data = status === 200 || status === 202 || status === 409 ? await response.json() : null;
            return {status, data};
        } finally {
            clearTimeout(timeout);
        }
    }

    async function preflight() {
        const {status, data} = await restartRequest();
        if (status === 403 || status === 404 || status === 405) return null;
        if (status !== 200 || typeof data?.supported !== 'boolean') throw new Error('restart_preflight_failed');
        return data.supported ? readCounts(data.counts) : null;
    }

    async function discoverRestart() {
        if (!restart || !available || !page.ffDialog || restartSupported !== null || discovering || requestingRestart || recovery || restartFailure) return;
        discovering = true;
        const baseline = backendIdentity;
        try {
            const counts = await preflight();
            if (baseline === backendIdentity) restartSupported = counts !== null;
        } catch (error) {
            // #348: a background capability probe cannot authorize restart and can be retried on the next check.
            console.warn('[service-version] Restart capability unverified', error);
        } finally {
            discovering = false;
            if (baseline !== backendIdentity) void discoverRestart();
            render();
        }
    }

    function askToRestart(/** @type {WorkCounts} */ counts) {
        const summary = workTypes.map(type => tr(`serviceVersion.work.${type}`).replace('{count}', String(counts[type])));
        return page.ffDialog?.ask({title: tr('serviceVersion.confirmTitle'),
            message: [tr('serviceVersion.confirmIntro'), ...summary, '', tr('serviceVersion.confirmRecovery')].join('\n'),
            confirmText: tr('serviceVersion.restartAction'), cancelText: tr('common.cancel'), danger: true});
    }

    async function askToDiscard(/** @type {number} */ count, /** @type {() => boolean} */ sameService) {
        // #650 用户 2026-12-09 裁定：每次未保存项目挑战都须独立于工作中断提示，明确同意两次。
        const cancelText = tr('common.cancel');
        const proceed = await page.ffDialog?.ask({
            title: tr('serviceVersion.unsavedTitle'),
            message: tr('serviceVersion.unsavedWarning').replace('{count}', String(count)),
            confirmText: tr('serviceVersion.restartAnyway'), cancelText, danger: true
        });
        if (proceed !== true || !sameService()) return false;
        return (await page.ffDialog?.ask({
            title: tr('serviceVersion.discardTitle'), message: tr('serviceVersion.discardWarning'),
            confirmText: tr('serviceVersion.discardAndRestart'), cancelText, danger: true
        })) === true;
    }

    async function requestRestart() {
        if (!canRestart()) return;
        const baseline = backendIdentity;
        const sameService = () => available && restart !== null && baseline === backendIdentity;
        requestingRestart = true;
        render();
        try {
            const counts = await preflight();
            if (!sameService()) return;
            if (!counts) {
                restartSupported = false;
                return;
            }
            let confirmed = workTypes.some(type => counts[type] > 0);
            if (confirmed && !await askToRestart(counts)) return;
            if (!sameService()) return;
            let {status, data} = await restartRequest(confirmed);
            while (status === 409 && sameService()) {
                const detail = data?.detail;
                let discardToken;
                if (detail?.code === 'RESTART_CONFIRMATION_REQUIRED' && !confirmed) {
                    // Late work needs its own consent. Without a fresh discard challenge, retry the default save path.
                    if (!await askToRestart(readCounts(detail.counts))) return;
                    confirmed = true;
                } else if (detail?.code === 'UNSAVED_PROJECTS') {
                    const {count, discard_token: token} = detail;
                    if (!Number.isSafeInteger(count) || count <= 0 || typeof token !== 'string' || !token.trim()) {
                        throw new Error('restart_invalid_discard_challenge');
                    }
                    if (!await askToDiscard(count, sameService)) return;
                    discardToken = token;
                } else {
                    break;
                }
                if (!sameService()) return;
                ({status, data} = await restartRequest(confirmed, discardToken));
            }
            if (status === 409 && data?.detail?.code === 'RESTART_UNSUPPORTED') {
                if (baseline === backendIdentity) restartSupported = false;
            } else if (status === 202 && data?.accepted === true) {
                startRecovery(baseline, true);
            } else if (status === 409 && data?.detail?.code === 'RESTART_IN_PROGRESS') {
                startRecovery(baseline, false);
            } else {
                throw new Error('restart_request_failed');
            }
        } catch (error) {
            console.warn('[service-version] In-page restart not acknowledged', error);
            if (baseline === backendIdentity) restartFailure = 'requestFailed';
        } finally {
            requestingRestart = false;
            render();
            void discoverRestart();
        }
    }

    function expireRecovery() {
        if (!recovery) return;
        clearTimeout(recovery.timer);
        recovery = null;
        restartFailure = 'timedOut';
        render();
    }

    function startRecovery(/** @type {BackendIdentity} */ baseline, /** @type {boolean} */ autoReload) {
        // Reload consent belongs to the page that received 202, not competing requests or shared notices.
        const timer = window.setTimeout(expireRecovery, recoveryLimit);
        recovery = {baseline, deadline: performance.now() + recoveryLimit, timer, autoReload};
        void check();
    }

    function persist() {
        try {
            if (restart) localStorage.setItem(storageKey, restart);
            else localStorage.removeItem(storageKey);
        } catch (error) {
            // #348: retain the visible notice even without browser storage.
            console.warn('[service-version] Cannot persist service notice', error);
        }
    }

    function validId(/** @type {unknown} */ value) {
        return typeof value === 'string' && /^sha256:[0-9a-f]{64}$/.test(value);
    }

    function changedBackend(/** @type {BackendIdentity} */ previous, /** @type {BackendIdentity} */ next) {
        return previous.loaded !== next.loaded || Boolean(previous.instance && next.instance && previous.instance !== next.instance);
    }

    function setBackendIdentity(/** @type {BackendIdentity} */ next) {
        if (backendIdentity.loaded === next.loaded && backendIdentity.instance === next.instance) return;
        backendIdentity = next;
        restartSupported = null;
        restartFailure = null;
    }

    function failed(/** @type {'unknown' | 'unreadable'} */ kind) {
        available = false;
        const now = performance.now();
        failedSince ??= now;
        diagnostic = now - failedSince >= 10000 ? kind : null;
        render();
    }

    async function check() {
        if (checking) return;
        checking = true;
        clearTimeout(retryTimer);
        const wait = recovery;
        let reload = false;
        const controller = new AbortController();
        const timeout = setTimeout(() => controller.abort(), 4000);
        try {
            const response = await fetch('/api/app-info', {cache: 'no-store', signal: controller.signal});
            if (response.status === 404) {
                restart = 'legacy';
            } else {
                if (!response.ok) throw new Error('service_version_unavailable');
                const info = await response.json();
                if (!info || typeof info !== 'object' || Array.isArray(info)) throw new Error('service_version_invalid');
                if (!('backend' in info)) restart = 'legacy';
                else {
                    const backend = info.backend;
                    if (backend?.schema === 1 && validId(backend.loaded) && backend.source_status === 'unreadable'
                            && backend.source === null && backend.restart_required === null) {
                        failed('unreadable');
                        return;
                    }
                    if (!backend || backend.schema !== 1 || !validId(backend.loaded) || !validId(backend.source)
                            || typeof backend.restart_required !== 'boolean') throw new Error('service_version_invalid');
                    restart = backend.loaded !== backend.source || backend.restart_required ? 'stale' : null;
                    const instance = typeof backend.instance === 'string' && /^[0-9a-f]{32}$/.test(backend.instance)
                        ? backend.instance : '';
                    // Background timer throttling must not extend the automatic reload window.
                    if (recovery && performance.now() >= recovery.deadline) expireRecovery();
                    setBackendIdentity({loaded: backend.loaded, instance});
                    if (wait && wait === recovery && changedBackend(wait.baseline, backendIdentity)) {
                        clearTimeout(wait.timer);
                        recovery = null;
                        reload = wait.autoReload;
                        updated = true;
                    }
                }
            }
            if (restart === 'legacy') {
                setBackendIdentity({loaded: '', instance: ''});
            } else {
                backendAtOpen ??= backendIdentity;
                updated ||= changedBackend(backendAtOpen, backendIdentity);
                if (!backendAtOpen.instance && backendIdentity.instance) {
                    backendAtOpen = {...backendAtOpen, instance: backendIdentity.instance};
                }
            }
            available = true;
            failedSince = null;
            diagnostic = null;
            persist();
            render();
            void discoverRestart();
        } catch (error) {
            // #348: an unavailable check is not evidence of changed code; keep prior evidence.
            console.warn('[service-version] Backend version unverified', error);
            failed('unknown');
        } finally {
            clearTimeout(timeout);
            checking = false;
            if (recovery || !available) {
                // Only an app-info request started after acceptance can prove recovery.
                const delay = !recovery ? 3000 : wait === recovery ? 1000 : 0;
                retryTimer = window.setTimeout(() => { void check(); }, delay);
            }
        }
        // Native reload preserves the #546 beforeunload guard; if canceled, leave manual refresh available.
        if (reload) window.location.reload();
    }

    function start() {
        render();
        void check();
        window.addEventListener('focus', () => { void check(); });
        setInterval(() => { void check(); }, 30000);
    }
    if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', start, {once: true});
    else start();
})();
