// #431: exercise real deletion handlers, server receiver and history card renderer.
import assert from 'node:assert/strict';
import test from 'node:test';
import {spawnSync} from 'node:child_process';
import {ROOT} from './harness.mjs';
import {Element} from './history-dom-493.mjs';
import {editor, declarations} from './smart-human-handlers-harness-392.mjs';
import {evaluate, fromContext, loadModules} from './harness.mjs';

const copy = value => structuredClone(value);
const response=(data,ok=true)=>{
    const body=copy(data);
    return {ok,status:ok?200:500,json:async()=>body};
};
const isCanvasGet=(url,{method='GET'},canvasId)=>method==='GET' && url===`/api/canvases/${encodeURIComponent(canvasId)}`;
const saveAck=canvas=>response({saved:true,revision:canvas.revision,saved_revision:canvas.revision});
function saveNodeMutations(server,options){
    const {base_revision,mutations}=JSON.parse(options.body);
    assert.equal(base_revision,server.revision);
    for(const mutation of mutations){
        assert.equal(mutation.op,'upsert_node');
        const index=server.nodes.findIndex(n=>n.id===mutation.node.id);
        if(index<0) server.nodes.push(mutation.node); else server.nodes[index]=mutation.node;
    }
    server.revision++;
    return saveAck(server);
}
const image = (id, output) => ({asset_id:id, output_id:output, kind:'image', url:`/media/${id}.png`});
const a=image('asset-a','output-a'), b=image('asset-b','output-b'), c=image('asset-c','output-c');
const record=(id, outputs) => ({id, status:'succeeded', result_node_id:id+'-node', outputs, prompt:id});
function fixture(){
    const e=editor([{id:'one-node',type:'smart-image',images:[a]}, {id:'multi-node',type:'smart-image',images:[a,b]}, {id:'other-node',type:'smart-image',images:[c]}], harness => {
        harness.element('smartHistoryModal').classList.add('open');
        Object.assign(harness.element('smartHistoryList'), {contains:()=>false, scrollLeft:0, scrollWidth:1000, clientWidth:1000});
    });
    Object.assign(e.ctx,{smartNodeRunTokens:new Map(),smartRunTokens:new Map(),smartGenerationNodeRevisions:new Map(),smartHistoryModal:null,smartHistoryDeletingBusy:false,activeAssetLibraryId:'local',PROJECT_ASSET_LIBRARY_ID:'project'});
    evaluate(e.ctx,declarations('canvas-agent-tui.js'));
    let server=fromContext(e.ctx.canvasForStorage());
    server.revision=1; server.history=[record('other',[c]),record('one',[a]),record('multi',[a,b])];
    e.ctx.applyMergedServerCanvas(server);
    e.ctx.ffDialog={ask:async()=>true};
    e.ctx.ffToast={info(){},error(message){e.harness.toasts.push(String(message));}};
    let fail=false;
    const before=copy(server);
    e.ctx.fetch=async(url, options={})=>{
        if(isCanvasGet(url,options,e.ctx.canvasId)) return response({canvas:server});
        if(url.endsWith('/history/delete')){
            if(fail) return response({detail:'delete failed visibly'},false);
            const {history_id}=JSON.parse(options.body);
            server.history=server.history.filter(r=>r.id!==history_id); server.revision++;
            return response({canvas:server});
        }
        if(url.endsWith('/original/delete')){
            if(fail) return response({detail:'delete failed visibly'},false);
            const {history_id,output_id}=JSON.parse(options.body);
            const r=server.history.find(item=>item.id===history_id);
            r.outputs=r.outputs.filter(item=>item.output_id!==output_id);
            r.deletedOutputTombstones=[{deleted_asset_id:'asset-a',deleted_output_id:output_id,deletion_id:'deletion-a'}];
            if(!r.outputs.length){r.status='original_deleted';r.originalDeleted=true;}
            server.nodes.find(n=>n.id===r.result_node_id).images=[];
            server.revision++;return response({canvas:server,deleted:{deletion_id:'deletion-a'}});
        }
        if(url.endsWith('/original/delete-project-wide')){
            if(fail) return response({detail:'delete failed visibly'},false);
            for(const r of server.history){
                if(!r.outputs.some(o=>o.asset_id==='asset-a')) continue;
                r.outputs=r.outputs.filter(o=>o.asset_id!=='asset-a');
                r.deletedOutputTombstones=[{deleted_asset_id:'asset-a'}];
                if(!r.outputs.length){r.status='original_deleted';r.originalDeleted=true;}
            }
            for(const n of server.nodes) n.images=n.images.filter(o=>o.asset_id!=='asset-a');
            server.revision++; return response({canvas:server,deleted:{asset_id:'asset-a'}});
        }
        if(url.endsWith('/original/restore-project-wide')){
            server=copy(before);server.revision=3;return response({canvas:server});
        }
        if(url.endsWith('/original/restore')){
            if(!JSON.parse(options.body).deletion_id) return response({detail:'missing deletion identity'},false);
            server=copy(before);server.revision=3;return response({canvas:server});
        }
        return response({saved:true,items:[],revision:server.revision,saved_revision:server.revision});
    };
    e.ctx.renderSmartCanvasHistory();
    const logs=()=>fromContext(evaluate(e.ctx,'canvas.history'));
    const html=()=>e.harness.element('smartHistoryList').innerHTML;
    const card=id=>e.ctx.smartHistoryLogCardHtml(evaluate(e.ctx,`canvas.history.find(r=>r.id==='${id}')`),0);
    return {...e,logs,card,html, fail:()=>{fail=true;}, server:()=>copy(server)};
}

