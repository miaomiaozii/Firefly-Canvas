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
const panels = [
  '#smartShortcutModal', '#smartMarkedPanel', '#assetPanel', '.canvas-search-panel',
  '.retrieval-panel', '#promptPresetPanel', '#promptTemplatePanel', '.agent-dock-node', '.agent-chat-panel',
  '.canvas-image-color',
];

// The packaged CSS and canvas markup run without an app server or project data.
async function setup(page, theme, scale) {
  await page.addStyleTag({content: css});
  await page.evaluate(({html, theme, scale}) => {
    const template = document.createElement('template');
    template.innerHTML = html;
    const shell = template.content.querySelector('#shell');
    const keep = ['world', 'smartHistoryModal', 'smartShortcutModal', 'smartMarkedPanel', 'assetPanel',
      'promptPresetPanel', 'promptTemplatePanel', 'agentDock', 'canvasSearchPanel', 'smartRetrievalPanel'];
    for (const child of [...shell.children]) {
      if (!keep.includes(child.id)) child.remove();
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
    document.querySelector('#canvasSearchPanel .canvas-search-results').innerHTML = rows;
    document.querySelector('#smartRetrievalPanel').innerHTML = rows;
    const reader = document.createElement('section');
    reader.className = 'agent-chat-panel';
    reader.innerHTML = `<div class="agent-chat-content">${rows}</div>`;
    const color = document.createElement('section');
    color.className = 'canvas-image-color';
    color.innerHTML = rows;
    document.body.append(reader, color);
    color.style.setProperty('--image-color-anchor-top', `${innerHeight - color.getBoundingClientRect().height - 8}px`);
    const shortcut = document.querySelector('#smartShortcutModal');
    const available = Math.min(560, innerHeight - 140);
    shortcut.style.setProperty('--shortcut-anchor-top', `${innerHeight - available - 16}px`);
    document.querySelector('#agentDock').innerHTML = '<article class="image-node agent-smart-node agent-dock-node dock-left" style="width:330px"><div class="node-body">Agent</div></article>';
    const preset = document.querySelector('#promptPresetPanel');
    preset.style.left = '64px';
    preset.style.setProperty('--prompt-preset-anchor-top', `${innerHeight - 210}px`);
  }, {html, theme, scale});
}

async function sample(page, panelSelector, drawerState) {
  return page.evaluate(async ({panelSelector, drawerState}) => {
    const panel = document.querySelector(panelSelector);
    const history = document.querySelector('#smartHistoryModal');
    const docked = panel.matches('.agent-dock-node');
    const dock = document.querySelector('#agentDock');
    dock.hidden = !docked;
    document.querySelector('#shell').style.setProperty('--agent-dock-left', docked ? '342px' : '0px');
    history.classList.toggle('open', drawerState !== 'closed');
    history.classList.toggle('collapsed', drawerState === 'collapsed');
    panel.hidden = false;
    panel.classList.add('open');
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

for (const theme of ['dark', 'light']) {
  test(`floating panels stay opaque, reachable and clear of history (${theme})`, async () => {
    const browser = await chromium.launch({channel: 'chromium', headless: true,
      args: ['--disable-background-networking', '--proxy-server=http://blocked.invalid:9',
        '--host-resolver-rules=MAP * ~NOTFOUND']});
    const failures = [];
    try {
      for (const {viewport, scale} of [
        {viewport: {width: 1440, height: 900}, scale: 1.25},
        {viewport: {width: 960, height: 600}, scale: 1},
        {viewport: {width: 730, height: 400}, scale: 1.4},
      ]) {
        const context = await browser.newContext({viewport, serviceWorkers: 'block'});
        try {
          await context.route('**/*', route => route.abort());
          const page = await context.newPage();
          for (const panel of panels) {
            await page.goto('about:blank');
            await setup(page, theme, scale);
            await page.evaluate(selector => {
              for (const dynamic of document.querySelectorAll('.canvas-search-panel,.retrieval-panel,.agent-chat-panel,.canvas-image-color')) {
                if (!dynamic.matches(selector)) dynamic.remove();
              }
            }, panel);
            for (const state of ['closed', 'expanded', 'collapsed', 'closed']) {
              const result = await sample(page, panel, state);
              const detail = `${viewport.width}×${viewport.height} ${panel} ${state}`;
              if (result.panel.height < 48 || !result.hit) failures.push(`${detail}: center hits ${result.topTarget}`);
              if (result.alpha !== 255) failures.push(`${detail}: background alpha ${result.alpha}`);
              if (state !== 'closed' && result.intersects) failures.push(`${detail}: intersects history`);
            }
          }
        } finally {
          await context.close();
        }
      }
    } finally {
      await browser.close();
    }
    assert.deepEqual(failures, []);
  });
}
