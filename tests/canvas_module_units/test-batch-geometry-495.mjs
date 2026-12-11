import assert from 'node:assert/strict';
import test from 'node:test';
import {spawnSync} from 'node:child_process';
import {readFileSync} from 'node:fs';
import path from 'node:path';
import vm from 'node:vm';
import {evaluate, fromContext, JS_DIR, loadModules, ROOT} from './harness.mjs';
import {editor} from './smart-human-handlers-harness-392.mjs';

const source = readFileSync(path.join(JS_DIR, 'smart-canvas.js'), 'utf8');
const image = i => ({url:`/offline/${i}.png`, width:1024, height:768});
function fixture(nodes = []) {
    const e = editor(nodes);
    loadModules(e.ctx, ['canvas-node-ops.js','canvas-agent-tui.js']);
    evaluate(e.ctx, source.split(/\r?\n/).filter(line => /^const MEDIA_(NODE_DEFAULT_SCALE|GROUP_THUMB_BASE|GROUP_MAX_VISIBLE_ROWS) =/.test(line)).join('\n'));
    return e;
}
const dimensions = [[2,2,1,436],[4,2,2,436],[6,3,2,640],[8,4,2,844]];

test('#710 original deletion compacts the canvas body and bounds, including after reload and undo', () => {
    const run = spawnSync('python', ['-B', 'tests/history_delete_431_fixture.py', '--batch-delete'], {cwd:ROOT, encoding:'utf8'});
    assert.equal(run.status, 0, run.stderr);
    const snapshots = JSON.parse(run.stdout);
    const view = (data, id) => {
        const e = fixture();
        Object.assign(e.ctx,{smartNodeRunTokens:new Map(),smartRunTokens:new Map(),smartGenerationNodeRevisions:new Map(),smartHistoryModal:null,smartTitleText:null,resumeSmartPendingTasks(){}});
        e.ctx.applyMergedServerCanvas(data);
        const node = e.node(id), layout = e.ctx.imageLayout(node.images, 1, node);
        const html = e.ctx.nodeBodyHtml(node, layout);
        return {ids:fromContext(node.images.map(img => img.output_id)),
            cells:(html.match(/class="(?:thumb-item|thumb-empty-slot|image-wrap)\b/g)||[]).length,
            bounds:[layout.width,layout.height], origin:[node.x,node.y]};
    };
    for(const count of [2, 5]) {
        const {before, deleted, cold, restored} = snapshots[count];
        const full = view(before, 'batch'), trimmed = view(deleted, 'batch');
        assert.equal(full.cells, count);
        assert.deepEqual(trimmed.ids, full.ids.slice(1), 'read the actual surviving occurrences');
        assert.deepEqual(deleted.history[0].outputs.map(img => img.output_id), trimmed.ids);
        assert.equal(trimmed.cells, count - 1, `canvas should contain exactly ${count - 1} output cells`);
        assert.deepEqual(trimmed.origin, full.origin);
        if(count === 2) assert.deepEqual(trimmed.bounds, view(before, 'single').bounds);
        else assert.ok(trimmed.bounds[0] < full.bounds[0], 'five-to-four should lose one column');
        assert.deepEqual(view(cold, 'batch'), trimmed);
        assert.deepEqual(view(restored, 'batch'), full);
    }
});
function oldApi() {
    const root = process.env.FIREFLY_495_EVIDENCE;
    const ctx = vm.createContext({});
    const before = root ? path.join(root, 'before/canvas-layout-utils.js') : new URL('../fixtures/canvas-layout-495-before.js', import.meta.url);
    vm.runInContext(readFileSync(before, 'utf8'), ctx);
    return code => fromContext(vm.runInContext(code, ctx));
}

test('2/4/6/8 exact old/new bounds and unchanged columns, summary and status bar', () => {
    const e = fixture(), old = oldApi();
    for(const [count,cols,rows,width] of dimensions) {
        const previous = old(`getBatchThumbGridSize(${count})`);
        assert.deepEqual([previous.cols,previous.rows,previous.boxW,previous.boxH], [cols,rows,cols*136+(cols-1)*9+32,rows*102+(rows-1)*9+54]);
        const grid = fromContext(e.ctx.getBatchThumbGridSize(count));
        assert.deepEqual([grid.cols,grid.rows,grid.boxW,grid.boxH], [cols,rows,width,rows*144+(rows-1)*12+64]);
        const node = {id:'batch',type:'smart-image',_batchTotal:count,pending:count,images:[]};
        const pending = e.ctx.imageLayout([],1,node);
        const box = e.ctx.pendingBoxSize(count,{node});
        assert.deepEqual([pending.width,pending.height,box.w,box.h], [width,grid.gridH+128,width,grid.gridH+128]);
        const complete = e.ctx.imageLayout(Array.from({length:count},(_,i)=>image(i)),1,{...node,pending:0});
        assert.deepEqual([complete.width,complete.height,complete.thumb], [width,grid.gridH+80,192]);
    }
    assert.deepEqual(fromContext(evaluate(e.ctx,'[SMART_GROUP_LAYOUT.SUMMARY_H,SMART_GROUP_LAYOUT.SUMMARY_GAP,BATCH_STATUSBAR_H]')), [16,8,48]);
});

test('saved batch rows use their 12px gap while ordinary grids retain 8px', () => {
    const e = fixture();
    for(const [count,cols,rows] of dimensions.filter(([count]) => count > 2)) {
        const images = Array.from({length:count}, (_, i) => image(i));
        assert.equal(e.ctx.mediaGroupGridHeight(images,cols,rows,192,12),300);
        assert.equal(e.ctx.mediaGroupGridHeight(images,cols,rows,192),296);
    }
    assert.match(source,/mediaGroupGridHeight\(refs\.map\(ref => ref\.item\), grid\.cols, visibleRows, BATCH_THUMB\.WIDTH, BATCH_THUMB\.GAP\)/);
});

test('upgrade only both exact old dimensions for same count; retain every coordinate and neighbor', () => {
    const old = oldApi();
    for(const [count] of dimensions) for(const pending of [0,count]) {
        const grid = old(`getBatchThumbGridSize(${count})`);
        const w = grid.boxW, h = grid.gridH+64+(pending?48:0);
        const base = {type:'smart-image',x:123,y:-456,_batchTotal:count,pending,images:pending?[]:Array.from({length:count},(_,i)=>image(i))};
        const e = fixture([{...base,id:'auto',w,h},{...base,id:'manual-w',w:w+1,h},{...base,id:'manual-h',w,h:h+1}, {id:'neighbor',type:'smart-prompt',x:444,y:22,w:316,h:240}]);
        const before = e.stored();
        assert.equal(e.ctx.migrateSmartBatchSizes(),true);
        assert.equal(e.ctx.migrateSmartBatchSizes(),false);
        const upgraded = e.node('auto');
        assert.equal(upgraded.w,e.ctx.getBatchThumbGridSize(count).boxW);
        assert.equal(upgraded.h,e.ctx.getBatchThumbGridSize(count).gridH+80+(pending?48:0));
        assert.deepEqual(e.stored().map(n=>[n.id,n.x,n.y]),before.map(n=>[n.id,n.x,n.y]));
        assert.deepEqual(e.stored().slice(1),before.slice(1));
        for(const id of ['manual-w','manual-h']) {
            const n = e.node(id), layout=e.ctx.imageLayout(n.images,1,n);
            if(pending){
                // 生成中几何锁定为提交时的批量框，保留存储尺寸，不受「只缩不放」影响。
                assert.deepEqual([layout.width,layout.height],[n.w,n.h]);
                continue;
            }
            // 用户 2026-12-07 裁定（#637 C 做法 2）：来源不明的旧框只缩不放——宽高都不超过原尺寸，
            // 内容按自然比例缩进框内并至少收掉一边；存储尺寸、坐标与邻居都不改（见上面的 stored 断言）。
            assert.ok(layout.width <= n.w && layout.height <= n.h, `${id} 不得放大: ${layout.width}x${layout.height} > ${n.w}x${n.h}`);
            assert.ok(layout.width < n.w || layout.height < n.h, `${id} 应按自然比例收掉一边`);
            const contentW = layout.colWidths.reduce((sum, width) => sum + width, 0) + (layout.cols - 1) * layout.batchGap + 40;
            assert.ok(contentW <= layout.width && layout.gridHeight + 80 <= layout.height, `${id} 内容必须落在框内: ${contentW}x${layout.gridHeight + 80} > ${layout.width}x${layout.height}`);
        }
    }
});

test('single and ungrouped geometry/caps match the actual pre-change implementation', () => {
    const e = fixture(),old=oldApi();
    // #596：groupBoxH 含 summary 行（SUMMARY_H 14→16），其余几何必须与 #495 之前逐字段一致。
    const withoutSummary = size => { const {groupBoxH, ...rest} = size; return rest; };
    const sameExceptSummary = (current, previous) => {
        assert.equal(current.groupBoxH, previous.groupBoxH + 2);
        assert.deepEqual(withoutSummary(current), withoutSummary(previous));
    };
    for(const aspect of [{w:4,h:3},{w:1,h:10},{w:16,h:9},{w:3,h:4}]) {
        sameExceptSummary(fromContext(e.ctx.getSingleImageLayoutSize(aspect)), old(`getSingleImageLayoutSize(${JSON.stringify(aspect)})`));
        assert.deepEqual(fromContext(e.ctx.getUngroupedImageSize(aspect)),old(`getUngroupedImageSize(${JSON.stringify(aspect)})`));
        sameExceptSummary(fromContext(e.ctx.getSingleImageLayoutSize(aspect,640)), old(`getSingleImageLayoutSize(${JSON.stringify(aspect)},640)`));
    }
});

test('placeholder, filled and missing result slots use identical 192x144 cells and resize gap', () => {
    const e=fixture();
    for(const [count] of dimensions) {
        const n={id:'batch',type:'smart-image',_batchTotal:count,pending:count,images:[image(0),image(1)]};
        const layout=e.ctx.imageLayout(n.images,1,n);
        const pending=e.ctx.generationPlaceholderHtml(layout,count,false,{},n.images,[],null,n.id);
        assert.match(pending,/repeat\(\d, 192px\)/);
        assert.match(pending,/repeat\(\d, 144px\)/);
        assert.match(pending,/gap:12px/);
        assert.match(pending,/generation-filled-cell/);
        const partial={...n,pending:0,images:[image(0)]};
        const partialLayout=e.ctx.imageLayout(partial.images,1,partial);
        assert.equal(partialLayout.width,e.ctx.getBatchThumbGridSize(count).boxW);
        const partialHtml=e.ctx.nodeBodyHtml(partial,partialLayout);
        assert.equal((partialHtml.match(/thumb-empty-slot/g)||[]).length,count-1);
        assert.match(partialHtml,/--thumb-w:192px;--thumb-h:144px/);
        if(count>2) {
            const done=e.ctx.nodeBodyHtml({...n,pending:0},layout);
            assert.equal((done.match(/thumb-empty-slot/g)||[]).length,count-2);
            assert.match(done,/--thumb-w:192px;--thumb-h:144px/);
        }
    }
    const text=readFileSync(path.join(JS_DIR,'canvas-node-ops.js'),'utf8');
    assert.match(text,/loadingGrid.style.gap = `\$\{layout.batchGap \?\? BATCH_THUMB.GAP\}px`/);
});

const partialTask = 'project_img_partial_geometry';
function partialFixture(width, height, nodeFields = {}, owners = []) {
    const first = {...image(1), width, height, output_id:'original', candidate_index:1};
    const second = {...image(0), width:height, height:width, output_id:'retry', candidate_index:0};
    const original = {task_id:partialTask, id:partialTask, type:'online-image', status:'partial_failed',
        result_node_id:'card', request_payload:{n:2}, retry_missing_count:1, outputs:[first], candidate_outcomes:[
            {candidate_index:0,status:'not_sent',possible_charge:false,retry_eligible:true,output_ids:[]},
            {candidate_index:1,status:'succeeded',output_ids:['original']}
        ]};
    const child = {id:'project_img_child', type:'online-image', status:'succeeded', result_node_id:'card', idempotency_key:`retry:${partialTask}`, outputs:[second]};
    const e = fixture([...owners,{id:'card',type:'smart-image',_batchTotal:2,_generationAspect:{w:4,h:3},x:88,y:99,images:[first],...nodeFields}]);
    evaluate(e.ctx, `canvas.history=${JSON.stringify([original])}`);
    const card = e.node('card');
    const layout = () => e.ctx.imageLayout(card.images,1,card);
    const retry = () => evaluate(e.ctx, `canvas.history.push(${JSON.stringify(child)});canvasState.nodes.find(n => n.id === 'card').images=${JSON.stringify([second, first])}`);
    return {e,card,layout,retry};
}

for(const [width,height,cellW,cellH] of [[512,1024,96,192],[1024,512,192,96]]) {
    test(`#641 ${width}×${height} slot inherits the saved cell through an opposite-aspect retry`, () => {
        const {e,card,layout,retry} = partialFixture(width,height);
        const before = layout();
        const bounds = l => [l.width,l.height,l.gridHeight,...l.colWidths];
        assert.equal(before.naturalBatch,true);
        assert.deepEqual(bounds(before),[2*cellW+52,cellH+80,cellH,cellW,cellW]);
        const html = e.ctx.nodeBodyHtml(card,before);
        const cellStyle = `--thumb-w:${cellW}px;--thumb-h:${cellH}px`;
        assert.match(html, new RegExp(`data-partial-batch-slot="0" style="${cellStyle}"`));
        assert.match(html, new RegExp(`data-output-id="original"[^>]+style="${cellStyle}"`));
        retry();
        const after = layout();
        assert.deepEqual(bounds(after),bounds(before));
        const repaired = e.ctx.nodeBodyHtml(card,after);
        assert.match(repaired, new RegExp(`data-output-id="retry"[^>]+style="${cellStyle}"`));
        assert.ok(repaired.indexOf('data-output-id="retry"') < repaired.indexOf('data-output-id="original"'));
        assert.doesNotMatch(repaired,/data-partial-batch-slot|data-partial-batch-action/);
        assert.deepEqual([card.x,card.y],[88,99]);
    });
}

test('#641 preserves frame membership and #637 saved-size rules through a retry', () => {
    const frame = {id:'frame',type:'smart-group',layoutFrame:true,items:['card'],x:0,y:0,w:1000,h:500};
    const group = {...frame,id:'group',layoutFrame:false};
    for(const [owners,fields] of [[[frame],{w:313,h:325}], [[group],{}], [[],{w:313,h:230,_userSized:true}], [[],{w:313,h:230}]]) {
        const {e,card,layout,retry} = partialFixture(512,1024,fields,owners);
        const before = layout();
        if(owners.length) {
            const legacy = e.ctx.imageLayout(card.images,1,{...card,images:[]});
            assert.deepEqual([before.width,before.height,before.naturalBatch],[legacy.width,legacy.height,undefined]);
        } else if(fields._userSized) {
            assert.deepEqual([before.width,before.height],[313,230]);
        } else {
            assert.ok(before.width <= 313 && before.height <= 230 && (before.width < 313 || before.height < 230));
        }
        if(before.naturalBatch) {
            assert.ok(before.colWidths.reduce((sum,w)=>sum+w,0)+before.batchGap+40 <= before.width);
            assert.ok(before.gridHeight+80 <= before.height);
        }
        retry();
        const after = layout();
        assert.deepEqual([after.width,after.height,after.gridHeight],[before.width,before.height,before.gridHeight]);
        assert.deepEqual([card.w,card.h],[fields.w,fields.h]);
    }
});

test('new batch output placement uses enlarged existing boxes without moving any node', () => {
    const e=fixture([{id:'source',type:'smart-prompt',x:0,y:0,w:316,h:240},
        {id:'previous',type:'smart-image',x:396,y:0,pending:4,_batchTotal:4,images:[]},
        {id:'neighbor',type:'smart-prompt',x:700,y:900,w:316,h:240}]);
    evaluate(e.ctx,'canvas.connections=[{from:"source",to:"previous",kind:"input"}]');
    const before=e.stored();
    const box=e.ctx.pendingBoxSize(8,{node:e.node('source')});
    const pos=fromContext(e.ctx.nextOutputPositionForSource(e.node('source'),box));
    assert.deepEqual([box.w,box.h],[844,428]);
    assert.deepEqual(pos,{x:396,y:456});
    assert.deepEqual(e.stored(),before);
});

test('single imageLayout geometry remains independent of batch padding', () => {
    const e=fixture();
    const node={id:'single',type:'smart-image',_batchTotal:1,_generationAspect:{w:4,h:3},images:[]};
    const pending=e.ctx.imageLayout([],1,node);
    assert.deepEqual([pending.width,pending.height],[292,227]);
    const done=e.ctx.imageLayout([image(0)],1,node);
    assert.deepEqual([done.width,done.height],[520,390]);
    const tall=e.ctx.imageLayout([{url:'/offline/tall.png',width:100,height:1000}],1,node);
    assert.deepEqual([tall.width,tall.height],[72,440]);
});

test('history drawer source stays byte-identical and independent of batch constants', () => {
    const root=process.env.FIREFLY_495_EVIDENCE;
    const after=readFileSync(path.join(JS_DIR,'canvas-media-history.js'));
    if(root) assert.deepEqual(after,readFileSync(path.join(root,'before/canvas-media-history.js')));
    assert.doesNotMatch(after.toString(),/BATCH_THUMB|SMART_GROUP_LAYOUT/);
});

test('layout frames retain independently sized cards, even when a card matches old batch bounds', () => {
    const e=fixture([{id:'frame',type:'smart-group',layoutFrame:true,items:['card'],x:0,y:0,w:1000,h:500},
        {id:'card',type:'smart-image',x:88,y:99,w:313,h:325,_batchTotal:4,pending:4,images:[]}]);
    const before=e.stored();
    assert.equal(e.ctx.migrateSmartBatchSizes(),false);
    assert.equal(e.ctx.arrangeSmartGroupMembers(e.node('frame')),false);
    assert.deepEqual(e.stored(),before);
    const rect=e.ctx.imageLayout([],1,e.node('card'));
    assert.deepEqual([rect.width,rect.height],[313,325]);
});

test('real loadCanvas upgrades legacy batch pairs without moving neighbors or changing manual sizes', async () => {
    const nodes=[];
    for(const [count] of dimensions) {
        const g=oldApi()(`getBatchThumbGridSize(${count})`);
        nodes.push({id:`auto-${count}`,type:'smart-image',x:count*100,y:77,w:g.boxW,h:g.gridH+64,_batchTotal:count,images:Array.from({length:count},(_,i)=>image(i))});
        nodes.push({...nodes.at(-1),id:`manual-${count}`,w:g.boxW+1});
    }
    nodes.push({id:'neighbor',type:'smart-prompt',x:100,y:200,w:316,h:240});
    const e=fixture(nodes), before=fromContext(e.ctx.canvasForStorage());
    Object.assign(e.ctx,{canvasId:'unit-392',smartTitleText:null,conversationCanvasLastAcceptedRevision:0,smartNodeRunTokens:new Map(),smartCascadeRuns:new Map(),smartGenerationNodeRevisions:new Map(),smartEdgeReveal:null,
        loadProjectViewport:()=>({x:0,y:0,scale:1})});
    for(const name of ['rebuildMarkedAssetIdsFromNodes','updateSmartMarkedBadge','loadRecentSmartSettings','applyRecentSmartSettingsForCurrentMode','updateProviderModels','applyViewport','frameSmartCanvasContentIfNeeded','resumeConversationTasks','resumeSmartPendingTasks','resumeSmartPendingActionResumes','startCanvasMetaPoll','restorePersistedUndoStack','restorePersistedAnnotations']) e.ctx[name]=()=>{};
    let requests=0;
    e.ctx.fetch=async url=>{
        assert.equal(url,'/api/canvases/unit-392'); requests++;
        return {ok:true,json:async()=>JSON.parse(JSON.stringify(before))};
    };
    // loadCanvas expects the server envelope, not the document itself.
    const fetch=e.ctx.fetch;
    e.ctx.fetch=async url=>{const response=await fetch(url);return {ok:true,json:async()=>({canvas:await response.json()})};};
    assert.equal(await e.ctx.loadCanvas(),true,JSON.stringify(e.harness.toasts));
    assert.equal(requests,1);
    assert.deepEqual(e.stored().map(n=>[n.id,n.x,n.y]),before.nodes.map(n=>[n.id,n.x,n.y]));
    for(const [count] of dimensions) {
        const n=e.node(`auto-${count}`),g=e.ctx.getBatchThumbGridSize(count);
        assert.deepEqual([n.w,n.h],[g.boxW,g.gridH+80]);
        const original=before.nodes.find(n=>n.id===`manual-${count}`);
        assert.deepEqual([e.node(original.id).w,e.node(original.id).h],[original.w,original.h]);
    }
});

test('legacy thumbnail groups use actual natural-height old algorithm, not ticket width approximations', () => {
    for(const [count] of dimensions) {
        const e=fixture(),g=oldApi()(`getBatchThumbGridSize(${count})`),images=Array.from({length:count},(_,i)=>image(i));
        const h=e.ctx.mediaGroupGridHeight(images,g.cols,g.rows,136)+54;
        const group={id:'group',type:'smart-group',x:37,y:93,w:g.boxW,h,images,items:[]};
        evaluate(e.ctx,`canvasState.nodes=${JSON.stringify([group,{...group,id:'manual',h:h+1}])}`);
        assert.equal(e.ctx.migrateSmartBatchSizes(),true);
        assert.equal(e.node('group').w,e.ctx.getBatchThumbGridSize(count).boxW);
        assert.equal(e.node('manual').h,h+1);
        assert.deepEqual([e.node('group').x,e.node('group').y],[37,93]);
        const layout=e.ctx.smartGroupThumbLayout(e.node('manual'));
        assert.deepEqual([layout.width,layout.height],[g.boxW,h+1]);
    }
});