test('#779 a forced repaint across seconds keeps delete targets, even when a timestamp arrives late',()=>{
    const rail=new Element();
    const {ctx}=editor([],h=>h.elementsById.set('smartHistoryList',rail));
    ctx.getComputedStyle=()=>({gap:'8px'});
    ctx.StudioI18n={lang:()=>'zh',t:key=>key};
    let now=1_790_000_000_000;
    ctx.Date=class extends Date {static now(){return now;}};
    const known=1_770_000_000;
    const formatted=seconds=>new Date(seconds*1000).toLocaleString('zh-CN');
    const logs=[record('legacy',[a]),{...record('dated',[b]),created_at:known}];
    const render=()=>{
        evaluate(ctx,`canvas.history=${JSON.stringify(logs)}`);
        ctx.renderSmartHistoryWindow(true);
    };
    const buttons=()=>rail.querySelectorAll('[data-history-delete="record"]');
    const labels=()=>rail.querySelectorAll('.log-subline').map(line=>line.children.map(span=>span.textContent));
    render();
    const owners=buttons();
    assert.equal(owners.length,2);
    const sameOwners=()=>owners.every((owner,index)=>buttons()[index]===owner);
    now+=2000;
    render();
    assert.ok(sameOwners(),'a repaint must not disconnect the native click owner');
    const [legacy,dated]=labels();
    assert.deepEqual(legacy,dated.slice(1));
    assert.equal(dated[0],formatted(known));
    for(const created_at of [0,-1,'invalid',1e20]){
        logs[0].created_at=created_at;
        render();
        assert.deepEqual(labels()[0],legacy);
        assert.ok(sameOwners());
    }
    logs[0].created_at=known*1000;
    logs[1].created_at=known+7;
    logs[1].runMs=5000;
    render();
    assert.ok(sameOwners(),'time-only corrections must preserve both delete buttons');
    assert.deepEqual(labels(),[dated,[formatted(known+7),...legacy]]);
    assert.equal(rail.querySelectorAll('.log-duration')[1].textContent,'5s');
    delete logs[0].created_at;
    render();
    assert.deepEqual(labels()[0],legacy);
    assert.ok(sameOwners());
    logs[0].status='pending';
    render();
    assert.equal(rail.querySelector('.log-item').querySelector('[data-history-delete="record"]'),null);
});

test('#732 a terminal receipt omitting output_order zero does not trigger a history PATCH',async()=>{
    async function save(edit=()=>{}){
        const {ctx,node}=fixture();
        const server=fromContext(ctx.canvasForStorage());
        const output={asset_id:'archived',output_id:'first',kind:'image'};
        const receipt={id:'history-732',task_id:'project_img_732',status:'timeout',outputs:[output]};
        server.revision=8;
        server.history=[{...receipt,outputs:[{...output,output_order:0}]}];
        ctx.applyMergedServerCanvas(server);
        const patches=[];
        ctx.fetch=async(url,options={})=>{
            if(options.method==='PATCH') patches.push(JSON.parse(options.body).mutations);
            return isCanvasGet(url,options,ctx.canvasId) ? response({canvas:server}) : saveAck(server);
        };
        ctx.absorbProjectGenerationResult({history_recorded:true,history_record:receipt,project_revision:8},receipt.task_id);
        edit(ctx,node('other-node'));
        ctx.scheduleSave();
        await ctx.saveCanvas({automatic:true});
        if(!patches.length) assert.equal(ctx.contentDirty,false);
        return patches;
    }
    assert.deepEqual(await save(),[]);
    const moved=await save((ctx,node)=>{node.x=321;});
    assert.deepEqual(moved.map(batch=>batch.map(m=>m.op)),[['upsert_node']]);
    assert.equal(moved[0][0].node.x,321);
    const ordered=await save(ctx=>evaluate(ctx,'canvas.history[0].outputs[0].output_order=1'));
    assert.equal(ordered[0][0].history[0].outputs[0].output_order,1);
});

