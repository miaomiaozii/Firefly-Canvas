import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { join } from 'node:path';
import test from 'node:test';
import vm from 'node:vm';
import { createCanvasContext, JS_DIR, ROOT } from './harness.mjs';

const library = '/api/project-library';
const html = readFileSync(join(ROOT, 'static/project-list.html'), 'utf8');
const script = readFileSync(join(JS_DIR, 'project-list.js'), 'utf8');
const settle = () => new Promise(resolve => setImmediate(resolve));
const reply = (data, ok = true, status = ok ? 200 : 400) => ({ ok, status, json: async () => data });
const preview = name => ({ preview: { revision: 7, ownership_proof: `proof-${name}`,
    candidate_count: 1, candidates: [{ asset_id: name, name }] } });
const versions = (...ids) => ({ versions: ids.map(id => ({ id, label: 'auto' })) });
const diff = node => ({ added: [{ id: node, label: node }] });
const restoreDiff = (versionId, node, missing = []) => ({ ...diff(node), restore_preview: {
    project_id: 'B', version_id: versionId, revision: 7, plan_token: `plan-${versionId}`,
    restorable_asset_ids: [], missing_asset_ids: missing,
} });

async function setup() {
    const { ctx, harness } = createCanvasContext();
    const el = id => harness.element(id);
    for (const [, id] of html.matchAll(/\bid="([^"]+)"/g)) el(id);
    ctx.document.activeElement = ctx.document.body;
    ctx.document.body.closest = () => null;
    el('projectGrid').querySelector = selector =>
        el('projectGrid').children.find(child => selector === `[data-project-id="${child.dataset.projectId}"]`) || null;
    ctx.CSS = { escape: value => value };
    ctx.document.querySelector = (sel => selector => selector === '.project-header' ? harness.makeElement() : sel(selector))(ctx.document.querySelector);
    ctx.document.createElement = tag => {
        const element = harness.makeElement(tag);
        element.replaceChildren = (...children) => { element.children = children; };
        if (tag !== 'article') return element;
        const children = new Map();
        element.insertAdjacentHTML = (_, markup) => { element.innerHTML += markup; };
        element.querySelector = selector => {
            if (children.has(selector)) return children.get(selector);
            const match = selector.startsWith('.')
                ? element.innerHTML.match(new RegExp(`<([a-z0-9]+)\\b[^>]*class="[^"]*\\b${selector.slice(1)}\\b[^"]*"[^>]*>`))
                : element.innerHTML.match(new RegExp(`<(${selector})\\b[^>]*>`));
            if (!match) return null;
            const child = harness.makeElement(match[1]);
            children.set(selector, child);
            return child;
        };
        return element;
    };
    for (const element of harness.elementsById.values()) element.replaceChildren = (...children) => { element.children = children; };
    const projects = ['A', 'B'].map(id => ({ id, name: `Project ${id}`, cleanup_preview_available: true }));
    const requests = [];
    ctx.fetch = (url, options = {}) => {
        if (url === library) return Promise.resolve(reply({ projects }));
        if (url === `${library}/trash`) return Promise.resolve(reply({ projects: [] }));
        return new Promise(resolve => requests.push({ url, options, resolve }));
    };
    vm.runInContext(script, ctx, { filename: 'static/js/project-list.js' });
    await settle();
    assert.equal(el('status').textContent, '');
    const action = (id, selector) => {
        const card = el('projectGrid').children.find(child => child.dataset.projectId === id);
        card.querySelector(selector).click();
    };
    const request = (path, occurrence = 0) => {
        const found = requests.filter(r => r.url === `${library}/${path}`)[occurrence];
        assert.ok(found, `missing request: ${path} [${occurrence}]`);
        return found;
    };
    const respond = async (path, data, { ok = true, status, occurrence = 0 } = {}) => {
        request(path, occurrence).resolve(reply(data, ok, status));
        await settle();
    };
    return { el, request, respond, requests,
        clean: id => action(id, '.project-cleanup-preview'), history: id => action(id, '.project-versions'),
        closeClean: () => el('closeCleanupPreview').click(), closeHistory: () => el('closeVersions').click(),
        candidates: () => el('cleanupCandidateList').children.map(row => row.children[1]?.children[0]?.textContent ?? row.textContent),
        versionTitles: () => el('versionsList').children.map(row => row.children[0]?.children[0]?.textContent ?? row.textContent),
        versionAction: (index, actionIndex) => el('versionsList').children[index].children[1].children[actionIndex].click(),
    };
}

