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
const appInfo = '/api/app-info';
const preflight = '/api/service/restart/preflight';
const restartService = '/api/service/restart';
const idleCounts = {generation:0,retrieval:0,agent:0,upload:0};
const busyCounts = {generation:2,retrieval:3,agent:4,upload:5};
const supported = counts => ({supported:true,counts});
const running = instance => ({backend:{...stale.backend,instance:instance.repeat(32)}});
function setup(stored = [], denyStorage = false, realDialog = false) {
    const {ctx,harness} = createCanvasContext();
    for (const [key,value] of stored) harness.store.set(key,value);
    if (denyStorage) {
        for (const method of ['getItem','setItem','removeItem']) ctx.localStorage[method] = () => { throw new Error('denied'); };
    }
    ctx.AbortController = AbortController;
    let now = 0;
    let reloads = 0;
    let navigations = 0;
    ctx.performance = {now: () => now};
    ctx.window.location.reload = () => {
        reloads++;
        const event = {defaultPrevented:false, preventDefault() { this.defaultPrevented = true; }};
        for (const listener of harness.windowListeners.get('beforeunload') || []) listener(event);
        if (!event.defaultPrevented) navigations++;
    };
    const create = ctx.document.createElement;
    ctx.document.createElement = tag => {
        const el = create(tag);
        el.replaceChildren = (...children) => {
            el.children = [];
            children.forEach(child => el.appendChild(child));
        };
        el.focus = () => { ctx.document.activeElement = el; };
        el.remove = () => el.parentNode?.removeChild(el);
        return el;
    };
    ctx.document.removeEventListener = (type, fn) => {
        harness.documentListeners.set(type,(harness.documentListeners.get(type) || []).filter(listener => listener !== fn));
    };
    const calls = [];
    const dialogs = [];
    if (!realDialog) ctx.window.ffDialog = {ask: options => new Promise(resolve => dialogs.push({options,resolve}))};
    ctx.fetch = (url,options) => new Promise((resolve,reject) => calls.push({url,options,resolve,reject}));
    const files = ['i18n-core.js','i18n/common.js','service-version.js'];
    if (realDialog) files.unshift('ui-dialog.js');
    for (const file of files) {
        vm.runInContext(readFileSync(path.join(JS_DIR,file),'utf8'),ctx,{filename:file});
    }
    const notice = () => ctx.document.body.children.find(el => el.id === 'serviceVersionNotice');
    const elements = () => notice()?.children.flatMap(el => [el,...el.children]) || [];
    const text = () => elements().map(el => el.textContent).join('\n');
    const request = url => calls.find(call => call.url === url && !call.settled);
    const reply = async (data,status=200,url=appInfo) => {
        const call = request(url);
        assert.ok(call, `expected request for ${url}`);
        call.settled = true;
        call.resolve({ok:status >= 200 && status < 300,status,json:async()=>data}); await flush();
    };
    const focus = () => harness.windowListeners.get('focus').forEach(listener=>listener(new ctx.Event('focus')));
    const fail = async (url=appInfo,error=new Error('offline')) => {
        const call = request(url);
        assert.ok(call, `expected request for ${url}`);
        call.settled = true;
        call.reject(error);
        await flush();
    };
    const advance = (time, ms) => {
        now = time;
        const timer = harness.timers.find(item => !item.fired && !item.cancelled && item.ms === ms);
        assert.ok(timer, `expected a ${ms} ms timer`);
        timer.fired = true;
        timer.fn(...timer.args);
    };
    const buttons = () => elements().filter(el => el.tagName === 'BUTTON');
    const button = () => buttons().find(el => el.textContent === '刷新页面');
    const restartButton = () => buttons().find(el => el.textContent === '重启服务');
    return {ctx,harness,calls,dialogs,notice,text,request,reply,focus,fail,advance,buttons,button,restartButton,
        reloads:()=>reloads,navigations:()=>navigations};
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
        if (h.request(preflight)) await h.reply(null,404,preflight);
        assert.equal(h.notice().hidden,false);
        assert.match(h.text(),/服务需要重启/);
        assert.match(h.text(),/重启服务/); assert.match(h.text(),/run.bat/);
        assert.doesNotMatch(h.text(),/Not Found|sha256:/);
        assert.equal(h.notice().getAttribute('role'),'alert');
        assert.equal(h.harness.timers.filter(timer=>!timer.cancelled).length,0,'no auto-dismiss timer');
        const reload=setup(h.harness.store);
        assert.match(reload.text(),/服务需要重启/);
        await reload.fail();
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
            if(outcome==='network') await h.fail(appInfo,new Error('<img src=x onerror=alert(1)>'));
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

async function allowRestart(h, info=running('a')) {
    await h.reply(info);
    await h.reply(supported(idleCounts),200,preflight);
    assert.deepEqual(h.buttons().map(el => el.textContent),['重启服务','刷新页面']);
    assert.doesNotMatch(h.text(),/run\.bat/,'manual fallback is reserved for unavailable in-page restart');
}

function assertPost(h, confirmed, discardToken) {
    const post = h.request(restartService);
    assert.ok(post, 'expected restart POST');
    assert.equal(post.options.method,'POST');
    assert.equal(post.options.headers['Content-Type'],'application/json');
    assert.equal(post.options.headers.Origin,undefined,'the browser supplies the same-origin POST Origin');
    assert.deepEqual(JSON.parse(post.options.body),discardToken === undefined ? {confirmed} : {confirmed,discard_token:discardToken});
}

test('#642 an idle service restarts once, and only the initiating tab reloads',async()=>{
    const h=setup(), other=setup();
    await allowRestart(h); await allowRestart(other);
    const click = h.restartButton();
    click.click(); click.click();
    const probe = h.request(preflight);
    assert.ok(probe, 'always recheck counts on click');
    assert.ok(!probe.options.method || probe.options.method === 'GET');
    assert.equal(probe.options.cache,'no-store');
    assert.equal(probe.options.headers?.Origin,undefined);
    assert.equal(h.calls.filter(call => call.url === preflight).length,2);
    assert.equal(h.button().disabled,true);
    await h.reply(supported(idleCounts),200,preflight);
    assert.equal(h.dialogs.length,0);
    assertPost(h,false);
    await h.reply({accepted:true},202,restartService);
    assert.match(h.text(),/正在重启服务…/);
    assert.ok(h.buttons().every(button => button.disabled));
    click.click(); h.button().click();
    assert.equal(h.reloads(),0);
    assert.equal(h.calls.filter(call => call.url === restartService).length,1);
    assert.deepEqual([...h.harness.store],[['firefly.backendRestartNotice.v1','stale']]);
    await h.reply(running('a'));
    assert.equal(h.reloads(),0,'same process is not recovery');
    h.advance(1000,1000); await h.fail();
    assert.match(h.text(),/正在重启服务…/);
    const fresh={backend:{...matching.backend,instance:'b'.repeat(32)}};
    let unsaved = true;
    h.ctx.window.addEventListener('beforeunload', event => { if (unsaved) event.preventDefault(); });
    h.advance(2000,1000); await h.reply(fresh);
    assert.equal(h.reloads(),1,'use ordinary location.reload, including the native unload guard');
    assert.equal(h.navigations(),0,'the native guard can block the automatic reload');
    assert.match(h.text(),/服务已更新/,'manual refresh is still available if unload is canceled');
    h.focus(); await h.reply(fresh);
    assert.equal(h.reloads(),1,'do not retry the protected reload');
    unsaved = false;
    h.button().click();
    assert.equal(h.navigations(),1,'the user can save and refresh manually');
    other.focus(); await other.reply(fresh);
    assert.equal(other.reloads(),0);
    assert.equal(other.restartButton(),undefined);
    assert.equal(other.button().textContent,'刷新页面');
});

test('#642 preflight confirmation reports each work category, and cancel makes no POST',async()=>{
    const h=setup(); await allowRestart(h);
    h.restartButton().click();
    await h.reply(supported(busyCounts),200,preflight);
    assert.equal(h.dialogs.length,1);
    const {message,confirmText} = h.dialogs[0].options;
    assert.equal(confirmText,'重启服务');
    for (const [label,count] of [['生成',2],['取回',3],['Agent',4],['上传',5]]) {
        assert.match(message,new RegExp(`${label}[^\\n]*${count}`));
    }
    assert.match(message,/任务号.*付费任务/);
    assert.match(message,/不会重复提交/);
    h.dialogs[0].resolve(false); await flush();
    assert.equal(h.calls.some(call => call.url === restartService),false);
    assert.equal(h.restartButton().disabled,false);
    h.restartButton().click();
    await h.reply(supported(busyCounts),200,preflight);
    h.dialogs[1].resolve(true); await flush();
    assertPost(h,true);
});

test('#642 the bundled ffDialog opens a named modal and gates accidental confirmation',async()=>{
    const h=setup([],false,true); await allowRestart(h);
    h.restartButton().click();
    await h.reply(supported(busyCounts),200,preflight);
    const backdrop = h.ctx.document.body.children.find(el => el.className === 'ff-dialog-backdrop');
    const [card] = backdrop.children;
    const [title, message, actions] = card.children;
    const [cancel, approve] = actions.children;
    assert.equal(card.getAttribute('role'),'alertdialog');
    assert.equal(card.getAttribute('aria-modal'),'true');
    assert.equal(title.textContent,'重启服务？');
    assert.match(message.textContent,/Agent 运行：4 项/);
    assert.equal(h.ctx.document.activeElement,cancel);
    approve.click(); await flush();
    assert.equal(h.request(restartService),undefined);
    h.advance(400,400);
    approve.click(); await flush();
    assertPost(h,true);
    assert.ok(!h.ctx.document.body.children.includes(backdrop));
});

test('#642 work arriving after preflight requires fresh confirmation of the server counts',async()=>{
    const h=setup(); await allowRestart(h);
    h.restartButton().click();
    await h.reply(supported(idleCounts),200,preflight);
    assertPost(h,false);
    await h.reply({detail:{code:'RESTART_CONFIRMATION_REQUIRED',counts:busyCounts}},409,restartService);
    assert.equal(h.dialogs.length,1);
    assert.match(h.dialogs[0].options.message,/上传[^\n]*5/);
    assert.equal(h.calls.filter(call => call.url === restartService).length,1);
    h.dialogs[0].resolve(true); await flush();
    assertPost(h,true);
    await h.reply({accepted:true},202,restartService);
    await h.reply({backend:{...matching.backend,loaded:id('b'),source:id('b')}});
    assert.equal(h.reloads(),1,'changed loaded digest also proves restart');
});

test('#642 unsupported, forbidden and legacy missing endpoints leave manual instructions',async()=>{
    for (const [info,infoStatus,data,status] of [[running('a'),200,{supported:false,counts:idleCounts},200],
            [running('a'),200,{},403],[{},404,{},404]]) {
        const h=setup();
        await h.reply(info,infoStatus);
        await h.reply(data,status,preflight);
        assert.equal(h.restartButton(),undefined);
        assert.equal(h.button().textContent,'刷新页面');
        assert.match(h.text(),/托盘菜单.*Ctrl\+C.*run\.bat/);
        assert.equal(h.calls.some(call => call.url === restartService),false);
    }
    const h=setup(); await allowRestart(h);
    h.restartButton().click(); await h.reply(supported(idleCounts),200,preflight);
    await h.reply({detail:{code:'RESTART_UNSUPPORTED'}},409,restartService);
    assert.equal(h.restartButton(),undefined);
    assert.match(h.text(),/托盘菜单.*run\.bat/);
});

test('#642 a competing restart is not an acknowledgment and cannot auto-reload this page',async()=>{
    const h=setup(); await allowRestart(h);
    h.restartButton().click(); await h.reply(supported(idleCounts),200,preflight);
    await h.reply({detail:{code:'RESTART_IN_PROGRESS'}},409,restartService);
    assert.match(h.text(),/另一请求已启动重启/);
    assert.ok(h.buttons().every(button => button.disabled));
    await h.reply({backend:{...matching.backend,instance:'b'.repeat(32)}});
    assert.equal(h.reloads(),0);
    assert.match(h.text(),/服务已更新/);
    assert.equal(h.button().disabled,false);
    assert.equal(h.calls.filter(call => call.url === restartService).length,1);
});

test('#642 an unacknowledged restart fails safely with manual instructions',async()=>{
    const h=setup(); await allowRestart(h);
    h.restartButton().click(); await h.reply(supported(idleCounts),200,preflight);
    await h.fail(restartService);
    assert.match(h.text(),/未能确认重启/);
    assert.match(h.text(),/托盘菜单.*run\.bat/);
    assert.equal(h.restartButton(),undefined);
    h.focus(); await h.reply({backend:{...matching.backend,instance:'b'.repeat(32)}});
    assert.equal(h.reloads(),0,'a missing acknowledgment never grants automatic reload');
    assert.match(h.text(),/服务已更新/);
});

test('#642 an app-info probe started before acknowledgment does not authorize reloading',async()=>{
    const h=setup(); await allowRestart(h);
    h.restartButton().click(); await h.reply(supported(idleCounts),200,preflight);
    h.focus();
    const fresh={backend:{...matching.backend,instance:'b'.repeat(32)}};
    await h.reply({accepted:true},202,restartService);
    await h.reply(fresh);
    assert.equal(h.reloads(),0);
    h.advance(0,0);
    await h.reply(fresh);
    assert.equal(h.reloads(),1);
});

test('#642 restart times out after 60 seconds even if a probe is outstanding; late recovery is manual',async()=>{
    const h=setup(); await allowRestart(h);
    h.restartButton().click(); await h.reply(supported(idleCounts),200,preflight);
    await h.reply({accepted:true},202,restartService);
    assert.ok(h.request(appInfo));
    h.advance(60000,60000);
    assert.match(h.text(),/60 秒/);
    assert.match(h.text(),/托盘菜单.*Ctrl\+C.*run\.bat/);
    assert.doesNotMatch(h.text(),/正在重启服务/);
    assert.equal(h.restartButton(),undefined);
    await h.reply({backend:{...matching.backend,instance:'b'.repeat(32)}});
    assert.equal(h.reloads(),0);
    assert.match(h.text(),/服务已更新/);
    assert.equal(h.button().disabled,false);
});

test('#642 matching and unknown states do not preflight or show a restart action',async()=>{
    const h=setup(); await h.reply(matching);
    h.focus(); await h.fail();
    h.advance(12000,3000); await h.fail();
    assert.match(h.text(),/服务版本未确认/);
    assert.equal(h.restartButton(),undefined);
    assert.ok(h.calls.every(call => call.url === appInfo));
});

const unsaved = (count,discard_token) => ({detail:{code:'UNSAVED_PROJECTS',count,discard_token}});
const postCount = h => h.calls.filter(({url}) => url === restartService).length;

async function clickRestart(h, counts=idleCounts) {
    h.restartButton().click();
    await h.reply(supported(counts),200,preflight);
}

function discardDialog(h) {
    const backdrop = h.ctx.document.body.children.find(el => el.className === 'ff-dialog-backdrop');
    assert.ok(backdrop, 'the server challenge opens a standard dialog');
    const [card] = backdrop.children;
    const [,message,actions] = card.children;
    const [cancel,approve] = actions.children;
    assert.equal(card.getAttribute('role'),'alertdialog');
    assert.equal(h.ctx.document.activeElement,cancel);
    assert.equal(cancel.textContent,'取消');
    assert.match(approve.className,/ff-dialog-btn-danger/);
    return {backdrop,message,cancel,approve};
}

test('#650 the count warning defaults to Cancel; Escape sends no discard POST',async()=>{
    const h=setup([],false,true); await allowRestart(h);
    await clickRestart(h);
    assertPost(h,false);
    await h.reply(unsaved(3,'opaque-first'),409,restartService);
    const {backdrop,message,approve} = discardDialog(h);
    assert.match(message.textContent,/3 个项目/);
    assert.equal(approve.textContent,'仍然重启');
    for (const listener of h.harness.documentListeners.get('keydown')) {
        listener({key:'Escape',preventDefault(){},stopPropagation(){}});
    }
    await flush();
    assert.ok(!h.ctx.document.body.children.includes(backdrop));
    assert.equal(postCount(h),1);
    assert.equal(h.reloads(),0);
    assert.equal(h.restartButton().disabled,false);
});

test('#650 the second decision opens a fresh Cancel-focused dialog and can be canceled',async()=>{
    const h=setup([],false,true); await allowRestart(h);
    await clickRestart(h);
    await h.reply(unsaved(2,'opaque-second'),409,restartService);
    const first = discardDialog(h);
    h.advance(400,400);
    first.approve.click();
    await flush();
    const second = discardDialog(h);
    assert.notEqual(first.backdrop,second.backdrop);
    assert.equal(second.message.textContent,'最近修改会丢失，将使用上次已保存版本');
    second.approve.click(); await flush();
    assert.equal(postCount(h),1,'the first approval cannot carry over');
    second.cancel.click(); await flush();
    assert.equal(postCount(h),1);
    assert.equal(h.reloads(),0);
    assert.equal(h.restartButton().disabled,false);
});

async function approveDiscard(h, firstIndex, count, postsBefore) {
    assert.equal(h.dialogs.length,firstIndex+1,'a fresh warning is required');
    const first = h.dialogs[firstIndex];
    assert.match(first.options.message,new RegExp(`${count} 个项目`));
    assert.equal(first.options.confirmText,'仍然重启');
    first.resolve(true); await flush();
    assert.equal(postCount(h),postsBefore);
    assert.equal(h.dialogs.length,firstIndex+2);
    const second = h.dialogs[firstIndex+1];
    assert.equal(second.options.message,'最近修改会丢失，将使用上次已保存版本');
    second.resolve(true); await flush();
    assert.equal(postCount(h),postsBefore+1);
}

test('#650 stale revisions require both fresh decisions and only the new token, separately from work consent',async()=>{
    const h=setup(); await allowRestart(h);
    await clickRestart(h,busyCounts);
    assert.match(h.dialogs[0].options.message,/生成：2 项/);
    h.dialogs[0].resolve(true); await flush();
    assertPost(h,true);
    await h.reply(unsaved(2,'opaque-old'),409,restartService);
    await approveDiscard(h,1,2,1);
    assertPost(h,true,'opaque-old');
    await h.reply(unsaved(4,'opaque-new'),409,restartService);
    await approveDiscard(h,3,4,2);
    assertPost(h,true,'opaque-new');
    assert.equal(h.reloads(),0);
    assert.doesNotMatch(h.text(),/正在重启服务/);
    await h.reply({accepted:true},202,restartService);
    assert.match(h.text(),/正在重启服务/);
    await h.reply({backend:{...matching.backend,instance:'b'.repeat(32)}});
    assert.equal(h.reloads(),1);
});

test('#650 work starting during discard approval still requires work consent and does not reuse the token',async()=>{
    const h=setup(); await allowRestart(h);
    await clickRestart(h);
    await h.reply(unsaved(1,'opaque-old'),409,restartService);
    await approveDiscard(h,0,1,1);
    assertPost(h,false,'opaque-old');
    await h.reply({detail:{code:'RESTART_CONFIRMATION_REQUIRED',counts:busyCounts}},409,restartService);
    assert.match(h.dialogs[2].options.message,/上传：5 项/);
    assert.equal(postCount(h),2);
    h.dialogs[2].resolve(true); await flush();
    assertPost(h,true);
});

test('#650 a change of service during either discard dialog prevents the retry',async()=>{
    for (const stage of [0,1]) {
        const h=setup(); await allowRestart(h);
        await clickRestart(h);
        await h.reply(unsaved(2,'opaque-old'),409,restartService);
        assert.equal(h.dialogs.length,1);
        if (stage === 1) {
            h.dialogs[0].resolve(true); await flush();
            assert.equal(h.dialogs.length,2);
        }
        h.focus(); await h.reply(running('b'));
        h.dialogs[stage].resolve(true); await flush();
        assert.equal(h.dialogs.length,stage+1);
        assert.equal(postCount(h),1);
        assert.equal(h.reloads(),0);
    }
});

test('#650 invalid challenge data never enables discard',async()=>{
    const cases = [null,{},unsaved(undefined,'opaque'),unsaved('2','opaque'),unsaved(0,'opaque'),
        unsaved(-1,'opaque'),unsaved(1.5,'opaque'),unsaved(Number.MAX_SAFE_INTEGER+1,'opaque'),
        unsaved(2,undefined),unsaved(2,''),unsaved(2,'  '),unsaved(2,{token:'opaque'})];
    for (const invalid of cases) {
        const h=setup(); await allowRestart(h);
        await clickRestart(h);
        assertPost(h,false);
        await h.reply(invalid,409,restartService);
        assert.equal(h.dialogs.length,0);
        assert.equal(postCount(h),1);
        assert.match(h.text(),/未能确认重启/);
    }
});

test('#650 a save check 503 or POST timeout is not accepted and never enables discard',async()=>{
    for (const outcome of ['503','timeout']) {
        const h=setup(); await allowRestart(h);
        await clickRestart(h);
        assertPost(h,false);
        if (outcome === '503') {
            await h.reply(unsaved(2,'opaque'),503,restartService);
        } else {
            const post = h.request(restartService);
            post.options.signal.addEventListener('abort',()=>post.reject(new Error('controlled abort')));
            h.advance(4000,4000); await flush();
            assert.equal(post.options.signal.aborted,true);
        }
        assert.equal(h.dialogs.length,0);
        assert.equal(postCount(h),1);
        assert.match(h.text(),/未能确认重启/);
        assert.doesNotMatch(h.text(),/正在重启服务|已保存/);
        assert.equal(h.reloads(),0);
    }
});