test('#732 running records disable both history deletions until settlement; a racing 409 never retries',async()=>{
    const e=fixture();
    const card=new Element();
    const row={...record('one',[a]),task_id:'project_img_live'};
    for(const status of ['running','timeout','generated_pending_download']){
        card.innerHTML=e.ctx.smartHistoryLogCardHtml({...row,status},0);
        for(const action of ['record','media']){
            const button=card.querySelector(`[data-history-delete="${action}"]`);
            assert.equal(button.disabled,status==='running',action);
            if(button.disabled) assert.equal(button.getAttribute('title'),'canvas.historyDeleteRunning');
        }
    }
    const calls=[];
    e.ctx.fetch=async url=>{
        calls.push(url);
        return {ok:false,status:409,json:async()=>({detail:{code:'history_task_in_progress',message:'任务进行中，结束后可删除'}})};
    };
    await e.ctx.deleteCanvasLogEntry('one',true);
    assert.deepEqual(calls,['/api/project-library/unit-392/history/delete-with-media']);
    assert.deepEqual(e.harness.toasts,['canvas.historyDeleteRunning']);
    assert.ok(e.logs().some(item=>item.id==='one'));
});

test('real store responses refresh a mounted list across broadcast-before-response and undo',async()=>{
    const run=spawnSync('python',['tests/history_delete_431_fixture.py'],{cwd:ROOT,encoding:'utf8'});
    assert.equal(run.status,0,run.stderr);
    const data=JSON.parse(run.stdout);
    const e=editor([], harness=>{
        harness.element('smartHistoryModal').classList.add('open');
        Object.assign(harness.element('smartHistoryList'),{contains:()=>false,scrollLeft:0,scrollWidth:1000,clientWidth:1000});
    });
    Object.assign(e.ctx,{smartNodeRunTokens:new Map(),smartRunTokens:new Map(),smartGenerationNodeRevisions:new Map(),smartHistoryDeletingBusy:false,smartTitleText:null,ffDialog:{ask:async()=>true},resumeSmartPendingTasks(){}});
    evaluate(e.ctx,declarations('canvas-agent-tui.js'));
    e.ctx.applyMergedServerCanvas(data.before);
    e.ctx.renderSmartCanvasHistory();
    const active=e.node('other-node');
    active.pendingTasks=[{taskId:'task-inflight',kind:'image'}];
    e.ctx.ensureSmartPendingHistoryLogs(active,active.pendingTasks);
    const html=()=>e.harness.element('smartHistoryList').innerHTML;
    const activeCount=()=>fromContext(evaluate(e.ctx,'canvas.history')).filter(r=>r.request?.task_id==='task-inflight').length;
    const coldHtml=canvas=>{
        const fresh=editor([], harness=>{
            harness.element('smartHistoryModal').classList.add('open');
            Object.assign(harness.element('smartHistoryList'),{contains:()=>false,scrollLeft:0,scrollWidth:1000,clientWidth:1000});
        });
        Object.assign(fresh.ctx,{smartNodeRunTokens:new Map(),smartRunTokens:new Map(),smartGenerationNodeRevisions:new Map(),smartHistoryDeletingBusy:false,smartTitleText:null,resumeSmartPendingTasks(){}});
        evaluate(fresh.ctx,declarations('canvas-agent-tui.js'));
        fresh.ctx.applyMergedServerCanvas(canvas);
        fresh.ctx.renderSmartCanvasHistory();
        return fresh.harness.element('smartHistoryList').innerHTML;
    };
    assert.match(html(),/data-canvas-history-id="one"/);
    let stage=0, server=copy(data.before);
    e.ctx.fetch=async(url,options={})=>{
        if(isCanvasGet(url,options,e.ctx.canvasId)) return response({canvas:server});
        if(options.method==='PATCH' && url.endsWith('/canvas')) return saveNodeMutations(server,options);
        assert.match(url, [/original\/delete$/, /original\/restore$/, /original\/delete-project-wide$/, /original\/restore-project-wide$/, /history\/delete$/][stage]);
        assert.equal(JSON.parse(options.body).base_revision,server.revision);
        const body=copy([data.occurrence,data.restored,data.wide,data.wide_restored,data.history_deleted][stage++]);
        // The scripted Store snapshots omit the editor's intervening PATCHes.
        body.canvas.revision=server.revision+1;
        server=body.canvas;
        e.ctx.applyMergedServerCanvas(server);
        e.harness.flushRafs();
        return response(body);
    };
    await e.ctx.deleteSmartProjectOriginal('one',0);
    assert.equal(stage,1,JSON.stringify(e.harness.toasts));
    assert.equal(evaluate(e.ctx,"canvas.history.find(r=>r.id==='one').status"),'original_deleted',JSON.stringify(e.harness.toasts));
    assert.doesNotMatch(html(), /data-canvas-history-id="one"/, 'occurrence deletion must also hide a single-output record');
    assert.doesNotMatch(coldHtml(data.occurrence.canvas), /data-canvas-history-id="one"/, 'reload must match occurrence deletion');
    assert.equal(activeCount(),1);
    assert.match(html(),/data-canvas-history-id="multi"/);
    await e.ctx.performUndo();
    assert.equal(stage,2,JSON.stringify(e.harness.toasts));
    assert.ok(!html().includes('log-thumb-deleted'),JSON.stringify(e.harness.toasts));
    assert.equal(activeCount(),1);
    assert.match(html(),new RegExp(data.asset));
    await e.ctx.deleteProjectOriginalWide(data.asset);
    assert.equal(stage,3,JSON.stringify(e.harness.toasts));
    assert.doesNotMatch(html(), /data-canvas-history-id="one"/);
    assert.match(html(), /data-canvas-history-id="multi"/);
    assert.equal(activeCount(),1);
    assert.doesNotMatch(coldHtml(data.wide.canvas), /data-canvas-history-id="one"/);
    assert.match(coldHtml(data.wide.canvas), /data-canvas-history-id="multi"/);
    e.ctx.applyMergedServerCanvas(server);
    e.ctx.renderSmartCanvasHistory();
    assert.doesNotMatch(html(), /data-canvas-history-id="one"/);
    await e.ctx.performUndo();
    assert.equal(stage,4,JSON.stringify(e.harness.toasts));
    assert.match(html(), /data-canvas-history-id="one"/);
    assert.equal(activeCount(),1);
    assert.match(coldHtml(data.wide_restored.canvas), /data-canvas-history-id="one"/);
    // Deletion itself must re-read authority after flushing the pending edit.
    e.node('other-node').x=321;
    e.ctx.scheduleSave();
    await e.ctx.deleteCanvasLogEntry('one');
    assert.equal(stage,5,JSON.stringify(e.harness.toasts));
    assert.ok(!html().includes('data-canvas-history-id="one"'),JSON.stringify(e.harness.toasts));
    assert.ok(html().includes('data-canvas-history-id="multi"'));
});

