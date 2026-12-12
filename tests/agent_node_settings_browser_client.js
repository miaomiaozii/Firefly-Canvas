(async function () {
  const query = new URLSearchParams(location.search);
  const runId = Date.now() + Math.random().toString(36).slice(2);
  // 第一段的结果跨 reload 带到第二段一起上报，否则第一段红了也看不见。
  const results = JSON.parse(localStorage.getItem('settings_reload_results') || '[]');
  const errors = [];

  function record(name, ok, detail) {
    results.push({ name, ok: Boolean(ok), detail: detail == null ? '' : String(detail).slice(0, 200) });
  }

  async function post() {
    try {
      await fetch('/__conversation_browser_results', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        // #737: pass must follow the assertions; it used to ignore them and only count thrown errors.
        body: JSON.stringify({ pass: errors.length === 0 && results.length > 0 && results.every(r => r.ok), assertions: results, errors, result_id: 'agent-node-settings-' + runId }),
      });
    } catch (e) {
      errors.push('post failed: ' + String(e));
    }
  }

  const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
  async function waitFor(pred, timeout) {
    const t0 = Date.now();
    while (Date.now() - t0 < timeout) {
      const value = pred();
      if (value) return value;
      await sleep(100);
    }
    return null;
  }

  const NODE_ID = 'settings-agent';
  const card = () => document.querySelector('[data-id="' + NODE_ID + '"] .agent-tui-card') || document.querySelector('.agent-tui-card');
  const choices = () => Array.from(document.querySelectorAll('[data-agent-autonomy-choice]'));
  const pressed = () => choices().filter(b => b.getAttribute('aria-pressed') === 'true').map(b => b.getAttribute('data-agent-autonomy-choice'));
  const canvasReady = () => (typeof canvas !== 'undefined' && canvas && Array.isArray(canvas.nodes) && canvas.nodes.length > 0) ? canvas.nodes.length : 0;
  const isReload = localStorage.getItem('settings_reload_test') === '1';

  try {
    if (!isReload) {
      record('canvas loaded', await waitFor(canvasReady, 20000), 'nodes=' + canvasReady());
      record('agent node rendered', await waitFor(() => document.querySelector('[data-id="' + NODE_ID + '"]'), 10000));
      record('TUI card rendered', await waitFor(card, 10000));
      record('model picker rendered', document.querySelector('[data-agent-model-picker="' + NODE_ID + '"]'));
      const levels = choices().map(b => b.getAttribute('data-agent-autonomy-choice'));
      record('autonomy offers cautious/standard/autonomous', levels.join(',') === 'cautious,standard,autonomous', levels.join(','));
      record('default autonomy is standard', pressed().join(',') === 'standard', pressed().join(','));

      // The server writes the node attribute before it answers POST /autonomy, so the settled
      // response is the persistence signal; waiting on it replaces the old fixed sleep.
      const originalFetch = window.fetch;
      let autonomyResponse = null;
      window.fetch = async function (input, init) {
        const response = await originalFetch.call(this, input, init);
        if (String(input && input.url || input).endsWith('/agent-nodes/' + NODE_ID + '/autonomy')) {
          autonomyResponse = { status: response.status };
        }
        return response;
      };
      // 参数在节点 WebSocket 连上、状态离开 connecting 之前是 disabled，点了不发请求。
      const autonomous = () => choices().find(b => b.getAttribute('data-agent-autonomy-choice') === 'autonomous');
      const ready = await waitFor(() => {
        const state = typeof getAgentTuiState === 'function' ? getAgentTuiState(NODE_ID) : null;
        const open = state && state.socket && state.socket.readyState === WebSocket.OPEN;
        return open && state.status !== 'connecting' && autonomous() && !autonomous().disabled ? state.status : null;
      }, 15000);
      record('node connected and settings unlocked', ready, 'status=' + String(ready));
      const target = autonomous();
      if (target) target.click();
      const settled = await waitFor(() => autonomyResponse && pressed().join(',') === 'autonomous', 10000);
      window.fetch = originalFetch;
      record('autonomous choice saved and pressed', settled, JSON.stringify(autonomyResponse) + ' pressed=' + pressed().join(','));

      localStorage.setItem('settings_reload_results', JSON.stringify(results));
      localStorage.setItem('settings_reload_test', '1');
      location.reload();
      return;
    }

    localStorage.removeItem('settings_reload_test');
    localStorage.removeItem('settings_reload_results');
    record('canvas loaded (reload)', await waitFor(canvasReady, 20000), 'nodes=' + canvasReady());
    record('TUI card rendered (reload)', await waitFor(card, 15000));
    record('autonomy persisted after refresh', await waitFor(() => pressed().join(',') === 'autonomous', 5000), pressed().join(','));
    record('model picker rendered (reload)', document.querySelector('[data-agent-model-picker="' + NODE_ID + '"]'));
  } catch (e) {
    errors.push(String(e && e.stack || e));
  }

  await post();
})();
