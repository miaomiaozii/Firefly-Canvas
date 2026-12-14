// #493 §4.4：压缩标注的三个渲染/携带接缝（节点标记、历史格、结果吸收）。
// 只测真实渲染函数与真实携带函数的行为；文案是后端预渲染数据，前端不重复实现阶梯语义。
import test from 'node:test';
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import {createCanvasContext,loadModules,HTML_SCRIPT_ORDER,evaluate} from './harness.mjs';
import {Element} from './history-dom-493.mjs';
import {editor} from './smart-human-handlers-harness-392.mjs';

function parsedHost(){
    return new Element('div');
}

const NOTE = '已为本次请求压缩：PNG→WebP q90，4096→3072';

function classicContext(){
    const html=readFileSync(new URL('../../static/smart-canvas.html',import.meta.url),'utf8');
    const {ctx,harness}=createCanvasContext({locationSearch:'?id=ref-note-493'});
    for(const match of html.matchAll(/\bid="([^"]+)"/g)){
        const el=harness.element(match[1]);el.style.setProperty=(key,value)=>el.style[key]=value;el.style.removeProperty=key=>delete el.style[key];
    }
    const world=harness.element('world');world.childNodes=[];world.insertAdjacentHTML=()=>{};
    const create=ctx.document.createElement;ctx.document.createElement=tag=>{const el=create(tag);if(tag==='template')el.content={querySelector:()=>null};return el;};
    ctx.getComputedStyle=()=>({display:'none',getPropertyValue:()=>''});
    ctx.ResizeObserver=class{observe(){} disconnect(){}};ctx.MutationObserver=class{observe(){} disconnect(){}};
    ctx.Image=class{};ctx.CSS={escape:x=>x,supports:()=>false};ctx.BroadcastChannel=class{};
    ctx.fetch=async()=>({ok:true,json:async()=>({canvas:{nodes:[],connections:[],history:[]},groups:[],snapshots:[],annotations:[]})});
    loadModules(ctx,HTML_SCRIPT_ORDER);
    evaluate(ctx,readFileSync(new URL('../../static/js/i18n/smart-canvas.js',import.meta.url),'utf8'));
    return {ctx,harness};
}

function renderNodes(nodes){
    const {ctx}=classicContext();
    const create=ctx.document.createElement;
    let template;
    ctx.document.createElement=tag=>{
        const el=create(tag);
        if(tag==='template') template=el;
        return el;
    };
    evaluate(ctx,`canvas={nodes:${JSON.stringify(nodes)},connections:[],history:[]}; canvasState.nodes=canvas.nodes;`);
    evaluate(ctx, `window.StudioI18n.t=key=>window.StudioI18n.entries().zh[key]||key;`);
    ctx.render();
    const root=parsedHost();
    root.innerHTML=template.innerHTML;
    return {ctx,root};
}

const imageNode=(id,fields={})=>({id,type:'smart-image',images:[{url:'/a.png',width:400,height:400},{url:'/b.png',width:400,height:400}],...fields});
const charged={failedGenerationTasks:[{taskId:'project_img_782',at:1,error:'unknown',submissionUnknown:true}]};

test('#782 one interactive dot per node preserves reference, state and charge details',()=>{
    const {root,ctx}=renderNodes([
        imageNode('plain'),imageNode('ref',{reference_note:NOTE}),
        imageNode('status',charged),imageNode('both',{...charged,reference_note:NOTE}),
    ]);
    const dot=id=>root.querySelector(`button.node-state-dot[data-state-dot="${id}"]`);
    const status=dot('status');
    assert.equal(status.getAttribute('aria-label'),ctx.tr('smart.stateCharged'));
    assert.equal(dot('plain'),null);
    assert.equal(root.querySelectorAll('.node-state-dot').length,3);
    assert.equal(root.querySelector('.node-reference-prepared'),null);
    for(const id of ['ref','status','both']){
        const button=dot(id);
        assert.equal(button.getAttribute('type'),'button');
        const label=button.getAttribute('aria-label');
        assert.equal(button.getAttribute('title'),label);
        assert.equal(label.includes(NOTE),id!=='status');
        assert.equal(label.includes(status.getAttribute('aria-label')),id!=='ref');
        const content=ctx.stateDotPopoverContent(button);
        assert.ok(content);
        assert.equal(content.title,label);
        if(id!=='ref') assert.equal(content.hint,ctx.tr('smart.submissionUnconfirmed'));
    }
});

