// #493 §4.4：压缩标注的三个渲染/携带接缝（节点标记、历史格、结果吸收）。
// 只测真实渲染函数与真实携带函数的行为；文案是后端预渲染数据，前端不重复实现阶梯语义。
import test from 'node:test';
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import {createCanvasContext,loadModules,HTML_SCRIPT_ORDER} from './harness.mjs';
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
    return {ctx,harness};
}

test('node reference note marker renders escaped data, stays empty without a note, and survives absorb replacement',()=>{
    const {ctx}=classicContext();
    assert.equal(typeof ctx.nodeReferenceNoteHtml,'function');
    assert.equal(ctx.nodeReferenceNoteHtml({}), '');
    assert.equal(ctx.nodeReferenceNoteHtml({reference_note:''}), '');
    const marker=ctx.nodeReferenceNoteHtml({reference_note:NOTE});
    assert.ok(marker.includes('node-reference-prepared'));
    assert.ok(marker.includes(`aria-label="${NOTE}"`));
    assert.ok(marker.includes(`title="${NOTE}"`));
    // The node shows only a dot; the text lives in the tooltip so it never covers the previews.
    assert.ok(!marker.includes('<span'), 'no visible note text on the node');
    const evil=ctx.nodeReferenceNoteHtml({reference_note:'<script>alert(1)</script>'});
    assert.ok(!evil.includes('<script>'));
    assert.ok(evil.includes('&lt;script&gt;'));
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
    const rule=css.match(/^\.node-reference-prepared\s*\{([^}]+)\}/m)[1];
    const px=property=>Number(rule.match(new RegExp('\\b'+property+':\\s*(-?[\\d.]+)px'))[1]);
    const x=px('left'), y=px('top'), w=px('width'), h=px('height');
    assert.match(rule,/position:\s*absolute/);
    assert.match(rule,/cursor:\s*help/);
    assert.deepEqual([w,h],[18,18]);
    // First four cases: Tabbit measurements relative to the positioning box (inside
    // the group border). Zoom transforms all siblings together, preserving disjointness.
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
        for(const [i,[left,top,width,height]] of rects.entries()){
            const area=Math.max(0,Math.min(x+w,left+width)-Math.max(x,left))
                *Math.max(0,Math.min(y+h,top+height)-Math.max(y,top));
            if(area!==0) overlaps[kind+i]=area;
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
    const noteEl=rendered.querySelector('.log-reference-prepared');
    assert.ok(noteEl,'note dot must render for a compressed record');
    assert.equal(noteEl.getAttribute('aria-label'),NOTE);
    assert.equal(noteEl.getAttribute('title'),NOTE);
    assert.ok(!noteEl.textContent,'the card shows a dot, same as the node, not the note text');
    assert.match(noteEl.parentNode.getAttribute('class'),/\blog-meta\b/,'the dot sits with the status chips');
    const bare=structuredClone(log);delete bare.reference_note;
    const bareRendered=parsedHost();
    bareRendered.innerHTML=ctx.smartHistoryLogCardHtml(bare,0);
    assert.equal(bareRendered.querySelector('.log-reference-prepared'),null);
});
