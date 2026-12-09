import test from 'node:test';
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import {loadModules,evaluate} from './harness.mjs';
import {editor} from './smart-human-handlers-harness-392.mjs';
import {Element} from './history-dom-493.mjs';

const savedFixture=JSON.parse(readFileSync(new URL('./fixtures/retrieval-canonical-case10-493.json',import.meta.url),'utf8'));

test('#684: the cancelled image charge warning shares the prompt row and reader without changing prompt copy',async()=>{
    const rail=new Element();
    const {ctx}=editor([],h=>h.elementsById.set('smartHistoryList',rail));
    const catalog={}, opened=[], copied=[];
    let locale='zh';
    ctx.window.StudioI18n={register:entries=>Object.assign(catalog,entries),t:key=>catalog[key]?.[locale]??key,lang:()=>locale};
    evaluate(ctx,readFileSync(new URL('../../static/js/i18n/smart-canvas.js',import.meta.url),'utf8'));
    Object.assign(ctx,{smartHistorySizeSummary:()=>'',smartHistoryResolutionTier:()=>'',historyLogModelMeta:()=>({}),formatRunDuration:()=>'',ico:()=>'',
        openLongContentReader:options=>opened.push(options),copyTextToClipboard:async text=>{copied.push(text);return true;},setTimeout:()=>0});
    const prompt='画一张 "萤火" <night> 海报\n保留下一行和 & 符号';
    const record={id:'cancelled',type:'online-image',status:'cancelled',outputs:[],prompt};
    const render=changes=>{
        const log={...record,...changes};
        evaluate(ctx,`canvas.history=[${JSON.stringify(log)}]`);
        rail.innerHTML=ctx.smartHistoryLogCardHtml(log,0);
        ctx.bindSmartHistoryWindow();
        return rail.querySelector('[data-long-content-open="history-prompt"]');
    };
    const mayFinish='任务已取消；仅停止本地取回，服务商可能仍会完成任务并扣费。';
    const alreadyCharged='任务已取消；仅停止本地取回，服务商可能已扣费。';
    const event={preventDefault(){},stopPropagation(){}};
    for(const [lang,error,warning] of [
        ['zh',mayFinish,'服务商可能仍会完成任务并扣费；仅停止了本地取回。'],
        ['zh',alreadyCharged,'服务商可能已扣费；仅停止了本地取回。'],
        ['en',mayFinish,'The provider may still finish and charge you. Only local retrieval stopped.'],
    ]){
        locale=lang;
        const row=render({error});
        assert.ok(rail.querySelector('.log-item.cancelled'));
        assert.equal(rail.querySelector('[data-long-content-open="history-error"]'),null,'no separate warning row on a cancelled card');
        for(const attr of ['title','aria-label']){
            assert.ok(row.getAttribute(attr).includes(warning),`${attr} includes the full charge warning`);
            assert.ok(row.getAttribute(attr).includes(prompt),`${attr} still exposes the prompt`);
        }
        assert.equal(row.querySelector('.log-prompt-text').textContent,prompt);
        row.onclick(event);
        assert.equal(opened.at(-1).text,`${warning}\n\n${prompt}`);
        assert.equal(opened.at(-1).trigger,row);
        await rail.querySelector('[data-history-copy-prompt]').onclick(event);
        assert.equal(copied.at(-1),prompt,'copy excludes the warning');
    }
    for(const changes of [{error:'任务已取消'},{type:'online-video',error:alreadyCharged}]){
        const row=render(changes);
        assert.equal(row.getAttribute('aria-label'),'Full generation prompt');
        row.onclick(event);
        assert.equal(opened.at(-1).text,prompt);
    }
    const noPrompt=render({error:mayFinish,prompt:''});
    assert.ok(noPrompt.getAttribute('aria-label').includes('The provider may still finish and charge you.'));
    assert.ok(rail.querySelector('[data-history-copy-prompt]').disabled);
    noPrompt.onclick(event);
    assert.equal(opened.at(-1).text,'The provider may still finish and charge you. Only local retrieval stopped.');
});
const cases=process.env.FIREFLY_HISTORY_CANONICAL
    ? JSON.parse(readFileSync(process.env.FIREFLY_HISTORY_CANONICAL,'utf8'))
    : [{canvas:savedFixture,listing:{groups:[savedFixture.history[0].download]},saved:2}];
