import assert from 'node:assert/strict';
import test from 'node:test';
import {readFileSync} from 'node:fs';
import vm from 'node:vm';
import path from 'node:path';
import {createCanvasContext, JS_DIR} from './harness.mjs';

const flush = () => new Promise(resolve => setImmediate(resolve));
const id = value => 'sha256:' + value.repeat(64);
const matching = {backend:{schema:1,loaded:id('a'),source:id('a'),restart_required:false}};
const stale = {backend:{schema:1,loaded:id('a'),source:id('b'),restart_required:true}};
function setup(stored = [], denyStorage = false) {
    const {ctx,harness} = createCanvasContext();
    for (const [key,value] of stored) harness.store.set(key,value);
    if (denyStorage) {
        for (const method of ['getItem','setItem','removeItem']) ctx.localStorage[method] = () => { throw new Error('denied'); };
    }
    ctx.AbortController = AbortController;
    let now = 0;
    let reloads = 0;
    ctx.performance = {now: () => now};
    ctx.window.location.reload = () => { reloads++; };
    const create = ctx.document.createElement;
    ctx.document.createElement = tag => {
        const el = create(tag);
        el.replaceChildren = (...children) => {
            el.children = [];
            children.forEach(child => el.appendChild(child));
        };
        return el;
    };
    const calls = [];
    ctx.fetch = (url,options) => new Promise((resolve,reject) => calls.push({url,options,resolve,reject}));
    for (const file of ['i18n-core.js','i18n/common.js','service-version.js']) {
        vm.runInContext(readFileSync(path.join(JS_DIR,file),'utf8'),ctx,{filename:file});
    }
    const notice = () => ctx.document.body.children.find(el => el.id === 'serviceVersionNotice');
    const text = () => notice()?.children.map(el => el.textContent).join('\n') || '';
    const reply = async (data,status=200) => {
        calls.at(-1).resolve({ok:status === 200,status,json:async()=>data}); await flush();
    };
    const focus = () => harness.windowListeners.get('focus').forEach(listener=>listener(new ctx.Event('focus')));
    const fail = async () => {
        calls.at(-1).reject(new Error('offline'));
        await flush();
    };
    const advance = (time, ms) => {
        now = time;
        const timer = harness.timers.find(item => !item.fired && !item.cancelled && item.ms === ms);
        assert.ok(timer, `expected a ${ms} ms timer`);
        timer.fired = true;
        timer.fn(...timer.args);
    };
    const button = () => notice()?.children.find(el => el.tagName === 'BUTTON');
    return {ctx,harness,calls,notice,text,reply,focus,fail,advance,button,reloads:()=>reloads};
}

test('#593 a new process with the same source prompts for native reload', async()=>{
    const first = {backend:{...matching.backend, instance:'a'.repeat(32)}};
    const newer = {backend:{...matching.backend, instance:'b'.repeat(32)}};
    const h=setup(); await h.reply(first);
    h.focus(); await h.reply(newer);
    assert.match(h.text(),/服务已更新/);
    assert.equal(h.button().textContent,'刷新页面');
    h.focus(); await h.reply(newer);
    assert.match(h.text(),/服务已更新/,'successful checks do not advance the page baseline');
    h.button().click();
    assert.equal(h.reloads(),1);
    assert.equal(h.calls.length,3,'reload is not a manual version probe');
    const reloaded=setup(); await reloaded.reply(newer);
    assert.ok(!reloaded.notice() || reloaded.notice().hidden);
});

test('#593 a short loss stays silent, sustained failures hide reload, recovery rechecks automatically', async()=>{
    const h=setup(); await h.reply(matching);
    h.focus(); await h.fail();
    assert.ok(!h.notice() || h.notice().hidden);
    for(const now of [3000, 6000, 9000]) {
        h.advance(now,3000); await h.fail();
        assert.ok(!h.notice() || h.notice().hidden);
    }
    h.advance(12000,3000); await h.fail();
    assert.match(h.text(),/服务版本未确认/);
    assert.equal(h.button(),undefined);
    h.advance(15000,3000); await h.reply(stale);
    assert.match(h.text(),/服务需要重启/);
    assert.equal(h.button().textContent,'刷新页面');
});

test('#593 stale source wins over a changed process, then refresh stays actionable', async()=>{
    const h=setup(); await h.reply(matching);
    h.focus(); await h.reply({backend:{...stale.backend,restart_required:false}});
    assert.match(h.text(),/服务需要重启/,'source mismatch alone is enough');
    h.focus(); await h.reply({backend:{...matching.backend,loaded:id('b'),source:id('b'),restart_required:true}});
    assert.match(h.text(),/服务需要重启/,'explicit restart flag wins over a changed loaded digest');
    h.focus(); await h.reply({backend:{...matching.backend,loaded:id('b'),source:id('b')}});
    assert.match(h.text(),/服务已更新/);
    const button = h.button();
    h.focus(); await h.reply({backend:{...matching.backend,loaded:id('b'),source:id('b')}});
    assert.equal(h.button(),button,'normal checks preserve focus and the existing action');
    h.focus(); await h.fail();
    assert.equal(h.button(),undefined);
    button.click();
    assert.equal(h.reloads(),0,'an obsolete click cannot navigate during an outage');
});

