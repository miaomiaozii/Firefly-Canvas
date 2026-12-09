import test from 'node:test';
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import {createCanvasContext,loadModules,evaluate} from './harness.mjs';

const source=readFileSync(new URL('../../static/js/smart-canvas.js',import.meta.url),'utf8');
const dto=(overrides={})=>({project_id:'p',history_id:'h',node_id:'n',task_id:'t',status:'download_failed',items:[0,1,2,3].map(index=>({id:`private-${index}`,index,output_id:index===0?'o0':null,status:index===0?'succeeded':'failed',can_retrieve:index!==0,remaining_seconds:90,expiry_estimated:false,error:''})),...overrides});
const log={id:'h',task_id:'t',result_node_id:'n',outputs:[]};
const response=data=>({ok:true,json:async()=>data});
const tick=()=>new Promise(resolve=>setImmediate(resolve));
async function setup(group=dto()) {
    const {ctx,harness}=createCanvasContext();
    harness.element('smartHistoryList');
    loadModules(ctx,['canvas-node-types.js','canvas-core.js','canvas-state.js','canvas-result-retrieval.js','canvas-media-history.js']);
    const calls=[], state={project:'p',history:[structuredClone(log)],group,adoptions:[]};
    ctx.fetch=async(url,options={})=>{calls.push({url,options});return response(options.method ? state.group : {groups:[state.group]});};
    const api=ctx.canvasResultRetrieval;
    api.configure({getProjectId:()=>state.project,getHistory:()=>state.history,adoptCanonical:async p=>{state.adoptions.push(p);return true;},repaint:()=>{}});
    await api.refresh();
    return {ctx,harness,calls,state,api};
}

async function openRetrievalPanel(api,harness) {
    const badge = harness.element('smartRetrievalToggle');
    const panel = harness.element('smartRetrievalPanel');
    const close = harness.makeElement();
    panel.querySelector = selector => selector === '[data-retrieval-close]' ? close : null;
    await api.refresh();
    badge.onclick();
    return panel;
}

test('#614 Alt+R opens retrieval without editing or requesting any retrieval action', async () => {
    const {api,ctx,harness,calls} = await setup();
    const badge = harness.element('smartRetrievalToggle');
    const panel = harness.element('smartRetrievalPanel');
    const focused = [];
    const close = harness.makeElement();
    close.focus = () => focused.push('close');
    badge.focus = () => focused.push('badge');
    panel.querySelector = selector => selector === '[data-retrieval-close]' ? close : null;
    await api.refresh();
    assert.equal(badge.getAttribute('aria-keyshortcuts'),'Alt+R');
    assert.match(badge.title,/Alt\+R/);
    const press = (more={}) => {
        let consumed = false;
        const event = {key:'r',altKey:true,target:{},preventDefault(){consumed=true;},stopPropagation(){},...more};
        for(const handler of harness.documentListeners.get('keydown') || []) handler(event);
        return consumed;
    };
    assert.equal(press({isComposing:true}),false);
    assert.equal(press({repeat:true}),false);
    assert.equal(press({ctrlKey:true}),false);
    assert.equal(press({target:{isContentEditable:true}}),false);
    ctx.FireflyEscapeStack = {size:1};
    assert.equal(press(),false);
    ctx.FireflyEscapeStack = {size:0};
    harness.querySelectorAll('dialog[open]', [harness.makeElement('dialog')]);
    assert.equal(press(),false);
    harness.querySelectorAll('dialog[open]', []);
    api.configure({writeLocked:()=>true});
    assert.equal(press(),false);
    api.configure({writeLocked:()=>false});
    assert.equal(press(),true);
    assert.equal(panel.hidden,false);
    assert.deepEqual(focused,['close']);
    assert.equal(press(),true);
    assert.equal(panel.hidden,true);
    assert.deepEqual(focused,['close','badge']);
    badge.hidden = true;
    assert.equal(press(),false);
    await tick();
    assert.ok(calls.every(call=>!call.options.method));
});

function retrievalStatus(html,id) {
    const match = new RegExp(`data-retrieval-slot="${id}"[^>]*>(?:<span>(?:<span aria-hidden="true">([^<]*)</span>)?)?<span role="status">([^<]*)</span>`).exec(html);
    return match && (match[1] || '') + match[2];
}
const retrievalNode = (api,node={id:'n',images:[]}) => api.nodeHtml(node,{cols:2,thumb:192,gridHeight:300},()=>'<saved/>');

test('#639 R08 canonical archived output updates the project count before the queue refresh', async () => {
    const items = ['saved','other'].map((output_id,index) => ({id:`slot-${index}`,index,output_id,status:'pending',can_retrieve:true}));
    const {api,harness,state,calls} = await setup(dto({items}));
    const badge = harness.element('smartRetrievalToggle');
    const panel = await openRetrievalPanel(api,harness);
    assert.equal(badge.getAttribute('aria-label'),'2 张待取回');
    const requests = calls.length;
    state.history = [{...log,outputs:[{output_id:'saved',asset_id:'asset-existing'}]}];
    api.sync();
    assert.equal(badge.getAttribute('aria-label'),'1 张待取回');
    assert.equal(retrievalStatus(panel.innerHTML,'slot-0'),'第 1 张原图 · 已保存');
    assert.equal(retrievalStatus(panel.innerHTML,'slot-1'),'第 2 张原图 · 待取回');
    await api.retrieve('h',['slot-0']);
    assert.equal(calls.length,requests,'the stale slot cannot be downloaded again');
});

