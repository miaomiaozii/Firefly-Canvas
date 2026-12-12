import type { ExtensionAPI } from "pi-stable";
import { CANVAS_TOOL_DEFS } from "./canvas-tools.generated.ts";

// Base URL for FastAPI backend (injected via environment or config)
// #279：兜底与服务默认监听端口 3000 一致（见 main.py）；实际由 agent_host 注入
// FIREFLY_AGENT_API_BASE 覆盖，不再出现 8000。
const API_BASE = process.env.FIREFLY_AGENT_API_BASE || "http://127.0.0.1:3000";
const PROJECT_ID = process.env.FIREFLY_AGENT_PROJECT_ID || "";
const NODE_ID = process.env.FIREFLY_AGENT_NODE_ID || "";

async function callApi(path: string, method: string, body?: any) {
    const url = `${API_BASE}${path}`;
    const options: RequestInit = {
        method,
        headers: {
            "Content-Type": "application/json",
            "X-Agent-Project": PROJECT_ID,
        },
    };
    if (body !== undefined) {
        options.body = JSON.stringify(body);
    }
    try {
        const response = await fetch(url, options);
        const data = await response.json();
        if (!response.ok) {
            // #391：detail 是统一形状 {code,message,hint,retryable,details}——拼成单行，
            // 不再让对象经模板字符串变成 [object Object]（旧 bug：Error(对象).message 被
            // 下一层 `${e.message}` 字符串化）。服务端未升级时 detail 仍可能是字符串，
            // 同样走此路径。
            const d = data && data.detail;
            const text = d && typeof d === "object"
                ? `[${d.code || "HTTP " + response.status}] ${d.message || ""}`
                    + (d.hint ? ` — 下一步：${d.hint}` : "")
                : (d || `HTTP ${response.status}`);
            const err = new Error(text);
            (err as any).__apiError = true;   // 标记：API 错误不再被下面包裹
            throw err;
        }
        return data;
    } catch (e: any) {
        if (e && e.__apiError) throw e;                     // API 错误原样上抛
        throw new Error(`API call failed: ${e.message}`);   // 网络/解析失败才包外层
    }
}

// ── #284 媒体 URL 归一化（纯函数；行为测试 tests/canvas_module_units/test-agent-canvas-tools.mjs）──
// 工具返回值带「可服务绝对 URL」：生成目录 OUTPUT_OUTPUT_DIR=ASSETS_DIR/output（main.py:1090），
// StaticFiles 实际挂载 /output 与 /assets（main.py:1180-1182）→ 可服务前缀 /assets/output/<file>。
// 历史的 /media/<f>、裸文件名会 404；这里统一改写成带 API_BASE 主机的绝对 URL，
// 模型可直接放进 MEDIA: 行。非媒体字符串原样返回（保守，不污染 task_id/status/base64/提示词）。
// 注意：下面两个纯函数故意不写 TS 类型标注（保持可被 Node 直接求值的行为测试所抽取），
// 仅依赖模块级 API_BASE。测试按 SENTINEL 注释切片后在 new Function 里求值（当前 realm，避免 vm 跨 realm 原型差异）。
const MEDIA_NAME_RE = /^(generated_image|generated_video|generated_audio|frame_|thumbnail_|online_|video_|audio_)/;

