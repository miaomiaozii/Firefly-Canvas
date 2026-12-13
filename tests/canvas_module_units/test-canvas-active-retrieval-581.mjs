import assert from 'node:assert/strict';
import test from 'node:test';
import {readFileSync} from 'node:fs';
import {evaluate, loadModules} from './harness.mjs';
import {editor} from './smart-human-handlers-harness-392.mjs';

const taskId = 'project_img_current', nodeId = 'result';
const download = {id:'download', index:0, candidate_index:2, status:'downloading', can_retrieve:false,
    downloaded_bytes:524288, total_bytes:10485760, remaining_seconds:120};
const saved = {url:'/offline/inline.png', output_id:'inline', output_order:0};
const unrelated = {url:'/offline/unrelated.png', output_id:'unrelated', output_order:0};
const phases = ['provider_generating', 'provider_generating', 'downloading', 'completed'];

async function fixture({total=4, pending=total, registeredCount, items=[download], images=[], outputs=[], other=null, generationActive, terminalStatus}={}) {
    const group = {history_id:'current', project_id:'unit-392', task_id:taskId, node_id:nodeId, items,
        status:'generated_pending_download', generation_active:generationActive};
    const history = {id:'current', type:'online-image', task_id:taskId, result_node_id:nodeId,
        status:terminalStatus, request_payload:{n:registeredCount}, outputs};
    const tasks = pending ? [{taskId, count:registeredCount, progress:{candidate_phases:phases}, download:{history_id:'current'}}] : [];
    const logs = [history];
    if(other){
        logs.unshift({id:other.history_id, type:'online-image', task_id:other.task_id, result_node_id:nodeId});
        tasks.push({taskId:other.task_id, download:{history_id:other.history_id}});
    }
    const e = editor([{id:nodeId,type:'smart-image',pending,_batchTotal:total,_generationAspect:{w:16,h:9},images,pendingTasks:tasks}]);
    loadModules(e.ctx,['i18n-core.js','canvas-node-ops.js','canvas-agent-tui.js','canvas-result-retrieval.js']);
    evaluate(e.ctx,readFileSync(new URL('../../static/js/i18n/smart-canvas.js',import.meta.url),'utf8'));
    const source = readFileSync(new URL('../../static/js/smart-canvas.js',import.meta.url),'utf8');
    evaluate(e.ctx,source.split(/\r?\n/).filter(line => /^const MEDIA_(NODE_DEFAULT_SCALE|GROUP_THUMB_BASE|GROUP_MAX_VISIBLE_ROWS) =/.test(line)).join('\n'));
    evaluate(e.ctx,`canvas.history=${JSON.stringify(logs)}`);
    const api = e.ctx.canvasResultRetrieval;
    const listing = terminalStatus ? [] : other ? [other,group] : [group];
    api.configure({getProjectId:()=>group.project_id,getHistory:()=>evaluate(e.ctx,'canvas.history'),fetch:async ()=>({ok:true,json:async()=>({groups:listing})})});
    await api.refresh();
    const node = e.node();
    const layout = e.ctx.imageLayout(node.images,1,node);
    return {html:e.ctx.nodeBodyHtml(node,layout),layout,card:()=>e.ctx.smartHistoryLogCardHtml(history,0)};
}

const count = (html, text) => html.split(text).length - 1;
const geometry = ({width,height,rows,cols,thumb}) => [width,height,rows,cols,thumb];

test('#581: a checkpoint occupies its candidate cell without replacing batch geometry or sibling controls', async () => {
    const before = await fixture({items:[]});
    const during = await fixture();
    assert.deepEqual(geometry(during.layout),geometry(before.layout));
    assert.equal(count(during.html,' generation-placeholder '),3);
    assert.equal(count(during.html,'data-retrieval-slot="'),1);
    assert.match(during.html,/data-batch-cell-index="1"[\s\S]*data-retrieval-slot="download"[\s\S]*data-batch-cell-index="3"/);
    assert.match(during.html,/data-node-cancel-task="project_img_current"/);
    assert.match(during.html,/0\.5 MB \/ 10\.0 MB/);
    assert.match(during.html,/data-retrieval-item="download"/);
});