test('#593 a readable API distinguishes unreadable source and preserves stale restart policy', async()=>{
    const h=setup(); await h.reply(stale);
    assert.match(h.text(),/仅刷新页面不会加载新的后端代码/);
    assert.equal(h.button().textContent,'刷新页面');
    const unreadable = {backend:{...stale.backend,source:null,restart_required:null,source_status:'unreadable'}};
    h.focus(); await h.reply(unreadable);
    assert.match(h.text(),/服务需要重启/,'a read error does not erase already proven stale state');
    assert.equal(h.button(),undefined,'no navigation until a good probe');
    for (const now of [3000, 6000, 9000, 12000]) {
        h.advance(now,3000); await h.reply(unreadable);
    }
    assert.match(h.text(),/服务可连接，但暂时无法读取后端源文件/);
    assert.equal(h.button(),undefined);
});

test('matching service has no notice and probes only its own origin',async()=>{
    const h=setup();
    assert.equal(h.calls[0].url,'/api/app-info');
    assert.equal(h.calls[0].options.cache,'no-store');
    await h.reply(matching);
    assert.ok(!h.notice() || h.notice().hidden);
});
for(const [name,payload,status] of [['stale',stale,200],['old endpoint',{},404],['old fields',{version:'old'},200]]){
    test(`${name}: restart notice persists, reload/offline retains it, matching clears it`,async()=>{
        const h=setup(); await h.reply(payload,status);
        assert.equal(h.notice().hidden,false);
        assert.match(h.text(),/服务需要重启/);
        assert.match(h.text(),/重启服务/); assert.match(h.text(),/run.bat/);
        assert.doesNotMatch(h.text(),/Not Found|sha256:/);
        assert.equal(h.notice().getAttribute('role'),'alert');
        assert.equal(h.harness.timers.filter(timer=>!timer.cancelled).length,0,'no auto-dismiss timer');
        const reload=setup(h.harness.store);
        assert.match(reload.text(),/服务需要重启/);
        reload.calls[0].reject(new Error('offline')); await flush();
        assert.match(reload.text(),/服务需要重启/);
        reload.focus(); await reload.reply(matching);
        assert.equal(reload.notice().hidden,true);
        assert.equal(reload.harness.store.has('firefly.backendRestartNotice.v1'),false);
    });
}
test('unrelated errors are unverified, not proof of an update, and retry automatically',async()=>{
    for(const outcome of ['network','503','malformed','partial']){
        const h=setup();
        const reject = async () => {
            if(outcome==='network'){ h.calls.at(-1).reject(new Error('<img src=x onerror=alert(1)>')); await flush(); }
            else await h.reply(outcome==='partial'?{backend:{schema:1}}:[],outcome==='503'?503:200);
        };
        await reject();
        assert.equal(h.text(),'');
        for (const now of [3000, 6000, 9000, 12000]) {
            h.advance(now,3000); await reject();
        }
        assert.match(h.text(),/服务版本未确认/);
        assert.doesNotMatch(h.text(),/后端已更新|服务需要重启|<img/);
        assert.equal(h.button(),undefined);
        h.advance(15000,3000);
        assert.equal(h.calls.length,6);
        await h.reply(matching); assert.equal(h.notice().hidden,true);
    }
});
test('storage denial keeps actionable notice in memory and never inserts server content',async()=>{
    const h=setup([],true);
    await h.reply({...stale,name:'<script>bad</script>'});
    assert.match(h.text(),/后端已更新，需要重启服务/);
    assert.doesNotMatch(h.text(),/<script>|bad/);
    assert.ok(h.notice().children.every(el=>!el.innerHTML));
});
test('a timed out probe stays unverified and periodic probes detect later source updates',async()=>{
    const h=setup();
    h.calls[0].options.signal.addEventListener('abort',()=>h.calls[0].reject(new Error('controlled abort')));
    h.advance(4000,4000); await flush();
    assert.equal(h.text(),'');
    h.harness.intervals[0].fn(); await h.reply(matching);
    assert.ok(!h.notice() || h.notice().hidden);
    assert.equal(h.harness.timers.filter(t => t.ms === 3000 && !t.cancelled && !t.fired).length,0);
    h.harness.intervals[0].fn(); await h.reply(stale);
    assert.match(h.text(),/后端已更新，需要重启服务/);
});