function normalizeMediaUrl(raw) {
    if (typeof raw !== "string") return raw;                                   // null/undefined/数字 原样
    const file = raw.trim();
    if (!file) return file;
    if (/^https?:\/\//i.test(file)) return file;                            // 已是绝对 URL，原样
    if (/^\/(api\/|assets\/|output\/)/i.test(file)) return API_BASE + file; // 已可服务的相对路径 → 补主机
    const toAbsolute = (name) => `${API_BASE}/assets/output/${name}`;
    if (/^\/media\//i.test(file)) return toAbsolute(file.replace(/^\/media\//i, ""));
    const served = /[\\/](?:assets[\\/])?output[\\/]([^\\/]+)$/.exec(file);
    if (served && (/^([A-Za-z]:[\\/]|\/|\.)/.test(file) || /assets[\\/]output/i.test(file))) {
        return toAbsolute(served[1]);                                       // 绝对/磁盘路径里的 output/<file>
    }
    if (file.includes("/")) {
        const name = file.split(/[\\/]/).filter(Boolean).pop() || file;
        return MEDIA_NAME_RE.test(name) ? toAbsolute(name) : file;          // 相对路径：仅改写已知媒体前缀
    }
    return MEDIA_NAME_RE.test(file) ? toAbsolute(file) : file;              // 裸文件名：仅改写已知媒体前缀
}

// 递归改写工具返回值中的媒体 URL（只处理字符串；数字/布尔/null 原样；对象/数组深遍历）。
function normalizeMediaPayload(value) {
    if (typeof value === "string") return normalizeMediaUrl(value);
    if (Array.isArray(value)) return value.map(normalizeMediaPayload);
    if (value && typeof value === "object") {
        const out = {};
        for (const key of Object.keys(value)) out[key] = normalizeMediaPayload(value[key]);
        return out;
    }
    return value;
}
// ── end #284 媒体 URL 归一化 ──

// #352：视图类返回值 image_data_url → image 内容块，文本仅元数据（base64 文本不再撑爆上下文）。
// 注：刻意不写 TS 类型标注，保证 Node 能直接求值（同 #284 helper 约定）。
function buildViewToolResult(data) {
    const dataUrl = String(data?.image_data_url || "");
    const comma = dataUrl.indexOf(",");
    if (comma < 0) {
        return { content: [{ type: "text", text: JSON.stringify(data, null, 2) }], details: {} };
    }
    const mime = (dataUrl.startsWith("data:") ? dataUrl.slice(5, comma).split(";")[0] : "") || "image/png";
    const meta = { ...(data || {}) };
    delete meta.image_data_url;
    return {
        content: [
            { type: "image", data: dataUrl.slice(comma + 1), mimeType: mime },
            { type: "text", text: JSON.stringify(normalizeMediaPayload(meta), null, 2) },
        ],
        details: {},
    };
}

// ── #356 结构说明 ──
// 工具 name/description/参数 schema 全部来自 CANVAS_TOOL_DEFS（canvas-tools.generated.ts），
// 由 tools/gen_canvas_tools.py 从 app/services/agent_tools_manifest.py 生成——与 MCP 端
// （app/routers/api_mcp.py）同一来源；本文件负责 REST 孪生调用及生成器不支持的约束补齐。
// 每个清单工具必须在 EXECUTORS 里有同名键，否则加载即 throw；
// tests/test_tool_surface_consistency.py 双向钉住名字集合。
// D11（#356）：客户端不做参数默认值——create_node 不发 id、不默认 x/y（服务端 frame
// 自动落位，agent_node_id 随 body 透传）；connect 不发 edge id、不默认 kind（服务端缺省
// flow）；search_projects 透传 limit（D13）。

function textResult(payload: any, normalize = false) {
    const body = normalize ? normalizeMediaPayload(payload) : payload;
    return { content: [{ type: "text", text: JSON.stringify(body, null, 2) }], details: {} };
}

// Confirmation and operation ownership use server-side agent_node_id; never mix identity into node updates.
function gateQuery() {
    return NODE_ID ? `?agent_node_id=${encodeURIComponent(NODE_ID)}` : "";
}

async function readChat(tool: string, params: any) {
    const query = new URLSearchParams();
    for (const [key, value] of Object.entries(params)) {
        if (value !== undefined) query.append(key, String(value));
    }
    // The carrier is a default only; an explicit target stays within this project's API.
    if (NODE_ID) query.append("agent_node_id", NODE_ID);
    return textResult(await callApi(`/api/projects/${PROJECT_ID}/chat/${tool}?${query}`, "GET"));
}

function readToolQuery(path: string, params: any, fields: string[]) {
    const query = new URLSearchParams();
    for (const field of fields) {
        if (params[field] !== undefined) query.append(field, String(params[field]));
    }
    const suffix = query.toString();
    return callApi(`/api/projects/${PROJECT_ID}${path}${suffix ? `?${suffix}` : ""}`, "GET");
}

// Use the public schema as the patch allowlist even when callers bypass tool validation.
const UPDATE_NODE_FIELDS = Object.keys(CANVAS_TOOL_DEFS.find(def => def.name === "canvas.update_node")!.parameters.properties)
    .filter(key => key !== "node_id");
const CREATE_NODE_FIELDS = Object.keys(CANVAS_TOOL_DEFS.find(def => def.name === "canvas.create_node")!.parameters.properties)
    .filter(key => key !== "nodes");

const EXECUTORS: Record<string, (toolCallId: string, params: any) => Promise<any>> = {
    "agent.present": async (_toolCallId, params) =>
        textResult(await callApi(`/api/projects/${PROJECT_ID}/agent/present${gateQuery()}`, "POST", params)),
    "chat.history": async (_toolCallId, params) => readChat("history", params),
    "chat.search": async (_toolCallId, params) => readChat("search", params),
    "ops.list": async (_toolCallId, params) => {
        const query = new URLSearchParams();
        if (params.turn_id !== undefined) query.append("turn_id", params.turn_id);
        if (params.limit !== undefined) query.append("limit", String(params.limit));
        const suffix = query.toString();
        return textResult(await callApi(`/api/projects/${PROJECT_ID}/ops${suffix ? `?${suffix}` : ""}`, "GET"));
    },

    "ops.undo": async (_toolCallId, params) =>
        textResult(await callApi(`/api/projects/${PROJECT_ID}/ops/undo`, "POST", params)),

    "canvas.list_nodes": async (_toolCallId, params) => {
        const query = new URLSearchParams();
        if (params.group_id !== undefined) query.append("group_id", params.group_id);
        if (params.created_by !== undefined) query.append("created_by", params.created_by);
        if (params.fields !== undefined) {
            // Omission means all blocks; an explicit [] must remain summary-only.
            // TypeBox guards normal calls. Do not drop invalid values if bypassed:
            // send them to server validation, never silently turn them into defaults.
            if (Array.isArray(params.fields)) {
                for (const field of params.fields.length ? params.fields : ["summary"]) {
                    query.append("fields", typeof field === "string" ? field : JSON.stringify(field));
                }
            } else {
                query.append("fields", JSON.stringify(params.fields));
            }
        }
        for (const field of ["query", "type", "status", "starred", "limit", "cursor"]) {
            if (params[field] !== undefined) query.append(field, String(params[field]));
        }
        const suffix = query.toString();
        return textResult(await callApi(`/api/projects/${PROJECT_ID}/canvas/nodes${suffix ? `?${suffix}` : ""}`, "GET"));
    },

    "models.list": async () => textResult(await readToolQuery("/agent/models", {}, [])),
    "prompts.search": async (_toolCallId, params) =>
        textResult(await readToolQuery("/agent/prompts/search", params, ["query", "category", "library_id", "limit", "cursor", "id"])),

    "canvas.get_node": async (_toolCallId, params) =>
        textResult(await callApi(`/api/projects/${PROJECT_ID}/canvas/nodes/${params.node_id}`, "GET")),

    "canvas.create_node": async (_toolCallId, params) => {
        // Keep the legacy envelope for one node; send batch arguments intact for server validation.
        const body: any = Object.hasOwn(params, "nodes") ? { ...params } : {
            node: Object.fromEntries(CREATE_NODE_FIELDS
                .filter(key => Object.hasOwn(params, key) && params[key] !== undefined)
                .map(key => [key, params[key]])),
        };
        if (NODE_ID) body.agent_node_id = NODE_ID;
        return textResult(await callApi(`/api/projects/${PROJECT_ID}/canvas/nodes`, "POST", body));
    },

    "canvas.update_node": async (_toolCallId, params) => {
        const updates = Object.fromEntries(UPDATE_NODE_FIELDS
            .filter(key => Object.hasOwn(params, key) && params[key] !== undefined)
            .map(key => [key, params[key]]));
        if (Object.keys(updates).length === 0) {
            throw new Error("canvas.update_node requires at least one update field besides node_id.");
        }
        return textResult(await callApi(`/api/projects/${PROJECT_ID}/canvas/nodes/${params.node_id}${gateQuery()}`, "PATCH", updates));
    },

    "canvas.update_nodes": async (_toolCallId, params) =>
        textResult(await callApi(`/api/projects/${PROJECT_ID}/canvas/update_nodes${gateQuery()}`, "POST", params)),

    "canvas.duplicate": async (_toolCallId, params) =>
        textResult(await callApi(`/api/projects/${PROJECT_ID}/canvas/duplicate${gateQuery()}`, "POST", params)),

    "canvas.delete_node": async (_toolCallId, params) =>
        textResult(await callApi(`/api/projects/${PROJECT_ID}/canvas/nodes/${params.node_id}${gateQuery()}`, "DELETE")),

    "canvas.connect": async (_toolCallId, params) => {
        // #356 D12/D11：edge id 由服务端铸造，缺省 kind=flow 归两路共用的 core。
        const edge: any = { from: params.from_node, to: params.to_node };
        if (params.kind !== undefined) edge.kind = params.kind;
        return textResult(await callApi(`/api/projects/${PROJECT_ID}/canvas/edges${gateQuery()}`, "POST", { edge }));
    },

    "canvas.disconnect": async (_toolCallId, params) =>
        textResult(await callApi(`/api/projects/${PROJECT_ID}/canvas/edges/${params.from_node}/${params.to_node}${gateQuery()}`, "DELETE")),

    "canvas.place_media": async (_toolCallId, params) =>
        textResult(await callApi(`/api/projects/${PROJECT_ID}/canvas/place_media`, "POST", { ...params, agent_node_id: NODE_ID || undefined })),

    "canvas.attach_refs": async (_toolCallId, params) =>
        textResult(await callApi(`/api/projects/${PROJECT_ID}/canvas/attach_refs`, "POST", { ...params, agent_node_id: NODE_ID || undefined })),

    "canvas.set_ref_order": async (_toolCallId, params) =>
        textResult(await callApi(`/api/projects/${PROJECT_ID}/canvas/set_ref_order`, "POST", { ...params, agent_node_id: NODE_ID || undefined })),

    "canvas.group_create": async (_toolCallId, params) =>
        textResult(await callApi(`/api/projects/${PROJECT_ID}/canvas/group_create${gateQuery()}`, "POST", params)),

    "canvas.group_add": async (_toolCallId, params) =>
        textResult(await callApi(`/api/projects/${PROJECT_ID}/canvas/group_add${gateQuery()}`, "POST", params)),

    "canvas.group_remove": async (_toolCallId, params) =>
        textResult(await callApi(`/api/projects/${PROJECT_ID}/canvas/group_remove${gateQuery()}`, "POST", params)),

    "canvas.ungroup": async (_toolCallId, params) =>
        textResult(await callApi(`/api/projects/${PROJECT_ID}/canvas/ungroup${gateQuery()}`, "POST", params)),

    "canvas.group_arrange": async (_toolCallId, params) =>
        textResult(await callApi(`/api/projects/${PROJECT_ID}/canvas/group_arrange${gateQuery()}`, "POST", params)),

    "canvas.arrange_groups": async (_toolCallId, params) =>
        textResult(await callApi(`/api/projects/${PROJECT_ID}/canvas/arrange_groups${gateQuery()}`, "POST", params)),

    "canvas.align": async (_toolCallId, params) =>
        textResult(await callApi(`/api/projects/${PROJECT_ID}/canvas/align${gateQuery()}`, "POST", params)),

    "canvas.distribute": async (_toolCallId, params) =>
        textResult(await callApi(`/api/projects/${PROJECT_ID}/canvas/distribute${gateQuery()}`, "POST", params)),

    "canvas.search_projects": async (_toolCallId, params) => {
        // D13（#356）：limit 透传（此前声明了但从不拼进查询串，永远 50）。
        let url = `/api/search/projects?q=${encodeURIComponent(params.query)}`;
        if (params.limit !== undefined) url += `&limit=${encodeURIComponent(String(params.limit))}`;
        return textResult(await callApi(url, "GET"));
    },

    "canvas.view": async (_toolCallId, params) => {
        const data = await callApi(`/api/projects/${PROJECT_ID}/canvas/view`, "POST", {
            scope: params.scope,
            node_ids: params.node_ids,
            max_px: params.max_px,
        });
        return buildViewToolResult(data);
    },

    "canvas.view_media": async (_toolCallId, params) => {
        const data = await callApi(`/api/projects/${PROJECT_ID}/canvas/view_media`, "POST", {
            node_id: params.node_id,
            max_px: params.max_px,
            frames: params.frames,
        });
        return buildViewToolResult(data);
    },

    "canvas.edit_crop": async (_toolCallId, params) => {
        return textResult(await callApi(`/api/projects/${PROJECT_ID}/canvas/edit_crop${gateQuery()}`, "POST", {
            node_id: params.node_id,
            rect: params.rect,
        }));
    },

    "canvas.batch_prompt_edit": async (_toolCallId, params) =>
        textResult(await callApi(`/api/projects/${PROJECT_ID}/canvas/batch_prompt_edit${gateQuery()}`, "POST", params)),

    "canvas.batch_edit": async (_toolCallId, params) =>
        textResult(await callApi(`/api/projects/${PROJECT_ID}/canvas/batch_edit${gateQuery()}`, "POST", {
            node_ids: params.node_ids,
            prompt: params.prompt,
        })),

    "canvas.edit_rotate": async (_toolCallId, params) => {
        return textResult(await callApi(`/api/projects/${PROJECT_ID}/canvas/edit_rotate${gateQuery()}`, "POST", {
            node_id: params.node_id,
            angle: params.angle,
        }));
    },

    "canvas.edit_flip": async (_toolCallId, params) => {
        return textResult(await callApi(`/api/projects/${PROJECT_ID}/canvas/edit_flip${gateQuery()}`, "POST", {
            node_id: params.node_id,
            direction: params.direction,
        }));
    },

    "canvas.edit_outpaint": async (_toolCallId, params) => {
        return textResult(await callApi(`/api/projects/${PROJECT_ID}/canvas/edit_outpaint${gateQuery()}`, "POST", {
            node_id: params.node_id,
            outpaint_size: params.outpaint_size,
            offset: params.offset,
            fill: params.fill,
        }));
    },

    "canvas.edit_erase": async (_toolCallId, params) => {
        return textResult(await callApi(`/api/projects/${PROJECT_ID}/canvas/edit_erase${gateQuery()}`, "POST", {
            node_id: params.node_id,
            rect: params.rect,
            prompt: params.prompt,
        }));
    },

    "canvas.edit_svg": async (_toolCallId, params) =>
        textResult(await callApi(`/api/projects/${PROJECT_ID}/canvas/edit_svg${gateQuery()}`, "POST", params), true),
    "canvas.edit_upscale": async (_toolCallId, params) =>
        textResult(await callApi(`/api/projects/${PROJECT_ID}/canvas/edit_upscale${gateQuery()}`, "POST", params), true),
    "canvas.edit_matting": async (_toolCallId, params) =>
        textResult(await callApi(`/api/projects/${PROJECT_ID}/canvas/edit_matting${gateQuery()}`, "POST", params), true),

    "generate.trigger": async (_toolCallId, params) =>
        textResult(await callApi(`/api/projects/${PROJECT_ID}/generate/trigger${gateQuery()}`, "POST", { node_id: params.node_id })),

    "generate.retry": async (_toolCallId, params) =>
        textResult(await callApi(`/api/projects/${PROJECT_ID}/generate/retry${gateQuery()}`, "POST", params)),

    "video.preflight": async (_toolCallId, params) =>
        textResult(await callApi(`/api/projects/${PROJECT_ID}/video/preflight${gateQuery()}`, "POST", params), true),

    "video.generate": async (_toolCallId, params) =>
        textResult(await callApi(`/api/projects/${PROJECT_ID}/video/generate${gateQuery()}`, "POST", params), true),

    "video.status": async (_toolCallId, params) =>
        textResult(await callApi(`/api/projects/${PROJECT_ID}/video/status${gateQuery()}`, "POST", params), true),

    "video.cancel": async (_toolCallId, params) =>
        textResult(await callApi(`/api/projects/${PROJECT_ID}/video/cancel${gateQuery()}`, "POST", params), true),

    "generate.preflight": async (_toolCallId, params) =>
        textResult(await callApi(`/api/projects/${PROJECT_ID}/generate/preflight${gateQuery()}`, "POST", params), true),

    "generate.request_batch": async (_toolCallId, params) =>
        textResult(await callApi(`/api/projects/${PROJECT_ID}/generate/request_batch${gateQuery()}`, "POST", params)),

    "generate.batch_status": async (_toolCallId, params) =>
        textResult(await callApi(`/api/projects/${PROJECT_ID}/generate/batch_status${gateQuery()}`, "POST", params)),

    "generate.stop_batch": async (_toolCallId, params) =>
        textResult(await callApi(`/api/projects/${PROJECT_ID}/generate/stop_batch${gateQuery()}`, "POST", params)),

    "generate.status": async (_toolCallId, params) =>
        textResult(await callApi(`/api/projects/${PROJECT_ID}/generate/tasks/${params.task_id}`, "GET"), true),

    "generate.wait": async (_toolCallId, params) => {
        // #243: timeout 走 Query 参数（服务端 wait_for_task 是 Query 参数
        // timeout:1..600 default 120）；此前发在 GET body 被服务端忽略。
        const timeout = Math.max(1, Math.min(600, Math.round(params.timeout_seconds ?? 120)));
        return textResult(await callApi(`/api/projects/${PROJECT_ID}/generate/tasks/${params.task_id}/wait?timeout=${timeout}`, "GET"), true);
    },

    "plan.import_excel": async (_toolCallId, params) =>
        textResult(await callApi(`/api/projects/${PROJECT_ID}/plan/import_excel${gateQuery()}`, "POST", params)),

    "plan.edit_preview": async (_toolCallId, params) =>
        textResult(await callApi(`/api/projects/${PROJECT_ID}/plan/edit_preview${gateQuery()}`, "POST", params)),

    "plan.read_preview": async (_toolCallId, params) =>
        textResult(await callApi(`/api/projects/${PROJECT_ID}/plan/read_preview${gateQuery()}`, "POST", params)),

    "plan.apply": async (_toolCallId, params) =>
        textResult(await callApi(`/api/projects/${PROJECT_ID}/plan/apply${gateQuery()}`, "POST", params)),

    "media.upload": async (_toolCallId, params) =>
        textResult(await callApi(`/api/projects/${PROJECT_ID}/media/upload${gateQuery()}`, "POST", params), true),

    "media.list": async (_toolCallId, params) =>
        textResult(await callApi(`/api/projects/${PROJECT_ID}/media/list`, "GET"), true),

    "media.star": async (_toolCallId, params) =>
        textResult(await callApi(`/api/projects/${PROJECT_ID}/media/star${gateQuery()}`, "POST", params)),

    "media.export": async (_toolCallId, params) =>
        textResult(await callApi(`/api/projects/${PROJECT_ID}/media/export${gateQuery()}`, "POST", params)),

    "media.delete": async (_toolCallId, params) =>
        textResult(await callApi(`/api/projects/${PROJECT_ID}/media/${params.asset_id}${gateQuery()}`, "DELETE")),

    "viewport.focus": async (_toolCallId, params) =>
        textResult(await callApi(`/api/projects/${PROJECT_ID}/viewport/focus`, "POST", { node_id: params.node_id })),

    "viewport.zoom": async (_toolCallId, params) =>
        textResult(await callApi(`/api/projects/${PROJECT_ID}/viewport/zoom`, "POST", { level: params.level })),

    "viewport.state": async (_toolCallId, params) =>
        textResult(await callApi(`/api/projects/${PROJECT_ID}/viewport/state`, "GET")),
};

// #395: The generator handles declared fields and enum values but not object
// constraints or defaults. Complete these schemas without redefining those fields.
function toolParameters(name: string, parameters: any) {
    const properties = parameters.properties;
    switch (name) {
        case "canvas.place_media":
            return { ...parameters, additionalProperties: false };
        case "canvas.attach_refs": {
            const { refs, mode } = properties;
            const { source, role } = refs.items.properties;
            const oneOf = [["asset_id"], ["node_id", "image_index"]].map(keys => ({
                type: "object",
                properties: Object.fromEntries(keys.map(key => [key, source.properties[key]])),
                required: [keys[0]],
                additionalProperties: false,
            }));
            const items = {
                ...refs.items,
                additionalProperties: false,
                properties: {
                    ...refs.items.properties,
                    source: { ...source, oneOf, additionalProperties: false },
                    role: { ...role, default: "general" },
                },
            };
            return {
                ...parameters,
                additionalProperties: false,
                properties: { ...properties, refs: { ...refs, items }, mode: { ...mode, default: "append" } },
            };
        }
        case "canvas.set_ref_order": {
            const attach = CANVAS_TOOL_DEFS.find(def => def.name === "canvas.attach_refs")!;
            const { anyOf } = attach.parameters.properties.refs.items.properties.role;
            return { ...parameters, additionalProperties: false,
                anyOf: [{ required: ["order"] }, { required: ["role_overrides"] }],
                properties: {
                    ...properties,
                    role_overrides: { ...properties.role_overrides, additionalProperties: { anyOf } },
                },
            };
        }
        default:
            return parameters;
    }
}

export default function (pi: ExtensionAPI) {
    for (const def of CANVAS_TOOL_DEFS) {
        const execute = EXECUTORS[def.name];
        if (!execute) {
            throw new Error(`[canvas-tools] EXECUTORS 缺少工具 ${def.name}（清单与执行器漂移）`);
        }
        pi.registerTool({ name: def.name, description: def.description, parameters: toolParameters(def.name, def.parameters), execute });
    }
    // #445: no host-injected root means no file tools, including in legacy canvas-only integrations.
    if (process.env.FIREFLY_AGENT_WORKSPACE_ROOT) {
        return import("./session-file-tools.ts")
            .then(({ registerSessionFileTools }) => registerSessionFileTools(pi))
            .catch(error => { console.error(`[session-file-tools] Unavailable: ${error.message}`); });
    }
}
