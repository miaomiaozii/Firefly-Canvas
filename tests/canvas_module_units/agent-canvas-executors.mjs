import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { stripTypeScriptTypes } from 'node:module';
import vm from 'node:vm';

const sourceUrl = new URL('../../app/agent_extensions/canvas-tools.ts', import.meta.url);
const generatedUrl = new URL('../../app/agent_extensions/canvas-tools.generated.ts', import.meta.url);
// Only the external schema constructors and host APIs are stubbed; registration and execute run the real modules' logic.
const Type = new Proxy({
    Object: (properties, opts) => ({ type: 'object', properties, ...opts }),
    Array: (items, opts) => ({ type: 'array', items, ...opts }),
    Union: (anyOf, opts) => ({ anyOf, ...opts }),
    Literal: (value, opts) => ({ const: value, ...opts }),
    Optional: (schema) => schema,
    Unsafe: (schema) => schema,
}, { get: (methods, name) => methods[name] ?? ((opts) => ({ type: name.toLowerCase(), ...opts })) });
const generated = stripTypeScriptTypes(readFileSync(generatedUrl, 'utf8')
    .replace(/^import \{ Type \} from .*;\r?\n/m, '')
    .replace('export const CANVAS_TOOL_DEFS', 'const CANVAS_TOOL_DEFS'));
const defs = vm.runInNewContext(`${generated}\nCANVAS_TOOL_DEFS;`, { Type }, { filename: generatedUrl.pathname });
const source = stripTypeScriptTypes(readFileSync(sourceUrl, 'utf8')
    .replace(/^import \{ CANVAS_TOOL_DEFS \} from .*;\r?\n/m, '')
    .replace('export default function', 'function registerCanvasTools'));
const register = new vm.Script(`${source}\nregisterCanvasTools(pi);`, { filename: sourceUrl.pathname });

export function loadCanvasExecutors({ base, project, agent, ok = true, status = ok ? 200 : 400, payload = { success: true } }) {
    const tools = new Map();
    const calls = [];
    register.runInNewContext({
        process: { env: {
            FIREFLY_AGENT_API_BASE: base,
            FIREFLY_AGENT_PROJECT_ID: project,
            FIREFLY_AGENT_NODE_ID: agent,
        } },
        URLSearchParams,
        CANVAS_TOOL_DEFS: defs,
        pi: { registerTool(def) {
            assert.ok(!tools.has(def.name), `duplicate Pi tool: ${def.name}`);
            tools.set(def.name, def);
        } },
        fetch: async (url, options) => {
            calls.push({ url: new URL(url), options });
            return { ok, status, json: async () => payload };
        },
    });
    return {
        tools,
        calls,
        execute: (name, params) => tools.get(name).execute('test-tool-call', params),
    };
}
