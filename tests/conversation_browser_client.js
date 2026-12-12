(function(){
    'use strict';

    const query = new URLSearchParams(location.search);
    const expected = {
        projectId: query.get('conversationProject') || '',
        selectedText: query.get('selectedText') || ''
    };
    const projectUrl = `/api/project-library/${encodeURIComponent(expected.projectId)}`;
    const reloadKey = 'issue13-conversation-browser-reload-v1';
    let reloadState = null;
    let reloadRequested = false;
    try {
        reloadState = JSON.parse(sessionStorage.getItem(reloadKey) || 'null');
        if(reloadState) sessionStorage.removeItem(reloadKey);
    } catch(error) {
        reloadState = null;
    }
    const assistantText = `参考素材已收到；${expected.selectedText}。<b data-legacy-witness>原文</b>`;
    const media = [
        ['image', 'reference.png', 'image/png', [137, 80, 78, 71]],
        ['video', 'reference.webm', 'video/webm', [26, 69, 223, 163]],
        ['audio', 'reference.wav', 'audio/wav', [87, 65, 86, 69], 8],
    ];
    const legacyCreateSelector = '[data-create-type="conversation"], [data-create-type="smart-conversation"]';
    const composerSelector = '[data-conversation-input], [data-conversation-send], [data-conversation-retry], textarea, input, [contenteditable="true"]';
    const resultId = `issue13-${Date.now().toString(36)}-${Math.random().toString(36).slice(2)}`;
    const result = {
        kind: 'final',
        result_id: resultId,
        clientScriptLoaded: false,
        viewport: {width: innerWidth, height: innerHeight},
        assertions: Array.isArray(reloadState?.assertions) ? reloadState.assertions : [],
        errors: Array.isArray(reloadState?.errors) ? reloadState.errors : [],
        pass: false
    };
    let resultPosted = false;
    const sleep = ms => new Promise(resolve => setTimeout(resolve, ms));
    const assertion = (name, pass, actual) => result.assertions.push({name, pass:Boolean(pass), actual});
    async function waitFor(predicate, timeout=12000){
        const deadline = performance.now() + timeout;
        while(performance.now() < deadline){
            try {
                if(predicate()) return true;
            } catch(_) {}
            await sleep(40);
        }
        return false;
    }
    async function postClientLoaded(){
        await fetch('/__conversation_browser_results', {
            method:'POST',
            headers:{'Content-Type':'application/json'},
            body:JSON.stringify({kind:'client-loaded', viewport:result.viewport})
        }).catch(error => result.errors.push(`client loaded upload: ${error.message}`));
    }
    async function postResult(){
        if(resultPosted) return;
        resultPosted = true;
        result.pass = result.errors.length === 0 && result.assertions.every(item => item.pass);
        await fetch('/__conversation_browser_results', {
            method:'POST',
            headers:{'Content-Type':'application/json'},
            body:JSON.stringify(result)
        }).catch(error => result.errors.push(`result upload: ${error.message}`));
    }
    async function waitForSavedCanvasNode(nodeId, timeout=5000, predicate=null){
        const deadline = performance.now() + timeout;
        while(performance.now() < deadline){
            try {
                const response = await fetch(projectUrl);
                if(response.ok){
                    const data = await response.json();
                    const node = (data.canvas?.nodes || []).find(item => item.id === nodeId);
                    if(node && (!predicate || predicate(node))) return {data, node};
                }
            } catch(_) {}
            await sleep(80);
        }
        return {data:null, node:null};
    }
    async function waitForDiskRevision(revision){
        if(!Number.isInteger(revision)) return null;
        const deadline = performance.now() + 1500;
        while(performance.now() < deadline){
            try {
                const response = await fetch(`${projectUrl}/save-status`, {cache:'no-store'});
                if(response.ok){
                    const {saved_revision} = await response.json();
                    if(saved_revision >= revision) return saved_revision;
                }
            } catch(_) {}
            await sleep(80);
        }
        return null;
    }
    function persistentPromptTextarea(){
        return document.querySelector('.prompt-smart-node[data-id="prompt-existing"] textarea.prompt-node-text');
    }
    async function editPersistentPromptAfterAuthorityRefresh(){
        const original = persistentPromptTextarea();
        if(!original) throw new Error('seeded prompt textarea is missing');
        const [start, end, direction] = [2, 5, 'backward'];
        original.focus();
        original.setSelectionRange(start, end, direction);
        const before = original.value;
        const refreshed = await window.waitForCanvasRefresh(expected.projectId);
        const replacement = persistentPromptTextarea();
        const detached = !original.isConnected;
        assertion('authoritative canvas GET replaces the persistent prompt textarea without changing its value',
            refreshed === true && detached && replacement?.isConnected && replacement.value === before,
            {refreshed, detached, value:replacement?.value});
        const focused = document.activeElement === replacement;
        const range = [replacement?.selectionStart, replacement?.selectionEnd, replacement?.selectionDirection];
        assertion('replacement textarea retains focus and the exact backward selection',
            focused && range[0] === start && range[1] === end && range[2] === direction, {focused, range});

        // Native editing must target the restored focus; neither refocusing nor dispatching input can prove that.
        let trusted = false;
        replacement?.addEventListener('input', event => { trusted = event.isTrusted; }, {once:true});
        const insert = '·QA·';
        const edited = before.slice(0, start) + insert + before.slice(end);
        const inserted = document.execCommand('insertText', false, insert);
        assertion('native input replaces the retained textarea selection without refocusing',
            inserted && trusted && replacement?.value === edited, {inserted, trusted, value:replacement?.value});
        return edited;
    }
    function nextFrame(){
        return new Promise(resolve => requestAnimationFrame(() => resolve()));
    }
    function setPromptFragmentSelection(element){
        const textNode = element.firstChild;
        const offset = textNode?.textContent.indexOf(expected.selectedText) ?? -1;
        if(textNode?.nodeType !== Node.TEXT_NODE || !expected.selectedText || offset < 0){
            throw new Error('seeded prompt fragment is missing from the message text');
        }
        const selection = window.getSelection();
        const range = document.createRange();
        range.setStart(textNode, offset);
        range.setEnd(textNode, offset + expected.selectedText.length);
        selection.removeAllRanges();
        selection.addRange(range);
    }
    async function selectPromptFragment(element){
        setPromptFragmentSelection(element);
        await nextFrame();
        return window.getSelection().toString();
    }
    function readMessageSelection(message){
        const selection = window.getSelection();
        return {
            text:selection?.toString(),
            inMessage:Boolean(message?.isConnected && selection?.rangeCount === 1 && !selection.isCollapsed
                && message.contains(selection.anchorNode) && message.contains(selection.focusNode))
        };
    }
    function visibleMessages(conversation){
        return [...conversation.querySelectorAll('.conversation-node-message')].map(message => [
            message.dataset.messageId, message.dataset.role, message.dataset.status,
            message.querySelector('.conversation-node-message-text')?.textContent,
        ]);
    }
    function assertReadOnlyHistory(conversation, phase){
        const messages = visibleMessages(conversation);
        const seeded = [
            ['message-user-1', 'user', 'completed', '请先分析这组三个参考素材。'],
            ['message-assistant-1', 'assistant', 'completed', assistantText],
        ];
        assertion(`${phase}: both saved turns are visible with correct roles/status and escaped text`,
            JSON.stringify(messages) === JSON.stringify(seeded) && !conversation.querySelector('[data-legacy-witness]'), messages);
        const controls = [...conversation.querySelectorAll(composerSelector)].map(element => element.outerHTML);
        assertion(`${phase}: legacy card has no composer, send or retry affordance`, controls.length === 0, controls);
        const chips = [...conversation.querySelectorAll('.conversation-node-reference')].map(chip => [chip.dataset.referenceKind, chip.title]);
        assertion(`${phase}: card has exactly the direct image, video and audio references`,
            JSON.stringify(chips.sort()) === JSON.stringify(media.map(([kind, name]) => [kind, name]).sort()), chips);
    }
    async function assertDirectMedia(canvas){
        const root = `/api/project-library/${encodeURIComponent(expected.projectId)}/media`;
        for(const [kind, name, mime, signature, offset=0] of media){
            const asset = canvas.nodes?.find(node => node.id === `reference-${kind}`)?.images?.[0];
            if(!asset?.asset_id){
                assertion(`direct ${kind} resolves to project media`, false, asset);
                continue;
            }
            const response = await fetch(`${root}/${encodeURIComponent(asset.asset_id)}`);
            const contentType = response.headers.get('content-type');
            const bytes = new Uint8Array(await response.arrayBuffer());
            assertion(`direct ${kind} resolves to project media`, response.ok && asset.name === name
                && contentType?.split(';')[0] === mime && signature.every((byte, index) => bytes[offset + index] === byte),
                {status:response.status, assetId:asset.asset_id, contentType, size:bytes.length});
        }
    }
    async function assertDockOpens(conversation){
        const actions = [];
        function witness(event){
            const port = event.ports[0];
            if(event.source !== window || event.origin !== location.origin
                || event.data?.channel !== 'firefly.chat-dock.lifecycle.v1' || !port) return;
            const action = event.data.action;
            actions.push(action);
            if(action === 'hello') port.postMessage({ok:true, supported:true, version:'legacy-browser-witness'});
            else port.postMessage({ok:action === 'open-direct'});
            port.close();
        }
        const dock = conversation.querySelector('[data-conversation-dock]');
        const before = visibleMessages(conversation);
        // Reply only to the real lifecycle channel; never load an extension or a provider.
        window.addEventListener('message', witness);
        try {
            dock?.click();
            const opened = await waitFor(() => actions.includes('open-direct'), 6000);
            assertion('legacy card activates Dock through the real lifecycle bridge', opened && actions.join(',') === 'hello,open-direct', actions);
            await nextFrame();
            assertion('Dock activation does not open install help or change history', !document.querySelector('#smartChatDockHelp')?.open
                && JSON.stringify(visibleMessages(document.querySelector('.conversation-smart-node'))) === JSON.stringify(before), actions);
        } finally {
            window.removeEventListener('message', witness);
        }
    }
    function extractionMenu(){
        return document.querySelector('[data-extract-prompt-selection]');
    }
    async function openExtractionMenu(sourceMessage){
        await nextFrame();
        const point = sourceMessage.getBoundingClientRect();
        const eventInit = {
            bubbles:true,
            cancelable:true,
            button:2,
            buttons:2,
            clientX:point.left + 20,
            clientY:point.top + 20,
            pointerType:'mouse'
        };
        if(typeof PointerEvent === 'function'){
            sourceMessage.dispatchEvent(new PointerEvent('pointerdown', eventInit));
            sourceMessage.dispatchEvent(new PointerEvent('pointerup', {...eventInit, buttons:0}));
        }
        sourceMessage.dispatchEvent(new MouseEvent('mousedown', eventInit));
        sourceMessage.dispatchEvent(new MouseEvent('mouseup', {...eventInit, buttons:0}));
        sourceMessage.dispatchEvent(new MouseEvent('contextmenu', {
            ...eventInit,
            clientX:point.left + 20,
            clientY:point.top + 20,
            buttons:0
        }));
        return waitFor(() => extractionMenu()?.classList.contains('open') && extractionMenu()?.querySelector('[data-extract-prompt-action]') === document.activeElement, 1500);
    }
    async function runInitial(){
        const loaded = await waitFor(() => document.querySelector('#smartTitle')?.textContent.includes('Issue 13 对话画布'), 15000);
        assertion('real product page loaded the temporary project canvas', loaded, document.querySelector('#smartTitle')?.textContent || '');
        const conversation = document.querySelector('.conversation-smart-node');
        const legacyCount = document.querySelectorAll('.conversation-smart-node').length;
        assertion('canvas renders exactly the seeded independent conversation node', conversation?.dataset.id === 'conversation-1' && legacyCount === 1, legacyCount);
        if(!conversation) return;
        assertReadOnlyHistory(conversation, 'initial open');
        const createTypes = [...document.querySelectorAll('#createMenu [data-create-type]')].map(item => item.dataset.createType);
        assertion('creation menu still offers prompt and Dock but cannot create the retired node',
            createTypes.includes('prompt') && createTypes.includes('chat-dock') && !document.querySelector(legacyCreateSelector), createTypes);
        const promptCountBeforeExtraction = document.querySelectorAll('.prompt-smart-node').length;
        assertion('opening legacy history does not automatically copy it to a prompt', promptCountBeforeExtraction === 1, promptCountBeforeExtraction);
        await assertDockOpens(conversation);

        // A late receipt canvas must not overwrite history, even with new admission retired.
        const currentResponse = await fetch(`/api/project-library/${encodeURIComponent(expected.projectId)}`);
        const currentData = currentResponse.ok ? await currentResponse.json() : {};
        const currentCanvas = currentData.canvas || {};
        const staleCanvas = structuredClone(currentCanvas);
        staleCanvas.revision = Number(currentCanvas.revision) - 1;
        const staleNode = staleCanvas.nodes?.find(item => item.id === 'conversation-1');
        const omitted = staleNode?.messages?.pop();
        const beforeStale = visibleMessages(document.querySelector('.conversation-smart-node'));
        const staleApplied = window.__issue13ApplyConversationCanvasResponse?.(staleCanvas);
        await nextFrame();
        const afterStale = visibleMessages(document.querySelector('.conversation-smart-node'));
        assertion('older HTTP canvas response is rejected without losing newer conversation turns', currentResponse.ok
            && staleCanvas.revision >= 0 && omitted?.id === 'message-assistant-1' && staleApplied === false
            && beforeStale.length === 2 && JSON.stringify(beforeStale) === JSON.stringify(afterStale), {
            staleApplied, omitted:omitted?.id, before:beforeStale, after:afterStale,
            currentRevision:currentCanvas.revision, staleRevision:staleCanvas.revision,
        });
        await assertDirectMedia(currentCanvas);

        await waitFor(() => document.querySelector('#projectSaveState')?.dataset.state === 'saved', 5000);
        const sourceMessageElement = () => document.querySelector('.conversation-smart-node[data-id="conversation-1"] .conversation-node-message-text[data-message-id="message-assistant-1"]');
        let sourceMessage = sourceMessageElement();
        assertion('assistant message exposes a selectable source message', Boolean(sourceMessage), document.querySelectorAll('.conversation-node-message-text').length);
        if(!sourceMessage) return;
        assertion('message uses context-menu semantics rather than a false button role', sourceMessage.getAttribute('role') !== 'button' && sourceMessage.getAttribute('aria-haspopup') === 'menu', {role:sourceMessage.getAttribute('role'), haspopup:sourceMessage.getAttribute('aria-haspopup')});
        window.getSelection()?.removeAllRanges();
        sourceMessage.click();
        sourceMessage = sourceMessageElement();
        sourceMessage.focus();
        sourceMessage.dispatchEvent(new KeyboardEvent('keydown', {key:'Enter', bubbles:true, cancelable:true}));
        sourceMessage.dispatchEvent(new KeyboardEvent('keydown', {key:'F10', shiftKey:true, bubbles:true, cancelable:true}));
        await sleep(120);
        assertion('Shift+F10 without a selection does not open extraction', !extractionMenu()?.classList.contains('open'), extractionMenu()?.className || 'closed');
        await openExtractionMenu(sourceMessage);
        await sleep(120);
        assertion('right click without a selection does not open extraction', !extractionMenu()?.classList.contains('open'), extractionMenu()?.className || 'closed');
        assertion('no-selection activation never creates a prompt', document.querySelectorAll('.prompt-smart-node').length === promptCountBeforeExtraction, document.querySelectorAll('.prompt-smart-node').length);
        // Earlier saves may replace the card; start a fresh gesture on the live message.
        sourceMessage = sourceMessageElement();
        sourceMessage.focus();
        setPromptFragmentSelection(sourceMessage);
        const beforeSelection = readMessageSelection(sourceMessage);
        const beforeFocus = document.activeElement === sourceMessage;
        const beforeRefresh = visibleMessages(sourceMessage.closest('.conversation-smart-node'));
        assertion('authority refresh starts with the assistant message focused and the exact fragment selected',
            beforeFocus && beforeSelection.inMessage && beforeSelection.text === expected.selectedText,
            {focused:beforeFocus, ...beforeSelection});

        // Own the real GET/merge between selection and keydown instead of racing a scheduled post-ACK read.
        const refreshed = await window.waitForCanvasRefresh(expected.projectId);
        const refreshedMessage = sourceMessageElement();
        const afterRefresh = refreshedMessage ? visibleMessages(refreshedMessage.closest('.conversation-smart-node')) : null;
        assertion('owned authoritative canvas GET merges with unchanged conversation history',
            refreshed === true && JSON.stringify(afterRefresh) === JSON.stringify(beforeRefresh), {refreshed, afterRefresh});
        const keyboardTarget = document.activeElement;
        assertion('authoritative merge retains focus on the same conversation and assistant message',
            Boolean(refreshedMessage?.isConnected && keyboardTarget === refreshedMessage), {
                nodeId:keyboardTarget?.closest('.conversation-smart-node')?.dataset.id,
                messageId:keyboardTarget?.dataset.messageId, tag:keyboardTarget?.tagName,
            });
        const afterSelection = readMessageSelection(refreshedMessage);
        assertion('authoritative merge retains the exact live selection inside the assistant message',
            afterSelection.inMessage && afterSelection.text === expected.selectedText, afterSelection);
        keyboardTarget.dispatchEvent(new KeyboardEvent('keydown', {key:'F10', shiftKey:true, bubbles:true, cancelable:true}));
        const keyboardAction = () => extractionMenu()?.querySelector('[data-extract-prompt-action]');
        const keyboardMenuOpen = await waitFor(() => extractionMenu()?.classList.contains('open') && keyboardAction() === document.activeElement, 1500);
        assertion('Shift+F10 opens prompt extraction without a pointer', keyboardMenuOpen, extractionMenu()?.className || 'closed');
        keyboardAction()?.dispatchEvent(new KeyboardEvent('keydown', {key:'Escape', bubbles:true, cancelable:true}));
        assertion('Escape closes the keyboard-opened extraction menu', keyboardMenuOpen && !extractionMenu()?.classList.contains('open'), extractionMenu()?.className || 'closed');
        sourceMessage = sourceMessageElement();
        const selected = await selectPromptFragment(sourceMessage);
        const menuOpen = await openExtractionMenu(sourceMessage);
        const menu = extractionMenu();
        const menuItem = menu?.querySelector('[data-extract-prompt-action]');
        assertion('selected conversation text opens the explicit prompt extraction menu', menuOpen, menu?.className || 'closed');
        assertion('extraction menu exposes the correct keyboard menu semantics', menu?.getAttribute('role') === 'menu' && menuItem?.getAttribute('role') === 'menuitem' && menuItem?.tabIndex === 0, {role:menu?.getAttribute('role'), itemRole:menuItem?.getAttribute('role'), tabIndex:menuItem?.tabIndex});
        assertion('extraction menu moves focus to its keyboard action', document.activeElement === menuItem, document.activeElement?.outerHTML || '');

        menuItem?.dispatchEvent(new KeyboardEvent('keydown', {key:'Escape', bubbles:true, cancelable:true}));
        assertion('Escape closes the pointer-opened extraction menu', !extractionMenu()?.classList.contains('open'), extractionMenu()?.className || 'closed');
        sourceMessage = sourceMessageElement();
        await selectPromptFragment(sourceMessage);
        const reopenedForOutsideClick = await openExtractionMenu(sourceMessage);
        document.body.dispatchEvent(new MouseEvent('click', {bubbles:true, cancelable:true}));
        assertion('outside click closes the extraction menu', reopenedForOutsideClick && !(await waitFor(() => extractionMenu()?.classList.contains('open'), 800)), extractionMenu()?.className || 'closed');

        sourceMessage = sourceMessageElement();
        await selectPromptFragment(sourceMessage);
        await openExtractionMenu(sourceMessage);
        extractionMenu()?.querySelector('[data-extract-prompt-action]')?.dispatchEvent(new KeyboardEvent('keydown', {key:'Enter', bubbles:true, cancelable:true}));
        const extracted = await waitFor(() => document.querySelectorAll('.prompt-smart-node').length === promptCountBeforeExtraction + 1, 2500);
        assertion('keyboard extraction creates one new prompt node', extracted, document.querySelectorAll('.prompt-smart-node').length);
        if(!extracted) return;
        const promptNodes = [...document.querySelectorAll('.prompt-smart-node')];
        const extractedNode = promptNodes.find(node => node.dataset.id !== 'prompt-existing');
        const promptText = extractedNode.querySelector('.prompt-node-text')?.value || '';
        assertion('new prompt contains only the selected text', promptText === selected && promptText === expected.selectedText, {selected, expected:expected.selectedText, actual:promptText});
        assertion('new prompt preserves source node and message identifiers', extractedNode.dataset.sourceNodeId === 'conversation-1' && extractedNode.dataset.sourceMessageId === 'message-assistant-1', {node:extractedNode.dataset.sourceNodeId, message:extractedNode.dataset.sourceMessageId});
        const savedResult = await waitForSavedCanvasNode(extractedNode.dataset.id);
        const saved = savedResult.data || {};
        const savedNode = savedResult.node;
        const touchedEdges = (saved.canvas?.connections || []).filter(edge => edge.from === savedNode?.id || edge.to === savedNode?.id);
        assertion('extracted prompt has no automatic graph connection', touchedEdges.length === 0, touchedEdges);
        assertion('extracted prompt persists without chat messages', Boolean(savedNode) && !Object.prototype.hasOwnProperty.call(savedNode, 'messages'), savedNode || null);
        assertion('saved prompt preserves source identifiers', Boolean(savedNode) && savedNode.source_node_id === 'conversation-1' && savedNode.source_message_id === 'message-assistant-1', savedNode || null);
        assertion('extracted prompt does not include the rest of either turn', !promptText.includes('请先分析') && !promptText.includes('参考素材已收到') && !promptText.includes('原文'), promptText);
        assertion('selection was read from the rendered message rather than a global session list', selected === expected.selectedText && !document.querySelector('.conversation-global-list'), {selected, globalList:Boolean(document.querySelector('.conversation-global-list'))});

        // Reuse the collapse autosave window so the native edit needs no separate save cycle.
        const editedPromptText = await editPersistentPromptAfterAuthorityRefresh();
        const collapseButton = document.querySelector('.conversation-smart-node [data-conversation-collapse]');
        assertion('conversation exposes an accessible independent collapse button', Boolean(collapseButton) && collapseButton.getAttribute('aria-expanded') === 'true', collapseButton?.outerHTML || '');
        collapseButton?.click();
        const collapsed = await waitFor(() => document.querySelector('.conversation-smart-node [data-conversation-panel]')?.hidden === true, 1500);
        const collapsedButton = document.querySelector('.conversation-smart-node [data-conversation-collapse]');
        assertion('conversation collapses accumulated messages independently', collapsed && collapsedButton?.getAttribute('aria-expanded') === 'false', {collapsed, expanded:collapsedButton?.getAttribute('aria-expanded')});
        const savedConversation = await waitForSavedCanvasNode('conversation-1', 5000, node => node.conversation_collapsed === true);
        assertion('conversation collapsed state persists in canvas', savedConversation.node?.conversation_collapsed === true, savedConversation.node || null);
        assertion('conversation transient sending guard is not persisted', !Object.prototype.hasOwnProperty.call(savedConversation.node || {}, 'conversationSending'), savedConversation.node || null);
        const savedCanvas = savedConversation.data?.canvas;
        const savedPromptText = savedCanvas?.nodes.find(node => node.id === 'prompt-existing')?.text;
        const diskRevision = await waitForDiskRevision(savedCanvas?.revision);
        assertion('native textarea edit persists in a disk-confirmed canvas revision',
            savedPromptText === editedPromptText && diskRevision !== null,
            {text:savedPromptText, revision:savedCanvas?.revision, diskRevision});

        try {
            sessionStorage.setItem(reloadKey, JSON.stringify({
                phase:'after-reload',
                assertions:result.assertions,
                errors:result.errors,
                promptId:extractedNode.dataset.id,
                editedPromptText
            }));
            reloadRequested = true;
            location.reload();
        } catch(error) {
            result.errors.push(`reload setup: ${error.message}`);
        }
    }
    async function runAfterReload(){
        const loaded = await waitFor(() => document.querySelector('#smartTitle')?.textContent.includes('Issue 13 对话画布'), 15000);
        assertion('reopened project retains its product title after reload', loaded, document.querySelector('#smartTitle')?.textContent || '');
        const reopenedPromptText = persistentPromptTextarea()?.value;
        assertion('reopened persistent textarea contains the native edit',
            reopenedPromptText !== undefined && reopenedPromptText === reloadState?.editedPromptText, reopenedPromptText);
        const conversation = document.querySelector('.conversation-smart-node');
        assertion('reopened DOM contains the same independent conversation node', conversation?.dataset.id === 'conversation-1', conversation?.dataset.id);
        const reopenedCollapse = conversation?.querySelector('[data-conversation-collapse]');
        const reopenedPanel = conversation?.querySelector('[data-conversation-panel]');
        assertion('reopened conversation restores collapsed state and accessible semantics', reopenedPanel?.hidden === true && reopenedCollapse?.getAttribute('aria-expanded') === 'false', {hidden:reopenedPanel?.hidden, expanded:reopenedCollapse?.getAttribute('aria-expanded')});
        reopenedCollapse?.click();
        const expandedAfterReload = await waitFor(() => document.querySelector('.conversation-smart-node [data-conversation-panel]')?.hidden === false, 1500);
        assertion('collapsed conversation can be expanded after reload', expandedAfterReload && document.querySelector('.conversation-smart-node [data-conversation-collapse]')?.getAttribute('aria-expanded') === 'true', expandedAfterReload);
        if(conversation) assertReadOnlyHistory(document.querySelector('.conversation-smart-node'), 'after reload and expansion');
        const expandedSave = await waitForSavedCanvasNode('conversation-1', 5000, node => node.conversation_collapsed !== true);
        assertion('reopened conversation expansion persists', Boolean(expandedSave.node), expandedSave.node?.conversation_collapsed);
        const prompt = [...document.querySelectorAll('.prompt-smart-node')].find(node => node.dataset.id === reloadState?.promptId);
        assertion('reopened DOM restores the extracted prompt node', Boolean(prompt), document.querySelectorAll('.prompt-smart-node').length);
        if(prompt){
            const text = prompt.querySelector('.prompt-node-text')?.value || '';
            assertion('reopened prompt retains only the selected source text', text === expected.selectedText, text);
            assertion('reopened prompt retains source node and message identifiers', prompt.dataset.sourceNodeId === 'conversation-1' && prompt.dataset.sourceMessageId === 'message-assistant-1', {node:prompt.dataset.sourceNodeId, message:prompt.dataset.sourceMessageId});
        }
        const reopenedCanvas = await waitForSavedCanvasNode(reloadState?.promptId || '');
        const saved = reopenedCanvas.data || {};
        const savedNode = reopenedCanvas.node;
        const touchedEdges = (saved.canvas?.connections || []).filter(edge => edge.from === savedNode?.id || edge.to === savedNode?.id);
        assertion('reopened saved prompt still has no graph connection', Boolean(savedNode) && touchedEdges.length === 0, touchedEdges);
        assertion('reopened saved prompt still has no chat history field', Boolean(savedNode) && !Object.prototype.hasOwnProperty.call(savedNode, 'messages'), savedNode || null);
        assertion('reopened saved prompt retains the exact snippet and provenance', savedNode?.text === expected.selectedText
            && savedNode.source_node_id === 'conversation-1' && savedNode.source_message_id === 'message-assistant-1', savedNode || null);
        assertion('reopened project has no global conversation list', !document.querySelector('.conversation-global-list'), Boolean(document.querySelector('.conversation-global-list')));
    }
    window.addEventListener('error', event => {
        if(event?.error?.message) result.errors.push(event.error.message);
    });
    window.addEventListener('unhandledrejection', event => result.errors.push(String(event.reason?.message || event.reason || 'unhandled rejection')));
    async function run(){
        result.clientScriptLoaded = true;
        await postClientLoaded();
        if(reloadState?.phase === 'after-reload') await runAfterReload();
        else await runInitial();
    }
    run().catch(error => result.errors.push(error?.stack || String(error))).finally(() => {
        if(!reloadRequested) postResult();
    });
})();
