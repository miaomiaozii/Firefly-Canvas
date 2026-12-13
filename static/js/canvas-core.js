// canvas-core.js — 画布前端的共享底层（#173 核心下沉，classic 脚本，必须最先加载）
// 只放两类东西：无状态工具，以及跨模块共享的可变状态。
// 判据：名字被多个已拆出模块回调，且它自己不依赖 smart-canvas.js 的任何定义，才允许搬进来。

// 跨模块共享的可变状态。放在最前，因为后面的工具（如 cloneSmartSettings 的默认参数）会读它们。
const params = new URLSearchParams(location.search);

let settings = {
    engine:'api',
    apiKind:'image',
    routingMode:'auto',
    anglePreset:'none',
    provider_id:'',
    model:'',
    ratio:'square',
    resolution:'4k',
    customRatio:'',
    customRatioWidth:'',
    customRatioHeight:'',
    customSize:'',
    customWidth:'',
    customHeight:'',
    quality:'auto',
    outputFormat:'',
    count:1,
    videoRoutingMode:'auto',
    videoProvider:'',
    videoModel:'',
    videoDuration:5,
    videoAspect:'16:9',
    videoResolution:'',
    videoEnhancePrompt:false,
    videoEnableUpsample:false,
    videoWatermark:false,
    videoCameraFixed:false,
    videoReturnLastFrame:false,
    videoGenerateAudio:false,
    videoMultimodal:true,
    _videoMultimodalUserSet:false,
    videoUseFrameRoles:false,
    videoTrustedAsset:false,
    videoTrustedSource:'library',
    videoTempShLinks:[],
    msgenModel:'custom',
    msCustomModel:'',
    msRatio:'square',
    msResolution:'1k',
    msCustomRatio:'',
    msCustomRatioWidth:'',
    msCustomRatioHeight:'',
    msCustomSize:'',
    msCustomWidth:'',
    msCustomHeight:'',
    rhConfigKey:'',
    rhPayment:'free',
    rhInstanceType:'',
    rhParams:{},
    rhRandomActive:{},
    width:1024,
    height:1024,
    promptH:84
};

let canvas = null;
// Pure authoritative copy shared by receive and undo; never a replayed view.
let smartCanvasServerShadow = null;
function tr(key){ return window.StudioI18n?.t ? window.StudioI18n.t(key) : key; }
function trf(key, values={}){
    return Object.entries(values).reduce((text, [name, value]) => text.replaceAll(`{${name}}`, String(value)), tr(key));
}

const browserImageFailureHints = new Map([
    ['QUOTA_EXHAUSTED', 'smart.imageFailureHintQuota'],
    ['INVALID_API_KEY', 'smart.imageFailureHintApiKey'],
    ['CONTENT_REJECTED', 'smart.imageFailureHintContent'],
    ['MODEL_UNAVAILABLE', 'smart.imageFailureHintModel'],
    ['TRANSIENT', 'smart.imageFailureHintRetryLater'],
    ['RATE_LIMITED', 'smart.imageFailureHintRetryLater'],
]);

function confirmedImageFailureReason(detail, failure){
    const message = typeof failure?.message === 'string' && failure.message.trim();
    if(!failure?.code || failure.code === 'UNKNOWN' || !message){
        if(/图片接口返回非 JSON 响应（状态 2\d{2}）/.test(detail || '')) return tr('smart.confirmedImageInvalidResponse');
        if(/^生图接口没有返回图片数据[。.]?$/.test(detail || '')) return tr('smart.confirmedImageEmptyResponse');
        return tr('smart.confirmedImageProviderError');
    }
    // The stored hint addresses Agent workflows; Browser advice is selected by category.
    const hintKey = browserImageFailureHints.get(failure.code);
    if(!hintKey) return message;
    const separator = /[。！？]$/.test(message) ? '' : /[.!?]$/.test(message) ? ' ' : /\p{Script=Han}/u.test(message) ? '。' : '. ';
    return message + separator + tr(hintKey);
}

function imageFailurePossiblyCharged(failure){
    // #720 S2: these two were or may have been charged, so another generation charges a second time.
    // Shared here so the history drawer in smart-canvas.js needs no reverse reference (ADR 0020).
    return ['RESULT_EXPIRED', 'CHARGE_UNCERTAIN'].includes(failure?.code);
}

function generationProgressMB(bytes){
    return `${(bytes / (1024 * 1024)).toFixed(bytes >= 10 * 1024 * 1024 ? 0 : 1)} MB`;
}

function receiveEstimateHtml(done, estimate){
    if(!Number.isSafeInteger(done) || done < 0 || !Number.isSafeInteger(estimate) || estimate <= 0) return '';
    const received = generationProgressMB(done);
    const text = done > estimate ? trf('smart.receivedBytes', {received})
        : trf('smart.receivedBytesEstimate', {received, estimate:generationProgressMB(estimate)});
    // #771：估算不是完成信号；超量时撤掉分母，细条仍留出最后 5%。
    const width = Math.min(done / estimate, 0.95) * 100;
    return `<span class="receive-estimate">${escapeHtml(text)}<i class="receive-estimate-track" aria-hidden="true"><i class="receive-estimate-fill" style="width:${width}%"></i></i></span>`;
}

function nativeReceiveEstimateHtml(progress){
    if(!progress?.estimated_bytes || progress.bytes_total || progress.failed) return '';
    // #733：先保存的候选会把任务推进到 saving，底栏仍投影为 receiving；此时只有逐格阶段能证明还有接收。
    const {phase, candidate_phases:phases} = progress;
    const receiving = Array.isArray(phases) && phases.length > 1
        ? (phase === 'receiving' || phase === 'saving') && phases.includes('receiving')
        : phase === 'receiving' && progress.native_response === true;
    return receiving ? receiveEstimateHtml(progress.bytes_done, progress.estimated_bytes) : '';
}

// #683 wording: an estimate, never a bill. Amounts stay in US$ because soon's USD-to-credit rate changes; the
// shared credit note matches the #704 mask-repaint hint. #712 Q3: the canvas background control and the Agent paid
// confirmation both price from the model spec's estimated_usd through this one formatter.
function imageBackgroundPriceText(transparentUsd){
    const prices = Object.entries(transparentUsd || {})
        .map(([tier, usd]) => trf('smart.backgroundPriceTier', {tier, usd:Number(usd).toFixed(4)})).join(' · ');
    return prices ? trf('smart.backgroundPrice', {prices, creditNote:tr('smart.priceCreditNote')}) : '';
}
function uid(prefix){ return `${prefix}_${Math.random().toString(36).slice(2, 10)}${Date.now().toString(36).slice(-4)}`; }

