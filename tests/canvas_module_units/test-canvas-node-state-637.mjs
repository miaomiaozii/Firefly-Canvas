import assert from 'node:assert/strict';
import test from 'node:test';
import {createCanvasContext, evaluate, globalFunction, loadModules} from './harness.mjs';
import {declarations} from './smart-human-handlers-harness-392.mjs';

// #637 E：进行中（生成中 / 排队中）的节点不再输出 charged / regen 状态。
function stateFor(){
    const {ctx} = createCanvasContext();
    loadModules(ctx, ['i18n-core.js', 'canvas-node-types.js', 'canvas-core.js', 'canvas-state.js', 'canvas-layout-utils.js', 'canvas-generation-tasks.js']);
    evaluate(ctx, declarations('smart-canvas.js'));
    const derive = globalFunction(ctx, 'deriveImageNodeState');
    return (node, items, review) => derive({node, review, retrieval:{group:{items}}}).badge;
}

test('#637 in-progress nodes never expose charged or regen', () => {
    const nodeStateFor = stateFor();
    const charged = {unverified:[{id:'t1'}]};
    assert.equal(nodeStateFor({pending:2, needsRegeneration:true}, [], charged), '');
    assert.equal(nodeStateFor({running:true, resultDeleted:true}, [], charged), '');
    assert.equal(nodeStateFor({queued:true, needsRegeneration:true}, [], charged), '');
});

test('#637 settled nodes keep the existing state precedence', () => {
    const nodeStateFor = stateFor();
    assert.equal(nodeStateFor({needsRegeneration:true}, [], null), 'regen');
    assert.equal(nodeStateFor({resultDeleted:true}, [], null), 'regen');
    assert.equal(nodeStateFor({}, [], {abandoned:true}), '');
    assert.equal(nodeStateFor({}, [], {unverified:[{id:'t1'}]}), 'charged');
    assert.equal(nodeStateFor({}, [], null), '');
});

test('#637 fetching wins over in-progress and over charged', () => {
    const nodeStateFor = stateFor();
    const fetching = [{status:'downloading', downloaded_bytes:10, total_bytes:100}];
    assert.equal(nodeStateFor({pending:1}, fetching, {unverified:[{id:'t1'}]}), 'fetch');
    assert.equal(nodeStateFor({}, [{status:'retrying'}], null), 'fetch');
    assert.equal(nodeStateFor({}, [{status:'recovering'}], null), 'fetch');
});
