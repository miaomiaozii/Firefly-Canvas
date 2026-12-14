import assert from 'node:assert/strict';
import test from 'node:test';
import {readFileSync} from 'node:fs';
import path from 'node:path';
import {evaluate, fromContext, JS_DIR, loadModules} from './harness.mjs';
import {editor as baseEditor, identity, event, declarations} from './smart-human-handlers-harness-392.mjs';

const source=readFileSync(path.join(JS_DIR,'smart-canvas.js'),'utf8');
function editor(nodes){
    const e=baseEditor(nodes);
    e.ctx.CSS={escape:value=>value};
    e.ctx.File=File;
    e.ctx.FormData=FormData;
    Object.assign(e.ctx,{smartNodeRunTokens:new Map(),smartRunTokens:new Map(),smartGenerationNodeRevisions:new Map(),smartHistoryModal:null});
    evaluate(e.ctx,declarations('canvas-agent-tui.js'));
    evaluate(e.ctx,source.split(/\r?\n/).filter(line=>/^const (?:MEDIA_|SMART_GROUP_ARRANGE_|SMART_UPLOAD_)\w+ =/.test(line)).join('\n'));
    return e;
}

const original=()=>({id:'original',type:'smart-prompt',...identity,userTouchedAt:700,promptEditedByUser:true,created_at:11,x:0,y:0,text:'keep'});

function editGraph(e){
    const graph=fromContext(evaluate(e.ctx, '({nodes:canvasState.nodes, connections:canvas.connections})'));
    graph.nodes.sort((a,b)=>a.id.localeCompare(b.id));
    graph.connections.sort((a,b)=>(a.id||'').localeCompare(b.id||''));
    return graph;
}

test('#568: accepted project mark changes paint cards before the next draw', ()=>{
    const e=editor([{id:'card',type:'smart-image',images:[{asset_id:'old',marked:true},{asset_id:'new'}]}]);
    evaluate(e.ctx,'rebuildMarkedAssetIdsFromNodeFlags()');
    const paints=[];
    e.ctx.render=()=>paints.push(e.node().images.map((item,index)=>
        e.ctx.imageMarkButtonHtml(item,index).includes(' image-marked')));
    const remote={...fromContext(evaluate(e.ctx,'canvas')),revision:2,updated_at:1300,
        nodes:[{id:'card',type:'smart-image',images:[{asset_id:'old'},{asset_id:'new',marked:true}]}]};
    assert.equal(e.ctx.applyMergedServerCanvas(remote),true);
    assert.deepEqual(fromContext(e.node().images.map(item=>!!item.marked)),[false,true]);
    assert.deepEqual(paints.map(row=>Array.from(row)),[[false,true]]);
    assert.deepEqual(fromContext(e.ctx.getMarkedAssetIds()),['new']);
});

test('#546: consecutive multi-deletes undo one whole selection at a time', async()=>{
    const e=editor(['a','b','c','d'].map((id,index)=>({...original(),id,x:index*180,text:`text ${id}`})));
    loadModules(e.ctx,['canvas-node-ops.js']);
    evaluate(e.ctx, "canvas.connections=[{id:'edge',from:'a',to:'d',kind:'input'}]; canvasState.nodes[3].inputNodeIds=['a'];");
    const handler=source.match(/    if\(\(e\.key === 'Delete' \|\| e\.key === 'Backspace'\)[\s\S]+?\n    }/)[0];
    evaluate(e.ctx,`globalThis.pressDelete = e => {${handler}\n};`);
    const remove=ids=>{
        evaluate(e.ctx,`canvasState.selectedIds=${JSON.stringify(ids)};canvasState.selectedId='';`);
        e.ctx.pressDelete({key:'Delete',target:null,preventDefault(){}});
    };
    const before=editGraph(e);
    remove(['a','b']);
    const afterFirst=editGraph(e);
    remove(['c','d']);
    assert.equal(editGraph(e).nodes.length,0);
    await e.ctx.performUndo();
    assert.deepEqual(editGraph(e),afterFirst);
    await e.ctx.performUndo();
    assert.deepEqual(editGraph(e),before);
    await e.ctx.performRedo();
    assert.deepEqual(editGraph(e),afterFirst);
    await e.ctx.performRedo();
    assert.equal(editGraph(e).nodes.length,0);
});

test('#546: group dissolution and selection deletion share one undo', async()=>{
    const e=editor([
        original(),
        {id:'group',type:'smart-group',x:200,y:10,items:['original'],images:[{url:'/kept.png',width:120,height:80}]},
        {...original(),id:'other',x:400},
    ]);
    loadModules(e.ctx,['canvas-node-ops.js']);
    const before=editGraph(e);
    await e.ctx.deleteCanvasNodeSelection(['group','other']);
    const after=editGraph(e);
    assert.equal(after.nodes.length,2);
    assert.ok(after.nodes.some(node=>node.id==='original'));
    assert.ok(after.nodes.some(node=>node.images?.[0].url==='/kept.png'));
    await e.ctx.performUndo();
    assert.deepEqual(editGraph(e),before);
    await e.ctx.performRedo();
    assert.deepEqual(editGraph(e),after);
});

test('#546: pasting into a new image node keeps media and title through undo and redo', async()=>{
    const e=editor([original()]);
    loadModules(e.ctx,['canvas-node-ops.js']);
    const before=editGraph(e);
    e.ctx.appendImagesToSmartNode([{url:'/input.png',name:'sample.png',width:160,height:80}], '', {forceNew:true,point:{x:320,y:240}});
    const after=editGraph(e);
    assert.equal(after.nodes.length,2);
    assert.equal(after.nodes[1].images[0].url,'/input.png');
    await e.ctx.performUndo();
    assert.deepEqual(editGraph(e),before);
    await e.ctx.performRedo();
    assert.deepEqual(editGraph(e),after);
});

test('#563: a batch pasted from the asset inbox is one undo and redo', async()=>{
    const e=editor([original()]);
    loadModules(e.ctx,['canvas-placement.js','canvas-node-ops.js']);
    e.ctx.SMART_CANVAS_ASSET_INBOX_KEY='smart_canvas_asset_inbox';
    evaluate(e.ctx,'lastMouseWorld={x:320,y:240};');
    e.ctx.localStorage.setItem(e.ctx.SMART_CANVAS_ASSET_INBOX_KEY, JSON.stringify({items:[
        {url:'/first.png',name:'first.png',width:160,height:80},
        {url:'/second.png',name:'second.png',width:80,height:160},
    ]}));
    const before=editGraph(e);
    assert.equal(e.ctx.pasteAssetsFromInbox(),true);
    const after=editGraph(e);
    assert.deepEqual(after.nodes.flatMap(node=>(node.images||[]).map(item=>item.url)).sort(), ['/first.png','/second.png']);
    assert.equal(e.ctx.localStorage.getItem(e.ctx.SMART_CANVAS_ASSET_INBOX_KEY),null);
    await e.ctx.performUndo();
    assert.deepEqual(editGraph(e),before);
    await e.ctx.performRedo();
    assert.deepEqual(editGraph(e),after);
});

test('#563: a Dock capture seals the node only after it has its source', async t=>{
    const captures = [
        {action:'new-text',text:'captured text'},
        {action:'new-image',mime:'image/gif',bytes:'R0lGODlhAQABAIAAAAAAAP///yH5BAEAAAAALAAAAAABAAEAAAIBRAA7'},
    ];
    for(const capture of captures) await t.test(capture.action, async()=>{
        const e=editor([original()]);
        loadModules(e.ctx,['canvas-placement.js','canvas-node-ops.js','canvas-chat-capture.js']);
        Object.assign(e.ctx,{atob,viewportCenter:()=>({x:320,y:240}),canvasProjectDeleted:()=>false,
            uploadFiles:async()=>[{url:'/captured.gif',name:'captured.gif',width:1,height:1}]});
        const wiring=source.match(/^window\.FireflyChatCapture\?\.connect\(\{[\s\S]*?^\}\);/m)[0];
        evaluate(e.ctx,wiring);
        const before=editGraph(e);
        const receive=e.harness.windowListeners.get('message').at(-1);
        const reply=await new Promise(resolve=>{
            let result;
            receive({isTrusted:true,source:evaluate(e.ctx,'window'),origin:e.ctx.location.origin,
                data:{channel:'firefly.chat-capture.v1',site:'www.doubao.com',...capture},
                ports:[{postMessage(value){result=fromContext(value);},close(){resolve(result);}}]});
        });
        assert.deepEqual(reply,{ok:true});
        const after=editGraph(e);
        const created=after.nodes.find(node=>node.id!=='original');
        assert.equal(created.chatSourceDomain,'www.doubao.com');
        if(capture.action==='new-text') assert.equal(created.text,'captured text');
        else assert.equal(created.images[0].url,'/captured.gif');
        await e.ctx.performUndo();
        assert.deepEqual(editGraph(e),before);
        await e.ctx.performRedo();
        assert.deepEqual(editGraph(e),after);
    });
});

test('#546: dropping a port onto blank canvas undoes and redoes the node and edge together', async()=>{
    const e=editor([original()]);
    loadModules(e.ctx,['canvas-node-ops.js']);
    e.ctx.document.elementFromPoint=()=>null;
    e.ctx.shell={getBoundingClientRect:()=>({left:0,top:0})};
    const before=editGraph(e);
    e.ctx.capturePendingUndo();
    e.ctx.handlePortDrop({fromId:'original',fromPort:'out',moved:true},{clientX:420,clientY:240});
    const after=editGraph(e);
    assert.equal(after.nodes.length,2);
    assert.equal(after.connections.length,1);
    await e.ctx.performUndo();
    assert.deepEqual(editGraph(e),before);
    await e.ctx.performRedo();
    assert.deepEqual(editGraph(e),after);
});

