import assert from 'node:assert/strict';
import test from 'node:test';
import {createCanvasContext, evaluate, globalFunction, loadModules} from './harness.mjs';
import {declarations} from './smart-human-handlers-harness-392.mjs';

// #637 E：进行中（生成中 / 排队中）的节点不再输出 charged / regen 状态。
function stateFor(){
    const {ctx} = createCanvasContext();
    loadModules(ctx, ['i18n-core.js', 'canvas-node-types.js', 'canvas-core.js', 'canvas-state.js', 'canvas-layout-utils.js', 'canvas-generation-tasks.js']);
    evaluate(ctx, declarations('smart-canvas.js'));
    return globalFunction(ctx, 'nodeStateFor');
}

test('#637 in-progress nodes never expose charged or regen', () => {
    const nodeStateFor = stateFor();
    const charged = {unverified:[{id:'t1'}]};
    assert.equal(nodeStateFor({pending:2, needsRegeneration:true}, [], charged, true), '');
    assert.equal(nodeStateFor({running:true, resultDeleted:true}, [], charged, true), '');
    assert.equal(nodeStateFor({queued:true, needsRegeneration:true}, [], charged, true), '');
});

test('#637 settled nodes keep the existing state precedence', () => {
    const nodeStateFor = stateFor();
    assert.equal(nodeStateFor({needsRegeneration:true}, [], null, false), 'regen');
    assert.equal(nodeStateFor({resultDeleted:true}, [], null, false), 'regen');
    assert.equal(nodeStateFor({}, [], {abandoned:true}, false), 'charged');
    assert.equal(nodeStateFor({}, [], {unverified:[{id:'t1'}]}, false), 'charged');
    assert.equal(nodeStateFor({}, [], null, false), '');
});

test('#637 fetching wins over in-progress and over charged', () => {
    const nodeStateFor = stateFor();
    const fetching = [{status:'downloading', downloaded_bytes:10, total_bytes:100}];
    assert.equal(nodeStateFor({pending:1}, fetching, {unverified:[{id:'t1'}]}, true), 'fetch');
    assert.equal(nodeStateFor({}, [{status:'retrying'}], null, false), 'fetch');
    assert.equal(nodeStateFor({}, [{status:'recovering'}], null, false), 'fetch');
});
