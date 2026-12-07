const assert = require('node:assert/strict');
const {spawn} = require('node:child_process');
const {mkdtemp, rm} = require('node:fs/promises');
const {tmpdir} = require('node:os');
const {join, resolve} = require('node:path');
const {createInterface} = require('node:readline');
const {test} = require('node:test');
const {setTimeout: sleep} = require('node:timers/promises');
const {chromium} = require(process.env.FIREFLY_PLAYWRIGHT || 'playwright');

const extension = resolve(__dirname, '..');
const dock = 'chrome-extension://ecbjgicacjhegoijmnkijlgeagafgogf';
const edge = process.env.FIREFLY_EDGE_EXECUTABLE;

async function eventually(read, expected, message) {
  let actual;
  for (const deadline = Date.now() + 8500; Date.now() < deadline; await sleep(100)) {
    try {
      actual = await read();
      if (actual === expected) return;
    } catch (error) {
      actual = String(error);
    }
  }
  assert.equal(actual, expected, message);
}

function statsOf(page) {
  const connections = [];
  page.on('websocket', socket => {
    const url = new URL(socket.url());
    if (url.pathname !== '/ws/stats') return;
    const entry = {project: url.searchParams.get('project_id'), client: url.searchParams.get('client_id'), open: true, updates: []};
    connections.push(entry);
    socket.on('close', () => { entry.open = false; });
    socket.on('framereceived', ({payload}) => {
      if (typeof payload !== 'string') return;
      const frame = JSON.parse(payload);
      if (frame.type === 'canvas_updated') entry.updates.push(frame);
    });
  });
  return project => connections.filter(entry => entry.open && entry.project === project);
}

async function mcpCall(origin, project, name, args, id = 1) {
  const response = await fetch(`${origin}/api/mcp?project=${project}`, {
    method: 'POST', headers: {'Content-Type': 'application/json'}, signal: AbortSignal.timeout(5000),
    body: JSON.stringify({jsonrpc: '2.0', id, method: 'tools/call', params: {name, arguments: args}}),
  });
  assert.equal(response.status, 200);
  const body = await response.json();
  assert.equal(body.error, undefined, JSON.stringify(body));
  return body.result;
}