test('#614 node and panel label sparse, mixed originals by their batch slots, not the presented order',async()=>{
    const group=dto({total:4,items:[
        {...dto().items[2],index:6,candidate_index:0,status:'retrying',can_retrieve:false},
        dto().items[0],
        {...dto().items[3],index:4,status:'unavailable',can_retrieve:false},
        {...dto().items[1],index:2,output_id:'deleted'},
    ]});
    const {api,ctx,state,harness,calls}=await setup(group);
    state.history=[{...log,deletedOutputTombstones:[{deleted_output_id:'deleted'}]}];
    const other=dto({history_id:'other',node_id:'other-n',task_id:'other-t',items:[{...dto().items[2],index:0}]});
    ctx.fetch=async(url,options={})=>{calls.push({url,options});return response({groups:[group,other]});};
    const panel=await openRetrievalPanel(api,harness);
    const nodeHtml=retrievalNode(api,{id:'n',images:[{output_id:'o0',output_order:0}]});
    const [first,second]=Array.from(panel.innerHTML.matchAll(/<section[^>]*>(.*?)<\/section>/g),match=>match[1]);
    for(const html of [nodeHtml,first]) {
        assert.equal(retrievalStatus(html,'private-2'),'第 7 张原图 · 重试下载中');
        assert.equal(retrievalStatus(html,'private-3'),'第 5 张原图 · 已确认无法取回');
        assert.doesNotMatch(html,/private-1|总数未知|Total unknown|第 7 张原图\s*\//);
    }
    assert.match(nodeHtml,/<saved\/>/);
    assert.equal(retrievalStatus(first,'private-0'),'第 1 张原图 · 已保存');
    assert.equal(retrievalStatus(second,'private-2'),'第 1 张原图 · 取回失败，可重试');
    assert.match(second,/重新取回<\/button>/);
    assert.doesNotMatch(panel.innerHTML,/重新生成<\/button>/);
    api.configure({writeLocked:()=>true});
    await api.retrieve('h',['private-2']);
    await api.retrieve('other',['private-2'],true);
    assert.ok(calls.every(call=>!call.options.method));
    await tick();
});

test('#614 missing or colliding ordinals keep truthful status even after a sibling is hidden',async()=>{
    const group=dto({items:[
        {...dto().items[1],index:undefined,result_index:0,output_index:1,candidate_index:2},
        {...dto().items[2],index:4,status:'downloading',can_retrieve:false},
        {...dto().items[3],index:4,output_id:'deleted'},
        {...dto().items[0],index:8,status:'pending',can_retrieve:true},
    ]});
    const {api,state,harness}=await setup(group);
    state.history=[{...log,deletedOutputTombstones:[{output_id:'deleted'}]}];
    const panel=await openRetrievalPanel(api,harness);
    for(const html of [panel.innerHTML,retrievalNode(api,{id:'n',images:[{output_id:'another',output_order:4}]})]) {
        assert.equal(retrievalStatus(html,'private-1'),'取回失败，可重试');
        assert.equal(retrievalStatus(html,'private-2'),'下载中');
        assert.equal(retrievalStatus(html,'private-0'),'第 9 张原图 · 待取回');
        assert.doesNotMatch(html,/private-3|第 5 张|原结果 NaN|总数未知/);
    }
    await tick();
});

test('#614 active grid cell indices cannot override the retrieval ordinal',async()=>{
    const group=dto({items:[{...dto().items[1],index:0,candidate_index:3}]});
    const {api,ctx}=await setup(group);
    const listed=api.historyGroup(log);
    const row=api.activeSlots({id:'n'},'t',4).rows.get(3);
    const cell=api.slotHtml(listed,row.item,'width:192px;height:144px',3);
    assert.equal(retrievalStatus(cell,'private-1'),'第 1 张原图 · 取回失败，可重试');
    assert.match(cell,/aria-label="第 1 张原图"/);
    ctx.StudioI18n={lang:()=> 'en',t:key=>({
        'smart.retrievalOriginalOrdinal':'Source <{n}>',
        'smart.retrievalStatusFailed':'Localized failure & retry',
    })[key] || key};
    assert.equal(retrievalStatus(api.slotHtml(listed,row.item),'private-1'),'Source &lt;1&gt; · Localized failure &amp; retry');
});

test('single slot sends only private queue ID, canonical adoption, no asset or node mutation',async()=>{
    const {api,calls,state}=await setup();
    const node={id:'n',pendingTasks:[{taskId:'t',download:{history_id:'h'}}],images:[{output_id:'o0',asset_id:'keep',output_order:0}]};
    const before=JSON.stringify(node);
    assert.ok(api.nodeHtml(node,{cols:2,thumb:192,gridHeight:300},()=>'<saved/>').includes('<saved/>'));
    await api.retrieve('h',['private-1']);
    const post=calls.filter(c=>c.options.method);
    assert.equal(post.length,1);
    assert.equal(post[0].url,'/api/project-library/p/image-result-downloads/h/redownload');
    assert.deepEqual(JSON.parse(post[0].options.body),{item_ids:['private-1']});
    assert.deepEqual(state.adoptions,['p']);
    assert.equal(JSON.stringify(node),before);
    assert.ok(calls.every(c=>!c.url.includes('generation')));
});

test('batch exact IDs, de-duplicates parallel views, queues disjoint single slots',async()=>{
    const {api,calls,ctx,state}=await setup();
    let release;
    ctx.fetch=async(url,options={})=>{calls.push({url,options});if(calls.filter(c=>c.options.method).length===1) await new Promise(r=>release=r);return response(state.group);};
    const one=api.retrieve('h',['private-1','private-1']); await tick();
    const duplicate=api.retrieve('h',['private-1']);
    const batch=api.retrieve('h',['private-2','private-3','foreign']);
    release(); await Promise.all([one,duplicate,batch]);
    assert.deepEqual(calls.filter(c=>c.options.method).map(c=>JSON.parse(c.options.body).item_ids),[['private-1'],['private-2','private-3']]);
});

test('#594 resumes only still-pending items from the restored receipt',async()=>{
    const item=(index,status,can_retrieve)=>({...dto().items[index],status,can_retrieve});
    const restored=dto({items:[item(0,'succeeded',false),item(1,'pending',true),item(2,'pending',true),item(3,'pending',true)]});
    const {api,state,calls,ctx}=await setup();
    state.history=[{...log,download_restored:true,download_generation:'restored',download:restored,
        deletedOutputTombstones:[{output_id:'removed-original'}]}];
    restored.items[3].output_id='removed-original';
    const listed={...restored,items:[restored.items[0],restored.items[1],item(2,'unavailable',false),restored.items[3],
        {id:'new-slot',index:4,status:'pending',can_retrieve:true}]};
    ctx.fetch=async(url,options={})=>{calls.push({url,options});return response(listed);};
    await api.resumeRestoredHistory('p','h','restored',()=>true);
    assert.deepEqual(calls.slice(1).map(({url,options})=>[url,options.method ? JSON.parse(options.body) : null]),[
        ['/api/project-library/p/image-result-downloads/h',null],
        ['/api/project-library/p/image-result-downloads/h/redownload',{item_ids:['private-1']}],
    ]);
    assert.deepEqual(state.adoptions,['p']);
});

test('#594 waits for the old worker, then rechecks the current view and receipt before dispatch',async()=>{
    const {api,state,calls,ctx}=await setup();
    let releaseOld;
    ctx.fetch=async(url,options={})=>{
        calls.push({url,options});
        if(options.method) await new Promise(resolve=>{releaseOld=resolve;});
        return response(state.group);
    };
    const old=api.retrieve('h',['private-1']); await tick();
    const snapshot=dto();
    snapshot.items[1].status='pending';
    state.history=[{...log,download_restored:true,download_generation:'restored',download:snapshot}];
    let open=true;
    const resume=api.resumeRestoredHistory('p','h','restored',()=>open);
    await tick();
    assert.equal(calls.length,2,'an older retrieval is still settling');
    open=false;
    releaseOld(); await Promise.all([old,resume]);
    assert.equal(calls.length,2);
});

test('#594 old queued selections cannot run on the replacement, but Undo can',async()=>{
    const {api,state,calls,ctx}=await setup();
    state.history=[{...log,download_generation:'old'}];
    const group=dto();
    group.items[1].status='pending'; group.items[2].status='pending';
    let releaseOld;
    ctx.fetch=async(url,options={})=>{
        calls.push({url,options});
        if(calls.length===2) await new Promise(resolve=>{releaseOld=resolve;});
        return response(group);
    };
    const old=api.retrieve('h',['private-1']); await tick();
    const queued=api.retrieve('h',['private-2']);
    state.history=[{...log,download_restored:true,download_generation:'restored',download:group}];
    const resume=api.resumeRestoredHistory('p','h','restored',()=>true);
    await tick();
    assert.equal(calls.length,2);
    releaseOld(); await Promise.all([old,queued,resume]);
    assert.deepEqual(calls.filter(c=>c.options.method).map(c=>JSON.parse(c.options.body).item_ids),[['private-1'],['private-1','private-2']]);
});

test('#594 a newer generation during queue lookup cancels the intended resume',async()=>{
    const {api,state,calls,ctx}=await setup();
    const snapshot=dto();
    snapshot.items[1].status='pending';
    const receipt={...log,download_restored:true,download_generation:'restored',download:snapshot};
    state.history=[receipt];
    ctx.fetch=async(url,options={})=>{
        calls.push({url,options});
        state.history=[{...receipt,download_generation:'another'}];
        return response(dto());
    };
    await api.resumeRestoredHistory('p','h','restored',()=>true);
    assert.equal(calls.length,2);
    assert.equal(calls[1].options.method,undefined);
    assert.deepEqual(state.adoptions,[]);
});

test('history/task/node/project identity all required; node ID alone grants no action',async()=>{
    const {api,state,calls}=await setup();
    for(const altered of [{...log,id:'other'},{...log,task_id:'other'},{...log,result_node_id:'other'}]) assert.equal(api.historyGroup(altered),null);
    assert.equal(api.nodeGroup({id:'n',pendingTasks:[{taskId:'old',download:{history_id:'h'}}]}),null);
    state.history=[{...log,task_id:'foreign'}]; await api.retrieve('h',['private-1']);
    assert.equal(calls.filter(c=>c.options.method).length,0);
    state.project='other'; api.sync();
    assert.equal(api.historyGroup(log),null);
});

test('late project response cannot populate new project, including switch back',async()=>{
    const {api,ctx,state}=await setup(); let release;
    let first=true;
    ctx.fetch=async()=>{if(first){first=false;await new Promise(r=>release=r);return response({groups:[dto()]});}return response({groups:[]});};
    const old=api.refresh(); await tick(); state.project='q'; api.sync(); state.project='p'; api.sync(); release(); await old;
    assert.equal(api.historyGroup(log),null);
});

test('mixed expiry independently renders recoverable, confirmed unavailable, byte metrics, no invented percent',async()=>{
    const group=dto(); group.items[1]={...group.items[1],status:'expired',can_retrieve:true,remaining_seconds:0}; group.items[2]={...group.items[2],status:'unavailable',can_retrieve:false,error:'expired token'}; group.items[3]={...group.items[3],status:'downloading',can_retrieve:false,downloaded_bytes:20*1024*1024,total_bytes:null};
    const {api}=await setup(group);
    const a=api.slotHtml(group,group.items[1]),b=api.slotHtml(group,group.items[2]),c=api.slotHtml(group,group.items[3]);
    assert.match(a,/仍可查询原结果/); assert.doesNotMatch(a,/ disabled/);
    assert.match(b,/已确认无法取回/); assert.doesNotMatch(b,/<button|data-retrieval-item=/);
    assert.match(c,/20\.0 MB/); assert.doesNotMatch(c,/%/);
    assert.match(api.summaryHtml(group),/全部取回（2）/);
});

test('#660 panel shows expiry only while retrieval is unresolved', async () => {
    const cases = [
        ['unavailable', false, 0, '已确认无法取回', ''],
        ['expired', false, 5400, '链接已过期', ''],
        ['succeeded', false, null, '已保存', ''],
        ['pending', true, 5400, '待取回', '剩余约 1 小时 30 分'],
        ['expired', true, 0, '链接已过期，仍可查询原结果', '即将过期'],
        ['downloading', false, null, '下载中', '有效期未知'],
        ['failed', true, 90, '取回失败，可重试', '剩余 2 分钟'],
    ];
    const items = cases.map(([status,can_retrieve,remaining_seconds],index) => ({
        id:`expiry-${index}`, index, status, can_retrieve, remaining_seconds,
        output_id:status === 'succeeded' ? 'already-saved' : null,
    }));
    const {api,harness,state} = await setup(dto({items}));
    state.history = [{...log,outputs:[{output_id:'already-saved',asset_id:'asset-saved'}]}];
    const panel = await openRetrievalPanel(api,harness);
    assert.deepEqual(cases.map((_, index) => {
        const id = `expiry-${index}`;
        const slot = (panel.innerHTML.split(`data-retrieval-slot="${id}"`)[1]?.split('</div>')[0] ?? '').replace(/<span class="retrieval-seg">([^<]*)<\/span>/g, '$1');
        return [retrievalStatus(panel.innerHTML,id)?.split(' · ').at(-1), slot.match(/<small>([^<]*)<\/small>/)?.[1] ?? ''];
    }), cases.map(([, , , phase, expiry]) => [phase, expiry]));
});

test('partial success updates batch count without covering unavailable sibling',async()=>{
    const {api,state}=await setup();
    assert.match(api.summaryHtml(state.group),/全部取回（3）/);
    state.group=structuredClone(state.group); state.group.items[1].status='succeeded'; state.group.items[1].can_retrieve=false; state.group.items[2].status='unavailable'; state.group.items[2].can_retrieve=false;
    await api.retrieve('h',['private-1','private-2','private-3']);
    const group=api.historyGroup(log);
    assert.doesNotMatch(api.summaryHtml(group),/全部取回/);
    assert.match(api.slotHtml(group,group.items[2]),/已确认无法取回/);
});

test('actual node body renderer prioritizes retrieval over failed generation actions and preserves 192×144 gap12',async()=>{
    const {ctx,api}=await setup(dto({items:dto().items.map(i=>({...i,status:'failed',can_retrieve:true,output_id:null}))}));
    loadModules(ctx,['canvas-generation-tasks.js']);
    for(const name of ['generationTimeMs','projectGenerationTaskInfo','deriveImageNodeState','nodeBodyHtml']) {const start=source.indexOf(`function ${name}(`); evaluate(ctx,source.slice(start,source.indexOf('\n}',start)+2));}
    evaluate(ctx,'canvas={history:[{type:"online-image",result_node_id:"n",status:"failed"}],format:"firefly-canvas-v1"}');
    Object.assign(ctx,{isSmartAgentTaskNode:()=>false,isSmartConversationNode:()=>false,isSmartAgentNode:()=>false,imageForDisplay:x=>x});
    const node={id:'n',type:'smart-image',images:[],pendingTasks:[{taskId:'t',download:{history_id:'h'}}],failedGenerationTasks:[{error:'failed'}]};
    const before=JSON.stringify(node);
    const view=ctx.deriveImageNodeState({node,retrieval:api.nodeView(node)});
    const html=ctx.nodeBodyHtml(node,{cols:2,rows:2,thumb:192,gridHeight:300},view);
    assert.equal((html.match(/data-retrieval-slot=/g)||[]).length,4);
    assert.match(html,/width:192px;height:144px/); assert.match(html,/gap:12px/);
    assert.doesNotMatch(html,/data-image-task-retry|重新生成<\/button>/);
    assert.equal(JSON.stringify(node),before);
    const buttons=['private-0','private-1'].map(id=>({dataset:{retrievalHistory:'h',retrievalItem:id}}));
    api.bind({querySelectorAll:()=>buttons}); let stopped=0; await buttons[1].onclick({stopPropagation(){stopped++;}}); assert.equal(stopped,1);
});

test('actual history renderer retains existing thumbnail classes and binds retrieval event IDs',async()=>{
    const {ctx,api,harness,calls}=await setup(dto({items:dto().items.map(i=>({...i,status:'failed',can_retrieve:true,output_id:null}))}));
    Object.assign(ctx,{smartHistorySizeSummary:()=>'',smartHistoryResolutionTier:()=>'',historyLogModelMeta:()=>({}),formatRunDuration:()=>'',trf:x=>x,ico:()=>'',smartHistoryList:harness.makeElement()});
    evaluate(ctx,'canvas={history:[],format:"firefly-canvas-v1"}');
    const html=ctx.smartHistoryLogCardHtml({...log,outputs:[],status:'failed'},0);
    assert.match(html,/4 张待取回/); assert.equal((html.match(/retrieval-history-slot/g)||[]).length,4);
    assert.match(html,/class="log-thumb-square"/); assert.doesNotMatch(html,/data-history-retry-task/);
    const button={dataset:{retrievalHistory:'h',retrievalItem:'private-2'}};
    harness.element('smartHistoryList').querySelectorAll=selector=>selector==='[data-retrieval-history]'?[button]:[];
    // Real bindSmartHistoryWindow wires retrieval first; unrelated image/clipboard binders are inert fixtures.
    ctx.bindSmartPreviewImageFallbacks=()=>{};ctx.bindLongContentHistoryTriggers=()=>{};ctx.refreshIcons=()=>{};
    ctx.smartHistoryList.addEventListener=()=>{};
    ctx.smartHistoryList.querySelector=()=>null;
    ctx.bindSmartHistoryWindow();
    await button.onclick({stopPropagation(){}});
    assert.deepEqual(JSON.parse(calls.find(c=>c.options.method).options.body),{item_ids:['private-2']});
});

test('request and canonical adoption failures remain visible; no fallback generation request',async()=>{
    const {api,ctx,state,calls}=await setup();
    ctx.fetch=async(url,options)=>{calls.push({url,options});return {ok:false,status:409,json:async()=>({detail:'identity changed'})};};
    await api.retrieve('h',['private-1']); assert.match(api.summaryHtml(state.group),/identity changed/);
    ctx.fetch=async()=>response(state.group);api.configure({adoptCanonical:async()=>false});
    await api.retrieve('h',['private-1']);assert.match(api.summaryHtml(state.group),/画布同步未确认/);
});

test('four original slots with two saved keep exact order and normal output identities',async()=>{
    const group=dto();group.items[1]={...group.items[1],status:'succeeded',can_retrieve:false,output_id:'o1'};
    const {api}=await setup(group);
    const saved=[{output_id:'o1',asset_id:'asset1',output_order:1},{output_id:'o0',asset_id:'asset0',output_order:0}];
    const before=JSON.stringify(saved),rows=api.slots(group,saved);
    assert.deepEqual(Array.from(rows,row=>row.output?.asset_id || row.item.id),['asset0','asset1','private-2','private-3']);
    assert.match(api.summaryHtml(group),/全部取回（2）/); assert.equal(JSON.stringify(saved),before);
});

test('unproved Agent task card receives no actions; matching original task/result/history does',async()=>{
    const {ctx}=await setup();loadModules(ctx,['canvas-agent-tui.js']);
    Object.assign(ctx,{ico:()=>'',trf:x=>x,agentTaskStatusText:x=>x});evaluate(ctx,'canvas={history:[{id:"h",task_id:"t",result_node_id:"n"}]}');
    const node={id:'card',task_id:'other',result_node_id:'n',error:'download failed'};
    assert.doesNotMatch(ctx.agentTaskNodeBodyHtml(node),/data-retrieval-history/);
    const html=ctx.agentTaskNodeBodyHtml({...node,task_id:'t'});
    assert.match(html,/data-retrieval-history="h"/);assert.doesNotMatch(html,/data-image-task-retry/);
});

test('toolbar server group outside client history window posts only its own selected IDs',async()=>{
    const {api,state,harness,calls}=await setup(); state.history=[];
    const badge=harness.element('smartRetrievalToggle'),panel=harness.element('smartRetrievalPanel');
    const close=harness.makeElement(),button={dataset:{retrievalHistory:'h',retrievalAll:'1'}};
    panel.querySelector=selector=>selector==='[data-retrieval-close]'?close:null;
    panel.querySelectorAll=selector=>selector==='[data-retrieval-history]'?[button]:[];
    await api.refresh(); badge.onclick(); await tick();
    await button.onclick({stopPropagation(){}});
    assert.deepEqual(JSON.parse(calls.find(c=>c.options.method)?.options.body || 'null'),{item_ids:['private-1','private-2','private-3']});
    assert.equal(api.nodeGroup({id:'n',pendingTasks:[{taskId:'t',download:{history_id:'h'}}]}),null);
});

test('#606 retiring a local submission changes the badge without touching four server originals',async()=>{
    const group=dto();
    group.items[0]={...group.items[0],status:'failed',can_retrieve:true,output_id:null};
    const {api,harness,state,calls}=await setup(group);
    state.history=[];
    let unverified='1 笔提交待确认';
    const badge=harness.element('smartRetrievalToggle');
    api.configure({getUnverifiedSubmissionLabel:()=>unverified});
    api.sync();
    assert.equal(badge.getAttribute('aria-label'),'4 张待取回 · 1 笔提交待确认');
    assert.equal(badge.title,'4 张待取回 · 1 笔提交待确认 · 取回面板（Alt+R）');
    unverified='';
    api.sync();
    assert.equal(badge.getAttribute('aria-label'),'4 张待取回');
    assert.equal(badge.title,'4 张待取回 · 取回面板（Alt+R）');
    assert.equal(badge.hidden,false);
    assert.ok(calls.every(call=>call.options?.method !== 'POST'));
});

for(const [status,expectedOriginals] of [['expired',''],['unavailable',''],['succeeded',''],['pending','4 张待取回']]){
    test(`#646 toolbar badge with all originals ${status}`,async()=>{
        const group=dto({items:dto().items.map(item=>({...item,status,can_retrieve:status==='pending'}))});
        const {api,ctx,harness,calls}=await setup(group),badge=harness.element('smartRetrievalToggle');
        const label=harness.element('smartRetrievalCount');
        await api.refresh();
        const hint='取回面板（Alt+R）';
        function expectBadge(expected, title){
            assert.equal(label.textContent,expected);
            assert.equal(badge.getAttribute('aria-label'),expected);
            assert.equal(badge.title,title);
            assert.equal(badge.hidden,expected==='');
            assert.equal(badge.getAttribute('aria-keyshortcuts'),'Alt+R');
        }
        expectBadge(expectedOriginals,expectedOriginals ? `${expectedOriginals} · ${hint}` : hint);

        let unverified='4 笔提交待确认';
        api.configure({getUnverifiedSubmissionLabel:()=>unverified});
        api.sync();
        const combined=expectedOriginals ? `${expectedOriginals} · 4 笔提交待确认` : '4 笔提交待确认';
        expectBadge(combined,`${combined} · ${hint}`);

        ctx.fetch=async()=>({ok:false,json:async()=>({detail:'offline for this test'})});
        await api.refresh();
        expectBadge('取回列表读取失败 · 4 笔提交待确认',`取回列表读取失败 · 4 笔提交待确认 · ${hint}`);
        unverified='';
        api.sync();
        expectBadge('取回列表读取失败',`取回列表读取失败 · ${hint}`);
        assert.ok(calls.every(call=>!call.options.method));
    });
}

test('#646 an open panel stays until the user closes it, even when nothing is left to retrieve',async()=>{
    const {api,harness,state}=await setup(),badge=harness.element('smartRetrievalToggle'),label=harness.element('smartRetrievalCount');
    const panel=await openRetrievalPanel(api,harness),close=panel.querySelector('[data-retrieval-close]');
    // Opening starts its own refresh; let it settle before the list changes.
    await api.refresh();
    assert.equal(label.textContent,'3 张待取回');assert.equal(panel.hidden,false);
    state.group=dto({items:dto().items.map(item=>item.status==='succeeded'?item:{...item,status:'unavailable',can_retrieve:false})});
    await api.refresh();
    assert.equal(label.textContent,'');
    assert.equal(badge.hidden,false);
    assert.equal(panel.hidden,false);
    assert.equal(badge.getAttribute('aria-expanded'),'true');
    assert.match(panel.innerHTML,/data-retrieval-group="h"/);
    assert.equal(badge.title,'取回面板（Alt+R）');
    close.onclick();
    assert.equal(panel.hidden,true);
    assert.equal(badge.hidden,true);
});

test('three saved plus confirmed unavailable is an outcome, not one awaiting retrieval',async()=>{
    const group=dto();group.items.forEach((item,index)=>Object.assign(item,{status:index===3?'unavailable':'succeeded',can_retrieve:false}));
    const {api}=await setup(group),html=api.summaryHtml(group);
    assert.doesNotMatch(html,/待取回|全部取回/); assert.match(html,/3.*已保存/); assert.match(html,/1.*无法取回/);
});

test('four in-flight originals retain disabled batch count; partial completion shows three remaining and each outcome',async()=>{
    const group=dto({items:dto().items.map(item=>({...item,status:'failed',can_retrieve:true}))});
    const {api,ctx,state}=await setup(group);let release;
    ctx.fetch=async()=>{await new Promise(r=>release=r);return response(state.group);};
    const run=api.retrieve('h',group.items.map(item=>item.id));await tick();
    let html=api.summaryHtml(group);assert.match(html,/全部取回（4）/);assert.match(html,/disabled/);
    state.group=structuredClone(group);state.group.items[0].status='succeeded';state.group.items[0].can_retrieve=false;
    release();await run;
    const next=api.historyGroup(log);html=api.summaryHtml(next);assert.match(html,/全部取回（3）/);assert.match(html,/1.*已保存/);
    assert.match(api.slotHtml(next,next.items[0]),/已保存/);assert.match(api.slotHtml(next,next.items[1]),/取回失败/);
});

test('real sync fetches next project immediately despite old scheduled timer and ignores stale response',async()=>{
    const {api,ctx,state,calls}=await setup();let release;
    ctx.fetch=async(url)=>{calls.push({url,options:{}});if(url.includes('/p/')) {await new Promise(r=>release=r);return response({groups:[dto()]});}return response({groups:[dto({project_id:'q',history_id:'hq'})]});};
    const old=api.refresh();await tick();state.project='q';api.sync();await tick();
    assert.ok(calls.some(call=>call.url.includes('/q/')));assert.ok(api.historyGroup({...log,id:'hq'}));
    release();await old;assert.equal(api.historyGroup(log),null);assert.ok(api.historyGroup({...log,id:'hq'}));
});

test('in-flight poll publishes saved/unavailable outcomes immediately and keeps exact remaining count',async()=>{
    const group=dto({items:dto().items.map(item=>({...item,status:'failed',can_retrieve:true}))});
    const {api,ctx,state,harness}=await setup(group);let release;
    ctx.fetch=async(url,options={})=>{if(options.method) await new Promise(r=>release=r);return response(options.method?state.group:{groups:[state.group]});};
    const run=api.retrieve('h',group.items.map(item=>item.id));await tick();
    assert.ok(harness.timers.some(timer=>!timer.cancelled && timer.ms===1000));
    state.group=structuredClone(group);Object.assign(state.group.items[0],{status:'succeeded',can_retrieve:false});
    await api.refresh();let next=api.historyGroup(log);
    assert.match(api.slotHtml(next,next.items[0]),/已保存/);assert.match(api.summaryHtml(next),/全部取回（3）/);
    Object.assign(state.group.items[1],{status:'unavailable',can_retrieve:false});await api.refresh();next=api.historyGroup(log);
    assert.match(api.slotHtml(next,next.items[1]),/已确认无法取回/);assert.match(api.summaryHtml(next),/全部取回（2）/);
    release();await run;
});

test('a fired poll timer cannot block the next project sync initial fetch',async()=>{
    const {api,ctx,state,harness,calls}=await setup();
    ctx.fetch=async(url,options={})=>{calls.push({url,options});return response({groups:[dto({project_id:state.project})]});};
    assert.equal(harness.advanceTimers(),1);await tick();state.project='q';api.sync();await tick();
    assert.ok(calls.some(call=>call.url.includes('/q/')));
    assert.equal(api.historyGroup(log).project_id,'q');
});

test('output order cannot substitute a different durable output ID',async()=>{
    const {api,state}=await setup();
    const rows=api.slots(state.group,[{output_id:'other-occurrence',output_order:0,asset_id:'foreign'}]);
    assert.equal(rows[0].item.id,'private-0');
    assert.equal(rows.filter(row=>row.output).length,1);
});

test('layout contains summary inside bounded node flow and uses existing toolbar icon styling',()=>{
    const css=readFileSync(new URL('../../static/css/canvas-result-retrieval.css',import.meta.url),'utf8');
    assert.doesNotMatch(css,/top:100%|left:648px/);
    const html=readFileSync(new URL('../../static/smart-canvas.html',import.meta.url),'utf8');
    assert.match(html,/id="smartRetrievalToggle"[^>]*>[\s\S]*?<svg/);
});

test('CSS keeps button hit height and does not resize history or fonts',()=>{
    const css=readFileSync(new URL('../../static/css/canvas-result-retrieval.css',import.meta.url),'utf8');
    assert.match(css,/min-height:32px/);assert.doesNotMatch(css,/font-size:|font-family:|\.log-thumb-square\s*\{/);
});

// #665：节点卡每次重画都是新元素。按 slotHtml 真实输出的身份属性造一份新的「画布」。
function paintWorld(api,group,nodeId='n') {
    const cells=new Map();
    for(const item of group.items){
        const html=api.slotHtml(group,item);
        if(!html.includes('<details>')) continue;
        const attr=name=>html.match(new RegExp(`${name}="([^"]*)"`))?.[1];
        const slot={dataset:{retrievalSlot:attr('data-retrieval-slot'),retrievalSlotHistory:attr('data-retrieval-slot-history')}};
        const body={scrollTop:0,isConnected:true};
        const details={open:false,querySelector:()=>body,closest:selector=>selector==='.image-node'?{dataset:{id:nodeId}}:slot};
        cells.set(item.id,{details,body});
    }
    api.bind({id:'world',querySelectorAll:selector=>selector==='.retrieval-slot details'?[...cells.values()].map(cell=>cell.details):[]});
    return cells;
}
const failedGroup=()=>dto({items:dto().items.map((item,index)=>({...item,status:'failed',can_retrieve:true,output_id:null,error:`why-${index}`}))});
const openAndScroll=(cell,top)=>{cell.details.open=true;cell.details.ontoggle();cell.body.scrollTop=top;cell.body.onscroll();};
const view=cells=>[...cells].map(([id,{details,body}])=>[id,details.open,body.scrollTop]);

test('#665 an open error disclosure and its scroll position survive the redraw a poll causes',async()=>{
    const {api,state}=await setup(failedGroup());
    const first=paintWorld(api,state.group);
    openAndScroll(first.get('private-1'),40);
    state.group=structuredClone(state.group); state.group.items[2].downloaded_bytes=5*1024*1024;
    await api.refresh();
    const second=paintWorld(api,api.historyGroup(log));
    assert.deepEqual(view(second),[['private-0',false,0],['private-1',true,40],['private-2',false,0],['private-3',false,0]]);
    // 换下来的元素迟到的滚动事件读到 0，不能盖掉记住的位置；恢复展开触发的 toggle 也一样。
    Object.assign(first.get('private-1').body,{isConnected:false,scrollTop:0}); first.get('private-1').body.onscroll();
    second.get('private-1').details.ontoggle();
    assert.deepEqual(view(paintWorld(api,api.historyGroup(log)))[1],['private-1',true,40]);
});

test('#665 clicking the body of an unselected node still selects it, and the redraw keeps the disclosure open',async()=>{
    const {api,state}=await setup(failedGroup());
    const first=paintWorld(api,state.group);
    openAndScroll(first.get('private-1'),12);
    const slot={}; api.bind({querySelectorAll:selector=>selector==='.retrieval-slot, .retrieval-summary'?[slot]:[]});
    let stopped=0; slot.onclick({target:{closest:()=>null},stopPropagation(){stopped++;}});
    assert.equal(stopped,0);
    assert.deepEqual(view(paintWorld(api,state.group))[1],['private-1',true,12]);
});

test('#665 the record is per node and original, and is dropped on close or when the disclosure is gone',async()=>{
    const {api,state}=await setup(failedGroup());
    openAndScroll(paintWorld(api,state.group).get('private-1'),30);
    // 别的节点上同一张原图不跟着展开；那张画布里原节点的格子没了，记录随之丢掉。
    assert.equal(paintWorld(api,state.group,'other').get('private-1').details.open,false);
    assert.equal(paintWorld(api,state.group).get('private-1').details.open,false);
    const opened=paintWorld(api,state.group).get('private-1'); openAndScroll(opened,30);
    opened.details.open=false; opened.details.ontoggle();
    assert.equal(paintWorld(api,state.group).get('private-1').details.open,false);
    openAndScroll(paintWorld(api,state.group).get('private-1'),30);
    const cleared=structuredClone(state.group); cleared.items[1].error='';
    assert.equal(paintWorld(api,cleared).has('private-1'),false);
    assert.deepEqual(view(paintWorld(api,state.group))[1],['private-1',false,0]);
});

test('#665 panel and history cells keep their text off the dashed border; node-card cells keep their width',()=>{
    const css=readFileSync(new URL('../../static/css/canvas-result-retrieval.css',import.meta.url),'utf8');
    // 面板行高随内容增长，四边都留；历史缩略格尺寸固定，只能留左右。
    assert.match(css,/\.retrieval-project-slots > \.retrieval-slot \{[^}]*padding:8px;/);
    // 6px 是最长状态整句排进 224px 缩略格的上限，8px 会折出单字行。
    assert.match(css,/\.log-thumb-square \.retrieval-slot \{[^}]*padding-inline:6px;/);
    // 面板格内间距收到 2px，8 张的记录卡才放得进默认面板高度。
    assert.match(css,/\.retrieval-project-slots > \.retrieval-slot \{[^}]*gap:2px;/);
    assert.doesNotMatch(css,/\.log-thumb-square \.retrieval-slot \{[^}]*(padding:|padding-block)/);
    // 行宽收窄后状态会在词中间断开，所以这两处的序号单独占一行；节点卡不受影响。
    assert.match(css,/\n\.retrieval-project-slots > \.retrieval-slot > span:first-child > span\[aria-hidden\], \.log-thumb-square \.retrieval-slot > span:first-child > span\[aria-hidden\] \{ display:block; \}/);
    // #697：历史面板按最常见的成功卡定高，带取回格的卡缩略图会被压到约 130px：格内不留间距、按钮 28px，
    // 字节进度行与汇总条里和按钮 title 重复的提示收掉，剩余时间（第一个 small）必须一直可见。
    assert.match(css,/\.log-thumb-square \.retrieval-slot \{[^}]*gap:0;/);
    assert.match(css,/\n\.log-thumb-square \.retrieval-slot button \{ min-height:28px;/);
    assert.match(css,/\n\.log-thumb-square \.retrieval-slot small \+ small \{ display:none; \}/);
    assert.match(css,/\n\.log-main > \.retrieval-summary > small \{ display:none; \}/);
    // review 1366：部分成功记录里非首格不重复结果说明，带汇总条的首格收掉时间/输出数/ID 行（内容在 title 里）。
    assert.match(css,/\n\.retrieval-history-cell:not\(:has\(\.retrieval-summary\)\) \.log-partial-reason { display:none; }/);
    assert.match(css,/\n\.log-item\.partial:has\(\.retrieval-summary\) \.log-subline { display:none; }/);
    assert.doesNotMatch(css,/\.log-thumb-square \.retrieval-slot > small \{[^}]*display:none/);
    // 批量节点格子内宽只有 132px，通用类加内边距会让文字多折行、内容更高。
    assert.doesNotMatch(css,/(^|\n)\.retrieval-slot \{[^}]*padding/);
});