function installExitWarning(e){
    e.ctx.smartChatDockExitConsent=null;
    const listener=source.match(/^window\.addEventListener\('beforeunload',[\s\S]*?(?=^window\.addEventListener\('online',)/m)[0];
    let beforeunload;
    e.ctx.window.addEventListener=(type,handler)=>{ if(type==='beforeunload') beforeunload=handler; };
    evaluate(e.ctx,listener);
    return ()=>{
        const event={defaultPrevented:false, preventDefault(){ this.defaultPrevented=true; }};
        beforeunload(event);
        assert.equal(Boolean(event.returnValue),event.defaultPrevented);
        return event.defaultPrevented;
    };
}

test('#546: exit follows local intent, not a normalized server/view mismatch',()=>{
    const e=editor([{...original(),w:313,curated:undefined,runPromptRefs:[]}]);
    e.ctx.refreshPersistedDurableSnapshot(e.ctx.canvasForStorage());
    const warn=installExitWarning(e);
    Object.assign(e.node(),{w:436,curated:true});
    delete e.node().runPromptRefs;
    e.ctx.settleSmartCanvasPendingView();
    assert.equal(e.ctx.hasDurableCanvasChanges(),true,'persisted snapshot stays different');
    assert.equal(warn(),false,'load-time normalization has no local intent');
    e.ctx.viewport={x:150,y:30,scale:2};
    assert.equal(warn(),false);
    const {journal}=e.ctx.smartCanvasPendingState();
    e.node().text='first edit';
    e.ctx.scheduleSave();
    assert.equal(warn(),true,'debounced project edit');
    const sent=journal.checkpoint();
    e.ctx.canvasSyncInFlight=true;
    e.node().text='keep';
    e.ctx.scheduleSave();
    journal.acknowledge(sent);
    e.ctx.canvasSyncInFlight=false;
    assert.equal(warn(),true,'an older acknowledgement cannot cover a compensating edit');
    journal.acknowledge(journal.checkpoint());
    assert.equal(warn(),false,'confirmed local intent is gone even if the raw view still differs');
});

test('#546: exit protects conflicts and new media held by the journal',()=>{
    const e=editor([original()]);
    const warn=installExitWarning(e);
    const state=e.ctx.smartCanvasPendingState();
    e.ctx.refreshPersistedDurableSnapshot(e.ctx.canvasForStorage());
    state.conflicts=[{message:'ambiguous edge'}];
    assert.equal(warn(),true);
    state.conflicts=[];
    e.node().images=[{url:'/outputs/new-local.png'}];
    e.ctx.scheduleSave();
    assert.equal(warn(),true,'new media has not been archived');
    const [entry]=state.journal.entries();
    state.journal.acknowledge(state.journal.checkpoint(),entry.delta);
    assert.equal(warn(),true,'a partial save has not acknowledged deferred media');
    e.node().images=[{asset_id:'saved'}];
    state.journal.acknowledge(state.journal.checkpoint());
    assert.equal(warn(),false,'archived media no longer needs leave protection');
});

test('#546: Dock leave consent covers only the confirmed media and journal checkpoint',async()=>{
    const e=editor([original()]);
    const warn=installExitWarning(e);
    e.ctx.window.top=e.ctx.window;
    e.ctx.smartChatDockBusy=false;
    e.ctx.saveProjectCanvasUntilSettled=async()=>true;
    let opens=0;
    e.ctx.window.FireflyChatDockClient={
        hello:async()=>({supported:true}),
        openDirect:async()=>{
            opens++;
            assert.equal(warn(),false,'the same media does not trigger a second dialog');
            e.node().text='edit during extension handoff';
            e.ctx.scheduleSave();
            assert.equal(warn(),true,'an edit during the handoff needs its own protection');
            return true;
        },
    };
    e.node().images=[{url:'/outputs/pending.png'}];
    e.ctx.scheduleSave();
    e.ctx.confirmSmartChatDockUnsaved=async count=>{
        assert.equal(count,1);
        e.node().text='edit while deciding';
        e.ctx.scheduleSave();
        return true;
    };
    await e.ctx.openSmartChatDock();
    assert.equal(opens,0,'consent cannot cover an edit made while the dialog was open');
    const state=e.ctx.smartCanvasPendingState();
    const [deferred]=state.journal.entries();
    state.journal.acknowledge(state.journal.checkpoint(),deferred.delta);
    e.ctx.confirmSmartChatDockUnsaved=async count=>{
        assert.equal(count,1);
        e.node().w=436;
        e.ctx.settleSmartCanvasPendingView();
        return true;
    };
    await e.ctx.openSmartChatDock();
    assert.equal(opens,1,'unrelated normalization does not invalidate current consent');
    assert.equal(warn(),true,'leaving the extension handoff clears consent');
});

test('generic clone preserves source ownership for automatic callers',()=>{
    const e=editor([original()]);
    const cloned=fromContext(e.ctx.cloneSmartNode(e.node(),32,32));
    assert.equal(cloned.createdBy,'agent');
    assert.equal(cloned.agentNodeId,'original-agent');
    assert.equal(cloned.userTouchedAt,700);
    assert.equal(cloned.promptEditedByUser,true);
    assert.equal(cloned.created_at,11);
});

test('human nudge touches only moved group members and undo restores their ownership',async()=>{
    const e=editor([{id:'g',type:'smart-group',...identity,x:0,y:0,items:['original'],images:[]},original(),{...original(),id:'other'}]);
    const before=e.stored();
    evaluate(e.ctx,"canvasState.selectedId='g'");
    e.ctx.nudgeSelectedNodes('arrowright',10,false);
    assert.equal(e.node('g').userTouchedAt,1234);
    assert.equal(e.node('original').userTouchedAt,1234);
    assert.equal(e.node('other').userTouchedAt,700);
    assert.equal(e.node('original').promptEditedByUser,true);
    assert.equal(e.node('original').agentNodeId,'original-agent');
    await e.ctx.performUndo();
    assert.deepEqual(e.stored(),before);
});

test('arrange selection touches actual geometry changes but not an unselected node',()=>{
    const e=editor([original(),{...original(),id:'second',x:12,y:17},{...original(),id:'other',x:900}]);
    evaluate(e.ctx,"canvasState.selectedIds=['original','second']");
    e.ctx.arrangeSelectedSmartNodes();
    const moved=e.stored().filter(n=>n.id!=='other'&&(n.x!== (n.id==='original'?0:12)||n.y!==(n.id==='original'?0:17)));
    assert.ok(moved.length);
    assert.ok(moved.every(n=>n.userTouchedAt===1234&&n.createdBy==='agent'));
    assert.equal(e.node('other').userTouchedAt,700);
    assert.equal(e.ctx.smartCanvasPendingState().journal.hasPending(),true);
});

test('group and split create user identities, preserve member provenance and undo ownership',async()=>{
    const e=editor([original(),{id:'photo',type:'smart-image',...identity,x:900,y:100,images:[{url:'/a.png'}]}]);
    const before=e.stored();
    evaluate(e.ctx,"canvasState.selectedIds=['original','photo']");
    e.ctx.groupSelectedNodes();
    const group=e.stored().find(n=>n.type==='smart-group');
    assert.equal(group.createdBy,'user');
    assert.equal(group.userTouchedAt,null);
    assert.equal(group.agentNodeId,null);
    assert.equal(e.node('original').createdBy,'agent');
    assert.equal(e.node('original').userTouchedAt,1234);
    e.ctx.ungroupNode(group.id);
    const image=e.stored().find(n=>n.type==='smart-image');
    assert.equal(image.createdBy,'user');
    assert.equal(image.agentNodeId,null);
    assert.equal(image.userTouchedAt,null);
    assert.equal(image.promptEditedByUser,false);
    await e.ctx.performUndo();
    await e.ctx.performUndo();
    assert.deepEqual(e.stored(),before);
});

test('ungroup a multi-image node resets split identities and touches only disconnected surviving targets',()=>{
    const e=editor([{id:'photo',type:'smart-image',...identity,x:0,y:0,images:[{url:'/a.png'},{url:'/b.png'}]}, {...original(),inputNodeIds:['photo']},{...original(),id:'other'}]);
    e.ctx.ungroupNode('photo');
    assert.ok(e.stored().filter(n=>n.type==='smart-image').every(n=>n.createdBy==='user'&&n.userTouchedAt===null&&n.promptEditedByUser===false));
    assert.equal(e.node('original').userTouchedAt,1234);
    assert.equal(e.node('other').userTouchedAt,700);
});

test('quick rename touches durable title only, same value and cancel do not stamp or add undo',()=>{
    const e=editor([{...original(),title:'old',promptEditedByUser:false}]);
    loadModules(e.ctx,['canvas-quick-edit.js']);
    const anchor=e.harness.makeElement();
    e.ctx.world.querySelector=()=>({querySelector:()=>anchor});
    const create=e.ctx.document.createElement;
    e.ctx.document.createElement=tag=>Object.assign(create(tag),{select(){}});
    const rename=(value,key)=>{
        e.ctx.quickEditNode(e.node());
        const input=e.ctx.document.body.children.at(-1);
        input.value=value;
        input.dispatchEvent(event(input,{type:'keydown',key}));
    };
    rename('old','Enter');
    assert.equal(e.node().userTouchedAt,700);
    assert.equal(evaluate(e.ctx,'undoStack.length'),0);
    rename('cancel','Escape');
    assert.equal(e.node().title,'old');
    rename('new','Enter');
    assert.equal(e.node().title,'new');
    assert.equal(e.node().userTouchedAt,1234);
    assert.equal(e.node().promptEditedByUser,false);
});

for(const change of ['reordered','replaced','ambiguous','recreated','project']){
    test(`quick image rename revalidates its original target: ${change}`,async()=>{
        const e=editor([{id:'photo',type:'smart-image',...identity,created_at:100,
            images:[{url:'/original.png',asset_id:'original',name:'old'}]}]);
        loadModules(e.ctx,['canvas-quick-edit.js']);
        const anchor=e.harness.makeElement();
        e.ctx.world.querySelector=()=>({querySelector:()=>anchor});
        const create=e.ctx.document.createElement;
        e.ctx.document.createElement=tag=>Object.assign(create(tag),{select(){}});
        e.ctx.quickEditNode(e.node());
        const input=e.ctx.document.body.children.at(-1);
        if(change==='reordered')e.node().images.unshift({url:'/other.png',asset_id:'other',name:'other'});
        if(change==='replaced')e.node().images[0]={url:'/other.png',asset_id:'other',name:'other'};
        if(change==='ambiguous')e.node().images.push({...e.node().images[0]});
        if(change==='recreated')e.node().created_at=200;
        if(change==='project')evaluate(e.ctx,"canvas.project_id='other-project'");
        const before=e.stored();
        input.value='new';input.dispatchEvent(event(input,{type:'keydown',key:'Enter'}));
        if(change==='reordered'){
            assert.equal(e.node().images[0].name,'other');
            assert.equal(e.node().images[1].name,'new');
            assert.equal(e.node().userTouchedAt,1234);
            await e.ctx.performUndo();
            assert.deepEqual(e.stored(),before);
        }else{
            assert.deepEqual(e.stored(),before);
            assert.equal(evaluate(e.ctx,'undoStack.length'),0);
            assert.ok(e.harness.toasts.length>0,'stale target must be visibly rejected');
        }
    });
}

test('retired conversation nodes cannot be copied even after completion, without changing undo or clipboard',()=>{
    for(const intent of [
        {pendingActionResumes:[{kind:'conversation',actionId:'a',payload:{requestId:'r',text:'send'}}]},
        {messages:[{id:'receipt',role:'user',status:'pending',request_id:'r',text:'send'}]},
        {messages:[{id:'receipt',role:'user',status:'completed',request_id:'r',text:'history'}]},
    ]){
        for(const operation of ['copy','paste','duplicate','alt']){
            const pending={...original(),type:'smart-conversation',...intent};
            const e=editor([pending,{...original(),id:'completed'}]);
            evaluate(e.ctx,`canvasState.selectedIds=['original','completed'];nodeClipboard={nodes:${JSON.stringify([pending])},connections:[]};lastMouseWorld={x:100,y:100}`);
            const before=e.stored();
            const clipboard=fromContext(evaluate(e.ctx,'nodeClipboard'));
            if(operation==='copy') e.ctx.copySelectedNodes();
            if(operation==='paste') e.ctx.pasteNodes();
            if(operation==='duplicate') e.ctx.duplicateSelectedNodes();
            if(operation==='alt') assert.equal(e.ctx.duplicateForAltDrag(e.node()),null);
            assert.deepEqual(e.stored(),before,operation);
            assert.deepEqual(fromContext(evaluate(e.ctx,'nodeClipboard')),clipboard,operation);
            assert.equal(evaluate(e.ctx,'undoStack.length'),0,operation);
            assert.equal(e.harness.toasts.at(-1),'smart.conversationRetired',operation);
        }
    }
});

test('completed content pastes and Alt-copies with new ownership and remapped inputs, source unchanged',()=>{
    for(const operation of ['paste','alt']){
        const e=editor([original(),{...original(),id:'target',inputNodeIds:['original']}]);
        evaluate(e.ctx,"canvasState.selectedIds=['original','target'];lastMouseWorld={x:100,y:100};canvas.connections=[{from:'original',to:'target',kind:'input'}]");
        const before=e.stored();
        if(operation==='paste'){e.ctx.copySelectedNodes();e.ctx.pasteNodes();}
        else e.ctx.duplicateForAltDrag(e.node(),true);
        const copies=e.stored().filter(n=>!['original','target'].includes(n.id));
        assert.equal(copies.length,2);
        assert.ok(copies.every(n=>n.createdBy==='user'&&n.agentNodeId===null&&n.userTouchedAt===null&&n.promptEditedByUser===false&&n.created_at===1234));
        assert.equal(copies[1].inputNodeIds[0],copies[0].id);
        assert.deepEqual(e.stored().filter(n=>['original','target'].includes(n.id)),before);
    }
});

for(const operation of ['paste','duplicate','alt']){
    test(`#451 ${operation} saves copied links independently of the originals`,()=>{
        const e=editor([original(),{...original(),id:'target',inputNodeIds:['original']}]);
        const edge={id:'edge-source',from:'original',to:'target',fromPort:'out',toPort:'in',kind:'input'};
        e.ctx.sourceEdge=edge;
        evaluate(e.ctx,`canvas.connections=[{...sourceEdge}];canvasState.selectedIds=['original','target'];lastMouseWorld={x:100,y:100}`);
        const baseline=e.ctx.projectCanvasSnapshot(e.ctx.canvasForStorage());
        e.ctx.advanceSmartCanvasShadow(e.ctx.canvasForStorage());
        e.ctx.settleSmartCanvasPendingView();
        let copyCount=1;
        if(operation==='paste'){
            e.ctx.copySelectedNodes();
            e.ctx.pasteNodes();
            e.ctx.pasteNodes();
            copyCount=2;
        }else if(operation==='duplicate') e.ctx.duplicateSelectedNodes();
        else e.ctx.duplicateForAltDrag(e.node(),true);
        const stored=fromContext(e.ctx.canvasForStorage());
        const copies=stored.nodes.slice(2);
        assert.equal(copies.length,2*copyCount);
        assert.deepEqual(stored.connections[0],edge);
        assert.equal(stored.connections.length,1+copyCount);
        assert.equal(new Set(stored.connections.map(link=>link.id)).size,1+copyCount);
        for(let i=0;i<copyCount;i++){
            const link=stored.connections[i+1];
            assert.ok(link.id);
            assert.deepEqual(link,{...edge,id:link.id,from:copies[2*i].id,to:copies[2*i+1].id});
            assert.deepEqual(copies[2*i+1].inputNodeIds,[copies[2*i].id]);
        }
        const {mutations}=fromContext(e.ctx.buildCoreMutations(stored,baseline));
        assert.deepEqual(mutations.filter(m=>m.op==='upsert_edge').map(m=>m.edge),stored.connections.slice(1));
        assert.equal(mutations.some(m=>m.op==='remove_edge'),false);
    });
}

test('human port connection stamps only its input target, repeats and automatic shared connections stay negative',async()=>{
    const e=editor([{id:'source',type:'smart-image',...identity,images:[],x:0,y:0},{...original(),id:'target',promptEditedByUser:false}]);
    const nodeEl={dataset:{id:'target'},getBoundingClientRect:()=>({left:100,width:200})};
    const port={dataset:{port:'in'},closest:()=>nodeEl};
    e.ctx.document.elementFromPoint=()=>({closest:s=>s==='.node-port'?port:nodeEl});
    e.ctx.capturePendingUndo();
    e.ctx.handlePortDrop({fromId:'source',fromPort:'out',moved:true},{clientX:100,clientY:0});
    assert.equal(e.node('target').userTouchedAt,1234);
    assert.equal(e.node('target').promptEditedByUser,false);
    assert.equal(e.node('source').userTouchedAt,null);
    await e.ctx.performUndo();
    assert.equal(e.node('target').userTouchedAt,700);
    e.ctx.connectInputNode('source','target');
    assert.equal(e.node('target').userTouchedAt,700);
});

test('local-edit original rewire pins the selected thumbnail and clears the old pixel selection', async()=>{
    const e=editor([
        {id:'old',type:'smart-image',images:[{asset_id:'old-image'}]},
        {id:'source',type:'smart-image',images:[{asset_id:'first'},{asset_id:'mask',role:'mask'}, {asset_id:'picked'}]},
        {id:'target',type:'local-edit',mode:'modify',localEditActiveRole:'original',source_media_id:'old-image',
            original_asset_id:'old-image',selection:[0,0,4,4],prompt:'edit'},
    ]);
    loadModules(e.ctx,['canvas-node-ops.js']);
    evaluate(e.ctx,"canvas.connections=[{from:'old',to:'target',kind:'input',role:'original'}]; canvasState.selectedImage={nodeId:'source',index:2}");
    const nodeEl={dataset:{id:'target'}};
    const port={dataset:{port:'in'},closest:()=>nodeEl};
    e.ctx.document.elementFromPoint=()=>({closest:s=>s==='.node-port'?port:nodeEl});
    e.ctx.capturePendingUndo();
    e.ctx.handlePortDrop({fromId:'source',fromPort:'out',moved:true},{clientX:100,clientY:0});
    const target=e.node('target');
    assert.equal(target.source_media_id,'picked');
    assert.deepEqual(fromContext(target.selection),[]);
    const html=e.ctx.localEditBodyHtml(target);
    assert.match(html,/data-local-edit-preview src="\/api\/project-library\/unit-392\/media\/picked"/);
    assert.equal(target.original_asset_id,'picked');
    await e.ctx.performUndo();
    assert.equal(e.node('target').source_media_id,'old-image');
    assert.deepEqual(fromContext(e.node('target').selection),[0,0,4,4]);
});

test('local-edit original rewire with no selected thumbnail does not guess between several originals',()=>{
    const e=editor([
        {id:'old',type:'smart-image',images:[{asset_id:'old-image'}]},
        {id:'source',type:'smart-image',images:[{asset_id:'first'},{asset_id:'second'}]},
        {id:'target',type:'local-edit',mode:'modify',localEditActiveRole:'original',source_media_id:'old-image',
            original_asset_id:'old-image',selection:[0,0,4,4],prompt:'edit'},
    ]);
    loadModules(e.ctx,['canvas-node-ops.js']);
    evaluate(e.ctx,"canvas.connections=[{from:'old',to:'target',kind:'input',role:'original'}]");
    const nodeEl={dataset:{id:'target'}};
    const port={dataset:{port:'in'},closest:()=>nodeEl};
    e.ctx.document.elementFromPoint=()=>({closest:s=>s==='.node-port'?port:nodeEl});
    const drop=()=>e.ctx.handlePortDrop({fromId:'source',fromPort:'out',moved:true},{clientX:100,clientY:0});
    drop();
    assert.equal(e.harness.toasts.at(-1),'smart.localEditPickOriginalThumbnail');
    assert.equal(e.node('target').source_media_id,'old-image');
    assert.equal(evaluate(e.ctx,'canvas.connections[0].from'),'old');
    e.node('source').images.pop();
    drop();
    assert.equal(e.node('target').source_media_id,'first');
    assert.equal(evaluate(e.ctx,'canvas.connections[0].from'),'source');
});

test('local-edit preview and request share the saved original, and a missing pin blocks replay',async()=>{
    const e=editor([
        {id:'source',type:'smart-image',images:[{asset_id:'mask',role:'mask'}, {asset_id:'other'}, {asset_id:'picked',url:'https://example.invalid/wrong.png'}]},
        {id:'target',type:'local-edit',mode:'modify',source_media_id:'picked',original_asset_id:'picked',selection:[0,0,4,4],prompt:'edit'},
    ]);
    loadModules(e.ctx,['canvas-node-ops.js']);
    evaluate(e.ctx,"canvas.connections=[{from:'source',to:'target',kind:'input',role:'original'}]");
    const target=e.node('target');
    const requests=[];
    e.ctx.fetch=async(url,opts)=>{
        if(url.endsWith('/media')) return {ok:true,json:async()=>({items:[{asset_id:'picked'}]})};
        assert.ok(url.endsWith('/local-edit'));
        requests.push(JSON.parse(opts.body));
        return {ok:true,json:async()=>({assets:{}})};
    };
    assert.match(e.ctx.localEditBodyHtml(target),/data-local-edit-preview src="\/api\/project-library\/unit-392\/media\/picked"/);
    await e.ctx.submitLocalEditRequest(target);
    assert.equal(requests[0].original_asset_id,'picked');
    target.source_media_id='other';
    await e.ctx.submitLocalEditRequest(target,'picked');
    assert.equal(requests.length,1);
    assert.equal(e.harness.toasts.at(-1),'smart.localEditOriginalChanged');
    target.source_media_id='picked';
    e.node('source').images.pop();
    assert.doesNotMatch(e.ctx.localEditBodyHtml(target),/data-local-edit-preview/);
    await e.ctx.submitLocalEditRequest(target);
    assert.equal(requests.length,1);
    assert.equal(target.source_media_id,'picked');
    assert.equal(e.harness.toasts.at(-1),'smart.localEditPinnedOriginalUnavailable');
});

test('#545: a pending local edit outlives replacement of its rendered node', async()=>{
    const e=editor([
        {id:'source',type:'smart-image',images:[{asset_id:'picked'}]},
        {id:'target',type:'local-edit',mode:'modify',source_media_id:'picked',original_asset_id:'picked',selection:[0,0,4,4],prompt:'edit'},
    ]);
    loadModules(e.ctx,['canvas-node-ops.js']);
    evaluate(e.ctx,"canvas.connections=[{from:'source',to:'target',kind:'input',role:'original'}]");
    const requests=[];
    let finish, started;
    const startedRequest=new Promise(resolve=>{ started=resolve; });
    const response=new Promise(resolve=>{ finish=resolve; });
    e.ctx.fetch=async(url,opts)=>{
        if(url.endsWith('/media')) return {ok:true,json:async()=>({items:[{asset_id:'picked'}]})};
        assert.ok(url.endsWith('/local-edit'));
        requests.push(JSON.parse(opts.body));
        started();
        return response;
    };
    const pending=e.ctx.submitLocalEditRequest(e.node('target'));
    await startedRequest;
    evaluate(e.ctx,"canvasState.nodes=canvasState.nodes.map(node=>({...node})); canvas.nodes=canvasState.nodes;");
    const during=e.ctx.localEditBodyHtml(e.node('target'));
    const duplicate=e.ctx.submitLocalEditRequest(e.node('target'));
    finish({ok:true,json:async()=>({assets:{output:{asset_id:'result'}}})});
    await Promise.all([pending,duplicate]);
    assert.equal(requests.length,1);
    assert.match(during,/data-local-edit-submit="target" disabled/);
    assert.match(during,/smart\.localEditGenerating/);
    assert.doesNotMatch(e.ctx.localEditBodyHtml(e.node('target')),/data-local-edit-submit="target" disabled/);
    assert.equal(e.node('target').output_asset_id,'result');
});

test('#545: only a new server canvas can clear a different window’s local-edit receipt', async()=>{
    const sourceNode={id:'source',type:'smart-image',images:[{asset_id:'picked'}]};
    const target={id:'target',type:'local-edit',mode:'modify',source_media_id:'picked',selection:[0,0,4,4],prompt:'edit'};
    const e=editor([sourceNode,target]);
    loadModules(e.ctx,['canvas-node-ops.js']);
    const edges=[{from:'source',to:'target',kind:'input',role:'original'}];
    const server=(revision, node)=>({id:'unit-392',project_id:'unit-392',format:'firefly-canvas-v1',
        revision,nodes:[sourceNode,node],connections:edges,history:[]});
    const busy=()=>/data-local-edit-submit="target" disabled/.test(e.ctx.localEditBodyHtml(e.node('target')));
    const fetches=[];
    e.ctx.fetch=async url=>{ fetches.push(url); throw new Error('Unexpected fetch'); };
    assert.equal(e.ctx.applyMergedServerCanvas(server(2,{...target,pending:1,pendingTasks:[{kind:'local-edit',taskId:'local-edit-other'}]})),true);
    assert.equal(busy(),true);
    assert.deepEqual(e.stored().find(node=>node.id==='target').pendingTasks ?? [],[]);
    assert.equal(e.ctx.applyMergedServerCanvas(e.ctx.smartCanvasPendingState().server),true);
    assert.equal(busy(),true,'internal rebase is not a terminal server receipt');
    assert.equal(await e.ctx.submitLocalEditRequest(e.node('target')),false);
    assert.deepEqual(fetches,[],'do not POST or use image-task polling for this receipt');
    assert.equal(e.ctx.applyMergedServerCanvas(server(3,target)),true);
    assert.equal(busy(),false);
});

test('#545: local-edit acquires its lock before the media check and releases after a failed response', async()=>{
    const e=editor([
        {id:'source',type:'smart-image',images:[{asset_id:'picked'}]},
        {id:'target',type:'local-edit',mode:'modify',source_media_id:'picked',selection:[0,0,4,4],prompt:'edit'},
    ]);
    evaluate(e.ctx,"canvas.connections=[{from:'source',to:'target',kind:'input',role:'original'}]");
    let release;
    const media=new Promise(resolve=>{ release=resolve; });
    let checks=0, posts=0;
    e.ctx.fetch=async url=>{
        if(url.endsWith('/media')){ checks++; return media; }
        posts++;
        return new Response(JSON.stringify({detail:'provider rejected'}),{status:422});
    };
    const pending=e.ctx.submitLocalEditRequest(e.node('target'));
    assert.match(e.ctx.localEditBodyHtml(e.node('target')),/data-local-edit-submit="target" disabled/);
    assert.equal(await e.ctx.submitLocalEditRequest(e.node('target')),false);
    assert.equal(checks,1);
    release({ok:true,json:async()=>({items:[{asset_id:'picked'}]})});
    assert.equal(await pending,false);
    assert.equal(posts,1);
    assert.equal(e.harness.toasts.at(-1),'provider rejected');
    assert.doesNotMatch(e.ctx.localEditBodyHtml(e.node('target')),/data-local-edit-submit="target" disabled/);
});

test('#724: mask preservation label keeps native activation out of node gestures',()=>{
    const e=editor([{id:'target',type:'local-edit',mode:'mask',maskPreserveOutside:true}]);
    loadModules(e.ctx,['canvas-node-ops.js']);
    const target=e.node('target');
    const label=e.harness.makeElement('label'), checkbox=e.harness.makeElement('input');
    checkbox.checked=true;
    label.appendChild(checkbox);
    const form=e.form({'.local-edit-check':[label],'[data-local-edit-preserve-outside]':[checkbox]});
    e.ctx.bindLocalEditNodeControls(form,target);

    for(const type of ['mousedown','click']){
        const calls=[];
        label.dispatchEvent(event(label,{type,button:0,
            preventDefault:()=>calls.push('cancelled'),stopPropagation:()=>calls.push('stopped'),
        }));
        assert.deepEqual(calls,['stopped'],`${type} must not reach the node or cancel the native default`);
    }
    label.dispatchEvent(event(label,{type:'mousedown',button:1,
        stopPropagation:()=>assert.fail('leave middle-button panning available'),
    }));
    assert.equal(target.maskPreserveOutside,true);
    checkbox.checked=false;
    checkbox.dispatchEvent(event(checkbox,{type:'change'}));
    assert.equal(target.maskPreserveOutside,false);
});

test('local-edit pointer selection is measured in the pinned preview’s original pixels',async()=>{
    const e=editor([
        {id:'source',type:'smart-image',images:[{asset_id:'other',width:40,height:20},{asset_id:'picked'}]},
        {id:'target',type:'local-edit',mode:'retain',selectionType:'polygon',source_media_id:'picked',selection:[],prompt:'edit'},
    ]);
    loadModules(e.ctx,['canvas-node-ops.js']);
    evaluate(e.ctx,"canvas.connections=[{from:'source',to:'target',kind:'input',role:'original'}]");
    const preview=e.harness.makeElement(), drawing=e.harness.makeElement(), prompt=e.harness.makeElement();
    preview.naturalWidth=400;
    preview.naturalHeight=200;
    drawing.getBoundingClientRect=()=>({left:0,top:0,width:200,height:100});
    drawing.getContext=()=>null;
    prompt.value='edit';
    const form=e.form({'[data-local-edit-preview]':[preview],'[data-local-edit-selection-canvas]':[drawing],'[data-local-edit-role="prompt"]':[prompt]});
    const target=e.node('target');
    e.ctx.bindLocalEditNodeControls(form,target);
    [[20,10],[100,30],[120,80]].forEach(([clientX,clientY])=>
        drawing.dispatchEvent(event(drawing,{type:'pointerdown',button:0,clientX,clientY})));
    drawing.dispatchEvent(event(drawing,{type:'dblclick'}));
    const requests=[];
    e.ctx.fetch=async(url,opts)=>{
        if(url.endsWith('/media')) return {ok:true,json:async()=>({items:[{asset_id:'picked'}]})};
        assert.ok(url.endsWith('/local-edit'));
        requests.push(JSON.parse(opts.body));
        return {ok:true,json:async()=>({assets:{}})};
    };
    await e.ctx.submitLocalEditRequest(target);
    assert.equal(requests[0].original_asset_id,'picked');
    assert.deepEqual(requests[0].selection.points,[[40,20],[200,60],[240,160]]);
});

test('inserting a loop touches the two changed incoming-edge targets, not the outgoing source',()=>{
    const e=editor([{id:'source',type:'smart-image',...identity,images:[]},{id:'loop',type:'smart-loop',...identity,imageInput:true},{...original(),id:'target',inputNodeIds:['source'],promptEditedByUser:false}]);
    evaluate(e.ctx,"canvas.connections=[{from:'source',to:'target',kind:'flow'}]");
    e.ctx.insertLoopNodeIntoConnection(e.node('loop'),{index:0,conn:{from:'source',to:'target',kind:'flow'}});
    assert.equal(e.node('loop').userTouchedAt,1234);
    assert.equal(e.node('target').userTouchedAt,1234);
    assert.equal(e.node('target').promptEditedByUser,false);
    assert.equal(e.node('source').userTouchedAt,null);
});

test('paste preserves original source but touches an existing external input target receiving the copied edge',()=>{
    const e=editor([original(),{...original(),id:'external',promptEditedByUser:false}]);
    evaluate(e.ctx,"canvasState.selectedId='original';lastMouseWorld={x:100,y:100};canvas.connections=[{from:'original',to:'external',kind:'input'}]");
    e.ctx.copySelectedNodes();
    e.ctx.pasteNodes();
    assert.equal(e.node('original').userTouchedAt,700);
    assert.equal(e.node('external').userTouchedAt,1234);
    assert.equal(e.node('external').promptEditedByUser,false);
});

function pointerEditor(nodes){
    const e=editor(nodes);
    loadModules(e.ctx,['canvas-node-ops.js','canvas-snap.js']);
    Object.assign(e.ctx,{shell:e.harness.makeElement(),smartMinimapDrag:null,portDragState:null,promptResizeState:null,selectionState:null,previewCompareDrag:null,previewPanDrag:null,imageEditPanDrag:null,cropDrag:null,cropState:null,resizeState:null,llmInstructionResizeState:null,promptSplitResizeState:null,thumbDragState:null,panState:null,dragState:null,composerDragSettleTimer:0,interactionLayerRaf:0,suppressNodeClickUntil:0,imageClickTimer:null});
    evaluate(e.ctx,source.slice(source.indexOf('window.onmousemove ='),source.indexOf('function canvasWheelIsReserved')));
    const resize=e.harness.makeElement(),el=e.harness.makeElement();
    const thumb=e.harness.makeElement();
    thumb.dataset.imageIndex='0';
    el.dataset.id=nodes[0].id;
    el.querySelector=s=>s==='.node-resize-handle'?resize:null;
    el.querySelectorAll=s=>s.includes('.thumb-item') && nodes[0].images?.length>1?[thumb]:[];
    e.ctx.world.querySelectorAll=s=>s==='.image-node'?[el]:[];
    e.ctx.document.elementFromPoint=()=>null;
    e.ctx.bindNodeEvents();
    const target={closest:()=>null};
    return {...e,el,resize,thumb,pointer:extra=>event(target,{clientX:0,clientY:0,button:0,...extra})};
}

test('pointer resize and drag touch geometry with same-action undo; click and rejected Alt drag stay negative',async()=>{
    for(const gesture of ['resize','drag']){
        const e=pointerEditor([{id:'photo',type:'smart-image',...identity,images:[],x:0,y:0,w:200,h:200,scale:1}]);
        const before=e.stored();
        const down=()=>gesture==='resize'?e.resize.dispatchEvent({...e.pointer(),type:'mousedown'}):e.el.onmousedown(e.pointer());
        down();e.ctx.onmouseup(e.pointer());
        assert.equal(e.node().userTouchedAt,null);
        down();e.ctx.onmousemove(e.pointer({clientX:50,clientY:30}));e.ctx.onmouseup(e.pointer({clientX:50,clientY:30}));
        assert.equal(e.node().userTouchedAt,1234,gesture);
        assert.equal(e.ctx.smartCanvasPendingState().journal.hasPending(),true,gesture);
        assert.equal(e.node().promptEditedByUser,false);
        await e.ctx.performUndo();
        assert.equal(e.node().userTouchedAt,null);
        assert.equal(e.node().x,before[0].x);
        assert.equal(e.node().w,before[0].w);
    }
    const e=pointerEditor([{id:'chat',type:'smart-conversation',...identity,messages:[],x:0,y:0,w:390,h:430}]);
    e.el.onmousedown(e.pointer({altKey:true}));
    e.ctx.onmousemove(e.pointer({altKey:true,clientX:20}));
    e.ctx.onmouseup(e.pointer({altKey:true,clientX:20}));
    assert.equal(e.ctx.dragState,null);
    assert.equal(e.stored().length,1);
    assert.equal(evaluate(e.ctx,'undoStack.length'),0);
});

test('#573: save acknowledgement during a drag leaves preview live but commits one undoable move', async()=>{
    const e=pointerEditor([{id:'photo',type:'smart-image',...identity,images:[],x:0,y:0,w:200,h:200,scale:1}]);
    e.el.onmousedown(e.pointer());
    const end=e.pointer({clientX:50,clientY:30});
    e.ctx.onmousemove(end);
    assert.equal(e.node().x,50);
    assert.equal(e.stored()[0].x,0,'save cannot publish intermediate coordinates');
    const server=fromContext(e.ctx.canvasForStorage());
    const batch=e.ctx.freezeSmartCanvasSave(server);
    server.revision=1;
    server.nodes.push({id:'remote',type:'smart-prompt',text:'saved independently'});
    e.ctx.acceptSmartCanvasSave(batch,server,null);
    assert.equal(e.node().x,50,'a save receipt must not replace the visible landing point');
    assert.equal(e.stored()[0].x,0);
    e.ctx.onmouseup(end);
    assert.equal(e.stored()[0].x,50);
    assert.equal(evaluate(e.ctx,'undoStack.length'),1);
    await e.ctx.performUndo();
    assert.equal(e.node().x,0);
    assert.equal(e.node().y,0);
    assert.equal(e.node('remote').text,'saved independently');
});

test('dropping into an existing group touches its changed media and moved members, never a removed source',()=>{
    const e=pointerEditor([{id:'photo',type:'smart-image',...identity,images:[{url:'/a.png'}],x:0,y:0,w:100,h:100,scale:1},{id:'g',type:'smart-group',...identity,items:[],images:[],x:500,y:0,w:400,h:400}]);
    e.el.onmousedown(e.pointer());
    e.ctx.onmousemove(e.pointer({clientX:600,clientY:100}));
    e.ctx.onmouseup(e.pointer({clientX:600,clientY:100}));
    assert.equal(e.node('g').userTouchedAt,1234);
    assert.equal(e.node('g').promptEditedByUser,false);
    assert.equal(e.stored().some(n=>n.id==='photo'),false);
});

test('append media to an existing node carries T with its undo and leaves prompt provenance alone',async()=>{
    const e=editor([{id:'photo',type:'smart-image',...identity,x:0,y:0,images:[{url:'/a.png'}]}]);
    loadModules(e.ctx,['canvas-node-ops.js']);
    const before=e.stored();
    e.ctx.appendImagesToSmartNode([{url:'/b.png'}],'photo');
    assert.equal(e.node().userTouchedAt,1234);
    assert.equal(e.node().promptEditedByUser,false);
    await e.ctx.performUndo();
    assert.deepEqual(e.stored(),before);
});

test('upload completion preserves concurrent server media and does not retarget a removed node or switched project',async()=>{
    for(const interleave of ['remote','removed','project']){
        const e=editor([{id:'photo',type:'smart-image',...identity,x:0,y:0,images:[{url:'/a.png'}]}]);
        loadModules(e.ctx,['canvas-node-ops.js']);
        let resolve;
        e.ctx.fetch=()=>new Promise(done=>{resolve=done;});
        const uploading=e.ctx.handleFiles([new File(['x'],'b.png',{type:'image/png'})],'photo');
        if(interleave==='remote'){
            const remote=fromContext(e.ctx.canvasForStorage());remote.revision=1;
            remote.nodes[0].images.push({url:'/remote.png'});
            remote.nodes.push({...original(),id:'remote'});
            e.ctx.applyMergedServerCanvas(remote);
        }else if(interleave==='removed')evaluate(e.ctx,"canvasState.nodes=[];canvas.nodes=canvasState.nodes");
        else evaluate(e.ctx,"canvas.project_id='other-project'");
        resolve({ok:true,json:async()=>({files:[{url:'/b.png'}]})});
        await uploading;
        if(interleave==='remote'){
            assert.deepEqual(fromContext(e.node().images).map(img=>img.url),['/a.png','/remote.png','/b.png']);
            assert.equal(e.node('remote').userTouchedAt,700);
            await e.ctx.performUndo();
            assert.deepEqual(fromContext(e.node().images).map(img=>img.url),['/a.png','/remote.png']);
            assert.ok(e.node('remote'));
        }else{
            assert.equal(evaluate(e.ctx,'undoStack.length'),0);
            assert.equal(e.stored().some(n=>n.images?.some(img=>img.url==='/b.png')),false);
        }
    }
});

test('single image delete pairs media and T in undo; absent image is not an action',async()=>{
    const e=editor([{id:'photo',type:'smart-image',...identity,images:[{url:'/a.png'},{url:'/b.png'}]}]);
    const before=e.stored();
    await e.ctx.deleteImage('photo',8);
    assert.equal(e.node().userTouchedAt,null);
    assert.equal(evaluate(e.ctx,'undoStack.length'),0);
    await e.ctx.deleteImage('photo',0);
    assert.equal(e.node().userTouchedAt,1234);
    assert.equal(e.node().promptEditedByUser,false);
    await e.ctx.performUndo();
    assert.deepEqual(e.stored(),before);
});

test('#710 canvas-only deletion persists single layout inputs and undoes the entire batch edit',async()=>{
    for(const owner of ['automatic','manual','frame']){
        const images=[{url:'/a.png',output_id:'out-a'},{url:'/b.png',output_id:'out-b'}];
        const photo={id:'photo',type:'smart-image',...identity,x:18,y:23,w:436,h:272,scale:0.8,_batchTotal:2,
            _generationAspect:{w:3,h:2},images,...(owner==='manual' ? {_userSized:true} : {})};
        const frame={id:'frame',type:'smart-group',layoutFrame:true,items:['photo'],w:600,h:500};
        const e=editor(owner==='frame' ? [photo,frame] : [photo]);
        evaluate(e.ctx,"canvas.history=[{id:'history',outputs:[{url:'/a.png',output_id:'out-a'}]}]");
        const before=e.stored();
        const deleting=e.ctx.deleteImage('photo',0);
        e.ctx.document.body.children.find(el=>el.id==='smartImageDeleteScopeBackdrop').dispatchEvent(event({closest:()=>({dataset:{scope:'canvas'}})},{type:'click'}));
        await deleting;
        const stored=e.stored().find(node=>node.id==='photo');
        assert.deepEqual(stored.images.map(image=>image.output_id),['out-b']);
        assert.deepEqual([stored.x,stored.y,stored._batchTotal],[18,23,1]);
        assert.deepEqual([stored.w,stored.h,stored.scale],owner==='automatic' ? [undefined,undefined,undefined] : [436,272,0.8]);
        assert.equal(evaluate(e.ctx,'canvas.history[0].outputs[0].output_id'),'out-a');
        await e.ctx.performUndo();
        assert.deepEqual(e.stored(),before);
    }
});

test('delete confirmation revalidates the same output and project without overwriting concurrent media',async()=>{
    for(const interleave of ['remote','removed','missing-images','project']){
        const e=editor([{id:'photo',type:'smart-image',...identity,images:[{url:'/a.png',asset_id:'a',output_id:'out-a'},{url:'/b.png',output_id:'out-b'}]}]);
        evaluate(e.ctx,"canvas.history=[{id:'history',outputs:[{url:'/a.png',asset_id:'a',output_id:'out-a'}]}]");
        const deleting=e.ctx.deleteImage('photo',0);
        if(interleave==='remote'){
            const remote=fromContext(e.ctx.canvasForStorage());remote.revision=1;
            remote.nodes[0].images.push({url:'/remote.png',output_id:'remote'});
            e.ctx.applyMergedServerCanvas(remote);
        }else if(interleave==='removed')evaluate(e.ctx,"canvasState.nodes=[];canvas.nodes=canvasState.nodes");
        else if(interleave==='missing-images')delete e.node().images;
        else evaluate(e.ctx,"canvas.project_id='another'");
        const dialog=e.ctx.document.body.children.find(el=>el.id==='smartImageDeleteScopeBackdrop');
        assert.ok(dialog);
        dialog.dispatchEvent(event({closest:()=>({dataset:{scope:'canvas'}})},{type:'click'}));
        await deleting;
        if(interleave==='remote'){
            assert.deepEqual(fromContext(e.node().images).map(img=>img.url),['/b.png','/remote.png']);
            assert.equal(e.node().userTouchedAt,1234);
        }else assert.equal(evaluate(e.ctx,'undoStack.length'),0);
    }
});

test('original media undo rejects a resurrected conversation intent before POST and leaves its stack intact',async()=>{
    const e=editor([{id:'chat',type:'smart-conversation',...identity,messages:[]}]);
    let server=fromContext(e.ctx.canvasForStorage()),posts=0;
    e.ctx.fetch=async(url,options={})=>{
        if(url.endsWith('/original/restore')){posts++;return {ok:true,status:200,json:async()=>({canvas:server})};}
        if(options.method==='PATCH'){
            for(const mutation of JSON.parse(options.body).mutations)if(mutation.op==='upsert_node')server.nodes[server.nodes.findIndex(n=>n.id===mutation.node.id)]=mutation.node;
            server.revision++;return {ok:true,status:200,json:async()=>({saved:true,canvas:server,revision:server.revision, saved_revision:server.revision})};
        }
        return {ok:true,status:200,json:async()=>({saved:true,revision:server.revision, saved_revision:server.revision})};
    };
    const before={...e.node('chat'),messages:[{id:'old-server',role:'user',status:'pending',request_id:'old-request',text:'old input'}]};
    const delta=e.ctx.canvasCore.smartCanvasActionDelta({nodes:[before]},{nodes:[e.node('chat')]});
    const token={projectOriginalDelete:{assetId:'asset-old',deletionId:'deletion-old',projectId:'unit-392',localActionDelta:delta}};
    e.ctx.pushUndo(token);
    await e.ctx.performUndo();
    assert.equal(posts,0,'no restore POST may precede the D3 preflight');
    assert.equal(evaluate(e.ctx,'undoStack.length'),1);
    assert.deepEqual(fromContext(e.node('chat').messages),[]);
    assert.equal(e.node('chat').userTouchedAt,null);
    assert.ok(e.harness.toasts.includes('smart.canvasConflict'));
});

test('original media undo does not treat a malformed present local delta as an absent legacy field',async()=>{
    for(const delta of [null,false]){
        const e=editor([{id:'photo',type:'smart-image',...identity,images:[]}]);
        const server=fromContext(e.ctx.canvasForStorage());let restores=0;
        e.ctx.fetch=async(url,options={})=>{
            if(url.endsWith('/original/restore'))restores++;
            return {ok:true,status:200,json:async()=>({canvas:server,items:[],saved:true,revision:server.revision})};
        };
        e.ctx.pushUndo({projectOriginalDelete:{assetId:'a',deletionId:'d',projectId:'unit-392',localActionDelta:delta}});
        const content=()=>e.stored().map(node=>fromContext(e.ctx.smartHumanEditContent(node)));
        const before=content();
        await e.ctx.performUndo();
        assert.equal(restores,0,'malformed stored delta must fail before restoring external media');
        assert.deepEqual(content(),before);
        assert.deepEqual(Object.fromEntries(Object.keys(identity).map(key=>[key,e.node('photo')[key]])),identity);
        assert.equal(evaluate(e.ctx,'undoStack.length'),1);
        assert.ok(e.harness.toasts.length>0);
    }
});

test('original restore uses the unified receiver and preserves post-request local edits and newer server nodes',async()=>{
    const e=editor([{id:'photo',type:'smart-image',...identity,images:[]},original()]);
    e.ctx.persistedDurableSnapshot=e.ctx.FireflyProjectCanvasMutations.durableSnapshotFromCanvas(e.ctx.canvasForStorage());
    let resolveRestore,server=fromContext(e.ctx.canvasForStorage());
    e.ctx.fetch=async(url,options={})=>{
        if(url === '/api/canvases/unit-392') return {ok:true,status:200,json:async()=>({canvas:structuredClone(server)})};
        if(url.endsWith('/original/restore'))return new Promise(resolve=>{resolveRestore=resolve;});
        if(options.method==='PATCH'){
            for(const mutation of JSON.parse(options.body).mutations){
                if(mutation.op==='upsert_node')server.nodes[server.nodes.findIndex(n=>n.id===mutation.node.id)]=mutation.node;
            }
            server.revision++;
            return {ok:true,status:200,json:async()=>({saved:true,canvas:server,revision:server.revision, saved_revision:server.revision})};
        }
        return {ok:true,status:200,json:async()=>({saved:true,revision:server.revision, saved_revision:server.revision})};
    };
    const restoring=e.ctx.restoreSmartProjectOriginalUndo({projectOriginalDelete:{assetId:'a',deletionId:'d',projectId:'unit-392'}});
    for(let i=0;i<20&&!resolveRestore;i++)await new Promise(resolve=>setImmediate(resolve));
    assert.ok(resolveRestore);
    const restored=fromContext(e.ctx.canvasForStorage());restored.revision=1;restored.nodes[0].images=[{asset_id:'a'}];
    server=structuredClone(restored);server.revision=2;server.nodes.push({...original(),id:'remote'});
    e.ctx.applyMergedServerCanvas(server);
    e.node('original').text='late local';e.ctx.scheduleSave();
    resolveRestore({ok:true,json:async()=>({canvas:restored})});
    await restoring;
    assert.ok(await e.ctx.refreshSmartCanvasAuthority(e.ctx.smartCanvasPendingState()));
    assert.ok(e.node('remote'));
    assert.equal(e.node('original').text,'late local');
    assert.equal(e.node('photo').userTouchedAt,null);
    assert.equal(fromContext(e.ctx.smartCanvasPendingState().server).nodes.find(n=>n.id==='original').text,'late local');
});

test('delete original scopes T to the exact output owner and restores its previous T in the same media undo',async()=>{
    const image={asset_id:'a',output_id:'out-a'};
    const e=editor([{id:'photo',type:'smart-image',...identity,images:[image]},{...original(),id:'other'}]);
    let server=fromContext(e.ctx.canvasForStorage());server.revision=1;server.history=[{id:'history',result_node_id:'photo',outputs:[image]}];
    e.ctx.applyMergedServerCanvas(server);
    const response=data=>({ok:true,status:200,json:async()=>structuredClone(data)});
    e.ctx.fetch=async(url,options={})=>{
        if(url === '/api/canvases/unit-392') return response({canvas:server});
        if(url.endsWith('/original/delete')){
            server.nodes[0].images=[];server.history[0].outputs=[];server.revision++;
            server.nodes.push({...original(),id:'remote'});
            return response({canvas:server,deleted:{deletion_id:'d',result_node_id:'photo',output_id:'out-a'}});
        }
        if(url.endsWith('/original/restore')){
            server.nodes[0].images=[image];server.history[0].outputs=[image];server.revision++;
            return response({canvas:server,restored:{deletion_id:'d',result_node_id:'photo',output_id:'out-a'}});
        }
        if(options.method==='PATCH'){
            for(const mutation of JSON.parse(options.body).mutations)if(mutation.op==='upsert_node')server.nodes[server.nodes.findIndex(n=>n.id===mutation.node.id)]=mutation.node;
            server.revision++;return response({canvas:server,saved:true,revision:server.revision, saved_revision:server.revision});
        }
        return response({saved:true,revision:server.revision, saved_revision:server.revision});
    };
    await e.ctx.deleteSmartProjectOriginal('history',0);
    assert.equal(e.node('photo').userTouchedAt,1234);
    assert.equal(e.node('other').userTouchedAt,700);
    assert.equal(e.node('remote').userTouchedAt,700);
    assert.equal(evaluate(e.ctx,'undoStack.length'),1);
    await e.ctx.performUndo();
    assert.equal(e.node('photo').userTouchedAt,null);
    assert.equal(e.node('photo').createdBy,'agent');
    assert.equal(e.node('photo').promptEditedByUser,false);
    assert.equal(e.node('photo').images[0].output_id,'out-a');
    assert.ok(e.node('remote'));
});

function conversationEditor(){
    const payload={conversationProtocol:1,projectId:'unit-392',nodeId:'talk',requestId:'r',text:'hello',humanIntent:true};
    const record={kind:'conversation',actionId:'a',payload};
    const e=editor([{id:'talk',type:'smart-conversation',...identity,messages:[],pendingActionResumes:[record]}]);
    Object.assign(e.ctx,{AbortController,conversationCanvasLastAcceptedRevision:0,conversationTaskPolls:new Map()});
    return {...e,entry:{...record,nodeId:'talk'},payload,server:fromContext(e.ctx.canvasForStorage())};
}

test('conversation preparation revalidates the original intent after each registration await',async()=>{
    for(const phase of [0,1,2,3]){
        const e=conversationEditor();
        let step=0,release;
        const pause=async()=>{if(step++===phase)await new Promise(resolve=>{release=resolve;});};
        e.ctx.fetch=async url=>{
            await pause();
            return {ok:true,status:200,json:async()=>{await pause();return url.endsWith('/messages/r')?{detail:'not registered'}:{canvas:e.server};}};
        };
        const preparing=e.ctx.prepareConversationAction(e.entry);
        for(let i=0;i<20&&!release;i++)await new Promise(resolve=>setImmediate(resolve));
        assert.ok(release);
        e.node().pendingActionResumes=[];
        release();
        await assert.rejects(preparing,/smart.canvasConflict/);
        assert.equal(e.node().userTouchedAt,null);
    }
});

test('conversation reconciliation rejects malformed present outboxes even when a registered message matches',async()=>{
    for(const bad of [null,false,{},[null],[{kind:'conversation',actionId:'a',payload:null}]]){
        const e=conversationEditor();let externalCalls=0;
        e.node().pendingActionResumes=bad;
        e.node().messages=[{id:'receipt',role:'user',request_id:'r',text:'hello',status:'pending',user_edit:true}];
        e.ctx.fetch=async()=>{externalCalls++;throw new Error('request reached external boundary');};
        await assert.rejects(e.ctx.prepareConversationAction(e.entry),
            /Invalid (pendingActionResumes|pending action record|conversation intent payload)/);
        assert.equal(externalCalls,0);
    }
});

function generatedCard(count, extra={}){
    const images=Array.from({length:count},(_,i)=>({url:`/image-${i}.png`,width:1024,height:768,output_id:`out-${i}`}));
    return {id:'photo',type:'smart-image',...identity,x:18,y:23,w:count===2?436:640,h:count===2?272:428,
        _batchTotal:count,_generationAspect:{w:4,h:3},scale:0.8,images,...extra};
}
function cardView(e){
    const node=e.node('photo');
    const layout=e.ctx.imageLayout(node.images,1,node);
    const html=e.ctx.nodeBodyHtml(node,layout);
    return {cells:(html.match(/class="(?:thumb-item|thumb-empty-slot|image-wrap)\b/g)||[]).length,
        empty:html.includes('thumb-empty-slot'),bounds:[layout.width,layout.height]};
}
function dragFirstThumbnail(e){
    e.thumb.dispatchEvent(e.pointer({type:'mousedown',detail:1}));
    e.ctx.onmousemove(e.pointer({clientX:800,clientY:300}));
    e.ctx.onmouseup(e.pointer({clientX:800,clientY:300}));
}

test('#778 redo returns a detached thumbnail to the released position in one step',async()=>{
    const e=pointerEditor([generatedCard(2)]);
    const before=e.stored();
    e.thumb.dispatchEvent(e.pointer({type:'mousedown',detail:1,clientX:120,clientY:140}));
    e.ctx.onmousemove(e.pointer({clientX:132,clientY:140}));
    e.ctx.scheduleSave();
    const stepsDuringDrag=evaluate(e.ctx,'undoStack.length');
    const drop=e.pointer({clientX:1120,clientY:610});
    e.ctx.onmousemove(drop);
    e.ctx.onmouseup(drop);
    const after=e.stored(), detached=after.find(node=>node.id!=='photo');
    const bounds=()=>fromContext(e.ctx.nodeRect(e.node(detached.id)));
    const released=bounds();
    assert.deepEqual([released.x+released.width/2,released.y+released.height/2],[1120,610]);
    const overlap=()=>{
        const a=e.ctx.nodeRect(e.node('photo')), b=bounds();
        return Math.max(0,Math.min(a.x+a.width,b.x+b.width)-Math.max(a.x,b.x))
            * Math.max(0,Math.min(a.y+a.height,b.y+b.height)-Math.max(a.y,b.y));
    };
    assert.equal(overlap(),0);
    assert.equal(evaluate(e.ctx,'undoStack.length'),1);
    for(let i=0;i<3;i++){
        await e.ctx.performUndo();
        assert.deepEqual(e.stored(),before);
        assert.equal(evaluate(e.ctx,'undoStack.length'),0);
        await e.ctx.performRedo();
        assert.deepEqual({...bounds(),overlap:overlap()},{...released,overlap:0});
        assert.deepEqual(e.stored(),after);
        assert.equal(evaluate(e.ctx,'undoStack.length'),1);
    }
    assert.equal(stepsDuringDrag,0);
});

test('#778 dropping a detached thumbnail on the asset panel still leaves one undoable split',async()=>{
    const e=pointerEditor([generatedCard(2)]);
    const before=e.stored(), panel=e.harness.makeElement();
    Object.assign(e.ctx,{assetLibraryOpen:true,assetPanel:panel,assetDropZone:null,
        activeAssetLibraryId:'project',PROJECT_ASSET_LIBRARY_ID:'project'});
    e.ctx.document.elementFromPoint=()=>panel;
    panel.contains=hit=>hit===panel;
    dragFirstThumbnail(e);
    const split=e.stored();
    assert.equal(split.length,2);
    assert.equal(evaluate(e.ctx,'undoStack.length'),1);
    await e.ctx.performUndo();
    assert.deepEqual(e.stored(),before);
    await e.ctx.performRedo();
    assert.deepEqual(e.stored(),split);
});

test('#778 direct image creation and a port dropped on blank canvas remain separate undo steps',async()=>{
    const e=pointerEditor([generatedCard(2)]);
    const before=editGraph(e);
    const created=e.ctx.createImageNodeAt({x:880,y:160});
    const direct=editGraph(e);
    assert.equal(direct.nodes.length,2);
    assert.equal(evaluate(e.ctx,'undoStack.length'),1);
    e.ctx.capturePendingUndo();
    e.ctx.handlePortDrop({fromId:created.id,fromPort:'out',moved:true},e.pointer({clientX:1420,clientY:350}));
    const connected=editGraph(e);
    assert.equal(connected.nodes.length,3);
    assert.equal(connected.connections.length,1);
    assert.equal(evaluate(e.ctx,'undoStack.length'),2);
    await e.ctx.performUndo();
    assert.deepEqual(editGraph(e),direct);
    await e.ctx.performUndo();
    assert.deepEqual(editGraph(e),before);
    await e.ctx.performRedo();
    assert.deepEqual(editGraph(e),direct);
    await e.ctx.performRedo();
    assert.deepEqual(editGraph(e),connected);
});

test('#775 dragging an output out and redoing it restore the same single card as canvas deletion',async()=>{
    const e=pointerEditor([generatedCard(2)]);
    evaluate(e.ctx,"canvas.history=[{id:'history',result_node_id:'photo',outputs:JSON.parse(JSON.stringify(canvas.nodes[0].images))}]");
    const before=e.stored(), history=fromContext(evaluate(e.ctx,'canvas.history'));
    const removing=editor([generatedCard(2)]);
    await removing.ctx.deleteImage('photo',0);
    const single=cardView(removing);
    assert.deepEqual(single,{cells:1,empty:false,bounds:[520,390]});
    dragFirstThumbnail(e);
    const assertDetached=()=>{
        const nodes=e.stored();
        assert.deepEqual(nodes.find(node=>node.id==='photo').images,before[0].images.slice(1));
        assert.deepEqual(nodes.find(node=>node.id!=='photo').images,before[0].images.slice(0,1));
        assert.deepEqual(fromContext(evaluate(e.ctx,'canvas.history')),history);
        assert.deepEqual(cardView(e),single);
        assert.equal(e.node()._batchTotal,1);
    };
    assertDetached();
    await e.ctx.performUndo();
    assert.deepEqual(e.stored(),before);
    await e.ctx.performRedo();
    assertDetached();
});

test('#775 a multi-row generation reflows to the actual survivors, without an extra row',()=>{
    const e=pointerEditor([generatedCard(3)]);
    dragFirstThumbnail(e);
    assert.deepEqual(cardView(e),{cells:2,empty:false,bounds:[436,224]});
    assert.deepEqual(e.stored().find(node=>node.id==='photo').images.map(image=>image.output_id),['out-1','out-2']);
});

test('#775 a stale layout count alone is not evidence of outstanding candidates',()=>{
    const e=pointerEditor([generatedCard(2,{_batchTotal:4})]);
    dragFirstThumbnail(e);
    assert.deepEqual(cardView(e),{cells:1,empty:false,bounds:[520,390]});
});

test('#775 active tasks and genuine missing candidates retain their slots when an image detaches',()=>{
    for(const status of ['pending','partial_failed','timeout','download_failed']){
        const card=generatedCard(2,{_batchTotal:3,pending:status==='pending'?1:0});
        card.images.forEach((image,i)=>image.candidate_index=i);
        const e=pointerEditor([card]);
        const record={type:'online-image',task_id:'project_img_source',result_node_id:'photo',status,
            request_payload:{n:3},outputs:card.images};
        evaluate(e.ctx,`canvas.history=[${JSON.stringify(record)}]`);
        if(status==='download_failed') e.ctx.canvasResultRetrieval={nodeView:()=>({hasMissing:true}),batchHeight:()=>0};
        dragFirstThumbnail(e);
        const source=e.node('photo');
        assert.equal(source.images.length,1,status);
        assert.deepEqual([source._batchTotal,source.w,source.h],[3,card.w,card.h],status);
    }
});

test('#775 detaching a thumbnail reflows content inside user and layout-owned bounds',()=>{
    for(const owner of ['manual','frame']){
        const source=generatedCard(2,{w:318,h:231,_userSized:owner==='manual'});
        const frame={id:'frame',type:'smart-group',layoutFrame:true,items:['photo'],w:600,h:500};
        const e=pointerEditor(owner==='frame'?[source,frame]:[source]);
        dragFirstThumbnail(e);
        assert.deepEqual(cardView(e),{cells:1,empty:false,bounds:[318,231]},owner);
        assert.equal(e.node().scale,source.scale);
    }
});

test('#775 confirmed missing input reflows like deletion even when undo cannot restore the file',async()=>{
    const e=editor([generatedCard(2,{images:[{asset_id:'gone'},{asset_id:'live',width:1024,height:768}]})]);
    loadModules(e.ctx,['canvas-node-ops.js']);
    const server=fromContext(e.ctx.canvasForStorage());
    server.revision=1;
    e.node().x+=20;
    const response=data=>({ok:true,status:200,json:async()=>structuredClone(data)});
    e.ctx.fetch=async(url,options={})=>{
        if(url.endsWith('/trash/media'))return response({items:[]});
        if(url.endsWith('/media'))return response({items:[{asset_id:'live'}]});
        if(options.method==='PATCH'){
            const node=JSON.parse(options.body).mutations.find(m=>m.op==='upsert_node').node;
            if(node.images.some(image=>image.asset_id==='gone'))return {ok:false,status:400,json:async()=>({detail:'project media not found: gone'})};
            server.nodes[0]=node;
            server.revision++;
        }
        return response({canvas:server,saved:true,revision:server.revision,saved_revision:server.revision});
    };
    assert.equal(await e.ctx.saveCanvas(),false);
    assert.equal(await e.ctx.removeMissingProjectMedia(),true);
    assert.deepEqual(server.nodes[0].images.map(image=>image.asset_id),['live']);
    const single={cells:1,empty:false,bounds:[520,390]};
    assert.deepEqual(cardView(e),single);
    await e.ctx.performUndo();
    assert.equal(evaluate(e.ctx,'redoStack.length'),1);
    assert.deepEqual(cardView(e),single);
    await e.ctx.performRedo();
    assert.equal(evaluate(e.ctx,'redoStack.length'),0);
    assert.deepEqual(cardView(e),single);
});

test('thumb detach keeps a fresh user identity and includes source media T in the same undo',async()=>{
    const e=pointerEditor([{id:'photo',type:'smart-image',...identity,images:[{url:'/a.png'},{url:'/b.png'}],x:0,y:0}]);
    const before=e.stored();
    e.ctx.capturePendingUndo();
    e.ctx.thumbDragState={nodeId:'photo',imgIndex:0,startX:0,startY:0,detached:false};
    e.ctx.onmousemove(e.pointer({clientX:50,clientY:30}));
    e.ctx.onmouseup(e.pointer({clientX:50,clientY:30}));
    assert.equal(e.node('photo').userTouchedAt,1234);
    const detached=e.stored().find(node=>node.id!=='photo');
    assert.equal(detached.createdBy,'user');assert.equal(detached.userTouchedAt,null);
    await e.ctx.performUndo();
    assert.deepEqual(e.stored(),before);
});

test('group and ungroup attribute rerouted or removed incoming edges even without inputNodeIds',()=>{
    const e=editor([{id:'photo',type:'smart-image',...identity,images:[{url:'/a.png'}],x:0,y:0},original()]);
    evaluate(e.ctx,"canvas.connections=[{from:'photo',to:'original',kind:'flow'}];canvasState.selectedId='photo'");
    e.ctx.groupSelectedNodes();
    assert.equal(e.node('original').userTouchedAt,1234);
    e.node('original').userTouchedAt=1500;
    const group=e.stored().find(node=>node.type==='smart-group');
    e.ctx.ungroupNode(group.id);
    assert.equal(e.node('original').userTouchedAt,1234);
});

test('canvas plus original deletion is one undo step restoring both its image and prior T',async()=>{
    const image={asset_id:'a',output_id:'out-a'};
    const sibling={asset_id:'b',output_id:'out-b'};
    const e=editor([{id:'photo',type:'smart-image',...identity,images:[image,sibling],w:436,h:272,scale:0.8,_batchTotal:2}]);
    let server=fromContext(e.ctx.canvasForStorage());server.revision=1;server.history=[{id:'history',result_node_id:'photo',outputs:[image,sibling]}];
    e.ctx.applyMergedServerCanvas(server);
    const response=data=>({ok:true,status:200,json:async()=>structuredClone(data)});
    e.ctx.fetch=async(url,options={})=>{
        if(url === '/api/canvases/unit-392') return response({canvas:server});
        if(url.endsWith('/original/delete')){server.history[0].outputs=[sibling];server.revision++;return response({canvas:server,deleted:{deletion_id:'d',result_node_id:'photo',output_id:'out-a'}});}
        if(url.endsWith('/original/restore')){server.history[0].outputs=[image,sibling];server.revision++;return response({canvas:server});}
        if(options.method==='PATCH'){
            for(const mutation of JSON.parse(options.body).mutations)if(mutation.op==='upsert_node')server.nodes[0]=mutation.node;
            server.revision++;return response({canvas:server,saved:true,revision:server.revision, saved_revision:server.revision});
        }
        return response({saved:true,revision:server.revision, saved_revision:server.revision});
    };
    const deleting=e.ctx.deleteImage('photo',0);
    e.ctx.document.body.children.find(el=>el.id==='smartImageDeleteScopeBackdrop').dispatchEvent(event({closest:()=>({dataset:{scope:'both'}})},{type:'click'}));
    await deleting;
    for(let i=0;i<20;i++)await new Promise(resolve=>setImmediate(resolve));
    assert.equal(evaluate(e.ctx,'undoStack.length'),1);
    assert.deepEqual(server.nodes[0].images.map(item=>item.output_id),['out-b']);
    assert.deepEqual([server.nodes[0].w,server.nodes[0].h,server.nodes[0].scale,server.nodes[0]._batchTotal],[undefined,undefined,undefined,1]);
    await e.ctx.performUndo();
    assert.equal(e.node().userTouchedAt,null);
    assert.deepEqual(fromContext(e.node().images).map(item=>item.output_id),['out-a','out-b']);
    assert.deepEqual([e.node().w,e.node().h,e.node().scale,e.node()._batchTotal],[436,272,0.8,2]);
});

test('Alt-dragging a group keeps copied container new but touches actually moved existing members',()=>{
    const e=pointerEditor([{id:'g',type:'smart-group',...identity,images:[],items:['member'],x:0,y:0,w:400,h:400},{id:'member',type:'smart-prompt',...identity,x:20,y:20,w:300,h:200,text:'keep'}]);
    e.el.onmousedown(e.pointer({altKey:true}));
    e.ctx.onmousemove(e.pointer({clientX:500,clientY:500}));
    e.ctx.onmouseup(e.pointer({clientX:500,clientY:500}));
    const copy=e.stored().find(node=>!['g','member'].includes(node.id));
    assert.equal(copy.createdBy,'user');assert.equal(copy.userTouchedAt,null);
    assert.equal(e.node('member').userTouchedAt,1234);
    assert.equal(e.node('g').userTouchedAt,null);
});

test('quick image rename submits against the current node after a server receive, preserving new media',()=>{
    const e=editor([{id:'photo',type:'smart-image',...identity,images:[{url:'/a.png',name:'a'}]}]);
    loadModules(e.ctx,['canvas-quick-edit.js']);
    const anchor=e.harness.makeElement();
    e.ctx.world.querySelector=()=>({querySelector:()=>anchor});
    const create=e.ctx.document.createElement;e.ctx.document.createElement=tag=>Object.assign(create(tag),{select(){}});
    e.ctx.quickEditNode(e.node());
    const input=e.ctx.document.body.children.at(-1);
    const remote=fromContext(e.ctx.canvasForStorage());remote.revision=1;remote.nodes[0].images.push({url:'/remote.png'});
    e.ctx.applyMergedServerCanvas(remote);
    input.value='renamed';input.dispatchEvent(event(input,{type:'keydown',key:'Enter'}));
    assert.equal(e.node().images[0].name,'renamed');
    assert.equal(e.node().images.length,2);
    assert.equal(e.node().userTouchedAt,1234);
});

test('node-internal prompt panel resizing changes node geometry with T but never P',()=>{
    for(const selector of ['[data-llm-instruction-resize]','[data-prompt-split-resize]']){
        const e=pointerEditor([{id:'photo',type:'smart-prompt',...identity,x:0,y:0,w:316,h:500,text:'keep'}]);
        const handle=e.harness.makeElement();
        e.ctx.bindPromptNodeControls(e.form({[selector]:[handle]}),e.node());
        handle.dispatchEvent({...e.pointer(),type:'mousedown'});
        e.ctx.onmousemove(e.pointer({clientY:80}));e.ctx.onmouseup(e.pointer({clientY:80}));
        assert.equal(e.node().userTouchedAt,1234);
        assert.equal(e.node().promptEditedByUser,false);
        assert.equal(e.ctx.smartCanvasPendingState().journal.hasPending(),true);
    }
});

test('zero pointer movement does not normalize implicit geometry or create a human edit',()=>{
    for(const selector of ['.node-resize-handle','[data-llm-instruction-resize]','[data-prompt-split-resize]']){
        const e=pointerEditor([{id:'photo',type:'smart-prompt',...identity,text:'keep',x:0,y:0}]);
        let handle=e.resize;
        if(selector!=='.node-resize-handle'){
            handle=e.harness.makeElement();e.ctx.bindPromptNodeControls(e.form({[selector]:[handle]}),e.node());
        }
        const before=e.stored();
        handle.dispatchEvent({...e.pointer(),type:'mousedown'});
        e.ctx.onmousemove(e.pointer());e.ctx.onmouseup(e.pointer());
        assert.deepEqual(e.stored(),before,selector);
        assert.equal(evaluate(e.ctx,'undoStack.length'),0);
    }
});

test('a server geometry update during pointer-down without movement remains automatic',()=>{
    for(const gesture of ['resize','drag']){
        const e=pointerEditor([{id:'photo',type:'smart-image',...identity,x:0,y:0,w:200,h:200,scale:1,images:[]}]);
        if(gesture==='resize')e.resize.dispatchEvent({...e.pointer(),type:'mousedown'});else e.el.onmousedown(e.pointer());
        const remote=fromContext(e.ctx.canvasForStorage());remote.revision=1;remote.nodes[0].x=100;remote.nodes[0].w=250;
        e.ctx.applyMergedServerCanvas(remote);
        e.ctx.onmouseup(e.pointer());
        assert.equal(e.node().userTouchedAt,null,gesture);
        assert.equal(evaluate(e.ctx,'undoStack.length'),0,gesture);
        assert.equal(e.node().positionUpdatedAt,undefined,gesture);
    }
});

test('original deletion touches an owner whose exact output changes only through its tombstone',async()=>{
    const e=editor([{id:'photo',type:'smart-image',...identity,images:[]}]);
    let server=fromContext(e.ctx.canvasForStorage());server.revision=1;
    server.history=[{id:'history',result_node_id:'photo',outputs:[{asset_id:'a',output_id:'out-a'}]}];
    e.ctx.applyMergedServerCanvas(server);
    e.ctx.fetch=async(url,options={})=>{
        if(url.endsWith('/original/delete')){
            server.revision++;server.history[0].outputs=[];
            server.nodes[0].deletedOutputTombstones=[{deleted_output_id:'out-a',deletion_id:'d'}];
            return {ok:true,status:200,json:async()=>({canvas:structuredClone(server),deleted:{deletion_id:'d',result_node_id:'photo',output_id:'out-a'}})};
        }
        if(options.method==='PATCH'){
            for(const mutation of JSON.parse(options.body).mutations)if(mutation.op==='upsert_node')server.nodes[0]=mutation.node;
            server.revision++;
        }
        return {ok:true,status:200,json:async()=>({canvas:structuredClone(server),saved:true,revision:server.revision, saved_revision:server.revision})};
    };
    await e.ctx.deleteSmartProjectOriginal('history',0);
    assert.equal(e.node().userTouchedAt,1234,JSON.stringify(e.harness.toasts));
    assert.equal(e.node().promptEditedByUser,false);
});

for(const images of [undefined, []]){
    test(`stale media deletion with ${images === undefined ? 'missing' : 'empty'} images is a no-op`, async()=>{
        const original={id:'image',type:'smart-image',...identity};
        if(images !== undefined) original.images=images;
        const e=editor([original]);
        const before=e.stored();
        await e.ctx.deleteImage('image',0);
        assert.deepEqual(e.stored(),before);
        assert.equal(evaluate(e.ctx,'undoStack.length'),0);
    });
}

test('human duplicate creates a fresh user identity without changing its source',()=>{
    const e=editor([original()]);
    const before=e.stored()[0];
    evaluate(e.ctx,"canvasState.selectedId='original'");
    e.ctx.duplicateSelectedNodes();
    const nodes=e.stored();
    assert.equal(nodes.length,2);
    assert.deepEqual(nodes.find(n=>n.id==='original'),before);
    const copy=nodes.find(n=>n.id!=='original');
    assert.equal(copy.createdBy,'user');
    assert.equal(copy.agentNodeId,null);
    assert.equal(copy.userTouchedAt,null);
    assert.equal(copy.promptEditedByUser,false);
    assert.equal(copy.created_at,1234);
    assert.equal(copy.text,'keep');
});