const mismatched={asset_id:'seen',url:'/a.jpeg',width:400,height:400,requested_format:'png',actual_format:'jpeg'};
test('#782 only verified mismatches get ordinals; a charge takes priority over format and reference',()=>{
    const images=[mismatched,{...mismatched,actual_format:'png'},{...mismatched,requested_format:'webp'}];
    const {root,ctx}=renderNodes([
        imageNode('formats',{images}), imageNode('all',{images,reference_note:NOTE,...charged}),
        imageNode('prepared',{images,reference_note:NOTE}),
        imageNode('legacy',{images:[{...mismatched,asset_id:''}]}),
    ]);
    assert.equal(root.querySelector('.image-format-warning'),null);
    assert.equal(root.querySelectorAll('.node-state-dot').length,3);
    for(const id of ['formats','all','prepared']){
        const dot=root.querySelector(`button.node-state-dot[data-state-dot="${id}"]`);
        assert.equal(dot.dataset.stateDotTone,id==='all'?'charged':'format');
        const title=dot.getAttribute('title');
        assert.equal(title,dot.getAttribute('aria-label'));
        assert.equal(ctx.stateDotPopoverContent(dot).title,title);
        assert.match(title,/第 1 张：.*JPEG.*PNG/);
        assert.match(title,/第 3 张：.*JPEG.*WebP/);
        assert.doesNotMatch(title,/第 2 张/);
        assert.equal(title.includes(NOTE),id!=='formats');
        assert.equal(title.includes(ctx.tr('smart.stateCharged')),id==='all');
    }
});

test('#782 group dot lists each member once, preserving status priority and reference notes',()=>{
    const {root,ctx}=renderNodes([
        imageNode('paid',{...charged,reference_note:NOTE}),
        imageNode('other',{reference_note:'补充说明',images:[mismatched]}),
        imageNode('none'),
        {id:'group',type:'smart-group',items:['other','paid','none'],images:[]},
    ]);
    const dots=root.querySelectorAll('button.node-state-dot');
    assert.equal(dots.length,1);
    const [dot]=dots;
    assert.equal(dot.dataset.stateDot,'group');
    assert.equal(dot.dataset.stateDotTone,'charged');
    const content=ctx.stateDotPopoverContent(dot);
    assert.equal(dot.getAttribute('title'),dot.getAttribute('aria-label'));
    for(const text of [NOTE,'补充说明',ctx.tr('smart.stateCharged')]) assert.ok(dot.getAttribute('title').includes(text),text);
    assert.deepEqual(Array.from(content.items,item=>item.id),['other','paid']);
    assert.ok(content.items[0].text.includes('补充说明'));
    for(const text of [content.items[0].text, dot.getAttribute('title')]) assert.match(text,/第 1 张：.*JPEG.*PNG/);
    assert.ok(content.items[1].text.includes(NOTE));
    assert.ok(content.items[1].text.includes(ctx.tr('smart.stateCharged')));
});

test('node reference note marker renders escaped data, stays empty without a note, and survives absorb replacement',()=>{
    const malicious='<script>alert(1)</script>" & $\'';
    const {ctx,root}=renderNodes([
        imageNode('none'),imageNode('empty',{reference_note:''}),
        imageNode('normal',{reference_note:NOTE}),imageNode('unsafe',{reference_note:malicious}),
    ]);
    assert.equal(root.querySelectorAll('.node-state-dot').length,2);
    const marker=root.querySelector('[data-state-dot="normal"]');
    assert.equal(marker.getAttribute('title'),NOTE);
    assert.equal(marker.getAttribute('aria-label'),NOTE);
    assert.equal(marker.children.length,0);
    assert.ok(!marker.textContent);
    assert.equal(root.querySelector('[data-state-dot="unsafe"]').getAttribute('title'),malicious);
    assert.doesNotMatch(root.innerHTML,/<script>/);
    assert.match(root.innerHTML,/&lt;script&gt;/);
    // absorb 语义：新结果带文案则覆盖；新结果不带则清除旧文案（节点状态镜像最新一次任务）。
    assert.equal(typeof ctx.applyResultReferenceNote,'function');
    const node={id:'n1',reference_note:'旧文案'};
    ctx.applyResultReferenceNote(node,{reference_note:NOTE});
    assert.equal(node.reference_note,NOTE);
    ctx.applyResultReferenceNote(node,{history_record:{reference_note:'历史文案'}});
    assert.equal(node.reference_note,'历史文案');
    ctx.applyResultReferenceNote(node,{});
    assert.ok(!('reference_note' in node));
});