for (const succeeds of [true, false]) {
    test(`cleanup ignores a prior project's late ${succeeds ? 'preview' : 'error'}`, async () => {
        const page = await setup();
        page.clean('A');
        page.closeClean();
        page.clean('B');
        await page.respond('B/cleanup-preview', preview('B-media'));
        await page.respond('A/cleanup-preview', succeeds ? preview('A-media') : { detail: 'stale failure' }, { ok: succeeds });
        assert.equal(page.el('cleanupPreviewProject').textContent, 'Project B');
        assert.deepEqual(page.candidates(), ['B-media']);
        assert.equal(page.el('cleanupPreviewError').textContent, '');
        page.el('confirmCleanup').click();
        const post = page.request('B/cleanup-execute');
        assert.deepEqual(JSON.parse(post.options.body), {
            revision: 7, ownership_proof: 'proof-B-media', candidate_asset_ids: ['B-media'],
        });
        assert.equal(page.requests.some(r => r.url.endsWith('A/cleanup-execute')), false);
    });
}

test('reopening the same project does not revive its old preview', async () => {
    const page = await setup();
    page.clean('A');
    page.closeClean();
    page.clean('B');
    page.closeClean();
    page.clean('A');
    await page.respond('A/cleanup-preview', preview('A-current'), { occurrence: 1 });
    await page.respond('B/cleanup-preview', preview('B-stale'));
    await page.respond('A/cleanup-preview', preview('A-stale'));
    assert.deepEqual(page.candidates(), ['A-current']);
});

for (const succeeds of [true, false]) {
    test(`cleanup's late execute ${succeeds ? 'success' : 'failure'} cannot change the next preview`, async () => {
        const page = await setup();
        page.clean('A');
        await page.respond('A/cleanup-preview', preview('A-media'));
        page.el('confirmCleanup').click();
        page.closeClean();
        page.clean('B');
        await page.respond('B/cleanup-preview', preview('B-media'));
        const button = page.el('confirmCleanup');
        const before = [button.textContent, button.disabled, button.hidden];
        await page.respond('A/cleanup-execute', succeeds ? { result: { complete: true, deleted_count: 1 } } : { detail: '旧操作：重新预览' }, { ok: succeeds });
        assert.deepEqual(page.candidates(), ['B-media']);
        assert.equal(page.el('cleanupConfirmError').textContent, '');
        assert.deepEqual(before, ['projectList.cleanupConfirm', false, false]);
        assert.deepEqual([button.textContent, button.disabled, button.hidden], before);
        assert.deepEqual(page.requests.filter(r => r.options.method === 'POST').map(r => r.url), [`${library}/A/cleanup-execute`]);
    });
}

test('queued close from a prior open does not invalidate the current preview', async () => {
    const page = await setup();
    const dialog = page.el('cleanupPreviewDialog');
    dialog.close = () => { dialog.open = false; };
    page.clean('A');
    page.closeClean();
    page.clean('B');
    dialog.dispatchEvent({type: 'close'});
    await page.respond('B/cleanup-preview', preview('B-media'));
    await page.respond('A/cleanup-preview', preview('A-stale'));
    assert.deepEqual(page.candidates(), ['B-media']);
    page.el('confirmCleanup').click();
    const post = page.request('B/cleanup-execute');
    assert.equal(JSON.parse(post.options.body).ownership_proof, 'proof-B-media');
});

test('cleanup refuses a confirmation that does not match the displayed project ID', async () => {
    const page = await setup();
    page.clean('A');
    await page.respond('A/cleanup-preview', preview('A-media'));
    page.el('cleanupPreviewDialog').dataset.projectId = 'B';
    page.el('confirmCleanup').click();
    assert.equal(page.requests.some(r => r.options.method === 'POST'), false);
    assert.equal(page.el('cleanupConfirmError').textContent, 'projectList.cleanupRepreview');
});