test('pending journal and task identity survive delete response after broadcast without duplicates',async()=>{
    const e=fixture();
    e.ctx.resumeSmartPendingTasks=()=>{};
    const node=e.node('other-node');
    node.x=321;
    node.pendingTasks=[{taskId:'task-live',kind:'image'},{taskId:'task-done',kind:'image'}];
    e.ctx.ensureSmartPendingHistoryLogs(node,node.pendingTasks);
    e.ctx.observeSmartCanvasPending();
    assert.equal(evaluate(e.ctx,'smartCanvasPendingState().journal.hasPending()'),true);
    const server=e.server();
    server.revision++;
    server.updated_at=Number(server.updated_at||0)+100;
    server.history=server.history.filter(r=>r.id!=='one');
    server.history.push({id:'finished-server',status:'succeeded',request:{task_id:'task-done'},outputs:[]});
    e.ctx.fetch=async(url)=>{
        assert.match(url,/history\/delete$/);
        const current=e.node('other-node');
        current.pendingTasks.push({taskId:'task-new',kind:'image'});
        e.ctx.ensureSmartPendingHistoryLogs(current,current.pendingTasks);
        e.ctx.applyMergedServerCanvas(server);
        e.harness.flushRafs();
        return {ok:true,status:200,json:async()=>({ok:true,canvas:copy(server)})};
    };
    await e.ctx.deleteCanvasLogEntry('one');
    const logs=e.logs();
    assert.equal(logs.filter(r=>r.request?.task_id==='task-live').length,1);
    assert.equal(logs.filter(r=>r.request?.task_id==='task-new').length,1);
    assert.deepEqual(logs.filter(r=>r.request?.task_id==='task-done').map(r=>r.status),['succeeded']);
    assert.equal(e.node('other-node').x,321);
    assert.equal(e.node('other-node').pendingTasks.some(t=>t.taskId==='task-live'),true);
    assert.equal(e.node('other-node').pendingTasks.some(t=>t.taskId==='task-new'),true);
    assert.equal(e.node('other-node').pendingTasks.some(t=>t.taskId==='task-done'),false);
    assert.equal(evaluate(e.ctx,'smartCanvasPendingState().journal.hasPending()'),true);
    assert.ok(!e.html().includes('data-canvas-history-id="one"'),JSON.stringify(e.harness.toasts));
    assert.ok(e.html().includes('data-canvas-history-id="finished-server"'),JSON.stringify(e.harness.toasts));
});

test('project-wide delete settles a pending copied asset before server deletion',async()=>{
    const e=fixture();
    let server=e.server();
    const calls=[];
    e.node('other-node').images.push(copy(a));
    e.ctx.observeSmartCanvasPending();
    assert.equal(evaluate(e.ctx,'smartCanvasPendingState().journal.hasPending()'),true);
    e.ctx.fetch=async(url,options={})=>{
        if(options.method==='PATCH' && url.endsWith('/canvas')){
            calls.push('save');
            return saveNodeMutations(server,options);
        }
        if(isCanvasGet(url,options,e.ctx.canvasId)){
            calls.push('get');
            return response({canvas:server});
        }
        if(url.endsWith('/flush')){calls.push('flush');return response({saved:true,revision:server.revision});}
        assert.match(url,/original\/delete-project-wide$/);
        calls.push('delete');
        assert.equal(JSON.parse(options.body).base_revision,server.revision);
        for(const n of server.nodes) n.images=n.images.filter(o=>o.asset_id!=='asset-a');
        for(const r of server.history) r.outputs=r.outputs.filter(o=>o.asset_id!=='asset-a');
        server.revision++;
        return response({canvas:server,deleted:{asset_id:'asset-a'}});
    };
    await e.ctx.deleteProjectOriginalWide('asset-a');
    assert.equal(e.node('other-node').images.some(item=>item.asset_id==='asset-a'),false,'local copy must not survive the server deletion');
    assert.deepEqual(calls,['save','get','delete'],JSON.stringify(e.harness.toasts));
    assert.equal(server.nodes.find(n=>n.id==='other-node').images.some(item=>item.asset_id==='asset-a'),false);
    assert.equal(evaluate(e.ctx,'smartCanvasPendingState().journal.hasPending()'),false);
});

