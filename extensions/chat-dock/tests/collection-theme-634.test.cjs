const assert = require('node:assert/strict');
const {readFileSync} = require('node:fs');
const {join} = require('node:path');
const {test} = require('node:test');
const vm = require('node:vm');

const read = name => readFileSync(join(__dirname, '..', name), 'utf8');
const nonce = '96308e52-350a-476e-8a0b-2acb80e5c12e';
const shellOrigin = 'chrome-extension://ecbjgicacjhegoijmnkijlgeagafgogf';

function emitter() {
  const listeners = new Map();
  return {
    addEventListener(name, listener) {
      if (!listeners.has(name)) listeners.set(name, []);
      listeners.get(name).push(listener);
    },
    emit(name, event) {
      for (const fn of listeners.get(name) ?? []) fn(event);
    },
  };
}

function protocol(context) {
  vm.runInContext(read('protocol.js'), context);
  return context.FireflyChatProtocol;
}

test('#634 theme is one of two exact values on the current canvas metadata channel', () => {
  const P = protocol(vm.createContext());
  const message = theme => ({action: P.DOCK_THEME, nonce, theme});
  assert.equal(P.validDockTheme(message('dark')), true);
  assert.equal(P.validDockTheme(message('light')), true);
  for (const data of [message('system'), message('Dark'), message({dark: true}),
    {...message('dark'), nonce: 'old'}, {...message('dark'), extra: true}]) {
    assert.equal(P.validDockTheme(data), false);
  }
});

test('#634 the real relay publishes the applied canvas class, not the OS preference', () => {
  let dark = true;
  const messages = [];
  const observers = new Map();
  const root = {classList: {contains: name => name === 'studio-theme-dark' && dark}};
  const parent = {postMessage: (message, target) => messages.push({...message, target})};
  const window = {...emitter(), parent, top: parent};
  const context = vm.createContext({window, document: {documentElement: root, head: {}, title: 'Project'},
    location: {pathname: '/static/smart-canvas.html', ancestorOrigins: [shellOrigin]},
    chrome: {runtime: {id: shellOrigin.split('//')[1], onMessage: {addListener() {}}}},
    FireflyChatDockDirect: {listenInCanvas() {}}, FireflyChatDockSettingsHello: {listenForPage() {}},
    matchMedia: () => ({matches: !dark}),
    MutationObserver: class {constructor(fn) { this.fn = fn; } observe(target) { observers.set(target, this.fn); } },
  });
  const P = protocol(context);
  vm.runInContext(read('canvas-relay.js'), context);
  const request = {source: parent, origin: shellOrigin, isTrusted: true, data: {action: P.DOCK_TITLE_REQUEST, nonce}};
  window.emit('message', {...request, source: {}});
  window.emit('message', {...request, origin: 'http://127.0.0.1:3271'});
  window.emit('message', {...request, isTrusted: false});
  assert.equal(messages.length, 1);
  window.emit('message', request);
  assert.deepEqual(messages.filter(data => data.theme), [{action: P.DOCK_THEME, nonce, theme: 'dark', target: shellOrigin}]);
  dark = false;
  observers.get(root)();
  observers.get(root)();
  assert.deepEqual(messages.filter(data => data.theme).map(data => data.theme), ['dark', 'light']);
  assert.equal(messages.filter(data => data.title).length, 1);
});

async function collection() {
  const elements = new Map();
  const rules = [];
  const make = () => ({...emitter(), style: {}, hidden: false, isContentEditable: false,
    set id(value) { elements.set(value, this); },
    setAttribute(name) { if (name === 'hidden') this.hidden = true; },
    set textContent(value) { this.label = value; },
    getRootNode: () => ({}), closest: () => null,
    attachShadow() { this.shadowRoot = make(); return this.shadowRoot; },
    offsetWidth: 84, offsetHeight: 28, append() {},
  });
  class Image {
    constructor(left, top, right, bottom) {
      this.rect = {left, top, right, bottom, width: right - left, height: bottom - top};
      this.isConnected = this.complete = true;
      this.naturalWidth = 50;
      this.currentSrc = 'data:image/gif;base64,AAAA';
    }
    closest() { return null; }
    getRootNode() { return {}; }
    getBoundingClientRect() { return this.rect; }
  }
  const window = emitter();
  window.top = window;
  const css = read('studio-foundation.css');
  const context = vm.createContext({window, location: {href: 'https://chatgpt.com/fixture'}, innerWidth: 500, innerHeight: 400, URL,
    document: {documentElement: make(), createElement: make, designMode: 'off'}, cancelAnimationFrame() {},
    CSSStyleSheet: class {
      replaceSync(text) {
        rules.push(text);
        this.cssRules = text === css ? [
          {selectorText: ':root', style: {cssText: '--panel: #FFFFFF; --font-control: 12px;'}},
          {selectorText: 'html.studio-theme-dark', style: {cssText: '--panel: #1B1B1B;'}},
          {selectorText: '[hidden]', style: {cssText: 'display:none !important;'}},
        ] : [];
      }
    },
    HTMLImageElement: Image, Element: Image,
    chrome: {runtime: {sendMessage: async () => css}},
  });
  protocol(context);
  await vm.runInContext(read('chat-content.js'), context);
  const pointer = (name, x, y, image) => window.emit(name, {isTrusted: true, pointerType: 'mouse',
    clientX: x, clientY: y, composedPath: () => image ? [image] : []});
  return {pointer, Image, rules, controls: elements.get('controls')};
}

test('#634 image capture fits the lower-left half, not the site upper actions', async () => {
  const {pointer, Image, controls} = await collection();
  pointer('pointerover', 120, 130, new Image(100, 100, 300, 240));
  assert.equal(controls.hidden, false);
  assert.equal(controls.style.left, '104px');
  assert.equal(controls.style.top, '208px');
});

test('#634 the below-image chip survives moving to it through the gap', async () => {
  const {pointer, Image, controls} = await collection();
  pointer('pointerover', 120, 111, new Image(100, 100, 150, 130));
  assert.equal(controls.style.top, '134px');
  pointer('pointerover', 123, 132);
  assert.equal(controls.hidden, false);
  pointer('pointermove', 240, 145);
  assert.equal(controls.hidden, true);
});

test('#634 collection controls consume the packaged foundation only inside their shadow', async () => {
  const {rules} = await collection();
  assert(rules.some(css => /var\(--font-control\)/.test(css) && /var\(--panel\)/.test(css)));
  const scoped = rules.find(css => css.includes('@media (prefers-color-scheme: dark)'));
  assert.match(scoped, /--panel: #FFFFFF/);
  assert.match(scoped, /--panel: #1B1B1B/);
  assert.doesNotMatch(scoped, /display:none/);
});