// #380：图标统一 SVG sprite（<symbol> 内联在 smart-canvas.html 顶部），id = i-<总表 key>。
function ico(id, cls){ return `<svg class="ico${cls ? ' ' + cls : ''}" aria-hidden="true"><use href="#i-${id}"/></svg>`; }
function escapeHtml(str){ return String(str == null ? '' : str).replace(/[&<>"']/g, s => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[s])); }

const escapeAttr = escapeHtml;

function nowMs(){ return Date.now(); }

function selectedNode(){ return canvasState.nodes.find(n => n.id === canvasState.selectedId) || null; }

function isSmartImageNode(node){
    return Boolean(node && (node.type === NODE_TYPE_IMAGE || !node.type));
}

function isLocalEditOriginalPort(node){
    return node?.type === NODE_TYPE_LOCAL_EDIT && node.localEditActiveRole === 'original';
}

function isLocalEditOriginalItem(item){
    const id = item?.asset_id;
    if(typeof id !== 'string' || !/^[A-Za-z0-9._-]{1,200}$/.test(id) || item.role === 'mask') return false;
    if(item.kind) return item.kind === 'image';
    if(item.mime_type && item.mime_type !== 'application/octet-stream') return /^image\//i.test(item.mime_type);
    return !/\.(mp4|webm|mov|m4v|avi|mkv|mp3|wav|m4a|aac|ogg|flac|txt|json|csv|srt|vtt|md)([?#]|$)/i.test(item.url || '');
}

function isSmartGroupNode(node){
    return Boolean(node && node.type === NODE_TYPE_GROUP);
}

function isSmartLayoutFrame(node){
    return isSmartGroupNode(node) && node.layoutFrame === true && !node.chatFrame;
}

function layoutFrameContainingNode(nodeId){
    if(!nodeId) return null;
    return canvasState.nodes.find(group => isSmartLayoutFrame(group) && Array.isArray(group.items) && group.items.includes(nodeId)) || null;
}

const MEDIA_GROUP_PREVIOUS_DEFAULT_SCALE = 1.6;

const MEDIA_GROUP_DEFAULT_SCALE = 0.8;

function nodeScale(node){
    const v = Number(node?.scale);
    if((node?.images || []).length > 1 && v === MEDIA_GROUP_PREVIOUS_DEFAULT_SCALE) return MEDIA_GROUP_DEFAULT_SCALE;
    return Number.isFinite(v) && v > 0 ? v : 1;
}

function cloneSmartSettings(source=settings){
    try {
        return JSON.parse(JSON.stringify(source || {}));
    } catch(e) {
        return {...(source || {})};
    }
}

function resultMediaUrls(result){
    const urls = [];
    const add = value => {
        if(!value) return;
        if(typeof value === 'string'){
            urls.push(value);
            return;
        }
        if(Array.isArray(value)){
            value.forEach(add);
            return;
        }
        if(typeof value === 'object'){
            if(value.url || value.path || value.src || value.uri){
                const url = value.url || value.path || value.src || value.uri;
                if(url){
                    const item = {url, kind:value.kind || value.type || value.mediaKind || '', name:value.name || value.filename || ''};
                    if(value.mime_type) item.mime_type = value.mime_type;
                    if(value.asset_id) item.asset_id = value.asset_id;
                    ['natural_w','natural_h','width','height','w','h','layout_w','layout_h'].forEach(key => {
                        const n = Number(value[key]);
                        if(Number.isFinite(n) && n > 0) item[key] = n;
                    });
                    urls.push(item);
                }
            }
            ['image_items','media_items','items','outputs','videos','images','urls','data','result'].forEach(key => add(value[key]));
            ['url','path','src','uri','output','output_url','outputUrl','video','video_url','videoUrl','mp4_url','mp4Url','download_url','downloadUrl','preview_url','previewUrl'].forEach(key => add(value[key]));
        }
    };
    add(result);
    ['image_items','media_items','items','outputs','videos','audios','texts','files','images','urls','data','result','output','url'].forEach(key => add(result?.[key]));
    const seen = new Set();
    return urls.map(item => {
        const url = typeof item === 'string' ? item : item?.url || item?.path || '';
        if(!url) return null;
        return typeof item === 'object' ? {...item, url} : url;
    }).filter(item => {
        const url = typeof item === 'string' ? item : item?.url || '';
        return url && !seen.has(url) && seen.add(url);
    });
}

// 生成提交标记读取器（#189 下沉：smart-canvas.js 顶层名被 canvas-generation-tasks.js
// 反向引用，按 tests/test_canvas_core_layer.py 的守卫要求下沉到 core 层）。
function smartGenerationSubmissions(node){
    return Array.isArray(node?.generationSubmissions)
        ? node.generationSubmissions.filter(item => item && item.idempotencyKey)
        : [];
}

function smartGenerationReceiptKey(log){
    if(log?.type !== 'online-image' || !['succeeded', 'partial_failed', 'failed', 'timeout', 'cancelled', 'original_deleted'].includes(log.status)
        || !(log.task_id || log.taskId)) return '';
    const nodeId = log.result_node_id;
    const key = log.idempotency_key || log.idempotencyKey || log.request?.idempotency_key || log.request?.idempotencyKey;
    return nodeId && key ? `key:${JSON.stringify([String(nodeId), String(key)])}` : '';
}

// 提示条（#189 四道关卡下沉：canvas-generation-tasks.js 与 smart-canvas.js 都反向引用它，按 tests/test_canvas_core_layer.py 的守卫要求下沉到 core 层。只碰 #toast 元素与 setTimeout，无核心依赖。）
function toast(text, duration=1800){
    const el = document.getElementById('toast');
    el.textContent = text;
    el.classList.add('show');
    clearTimeout(toast._timer);
    toast._timer = setTimeout(() => el.classList.remove('show'), duration);
}

// #704：图片编辑器（canvas-image-editor.js）和局部编辑蒙版节点（smart-canvas.js）共用同一套蒙版
// 透明度上限、重叠不加深的预览和二值化，导出口径不会分叉。放在这一层是因为核心调用模块
// 声明的名字会抬高 ADR 0020 的反向实测，而这几项都是无状态工具。
// 笔刷色 MASK_BRUSH_COLOR 留在编辑器：它是颜色字面量，预算记在编辑器文件上（#378/#417）。
const MASK_BRUSH_ALPHA = 115;

function clampMaskBrushAlpha(canvasEl){
    const ctx = canvasEl.getContext('2d');
    const imageData = ctx.getImageData(0, 0, canvasEl.width, canvasEl.height);
    const data = imageData.data;
    let changed = false;
    for(let i = 0; i < data.length; i += 4){
        if(data[i + 3] <= 0) continue;
        data[i] = 255;
        data[i + 1] = 255;
        data[i + 2] = 255;
        if(data[i + 3] > MASK_BRUSH_ALPHA) data[i + 3] = MASK_BRUSH_ALPHA;
        changed = true;
    }
    if(changed) ctx.putImageData(imageData, 0, 0);
}

function maskCanvasFromDrawCanvas(src){
    const mask = document.createElement('canvas');
    mask.width = src.width;
    mask.height = src.height;
    const srcCtx = src.getContext('2d');
    const srcData = srcCtx.getImageData(0, 0, src.width, src.height);
    const ctx = mask.getContext('2d');
    const out = ctx.createImageData(mask.width, mask.height);
    for(let i = 0; i < srcData.data.length; i += 4){
        const painted = srcData.data[i + 3] > 8;
        const v = painted ? 255 : 0;
        out.data[i] = v;
        out.data[i + 1] = v;
        out.data[i + 2] = v;
        out.data[i + 3] = 255;
    }
    ctx.putImageData(out, 0, 0);
    return mask;
}

// 局部编辑的笔画按原图像素存在节点上，预览和提交都在这里栅格化。
// 用 globalAlpha 而不是笔刷色：source-over 的透明度合成与颜色无关，得到的 alpha 通道与编辑器
// 用 MASK_BRUSH_COLOR 画出的一致；预览再由 clampMaskBrushAlpha 统一成白色。
function paintLocalEditMask(strokes, width, height, {scaleX=1, scaleY=1, binary=false} = {}){
    const layer = document.createElement('canvas');
    layer.width = width;
    layer.height = height;
    const ctx = layer.getContext('2d');
    ctx.lineCap = 'round'; ctx.lineJoin = 'round';
    ctx.globalAlpha = MASK_BRUSH_ALPHA / 255;
    for(const stroke of strokes){
        const points = stroke.points.map(point => [Number(point?.[0] || 0) * scaleX, Number(point?.[1] || 0) * scaleY]);
        ctx.lineWidth = Math.max(1, Number(stroke.w) * scaleX);
        ctx.beginPath();
        ctx.moveTo(points[0][0], points[0][1]);
        // 单击只有一个点：零长度线段靠圆头落成圆点。
        (points.length > 1 ? points.slice(1) : points).forEach(([x, y]) => ctx.lineTo(x, y));
        ctx.stroke();
    }
    if(binary) return maskCanvasFromDrawCanvas(layer);
    clampMaskBrushAlpha(layer);
    return layer;
}

const LOCAL_EDIT_MASK_MAX_EDGE = 16384;
const LOCAL_EDIT_MASK_MAX_PIXELS = 150_000_000;
const LOCAL_EDIT_MASK_ANALYSIS_PIXELS = 4_194_304;
const LOCAL_EDIT_MASK_OVERLAY_EDGE = 1024;
// RESEARCH-1211 §D1.2：未校准的经验提示，不作校验；与 local_edit_mask.py 的 _SATURATION_THRESHOLD、_SATURATED_FRACTION 同步。
const LOCAL_EDIT_MASK_SATURATION_THRESHOLD = .5;
const LOCAL_EDIT_MASK_SATURATED_FRACTION = .1;

function localEditMaskTooLarge(width, height){
    return Math.max(width, height) > LOCAL_EDIT_MASK_MAX_EDGE || width * height > LOCAL_EDIT_MASK_MAX_PIXELS;
}

async function localEditMaskHeader(blob){
    // Skip compressed chunks by offset; reading the entire blob defeats the pre-decode guard (#717).
    let start = -1, cache;
    async function at(offset, length){
        if(offset + length > blob.size) throw new Error('Truncated image header');
        if(offset < start || !cache || offset + length > start + cache.byteLength){
            cache = await blob.slice(offset, offset + Math.max(length, 65536)).arrayBuffer();
            start = offset;
        }
        return new DataView(cache, offset - start, length);
    }
    async function orientation(start, end){
        if(end - start < 8) return 1;
        const tiff = await at(start, 8);
        const order = tiff.getUint16(0), le = order === 0x4949;
        if(!(le || order === 0x4d4d) || tiff.getUint16(2, le) !== 42) return 1;
        const ifd = start + tiff.getUint32(4, le);
        if(ifd + 2 > end) return 1;
        const count = (await at(ifd, 2)).getUint16(0, le);
        if(ifd + 2 + count * 12 > end) return 1;
        for(let i = 0; i < count; i++){
            const entry = await at(ifd + 2 + i * 12, 12);
            if(entry.getUint16(0, le) === 0x0112 && entry.getUint16(2, le) === 3 && entry.getUint32(4, le) === 1){
                const value = entry.getUint16(8, le);
                return value >= 1 && value <= 8 ? value : 1;
            }
        }
        return 1;
    }
    const head = await at(0, 12);
    let width = 0, height = 0, alpha = false, animated = false, precision = 8, orient = 1;
    if(head.getUint32(0) === 0x89504e47 && head.getUint32(4) === 0x0d0a1a0a){ // PNG
        const ihdr = await at(8, 25);
        if(ihdr.getUint32(0) !== 13 || ihdr.getUint32(4) !== 0x49484452) return null;
        width = ihdr.getUint32(8);
        height = ihdr.getUint32(12);
        precision = ihdr.getUint8(16);
        const color = ihdr.getUint8(17);
        alpha = color === 4 || color === 6;
        if(localEditMaskTooLarge(width, height)) return {width, height};
        for(let offset = 33; offset + 12 <= blob.size;){
            const chunk = await at(offset, 8);
            const size = chunk.getUint32(0), kind = chunk.getUint32(4), data = offset + 8;
            if(data + size + 4 > blob.size) return null;
            if(kind === 0x74524e53 && ((color === 0 && size === 2) || (color === 2 && size === 6) ||
                (color === 3 && size > 0 && size <= 256))) alpha = true; // tRNS
            if(kind === 0x6163544c && size === 8) animated = (await at(data, 4)).getUint32(0) > 1; // acTL
            if(kind === 0x65584966) orient = await orientation(data, data + size); // eXIf
            if(kind === 0x49454e44) break; // IEND
            offset = data + size + 4;
        }
    } else if(head.getUint16(0) === 0xffd8){ // JPEG
        for(let offset = 2; offset < blob.size;){
            if((await at(offset++, 1)).getUint8(0) !== 0xff) return null;
            let marker;
            do { marker = (await at(offset++, 1)).getUint8(0); } while(marker === 0xff);
            if(marker === 0xda || marker === 0xd9) break;
            if(marker === 0x01 || (marker >= 0xd0 && marker <= 0xd7)) continue;
            const size = (await at(offset, 2)).getUint16(0);
            if(size < 2 || offset + size > blob.size) return null;
            const data = offset + 2;
            if(marker >= 0xc0 && marker <= 0xcf && ![0xc4, 0xc8, 0xcc].includes(marker) && size >= 8){
                const sof = await at(data, 5);
                height = sof.getUint16(1);
                width = sof.getUint16(3);
                if(localEditMaskTooLarge(width, height)) return {width, height};
            } else if(marker === 0xe1 && size >= 8){
                const app1 = await at(data, 6);
                if(app1.getUint32(0) === 0x45786966 && app1.getUint16(4) === 0){
                    orient = await orientation(data + 6, offset + size);
                }
            }
            offset += size;
        }
    } else if(head.getUint32(0) === 0x52494646 && head.getUint32(8) === 0x57454250){ // RIFF / WEBP
        const end = head.getUint32(4, true) + 8;
        if(end > blob.size) return null;
        for(let offset = 12; offset + 8 <= end;){
            const chunk = await at(offset, 8);
            const kind = chunk.getUint32(0), size = chunk.getUint32(4, true), data = offset + 8;
            if(data + size > end) return null;
            if(kind === 0x56503858 && size === 10){ // VP8X
                const ext = await at(data, 10);
                const flags = ext.getUint8(0);
                alpha = !!(flags & 0x10);
                animated = !!(flags & 0x02);
                const u24 = index => ext.getUint16(index, true) + (ext.getUint8(index + 2) << 16);
                width = u24(4) + 1;
                height = u24(7) + 1;
            } else if(!width && kind === 0x5650384c && size >= 5){ // VP8L
                const frame = await at(data, 5);
                if(frame.getUint8(0) !== 0x2f) return null;
                const bits = frame.getUint32(1, true);
                width = (bits & 0x3fff) + 1;
                height = ((bits >>> 14) & 0x3fff) + 1;
                alpha = !!(bits & 0x10000000);
            } else if(!width && kind === 0x56503820 && size >= 10){ // VP8
                const frame = await at(data, 10);
                if(frame.getUint16(3) !== 0x9d01 || frame.getUint8(5) !== 0x2a) return null;
                width = frame.getUint16(6, true) & 0x3fff;
                height = frame.getUint16(8, true) & 0x3fff;
            } else if(kind === 0x414c5048){ // ALPH
                alpha = true;
            } else if(kind === 0x45584946 && size >= 6){ // EXIF
                const exif = await at(data, 6);
                const prefix = exif.getUint32(0) === 0x45786966 && exif.getUint16(4) === 0 ? 6 : 0;
                orient = await orientation(data + prefix, data + size);
            }
            if(localEditMaskTooLarge(width, height)) return {width, height};
            offset = data + size + (size & 1);
        }
    }
    if(!width || !height) return null;
    if(orient >= 5) [width, height] = [height, width];
    return {width, height, alpha, animated, precision};
}

function localEditMaskGrayscale(rgba, channel, alpha, invert){
    let minAlpha = 255, opaque = 0, vivid = 0;
    const sum = [0, 0, 0], squares = [0, 0, 0];
    for(let i = 0; i < rgba.length; i += 4){
        const a = rgba[i + 3];
        if(a < minAlpha) minAlpha = a;
        if(a <= 127) continue;
        opaque++;
        const r = rgba[i], g = rgba[i + 1], b = rgba[i + 2];
        const max = Math.max(r, g, b), min = Math.min(r, g, b);
        if(max - min > max * LOCAL_EDIT_MASK_SATURATION_THRESHOLD) vivid++;
        if(channel === 'auto' && alpha){
            sum[0] += r; sum[1] += g; sum[2] += b;
            squares[0] += r * r; squares[1] += g * g; squares[2] += b * b;
        }
    }
    const useAlpha = channel === 'alpha' || (channel === 'auto' && alpha && minAlpha < 250 &&
        (!opaque || sum.every((value, c) => squares[c] / opaque - (value / opaque) ** 2 < 12 ** 2)));
    const gray = new Uint8Array(rgba.length / 4);
    for(let i = 0, p = 0; i < rgba.length; i += 4, p++){
        const a = rgba[i + 3];
        let level = a;
        if(!useAlpha){
            const r = Math.round(rgba[i] * a / 255), g = Math.round(rgba[i + 1] * a / 255);
            const b = Math.round(rgba[i + 2] * a / 255);
            level = (19595 * r + 38470 * g + 7471 * b + 32768) >> 16;
        }
        gray[p] = invert ? 255 - level : level;
    }
    return {gray, saturated:!useAlpha && vivid > opaque * LOCAL_EDIT_MASK_SATURATED_FRACTION};
}

function localEditMaskResampleAxis(input, width, height, size, first, extent, horizontal){
    const length = horizontal ? width : height;
    if(length === size && first === 0 && extent === length) return input;
    const lines = horizontal ? height : width;
    const output = new Uint8Array(size * lines);
    const oldStep = horizontal ? 1 : width, newStep = horizontal ? 1 : width;
    const oldLine = horizontal ? width : 1, newLine = horizontal ? size : 1;
    const scale = extent / size;
    // Pillow BILINEAR widens the triangle when shrinking; a four-tap point sampler drops small marks.
    const support = Math.max(1, scale);
    const weights = new Float64Array(Math.min(length, Math.ceil(support * 2) + 1));
    for(let i = 0; i < size; i++){
        const center = first + (i + .5) * scale;
        const left = Math.max(0, Math.floor(center - support + .5));
        const right = Math.min(length, Math.floor(center + support + .5));
        let total = 0;
        for(let tap = left; tap < right; tap++){
            const weight = Math.max(0, 1 - Math.abs(tap + .5 - center) / support);
            total += weight;
            weights[tap - left] = weight;
        }
        // Use the same fixed-point rounding as Pillow at the ≥128 threshold.
        for(let tap = 0; tap < right - left; tap++) weights[tap] = Math.round(weights[tap] / total * (1 << 22));
        for(let line = 0; line < lines; line++){
            let value = 1 << 21, read = line * oldLine + left * oldStep;
            for(let tap = 0; tap < right - left; tap++, read += oldStep) value += input[read] * weights[tap];
            output[line * newLine + i * newStep] = Math.min(255, value >> 22);
        }
    }
    return output;
}

function localEditMaskResize(gray, width, height, w, h, x=0, y=0, cropW=width, cropH=height){
    // Keep Pillow's horizontal-first rounding unless a tall-to-wide edit needs the smaller intermediate.
    if(w * height <= LOCAL_EDIT_MASK_ANALYSIS_PIXELS){
        const rows = localEditMaskResampleAxis(gray, width, height, w, x, cropW, true);
        return localEditMaskResampleAxis(rows, w, height, h, y, cropH, false);
    }
    const columns = localEditMaskResampleAxis(gray, width, height, h, y, cropH, false);
    return localEditMaskResampleAxis(columns, width, h, w, x, cropW, true);
}

function localEditMaskAlign(gray, width, height, w, h, fit, sourceRatio, targetRatio){
    if(fit === 'contain'){
        // Match the server's half-even rounding before assigning the black padding.
        const rounded = value => {
            const low = Math.floor(value);
            return Math.max(1, value - low === .5 ? low + low % 2 : Math.round(value));
        };
        const innerW = sourceRatio > targetRatio ? w : rounded(h * sourceRatio);
        const innerH = sourceRatio > targetRatio ? rounded(w / sourceRatio) : h;
        const inner = localEditMaskResize(gray, width, height, innerW, innerH);
        const padded = new Uint8Array(w * h);
        const left = Math.floor((w - innerW) / 2), top = Math.floor((h - innerH) / 2);
        for(let y = 0; y < innerH; y++) padded.set(inner.subarray(y * innerW, (y + 1) * innerW), (top + y) * w + left);
        return padded;
    }
    if(fit === 'cover'){
        const cropW = width * Math.min(1, targetRatio / sourceRatio);
        const cropH = height * Math.min(1, sourceRatio / targetRatio);
        return localEditMaskResize(gray, width, height, w, h, (width - cropW) / 2, (height - cropH) / 2, cropW, cropH);
    }
    return localEditMaskResize(gray, width, height, w, h);
}

function localEditMaskBoundSize(width, height, maxPixels, maxEdge){
    const scale = Math.min(1, Math.sqrt(maxPixels / width / height), maxEdge / Math.max(width, height));
    return [Math.max(1, Math.floor(width * scale)), Math.max(1, Math.floor(height * scale))];
}

async function previewConnectedLocalEditMask(blob, width, height, {channel='auto', invert=false, fit='reject'} = {}){
    const result = {overlay:null, width:0, height:0, fitRequired:false, error:null, softEdge:false,
        whiteRatio:0, touchesAllEdges:false, saturated:false, animated:false, approximate:false};
    try {
        const info = await localEditMaskHeader(blob);
        if(!info) return {...result, error:'format'};
        result.width = info.width;
        result.height = info.height;
        if(localEditMaskTooLarge(info.width, info.height)) return {...result, error:'tooLarge'};
        if(!(Number.isSafeInteger(width) && Number.isSafeInteger(height) && width > 0 && height > 0)){
            return {...result, error:'format'};
        }
        result.animated = info.animated;
        const sourceRatio = info.width / info.height, targetRatio = width / height;
        const sourceCross = info.width * height, targetCross = width * info.height;
        result.fitRequired = Math.abs(sourceCross - targetCross) * 100 > targetCross;
        if(channel === 'alpha' && !info.alpha) return {...result, error:'alpha'};
        if(result.fitRequired && !['stretch', 'contain', 'cover'].includes(fit)) return {...result, error:'aspect'};
        if(!result.fitRequired) fit = 'stretch';
        const [sw, sh] = localEditMaskBoundSize(info.width, info.height, LOCAL_EDIT_MASK_ANALYSIS_PIXELS, LOCAL_EDIT_MASK_MAX_EDGE);
        const [w, h] = localEditMaskBoundSize(width, height, LOCAL_EDIT_MASK_ANALYSIS_PIXELS, LOCAL_EDIT_MASK_MAX_EDGE);
        const reduced = sw !== info.width || sh !== info.height;
        result.approximate = reduced || w !== width || h !== height || w * sh > LOCAL_EDIT_MASK_ANALYSIS_PIXELS || info.precision > 8;
        // Browser first/default frame, EXIF and 8-bit Canvas readback are display-only. A resized decode
        // bounds our bitmap and JS buffers, not the decoder's internal full-resolution working memory.
        const bitmap = await createImageBitmap(blob, {imageOrientation:'from-image', colorSpaceConversion:'none',
            premultiplyAlpha:'none', ...(reduced ? {resizeWidth:sw, resizeHeight:sh, resizeQuality:'high'} : {})});
        const layer = document.createElement('canvas');
        layer.width = sw;
        layer.height = sh;
        const ctx = layer.getContext('2d', {willReadFrequently:true});
        try {
            ctx.drawImage(bitmap, 0, 0, sw, sh);
        } finally {
            bitmap.close();
        }
        const {gray, saturated} = localEditMaskGrayscale(ctx.getImageData(0, 0, sw, sh).data, channel, info.alpha, invert);
        layer.width = layer.height = 0;
        const aligned = localEditMaskAlign(gray, sw, sh, w, h, fit, sourceRatio, targetRatio);
        let white = 0, soft = 0, edges = 0;
        for(let y = 0, p = 0; y < h; y++){
            for(let x = 0; x < w; x++, p++){
                const level = aligned[p];
                if(level > 0 && level < 255) soft++;
                if(level < 128) continue;
                white++;
                if(x === 0) edges |= 1;
                if(x === w - 1) edges |= 2;
                if(y === 0) edges |= 4;
                if(y === h - 1) edges |= 8;
            }
        }
        result.whiteRatio = white / aligned.length;
        result.softEdge = soft * 100 > aligned.length * 2;
        result.touchesAllEdges = edges === 15;
        result.saturated = saturated;
        result.error = white ? null : 'empty';
        const [ow, oh] = localEditMaskBoundSize(width, height, Infinity, LOCAL_EDIT_MASK_OVERLAY_EDGE);
        const display = localEditMaskResize(aligned, w, h, ow, oh);
        const overlay = document.createElement('canvas');
        overlay.width = ow;
        overlay.height = oh;
        const overlayCtx = overlay.getContext('2d');
        const pixels = overlayCtx.createImageData(ow, oh);
        for(let i = 0, p = 0; i < display.length; i++, p += 4){
            pixels.data[p] = 255;
            pixels.data[p + 3] = Math.round(display[i] * MASK_BRUSH_ALPHA / 255);
        }
        overlayCtx.putImageData(pixels, 0, 0);
        result.overlay = overlay;
        return result;
    } catch {
        return {...result, error:'format'};
    }
}

// #197: pending-action persistence support (used by canvas-generation-tasks.js).
// A persisted mark survives the page reload, but its live `replay` closure does not:
// each gate's own module registers a rebuild closure (kind -> (entry, liveNode) => replayFn)
// here at load time, and registers the persister that commits the "entry cleared" node
// state to disk BEFORE the corresponding fetch fires (clear-on-send protocol). This file
// is the core layer and must not reference any smart-canvas.js symbol (layer guard).
const smartPendingActionRebuilders = new Map();
let smartPendingActionPersisterFn = null;
function registerSmartPendingActionRebuilder(kind, rebuild){
    if(kind && typeof rebuild === 'function') smartPendingActionRebuilders.set(String(kind), rebuild);
}
function smartPendingActionRebuilderFor(kind){
    return smartPendingActionRebuilders.get(String(kind || '')) || null;
}
function registerSmartPendingActionPersister(persister){
    if(typeof persister === 'function') smartPendingActionPersisterFn = persister;
}
function smartPendingActionPersister(){
    return smartPendingActionPersisterFn;
}

// #392 D3: pure execution-intent projection, shared by human copy and history.
// Missing optional arrays are legitimate pre-outbox documents. Present malformed
// arrays/records are data errors: never turn corruption into permission to copy.
function smartConversationPendingIntents(node){
    const intents = [];
    if(node.pendingActionResumes !== undefined){
        if(!Array.isArray(node.pendingActionResumes)) throw new TypeError('Invalid pendingActionResumes');
        for(const record of node.pendingActionResumes){
            if(!smartCanvasDataObject(record)) throw new TypeError('Invalid pending action record');
            if(record.kind !== 'conversation') continue;
            if(!smartCanvasDataObject(record.payload)) throw new TypeError('Invalid conversation intent payload');
            intents.push({source:'outbox', actionId:record.actionId, payload:smartCanvasDataClone(record.payload)});
        }
    }
    if(node.type === NODE_TYPE_CONVERSATION && node.messages !== undefined){
        if(!Array.isArray(node.messages)) throw new TypeError('Invalid conversation messages');
        for(const message of node.messages){
            if(!smartCanvasDataObject(message)) throw new TypeError('Invalid conversation message');
            // Same registered-user shape as core.py and the conversation UI:
            // legacy receipts may omit id, but local-* bubbles are never work.
            if(message.role === 'user' && message.status === 'pending' && message.request_id
                && !String(message.id === undefined ? '' : message.id).startsWith('local-')){
                intents.push({source:'message', requestId:message.request_id, payload:smartCanvasDataClone(message)});
            }
        }
    }
    return intents;
}

// #392: read-only defaults match app/services/agent_node_state.py::_ownership.
// Identifiers remain opaque; bool/string timestamps are not numeric timestamps.
function smartNodeOwnership(node){
    const agentId = typeof node?.agentNodeId === 'string' && node.agentNodeId.trim() ? node.agentNodeId : null;
    const isAgent = node?.createdBy === 'agent' && agentId !== null;
    const touched = node?.userTouchedAt;
    return {
        createdBy:isAgent ? 'agent' : 'user',
        agentNodeId:isAgent ? agentId : null,
        userTouchedAt:typeof touched === 'number' && Number.isFinite(touched) && touched >= 0 ? touched : null,
        promptEditedByUser:node?.promptEditedByUser === true,
    };
}

function smartNewNodeOwnership(node, creation={}){
    if(!smartCanvasDataObject(creation)) throw new TypeError('Node creation context must be an object');
    const {createdBy='user', agentNodeId=null} = creation;
    if(createdBy !== 'user' && createdBy !== 'agent') throw new TypeError('Invalid node creation source');
    if(createdBy === 'agent' && (typeof agentNodeId !== 'string' || !agentNodeId.trim())) throw new TypeError('Agent creation requires a nonblank Agent node ID');
    return {
        ...smartCanvasDataClone(node || {}),
        createdBy,
        agentNodeId:createdBy === 'agent' ? agentNodeId : null,
        userTouchedAt:null,
        promptEditedByUser:false,
        created_at:Date.now(),
    };
}

// Explicit caller seam only: never called implicitly by save/render/clone.
// `at` is epoch milliseconds (Date.now), consistent with browser created_at.
function smartHumanEditedNode(before, after, {prompt=false, at}={}){
    const result = smartCanvasDataClone(after || {});
    const ownershipKeys = ['createdBy', 'agentNodeId', 'userTouchedAt', 'promptEditedByUser'];
    ownershipKeys.forEach(key => {
        if(Object.prototype.hasOwnProperty.call(before || {}, key)) result[key] = smartCanvasDataClone(before[key]);
        else delete result[key];
    });
    if(smartCanvasDataEqual(smartHumanEditContent(before), smartHumanEditContent(after))) return result;
    const timestamp = at === undefined ? Date.now() : at;
    if(typeof timestamp !== 'number' || !Number.isFinite(timestamp) || timestamp < 0) throw new TypeError('Human edit timestamp must be nonnegative epoch milliseconds');
    result.userTouchedAt = timestamp;
    if(prompt && !smartCanvasDataEqual(smartHumanEditContent(before, {prompt:true}), smartHumanEditContent(after, {prompt:true}))) result.promptEditedByUser = true;
    return result;
}

// Default durable comparison shared with the phase 2a helper. An injected
// storage projection is already durable: exclude ownership, not its other keys.
function smartHumanEditContent(node, {transient=true, prompt=false}={}){
    const ownershipKeys = ['createdBy', 'agentNodeId', 'userTouchedAt', 'promptEditedByUser'];
    const transientKeys = ['running', 'pending', 'queued', 'pendingTasks', 'runStartedAt', 'runFinishedAt', 'runElapsedMs', 'runTimerHidden', '_runMetaTargetId', 'conversationSending', 'agentPlanning', 'agentExecuting'];
    const promptKeys = ['text', 'prompt', 'promptDraftHtml', 'promptDraftText', 'llmSystemPrompt', 'llmInstruction', 'variablePrompt', 'variablePrompts', 'promptSeparator', 'promptSplitEnabled', 'llmSystemEnabled'];
    const clean = Object.fromEntries(Object.keys(node || {}).filter(key => !ownershipKeys.includes(key)
        && (!transient || !transientKeys.includes(key)) && (!prompt || promptKeys.includes(key))).map(key => [key, node[key]]));
    if(transient){
        const mediaContent = item => smartCanvasDataObject(item)
            ? Object.fromEntries(Object.keys(item).filter(key => !['_naturalSizeLoading', 'layout_w', 'layout_h'].includes(key)).map(key => [key, item[key]])) : item;
        if(Array.isArray(clean.images)) clean.images = clean.images.map(mediaContent);
        if(clean.inputImage) clean.inputImage = mediaContent(clean.inputImage);
    }
    return clean;
}

// Explicit action scope, not a canvas-wide diff. No pending/save/undo side effects.
// `fields` lists top-level persisted node fields, AFTER the injected node projection.
function smartHumanEditFields(node, fields){
    const content = smartHumanEditContent(node, {transient:false});
    return fields === undefined ? content : Object.fromEntries(fields
        .filter(key => Object.prototype.hasOwnProperty.call(content, key)).map(key => [key, content[key]]));
}
// The caller must inject its actual storage projector; guessing here would
// stamp UI caches (for example _leBusy) that never reach durable storage.
function beginSmartHumanEdit(nodes, {prompt=false, at, fields, project}={}){
    if(fields !== undefined && (!Array.isArray(fields) || fields.some(key => typeof key !== 'string' || !key))) throw new TypeError('Human edit fields must be node field names');
    if(typeof project !== 'function') throw new TypeError('Human edit projection must be a function');
    return {targets:nodes.map(node => ({id:node.id, before:smartCanvasDataClone(smartHumanEditFields(project(node), fields))})), prompt:prompt === true, at, fields:smartCanvasDataClone(fields), project};
}
function finishSmartHumanEdit(action, liveNodes){
    const edits = [];
    for(const target of action.targets){
        const node = liveNodes.find(item => item.id === target.id);
        if(!node) continue;
        const after = smartHumanEditFields(action.project(node), action.fields);
        if(smartCanvasDataEqual(target.before, after)) continue;
        const prompt = action.prompt && !smartCanvasDataEqual(smartHumanEditContent(target.before, {prompt:true, transient:false}), smartHumanEditContent(after, {prompt:true, transient:false}));
        edits.push({node, prompt});
    }
    if(!edits.length) return false;
    const timestamp = action.at === undefined ? Date.now() : action.at;
    if(typeof timestamp !== 'number' || !Number.isFinite(timestamp) || timestamp < 0) throw new TypeError('Human edit timestamp must be nonnegative epoch milliseconds');
    edits.forEach(({node, prompt}) => {
        node.userTouchedAt = timestamp;
        if(prompt) node.promptEditedByUser = true;
    });
    return true;
}

// #392: pure action deltas. Paths use [collection, {id}, ...fieldNames],
// or {edge:[source,target,sourcePort,targetPort]} for legacy ID-less edges.
// Never array offsets. All other arrays are indivisible value leaves.
function smartCanvasDataClone(value){
    if(Array.isArray(value)) return value.map(smartCanvasDataClone);
    if(value && typeof value === 'object'){
        return Object.fromEntries(Object.keys(value).map(key => [key, smartCanvasDataClone(value[key])]));
    }
    return value;
}
function smartCanvasDataObject(value){
    return value !== null && typeof value === 'object' && !Array.isArray(value);
}
function smartCanvasDataEqual(left, right){
    if(Object.is(left, right)) return true;
    if(Array.isArray(left) !== Array.isArray(right)) return false;
    if(!left || !right || typeof left !== 'object' || typeof right !== 'object') return false;
    const keys = Object.keys(left);
    return keys.length === Object.keys(right).length && keys.every(key =>
        Object.prototype.hasOwnProperty.call(right, key) && smartCanvasDataEqual(left[key], right[key]));
}
function smartCanvasEntitySelector(entity, legacy=false){
    if(!legacy && entity.id !== undefined && entity.id !== null && entity.id !== '') return {id:entity.id};
    return {edge:[
        entity.from ?? entity.source ?? entity.fromNode ?? entity.sourceNodeId ?? '',
        entity.to ?? entity.target ?? entity.toNode ?? entity.targetNodeId ?? '',
        entity.fromPort ?? entity.sourcePort ?? '',
        entity.toPort ?? entity.targetPort ?? '',
    ]};
}
function canvasUndoContents(snapshot){
    return {nodes:snapshot.nodes, connections:snapshot.connections || [], annotations:snapshot.annotations || []};
}
function smartCanvasActionDelta(beforeCanvas, afterCanvas){
    const changes = [];
    function leaf(before, after, path, beforePresent, afterPresent){
        const change = {path, beforePresent, afterPresent};
        if(beforePresent) change.before = smartCanvasDataClone(before);
        if(afterPresent) change.after = smartCanvasDataClone(after);
        changes.push(change);
    }
    function visit(before, after, path, beforePresent, afterPresent){
        if(beforePresent === afterPresent && smartCanvasDataEqual(before, after)) return;
        const entityPresenceChange = path.length === 2 && (path[0] === 'nodes' || path[0] === 'connections') && (!beforePresent || !afterPresent);
        const oldObject = beforePresent && smartCanvasDataObject(before);
        const newObject = afterPresent && smartCanvasDataObject(after);
        if(!entityPresenceChange && (oldObject || newObject)){
            // Empty-object presence markers keep missing/null distinct, while
            // every nested array still reaches the injected collection resolver.
            if(!oldObject) leaf(before, {}, path, beforePresent, true);
            const oldFields = oldObject ? before : {};
            const newFields = newObject ? after : {};
            const keys = new Set([...Object.keys(oldFields), ...Object.keys(newFields)]);
            keys.forEach(key => visit(oldFields[key], newFields[key], [...path, key],
                Object.prototype.hasOwnProperty.call(oldFields, key), Object.prototype.hasOwnProperty.call(newFields, key)));
            if(!newObject) leaf({}, after, path, true, afterPresent);
            return;
        }
        leaf(before, after, path, beforePresent, afterPresent);
    }
    const before = beforeCanvas || {};
    const after = afterCanvas || {};
    const keys = new Set([...Object.keys(before), ...Object.keys(after)]);
    keys.forEach(key => {
        if((key === 'nodes' || key === 'connections') && (Array.isArray(before[key]) || Array.isArray(after[key]))){
            const beforeArray = Array.isArray(before[key]);
            const afterArray = Array.isArray(after[key]);
            // Container markers contain only []; entities remain separate ID
            // operations, even on the first action of an empty legacy canvas.
            if(!beforeArray) visit(before[key], [], [key], Object.prototype.hasOwnProperty.call(before, key), true);
            const index = items => {
                const mapped = new Map();
                for(const item of items){
                    const identity = smartCanvasDataObject(item) ? JSON.stringify(smartCanvasEntitySelector(item)) : '';
                    if(!identity || (key === 'nodes' && !Object.prototype.hasOwnProperty.call(JSON.parse(identity), 'id')) || mapped.has(identity)){
                        const error = new Error('Canvas entity identity is missing or ambiguous; no action was recorded.');
                        error.name = 'CanvasCollectionConflict';
                        throw error;
                    }
                    mapped.set(identity, item);
                }
                return mapped;
            };
            const oldItems = index(beforeArray ? before[key] : []);
            const newItems = index(afterArray ? after[key] : []);
            new Set([...oldItems.keys(), ...newItems.keys()]).forEach(identity => {
                visit(oldItems.get(identity), newItems.get(identity), [key, JSON.parse(identity)], oldItems.has(identity), newItems.has(identity));
            });
            if(!afterArray) visit([], after[key], [key], true, Object.prototype.hasOwnProperty.call(after, key));
        } else {
            visit(before[key], after[key], [key], Object.prototype.hasOwnProperty.call(before, key), Object.prototype.hasOwnProperty.call(after, key));
        }
    });
    return {version:1, changes};
}
function applySmartCanvasDelta(sourceCanvas, delta, {direction='forward', mergeValue, remoteCanvas}={}){
    const result = smartCanvasDataClone(sourceCanvas || {});
    const conflicts = [];
    // One lookup per collection, not a full entity scan for each field. Sets
    // retain ambiguity; the endpoint index includes subsequently assigned IDs.
    const entityIndexes = new Map();
    const remoteEntityIndexes = new Map();
    const identityFields = new Set(['id', 'from', 'source', 'fromNode', 'sourceNodeId', 'to', 'target', 'toNode', 'targetNodeId', 'fromPort', 'sourcePort', 'toPort', 'targetPort']);
    function updateIndex(index, item, add){
        for(const [map, selector] of [[index.primary, smartCanvasEntitySelector(item)], [index.legacy, smartCanvasEntitySelector(item, true)]]){
            const identity = JSON.stringify(selector);
            if(add){
                if(!map.has(identity)) map.set(identity, new Set());
                map.get(identity).add(item);
            } else {
                const matches = map.get(identity);
                matches?.delete(item);
                if(!matches?.size) map.delete(identity);
            }
        }
    }
    function indexFor(collection, remote=false){
        const source = (remote ? remoteCanvas : result)?.[collection];
        const indexes = remote ? remoteEntityIndexes : entityIndexes;
        let index = indexes.get(collection);
        if(index && index.source === source) return index;
        index = {source, items:Array.isArray(source) ? source : [], primary:new Map(), legacy:new Map()};
        index.items.forEach(item => updateIndex(index, item, true));
        indexes.set(collection, index);
        return index;
    }
    const orderedChanges = direction === 'backward' ? [...delta.changes].reverse() : delta.changes;
    changes: for(const change of orderedChanges){
        const present = direction === 'backward' ? change.beforePresent : change.afterPresent;
        const value = direction === 'backward' ? change.before : change.after;
        const path = change.path;
        let target = result;
        let offset = 0;
        let entityIndex = null;
        let entity = null;
        if(path.length === 1 && (path[0] === 'nodes' || path[0] === 'connections')){
            if(present && Array.isArray(value) && Array.isArray(result[path[0]])) continue;
            if((!present || !Array.isArray(value)) && Array.isArray(result[path[0]]) && result[path[0]].length){
                conflicts.push({name:'CanvasCollectionConflict', path:smartCanvasDataClone(path), message:'Restoring collection presence would remove unrelated remote entities.'});
                continue;
            }
        }
        if((path[0] === 'nodes' || path[0] === 'connections') && smartCanvasDataObject(path[1])){
            entityIndex = indexFor(path[0]);
            const items = entityIndex.items;
            const identity = JSON.stringify(path[1]);
            // ID-less legacy intent may meet a subsequently assigned server ID.
            // Endpoint fallback is allowed only if it still has a unique match.
            const matches = (path[1].edge ? entityIndex.legacy : entityIndex.primary).get(identity);
            if(matches?.size > 1){
                conflicts.push({name:'CanvasCollectionConflict', path:smartCanvasDataClone(path), message:'Remote entity identity is ambiguous; action remains pending.'});
                continue;
            }
            entity = matches?.values().next().value;
            if(path.length === 2){
                let restored = value;
                if(present && typeof mergeValue === 'function'){
                    const remoteIndex = indexFor(path[0], true);
                    const remoteMatches = (path[1].edge ? remoteIndex.legacy : remoteIndex.primary).get(identity);
                    if(remoteMatches?.size > 1){
                        conflicts.push({name:'CanvasCollectionConflict', path:smartCanvasDataClone(path), message:'Remote restoration identity is ambiguous; action remains pending.'});
                        continue;
                    }
                    const remote = remoteMatches?.values().next().value || entity;
                    if(remote) restored = mergeValue(direction === 'backward' ? change.after : change.before, value, remote);
                }
                if(present && !Array.isArray(result[path[0]])){
                    result[path[0]] = items;
                    entityIndex.source = items;
                }
                if(entity){
                    updateIndex(entityIndex, entity, false);
                    const position = items.indexOf(entity);
                    if(!present) items.splice(position, 1);
                    else {
                        items[position] = smartCanvasDataClone(restored);
                        updateIndex(entityIndex, items[position], true);
                    }
                } else if(present){
                    const added = smartCanvasDataClone(restored);
                    items.push(added);
                    updateIndex(entityIndex, added, true);
                }
                continue;
            }
            if(!entity){
                conflicts.push({name:'CanvasEntityMissing', path:smartCanvasDataClone(path), message:'Remote entity was deleted; field intent remains pending.'});
                continue;
            }
            target = entity;
            offset = 2;
        }
        for(let i = offset; i < path.length - 1; i++){
            if(!smartCanvasDataObject(target)){
                if(!present) continue changes; // A child under null/false is already absent.
                conflicts.push({name:'CanvasPathConflict', path:smartCanvasDataClone(path), message:'Remote parent is no longer an object; field intent remains pending.'});
                continue changes;
            }
            const key = path[i];
            if(!Object.prototype.hasOwnProperty.call(target, key)){
                if(!present) continue changes;
                Object.defineProperty(target, key, {value:{}, enumerable:true, writable:true, configurable:true});
            }
            target = target[key];
        }
        if(!smartCanvasDataObject(target)){
            if(!present) continue;
            conflicts.push({name:'CanvasPathConflict', path:smartCanvasDataClone(path), message:'Remote parent is no longer an object; field intent remains pending.'});
            continue;
        }
        const key = path[path.length - 1];
        const base = direction === 'backward' ? change.after : change.before;
        if(present && smartCanvasDataObject(value) && !Object.keys(value).length && smartCanvasDataObject(target[key])) continue;
        // Object presence markers run after their children on removal. Only an
        // empty remainder may restore missing/null/false; remote siblings win.
        if((!present || !smartCanvasDataObject(value)) && smartCanvasDataObject(base)
            && smartCanvasDataObject(target[key]) && Object.keys(target[key]).length) continue;
        const removingArray = Array.isArray(base) && (!present || !Array.isArray(value)) && Array.isArray(target[key]);
        const arrayValue = removingArray ? [] : value;
        let next = value;
        if((removingArray || (present && Array.isArray(value))) && !(path.length === 1 && (key === 'nodes' || key === 'connections'))){
            if(typeof mergeValue === 'function'){
                try {
                    next = mergeValue(smartCanvasDataClone(base), smartCanvasDataClone(arrayValue), smartCanvasDataClone(target[key]), key);
                } catch(error){
                    if(error?.name !== 'CanvasCollectionConflict') throw error;
                    conflicts.push({name:error.name, path:smartCanvasDataClone(path), message:String(error.message || 'Collection identity is ambiguous.')});
                    continue;
                }
            } else if(!smartCanvasDataEqual(target[key], base) && !smartCanvasDataEqual(target[key], arrayValue)){
                conflicts.push({name:'CanvasCollectionConflict', path:smartCanvasDataClone(path), message:'Concurrent collection edit requires an injected mergeValue resolver.'});
                continue;
            }
        }
        const keepRemoteMembers = removingArray && Array.isArray(next) && next.length > 0;
        if(removingArray && !keepRemoteMembers) next = value;
        const reindex = entityIndex && path.length === 3 && identityFields.has(key);
        if(reindex) updateIndex(entityIndex, entity, false);
        if(present || keepRemoteMembers) Object.defineProperty(target, key, {value:smartCanvasDataClone(next), enumerable:true, writable:true, configurable:true});
        else delete target[key];
        if(reindex) updateIndex(entityIndex, entity, true);
        if(path.length === 1) entityIndexes.delete(key);
    }
    return {canvas:result, conflicts};
}

// Runtime-only, caller-owned journal: record adjacent action snapshots, NOT a
// server shadow comparison. A later compensating action must survive an old ack
// even when its after value happens to equal the old server shadow.
function createSmartCanvasPendingJournal({mergeValue}={}){
    let seq = 0;
    let pending = [];
    return {
        record(beforeCanvas, afterCanvas, {actionId}={}){
            const delta = smartCanvasActionDelta(beforeCanvas, afterCanvas);
            if(!delta.changes.length) return null;
            const entry = {seq:++seq, delta};
            if(actionId !== undefined) entry.actionId = smartCanvasDataClone(actionId);
            pending.push(entry);
            return smartCanvasDataClone(entry);
        },
        checkpoint(){ return {seq}; },
        acknowledge(token, deferred){
            if(!Number.isSafeInteger(token?.seq) || token.seq < 0) throw new TypeError('Invalid canvas journal checkpoint');
            pending = pending.filter(entry => entry.seq > token.seq);
            // Deferred edits precede any user input recorded while the safe subset was in flight.
            if(deferred?.changes.length) pending.unshift({seq:token.seq, delta:smartCanvasDataClone(deferred)});
        },
        restoreAcknowledged(writes){
            const restored = writes.filter(write => write.delta?.changes.length).map(({checkpoint, delta}) =>
                ({seq:checkpoint.seq, delta:smartCanvasDataClone(delta)}));
            pending = restored.concat(pending);
        },
        replay(serverCanvas){
            let replayed = smartCanvasDataClone(serverCanvas || {});
            const conflicts = [];
            for(const entry of pending){
                const applied = applySmartCanvasDelta(replayed, entry.delta, {mergeValue});
                replayed = applied.canvas;
                applied.conflicts.forEach(conflict => conflicts.push({...conflict, seq:entry.seq, actionId:smartCanvasDataClone(entry.actionId)}));
            }
            return {canvas:replayed, conflicts};
        },
        rewriteDeltas(rewrite, {afterSeq=0}={}){
            // Import is an identity reconciliation, not a new user action.
            // Publish only after every frozen delta has transformed safely.
            pending = pending.map(entry => entry.seq > afterSeq
                ? {...entry, delta:rewrite(smartCanvasDataClone(entry.delta))} : entry);
        },
        hasPending(){ return pending.length > 0; },
        entries(){ return smartCanvasDataClone(pending); },
    };
}

// #201 轨道 1（ADR 0020）：显式接口 window.canvasCore。
// 模块访问共享服务（smart-canvas.js 里被 >=2 个模块引用的顶层名字）统一走接口：
//     canvasCore.render()          // 而不是裸 render
//     canvasCore.shell             // 而不是裸 shell（值引用同样支持，不只是调用）
//     canvasCore.smartLoopContext  // let 绑定，读/写都落到原始绑定
// 收益不在引用处数（测量口径不变，见 tools/canvas_coupling_report.py），在可测性：
// 模块独立单测只需桩 canvasCore 一个对象，而不是 N 个独立外部名字
// （#194/#203 实测过的单测成本驱动因子）。
//
// 解析必须惰性：本文件先于 smart-canvas.js 加载（层守卫要求），而接口名字大多定义在
// smart-canvas.js 顶层，其中一部分是 let/const 词法绑定。在定义处直接引用它们会
// TDZ 报错或读到 undefined，所以所有解析都推迟到 canvasCore.NAME 被访问时（运行期，
// 全部脚本加载完成后）。
//
// 为什么用 new Function 而不是 window.NAME：顶层 function/var 在 window 上，但
// 顶层 let/const 只存在于全局词法环境（global declarative record），window.NAME
// 对它们是 undefined。new Function 构造的函数作用域链就是全局环境，两类绑定都能
// 按名解析到。缓存的是解析器（每次调用仍读绑定的当前值，重绑定的 let 不会读到
// 旧值），不是值本身。
window.canvasCore = (function () {
    const _resolvers = Object.create(null);
    function resolve(name) {
        let resolver = _resolvers[name];
        if (!resolver) {
            resolver = new Function("return " + name + ";");
            _resolvers[name] = resolver;
        }
        return resolver();
    }
    const IDENTIFIER = /^[A-Za-z_$][A-Za-z0-9_$]*$/;
    return new Proxy(Object.create(null), {
        get(_target, name) {
            // 只解析合法标识符；symbol/元属性探测一律返回 undefined。
            if (typeof name !== "string" || !IDENTIFIER.test(name)) return undefined;
            try {
                return resolve(name);
            } catch (_err) {
                // 名字不存在（拼错/已搬走）：返回 undefined 而不是抛 ReferenceError，
                // 行为与「读一个不存在的属性」一致，调用点该报的错在下一步调用时照报。
                return undefined;
            }
        },
        // canvasCore.NAME = v：写回原始全局绑定（如 smartLoopContext 是 let）。
        set(_target, name, value) {
            if (typeof name !== "string" || !IDENTIFIER.test(name)) return false;
            if (name in window) {
                window[name] = value;
                return true;
            }
            // let/const 绑定：new Function 的赋值落在全局词法环境（与裸赋值同语义）。
            // const 会抛 TypeError，与裸赋值行为一致，故不吞错。
            new Function("value", "return (" + name + " = value);")(value);
            return true;
        },
    });
})();