test('pending copied asset is saved and removed using real project-store delete snapshots',async()=>{
    const run=spawnSync('python',['tests/history_delete_pending_431_fixture.py'],{cwd:ROOT,encoding:'utf8'});
    assert.equal(run.status,0,run.stderr);
    const data=JSON.parse(run.stdout);
    const e=editor([],harness=>{
        harness.element('smartHistoryModal').classList.add('open');
        Object.assign(harness.element('smartHistoryList'),{contains:()=>false,scrollLeft:0,scrollWidth:1000,clientWidth:1000});
    });
    Object.assign(e.ctx,{smartNodeRunTokens:new Map(),smartRunTokens:new Map(),smartGenerationNodeRevisions:new Map(),smartHistoryDeletingBusy:false,smartTitleText:null,activeAssetLibraryId:'local',PROJECT_ASSET_LIBRARY_ID:'project',resumeSmartPendingTasks(){}});
    evaluate(e.ctx,declarations('canvas-agent-tui.js'));
    e.ctx.applyMergedServerCanvas(data.before);
    e.node('other-node').images.push(copy(data.copied));
    e.ctx.observeSmartCanvasPending();
    assert.equal(evaluate(e.ctx,'smartCanvasPendingState().journal.hasPending()'),true);
    const calls=[];
    let server=data.before;
    e.ctx.fetch=async(url,options={})=>{
        if(options.method==='PATCH' && url.endsWith('/canvas')){
            calls.push('save');
            const body=JSON.parse(options.body);
            assert.equal(body.base_revision,data.before.revision);
            const savedNode=body.mutations.find(m=>m.op==='upsert_node'&&m.node.id==='other-node').node;
            assert.deepEqual(savedNode.images.map(item=>item.asset_id),data.after_save.nodes.find(n=>n.id==='other-node').images.map(item=>item.asset_id));
            server=data.after_save;
            return saveAck(server);
        }
        if(isCanvasGet(url,options,e.ctx.canvasId)){
            calls.push('get');
            return response({canvas:server});
        }
        assert.match(url,/original\/delete-project-wide$/);
        calls.push('delete');
        assert.equal(JSON.parse(options.body).base_revision,data.after_save.revision);
        server=data.deleted.canvas;
        return response(data.deleted);
    };
    await e.ctx.deleteProjectOriginalWide(data.asset);
    assert.equal(e.node('other-node').images.some(item=>item.asset_id===data.asset),false,JSON.stringify(e.harness.toasts));
    assert.deepEqual(calls,['save','get','delete']);
    assert.equal(data.deleted.canvas.nodes.find(n=>n.id==='other-node').images.some(item=>item.asset_id===data.asset),false);
    assert.equal(evaluate(e.ctx,'smartCanvasPendingState().journal.hasPending()'),false);
});

test('project-wide delete aborts on settle failure or project switch',async()=>{
    for(const mode of ['failed','switched']){
        const e=fixture();
        const button=e.harness.makeElement();
        e.node('other-node').images.push(copy(a));
        e.ctx.observeSmartCanvasPending();
        let requests=0;
        e.ctx.fetch=async()=>{requests++;throw Error('unexpected delete');};
        e.ctx.settleProjectCanvasBeforeOriginalMutation=async()=>{
            if(mode==='switched') evaluate(e.ctx,"canvas.project_id='another-project'");
            return mode!=='failed';
        };
        await e.ctx.deleteProjectOriginalWide('asset-a',button);
        assert.equal(requests,0,mode);
        assert.equal(button.disabled,false,mode);
        assert.ok(e.harness.toasts.includes(mode==='failed'?'smart.projectSaveFailed':'smart.canvasConflict'),JSON.stringify(e.harness.toasts));
        assert.equal(e.node('other-node').images.some(item=>item.asset_id==='asset-a'),true);
    }
});

