import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import path from 'node:path';
import test from 'node:test';
import {evaluate, fromContext, JS_DIR, loadModules} from './harness.mjs';
import {editor} from './smart-human-handlers-harness-392.mjs';

const source = readFileSync(path.join(JS_DIR, 'smart-canvas.js'), 'utf8');
const start = source.indexOf('    const cancelledGenerationNodes = cancelledGenerationNodeIds');
const end = source.indexOf('    const tpl = document.createElement', start);
assert.ok(start >= 0 && end > start);
// Use the actual render() template without needing focus, media or layout APIs from a browser.
const nodeMarkup = `(() => { ${source.slice(start, end)} return nodeHtmlEntries; })()`;
const picture = (id = 'result') => ({asset_id:id, url:`/project-media/${id}.png`, width:1024, height:1024});
const edge = (from, to, kind = 'input') => ({from, to, kind});
const frame = {id:'main', type:'smart-group', layoutFrame:true, title:'Main <images>', x:50, y:70, w:810, h:380, items:['result','prompt']};
const result = {id:'result', type:'smart-image', x:70, y:130, w:292, h:292, images:[]};
const prompt = {id:'prompt', type:'smart-prompt', x:390, y:130, w:316, h:240, text:'Describe the product'};
const sourceCard = {id:'source', type:'smart-image', x:-300, y:130, w:250, h:250, images:[picture('source')]};

function fixture(nodes = [frame, result, prompt, sourceCard], links = []) {
    const e = editor(nodes);
    loadModules(e.ctx, ['canvas-node-ops.js','canvas-agent-tui.js']);
    evaluate(e.ctx, source.split(/\r?\n/).filter(line => /^const MEDIA_(NODE_DEFAULT_SCALE|GROUP_THUMB_BASE|GROUP_MAX_VISIBLE_ROWS) =/.test(line)).join('\n'));
    Object.assign(e.ctx, {
        File, dragState:null, loopInsertPreview:null, promptTemplatePanel:null, smartEdgeReveal:null,
        smartCascadeRuns:new Map(), smartNodeRunTokens:new Map(),
        scheduleSave(){}, smartPreviewImgHtml:img => `<img src="${img.url}">`,
    });
    evaluate(e.ctx, `canvas.connections=${JSON.stringify(links)}`);
    e.links = () => fromContext(evaluate(e.ctx, 'canvas.connections'));
    e.rect = id => fromContext(e.ctx.nodeRect(e.node(id)));
    e.html = () => Object.fromEntries(Array.from(evaluate(e.ctx, nodeMarkup), entry => [entry.node.id, entry.html]));
    return e;
}

test('ordinary groups without independent image cards retain the original sizes', () => {
    const g = {id:'main', type:'smart-group', x:50, y:70, items:[]};
    const p = {...prompt, x:90,y:420};
    const one = [picture('one')];
    const two = [...one, picture('two')];
    // #596：带 summary 行的分组高度随 SUMMARY_H 14→16 各 +2（314→316、254→256）；其余尺寸沿用 #397 合同。
    const cases = [
        ['empty legacy height', {w:420,h:220}, [], 420, 286],
        ['prompt legacy height', {w:420,h:220,items:['prompt']}, [p], 420, 286],
        ['small prompt', {w:120,h:120,items:['prompt']}, [p], 340, 130],
        ['small empty', {w:80,h:80}, [], 340, 130],
        ['single own small', {w:120,h:120,images:one}, [], 292, 316],
        ['single own large', {w:900,h:900,images:one}, [], 292, 316],
        ['own and prompt small', {w:120,h:120,images:two,items:['prompt']}, [p], 436, 256],
        ['prompt unsized', {items:['prompt']}, [p], 340, 286],
        ['own and prompt unsized', {images:two,items:['prompt']}, [p], 436, 256],
        ['two own small', {w:120,h:120,images:two}, [], 120, 120],
        ['two own unsized', {images:two}, [], 436, 256],
        ['independent legacy height', {w:420,h:220,items:['result']}, [result], 420, 286],
        ['independent small', {w:120,h:120,items:['result']}, [result], 340, 130],
    ];
    const errors = [];
    for(const [name, attrs, members, width, height] of cases){
        const e = fixture([{...g, ...attrs}, ...members]);
        const before = e.stored();
        const expected = {x:50,y:70,width,height};
        try {
            assert.deepEqual(e.rect('main'), expected);
            assertBox(e.html().main, expected);
            assert.deepEqual(e.stored(), before);
        } catch (err) { errors.push(`${name}: ${err.message}`); }
    }
    assert.deepEqual(errors, []);
});