test('#771: download slots in the active grid and history use only the file estimate while receiving', async () => {
    const mb = 1024 * 1024;
    for(const [overrides, bytes, width] of [
        [{}, '0.5 MB / 10.0 MB', null],
        [{total_bytes:null, estimated_bytes:undefined}, '0.5 MB', null],
        [{total_bytes:null}, '已收 0.5 MB / 约 10 MB', 5],
        [{total_bytes:null, status:'retrying', downloaded_bytes:11 * mb}, '已收 11 MB', 95],
        [{total_bytes:null, status:'failed'}, '0.5 MB', null]
    ]){
        const item = {...download, estimated_bytes:10 * mb, ...overrides};
        const {html, card} = await fixture({items:[item]});
        for(const view of [html, card()]){
            const slot = view.split('data-retrieval-slot="download"')[1].split('</div>')[0];
            const copy = slot.replace(/<[^>]*>/g, '');
            assert.ok(copy.endsWith(bytes), copy);
            assert.doesNotMatch(copy, /%/);
            if(width === null) assert.doesNotMatch(slot, /receive-estimate/);
            else assert.equal(slot.match(/class="receive-estimate-fill"[^>]*style="width:([\d.]+)%/)?.[1], String(width));
        }
    }
});

test('#581: inline and download use their owning occurrence and candidate, not arrival order or another run', async () => {
    const older = {history_id:'older', project_id:'unit-392', task_id:'project_img_older', node_id:nodeId,
        items:[{...download, id:'older-download', candidate_index:0}]};
    const {html} = await fixture({images:[unrelated,saved], outputs:[{output_id:'inline', output_order:0, candidate_index:3}], other:older});
    assert.match(html,/data-batch-cell-index="0"[\s\S]*data-batch-cell-index="1"[\s\S]*data-retrieval-slot="download"[\s\S]*generation-filled-cell[^>]*data-image-index="1"[^>]*>[\s\S]*inline\.png/);
    assert.equal(count(html,' generation-placeholder '),2);
    assert.doesNotMatch(html,/unrelated\.png|older-download/);
});

test('#727: an already published image fills one of the two registered cells, not four stale layout cells', async () => {
    const {html,layout} = await fixture({total:4, pending:2, registeredCount:2, items:[], images:[saved],
        outputs:[{output_id:'inline', candidate_index:0}]});
    assert.equal(layout.rows,1);
    assert.equal(count(html,'generation-filled-cell'),1);
    assert.equal(count(html,' generation-placeholder '),1);
    assert.match(html,/generation-filled-cell[^>]*data-output-id="inline"[\s\S]*data-batch-cell-index="1"/);
    assert.doesNotMatch(html,/data-batch-cell-index="[23]"/);
});

test('#727: timeout and cancellation keep one saved image and one vacant candidate cell', async () => {
    const image = {...saved, candidate_index:0};
    for(const terminalStatus of ['timeout','cancelled']){
        const {html,layout} = await fixture({total:4, pending:0, registeredCount:2, items:[], images:[image],
            outputs:[{output_id:'inline', candidate_index:0}], terminalStatus});
        assert.equal(layout.rows,1, terminalStatus);
        assert.equal(count(html,'data-output-id="inline"'),1, terminalStatus);
        assert.equal(count(html,'thumb-empty-slot'),1, terminalStatus);
        assert.doesNotMatch(html,/generation-placeholder|data-node-cancel-task/);
    }
});

test('#581: a settled manual retrieval keeps its existing view even with a pending marker', async () => {
    const {html} = await fixture({generationActive:false});
    assert.match(html,/class="retrieval-summary batch-statusbar"/);
    assert.doesNotMatch(html,/generation-placeholder|data-node-cancel-task/);
});

test('#581: an arrival-only duplicate in the listing cannot steal a verified inline slot', async () => {
    const fromListing = {id:'inline-arrival', index:1, output_id:'inline', status:'succeeded', can_retrieve:false};
    const {html} = await fixture({items:[{...download,candidate_index:1},fromListing], images:[saved],
        outputs:[{output_id:'inline',output_order:1,candidate_index:3}]});
    assert.match(html,/data-batch-cell-index="0"[\s\S]*data-retrieval-slot="download"[\s\S]*data-batch-cell-index="2"[\s\S]*inline\.png/);
    assert.equal(count(html,'generation-filled-cell'),1);
});

test('#581: active singleton becomes only a viewport-sized download; settled retrieval is unchanged', async () => {
    const before = await fixture({total:1,items:[]});
    const item = {...download,candidate_index:0};
    const single = await fixture({total:1,items:[item]});
    assert.deepEqual(geometry(single.layout),geometry(before.layout));
    assert.match(before.html,/data-node-cancel-task=/);
    assert.match(single.html,/retrieval-slot" style="width:100%;height:100%"/);
    assert.doesNotMatch(single.html,/data-node-cancel-task|retrieval-summary|generation-placeholder-panel/);
    const {html} = await fixture({pending:0,items:[item]});
    assert.match(html,/class="retrieval-summary batch-statusbar"/);
    assert.equal(count(html,'data-retrieval-slot="'),1);
    assert.doesNotMatch(html,/data-node-cancel-task/);
});