test('project-wide delete retains pending copy when real save fails',async()=>{
    const e=fixture();
    e.node('other-node').images.push(copy(a));
    e.ctx.observeSmartCanvasPending();
    const requests=[];
    e.ctx.fetch=async url=>{
        requests.push(url);
        return {ok:false,status:500,json:async()=>({detail:'save failed'})};
    };
    await e.ctx.deleteProjectOriginalWide('asset-a');
    assert.ok(requests.length>0);
    assert.ok(requests.every(url=>url.endsWith('/canvas')),JSON.stringify(requests));
    assert.equal(evaluate(e.ctx,'smartCanvasPendingState().journal.hasPending()'),true);
    assert.equal(e.node('other-node').images.some(item=>item.asset_id==='asset-a'),true);
    assert.ok(e.harness.toasts.includes('smart.projectSaveFailed'),JSON.stringify(e.harness.toasts));
});

test('project-wide delete ignores success and conflict responses after switching projects',async()=>{
    for(const status of [200,409]){
        const e=fixture();
        e.ctx.settleProjectCanvasBeforeOriginalMutation=async()=>true;
        e.ctx.fetch=async()=>{
            evaluate(e.ctx,"canvas.project_id='another-project'");
            const server=e.server();server.revision++;
            server.nodes.find(n=>n.id==='one-node').images=[];
            return {ok:status===200,status,json:async()=>status===200?{canvas:server}:{detail:{canvas:server}}};
        };
        await e.ctx.deleteProjectOriginalWide('asset-a');
        assert.equal(e.node('one-node').images[0].asset_id,'asset-a',String(status));
        assert.equal(evaluate(e.ctx,'undoStack.length'),0,String(status));
        assert.ok(e.harness.toasts.includes('smart.canvasConflict'),JSON.stringify(e.harness.toasts));
    }
});

test('history delete removes its rendered card immediately and after refresh, preserving unrelated records',async()=>{
    const e=fixture();
    assert.match(e.html(), /data-canvas-history-id="one"/);
    await e.ctx.deleteCanvasLogEntry('one');
    assert.doesNotMatch(e.html(), /data-canvas-history-id="one"/);
    assert.match(e.html(), /data-canvas-history-id="multi"/);
    assert.deepEqual(e.logs().map(r=>r.id).sort(),['multi','other']);
    e.ctx.applyMergedServerCanvas(e.server());
    assert.deepEqual(e.logs().map(r=>r.id).sort(),['multi','other']);
    assert.match(e.card('multi'),/asset-b/);
});

test('project-wide deletion hides single-output row, preserves remaining outputs and restores its position',async()=>{
    const e=fixture();
    const ids=()=>[...e.html().matchAll(/data-canvas-history-id="([^"]+)"/g)].map(m=>m[1]);
    const before=ids();
    assert.deepEqual(before,['other','one','multi']);
    await e.ctx.deleteProjectOriginalWide('asset-a');
    assert.deepEqual(ids(),['other','multi']);
    assert.match(e.card('multi'),/asset-b/);
    assert.doesNotMatch(e.card('multi'),/data-asset-id="asset-a"/);
    assert.match(e.card('other'),/asset-c/);
    e.ctx.applyMergedServerCanvas(e.server());
    e.ctx.renderSmartCanvasHistory();
    assert.deepEqual(ids(),['other','multi']);
    await e.ctx.performUndo();
    assert.deepEqual(ids(),before);
    assert.match(e.card('one'),/asset-a/);
    e.ctx.applyMergedServerCanvas(e.server());
    e.ctx.renderSmartCanvasHistory();
    assert.deepEqual(ids(),before);
});

test('history original deletion hides the empty record, then undo restores it',async()=>{
    const e=fixture();
    await e.ctx.deleteSmartProjectOriginal('one',0);
    assert.equal(e.logs().find(r=>r.id==='one').status,'original_deleted');
    assert.doesNotMatch(e.html(),/data-canvas-history-id="one"/);
    assert.match(e.card('multi'),/asset-b/);
    e.ctx.applyMergedServerCanvas(e.server());
    e.ctx.renderSmartCanvasHistory();
    assert.doesNotMatch(e.html(),/data-canvas-history-id="one"/);
    await e.ctx.performUndo();
    assert.equal(e.logs().find(r=>r.id==='one').outputs[0].asset_id,'asset-a');
    assert.match(e.html(),/data-canvas-history-id="one"/);
});

test('manual project-wide restore after refresh uses the project-wide endpoint',async()=>{
    const e=fixture();
    await e.ctx.deleteProjectOriginalWide('asset-a');
    e.ctx.applyMergedServerCanvas(e.server());
    await e.ctx.restoreSmartProjectOriginal('asset-a','','','one');
    assert.equal(e.logs().find(r=>r.id==='one').outputs[0].asset_id,'asset-a');
});

test('project-wide trash restore restores history instead of creating an orphan node',async()=>{
    const e=fixture();
    await e.ctx.deleteProjectOriginalWide('asset-a');
    Object.assign(e.ctx,{smartTrashRestoring:false,smartTrashItems:[{asset_id:'asset-a',reason:'delete-generated-original'}],openSmartTrashPanel:async()=>{}});
    await e.ctx.smartTrashRestoreItem('asset-a','');
    assert.equal(e.logs().find(r=>r.id==='one').outputs[0].asset_id,'asset-a');
    assert.equal(e.node('one-node').images.length,1);
    assert.equal(evaluate(e.ctx,'undoStack.length'),0);
});