test('version list belongs to the current project, not the response that arrives last', async () => {
    const page = await setup();
    page.history('A');
    page.closeHistory();
    page.history('B');
    await page.respond('B/versions', versions(22, 21));
    await page.respond('A/versions', versions(11));
    assert.equal(page.el('versionsProject').textContent, 'Project B');
    assert.deepEqual(page.versionTitles(), ['#22 · projectList.versionsLabelAuto', '#21 · projectList.versionsLabelAuto']);
});

test('an old compare result cannot replace the version the user chose to restore', async () => {
    const page = await setup();
    page.history('B');
    await page.respond('B/versions', versions(22, 21));
    page.versionAction(1, 0);
    page.versionAction(0, 1);
    await page.respond('B/versions/22/diff?base=current&preview_restore=1', restoreDiff(22, 'current-intent'));
    await page.respond('B/versions/21/diff?base=current', diff('stale-compare'));
    assert.match(page.el('versionsDiffList').children[0].textContent, /current-intent/);
    page.el('versionsRestore').click();
    assert.equal(page.request('B/versions/22/restore').options.method, 'POST');
});

test('a late restore-preview failure does not hide a newer confirmation', async () => {
    const page = await setup();
    page.history('B');
    await page.respond('B/versions', versions(22, 21));
    page.versionAction(1, 1);
    page.versionAction(0, 1);
    await page.respond('B/versions/22/diff?base=current&preview_restore=1', restoreDiff(22, 'newer-intent'));
    const summary = page.el('versionsDiffSummary').textContent;
    await page.respond('B/versions/21/diff?base=current&preview_restore=1', { detail: 'stale failure' }, { ok: false });
    assert.equal(page.el('versionsDiffSummary').textContent, summary);
    assert.equal(page.el('versionsRestore').hidden, false);
    page.el('versionsRestore').click();
    assert.equal(page.request('B/versions/22/restore').options.method, 'POST');
});

test('an accepted restore response cannot reset a newer version selection', async () => {
    const page = await setup();
    page.history('B');
    await page.respond('B/versions', versions(22, 21));
    page.versionAction(1, 1);
    await page.respond('B/versions/21/diff?base=current&preview_restore=1', restoreDiff(21, 'first-intent'));
    page.el('versionsRestore').click();
    page.versionAction(0, 1);
    await page.respond('B/versions/22/diff?base=current&preview_restore=1', restoreDiff(22, 'newer-intent'));
    await page.respond('B/versions/21/restore', { pre_restore_version_id: 23 });
    assert.match(page.el('versionsDiffList').children[0].textContent, /newer-intent/);
    assert.deepEqual([page.el('versionsRestore').hidden, page.el('versionsRestore').disabled, page.el('versionsRestore').textContent],
        [false, false, 'projectList.versionsRestoreConfirm']);
});

test('#561 discloses unavailable media and rejects blind replay of a stale restore preview', async () => {
    const page = await setup();
    page.history('B');
    await page.respond('B/versions', versions(22));
    const path = 'B/versions/22/diff?base=current&preview_restore=1';
    page.versionAction(0, 1);
    await page.respond(path, restoreDiff(22, 'old version', ['missing-media']));
    assert.equal(page.el('versionsRestoreMedia').children[1].children[0].textContent, 'missing-media');
    page.el('versionsRestore').click();
    assert.deepEqual(JSON.parse(page.request('B/versions/22/restore').options.body), {
        base_revision: 7, plan_token: 'plan-22',
    });
    await page.respond('B/versions/22/restore', {}, { ok: false, status: 409 });
    page.el('versionsRestore').click();
    assert.equal(page.el('versionsRestore').hidden, true);
    assert.equal(page.el('versionsRestoreError').textContent, 'projectList.versionsRestoreRepreview');
    assert.equal(page.requests.filter(r => r.options.method === 'POST').length, 1);
    page.versionAction(0, 1);
    const updated = restoreDiff(22, 'old version');
    Object.assign(updated.restore_preview, {revision: 8, plan_token: 'fresh-plan'});
    await page.respond(path, updated, { occurrence: 1 });
    assert.deepEqual(page.el('versionsRestoreMedia').children, []);
    page.el('versionsRestore').click();
    assert.deepEqual(JSON.parse(page.request('B/versions/22/restore', 1).options.body), {
        base_revision: 8, plan_token: 'fresh-plan',
    });
});