for(const fixture of cases) test(`restarted canonical: ${fixture.saved} saved, ${4-fixture.saved} missing have separate bound rail cells`,async()=>{
    const rail=new Element(), modal=new Element(), panel=new Element(), badge=new Element('button');
    const {ctx}=editor(fixture.canvas.nodes,h=>{h.elementsById.set('smartHistoryList',rail);h.elementsById.set('smartHistoryModal',modal);});
    loadModules(ctx,['canvas-result-retrieval.js']);
    Object.assign(ctx,{smartHistorySizeSummary:()=>'',smartHistoryResolutionTier:()=>'',historyLogModelMeta:()=>({}),formatRunDuration:()=>'',ico:()=>'',getComputedStyle:()=>({gap:'8px'})});
    evaluate(ctx,`canvas=${JSON.stringify(fixture.canvas)}`);
    fixture.canvas=ctx.hydrateProjectMediaReferences(fixture.canvas);
    const document=ctx.document, originalGet=document.getElementById;
    document.getElementById=id=>({smartRetrievalToggle:badge,smartRetrievalPanel:panel}[id]||originalGet(id));
    document.createElement=tag=>new Element(tag);
    evaluate(ctx,`canvas=${JSON.stringify(fixture.canvas)};canvasState.nodes=canvas.nodes`);
    const log=fixture.canvas.history[0], group=fixture.listing.groups[0], calls=[];
    const api=ctx.canvasResultRetrieval;
    api.configure({getProjectId:()=>fixture.canvas.id,getHistory:()=>fixture.canvas.history,adoptCanonical:async()=>true,fetch:async(url,options)=>{
        calls.push({url,options});return {ok:true,json:async()=>options.method?group:fixture.listing};
    }});
    await api.refresh();ctx.renderSmartCanvasHistory();
    const cells=rail.querySelectorAll('.log-item');
    assert.equal(cells.length,4);
    assert.equal(new Set(cells.map(cell=>cell.dataset.historyCell)).size,4);
    assert.ok(cells.every(cell=>cell.querySelectorAll('.log-media-card').length===1),'each legacy full-width gallery contains one occurrence, never four clipped slides');
    const saved=cells.flatMap(cell=>cell.querySelectorAll('.log-media-card.is-image'));
    assert.deepEqual(saved.map(card=>card.dataset.outputId),log.outputs.map(output=>output.output_id));
    const missing=cells.flatMap(cell=>cell.querySelectorAll('.retrieval-slot'));
    assert.equal(missing.length,4-fixture.saved);
    assert.deepEqual(missing.map(slot=>slot.dataset.retrievalSlot),group.items.slice(fixture.saved).map(item=>item.id));
    assert.equal(rail.querySelectorAll('[data-retrieval-all]').length,fixture.saved===3?0:1);
    if(fixture.saved===3){
        assert.equal(rail.querySelectorAll('[data-retrieval-item]').length,0);
        assert.match(missing[0].querySelector('[role="status"]').textContent,/无法取回|unavailable/);
        assert.doesNotMatch(rail.querySelector('.retrieval-summary').querySelector('strong').textContent,/待取回|awaiting retrieval/);
    }else{
        for(const slot of missing){
            const button=slot.querySelector('[data-retrieval-item]');assert.equal(typeof button.onclick,'function');
            await button.onclick({stopPropagation(){}});
            const posted=calls.filter(call=>call.options.method==='POST').at(-1);
            assert.deepEqual(JSON.parse(posted.options.body).item_ids,[slot.dataset.retrievalSlot]);
        }
    }
    badge.onclick();
    assert.equal(panel.querySelector('h3').textContent,log.prompt);
    assert.equal(panel.querySelector('h3').children.length,0,'user title is escaped, not executable markup');
    assert.equal(panel.querySelector('section').dataset.retrievalGroup,group.history_id);
    const unchanged=JSON.stringify(fixture.canvas);
    const legacy={...log,id:'legacy',task_id:'no-trusted-queue',outputs:log.outputs,client_batchTotal:99,pending:99};
    assert.equal(ctx.smartHistoryDisplayLogs([legacy]).length,1);
    const legacyRoot=new Element();legacyRoot.innerHTML=ctx.smartHistoryLogCardHtml(legacy,0);
    assert.equal(legacyRoot.querySelectorAll('.log-item').length,1);
    assert.equal(legacyRoot.querySelectorAll('.retrieval-slot').length,0);
    assert.equal(JSON.stringify(fixture.canvas),unchanged);
    const deleted={...log,deletedOutputTombstones:[{deleted_output_id:group.items.at(-1).output_id}]};
    const deletedRoot=new Element();deletedRoot.innerHTML=ctx.smartHistoryLogCardHtml(deleted,0);
    assert.equal(deletedRoot.querySelectorAll('.log-media-card').length,3);
    assert.ok(deletedRoot.querySelectorAll('[data-retrieval-item]').every(button=>button.dataset.retrievalItem!==group.items.at(-1).id));
    log.deletedOutputTombstones=deleted.deletedOutputTombstones;
    const postsBefore=calls.filter(call=>call.options.method==='POST').length;
    await api.retrieve(group.history_id,[group.items.at(-1).id],true);
    assert.equal(calls.filter(call=>call.options.method==='POST').length,postsBefore,'canonical deletion also vetoes stale project-panel actions');
    delete log.deletedOutputTombstones;
    if(fixture.saved===0){
        fixture.listing.groups=[{...group,items:Array.from({length:200},(_,index)=>({...group.items[0],id:`item-${index}`,output_id:`output-${index}`,index}))}];
        await api.refresh();ctx.renderSmartCanvasHistory();
        const mounted = rail.querySelectorAll('.log-item');
        assert.ok(mounted.length >= 6 && mounted.length <= 32, 'occurrences, not generation groups, consume the viewport budget');
        assert.equal(new Set(mounted.map(cell => cell.dataset.historyCell)).size, mounted.length);
    }
});
