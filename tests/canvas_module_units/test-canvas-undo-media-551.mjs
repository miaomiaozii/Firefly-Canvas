import assert from 'node:assert/strict';
import test from 'node:test';
import {evaluate, fromContext} from './harness.mjs';
import {editor} from './smart-human-handlers-harness-392.mjs';

function deletion(otherMedia = []) {
    const h = editor([{id:'photo', type:'smart-image', images:[{asset_id:'original', name:'photo.png', kind:'image'}]}]);
    evaluate(h.ctx, `canvasState.projectMediaLibrary = {projectId:'unit-392', loaded:true, items:${JSON.stringify(otherMedia)}}`);
    h.ctx.pushUndo();
    evaluate(h.ctx, 'canvasState.nodes = []; canvas.nodes = canvasState.nodes;');
    h.ctx.finalizePendingCanvasUndo();
    return h;
}

for(const otherMedia of [[], [{asset_id:'other'}]]) {
    test(`#551 restores archived images before upserting a deleted node (catalog ${otherMedia.length})`, async () => {
        const h = deletion(otherMedia);
        const calls = [];
        let items = otherMedia;
        const canvas = {id:'canvas-392', project_id:'unit-392', revision:2, nodes:[], connections:[]};
        h.ctx.fetch = async (url, options) => {
            calls.push([url, options?.method || 'GET', options?.body && JSON.parse(options.body)]);
            if(url.endsWith('/media/restore')) {
                items = [...items, {asset_id:'original'}];
                return {ok:true, status:200, json:async () => ({canvas:{...canvas, revision:3}, restored:'original'})};
            }
            if(url.endsWith('/trash/media')) return {ok:true, status:200, json:async () => ({items:[{asset_id:'original', reason:'node-delete'}]})};
            if(url.endsWith('/media')) return {ok:true, status:200, json:async () => ({items})};
            return {ok:true, status:200, json:async () => ({canvas})};
        };
        await h.ctx.performUndo();
        assert.deepEqual(calls.filter(([,method]) => method === 'POST'), [
            ['/api/project-library/unit-392/trash/media/restore', 'POST', {asset_id:'original', base_revision:2}],
        ]);
        assert.equal(h.node().images[0].asset_id, 'original');
        assert.equal(h.node().images[0].url, '/api/project-library/unit-392/media/original');
    });
}

test('#551 represents purged media without emitting its invalid reference or reporting a full undo', async () => {
    const h = deletion();
    h.ctx.fetch = async url => {
        if(url.endsWith('/media/restore')) return {ok:false, status:404, json:async () => ({detail:'missing'})};
        if(url.endsWith('/media')) return {ok:true, json:async () => ({items:[]})};
        return {ok:true, json:async () => ({canvas:{id:'canvas-392', project_id:'unit-392', revision:2, nodes:[], connections:[]}})};
    };
    await h.ctx.performUndo();
    assert.deepEqual(fromContext(h.node().images), []);
    assert.deepEqual(fromContext(h.node().unavailableUndoMedia), ['photo.png']);
    assert.ok(h.harness.toasts.includes('smart.undoMediaUnavailable'));
    assert.ok(!h.harness.toasts.includes('smart.toastUndone'));
});

test('#551 undo before saving Delete does not wait for a catalog request', async () => {
    const h = deletion([{asset_id:'original'}]);
    h.ctx.smartCanvasServerShadow = {id:'unit-392', project_id:'unit-392', revision:1,
        nodes:[{id:'photo', images:[{asset_id:'original'}]}]};
    let requests = 0;
    h.ctx.fetch = () => { requests++; throw Error('unexpected recovery request'); };
    const undoing = h.ctx.performUndo();
    assert.equal(h.node().images[0].url, '/api/project-library/unit-392/media/original');
    await undoing;
    assert.equal(requests, 0);
});

test('#551 waits for the dispatched archive before reading the authoritative catalog', async () => {
    const h = deletion();
    let finishArchive;
    const archive = new Promise(resolve => { finishArchive = resolve; });
    h.ctx.archiveProjectMediaAsset = () => archive;
    h.ctx.removeProjectMediaFromCache = () => {};
    h.ctx.assetLibraryIsProject = () => false;
    h.ctx.refreshSmartProjectMediaTrashButton = () => {};
    const pendingArchive = h.ctx.cascadeArchiveDeletedMedia([{asset_id:'original'}]);
    const requested = [];
    let restored = false;
    const canvas = {id:'canvas-392', project_id:'unit-392', revision:2, nodes:[], connections:[]};
    h.ctx.fetch = async (url, options) => {
        requested.push(url);
        if(options?.method === 'POST') {
            restored = true;
            return {ok:true, json:async () => ({canvas:{...canvas, revision:3}, restored:'original'})};
        }
        if(url.endsWith('/trash/media')) return {ok:true, json:async () => ({items:[{asset_id:'original', reason:'node-delete'}]})};
        if(url.endsWith('/media')) return {ok:true, json:async () => ({items:restored ? [{asset_id:'original'}] : []})};
        return {ok:true, json:async () => ({canvas})};
    };
    const undoing = h.ctx.performUndo();
    await Promise.resolve();
    assert.deepEqual(requested, []);
    finishArchive({ok:true});
    await Promise.all([pendingArchive, undoing]);
    assert.equal(h.node().images[0].asset_id, 'original');
});

test('#551 a failed catalog fetch preserves the original undo and does not imply an empty library', async () => {
    const h = deletion();
    h.ctx.fetch = async () => ({ok:false, status:503});
    await h.ctx.performUndo();
    assert.equal(evaluate(h.ctx, 'undoStack.length'), 1);
    assert.equal(evaluate(h.ctx, 'redoStack.length'), 0);
    assert.equal(evaluate(h.ctx, 'canvasState.nodes.length'), 0);
    assert.ok(h.harness.toasts.includes('smart.undoMediaCheckFailed'));
});