test('#775 reference marker clears every media cell and control, including the legacy grid positions',()=>{
    const css=readFileSync(new URL('../../static/css/smart-canvas.css',import.meta.url),'utf8');
    assert.doesNotMatch(css,/\.node-reference-prepared\b/);
    const spec=grouped=>{
        const selector=grouped ? /\.image-node\.smart-group-node \{\s*--state-dot-inset:[^}]+/ : /\.image-node \{\s*--state-dot-size:[^}]+/;
        const rule=css.match(selector)[0];
        if(grouped) assert.match(rule,/--state-dot-size: clamp\(4px, calc\(8px .+\), 12px\)/,'group dot cannot exceed its padding');
        const [,target,cap]=rule.match(/--state-dot-size: clamp\(4px, calc\((\d+)px \/ var\(--canvas-scale, 1\)\), (\d+)px\)/).map(Number);
        const inset=Number(rule.match(/--state-dot-inset: (\d+)px/)[1]);
        const band=Number(rule.match(/--state-dot-band: (\d+)px/)[1]);
        if(grouped) assert.match(rule,/--state-dot-halo: 2px/);
        return {target,cap,inset,band};
    };
    // #775 Tabbit measurements inside the border. Only groups have a padding band.
    const boxes={
        single:[[0,0,440,440]],
        grid:[[19.5,40,129,129],[162.5,40,129,129]],
        detached:[[21,1,190,190],[224,0,192,192]],
        missing:[[20.5,1,129,129],[162.5,0,131,131]],
        video:[[0,0,520,293]],
        running:[[0,0,436,272]],
        failed:[[0,0,260,180]],
        controls:[[-7.1,36.9,12.2,12.2],[429,36.9,12.2,12.2],[13,13,10,10],[377,7,24,24],[-15,7,24,24]],
    };
    const overlaps={};
    for(const [kind,rects] of Object.entries(boxes)){
        const grouped=['grid','detached','missing'].includes(kind);
        const {target,cap,inset,band}=spec(grouped);
        for(const scale of [0.05,0.25,1,1.5,8]){
            const size=Math.min(cap,Math.max(4,target/scale));
            const pos=Math.min(inset,band-size);
            if(grouped) assert.ok(pos>=2 && pos+size+2<=16,'group dot and halo must fit inside the padding');
            for(const [i,[left,top,width,height]] of rects.entries()){
                const area=Math.max(0,Math.min(pos+size,left+width)-Math.max(pos,left))
                    *Math.max(0,Math.min(pos+size,top+height)-Math.max(pos,top));
                if(area!==0) overlaps[kind+i+'@'+scale]=area;
            }
        }
    }
    assert.deepEqual(overlaps,{});
});

test('history log card shows the note as a dot in the meta row and omits it when absent',()=>{
    const fixture=JSON.parse(readFileSync(new URL('./fixtures/retrieval-canonical-case10-493.json',import.meta.url),'utf8'));
    const log=structuredClone(fixture.history[0]);
    log.reference_note=NOTE;
    log.outputs.forEach(output=>{output.url=`/offline/${output.asset_id}.png`;});
    const {ctx,harness}=editor(fixture.nodes);
    loadModules(ctx,['canvas-result-retrieval.js']);
    Object.assign(ctx,{smartHistorySizeSummary:()=>'',smartHistoryResolutionTier:()=>'',historyLogModelMeta:()=>({}),formatRunDuration:()=>'',trf:x=>x,ico:()=>'',smartHistoryList:harness.makeElement()});
    const rendered=parsedHost();
    rendered.innerHTML=ctx.smartHistoryLogCardHtml(log,0);
    const noteEl=rendered.querySelector('.log-state-dot');
    assert.ok(noteEl,'note dot must render for a compressed record');
    assert.equal(noteEl.getAttribute('aria-label'),NOTE);
    assert.equal(noteEl.getAttribute('title'),NOTE);
    assert.ok(!noteEl.textContent,'the card shows a dot, same as the node, not the note text');
    assert.match(noteEl.parentNode.getAttribute('class'),/\blog-meta\b/,'the dot sits with the status chips');
    const bare=structuredClone(log);delete bare.reference_note;
    const bareRendered=parsedHost();
    bareRendered.innerHTML=ctx.smartHistoryLogCardHtml(bare,0);
    assert.equal(bareRendered.querySelector('.log-state-dot'),null);
});