test('a real direct dock registers its canvas, receives MCP updates, and releases its project', {timeout: 60_000}, async () => {
  const work = await mkdtemp(join(tmpdir(), 'firefly-dock-528-'));
  const child = spawn(process.env.FIREFLY_PYTHON || 'python', ['-B', join(__dirname, 'canvas-ws-fixture.py'), work]);
  const exited = new Promise(resolve => child.once('close', (...result) => resolve(result)));
  let stdout = '';
  let stderr = '';
  let launchError;
  let fixture;
  let browser;
  child.on('error', error => { launchError = error; });
  child.stderr.on('data', data => { stderr += data; });
  const lines = createInterface({input: child.stdout});
  lines.on('line', line => {
    stdout += `${line}\n`;
    if (line.startsWith('{"origin":')) fixture = JSON.parse(line);
  });
  try {
    try {
      await eventually(() => Boolean(fixture || launchError) || child.exitCode !== null, true,
        'fixture did not announce a loopback origin');
      if (launchError) throw launchError;
      assert.ok(fixture, 'fixture exited before announcing a loopback origin');
    } catch (error) {
      throw new Error(`${error.message}\n${stdout}\n${stderr}`, {cause: error});
    }
    const {origin, project} = fixture;
    const isListed = async () => {
      const response = await fetch(`${origin}/api/healthz`, {signal: AbortSignal.timeout(2000)});
      assert.equal(response.status, 200);
      return (await response.json()).open_project_ids.includes(project);
    };
    await eventually(isListed, false, 'fresh project should not be registered');
    browser = await chromium.launchPersistentContext(join(work, 'profile'), {
      ...(edge ? {executablePath: edge} : {channel: 'chromium'}), headless: true,
      args: ['--disable-background-networking', '--no-proxy-server', '--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1',
        `--disable-extensions-except=${extension}`, `--load-extension=${extension}`],
    });
    const outbound = [];
    await browser.route('**/*', route => {
      const requestOrigin = new URL(route.request().url()).origin;
      if (requestOrigin === origin || route.request().url().startsWith(`${dock}/`)) return route.continue();
      outbound.push(route.request().url());
      return route.abort();
    });
    const page = browser.pages()[0];
    const direct = statsOf(page);
    await page.goto(`${dock}/options.html`);
    await page.locator('#firefly-origin').fill(origin);
    await page.getByRole('button', {name: '授权并保存'}).click();
    await page.getByText('已保存，请刷新 Firefly 画布标签页。', {exact: true}).waitFor({timeout: 8000});
    await page.goto(origin);
    await page.locator(`[aria-labelledby="project-name-${project}"]`).click();
    const shell = new RegExp(`/canvas\\.html\\?.+&direct=1`);
    await page.waitForURL(shell, {timeout: 10000});
    const frame = page.frameLocator('#firefly-frame');
    const collapsedToolbar = frame.locator('#smartChatDockOpen[aria-expanded="false"]');
    await collapsedToolbar.waitFor({timeout: 8000});
    await page.locator('#chat-dock-panel').waitFor({state: 'hidden'});
    for (let cycle = 0; cycle < 2; cycle++) {
      await collapsedToolbar.click();
      await frame.locator('#smartChatDockOpen[aria-expanded="true"]').waitFor();
      await page.getByRole('button', {name: '收起对话面板', exact: true}).click();
      await collapsedToolbar.waitFor();
      assert.equal(await page.locator('#show-panel').count(), 0);
    }
    const afterEntry = await mcpCall(origin, project, 'canvas.list_nodes', {});
    await eventually(isListed, true, `the embedded canvas did not register: ${JSON.stringify(afterEntry)}`);
    await eventually(() => direct(project).length, 1, 'only the embedded canvas socket should still be open');
    const [embeddedSocket] = direct(project);
    const listing = await mcpCall(origin, project, 'canvas.list_nodes', {});
    assert.equal(listing.isError, false, JSON.stringify(listing));
    const embeddedViewport = await mcpCall(origin, project, 'viewport.state', {}, 2);
    assert.equal(embeddedViewport.structuredContent?.details?.reason, 'VIEWPORT_NOT_READY', JSON.stringify(embeddedViewport));

    const created = await mcpCall(origin, project, 'canvas.create_node', {
      node: {type: 'prompt', title: 'dock ws marker', x: 120, y: 100},
    }, 3);
    assert.equal(created.isError, false, JSON.stringify(created));
    const node = JSON.parse(created.content[0].text).node_id;
    await eventually(() => embeddedSocket.updates.some(event => event.canvas_id === project && event.source === 'agent'),
      true, 'MCP write should send canvas_updated on the embedded canvas socket');
    await frame.locator(`.image-node[data-id="${node}"]`).waitFor({timeout: 5000});

    const other = await browser.newPage();
    const ordinary = statsOf(other);
    await other.goto(origin);
    await other.locator(`[aria-labelledby="project-name-${project}"]`).click();
    await other.waitForURL(shell, {timeout: 10000});
    await other.goBack();
    await other.waitForURL(`${origin}/static/smart-canvas.html?**`);
    await eventually(() => ordinary(project).length, 1, 'ordinary tab should have its own socket');
    assert.equal(direct(project).length, 1);
    assert.notEqual(ordinary(project)[0].client, embeddedSocket.client);
    assert.equal((await mcpCall(origin, project, 'canvas.list_nodes', {}, 4)).isError, false);
    await eventually(async () => (await mcpCall(origin, project, 'viewport.state', {}, 5)).isError, false,
      'the normal canvas remains the sole viewport target');
    await other.close();
    assert.equal(await isListed(), true);
    await frame.getByRole('button', {name: '返回项目列表', exact: true}).click();
    await page.waitForURL(`${origin}/`, {timeout: 10000});
    await eventually(isListed, false, 'leaving the dock and closing the ordinary tab must release both registrations');
    assert.equal((await mcpCall(origin, project, 'canvas.list_nodes', {}, 6)).structuredContent?.code, 'INVALID_ARGUMENT');
    assert.deepEqual(outbound, []);
  } finally {
    try {
      await browser?.close();
    } finally {
      child.stdin.end();
      const result = await Promise.race([exited, sleep(5000, null, {ref: false})]);
      if (!result) {
        child.kill();
        await exited;
      }
      await rm(work, {recursive: true, force: true});
    }
  }
});