test('Ctrl over an independent image chooses the same drop despite a following frame', () => {
    const member = {...result, images:[picture('member')]};
    const peer = {...result, id:'peer', x:250, images:[picture('peer')]};
    const target = {...sourceCard, x:800, images:[picture('target-1'),picture('target-2')]};
    for(const frameFirst of [true,false]){
        for(const chatFrame of [true,false]){
            const group = {id:'main',type:'smart-group',chatFrame,x:40,y:70,items:['result','peer']};
            const e = fixture(frameFirst ? [group, member, peer, target] : [target, group, member, peer]);
            const node = e.node('result');
            const box = e.rect('main');
            e.ctx.dragState = {ctrlGroup:true,groupIds:['result'],imageMemberships:[{cardId:node.id,frameId:'main',rect:box}]};
            node.x = 740;
            assert.ok(e.rect('main').x + e.rect('main').width > 810, 'the live frame overlaps the external card');
            const outside = e.ctx.ctrlMemberDrop(node, {x:810,y:180});
            assert.equal(outside[chatFrame ? 'connect' : 'merge']?.id, 'source');
            assert.deepEqual(fromContext(e.ctx.ctrlMemberDrop(node, {x:box.x+12,y:box.y+50})), {}, 'pointer inside the starting frame');
        }
    }
});

function assertInside(outer, inner) {
    assert.ok(inner.x >= outer.x && inner.y >= outer.y);
    assert.ok(inner.x + inner.width <= outer.x + outer.width);
    assert.ok(inner.y + inner.height <= outer.y + outer.height);
}

function assertBox(html, {x, y, width, height}) {
    assert.ok(html.includes(`style="left:${x}px;top:${y}px;width:${width}px;height:${height}px"`));
}

function curve(svg, index) {
    return svg.match(new RegExp(`conn-line" data-conn-index="${index}"[^>]* d="([^"]+)"`))?.[1];
}

test('persisted nonempty layout frame and independently rendered cards survive pending, completion and reload', () => {
    const e = fixture([frame, {...result, pending:1, _generationAspect:{w:1,h:3}}, prompt]);
    const before = {x:50,y:70,width:810,height:380};
    const resultRect = {x:70,y:130,width:292,height:292};
    const promptRect = {x:390,y:130,width:316,height:240};
    assert.deepEqual(e.rect('main'), before);
    assert.deepEqual(e.rect('result'), resultRect);
    assert.deepEqual(e.rect('prompt'), promptRect);
    assertInside(before, resultRect);
    assertInside(before, promptRect);
    const pending = e.html();
    assertBox(pending.main, before);
    assertBox(pending.result, resultRect);
    assertBox(pending.prompt, promptRect);
    assert.match(pending.result, /generation-placeholder/);
    assert.match(pending.main, /smart-layout-frame-node.*?Main &lt;images&gt;/s);
    assert.doesNotMatch(pending.main, /smart-group-action|data-resize|data-port|groupDropHint/);
    assert.doesNotMatch(pending.prompt, /smart-group-member-node|smart-group-member-grab/);
    assert.match(pending.prompt, /data-port="out"/);

    e.ctx.finalizePendingNode(e.node('result'), [picture()], {});
    const reloaded = fixture(e.stored());
    assert.equal(reloaded.node('main').layoutFrame, true);
    assert.deepEqual(fromContext(reloaded.node('main').items), frame.items);
    assert.equal(reloaded.node('main').images?.length || 0, 0);
    const complete = reloaded.html();
    assertBox(complete.main, before);
    assertBox(complete.result, resultRect);
    assertBox(complete.prompt, promptRect);
    assert.match(complete.result, /\/project-media\/result\.png/);
    assert.doesNotMatch(complete.main, /thumb-grid|smart-group-single-thumb|result\.png/);
    const small = fixture([{...frame, items:[], w:80, h:220}]);
    assertBox(small.html().main, {x:50,y:70,width:80,height:220});
});

