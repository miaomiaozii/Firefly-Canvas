const assert = require('node:assert/strict');
const {readFileSync} = require('node:fs');
const {resolve} = require('node:path');
const {test} = require('node:test');
const {chromium} = require(process.env.FIREFLY_PLAYWRIGHT || 'playwright');

const staticDir = resolve(__dirname, '../static');
const readStatic = file => readFileSync(resolve(staticDir, file), 'utf8');
const css = ['studio-foundation', 'smart-canvas', 'canvas-search', 'canvas-result-retrieval', 'canvas-image-color']
  .map(name => readStatic(`css/${name}.css`).replace(/^@import[^;]+;/gm, '')).join('\n');
const html = readStatic('smart-canvas.html');
// The rail folds through the product's own code (setupSmartHistoryDrawer/syncHistoryFloatingSpace), and the
// two portals are opened through their public APIs, so the test never restates the fold budget.
const scripts = ['canvas-node-types.js', 'canvas-core.js', 'canvas-state.js', 'canvas-media-history.js',
  'canvas-agent-chat.js', 'canvas-image-color.js'].map(name => readStatic(`js/${name}`));
const viewports = [
  {viewport: {width: 1440, height: 900}, scale: 1.25},
  {viewport: {width: 960, height: 600}, scale: 1},
  {viewport: {width: 730, height: 400}, scale: 1.4},
];
const panels = [
  '#smartShortcutModal', '#smartMarkedPanel', '#assetPanel', '.canvas-search-panel',
  '.retrieval-panel', '#promptPresetPanel', '#promptTemplatePanel', '.agent-dock-node', '.agent-chat-panel',
  '.canvas-image-color',
];
// #761: the rail does not yield to these body portals, so in the cramped viewport they lose their lane.
const issue761 = {width: 730, panels: ['.agent-chat-panel', '.canvas-image-color']};
const isIssue761 = (viewport, panel) => viewport.width === issue761.width && issue761.panels.includes(panel);

// The packaged CSS, markup and history scripts run without an app server or project data.
async function setup(page, theme, scale, panel) {
  await page.addStyleTag({content: css});
  await page.evaluate(({html, theme, scale, panel}) => {
    const template = document.createElement('template');
    template.innerHTML = html;
    const shell = template.content.querySelector('#shell');
    const keep = ['world', 'smartHistoryModal', 'smartShortcutModal', 'smartMarkedPanel', 'assetPanel',
      'promptPresetPanel', 'promptTemplatePanel', 'agentDock', 'canvasSearchPanel', 'smartRetrievalPanel'];
    for (const child of [...shell.children]) {
      if (!keep.includes(child.id)) child.remove();
    }
    for (const dynamic of shell.querySelectorAll('.canvas-search-panel,.retrieval-panel')) {
      if (!dynamic.matches(panel)) dynamic.remove();
    }
    document.documentElement.className = `studio-theme-${theme} studio-scale-managed`;
    document.documentElement.dataset.studioScale = 'off';
    document.documentElement.style.setProperty('--studio-ui-scale', String(scale));
    document.body.className = `theme-${theme}`;
    document.body.append(shell);
    shell.style.setProperty('--agent-dock-left', '0px');
    shell.style.setProperty('--agent-dock-right', '0px');
    document.querySelector('#world').style.transform = 'translate(0px, 0px)';
    document.querySelector('#world').innerHTML = '<article class="image-node selected" style="left:0;top:0;width:100vw;height:100vh;background:magenta"><div class="smart-node-toolbar">Tools</div></article>';
    const rows = '<p>Result row</p>'.repeat(24);
    document.querySelector('#canvasSearchPanel .canvas-search-results')?.insertAdjacentHTML('beforeend', rows);
    document.querySelector('#smartRetrievalPanel')?.insertAdjacentHTML('beforeend', rows);
    const shortcut = document.querySelector('#smartShortcutModal');
    const available = Math.min(560, innerHeight - 140);
    shortcut.style.setProperty('--shortcut-anchor-top', `${innerHeight - available - 16}px`);
    document.querySelector('#agentDock').innerHTML = '<article class="image-node agent-smart-node agent-dock-node dock-left" style="width:330px"><div class="node-body">Agent</div></article>';
    const preset = document.querySelector('#promptPresetPanel');
    preset.style.left = '64px';
    preset.style.setProperty('--prompt-preset-anchor-top', `${innerHeight - 210}px`);
  }, {html, theme, scale, panel});
  // smart-canvas.js owns refreshIcons (icon accessibility only); the rest of that file needs a live project.
  await page.addScriptTag({content: 'function refreshIcons() {}'});
  for (const content of scripts) await page.addScriptTag({content});
  await page.evaluate(panel => {
    setupSmartHistoryDrawer();
    if (panel === '.agent-chat-panel') {
      canvasAgentChat.configure({getProjectId: () => 'project', hasNode: () => true, getComposer: () => null,
        getOwner: () => ({viewHost: document.body, activeHost: document.body, viewEpoch: 1})});
      canvasAgentChat.open('agent', 'search');
    }
    if (panel === '.canvas-image-color') {
      // An anchor on the bottom edge puts the panel as close to the history rail as it can get.
      CanvasImageColor.open({anchor: {left: 0, right: innerWidth, top: innerHeight, bottom: innerHeight},
        translate: key => key, format: key => key, loadImage: () => new Promise(() => {}),
        encode: async () => ({}), commit: async () => {}, onClose: () => {},
        targets: [{nodeId: 'node', source_asset_id: 'asset', url: 'data:,', current: {}}]});
    }
  }, panel);
}

