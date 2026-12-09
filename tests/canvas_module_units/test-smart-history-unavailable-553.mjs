import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import test from 'node:test';
import {createCanvasContext, evaluate, HTML_SCRIPT_ORDER, loadModules} from './harness.mjs';

const html = readFileSync(new URL('../../static/smart-canvas.html', import.meta.url), 'utf8');
const i18n = readFileSync(new URL('../../static/js/i18n/smart-canvas.js', import.meta.url), 'utf8');

function page(project) {
    const {ctx, harness} = createCanvasContext({locationSearch:`?id=${project}`});
    for(const [, id] of html.matchAll(/\bid="([^"]+)"/g)) harness.element(id);
    const title = harness.element('smartTitle');
    const notices = () => title.children.filter(el => el.getAttribute('role') === 'status');
    title.querySelector = selector => title.children.find(el => `#${el.id}` === selector) || null;
    const createElement = ctx.document.createElement;
    ctx.document.createElement = tag => {
        const el = createElement(tag);
        if(tag === 'template') el.content = {querySelector:() => null};
        return el;
    };
    ctx.getComputedStyle = () => ({display:'none', getPropertyValue:() => ''});
    ctx.ResizeObserver = ctx.MutationObserver = class { observe(){} disconnect(){} };
    ctx.Image = ctx.BroadcastChannel = class {};
    ctx.CSS = {escape:value => value, supports:() => false};
    loadModules(ctx, HTML_SCRIPT_ORDER);
    evaluate(ctx, i18n);
    return {ctx, harness, notices};
}

const json = data => ({ok:true, status:200, json:async () => structuredClone(data)});

test('#553: a locked history is visible but does not become a node save payload', async () => {
    const {ctx, harness, notices} = page('p553');
    const server = {id:'p553', project_id:'p553', format:'firefly-canvas-v1', revision:10,
        title:'Locked history', nodes:[{id:'prompt', type:'smart-prompt', text:'before', x:10, y:10}],
        connections:[], history:[]};
    let locked = true;
    let patches = 0;
    ctx.fetch = async (url, options = {}) => {
        if(!options.method && url === '/api/canvases/p553'){
            return json({canvas:locked ? {...server, history_unavailable:true} : server});
        }
        if(options.method === 'GET' && url === '/api/project-library/p553/save-status'){
            return json({project_id:'p553', revision:server.revision, saved_revision:server.revision, saved:true, save_state:'saved'});
        }
        if(options.method === 'PATCH' && url === '/api/project-library/p553/canvas'){
            patches++;
            const {base_revision, mutations} = JSON.parse(options.body);
            assert.equal(base_revision, server.revision);
            assert.ok(mutations.every(mutation => !Object.hasOwn(mutation, 'history')),
                'a canvas-only PATCH must not try to replace the unreadable history with []');
            const upsert = mutations.find(mutation => mutation.op === 'upsert_node');
            assert.equal(upsert?.node?.id, 'prompt');
            assert.equal(upsert.node.text, 'after');
            server.nodes = [upsert.node];
            server.revision++;
            return json({saved:true, revision:server.revision, saved_revision:server.revision});
        }
        return json({groups:[], snapshots:[], annotations:[]});
    };
    assert.equal(await ctx.loadCanvas(), true, JSON.stringify(harness.toasts));
    const openedWith = notices().map(el => el.textContent);
    evaluate(ctx, `
        const prompt = canvasState.nodes[0];
        const action = beginSmartNodeHumanEdit([prompt], ['text'], true);
        prompt.text = 'after';
        finishSmartNodeHumanEdit(action);
        scheduleSave();
    `);
    assert.equal(await ctx.saveCanvas(), true, JSON.stringify(harness.toasts));
    assert.equal(patches, 1);
    assert.deepEqual(openedWith, ['历史暂不可用'], 'notice is already present before the first edit');
    assert.deepEqual(notices().map(el => el.textContent), openedWith, 'PATCH acknowledgement is not a healthy history read');
    assert.equal(harness.element('projectSaveMessage').textContent, '已保存');

    locked = false;
    server.history = [{id:'retained'}];
    assert.equal(await ctx.refreshSmartCanvas(), true, 'same revision can report that history is readable again');
    assert.equal(notices().length, 0);
    assert.equal(evaluate(ctx, 'canvas.history[0].id'), 'retained');

    assert.equal(ctx.applyMergedServerCanvas({...server, id:'foreign', project_id:'foreign', history_unavailable:true}), true);
    assert.equal(notices().length, 0, 'a foreign payload cannot update this project’s status');
    locked = true;
    server.history = [];
    assert.equal(await ctx.refreshSmartCanvas(), true);
    assert.deepEqual(notices().map(el => el.textContent), openedWith);
});