test('a batch fits its saved card during partial writeback and completion; generation spacing skips frames', () => {
    const pending = {...result, pending:3, _batchTotal:4, _generationAspect:{w:4,h:3},
        pendingTasks:[{taskId:'task'}], images:[picture('partial')]};
    const e = fixture([frame, pending, prompt, sourceCard, {...sourceCard, id:'extra', x:950}], [edge('source','result')]);
    const rect = e.rect('result');
    const html = e.html().result;
    assert.match(html, /generation-filled-cell/);
    assert.match(html, /grid-template-columns:repeat\(2, 114px\)/);
    e.ctx.finalizeSmartPendingTask(e.node('result'), 'task', [picture('done')], 'image', 3);
    assert.deepEqual(e.rect('result'), rect);
    assert.match(e.html().result, /--thumb-w:114px;--thumb-h:86px/);
    const before = ['main','result','prompt'].map(e.rect);
    e.ctx.pushRightSideNodes(e.node('source'), 90);
    assert.deepEqual(['main','result','prompt'].map(e.rect), before);
    assert.equal(e.node('extra').x, 1040);
});

test('ordinary intra-frame edges and same-source edges to distinct cards use their original endpoints', () => {
    const links = [edge('prompt','result','flow'), edge('source','result'), edge('source','prompt')];
    const e = fixture(undefined, links);
    const svg = e.ctx.renderConnections();
    assert.match(curve(svg, 0), /^M706 250 .* 70 276$/);
    assert.match(curve(svg, 1), /^M-50 255 .* 70 276$/);
    assert.match(curve(svg, 2), /^M-50 255 .* 390 250$/);
    assert.deepEqual(e.links(), links);
});

test('upload onto a frame creates a separate card, and removing the frame retains existing cards and links', () => {
    const links = [edge('prompt','result')];
    const e = fixture(undefined, links);
    const {ctx} = e;
    ctx.undoSuppressed = false;
    const before = fromContext(e.node('main'));
    const node = ctx.appendImagesToSmartNode([picture('drop')], 'main', {point:{x:450,y:270},skipUndo:true});
    assert.equal(node.images[0].asset_id, 'drop');
    assert.deepEqual(fromContext(e.node('main')), before);
    assert.equal(e.node(node.id), node);
    ctx.deleteNode('main');
    assert.equal(e.node('main'), undefined);
    assert.ok(e.node('result') && e.node('prompt') && e.node(node.id));
    assert.deepEqual(e.links(), links);
});

test('all frame kinds supply owned then visually ordered member images', () => {
    for(const marker of [{}, {chatFrame:true}, {layoutFrame:true}, {layoutFrame:true, refFrame:true}]) {
        const {layoutFrame, ...group} = frame;
        const later = {...result, id:'later', x:130, y:420, images:[picture('later')]};
        const ready = {...result, images:[picture('first')]};
        const e = fixture([{...group, ...marker, images:[picture('owned')], items:[later.id, ready.id]}, later, ready]);
        assert.deepEqual(Array.from(e.ctx.imagesForNode(e.node('main')), item => item.asset_id), ['owned','first','later']);
    }
});

