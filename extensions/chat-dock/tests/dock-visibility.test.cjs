const assert = require('node:assert/strict');
const {readFileSync} = require('node:fs');
const {join} = require('node:path');
const {test} = require('node:test');
const vm = require('node:vm');

const source = readFileSync(join(__dirname, '../../../static/js/chat-dock-client.js'), 'utf8');
const extensionOrigin = 'chrome-extension://ecbjgicacjhegoijmnkijlgeagafgogf';

test('#632 only the current extension parent reflects dock visibility and restores toolbar focus', () => {
  const parent = {};
  const marks = [];
  const button = {setAttribute: (...args) => marks.push(args), focus: () => marks.push('focus')};
  let listener;
  const window = {parent, addEventListener: (_, callback) => { listener = callback; }};
  vm.runInNewContext(source, {window, document: {getElementById: id => id === 'smartChatDockOpen' ? button : null}});
  const initial = {isTrusted: true, source: parent, origin: extensionOrigin,
    data: {channel: 'firefly.chat-dock.visibility.v1', expanded: true, restoreFocus: false}};
  for (const event of [
    {...initial, isTrusted: false}, {...initial, source: {}}, {...initial, origin: 'https://example.test'},
    {...initial, data: {...initial.data, expanded: 'true'}}, {...initial, data: {...initial.data, restoreFocus: null}},
  ]) listener(event);
  assert.deepEqual(marks, []);
  listener(initial);
  listener({...initial, data: {...initial.data, expanded: false}});
  listener({...initial, data: {...initial.data, expanded: false, restoreFocus: true}});
  assert.deepEqual(marks, [['aria-expanded', 'true'], ['aria-expanded', 'false'], ['aria-expanded', 'false'], 'focus']);
});
