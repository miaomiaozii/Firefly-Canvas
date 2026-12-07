import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import path from 'node:path';
import test from 'node:test';
import {createCanvasContext, loadModules, ROOT} from './harness.mjs';

const module = 'canvas-toolbar-tooltips.js';
const html = readFileSync(path.join(ROOT, 'static/smart-canvas.html'), 'utf8');

function tooltipFixture621(){
    const {ctx, harness} = createCanvasContext();
    const toolbar = harness.makeElement('nav');
    harness.querySelectorAll('.smart-top-left.smart-toolbar', [toolbar]);
    const observers = [];
    ctx.Element = { [Symbol.hasInstance]: element => Boolean(element?.tagName) };
    ctx.HTMLButtonElement = { [Symbol.hasInstance]: element => element?.tagName === 'BUTTON' };
    ctx.MutationObserver = class {
        constructor(callback){ this.callback = callback; }
        observe(target, options){ observers.push({target, options, callback:this.callback}); }
    };
    ctx.innerWidth = 240;
    ctx.innerHeight = 150;
    ctx.document.getElementById = id => ctx.document.body.children.find(el => el.id === id) || null;
    const create = ctx.document.createElement;
    ctx.document.createElement = tag => Object.assign(create(tag), {
        getBoundingClientRect: () => ({width:100,height:26}),
    });
    const button = attrs => {
        const b = harness.makeElement('button');
        for(const [k,v] of Object.entries(attrs)) b.setAttribute(k,v);
        b.closest = selector => selector === 'button' || (selector === '[hidden]' && b.hidden) ? b : null;
        b.matches = s => s === ':focus-visible';
        b.getBoundingClientRect = () => ({left:213,right:239,top:10,bottom:42,width:26,height:32});
        toolbar.appendChild(b);
        return b;
    };
    const first = button({'aria-label':'Save',title:'Native','aria-describedby':'prior'});
    const install = () => { if(html.includes(`/static/js/${module}?`)) loadModules(ctx,[module]); };
    const getTip = () => ctx.document.getElementById('smartToolbarTooltip');
    const dispatch = (type, target, extra = {}) => toolbar.dispatchEvent({type,target,...extra});
    const changed = (target, attributeName) => observers.forEach(o => o.callback([{target, attributeName}]));
    const documentEvent = (type, event) => (harness.documentListeners.get(type) || []).forEach(fn => fn(event));
    const escape = () => documentEvent('keydown', {key:'Escape'});
    install();
    return {first, button, install, getTip, dispatch, changed, escape, documentEvent, harness, observers};
}

test('#621 displays current aria name only after the 400 ms hover and preserves descriptions', () => {
    const f = tooltipFixture621();
    assert.equal(f.getTip()?.hidden, true);
    f.dispatch('pointerover', f.first);
    assert.equal(f.harness.timers[0].ms, 400);
    f.first.setAttribute('aria-label','Save project');
    f.harness.advanceTimers();
    assert.equal(f.getTip().textContent, 'Save project');
    assert.equal(f.getTip().getAttribute('role'),'tooltip');
    assert.equal(f.getTip().style.left, '132px');
    assert.equal(f.getTip().style.top, '48px');
    assert.equal(f.first.hasAttribute('title'),false);
    assert.equal(f.first.getAttribute('aria-describedby'),'prior smartToolbarTooltip');
    f.escape();
    assert.equal(f.getTip().hidden,true);
    assert.equal(f.first.getAttribute('title'),'Native');
    assert.equal(f.first.getAttribute('aria-describedby'),'prior');
});

test('#621 writes no stale title when a button updates during or just before dismissal', () => {
    const f = tooltipFixture621();
    const undo = f.button({title:'Undo (Ctrl+Z)','aria-label':'Undo','data-toolbar-title-label':''});
    f.dispatch('focusin',undo);
    assert.equal(f.getTip()?.textContent,'Undo (Ctrl+Z)');
    undo.setAttribute('title','Undo: move');
    f.changed(undo,'title');
    assert.equal(f.getTip().textContent,'Undo: move');
    assert.equal(undo.hasAttribute('title'),false);
    undo.setAttribute('title','Undo: add card');
    f.documentEvent('click',{target:undo});
    assert.equal(f.getTip().hidden,true);
    assert.equal(undo.getAttribute('title'),'Undo: add card');
    f.dispatch('focusin',undo);
    assert.equal(f.getTip().textContent,'Undo: add card');
    f.dispatch('focusout',undo);
    assert.equal(f.getTip().hidden,true);
});

for (const [id, shortcut] of [['smartShortcutToggle', '?'], ['smartSearchToggle', 'Alt+K'], ['smartAgentPanelOpen', 'Alt+J']]) {
    test(`#621 ${id}: hover and keyboard show the complete shortcut without renaming the button`, () => {
        const tags = [...html.matchAll(new RegExp(`<button\\b[^>]*\\bid="${id}"[^>]*>`, 'g'))];
        assert.equal(tags.length, 1);
        const attrs = Object.fromEntries([...tags[0][0].matchAll(/\s([\w-]+)(?:="([^"]*)")?/g)].map(m => [m[1], m[2] ?? '']));
        assert.equal(attrs['aria-keyshortcuts'], shortcut);
        assert.ok(attrs['aria-labelledby']);
        assert.equal(attrs['aria-label'], undefined);
        assert.ok(attrs.title.includes(shortcut));
        const f = tooltipFixture621();
        const control = f.button(attrs);
        for (const event of ['pointerover', 'focusin']) {
            f.dispatch(event, control);
            if (event === 'pointerover') f.harness.advanceTimers();
            assert.equal(f.getTip()?.hidden, false);
            assert.equal(f.getTip().textContent, attrs.title);
            assert.equal(control.getAttribute('aria-labelledby'), attrs['aria-labelledby']);
            assert.equal(control.hasAttribute('aria-label'), false);
            assert.equal(control.hasAttribute('title'), false);
            assert.equal(control.getAttribute('aria-describedby'), 'smartToolbarTooltip');
            f.escape();
            assert.equal(f.getTip().hidden, true);
            assert.equal(control.getAttribute('title'), attrs.title);
            assert.equal(control.hasAttribute('aria-describedby'), false);
        }
    });
}

test('#621 dismisses a keyboard tooltip on a canvas click even without a focusout', () => {
    const f = tooltipFixture621();
    f.dispatch('focusin', f.first);
    assert.equal(f.getTip().hidden, false);
    f.documentEvent('click', {target:f.harness.makeElement('div')});
    assert.equal(f.getTip().hidden, true);
    assert.equal(f.first.getAttribute('title'), 'Native');
});

test('#621 delegates a later title-only button, cancels a departed hover, and cannot remount', () => {
    const f = tooltipFixture621();
    const button = f.button({title:'New entry'});
    f.install();
    assert.equal(f.observers.length,1);
    f.dispatch('pointerover',button);
    f.dispatch('pointerout',button);
    f.harness.advanceTimers();
    assert.equal(f.getTip().hidden,true);
    button.setAttribute('title','Renamed entry');
    f.dispatch('focusin',button);
    assert.equal(f.getTip().textContent,'Renamed entry');
    assert.equal(f.getTip().hidden,false);
    f.dispatch('pointerout',button);
    assert.equal(f.getTip().hidden,true);
    assert.equal(button.getAttribute('title'),'Renamed entry');
});
