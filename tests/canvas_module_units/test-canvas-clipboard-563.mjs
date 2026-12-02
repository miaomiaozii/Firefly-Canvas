import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import path from 'node:path';
import test from 'node:test';
import {evaluate, JS_DIR} from './harness.mjs';
import {editor} from './smart-human-handlers-harness-392.mjs';

const source = readFileSync(path.join(JS_DIR, 'smart-canvas.js'), 'utf8');
const pasteListener = source.match(/^window\.addEventListener\('paste',[\s\S]*?(?=^window\.addEventListener\('keydown',)/m)[0];

function fixture(writeText = async () => {}) {
    const {ctx, harness} = editor([{id:'a', type:'smart-image', x:0, y:0, title:'private-node-title', images:[]}]);
    const written = [];
    const uploads = [];
    let paste;
    let nodePastes = 0;
    Object.assign(ctx, {nodeClipboard:null,
        pasteAssetsFromInbox:() => false,
        handleFiles:files => uploads.push(Array.from(files, file => file.name)),
    });
    ctx.window.addEventListener = (type, listener) => { if(type === 'paste') paste = listener; };
    ctx.navigator.clipboard = {async writeText(text) { written.push(text); return writeText(text); }};
    evaluate(ctx, 'canvasState.selectedId="a";');
    // Preserve the real copy and native paste listener; isolate their two downstream mutators.
    ctx.pasteNodes = () => { nodePastes++; };
    evaluate(ctx, source.match(/^const NODE_CLIPBOARD_FALLBACK_MS = \d+;/m)[0] + '\n' + pasteListener);
    const invoke = ({text='', files=[], types=text ? ['text/plain'] : [], items=[], target=null}={}) => {
        let prevented = false;
        paste({target, clipboardData:{files, types, items, getData:kind => kind === 'text/plain' ? text : ''},
            preventDefault() { prevented = true; }});
        return prevented;
    };
    return {ctx, harness, written, uploads, invoke, count:() => nodePastes};
}

test('#563: copy writes only an opaque token and the current tab honors only its own token', async () => {
    const f = fixture();
    await f.ctx.copySelectedNodes();
    assert.equal(f.written.length, 1);
    assert.ok(f.written[0]);
    assert.doesNotMatch(f.written[0], /private-node-title|"nodes"/);
    assert.equal(f.invoke({text:'external note'}), false);
    assert.equal(f.count(), 0);
    const other = fixture();
    await other.ctx.copySelectedNodes();
    assert.notEqual(other.written[0], f.written[0]);
    assert.equal(other.invoke({text:f.written[0]}), false);
    assert.equal(other.count(), 0);
    assert.equal(f.invoke({text:f.written[0]}), true);
    assert.equal(f.count(), 1);
});

for (const denied of [false, true]) {
    test(`#563: external clipboard files win even after a node copy (denied=${denied})`, async () => {
        const f = fixture(denied ? async () => { throw Error('clipboard denied'); } : undefined);
        await f.ctx.copySelectedNodes();
        const file = {type:'image/png', name:'external.png'};
        assert.equal(f.invoke({files:[file], types:['Files']}), true);
        assert.deepEqual(f.uploads, [['external.png']]);
        assert.equal(f.count(), 0);
        f.invoke({text:f.written[0], files:[file], types:['Files', 'text/plain']});
        assert.deepEqual(f.uploads, [['external.png'], ['external.png']]);
        assert.equal(f.count(), 0);
    });
}

test('#563: failed write can use one recent, empty native paste but never populated or old data', async () => {
    const f = fixture(async () => { throw Error('clipboard denied'); });
    await f.ctx.copySelectedNodes();
    assert.equal(f.invoke({text:'other'}), false);
    assert.equal(f.count(), 0);
    await f.ctx.copySelectedNodes();
    assert.equal(f.invoke({types:['text/html']}), false);
    await f.ctx.copySelectedNodes();
    assert.equal(f.invoke({files:[{type:'application/pdf',name:'manual.pdf'}],types:['Files']}), false);
    assert.equal(f.count(), 0);
    await f.ctx.copySelectedNodes();
    assert.equal(f.invoke({types:['text/plain']}), true);
    assert.equal(f.invoke(), false);
    assert.equal(f.count(), 1);
    await f.ctx.copySelectedNodes();
    evaluate(f.ctx, 'Date.now=()=>60000;');
    assert.equal(f.invoke(), false);
    assert.equal(f.count(), 1);
});

test('#563: permission denial is not inferred from a write still in flight', async () => {
    let fail;
    const f = fixture(() => new Promise((_, reject) => { fail = reject; }));
    const copy = f.ctx.copySelectedNodes();
    assert.equal(f.invoke(), false);
    fail?.(Error('clipboard denied'));
    await copy;
    assert.equal(f.invoke(), true);
    assert.equal(f.count(), 1);
});

test('#563: a file item still takes precedence when the native file list is empty', async () => {
    const f = fixture(async () => { throw Error('clipboard denied'); });
    await f.ctx.copySelectedNodes();
    const file={type:'image/png',name:'from-item.png'};
    assert.equal(f.invoke({items:[{kind:'file',getAsFile:() => file}]}), true);
    assert.deepEqual(f.uploads, [['from-item.png']]);
    assert.equal(f.invoke(), false);
    assert.equal(f.count(), 0);
});

test('#563: an in-memory copy belongs only to its project', async () => {
    const f = fixture();
    await f.ctx.copySelectedNodes();
    evaluate(f.ctx, 'canvas.project_id="another-project";');
    assert.equal(f.invoke({text:f.written[0]}), false);
    assert.equal(f.count(), 0);
});

test('#563: copying nothing or typing in an editor does not intercept the clipboard', async () => {
    const f = fixture();
    await f.ctx.copySelectedNodes();
    const input = f.harness.makeElement('input');
    input.closest = selector => selector.split(',').map(value => value.trim()).includes('input') ? input : null;
    assert.equal(f.invoke({target:input, text:f.written[0] || 'anything'}), false);
    evaluate(f.ctx, 'canvasState.selectedId="";');
    await f.ctx.copySelectedNodes();
    assert.equal(f.written.length, 1);
    assert.equal(f.count(), 0);
});
