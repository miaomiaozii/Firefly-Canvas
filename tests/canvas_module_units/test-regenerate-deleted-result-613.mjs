import assert from 'node:assert/strict';
import test from 'node:test';
import {evaluate, globalFunction} from './harness.mjs';
import {editor} from './smart-human-handlers-harness-392.mjs';

function regenerationFixture(){
    const {ctx, node} = editor([
        {id:'removed', images:[], resultDeleted:true, needsRegeneration:true, runPrompt:'saved prompt'},
        {id:'blank', images:[]},
    ]);
    const dialogs = [];
    const runs = [];
    ctx.isSmartAgentTaskNode = () => false;
    ctx.isSmartAgentNode = () => false;
    ctx.projectVideoFailure = () => null;
    ctx.smartProjectImageRecoveries = () => [];
    ctx.smartSettingsForNode = target => target.runSettings || {count:1};
    ctx.buildPromptRequestForNode = target => ({prompt:target.runPrompt});
    ctx.focusAndSelectNode = id => evaluate(ctx, `canvasState.selectedId=${JSON.stringify(id)}`);
    ctx.runGeneration = async () => runs.push(evaluate(ctx, 'selectedNode().runPrompt'));
    ctx.window.ffDialog = {ask:options => new Promise(resolve => dialogs.push({options, resolve}))};
    return {ctx, node, dialogs, runs, confirm:globalFunction(ctx, 'confirmDeletedResultRegeneration')};
}

test('#613 replaces only the deleted-result upload placeholder with an explicit action', () => {
    const {ctx, node} = regenerationFixture();
    const body = globalFunction(ctx, 'nodeBodyHtml');
    assert.match(body(node('blank'), {}), /data-upload-action="files"/);
    const removed = body(node('removed'), {});
    assert.match(removed, /smart.stateOriginalDeleted/);
    assert.match(removed, /data-regenerate-node/);
    assert.doesNotMatch(removed, /data-upload-action="files"/);
    node('removed').resultDeleted = false;
    assert.match(body(node('removed'), {}), /smart.stateRegen/);
});

test('#613 cancel does not select or dispatch; trusted approval submits exactly once', async () => {
    const {ctx, dialogs, runs, confirm} = regenerationFixture();
    evaluate(ctx, 'canvasState.selectedId="blank"');
    const pending = confirm('removed');
    await confirm('removed');
    assert.equal(dialogs.length, 1);
    assert.equal(dialogs[0].options.danger, true);
    assert.equal(dialogs[0].options.activation, 'background');
    assert.equal(dialogs[0].options.message, 'smart.regenerateNewCharge');
    assert.deepEqual(runs, []);
    dialogs[0].resolve(false);
    await pending;
    assert.equal(evaluate(ctx, 'selectedNode().id'), 'blank');
    assert.deepEqual(runs, []);
    const approved = confirm('removed');
    dialogs[1].resolve(true);
    await approved;
    assert.deepEqual(runs, ['saved prompt']);
});

test('#613 a changed draft, recovered original, or restored view invalidates charge consent', async () => {
    for(const mutate of [
        ({node}) => { node('removed').runPrompt = 'changed elsewhere'; },
        ({node}) => { node('removed').images = [{url:'/saved/original.png'}]; },
        ({ctx}) => { evaluate(ctx, 'canvas.versionRestoreRequiresReload=true'); },
    ]){
        const fixture = regenerationFixture();
        const pending = fixture.confirm('removed');
        mutate(fixture);
        fixture.dialogs[0].resolve(true);
        await pending;
        assert.deepEqual(fixture.runs, []);
    }
});