async function sample(page, panelSelector, drawerState) {
  return page.evaluate(async ({panelSelector, drawerState}) => {
    const panel = document.querySelector(panelSelector);
    const history = document.querySelector('#smartHistoryModal');
    const docked = panel.matches('.agent-dock-node');
    const dock = document.querySelector('#agentDock');
    dock.hidden = !docked;
    document.querySelector('#shell').style.setProperty('--agent-dock-left', docked ? '342px' : '0px');
    // openSmartCanvasLog/closeSmartCanvasLog minus card rendering, which needs a project.
    history.classList.toggle('open', drawerState !== 'closed');
    updateSmartHistoryDrawerCollapseUi();
    // A rail the product already folded is what the user sees as collapsed; clicking it again would expand it.
    if (drawerState === 'collapsed' && !history.classList.contains('collapsed')) toggleSmartHistoryDrawerCollapsed();
    panel.hidden = false;
    panel.classList.add('open');
    await new Promise(requestAnimationFrame);
    await new Promise(requestAnimationFrame);
    await Promise.all(document.getAnimations().map(animation => animation.finished.catch(() => {})));
    const p = panel.getBoundingClientRect();
    const h = history.getBoundingClientRect();
    const center = document.elementFromPoint(p.x + p.width / 2, p.y + p.height / 2);
    const style = getComputedStyle(panel);
    const ctx = document.createElement('canvas').getContext('2d');
    ctx.fillStyle = style.backgroundColor;
    ctx.fillRect(0, 0, 1, 1);
    return {
      panel: p.toJSON(), history: h.toJSON(),
      intersects: p.left < h.right && p.right > h.left && p.top < h.bottom && p.bottom > h.top,
      hit: center === panel || panel.contains(center),
      topTarget: center?.closest('[id]')?.id || center?.tagName,
      alpha: ctx.getImageData(0, 0, 1, 1).data[3] * Number(style.opacity),
    };
  }, {panelSelector, drawerState});
}

async function failuresFor(theme, include) {
  const browser = await chromium.launch({channel: 'chromium', headless: true,
    args: ['--disable-background-networking', '--proxy-server=http://blocked.invalid:9',
      '--host-resolver-rules=MAP * ~NOTFOUND']});
  const failures = [];
  try {
    for (const {viewport, scale} of viewports) {
      const selected = panels.filter(panel => include(viewport, panel));
      if (!selected.length) continue;
      const context = await browser.newContext({viewport, serviceWorkers: 'block'});
      try {
        await context.route('**/*', route => route.abort());
        const page = await context.newPage();
        const pageErrors = [];
        page.on('pageerror', error => pageErrors.push(`${viewport.width}×${viewport.height}: ${error.message}`));
        for (const panel of selected) {
          await page.goto('about:blank');
          await setup(page, theme, scale, panel);
          for (const state of ['closed', 'expanded', 'collapsed', 'closed']) {
            const result = await sample(page, panel, state);
            const detail = `${viewport.width}×${viewport.height} ${panel} ${state}`;
            if (result.panel.height < 48 || !result.hit) failures.push(`${detail}: center hits ${result.topTarget}`);
            if (result.alpha !== 255) failures.push(`${detail}: background alpha ${result.alpha}`);
            if (state !== 'closed' && result.intersects) failures.push(`${detail}: intersects history`);
          }
        }
        failures.push(...pageErrors);
      } finally {
        await context.close();
      }
    }
  } finally {
    await browser.close();
  }
  return failures;
}

for (const theme of ['dark', 'light']) {
  test(`floating panels stay opaque, reachable and clear of history (${theme})`, async () => {
    assert.deepEqual(await failuresFor(theme, (viewport, panel) => !isIssue761(viewport, panel)), []);
  });

  // todo keeps the known regression visible without failing the gate; once #761 lands this passes and asks
  // for the marker to go, so the case starts guarding the fix.
  test(`#761 Agent reader and colour panel stay clear of history in a cramped viewport (${theme})`,
    {todo: '#761 Agent reader and colour panel are not registered with [data-history-fit]'}, async t => {
      assert.deepEqual(await failuresFor(theme, isIssue761), []);
      t.diagnostic('#761 looks fixed: remove the todo option from this case');
    });
}
