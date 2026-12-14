import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import test from 'node:test';
import {createCanvasContext, evaluate, fromContext, HTML_SCRIPT_ORDER, loadModules} from './harness.mjs';

async function start(previous, count, neighbors = []){
    const {ctx, harness} = createCanvasContext();
    const html = readFileSync(new URL('../../static/smart-canvas.html', import.meta.url), 'utf8');
    for(const [, tag, id] of html.matchAll(/<(\w+)[^>]*?\bid="([\w-]+)"/g)) harness.element(id, tag);
    loadModules(ctx, HTML_SCRIPT_ORDER);
    const images = Array.from({length:previous}, (_, i) => ({url:'/old-' + i + '.png', kind:'image', width:1024, height:1024}));
    const node = {id:'R', type:'smart-image', x:120, y:80, images, _batchTotal:previous,
        runSettings:{engine:'api', apiKind:'image', provider_id:'offline', model:'test', ratio:'square', count}};
    Object.assign(node, ctx.pendingBoxSize(previous, {node}));
    const poolImages = neighbors.find(n => n.historyFor === node.id)?.images || [];
    ctx.seed = [node, ...neighbors];
    evaluate(ctx, `canvas = {history:[]}; canvasState.nodes = seed; canvasState.selectedId = 'R';
        apiProviders = [{id:'offline', name:'Offline', image_models:['test']}];`);
    const before = ctx.nodeRect(node);
    const rendered = new Error('first pending render');
    ctx.prepareGenerationRequest = async () => ({prompt:'test', refs:[]});
    ctx.render = () => {throw rendered;};
    await assert.rejects(ctx.submitGeneration(node, ctx.smartSettingsForNode(node), false), rendered);
    assert.equal(node.pending, count);
    const pool = ctx.historyGroupForNode(node);
    assert.deepEqual(fromContext(pool.images.map(image => image.url)), [...images, ...poolImages].map(image => image.url));
    assert.deepEqual(fromContext(node.images), []);
    return {before, source:ctx.nodeRect(node), old:ctx.nodeRect(pool)};
}

for(const [name, position, expected] of [
    ['automatic', {x:492, y:80}, 636],
    ['dragged', {x:492, y:80, positionUpdatedAt:1234}, 492],
    ['left', {x:-500, y:80}, -500],
    ['below', {x:492, y:520}, 492],
]){
    test(`#777 existing ${name} pool`, async () => {
        const pool = {id:'P', type:'smart-image', historyFor:'R', images:[{url:'/earlier.png'}], ...position};
        const {old} = await start(1, 2, [pool]);
        assert.deepEqual([old.x, old.y], [expected, position.y]);
    });
}

test('#777 a layout frame owns an existing pool even at the default anchor', async () => {
    const pool = {id:'P', type:'smart-image', historyFor:'R', images:[], x:492, y:80};
    const frame = {id:'F', type:'smart-group', layoutFrame:true, items:['P'], x:460, y:40, w:400, h:400};
    await start(1, 2, [pool, frame]);
    assert.deepEqual([pool.x, pool.y], [492, 80]);
});

test('#777 avoid an occupied right column without moving its occupant', async () => {
    const neighbor = {id:'N', type:'smart-image', x:650, y:80, w:200, h:200, images:[{url:'/fixed.png'}]};
    const {old} = await start(1, 2, [neighbor]);
    assert.deepEqual([neighbor.x, neighbor.y], [650, 80]);
    assert.equal(old.x, 650 + 200 + 40);
});

for(const [previous, count] of [[1,2], [2,1], [1,1]]){
    test(`#777 pending ${previous} → ${count} puts old images beyond the final right edge`, async () => {
        const {before, source, old} = await start(previous, count);
        const gap = old.x - source.x - source.width;
        assert.ok(gap >= 0, JSON.stringify({before, source, old, gap}));
        assert.equal(gap, 80, JSON.stringify({before, source, old, gap}));
        assert.equal(old.y, source.y);
    });
}
