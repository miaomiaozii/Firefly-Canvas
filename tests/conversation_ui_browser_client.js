(function(){
    'use strict';

    const projectId = new URLSearchParams(location.search).get('conversationProject');
    const reloadKey = `legacy-conversation-ui-${projectId}`;
    const restored = JSON.parse(sessionStorage.getItem(reloadKey) || 'null');
    sessionStorage.removeItem(reloadKey);
    const result = restored || {
        result_id:`legacy-ui-${Date.now().toString(36)}`, assertions:[], errors:[],
    };
    const composerSelector = '[data-conversation-input], [data-conversation-send], [data-conversation-retry], textarea, input, [contenteditable="true"]';
    let reloadRequested = false;
    const record = (name, pass, actual) => result.assertions.push({name, pass:Boolean(pass), actual});
    const card = id => document.querySelector(`.conversation-smart-node[data-id="${id}"] .conversation-node-card`);
    const completed = [
        ['ui-user', 'user', 'completed', '请查看直连图片。'],
        ['ui-assistant', 'assistant', 'completed', '已看到你直连的参考图片。'],
    ];
    const failed = [['ui-failed', 'user', 'failed', '这条历史消息没有得到回复。']];
    const matches = (left, right) => JSON.stringify(left) === JSON.stringify(right);
    const messageRows = element => [...element.querySelectorAll('.conversation-node-message')].map(item => [
        item.dataset.messageId, item.dataset.role, item.dataset.status, item.querySelector('.conversation-node-message-text')?.textContent,
    ]);

    async function waitFor(predicate, timeout=15000){
        const deadline = performance.now() + timeout;
        while(performance.now() < deadline){
            if(predicate()) return true;
            await new Promise(resolve => setTimeout(resolve, 60));
        }
        return false;
    }
    async function post(payload){
        await fetch('/__conversation_browser_results', {
            method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify(payload),
        });
    }
    function checkCards(phase){
        const main = card('conv-main');
        const failure = card('conv-failed');
        const empty = card('conv-empty');
        record(`${phase}: the three preseeded cards are present`, main && failure && empty
            && document.querySelectorAll('.conversation-smart-node').length === 3);
        if(!main || !failure || !empty) return;
        const emptyHint = empty.querySelector('.conversation-node-empty');
        record(`${phase}: empty old history has a visible empty state`, !emptyHint?.closest('[hidden]')
            && Boolean(emptyHint?.textContent.trim()) && messageRows(empty).length === 0, emptyHint?.textContent);
        const chips = [...main.querySelectorAll('.conversation-node-reference')].map(chip => [chip.dataset.referenceKind, chip.title]);
        record(`${phase}: the image chip is shown only on its directly connected card`, matches(chips, [['image', 'reference.png']])
            && !failure.querySelector('.conversation-node-reference') && !empty.querySelector('.conversation-node-reference'), chips);
        const rendered = messageRows(main);
        record(`${phase}: completed history shows both roles and the original reply`, matches(rendered, completed), rendered);
        const failedRows = messageRows(failure);
        const status = failure.querySelector('.conversation-node-message-status[data-status="failed"][role="status"]');
        record(`${phase}: a failed turn is visible as history with a status label`, matches(failedRows, failed)
            && Boolean(status?.textContent.trim()), {rows:failedRows, label:status?.textContent});
        const controls = [main, failure, empty].flatMap(node => [...node.querySelectorAll(composerSelector)]);
        record(`${phase}: completed, failed and empty cards have no composer, send or retry controls`, controls.length === 0,
            controls.map(control => control.outerHTML));
    }
    async function checkStoredCards(phase){
        const response = await fetch(`/api/project-library/${encodeURIComponent(projectId)}`);
        const nodes = response.ok ? (await response.json()).canvas?.nodes : [];
        for(const [id, expected] of [['conv-main', completed], ['conv-failed', failed], ['conv-empty', []]]){
            const node = nodes?.find(item => item.id === id);
            const rows = node?.messages?.map(message => [message.id, message.role, message.status, message.text]);
            record(`${phase}: project API retains ${id} history`, response.ok && node?.type === 'smart-conversation'
                && matches(rows, expected), {status:response.status, rows});
        }
    }
    window.addEventListener('error', event => {
        if(event.error?.message) result.errors.push(event.error.message);
    });
    window.addEventListener('unhandledrejection', event => result.errors.push(String(event.reason?.message || event.reason)));

    async function run(){
        await post({kind:'client-loaded', viewport:{width:innerWidth, height:innerHeight}});
        const phase = restored ? 'after reload' : 'initial open';
        const loaded = await waitFor(() => document.querySelector('#smartTitle')?.textContent.includes('Conversation UI Suite')
            && card('conv-main') && card('conv-failed') && card('conv-empty'));
        record(`${phase}: real project canvas loaded`, loaded, document.querySelector('#smartTitle')?.textContent);
        if(!loaded) return;
        checkCards(phase);
        if(!restored){
            const save = document.querySelector('#smartSaveButton');
            save?.click();
            const saved = save && await waitFor(() => document.querySelector('#projectSaveState')?.dataset.state === 'saved');
            record('explicit project save settles with legacy history', saved, document.querySelector('#projectSaveState')?.dataset.state);
        }
        await checkStoredCards(phase);
        if(!restored){
            sessionStorage.setItem(reloadKey, JSON.stringify(result));
            location.reload();
            reloadRequested = true;
        }
    }
    run().catch(error => result.errors.push(error.stack || String(error))).finally(async () => {
        if(reloadRequested) return;
        result.pass = !result.errors.length && result.assertions.length > 0 && result.assertions.every(assertion => assertion.pass);
        await post({...result, kind:'final'});
    });
})();