test('ordinary legacy groups render each image once and still absorb dropped images', () => {
    for(const marker of [{}, {layoutFrame:'true'}]) {
        const legacy = {...frame, ...marker, items:['result','prompt']};
        if(!Object.hasOwn(marker,'layoutFrame')) delete legacy.layoutFrame;
        const links = [edge('prompt','result'), edge('source','result')];
        const e = fixture([legacy, {...result, images:[picture()]}, prompt, sourceCard], links);
        assert.deepEqual(e.rect('main'), {x:50,y:70,width:810,height:380});
        const html = e.html();
        assert.doesNotMatch(html.main, /smart-group-thumb-grid|smart-group-single-thumb|result\.png/);
        assert.equal((html.result.match(/\/project-media\/result\.png/g) || []).length > 0, true);
        assert.match(html.main, /data-smart-group-action="arrange"/);
        assert.match(html.main, /data-resize="1"/);
        assert.match(html.prompt, /smart-group-member-node/);
        const svg = e.ctx.renderConnections();
        assert.equal(curve(svg, 0), undefined);
        assert.match(curve(svg, 1), / 70 \d+(?:\.\d+)?$/);
        assert.equal(e.ctx.addNodeToSmartGroup(e.node('main'), e.node('source')), true);
        assert.equal(e.node('source'), undefined);
        assert.equal(e.node('main').images[0].asset_id, 'source');
        assert.deepEqual(e.links(), [links[0], edge('main','result')]);
        assert.equal(e.node('main').chatFrame, marker.chatFrame);
    }
});

test('owned thumbnails and independent members have separate rendering with a read-only bounds fallback', () => {
    const {layoutFrame, w, h, ...unsized} = frame;
    const members = [{...result, x:-30, y:20, images:[picture('left')]}, {...sourceCard, x:720, y:355}];
    const owned = [picture('owned-one'), picture('owned-two')];
    for(const [hasSize, hasOwned, hasMembers] of [[true,false,true],[true,true,false],[true,true,true],[false,false,true]]){
        const group = {...unsized, ...(hasSize ? {w,h} : {}), images:hasOwned ? owned : [], items:hasMembers ? members.map(n=>n.id) : []};
        const e = fixture([group, ...(hasMembers ? members : [])]);
        const before = e.stored();
        const html = e.html();
        const occurrences = id => Object.values(html).filter(card => card.includes(`/project-media/${id}.png`)).length;
        assert.equal(occurrences('owned-one'), hasOwned ? 1 : 0);
        assert.equal(occurrences('owned-two'), hasOwned ? 1 : 0);
        assert.equal(occurrences('left'), hasMembers ? 1 : 0);
        assert.equal(occurrences('source'), hasMembers ? 1 : 0);
        assert.equal(html.main.includes('smart-group-thumb-grid'), hasOwned);
        if(hasSize) assertBox(html.main, {x:50,y:70,width:w,height:h});
        else {
            const box = e.rect('main');
            assertBox(html.main, box);
            members.forEach(node=>assertInside(box,e.rect(node.id)));
        }
        assert.deepEqual(e.stored(), before);
    }
});

test('chat frames keep owned thumbnails but never absorb or merge independently saved cards', () => {
    for(const marker of [{chatFrame:true}, {chatFrame:true, layoutFrame:true}]) {
        const {layoutFrame, ...chat} = {...frame, ...marker};
        if(Object.hasOwn(marker, 'layoutFrame')) chat.layoutFrame = layoutFrame;
        const ordinary = {...frame, id:'ordinary', layoutFrame:false, items:[]};
        const links = [edge('prompt','result'), edge('source','result')];
        const e = fixture([{...chat, images:[picture('owned')]}, {...result, images:[picture()]}, prompt, sourceCard, ordinary], links);
        const group = e.node('main'), source = e.node('source'), member = e.node('result');
        const before = e.stored();
        assert.match(e.html().main, /owned\.png/);
        assert.doesNotMatch(e.html().main, /result\.png/);
        assert.match(e.html().main, /data-smart-group-action="preview"/);
        assert.equal(e.ctx.addNodeToSmartGroup(group, source), false);
        assert.equal(e.ctx.addDraggedNodesToSmartGroup([source], group), false);
        assert.equal(e.ctx.addNodeToSmartGroup(e.node('ordinary'), group), false);
        assert.equal(e.ctx.addNodeToSmartGroup(e.node('ordinary'), member), false);
        assert.equal(e.ctx.mergeImageNodesIntoGroup(group.id, source.id), false);
        e.ctx.runSmartGroupToolbarAction(group.id, 'arrange');
        assert.deepEqual(e.stored(), before);
        assert.deepEqual(e.links(), links);
        group.images = [];
        assert.doesNotMatch(e.html().main, /smart-group-single-thumb|smart-group-thumb-grid/);
        e.ctx.undoSuppressed = false;
        const incoming = e.ctx.appendImagesToSmartNode([picture('drop')], group.id, {skipUndo:true});
        assert.equal(e.node(incoming.id), incoming);
        assert.equal(incoming.images[0].asset_id, 'drop');
        assert.deepEqual(fromContext(group.items), chat.items);
        assert.equal(group.images.length, 0);
        assert.deepEqual(e.links(), links);
    }
});

