'use strict';

importScripts('protocol.js', 'framing.js', 'settings-hello.js', 'dock-direct.js', 'dock-capture-router.js');

(() => {
  const P = FireflyChatProtocol;
  const F = FireflyChatFraming;
  const dock = FireflyDockCaptureRouter;
  const hello = FireflyChatDockSettingsHello;
  const direct = FireflyChatDockDirect;
  const detectorId = 'firefly-chat-dock-settings';
  // Serialize settings writes with grant-revocation reconciliation.
  let settings = Promise.resolve();
  function updateSettings(work) {
    const job = settings.then(work);
    settings = job.catch(() => {});
    return job;
  }

  async function storedOrigin() { return P.originSetting(await chrome.storage.local.get(P.ORIGIN_KEY)); }

  function permitted(origin) {
    return chrome.permissions.contains({origins: [P.canvasPatterns(origin).permission]});
  }

  async function syncRelay(origin) {
    const [relay] = await chrome.scripting.getRegisteredContentScripts({ids: [P.RELAY_ID]});
    const match = origin === P.DEFAULT_ORIGIN ? null : P.canvasPatterns(origin).match;
    if (relay?.allFrames === true && match && relay.matches.length === 1 && relay.matches[0] === match) return;
    if (relay) await chrome.scripting.unregisterContentScripts({ids: [P.RELAY_ID]});
    if (match) {
      await chrome.scripting.registerContentScripts([{
        id: P.RELAY_ID, matches: [match], js: ['protocol.js', 'settings-hello.js', 'dock-direct.js', 'canvas-relay.js'], runAt: 'document_idle',
        allFrames: true, persistAcrossSessions: true, world: 'ISOLATED',
      }]);
    }
  }

  async function syncSettingsDetector(origin) {
    const [detector] = await chrome.scripting.getRegisteredContentScripts({ids: [detectorId]});
    const {protocol, hostname} = new URL(origin);
    const match = origin === P.DEFAULT_ORIGIN ? null : `${protocol}//${hostname}${hello.path}*`;
    if (detector?.id === detectorId && match && detector.matches.length === 1 && detector.matches[0] === match) return;
    if (detector?.id === detectorId) await chrome.scripting.unregisterContentScripts({ids: [detectorId]});
    if (match) {
      await chrome.scripting.registerContentScripts([{
        id: detectorId, matches: [match], js: ['protocol.js', 'settings-hello.js', 'settings-detector.js'],
        runAt: 'document_idle', allFrames: true, persistAcrossSessions: true, world: 'ISOLATED',
      }]);
    }
  }

  async function syncFireflyScripts(origin) {
    await syncRelay(origin);
    await syncSettingsDetector(origin);
  }

  async function setOrigin(origin) {
    const previous = await storedOrigin();
    if (!(await permitted(origin))) return P.failure('PERMISSION_DENIED');
    try {
      await syncFireflyScripts(origin);
      await chrome.storage.local.set({[P.ORIGIN_KEY]: origin});
    } catch (error) {
      await syncFireflyScripts(await permitted(previous) ? previous : P.DEFAULT_ORIGIN).catch(() => {});
      throw error;
    }
    // Release grants for former custom hosts. Chrome's required default grant cannot be removed.
    const oldGrant = P.canvasPatterns(previous).permission;
    if (previous !== P.DEFAULT_ORIGIN && oldGrant !== P.canvasPatterns(P.DEFAULT_ORIGIN).permission &&
        oldGrant !== P.canvasPatterns(origin).permission) {
      await chrome.permissions.remove({origins: [oldGrant]}).catch(() => {});
    }
    return {ok: true};
  }

  async function applyFraming(enabled) {
    const update = legacy => chrome.declarativeNetRequest.updateDynamicRules({
      removeRuleIds: [...F.RULE_IDS],
      addRules: Object.keys(enabled).map(site => F.rule(site, chrome.runtime.id, {legacy})),
    });
    try {
      await update(false);
    } catch (error) {
      // Chrome before 145 has no topDomains and rejects the whole update; any other failure stays a failure.
      if (!/topDomains/.test(String(error?.message || error))) throw error;
      await update(true);
    }
  }

  async function syncFraming() {
    await applyFraming(F.flags(await chrome.storage.local.get(F.KEY)));
  }

  async function setFraming(site, enabled) {
    const previous = F.flags(await chrome.storage.local.get(F.KEY));
    const next = {...previous};
    if (enabled) next[site] = true;
    else delete next[site];
    // Rules first: the panel reloads the site on the storage change, and must not load it before the rule exists.
    await applyFraming(next);
    try {
      await chrome.storage.local.set({[F.KEY]: next});
    } catch (error) {
      await applyFraming(previous).catch(() => {});
      throw error;
    }
    return {ok: true};
  }

  function reconcile() {
    updateSettings(async () => {
      const origin = await storedOrigin();
      // Do not silently redirect captures to a different machine if a grant is revoked.
      await syncFireflyScripts(await permitted(origin) ? origin : P.DEFAULT_ORIGIN);
    }).catch(() => {});
    updateSettings(syncFraming).catch(() => {});
  }
  chrome.runtime.onInstalled.addListener(reconcile);
  chrome.runtime.onStartup.addListener(reconcile);
  chrome.permissions.onRemoved.addListener(reconcile);

  async function route(data) {
    await settings;
    const origin = await storedOrigin();
    if (!(await permitted(origin))) return P.failure('PERMISSION_DENIED');
    const {id, error} = P.chooseCanvas(await chrome.tabs.query({url: [P.canvasPatterns(origin).match]}), origin);
    if (id === undefined) return P.failure(error);
    if (origin !== await storedOrigin()) return P.failure('CANVAS_NOT_READY');
    try {
      return P.response(await chrome.tabs.sendMessage(id, data, {frameId: 0}));
    } catch {
      return P.failure('CANVAS_NOT_READY');
    }
  }

  async function routeDock(data, sender) {
    await settings;
    const origin = await storedOrigin();
    if (!(await permitted(origin))) return P.failure('PERMISSION_DENIED');
    const documentId = await dock.target(data, sender, origin);
    if (!documentId || origin !== await storedOrigin()) return P.failure('CANVAS_NOT_READY');
    if (!(await permitted(origin))) return P.failure('PERMISSION_DENIED');
    try {
      return P.response(await chrome.tabs.sendMessage(sender.tab.id, data, {documentId}));
    } catch {
      return P.failure('CANVAS_NOT_READY');
    }
  }

  async function openDock(sender) {
    const query = hello.shellQuery(sender.url);
    if (!query) return P.failure('CANVAS_NOT_READY');
    await chrome.tabs.create({url: `${chrome.runtime.getURL('canvas.html')}?${query}`,
      index: Number.isInteger(sender.tab.index) ? sender.tab.index + 1 : undefined, openerTabId: sender.tab.id});
    return {ok: true};
  }

  async function enterDirectDock(sender, expand) {
    const query = direct.shellQuery(sender.url);
    if (!query || sender.documentLifecycle !== 'active' || typeof chrome.runtime.getContexts !== 'function') return {ok: false};
    const origin = await storedOrigin();
    if (sender.origin !== origin || !(await permitted(origin))) return {ok: false};
    const tab = await chrome.tabs.get(sender.tab.id);
    if (tab.url !== sender.url || (tab.pendingUrl && tab.pendingUrl !== tab.url)) return {ok: false};
    query.set('direct', '1');
    if (expand) query.set('expand', '1');
    await chrome.tabs.update(tab.id, {url: `${chrome.runtime.getURL('canvas.html')}?${query}`});
    return {ok: true};
  }

  async function lifecycle(data, sender) {
    await settings;
    const request = await hello.lifecycleRequest(data, sender, storedOrigin);
    if (!request) return null;
    switch (request.action) {
      case 'hello': return hello.helloReceipt();
      case 'open-dock': return openDock(sender);
      case 'enter-dock':
      case 'open-direct': return enterDirectDock(sender, request.action === 'open-direct');
      case 'toggle-dock':
      case 'leave-dock': {
        const origin = await storedOrigin();
        const stillPermitted = async () => origin === await storedOrigin() && await permitted(origin);
        return {ok: sender.origin === origin && await stillPermitted() &&
          await direct.command(request.action, sender, origin, stillPermitted)};
      }
      case 'options':
        await chrome.runtime.openOptionsPage();
        return {ok: true};
      case 'reload':
        // Answer before the worker dies; the page re-detects the new runtime by itself.
        setTimeout(() => chrome.runtime.reload(), 100);
        return {ok: true};
      case 'uninstall':
        // The browser shows its own confirmation; cancelling rejects and leaves the extension installed.
        return chrome.management.uninstallSelf({showConfirmDialog: true}).then(() => ({ok: true}), () => ({ok: false}));
    }
    return null;
  }

  chrome.runtime.onMessage.addListener((data, sender, sendResponse) => {
    if (sender.id !== chrome.runtime.id) return;
    if (data?.action === direct.probe) {
      direct.acceptProof(data, sender);
      return;
    }
    if (hello.isLifecycle(data)) {
      lifecycle(data, sender).then(sendResponse, () => sendResponse(null));
      return true;
    }
    if (data?.action === P.CAPTURE_FOUNDATION && P.exactKeys(data, ['action'])) {
      if (!Number.isInteger(sender.tab?.id) || !P.chatSite(sender.url) ||
          (sender.frameId !== 0 && !dock.activeChild(sender))) return;
      // Keep the compiled-in stylesheet private to the extension; no web-accessible resources or page fetch.
      fetch(chrome.runtime.getURL('studio-foundation.css')).then(reply => reply.ok ? reply.text() : null)
        .then(sendResponse, () => sendResponse(null));
      return true;
    }
    if (dock.activeChild(sender)) {
      if (data?.action === P.DOCK_PROOF) {
        dock.acceptProof(data, sender);
        return;
      }
      const site = P.chatSite(sender.url);
      if (!site) return;
      const ready = data?.action === P.DOCK_READY && P.exactKeys(data, ['action']);
      if (!ready && !P.validCapture(data, site)) return;
      const refused = ready ? false : P.failure('CAPTURE_FAILED');
      // Re-read the switch per message: turning it off must stop capture even before the frame is removed.
      chrome.storage.local.get(F.KEY).then(stored => {
        if (!P.dockCaptureSite(site, F.flags(stored))) return refused;
        return ready
          ? dock.shellContext(sender.tab.id).then(Boolean, () => false)
          : routeDock(data, sender).catch(() => P.failure('CANVAS_NOT_READY'));
      }, () => refused).then(sendResponse);
      return true;
    }
    if (sender.frameId !== 0 && sender.frameId !== undefined) return;
    if (sender.url === chrome.runtime.getURL('options.html') && data?.action === P.SET_ORIGIN) {
      const origin = P.exactKeys(data, ['action', 'origin']) && P.parseOrigin(data.origin);
      if (!origin) return;
      updateSettings(() => setOrigin(origin)).then(sendResponse, () => sendResponse(P.failure('CAPTURE_FAILED')));
      return true;
    }
    if (sender.url === chrome.runtime.getURL('options.html') && data?.action === F.SET_FRAMING) {
      if (!F.validCommand(data)) return;
      updateSettings(() => setFraming(data.site, data.enabled)).then(sendResponse, () => sendResponse(P.failure('CAPTURE_FAILED')));
      return true;
    }
    const site = P.chatSite(sender.url);
    if (sender.frameId !== 0 || !Number.isInteger(sender.tab?.id) || !site || !P.validCapture(data, site)) return;
    route(data).then(sendResponse, () => sendResponse(P.failure('CAPTURE_FAILED')));
    return true;
  });
})();
