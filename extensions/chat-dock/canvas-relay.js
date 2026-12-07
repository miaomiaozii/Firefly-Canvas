(() => {
  'use strict';

  const P = FireflyChatProtocol;
  if (location.pathname !== '/static/smart-canvas.html' || globalThis.FireflyChatRelayInstalled) return;
  const docked = window !== window.top;
  if (docked && !P.dockChild()) return;
  globalThis.FireflyChatRelayInstalled = true;
  if (docked) {
    P.listenForDockProof('canvas');
    FireflyChatDockDirect.listenInCanvas();
    listenForTitleRequest();
  }
  FireflyChatDockSettingsHello.listenForPage(P.isCanvasURL);

  function listenForTitleRequest() {
    const parent = window.parent;
    const shellOrigin = `chrome-extension://${chrome.runtime.id}`;
    let nonce;
    let lastTitle;
    function publish() {
      if (!nonce) return;
      const title = P.clipDockTitle(document.title);
      if (title === lastTitle) return;
      lastTitle = title;
      parent.postMessage({action: P.DOCK_TITLE, nonce, title}, shellOrigin);
    }

    window.addEventListener('message', event => {
      if (!event.isTrusted || event.source !== parent || event.origin !== shellOrigin ||
          !P.validDockTitleRequest(event.data)) return;
      if (event.data.nonce !== nonce) {
        nonce = event.data.nonce;
        lastTitle = undefined;
      }
      publish();
    });
    // Read the live DOM so project renames and Agent prefixes use the same title as an ordinary tab.
    new MutationObserver(publish).observe(document.head, {subtree: true, childList: true, characterData: true});
    parent.postMessage({action: P.DOCK_TITLE_READY}, shellOrigin);
  }

  const RESPONSE_TIMEOUT = 15_000;
  function forward(data) {
    return new Promise(resolve => {
      const {port1, port2} = new MessageChannel();
      const timer = setTimeout(() => finish(P.failure('CANVAS_NOT_READY')), RESPONSE_TIMEOUT);
      function finish(result) {
        clearTimeout(timer);
        port1.close();
        resolve(result);
      }
      port1.onmessage = event => finish(P.response(event.data));
      port1.onmessageerror = () => finish(P.failure('CAPTURE_FAILED'));
      try {
        window.postMessage(data, location.origin, [port2]);
      } catch {
        port2.close();
        finish(P.failure('CAPTURE_FAILED'));
      }
    });
  }

  async function relay(data) {
    const origin = P.originSetting(await chrome.storage.local.get(P.ORIGIN_KEY));
    if (!P.isCanvasURL(location.href, origin)) return P.failure('CANVAS_NOT_READY');
    return forward(data);
  }

  chrome.runtime.onMessage.addListener((data, sender, sendResponse) => {
    if (sender.id !== chrome.runtime.id || sender.tab || sender.url !== chrome.runtime.getURL('background.js') ||
        !P.validCapture(data)) return;
    relay(data).then(sendResponse, () => sendResponse(P.failure('CAPTURE_FAILED')));
    return true;
  });
})();