test('layout frame and cards can be moved without nesting, absorbing, rearranging or changing links', () => {
    const ready = {...result, images:[picture()]};
    const legacy = {id:'legacy', type:'smart-group', x:1000,y:0,w:400,h:400,items:[],images:[picture('legacy')]};
    const links = [edge('prompt','result','flow'), edge('source','result')];
    const e = fixture([frame, ready, prompt, sourceCard, legacy], links);
    const {ctx} = e;
    const f = e.node('main'), r = e.node('result'), p = e.node('prompt'), old = e.node('legacy'), s = e.node('source');
    assert.deepEqual(fromContext(ctx.smartNodeDragIds(f, ['main'])), ['main','result','prompt']);
    assert.deepEqual(fromContext(ctx.smartNodeDragIds(s, ['source','main','prompt'])), ['source','main','prompt','result']);
    assert.deepEqual(fromContext(ctx.smartNodeDragIds(r, ['result'])), ['result']);
    ctx.translateSmartNodeWithMembers(f, 30, 20);
    assert.deepEqual([f.x,f.y,r.x,r.y,p.x,p.y], [80,90,100,150,420,150]);
    r.x = 1060; // A user can still move a card normally, including past the frame boundary.
    s.x = 120; // An unrelated card can overlap the frame without joining it.
    const before = e.stored();
    assert.equal(ctx.smartGroupTargetForDraggedNode(r), null);
    assert.equal(ctx.smartGroupTargetForDraggedNode(s), null);
    assert.equal(ctx.pruneSmartGroupMembershipsForNode(r), false);
    assert.equal(ctx.addNodeToSmartGroup(f, s), false);
    assert.equal(ctx.addNodeToSmartGroup(f, old), false);
    assert.equal(ctx.addNodeToSmartGroup(old, f), false);
    assert.equal(ctx.addNodeToSmartGroup(old, r), false);
    assert.equal(ctx.addDraggedNodesToSmartGroup([s,r], old), false);
    assert.equal(ctx.mergeImageNodesIntoGroup(s.id, r.id), false);
    assert.equal(ctx.arrangeSmartGroupMembers(f), false);
    ctx.runSmartGroupToolbarAction(f.id, 'arrange');
    assert.equal(ctx.rejectSmartHumanCopy([f]), true);
    assert.equal(ctx.rejectSmartHumanCopy([r,p]), false);
    assert.equal(ctx.isSmartRunnableNode(f), false);
    assert.equal(ctx.connectInputNode(f.id, s.id), false);
    assert.equal(ctx.connectInputNode(s.id, f.id), false);
    assert.equal(ctx.toggleGroupRefFrame(f.id), false);
    assert.equal(f.refFrame, undefined);
    assert.deepEqual(e.stored(), before);
    assert.deepEqual(e.links(), links);
});

test('only an existing reference flag may be cleared from a layout frame', () => {
    const e = fixture([{...frame, refFrame:true}, result, prompt]);
    const f = e.node('main');
    assert.equal(e.ctx.isSmartLayoutFrame(f), true);
    assert.equal(e.ctx.toggleGroupRefFrame(f.id), true);
    assert.equal(e.ctx.isSmartLayoutFrame(f), true);
    assert.equal(f.refFrame, false);
    assert.equal(e.ctx.toggleGroupRefFrame(f.id), false);
    assert.deepEqual(fromContext(f.items), frame.items);
});