test('failed deletions retain cards and show a visible error',async()=>{
    for(const operation of ['history','wide','original']){
        const e=fixture();e.fail();
        const before=e.html();
        if(operation==='history') await e.ctx.deleteCanvasLogEntry('one');
        else if(operation==='wide') await e.ctx.deleteProjectOriginalWide('asset-a');
        else await e.ctx.deleteSmartProjectOriginal('one',0);
        assert.equal(e.logs().find(r=>r.id==='one').outputs[0].asset_id,'asset-a');
        assert.equal(e.html(),before);
        assert.ok(e.harness.toasts.includes('delete failed visibly'));
    }
});

const historyUndoReceipt594 = '13579bdf'.repeat(4);
function historyUndoFixture594({withMedia=false, receipt=historyUndoReceipt594, restoreStatus=200, accepted=true}={}){
    const e=fixture();
    const calls=[], notices=[];
    const before=e.server();
    const deleted=copy(before);
    deleted.revision++;
    deleted.history=deleted.history.filter(row=>row.id!=='one');
    const newer={...deleted,revision:9,title:'Concurrent title'};
    const restored={...newer,revision:10,history:[...newer.history,
        {...before.history.find(row=>row.id==='one'),status:'generated_pending_download',outputs:withMedia?[]:[a]}]};
    if(withMedia){
        deleted.nodes.find(node=>node.id==='one-node').images=[];
        restored.nodes=copy(deleted.nodes);
    }
    e.ctx.smartTitleText=null;
    e.ctx.refreshSmartProjectMediaTrashButton=()=>{};
    e.ctx.ffToast.success=(message,options)=>notices.push({message,action:options?.action});
    e.ctx.fetch=async(url,options)=>{
        calls.push([url,JSON.parse(options.body)]);
        const reply=(status,data)=>({status,ok:status===200,json:async()=>copy(data)});
        if(url.endsWith('/history/restore')){
            if(restoreStatus===409) return reply(409,{detail:{canvas:{...newer,revision:11,title:'Conflict title'},message:'stale'}});
            if(restoreStatus===404) return reply(404,{detail:'missing'});
            return reply(200,{ok:true,canvas:restored});
        }
        assert.equal(url,`/api/project-library/unit-392/history/delete${withMedia?'-with-media':''}`);
        if(!accepted) return reply(409,{detail:{canvas:{...before,revision:9},message:'delete stale'}});
        return reply(200,{ok:true,canvas:deleted,undo_id:receipt,removed_files:withMedia?['asset-a']:[]});
    };
    return {...e,calls,notices,newer,restored};
}

test('#594 receipt prompts only; one deliberate click uses the current revision and accepts canonical history',async()=>{
    const e=historyUndoFixture594();
    await e.ctx.deleteCanvasLogEntry('one');
    assert.equal(e.calls.length,1,'not accepting the toast never calls restore');
    assert.doesNotMatch(e.html(),/data-canvas-history-id="one"/);
    assert.equal(e.notices[0]?.action?.label,'common.undo');
    e.ctx.applyMergedServerCanvas(e.newer);
    e.node('other-node').x=456;
    e.ctx.observeSmartCanvasPending();
    const action=e.notices[0].action;
    await Promise.all([action.run(),action.run()]);
    assert.deepEqual(e.calls.slice(1),[['/api/project-library/unit-392/history/restore',{undo_id:historyUndoReceipt594,base_revision:9}]]);
    assert.match(e.html(),/data-canvas-history-id="one"/);
    assert.equal(e.logs().find(row=>row.id==='one').outputs[0].asset_id,'asset-a');
    assert.equal(e.node('other-node').x,456);
    assert.equal(evaluate(e.ctx,'smartCanvasPendingState().journal.hasPending()'),true);
    assert.ok(e.harness.toasts.includes('canvas.historyRestored'));
});

test('#594 delete-with-media restores the server record only, without reviving removed media',async()=>{
    const e=historyUndoFixture594({withMedia:true});
    await e.ctx.deleteCanvasLogEntry('one',true);
    assert.match(e.notices[0]?.message||'',/canvas\.historyUndoKeepsMediaInTrash/);
    await e.notices[0].action.run();
    assert.equal(e.calls.length,2);
    assert.deepEqual(e.logs().find(row=>row.id==='one').outputs,[]);
    assert.equal(e.node('one-node').images.length,0);
    assert.match(e.html(),/data-canvas-history-id="one"/);
});

