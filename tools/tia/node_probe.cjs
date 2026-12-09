'use strict';
// #694 Node 依赖记录探针：记下本进程加载过的模块（m）、读过的文件（r）、
// 枚举过的目录（d）、stat/exists 过的路径（s）。
// 由 tools/tia/instrument.py 拷进 quality_gate 的 guard 目录（tia-node-probe.cjs），
// 挂在 node-guard.cjs 末尾；门给受信 node 子进程强制注入的 --require 会把它带上。
// 画布单测的 harness.mjs 用 readFileSync + vm 载入 static/js，不走模块加载，
// 所以 fs 记录和模块钩子缺一不可。
const fs = require('node:fs');
const path = require('node:path');
const {fileURLToPath} = require('node:url');
const Module = require('node:module');

const windows = process.platform === 'win32';
const tree = process.env.FIREFLY_QUALITY_GATE_FULLPYTEST_TREE || process.cwd();
const rootPrefix = (() => {
  const resolved = path.resolve(tree);
  const withSep = resolved.endsWith(path.sep) ? resolved : resolved + path.sep;
  return windows ? withSep.toLowerCase() : withSep;
})();
const outDir = path.join(path.dirname(__dirname), 'tia');
const started = Date.now() / 1000;
// Windows 会很快复用 pid；文件名带启动时刻，同 pid 的两个进程不会写进同一个文件。
const outFile = path.join(outDir, `node-${process.pid}-${Date.now()}-${Math.floor(Math.random() * 1e6)}.jsonl`);
const appendFileSync = fs.appendFileSync;
const mkdirSync = fs.mkdirSync;
const seen = {m: new Set(), r: new Set(), d: new Set(), s: new Set()};

function write(record) {
  try {
    appendFileSync(outFile, JSON.stringify(record) + '\n', {encoding: 'utf8', mode: 0o600});
  } catch (_) {}
}

function relative(value) {
  let text;
  try {
    if (typeof value === 'string') text = value;
    else if (value instanceof URL) text = fileURLToPath(value);
    else if (Buffer.isBuffer(value)) text = value.toString('utf8');
    else return null;
    if (text.startsWith('file:')) text = fileURLToPath(text);
  } catch (_) {
    return null;
  }
  const absolute = path.resolve(text);
  const compare = windows ? absolute.toLowerCase() : absolute;
  if (!compare.startsWith(rootPrefix)) return null;
  const rel = absolute.slice(rootPrefix.length).split(path.sep).join('/');
  if (rel.startsWith('.git/') || rel.includes('node_modules/')) return null;
  return rel;
}

function add(kind, value) {
  const rel = relative(value);
  if (rel === null || seen[kind].has(rel)) return;
  seen[kind].add(rel);
  write({t: 'dep', k: kind, v: rel});
}

try { mkdirSync(outDir, {recursive: true}); } catch (_) {}
write({
  t: 'proc',
  pid: process.pid,
  ppid: process.ppid,
  time: started,
  argv: process.argv.slice(1, 3).map((value) => relative(value) ?? String(value).slice(0, 200)),
  pytest_current_test: process.env.PYTEST_CURRENT_TEST ?? null,
});

function wrap(target, name, kind) {
  const original = target[name];
  if (typeof original !== 'function') return;
  const wrapped = function (first, ...rest) {
    if (typeof first !== 'number' && !(first && typeof first === 'object' && 'fd' in first)) add(kind, first);
    return original.call(this, first, ...rest);
  };
  Object.defineProperty(wrapped, 'name', {value: original.name});
  // fs.exists 等函数挂着 util.promisify.custom；不拷过去 promisify 行为会变。
  for (const symbol of Object.getOwnPropertySymbols(original)) wrapped[symbol] = original[symbol];
  target[name] = wrapped;
}

const reads = ['readFileSync', 'readFile', 'openSync', 'open', 'createReadStream'];
const dirs = ['readdirSync', 'readdir', 'opendirSync', 'opendir'];
const stats = ['existsSync', 'exists', 'statSync', 'lstatSync', 'stat', 'lstat', 'accessSync', 'access'];
for (const name of reads) wrap(fs, name, 'r');
for (const name of dirs) wrap(fs, name, 'd');
for (const name of stats) wrap(fs, name, 's');
for (const name of ['readFile', 'open']) wrap(fs.promises, name, 'r');
for (const name of ['readdir', 'opendir']) wrap(fs.promises, name, 'd');
for (const name of ['stat', 'lstat', 'access']) wrap(fs.promises, name, 's');
// ESM 里 `import {readFileSync} from 'node:fs'` 拿的是导出快照，要显式同步一次。
Module.syncBuiltinESMExports();

if (typeof Module.registerHooks === 'function') {
  Module.registerHooks({
    load(url, context, nextLoad) {
      if (url.startsWith('file:')) add('m', url);
      return nextLoad(url, context);
    },
  });
}