test('#594 Undo alone starts the original unfinished slot after adopting the restored history',async()=>{
    const e=historyUndoFixture594();
    const base='/api/project-library/unit-392/image-result-downloads/one';
    const row=e.restored.history.find(entry=>entry.id==='one');
    const group={project_id:'unit-392',history_id:'one',task_id:'task-one',node_id:'one-node',status:'generated_pending_download',items:[
        {id:'saved',index:0,status:'succeeded',can_retrieve:false},
        {id:'unfinished',index:1,status:'pending',can_retrieve:true},
        {id:'discarded',index:2,status:'retired',can_retrieve:false},
    ]};
    Object.assign(row,{task_id:'task-one',download_restored:true,download_generation:'restore-one',download:group});
    loadModules(e.ctx,['canvas-result-retrieval.js']);
    e.ctx.canvasResultRetrieval.configure({getProjectId:()=> 'unit-392',getHistory:e.logs,repaint:()=>{},adoptCanonical:async()=>true});
    const projectFetch=e.ctx.fetch;
    e.ctx.fetch=async(url,options={})=>{
        if(!url.startsWith(base)) return projectFetch(url,options);
        e.calls.push([url,options.body ? JSON.parse(options.body) : null]);
        assert.equal(e.logs().find(entry=>entry.id==='one')?.download_generation,'restore-one');
        return {ok:true,status:200,json:async()=>url===base ? group : {history_id:'one',status:'succeeded'}};
    };
    await e.ctx.deleteCanvasLogEntry('one');
    assert.equal(e.calls.length,1);
    await e.notices[0].action.run();
    assert.deepEqual(e.calls.slice(1),[
        ['/api/project-library/unit-392/history/restore',{undo_id:historyUndoReceipt594,base_revision:2}],
        [base,null],
        [`${base}/redownload`,{item_ids:['unfinished']}],
    ]);
});

test('#594 a 409 adopts the authoritative canvas, never retries or claims restoration',async()=>{
    const e=historyUndoFixture594({restoreStatus:409});
    await e.ctx.deleteCanvasLogEntry('one');
    assert.equal(e.notices[0]?.action?.label,'common.undo');
    await e.notices[0].action.run();
    assert.equal(e.calls.length,2);
    assert.equal(evaluate(e.ctx,'canvas.title'),'Conflict title');
    assert.equal(evaluate(e.ctx,'canvas.revision'),11);
    assert.doesNotMatch(e.html(),/data-canvas-history-id="one"/);
    assert.ok(e.harness.toasts.includes('canvas.historyRestoreConflict'));
    assert.ok(!e.harness.toasts.includes('canvas.historyRestored'));
});

test('#594 no action for absent or malformed receipts or an unsuccessful delete',async()=>{
    for(const options of [{receipt:null},{receipt:historyUndoReceipt594+'\n'},{receipt:{}},{accepted:false}]){
        const e=historyUndoFixture594(options);
        await e.ctx.deleteCanvasLogEntry('one');
        assert.equal(e.calls.length,1);
        assert.equal(e.notices.length,0);
        assert.equal(e.logs().some(row=>row.id==='one'),options.accepted===false);
    }
});

test('#594 a stale view action cannot send a restore from another project',async()=>{
    const e=historyUndoFixture594();
    await e.ctx.deleteCanvasLogEntry('one');
    assert.equal(e.notices[0]?.action?.label,'common.undo');
    evaluate(e.ctx,`canvasId='another'; canvas.id='another'; canvas.project_id='another';`);
    await e.notices[0].action.run();
    assert.equal(e.calls.length,1);
    assert.doesNotMatch(e.html(),/data-canvas-history-id="one"/);
});

test('#594 a late restore response cannot update a reopened view of the same project',async()=>{
    const e=historyUndoFixture594();
    await e.ctx.deleteCanvasLogEntry('one');
    assert.equal(e.notices[0]?.action?.label,'common.undo');
    const fetchRestore=e.ctx.fetch;
    let releaseResponse;
    const responseHeld=new Promise(resolve=>{releaseResponse=resolve;});
    e.ctx.fetch=async(...args)=>{
        const response=await fetchRestore(...args);
        await responseHeld;
        return response;
    };
    const pending=e.notices[0].action.run();
    assert.equal(e.calls.length,2);
    evaluate(e.ctx,`smartCanvasPendingState.current=null;`);
    e.ctx.applyMergedServerCanvas(e.newer);
    releaseResponse();
    await pending;
    assert.equal(evaluate(e.ctx,'canvas.revision'),9);
    assert.doesNotMatch(e.html(),/data-canvas-history-id="one"/);
    assert.ok(!e.harness.toasts.includes('canvas.historyRestored'));
});

test('#594 expired receipt reports the unavailable restore without editing history',async()=>{
    const e=historyUndoFixture594({restoreStatus:404});
    await e.ctx.deleteCanvasLogEntry('one');
    assert.equal(e.notices[0]?.action?.label,'common.undo');
    await e.notices[0].action.run();
    assert.equal(e.calls.length,2);
    assert.ok(e.harness.toasts.includes('canvas.historyRestoreUnavailable'));
    assert.doesNotMatch(e.html(),/data-canvas-history-id="one"/);
});
