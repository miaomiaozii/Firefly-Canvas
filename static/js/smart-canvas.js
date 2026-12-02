console.log("smart-canvas.js loading...");
// #252 IME 守卫：中文输入法组词期间的回车（isComposing / keyCode 229）是“确认候选词”，
// 不是提交/确认键。所有文本输入框的 Enter 分支必须套此守卫（抄 ComfyArt keys.ts isEnter）。
function imeComposing(event){ return Boolean(event && (event.isComposing || event.keyCode === 229)); }
const canvasId = params.get('id') || '';
const sourceProjectId = params.get('project') || '';
window.canvasId = canvasId;
const shell = document.getElementById('shell');
// Canvas navigation moves the world transform; a native focus scroll must never move the shell.
shell.addEventListener('scroll', () => {
    if(shell.scrollLeft || shell.scrollTop) shell.scrollTo(0, 0);
});
const world = document.getElementById('world');
// World elements keep their DOM when panned out of view, but must leave the native Tab order.
const canvasFocusObserver = typeof IntersectionObserver === 'function' ? new IntersectionObserver(entries => {
    for(const entry of entries) entry.target.inert = !entry.isIntersecting;
}, {root:shell}) : null;
const canvasObservedNodes = new Set();
canvasFocusObserver?.observe(composer);
function syncCanvasFocusableNodes(){
    if(!canvasFocusObserver) return;
    for(const el of canvasObservedNodes){
        if(world.contains(el)) continue;
        canvasFocusObserver.unobserve(el);
        canvasObservedNodes.delete(el);
    }
    for(const el of world.querySelectorAll('.image-node')){
        if(canvasObservedNodes.has(el)) continue;
        canvasObservedNodes.add(el);
        canvasFocusObserver.observe(el);
    }
}
const createMenu = document.getElementById('createMenu');
const canvasEmptyState = document.getElementById('canvasEmptyState');
const canvasEmptyCreate = document.getElementById('canvasEmptyCreate');
const canvasEmptyImport = document.getElementById('canvasEmptyImport');
const smartSaveButton = document.getElementById('smartSaveButton');
const promptInput = document.getElementById('promptInput');
const mentionPicker = document.getElementById('mentionPicker');
const mentionPreview = document.getElementById('mentionPreview');
const engineSelect = document.getElementById('engineSelect');
const dynamicParams = document.getElementById('dynamicParams');
const fileInput = document.getElementById('fileInput');
const apiKindToggle = document.getElementById('apiKindToggle');
const inputThumbsRow = document.getElementById('inputThumbsRow');
const promptFlowContext = document.getElementById('promptFlowContext');
const SMART_UPLOAD_MAX = 20;
const SMART_ONLINE_ENGINES = new Set(['api','volcengine']);
function normalizeSmartOnlineEngine(value){ return SMART_ONLINE_ENGINES.has(value) ? value : 'api'; }
const inputPromptPreview = document.getElementById('inputPromptPreview');
const minimap = document.getElementById('minimap');
const minimapContent = document.getElementById('minimapContent');
const smartArrangeBtn = document.getElementById('smartArrangeBtn');
const smartTitle = document.getElementById('smartTitle');
let smartTitleText = document.getElementById('smartTitleText');
const smartTitleEdit = document.getElementById('smartTitleEdit');
function setSmartTitleText(text){
    const label = String(text || '').trim() || tr('smart.title');
    if(smartTitleText) smartTitleText.textContent = label;
    return label;
}
let smartTitleEditing = false;
function openSmartTitleEdit(){
    if(smartTitleEditing || !smartTitle || !smartTitleText) return;
    smartTitleEditing = true;
    const current = String(canvas?.title || '').trim() || tr('smart.title');
    const input = document.createElement('input');
    input.id = 'smartTitleInput';
    input.type = 'text';
    input.value = current;
    input.maxLength = 60;
    input.setAttribute('aria-label', tr('smart.title'));
    smartTitleText.replaceWith(input);
    const finish = (save) => {
        if(!smartTitleEditing) return;
        smartTitleEditing = false;
        const next = document.createElement('span');
        next.id = 'smartTitleText';
        next.className = 'smart-title-text';
        // The project name is document data, not a translatable placeholder.
        input.replaceWith(next);
        // 更新全局引用：否则第二次重命名时 replaceWith 作用于已脱离文档的旧节点，输入框永远无法打开
        smartTitleText = next;
        if(save){
            const value = input.value.trim();
            if(value && canvas && value !== canvas.title){
                canvas.title = value;
                setSmartTitleText(value);
                document.title = `${tr('common.productName')} · ${value}`;
                scheduleSave();
            } else if(value){
                setSmartTitleText(value);
            }
        } else {
            setSmartTitleText(canvas?.title);
        }
    };
    input.addEventListener('keydown', event => {
        if(event.key === 'Enter' && !imeComposing(event)){ event.preventDefault(); finish(true); }
        else if(event.key === 'Escape'){ event.preventDefault(); finish(false); }
    });
    input.addEventListener('blur', () => finish(true));
    input.addEventListener('pointerdown', event => event.stopPropagation());
    input.addEventListener('mousedown', event => event.stopPropagation());
    input.addEventListener('keydown', event => event.stopPropagation());
    requestAnimationFrame(() => { input.focus({preventScroll:true}); input.select(); });
}
function setupSmartTitleEdit(){
    smartTitleEdit?.addEventListener('click', event => { event.preventDefault(); event.stopPropagation(); openSmartTitleEdit(); });
    smartTitleEdit?.addEventListener('pointerdown', event => event.stopPropagation());
    smartTitleEdit?.addEventListener('mousedown', event => event.stopPropagation());
    smartTitle?.addEventListener('click', event => { if(!event.target.closest?.('#smartTitleEdit')) openSmartTitleEdit(); });
    smartTitle?.addEventListener('dblclick', event => { event.preventDefault(); openSmartTitleEdit(); });
}
let smartProjectMediaTrashRefreshVersion = 0;
const smartShortcutModal = document.getElementById('smartShortcutModal');
const smartSettingsLink = document.getElementById('smartSettingsLink');
const smartSettingsModal = document.getElementById('smartSettingsModal');
const smartSettingsFrame = document.getElementById('smartSettingsFrame');
const smartSettingsClose = document.getElementById('smartSettingsClose');
let smartSettingsLastFocus = null;
let releaseSmartSettingsEscape = () => {}; // #249：Escape 栈登记释放（openSmartSettings push，closeSmartSettings release）
const selectionBox = document.getElementById('selectionBox');
const assetToggle = document.getElementById('assetToggle');
const assetPanel = document.getElementById('assetPanel');
const assetCloseBtn = document.getElementById('assetCloseBtn');
const assetLibrarySelect = document.getElementById('assetLibrarySelect');
const assetCategorySelect = document.getElementById('assetCategorySelect');
const assetGrid = document.getElementById('assetGrid');
const assetDropZone = document.getElementById('assetDropZone');
const assetImageControls = document.getElementById('assetImageControls');
const assetAddCategoryBtn = document.getElementById('assetAddCategoryBtn');
const assetRenameCategoryBtn = document.getElementById('assetRenameCategoryBtn');
const assetDialogBackdrop = document.getElementById('assetDialogBackdrop');
const assetDialogTitle = document.getElementById('assetDialogTitle');
const assetDialogInput = document.getElementById('assetDialogInput');
const assetDialogCancel = document.getElementById('assetDialogCancel');
const assetDialogOk = document.getElementById('assetDialogOk');
const assetHoverPreview = document.getElementById('assetHoverPreview');
const promptPresetPanel = document.getElementById('promptPresetPanel');
const promptPresetClose = document.getElementById('promptPresetClose');
const promptPresetStatus = document.getElementById('promptPresetStatus');
const promptPresetSelect = document.getElementById('promptPresetSelect');
const promptPresetName = document.getElementById('promptPresetName');
const promptPresetText = document.getElementById('promptPresetText');
const promptPresetApply = document.getElementById('promptPresetApply');
const promptPresetDelete = document.getElementById('promptPresetDelete');
const promptPresetNew = document.getElementById('promptPresetNew');
const promptPresetSave = document.getElementById('promptPresetSave');
const promptTemplatePanel = document.getElementById('promptTemplatePanel');
const promptTemplateClose = document.getElementById('promptTemplateClose');
const promptTemplateSearch = document.getElementById('promptTemplateSearch');
const promptTemplateLibrarySelect = document.getElementById('promptTemplateLibrarySelect');
const promptTemplateCats = document.getElementById('promptTemplateCats');
const promptTemplateBody = document.getElementById('promptTemplateBody');
const composerTemplateBtn = document.getElementById('composerTemplateBtn');
const composerExpandBtn = document.getElementById('composerExpandBtn');
const composerFlowBtn = document.getElementById('composerFlowBtn');
const longContentReader = document.getElementById('longContentReader');
const longContentReaderTitle = document.getElementById('longContentReaderTitle');
const longContentReaderBody = document.getElementById('longContentReaderBody');
const longContentReaderClose = document.getElementById('longContentReaderClose');
let minimapViewport = document.getElementById('minimapViewport');
let canvasUsesConnections = true;
let dragState = null;
let composerDragSettleTimer = 0;
let selectionState = null;
let isRKeyDown = false;
let selectionJustFinished = false;
let resizeState = null;
let llmInstructionResizeState = null;
let promptSplitResizeState = null;
let thumbDragState = null;
let uploadTargetId = '';
let pendingGroupUploadPoint = null;
let mentionRange = null;
let mentionAnchorEl = null;
let promptCompositionActive = false;
const composerPromptView = {
    mode:'manual',
    returnMode:'manual',
    nodeId:'',
    manualHeight:84,
    autosizeDisabled:false, // #339：本会话用户手动拖过高度 → 手动值优先，停用自适应
    expandedHeight:84,
    expandedExtra:0,
    scrollTop:0,
    restoreFlowScroll:false,
    applyingScrollRestore:false,
    expandedByNode:new Map() // 按节点 ID 保存展开状态，取消选择后重新选择同一节点时恢复
};
const promptNodeFlowView = {
    mode:'idle',
    nodeId:'',
    element:null,
    textarea:null,
    trigger:null,
    scrollTop:0,
    selection:null,
    compositionActive:false
};
const longContentSession = {
    mode:'idle',
    kind:'',
    trigger:null,
    triggerIdentity:null
};
let mentionInsertMode = 'token';
let panState = null;
let didPan = false;
let portDragState = null;
const DEBOUNCED_SAVE_MS = 3000;
let debouncedSaveTimer = null;
let contentDirty = false;
let persistedDurableSnapshot = null;
// Empty-canvas guard (H39 incident): true only after loadCanvas has successfully
// populated the canvas from the server. Until then an empty local node set is
// dangerous (a failed load looks identical to "user deleted everything") and
// must neither autosave an empty state nor claim force_empty on the server.
let canvasLoadReady = false;
// Conversation polling can receive responses out of order. Keep an explicit
// accepted watermark independent of the snapshot shape so a stale response
// cannot become authoritative even if another reload temporarily regresses
// the in-memory canvas revision.
let conversationCanvasLastAcceptedRevision = 0;
const projectMediaImportCache = new Map();
const conversationTaskPolls = new Map();
let activeProjectMediaImports = 0;
const projectMediaImportWaiters = [];
// model_specs.json is the authoritative registry of adapted models + their
// parameter options. Loaded via /api/model-specs; drives model lists & params.
let modelSpecs = {chat_models:{}, image_models:{}, video_models:{}, chat_model_ids:[], image_model_ids:[], video_model_ids:[], schema_version:null, last_updated:null};
let assetLibrary = {categories:[]};
let assetLibraryOpen = false;
let activeAssetCategoryId = '';
let activeAssetLibraryId = '';
let assetLibrarySelectionTouched = false;
const LOCAL_ASSET_LIBRARY_ID = '__local_assets__';
const PROJECT_ASSET_LIBRARY_ID = '__project_media__';
let localAssetLibrary = {items:[], tree:null};
let activeLocalAssetFolderId = '__root__';
let mentionSource = 'input';
let mentionAssetCategoryId = '';
let assetLibraryUpdatedAt = 0;
let assetLibraryRefreshTimer = null;
let activeAssetSmartClassId = '';
const ASSET_SMART_CATEGORY_PREFIX = '__smart_class__::';
const PROMPT_PRESETS_KEY = 'smart_canvas_prompt_presets_v1';
const PROMPT_TEMPLATE_GROUPS_KEY = 'smart_canvas_prompt_template_groups_v1';
const PROMPT_TEMPLATE_OVERRIDES_KEY = 'smart_canvas_prompt_template_overrides_v1';
let promptPresets = [];
let builtinPromptTemplates = [];
let promptLibraries = [];
let activePromptLibraryId = 'system';
let promptTemplateGroups = [];
let promptTemplateOverrides = {hiddenBuiltinIds:[], editedBuiltins:{}};
let promptTemplateCategory = 'all';
let promptTemplateSelectedId = '';
let promptTemplateEditing = false;
let promptTemplateGroupEditMode = false;
let promptPresetDeleteArmed = false;
let nodeClipboard = null;
let imageClickTimer = null;
let suppressImageClickUntil = 0;
let lastConfigRefreshAt = 0;
let smartMinimapState = null;
let smartEdgeRevealTimer = 0;
let smartEdgeRevealNodeId = '';
let smartEdgeRevealHiding = false;
let smartMinimapDrag = false;
let zoomPreviewState = null;
let runTimerInterval = null;
const smartCascadeRuns = new Map();
let smartLoopContext = null;
let smartRhRandomValues = {};
let lastImagePasteAt = 0;
let lastNodePasteAt = 0;
let suppressNodeClickUntil = 0;
let textSelectionGuard = null;
let conversationSelection = null;
let conversationSelectionCandidate = null;
let conversationExtractionReturnFocus = null;
// #146: 删除节点后媒体归档延迟到撤销窗口结束（用户不太可能再撤销时）才执行；
// 若用户在窗口内撤销，则取消待归档，避免撤销恢复的节点引用已归档资产 → 404。
function activeSmartCascadeCount(){ return smartCascadeRuns.size; }
function smartCascadeRunForLoop(loopId){ return loopId ? smartCascadeRuns.get(loopId) || null : null; }
function smartCascadeIsLoopRunning(loopId){ return Boolean(smartCascadeRunForLoop(loopId)); }
function smartCascadeAnyRunning(){ return activeSmartCascadeCount() > 0; }
let previewZoom = 1.0;
let previewPan = {x:0, y:0};
let previewComparePos = 50;
let viewport = {x:0, y:0, scale:1};
const smartAgentViewport = window.FireflyAgentViewport.create({
    getProjectId: () => canvasProjectGone ? '' : canvasId,
    getViewport: () => viewport,
    getNodes: () => canvasState.nodes,
    shell, world,
    applyViewport: next => { Object.assign(viewport, next); applyViewport(); },
});
const PROJECT_VIEWPORT_STORAGE_PREFIX = 'firefly_canvas_viewport_v1:';
function isProjectCanvasData(source=canvas){
    return source?.format === 'firefly-canvas-v1' || params.get('project_mode') === '1';
}
function projectViewportStorageKey(projectId=canvasId){
    return projectId ? `${PROJECT_VIEWPORT_STORAGE_PREFIX}${projectId}` : '';
}
function normalizeProjectViewport(value){
    const next = value && typeof value === 'object' ? value : {};
    const x = Number(next.x);
    const y = Number(next.y);
    const scale = Number(next.scale);
    return {
        x:Number.isFinite(x) ? x : 0,
        y:Number.isFinite(y) ? y : 0,
        scale:safeScale(Number.isFinite(scale) ? scale : 1),
    };
}
function loadProjectViewport(projectId=canvasId){
    const key = projectViewportStorageKey(projectId);
    if(!key) return {x:0, y:0, scale:1};
    try {
        return normalizeProjectViewport(JSON.parse(localStorage.getItem(key) || '{}'));
    } catch(error) {
        return {x:0, y:0, scale:1};
    }
}
function persistProjectViewport(){
    const key = projectViewportStorageKey();
    if(!key) return;
    try { localStorage.setItem(key, JSON.stringify(normalizeProjectViewport(viewport))); } catch(error) {
        // #348: 视口位置记忆是 best-effort（隐私模式/配额满）；失败只影响下次打开的初始视口。
        console.warn('[smart-canvas] 视口位置写入 localStorage 失败', error);
    }
}
const MS_GEN_MODELS = {
    custom: { label:tr('smart.custom'), modelId:'', acceptsImage:true }
};
const SIZE_MAP = {
    square: {'1k':'1024x1024','2k':'2048x2048','4k':'4096x4096'},
    portrait: {'1k':'1024x1536','2k':'1360x2048','4k':'2352x3520'},
    portrait43: {'1k':'1008x1344','2k':'1536x2048','4k':'2448x3264'},
    landscape43: {'1k':'1344x1008','2k':'2048x1536','4k':'3264x2448'},
    landscape: {'1k':'1536x1024','2k':'2048x1360','4k':'3520x2352'},
    story: {'1k':'720x1280','2k':'1152x2048','4k':'2160x3840'},
    wide: {'1k':'1280x720','2k':'2048x1152','4k':'3840x2160'},
    ultrawide: {'1k':'1280x544','2k':'2048x880','4k':'3840x1648'},
    ultratall: {'1k':'544x1280','2k':'880x2048','4k':'1648x3840'},
    portrait45: {'1k':'1152x1440','2k':'1600x2000','4k':'3072x3840'},
    landscape45: {'1k':'1440x1152','2k':'2000x1600','4k':'3840x3072'},
    portrait14: {'1k':'384x1536','2k':'512x2048','4k':'960x3840'},
    landscape14: {'1k':'1536x384','2k':'2048x512','4k':'3840x960'},
    landscape18: {'1k':'1536x192','2k':'2048x256','4k':'3840x480'},
    portrait18: {'1k':'192x1536','2k':'256x2048','4k':'480x3840'}
};
// 图片比例预设：[settings 键, 比例, i18n 标签键]。SIZE_MAP 必须覆盖每个键；
// 可用比例由服务商能力表 / model_specs.json 过滤（见 apiImageAllowedAspectRatios）。
const IMAGE_RATIO_PRESETS = [
    ['square','1:1','smart.sizeRatioSquare'],
    ['portrait','2:3','smart.sizeRatioPortrait'],
    ['landscape','3:2','smart.sizeRatioLandscape'],
    ['portrait43','3:4','smart.sizeRatioPortrait'],
    ['landscape43','4:3','smart.sizeRatioLandscape'],
    ['portrait45','4:5','smart.sizeRatioPortrait45'],
    ['landscape45','5:4','smart.sizeRatioLandscape45'],
    ['story','9:16','smart.sizeRatioStory'],
    ['wide','16:9','smart.sizeRatioWide'],
    ['ultrawide','21:9','smart.sizeRatioUltrawide'],
    ['ultratall','9:21','smart.sizeRatioUltratall'],
    ['portrait14','1:4','smart.sizeRatioPortrait14'],
    ['landscape14','4:1','smart.sizeRatioLandscape14'],
    ['portrait18','1:8','smart.sizeRatioPortrait18'],
    ['landscape18','8:1','smart.sizeRatioLandscape18'],
];
const RES_LONG_SIDE = { '1k':1536, '2k':2048, '4k':3840 };
const RES_PIXEL_LIMIT = { '1k':1572864, '2k':4194304, '4k':8294400 };
function copyTextWithCopyEvent(value){
    let handled = false;
    const onCopy = event => {
        event.preventDefault();
        event.clipboardData?.setData('text/plain', value);
        handled = true;
    };
    document.addEventListener('copy', onCopy);
    try {
        return document.execCommand('copy') && handled;
    } catch(_) {
        return false;
    } finally {
        document.removeEventListener('copy', onCopy);
    }
}
function copyTextWithTextarea(value){
    let ta = null;
    try {
        ta = document.createElement('textarea');
        ta.value = value;
        ta.setAttribute('readonly', '');
        ta.style.position = 'fixed';
        ta.style.left = '-9999px';
        ta.style.top = '0';
        ta.style.opacity = '0';
        document.body.appendChild(ta);
        ta.focus({preventScroll:true});
        ta.select();
        ta.setSelectionRange(0, ta.value.length);
        return document.execCommand('copy');
    } catch(_) {
        return false;
    } finally {
        ta?.remove();
    }
}
async function clipboardMatchesText(value){
    try {
        if(navigator.clipboard?.readText && window.isSecureContext){
            return (await navigator.clipboard.readText()) === value;
        }
    } catch(_) { /* #348: 剪贴板读取被拒/不可用——返回 null 表示「未验证」，调用方按未失败处理 */ }
    return null;
}
async function copyTextToClipboard(text){
    const value = String(text || '');
    if(!value) return false;
    if(copyTextWithCopyEvent(value) || copyTextWithTextarea(value)){
        const verified = await clipboardMatchesText(value);
        return verified !== false;
    }
    try {
        if(navigator.clipboard?.writeText && window.isSecureContext !== false){
            await navigator.clipboard.writeText(value);
            const verified = await clipboardMatchesText(value);
            return verified !== false;
        }
    } catch(_) { /* #348: 剪贴板写入失败——返回 false，由调用方（复制按钮）提示用户 */ }
    return false;
}
function syncIconButtonAccessibility(root=document){
    root?.querySelectorAll?.('button').forEach(button => {
        if(button.textContent.trim()) return;
        const title = String(button.getAttribute('title') || '').trim();
        const accessibleName = String(button.getAttribute('aria-label') || '').trim();
        if(title && !accessibleName) button.setAttribute('aria-label', title);
        else if(accessibleName && !title) button.title = accessibleName;
    });
}
function refreshIcons(root=document){
    syncIconButtonAccessibility(root);
}

// Lightweight XSS-safe markdown renderer for agent TUI messages
// Escapes HTML first, then renders markdown syntax.
// Supports: code blocks, inline code, bold, italic, links, unordered lists.
function smartPreviewImgHtml(itemOrUrl, size=512, attrs=''){
    const original = smartOriginalMediaUrl(itemOrUrl);
    const preview = smartMediaPreviewUrl(itemOrUrl, size);
    return `<img src="${escapeHtml(preview)}" data-preview-src="${escapeAttr(preview)}" data-original-src="${escapeAttr(original)}"${attrs ? ` ${attrs}` : ''}>`;
}
function loadSmartOriginalImageDimensions(url){
    const src = displayMediaUrl({url:smartOriginalMediaUrl(url)});
    if(!src || /^data:/i.test(src) || /^blob:/i.test(src)) return Promise.resolve(null);
    return new Promise(resolve => {
        const img = new Image();
        img.onload = () => resolve(img.naturalWidth && img.naturalHeight ? {w:img.naturalWidth, h:img.naturalHeight} : null);
        img.onerror = () => resolve(null);
        img.src = src;
    });
}
function smartVideoPlayerHtml(url, attrs=''){
    const original = smartOriginalMediaUrl(url);
    const safe = escapeHtml(displayMediaUrl({url:original}));
    return `<video src="${safe}" data-url="${escapeAttr(original)}" data-inline-video-active="1" controls autoplay playsinline preload="metadata" disablepictureinpicture controlslist="nodownload noplaybackrate noremoteplayback"${attrs ? ` ${attrs}` : ''}></video>`;
}
function smartActivateVideoPreview(target){
    const root = target?.closest?.('.media-video-card,.video-thumb,.image-wrap,.thumb-item') || target?.parentElement || null;
    const img = target?.matches?.('img[data-preview-kind="video"]') ? target : root?.querySelector?.('img[data-preview-kind="video"]');
    if(!img){
        const fallback = target?.matches?.('video[data-url]') ? target : root?.querySelector?.('video[data-url]');
        if(fallback){
            fallback.controls = true;
            fallback.muted = false;
            fallback.play?.().catch(error => { /* #348: play() 被策略/源拒绝——控件仍在，用户可手动重播 */ });
            return true;
        }
        return false;
    }
    const original = smartOriginalMediaUrl(img.dataset.originalSrc || img.dataset.url || img.getAttribute('src') || '');
    if(!original) return false;
    const itemEl = target?.closest?.('[data-image-index]') || root?.closest?.('[data-image-index]') || root;
    const nodeEl = target?.closest?.('.image-node') || root?.closest?.('.image-node');
    const node = canvasState.nodes.find(n => n.id === nodeEl?.dataset.id);
    const imageIndex = Number(itemEl?.dataset?.imageIndex ?? 0);
    const image = node?.images?.[imageIndex];
    if(image) image._inlineVideoActive = true;
    const tpl = document.createElement('template');
    tpl.innerHTML = smartVideoPlayerHtml(original);
    const video = tpl.content.firstElementChild;
    if(!video) return false;
    img.replaceWith(video);
    video.parentElement?.querySelector?.('.smart-video-play')?.style?.setProperty('display', 'none');
    video.addEventListener('ended', () => {
        if(image) image._inlineVideoActive = true;
        video.dataset.inlineVideoActive = '1';
    });
    video.play?.().catch(error => { /* #348: play() 被策略/源拒绝——控件仍在，用户可手动重播 */ });
    return true;
}
function isSmartPreviewImage(img){
    return img?.tagName?.toLowerCase?.() === 'img'
        && img.dataset?.previewSrc
        && img.dataset?.originalSrc
        && img.dataset.previewSrc !== img.dataset.originalSrc
        && img.getAttribute('src') !== img.dataset.originalSrc;
}
function bindSmartPreviewImageFallbacks(root=document){
    root.querySelectorAll?.('img[data-preview-src][data-original-src]:not([data-preview-fallback-bound])').forEach(img => {
        img.dataset.previewFallbackBound = '1';
        img.addEventListener('error', () => {
            const original = img.dataset.originalSrc || '';
            if(img.dataset.previewKind === 'video'){
                const tpl = document.createElement('template');
                tpl.innerHTML = smartVideoFallbackHtml(original, img.dataset.videoFallbackAttrs || '');
                img.replaceWith(tpl.content.firstElementChild);
                return;
            }
            if(original && img.getAttribute('src') !== original) img.src = original;
        });
    });
}
const SMART_SELECTED_HIGH_RES_DELAY = 320;
let smartSelectedHighResTimer = 0;
let smartSelectedHighResSeq = 0;
let smartSelectedHighResNodeIds = new Set();
const smartSelectedHighResLoaded = new Set();
const smartSelectedHighResLoading = new Map();
function preloadSmartSelectedHighRes(src){
    if(!src || smartSelectedHighResLoaded.has(src)) return Promise.resolve(true);
    if(smartSelectedHighResLoading.has(src)) return smartSelectedHighResLoading.get(src);
    const task = new Promise(resolve => {
        const img = new Image();
        img.decoding = 'async';
        img.onload = async () => {
            try { if(img.decode) await img.decode(); } catch(e) { /* #348: decode 失败不影响后续使用，图像已加载成功 */ }
            smartSelectedHighResLoaded.add(src);
            resolve(true);
        };
        img.onerror = () => resolve(false);
        img.src = src;
    }).finally(() => smartSelectedHighResLoading.delete(src));
    smartSelectedHighResLoading.set(src, task);
    return task;
}
function smartNodeElementsByIds(ids){
    const wanted = ids instanceof Set ? ids : new Set(ids || []);
    const elements = [];
    if(!wanted.size) return elements;
    world.querySelectorAll?.('.image-node').forEach(el => {
        const id = el.dataset?.id || '';
        if(wanted.has(id)) elements.push(el);
    });
    return elements;
}
function smartNodeElementsForHighResSync(root){
    if(root && root !== world) return [root];
    const ids = new Set([...smartSelectedHighResNodeIds, ...selectedNodeIds()]);
    return smartNodeElementsByIds(ids);
}
function syncSmartSelectedImageResolution(root=null){
    const selectedImages = [];
    smartNodeElementsForHighResSync(root).forEach(scope => {
        const nodeEl = scope?.classList?.contains('image-node') ? scope : scope?.closest?.('.image-node');
        const nodeId = nodeEl?.dataset?.id || '';
        const selectedNode = Boolean(nodeId && isNodeSelected(nodeId));
        scope.querySelectorAll?.('img[data-preview-src][data-original-src]').forEach(img => {
            if(img.dataset.previewKind === 'video') return;
            const preview = img.dataset.previewSrc || '';
            const original = img.dataset.originalSrc || '';
            if(!selectedNode){
                delete img.dataset.selectedHighResTarget;
                if(preview && img.getAttribute('src') !== preview) img.src = preview;
                return;
            }
            const target = displayMediaUrl({url:smartOriginalMediaUrl(original)});
            if(!target) return;
            img.dataset.selectedHighResTarget = target;
            if(smartSelectedHighResLoaded.has(target)){
                if(img.getAttribute('src') !== target) img.src = target;
                return;
            }
            if(preview && img.getAttribute('src') !== preview) img.src = preview;
            selectedImages.push({img, target});
        });
    });
    if(smartSelectedHighResTimer) clearTimeout(smartSelectedHighResTimer);
    const seq = ++smartSelectedHighResSeq;
    smartSelectedHighResNodeIds = new Set(selectedNodeIds());
    if(!selectedImages.length || smartImageEditorIsOpen()) return;
    smartSelectedHighResTimer = setTimeout(async () => {
        smartSelectedHighResTimer = 0;
        if(seq !== smartSelectedHighResSeq || smartImageEditorIsOpen()) return;
        await Promise.all(selectedImages.map(item => preloadSmartSelectedHighRes(item.target)));
        if(seq !== smartSelectedHighResSeq || smartImageEditorIsOpen()) return;
        selectedImages.forEach(({img, target}) => {
            if(!img.isConnected || img.dataset.selectedHighResTarget !== target) return;
            const nodeEl = img.closest('.image-node');
            if(!nodeEl?.dataset?.id || !isNodeSelected(nodeEl.dataset.id)) return;
            if(smartSelectedHighResLoaded.has(target) && img.getAttribute('src') !== target) img.src = target;
        });
    }, SMART_SELECTED_HIGH_RES_DELAY);
}
function settingsForStorage(source=settings, preserveImageSettings=false){
    const clean = cloneSmartSettings(source);
    if(!preserveImageSettings) clean.engine = normalizeSmartOnlineEngine(clean.engine);
    if(!preserveImageSettings || Array.isArray(clean.videoTempShLinks)){
        clean.videoTempShLinks = (clean.videoTempShLinks || []).filter(item => item?.manual === true);
    }
    return clean;
}
function hasApiImageRunSettings(node){
    return isSmartRunnableNode(node) && node.runSettings && node.runSettings.apiKind !== 'video'
        && isApiLikeEngine(normalizeSmartOnlineEngine(node.runSettings.engine));
}
function normalizeSmartVideoModeSettings(target, preferMultimodal=false){
    if(!target || typeof target !== 'object') return target;
    target.videoUseFrameRoles = Boolean(target.videoUseFrameRoles);
    if(preferMultimodal && !target.videoUseFrameRoles && target._videoMultimodalUserSet !== true) target.videoMultimodal = true;
    else target.videoMultimodal = Boolean(target.videoMultimodal);
    if(target.videoUseFrameRoles) target.videoMultimodal = false;
    return target;
}
function isApiLikeEngine(engine){
    return ['api', 'volcengine'].includes(String(engine || '').toLowerCase());
}
function isGptImageAutoSizeModel(model){
    const raw = String(model || '').trim().toLowerCase();
    const normalized = raw.replace(/[^a-z0-9]+/g, '-').replace(/^-+|-+$/g, '');
    const compact = raw.replace(/[^a-z0-9]+/g, '');
    return normalized === 'gpt-image-2'
        || normalized.startsWith('gpt-image-2-')
        || normalized.endsWith('-gpt-image-2')
        || normalized.includes('-gpt-image-2-')
        || compact === 'gptimage2'
        || compact.startsWith('gptimage2')
        || compact.endsWith('gptimage2');
}
function defaultSmartApiResolution(model){
    return isGptImageAutoSizeModel(model) ? '4k' : '1k';
}
async function withProjectMediaImportSlot(operation){
    // Three slow imports leave a slot for a new source, without consuming all six HTTP/1.1 connections.
    if(activeProjectMediaImports >= 4){
        await new Promise(resolve => projectMediaImportWaiters.push(resolve));
    } else {
        activeProjectMediaImports += 1;
    }
    try {
        return await operation();
    } finally {
        const next = projectMediaImportWaiters.shift();
        if(next) next();
        else activeProjectMediaImports -= 1;
    }
}
const PROJECT_MEDIA_CONTENT_ERRORS = new Set([
    '在线模型返回了不支持的图片格式',
    '在线模型返回的内容不是有效图片',
    '在线模型返回的视频为空',
    '在线模型返回的内容不是有效视频',
    '在线模型返回的内容不是有效视频或不支持的视频格式',
]);
function projectMediaImportError(reason, isLocalUpload){
    const uploadReason = isLocalUpload && (reason === '在线模型返回了不支持的图片格式'
        ? 'smart.uploadRejectedUnsupported' : reason === '在线模型返回的内容不是有效图片' ? 'smart.uploadRejectedInvalid' : '');
    const error = new Error(uploadReason ? tr(uploadReason) : reason);
    error.permanent = PROJECT_MEDIA_CONTENT_ERRORS.has(reason);
    return error;
}
async function importProjectMediaReference(item, attempt=null, batchDeadline=attempt?.batchDeadline){
    const projectId = canvas.project_id || canvas.project || canvasId;
    const locatorKeys = ['url','src','output','output_url','outputUrl','path','uri'];
    const sourceUrl = locatorKeys.map(key => item?.[key]).find(value => typeof value === 'string' && value.trim());
    if(item?.asset_id){
        const clean = {...item};
        locatorKeys.concat(['href','file','local_path','localPath','remote_url','remoteUrl','preview_url','previewUrl']).forEach(key => delete clean[key]);
        return clean;
    }
    if(!sourceUrl) return null;
    const projectMediaPrefix = `/api/project-library/${encodeURIComponent(projectId)}/media/`;
    let isLocalUpload = false;
    try {
        const parsed = new URL(sourceUrl, window.location.origin);
        isLocalUpload = parsed.origin === window.location.origin && /^(?:\/assets\/input\/|\/api\/storage-files\/upload\/)/.test(parsed.pathname);
        if(parsed.origin === window.location.origin && parsed.pathname.startsWith(projectMediaPrefix)){
            const assetId = decodeURIComponent(parsed.pathname.slice(projectMediaPrefix.length).split('/')[0] || '');
            if(assetId){
                const clean = {...item, asset_id:assetId};
                locatorKeys.concat(['href','file','local_path','localPath','remote_url','remoteUrl','preview_url','previewUrl']).forEach(key => delete clean[key]);
                return clean;
            }
        }
    } catch(_error) {
        // #348: 畸形或外部定位符仍由普通导入路径验证。
    }
    const itemKind = mediaKindForItem(item);
    const expectedKind = ['image','video','audio'].includes(itemKind) ? itemKind : '';
    const cacheKey = `${projectId}\n${expectedKind}\n${sourceUrl}`;
    let task = projectMediaImportCache.get(cacheKey);
    if(!task){
        const sourceLocator = item.originalRemoteUrl || item.originalLocalUrl || item.remote_url || item.remoteUrl || item.local_path || item.localPath || sourceUrl;
        task = withProjectMediaImportSlot(async () => {
            const endpoint = `/api/project-library/${encodeURIComponent(projectId)}/media/import`;
            // Save and Run have their own wait budgets. Neither can discard an accepted POST's delayed receipt.
            const deadline = Date.now() + 10 * 60 * 1000;
            const request = async (url, options={}, polling=false) => {
                const remaining = deadline - Date.now();
                const timeout = Math.max(1, polling ? Math.min(5000, remaining) : remaining);
                const response = await fetch(url, {...options, signal:AbortSignal.timeout(timeout)});
                if(!response.ok){
                    const reason = await responseErrorMessage(response, tr(polling ? 'smart.mediaImportStatusFailed' : 'smart.mediaArchiveFailed'));
                    // Re-reserve only when the server confirms that the old receipt no longer exists.
                    if(polling && response.status === 404 && reason === '媒体导入任务不存在' && attempt) delete attempt.taskId;
                    const error = projectMediaImportError(reason, isLocalUpload);
                    error.projectMediaSourceUnavailable = !polling && response.status === 400 &&
                        (reason === '媒体必须先成为本机输出或上传文件' || reason === '媒体预期类型不受支持');
                    throw error;
                }
                return response.json();
            };
            let taskId = attempt?.taskId;
            if(!taskId){
                const data = await request(endpoint, {
                    method:'POST', headers:{'Content-Type':'application/json'},
                    body:JSON.stringify({source_url:sourceUrl, source_locator:sourceLocator, name:item.name || item.filename || '', mime_type:item.mime || item.mime_type || '', expected_kind:expectedKind}),
                });
                if(data.media?.asset_id) return data.media;
                taskId = data.task?.id;
                if(!taskId) throw new Error(tr('smart.mediaImportBadResponse'));
                if(attempt) attempt.taskId = taskId;
            }
            if(!attempt) setProjectSaveState('importing', tr('smart.projectImporting'));
            let pollDelay = 100;
            while(Date.now() + pollDelay < deadline){
                await new Promise(resolve => setTimeout(resolve, pollDelay));
                pollDelay = Math.min(1500, Math.round(pollDelay * 1.5));
                const status = (await request(`${endpoint}/${encodeURIComponent(taskId)}`, {}, true)).task || {};
                if(status.status === 'completed' && status.media?.asset_id) return status.media;
                if(status.status === 'failed'){
                    // #543: retain the decoder diagnosis, but a failed storage attempt is recoverable.
                    if(attempt) delete attempt.taskId;
                    const error = projectMediaImportError(status.error || tr('smart.mediaArchiveFailed'), isLocalUpload);
                    error.projectMediaSourceUnavailable = true;
                    throw error;
                }
                if(attempt) return null;
            }
            if(attempt) return null;
            throw new Error(tr('smart.mediaArchiveTimeout'));
        }).then(media => {
            if(!media) projectMediaImportCache.delete(cacheKey);
            if(media && attempt?.referenceNotice){
                const notice = document.getElementById('toast');
                if(notice?.textContent === attempt.referenceNotice) notice.classList.remove('show');
                delete attempt.referenceNotice;
            }
            return media;
        }, error => {
            projectMediaImportCache.delete(cacheKey);
            throw error;
        });
        projectMediaImportCache.set(cacheKey, task);
    }
    let media, waitTimer;
    try {
        media = attempt && batchDeadline !== null ? await Promise.race([task, new Promise((_, reject) => {
            waitTimer = setTimeout(() => reject(Object.assign(new Error(tr('smart.mediaArchiveStillPending')), {projectMediaWaitExpired:true})),
                Math.max(1, batchDeadline - Date.now()));
        })]) : await task;
    } finally {
        clearTimeout(waitTimer);
    }
    if(!media) return null;
    if((canvas.project_id || canvas.project || canvasId) !== projectId) throw new Error(tr('smart.mediaArchiveFailed'));
    const catalogItem = {
        ...media,
        original_url:projectMediaUrl(media.asset_id),
        preview_url:(media.kind || mediaKindForItem(media)) === 'image' ? projectMediaPreviewUrl(media.asset_id) : ''
    };
    const existingIndex = (canvasState.projectMediaLibrary.items || []).findIndex(entry => entry.asset_id === media.asset_id);
    if(existingIndex >= 0) canvasState.projectMediaLibrary.items[existingIndex] = catalogItem;
    else canvasState.projectMediaLibrary.items = [catalogItem, ...(canvasState.projectMediaLibrary.items || [])];
    if(assetLibraryOpen && assetLibraryIsProject()) renderAssetLibrary();
    const clean = {...item, asset_id:media.asset_id, name:item.name || media.name, mime_type:item.mime_type || item.mime || media.mime_type};
    locatorKeys.concat(['href','file','local_path','localPath','remote_url','remoteUrl','preview_url','previewUrl']).forEach(key => delete clean[key]);
    return clean;
}
const PROJECT_MEDIA_FIELDS = new Set([
    'image','images','video','videos','audio','media','outputs','references','input_images',
    'refs','promptrefs','runpromptrefs','runinputrefs','inputimage'
]);
async function materializeProjectMediaReferences(value, importMedia=importProjectMediaReference, mediaContext=false){
    if(Array.isArray(value)) return Promise.all(value.map(item => materializeProjectMediaReferences(item, importMedia, mediaContext)));
    if(typeof value === 'string' && mediaContext) return (value.trim() && await importMedia({url:value})) || value;
    if(!value || typeof value !== 'object') return value;
    const imported = value.asset_id || mediaContext ? await importMedia(value) : null;
    if(imported) return imported;
    const clean = {};
    await Promise.all(Object.keys(value).map(async key => {
        // Preserve key order: the storage diff compares the encoded node against the server shadow.
        clean[key] = value[key];
        clean[key] = await materializeProjectMediaReferences(value[key], importMedia, PROJECT_MEDIA_FIELDS.has(key.toLowerCase()));
    }));
    return clean;
}
function canvasForStorage({preserveLegacyDockCollapsed=false, source=canvas}={}){
    const clean = JSON.parse(JSON.stringify(source || {}));
    if(isProjectCanvasData(clean)){
        // Composer defaults and viewport are application/global UI state. Core
        // project files contain only creative content and reopen metadata.
        delete clean.settings;
        delete clean.viewport;
    } else {
        // Classic canvases are retained for old-data compatibility and still
        // own their historical viewport/composer fields.
        clean.settings = settingsForStorage(canvasDefaultSmartSettings || initialSmartSettings);
        clean.viewport = {...viewport};
    }
    // 日志预览的临时节点（编辑器打开期间临时塞进 canvasState.nodes）绝不能被持久化，否则刷新后会留下幽灵节点。
    if(Array.isArray(clean.nodes)) clean.nodes = clean.nodes.filter(node => node.id !== SMART_LOG_PREVIEW_NODE_ID);
    (clean.nodes || []).forEach(node => {
        delete node._pendingHistoryId;
        // #407：只有加载时的差异基线保留旧值，保证下次增量保存能删除磁盘残留。
        // 正常保存始终剥离；这个选项不作用于 live node。
        if(!preserveLegacyDockCollapsed) delete node.dockCollapsed;
        if(Array.isArray(node.images)) node.images = node.images.map(mediaItemForStorage);
        if(node.runSettings) node.runSettings = settingsForStorage(node.runSettings, hasApiImageRunSettings(node));
        if(node.type === NODE_TYPE_CONVERSATION) delete node.conversationSending;
        if(node.type === NODE_TYPE_LOCAL_EDIT) delete node._leBusy;
    });
    clean.nodes = mediaReferencesForStorage(clean.nodes || []);
    clean.history = mediaReferencesForStorage((clean.history || []).filter(log => log?.status !== 'pending'));
    return clean;
}
// Explicit handler transactions use the same durable projection as saving. Never
// infer a human action from render/save/default normalization or a whole-canvas diff.
function beginSmartNodeHumanEdit(nodes, fields, prompt=false){
    return canvasCore.beginSmartHumanEdit(nodes.filter(Boolean), {fields, prompt,
        project:node => canvasForStorage({source:{...canvas, nodes:[node], history:[]}}).nodes[0] || {id:node.id}});
}
function finishSmartNodeHumanEdit(action){
    return canvasCore.finishSmartHumanEdit(action, canvasState.nodes);
}
function beginSmartNodeInputEdit(nodes, fields=[]){
    return canvasCore.beginSmartHumanEdit(nodes.filter(Boolean), {
        fields:[...fields,'inputNodeIds','localEditInputRoles','imageInput','showPrompt','w','h','incomingConnections'],
        project:node => ({...canvasForStorage({source:{...canvas, nodes:[node], history:[]}}).nodes[0],
            incomingConnections:canvas.connections.filter(conn => conn.to === node.id)})
    });
}
function apiErrorMessage(data, fallback=tr('chat.requestFailed')){
    if(!data) return fallback;
    if(typeof data === 'string') return data || fallback;
    const detail = data.detail ?? data.error ?? data.message;
    if(typeof detail === 'string') return detail || fallback;
    if(Array.isArray(detail)){
        const messages = detail.map(item => {
            if(typeof item === 'string') return item;
            const loc = Array.isArray(item?.loc) ? item.loc.filter(x => x !== 'body').join('.') : '';
            const msg = item?.msg || item?.message || JSON.stringify(item);
            return loc ? `${loc}: ${msg}` : msg;
        }).filter(Boolean);
        return messages.join('\n') || fallback;
    }
    if(detail && typeof detail === 'object') return detail.message || detail.msg || JSON.stringify(detail);
    try {
        return JSON.stringify(data);
    } catch(e) {
        return fallback;
    }
}
async function responseErrorMessage(response, fallback=tr('chat.requestFailed')){
    try {
        const data = await response.clone().json();
        return apiErrorMessage(data, fallback);
    } catch(e) {
        try {
            const text = await response.text();
            return text || fallback;
        } catch(_) {
            return fallback;
        }
    }
}
function clearSmartNodeTransientRunState(node, options={}){
    if(!node) return node;
    node.running = false;
    node.pending = 0;
    node.queued = false;
    delete node.pendingTasks;
    delete node._runMetaTargetId;
    if(options.clearRunHistory){
        delete node.runStartedAt;
        delete node.runFinishedAt;
        delete node.runElapsedMs;
        delete node.runTimerHidden;
    }
    return node;
}
const RECENT_SMART_SETTINGS_KEY = 'smart_canvas_recent_run_settings_v1';
const initialSmartSettings = cloneSmartSettings(settings);
let canvasDefaultSmartSettings = cloneSmartSettings(settings);
let recentSmartSettingsByMode = {};
function smartSettingsModeKey(source=settings){
    const engine = normalizeSmartOnlineEngine(source?.engine);
    if(engine === 'api') return `api:${source?.apiKind === 'video' ? 'video' : 'image'}`;
    if(engine === 'volcengine') return `volcengine:${source?.apiKind === 'video' ? 'video' : 'image'}`;
    if(engine === 'runninghub') return 'runninghub';
    return 'modelscope';
}
function loadRecentSmartSettings(){
    try {
        const data = JSON.parse(localStorage.getItem(RECENT_SMART_SETTINGS_KEY) || '{}');
        recentSmartSettingsByMode = data && typeof data === 'object' ? data : {};
    } catch(e) {
        recentSmartSettingsByMode = {};
    }
}
function saveRecentSmartSettings(){
    localStorage.setItem(RECENT_SMART_SETTINGS_KEY, JSON.stringify(recentSmartSettingsByMode));
}
function recentSmartSettingsForMode(modeKey=''){
    const key = modeKey || recentSmartSettingsByMode.__lastKey || smartSettingsModeKey(settings);
    const saved = recentSmartSettingsByMode[key];
    return saved && typeof saved === 'object' ? cloneSmartSettings(saved) : {};
}
function rememberRecentSmartSettings(source=settings, node=null){
    const clean = stripOutpaintDisplaySettings(settingsForStorage(source), node);
    sanitizeSmartApiSelection(clean);
    if(clean.outpaintResolutionLocked === true && clean.resolution === 'custom'){
        clean.resolution = '1k';
        clean.ratio = clean.ratio || 'square';
        clean.customWidth = '';
        clean.customHeight = '';
        clean.customSize = '';
    }
    delete clean.outpaintResolutionLocked;
    const key = smartSettingsModeKey(clean);
    recentSmartSettingsByMode[key] = settingsForStorage(clean);
    recentSmartSettingsByMode.__lastKey = key;
    saveRecentSmartSettings();
}
function applyRecentSmartSettingsForCurrentMode(){
    const requestedEngine = normalizeSmartOnlineEngine(settings.engine);
    const requestedApiKind = settings.apiKind === 'video' ? 'video' : 'image';
    const key = smartSettingsModeKey(settings);
    const saved = recentSmartSettingsForMode(key);
    if(!Object.keys(saved).length){
        settings.engine = requestedEngine;
        if(isApiLikeEngine(requestedEngine)) settings.apiKind = requestedApiKind;
        clearVolcengineSelectionOutsideVolcengine(settings);
        sanitizeSmartApiSelection(settings);
        return;
    }
    settings = {...settings, ...saved, engine:requestedEngine};
    if(isApiLikeEngine(requestedEngine)) settings.apiKind = requestedApiKind;
    clearVolcengineSelectionOutsideVolcengine(settings);
    sanitizeSmartApiSelection(settings);
}
function clearVolcengineSelectionOutsideVolcengine(target=settings){
    if(!target || typeof target !== 'object' || target.engine === 'volcengine') return target;
    if(target.videoProvider === 'volcengine') target.videoProvider = '';
    return target;
}
function isSmartConversationNode(node){
    return Boolean(node && node.type === NODE_TYPE_CONVERSATION);
}
function isSmartRunnableNode(node){
    return Boolean(isSmartImageNode(node) || (isSmartGroupNode(node) && !isSmartLayoutFrame(node)));
}
function smartImageMode(node){
    return 'self';
}
function smartImageUsesWorkflowInput(node, ctx=smartLoopContext){
    return Boolean(isSmartImageNode(node) && ctx?.forceWorkflow);
}
function normalizeLegacySmartNode(node){
    if(!node || typeof node !== 'object') return node;
    delete node.dockCollapsed; // #407：不继承旧版本落盘的收起态，刷新按视口重判
    if(node.type === 'smart-container'){
        const fallbackImage = node.inputImage?.url ? stripImageGenerationMeta({
            url:node.inputImage.url,
            name:node.inputImage.name || 'image',
            kind:node.inputImage.kind || mediaKindForItem(node.inputImage),
            natural_w:Number(node.inputImage.natural_w || 0),
            natural_h:Number(node.inputImage.natural_h || 0)
        }) : null;
        const images = Array.isArray(node.images) && node.images.length
            ? node.images
            : (fallbackImage ? [fallbackImage] : []);
        const normalized = {
            ...node,
            type:NODE_TYPE_IMAGE,
            title:images.length > 1 ? 'Group' : (images.length ? 'Image' : tr('smart.createImportNode')),
            images
        };
        delete normalized.imageMode;
        delete normalized.inputImage;
        delete normalized.steps;
        delete normalized.resultGrouping;
        return normalized;
    }
    if(!node.type) node.type = NODE_TYPE_IMAGE;
    if(node.type === NODE_TYPE_IMAGE) delete node.imageMode;
    if(node.type === NODE_TYPE_IMAGE && node.historyFor) node.isHistoryGroup = true;
    return node;
}
function parseSizePair(value){
    const match = String(value || '').match(/(\d+)\s*x\s*(\d+)/i);
    return match ? {width:Number(match[1]), height:Number(match[2])} : null;
}
function reducedAspectRatio(width, height){
    let w = Math.max(1, Math.round(Number(width) || 1));
    let h = Math.max(1, Math.round(Number(height) || 1));
    let a = w, b = h;
    while(b){ const remainder = a % b; a = b; b = remainder; }
    return `${w / a}:${h / a}`;
}
function nearestFourKSizeFor(width, height){
    const w = Math.max(1, Number(width) || 1);
    const h = Math.max(1, Number(height) || 1);
    const ratio = w / h;
    let best = null;
    Object.entries(SIZE_MAP).forEach(([key, values]) => {
        const size = parseSizePair(values?.['4k']);
        if(!size) return;
        const score = Math.abs(Math.log(ratio / (size.width / size.height)));
        if(!best || score < best.score) best = {...size, key, score};
    });
    return best;
}
function smartSettingsForNode(node){
    const nodeSettings = stripOutpaintDisplaySettings(node?.runSettings || {}, node);
    const recentSettings = Object.keys(nodeSettings).length ? {} : recentSmartSettingsForMode();
    const base = {
        ...cloneSmartSettings(canvasDefaultSmartSettings || initialSmartSettings),
        ...recentSettings,
        ...nodeSettings
    };
    base.engine = normalizeSmartOnlineEngine(base.engine);
    // #465：已有的生图节点不能继承服务商，必须由用户明确选择。
    if(node && base.engine === 'api' && base.apiKind !== 'video') base.provider_id = nodeSettings.provider_id || '';
    normalizeSmartVideoModeSettings(base, true);
    return withOutpaintDisplaySettings(node, base);
}
function activeSettingsSubject(){
    const active = canvasState.activeComposerSubject?.id
        ? (canvasState.nodes.find(n => n.id === canvasState.activeComposerSubject.id) || canvasState.activeComposerSubject)
        : selectedNode();
    return isSmartRunnableNode(active) ? active : null;
}
function activeComposerNode(){
    if(!canvasState.lastComposerNodeId) return null;
    const id = String(canvasState.lastComposerNodeId).split(':')[0] || '';
    const node = canvasState.nodes.find(n => n.id === id);
    return isSmartRunnableNode(node) ? node : null;
}
function persistActiveSmartSettings(){
    if(!composer?.classList?.contains('open')) return;
    const subject = activeComposerNode();
    if(!subject) return;
    const next = settingsForStorage(settings);
    if(smartCanvasDataEqual(next, settingsForStorage(smartSettingsForNode(subject)))) return;
    subject.runSettings = next;
    rememberRecentSmartSettings(settings, subject);
}
function smartHumanSettingsEditable(){
    const subject = activeComposerNode();
    return !subject?.running && !subject?.readonly && !subject?.readOnly;
}
function beginSmartSettingsHumanEdit(keys, node=activeComposerNode(), nodeFields=[]){
    const scope = [...new Set(keys)];
    return canvasCore.beginSmartHumanEdit(node ? [node] : [], {fields:['runSettings', ...nodeFields],
        project:target => {
            const stored = canvasForStorage({source:{...canvas, nodes:[target], history:[]}}).nodes[0] || {id:target.id};
            if(stored.runSettings) stored.runSettings = Object.fromEntries(scope.filter(key => Object.hasOwn(stored.runSettings, key)).map(key => [key, stored.runSettings[key]]));
            return stored;
        }});
}
function smartHumanSettingKeys(key){
    const related = {
        provider_id:['model'], videoProvider:['videoModel'], model:['provider_id','routingMode','ratio'], videoModel:['videoRoutingMode'],
        videoMultimodal:['_videoMultimodalUserSet','videoUseFrameRoles'], videoUseFrameRoles:['videoMultimodal'],
        resolution:['ratio'], ratio:['customRatio','customRatioWidth','customRatioHeight'], msResolution:['msRatio'], msRatio:['msCustomRatio','msCustomRatioWidth','msCustomRatioHeight'],
        customRatioWidth:['customRatio','ratio'], customRatioHeight:['customRatio','ratio'], msCustomRatioWidth:['msCustomRatio','msRatio'], msCustomRatioHeight:['msCustomRatio','msRatio'],
        customWidth:['customSize','resolution'], customHeight:['customSize','resolution'], msCustomWidth:['msCustomSize','msResolution'], msCustomHeight:['msCustomSize','msResolution'], rhConfigKey:['rhParams','rhRandomActive']
    };
    return [key, ...(related[key] || []), 'outpaintResolutionLocked'];
}
async function goToProjectList(){
    if(window !== window.top && await window.FireflyChatDockClient?.leaveDock()) return;
    window.location.href = '/';
}
async function backToProjectList(){
    savePromptDraftForCurrent();
    if(canvasProjectGone){
        // #377：没地方可存了。以前这里会先 saveCanvas，失败就 return，结栗是把人困在页面上。
        await goToProjectList();
        return;
    }
    if(canvas?.format === 'firefly-canvas-v1' || params.get('project_mode') === '1'){
        clearTimeout(debouncedSaveTimer);
        debouncedSaveTimer = null;
        setProjectSaveState('saving', tr('smart.projectSaving'));
        while(canvasSyncInFlight) await new Promise(resolve => setTimeout(resolve, 50));
        clearTimeout(debouncedSaveTimer);
        debouncedSaveTimer = null;
        if(await saveCanvas() === false) return;
    }
    await goToProjectList();
}
function promptPlainText(){
    return originalPromptTextFromParts(collectPromptParts());
}
function setPromptInputLocked(locked){
    promptInput.dataset.promptLocked = locked ? '1' : '0';
    promptInput.setAttribute('contenteditable', locked ? 'false' : 'true');
    promptInput.classList.toggle('prompt-input-locked', Boolean(locked));
    if(locked) closeMentionPicker();
}
function setPromptText(text){
    promptInput.textContent = text || '';
}
function clearPromptInput(options={}){
    if(options.preserveDraft){
        promptInput.dataset.preserveDraftOnce = '1';
        closeMentionPicker();
        return;
    }
    promptInput.textContent = '';
    closeMentionPicker();
    if(canvasState.activeComposerSubject){
        canvasState.activeComposerSubject.promptDraftHtml = '';
        canvasState.activeComposerSubject.promptDraftText = '';
    }
}
function applyTheme(theme){
    const dark = theme === 'dark';
    document.documentElement.classList.toggle('theme-dark', dark);
    document.documentElement.classList.toggle('studio-theme-dark', dark);
    document.body?.classList.toggle('theme-dark', dark);
    document.body?.classList.toggle('studio-theme-dark', dark);
}
let generationCompleteSoundAt = 0;
// 任务等待期间，服务端 WebSocket 可能用最新画布替换 canvasState.nodes 数组；不要继续读旧的节点对象。
function liveNode(node){ return node?.id ? (canvasState.nodes.find(item => item.id === node.id) || node) : node; }
function clearSelection(){
    savePromptDraftForCurrent();
    canvasState.selectedId = '';
    canvasState.selectedIds = [];
    canvasState.selectedImage = {nodeId:'', index:-1};
}
function clearImageClickTimer(){
    if(imageClickTimer){
        clearTimeout(imageClickTimer);
        imageClickTimer = null;
    }
}
let smartSelectionUiNodeIds = new Set();
let smartSelectionUiImage = {nodeId:'', index:-1};
function syncSelectionUi(){
    const ids = selectedNodeIds();
    const nextIds = new Set(ids);
    const touchedIds = new Set([...smartSelectionUiNodeIds, ...nextIds]);
    if(smartSelectionUiImage.nodeId) touchedIds.add(smartSelectionUiImage.nodeId);
    if(canvasState.selectedImage.nodeId) touchedIds.add(canvasState.selectedImage.nodeId);
    world.classList.toggle('smart-multi-selected', ids.length > 1);
    if(smartArrangeBtn) smartArrangeBtn.disabled = ids.length < 2;
    if(smartBatchRenameBtn) smartBatchRenameBtn.disabled = ids.length < 2;
    smartNodeElementsByIds(touchedIds).forEach(el => {
        const id = el.dataset.id || '';
        el.classList.toggle('selected', isNodeSelected(id));
        el.querySelectorAll('.thumb-item,.image-wrap').forEach(item => {
            const targetNodeId = item.dataset.refNodeId || id;
            const index = Number(item.dataset.refImageIndex ?? item.dataset.imageIndex ?? 0);
            item.classList.toggle('image-selected', canvasState.selectedImage.nodeId === targetNodeId && canvasState.selectedImage.index === index);
        });
    });
    smartSelectionUiNodeIds = nextIds;
    smartSelectionUiImage = {nodeId:canvasState.selectedImage.nodeId || '', index:Number(canvasState.selectedImage.index ?? -1)};
    syncSmartSelectedImageResolution(world);
    syncRunButtonState();
    scheduleConnectionLayerRefresh();
    scheduleSmartNodeFloatingMenuPosition();
    window.dispatchEvent(new CustomEvent('studio-canvas-selection-sync', {detail:{locate:focusRevealNode}}));
}
function isNodeSelected(id){
    return canvasState.selectedId === id || canvasState.selectedIds.includes(id);
}
function selectedNodeIds(){
    return canvasState.selectedIds.length ? canvasState.selectedIds.slice() : (canvasState.selectedId ? [canvasState.selectedId] : []);
}
function nodeSelectionModifier(event){
    if(event.altKey) return 'subtract';
    if(event.ctrlKey || event.metaKey) return 'add';
    return '';
}
function applyNodeSelection(ids, mode){
    const previous = selectedNodeIds();
    const hits = new Set(ids);
    const next = mode === 'add' ? [...new Set([...previous, ...hits])]
        : mode === 'subtract' ? previous.filter(id => !hits.has(id)) : [...hits];
    if(mode !== 'replace' && next.length === previous.length) return false;
    canvasState.selectedIds = next;
    canvasState.selectedId = next.length === 1 ? next[0] : '';
    if(mode === 'replace') canvasState.selectedImage = {nodeId:'', index:-1};
    return true;
}
function handleModifiedNodeClick(event, id){
    const mode = nodeSelectionModifier(event);
    if(!mode) return false;
    clearImageClickTimer();
    if(applyNodeSelection([id], mode)){
        if(smartCascadeAnyRunning()) smartCascadeSilentSelection = false;
        syncSelectionUi();
        scheduleComposerUpdate(180);
    }
    return true;
}
function isEditableTarget(target){
    const el = target || document.activeElement;
    return !!el?.closest?.('input, textarea, select, option, [contenteditable="true"], .prompt-node-control, .prompt-input');
}
function safeScale(value){
    const n = Number(value);
    return Number.isFinite(n) && n > 0 ? n : 1;
}
const MEDIA_NODE_DEFAULT_SCALE = 2;
const ZOOM_PREVIEW_NODE_DEFAULT_SCALE = 1;
const ZOOM_PREVIEW_NODE_MAX_SCALE = 1.15;
const MEDIA_GROUP_THUMB_BASE = 224;
const MEDIA_GROUP_MAX_VISIBLE_ROWS = 3;
// 智能分组卡片内的图片网格：超过这么多排就出现纵向滚动（区别于多图节点的 3 排）。

// ========== 批量生图缩略图规范（单一数据源） ==========
// 参考生图历史面板：136px 宽、4:3 比例的卡片

// 组框布局规范（基于现有 CSS: .smart-group-node padding:16px）

// 批量生图独立节点外框 padding 规范：占位 / 逐张写回 / 完成三阶段必须共用同一组值，
// 保证外框尺寸恒定不跳变。PAD_H/V 是相对网格的外框增量：
// 水平 = 节点左右 padding 16+16（网格横向铺满内容区）；
// 垂直 = 节点上下 padding 16+16 + 网格上下居中 16+16（网格在内容区内上下留 16px）。
// 最终视觉边距：左右 16px、上下 32px，三阶段一致。
// #84：批量 pending 节点底部状态条高度（40px 条 + 8px 间隙），只加在 pending 阶段，
// 完成时回到完成态几何（gridH + PAD_V），状态条消失即「生成完成」的视觉信号。

// 单图节点规范

// ========== 布局计算工具函数（单一数据源） ==========

// 解析图片比例（优先级：_generationAspect → 首图真实比例 → 请求尺寸 → 1:1）
function resolveImageAspect(node){
    // 1. 提交生成时固化的比例
    const fixed = node?._generationAspect;
    if(fixed && Number(fixed.w) > 0 && Number(fixed.h) > 0){
        return {w:Math.max(1, Number(fixed.w)), h:Math.max(1, Number(fixed.h))};
    }
    // 2. 已写回的首图真实宽高比
    const firstDone = (node?.images || []).find(img => Number(img?.width) > 0 && Number(img?.height) > 0);
    if(firstDone){
        return {w:Math.max(1, Number(firstDone.width)), h:Math.max(1, Number(firstDone.height))};
    }
    // 3. 请求尺寸
    const pendingTask0 = smartPendingTasks(node)[0] || {};
    const sizeText = pendingTask0.size || pendingTask0.requestPayload?.size || pendingTask0.request_payload?.size || '';
    return parseSizeAspect(String(sizeText));
}

// 计算批量缩略图网格尺寸（count > 1）

// 计算单图布局尺寸（原比例）

// 解组后计算单图尺寸（参考批量缩略图宽度 136px）
// 分组可缩小到的最小尺寸（缩小分组时组内图片随之等比缩小，靠这个区间产生缩放系数）。
// 组内成员（提示词/循环）的最大缩放。已移除“放大不超过原始”的限制：向外拉分组时成员随之放大。
function mediaNodeDefaultScale(node){
    if((node?.images || []).length > 1 && !Number.isFinite(Number(node?.scale))) return MEDIA_GROUP_DEFAULT_SCALE;
    return Number.isFinite(Number(node?.scale)) && Number(node.scale) > 0 ? Number(node.scale) : MEDIA_NODE_DEFAULT_SCALE;
}
function smartGroupMembers(node){
    if(!isSmartGroupNode(node)) return [];
    const ids = Array.isArray(node.items) ? node.items : [];
    const seen = new Set([node.id]);
    return ids.map(id => canvasState.nodes.find(n => n.id === id)).filter(member => {
        if(!member || seen.has(member.id) || isSmartGroupNode(member)) return false;
        seen.add(member.id);
        return true;
    });
}
function smartGroupCompactMembers(node){
    if(isSmartLayoutFrame(node)) return [];
    return smartGroupMembers(node).filter(member => member?.type === NODE_TYPE_PROMPT || member?.type === NODE_TYPE_LOOP);
}
function isSmartGroupCompactMember(node){
    return Boolean(node && (node.type === NODE_TYPE_PROMPT || node.type === NODE_TYPE_LOOP)
        && !layoutFrameContainingNode(node.id) && smartGroupContainingNode(node.id));
}
function isLayoutFrameOrMember(node){
    return Boolean(isSmartLayoutFrame(node) || layoutFrameContainingNode(node?.id));
}
// #397 / #547: preserve independent cards while they still belong to a frame.
function isIndependentGroupCard(node, leavingGroups=[]){
    return isLayoutFrameOrMember(node) || canvasState.nodes.some(group =>
        isSmartGroupNode(group) && group.chatFrame && (group === node ||
            (!leavingGroups.includes(group.id) && Array.isArray(group.items) && group.items.includes(node?.id))));
}
function isSmartGroupableNode(node){
    return Boolean(node && !isIndependentGroupCard(node)
        && (isSmartImageNode(node) || node.type === NODE_TYPE_PROMPT || node.type === NODE_TYPE_LOOP || isSmartGroupNode(node)));
}
// 分组当前缩放比例（1=原始）。分组就像“画布中的画布”：缩放分组时组内所有成员（含提示词）整体等比缩放+
// 重排。缩放过程用每次手势开始时的快照实时计算（见 resize 处理），不存持久基准，避免移动成员后再缩放位置回退。
// _memberZoom 仅用于：新入组的成员按它缩小，以匹配已经缩小的分组。
// 让新入组的成员贴合分组当前缩放（只改尺寸、保持落点不跳动）。
function scaleSmartGroupMemberToZoom(group, member, zoom){
    if(!member || !(zoom > 0) || zoom === 1) return;
    const r = nodeRect(member);
    member.w = Math.max(40, Math.round((Number(r.width) || 0) * zoom));
    member.h = Math.max(40, Math.round((Number(r.height) || 0) * zoom));
    if(isSmartImageNode(member)) member.scale = 1;
}
function absorbImageNodeIntoSmartGroup(group, child){
    if(isIndependentGroupCard(group) || !isSmartGroupableNode(child)) return 0;
    const add = (child.images || []).map(img => stripImageGenerationMeta({...img}));
    if(!add.length) return 0;
    group.images = [...(group.images || []), ...add];
    // 清掉显式尺寸，让缩略图网格按图片数自动整理排列（“放入图片自动整理”）。
    delete group.w; delete group.h;
    // 吸收后保留来源 → 分组的连线，并去重去自环。
    rerouteSmartConnections(child.id, group.id);
    canvasState.nodes = canvasState.nodes.filter(n => n.id !== child.id); if(canvas) canvas.nodes = canvasState.nodes;
    canvasState.nodes.forEach(g => { if(isSmartGroupNode(g) && Array.isArray(g.items)) g.items = g.items.filter(id => id !== child.id); });
    return add.length;
}
function addNodeToSmartGroup(group, child){
    // agent/conversation/local-edit/agent-task 不能进入普通组。
    if(!isSmartGroupNode(group) || isIndependentGroupCard(group) || !isSmartGroupableNode(child) || child.id === group.id) return false;
    const items = Array.isArray(group.items) ? group.items.slice() : [];
    const zoom = smartGroupZoom(group);
    if(isSmartGroupNode(child)){
        const mergedImages = (child.images || []).map(img => stripImageGenerationMeta({...img}));
        group.images = [...(group.images || []), ...mergedImages];
        if(mergedImages.length){ delete group.w; delete group.h; }
        const childMemberIds = smartGroupMembers(child)
            .map(m => m.id)
            .filter(id => id !== group.id && !items.includes(id));
        group.items = [...items, ...childMemberIds];
        childMemberIds.forEach(id => {
            const m = canvasState.nodes.find(n => n.id === id);
            if(m) scaleSmartGroupMemberToZoom(group, m, zoom);
        });
        rerouteSmartConnections(child.id, group.id);
        canvasState.nodes = canvasState.nodes.filter(n => n.id !== child.id); if(canvas) canvas.nodes = canvasState.nodes;
        canvasState.nodes.forEach(g => { if(isSmartGroupNode(g) && Array.isArray(g.items)) g.items = g.items.filter(id => id !== child.id); });
        return true;
    }
    if(isSmartImageNode(child)) return absorbImageNodeIntoSmartGroup(group, child) > 0;
    if(child.type !== NODE_TYPE_PROMPT && child.type !== NODE_TYPE_LOOP) return false;
    if(items.includes(child.id)) return false;
    group.items = [...items, child.id];
    scaleSmartGroupMemberToZoom(group, child, zoom);
    return true;
}
// 找到把某个节点作为成员的智能分组（用于双击组内图片时按整组左右切换）。
function smartGroupContainingNode(nodeId){
    if(!nodeId) return null;
    return canvasState.nodes.find(n => isSmartGroupNode(n) && Array.isArray(n.items) && n.items.includes(nodeId)) || null;
}
function smartGroupOwnedImageRefs(group){
    return (group.images || []).flatMap((source, index) => {
        const item = imageForDisplay(source);
        return item?.url ? [{nodeId:group.id, index, source, item}] : [];
    });
}
// #547: 自有图在前，成员按画布阅读顺序；source 保留原对象供自然尺寸写回。
function smartGroupImageRefs(group){
    if(!isSmartGroupNode(group)) return [];
    const refs = smartGroupOwnedImageRefs(group);
    const members = smartGroupMembers(group)
        .filter(isSmartImageNode)
        .slice()
        .sort((a, b) => {
            const ra = nodeRect(a), rb = nodeRect(b);
            const dy = (Number(ra.y) || 0) - (Number(rb.y) || 0);
            if(Math.abs(dy) > 24) return dy;
            return (Number(ra.x) || 0) - (Number(rb.x) || 0);
        });
    members.forEach(node => {
        (node.images || []).forEach((img, index) => {
            const item = imageForDisplay(img);
            if(item?.url) refs.push({nodeId:node.id, index, source:img, item});
        });
    });
    return refs;
}
// 组框内“生成中”占位成员的额外高度（它们排在网格下方、统一尺寸），
// 让组框高度从一开始就包住占位成员，避免成员漂在组框外。
function smartGroupPendingMembersExtraHeight(node){
    const pendingMembers = smartGroupMembers(node).filter(member => isSmartImageNode(member)
        && !(member.images || []).some(img => img?.url)
        && (member.pending || smartPendingTasks(member).length));
    if(!pendingMembers.length) return 0;
    let extra = 0;
    pendingMembers.forEach(member => {
        const memberLayout = imageLayout(member.images || [], 1, member);
        extra += Math.max(40, Math.round(Number(memberLayout.height) || 102)) + 12;
    });
    return extra;
}
function smartGroupThumbLayout(node){
    if(isSmartLayoutFrame(node)) return null;
    const refs = smartGroupOwnedImageRefs(node);
    if(!refs.length) return null;
    const compactMembers = smartGroupCompactMembers(node);
    const count = refs.length + compactMembers.length;
    const pendingExtra = smartGroupPendingMembersExtraHeight(node);
    
    if(count === 1){
        const img = refs[0].item;
        const aspect = img.width && img.height
            ? {w:Math.max(1, Number(img.width)), h:Math.max(1, Number(img.height))}
            : BATCH_THUMB.ASPECT;
        const layout = getSingleImageLayoutSize(aspect);
        return {
            refs,
            compactMembers,
            cols:1,
            rows:1,
            visibleRows:1,
            width:layout.groupBoxW,
            height:layout.groupBoxH + pendingExtra,
            thumb:layout.imgW,
            single:true,
            innerW:layout.imgW,
            innerH:layout.imgH
        };
    }
    
    // #172：组内原图仍按自然比例显示，不把横图拉伸成 4:3。
    const grid = getBatchThumbGridSize(count);
    const maxVisibleRows = compactMembers.length ? count : SMART_GROUP_MAX_VISIBLE_ROWS;
    const visibleRows = Math.min(maxVisibleRows, grid.rows);
    // #495: the scoped CSS uses GAP=12, unlike ordinary media grids' 8px.
    const gridHeight = mediaGroupGridHeight(refs.map(ref => ref.item), grid.cols, visibleRows, BATCH_THUMB.WIDTH, BATCH_THUMB.GAP);
    // 旧成员式分组仍需由成员收敛；只有自持批量图片的卡片有独立手调外框。
    const savedSize = (node.images || []).length > 1 && !compactMembers.length ? savedSmartNodeSize(node) : null;

    return {
        refs,
        compactMembers,
        cols:grid.cols,
        rows:grid.rows,
        visibleRows,
        thumb:BATCH_THUMB.WIDTH,
        thumbH:BATCH_THUMB.HEIGHT,
        gridHeight,
        width:savedSize?.width || grid.boxW,
        height:savedSize?.height || grid.boxH - grid.gridH + gridHeight + pendingExtra
    };
}
const SMART_GROUP_ARRANGE_PADDING = 18;
const SMART_GROUP_ARRANGE_GAP = 16;
const SMART_GROUP_ARRANGE_HEADER = 44;
// 把分组内的成员整理成整齐的网格（先行后列保持当前阅读顺序），列数尽量接近正方形，
// 每个成员在所属单元格内居中；最后把分组框尺寸收敛到正好包住所有成员。
function arrangeSmartGroupMembers(group, options={}){
    if(!isSmartGroupNode(group) || isSmartLayoutFrame(group)) return false;
    const hasThumbImages = smartGroupOwnedImageRefs(group).length > 0;
    if(hasThumbImages){
        const compactMembers = smartGroupCompactMembers(group);
        if(!options.skipUndo) pushUndo();
        const layout = smartGroupThumbLayout(group);
        if(!layout) return true;
        const refs = layout.refs || [];
        const thumb = layout.single ? Math.round(Number(layout.thumb) || BATCH_THUMB.WIDTH) : BATCH_THUMB.WIDTH;
        const thumbH = layout.single ? Math.round(Number(layout.innerH) || BATCH_THUMB.HEIGHT) : BATCH_THUMB.HEIGHT;
        const gap = BATCH_THUMB.GAP;
        const cols = Math.max(1, Number(layout.cols) || 1);
        const gridW = cols * thumb + Math.max(0, cols - 1) * gap;
        const contentW = Math.max(0, Math.round(Number(layout.width) || SMART_GROUP_DEFAULT_WIDTH) - 32);
        const originX = (Number(group.x) || 0) + SMART_GROUP_LAYOUT.PADDING + Math.max(0, Math.round((contentW - gridW) / 2));
        const originY = (Number(group.y) || 0) + SMART_GROUP_LAYOUT.PADDING + SMART_GROUP_LAYOUT.SUMMARY_H + SMART_GROUP_LAYOUT.SUMMARY_GAP;
        group.w = Math.max(SMART_GROUP_MIN_WIDTH, Math.round(Number(layout.width) || SMART_GROUP_DEFAULT_WIDTH));
        group.h = Math.max(SMART_GROUP_MIN_HEIGHT, Math.round(Number(layout.height) || SMART_GROUP_DEFAULT_HEIGHT));
        const ordered = compactMembers.slice().sort((a, b) => {
            const ra = nodeRect(a), rb = nodeRect(b);
            const dy = (Number(ra.y) || 0) - (Number(rb.y) || 0);
            if(Math.abs(dy) > 24) return dy;
            return (Number(ra.x) || 0) - (Number(rb.x) || 0);
        });
        ordered.forEach((member, memberIndex) => {
            const index = refs.length + memberIndex;
            const col = index % cols;
            const row = Math.floor(index / cols);
            member.x = Math.round(originX + col * (thumb + gap));
            member.y = Math.round(originY + row * (thumbH + gap));
            member.w = thumb;
            member.h = thumbH;
            member.scale = 1;
        });
        if(group._memberZoom !== undefined) group._memberZoom = 1;
        // 生成中的占位成员排到网格下方，使用统一尺寸
        const pendingMembers = smartGroupMembers(group).filter(member => isSmartImageNode(member)
            && !(member.images || []).some(img => img?.url)
            && (member.pending || smartPendingTasks(member).length));
        if(pendingMembers.length){
            let cursorY = originY + Number(layout.gridHeight || 0) + 12;
            pendingMembers.forEach(member => {
                // 统一尺寸：直接用 imageLayout（与渲染同一数据源），保证占位成员摆放尺寸与渲染结果一致
                const memberLayout = imageLayout(member.images || [], 1, member);
                const size = {w:Math.max(40, Math.round(Number(memberLayout.width) || 136)), h:Math.max(40, Math.round(Number(memberLayout.height) || 102))};
                member.x = Math.round((Number(group.x) || 0) + SMART_GROUP_LAYOUT.PADDING + Math.max(0, Math.round(((Number(group.w) || SMART_GROUP_DEFAULT_WIDTH) - 32 - size.w) / 2)));
                member.y = Math.round(cursorY);
                member.w = size.w;
                member.h = size.h;
                member.scale = 1;
                cursorY += size.h + 12;
            });
            const neededW = Math.max(...pendingMembers.map(member => Math.round(Number(member.w) || 0) + 32), 0);
            if(neededW > (Number(group.w) || 0)) group.w = Math.max(SMART_GROUP_MIN_WIDTH, Math.round(neededW));
            const neededBottom = cursorY - 12 + SMART_GROUP_LAYOUT.PADDING;
            if(neededBottom > (Number(group.y) || 0) + (Number(group.h) || 0)) group.h = Math.max(SMART_GROUP_MIN_HEIGHT, Math.round(neededBottom - (Number(group.y) || 0)));
        }
        if(options.syncDom) syncSmartGroupMemberElements(group);
        return true;
    }
    const members = smartGroupMembers(group);
    if(!members.length) return false;
    if(!options.skipUndo) pushUndo();
    const ordered = members.slice().sort((a, b) => {
        const ra = nodeRect(a), rb = nodeRect(b);
        const dy = (Number(ra.y) || 0) - (Number(rb.y) || 0);
        if(Math.abs(dy) > 24) return dy;
        return (Number(ra.x) || 0) - (Number(rb.x) || 0);
    });
    // 归一化图片成员尺寸：清掉入组缩放写入的 w/h，回到自然尺寸。否则反复拖出/拖入会越缩越小，
    // 且“整理”无法恢复——这是用户反馈的“拖出再拖入图片变小、整理也救不回来”的根因。
    ordered.forEach(node => {
        if(isSmartImageNode(node)){
            delete node.w;
            delete node.h;
        }
    });
    const sizes = ordered.map(node => {
        const r = nodeRect(node);
        return {node, w:Math.max(40, Number(r.width) || 120), h:Math.max(40, Number(r.height) || 120)};
    });
    const count = sizes.length;
    const pad = SMART_GROUP_ARRANGE_PADDING;
    const gap = SMART_GROUP_ARRANGE_GAP;
    const headerH = SMART_GROUP_ARRANGE_HEADER;
    const cols = Math.max(1, Math.min(count, Math.round(Math.sqrt(count)) || 1));
    const rows = Math.ceil(count / cols);
    const colW = new Array(cols).fill(0);
    const rowH = new Array(rows).fill(0);
    sizes.forEach((s, i) => {
        const c = i % cols, r = Math.floor(i / cols);
        colW[c] = Math.max(colW[c], s.w);
        rowH[r] = Math.max(rowH[r], s.h);
    });
    const colX = [];
    let accX = 0;
    for(let c = 0; c < cols; c++){ colX[c] = accX; accX += colW[c] + gap; }
    const rowY = [];
    let accY = 0;
    for(let r = 0; r < rows; r++){ rowY[r] = accY; accY += rowH[r] + gap; }
    const originX = (Number(group.x) || 0) + pad;
    const originY = (Number(group.y) || 0) + headerH + pad;
    sizes.forEach((s, i) => {
        const c = i % cols, r = Math.floor(i / cols);
        s.node.x = Math.round(originX + colX[c] + (colW[c] - s.w) / 2);
        s.node.y = Math.round(originY + rowY[r] + (rowH[r] - s.h) / 2);
    });
    const totalW = colW.reduce((a, b) => a + b, 0) + gap * (cols - 1) + pad * 2;
    const totalH = rowH.reduce((a, b) => a + b, 0) + gap * (rows - 1) + pad * 2 + headerH;
    group.w = Math.max(SMART_GROUP_MIN_WIDTH, Math.round(totalW));
    group.h = Math.max(SMART_GROUP_MIN_HEIGHT, Math.round(totalH));
    // 成员已回到自然尺寸，分组缩放基准随之归零，避免后续再缩放时跳变。
    if(group._memberZoom !== undefined) group._memberZoom = 1;
    return true;
}
function mediaLayoutSize(img){
    const width = Number(img?.natural_w || img?.width || img?.w || img?.layout_w || img?.preview_w || 0);
    const height = Number(img?.natural_h || img?.height || img?.h || img?.layout_h || img?.preview_h || 0);
    return width > 0 && height > 0 ? {width, height} : {width:0, height:0};
}
function copyMediaSizeFields(source, target={}){
    if(!source || typeof source !== 'object') return target;
    ['natural_w','natural_h','width','height','w','h','layout_w','layout_h'].forEach(key => {
        const n = Number(source[key]);
        if(Number.isFinite(n) && n > 0) target[key] = n;
    });
    return target;
}
function singleImageLayout(image, node, scale){
    const explicitW = Number(node?.w);
    const explicitH = Number(node?.h);
    if(Number.isFinite(explicitW) && explicitW > 24 && Number.isFinite(explicitH) && explicitH > 24){
        return {cols:1, rows:1, width:Math.round(explicitW), height:Math.round(explicitH), thumb:Math.round(96 * scale), single:true};
    }
    // 音频没有自然宽高，否则会套用图片的 260x180 默认框，导致卡片四周大片空白。给一个贴合内容的紧凑尺寸。
    if(isAudioMediaItem(image)){
        return {cols:1, rows:1, width:Math.round(288 * scale), height:Math.round(150 * scale), thumb:Math.round(96 * scale), single:true};
    }
    const layoutSize = mediaLayoutSize(image);
    const naturalW = layoutSize.width;
    const naturalH = layoutSize.height;
    if(naturalW > 0 && naturalH > 0){
        const maxW = 260 * scale;
        const maxH = 220 * scale;
        const fit = Math.min(maxW / naturalW, maxH / naturalH);
        return {
            cols:1,
            rows:1,
            width:Math.max(72, Math.round(naturalW * fit)),
            height:Math.max(72, Math.round(naturalH * fit)),
            thumb:Math.round(96 * scale),
            single:true
        };
    }
    return {cols:1, rows:1, width:Math.round(260*scale), height:Math.round(180*scale), thumb:Math.round(96*scale), single:true};
}
function smartNodeInputThumbRows(count){
    return count ? Math.ceil(Math.min(10, count) / 5) : 0;
}
function smartNodeInputThumbsHeight(images){
    const rows = smartNodeInputThumbRows((images || []).length);
    return rows ? rows * 44 + (rows - 1) * 6 + 8 : 0;
}
function promptNodeInputImages(node){
    return promptNodeInputMediaForLLM(node).filter(img => img?.url);
}
function promptNodeInputMediaForLLM(node){
    const refs = smartImageUsesWorkflowInput(node) ? workflowInputImagesFor(node) : inputImagesFor(node);
    return managedAgentReferenceEdgesFor(node).length ? refs.filter(referenceCandidateFilter(true)) : refs.filter(ref => ref?.url);
}
function smartNodeInputThumbsHtml(images, opts={}){
    const refs = (images || []).filter(img => img?.url);
    if(!refs.length) return '';
    const limit = Math.min(10, refs.length);
    const items = refs.slice(0, limit).map((img, index) => {
        const label = opts.labelPrefix ? `${opts.labelPrefix}${index + 1}` : (window.StudioI18n?.lang?.() === 'en' ? `Image ${index + 1}` : `图${index + 1}`);
        const media = isAudioMediaItem(img)
            ? `<div class="media-thumb audio-thumb"><svg class="ico" aria-hidden="true"><use href="#i-file-audio"/></svg><span>${escapeHtml(img.name || 'Audio')}</span></div>`
            : isVideoMediaItem(img)
            ? smartVideoPreviewHtml(img, 256, 'alt=""')
            : smartPreviewImgHtml(img, 256, 'alt=""');
        return `<div class="smart-node-input-thumb" title="${escapeHtml(label)}">${media}<span class="smart-node-input-badge">${escapeHtml(label)}</span></div>`;
    }).join('');
    const more = refs.length > limit ? `<div class="smart-node-input-thumb smart-node-input-more">+${refs.length - limit}</div>` : '';
    return `<div class="smart-node-input-thumbs">${items}${more}</div>`;
}
const PROMPT_LLM_INSTRUCTION_DEFAULT_H = 58;
const PROMPT_LLM_INSTRUCTION_MIN_H = 40;
const PROMPT_LLM_INSTRUCTION_MAX_H = 400;
const PROMPT_SPLIT_PREVIEW_DEFAULT_H = 70;
const PROMPT_SPLIT_PREVIEW_MIN_H = 40;
const PROMPT_SPLIT_PREVIEW_MAX_H = 220;
const PROMPT_SPLIT_RESIZE_BAR_H = 9;
function promptLlmInstructionHeight(node){
    const h = Number(node?.llmInstructionHeight);
    if(!Number.isFinite(h)) return PROMPT_LLM_INSTRUCTION_DEFAULT_H;
    return Math.max(PROMPT_LLM_INSTRUCTION_MIN_H, Math.min(PROMPT_LLM_INSTRUCTION_MAX_H, Math.round(h)));
}
function promptNodeSeparator(node){
    const raw = String(node?.promptSeparator ?? ';');
    return raw === '' ? ';' : raw;
}
function promptNodePromptItems(node){
    const text = String(node?.text || '').trim();
    if(!text) return [];
    if(node?.promptSplitEnabled !== true) return [text];
    const sep = promptNodeSeparator(node);
    if(!sep) return [text];
    const items = text.split(sep).map(item => item.trim()).filter(Boolean);
    return items.length > 1 ? items : [text];
}
function promptNodeSplitExtraHeight(node){
    if(node?.promptSplitEnabled !== true) return 0;
    return 25 + promptNodeSplitPreviewHeight(node) + PROMPT_SPLIT_RESIZE_BAR_H;
}
function promptNodeSplitPreviewHeight(node){
    const h = Number(node?.promptSplitPreviewHeight);
    if(!Number.isFinite(h)) return PROMPT_SPLIT_PREVIEW_DEFAULT_H;
    return Math.max(PROMPT_SPLIT_PREVIEW_MIN_H, Math.min(PROMPT_SPLIT_PREVIEW_MAX_H, Math.round(h)));
}
function syncPromptNodeHeightForSplit(node, prevExtra=0){
    if(!node) return;
    const nextExtra = promptNodeSplitExtraHeight(node);
    const explicitH = Number(node.h);
    const currentH = Number.isFinite(explicitH) ? explicitH : 0;
    const fallbackH = promptNodeMinHeight(node);
    node.h = Math.max(fallbackH, currentH ? currentH - Math.max(0, prevExtra) + nextExtra : fallbackH);
    node.w = Math.max(Number(node.w) || 0, 316);
}
function promptNodeMinHeight(node){
    return node?.llmEnabled ? promptNodeExpandedHeight(node) : 240 + promptNodeSplitExtraHeight(node);
}
function promptTextItemsForNode(node, ctx=smartLoopContext){
    if(!node) return [];
    if(node.type === NODE_TYPE_PROMPT) return promptNodePromptItems(node);
    if(node.type === NODE_TYPE_LOOP){
        const text = smartLoopPrompt(node, ctx);
        return text ? [text] : [];
    }
    if(node.type === NODE_TYPE_GROUP) return smartGroupMembers(node).flatMap(member => promptTextItemsForNode(member, ctx));
    return [];
}
function promptNodeUpstreamPromptItems(node, ctx=smartLoopContext){
    const seen = new Set();
    return inputNodesFor(node).flatMap(input => promptTextItemsForNode(input, ctx)).map(text => String(text || '').trim()).filter(text => {
        if(!text || seen.has(text)) return false;
        seen.add(text);
        return true;
    });
}
function promptNodeUpstreamPromptText(node, ctx=smartLoopContext){
    return promptNodeUpstreamPromptItems(node, ctx).join('\n\n');
}
function promptNodeExpandedHeight(node){
    // 指令文本框（发送给 LLM 的内容）可拖动加高，超出默认高度的部分要叠加进节点高度。
    const extra = Math.max(0, promptLlmInstructionHeight(node) - PROMPT_LLM_INSTRUCTION_DEFAULT_H);
    const upstreamExtra = node?.llmEnabled && promptNodeUpstreamPromptItems(node).length ? 74 : 0;
    return (node?.llmSystemEnabled ? 420 : 360) + smartNodeInputThumbsHeight(promptNodeInputImages(node)) + extra + upstreamExtra + promptNodeSplitExtraHeight(node);
}
function promptNodeLayoutSize(node){
    const oldCollapsedH = 230;
    const oldExpandedH = node?.llmSystemEnabled ? 400 : 340;
    const explicitW = Number(node?.w);
    const explicitH = Number(node?.h);
    if(isSmartGroupCompactMember(node) && Number.isFinite(explicitW) && explicitW > 24 && Number.isFinite(explicitH) && explicitH > 24){
        return {width:Math.round(explicitW), height:Math.round(explicitH)};
    }
    const width = !Number.isFinite(explicitW) || explicitW === 360 ? 316 : explicitW;
    const fallbackH = promptNodeMinHeight(node);
    const legacyExpandedH = node?.llmSystemEnabled ? 344 : 292;
    const height = !Number.isFinite(explicitH) || explicitH === 194 || explicitH === oldCollapsedH || explicitH === oldExpandedH || explicitH === legacyExpandedH
        ? fallbackH
        : Math.max(explicitH, fallbackH);
    return {width:Math.round(width), height:Math.round(height)};
}
function conversationNodeLayoutSize(node){
    const width = Number(node?.w);
    const height = Number(node?.h);
    // 拖小低于阈值时钳制到阈值（280/240），不弹回默认值（390/430）
    return {
        width:Math.round(Number.isFinite(width) ? Math.max(280, width) : 390),
        height:node?.conversation_collapsed === true
            ? 96
            : Math.round(Number.isFinite(height) ? Math.max(240, height) : 430),
    };
}
// 智能分组的图片网格布局：跟多图节点一致，但可见排数上限为 4（超过出现滚动），且缩略图无放大上限
//（用户拉大分组时图片随之变大，不再封顶在原始尺寸）。
function parseSizeAspect(sizeText){
    // 解析 sizeForRun 输出的尺寸串（如 1024x768 / 1024×768）或比例串（4:3）。
    const text = String(sizeText || '').trim();
    const dims = text.match(/(\d+)\s*[x×]\s*(\d+)/i);
    if(dims) return {w:Math.max(1, Number(dims[1])), h:Math.max(1, Number(dims[2]))};
    const ratio = text.match(/(\d+)\s*[:：]\s*(\d+)/);
    if(ratio) return {w:Math.max(1, Number(ratio[1])), h:Math.max(1, Number(ratio[2]))};
    return {w:1, h:1};
}
// imageLayout 对外框几何加锁（不尊重 node.w/h）的节点判定：
// - pending/写回/排队分支：按任务固化的 _batchTotal 与原比例锁几何（三阶段一致）
// - 批量完成分支：按 _batchTotal / _generationAspect 锁网格几何（防几何漂移，有意锁定）
// 这类节点的 resize 手柄拖拽会被 imageLayout 静默拉回 → 不渲染手柄，避免用户误以为 bug
function isLockedBatchGenNode(node){
    if(!node || node.type !== NODE_TYPE_IMAGE || node.smartGroupMember) return false;
    if(node.id && smartGroupContainingNode(node.id) && !layoutFrameContainingNode(node.id)) return false;
    const count = Array.isArray(node?.images) ? node.images.length : 0;
    const pending = Number(node?.pending) > 0 || Boolean(node?.queued);
    // #149 A3：生成中（pending/queued）才锁尺寸；空节点（未生成）允许用户预设大小。
    if(pending) return true;
    if(count === 1) return false; // singleImageLayout 尊重用户拉伸尺寸，手柄有效
    const genAspect = node?._generationAspect || null;
    const batchTotal = Math.max(0, Math.min(8, Number(node?._batchTotal) || 0));
    return batchTotal > 1 || (Number(genAspect?.w) > 0 && Number(genAspect?.h) > 0);
}
function savedSmartNodeSize(node){
    const width = Number(node?.w), height = Number(node?.h);
    return Number.isFinite(width) && width > 0 && Number.isFinite(height) && height > 0 ? {width, height} : null;
}
function layoutFrameBatchGrid(grid, size){
    if(!size) return {};
    // #397/#495：排版框内独立卡片保留旧内边距与格子上限，不随批量默认尺寸放大。
    const gap = 9;
    const cellWidth = (size.width - 32 - (grid.cols - 1) * gap) / grid.cols;
    const cellHeight = (size.height - 64 - BATCH_STATUSBAR_H - (grid.rows - 1) * gap) / grid.rows;
    const thumb = Math.max(1, Math.floor(Math.min(136, cellWidth, cellHeight * 4 / 3)));
    const batchThumbHeight = Math.max(1, Math.round(thumb * 3 / 4));
    return {...size, thumb, batchThumbHeight, batchGap:gap, gridHeight:grid.rows * batchThumbHeight + (grid.rows - 1) * gap};
}
function hasIndependentSmartGroupImages(node){
    return isSmartGroupNode(node) && !isSmartLayoutFrame(node) && smartGroupMembers(node).some(isSmartImageNode);
}
function freezeIndependentSmartGroupGeometry(node, rect){
    if(!hasIndependentSmartGroupImages(node)) return;
    const {x,y,width,height} = rect || nodeRect(node);
    Object.assign(node, {x,y,w:width,h:height});
}
function imageLayout(images, scale=1, node=null){
    if(node?.type === NODE_TYPE_GROUP){
        const frame = isSmartLayoutFrame(node);
        const thumbs = smartGroupThumbLayout(node);
        const savedSize = savedSmartNodeSize(node);
        const groupSize = smartGroupLayoutSize(node);
        const layout = thumbs || {cols:1, rows:1, ...groupSize, thumb:96, single:true};
        if(frame) return savedSize ? {...layout, ...savedSize} : layout;
        if(!hasIndependentSmartGroupImages(node)) return layout;
        if(savedSize) return {...layout, ...groupSize};
        const members = smartGroupMembers(node);
        // #547: absent bounds are presentation only; loading an old group cannot rewrite its canvas.
        const x = Number(node.x) || 0, y = Number(node.y) || 0;
        const {PADDING:pad, SUMMARY_H:summary, SUMMARY_GAP:gap} = SMART_GROUP_LAYOUT;
        const {left, top, right, bottom} = members.reduce((bounds, member) => {
            const rect = nodeRect(member);
            bounds.left = Math.min(bounds.left, rect.x - pad);
            bounds.top = Math.min(bounds.top, rect.y - pad - summary - gap);
            bounds.right = Math.max(bounds.right, rect.x + rect.width + pad);
            bounds.bottom = Math.max(bounds.bottom, rect.y + rect.height + pad);
            return bounds;
        }, {left:x, top:y, right:x + layout.width, bottom:y + layout.height});
        return {...layout, x:left, y:top, width:right-left, height:bottom-top};
    }
    const layoutFrame = layoutFrameContainingNode(node?.id);
    // #397: the server lays out cards using their saved outer boxes. Keep the regular card body, not the compact group UI.
    const frameMemberSize = layoutFrame ? savedSmartNodeSize(node) : null;
    if(isSmartConversationNode(node)) return {cols:1, rows:1, ...conversationNodeLayoutSize(node), thumb:96, single:true};
    if(node?.type === NODE_TYPE_PROMPT) return {cols:1, rows:1, ...(frameMemberSize || promptNodeLayoutSize(node)), thumb:96, single:true};
    if(node?.type === NODE_TYPE_TASK){
        const explicitW = Number(node.w);
        const explicitH = Number(node.h);
        return {
            cols:1,
            rows:1,
            width:Math.round(Number.isFinite(explicitW) && explicitW > 24 ? explicitW : 300),
            height:Math.round(Number.isFinite(explicitH) && explicitH > 24 ? explicitH : 236),
            thumb:96,
            single:true,
        };
    }
    if(node?.type === NODE_TYPE_AGENT){
        // Agent 节点是 TUI 型节点：尺寸由节点自身 w/h 决定（可拖拽拉伸），
        // 不走媒体节点的图片网格占位布局，否则 resize 设置的 w/h 不生效
        // （用户反馈"agent 节点没法拉伸"——渲染尺寸恒为占位图大小，与 w/h 无关）。
        const explicitW = Number(node.w);
        const explicitH = Number(node.h);
        return {
            cols:1,
            rows:1,
            width:Math.round(Number.isFinite(explicitW) && explicitW > 24 ? explicitW : 480),
            height:Math.round(Number.isFinite(explicitH) && explicitH > 24 ? explicitH : 360),
            thumb:96,
            single:true,
        };
    }
    if(node?.type === NODE_TYPE_LOCAL_EDIT){
        // 局部编辑是表单型节点：尺寸由节点自身 w/h 决定（可拖拽调大小），
        // 不走媒体节点的单图/批量布局，否则卡片会溢出外框。
        const explicitW = Number(node.w);
        const explicitH = Number(node.h);
        return {
            cols:1,
            rows:1,
            width:Math.round(Number.isFinite(explicitW) && explicitW > 24 ? explicitW : LOCAL_EDIT_NODE_W),
            height:Math.round(Number.isFinite(explicitH) && explicitH > 24 ? explicitH : LOCAL_EDIT_NODE_H),
            thumb:96,
            single:true,
        };
    }
    if(node?.type === NODE_TYPE_LOOP){
        if(frameMemberSize) return {cols:1, rows:1, ...frameMemberSize, thumb:96, single:true};
        const explicitW = Number(node.w);
        const explicitH = Number(node.h);
        if(isSmartGroupCompactMember(node) && Number.isFinite(explicitW) && explicitW > 24 && Number.isFinite(explicitH) && explicitH > 24){
            return {cols:1, rows:1, width:Math.round(explicitW), height:Math.round(explicitH), thumb:96, single:true};
        }
        return {cols:1, rows:1, width:Math.round(Number(node.w) || smartLoopWidth(node)), height:Math.round(Math.max(Number(node.h) || 0, smartLoopHeight(node))), thumb:96, single:true};
    }
    const count = (images || []).length;
    const s = node?.type === NODE_TYPE_IMAGE || !node?.type ? mediaNodeDefaultScale(node) : (Number.isFinite(scale) && scale > 0 ? scale : 1);
    const pending = Number(node?.pending) > 0 || Boolean(node?.queued);
    if(count === 0 || pending){
        // 生成中（含逐张写回期间）：使用统一布局计算，占位图与完成图尺寸一致。
        // node.pending 会随任务完成递减，以提交时固化的 _batchTotal 为准，保证写回期间网格几何稳定。
        const total = Math.max(1, Math.min(8, Number(node?._batchTotal) || Number(node?.pending) || count || 1));
        const aspect = resolveImageAspect(node);
        
        // 智能分组框内的 pending 成员：使用与组网格一致的统一尺寸，组框包住成员
        if(node?.id && !layoutFrame && smartGroupContainingNode(node.id)){
            const pad = SMART_GROUP_LAYOUT.PADDING * 2;
            if(total > 1){
                const memberGrid = getBatchThumbGridSize(total);
                return {
                    cols:memberGrid.cols,
                    rows:memberGrid.rows,
                    visibleRows:Math.min(SMART_GROUP_MAX_VISIBLE_ROWS, memberGrid.rows),
                    width:memberGrid.gridW + pad,
                    height:memberGrid.gridH + pad,
                    thumb:BATCH_THUMB.WIDTH,
                    gridHeight:memberGrid.gridH,
                    pendingLock:true
                };
            }
            const memberSize = getUngroupedImageSize(aspect);
            return {cols:1, rows:1, width:memberSize.w, height:memberSize.h, thumb:memberSize.w, single:true, pendingLock:true};
        }
        
        // 批量：固定 4:3 缩略图网格（独立生成卡片：无 summary 行）
        // 与 pendingBoxSize / 完成阶段共用 BATCH_NODE_PAD_H/V，三阶段外框尺寸一致。
        // #84：pending 阶段额外加高 BATCH_STATUSBAR_H，容纳节点底部状态条（完成态不加）。
        if(total > 1){
            const grid = getBatchThumbGridSize(total);
            return {
                cols:grid.cols,
                rows:grid.rows,
                visibleRows:Math.min(SMART_GROUP_MAX_VISIBLE_ROWS, grid.rows),
                width:savedSmartNodeSize(node)?.width || grid.gridW + BATCH_NODE_PAD_H,
                height:(!frameMemberSize && window.canvasResultRetrieval?.batchHeight(node, grid)) || savedSmartNodeSize(node)?.height || grid.gridH + BATCH_NODE_PAD_V + BATCH_STATUSBAR_H,
                thumb:BATCH_THUMB.WIDTH,
                gridHeight:grid.gridH,
                ...layoutFrameBatchGrid(grid, frameMemberSize),
                pendingLock:true
            };
        }
        
        // 单图：原比例布局
        const layout = getSingleImageLayoutSize(aspect);
        return {
            cols:1,
            rows:1,
            width:layout.boxW,
            height:layout.boxH,
            ...frameMemberSize,
            thumb:layout.imgW,
            single:true,
            pendingLock:true
        };
    }
    if(count === 1 && !(Number(node?._batchTotal) > 1)) return {...singleImageLayout(images[0], node, s), ...frameMemberSize};
    const thumb = Math.round(MEDIA_GROUP_THUMB_BASE * s);
    const cell = thumb + 8;
    const PAD = 32; // group-node has 16px padding on each side
    const grid = images.find(img => img?.grid?.type === 'grid-split')?.grid;
    const explicitW = Number(node?.w);
    const explicitH = Number(node?.h);
    if(grid){
        const cols = Math.max(1, Number(grid.cols || 1));
        const rows = Math.max(1, Number(grid.rows || 1));
        const visibleRows = rows;
        if(Number.isFinite(explicitW) && explicitW > 40 && Number.isFinite(explicitH) && explicitH > 40){
            const fittedThumb = Math.max(28, Math.floor(Math.min((explicitW - PAD - (cols - 1) * 8) / cols, (explicitH - PAD - (visibleRows - 1) * 8) / visibleRows)));
            const gridHeight = mediaGroupGridHeight(images, cols, visibleRows, fittedThumb);
            return {cols, rows, visibleRows, width:Math.round(explicitW), height:Math.round(explicitH), thumb:fittedThumb, gridHeight};
        }
        const gridHeight = mediaGroupGridHeight(images, cols, visibleRows, thumb);
        return {cols, rows, visibleRows, width:Math.max(Math.round(226*s), cols * cell + PAD), height:gridHeight + PAD, thumb, gridHeight};
    }
    // 批量生图节点（提交时固化了 _batchTotal / _generationAspect）：完成阶段强制使用
    // 批量缩略图网格规范，且网格行列以提交时固化的 _batchTotal 为准（而非当前图片数）——
    // 占位 → 逐张写回 → 完成三个阶段几何恒定；部分失败只留空格不改变框尺寸，
    // 也不会因图片数与占位数不一致而溢出 / 浮出外框。
    const genAspect = node?._generationAspect;
    const batchTotal = Math.max(0, Math.min(8, Number(node?._batchTotal) || 0));
    const isBatchGenNode = batchTotal > 1 || (Number(genAspect?.w) > 0 && Number(genAspect?.h) > 0);
    if(isBatchGenNode){
        const gridCount = Math.max(2, batchTotal > 1 ? batchTotal : count);
        const genGrid = getBatchThumbGridSize(gridCount);
        const genBoxW = genGrid.gridW + BATCH_NODE_PAD_H;
        const genBoxH = (!frameMemberSize && window.canvasResultRetrieval?.batchHeight(node, genGrid)) || savedSmartNodeSize(node)?.height || genGrid.gridH + BATCH_NODE_PAD_V;
        return {cols:genGrid.cols, rows:genGrid.rows, visibleRows:Math.min(SMART_GROUP_MAX_VISIBLE_ROWS, genGrid.rows), width:savedSmartNodeSize(node)?.width || genBoxW, height:genBoxH, thumb:BATCH_THUMB.WIDTH, gridHeight:genGrid.gridH, ...layoutFrameBatchGrid(genGrid, frameMemberSize)};
    }
    const cols = Math.min(4, Math.max(2, Math.ceil(Math.sqrt(count))));
    const rows = Math.ceil(count / cols);
    const visibleRows = rows;
    if(Number.isFinite(explicitW) && explicitW > 40 && Number.isFinite(explicitH) && explicitH > 40){
        const fitted = groupImageGridLayout(count, explicitW, explicitH, thumb, PAD, 8, Math.min(count, 8));
        // 完成阶段与占位阶段共用同一比例：提交时固化的 _generationAspect 优先（用户
        // 要求“第一次取到图就固定尺寸、后面不再跳变”）；旧任务无固化比例时按真实图。
        const fixed = node?._generationAspect;
        let gridHeight;
        if(fixed && Number(fixed.w) > 0 && Number(fixed.h) > 0){
            const cellH = Math.round(fitted.thumb * Number(fixed.h) / Math.max(1, Number(fixed.w)));
            gridHeight = fitted.visibleRows * cellH + Math.max(0, fitted.visibleRows - 1) * 8;
        }else{
            gridHeight = mediaGroupGridHeight(images, fitted.cols, fitted.visibleRows, fitted.thumb);
        }
        // 显式框必须尊重双向拖拽；格子只拟合内容，不能反向改写外框。
        return {cols:fitted.cols, rows:fitted.rows, visibleRows:fitted.visibleRows, width:Math.round(explicitW), height:Math.round(explicitH), thumb:fitted.thumb, gridHeight};
    }
    // 自然比例路径以实际列宽收敛外框，避免竖图列出现空隙。
    const colWidths = mediaGridColumnWidths(images, cols, thumb);
    const width = Math.max(Math.round(226*s), colWidths.reduce((a, b) => a + b, 0) + (cols - 1) * 8 + PAD);
    const gridHeight = mediaGroupGridHeight(images, cols, visibleRows, thumb);
    return {cols, rows, visibleRows, width, height:gridHeight + PAD, thumb, gridHeight, colWidths};
}
function smartLoopCount(node){
    return Math.max(1, Math.min(100, Number(node?.count || 1) || 1));
}
function smartLoopWidth(node){
    return 340;
}
function smartLoopHeight(node){
    let h = 168;
    if(node?.imageInput) h += 72;
    if(node?.showPrompt) {
        const promptCount = Math.max(1, smartLoopPromptFieldValues(node).length);
        h += 94 + promptCount * 58 + smartLoopUpstreamPromptPreviewHeight(node);
    }
    h += smartNodeInputThumbsHeight(smartLoopPreviewImages(node));
    return h;
}
function fitSmartLoopNode(node){
    if(!node || node.type !== NODE_TYPE_LOOP) return;
    node.w = smartLoopWidth(node);
    node.h = smartLoopHeight(node);
}
function nodeRect(node){
    const layout = imageLayout(node.images || [], nodeScale(node), node);
    return {x:layout.x ?? (node.x || 0), y:layout.y ?? (node.y || 0), width:layout.width, height:layout.height};
}
function smartArrangeAtomicIds(ids){
    const out = new Set((ids || []).filter(id => canvasState.nodes.some(n => n.id === id)));
    let changed = true;
    while(changed){
        changed = false;
        canvasState.nodes.filter(isSmartGroupNode).forEach(group => {
            (group.items || []).forEach(itemId => {
                if(!out.has(itemId)) return;
                out.delete(itemId);
                out.add(group.id);
                changed = true;
            });
        });
    }
    return [...out];
}
function translateSmartNodeWithMembers(node, dx, dy, seen=new Set()){
    if(!node || seen.has(node.id)) return;
    seen.add(node.id);
    freezeIndependentSmartGroupGeometry(node);
    node.x = Math.round((Number(node.x) || 0) + dx);
    node.y = Math.round((Number(node.y) || 0) + dy);
    if(isSmartGroupNode(node)){
        smartGroupMembers(node).forEach(member => translateSmartNodeWithMembers(member, dx, dy, seen));
    }
}
function arrangeSelectedSmartNodes(){
    if(!canvas) return;
    const explicit = selectedNodeIds().filter(id => canvasState.nodes.some(n => n.id === id));
    if(!explicit.length) return;
    const ids = smartArrangeAtomicIds(explicit.length > 1 ? explicit : connectedSmartClusterIds(explicit[0]));
    if(ids.length < 2) return;
    pushUndo();
    const action = beginSmartNodeHumanEdit(smartHumanGeometryTargets(ids), ['x','y','w','h','scale']);
    if(!arrangeSmartIdsByConnections(ids)) return;
    finishSmartNodeHumanEdit(action);
    render();
    scheduleSave();
    toast(tr('smart.arrangedSelected'));
}
let smartNodeMenuPositionFrame = 0;
function positionSmartNodeFloatingMenus(){
    smartNodeMenuPositionFrame = 0;
    if(!world || !shell) return;
    const shellRect = shell.getBoundingClientRect();
    const margin = 12;
    const imageToolbar = syncSmartImageToolbar(shellRect);
    const menus = [...world.querySelectorAll('.image-node .smart-node-floating-menu')];
    if(imageToolbar) menus.push(imageToolbar.menu);
    menus.forEach(menu => {
        const onScreen = menu === imageToolbar?.menu;
        if(!onScreen){
            menu.style.removeProperty('left');
            menu.style.removeProperty('top');
        }
        const nodeEl = onScreen ? imageToolbar.anchor : menu.closest('.image-node');
        if(!onScreen && (!nodeEl?.classList.contains('selected') || world.classList.contains('smart-multi-selected'))) return;
        const nodeRect = nodeEl.getBoundingClientRect();
        const menuRect = menu.getBoundingClientRect();
        if(!nodeRect.width || !nodeRect.height || !menuRect.width || !menuRect.height) return;
        const minX = shellRect.left + margin;
        const maxX = shellRect.right - margin;
        const desiredCenter = nodeRect.left + nodeRect.width / 2;
        const clampCenter = value => Math.min(
            Math.max(value, minX + menuRect.width / 2),
            maxX - menuRect.width / 2
        );
        const clampTop = value => Math.min(
            Math.max(value, shellRect.top + margin),
            shellRect.bottom - margin - menuRect.height
        );
        const nameBadge = nodeEl.querySelector('.image-name-badge-outside');
        const nameRect = nameBadge && getComputedStyle(nameBadge).visibility !== 'hidden'
            ? nameBadge.getBoundingClientRect()
            : null;
        const uiBlockers = ['#composer','#minimap','.smart-top-left','.smart-title'].map(selector => {
            const element = document.querySelector(selector);
            if(!element || getComputedStyle(element).display === 'none' || getComputedStyle(element).visibility === 'hidden') return null;
            return element.getBoundingClientRect();
        }).filter(Boolean);
        const centerCandidates = [
            desiredCenter,
            // 给名称徽章保留零边距候选，避免窄视口下菜单擦碰节点归属标签。
            ...(nameRect ? [nameRect.left - menuRect.width / 2, nameRect.right + menuRect.width / 2] : []),
            ...uiBlockers.flatMap(rect => [
                rect.left - margin - menuRect.width / 2,
                rect.right + margin + menuRect.width / 2
            ])
        ].map(clampCenter).filter((value, index, values) => values.indexOf(value) === index);
        const topCandidates = [
            clampTop(Math.min(nodeRect.top, nameRect?.top ?? nodeRect.top) - menuRect.height - 12),
            clampTop(nodeRect.bottom + 12)
        ];
        const blockers = [nodeRect, nameRect, ...uiBlockers].filter(Boolean);
        const overlapArea = (left, top, rect) => {
            const width = Math.max(0, Math.min(left + menuRect.width, rect.right) - Math.max(left, rect.left));
            const height = Math.max(0, Math.min(top + menuRect.height, rect.bottom) - Math.max(top, rect.top));
            return width * height;
        };
        const candidates = [
            ...centerCandidates.flatMap(center => topCandidates.map(top => ({center, top}))),
            {
                center:clampCenter(nodeRect.right + margin + menuRect.width / 2),
                top:clampTop(nodeRect.top)
            },
            {
                center:clampCenter(nodeRect.left - margin - menuRect.width / 2),
                top:clampTop(nodeRect.top)
            },
            {
                center:clampCenter(nodeRect.right + margin + menuRect.width / 2),
                top:clampTop(nodeRect.top + menuRect.height + margin)
            },
            {
                center:clampCenter(nodeRect.left - margin - menuRect.width / 2),
                top:clampTop(nodeRect.top + menuRect.height + margin)
            }
        ];
        // 先保护 chrome 的可点击性和节点名称；覆盖节点本身只作为软约束。
        const score = candidate => {
            let nodeOverlap = 0;
            let badgeOverlap = 0;
            let chromeOverlap = 0;
            blockers.forEach((rect, index) => {
                const area = overlapArea(candidate.center - menuRect.width / 2, candidate.top, rect);
                if (index === 0) nodeOverlap += area;
                else if (index === 1 && nameRect) badgeOverlap += area;
                else chromeOverlap += area;
            });
            return [chromeOverlap, badgeOverlap, nodeOverlap, Math.abs(candidate.center - desiredCenter)];
        };
        const betterScore = (a, b) => {
            for (let i = 0; i < a.length; i++) {
                if (a[i] !== b[i]) return a[i] < b[i];
            }
            return false;
        };
        const position = candidates.reduce((best, candidate) => betterScore(score(candidate), score(best)) ? candidate : best, candidates[0]);
        const centerX = position.center;
        const screenTop = position.top;
        if(onScreen){
            menu.style.left = `${centerX}px`;
            menu.style.top = `${screenTop}px`;
            smartImageToolbar.positionPopup(menu);
            return;
        }
        const scaleX = nodeRect.width / Math.max(1, nodeEl.offsetWidth);
        const scaleY = nodeRect.height / Math.max(1, nodeEl.offsetHeight);
        menu.style.left = `${(centerX - nodeRect.left) / Math.max(scaleX, 0.001)}px`;
        menu.style.top = `${(screenTop - nodeRect.top) / Math.max(scaleY, 0.001)}px`;
    });
    if(typeof repositionImageToolColor === 'function') repositionImageToolColor();
}
function scheduleSmartNodeFloatingMenuPosition(){
    if(smartNodeMenuPositionFrame) return;
    smartNodeMenuPositionFrame = requestAnimationFrame(positionSmartNodeFloatingMenus);
}
// #238 Perf(W1): on zoom settle, re-tier rendered canvas previews (img src /
// video poster) without re-rendering nodes.
let previewLodTimer = null;
function schedulePreviewLodRefresh(){
    if(previewLodTimer) clearTimeout(previewLodTimer);
    previewLodTimer = setTimeout(refreshCanvasPreviewLodWidths, 200);
}
function refreshCanvasPreviewLodWidths(){
    previewLodTimer = null;
    const dpr = window.devicePixelRatio || 1;
    world.querySelectorAll('img[data-preview-src], video[data-video-preview="1"][poster]').forEach(el => {
        const cssW = parseFloat(el.style.width) || el.offsetWidth || 0;
        const cssH = parseFloat(el.style.height) || el.offsetHeight || 0;
        const tier = mediaPreviewTierFor(Math.max(cssW, cssH), viewport.scale, dpr);
        if(el.tagName === 'IMG'){
            const current = el.getAttribute('data-preview-src') || el.getAttribute('src') || '';
            const next = setPreviewUrlWidth(current, tier);
            if(next && next !== current){
                el.setAttribute('data-preview-src', next);
                el.src = next;
            }
        } else {
            const poster = el.getAttribute('poster') || '';
            const next = setPreviewUrlWidth(poster, tier);
            if(next && next !== poster) el.setAttribute('poster', next);
        }
    });
}
// #238: hover-to-play for canvas video previews (muted, looping); the click
// play button keeps the existing controls-activation path untouched.
shell.addEventListener('pointerover', event => {
    const video = event.target?.closest?.('video[data-video-preview="1"]');
    if(!video || video.dataset.hoverPlaying === '1') return;
    video.dataset.hoverPlaying = '1';
    video.muted = true;
    video.loop = true;
    const playing = video.play();
    if(playing?.catch) playing.catch(error => { /* #348: hover 试播被策略/源拒绝——控件仍在，点击可正式播放 */ });
});
shell.addEventListener('pointerout', event => {
    const video = event.target?.closest?.('video[data-video-preview="1"]');
    if(!video || video.dataset.hoverPlaying !== '1') return;
    if(event.relatedTarget && video.contains(event.relatedTarget)) return;
    video.dataset.hoverPlaying = '';
    video.pause();
    try { video.currentTime = 0; } catch(error) { /* #348: 防御性——复位播放位置失败不影响 hover 试播状态清理 */ }
});
function applyViewport(){
    world.style.transform = `translate(${viewport.x}px, ${viewport.y}px) scale(${viewport.scale})`;
    schedulePreviewLodRefresh();
    world.classList.toggle('canvas-agent-overview', viewport.scale < 0.6);
    if(isProjectCanvasData()) persistProjectViewport();
    // world 被 transform:scale 缩放后，其内部带 backdrop-filter 的卡片（参数设置/合成卡等）
    // 会被部分浏览器（Chrome/Edge 等 Blink 内核）当作独立合成层先按 1x 栅格化、再整体缩放，
    // 缩小时位图被降采样 → 组件发虚。缩放态下关闭这些 backdrop-filter（底色本身已接近不透明，
    // 观感几乎无差），让卡片随矢量重新栅格化，保持清晰。
    world.classList.toggle('canvas-scaled', Math.abs(viewport.scale - 1) > 0.001);
    shell.style.backgroundSize = '24px 24px';
    shell.style.backgroundPosition = '0 0';
    renderMinimap();
    scheduleSmartNodeFloatingMenuPosition();
}

// #262 全局任务总控台 reveal：URL focus_node 定位产物节点——选中并居中（画布加载完成后调用）。
function focusRevealNode(nodeId){
    const node = canvasState.nodes.find(n => n.id === nodeId);
    const el = world.querySelector(`[data-id="${nodeId}"]`);
    if(!node || !el) return false;
    canvasState.selectedId = nodeId;
    canvasState.selectedIds = [nodeId];
    const cx = Number(node.x) + el.offsetWidth / 2;
    const cy = Number(node.y) + el.offsetHeight / 2;
    const rect = shell.getBoundingClientRect();
    viewport.x = rect.width / 2 - cx * viewport.scale;
    viewport.y = rect.height / 2 - cy * viewport.scale;
    applyViewport();
    render();
    return true;
}
function screenToWorld(event){
    const rect = shell.getBoundingClientRect();
    return {
        x:(event.clientX - rect.left - viewport.x) / viewport.scale,
        y:(event.clientY - rect.top - viewport.y) / viewport.scale
    };
}
function canvasWheelZoomFactor(event, pageSize){
    const unit = event.deltaMode === 1 ? 40 : event.deltaMode === 2 ? pageSize : 1;
    const isMac = /^Mac/.test(navigator.platform || '');
    // #336：灵敏度 0.0008 → 0.0005（每格滚轮 zoom 因子 exp(0.08)=1.083 → exp(0.05)=1.051，
    // 约降 37%）；两指平移/滚轮语义不变（#328 裁决保持）。
    const sensitivity = 0.0005;
    const macMultiplier = isMac ? 1.15 : 1;
    return Math.exp(-event.deltaY * unit * sensitivity * macMultiplier);
}
function viewportCenter(){
    return {
        x:(shell.clientWidth / 2 - viewport.x) / viewport.scale,
        y:(shell.clientHeight / 2 - viewport.y) / viewport.scale
    };
}
function frameSmartCanvasContentIfNeeded(){
    const compactViewport = Number(shell?.clientWidth || window.innerWidth || 0) < 720;
    if(!shell || !canvasState.nodes.length || (!compactViewport && (viewport.x !== 0 || viewport.y !== 0 || viewport.scale !== 1))) return false;
    const content = canvasState.nodes
        .filter(node => node.id !== SMART_LOG_PREVIEW_NODE_ID)
        .map(nodeRect)
        .filter(rect => rect.width > 0 && rect.height > 0);
    if(!content.length) return false;

    const drawerOpen = smartHistoryModal?.classList.contains('open');
    const safe = {
        left:32,
        top:86,
        right:Math.max(32, shell.clientWidth - 32),
        bottom:Math.max(180, shell.clientHeight - (drawerOpen ? 300 : 92)),
    };
    const contentIsReadable = content.some(rect => {
        const screen = {
            left:rect.x * viewport.scale + viewport.x,
            top:rect.y * viewport.scale + viewport.y,
            right:(rect.x + rect.width) * viewport.scale + viewport.x,
            bottom:(rect.y + rect.height) * viewport.scale + viewport.y,
        };
        const overlapW = Math.max(0, Math.min(screen.right, safe.right) - Math.max(screen.left, safe.left));
        const overlapH = Math.max(0, Math.min(screen.bottom, safe.bottom) - Math.max(screen.top, safe.top));
        const overlap = (overlapW * overlapH) / Math.max(1, (screen.right - screen.left) * (screen.bottom - screen.top));
        const centerX = (screen.left + screen.right) / 2;
        const centerY = (screen.top + screen.bottom) / 2;
        return overlap >= 0.55 && centerX >= safe.left && centerX <= safe.right && centerY >= safe.top && centerY <= safe.bottom;
    });
    if(contentIsReadable) return false;

    const bounds = content.reduce((acc, rect) => ({
        left:Math.min(acc.left, rect.x),
        top:Math.min(acc.top, rect.y),
        right:Math.max(acc.right, rect.x + rect.width),
        bottom:Math.max(acc.bottom, rect.y + rect.height),
    }), {left:Infinity, top:Infinity, right:-Infinity, bottom:-Infinity});
    const contentW = Math.max(1, bounds.right - bounds.left);
    const contentH = Math.max(1, bounds.bottom - bounds.top);
    const availableW = Math.max(320, safe.right - safe.left - 64);
    const availableH = Math.max(240, safe.bottom - safe.top - 64);
    viewport.scale = Math.min(1, availableW / (contentW + 96), availableH / (contentH + 96));
    viewport.scale = Math.max(0.55, safeScale(viewport.scale));
    const centerX = (bounds.left + bounds.right) / 2;
    const centerY = (bounds.top + bounds.bottom) / 2;
    viewport.x = (safe.left + safe.right) / 2 - centerX * viewport.scale;
    viewport.y = (safe.top + safe.bottom) / 2 - centerY * viewport.scale;
    applyViewport();
    return true;
}
function renderMinimap(){
    if(!minimapContent || !minimapViewport) return;
    if(smartArrangeBtn) smartArrangeBtn.disabled = selectedNodeIds().length < 2;
    if(smartBatchRenameBtn) smartBatchRenameBtn.disabled = selectedNodeIds().length < 2;
    const width = minimapContent.clientWidth || 170;
    const height = minimapContent.clientHeight || 108;
    const viewW = shell.clientWidth / viewport.scale;
    const viewH = shell.clientHeight / viewport.scale;
    const viewX = -viewport.x / viewport.scale;
    const viewY = -viewport.y / viewport.scale;
    const rects = canvasState.nodes.filter(n => n.id !== SMART_LOG_PREVIEW_NODE_ID).map(nodeRect);
    rects.push({x:viewX, y:viewY, width:viewW, height:viewH});
    const minX = Math.min(...rects.map(r => r.x), -200);
    const minY = Math.min(...rects.map(r => r.y), -200);
    const maxX = Math.max(...rects.map(r => r.x + r.width), viewX + viewW + 200);
    const maxY = Math.max(...rects.map(r => r.y + r.height), viewY + viewH + 200);
    const scale = Math.min(width / Math.max(1, maxX - minX), height / Math.max(1, maxY - minY));
    const offsetX = (width - (maxX - minX) * scale) / 2;
    const offsetY = (height - (maxY - minY) * scale) / 2;
    smartMinimapState = {minX, minY, scale, offsetX, offsetY, width, height};
    const project = r => ({
        left:offsetX + (r.x - minX) * scale,
        top:offsetY + (r.y - minY) * scale,
        width:Math.max(4, r.width * scale),
        height:Math.max(4, r.height * scale)
    });
    const nodeHtml = rects.slice(0, -1).map(r => {
        const p = project(r);
        return `<div class="minimap-node" style="left:${p.left}px;top:${p.top}px;width:${p.width}px;height:${p.height}px"></div>`;
    }).join('');
    const view = project({x:viewX, y:viewY, width:viewW, height:viewH});
    minimapContent.innerHTML = `${nodeHtml}<div id="minimapViewport" class="smart-minimap-viewport" style="left:${view.left}px;top:${view.top}px;width:${view.width}px;height:${view.height}px"></div>`;
    minimapViewport = document.getElementById('minimapViewport');
}
function minimapEventToWorld(event){
    if(!smartMinimapState) renderMinimap();
    const state = smartMinimapState;
    if(!state) return viewportCenter();
    const rect = minimapContent.getBoundingClientRect();
    const mx = event.clientX - rect.left;
    const my = event.clientY - rect.top;
    return {
        x:state.minX + (mx - state.offsetX) / Math.max(0.0001, state.scale),
        y:state.minY + (my - state.offsetY) / Math.max(0.0001, state.scale)
    };
}
function centerViewportOnWorldPoint(point){
    viewport.x = shell.clientWidth / 2 - point.x * viewport.scale;
    viewport.y = shell.clientHeight / 2 - point.y * viewport.scale;
    applyViewport();
}
const SMART_EDGE_REVEAL_MS = 8000;
const smartEdgeReveal = document.getElementById('smartEdgeReveal');
const smartEdgeRevealLabel = document.getElementById('smartEdgeRevealLabel');
function hideSmartEdgeReveal(){
    if(!smartEdgeReveal) return;
    clearTimeout(smartEdgeRevealTimer);
    smartEdgeRevealNodeId = '';
    smartEdgeReveal.classList.remove('visible');
}
function smartEdgeRevealPlacement(node){
    const rect = nodeRect(node);
    if(!rect || !shell) return null;
    const cx = (rect.x + rect.width / 2) * viewport.scale + viewport.x;
    const cy = (rect.y + rect.height / 2) * viewport.scale + viewport.y;
    const w = shell.clientWidth;
    const h = shell.clientHeight;
    const margin = 18;
    if(cx >= 0 && cx <= w && cy >= 0 && cy <= h) return null;
    const dx = cx - w / 2;
    const dy = cy - h / 2;
    const primary = Math.abs(dx) / Math.max(1, w) >= Math.abs(dy) / Math.max(1, h);
    if(primary) return {left: dx > 0 ? w - margin : margin, top: h / 2, side: dx > 0 ? 'right' : 'left'};
    return {left: w / 2, top: dy > 0 ? h - margin : margin, side: dy > 0 ? 'bottom' : 'top'};
}
function requestSmartEdgeReveal(node){
    if(!node?.id || !smartEdgeReveal) return;
    const live = liveSmartNode(node);
    if(!live || !canvasState.nodes.some(n => n.id === live.id)) return;
    animateSmartGenerationResult(live);
    const placement = smartEdgeRevealPlacement(live);
    if(!placement) return;
    const isVideo = live.outputKind === 'video';
    const isAudio = live.outputKind === 'audio';
    const count = (live.images || []).length;
    if(smartEdgeRevealNodeId === live.id && smartEdgeReveal.classList.contains('visible')){
        clearTimeout(smartEdgeRevealTimer);
        smartEdgeRevealTimer = setTimeout(hideSmartEdgeReveal, SMART_EDGE_REVEAL_MS);
        return;
    }
    smartEdgeRevealNodeId = live.id;
    if(smartEdgeRevealLabel){
        const kind = isVideo ? tr('smart.kindVideo') : isAudio ? tr('smart.kindAudio') : tr('smart.kindImage');
        smartEdgeRevealLabel.textContent = count > 1 ? trf('smart.edgeRevealNewMultiple', {k: kind, n: count}) : trf('smart.edgeRevealNewOne', {k: kind});
    }
    smartEdgeReveal.style.left = `${placement.left}px`;
    smartEdgeReveal.style.top = `${placement.top}px`;
    smartEdgeReveal.classList.add('visible');
    clearTimeout(smartEdgeRevealTimer);
    smartEdgeRevealTimer = setTimeout(hideSmartEdgeReveal, SMART_EDGE_REVEAL_MS);
}
function animateSmartGenerationResult(node){
    if(!node?.id || !world) return;
    requestAnimationFrame(() => {
        const element = [...world.querySelectorAll('.image-node[data-id]')]
            .find(item => item.dataset.id === String(node.id));
        if(!element) return;
        element.classList.remove('generation-result-enter');
        void element.offsetWidth;
        element.classList.add('generation-result-enter');
        setTimeout(() => element.classList.remove('generation-result-enter'), 420);
    });
}
function jumpToSmartEdgeRevealNode(){
    const id = smartEdgeRevealNodeId;
    hideSmartEdgeReveal();
    if(!id) return;
    const node = canvasState.nodes.find(n => String(n.id) === String(id));
    if(!node) return;
    canvasState.selectedId = node.id;
    canvasState.selectedIds = [];
    canvasState.selectedImage = {nodeId:'', index:-1};
    centerViewportOnWorldPoint({x:Number(node.x || 0) + 120, y:Number(node.y || 0) + 100});
    render();
}
function fitBoundsViewport(bounds){
    if(!bounds) return;
    const pad = 160;
    const minX = bounds.min_x;
    const minY = bounds.min_y;
    const maxX = bounds.max_x;
    const maxY = bounds.max_y;
    const width = Math.max(1, maxX - minX + pad * 2);
    const height = Math.max(1, maxY - minY + pad * 2);
    const nextScale = Math.max(0.06, Math.min(0.82, (shell.clientWidth - 80) / width, (shell.clientHeight - 80) / height));
    const cx = (minX + maxX) / 2;
    const cy = (minY + maxY) / 2;
    viewport.scale = nextScale;
    viewport.x = shell.clientWidth / 2 - cx * viewport.scale;
    viewport.y = shell.clientHeight / 2 - cy * viewport.scale;
    applyViewport();
}
function fitAllNodesViewport(){
    if(!canvasState.nodes.length){
        viewport.scale = 0.45;
        viewport.x = shell.clientWidth / 2;
        viewport.y = shell.clientHeight / 2;
        applyViewport();
        return;
    }
    const rects = canvasState.nodes.map(nodeRect);
    const minX = Math.min(...rects.map(r => r.x));
    const minY = Math.min(...rects.map(r => r.y));
    const maxX = Math.max(...rects.map(r => r.x + r.width));
    const maxY = Math.max(...rects.map(r => r.y + r.height));
    const pad = 160;
    const width = Math.max(1, maxX - minX + pad * 2);
    const height = Math.max(1, maxY - minY + pad * 2);
    const nextScale = Math.max(0.06, Math.min(0.82, (shell.clientWidth - 80) / width, (shell.clientHeight - 80) / height));
    const cx = (minX + maxX) / 2;
    const cy = (minY + maxY) / 2;
    viewport.scale = nextScale;
    viewport.x = shell.clientWidth / 2 - cx * viewport.scale;
    viewport.y = shell.clientHeight / 2 - cy * viewport.scale;
    applyViewport();
}
function enterZoomPreview(){
    if(zoomPreviewState) return;
    zoomPreviewState = {...viewport};
    shell.classList.add('zoom-preview');
    closeCreateMenu();
    fitAllNodesViewport();
}
function exitZoomPreview(point=null){
    if(!zoomPreviewState) return false;
    const prev = zoomPreviewState;
    zoomPreviewState = null;
    shell.classList.remove('zoom-preview');
    viewport.scale = prev.scale;
    if(point){
        viewport.x = shell.clientWidth / 2 - point.x * viewport.scale;
        viewport.y = shell.clientHeight / 2 - point.y * viewport.scale;
    } else {
        viewport.x = prev.x;
        viewport.y = prev.y;
    }
    applyViewport();
    return true;
}
function exitZoomPreviewToNode(nodeId){
    if(!zoomPreviewState) return false;
    const node = canvasState.nodes.find(n => n.id === nodeId);
    if(!node) return exitZoomPreview();
    const prev = zoomPreviewState;
    const rect = nodeRect(node);
    const cx = rect.x + rect.width / 2;
    const cy = rect.y + rect.height / 2;
    const fitW = Math.max(1, shell.clientWidth - 160);
    const fitH = Math.max(1, shell.clientHeight - 160);
    const fitScale = Math.min(
        ZOOM_PREVIEW_NODE_MAX_SCALE,
        fitW / Math.max(1, rect.width),
        fitH / Math.max(1, rect.height)
    );
    const readableScale = Math.min(ZOOM_PREVIEW_NODE_MAX_SCALE, Math.max(ZOOM_PREVIEW_NODE_DEFAULT_SCALE, fitScale));
    zoomPreviewState = null;
    shell.classList.remove('zoom-preview');
    viewport.scale = Math.max(safeScale(prev.scale), readableScale);
    viewport.x = shell.clientWidth / 2 - cx * viewport.scale;
    viewport.y = shell.clientHeight / 2 - cy * viewport.scale;
    applyViewport();
    return true;
}
function toggleZoomPreview(){
    if(zoomPreviewState) exitZoomPreview();
    else enterZoomPreview();
}
function imageProviders(){
    return (apiProviders || []).filter(p => p.enabled !== false && (p.image_models || []).length);
}
function primaryProviderId(){
    // Match get_primary_provider_id (including providers with no image models).
    const providers = apiProviders || [];
    return (providers.find(p => p.primary && p.enabled !== false)
        || providers.find(p => p.enabled !== false) || providers[0])?.id || 'volcengine';
}
function volcengineProvider(){
    return (apiProviders || []).find(p => p.id === 'volcengine') || {id:'volcengine', name:'火山引擎'};
}
function runningHubProvider(){
    return (apiProviders || []).find(p => p.id === 'runninghub' && p.enabled !== false) || null;
}
function runningHubEntries(kind){
    const provider = runningHubProvider();
    if(kind === 'model'){
        return (provider?.image_models || []).map(model => ({
            id:String(model || '').trim(),
            title:String(model || '').trim(),
            enabled:true
        })).filter(item => item.id);
    }
    const key = 'rh_apps';
    return Array.isArray(provider?.[key]) ? provider[key].filter(item => item?.enabled !== false && item?.hidden !== true) : [];
}
function runningHubEntryId(entry, kind){
    if(kind === 'model') return String(entry?.id || entry?.model || entry?.title || '').trim();
    return String(entry?.appId || entry?.webappId || entry?.id || '').trim();
}
function runningHubEntryLabel(entry, kind){
    const id = runningHubEntryId(entry, kind);
    if(kind === 'model') return entry?.title || entry?.name || id;
    return entry?.title || entry?.name || `AI App ${id}`;
}
function runningHubEntryKey(kind, id){
    return `${kind}:${String(id || '').trim()}`;
}
function parseRunningHubEntryKey(value){
    const text = String(value || '').trim();
    const match = text.match(/^(app|model):(.+)$/);
    return match ? {kind:match[1], id:match[2].trim()} : null;
}
function runningHubAllEntries(){
    return [
        ...runningHubEntries('model').map(entry => ({kind:'model', id:runningHubEntryId(entry, 'model'), entry})).filter(x => x.id),
        ...runningHubEntries('app').map(entry => ({kind:'app', id:runningHubEntryId(entry, 'app'), entry})).filter(x => x.id),
    ];
}
function selectedRunningHubRef(sourceSettings=settings){
    const all = runningHubAllEntries();
    sourceSettings = sourceSettings || settings;
    const parsed = parseRunningHubEntryKey(sourceSettings.rhConfigKey || '');
    let ref = parsed ? all.find(item => item.kind === parsed.kind && item.id === parsed.id) : null;
    if(!ref && all.length) ref = all[0];
    if(ref && sourceSettings === settings) settings.rhConfigKey = runningHubEntryKey(ref.kind, ref.id);
    return ref || null;
}
function rhEntryFields(entry){
    return Array.isArray(entry?.fields) ? entry.fields : [];
}
function runningHubSelectedModel(sourceSettings=settings){
    const ref = selectedRunningHubRef(sourceSettings);
    return ref?.kind === 'model' ? ref.id : '';
}
function runningHubModelApiSettings(sourceSettings=settings){
    const model = runningHubSelectedModel(sourceSettings);
    return {...(sourceSettings || settings), engine:'api', apiKind:'image', provider_id:'runninghub', model};
}
function rhUsableFields(fields){
    const list = Array.isArray(fields) ? fields : [];
    if(!list.length) return [];
    const enabled = list.filter(f => f.enabled === true);
    return enabled.length ? enabled : list;
}
function rhActiveFields(sourceSettings=settings){
    const ref = selectedRunningHubRef(sourceSettings);
    let fields = rhEntryFields(ref?.entry);
    fields = rhUsableFields(fields);
    return sortRunningHubFields(fields);
}
function runningHubRunNeedsPrompt(sourceSettings=settings){
    if((sourceSettings || settings).engine !== 'runninghub') return true;
    if(runningHubSelectedModel(sourceSettings)) return true;
    const fields = rhActiveFields(sourceSettings);
    const promptFields = fields.filter(field => rhFieldRole(field) === 'prompt');
    if(!promptFields.length) return false;
    return promptFields.some(field => field.required === true && !rhDefaultValue(field).trim());
}
function smartRunNeedsPrompt(sourceSettings=settings){
    sourceSettings = sourceSettings || settings;
    if(sourceSettings.engine === 'runninghub') return runningHubRunNeedsPrompt(sourceSettings);
    return true;
}
function sortRunningHubFields(fields){
    return [...(fields || [])].sort((a, b) => {
        const ak = rhFieldKind(a), bk = rhFieldKind(b);
        if(ak === 'image' && bk === 'image'){
            const ao = Number(a.imageOrder) || 9999;
            const bo = Number(b.imageOrder) || 9999;
            if(ao !== bo) return ao - bo;
        }
        if(ak === 'image' && bk !== 'image') return -1;
        if(ak !== 'image' && bk === 'image') return 1;
        return String(a.nodeId || '').localeCompare(String(b.nodeId || ''), undefined, {numeric:true}) || String(a.fieldName || '').localeCompare(String(b.fieldName || ''));
    });
}
function chatApiProviders(){
    return (apiProviders || []).filter(p => p.enabled !== false && (p.chat_models || []).length);
}
function orderedProviderModels(provider, field, kind){
    if(!provider || provider.enabled === false) return [];
    const models = Array.isArray(provider[field]) ? provider[field].filter(Boolean) : [];
    const recommended = provider.recommended_models?.[kind];
    // A fetched recommendation is only a default hint. It must already be
    // in the user's selected active list before it can appear on the canvas.
    const preferred = recommended && models.includes(recommended) ? recommended : models[0];
    return [...new Set([preferred, ...models].filter(Boolean))];
}
// 模型展示名：优先 provider.model_names（桥豆麻衣酱友好名），否则回退原始模型 ID。
function modelDisplayName(provider, model){
    const raw = String(model ?? '');
    if(provider?.model_names && Object.prototype.hasOwnProperty.call(provider.model_names, raw)){
        const label = String(provider.model_names[raw] ?? '').trim();
        if(label && label !== raw) return label;
    }
    return raw;
}
function providerModelNameLookup(provider){
    return (value) => modelDisplayName(provider, value);
}
function resolveChatProviderId(providerId=''){
    const providers = chatApiProviders();
    const wanted = String(providerId || '').trim();
    // #349：配过的平台不在列表里（被删、改名）时，以前会抓第一个顶上，会话就悄悄发给别家了。
    // 现在照原值传：后端认不出会直接报「未找到 API 平台：xxx」，错误里带的是真名字。
    if(wanted) return wanted;
    return providers[0]?.id || '';
}

function providerChatModels(providerId){
    const provider = chatApiProviders().find(p => p.id === providerId);
    return orderedProviderModels(provider, 'chat_models', 'chat');
}
function resolveChatModel(model='', providerId=''){
    const models = providerChatModels(resolveChatProviderId(providerId));
    return models.includes(model) ? model : (models[0] || model || 'gpt-5.4');
}
function chatProviderOptions(selectedId=''){
    const selected = resolveChatProviderId(canvasState.selectedId);
    return chatApiProviders().map(provider => `<option value="${escapeHtml(provider.id)}" ${provider.id === selected ? 'selected' : ''}>${escapeHtml(provider.name || provider.id)}</option>`).join('');
}
function chatModelOptions(selectedModel='', providerId=''){
    const selectedProvider = resolveChatProviderId(providerId);
    const models = providerChatModels(selectedProvider);
    const selected = resolveChatModel(selectedModel, selectedProvider);
    return models.map(model => `<option value="${escapeHtml(model)}" ${model === selected ? 'selected' : ''}>${escapeHtml(model)}</option>`).join('');
}
function apiProviderById(providerId){
    const id = String(providerId || '').trim().toLowerCase() || primaryProviderId();
    return (apiProviders || []).find(p => p.id === id) || null;
}
function imageProviderSelection(sourceSettings=settings){
    // The dedicated Volcengine engine is an explicit provider choice, like
    // the RunningHub/ModelScope selections translated by their own adapters.
    const providerId = sourceSettings.engine === 'volcengine' ? 'volcengine' : String(sourceSettings.provider_id || '').trim().toLowerCase();
    const missingProvider = providerId ? '' : tr('smart.imageProviderRequired');
    const provider = providerId ? apiProviderById(providerId) : null;
    const providerName = provider?.name || (providerId === 'volcengine' ? volcengineProvider().name : providerId);
    const models = orderedProviderModels(provider, 'image_models', 'image');
    const savedModel = sourceSettings.model || '';
    const selectedModel = models.includes(savedModel) ? savedModel : '';
    const matchingProviders = savedModel && !selectedModel
        ? [...new Set(imageProviders().filter(p => p.image_models.includes(savedModel)).map(p => p.name || p.id))]
        : [];
    const staleModel = providerId && savedModel && !selectedModel
        ? trf(matchingProviders.length ? 'smart.imageModelSwitchProvider' : 'smart.imageModelNotEnabled', {model:savedModel, providers:matchingProviders.join(' / ')})
        : '';
    const noModels = providerId && !models.length ? trf('smart.imageProviderNoModels', {provider:providerName}) : '';
    const error = [missingProvider, staleModel, noModels].filter(Boolean).join(' ');
    return {providerId, providerName, missingProvider, models, selectedModel, staleModel, noModels, error};
}
function smartHistoryImageModelSelection(sourceSettings){
    const engine = normalizeSmartOnlineEngine(sourceSettings.engine);
    if(!isApiLikeEngine(engine) || sourceSettings.apiKind === 'video') return null;
    return imageProviderSelection({...sourceSettings, engine});
}
function imageGenerationSelectionError(runSettings){
    if(isApiLikeEngine(runSettings.engine) && runSettings.apiKind !== 'video') return imageProviderSelection(runSettings).error;
    return '';
}
function sanitizeSmartApiSelection(target=settings){
    if(!target || typeof target !== 'object') return target;
    if(target.engine === 'volcengine'){
        if(target.apiKind === 'video'){
            target.videoProvider = 'volcengine';
            const models = volcengineVideoModels();
            if(!models.includes(target.videoModel)) target.videoModel = models[0] || '';
        }
        return target;
    }
    clearVolcengineSelectionOutsideVolcengine(target);
    if((target.engine || 'api') === 'api' && (target.apiKind || 'image') !== 'video'){
        const allowAuto = isGptImageAutoSizeModel(target.model);
        if(!target.resolution) target.resolution = allowAuto ? defaultSmartApiResolution(target.model) : '1k';
        if(!allowAuto && target.resolution === 'auto') target.resolution = '1k';
    }
    if(target.videoProvider){
        const models = providerVideoModels(target.videoProvider);
        if(models.length && !models.includes(target.videoModel)) target.videoModel = models[0] || '';
    }
    return target;
}
function modelscopeProvider(){
    return (apiProviders || []).find(p => p.id === 'modelscope' && p.enabled !== false) || null;
}
function modelscopeImageModels(){
    return modelscopeProvider()?.image_models || [];
}
function videoApiProviders(){
    return (apiProviders || []).filter(p => p.enabled !== false && p.id !== 'volcengine' && (p.video_models || []).length);
}
function videoProviderById(providerId){
    if(providerId === 'volcengine') return volcengineProvider();
    return videoApiProviders().find(p => p.id === providerId) || videoApiProviders()[0] || null;
}
function providerVideoModels(providerId){
    if(providerId === 'volcengine') return volcengineVideoModels();
    const provider = videoApiProviders().find(p => p.id === providerId);
    return orderedProviderModels(provider, 'video_models', 'video');
}
function volcengineVideoModels(){
    return orderedProviderModels(apiProviderById('volcengine'), 'video_models', 'video');
}
function renderVideoProviderControl(providers){
    const current = (providers || []).find(p => p.id === settings.videoProvider) || videoProviderById(settings.videoProvider);
    return `<div class="smart-control provider-control">
        <button class="smart-pill" type="button"><svg class="ico" aria-hidden="true"><use href="#i-plug-zap"/></svg><span class="sub">${escapeHtml(current?.name || settings.videoProvider || tr('smart.platform'))}</span></button>
        <div class="smart-popover compact-popover">
            <div class="smart-popover-title">${escapeHtml(tr('smart.videoPlatform'))}</div>
            <div class="model-list">
                ${providers.map(p => `<button type="button" class="direct-option ${p.id === settings.videoProvider ? 'active' : ''}" data-smart-param="videoProvider" data-smart-value="${escapeHtml(p.id)}"><span>${escapeHtml(p.name || p.id)}</span></button>`).join('') || `<div class="muted-note">${escapeHtml(tr('smart.noVideoPlatform'))}</div>`}
            </div>
        </div>
    </div>`;
}
function modelSearchInputHtml(param, count){
    const countText = Number(count) > 0 ? ` <span class="model-search-count">${Number(count)}</span>` : '';
    return `<label class="model-search-row">
        <svg class="ico" aria-hidden="true"><use href="#i-search"/></svg>
        <input type="search" class="model-search-input" data-model-search="${escapeHtml(param)}" autocomplete="off" spellcheck="false" placeholder="${escapeHtml(tr('smart.searchModel'))}" aria-label="${escapeHtml(tr('smart.searchModel'))}">
        ${countText}
    </label>`;
}
function videoAdapterHint(model){
    const m = String(model ?? '').toLocaleLowerCase();
    if (m.startsWith('kling-v1') || m.startsWith('kling-video-v1') || m.startsWith('kling-v3') || m === 'kling-video-v3' || m.startsWith('kling-omni')) return '';
    if (m.startsWith('veo')) return '';
    if (m.startsWith('wan2') || m.startsWith('wanx')) return '';
    if (m.startsWith('doubao-seedance') || m.startsWith('seedance') || m.startsWith('grok-video') || m.startsWith('grok-imagine-video') || m.startsWith('grok-1.5-video') || m.startsWith('minimax-hailuo') || m === 'hailuo-video' || m.startsWith('sora-2') || m === 'sora2') return '';
    return '';
}
function searchableModelOptions(models, param, selected, emptyText, labelFor=(value => value)){
    const list = Array.isArray(models) ? models : [];
    const options = list.map(value => {
        const rawValue = String(value ?? '');
        const label = String(labelFor(value) ?? rawValue);
        const searchable = `${rawValue} ${label}`.toLocaleLowerCase();
        const hint = param === 'videoModel' ? videoAdapterHint(rawValue) : '';
        return `<button type="button" class="direct-option ${rawValue === String(selected ?? '') ? 'active' : ''}" data-smart-param="${escapeHtml(param)}" data-smart-value="${escapeHtml(rawValue)}" data-model-option="${escapeHtml(rawValue)}" ${hint ? 'data-unadapted="1"' : ''}>${escapeHtml(label)}${hint ? `<span class="model-adapt-badge">${escapeHtml(hint)}</span>` : ''}</button>`;
    }).join('');
    return `${modelSearchInputHtml(param, list.length)}
        <div class="model-list" data-model-options="${escapeHtml(param)}">
            ${options || `<div class="muted-note">${escapeHtml(emptyText)}</div>`}
            <div class="model-search-empty" data-model-search-empty hidden>${escapeHtml(tr('smart.modelSearchEmpty'))}</div>
        </div>`;
}
function renderVideoRoutingControl(){
    // 自动路由为默认无感行为：按视频参数自动选择兼容模型。
    // 不再渲染显式切换开关；用户主动点选服务商或模型时即切换为固定（manual）。
    return '';
}
function renderVideoModelControl(models){
    return `<div class="smart-control model-control">
        <button class="smart-pill" type="button"><svg class="ico" aria-hidden="true"><use href="#i-film"/></svg><span class="sub">${escapeHtml(settings.videoModel || tr('smart.model'))}</span></button>
        <div class="smart-popover compact-popover">
            <div class="smart-popover-title">${escapeHtml(tr('smart.videoModel'))}</div>
            ${searchableModelOptions(models, 'videoModel', settings.videoModel, tr('smart.noVideoModel'))}
        </div>
    </div>`;
}
function renderVideoDurationControl(){
    const v = Math.max(1, Math.min(60, Number(settings.videoDuration) || 5));
    const quick = [3, 4, 5, 6, 8, 10, 12, 15];
    return `<div class="smart-control duration-control" title="${escapeHtml(tr('smart.videoDurationTip'))}">
        <button class="smart-pill" type="button"><svg class="ico" aria-hidden="true"><use href="#i-loader-2"/></svg><span>${v}s</span></button>
        <div class="smart-popover compact-popover">
            <div class="smart-popover-title">${escapeHtml(tr('smart.videoDuration'))}</div>
            <div class="duration-grid">
                ${quick.map(n => `<button type="button" class="duration-option ${n === v ? 'active' : ''}" data-smart-param="videoDuration" data-smart-value="${n}">${n}s</button>`).join('')}
            </div>
            <label class="duration-custom">
                <span>${escapeHtml(tr('smart.custom'))}</span>
                <input type="number" min="1" max="60" step="1" data-param="videoDuration" value="${v}">
            </label>
        </div>
    </div>`;
}
function renderVideoAspectControl(){
    const options = [
        ['16:9','16:9'], ['9:16','9:16'], ['1:1','1:1'], ['4:3','4:3'], ['3:4','3:4'],
        ['21:9','21:9'], ['9:21','9:21'], ['keep_ratio', tr('smart.videoAspectKeep')], ['adaptive', tr('smart.videoAspectAdaptive')]
    ];
    const value = settings.videoAspect || '16:9';
    const labelMap = Object.fromEntries(options);
    return `<div class="smart-control aspect-control">
        <button class="smart-pill" type="button"><svg class="ico" aria-hidden="true"><use href="#i-scan-line"/></svg><span>${escapeHtml(labelMap[value] || value)}</span></button>
        <div class="smart-popover">
            <div class="smart-popover-title">${escapeHtml(tr('smart.videoAspect'))}</div>
            <div class="ratio-grid">
                ${options.map(([v,l]) => `<button type="button" class="ratio-option ${v === value ? 'active' : ''}" data-smart-param="videoAspect" data-smart-value="${escapeHtml(v)}"><span class="ratio-icon ${videoAspectIconClass(v)}"></span><span>${escapeHtml(l)}</span></button>`).join('')}
            </div>
        </div>
    </div>`;
}
function renderVideoResolutionControl(){
    const options = [['', tr('smart.videoResAuto')], ['480p','480P'], ['720p','720P'], ['1080p','1080P']];
    const value = settings.videoResolution || '';
    const labelMap = Object.fromEntries(options);
    return `<div class="smart-control resolution-control">
        <button class="smart-pill" type="button"><svg class="ico" aria-hidden="true"><use href="#i-monitor"/></svg><span>${escapeHtml(labelMap[value] || value || tr('smart.videoResAuto'))}</span></button>
        <div class="smart-popover compact-popover">
            <div class="smart-popover-title">${escapeHtml(tr('smart.videoResolution'))}</div>
            <div class="model-list">
                ${options.map(([v,l]) => `<button type="button" class="direct-option ${v === value ? 'active' : ''}" data-smart-param="videoResolution" data-smart-value="${escapeHtml(v)}"><span>${escapeHtml(l)}</span></button>`).join('')}
            </div>
        </div>
    </div>`;
}
function renderVideoToggleControl(key, label){
    const on = !!settings[key];
    return `<button type="button" class="setting-check ${on ? 'active' : ''}" data-toggle-param="${escapeHtml(key)}"><span class="check-box"></span><span>${escapeHtml(label)}</span></button>`;
}
// 可信素材模式：打开后可选择素材来源——素材库认证链接 / 自行上传云端 / 自行输入网址。
function renderVideoTrustedAssetControl(){
    const on = !!settings.videoTrustedAsset;
    let html = renderVideoToggleControl('videoTrustedAsset', tr('smart.videoTrustedAsset'));
    if(!on) return html;
    const src = ['library','cloud','manual'].includes(settings.videoTrustedSource) ? settings.videoTrustedSource : 'library';
    html += `<div class="trusted-source-row">
        <button type="button" class="smart-pill trusted-src-pill ${src === 'library' ? 'active' : ''}" data-trusted-source="library" title="${escapeHtml(tr('smart.trustedSrcLibrary'))}"><svg class="ico" aria-hidden="true"><use href="#i-library"/></svg><span>${escapeHtml(tr('smart.trustedSrcLibraryLabel'))}</span></button>
        <button type="button" class="smart-pill trusted-src-pill ${src === 'cloud' ? 'active' : ''}" data-trusted-source="cloud" title="${escapeHtml(tr('smart.trustedSrcCloud'))}"><svg class="ico" aria-hidden="true"><use href="#i-upload"/></svg><span>${escapeHtml(tr('smart.trustedSrcCloudLabel'))}</span></button>
        <button type="button" class="smart-pill trusted-src-pill ${src === 'manual' ? 'active' : ''}" data-trusted-source="manual" title="${escapeHtml(tr('smart.trustedSrcManual'))}"><svg class="ico" aria-hidden="true"><use href="#i-link"/></svg><span>${escapeHtml(tr('smart.trustedSrcManualLabel'))}</span></button>
    </div>`;
    return html;
}
function parseSizeValue(value){
    const match = String(value || '').trim().match(/^(\d+)\s*[xX*]\s*(\d+)$/);
    return match ? {width:match[1], height:match[2]} : null;
}
function parseRatioValue(value){
    const raw = String(value || '').trim();
    const parts = raw.includes(':') ? raw.split(':') : raw.split(/[xX*]/);
    if(parts.length !== 2) return 0;
    const w = Number(parts[0]);
    const h = Number(parts[1]);
    return w > 0 && h > 0 ? w / h : 0;
}
function apiImageSize(ratioValue, resolutionValue, customRatioValue='', customSizeValue=''){
    if(resolutionValue === 'auto') return 'auto';
    if(resolutionValue === 'custom') return String(customSizeValue || '').trim();
    const resolutionKey = resolutionValue || '1k';
    if(ratioValue === 'custom' || ratioValue === 'source'){
        const parsed = parseRatioValue(customRatioValue);
        const longSide = RES_LONG_SIDE[resolutionKey] || 1024;
        if(parsed){
            const pixelLimit = RES_PIXEL_LIMIT[resolutionKey] || (longSide * longSide);
            const rawWidth = parsed >= 1 ? longSide : Math.min(longSide * parsed, Math.sqrt(pixelLimit * parsed));
            const rawHeight = parsed >= 1 ? Math.min(longSide / parsed, Math.sqrt(pixelLimit / parsed)) : longSide;
            const width = Math.floor(rawWidth / 16) * 16;
            const height = Math.floor(rawHeight / 16) * 16;
            return `${Math.max(64, width)}x${Math.max(64, height)}`;
        }
    }
    const ratioKey = ratioValue && SIZE_MAP[ratioValue] ? ratioValue : 'square';
    return SIZE_MAP[ratioKey]?.[resolutionKey] || SIZE_MAP.square[resolutionKey] || SIZE_MAP.square['1k'];
}
// 当前模型实际支持的宽高比：服务商能力表优先，其次 model_specs.json，都缺失时返回 null（不过滤）。
function apiImageAllowedAspectRatios(sourceSettings=settings){
    const model = String(sourceSettings?.model || '').trim();
    const providerId = sourceSettings?.engine === 'volcengine' ? 'volcengine' : String(sourceSettings?.provider_id || '').trim();
    // #465：未绑定服务商的节点不能继承主服务商的模型能力。
    if(!model || !providerId) return null;
    const provider = apiProviderById(providerId) || {};
    const fromProvider = (provider?.image_model_capabilities || {})[model]?.aspect_ratios;
    if(Array.isArray(fromProvider) && fromProvider.length) return fromProvider.map(item => String(item || '').trim()).filter(Boolean);
    const fromSpec = (modelSpecs?.image_models || {})[model]?.parameters?.aspect_ratio?.options;
    if(Array.isArray(fromSpec) && fromSpec.length) return fromSpec.map(item => String(item || '').trim()).filter(Boolean);
    return null;
}
function apiImageRatioPresets(sourceSettings=settings){
    const allowed = apiImageAllowedAspectRatios(sourceSettings);
    if(!allowed) return IMAGE_RATIO_PRESETS.slice();
    // 不再保留「当前选中但模型并不支持」的 chip。之前这个 escape hatch 让节点上
    // 残留的 1:4 在切到 gpt-image 家族后仍然可选，请求到路由预检阶段才被拒
    // （不兼容参数：aspect_ratio），弹窗只剩一句「不支持本次请求」。
    return IMAGE_RATIO_PRESETS.filter(([, ratio]) => allowed.includes(ratio));
}
const IMAGE_RATIO_PRESET_KEYS_BY_RATIO = Object.fromEntries(IMAGE_RATIO_PRESETS.map(([value, ratio]) => [ratio, value]));
function ratioLog(value){
    const parsed = parseRatioValue(value);
    return parsed > 0 ? Math.log(parsed) : null;
}
// 模型 / 服务商切换后，节点上残留的比例可能超出新模型能力（banana 的 1:4 切到 gpt-image
// 家族就是这种）。当场收敛到该模型支持的最接近比例（按对数距离，保留横竖方向）：
// 用户看到的是「比例被调整」，而不是一次必然失败的生图。能力表缺失时不动用户选择。
function alignRatioToModel(sourceSettings=settings){
    const allowed = apiImageAllowedAspectRatios(sourceSettings);
    if(!allowed) return '';
    const current = (IMAGE_RATIO_PRESETS.find(([value]) => value === sourceSettings?.ratio) || [])[1];
    const currentLog = ratioLog(current);
    if(currentLog === null || allowed.includes(current)) return '';
    // 只在「预设表 ∩ 该模型能力」里取最近：反查 key 必然命中。之前先按能力清单取最近，
    // 再查 IMAGE_RATIO_PRESET_KEYS_BY_RATIO，遇到 3:5 这种表外比例就 `|| 'square'`，
    // 把竖图静默换成 1:1，正好违背本函数声称的「保留横竖方向」。
    const candidates = IMAGE_RATIO_PRESETS
        .map(([value, ratio]) => ({ value, ratio, log: ratioLog(ratio) }))
        .filter(item => item.log !== null && allowed.includes(item.ratio));
    if(!candidates.length) return '';
    // 打分：对数距离 + 跨方向惩罚。纯「同方向优先」在 15 档预设表下几乎永不生效
    // （同方向通常本来就是最近的），但一旦生效反而有害：4:5 在模型只支持 5:4 和 1:8 时
    // 会被跳到极端的 1:8，而镜像的 5:4 明显更贴原图。ln2 ≈ 0.693 表示「宁可翻转一档，
    // 也不跳到差一倍以上的比例」。
    const PENALTY = Math.LN2;
    const nearest = candidates.reduce((best, item) => {
        // 1:1 的 log 是 0，不构成方向翻转，不加惩罚。
        const penalty = value => (value === 0 || Math.sign(value) === Math.sign(currentLog)) ? 0 : PENALTY;
        const score = Math.abs(item.log - currentLog) + penalty(item.log);
        const bestScore = Math.abs(best.log - currentLog) + penalty(best.log);
        return score < bestScore ? item : best;
    }, candidates[0]);
    sourceSettings.ratio = nearest.value;
    const change = `${current}→${nearest.ratio}`;
    // 比例被当场改掉必须留下痕迹：用户只看到比例跳了一格时， Console 能回答「为什么改我选的」。
    // 记在函数内而不是各调用点，让面板和请求共用同一条日志。
    console.info(`[ratio] ${change}`);
    return change;
}
function apiImageUsesExplicitResolution(sourceSettings=settings){
    if(String(sourceSettings?.engine || '') !== 'api') return true;
    const providerId = String(sourceSettings?.provider_id || '').trim();
    const provider = apiProviderById(providerId) || {};
    const capabilities = provider?.image_model_capabilities?.[String(sourceSettings?.model || '').trim()];
    if(capabilities) return capabilities.arbitrary_resolution === true || (Array.isArray(capabilities.resolutions) && capabilities.resolutions.length > 0);
    return true;
}
function apiImageModelSpec(sourceSettings=settings){
    if(String(sourceSettings?.engine || '') !== 'api') return null;
    return (modelSpecs?.image_models || {})[String(sourceSettings?.model || '').trim()] || null;
}
// 只有 model_specs 声明了 output_format 的模型才发该字段（#330 MiniMax H3）；其他协议不读。
function apiImageOutputFormat(sourceSettings=settings){
    const param = apiImageModelSpec(sourceSettings)?.parameters?.output_format;
    if(!param || !Array.isArray(param.options)) return '';
    const value = String(sourceSettings.outputFormat || '');
    return param.options.includes(value) ? value : String(param.default || '');
}
function apiImageAllowsCustomSize(sourceSettings=settings){
    return apiImageModelSpec(sourceSettings)?.limits?.custom_size !== false;
}
function normalizeApiSizeSettings(prefix=''){
    const ratioKey = prefix ? `${prefix}Ratio` : 'ratio';
    const resKey = prefix ? `${prefix}Resolution` : 'resolution';
    if(!prefix && !apiImageAllowsCustomSize(settings)){
        if(settings[resKey] === 'custom') settings[resKey] = '1k';
        if(settings[ratioKey] === 'custom') settings[ratioKey] = 'square';
    }
    if(!prefix && !apiImageUsesExplicitResolution(settings)){
        settings[resKey] = 'auto';
        if(!settings[ratioKey]) settings[ratioKey] = 'square';
        return;
    }
    const allowAuto = !prefix && settings.engine === 'api' && settings.apiKind !== 'video' && isGptImageAutoSizeModel(settings.model);
    if(!settings[resKey]) settings[resKey] = allowAuto ? defaultSmartApiResolution(settings.model) : '1k';
    if(!allowAuto && settings[resKey] === 'auto') settings[resKey] = '1k';
    if(settings[resKey] === 'auto' && !settings[ratioKey]) settings[ratioKey] = 'square';
}
function updateProviderModels(){ renderDynamicParams(); }
let dynamicParamsRefreshTimer = 0;
let dynamicParamsRefreshIdle = 0;
let dynamicParamsRefreshSeq = 0;
function scheduleDynamicParamsRefresh(delay=120){
    if(dynamicParamsRefreshTimer){
        clearTimeout(dynamicParamsRefreshTimer);
        dynamicParamsRefreshTimer = 0;
    }
    if(dynamicParamsRefreshIdle && window.cancelIdleCallback){
        window.cancelIdleCallback(dynamicParamsRefreshIdle);
        dynamicParamsRefreshIdle = 0;
    }
    const seq = ++dynamicParamsRefreshSeq;
    const run = () => {
        dynamicParamsRefreshTimer = 0;
        dynamicParamsRefreshIdle = 0;
        if(seq !== dynamicParamsRefreshSeq) return;
        renderDynamicParams();
    };
    if(window.requestIdleCallback){
        dynamicParamsRefreshIdle = window.requestIdleCallback(run, {timeout:Math.max(180, Number(delay) + 260)});
    } else {
        dynamicParamsRefreshTimer = setTimeout(run, Math.max(0, Number(delay) || 0));
    }
}
function controlTypeKey(el){
    return el ? Array.from(el.classList).find(c => c !== 'smart-control' && c.endsWith('-control')) || '' : '';
}
// 记住重渲染前哪个控件的弹层是打开的：pinned=点击药丸锁定，interacting=悬浮打开后点了里面的参数。
// 重渲染会重建 DOM、丢掉这两个状态，所以渲染后要按原样恢复，否则点一下就收起来了。
function openControlState(){
    const el = dynamicParams?.querySelector('.smart-control.pinned, .smart-control.interacting');
    const key = controlTypeKey(el);
    if(!key) return null;
    return { key, pinned: el.classList.contains('pinned'), interacting: el.classList.contains('interacting') };
}
function restoreOpenControl(state){
    if(!state) return;
    const match = dynamicParams?.querySelector(`.smart-control.${state.key}`);
    if(!match) return;
    if(state.pinned) match.classList.add('pinned');
    if(state.interacting) match.classList.add('interacting');
}
function dynamicParamsScrollSnapshot(){
    if(!dynamicParams) return null;
    return {
        top:dynamicParams.scrollTop || 0,
        left:dynamicParams.scrollLeft || 0,
        sizePickers:[...dynamicParams.querySelectorAll('.size-picker-control')].map(ctrl => ({
            key:controlTypeKey(ctrl),
            lists:[...ctrl.querySelectorAll('.size-picker-list')].map(list => ({top:list.scrollTop || 0, left:list.scrollLeft || 0}))
        }))
    };
}
function restoreDynamicParamsScroll(snapshot){
    if(!snapshot || !dynamicParams) return;
    const apply = () => {
        dynamicParams.scrollTop = snapshot.top || 0;
        dynamicParams.scrollLeft = snapshot.left || 0;
        const used = new Set();
        (snapshot.sizePickers || []).forEach(item => {
            const pickers = [...dynamicParams.querySelectorAll('.size-picker-control')];
            const index = pickers.findIndex((ctrl, i) => !used.has(i) && (!item.key || controlTypeKey(ctrl) === item.key));
            if(index < 0) return;
            used.add(index);
            const lists = pickers[index].querySelectorAll('.size-picker-list');
            (item.lists || []).forEach((pos, listIndex) => {
                const list = lists[listIndex];
                if(!list) return;
                list.scrollTop = pos.top || 0;
                list.scrollLeft = pos.left || 0;
            });
        });
    };
    apply();
    requestAnimationFrame(apply);
}
function renderDynamicParams(){
    if(!dynamicParams) return;
    const keepOpen = openControlState();
    const scrollState = dynamicParamsScrollSnapshot();
    settings.engine = normalizeSmartOnlineEngine(settings.engine);
    settings.apiKind = settings.apiKind === 'video' ? 'video' : 'image';
    clearVolcengineSelectionOutsideVolcengine(settings);
    engineSelect.value = settings.engine;
    syncApiKindToggleVisibility();
    const imageParams = isApiLikeEngine(settings.engine) && settings.apiKind === 'image';
    composer?.classList.toggle('image-params-composer', imageParams);
    if(settings.engine === 'api'){
        if(settings.apiKind === 'video') renderApiVideoParams();
        else renderApiParams();
    }
    else if(settings.engine === 'volcengine'){
        if(settings.apiKind === 'video') renderVolcengineVideoParams();
        else renderApiParams();
    }
    else if(settings.engine === 'modelscope') renderMsParams();
    else if(settings.engine === 'runninghub') renderRunningHubParams();
    else renderApiParams();
    bindDynamicParams();
    restoreOpenControl(keepOpen);
    restoreDynamicParamsScroll(scrollState);
    if(imageParams) syncImageParamRows();
    updatePromptPlaceholder();
    if(!isApiLikeEngine(settings.engine) || settings.apiKind === 'video') persistActiveSmartSettings();
    if(activeComposerNode()?.id) requestAnimationFrame(() => positionComposerForNode(activeComposerNode()));
}
let imageParamResizeObserver;
function syncImageParamRows(){
    const rows = dynamicParams.querySelector('.image-param-controls');
    if(!rows?.clientWidth) return;
    const controls = [...rows.querySelectorAll('.image-param-group > .smart-control')];
    const minima = controls.map(control => {
        const style = getComputedStyle(control);
        return parseFloat(style.minWidth) || control.offsetWidth;
    });
    const gap = parseFloat(getComputedStyle(rows).columnGap) || 0;
    const minimum = minima.reduce((sum, width) => sum + width, 0) + gap * Math.max(0, minima.length - 1);
    rows.classList.toggle('image-param-two-lines', minimum > rows.clientWidth);
    if(!imageParamResizeObserver && typeof ResizeObserver !== 'undefined'){
        imageParamResizeObserver = new ResizeObserver(() => {
            if(composer?.classList.contains('image-params-composer')) syncImageParamRows();
        });
        imageParamResizeObserver.observe(dynamicParams);
    }
}
function renderApiParams(){
    const selection = imageProviderSelection();
    const {models} = selection;
    const volcengine = settings.engine === 'volcengine';
    const providers = volcengine ? [volcengineProvider()] : imageProviders();
    const notices = [selection.missingProvider, selection.staleModel, selection.noModels].filter(Boolean);
    // Size/ratio rendering normalizes its inputs. Use a view-only copy so
    // neither a refresh nor opening the node changes its saved selection.
    const savedSettings = settings;
    settings = {...settings, provider_id:selection.providerId, model:selection.selectedModel};
    try {
        normalizeApiSizeSettings('');
        dynamicParams.innerHTML = `
            ${renderImageRoutingControl()}
            <div class="image-param-controls">
                <div class="image-param-group">
                    ${renderProviderControl(providers, selection.providerName)}
                    ${renderModelControl(models)}
                    ${renderCountVisualControl()}
                </div>
                <div class="image-param-group">
                    ${renderSizePickerControl('', true)}
                    ${renderAnglePresetControl()}
                    ${renderQualityControl()}
                    ${volcengine ? '' : renderOutputFormatControl()}
                </div>
            </div>
            ${notices.length ? `<div class="image-provider-notice" role="status">${notices.map(text => `<div>${escapeHtml(text)}</div>`).join('')}</div>` : ''}
        `;
    } finally {
        settings = savedSettings;
    }
}
function renderApiVideoParams(){
    const providers = videoApiProviders();
    if(!settings.videoProvider || !providers.some(p => p.id === settings.videoProvider)) settings.videoProvider = providers[0]?.id || '';  // #349：末尾的 'comfly' 拿掉；没真平台就留空由后端按主平台走
    const models = providerVideoModels(settings.videoProvider);
    if(!settings.videoModel || !models.includes(settings.videoModel)) settings.videoModel = models[0] || '';
    dynamicParams.innerHTML = `
        ${renderVideoRoutingControl()}
        ${renderVideoProviderControl(providers)}
        ${renderVideoModelControl(models)}
        ${renderVideoResolutionControl()}
        ${renderVideoAspectControl()}
        ${renderVideoDurationControl()}
        ${renderVideoToggleControl('videoEnhancePrompt', tr('smart.videoEnhancePrompt'))}
        ${renderVideoToggleControl('videoEnableUpsample', tr('smart.videoUpsample'))}
        ${renderVideoToggleControl('videoGenerateAudio', tr('smart.videoGenerateAudio'))}
        ${renderVideoToggleControl('videoReturnLastFrame', tr('smart.videoReturnLastFrame'))}
        ${renderVideoToggleControl('videoCameraFixed', tr('smart.videoCameraFixed'))}
        ${renderVideoToggleControl('videoWatermark', tr('smart.videoWatermark'))}
        ${renderVideoToggleControl('videoMultimodal', tr('smart.videoMultimodal'))}
        ${renderVideoToggleControl('videoUseFrameRoles', tr('smart.videoUseFrameRoles'))}
        ${renderVideoTrustedAssetControl()}
    `;
}
function renderVolcengineVideoParams(){
    const provider = volcengineProvider();
    const providers = [provider];
    const models = volcengineVideoModels();
    settings.videoProvider = 'volcengine';
    if(!settings.videoModel || !models.includes(settings.videoModel)) settings.videoModel = models[0] || '';
    dynamicParams.innerHTML = `
        ${renderVideoProviderControl(providers)}
        ${renderVideoModelControl(models)}
        ${renderVideoResolutionControl()}
        ${renderVideoAspectControl()}
        ${renderVideoDurationControl()}
        ${renderVideoToggleControl('videoEnhancePrompt', tr('smart.videoEnhancePrompt'))}
        ${renderVideoToggleControl('videoEnableUpsample', tr('smart.videoUpsample'))}
        ${renderVideoToggleControl('videoGenerateAudio', tr('smart.videoGenerateAudio'))}
        ${renderVideoToggleControl('videoCameraFixed', tr('smart.videoCameraFixed'))}
        ${renderVideoToggleControl('videoWatermark', tr('smart.videoWatermark'))}
        ${renderVideoToggleControl('videoMultimodal', tr('smart.videoMultimodal'))}
        ${renderVideoToggleControl('videoUseFrameRoles', tr('smart.videoUseFrameRoles'))}
        ${renderVideoTrustedAssetControl()}
    `;
}
function renderRunningHubParams(){
    const ref = selectedRunningHubRef();
    const fields = rhActiveFields();
    settings.rhPayment = settings.rhPayment === 'wallet' ? 'wallet' : 'free';
    settings.rhParams = settings.rhParams || {};
    settings.rhRandomActive = settings.rhRandomActive || {};
    if(!ref){
        dynamicParams.innerHTML = `<div class="muted-note">${escapeHtml(tr('smart.rhNeedConfig'))}</div>`;
        return;
    }
    if(ref.kind === 'model'){
        settings.provider_id = 'runninghub';
        settings.model = ref.id;
        normalizeApiSizeSettings('');
        dynamicParams.innerHTML = `
            ${renderRhConfigControl(ref)}
            ${renderImageRoutingControl()}
            ${renderCountVisualControl()}
            ${renderSizePickerControl('', true)}
            ${renderAnglePresetControl()}
            ${renderQualityControl()}
        `;
        return;
    }
    const mediaFields = fields.filter(f => ['image','video','audio'].includes(rhFieldRole(f))).length;
    const promptFields = fields.filter(f => rhFieldRole(f) === 'prompt').length;
    dynamicParams.innerHTML = `
        ${renderRhConfigControl(ref)}
        ${renderRhPaymentControl()}
        ${renderRhMachineControl()}
        <div class="rh-mini-summary">${escapeHtml(trf('smart.rhFieldsSummary', {m: mediaFields, p: promptFields}))}</div>
        ${fields.length ? fields.filter(f => !['image','video','audio','prompt'].includes(rhFieldRole(f))).map(renderRhSettingField).join('') : `<div class="muted-note">${escapeHtml(tr('smart.rhNeedFields'))}</div>`}
    `;
}
function renderRhConfigControl(ref){
    const models = runningHubEntries('model');
    const apps = runningHubEntries('app');
    const selected = ref ? runningHubEntryKey(ref.kind, ref.id) : '';
    const groupHtml = (kind, entries, label) => entries.length ? `
        <div class="model-list-label rh-list-label">${escapeHtml(label)}<span class="count">${entries.length}</span></div>
        ${entries.map(entry => {
            const id = runningHubEntryId(entry, kind);
            const key = runningHubEntryKey(kind, id);
            const icon = kind === 'model' ? 'boxes' : 'generate';
            const labelText = runningHubEntryLabel(entry, kind);
            return `<button type="button" class="direct-option rh-entry-option ${key === selected ? 'active' : ''}" data-smart-param="rhConfigKey" data-smart-value="${escapeHtml(key)}" data-model-option="${escapeHtml(`${key} ${labelText}`.toLocaleLowerCase())}">${ico(icon)}<span>${escapeHtml(labelText)}</span></button>`;
        }).join('')}
    ` : '';
    return `<div class="smart-control rh-config-control">
        <button class="smart-pill" type="button"><svg class="ico" aria-hidden="true"><use href="#i-workflow"/></svg><span class="sub">${escapeHtml(ref ? runningHubEntryLabel(ref.entry, ref.kind) : tr('smart.rhConfig'))}</span><svg class="ico pill-caret" aria-hidden="true"><use href="#i-chevron-down"/></svg></button>
        <div class="smart-popover compact-popover rh-picker-popover">
            <div class="smart-popover-title">${escapeHtml(tr('smart.rhConfig'))}</div>
            ${modelSearchInputHtml('rhConfigKey', models.length + apps.length)}
            <div class="model-list rh-config-list" data-model-options="rhConfigKey">
                ${groupHtml('model', models, tr('smart.rhModelApi'))}${groupHtml('app', apps, tr('smart.rhApp'))}
                <div class="model-search-empty" data-model-search-empty hidden>${escapeHtml(tr('smart.modelSearchEmpty'))}</div>
            </div>
        </div>
    </div>`;
}
function renderRhPaymentControl(){
    const value = settings.rhPayment === 'wallet' ? 'wallet' : 'free';
    const labels = {free:tr('smart.rhFreeKey'), wallet:tr('smart.rhWalletKey')};
    return `<div class="smart-control rh-payment-control">
        <button class="smart-pill" type="button"><svg class="ico" aria-hidden="true"><use href="#i-key-round"/></svg><span>${escapeHtml(labels[value])}</span><svg class="ico pill-caret" aria-hidden="true"><use href="#i-chevron-down"/></svg></button>
        <div class="smart-popover compact-popover rh-picker-popover">
            <div class="smart-popover-title">${escapeHtml(tr('smart.rhKey'))}</div>
            <div class="model-list">
                ${Object.entries(labels).map(([key, label]) => `<button type="button" class="direct-option ${key === value ? 'active' : ''}" data-smart-param="rhPayment" data-smart-value="${escapeHtml(key)}"><span>${escapeHtml(label)}</span></button>`).join('')}
            </div>
        </div>
    </div>`;
}
function renderRhMachineControl(){
    const value = settings.rhInstanceType === 'plus' ? 'plus' : '';
    const labels = {'':'24G', plus:'48G'};
    return `<div class="smart-control rh-machine-control">
        <button class="smart-pill" type="button"><svg class="ico" aria-hidden="true"><use href="#i-cpu"/></svg><span>${escapeHtml(labels[value])}</span><svg class="ico pill-caret" aria-hidden="true"><use href="#i-chevron-down"/></svg></button>
        <div class="smart-popover compact-popover rh-picker-popover">
            <div class="smart-popover-title">${escapeHtml(tr('smart.rhMachine'))}</div>
            <div class="model-list">
                ${Object.entries(labels).map(([key, label]) => `<button type="button" class="direct-option ${key === value ? 'active' : ''}" data-smart-param="rhInstanceType" data-smart-value="${escapeHtml(key)}"><span>${escapeHtml(label)}</span></button>`).join('')}
            </div>
        </div>
    </div>`;
}
function renderMsParams(){
    settings.msgenModel = 'custom';
    if(!settings.msCustomModel) settings.msCustomModel = modelscopeImageModels()[0] || '';
    normalizeApiSizeSettings('ms');
    dynamicParams.innerHTML = `
        ${renderMsFunctionControl()}
        ${renderMsCustomModelPill()}
        ${renderCountVisualControl()}
        ${renderSizePickerControl('ms', false)}
    `;
}
function ratioLabel(prefix=''){
    const ratioKey = prefix ? `${prefix}Ratio` : 'ratio';
    const customKey = prefix ? `${prefix}CustomRatio` : 'customRatio';
    const sourceLabel = sourceImageRatioLabel(prefix) || tr('smart.imageRatio');
    const map = Object.fromEntries(IMAGE_RATIO_PRESETS.map(([value, ratio]) => [value, ratio]));
    map.source = sourceLabel;
    map.custom = settings[customKey] || tr('smart.custom');
    return map[settings[ratioKey] || 'square'] || '1:1';
}
function gcdInt(a, b){
    a = Math.abs(Math.round(Number(a) || 0));
    b = Math.abs(Math.round(Number(b) || 0));
    while(b){ const t = b; b = a % b; a = t; }
    return a || 1;
}
function imageSizeForRatio(img){
    const w = Math.round(Number(img?.natural_w || img?.width || img?.w || 0));
    const h = Math.round(Number(img?.natural_h || img?.height || img?.h || 0));
    return w > 0 && h > 0 ? {w, h} : null;
}
function sourceRatioImageForNode(node){
    const images = (node?.images || []).filter(img => img?.url && !isAudioMediaItem(img));
    if(!images.length) return null;
    if(canvasState.selectedImage.nodeId === node?.id && canvasState.selectedImage.index >= 0 && imagesForNode(node)[canvasState.selectedImage.index]){
        const selected = imagesForNode(node)[canvasState.selectedImage.index];
        if(imageSizeForRatio(selected)) return selected;
    }
    return images.find(img => imageSizeForRatio(img)) || images[0];
}
function reducedRatioForImage(img){
    const size = imageSizeForRatio(img);
    if(!size) return null;
    const d = gcdInt(size.w, size.h);
    return {w:Math.max(1, Math.round(size.w / d)), h:Math.max(1, Math.round(size.h / d))};
}
function sourceImageRatioLabel(prefix=''){
    const node = activeComposerNode() || selectedNode();
    const ratio = reducedRatioForImage(sourceRatioImageForNode(node));
    if(!ratio) return '';
    return `${ratio.w}:${ratio.h}`;
}
function applySourceRatioToSettings(prefix=''){
    const ratioKey = prefix ? `${prefix}Ratio` : 'ratio';
    if(settings[ratioKey] !== 'source') return;
    const ratio = reducedRatioForImage(sourceRatioImageForNode(activeComposerNode() || selectedNode()));
    if(!ratio) return;
    const customKey = prefix ? `${prefix}CustomRatio` : 'customRatio';
    const wKey = prefix ? `${prefix}CustomRatioWidth` : 'customRatioWidth';
    const hKey = prefix ? `${prefix}CustomRatioHeight` : 'customRatioHeight';
    settings[wKey] = ratio.w;
    settings[hKey] = ratio.h;
    settings[customKey] = `${ratio.w}:${ratio.h}`;
}
function resolutionLabel(prefix=''){
    const resKey = prefix ? `${prefix}Resolution` : 'resolution';
    const sizeKey = prefix ? `${prefix}CustomSize` : 'customSize';
    const value = settings[resKey] || ((!prefix && settings.engine === 'api') ? defaultSmartApiResolution(settings.model) : '1k');
    if(value === 'auto') return tr('smart.sizeAuto');
    return value === 'custom' ? (settings[sizeKey] || tr('smart.custom')) : value.toUpperCase();
}
function videoAspectIconClass(value){
    if(value === '16:9' || value === '21:9') return 'r-wide';
    if(value === '9:16' || value === '9:21') return 'r-story';
    if(value === '4:3') return 'r-landscape43';
    if(value === '3:4') return 'r-portrait43';
    if(value === 'keep_ratio' || value === 'adaptive') return 'r-source';
    return '';
}
function imageParamNameAttributes(label){
    const text = escapeHtml(label);
    return `title="${text}" aria-label="${text}"`;
}
function renderProviderControl(providers, providerName){
    const label = providerName || tr('smart.platform');
    return `<div class="smart-control provider-control">
        <button class="smart-pill" type="button" ${imageParamNameAttributes(label)}><svg class="ico" aria-hidden="true"><use href="#i-plug-zap"/></svg><span class="sub">${escapeHtml(label)}</span></button>
        <div class="smart-popover compact-popover">
            <div class="smart-popover-title">${escapeHtml(tr('smart.apiPlatform'))}</div>
            <div class="model-list">
                ${providers.map(p => `<button type="button" class="direct-option ${p.id === settings.provider_id ? 'active' : ''}" data-smart-param="provider_id" data-smart-value="${escapeHtml(p.id)}"><span>${escapeHtml(p.name || p.id)}</span></button>`).join('') || `<div class="muted-note">${escapeHtml(tr('smart.noApiPlatform'))}</div>`}
            </div>
        </div>
    </div>`;
}
function renderImageRoutingControl(){
    // 自动档只在当前服务商内匹配模型；点选模型才切换为固定（#465）。
    return '';
}
function renderAnglePresetControl(){
    const options = [
        ['none', tr('smart.angleNone')], ['front', tr('smart.angleFront')], ['front-three-quarter', tr('smart.angleFrontQuarter')],
        ['side', tr('smart.angleSide')], ['rear-three-quarter', tr('smart.angleRearQuarter')], ['rear', tr('smart.angleRear')],
        ['top', tr('smart.angleTop')], ['low', tr('smart.angleLow')]
    ];
    const value = options.some(([key]) => key === settings.anglePreset) ? settings.anglePreset : 'none';
    const label = Object.fromEntries(options)[value];
    return `<div class="smart-control angle-preset-control">
        <button class="smart-pill" type="button" ${imageParamNameAttributes(label)}><svg class="ico" aria-hidden="true"><use href="#i-boxes"/></svg><span>${escapeHtml(label)}</span><svg class="ico pill-caret" aria-hidden="true"><use href="#i-chevron-down"/></svg></button>
        <div class="smart-popover compact-popover">
            <div class="smart-popover-title">${escapeHtml(tr('smart.angleTitle'))}</div>
            <div class="model-list">
                ${options.map(([key,text]) => `<button type="button" class="direct-option ${key === value ? 'active' : ''}" data-smart-param="anglePreset" data-smart-value="${escapeHtml(key)}"><span>${escapeHtml(text)}</span></button>`).join('')}
            </div>
        </div>
    </div>`;
}
function renderModelControl(models){
    const labelFor = providerModelNameLookup(apiProviderById(settings.provider_id));
    const label = labelFor(settings.model) || tr('smart.model');
    return `<div class="smart-control model-control">
        <button class="smart-pill" type="button" ${imageParamNameAttributes(label)}><svg class="ico" aria-hidden="true"><use href="#i-generate"/></svg><span class="sub">${escapeHtml(label)}</span></button>
        <div class="smart-popover compact-popover">
            <div class="smart-popover-title">${escapeHtml(tr('smart.imageModel'))}</div>
            ${searchableModelOptions(models, 'model', settings.model, tr('smart.noImageModel'), labelFor)}
            <div class="model-selection-note">${escapeHtml(tr('smart.modelSelectionNote'))}</div>
        </div>
    </div>`;
}
function msModelLabel(key){
    if(key === 'custom') return tr('smart.custom');
    return MS_GEN_MODELS[key]?.label || key;
}
function renderMsFunctionControl(){
    return `<div class="smart-control provider-control">
        <button class="smart-pill" type="button"><svg class="ico" aria-hidden="true"><use href="#i-generate"/></svg><span class="sub">${escapeHtml(msModelLabel(settings.msgenModel) || 'Modelscope')}</span></button>
        <div class="smart-popover compact-popover">
            <div class="smart-popover-title">${escapeHtml(tr('smart.msFunction'))}</div>
            <div class="model-list">
                ${Object.entries(MS_GEN_MODELS).map(([key]) => `<button type="button" class="direct-option ${key === settings.msgenModel ? 'active' : ''}" data-smart-param="msgenModel" data-smart-value="${escapeHtml(key)}"><span>${escapeHtml(msModelLabel(key))}</span></button>`).join('')}
            </div>
        </div>
    </div>`;
}
function renderMsCustomModelPill(){
    if(settings.msgenModel !== 'custom') return '';
    const models = modelscopeImageModels();
    const label = settings.msCustomModel || tr('smart.customModel');
    return `<div class="smart-control model-control">
        <button class="smart-pill" type="button"><svg class="ico" aria-hidden="true"><use href="#i-boxes"/></svg><span class="sub">${escapeHtml(label)}</span></button>
        <div class="smart-popover compact-popover">
            <div class="smart-popover-title">${escapeHtml(tr('smart.msCustomModel'))}</div>
            ${searchableModelOptions(models, 'msCustomModel', settings.msCustomModel, tr('smart.noMsModel'))}
        </div>
    </div>`;
}
function sizePickerScope(prefix=''){
    const resKey = prefix ? `${prefix}Resolution` : 'resolution';
    const ratioKey = prefix ? `${prefix}Ratio` : 'ratio';
    const value = settings[resKey] || ((!prefix && settings.engine === 'api') ? defaultSmartApiResolution(settings.model) : '1k');
    if(value === 'auto') return 'auto';
    if(value === 'custom' || settings[ratioKey] === 'custom') return 'custom';
    return 'preset';
}
function sizePickerDefaultResolution(prefix=''){
    const value = (!prefix && settings.engine === 'api') ? defaultSmartApiResolution(settings.model) : '1k';
    return value === 'auto' ? '1k' : value;
}
function sizePickerLabel(prefix=''){
    if(!prefix && !apiImageUsesExplicitResolution(settings)) return ratioLabel(prefix);
    const scope = sizePickerScope(prefix);
    if(scope === 'auto') return tr('smart.sizeAuto');
    if(scope === 'custom'){
        const resKey = prefix ? `${prefix}Resolution` : 'resolution';
        const ratioKey = prefix ? `${prefix}Ratio` : 'ratio';
        const resText = resolutionLabel(prefix);
        const ratioText = ratioLabel(prefix);
        if(settings[resKey] === 'custom' && settings[ratioKey] === 'custom') return trf('smart.sizeCustomComboResRatio', {res: resText, ratio: ratioText});
        if(settings[resKey] === 'custom') return trf('smart.sizeCustomComboRes', {res: resText});
        if(settings[ratioKey] === 'custom') return trf('smart.sizeCustomComboRatio', {ratio: ratioText, res: resText});
        return trf('smart.sizeCustomComboRes', {res: resText});
    }
    return `${ratioLabel(prefix)} · ${resolutionLabel(prefix)}`;
}
function renderSizePickerControl(prefix='', includeSource=false){
    const ratioKey = prefix ? `${prefix}Ratio` : 'ratio';
    const resKey = prefix ? `${prefix}Resolution` : 'resolution';
    const customRatioKey = prefix ? `${prefix}CustomRatio` : 'customRatio';
    if(settings[ratioKey] === 'source') applySourceRatioToSettings(prefix);
    // 从 canvas.json 读回的节点可能存着旧模型的比例（例如 gpt-image-2.5-flare + portrait14），
    // 渲染时先收敛一次，避免面板显示一个该模型不支持的比例。
    if(!prefix) alignRatioToModel(settings);
    const scope = sizePickerScope(prefix);
    const options = (!prefix && settings.engine === 'api') ? ['auto','1k','2k','4k'] : ['1k','2k','4k'];
    const currentRes = settings[resKey] || ((!prefix && settings.engine === 'api') ? defaultSmartApiResolution(settings.model) : '1k');
    const currentRatio = settings[ratioKey] || 'square';
    const currentCustomRatio = settings[customRatioKey] || (currentRatio === 'source' ? sourceImageRatioLabel(prefix) : '');
    const allowAuto = !prefix && settings.engine === 'api' && settings.apiKind !== 'video' && isGptImageAutoSizeModel(settings.model);
    const ratios = [
        ...apiImageRatioPresets(prefix ? null : settings).map(([value, ratio, labelKey]) => [value, ratio, tr(labelKey)]),
        ...(includeSource ? [['source', sourceImageRatioLabel(prefix) || tr('smart.sizeRatioSource'), tr('smart.sizeRatioSourceAdaptive')]] : [])
    ];
    if(!prefix && !apiImageUsesExplicitResolution(settings)){
        return `<div class="smart-control size-picker-control resolution-free">
            <button class="smart-pill size-picker-pill" type="button"><svg class="ico" aria-hidden="true"><use href="#i-scan-line"/></svg><span class="size-picker-label"><span class="size-picker-type">${escapeHtml(tr('smart.sizeTypeAspect'))}</span><span class="size-picker-dot"></span><span class="size-picker-value">${escapeHtml(ratioLabel(prefix))}</span></span></button>
            <div class="smart-popover size-picker-popover resolution-free">
                <div class="smart-popover-title">${escapeHtml(tr('smart.sizeTitleAspect'))}</div>
                <div class="size-picker-pane size-picker-preset resolution-free">
                    <div class="size-picker-list">
                        ${ratios.map(([value, label, sub]) => `<button type="button" class="size-picker-option ${value === currentRatio ? 'active' : ''}" data-smart-param="${ratioKey}" data-smart-value="${escapeHtml(value)}"><span>${escapeHtml(label)}</span><small>${escapeHtml(sub)}</small></button>`).join('')}
                    </div>
                </div>
            </div>
        </div>`;
    }
    const wKey = prefix ? `${prefix}CustomWidth` : 'customWidth';
    const hKey = prefix ? `${prefix}CustomHeight` : 'customHeight';
    return `<div class="smart-control size-picker-control ${scope === 'auto' ? 'auto-mode' : ''} ${scope === 'custom' ? 'custom-mode' : ''}">
        <button class="smart-pill size-picker-pill" type="button"><svg class="ico" aria-hidden="true"><use href="#i-scan-line"/></svg><span class="size-picker-label"><span class="size-picker-type">${escapeHtml(tr('smart.sizeTypeSize'))}</span><span class="size-picker-dot"></span><span class="size-picker-value">${escapeHtml(sizePickerLabel(prefix))}</span></span></button>
        <div class="smart-popover size-picker-popover">
            <div class="size-picker-head">
                <div class="smart-popover-title">${escapeHtml(tr('smart.sizeTitlePicker'))}</div>
                <div class="size-picker-scope">
                    <button type="button" class="${scope === 'auto' ? 'active' : ''}" data-size-scope="auto" data-size-prefix="${escapeHtml(prefix)}" ${allowAuto ? '' : 'disabled'}>${escapeHtml(tr('smart.sizeAuto'))}</button>
                    <button type="button" class="${scope === 'preset' ? 'active' : ''}" data-size-scope="preset" data-size-prefix="${escapeHtml(prefix)}">${escapeHtml(tr('smart.sizeScopeSystem'))}</button>
                    <button type="button" class="${scope === 'custom' ? 'active' : ''}" data-size-scope="custom" data-size-prefix="${escapeHtml(prefix)}" ${prefix || apiImageAllowsCustomSize(settings) ? '' : 'disabled'}>${escapeHtml(tr('smart.custom'))}</button>
                </div>
            </div>
            ${scope === 'auto' ? `<div class="size-picker-pane size-picker-auto"><div class="size-picker-note"><strong>${escapeHtml(tr('smart.sizeAutoTitle'))}</strong><span>${escapeHtml(tr('smart.sizeAutoNote'))}</span></div></div>` : ''}
            ${scope === 'preset' ? `<div class="size-picker-pane size-picker-preset">
                <div class="size-picker-list">
                    ${ratios.map(([value, label, sub]) => `<button type="button" class="size-picker-option ${value === currentRatio ? 'active' : ''}" data-smart-param="${ratioKey}" data-smart-value="${escapeHtml(value)}"><span>${escapeHtml(label)}</span><small>${escapeHtml(sub)}</small></button>`).join('')}
                </div>
                <div class="size-picker-list">
                    ${options.filter(v => v !== 'auto').map(value => `<button type="button" class="size-picker-option ${value === currentRes ? 'active' : ''}" data-smart-param="${resKey}" data-smart-value="${value}"><span>${value.toUpperCase()}</span></button>`).join('')}
                </div>
            </div>` : ''}
            ${scope === 'custom' ? `<div class="size-picker-pane size-picker-custom">
                <div class="size-custom-box">
                    <div class="size-custom-title">${escapeHtml(tr('smart.sizeCustomTitle'))}</div>
                    <div class="size-custom-presets">
                        ${['1k','2k','4k'].map(value => `<button type="button" class="size-custom-preset-btn ${value === currentRes ? 'active' : ''}" data-smart-param="${resKey}" data-smart-value="${value}">${value.toUpperCase()}</button>`).join('')}
                    </div>
                    <div class="size-custom-row"><input type="number" data-param="${wKey}" value="${escapeHtml(settings[wKey] || '')}" placeholder="${escapeHtml(tr('canvas.width'))}"><span>×</span><input type="number" data-param="${hKey}" value="${escapeHtml(settings[hKey] || '')}" placeholder="${escapeHtml(tr('canvas.height'))}"></div>
                </div>
            </div>` : ''}
        </div>
    </div>`;
}
function renderOutputFormatControl(){
    const param = apiImageModelSpec(settings)?.parameters?.output_format;
    if(!param || !Array.isArray(param.options)) return '';
    const value = apiImageOutputFormat(settings);
    return `<div class="smart-control output-format-control">
        <button class="smart-pill" type="button" ${imageParamNameAttributes(value.toUpperCase())}><svg class="ico" aria-hidden="true"><use href="#i-sliders-horizontal"/></svg><span>${escapeHtml(value.toUpperCase())}</span></button>
        <div class="smart-popover compact-popover">
            <div class="smart-popover-title">${escapeHtml(tr('smart.outputFormat'))}</div>
            <div class="seg-row">
                ${param.options.map(k => `<button type="button" class="${k === value ? 'active' : ''}" data-smart-param="outputFormat" data-smart-value="${escapeHtml(k)}">${escapeHtml(String(k).toUpperCase())}</button>`).join('')}
            </div>
        </div>
    </div>`;
}
function renderQualityControl(){
    if((apiImageModelSpec(settings)?.limits?.unsupported_params || []).includes('quality')) return '';
    const value = settings.quality || 'auto';
    const labels = {auto:tr('smart.qualityAuto'), low:tr('smart.qualityLow'), medium:tr('smart.qualityMid'), high:tr('smart.qualityHigh')};
    return `<div class="smart-control quality-control">
        <button class="smart-pill" type="button" ${imageParamNameAttributes(labels[value] || value)}><svg class="ico" aria-hidden="true"><use href="#i-sliders-horizontal"/></svg><span>${escapeHtml(labels[value] || value)}</span></button>
        <div class="smart-popover compact-popover">
            <div class="smart-popover-title">${escapeHtml(tr('smart.quality'))}</div>
            <div class="seg-row">
                ${Object.entries(labels).map(([k, l]) => `<button type="button" class="${k === value ? 'active' : ''}" data-smart-param="quality" data-smart-value="${escapeHtml(k)}">${escapeHtml(l)}</button>`).join('')}
            </div>
        </div>
    </div>`;
}
function renderCountVisualControl(){
    const value = Number(settings.count || 1);
    return `<div class="smart-control count-control">
        <button class="smart-pill" type="button"><svg class="ico" aria-hidden="true"><use href="#i-copy"/></svg><span>${value}${window.StudioI18n?.lang?.() !== 'en' ? ' ' + escapeHtml(tr('smart.countUnit')) : ''}</span></button>
        <div class="smart-popover compact-popover" style="min-width:170px">
            <div class="smart-popover-title">${escapeHtml(tr('smart.count'))}</div>
            <div class="count-grid">
                ${[1,2,3,4,5,6,7,8].map(n => `<button type="button" class="count-cell ${n === value ? 'active' : ''}" data-smart-param="count" data-smart-value="${n}">${n}</button>`).join('')}
            </div>
        </div>
    </div>`;
}
const RH_KNOWN_FIELD_OPTIONS = {
    aspectRatio:['1:1','16:9','9:16','4:3','3:4','4:5','5:4','3:2','2:3','21:9','9:21'],
    aspect_ratio:['1:1','16:9','9:16','4:3','3:4','4:5','5:4','3:2','2:3','21:9','9:21'],
    ratio:['1:1','16:9','9:16','21:9','9:21','4:3','3:4','4:5','5:4','3:2','2:3'],
    resolution:['1k','2k','4k','8k'],
    size:['512','768','1024','1280','1536','2048'],
    quality:['low','medium','high','best'],
    scheduler:['normal','karras','exponential','sgm_uniform','simple','ddim_uniform'],
    sampler:['euler','euler_ancestral','heun','dpm_2','dpm_2_ancestral','lms','dpmpp_2m','dpmpp_sde','ddim','uni_pc']
};
function rhParamKey(nodeId, fieldName){
    return `${nodeId ?? ''}::${fieldName ?? ''}`;
}
function rhFieldKind(field){
    const type = String(field?.fieldType || '').trim().toUpperCase();
    if(type === 'IMAGE') return 'image';
    if(type === 'VIDEO') return 'video';
    if(type === 'AUDIO') return 'audio';
    if(type === 'SLIDER') return 'slider';
    if(['NUMBER','FLOAT','INTEGER','INT'].includes(type)) return 'number';
    if(['BOOLEAN','BOOL'].includes(type)) return 'boolean';
    const key = `${field?.fieldName || ''} ${field?.fieldValue || ''}`.toLowerCase();
    if(/\b(image|img|mask|photo|picture)\b/.test(key) || /\.(png|jpe?g|webp|gif|bmp)(\?|$)/i.test(key)) return 'image';
    if(/\b(video|movie|mp4)\b/.test(key) || /\.(mp4|webm|mov|m4v|mkv)(\?|$)/i.test(key)) return 'video';
    if(/\b(audio|sound|music|voice)\b/.test(key) || /\.(mp3|wav|ogg|m4a|flac|aac)(\?|$)/i.test(key)) return 'audio';
    return 'text';
}
function rhFieldRole(field){
    const kind = rhFieldKind(field);
    if(['image','video','audio','number','slider','boolean'].includes(kind)) return kind;
    const text = `${field?.fieldName || ''} ${field?.label || ''} ${field?.group || ''}`.toLowerCase();
    if(/prompt|positive|negative|text|caption|description|关键词|提示词|正向|负向/.test(text)) return 'prompt';
    return 'text';
}
function rhExtractFieldOptions(field){
    const candidates = [field?.fieldData, field?.options, field?.list, field?.values, field?.enum, field?.choices, field?.items, field?.selectOptions, field?.dropdown];
    for(const candidate of candidates){
        if(!Array.isArray(candidate) || !candidate.length) continue;
        if(candidate.every(x => ['string','number'].includes(typeof x))) return candidate.map(String);
        if(candidate.every(x => x && typeof x === 'object' && ('value' in x || 'label' in x || 'name' in x))){
            return candidate.map(x => x.value ?? x.label ?? x.name).filter(v => v !== undefined && v !== null).map(String);
        }
    }
    const name = String(field?.fieldName || '').trim();
    if(name){
        if(RH_KNOWN_FIELD_OPTIONS[name]) return RH_KNOWN_FIELD_OPTIONS[name].map(String);
        const hit = Object.keys(RH_KNOWN_FIELD_OPTIONS).find(k => k.toLowerCase() === name.toLowerCase());
        if(hit) return RH_KNOWN_FIELD_OPTIONS[hit].map(String);
    }
    return null;
}
function rhDefaultValue(field){
    let value = field?.fieldValue;
    if(Array.isArray(value)) value = value[0];
    if(value === undefined || value === null || typeof value === 'object') return '';
    return String(value);
}
function rhRandomEnabled(field){
    return rhFieldKind(field) === 'number' && field?.random_enabled === true;
}
function smartRhRandomActive(key){
    return smartRhRandomActiveFor(settings, key);
}
function smartRhRandomActiveFor(sourceSettings=settings, key){
    sourceSettings = sourceSettings || settings;
    sourceSettings.rhRandomActive = sourceSettings.rhRandomActive || {};
    return sourceSettings.rhRandomActive[key] !== false;
}
function toggleSmartRhRandom(key, {human=false}={}){
    const field = rhActiveFields().find(f => rhParamKey(f.nodeId, f.fieldName) === key);
    if(!rhRandomEnabled(field) || (human && !smartHumanSettingsEditable())) return;
    const action = human ? beginSmartSettingsHumanEdit(['rhRandomActive']) : null;
    settings.rhRandomActive = settings.rhRandomActive || {};
    settings.rhRandomActive[key] = !smartRhRandomActive(key);
    persistActiveSmartSettings();
    if(action) finishSmartNodeHumanEdit(action);
    renderDynamicParams();
    scheduleSave();
}
function smartRhRandomValue(field){
    return smartRandomValue({
        input:field.fieldName,
        name:field.label || field.fieldName,
        min:field.min,
        max:field.max,
        step:field.step,
        type:'number'
    });
}
function rhParamValue(field, media=null, sourceSettings=settings, fields=null, randomValues=smartRhRandomValues){
    sourceSettings = sourceSettings || settings;
    sourceSettings.rhParams = sourceSettings.rhParams || {};
    const key = rhParamKey(field.nodeId, field.fieldName);
    const param = sourceSettings.rhParams[key];
    const kind = rhFieldKind(field);
    if(['image','video','audio'].includes(kind)){
        const idx = rhFieldIndexes(fields || rhActiveFields(sourceSettings))[key] || 0;
        const up = media?.[kind]?.[idx]?.url || '';
        return up || param?.value || rhDefaultValue(field);
    }
    if(rhRandomEnabled(field) && smartRhRandomActiveFor(sourceSettings, key)){
        if(randomValues[key] === undefined) randomValues[key] = smartRhRandomValue(field);
        return randomValues[key];
    }
    if(rhFieldRole(field) === 'prompt') return param?.value ?? (media?.prompt || rhDefaultValue(field));
    return param?.value ?? rhDefaultValue(field);
}
function rhDefaultPromptSuggestion(sourceSettings=settings){
    if(sourceSettings.engine !== 'runninghub') return '';
    const fields = rhActiveFields(sourceSettings).filter(field => rhFieldRole(field) === 'prompt');
    for(const field of fields){
        const value = rhDefaultValue(field).trim();
        if(value) return value;
    }
    return '';
}
function updatePromptPlaceholder(){
    if(!promptInput) return;
    const suggestion = rhDefaultPromptSuggestion();
    promptInput.dataset.placeholder = suggestion || tr('smart.promptPlaceholder');
}
function rhFieldIndexes(fields){
    const counters = {image:0, video:0, audio:0};
    const map = {};
    sortRunningHubFields(fields).forEach(field => {
        const kind = rhFieldKind(field);
        if(['image','video','audio'].includes(kind)){
            map[rhParamKey(field.nodeId, field.fieldName)] = counters[kind]++;
        }
    });
    return map;
}
function tempShUploadedUrlFor(url, sourceSettings=settings){
    const source = String(url || '');
    const manualLinks = ((sourceSettings || settings).videoTempShLinks || []).filter(item => item?.manual === true);
    const links = [...(transientSmartCloudLinks || []), ...manualLinks];
    const match = links.find(item =>
        item?.url && (item?.source === source || item?.originalLocalUrl === source || item?.url === source)
    );
    return match?.url || url;
}
function mediaRefSourceUrl(ref){
    return localDisplayUrlForMediaItem(ref) || ref?.sourceUrl || ref?.originalLocalUrl || ref?.url || '';
}
function manualSmartVideoLink(sourceSettings=settings){
    return ((sourceSettings || settings).videoTempShLinks || []).find(item => item?.manual === true && item?.url) || null;
}
function renderedInputMediaRefs(){
    if(!inputThumbsRow) return [];
    return [...inputThumbsRow.querySelectorAll('.input-thumb')].map((el, index) => ({
        url:el.dataset.url || '',
        sourceUrl:el.dataset.sourceUrl || el.dataset.url || '',
        nodeId:el.dataset.nodeId || '',
        imageIndex:Number.isFinite(Number(el.dataset.imageIndex)) ? Number(el.dataset.imageIndex) : index,
        name:tr('smart.inputNum').replace('{n}', String(index + 1)),
        role:`image_${index + 1}`
    })).filter(ref => ref.url);
}
function currentSmartMediaRefs(node){
    if(!node) return [];
    const request = buildPromptRequest(node, null, true, smartLoopContext);
    return (request.refs || []).filter(ref => ref?.url && ['image','video'].includes(mediaKindForItem(ref)));
}
function currentUploadMediaRefs(node){
    const rendered = renderedInputMediaRefs();
    if(rendered.length) return rendered;
    return currentSmartMediaRefs(node);
}
function currentSmartMediaLinks(node=null){
    return currentUploadMediaRefs(node || activeSettingsSubject()).map(ref => {
        const sourceUrl = mediaRefSourceUrl(ref);
        const uploaded = tempShUploadedUrlFor(sourceUrl);
        return uploaded && uploaded !== sourceUrl ? uploaded : '';
    }).filter(Boolean);
}
function clearManualSmartVideoUrl(){
    settings.videoTempShLinks = (settings.videoTempShLinks || []).filter(item => item?.manual !== true);
}
function splitManualMediaUrls(text){
    return String(text || '')
        .split(/[\s,，]+/)
        .map(url => url.trim())
        .filter(Boolean);
}
async function uploadMediaRefToCloud(ref){
    const kind = mediaKindForItem(ref);
    const sourceUrl = mediaRefSourceUrl(ref);
    if(!sourceUrl) throw new Error(tr('smart.noMediaToUpload'));
    const existing = tempShUploadedUrlFor(sourceUrl);
    if(existing && existing !== sourceUrl) return existing;
    if(/^https?:\/\//i.test(sourceUrl)) return sourceUrl;
    const response = await fetch('/api/cloud-video/upload', {
        method:'POST',
        headers:{'Content-Type':'application/json'},
        body:JSON.stringify({url:sourceUrl, service:'auto'})
    });
    if(!response.ok) throw new Error(await smartResponseErrorMessage(response, tr('smart.cloudUploadFailed')));
    const data = await response.json();
    const uploadedUrl = data.url || '';
    if(!uploadedUrl) throw new Error(tr('smart.cloudNoUrl'));
    transientSmartCloudLinks = [
        ...(transientSmartCloudLinks || []).filter(item => item?.source !== sourceUrl),
        {source:sourceUrl, url:uploadedUrl, expires:data.expires || '3 days', kind}
    ];
    return uploadedUrl;
}
function applyManualVideoUrlToSmartRef(ref, manualUrl){
    if(!manualUrl) return;
    const sourceUrl = mediaRefSourceUrl(ref) || manualUrl;
    settings.videoTempShLinks = [
        ...(settings.videoTempShLinks || []).filter(item => item?.source !== sourceUrl),
        {source:sourceUrl, url:manualUrl, manual:true}
    ];
}
async function setCurrentSmartManualVideoUrl({human=false, trustedSource}={}){
    const node = activeSettingsSubject();
    if(!node || (human && !smartHumanSettingsEditable())) return '';
    const targetId = node.id;
    const refs = currentUploadMediaRefs(node);
    const firstLocal = refs.find(ref => ref?.url && !isRemoteVideoReferenceUrl(ref.url));
    const firstAny = firstLocal || refs[0] || null;
    const linkedUrls = currentSmartMediaLinks(node);
    const currentLinks = linkedUrls.length ? linkedUrls : (firstAny ? [tempShUploadedUrlFor(mediaRefSourceUrl(firstAny))] : []);
    const value = await openAssetNameDialog({
        title:refs.length > 1 ? trf('smart.mediaUrlDialogTitleMultiple', {n: refs.length}) : tr('smart.mediaUrlDialogTitle'),
        value:currentLinks.filter(isRemoteVideoReferenceUrl).join('\n'),
        placeholder:refs.length > 1 ? tr('smart.mediaUrlPlaceholderMultiple') : tr('smart.mediaUrlPlaceholderSingle'),
        cancelValue:null,
        multiline:refs.length > 1
    });
    if(value === null) return '';
    const urls = splitManualMediaUrls(value);
    const invalid = urls.find(url => !isRemoteVideoReferenceUrl(url));
    if(invalid){
        toast(tr('smart.manualUrlInvalid'));
        return '';
    }
    // Only the original live target may receive the confirmed patch. Keep all
    // unrelated settings that may have arrived while the dialog was open.
    const live = canvasState.nodes.find(item => item.id === targetId);
    if(!live || (human && (live.running || live.readonly || live.readOnly))) return '';
    const action = human ? beginSmartSettingsHumanEdit(['videoTempShLinks', 'videoTrustedSource'], live) : null;
    const links = (live.runSettings?.videoTempShLinks || []).filter(item => item?.manual !== true);
    const targets = refs.length ? refs : [firstAny].filter(Boolean);
    urls.forEach((url, index) => {
        const target = targets[index] || targets[targets.length - 1] || {url};
        const source = mediaRefSourceUrl(target) || url;
        const existing = links.findIndex(item => item?.source === source);
        if(existing >= 0) links.splice(existing, 1);
        links.push({source, url, manual:true});
    });
    const patch = {videoTempShLinks:links, ...(trustedSource === undefined ? {} : {videoTrustedSource:trustedSource})};
    live.runSettings = {...live.runSettings, ...patch};
    if(activeComposerNode()?.id === targetId) Object.assign(settings, patch);
    if(action) finishSmartNodeHumanEdit(action);
    rememberRecentSmartSettings(live.runSettings, live);
    scheduleSave();
    render();
    toast(urls.length ? trf('smart.mediaUrlsSet', {n: urls.length}) : tr('smart.manualUrlCleared'));
    return urls[0] || '';
}
async function uploadCurrentSmartVideosToCloud(){
    const node = activeSettingsSubject();
    if(!node) return [];
    savePromptDraftForCurrent();
    const refs = currentUploadMediaRefs(node);
    const localRefs = refs.filter(ref => {
        const sourceUrl = ref?.sourceUrl || ref?.originalLocalUrl || ref?.url || '';
        if(!sourceUrl) return false;
        const uploaded = tempShUploadedUrlFor(sourceUrl);
        return uploaded !== sourceUrl || !isRemoteVideoReferenceUrl(sourceUrl);
    });
    if(!localRefs.length){
        toast(tr('smart.inputAlreadyCloud'));
        return [];
    }
    const btn = dynamicParams?.querySelector('[data-trusted-source="cloud"]') || inputThumbsRow?.querySelector('[data-temp-sh-upload-video]');
    if(btn) btn.disabled = true;
    toast(trf('smart.uploadingMedia', {n: localRefs.length}));
    try {
        const urls = [];
        for(const ref of localRefs){
            urls.push(await uploadMediaRefToCloud(ref));
        }
        toast(trf('smart.cloudUploadDone', {n: urls.length}));
        return urls;
    } finally {
        if(btn) btn.disabled = false;
    }
}
async function rhUploadValueIfNeeded(value, sourceSettings=settings){
    const text = String(value || '').trim();
    if(!text) return '';
    if(!/^https?:\/\//i.test(text) && !text.startsWith('/output/') && !text.startsWith('/assets/')) return text;
    const res = await fetch('/api/runninghub/upload-asset', {
        method:'POST',
        headers:{'Content-Type':'application/json'},
        body:JSON.stringify({url:text, useWallet:(sourceSettings || settings).rhPayment === 'wallet'})
    });
    const data = await res.json();
    if(!res.ok || data.success === false) throw new Error(data.detail || data.error || tr('smart.rhUploadFailed'));
    return data.data?.fileName || text;
}
async function rhBuildNodeInfoList(media, sourceSettings=settings, randomValues=smartRhRandomValues){
    const fields = rhActiveFields(sourceSettings);
    const result = [];
    const indexes = rhFieldIndexes(fields);
    for(const field of fields){
        const kind = rhFieldKind(field);
        const key = rhParamKey(field.nodeId, field.fieldName);
        let value = rhParamValue(field, media, sourceSettings, fields, randomValues);
        if(rhFieldRole(field) === 'prompt' && !String(value || '').trim()) value = rhDefaultValue(field);
        if(['image','video','audio'].includes(kind)) value = await rhUploadValueIfNeeded(value, sourceSettings);
        if(['number','slider'].includes(kind) && String(value ?? '').trim() !== '' && !Number.isNaN(Number(value))) value = Number(value);
        result.push({nodeId:field.nodeId, fieldName:field.fieldName, fieldValue:value});
    }
    return result;
}
function renderRhSettingField(field){
    const key = rhParamKey(field.nodeId, field.fieldName);
    const kind = rhFieldRole(field);
    const label = field.label || field.fieldName || 'Field';
    const value = rhParamValue(field, null);
    const options = rhExtractFieldOptions(field);
    if(kind === 'boolean'){
        const active = String(value).toLowerCase() === 'true';
        return `<button type="button" class="setting-check ${active ? 'active' : ''}" data-rh-bool="${escapeHtml(key)}"><span class="check-box"></span><span>${escapeHtml(label)}</span></button>`;
    }
    if(kind === 'slider'){
        const min = Number.isFinite(Number(field.min)) ? Number(field.min) : 0;
        const max = Number.isFinite(Number(field.max)) && Number(field.max) > min ? Number(field.max) : 1;
        const step = Number.isFinite(Number(field.step)) && Number(field.step) > 0 ? Number(field.step) : 0.01;
        const numericValue = Number.isFinite(Number(value)) ? Number(value) : min;
        return `<div class="smart-control rh-slider-control" title="${escapeHtml(label)}">
            <button class="smart-pill" type="button"><span class="sub">${escapeHtml(label)}</span><span class="rh-slider-pill-value">${escapeHtml(numericValue)}</span></button>
            <div class="smart-popover compact-popover rh-picker-popover rh-param-popover rh-slider-popover">
                <div class="smart-popover-title"><span>${escapeHtml(label)}</span><span class="rh-slider-value">${escapeHtml(numericValue)}</span></div>
                <input type="range" class="smart-range rh-slider-input" data-rh-param="${escapeHtml(key)}" data-rh-type="slider" min="${escapeHtml(min)}" max="${escapeHtml(max)}" step="${escapeHtml(step)}" value="${escapeHtml(numericValue)}">
            </div>
        </div>`;
    }
    if(options?.length){
        const curLabel = String(value || options[0] || label);
        return `<div class="smart-control rh-dropdown-control" title="${escapeHtml(label)}">
            <button class="smart-pill" type="button"><span class="sub">${escapeHtml(curLabel)}</span><svg class="ico pill-caret" aria-hidden="true"><use href="#i-chevron-down"/></svg></button>
            <div class="smart-popover compact-popover rh-picker-popover rh-param-popover">
                <div class="smart-popover-title">${escapeHtml(label)}</div>
                <div class="model-list rh-param-list">
                    ${options.map(o => `<button type="button" class="direct-option ${String(o) === String(value) ? 'active' : ''}" data-rh-pick="${escapeHtml(key)}" data-rh-value="${escapeHtml(o)}"><span>${escapeHtml(o)}</span></button>`).join('') || `<div class="muted-note">${escapeHtml(tr('smart.noOption'))}</div>`}
                </div>
            </div>
        </div>`;
    }
    const type = kind === 'number' ? 'number' : 'text';
    const inputHtml = `<input type="${type}" data-rh-param="${escapeHtml(key)}" value="${escapeHtml(value)}">`;
    if(kind === 'number' && rhRandomEnabled(field)){
        const active = smartRhRandomActive(key);
        return `<div class="num-with-dice" title="${escapeHtml(label)}">
            <span class="num-label">${escapeHtml(label)}</span>
            ${inputHtml}
            <button type="button" class="dice-btn ${active ? 'active' : ''}" data-rh-random="${escapeHtml(key)}" title="${escapeHtml(active ? tr('smart.diceOn') : tr('smart.diceOff'))}"><svg class="ico" aria-hidden="true"><use href="#i-dice-5"/></svg></button>
        </div>`;
    }
    return `<div class="num-compact ${type === 'text' ? 'rh-text-param' : ''}" title="${escapeHtml(label)}"><span class="num-label">${escapeHtml(label)}</span>${inputHtml}</div>`;
}
function smartRandomValue(field){
    const isFloat = Number(field.step) > 0 && Number(field.step) < 1;
    let min = Number.isFinite(Number(field.min)) ? Number(field.min) : null;
    let max = Number.isFinite(Number(field.max)) ? Number(field.max) : null;
    const name = `${field.input || ''} ${field.name || ''}`.toLowerCase();
    const looksSeed = name.includes('seed') || name.includes('noise') || name.includes('随机') || name.includes('噪');
    if(min === null) min = looksSeed ? 1 : 0;
    if(max === null || max <= min) max = looksSeed ? 4294967295 : 999999;
    if(looksSeed) max = Math.min(max, 4294967295);
    const value = min + Math.random() * (max - min);
    if(isFloat){
        const precision = Math.min(8, Math.max(1, String(field.step).split('.')[1]?.length || 2));
        return Number(value.toFixed(precision));
    }
    return Math.floor(value);
}
function setDynamicSetting(key, value, {human=false}={}){
    if(human && !smartHumanSettingsEditable()) return;
    if(key === 'provider_id' && settings.provider_id === value
        && (settings.model || '') === (imageProviderSelection(settings).models[0] || '')){
        // #465：重复选择不能把编辑区的默认值合进已有节点。
        renderDynamicParams();
        return;
    }
    const action = human ? beginSmartSettingsHumanEdit(smartHumanSettingKeys(key), activeComposerNode(), ['outpaintSize']) : null;
    const numericKeys = new Set(['count','width','height','videoDuration','enhanceStrength','enhanceUpscaleRes','editUpscaleRes','customRatioWidth','customRatioHeight','customWidth','customHeight','msCustomRatioWidth','msCustomRatioHeight','msCustomWidth','msCustomHeight']);
    const layoutKeys = new Set(['routingMode','anglePreset','provider_id','model','resolution','ratio','msgenModel','msCustomModel','msResolution','msRatio','videoRoutingMode','videoProvider','videoModel','videoAspect','videoResolution','quality','outputFormat','count','rhConfigKey','rhPayment','rhInstanceType']);
    const previousProvider = settings.provider_id;
    settings[key] = numericKeys.has(key) && value !== '' ? Number(value) : value;
    if(key === 'provider_id'){
        const selection = imageProviderSelection(settings);
        // Keep the saved model when switching to a provider that offers it (#465).
        settings.model = (previousProvider !== settings.provider_id && selection.selectedModel) || selection.models[0] || '';
    }
    if(key === 'videoProvider') settings.videoModel = '';
    if(key === 'model') alignRatioToModel(settings);
    if(key === 'model' && settings.routingMode !== 'manual') settings.routingMode = 'manual';
    if(key === 'videoModel' && settings.videoRoutingMode !== 'manual') settings.videoRoutingMode = 'manual';
    if(key === 'videoMultimodal') settings._videoMultimodalUserSet = true;
    if(key === 'videoMultimodal' && settings.videoMultimodal) settings.videoUseFrameRoles = false;
    normalizeSmartVideoModeSettings(settings, key === 'videoUseFrameRoles');
    if(key === 'resolution'){
        if(settings.resolution === 'custom') settings.ratio = '';
        else if(!settings.ratio) settings.ratio = 'square';
    }
    if(key === 'ratio') applySourceRatioToSettings('');
    if(key === 'msResolution'){
        if(settings.msResolution === 'custom') settings.msRatio = '';
        else if(!settings.msRatio) settings.msRatio = 'square';
    }
    if(key === 'msRatio') applySourceRatioToSettings('ms');
    if(key === 'customRatioWidth' || key === 'customRatioHeight'){
        settings.customRatio = settings.customRatioWidth && settings.customRatioHeight ? `${settings.customRatioWidth}:${settings.customRatioHeight}` : '';
        settings.ratio = 'custom';
    }
    if(key === 'msCustomRatioWidth' || key === 'msCustomRatioHeight'){
        settings.msCustomRatio = settings.msCustomRatioWidth && settings.msCustomRatioHeight ? `${settings.msCustomRatioWidth}:${settings.msCustomRatioHeight}` : '';
        settings.msRatio = 'custom';
    }
    if(key === 'customWidth' || key === 'customHeight'){
        settings.customSize = settings.customWidth && settings.customHeight ? `${settings.customWidth}x${settings.customHeight}` : '';
        settings.resolution = 'custom';
    }
    if(key === 'msCustomWidth' || key === 'msCustomHeight'){
        settings.msCustomSize = settings.msCustomWidth && settings.msCustomHeight ? `${settings.msCustomWidth}x${settings.msCustomHeight}` : '';
        settings.msResolution = 'custom';
    }
    const sizeKeys = new Set(['resolution','ratio','customRatio','customRatioWidth','customRatioHeight','customWidth','customHeight','customSize']);
    const unlockOutpaintSize = settings.outpaintResolutionLocked && sizeKeys.has(key);
    if(unlockOutpaintSize){
        delete settings.outpaintResolutionLocked;
        const subject = activeSettingsSubject();
        if(subject) delete subject.outpaintSize;
    }
    if(key === 'rhConfigKey'){
        settings.rhParams = {};
        settings.rhRandomActive = {};
    }
    // Compare the settled video provider/model pair for ownership tracking.
    if(human && key === 'videoProvider'){
        const normalized = sanitizeSmartApiSelection({...settings});
        settings.videoProvider = normalized.videoProvider;
        settings.videoModel = normalized.videoModel;
    }
    persistActiveSmartSettings();
    rememberRecentSmartSettings(settings, activeSettingsSubject());
    if(action) finishSmartNodeHumanEdit(action);
    if(layoutKeys.has(key)) renderDynamicParams();
    if(key === 'provider_id' || key === 'model' || key === 'apiKind' || key === 'engine') syncRunButtonState();
    scheduleSave();
}
function closeAllSmartPopovers(){
    document.querySelectorAll('.smart-control.pinned, .smart-control.interacting').forEach(c => c.classList.remove('pinned', 'interacting'));
}
// 悬浮打开弹层后点了里面的参数：标记 interacting，让它熬过重渲染不收起；鼠标真正离开该控件时才关闭。
function markControlInteracting(el){
    const ctrl = el?.closest?.('.smart-control');
    if(ctrl && !ctrl.classList.contains('pinned')) ctrl.classList.add('interacting');
}
function bindDynamicParams(){
    dynamicParams.querySelectorAll('.smart-control').forEach(ctrl => {
        // 悬浮态的多选：鼠标移出整个控件（含上方弹层，弹层是 DOM 子节点）才解除，途中点参数不收起。
        ctrl.onmouseleave = () => ctrl.classList.remove('interacting');
    });
    dynamicParams.querySelectorAll('.smart-control > .smart-pill').forEach(pill => {
        pill.onclick = event => {
            event.preventDefault();
            event.stopPropagation();
            const ctrl = pill.parentElement;
            const wasPinned = ctrl.classList.contains('pinned');
            closeAllSmartPopovers();
            if(!wasPinned) ctrl.classList.add('pinned');
        };
    });
    dynamicParams.querySelectorAll('[data-smart-param]').forEach(btn => {
        btn.onclick = event => {
            event.preventDefault();
            event.stopPropagation();
            markControlInteracting(btn);
            if(btn.disabled) return;
            setDynamicSetting(btn.dataset.smartParam, btn.dataset.smartValue, {human:true});
            if(btn.dataset.smartParam === 'videoDuration') renderDynamicParams();
        };
    });
    dynamicParams.querySelectorAll('[data-model-search]').forEach(modelSearchInput => {
        const optionList = modelSearchInput.closest('.smart-popover')?.querySelector('[data-model-options]');
        if(!optionList) return;
        const emptyState = optionList.querySelector('[data-model-search-empty]');
        const applyModelSearch = () => {
            const query = String(modelSearchInput.value || '').trim().toLocaleLowerCase();
            let visible = 0;
            optionList.querySelectorAll('[data-model-option]').forEach(option => {
                const matches = !query || String(option.dataset.modelOption || '').includes(query);
                option.hidden = !matches;
                if(matches) visible += 1;
            });
            if(emptyState) emptyState.hidden = visible > 0 || !query;
        };
        modelSearchInput.oninput = applyModelSearch;
        modelSearchInput.onmousedown = event => {
            event.stopPropagation();
            markControlInteracting(modelSearchInput);
        };
        modelSearchInput.onclick = event => {
            event.stopPropagation();
            markControlInteracting(modelSearchInput);
        };
        modelSearchInput.onkeydown = event => {
            if(event.key === 'Escape'){
                event.preventDefault();
                modelSearchInput.value = '';
                applyModelSearch();
            }
            event.stopPropagation();
        };
    });
    dynamicParams.querySelectorAll('[data-size-scope]').forEach(btn => {
        btn.onclick = event => {
            event.preventDefault();
            event.stopPropagation();
            markControlInteracting(btn);
            if(btn.disabled || !smartHumanSettingsEditable()) return;
            const prefix = btn.dataset.sizePrefix || '';
            const scope = btn.dataset.sizeScope;
            const resKey = prefix ? `${prefix}Resolution` : 'resolution';
            const ratioKey = prefix ? `${prefix}Ratio` : 'ratio';
            const allowAuto = !prefix && settings.engine === 'api' && settings.apiKind !== 'video' && isGptImageAutoSizeModel(settings.model);
            const action = beginSmartSettingsHumanEdit([resKey, ratioKey]);
            if(scope === 'auto'){
                if(!allowAuto) return;
                settings[resKey] = 'auto';
                if(!settings[ratioKey]) settings[ratioKey] = 'square';
            } else if(scope === 'custom'){
                settings[resKey] = 'custom';
            } else {
                settings[resKey] = ['1k','2k','4k'].includes(settings[resKey]) ? settings[resKey] : sizePickerDefaultResolution(prefix);
                if(!settings[ratioKey] || settings[ratioKey] === 'custom') settings[ratioKey] = 'square';
            }
            persistActiveSmartSettings();
            rememberRecentSmartSettings(settings, activeSettingsSubject());
            finishSmartNodeHumanEdit(action);
            renderDynamicParams();
            scheduleSave();
        };
    });
    dynamicParams.querySelectorAll('[data-param]').forEach(input => {
        input.onclick = event => event.stopPropagation();
        input.oninput = input.onchange = event => {
            event?.stopPropagation?.();
            if(input.disabled || input.readOnly) return;
            setDynamicSetting(input.dataset.param, input.value, {human:true});
            if(input.dataset.param === 'videoDuration' && event?.type === 'change') renderDynamicParams();
        };
    });
    dynamicParams.querySelectorAll('[data-toggle-param]').forEach(btn => {
        btn.onclick = event => {
            event.preventDefault();
            event.stopPropagation();
            if(btn.disabled || !smartHumanSettingsEditable()) return;
            const action = beginSmartSettingsHumanEdit(smartHumanSettingKeys(btn.dataset.toggleParam));
            settings[btn.dataset.toggleParam] = !settings[btn.dataset.toggleParam];
            if(btn.dataset.toggleParam === 'videoMultimodal') settings._videoMultimodalUserSet = true;
            if(btn.dataset.toggleParam === 'videoMultimodal' && settings.videoMultimodal) settings.videoUseFrameRoles = false;
            normalizeSmartVideoModeSettings(settings, btn.dataset.toggleParam === 'videoUseFrameRoles');
            persistActiveSmartSettings();
            finishSmartNodeHumanEdit(action);
            renderDynamicParams();
            scheduleSave();
        };
    });
    dynamicParams.querySelectorAll('[data-trusted-source]').forEach(btn => {
        btn.onclick = async event => {
            event.preventDefault();
            event.stopPropagation();
            const src = btn.dataset.trustedSource;
            if(btn.disabled || !smartHumanSettingsEditable()) return;
            if(src === 'manual'){
                try { await setCurrentSmartManualVideoUrl({human:true, trustedSource:'manual'}); }
                catch(error){ toast((error.message || tr('smart.opFailed')).slice(0, 180)); }
                return;
            }
            const action = beginSmartSettingsHumanEdit(['videoTrustedSource']);
            settings.videoTrustedSource = ['library','cloud','manual'].includes(src) ? src : 'library';
            persistActiveSmartSettings();
            finishSmartNodeHumanEdit(action);
            renderDynamicParams();
            scheduleSave();
            try {
                if(src === 'cloud') await uploadCurrentSmartVideosToCloud();
            } catch(e) {
                toast((e.message || tr('smart.opFailed')).slice(0, 180));
            }
        };
    });
    dynamicParams.querySelectorAll('[data-rh-bool]').forEach(btn => {
        btn.onclick = event => {
            event.preventDefault();
            event.stopPropagation();
            if(btn.disabled || !smartHumanSettingsEditable()) return;
            const action = beginSmartSettingsHumanEdit(['rhParams']);
            settings.rhParams = settings.rhParams || {};
            const key = btn.dataset.rhBool;
            const field = rhActiveFields().find(f => rhParamKey(f.nodeId, f.fieldName) === key);
            const cur = settings.rhParams[key] || {};
            const on = String(rhParamValue(field, null)).toLowerCase() === 'true';
            settings.rhParams[key] = {...cur, value:String(!on)};
            persistActiveSmartSettings();
            finishSmartNodeHumanEdit(action);
            renderDynamicParams();
            scheduleSave();
        };
    });
    dynamicParams.querySelectorAll('[data-rh-param]').forEach(input => {
        input.onclick = event => event.stopPropagation();
        input.oninput = input.onchange = event => {
            event?.stopPropagation?.();
            if(input.disabled || input.readOnly || !smartHumanSettingsEditable()) return;
            const action = beginSmartSettingsHumanEdit(['rhParams']);
            const key = input.dataset.rhParam;
            settings.rhParams = settings.rhParams || {};
            const cur = settings.rhParams[key] || {};
            settings.rhParams[key] = {...cur, value:input.value};
            const control = input.closest('.smart-control');
            const valueText = control?.querySelector('.rh-slider-value');
            const pillValue = control?.querySelector('.rh-slider-pill-value');
            if(valueText) valueText.textContent = input.value;
            if(pillValue) pillValue.textContent = input.value;
            persistActiveSmartSettings();
            finishSmartNodeHumanEdit(action);
            scheduleSave();
        };
        if(input.dataset.rhType === 'slider'){
            input.onpointerup = () => input.blur();
            input.onmouseleave = () => {
                if(!input.closest('.smart-control')?.matches(':hover')) input.blur();
            };
        }
    });
    dynamicParams.querySelectorAll('[data-rh-pick]').forEach(btn => {
        btn.onclick = event => {
            event.preventDefault();
            event.stopPropagation();
            if(btn.disabled || !smartHumanSettingsEditable()) return;
            const action = beginSmartSettingsHumanEdit(['rhParams']);
            const key = btn.dataset.rhPick;
            const value = btn.dataset.rhValue;
            settings.rhParams = settings.rhParams || {};
            const cur = settings.rhParams[key] || {};
            settings.rhParams[key] = {...cur, value};
            const popover = btn.closest('.smart-popover');
            const control = btn.closest('.smart-control');
            const pillSub = control?.querySelector('.smart-pill .sub');
            if(pillSub) pillSub.textContent = value;
            if(popover){
                popover.querySelectorAll('[data-rh-pick]').forEach(b => {
                    if(b.dataset.rhPick === key) b.classList.toggle('active', b.dataset.rhValue === value);
                });
            }
            closeAllSmartPopovers();
            persistActiveSmartSettings();
            finishSmartNodeHumanEdit(action);
            scheduleSave();
        };
    });
    dynamicParams.querySelectorAll('[data-rh-random]').forEach(btn => {
        btn.onclick = event => {
            event.preventDefault();
            event.stopPropagation();
            if(btn.disabled) return;
            toggleSmartRhRandom(btn.dataset.rhRandom, {human:true});
        };
    });
}
async function loadConfig(){
    try {
        const cfg = await fetch('/api/config').then(r => r.json());
        apiProviders = Array.isArray(cfg.api_providers) ? cfg.api_providers : [];
        // 加载 model_specs.json（模型能力/参数的权威来源）。失败不阻塞，UI 回退 provider 配置。
        try {
            const spec = await fetch('/api/model-specs').then(r => r.ok ? r.json() : null);
            if(spec && typeof spec === 'object'){ modelSpecs = Object.assign({}, modelSpecs, spec); }
        } catch(_){ /* #348: model-specs 拉取失败不阻塞（见上方注释）——UI 回退 provider 配置 */ }
        // 提供商配置已就绪即先渲染参数面板。
        sanitizeSmartApiSelection(settings);
        updateProviderModels();
        lastConfigRefreshAt = Date.now();
        sanitizeSmartApiSelection(settings);
        updateProviderModels();
    } catch(e) {
        toast(tr('smart.toastApiSettingsFail'));
    }
}

async function refreshSmartConfigFromSettings(){
    await loadConfig();
    renderDynamicParams();
    // Provider changes refresh the available choices only. They must not
    // rewrite the selected node's generation snapshot while a settings panel
    // is open; each node keeps its own runSettings for reproducibility.
    if(composer?.classList?.contains('open')) render();
}
function loadPromptPresets(){
    try {
        const list = JSON.parse(localStorage.getItem(PROMPT_PRESETS_KEY) || '[]');
        promptPresets = Array.isArray(list) ? list.filter(p => p?.id && typeof p.text === 'string') : [];
    } catch(e) {
        promptPresets = [];
    }
}
function savePromptPresets(){
    localStorage.setItem(PROMPT_PRESETS_KEY, JSON.stringify(promptPresets));
}
function defaultPromptTemplateGroups(){
    return [
        {id:'view', name:tr('smart.tplCatView')},
        {id:'storyboard', name:tr('smart.tplCatStoryboard')},
        {id:'character', name:tr('smart.tplCatCharacter')},
        {id:'product', name:tr('smart.tplCatProduct')},
        {id:'lighting', name:tr('smart.tplCatLighting')},
        {id:'mine', name:tr('smart.tplCatMine')}
    ];
}
function loadPromptTemplateGroups(){
    try {
        const list = JSON.parse(localStorage.getItem(PROMPT_TEMPLATE_GROUPS_KEY) || '[]');
        const valid = Array.isArray(list) ? list.filter(g => g?.id && g?.name) : [];
        const defaults = defaultPromptTemplateGroups();
        promptTemplateGroups = defaults.map(group => valid.find(g => g.id === group.id) || group);
        valid.filter(g => !promptTemplateGroups.some(x => x.id === g.id)).forEach(g => promptTemplateGroups.push(g));
    } catch(e) {
        promptTemplateGroups = defaultPromptTemplateGroups();
    }
}
function savePromptTemplateGroups(){
    localStorage.setItem(PROMPT_TEMPLATE_GROUPS_KEY, JSON.stringify(promptTemplateGroups));
}
function loadPromptTemplateOverrides(){
    try {
        const data = JSON.parse(localStorage.getItem(PROMPT_TEMPLATE_OVERRIDES_KEY) || '{}');
        promptTemplateOverrides = {
            hiddenBuiltinIds:Array.isArray(data.hiddenBuiltinIds) ? data.hiddenBuiltinIds : [],
            editedBuiltins:data.editedBuiltins && typeof data.editedBuiltins === 'object' ? data.editedBuiltins : {}
        };
    } catch(e) {
        promptTemplateOverrides = {hiddenBuiltinIds:[], editedBuiltins:{}};
    }
}
function savePromptTemplateOverrides(){
    localStorage.setItem(PROMPT_TEMPLATE_OVERRIDES_KEY, JSON.stringify(promptTemplateOverrides));
}
async function loadPromptTemplates(){
    try {
        const data = await fetch('/api/prompt-libraries').then(r => r.ok ? r.json() : {library:{libraries:[]}});
        promptLibraries = Array.isArray(data.library?.libraries) ? data.library.libraries : [];
        if(!promptLibraries.length) {
            const fallback = await fetch('/api/smart-canvas/prompt-templates').then(r => r.ok ? r.json() : {templates:[]});
            builtinPromptTemplates = Array.isArray(fallback.templates) ? fallback.templates.filter(t => t?.id && t?.positive) : [];
            promptLibraries = [{id:'system', name:tr('smart.systemPromptLibrary'), readonly:true, items:builtinPromptTemplates}];
        } else {
            const system = promptLibraries.find(lib => lib.id === 'system') || promptLibraries[0];
            builtinPromptTemplates = Array.isArray(system?.items) ? system.items.filter(t => t?.id && t?.positive) : [];
        }
        if(!promptLibraries.some(lib => lib.id === activePromptLibraryId)) activePromptLibraryId = promptLibraries[0]?.id || 'system';
        renderPromptLibrarySelect();
    } catch(e) {
        // #348: 用户打开面板/切换词库时失败——面板会变空，必须提示原因。
        console.warn('[smart-canvas] 提示词模板库加载失败', e);
        window.ffToast?.error?.(`提示词模板库加载失败：${e && e.message ? e.message : String(e)}`);
        builtinPromptTemplates = [];
        promptLibraries = [];
    }
}
function activePromptLibrary(){
    return promptLibraries.find(lib => lib.id === activePromptLibraryId) || promptLibraries[0] || {id:'system', name:tr('smart.systemPromptLibrary'), readonly:true, items:builtinPromptTemplates};
}
function renderPromptLibrarySelect(){
    if(!promptTemplateLibrarySelect) return;
    promptTemplateLibrarySelect.innerHTML = promptLibraries.map(lib => `<option value="${escapeAttr(lib.id)}" ${lib.id === activePromptLibraryId ? 'selected' : ''}>${escapeHtml(lib.name || tr('smart.promptLibrary'))}</option>`).join('');
}
function promptTemplateItems(){
    const activeLibrary = activePromptLibrary();
    if(activeLibrary.id !== 'system'){
        return (activeLibrary.items || []).filter(t => t?.id && t?.positive).map(t => ({
            ...t,
            sourceId:t.id,
            builtin:false,
            remote:true,
            libraryId:activeLibrary.id
        }));
    }
    // 系统库的条目同样走后端（/api/prompt-libraries），与素材库管理共用一套数据。
    // 这样画布里修改/删除系统提示词会实时同步，不再依赖各端不互通的 localStorage 覆盖。
    // 仍保留 builtin:true 用于“内置”标签与完整提示词（含负向/参数）的展示。
    const source = Array.isArray(activeLibrary.items) && activeLibrary.items.length ? activeLibrary.items : builtinPromptTemplates;
    const builtins = source
        .filter(t => t?.id && t?.positive)
        .map(t => ({...t, sourceId:t.id, builtin:true, remote:true, libraryId:'system'}));
    const mine = promptPresets.map(p => ({
        id:`mine:${p.id}`,
        sourceId:p.id,
        name:p.name || tr('smart.promptPresetUnnamed'),
        // 系统库分组以后端为准（custom=“我的”），本地旧预设归到 custom 分组下展示，避免无对应标签。
        category:(p.category && p.category !== 'mine') ? p.category : 'custom',
        scene:'我的提示词预设',
        positive:p.text || '',
        negative:'',
        params:{},
        builtin:false
    }));
    return [...builtins, ...mine];
}
function promptTemplateText(template, mode='positive'){
    const positive = String(template?.positive || '').trim();
    if(mode === 'positive' || !template?.builtin) return positive;
    const negative = String(template?.negative || '').trim();
    const params = Object.entries(template?.params || {})
        .map(([key, value]) => `${key}: ${value}`)
        .join('\n');
    return [positive, negative ? `Negative prompt:\n${negative}` : '', params ? `Params:\n${params}` : ''].filter(Boolean).join('\n\n');
}
function promptTemplateName(template){
    if(window.StudioI18n?.lang?.() === 'en' && template?.name_en) return template.name_en;
    return template?.name || '';
}
function promptTemplateScene(template){
    if(window.StudioI18n?.lang?.() === 'en' && template?.scene_en) return template.scene_en;
    return template?.scene || '';
}
function promptTemplateSearchText(template){
    return [
        template?.name,
        template?.name_en,
        template?.scene,
        template?.scene_en,
        template?.positive,
        template?.negative
    ].join(' ').toLowerCase();
}
function activePromptTemplateGroups(){
    const lib = activePromptLibrary();
    // 系统库的分组也以后端 categories 为准，与素材库管理共用同一份分组数据（可重命名/删除并同步）。
    const fromLib = Array.isArray(lib?.categories) ? lib.categories.filter(c => c?.id && c?.name) : [];
    if(fromLib.length) return fromLib;
    if(!lib || lib.id === 'system') return promptTemplateGroups;
    return [];
}
function promptTemplateCategoryLabel(category){
    if(category === 'all') return tr('smart.tplAll');
    // 分组名优先以后端 categories 为准（含内置分组重命名），保证两端显示一致。
    const fromGroups = activePromptTemplateGroups().find(g => g.id === category)?.name;
    if(fromGroups) return fromGroups;
    const builtin = {
        view:tr('smart.tplCatView'),
        storyboard:tr('smart.tplCatStoryboard'),
        character:tr('smart.tplCatCharacter'),
        product:tr('smart.tplCatProduct'),
        lighting:tr('smart.tplCatLighting'),
        custom:tr('smart.tplCatMine'),
        mine:tr('smart.tplCatMine')
    };
    return builtin[category] || promptTemplateGroups.find(g => g.id === category)?.name || category;
}
function promptTemplateSelectedItem(){
    return promptTemplateItems().find(item => item.id === promptTemplateSelectedId) || promptTemplateItems()[0] || null;
}
function currentPromptPreset(id){
    return promptPresets.find(p => p.id === id) || null;
}
function defaultPromptPresetName(text){
    return (String(text || '').trim().split(/\r?\n/)[0] || tr('smart.promptPresetDefault')).slice(0, 28);
}
function promptPresetPanelNode(){
    return canvasState.nodes.find(n => n.id === promptPresetPanel?.dataset.nodeId) || null;
}
function setPromptPresetStatus(text='', tone=''){
    if(!promptPresetStatus) return;
    promptPresetStatus.textContent = text;
    promptPresetStatus.classList.toggle('warn', tone === 'warn');
    promptPresetStatus.classList.toggle('ok', tone === 'ok');
}
function resetPromptPresetDeleteState(){
    promptPresetDeleteArmed = false;
    if(promptPresetDelete){
        promptPresetDelete.textContent = tr('common.delete');
        promptPresetDelete.classList.remove('confirm-danger');
    }
}
function createPromptPresetFromNode(node, {openPanel=true, openTemplatePanel=false, human=false}={}){
    const text = String(node?.text || '').trim();
    if(!text){ toast(tr('smart.promptPresetEmpty')); return null; }
    const preset = {id:uid('preset'), name:defaultPromptPresetName(text), text, createdAt:Date.now(), updatedAt:Date.now()};
    promptPresets.unshift(preset);
    savePromptPresets();
    const action = human ? beginSmartNodeHumanEdit([node], ['promptPresetId']) : null;
    if(node) node.promptPresetId = preset.id;
    if(action) finishSmartNodeHumanEdit(action);
    render();
    scheduleSave();
    if(openPanel) openPromptPresetPanel(node?.id || '', preset.id, {status:tr('smart.promptPresetSavedNew'), tone:'ok'});
    if(openTemplatePanel) {
        promptTemplateCategory = 'mine';
        promptTemplateSelectedId = `mine:${preset.id}`;
        promptTemplateEditing = true;
        openPromptTemplatePanel(node?.id || '', promptTemplateSelectedId);
    }
    return preset;
}
function renderPromptPresetPanel(selectedId='', message=''){
    if(!promptPresetSelect) return;
    resetPromptPresetDeleteState();
    promptPresetSelect.innerHTML = promptPresets.length
        ? promptPresets.map(p => `<option value="${escapeHtml(p.id)}" ${p.id === canvasState.selectedId ? 'selected' : ''}>${escapeHtml(p.name || tr('smart.promptPresetUnnamed'))}</option>`).join('')
        : `<option value="">${escapeHtml(tr('smart.promptPresetNone'))}</option>`;
    const preset = currentPromptPreset(canvasState.selectedId) || promptPresets[0] || null;
    if(preset && promptPresetSelect.value !== preset.id) promptPresetSelect.value = preset.id;
    promptPresetName.value = preset?.name || '';
    promptPresetText.value = preset?.text || '';
    const hasPreset = Boolean(preset);
    const nodeHasText = Boolean(String(promptPresetPanelNode()?.text || '').trim());
    promptPresetApply.disabled = !hasPreset;
    promptPresetDelete.disabled = !hasPreset;
    promptPresetSave.disabled = !hasPreset;
    if(promptPresetNew) promptPresetNew.disabled = !nodeHasText;
    setPromptPresetStatus(message || (hasPreset ? tr('smart.promptPresetPanelHint') : tr('smart.promptPresetPanelEmpty')));
}
function openPromptPresetPanel(nodeId='', presetId='', options={}){
    if(!promptPresetPanel) return;
    promptPresetPanel.dataset.nodeId = nodeId || '';
    const node = canvasState.nodes.find(n => n.id === nodeId);
    const preferred = presetId || node?.promptPresetId || promptPresets[0]?.id || '';
    renderPromptPresetPanel(preferred, options.status || '');
    if(options.tone) setPromptPresetStatus(options.status || '', options.tone);
    const nodeEl = nodeId ? world.querySelector(`.image-node[data-id="${CSS.escape(nodeId)}"]`) : null;
    const rect = nodeEl?.getBoundingClientRect();
    const shellRect = shell.getBoundingClientRect();
    const maxLeft = Math.max(18, shellRect.width - 410);
    const maxTop = Math.max(18, shellRect.height - 330);
    const left = rect ? Math.min(maxLeft, Math.max(18, rect.right - shellRect.left + 12)) : 80;
    const top = rect ? Math.min(maxTop, Math.max(18, rect.top - shellRect.top)) : 80;
    promptPresetPanel.style.left = `${left}px`;
    promptPresetPanel.style.top = `${top}px`;
    promptPresetPanel.classList.add('open');
    refreshIcons();
}
function closePromptPresetPanel(){
    promptPresetPanel?.classList.remove('open');
    resetPromptPresetDeleteState();
}
function promptTemplateScrollSnapshot(){
    if(!promptTemplatePanel) return null;
    return {
        panelTop:promptTemplatePanel.scrollTop || 0,
        tabLeft:promptTemplatePanel.querySelector('.prompt-template-tabs')?.scrollLeft || 0,
        listTop:promptTemplatePanel.querySelector('.prompt-template-list')?.scrollTop || 0,
        detailTop:promptTemplatePanel.querySelector('.prompt-template-preview-content')?.scrollTop || 0
    };
}
function restorePromptTemplateScroll(snapshot){
    if(!snapshot || !promptTemplatePanel) return;
    requestAnimationFrame(() => {
        promptTemplatePanel.scrollTop = snapshot.panelTop || 0;
        const tabs = promptTemplatePanel.querySelector('.prompt-template-tabs');
        const list = promptTemplatePanel.querySelector('.prompt-template-list');
        const detail = promptTemplatePanel.querySelector('.prompt-template-preview-content');
        if(tabs) tabs.scrollLeft = snapshot.tabLeft || 0;
        if(list) list.scrollTop = snapshot.listTop || 0;
        if(detail) detail.scrollTop = snapshot.detailTop || 0;
    });
}
function renderPromptTemplatePanel(options={}){
    if(!promptTemplatePanel || !promptTemplateBody || !promptTemplateCats) return;
    renderPromptLibrarySelect();
    const scrollSnapshot = options.preserveScroll === false ? null : promptTemplateScrollSnapshot();
    const query = String(promptTemplateSearch?.value || '').trim().toLowerCase();
    const allTemplates = promptTemplateItems();
    const activeGroups = activePromptTemplateGroups();
    // 防御：若当前分类筛选不属于当前词库（例如刚切换词库或分类已被删除），回到“全部”，避免列表被过滤为空。
    if(promptTemplateCategory !== 'all' && !activeGroups.some(g => g.id === promptTemplateCategory)) promptTemplateCategory = 'all';
    const categories = [{id:'all', name:tr('smart.tplAll')}, ...activeGroups.map(group => ({...group, name:promptTemplateCategoryLabel(group.id)}))];
    const groupCounts = allTemplates.reduce((map, item) => {
        map[item.category || 'mine'] = (map[item.category || 'mine'] || 0) + 1;
        return map;
    }, {all:allTemplates.length});
    promptTemplateCats.innerHTML = promptTemplateGroupEditMode ? `
        <div class="prompt-template-group-panel">
            <div class="prompt-template-group-title">
                <div>
                    <strong>${escapeHtml(tr('smart.tplGroupManage'))}</strong>
                    <span>${escapeHtml(tr('smart.tplGroupHint'))}</span>
                </div>
                <div class="prompt-template-group-tools">
                    <button type="button" data-template-cat-new><svg class="ico" aria-hidden="true"><use href="#i-plus"/></svg><span>${escapeHtml(tr('smart.tplAdd'))}</span></button>
                    <button type="button" class="primary" data-template-group-edit><svg class="ico" aria-hidden="true"><use href="#i-check"/></svg><span>${escapeHtml(tr('smart.tplDone'))}</span></button>
                </div>
            </div>
            <div class="prompt-template-group-list">
                ${activeGroups.map(group => `
                    <div class="prompt-template-group-row has-delete">
                        <button type="button" class="group-name ${group.id === promptTemplateCategory ? 'active' : ''}" data-template-cat="${escapeHtml(group.id)}">
                            <span>${escapeHtml(promptTemplateCategoryLabel(group.id))}</span>
                            <small>${groupCounts[group.id] || 0}</small>
                        </button>
                        <button type="button" class="group-tool" data-template-cat-edit="${escapeHtml(group.id)}" title="${escapeAttr(tr('smart.tplRename'))}"><svg class="ico" aria-hidden="true"><use href="#i-pencil"/></svg></button>
                        <button type="button" class="group-tool danger" data-template-cat-delete="${escapeHtml(group.id)}" title="${escapeAttr(tr('common.delete'))}"><svg class="ico" aria-hidden="true"><use href="#i-trash-2"/></svg></button>
                    </div>
                `).join('')}
            </div>
        </div>
    ` : `
        <div class="prompt-template-nav">
            <div class="prompt-template-tabs">
                ${categories.map(cat => `
                    <button type="button" class="${cat.id === promptTemplateCategory ? 'active' : ''}" data-template-cat="${escapeHtml(cat.id)}">
                        <span>${escapeHtml(cat.name)}</span>
                        <small>${groupCounts[cat.id] || 0}</small>
                    </button>
                `).join('')}
            </div>
            <button type="button" class="prompt-template-manage-groups" data-template-group-edit><svg class="ico" aria-hidden="true"><use href="#i-settings"/></svg><span>${escapeHtml(tr('smart.tplManageGroups'))}</span></button>
        </div>
    `;
    const items = allTemplates.filter(item => {
        if(promptTemplateCategory !== 'all' && item.category !== promptTemplateCategory) return false;
        if(!query) return true;
        return promptTemplateSearchText(item).includes(query);
    });
    if(items.length && !items.some(item => item.id === promptTemplateSelectedId)) promptTemplateSelectedId = items[0].id;
    const selected = items.find(item => item.id === promptTemplateSelectedId) || items[0] || null;
    const selectedPreset = selected?.builtin || selected?.remote
        ? {id:selected.id, name:selected.name || '', text:selected.positive || '', category:selected.category || 'storyboard', builtin:Boolean(selected.builtin)}
        : (selected ? currentPromptPreset(selected.sourceId) : null);
    const target = promptTemplatePanel.dataset.target || 'node';
    const node = canvasState.nodes.find(n => n.id === promptTemplatePanel.dataset.nodeId);
    const activeLibrary = activePromptLibrary();
    // 系统库 readonly=false，其条目也可编辑/删除（经后端持久化），因此只看 readonly。
    const canEditCurrentLibrary = !activeLibrary.readonly;
    const editMode = Boolean(promptTemplateEditing && selectedPreset);
    promptTemplateBody.innerHTML = `
        <div class="prompt-template-list">
            <div class="prompt-template-list-tools">
                <button type="button" data-template-save-current><svg class="ico" aria-hidden="true"><use href="#i-star"/></svg><span>${escapeHtml(tr('smart.tplSaveCurrent'))}</span></button>
                <button type="button" data-template-new><svg class="ico" aria-hidden="true"><use href="#i-file-plus-2"/></svg><span>${escapeHtml(tr('smart.tplNewTemplate'))}</span></button>
            </div>
            ${items.length ? items.map(item => `<button type="button" class="prompt-template-card ${item.id === selected?.id ? 'active' : ''}" data-template-id="${escapeHtml(item.id)}">
                <span class="prompt-template-card-top">
                    <span class="prompt-template-name">${escapeHtml(promptTemplateName(item))}</span>
                    <span class="prompt-template-source">${escapeHtml(item.builtin ? tr('smart.tplBuiltin') : tr('smart.tplMine'))}</span>
                </span>
                <span class="prompt-template-scene">${escapeHtml(promptTemplateScene(item) || item.positive || '')}</span>
                <span class="prompt-template-tag">${escapeHtml(promptTemplateCategoryLabel(item.category || 'mine'))}</span>
            </button>`).join('') : `<div class="prompt-template-list-empty">${escapeHtml(tr('smart.tplNoMatches'))}</div>`}
        </div>
        <div class="prompt-template-detail">
            ${selected ? `
                <div class="prompt-template-detail-head">
                    <div>
                        <strong>${escapeHtml(promptTemplateName(selected) || '')}</strong>
                        <span>${escapeHtml(promptTemplateCategoryLabel(selected.category || ''))} · ${escapeHtml(selected.builtin ? tr('smart.tplBuiltinTemplate') : tr('smart.tplMineTemplate'))}</span>
                    </div>
                    ${editMode ? '' : `
                        <div class="prompt-template-icon-actions">
                            <button type="button" ${!canEditCurrentLibrary ? 'disabled' : ''} data-template-edit title="${escapeAttr(tr('smart.tplEditTemplate'))}"><svg class="ico" aria-hidden="true"><use href="#i-pencil"/></svg><span>${escapeHtml(tr('common.edit'))}</span></button>
                            <button type="button" ${!canEditCurrentLibrary ? 'disabled' : ''} class="danger" data-template-delete title="${escapeAttr(tr('smart.tplDeleteTemplate'))}"><svg class="ico" aria-hidden="true"><use href="#i-trash-2"/></svg><span>${escapeHtml(tr('common.delete'))}</span></button>
                        </div>
                    `}
                </div>
            ${editMode ? `
                <div class="prompt-template-edit-fields">
                    <label>${escapeHtml(tr('smart.tplName'))}</label>
                    <input data-template-edit-name value="${escapeAttr(selectedPreset.name || '')}" placeholder="${escapeAttr(tr('smart.tplName'))}">
                    <label>${escapeHtml(tr('smart.tplGroup'))}</label>
                    <select data-template-edit-category>
                        ${activeGroups.map(group => `<option value="${escapeAttr(group.id)}" ${group.id === (selectedPreset.category || selected?.category || 'mine') ? 'selected' : ''}>${escapeHtml(promptTemplateCategoryLabel(group.id))}</option>`).join('')}
                    </select>
                    <label>${escapeHtml(tr('smart.tplContent'))}</label>
                    <textarea data-template-edit-text placeholder="${escapeAttr(tr('smart.tplContent'))}">${escapeHtml(selectedPreset.text || '')}</textarea>
                </div>
            ` : `
                <div class="prompt-template-preview-content">
                <div class="prompt-template-section">
                    <label>${escapeHtml(tr('smart.tplPositive'))}</label>
                    <p>${escapeHtml(selected?.positive || '')}</p>
                </div>
                ${selected?.negative ? `<div class="prompt-template-section">
                    <label>${escapeHtml(tr('smart.tplNegative'))}</label>
                    <p>${escapeHtml(selected.negative)}</p>
                </div>` : ''}
                ${Object.keys(selected?.params || {}).length ? `<div class="prompt-template-section">
                    <label>${escapeHtml(tr('smart.tplParams'))}</label>
                    <p>${escapeHtml(Object.entries(selected.params).map(([k,v]) => `${k}: ${v}`).join('\n'))}</p>
                </div>` : ''}
                </div>
            `}
            <div class="prompt-template-actions">
                ${editMode ? `
                    <button type="button" data-template-edit-cancel><svg class="ico" aria-hidden="true"><use href="#i-x"/></svg><span>${escapeHtml(tr('common.cancel'))}</span></button>
                    <button type="button" class="danger" data-template-delete><svg class="ico" aria-hidden="true"><use href="#i-trash-2"/></svg><span>${escapeHtml(tr('common.delete'))}</span></button>
                    <button type="button" class="primary" data-template-edit-save><svg class="ico" aria-hidden="true"><use href="#i-save"/></svg><span>${escapeHtml(tr('common.save'))}</span></button>
                ` : `
                    <button type="button" data-template-apply="positive"><svg class="ico" aria-hidden="true"><use href="#i-send"/></svg><span>${escapeHtml(tr('smart.tplApplyPositive'))}</span></button>
                    <button type="button" class="primary" data-template-apply="full"><svg class="ico" aria-hidden="true"><use href="#i-generate"/></svg><span>${escapeHtml(tr('smart.tplApplyFull'))}</span></button>
                `}
            </div>
            ` : `<div class="prompt-template-empty">${escapeHtml(tr('smart.tplPickOrCreate'))}</div>`}
        </div>
    `;
    refreshIcons();
    restorePromptTemplateScroll(scrollSnapshot);
}
function activePromptTemplateNodeId(){
    return promptTemplatePanel?.classList?.contains('open') && promptTemplatePanel.dataset.target !== 'composer' ? (promptTemplatePanel.dataset.nodeId || '') : '';
}
function syncComposerTemplateButton(){
    if(!composerTemplateBtn || !promptTemplatePanel) return;
    const active = promptTemplatePanel.classList.contains('open') && promptTemplatePanel.dataset.target === 'composer';
    composerTemplateBtn.classList.toggle('active', active);
    composerTemplateBtn.setAttribute('aria-pressed', active ? 'true' : 'false');
}
async function openPromptTemplatePanel(nodeId='', templateId='', options={}){
    if(!promptTemplatePanel) return;
    const target = options.target === 'composer' ? 'composer' : 'node';
    promptTemplatePanel.dataset.target = target;
    promptTemplatePanel.dataset.nodeId = nodeId || '';
    if(promptTemplatePanel.parentElement !== shell) shell.appendChild(promptTemplatePanel);
    if(templateId) promptTemplateSelectedId = templateId;
    promptTemplatePanel.classList.add('open');
    // 每次打开都从后端拉取最新提示词库，确保素材库管理里的新增/修改/删除实时反映到画布（同根同源）。
    try { await loadPromptTemplates(); } catch(e){ /* #348: loadPromptTemplates 内部已 toast+console.warn，这里仅防御 */ }
    if(!promptTemplateSelectedId || !promptTemplateItems().some(it => it.id === promptTemplateSelectedId)){
        promptTemplateSelectedId = promptTemplateItems()[0]?.id || '';
    }
    renderPromptTemplatePanel();
    if(target === 'node' && nodeId){
        canvasState.selectedId = nodeId;
        canvasState.selectedIds = [];
        canvasState.selectedImage = {nodeId:'', index:-1};
    }
    render();
    syncComposerTemplateButton();
    promptTemplateSearch?.focus({preventScroll:true});
}
function closePromptTemplatePanel(){
    promptTemplatePanel?.classList.remove('open');
    syncComposerTemplateButton();
    render();
}
function applyPromptTemplateToNode(mode='positive', {human=false}={}){
    const template = promptTemplateItems().find(item => item.id === promptTemplateSelectedId);
    if(!template) return;
    if(promptTemplatePanel?.dataset.target === 'composer'){
        const text = promptTemplateText(template, mode);
        const draftTargetId = promptTemplatePanel.dataset.nodeId;
        if((draftTargetId || '') !== (activeComposerNode()?.id || '')) return;
        setPromptText(text);
        delete promptInput.dataset.preserveDraftOnce;
        if(draftTargetId) savePromptDraftForCurrent({human, nodeId:draftTargetId});
        renderInputThumbsRow(selectedNode());
        closePromptTemplatePanel();
        scheduleSave();
        return;
    }
    const node = canvasState.nodes.find(n => n.id === promptTemplatePanel?.dataset.nodeId);
    if(!node) return;
    const action = human ? beginSmartNodeHumanEdit([node], ['text', 'promptPresetId'], true) : null;
    node.text = promptTemplateText(template, mode);
    node.promptPresetId = template.builtin ? '' : template.sourceId || '';
    if(action) finishSmartNodeHumanEdit(action);
    closePromptTemplatePanel();
    render();
    scheduleSave();
}
async function saveCurrentPromptAsTemplate(){
    const library = activePromptLibrary();
    // 系统库 readonly=false，也允许新增条目（走后端，与素材库管理同步）。
    if(library.readonly){ toast(tr('smart.selectEditableLibrary')); return; }
    const text = promptTemplatePanel?.dataset.target === 'composer'
        ? promptPlainText()
        : String(canvasState.nodes.find(n => n.id === promptTemplatePanel?.dataset.nodeId)?.text || '').trim();
    if(!text){ toast(tr('smart.promptPresetEmpty')); return; }
    try {
        const data = await fetch('/api/prompt-libraries/items', {
            method:'POST',
            headers:{'Content-Type':'application/json'},
            body:JSON.stringify({library_id:library.id, name:defaultPromptPresetName(text), category:promptTemplateCategory === 'all' ? 'custom' : promptTemplateCategory, positive:text, scene:'我的提示词预设'})
        }).then(async r => {
            if(!r.ok) throw new Error((await r.json().catch(() => ({}))).detail || tr('smart.saveFailed'));
            return r.json();
        });
        promptLibraries = data.library?.libraries || promptLibraries;
        activePromptLibraryId = library.id;
        promptTemplateCategory = data.item?.category || 'custom';
        promptTemplateSelectedId = data.item?.id || '';
        promptTemplateEditing = true;
        renderPromptTemplatePanel({preserveScroll:false});
    } catch(err) {
        toast(err.message || tr('smart.saveFailed'));
    }
}
async function createBlankPromptTemplate(){
    const library = activePromptLibrary();
    // 系统库 readonly=false，也允许新建空白条目（走后端，与素材库管理同步）。
    if(library.readonly){ toast(tr('smart.selectEditableLibrary')); return; }
    const category = promptTemplateCategory && promptTemplateCategory !== 'all' ? promptTemplateCategory : 'custom';
    try {
        const data = await fetch('/api/prompt-libraries/items', {
            method:'POST',
            headers:{'Content-Type':'application/json'},
            body:JSON.stringify({library_id:library.id, name:tr('smart.tplNewTemplateName'), category, positive:'新提示词', scene:'我的提示词预设'})
        }).then(async r => {
            if(!r.ok) throw new Error((await r.json().catch(() => ({}))).detail || tr('smart.createFailed'));
            return r.json();
        });
        promptLibraries = data.library?.libraries || promptLibraries;
        activePromptLibraryId = library.id;
        promptTemplateCategory = category;
        promptTemplateSelectedId = data.item?.id || '';
        promptTemplateEditing = true;
        renderPromptTemplatePanel({preserveScroll:false});
    } catch(err) {
        toast(err.message || tr('smart.createFailed'));
    }
}
async function savePromptTemplateEdit({human=false}={}){
    const item = promptTemplateSelectedItem();
    if(!item) return;
    const name = promptTemplatePanel.querySelector('[data-template-edit-name]')?.value?.trim() || '';
    const text = promptTemplatePanel.querySelector('[data-template-edit-text]')?.value?.trim() || '';
    const category = promptTemplatePanel.querySelector('[data-template-edit-category]')?.value || 'mine';
    if(!name || !text){ toast(tr('smart.tplRequired')); return; }
    if(item.remote){
        try {
            const data = await fetch(`/api/prompt-libraries/items/${encodeURIComponent(item.id)}`, {
                method:'PATCH',
                headers:{'Content-Type':'application/json'},
                body:JSON.stringify({library_id:item.libraryId || activePromptLibrary().id, name, category, positive:text, scene:item.scene || '', negative:item.negative || ''})
            }).then(async r => {
                if(!r.ok) throw new Error((await r.json().catch(() => ({}))).detail || tr('smart.saveFailed'));
                return r.json();
            });
            promptLibraries = data.library?.libraries || promptLibraries;
            promptTemplateSelectedId = data.item?.id || item.id;
        } catch(err) {
            toast(err.message || tr('smart.saveFailed'));
            return;
        }
    } else if(item.builtin){
        promptTemplateOverrides.editedBuiltins = promptTemplateOverrides.editedBuiltins || {};
        promptTemplateOverrides.editedBuiltins[item.id] = {
            ...(promptTemplateOverrides.editedBuiltins[item.id] || {}),
            name,
            positive:text,
            category
        };
        savePromptTemplateOverrides();
    } else {
        const preset = currentPromptPreset(item.sourceId);
        if(!preset) return;
        const idx = promptPresets.findIndex(p => p.id === preset.id);
        if(idx >= 0) promptPresets[idx] = {...promptPresets[idx], name, text, category, updatedAt:Date.now()};
        savePromptPresets();
        const targets = canvasState.nodes.filter(node => node.promptPresetId === preset.id);
        const action = human ? beginSmartNodeHumanEdit(targets, ['text'], true) : null;
        targets.forEach(node => { node.text = text; });
        if(action) finishSmartNodeHumanEdit(action);
    }
    promptTemplateEditing = false;
    renderPromptTemplatePanel();
    render();
    scheduleSave();
}
async function deletePromptTemplate({human=false}={}){
    const item = promptTemplateSelectedItem();
    if(!item) return;
    if(item.remote){
        try {
            const data = await fetch(`/api/prompt-libraries/items/${encodeURIComponent(item.id)}`, {method:'DELETE'}).then(async r => {
                if(!r.ok) throw new Error((await r.json().catch(() => ({}))).detail || tr('smart.deleteFailed'));
                return r.json();
            });
            promptLibraries = data.library?.libraries || promptLibraries;
        } catch(err) {
            toast(err.message || tr('smart.deleteFailed'));
            return;
        }
    } else if(item.builtin){
        promptTemplateOverrides.hiddenBuiltinIds = [...new Set([...(promptTemplateOverrides.hiddenBuiltinIds || []), item.id])];
        savePromptTemplateOverrides();
    } else {
        promptPresets = promptPresets.filter(p => p.id !== item.sourceId);
        const targets = canvasState.nodes.filter(node => node.promptPresetId === item.sourceId);
        const action = human ? beginSmartNodeHumanEdit(targets, ['promptPresetId']) : null;
        targets.forEach(node => { node.promptPresetId = ''; });
        if(action) finishSmartNodeHumanEdit(action);
        savePromptPresets();
    }
    promptTemplateSelectedId = '';
    promptTemplateEditing = false;
    renderPromptTemplatePanel({preserveScroll:false});
    render();
    scheduleSave();
}
async function createPromptTemplateGroup(){
    // #347: 原生 prompt 换应用内输入对话框（空输入/取消 → null → 不创建）
    const name = await window.ffDialog?.input({
        title: tr('smart.tplNewGroupPrompt'),
        value: tr('smart.tplNewGroupDefault'),
        okText: tr('common.confirm'),
        cancelText: tr('common.cancel'),
    });
    if(!String(name || '').trim()) return;
    const lib = activePromptLibrary();
    // 系统库（readonly=false）也走后端新增分组，与素材库管理同步。
    if(lib && !lib.readonly){
        try {
            const data = await fetch('/api/prompt-libraries/categories', {
                method:'POST', headers:{'Content-Type':'application/json'},
                body:JSON.stringify({name:String(name).trim().slice(0, 24), library_id:lib.id})
            }).then(async r => { if(!r.ok) throw new Error((await r.json().catch(() => ({}))).detail || tr('smart.addGroupFailed')); return r.json(); });
            promptLibraries = data.library?.libraries || promptLibraries;
            promptTemplateCategory = data.category?.id || promptTemplateCategory;
            renderPromptTemplatePanel({preserveScroll:false});
        } catch(err){ if(typeof setStatus === 'function') setStatus(err.message || tr('smart.addGroupFailed')); }
        return;
    }
    const group = {id:uid('tpl_group'), name:String(name).trim().slice(0, 24)};
    promptTemplateGroups.push(group);
    savePromptTemplateGroups();
    promptTemplateCategory = group.id;
    renderPromptTemplatePanel({preserveScroll:false});
}
async function renamePromptTemplateGroup(groupId){
    const lib = activePromptLibrary();
    const group = activePromptTemplateGroups().find(g => g.id === groupId);
    if(!group) return;
    const name = await window.ffDialog?.input({
        title: tr('smart.tplGroupNamePrompt'),
        value: group.name || '',
        okText: tr('common.confirm'),
        cancelText: tr('common.cancel'),
    });
    if(!String(name || '').trim()) return;
    // 系统库的内置分组也走后端重命名（后端已放开内置分组限制），两端同步。
    if(lib && !lib.readonly){
        try {
            const data = await fetch(`/api/prompt-libraries/categories/${encodeURIComponent(groupId)}`, {
                method:'PATCH', headers:{'Content-Type':'application/json'},
                body:JSON.stringify({name:String(name).trim().slice(0, 24), library_id:lib.id})
            }).then(async r => { if(!r.ok) throw new Error((await r.json().catch(() => ({}))).detail || tr('smart.renameFailed')); return r.json(); });
            promptLibraries = data.library?.libraries || promptLibraries;
            renderPromptTemplatePanel();
        } catch(err){ if(typeof setStatus === 'function') setStatus(err.message || tr('smart.renameFailed')); }
        return;
    }
    group.name = String(name).trim().slice(0, 24);
    savePromptTemplateGroups();
    renderPromptTemplatePanel();
}
async function deletePromptTemplateGroup(groupId){
    const lib = activePromptLibrary();
    // #347: 原生 confirm 换应用内对话框（分组删除，模板移入“我的”，两个分支同一文案）
    if(!(await window.ffDialog?.ask({
        title: tr('common.confirmTitle'),
        message: tr('smart.tplDeleteGroupConfirm'),
        confirmText: tr('common.confirm'),
        cancelText: tr('common.cancel'),
        danger: true,
    }))) return;
    // 系统库的内置分组也走后端删除（后端已放开限制并把孤立条目改挂到剩余分组），两端同步。
    if(lib && !lib.readonly){
        try {
            const data = await fetch(`/api/prompt-libraries/categories/${encodeURIComponent(groupId)}`, {method:'DELETE'})
                .then(async r => { if(!r.ok) throw new Error((await r.json().catch(() => ({}))).detail || tr('smart.deleteFailed')); return r.json(); });
            promptLibraries = data.library?.libraries || promptLibraries;
            if(promptTemplateCategory === groupId) promptTemplateCategory = 'all';
            renderPromptTemplatePanel({preserveScroll:false});
        } catch(err){ if(typeof setStatus === 'function') setStatus(err.message || tr('smart.deleteFailed')); }
        return;
    }
    promptTemplateGroups = promptTemplateGroups.filter(g => g.id !== groupId);
    promptPresets = promptPresets.map(p => p.category === groupId ? {...p, category:'mine'} : p);
    Object.entries(promptTemplateOverrides.editedBuiltins || {}).forEach(([id, item]) => {
        if(item?.category === groupId) promptTemplateOverrides.editedBuiltins[id] = {...item, category:'mine'};
    });
    if(promptTemplateCategory === groupId) promptTemplateCategory = 'all';
    savePromptTemplateGroups();
    savePromptPresets();
    savePromptTemplateOverrides();
    renderPromptTemplatePanel({preserveScroll:false});
}
function editPromptPresetForNode(node){
    openPromptTemplatePanel(node?.id || '', node?.promptPresetId ? `mine:${node.promptPresetId}` : '');
}
function assetCategories(type='image'){
    const library = activeAssetLibrary();
    return (library?.categories || assetLibrary.categories || []).filter(cat => (cat.type || 'image') === type);
}
function assetSmartClassKey(entry){
    if(!entry?.dimension || !entry?.tag) return '';
    return `${String(entry.dimension)}::${String(entry.tag)}`;
}
function assetSmartClassOptionId(entry){
    const key = assetSmartClassKey(entry);
    return key ? `${ASSET_SMART_CATEGORY_PREFIX}${key}` : '';
}
function parseAssetSmartClassId(id=''){
    const value = String(id || '');
    if(!value.startsWith(ASSET_SMART_CATEGORY_PREFIX)) return null;
    const raw = value.slice(ASSET_SMART_CATEGORY_PREFIX.length);
    const index = raw.indexOf('::');
    if(index < 0) return null;
    return {dimension:raw.slice(0, index), tag:raw.slice(index + 2)};
}
function assetSmartClassEntries(){
    const groups = new Map();
    assetCategories('image').forEach(cat => {
        (cat.items || []).forEach(item => {
            const flat = Array.isArray(item?.classification?.flat) ? item.classification.flat : [];
            flat.forEach(entry => {
                const key = assetSmartClassKey(entry);
                if(!key) return;
                const prev = groups.get(key) || {
                    id:assetSmartClassOptionId(entry),
                    dimension:String(entry.dimension || ''),
                    label:String(entry.label || entry.dimension || tr('smart.category')),
                    tag:String(entry.tag || ''),
                    count:0
                };
                prev.count += 1;
                groups.set(key, prev);
            });
        });
    });
    return [...groups.values()].sort((a, b) => {
        if(a.label !== b.label) return a.label.localeCompare(b.label, 'zh-CN');
        return b.count - a.count || a.tag.localeCompare(b.tag, 'zh-CN');
    });
}
function itemsForAssetSmartClass(optionId=''){
    const parsed = parseAssetSmartClassId(optionId);
    if(!parsed) return [];
    return assetCategories('image').flatMap(cat => cat.items || []).filter(item => {
        const flat = Array.isArray(item?.classification?.flat) ? item.classification.flat : [];
        return flat.some(entry => String(entry.dimension || '') === parsed.dimension && String(entry.tag || '') === parsed.tag);
    });
}
function assetLibraries(){
    return Array.isArray(assetLibrary.libraries) && assetLibrary.libraries.length ? assetLibrary.libraries : [{id:'default', name:tr('smart.defaultAssetLibrary'), categories:assetLibrary.categories || []}];
}
function projectMediaSourceLibrary(){
    const items = (canvasState.projectMediaLibrary.items || []).map(item => ({
        ...item,
        id:item.asset_id,
        url:item.original_url,
        thumbnail:item.preview_url || item.original_url,
        preview:item.preview_url || '',
        readonly:true,
        source:'project'
    }));
    const categories = [
        {id:'project-all', name:tr('smart.projectMediaAll'), type:'image', items},
        {id:'project-images', name:tr('smart.projectMediaImages'), type:'image', items:items.filter(item => assetMediaKind(item) === 'image')},
        {id:'project-videos', name:tr('smart.projectMediaVideos'), type:'image', items:items.filter(item => assetMediaKind(item) === 'video')},
        {id:'project-audio', name:tr('smart.projectMediaAudio'), type:'image', items:items.filter(item => assetMediaKind(item) === 'audio')},
    ];
    return {id:PROJECT_ASSET_LIBRARY_ID, name:tr('smart.projectMedia'), categories, readonly:true, source:'project'};
}
function localAssetFolderCategories(){
    const result = [];
    const walk = node => {
        if(!node) return;
        const isRoot = (node.id || node.path || '__root__') === '__root__';
        result.push({
            id: node.id || (node.path ? node.path : '__root__'),
            name: node.name || (node.path ? node.path.split('/').pop() : '全部上传'),
            type: 'image',
            items: isRoot ? (localAssetLibrary.items || []) : (node.items || []),
            readonly: true,
            source: 'local',
        });
        (node.children || []).forEach(walk);
    };
    walk(localAssetLibrary.tree || {id:'__root__', name:'全部上传', items:localAssetLibrary.items || [], children:[]});
    return result;
}
function assetLibraryIsLocal(){
    return activeAssetLibraryId === LOCAL_ASSET_LIBRARY_ID;
}
function assetLibraryIsProject(){
    return activeAssetLibraryId === PROJECT_ASSET_LIBRARY_ID;
}
function currentAssetSourceLibraries(){
    return [
        projectMediaSourceLibrary(),
        ...assetLibraries().map(library => ({...library, name:`${tr('smart.globalResources')} · ${library.name || tr('smart.assetLibrary')}`, source:'global'})),
        {id:LOCAL_ASSET_LIBRARY_ID, name:`${tr('smart.globalResources')} · ${tr('smart.localAssets')}`, categories:localAssetFolderCategories(), readonly:true, source:'local'}
    ];
}
function activeAssetLibrary(){
    if(assetLibraryIsProject()) return projectMediaSourceLibrary();
    if(assetLibraryIsLocal()) return currentAssetSourceLibraries().find(lib => lib.id === LOCAL_ASSET_LIBRARY_ID);
    const libs = assetLibraries();
    return libs.find(lib => lib.id === activeAssetLibraryId) || libs[0] || null;
}
function activeAssetCategory(){
    const cats = assetCategories('image');
    if(parseAssetSmartClassId(activeAssetCategoryId)) return null;
    if(!cats.length) return null;
    return cats.find(cat => cat.id === activeAssetCategoryId) || cats[0];
}
function activeAssetTabCategory(){ return activeAssetCategory(); }
function setActiveAssetTabCategory(categoryId=''){ activeAssetCategoryId = categoryId || ''; }
async function loadAssetLibrary(){
    try {
        const projectId = canvas?.project_id || canvas?.project || sourceProjectId || canvasId || '';
        const [data, localData, projectData] = await Promise.all([
            fetch('/api/asset-library').then(r => r.json()),
            fetch('/api/local-assets').then(r => r.ok ? r.json() : {items:[], tree:null}).catch(() => ({items:[], tree:null})),
            projectId ? fetch(`/api/project-library/${encodeURIComponent(projectId)}/media`).then(r => r.ok ? r.json() : {items:[]}).catch(() => ({items:[]})) : Promise.resolve({items:[]})
        ]);
        localAssetLibrary = {items:Array.isArray(localData.items) ? localData.items : [], tree:localData.tree || null};
        canvasState.projectMediaLibrary = {items:Array.isArray(projectData.items) ? projectData.items : []};
        setAssetLibraryFromResponse(data, {render:false});
        if(!assetLibrarySelectionTouched) activeAssetLibraryId = PROJECT_ASSET_LIBRARY_ID;
        renderAssetLibrary();
    } catch(e) {
        toast(tr('smart.assetLoadFail'));
    }
}
function refreshAssetLibrarySoon(delay=120){
    clearTimeout(assetLibraryRefreshTimer);
    assetLibraryRefreshTimer = setTimeout(async () => {
        await loadAssetLibrary();
        if(mentionPicker?.classList?.contains('open') && mentionSource === 'asset') renderMentionPicker('asset');
    }, delay);
}
function handleAssetLibraryUpdatedMessage(data={}){
    const remoteUpdatedAt = Number(data.updated_at || 0);
    if(remoteUpdatedAt && remoteUpdatedAt <= Number(assetLibraryUpdatedAt || 0)) return;
    refreshAssetLibrarySoon();
}
// 多人协作同步：一个稳定的客户端 id，既用于 WS 连接，也随 saveCanvas 上报，
// 服务器广播 canvas_updated 时带回 client_id，自己发的就忽略，避免自我刷新。
const smartClientId = `canvas_smart_${Math.random().toString(36).slice(2, 10)}${Date.now().toString(36).slice(-4)}`;
let canvasSyncInFlight = false;
let pendingRemoteUpdatedAt = 0;
let canvasSyncTimer = null;
let canvasMetaPollTimer = null;
function mergeSmartImageLists(localImgs, remoteImgs){
    const merged = new Map();
    const keyFor = (image, fallbackIndex) => {
        const outputId = String(image?.output_id || '').trim();
        if(outputId) return `output:${outputId}`;
        const id = String(image?.id || '').trim();
        if(id) return `id:${id}`;
        const assetId = String(image?.asset_id || '').trim();
        if(assetId) return `asset:${assetId}`;
        const url = String(image?.url || '').trim();
        return url ? `url:${url}` : `anonymous:${fallbackIndex}`;
    };
    (localImgs || []).forEach((image, index) => {
        merged.set(keyFor(image, `local:${index}`), image);
    });
    (remoteImgs || []).forEach((image, index) => {
        const key = keyFor(image, `remote:${index}`);
        merged.set(key, {...(merged.get(key) || {}), ...image});
    });
    const images = [...merged.values()];
    if(images.every(image => Number.isInteger(Number(image?.output_order)))){
        images.sort((left, right) => Number(left.output_order) - Number(right.output_order));
    }
    return images;
}
function smartNodeInFlight(node){
    if(smartNodeHasCompletedResult(node)) return false;
    // #145: agent-task 节点用 node.status（'queued'/'running'/'succeeded'/'failed'/'uncertain'/'planned'），
    // 不映射到 running/pending 字段，需单独判定。'planned' 未派发不算 in-flight。
    if(isSmartAgentTaskNode(node)) return node.status === 'queued' || node.status === 'running';
    return Boolean(node && (node.running || node.pending || node.queued || smartPendingTasks(node).length || smartGenerationSubmissions(node).length));
}
function smartNodeHasDisplayResult(node){
    return Boolean((node?.images || []).some(img => img?.url && !img.loopInputPreview));
}
function smartNodeHasCompletedResult(node){
    if(!smartNodeHasDisplayResult(node)) return false;
    if(node?.runFinishedAt) return true;
    return !smartPendingTasks(node).length && !smartGenerationSubmissions(node).length && !Number(node?.pending || 0) && !node?.queued;
}
function liveSmartNode(node){
    if(!node?.id) return node;
    return canvasState.nodes.find(n => n.id === node.id) || node;
}
function clearSmartNodeBusyState(node){
    if(!node) return node;
    smartNodeRunTokens.delete(node.id);
    node.running = false;
    node.pending = 0;
    node.queued = false;
    delete node.pendingTasks;
    return node;
}
function markSmartNodeComplete(node, meta=null, revealResult=false){
    if(!node) return node;
    const keepHidden = node.runTimerHidden === true;
    clearSmartNodeBusyState(node);
    node.runFinishedAt = Number(node.runFinishedAt || 0) || nowMs();
    if(!node.runStartedAt) node.runStartedAt = meta?.createdAt || node.runFinishedAt;
    node.runElapsedMs = Math.max(0, Number(node.runFinishedAt || nowMs()) - Number(node.runStartedAt || node.runFinishedAt || nowMs()));
    node.runTimerHidden = meta?.hideTimer === true || keepHidden;
    if(revealResult) requestSmartEdgeReveal(node);
    return node;
}
function completedDownstreamOutputForNode(sourceNode){
    if(!sourceNode?.id) return null;
    const startedAt = Number(sourceNode.runStartedAt || 0);
    return downstreamImageTargetsFor(sourceNode).find(target => {
        if(!smartNodeHasCompletedResult(target)) return false;
        if(target.sourceNodeId && target.sourceNodeId !== sourceNode.id) return false;
        const finishedAt = Number(target.runFinishedAt || 0);
        return !startedAt || !finishedAt || finishedAt >= startedAt;
    }) || null;
}
function clearSourceBusyStateIfDownstreamDone(sourceNode, options={}){
    if(!sourceNode || !smartNodeInFlight(sourceNode)) return false;
    if(smartPendingTasks(sourceNode).length) return false;
    if(!completedDownstreamOutputForNode(sourceNode)) return false;
    clearSmartNodeBusyState(sourceNode);
    if(!sourceNode.runFinishedAt){
        sourceNode.runFinishedAt = nowMs();
        if(!sourceNode.runStartedAt) sourceNode.runStartedAt = sourceNode.runFinishedAt;
        sourceNode.runElapsedMs = Math.max(0, sourceNode.runFinishedAt - Number(sourceNode.runStartedAt || sourceNode.runFinishedAt));
        sourceNode.runTimerHidden = options.hideTimer === true || sourceNode.runTimerHidden === true;
    }
    return true;
}
function clearCompletedSourceBusyStates(){
    let changed = false;
    (canvasState.nodes || []).forEach(node => {
        if(clearSourceBusyStateIfDownstreamDone(node)) changed = true;
    });
    return changed;
}
function hideCompletedRunTimers(){
    let changed = false;
    (canvasState.nodes || []).forEach(node => {
        if(!node || node.type === NODE_TYPE_PROMPT) return;
        if(node.pending || node.running || !node.runFinishedAt || node.runTimerHidden) return;
        node.runTimerHidden = true;
        changed = true;
    });
    return changed;
}
function clearCompletedNodeBusyStates(){
    let changed = false;
    (canvasState.nodes || []).forEach(node => {
        if(!node || !smartNodeHasCompletedResult(node) || !smartNodeInFlight(node)) return;
        markSmartNodeComplete(node);
        changed = true;
    });
    if(clearCompletedSourceBusyStates()) changed = true;
    return changed;
}
function completeSmartNodeWithImages(node, images){
    const copy = {...node, images};
    if(smartNodeHasDisplayResult(copy)) markSmartNodeComplete(copy);
    return copy;
}
function smartNodeAllowsOverlappingRun(node){
    if(!node || canvas?.format !== 'firefly-canvas-v1') return false;
    const runSettings = smartSettingsForNode(node);
    return isApiLikeEngine(runSettings.engine) && runSettings.apiKind !== 'video';
}
function syncRunButtonState(node=selectedNode()){
    if(!runBtn) return;
    // 忙状态只限制当前节点，其他节点的循环或级联不能全局阻止生成。
    const runnable = isSmartRunnableNode(node);
    const runSettings = runnable ? smartSettingsForNode(node) : null;
    const selectionError = runnable ? imageGenerationSelectionError(runSettings) : '';
    const missingPrompt = runnable && !buildPromptRequestForNode(node, null).prompt.trim() && smartRunNeedsPrompt(runSettings);
    const projectVideo = canvas?.format === 'firefly-canvas-v1' && runSettings?.apiKind === 'video' && isApiLikeEngine(runSettings.engine);
    const flightLocked = !projectVideo && smartNodeInFlight(node) && !smartNodeAllowsOverlappingRun(node);
    const label = runBtn.querySelector?.('[data-run-label]');
    if(label){
        const key = runSubmissionIsBusy(node) ? 'smart.runSubmitting' : 'smart.run';
        if(label.dataset.i18n !== key){
            label.dataset.i18n = key;
            label.textContent = tr(key);
        }
    }
    runBtn.disabled = !runnable || flightLocked || smartCascadeIsLoopRunning(node?.id) || missingPrompt || Boolean(selectionError);
    if(selectionError || missingPrompt) runBtn.title = selectionError || tr('smart.toastNeedPrompt');
    else runBtn.removeAttribute('title');
}
function terminalSmartGenerationTaskIds(...logLists){
    const terminal = new Set();
    logLists.flat().forEach(log => {
        if(!log || !['succeeded', 'failed', 'cancelled'].includes(String(log.status || ''))) return;
        const taskId = String(log.task_id || log.request?.task_id || log.request?.taskId || '');
        const idempotencyKey = String(log.idempotency_key || log.idempotencyKey || log.request?.idempotency_key || log.request?.idempotencyKey || '');
        if(taskId) terminal.add(taskId);
        if(idempotencyKey) terminal.add(`key:${idempotencyKey}`);
    });
    return terminal;
}
function mergeSmartPendingTaskLists(local, remote, terminalTaskIds=new Set()){
    const merged = new Map();
    [...smartPendingTasks(local), ...smartPendingTasks(remote)].forEach(task => {
        const taskId = String(task?.taskId || '');
        if(!taskId || terminalTaskIds.has(taskId)) return;
        merged.set(taskId, {...(merged.get(taskId) || {}), ...task, taskId});
    });
    return [...merged.values()];
}
function mergeSmartSubmissionLists(local, remote, terminalTaskIds=new Set()){
    const merged = new Map();
    [...smartGenerationSubmissions(local), ...smartGenerationSubmissions(remote)].forEach(submission => {
        const key = String(submission?.idempotencyKey || '');
        if(key && !terminalTaskIds.has(`key:${key}`)) merged.set(key, {...(merged.get(key) || {}), ...submission, idempotencyKey:key});
    });
    return [...merged.values()];
}
function smartNodeUsesGenerationMerge(node){
    if(!node || typeof node !== 'object') return false;
    return Array.isArray(node.images)
        || Array.isArray(node.pendingTasks)
        || Array.isArray(node.generationSubmissions)
        || Object.prototype.hasOwnProperty.call(node, 'pending')
        || Object.prototype.hasOwnProperty.call(node, 'running')
        || Object.prototype.hasOwnProperty.call(node, 'queued');
}
function markNodePositionsLocallyUpdated(group){
    // #165: once a drag is released the new position only exists locally until
    // the debounced automatic save lands. Stamp the dragged nodes so
    // mergeSmartNode can tell a stale remote snapshot from a fresh one.
    (group || []).forEach(item => {
        const node = canvasState.nodes.find(n => n.id === item?.id);
        if(node) node.positionUpdatedAt = nowMs();
    });
}
function applyLocalNodePosition(merged, local, remote){
    // #165: position is adjudicated on its own with last-write-wins. A local
    // position stamped by a drag that has not been saved yet must survive a
    // stale remote snapshot, and the stamp travels with the merge result so
    // repeated merges before the save lands cannot bounce the node back again.
    const localPositionAt = Number(local?.positionUpdatedAt || 0);
    if(!localPositionAt) return merged;
    const remotePositionAt = Number(remote?.positionUpdatedAt || 0);
    if(localPositionAt <= (remotePositionAt || Number(remote?.updated_at || 0))) return merged;
    const x = Number(local.x);
    const y = Number(local.y);
    if(!Number.isFinite(x) || !Number.isFinite(y)) return merged;
    merged.x = x;
    merged.y = y;
    merged.positionUpdatedAt = localPositionAt;
    return merged;
}
function mergeSmartNode(local, remote, terminalTaskIds=new Set(), {authoritativeMedia=false}={}){
    // Remote task broadcasts pass every canvas node through this merge.  Nodes
    // that do not own media/task state must keep their exact persisted shape;
    // otherwise a read-only poll invents images:[] and busy flags that the next
    // authoritative save writes back as unrelated user changes.  The one
    // exception is an unsaved local drag: only its x/y is restored (#165), the
    // persisted media/busy shape still comes from the remote copy verbatim.
    if(!smartNodeUsesGenerationMerge(local) && !smartNodeUsesGenerationMerge(remote)){
        return applyLocalNodePosition({...remote}, local, remote);
    }
    // Receivers replay unsaved collection deltas separately. A historical
    // union here would resurrect acknowledged images deleted by another tab.
    const images = authoritativeMedia ? (remote.images || []) : mergeSmartImageLists(local.images, remote.images);
    const localDone = smartNodeHasCompletedResult(local);
    const remoteDone = smartNodeHasCompletedResult(remote);
    let base = remote;
    if(localDone && remoteDone){
        base = Number(remote.runFinishedAt || 0) >= Number(local.runFinishedAt || 0) ? remote : local;
    }else if(localDone && !remoteDone){
        base = local;
    }else if(!remoteDone && smartNodeInFlight(local)){
        base = local;
    }
    // Content always comes from the authoritative copy. The old full local
    // base also carried acknowledged prompt/model/ownership fields through a
    // later broadcast; only transient generation state may bypass the journal.
    const merged = {...remote, images};
    if(base === local){
        ['runStartedAt','runFinishedAt','runElapsedMs','runTimerHidden','_runMetaTargetId'].forEach(key => {
            if(Object.prototype.hasOwnProperty.call(local, key)) merged[key] = local[key];
        });
    }
    applyLocalNodePosition(merged, local, remote);
    const pendingTasks = mergeSmartPendingTaskLists(local, remote, terminalTaskIds);
    const submissions = mergeSmartSubmissionLists(local, remote, terminalTaskIds);
    if(pendingTasks.length){
        merged.pendingTasks = pendingTasks;
        merged.pending = Math.max(pendingTasks.length, pendingTasks.reduce((total, task) => total + Math.max(1, Number(task.count || 1)), 0));
        merged.running = Boolean(local.running || remote.running);
        merged.queued = !merged.running && Boolean(local.queued || remote.queued);
        delete merged.runFinishedAt;
    }else{
        delete merged.pendingTasks;
        merged.pending = 0;
        merged.running = false;
        merged.queued = false;
    }
    if(submissions.length){
        merged.generationSubmissions = submissions;
        merged.pending = Math.max(Number(merged.pending || 0), submissions.length);
        delete merged.runFinishedAt;
    }else{
        delete merged.generationSubmissions;
    }
    return smartNodeHasDisplayResult(merged) && !pendingTasks.length && !submissions.length
        ? completeSmartNodeWithImages(merged, images)
        : merged;
}
function mergeSmartNodeLists(localNodes, remoteNodes, terminalTaskIds=new Set()){
    const localById = new Map((localNodes || []).map(n => [n.id, n]));
    const remoteById = new Map((remoteNodes || []).map(n => [n.id, n]));
    const order = [];
    const seen = new Set();
    (localNodes || []).forEach(n => { if(!seen.has(n.id)){ seen.add(n.id); order.push(n.id); } });
    (remoteNodes || []).forEach(n => { if(!seen.has(n.id)){ seen.add(n.id); order.push(n.id); } });
    return order.map(id => {
        const local = localById.get(id);
        const remote = remoteById.get(id);
        if(local && !remote) return local;     // 仅本地存在：保留（我新建的节点；对方删了也宁可复活也不丢结果）
        if(remote && !local) return remote;     // 仅对方存在：加入对方新建的节点
        return mergeSmartNode(local, remote, terminalTaskIds);
    }).filter(Boolean);
}
let pendingAgentMergeUndo = false;
// #375：标志置位时刻的实时指纹。去抖窗口内用户若自己改过画布（指纹偏移且撤回栈
// 多了一步），合并时就不再推陈旧快照，否则 Ctrl+Z 会连带撤掉用户改动。
let pendingAgentMergeFingerprint = '';
function applyMergedServerCanvas(serverCanvas, options={}){
    if(!serverCanvas || !canvas || smartCanvasResponseIsStale(serverCanvas)) return false;
    const previousTitle = canvas.title;
    finalizePendingCanvasUndo();
    observeSmartCanvasPending();
    // #375: agent 工具写入经广播进来时，合并前留一份快照指纹；合并确实改变了
    // 画布结构才把它推进撤回栈（Ctrl+Z 能把 agent 写入撤回去）。去抖窗口内多次
    // agent 写入合并成一步；no-op 合并不进栈（#192 语义不变）。
    const wantsAgentUndo = Boolean(options.agentUndo);
    // 注意：必须是字符串指纹，不能存数组引用——merge 会替换 canvasState.nodes 引用，
    // 合并后再 stringify 存下的引用就失真（structureChanged 恒 false）。
    const preMergeFingerprint = wantsAgentUndo ? JSON.stringify({nodes: canvasState.nodes, connections: canvas.connections}) : '';
    // 关键：快照必须在 merge 之前取——它才是「agent 写入前用户所见」的撤回目标。
    const preMergeSnapshot = wantsAgentUndo ? snapshotForUndo() : null;
    const remoteNodes = hydrateProjectMediaReferences((Array.isArray(serverCanvas.nodes) ? serverCanvas.nodes : []).map(normalizeLegacySmartNode).filter(Boolean));
    const serverRevision = Number(serverCanvas.revision || 0);
    if(serverRevision > 0){
        remoteNodes.forEach(node => {
            const nodeId = String(node?.id || '');
            if(nodeId) smartGenerationNodeRevisions.set(nodeId, Math.max(serverRevision, Number(smartGenerationNodeRevisions.get(nodeId) || 0)));
        });
    }
    // Persisted history is authoritative; pending local edits are replayed below.
    // Unioning the old list resurrects records removed by a server mutation.
    canvas.history = mergeSmartHistoryRecordLists(
        isProjectCanvasData(serverCanvas) ? [] : (canvas.history || []), serverCanvas.history || []
    );
    const terminalTaskIds = terminalSmartGenerationTaskIds(canvas.history || []);
    const locals = new Map(canvasState.nodes.map(node => [String(node.id), node]));
    // A server deletion is authoritative. Local-only creations return through
    // the journal; a historical union must not resurrect deleted entities.
    const mergedNodes = remoteNodes.map(remote => {
        const local = locals.get(String(remote.id));
        return local ? mergeSmartNode(local, remote, terminalTaskIds, {authoritativeMedia:true}) : remote;
    });
    const nodeIds = new Set(mergedNodes.map(n => n.id));
    canvasState.nodes = mergedNodes;
    canvas.nodes = canvasState.nodes;
    canvas.connections = (serverCanvas.connections || []).filter(edge => {
        const from = edge.from ?? edge.source ?? edge.fromNode ?? edge.sourceNodeId;
        const to = edge.to ?? edge.target ?? edge.toNode ?? edge.targetNodeId;
        return nodeIds.has(from) && nodeIds.has(to);
    });
    for(const key of ['title', 'icon']){
        if(Object.prototype.hasOwnProperty.call(serverCanvas, key)) canvas[key] = serverCanvas[key];
    }
    replaySmartCanvasPending();
    canvas.history = sortSmartHistoryLogs(canvas.history || []);
    let createdRemoteTaskCards = false;
    canvasState.nodes.forEach(node => {
        if(smartPendingTasks(node).length){
            createdRemoteTaskCards = ensureSmartPendingHistoryLogs(node, smartPendingTasks(node)) || createdRemoteTaskCards;
        }
    });
    const cleanedState = clearCompletedNodeBusyStates();
    const recoveredLoopOutputs = recoverStuckLoopOutputsFromHistory();
    // #192: 在覆盖 canvas.updated_at 之前采样——本次合并是否带来了比本地更新的状态。
    // 自身变更的广播可能在响应到达前先到（服务端先广播后返回响应），客户端先按旧状态
    // 调度了延迟拉取；拉取回来的画布与本地一致时就是 no-op 合并，若仍强制历史 rail
    // 重建，会把用户正要点击的元素换掉（原生点击守卫会报 owner 被替换）。
    const remoteStateNewer = Number(serverCanvas.updated_at || 0) > Number(canvas.updated_at || 0);
    canvas.updated_at = Number(serverCanvas.updated_at || canvas.updated_at || 0);
    const serverRev = Number(serverCanvas.revision || 0);
    if(serverRev > 0) canvas.revision = Math.max(serverRev, Number(canvas.revision || 0));
    if(canvas.title !== previousTitle) setSmartTitleText(canvas.title);
    settleSmartCanvasPendingView();
    render();
    if(typeof scheduleConnectionLayerRefresh === 'function') scheduleConnectionLayerRefresh();
    if(recoveredLoopOutputs || createdRemoteTaskCards) scheduleSave();
    // #192: 只有合并真正带来了更新的状态才强制历史 rail 重建；no-op 合并不替换 rail 的 DOM。
    if(remoteStateNewer && smartHistoryModal?.classList.contains('open')) scheduleSmartHistoryWindowRender(true);
    resumeSmartPendingTasks();
    advanceSmartCanvasShadow(serverCanvas);
    settleSmartCanvasPendingView();
    finalizePendingCanvasUndo({afterRemote:true});
    if(wantsAgentUndo && preMergeSnapshot){
        const postFingerprint = JSON.stringify({nodes: canvasState.nodes, connections: canvas.connections});
        const structureChanged = postFingerprint !== preMergeFingerprint;
        // 去抖窗口内若用户自己也改过画布（实时指纹偏离合并前快照），栈顶已有用户自己的
        // 撤回步骤，再推一份陈旧快照会连带撤掉用户改动——只撤纯 agent 写入。
        // 必须在 merge 之前比对：merge 自身的 normalize/hydrate 会让「合并后 vs 快照」
        // 必然假性不等（实测 reasons=[true,false]），不能拿合并后的状态当判据。
        const liveUntouched = pendingAgentMergeFingerprint === preMergeFingerprint;
        pendingAgentMergeFingerprint = '';
        if(structureChanged && liveUntouched && !undoSuppressed){
            if(preMergeSnapshot.actionDeltaVersion === 1){
                preMergeSnapshot.actionDelta = smartCanvasActionDelta(canvasUndoContents(preMergeSnapshot), canvasUndoContents(snapshotForUndo()));
            }
            undoStack.push(preMergeSnapshot);
            if(undoStack.length > UNDO_LIMIT) undoStack.shift();
            syncUndoRedoButtons();
            scheduleUndoStackPersist();
            // #375 needs the remote addition in the baseline so undo emits a
            // remove. advanceSmartCanvasShadow uses only the server copy;
            // the local pending body must never become an acknowledged value.
            // #375 落盘：撤回必须进服务端，否则下一次 8s 轮询合并会把 agent 节点带回来。
            scheduleSave();
        }
    }
    return true;
}
async function mergeReloadCanvasNow(expectedProjectId=canvasId){
    if(!canvasId || expectedProjectId !== canvasId) return false;
    const projectId = canvasId;
    if(dragState || selectionState){
        scheduleCanvasMergeReload(600);
        return false;
    }
    try {
        const res = await fetch(`/api/canvases/${encodeURIComponent(projectId)}`);
        if(!res.ok) return false;
        const data = await res.json();
        // A delayed refresh must never install another project's canvas (#413).
        if(canvasId !== projectId) return false;
        // Consume here so every reload path retains legacy Agent undo coalescing (#375).
        const agentUndo = pendingAgentMergeUndo;
        pendingAgentMergeUndo = false;
        return Boolean(data && data.canvas && applyMergedServerCanvas(data.canvas, {agentUndo}));
    } catch(e) {
        console.warn('[smart-canvas] 权威画布刷新未确认', e);
        return false;
    }
}

window.refreshSmartCanvas = () => mergeReloadCanvasNow();
window.waitForCanvasRefresh = projectId => mergeReloadCanvasNow(projectId);
window.fitBoundsViewport = fitBoundsViewport;

const excelImportUndoKeys = new Set();
const excelImportCanvas = {
    getProjectId: () => canvasId,
    prepare: prepareExcelImport,
    adopt: adoptExcelImport,
};

async function prepareExcelImport(projectId){
    if(projectId !== canvasId || !canvasLoadReady || canvas?.format !== 'firefly-canvas-v1' || canvasProjectGone) return false;
    const saved = await saveProjectCanvasUntilSettled({allowPartial:true});
    if(saved !== true || projectId !== canvasId || !canvasLoadReady || canvas?.format !== 'firefly-canvas-v1' || canvasProjectGone) return false;
    // Only the acknowledged media projection may remain pending; edits recorded after it need their own save.
    observeSmartCanvasPending();
    const {journal, conflicts, excelMediaDeferredSeq} = smartCanvasPendingState();
    return !conflicts?.length && journal.entries().every(entry => entry.seq === excelMediaDeferredSeq);
}

async function adoptExcelImport(projectId, importKey, receipt){
    if(projectId !== canvasId) return false;
    const key = `${projectId}:${importKey}`;
    if(excelImportUndoKeys.has(key)) return 'already-adopted';
    savePromptDraftForCurrent();
    if(!await mergeReloadCanvasNow(projectId) || projectId !== canvasId || undoSuppressed) return false;
    if(excelImportUndoKeys.has(key)) return 'already-adopted';

    const baseline = smartCanvasPendingState().server;
    if(Number(baseline.revision || 0) < Number(receipt.revision || 0)) return false;
    const imported = (live, server, ids) => {
        const requested = new Set(ids);
        const saved = new Set((server || []).map(entity => entity.id));
        return live.filter(entity => requested.has(entity.id) && saved.has(entity.id));
    };
    // A broadcast may have merged the import already or along with unrelated edits.
    // The receipt, not the difference between canvas snapshots, defines this action.
    const nodes = imported(canvasState.nodes, baseline.nodes, receipt.node_ids);
    if(!nodes.length){
        excelImportUndoKeys.add(key);
        return 'absent';
    }
    const connections = imported(canvas.connections || [], baseline.connections, receipt.edge_ids);
    pushUndo({actionDeltaVersion:1, actionDelta:smartCanvasActionDelta({nodes:[], connections:[]}, {nodes, connections})});
    excelImportUndoKeys.add(key);
    if(receipt.bounds) fitBoundsViewport(receipt.bounds);
    return 'adopted';
}

function scheduleCanvasMergeReload(delay=200, minUpdatedAt=0){
    clearTimeout(canvasSyncTimer);
    canvasSyncTimer = setTimeout(() => {
        // #192: 自身变更的广播可能在响应到达前先到——那一刻本地状态还是旧的，于是调度了
        // 拉取合并；等定时器的 fire 时刻，响应可能已被 adopt、本地已追上。fire 时复核：
        // 本地不再旧于触发本次合并的更新就不必再拉——no-op 合并除了多一次 fetch，还会
        // 触发整体重绘与强制历史 rail 重建，替换用户正要点击的元素。
        if(minUpdatedAt && Number(canvas?.updated_at || 0) >= minUpdatedAt) return;
        mergeReloadCanvasNow();
    }, delay);
}
function smartCanvasAgentActivityBridge(){
    window.canvasResultRetrieval?.configure({
        getProjectId: () => canvasId,
        getHistory: () => canvas?.history || [],
        adoptCanonical: project => mergeReloadCanvasNow(project),
        repaint: () => { render(); scheduleSmartHistoryWindowRender(true); },
    });
    window.canvasResultRetrieval?.sync();
    window.canvasAgentCompletion?.configure({getProjectId: () => canvasId});
    window.canvasAgentChat?.configure({getProjectId: () => canvasId});
    const activity = window.canvasAgentActivity;
    if(!activity) return null;
    activity.configure({
        getProjectId: () => canvasId,
        getNodes: () => canvasState.nodes,
        isTaskNode: isSmartAgentTaskNode,
        getElements: () => document.querySelectorAll('.image-node[data-id]'),
        followButton: document.getElementById('smartAgentFollowToggle'),
        focusTargets: ids => {
            const target = ids.map(id => canvasState.nodes.find(node => node.id === id))
                .find(node => node && node.dock !== 'left' && node.dock !== 'right');
            if(!target) return;
            const rect = nodeRect(target);
            centerViewportOnWorldPoint({x:rect.x + rect.width / 2, y:rect.y + rect.height / 2});
        },
    });
    return activity;
}
function handleCanvasUpdatedMessage(data={}){
    if(!data || data.type !== 'canvas_updated' || !canvasId || data.canvas_id !== canvasId) return;
    smartCanvasAgentActivityBridge()?.consumeCanvasUpdate(data);
    // Same-project Agent writes must retain legacy undo coalescing even when
    // self/timestamp/save guards suppress this particular authority fetch (#375).
    if(data.source === 'agent'){
        pendingAgentMergeUndo = true;
        try { pendingAgentMergeFingerprint = JSON.stringify({nodes: canvasState.nodes, connections: canvas.connections}); } catch(e){ pendingAgentMergeFingerprint = ''; }
    }
    if(data.client_id && data.client_id === smartClientId) return;
    const remoteUpdatedAt = Number(data.updated_at || 0);
    if(canvasSyncInFlight){
        if(remoteUpdatedAt > pendingRemoteUpdatedAt) pendingRemoteUpdatedAt = remoteUpdatedAt;
        return;
    }
    if(remoteUpdatedAt && remoteUpdatedAt <= Number(canvas?.updated_at || 0)) return;
    scheduleCanvasMergeReload(200, remoteUpdatedAt);
}
function startCanvasMetaPoll(){
    // WS / iframe 转发不可靠时的兜底：定期看服务器 updated_at 是否变新，变新就合并拉取
    if(canvasMetaPollTimer) return;
    canvasMetaPollTimer = setInterval(async () => {
        if(canvasProjectGone) return;  // #377：项目已经没了，不再每 8 秒去摸一个不存在的 id
        if(!canvasId || !canvas) return;
        if(canvasSyncInFlight || dragState || selectionState) return;
        try {
            const res = await fetch(`/api/canvases/${encodeURIComponent(canvasId)}/meta`);
            if(!res.ok) return;
            const meta = await res.json();
            if(Number(meta.updated_at || 0) > Number(canvas.updated_at || 0)) mergeReloadCanvasNow();
        } catch(e) {
            // #348: 后台 8s 轮询兜底——单次失败记日志、等下一轮，不提示用户（避免网络抖动时弹窗打扰）
            console.warn('[smart-canvas] 元信息轮询失败，等下一轮：', e && e.message);
        }
    }, 8000);
}
function connectAssetLibrarySyncSocket(){
    // A dock canvas is also a project session (#528); viewport readiness remains top-level only (#485).
    const host = window.location.host;
    if(!host) return;
    const protocol = location.protocol === 'https:' ? 'wss' : 'ws';
    const clientId = smartClientId;
    let socket;
    let retryTimer = null;
    let goneProbeInFlight = false;
    let stopped = false;
    const scheduleReconnect = () => {
        if(stopped || canvasProjectGone) return;
        retryTimer = setTimeout(connect, 3000);
    };
    const connect = () => {
        if(stopped || canvasProjectGone) return;
        try {
            const projectQuery = canvasId ? `&project_id=${encodeURIComponent(canvasId)}` : '';
            socket = new WebSocket(`${protocol}://${host}/ws/stats?client_id=${clientId}${projectQuery}`);
        } catch(e) {
            scheduleReconnect();
            return;
        }
        const activeSocket = socket;
        activeSocket.onopen = () => {
            if(stopped || socket !== activeSocket || canvasProjectGone) return;
            smartAgentViewport.connect(activeSocket);
        };
        activeSocket.onmessage = event => {
            if(stopped || socket !== activeSocket || canvasProjectGone) return;
            if(typeof event.data !== 'string') return;
            try {
                smartAgentViewport.handleMessage(activeSocket, event.data);
                const data = JSON.parse(event.data);
                if(data?.type === 'asset_library_updated') handleAssetLibraryUpdatedMessage(data);
                if(data?.type === 'canvas_updated') handleCanvasUpdatedMessage(data);
            } catch(e) { /* #348: 素材同步 WS 的畸形消息——跳过该条，连接不受影响 */ }
        };
        activeSocket.onclose = (event) => {
            smartAgentViewport.disconnect(activeSocket);
            if(stopped || socket !== activeSocket || canvasProjectGone) return;
            // #382：1013 = 项目被删/清理，服务端主动断开（ProjectCleanupActive）——认定没了，停止重连。
            if(event && Number(event.code) === 1013){
                markCanvasProjectGone();
                return;
            }
            // Failed WS upgrades hide HTTP 404 behind close 1006; probe meta
            // before retrying so a deleted project cannot reconnect forever (#382).
            if(!canvasId || goneProbeInFlight){
                scheduleReconnect();
                return;
            }
            goneProbeInFlight = true;
            fetch(`/api/canvases/${encodeURIComponent(canvasId)}/meta`, {cache: 'no-store'})
                .then((res) => {
                    if(res.status === 404){
                        markCanvasProjectGone();
                        return;
                    }
                    scheduleReconnect();
                })
                .catch(() => {
                    // 网络本身不可达 → 保持原重连策略，等网络恢复
                    scheduleReconnect();
                })
                .finally(() => {
                    goneProbeInFlight = false;
                });
        };
        activeSocket.onerror = () => {
            if(stopped || socket !== activeSocket) return;
            try { activeSocket.close(); } catch(e) { /* #348: Reconnect remains owned by onclose. */ }
        };
    };
    window.addEventListener('beforeunload', event => {
        if(event?.defaultPrevented) return;
        stopped = true;
        clearTimeout(retryTimer);
        smartAgentViewport.destroy();
        try { socket?.close(); } catch(e) { /* #348: 页面卸载时的防御性关闭 */ }
    });
    connect();
}
function setAssetLibraryFromResponse(data, options={}){
    assetLibrary = data.library || assetLibrary;
    assetLibraryUpdatedAt = Number(assetLibrary.updated_at || assetLibraryUpdatedAt || 0);
    const libs = assetLibraries();
    if(!activeAssetLibraryId) activeAssetLibraryId = assetLibrary.active_library_id || libs[0]?.id || '';
    if(activeAssetLibraryId && activeAssetLibraryId !== LOCAL_ASSET_LIBRARY_ID && activeAssetLibraryId !== PROJECT_ASSET_LIBRARY_ID && !libs.some(lib => lib.id === activeAssetLibraryId)) activeAssetLibraryId = libs[0]?.id || '';
    const cats = assetCategories('image');
    if(activeAssetCategoryId && !cats.some(cat => cat.id === activeAssetCategoryId)) activeAssetCategoryId = '';
    if(!activeAssetCategoryId) activeAssetCategoryId = activeAssetCategory()?.id || '';
    if(mentionAssetCategoryId && !cats.some(cat => cat.id === mentionAssetCategoryId)) mentionAssetCategoryId = '';
    if(!mentionAssetCategoryId) mentionAssetCategoryId = activeAssetCategoryId;
    if(options.render !== false) {
        renderAssetLibrary();
        if(mentionPicker?.classList?.contains('open') && mentionSource === 'asset') renderMentionPicker('asset');
    }
}
function toggleAssetLibrary(open=!assetLibraryOpen){
    if(!assetPanel || !assetToggle) return;
    if(open && smartHistoryModal?.classList.contains('open')) closeSmartCanvasLog();
    assetLibraryOpen = !!open;
    assetPanel.classList.toggle('open', assetLibraryOpen);
    assetToggle?.classList.toggle('active', assetLibraryOpen);
    if(assetLibraryOpen) loadAssetLibrary();
    render();
}
function assetCategoryForMention(){
    const cats = assetCategories('image');
    if(!cats.length) return null;
    return cats.find(cat => cat.id === mentionAssetCategoryId)
        || cats.find(cat => cat.id === activeAssetCategoryId)
        || cats.find(cat => (cat.items || []).length)
        || cats[0];
}
function assetMediaKind(item){
    if(!item) return 'image';
    if(item.kind === 'video' || item.type === 'video') return 'video';
    if(item.kind === 'audio' || item.type === 'audio') return 'audio';
    const url = String(item.url || item.thumbnail || '').toLowerCase().split('?')[0];
    const name = String(item.name || '').toLowerCase();
    if(/\.(mp4|webm|mov|m4v|avi|mkv)$/.test(url) || /\.(mp4|webm|mov|m4v|avi|mkv)$/.test(name)) return 'video';
    if(/\.(mp3|wav|m4a|aac|ogg|flac)$/.test(url) || /\.(mp3|wav|m4a|aac|ogg|flac)$/.test(name)) return 'audio';
    return 'image';
}
function assetNodeImageFromItem(item, fallbackName='asset'){
    const image = {
        url:item?.url || '',
        name:item?.name || fallbackName,
        kind:item?.kind || assetMediaKind(item)
    };
    copyMediaSizeFields(item, image);
    if(item?.asset_id) image.asset_id = item.asset_id;
    if(item?.preview_url) image.preview_url = item.preview_url;
    if(item?.asset_uris && typeof item.asset_uris === 'object') image.asset_uris = {...item.asset_uris};
    return image;
}
function assetThumbHtml(item){
    const url = escapeAttr(item.url || '');
    const thumb = item.thumbnail || item.thumb || item.preview || item.url || '';
    const kind = assetMediaKind(item);
    if(kind === 'video'){
        return `<div class="asset-thumb-wrap">${smartVideoPreviewHtml(item, 256, 'class="asset-thumb" loading="lazy" decoding="async" alt=""')}<span class="asset-video-badge"><svg class="ico" aria-hidden="true"><use href="#i-film"/></svg>VIDEO</span></div>`;
    }
    if(kind === 'audio'){
        return `<div class="asset-thumb-wrap media-thumb audio-thumb asset-thumb"><svg class="ico" aria-hidden="true"><use href="#i-file-audio"/></svg><span>${escapeHtml(item.name || 'Audio')}</span></div>`;
    }
    // 网格缩略图用较小尺寸 + 懒加载/异步解码：素材多时滚动不再一次性加载解码全部图片。
    return smartPreviewImgHtml({...item, url:thumb}, 256, 'class="asset-thumb" loading="lazy" decoding="async" alt=""');
}
function renderAssetLibrary(){
    if(!assetPanel || !assetGrid || !assetCategorySelect) return;
    const libs = currentAssetSourceLibraries();
    if(!activeAssetLibraryId || !libs.some(lib => lib.id === activeAssetLibraryId)) activeAssetLibraryId = assetLibrary.active_library_id || assetLibraries()[0]?.id || LOCAL_ASSET_LIBRARY_ID;
    if(assetLibrarySelect){
        assetLibrarySelect.innerHTML = libs.map(lib => `<option value="${escapeHtml(lib.id)}" ${lib.id === activeAssetLibraryId ? 'selected' : ''}>${escapeHtml(lib.name || tr('smart.assetLibrary'))}</option>`).join('');
    }
    assetImageControls.style.display = 'block';
    const localMode = assetLibraryIsLocal();
    const projectMode = assetLibraryIsProject();
    assetDropZone.style.display = 'flex';
    assetDropZone.classList.toggle('readonly', projectMode);
    assetDropZone.textContent = projectMode ? tr('smart.projectMediaHint') : tr('smart.globalSaveHint');
    assetGrid.style.display = 'grid';
    const baseCats = assetCategories('image');
    const smartClassCats = !localMode && !projectMode ? assetSmartClassEntries().map(entry => ({
        ...entry,
        id:entry.id,
        name:`${entry.label} / ${entry.tag} (${entry.count})`,
        type:'image',
        smartClass:true,
        items:[]
    })) : [];
    const cats = [...baseCats, ...smartClassCats];
    if(!cats.some(cat => cat.id === activeAssetCategoryId)) activeAssetCategoryId = cats[0]?.id || '';
    assetCategorySelect.innerHTML = cats.map(cat => `<option value="${escapeHtml(cat.id)}" ${cat.id === activeAssetCategoryId ? 'selected' : ''}>${escapeHtml(cat.name || tr('smart.assetFolder'))}</option>`).join('');
    const cat = activeAssetCategory();
    const smartClass = parseAssetSmartClassId(activeAssetCategoryId);
    const items = smartClass ? itemsForAssetSmartClass(activeAssetCategoryId) : (cat?.items || []);
    if(assetAddCategoryBtn) assetAddCategoryBtn.disabled = Boolean(smartClass) || projectMode;
    if(assetRenameCategoryBtn) assetRenameCategoryBtn.disabled = projectMode || !cat || Boolean(smartClass) || (localMode && (cat.id === '__root__' || !cat.id));
    if(assetBatchToggleBtn) assetBatchToggleBtn.hidden = !projectMode || Boolean(smartClass);
    if(assetDetectUnusedBtn) assetDetectUnusedBtn.hidden = !projectMode || Boolean(smartClass);
    if(!projectMode) setAssetBatchMode(false);
    updateAssetBatchBar();
    // 名字去歧义按整列算：供应商占位名（generated-1.jpg）在同一批里全一样，
    // 只靠单个名字分不出哪张是哪张。逻辑和已标记面板共用 markedDisplayNames。
    const assetLabels = markedDisplayNames(items.map(item => ({
        name: item.name || 'asset', url: item.url, asset_id: item.id,
    })));
    assetGrid.innerHTML = items.length ? items.map((item, i) => `
        <div class="asset-item" draggable="true" data-asset-id="${escapeHtml(item.id)}" data-url="${escapeHtml(item.url)}" data-name="${escapeHtml(item.name || 'asset')}" data-kind="${escapeHtml(assetMediaKind(item))}">
            ${assetThumbHtml(item)}
            <div class="asset-meta">
                <span class="asset-name" ${localMode ? `data-rename-local-asset="${escapeHtml(item.id)}"` : ''} title="${escapeHtml(assetLabels[i])}">${escapeHtml(assetLabels[i])}</span>
                ${projectMode ? `${assetBatchMode ? `<input type="checkbox" class="asset-batch-check" data-batch-asset="${escapeHtml(item.id)}" ${assetBatchSelected.has(item.id) ? 'checked' : ''} aria-label="${escapeHtml(tr('smart.select'))}">` : ''}<span class="asset-owned-badge">${escapeHtml(tr('smart.projectOwned'))}</span><button class="asset-mini-btn" type="button" data-save-project-global="${escapeHtml(item.id)}" title="${escapeHtml(tr('smart.saveToGlobal'))}"><svg class="ico" aria-hidden="true"><use href="#i-copy"/></svg></button><button class="asset-mini-btn" type="button" data-delete-project-asset="${escapeHtml(item.id)}" title="${escapeHtml(tr('common.delete'))}"><svg class="ico" aria-hidden="true"><use href="#i-trash-2"/></svg></button>`
                    : localMode ? `<button class="asset-mini-btn" type="button" data-rename-local-asset="${escapeHtml(item.id)}" title="${escapeHtml(tr('smart.assetRename'))}"><svg class="ico" aria-hidden="true"><use href="#i-pencil"/></svg></button>
                       <button class="asset-mini-btn" type="button" data-delete-local-asset="${escapeHtml(item.id)}" title="${escapeHtml(tr('common.delete'))}"><svg class="ico" aria-hidden="true"><use href="#i-trash-2"/></svg></button>` : `<button class="asset-mini-btn" type="button" data-rename-asset="${escapeHtml(item.id)}" title="${escapeHtml(tr('smart.assetRename'))}"><svg class="ico" aria-hidden="true"><use href="#i-pencil"/></svg></button>
                       <button class="asset-mini-btn" type="button" data-delete-asset="${escapeHtml(item.id)}" title="${escapeHtml(tr('common.delete'))}"><svg class="ico" aria-hidden="true"><use href="#i-trash-2"/></svg></button>`}
            </div>
        </div>
    `).join('') : `<div class="asset-empty">${escapeHtml(projectMode ? tr('smart.projectMediaEmpty') : (localMode ? tr('smart.localAssetEmpty') : (smartClass ? tr('smart.smartClassEmpty') : tr('smart.assetEmpty'))))}</div>`;
    bindAssetItemEvents();
    bindSmartPreviewImageFallbacks(assetGrid);
    refreshIcons();
}
function openAssetNameDialog({title='', value='', placeholder='', cancelValue='', multiline=false }={}){
    if(!assetDialogBackdrop || !assetDialogInput || !assetDialogOk || !assetDialogCancel) return Promise.resolve(cancelValue);
    return new Promise(resolve => {
        assetDialogTitle.textContent = title || tr('smart.assetRename');
        assetDialogInput.value = value || '';
        assetDialogInput.placeholder = placeholder || '';
        assetDialogInput.classList.toggle('is-multiline', Boolean(multiline));
        assetDialogInput.rows = multiline ? 5 : 1;
        assetDialogBackdrop.hidden = false;
        assetDialogBackdrop.classList.add('open');
        assetDialogInput.focus({preventScroll:true});
        assetDialogInput.select();
        const cleanup = result => {
            assetDialogBackdrop.classList.remove('open');
            assetDialogBackdrop.hidden = true;
            assetDialogOk.onclick = null;
            assetDialogCancel.onclick = null;
            assetDialogInput.onkeydown = null;
            assetDialogBackdrop.onmousedown = null;
            assetDialogInput.classList.remove('is-multiline');
            assetDialogInput.rows = 1;
            resolve(result);
        };
        assetDialogOk.onclick = () => cleanup(assetDialogInput.value.trim());
        assetDialogCancel.onclick = () => cleanup(cancelValue);
        assetDialogInput.onkeydown = event => {
            if(event.key === 'Enter' && !imeComposing(event) && !multiline) cleanup(assetDialogInput.value.trim());
            if(event.key === 'Enter' && !imeComposing(event) && multiline && (event.ctrlKey || event.metaKey)) cleanup(assetDialogInput.value.trim());
            if(event.key === 'Escape') cleanup(cancelValue);
        };
        assetDialogBackdrop.onmousedown = event => {
            if(event.target === assetDialogBackdrop) cleanup(cancelValue);
        };
    });
}
let assetHoverTimer = 0;
function positionAssetHoverPreview(event){
    if(!assetHoverPreview || assetHoverPreview.hidden || assetHoverPreview.style.display === 'none') return;
    const pad = 14;
    const w = assetHoverPreview.offsetWidth || 260;
    const h = assetHoverPreview.offsetHeight || 300;
    let left = event.clientX - w - 16;
    if(left < pad) left = event.clientX + 16;
    left = Math.max(pad, Math.min(window.innerWidth - w - pad, left));
    const top = Math.max(pad, Math.min(window.innerHeight - h - pad, event.clientY + 12));
    assetHoverPreview.style.left = `${left}px`;
    assetHoverPreview.style.top = `${top}px`;
}
function showAssetHoverPreview(event, item){
    if(!assetHoverPreview || !item?.url) return;
    let media = assetHoverPreview.querySelector('img,video');
    const name = assetHoverPreview.querySelector('.asset-hover-name');
    const kind = assetMediaKind(item);
    if(kind === 'video' && media?.tagName?.toLowerCase() !== 'video'){
        media?.replaceWith(document.createElement('video'));
        media = assetHoverPreview.querySelector('video');
    } else if(kind !== 'video' && media?.tagName?.toLowerCase() !== 'img'){
        media?.replaceWith(document.createElement('img'));
        media = assetHoverPreview.querySelector('img');
    }
    if(kind === 'video'){
        media.muted = true;
        media.loop = true;
        media.playsInline = true;
        media.preload = 'metadata';
        media.controls = false;
        media.disablePictureInPicture = true;
        media.setAttribute('disablepictureinpicture', '');
        media.setAttribute('controlslist', 'nodownload noplaybackrate noremoteplayback');
        media.src = item.url;
        media.play?.().catch(error => { /* #348: 素材悬浮预览的自动播放被策略/源拒绝——用户可重新悬浮/手动播放 */ });
    } else {
        // 用预览代理（缩放图）而非原图，悬浮预览更快、不卡。
        media.loading = 'lazy';
        media.decoding = 'async';
        media.src = smartMediaPreviewUrl(item, 768);
        media.alt = 'asset preview';
    }
    name.textContent = item.name || 'asset';
    assetHoverPreview.hidden = false;
    assetHoverPreview.style.display = 'block';
    positionAssetHoverPreview(event);
}
function hideAssetHoverPreview(){
    if(!assetHoverPreview) return;
    assetHoverPreview.style.display = 'none';
    assetHoverPreview.hidden = true;
    const media = assetHoverPreview.querySelector('img,video');
    media?.pause?.();
    media?.removeAttribute('src');
    media?.load?.();
}
function beginAssetInlineRename(assetId){
    const item = (activeAssetCategory()?.items || []).find(x => x.id === assetId);
    const card = [...assetGrid.querySelectorAll('.asset-item')].find(el => el.dataset.assetId === assetId);
    const nameEl = card?.querySelector('.asset-name');
    if(!item || !card || !nameEl || card.querySelector('.asset-rename-input')) return;
    hideAssetHoverPreview();
    const previousName = item.name || 'asset';
    const previousDraggable = card.draggable;
    const input = document.createElement('input');
    input.className = 'asset-rename-input';
    input.type = 'text';
    input.value = previousName;
    input.setAttribute('aria-label', tr('smart.assetRename'));
    card.draggable = false;
    nameEl.replaceWith(input);
    input.focus({preventScroll:true});
    input.select();
    let done = false;
    const restore = () => {
        if(input.isConnected) input.replaceWith(nameEl);
        card.draggable = previousDraggable;
    };
    const finish = async save => {
        if(done) return;
        done = true;
        const name = input.value.trim();
        if(!save || !name || name === previousName){
            restore();
            return;
        }
        input.disabled = true;
        try {
            if(assetLibraryIsLocal() || item.file){
                const data = await fetch('/api/local-assets/items', {
                    method:'PATCH',
                    headers:{'Content-Type':'application/json'},
                    body:JSON.stringify({path:item.file || item.id, name})
                }).then(async r => {
                    if(!r.ok) throw new Error((await r.json().catch(() => ({}))).detail || tr('smart.renameFailed'));
                    return r.json();
                });
                localAssetLibrary = {items:Array.isArray(data.items) ? data.items : localAssetLibrary.items, tree:data.tree || localAssetLibrary.tree};
                activeAssetCategoryId = data.item?.folder || activeAssetCategoryId;
                if(data.old_path && data.item?.url){
                    const oldUrl = `/assets/uploads/${String(data.old_path).split('/').map(encodeURIComponent).join('/')}`;
                    canvasState.nodes.forEach(node => (node.images || []).forEach(img => {
                        if(img?.url !== oldUrl) return;
                        img.url = data.item.url;
                        img.name = data.item.name || img.name;
                        copyMediaSizeFields(data.item, img);
                    }));
                    scheduleSave();
                }
                renderAssetLibrary();
                render();
                toast(tr('smart.localAssetRenamedSynced'));
            } else {
                // #348: 补 res.ok 检查——HTTP 错误以前会被 .then(r=>r.json()) 静默吞掉（FastAPI 的 JSON detail 不抛错），重命名失败无提示。
                const renameRes = await fetch(`/api/asset-library/items/${encodeURIComponent(assetId)}`, {method:'PATCH', headers:{'Content-Type':'application/json'}, body:JSON.stringify({name})});
                if(!renameRes.ok){
                    let detail = `HTTP ${renameRes.status}`;
                    try{ detail = String((await renameRes.json()).detail || detail); }catch(e){ /* #348: 非 JSON 错误体，detail 保留 HTTP 状态码，外层 catch 会 toast */ }
                    throw new Error(detail);
                }
                setAssetLibraryFromResponse(await renameRes.json());
            }
        } catch(err){
            restore();
            toast(err.message || tr('smart.assetAddFail'));
        }
    };
    input.addEventListener('keydown', event => {
        event.stopPropagation();
        if(event.key === 'Enter' && !imeComposing(event)){
            event.preventDefault();
            finish(true);
        } else if(event.key === 'Escape'){
            event.preventDefault();
            finish(false);
        }
    });
    input.addEventListener('pointerdown', event => event.stopPropagation());
    input.addEventListener('mousedown', event => event.stopPropagation());
    input.addEventListener('click', event => event.stopPropagation());
    input.addEventListener('blur', () => finish(true));
}
function bindAssetItemEvents(){
    assetGrid.querySelectorAll('.asset-item').forEach(el => {
        const thumb = el.querySelector('.asset-thumb');
        // 悬浮预览延迟显示：滚动时缩略图会从光标下快速划过、连发 mouseenter，立即加载大图会卡。延迟后只在
        // 光标真正停留时才加载预览，滚动划过不触发。
        thumb?.addEventListener('mouseenter', e => {
            clearTimeout(assetHoverTimer);
            const data = {url:el.dataset.url, name:el.dataset.name, kind:el.dataset.kind};
            const cx = e.clientX, cy = e.clientY;
            assetHoverTimer = setTimeout(() => showAssetHoverPreview({clientX:cx, clientY:cy}, data), 160);
        });
        thumb?.addEventListener('mousemove', e => positionAssetHoverPreview(e));
        thumb?.addEventListener('mouseleave', () => { clearTimeout(assetHoverTimer); hideAssetHoverPreview(); });
        el.addEventListener('dragstart', e => {
            hideAssetHoverPreview();
            e.dataTransfer.effectAllowed = 'copy';
            const item = (activeAssetCategory()?.items || []).find(x => x.id === el.dataset.assetId);
            e.dataTransfer.setData('application/x-smart-asset', JSON.stringify(assetNodeImageFromItem(item || {url:el.dataset.url, name:el.dataset.name, kind:el.dataset.kind})));
            e.dataTransfer.setData('text/plain', el.dataset.url || '');
        });
    });
    // 批量多选（issue #56）：勾选框控制选择，不重渲染整个网格
    assetGrid.querySelectorAll('[data-batch-asset]').forEach(chk => {
        chk.onclick = e => {
            e.preventDefault(); e.stopPropagation();
            if(chk.checked) assetBatchSelected.add(chk.dataset.batchAsset);
            else assetBatchSelected.delete(chk.dataset.batchAsset);
            updateAssetBatchBar();
        };
    });
    assetGrid.querySelectorAll('[data-rename-asset]').forEach(btn => {
        btn.onclick = async e => {
            e.preventDefault(); e.stopPropagation();
            beginAssetInlineRename(btn.dataset.renameAsset);
        };
    });
    assetGrid.querySelectorAll('[data-save-project-global]').forEach(btn => {
        btn.onclick = async e => {
            e.preventDefault(); e.stopPropagation();
            const item = (activeAssetCategory()?.items || []).find(entry => entry.id === btn.dataset.saveProjectGlobal);
            if(!item) return;
            btn.disabled = true;
            try {
                await copyProjectMediaToGlobal(item);
            } catch(err) {
                toast(err.message || tr('smart.assetAddFail'));
            } finally {
                btn.disabled = false;
            }
        };
    });
    assetGrid.querySelectorAll('[data-rename-local-asset]').forEach(btn => {
        btn.onclick = async e => {
            e.preventDefault(); e.stopPropagation();
            beginAssetInlineRename(btn.dataset.renameLocalAsset || '');
        };
    });
    assetGrid.querySelectorAll('[data-delete-local-asset]').forEach(btn => {
        btn.onclick = async e => {
            e.preventDefault(); e.stopPropagation();
            btn.disabled = true;
            try {
                await deleteLocalAssetFromPanel(btn.dataset.deleteLocalAsset || '');
            } finally {
                btn.disabled = false;
            }
        };
    });
    assetGrid.querySelectorAll('[data-delete-asset]').forEach(btn => {
        btn.onclick = async e => {
            e.preventDefault(); e.stopPropagation();
            // #66: 全局库单删=硬删，先确认（声明不可恢复）。#347: 原生 confirm 换应用内对话框
            if(!(await window.ffDialog?.ask({
                title: tr('common.confirmTitle'),
                message: tr('smart.assetDeleteGlobalConfirm'),
                confirmText: tr('smart.deleteConfirmAnyway'),
                cancelText: tr('common.cancel'),
                danger: true,
            }))) return;
            btn.disabled = true;
            try {
                // #348: 补 res.ok 检查——删除失败以前静默（同上：JSON detail 不抛错）。
                const delRes = await fetch(`/api/asset-library/items/${encodeURIComponent(btn.dataset.deleteAsset)}`, {method:'DELETE'});
                if(!delRes.ok){
                    let detail = `HTTP ${delRes.status}`;
                    try{ detail = String((await delRes.json()).detail || detail); }catch(e){ /* #348: 非 JSON 错误体，detail 保留 HTTP 状态码，外层 catch 会 toast */ }
                    throw new Error(detail);
                }
                setAssetLibraryFromResponse(await delRes.json());
            } catch(err){
                toast(err.message || tr('smart.assetDeleteFail'));
            } finally {
                btn.disabled = false;
            }
        };
    });
    assetGrid.querySelectorAll('[data-delete-project-asset]').forEach(btn => {
        btn.onclick = async e => {
            e.preventDefault(); e.stopPropagation();
            const projectId = canvas?.project_id || canvas?.project || sourceProjectId || canvasId || '';
            const assetId = btn.dataset.deleteProjectAsset;
            if(!projectId || !assetId) return;
            btn.disabled = true;
            try {
                // 先检查引用
                let references = [];
                let refCheckFailed = false;
                try {
                    const refRes = await fetch(`/api/project-library/${encodeURIComponent(projectId)}/media/${encodeURIComponent(assetId)}/references`);
                    // #348: HTTP 错误也计入 refCheckFailed——以前只有网络异常会进 catch，HTTP 500 的 JSON 体会被当「无引用」。
                    if(!refRes.ok) throw new Error(`HTTP ${refRes.status}`);
                    const refData = await refRes.json();
                    references = refData.references || [];
                } catch(refErr) {
                    refCheckFailed = true;
                    references = [];
                }
                
                if(references.length > 0 || refCheckFailed){
                    // 有引用或检查失败，显示警告对话框
                    const confirmed = await showAssetDeleteWarningDialog(assetId, references, refCheckFailed);
                    if(confirmed === 'wide'){
                        // #70 (D4): 项目范围删原图入口——删原图+全部引用（后端 /original/delete-project-wide）
                        await deleteProjectOriginalWide(assetId, btn);
                        return;
                    }
                    if(!confirmed){
                        btn.disabled = false;
                        return;
                    }
                } else {
                    // #66: 无引用时硬删同样需要确认（声明不可恢复）。#347: 原生 confirm 换应用内对话框
                    if(!(await window.ffDialog?.ask({
                        title: tr('common.confirmTitle'),
                        message: tr('smart.assetDeleteNoRefConfirm'),
                        confirmText: tr('smart.deleteConfirmAnyway'),
                        cancelText: tr('common.cancel'),
                        danger: true,
                    }))){
                        btn.disabled = false;
                        return;
                    }
                }
                
                // 执行删除（携带画布版本：服务端清理引用会 bump revision，冲突时返回 409 + 最新画布）
                // #76 (C-3)：统一走 projectCanvasRequest——409 自动 rebase 到服务端最新画布
                const delResult = await projectCanvasRequest(`/api/project-library/${encodeURIComponent(projectId)}/media/${encodeURIComponent(assetId)}`, {
                    method: 'DELETE',
                    payload: () => JSON.stringify({base_revision: Number(canvas?.revision || 0)})
                });
                if(!delResult.ok && delResult.status !== 404){
                    // 409：helper 已 rebase 到最新画布，提示冲突即可
                    if(delResult.canvasSynced){
                        btn.disabled = false;
                        toast(delResult.message || tr('smart.deleteConflict'));
                        return;
                    }
                    throw new Error(delResult.message || tr('smart.deleteFailed'));
                }
                // 200：服务端已清理项目内引用，用返回的最新画布同步前端节点；404：已删除，静默刷新
                if(delResult.data?.canvas) await adoptServerCanvas(delResult.data.canvas);
                removeProjectMediaFromCache(assetId);
                // #62 B-5(L1): 硬删成功后剔除引用该媒体的 undo/redo 快照，防止删除的资产在下次保存时复活
                if(stripDeletedMediaFromUndoStacks(assetId)) toast(tr('smart.toastDanglingMediaDropped'));
                if(delResult.status === 404) toast(tr('smart.assetDeleted'));
                if(assetLibraryIsProject()) renderAssetLibrary();
            } catch(err){
                btn.disabled = false;
                toast(err.message || tr('smart.deleteFailed'));
            }
        };
    });
}

// ─── 资源库批量清理 + 回收区入口 + 未使用检测（issue #56）────────────

function smartProjectId(){
    return canvas?.project_id || canvas?.project || sourceProjectId || canvasId || '';
}

// C-3（#76）：「服务端画布 → 本地」统一水合：hydrate + 活动任务日志合并 + 节点 normalize +
// materialize + 刷新 persistedCoreSnapshot/persistedDurableSnapshot + render。
// 项目画布变更端点的 409 冲突恢复与成功响应统一走这里（此前 deleteSmartProjectOriginal
// 一处两份、其他路径各写各的轻量版，已漂移）。
async function adoptServerCanvas(serverCanvasData, {activeTaskLogs = null, settleMs = 0} = {}){
    // No materialize await and no destructive fallback on ignored/error:
    // all dedicated responses use the same stale guard and pending replay.
    if(!serverCanvasData || !applyMergedServerCanvas(serverCanvasData)) return Number(canvas?.revision || 0);
    if(activeTaskLogs !== null) canvas.history = mergeSmartActiveHistoryTaskLogs(canvas.history, activeTaskLogs);
    settleSmartCanvasPendingView();
    rebuildMarkedAssetIdsFromNodes();
    updateSmartMarkedBadge();
    if(settleMs > 0) await new Promise(resolve => setTimeout(resolve, settleMs));
    return canvas.revision;
}

// A conflict canvas is authoritative state, never an acknowledgement of deletion.
async function projectCanvasRequest(url, {method = 'POST', payload, retries = 0, settleMs = 0, isCurrent = null, validateConflict = null, conflictMessage = ''} = {}){
    let attempt = 0;
    for(;;){
        if(isCurrent && !isCurrent()) throw new Error(tr('smart.canvasConflict'));
        const res = await fetch(url, {
            method,
            headers:{'Content-Type':'application/json'},
            body: typeof payload === 'function' ? payload() : (payload === undefined ? undefined : JSON.stringify(payload)),
        });
        const data = await res.json().catch(() => ({}));
        if(isCurrent && !isCurrent()) throw new Error(tr('smart.canvasConflict'));
        if(res.status === 409 && data?.detail?.canvas){
            await adoptServerCanvas(data.detail.canvas, {settleMs});
            if(isCurrent && !isCurrent()) throw new Error(tr('smart.canvasConflict'));
            if(validateConflict) validateConflict(data.detail.canvas);
            if(attempt < retries){ attempt++; continue; }
            return {ok:false, status:409, canvasSynced:true, message: conflictMessage || (typeof data?.detail?.message === 'string' ? data.detail.message : ''), data};
        }
        if(!res.ok){
            const detail = data?.detail;
            const message = (detail && typeof detail === 'object')
                ? (typeof detail.message === 'string' ? detail.message : '')
                : (typeof detail === 'string' ? detail : '');
            return {ok:false, status:res.status, canvasSynced:false, message, data};
        }
        return {ok:true, status:res.status, canvasSynced:false, message:'', data};
    }
}

async function projectOriginalDeleteRequest(projectId, identity){
    const readSet = source => projectCanvasMutationClient().originalDeletionReadSet(source, identity);
    // Use the pure accepted shadow, not the pending-journal overlay, as the CAS
    // anchor. Local intent is checked separately so replay cannot hide a conflict.
    const baseline = readSet(smartCanvasPendingState().server);
    const localBaseline = readSet(canvasForStorage());
    const changed = () => { throw new Error(tr('canvas.originalDeleteTargetChanged')); };
    if(baseline === null || localBaseline === null) changed();
    const validate = source => { if(readSet(source) !== baseline) changed(); };
    const {assetId, historyId, outputId, outputIndex} = identity;
    const single = Boolean(historyId);
    return projectCanvasRequest(`/api/project-library/${encodeURIComponent(projectId)}/original/delete${single ? '' : '-project-wide'}`, {
        retries:3,
        settleMs:100,
        isCurrent:() => projectId === smartProjectId(),
        validateConflict:source => validate(mediaReferencesForStorage(source)),
        conflictMessage:tr('canvas.originalDeleteBusy'),
        payload:() => {
            const server = smartCanvasPendingState().server;
            // A broadcast can advance the shadow while a 409 is settling. The
            // revision and read-set must always be taken from the same anchor.
            validate(server);
            if(readSet(canvasForStorage()) !== localBaseline) changed();
            return JSON.stringify({asset_id:assetId, base_revision:Number(server.revision || 0),
                ...(single ? {history_id:historyId, output_id:outputId, output_index:outputIndex} : {})});
        },
    });
}

// ── 片②：全局资源库多选批量删除 ───────────────────────────────
const assetBatchToggleBtn = document.getElementById('assetBatchToggleBtn');
const assetBatchBar = document.getElementById('assetBatchBar');
const assetBatchSelectAll = document.getElementById('assetBatchSelectAll');
const assetBatchCount = document.getElementById('assetBatchCount');
const assetBatchDeleteBtn = document.getElementById('assetBatchDeleteBtn');
const assetBatchCloseBtn = document.getElementById('assetBatchCloseBtn');
let assetBatchMode = false;
let assetBatchBusy = false;
const assetBatchSelected = new Set();

function currentBatchAssetIds(){
    if(!assetGrid) return [];
    return [...assetGrid.querySelectorAll('[data-batch-asset]')].map(el => el.dataset.batchAsset);
}
function updateAssetBatchBar(){
    if(!assetBatchBar) return;
    assetBatchBar.hidden = !assetBatchMode;
    if(assetBatchToggleBtn) assetBatchToggleBtn.classList.toggle('active', assetBatchMode);
    const ids = currentBatchAssetIds();
    if(assetBatchSelectAll) assetBatchSelectAll.checked = ids.length > 0 && ids.every(id => assetBatchSelected.has(id));
    if(assetBatchCount) assetBatchCount.textContent = assetBatchSelected.size > 0
        ? tr('smart.batchSelected').replace('{n}', String(assetBatchSelected.size))
        : tr('smart.batchSelectHint');
    if(assetBatchDeleteBtn) assetBatchDeleteBtn.disabled = assetBatchSelected.size === 0 || assetBatchBusy;
}
function setAssetBatchMode(on){
    if(on === assetBatchMode) return;
    assetBatchMode = on;
    if(!on) assetBatchSelected.clear();
    updateAssetBatchBar();
    if(assetGrid) renderAssetLibrary();
}
if(assetBatchToggleBtn) assetBatchToggleBtn.onclick = () => setAssetBatchMode(!assetBatchMode);
if(assetBatchCloseBtn) assetBatchCloseBtn.onclick = () => setAssetBatchMode(false);
if(assetBatchSelectAll) assetBatchSelectAll.onchange = () => {
    currentBatchAssetIds().forEach(id => {
        if(assetBatchSelectAll.checked) assetBatchSelected.add(id);
        else assetBatchSelected.delete(id);
    });
    updateAssetBatchBar();
    renderAssetLibrary();
};

// 批量删除：逐个走 ADR 0015 删除流（硬删 + 引用清理 + 墓碑），
// 删除前汇总引用节点数提示；每次删除用最新画布版本避免 409 连锁
async function smartAssetBatchDelete(){
    if(assetBatchBusy || !assetBatchMode) return;
    const projectId = smartProjectId();
    const ids = [...assetBatchSelected];
    if(!projectId || !ids.length) return;
    assetBatchBusy = true;
    updateAssetBatchBar();
    // 1) 汇总引用
    let totalRefs = 0;
    let refCheckFailed = false;
    for(const assetId of ids){
        try {
            const refRes = await fetch(`/api/project-library/${encodeURIComponent(projectId)}/media/${encodeURIComponent(assetId)}/references`);
            // #348: 同上方单删引用检查——HTTP 错误计入 refCheckFailed，避免把「查不到」当「无引用」。
            if(!refRes.ok) throw new Error(`HTTP ${refRes.status}`);
            const refData = await refRes.json().catch(() => ({}));
            totalRefs += (refData.references || []).length;
        } catch(_){ refCheckFailed = true; }
    }
    const message = (totalRefs > 0 || refCheckFailed)
        ? tr('smart.batchDeleteRefsConfirm').replace('{n}', String(ids.length)).replace('{r}', String(totalRefs))
        : tr('smart.batchDeleteConfirm').replace('{n}', String(ids.length));
    if(!(await window.ffDialog?.ask({
        title: tr('common.confirmTitle'),
        message: message,
        confirmText: tr('smart.deleteConfirmAnyway'),
        cancelText: tr('common.cancel'),
        danger: true,
    }))){
        assetBatchBusy = false;
        updateAssetBatchBar();
        return;
    }
    // 2) 逐个删除（携带画布版本：服务端清理引用会 bump revision，冲突时用返回画布继续）
    let okCount = 0;
    let failCount = 0;
    for(const assetId of ids){
        try {
            // #76 (C-3)：统一 helper——409 rebase 到最新画布后按新版本继续，不计成功
            const delResult = await projectCanvasRequest(`/api/project-library/${encodeURIComponent(projectId)}/media/${encodeURIComponent(assetId)}`, {
                method: 'DELETE',
                payload: () => JSON.stringify({base_revision: Number(canvas?.revision || 0)})
            });
            if(delResult.ok && delResult.data?.canvas) await adoptServerCanvas(delResult.data.canvas);
            // #59: 409 = 画布版本冲突，删除未执行，绝不能计成功，也不能从本地缓存移除资产
            // （原「已删除 n 个」的 toast 会被假成功污染，资源下次渲染复现）
            const deleted = delResult.ok || delResult.status === 404;
            if(deleted){
                okCount += 1;
                assetBatchSelected.delete(assetId);
                removeProjectMediaFromCache(assetId);
                // #62 B-5(L1): 硬删成功后剔除引用该媒体的 undo/redo 快照，防止删除的资产在下次保存时复活
                if(stripDeletedMediaFromUndoStacks(assetId)) toast(tr('smart.toastDanglingMediaDropped'));
            } else {
                failCount += 1;
            }
        } catch(_){ failCount += 1; }
        updateAssetBatchBar();
    }
    // 3) 刷新 + 汇总提示
    if(assetLibraryIsProject()) renderAssetLibrary();
    renderSmartCanvasHistory();
    refreshSmartProjectMediaTrashButton();
    if(assetBatchSelected.size === 0) setAssetBatchMode(false);
    assetBatchBusy = false;
    updateAssetBatchBar();
    if(failCount > 0) toast(tr('smart.batchDeletePartial').replace('{ok}', String(okCount)).replace('{fail}', String(failCount)));
    else toast(tr('smart.batchDeleteDone').replace('{n}', String(okCount)));
}
if(assetBatchDeleteBtn) assetBatchDeleteBtn.onclick = () => void smartAssetBatchDelete();

// #260 批量重命名：入口（工具栏按钮 / F2）+ 弹窗控件绑定。逻辑本体在 canvas-node-ops.js。
const smartBatchRenameBtn = document.getElementById('smartBatchRenameBtn');
const smartBatchRenameBackdrop = document.getElementById('smartBatchRenameBackdrop');
const smartBatchRenameCancelBtn = document.getElementById('smartBatchRenameCancel');
const smartBatchRenameApplyBtn = document.getElementById('smartBatchRenameApply');
if(smartBatchRenameBtn){
    smartBatchRenameBtn.addEventListener('mousedown', e => e.stopPropagation());
    smartBatchRenameBtn.onclick = e => { e.preventDefault(); e.stopPropagation(); openBatchRenameDialog(); };
}
['smartBatchRenamePrefix', 'smartBatchRenamePad', 'smartBatchRenameStart'].forEach(id => {
    const el = document.getElementById(id);
    if(!el) return;
    el.addEventListener('input', () => renderBatchRenamePreview());
    el.addEventListener('change', () => renderBatchRenamePreview());
    el.addEventListener('keydown', e => {
        e.stopPropagation();
        if(e.key === 'Enter'){ e.preventDefault(); applyBatchRename(); }
    });
});
if(smartBatchRenameBackdrop){
    smartBatchRenameBackdrop.addEventListener('mousedown', e => {
        e.stopPropagation();
        if(e.target === smartBatchRenameBackdrop) closeBatchRenameDialog();
    });
    smartBatchRenameBackdrop.addEventListener('click', e => e.stopPropagation());
    smartBatchRenameBackdrop.addEventListener('dblclick', e => e.stopPropagation());
}
if(smartBatchRenameCancelBtn) smartBatchRenameCancelBtn.onclick = e => { e.preventDefault(); closeBatchRenameDialog(); };
if(smartBatchRenameApplyBtn) smartBatchRenameApplyBtn.onclick = e => { e.preventDefault(); applyBatchRename(); };

// ── 片①：回收区面板（列表 / 单个恢复 / 单个彻底删除）─────────────────
const smartTrashOpenBtn = document.getElementById('smartTrashOpenBtn');
const smartTrashCloseBtn = document.getElementById('smartTrashCloseBtn');
if(smartTrashCloseBtn) smartTrashCloseBtn.onclick = closeSmartTrashPanel;
if(smartTrashBackdrop) smartTrashBackdrop.addEventListener('mousedown', e => { if(e.target === smartTrashBackdrop) closeSmartTrashPanel(); });
if(smartTrashPurgeBtn) smartTrashPurgeBtn.onclick = () => {
    // #73: 不再 400ms 盲等重开（面板会显示旧列表）——purgeSmartProjectMediaTrash
    // 成功后自行 await 重开。
    void purgeSmartProjectMediaTrash();
};

// #209: 缓存已加载的回收区列表——恢复无 deletion_id 条目时用它构造新节点的
// name/kind 等字段，避免为拿缩略图信息多打一次请求。
let smartTrashItems = [];
async function openSmartTrashPanel(){
    if(!canvas || canvas.format !== 'firefly-canvas-v1') return;
    const projectId = smartProjectId();
    if(!smartTrashBackdrop || !projectId) return;
    smartTrashBackdrop.hidden = false;
    smartTrashBackdrop.classList.add('open');
    if(smartTrashList) smartTrashList.innerHTML = `<div class="smart-trash-empty">${escapeHtml(tr('smart.trashLoading'))}</div>`;
    try {
        const response = await fetch(`/api/project-library/${encodeURIComponent(projectId)}/trash/media`);
        if(!response.ok) throw new Error('trash status unavailable');
        const data = await response.json().catch(() => ({}));
        smartTrashItems = data.items || [];
        renderSmartTrashItems(data.items || []);
    } catch(_){
        smartTrashItems = [];
        renderSmartTrashItems([]);
        toast(tr('smart.trashLoadFailed'));
    }
}
// #86：回收区大图预览（缩略图点击），带「恢复」快捷按钮。
async function smartTrashRestoreItem(assetId, deletionId){
    const projectId = smartProjectId();
    if(!assetId || !projectId || smartTrashRestoring) return;
    smartTrashRestoring = true;
    try {
        const cachedTrashItem = (smartTrashItems || []).find(it => String(it?.asset_id || '') === String(assetId)
            && String(it?.deletion_id || '') === String(deletionId || '')) || {};
        const projectWide = cachedTrashItem.reason === 'delete-generated-original';
        const restoreUrl = projectWide
            ? `/api/project-library/${encodeURIComponent(projectId)}/original/restore-project-wide`
            : deletionId
                ? `/api/project-library/${encodeURIComponent(projectId)}/original/restore`
                : `/api/project-library/${encodeURIComponent(projectId)}/trash/media/restore`;
        // #76 (C-3)：统一 helper——409 自动 rebase 到最新画布（不计成功）
        const res = await projectCanvasRequest(restoreUrl, {
            method: 'POST',
            payload: () => JSON.stringify({
                asset_id: assetId,
                base_revision: Number(canvas?.revision || 0),
                ...(deletionId ? {deletion_id: deletionId} : {})
            })
        });
        // #61: 409 = 画布版本冲突，未恢复成功，不再误报「原图已恢复」
        if(!res.ok){
            const msg = res.status === 409
                ? (res.message || tr('smart.projectConflict'))
                : (res.message || tr('smart.trashRestoreFailed'));
            if(res.status !== 409) throw new Error(msg);
            toast(msg);
            renderSmartCanvasHistory();
            refreshSmartProjectMediaTrashButton();
            await openSmartTrashPanel();
            return;
        }
        if(res.data?.canvas) await adoptServerCanvas(res.data.canvas);
        // #209: 无 deletion_id 条目恢复后直接落到画布上（新图片节点），而不是只回资源库：
        // 复用 pasteAssetsFromInbox 链路——外层 pushUndo 一次 + 节点 {skipUndo:true}，
        // 让「恢复 + 放画布」成为一次可撤销动作；节点 image URL 由 asset_id 本地构造
        //（projectMediaUrl），不发额外请求。
        if(!deletionId && !projectWide){
            const cached = cachedTrashItem;
            const kind = cached.kind || 'image';
            const item = {
                ...cached,
                asset_id: assetId,
                name:cached.name || cached.filename || assetId,
                kind,
                url:projectMediaUrl(assetId),
                preview_url:(kind === 'image' || kind === 'video') ? projectMediaPreviewUrl(assetId) : ''
            };
            const center = lastMouseWorld || viewportCenter();
            pushUndo();
            createImageNodeAt(center, [assetNodeImageFromItem(item)], {skipUndo:true, select:true});
            render();
            scheduleSave();
        }
        // Occurrence and project-wide deletions restore references; orphan media goes to a new node.
        if(projectWide) removeProjectOriginalUndoTokens(assetId, '', projectId);
        toast(deletionId || projectWide ? tr('canvas.originalRestored') : tr('smart.trashRestoredToLibrary'));
        renderSmartCanvasHistory();
        refreshSmartProjectMediaTrashButton();
        await openSmartTrashPanel();
    } catch(err){
        toast(err?.message || tr('smart.trashRestoreFailed'));
    } finally {
        smartTrashRestoring = false;
    }
}
let smartTrashRestoring = false;
// 单个彻底删除：仅清回收区条目，不影响画布（资源早已从画布清除）
let smartTrashPurging = false;
async function smartTrashPurgeItem(assetId){
    const projectId = smartProjectId();
    if(!assetId || !projectId || smartTrashPurging) return;
    // #347: 回收区单条彻底删除=不可逆——原生 confirm 换应用内对话框
    if(!(await window.ffDialog?.ask({
        title: tr('common.confirmTitle'),
        message: tr('smart.trashForeverConfirm'),
        confirmText: tr('smart.deleteConfirmAnyway'),
        cancelText: tr('common.cancel'),
        danger: true,
    }))) return;
    smartTrashPurging = true;
    try {
        const res = await fetch(`/api/project-library/${encodeURIComponent(projectId)}/trash/media?asset_id=${encodeURIComponent(assetId)}`, {method: 'DELETE'});
        if(!res.ok) throw new Error(tr('smart.trashPurgeFailed'));
        // #73: 条目被彻底删除后，对应的撤销令牌已失效——清掉匹配的 projectOriginalDelete
        // 令牌，避免「撤销」尝试恢复已清除的资产而报误导错误（此前令牌留在栈里）。
        removeProjectOriginalUndoTokens(assetId, '', projectId);
        toast(tr('smart.trashPurged'));
        refreshSmartProjectMediaTrashButton();
        await openSmartTrashPanel();
    } catch(err){
        toast(err?.message || tr('smart.trashPurgeFailed'));
    } finally {
        smartTrashPurging = false;
    }
}

// ── 片③：未使用媒体检测与一键清理 ─────────────────────────
const smartUnusedList = document.getElementById('smartUnusedList');
const smartUnusedCleanBtn = document.getElementById('smartUnusedCleanBtn');
const smartUnusedCloseBtn = document.getElementById('smartUnusedCloseBtn');
const assetDetectUnusedBtn = document.getElementById('assetDetectUnusedBtn');
let smartUnusedBusy = false;
if(smartUnusedCloseBtn) smartUnusedCloseBtn.onclick = closeSmartUnusedPanel;
if(smartUnusedBackdrop) smartUnusedBackdrop.addEventListener('mousedown', e => { if(e.target === smartUnusedBackdrop) closeSmartUnusedPanel(); });
if(assetDetectUnusedBtn) assetDetectUnusedBtn.onclick = () => void openSmartUnusedPanel();

function formatAssetSize(size){
    const value = Number(size || 0);
    if(!value) return '';
    if(value > 1024 * 1024) return `${(value / 1024 / 1024).toFixed(1)} MB`;
    if(value > 1024) return `${(value / 1024).toFixed(0)} KB`;
    return `${value} B`;
}
async function openSmartUnusedPanel(){
    if(!canvas || canvas.format !== 'firefly-canvas-v1') return;
    const projectId = smartProjectId();
    if(!smartUnusedBackdrop || !projectId || smartUnusedBusy) return;
    smartUnusedBusy = true;
    smartUnusedBackdrop.hidden = false;
    smartUnusedBackdrop.classList.add('open');
    if(smartUnusedList) smartUnusedList.innerHTML = `<div class="smart-trash-empty">${escapeHtml(tr('smart.unusedDetecting'))}</div>`;
    if(smartUnusedCleanBtn) smartUnusedCleanBtn.disabled = true;
    let items = [];
    try {
        const res = await fetch(`/api/project-library/${encodeURIComponent(projectId)}/media/unused`);
        if(!res.ok) throw new Error('unused status unavailable');
        const data = await res.json().catch(() => ({}));
        items = data.items || [];
    } catch(_){
        items = [];
        toast(tr('smart.unusedDetectFailed'));
    }
    if(!Array.isArray(items) || !items.length){
        if(smartUnusedList) smartUnusedList.innerHTML = `<div class="smart-trash-empty">${escapeHtml(tr('smart.unusedEmpty'))}</div>`;
    } else {
        if(smartUnusedList) smartUnusedList.innerHTML = items.map(item => {
            const assetId = String(item?.asset_id || '');
            const name = String(item?.name || assetId);
            const isVideo = String(item?.kind || '') === 'video' || String(item?.mime_type || '').startsWith('video/');
            return `<div class="smart-trash-item" data-unused-asset="${escapeHtml(assetId)}">
                ${ico(isVideo ? 'film' : 'node-image', 'smart-trash-icon')}
                <div class="smart-trash-meta">
                    <div class="smart-trash-name" title="${escapeHtml(name)}">${escapeHtml(name)}</div>
                    <div class="smart-trash-sub">${escapeHtml(formatAssetSize(item?.size))}</div>
                </div>
            </div>`;
        }).join('');
        refreshIcons();
        if(smartUnusedCleanBtn) smartUnusedCleanBtn.disabled = false;
    }
    smartUnusedBusy = false;
}
async function smartUnusedCleanAll(){
    if(smartUnusedBusy) return;
    const projectId = smartProjectId();
    const entries = smartUnusedList ? [...smartUnusedList.querySelectorAll('[data-unused-asset]')].map(el => el.dataset.unusedAsset).filter(Boolean) : [];
    if(!projectId || !entries.length) return;
    // #347: 未使用媒体清理（硬删）——原生 confirm 换应用内对话框
    if(!(await window.ffDialog?.ask({
        title: tr('common.confirmTitle'),
        message: tr('smart.unusedCleanConfirm').replace('{n}', String(entries.length)),
        confirmText: tr('smart.deleteConfirmAnyway'),
        cancelText: tr('common.cancel'),
        danger: true,
    }))) return;
    smartUnusedBusy = true;
    if(smartUnusedCleanBtn) smartUnusedCleanBtn.disabled = true;
    let okCount = 0;
    let failCount = 0;
    for(const assetId of entries){
        try {
            // #76 (C-3)：统一 helper——409 rebase 到最新画布后按新版本继续，不计成功
            const delResult = await projectCanvasRequest(`/api/project-library/${encodeURIComponent(projectId)}/media/${encodeURIComponent(assetId)}`, {
                method: 'DELETE',
                payload: () => JSON.stringify({base_revision: Number(canvas?.revision || 0)})
            });
            if(delResult.ok && delResult.data?.canvas) await adoptServerCanvas(delResult.data.canvas);
            // #60: 同 #59——409 是删除未执行，不计成功，不移除本地缓存。
            const deleted = delResult.ok || delResult.status === 404;
            if(deleted){
                okCount += 1;
                removeProjectMediaFromCache(assetId);
                // #62 B-5(L1): 同批量删除——剔除快照。
                if(stripDeletedMediaFromUndoStacks(assetId)) toast(tr('smart.toastDanglingMediaDropped'));
            } else {
                failCount += 1;
            }
        } catch(_){ failCount += 1; }
    }
    if(assetLibraryIsProject()) renderAssetLibrary();
    // #60: 删除会影响历史引用的媒体时，同步刷新历史列表与回收区入口按钮（此前不刷新，
    // 历史卡片/按钮状态滞后到下次手动打开面板）。
    renderSmartCanvasHistory();
    refreshSmartProjectMediaTrashButton();
    if(failCount > 0) toast(tr('smart.unusedCleanPartial').replace('{ok}', String(okCount)).replace('{fail}', String(failCount)));
    else toast(tr('smart.unusedCleanDone').replace('{n}', String(okCount)));
    smartUnusedBusy = false;
    await openSmartUnusedPanel();
}
if(smartUnusedCleanBtn) smartUnusedCleanBtn.onclick = () => void smartUnusedCleanAll();

function showAssetDeleteWarningDialog(assetId, references, checkFailed = false){
    return new Promise(resolve => {
        const backdrop = document.createElement('div');
        backdrop.className = 'asset-delete-warning-backdrop';
        const title = checkFailed ? tr('smart.deleteRefCheckFailedTitle') : tr('smart.deleteReferredTitle').replace('{n}', String(references.length));
        const desc = checkFailed ? tr('smart.deleteRefCheckFailedDesc') : tr('smart.deleteReferredDesc');
        backdrop.innerHTML = `
            <div class="asset-delete-warning-dialog">
                <h3>${title}</h3>
                <p>${desc}</p>
                <p>${tr('smart.deleteIrrecoverable')}</p>
                ${!checkFailed && references.length > 0 ? `
                <div class="asset-delete-warning-list">
                    ${references.map(ref => `
                        <div class="asset-delete-warning-item">
                            <span class="asset-delete-warning-label">${escapeHtml(ref.node_title || ref.node_id)}</span>
                            <button class="asset-delete-warning-jump" data-node-id="${escapeHtml(ref.node_id)}">${tr('smart.deleteJump')}</button>
                        </div>
                    `).join('')}
                </div>` : ''}
                <div class="asset-delete-warning-actions">
                    <button class="asset-delete-warning-cancel">${tr('common.cancel')}</button>
                    ${!checkFailed && references.length > 1 ? `<button class="asset-delete-warning-wide" title="${escapeHtml(tr('smart.deleteProjectWideConfirm'))}">${tr('smart.deleteProjectWideButton')}</button>` : ''}
                    <button class="asset-delete-warning-confirm">${tr('smart.deleteConfirmAnyway')}</button>
                </div>
            </div>
        `;
        document.body.appendChild(backdrop);
        
        // 绑定跳转按钮
        backdrop.querySelectorAll('[data-node-id]').forEach(btn => {
            btn.onclick = () => {
                const nodeId = btn.dataset.nodeId;
                // 跳转到指定节点
                focusAndSelectNode(nodeId);
                backdrop.remove();
                resolve(false); // 跳转后不删除
            };
        });
        
        // 绑定取消按钮
        backdrop.querySelector('.asset-delete-warning-cancel').onclick = () => {
            backdrop.remove();
            resolve(false);
        };
        
        // #70 (D4): 项目范围删原图（仅多节点引用时显示）
        const wideBtn = backdrop.querySelector('.asset-delete-warning-wide');
        if(wideBtn){
            wideBtn.onclick = async () => {
                // #70 (D4): 项目范围删原图（仅多节点引用时显示）。
                // #347: 嵌套原生 confirm 换应用内对话框（删原图+全部引用，不可逆）；
                // 取消时保留外层对话框，可继续选择
                const ok = await window.ffDialog?.ask({
                    title: tr('common.confirmTitle'),
                    message: tr('smart.deleteProjectWideConfirm'),
                    confirmText: tr('smart.deleteConfirmAnyway'),
                    cancelText: tr('common.cancel'),
                    danger: true,
                });
                if(ok){
                    backdrop.remove();
                    resolve('wide');
                }
            };
        }
        
        // 绑定确认按钮
        backdrop.querySelector('.asset-delete-warning-confirm').onclick = () => {
            backdrop.remove();
            resolve('delete');
        };
        
        // 点击背景关闭
        backdrop.onclick = (e) => {
            if(e.target === backdrop){
                backdrop.remove();
                resolve(false);
            }
        };
    });
}

function removeProjectMediaFromCache(assetId){
    if(!assetId) return;
    canvasState.projectMediaLibrary.items = (canvasState.projectMediaLibrary.items || []).filter(item => item.asset_id !== assetId);
}

// #74 (D1): 级联归档——节点/单图删除后，无其他引用的媒体移入回收区（7 天可恢复），
// 替代「留在资源库变孤儿、等用户自己去未使用面板清理」。
async function archiveProjectMediaAsset(assetId, reason){
    const projectId = canvas?.project_id || canvas?.project || canvasId;
    if(!projectId || !assetId) return {ok:false};
    const res = await fetch(`/api/project-library/${encodeURIComponent(projectId)}/media/${encodeURIComponent(assetId)}/archive`, {
        method:'POST',
        headers:{'Content-Type':'application/json'},
        body:JSON.stringify({reason: reason || 'node-delete'})
    });
    if(!res.ok) return {ok:false, status:res.status};
    return {ok:true};
}
function focusAndSelectNode(nodeId){
    // 滚动到节点并选中
    const node = (canvas?.nodes || []).find(n => n.id === nodeId);
    if(!node) return;
    // 设置选中状态（清掉多选残留，保持单节点选中语义）
    canvasState.selectedIds = [];
    canvasState.selectedId = nodeId;
    canvasState.selectedImage = {nodeId:'', index:-1};
    // 渲染并滚动到节点
    render();
    const nodeEl = document.querySelector(`[data-node-id="${nodeId}"]`);
    if(nodeEl){
        nodeEl.scrollIntoView({behavior: 'smooth', block: 'center'});
        nodeEl.classList.add('node-selected-pulse');
        setTimeout(() => nodeEl.classList.remove('node-selected-pulse'), 2000);
    }
}
async function copyProjectMediaToGlobal(item){
    const projectId = canvas?.project_id || canvas?.project || sourceProjectId || canvasId || '';
    let assetId = item?.asset_id || '';
    if(!assetId){
        const match = String(item?.url || '').match(/\/api\/project-library\/[^/]+\/media\/([^/?#]+)/);
        if(match) assetId = decodeURIComponent(match[1]);
    }
    if(!projectId || !assetId) throw new Error(tr('smart.assetAddFail'));
    const saved = await fetch(`/api/project-library/${encodeURIComponent(projectId)}/media/${encodeURIComponent(assetId)}/copy-to-global`, {method:'POST'});
    const copied = await saved.json().catch(() => ({}));
    if(!saved.ok || !copied.item) throw new Error(typeof copied.detail === 'string' ? copied.detail : tr('smart.assetAddFail'));
    const localData = await fetch('/api/local-assets').then(r => r.ok ? r.json() : {items:[], tree:null});
    setLocalAssetLibraryFromResponse(localData);
    renderAssetLibrary();
    toast(tr('smart.savedToGlobal'));
}
async function addUrlToAssetLibrary(url, name='', item=null){
    if(assetLibraryIsProject()){
        toast(tr('smart.projectMediaAutomatic'));
        return;
    }
    if(item?.asset_id || /^\/api\/project-library\/[^/]+\/media\/[^/]+/.test(String(url || ''))){
        return copyProjectMediaToGlobal({...item, url});
    }
    if(assetLibraryIsLocal()) return addUrlToLocalAssetLibrary(url, name);
    const cat = activeAssetCategory();
    if(!cat){ toast(tr('smart.assetNoFolder')); return; }
    const data = await fetch('/api/asset-library/items', {method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify({library_id:activeAssetLibraryId, category_id:cat.id, url, name})}).then(async r => {
        if(!r.ok) throw new Error((await r.json().catch(() => ({}))).detail || tr('smart.assetAddFail'));
        return r.json();
    });
    setAssetLibraryFromResponse(data);
    toast(tr('smart.assetSaved'));
}
function localAssetFolderPath(){
    const cat = activeAssetCategory();
    return cat && cat.id !== '__root__' ? (cat.id || '') : '';
}
function setLocalAssetLibraryFromResponse(data){
    localAssetLibrary = {items:Array.isArray(data.items) ? data.items : localAssetLibrary.items, tree:data.tree || localAssetLibrary.tree};
}
async function addFilesToLocalAssetLibrary(files=[]){
    const supported = [...(files || [])].filter(isSupportedUploadFile);
    if(!supported.length) return [];
    const form = new FormData();
    form.append('folder', localAssetFolderPath());
    supported.forEach(file => form.append('files', file, file.name || 'media'));
    const data = await fetch('/api/local-assets/upload', {method:'POST', body:form}).then(async r => {
        if(!r.ok) throw new Error((await r.json().catch(() => ({}))).detail || tr('smart.assetAddFail'));
        return r.json();
    });
    const localData = await fetch('/api/local-assets').then(r => r.ok ? r.json() : {items:[], tree:null});
    setLocalAssetLibraryFromResponse(localData);
    renderAssetLibrary();
    toast(trf('smart.savedLocalAssets', {n: data.files?.length || 0}));
    return data.files || [];
}
async function addLocalPathsToLocalAssetLibrary(paths=[]){
    const imported = await importSmartLocalImages(paths);
    return addUrlItemsToLocalAssetLibrary(imported.map(item => ({url:item.url, name:item.name || smartImageNameFromUrl(item.url)})));
}
async function addUrlItemsToLocalAssetLibrary(items=[]){
    const list = (items || []).filter(item => item?.url);
    if(!list.length) return [];
    const data = await fetch('/api/local-assets/import-urls', {
        method:'POST',
        headers:{'Content-Type':'application/json'},
        body:JSON.stringify({folder:localAssetFolderPath(), items:list.map(item => ({url:item.url, name:item.name || smartImageNameFromUrl(item.url)}))})
    }).then(async r => {
        if(!r.ok) throw new Error((await r.json().catch(() => ({}))).detail || tr('smart.assetAddFail'));
        return r.json();
    });
    setLocalAssetLibraryFromResponse(data);
    renderAssetLibrary();
    toast(trf('smart.savedLocalAssets', {n: data.count || 0}));
    return data.files || [];
}
async function addUrlToLocalAssetLibrary(url, name=''){
    return addUrlItemsToLocalAssetLibrary([{url, name:name || smartImageNameFromUrl(url)}]);
}
async function deleteLocalAssetFromPanel(itemId){
    const item = (activeAssetCategory()?.items || []).find(x => x.id === itemId)
        || (localAssetLibrary.items || []).find(x => x.id === itemId || x.file === itemId);
    if(!item) return;
    // #66: 本地素材删=磁盘硬删，先确认（声明不可恢复）。#347: 原生 confirm 换应用内对话框
    if(!(await window.ffDialog?.ask({
        title: tr('common.confirmTitle'),
        message: tr('smart.localAssetDeleteConfirm'),
        confirmText: tr('smart.deleteConfirmAnyway'),
        cancelText: tr('common.cancel'),
        danger: true,
    }))) return;
    try {
        const data = await fetch('/api/local-assets/delete', {
            method:'POST',
            headers:{'Content-Type':'application/json'},
            body:JSON.stringify({names:[item.file || item.id]})
        }).then(async r => {
            if(!r.ok) throw new Error((await r.json().catch(() => ({}))).detail || tr('smart.localAssetDeleteFail'));
            return r.json();
        });
        const localData = await fetch('/api/local-assets').then(r => r.ok ? r.json() : {items:[], tree:null});
        setLocalAssetLibraryFromResponse(localData);
        renderAssetLibrary();
        toast(data.deleted?.length ? tr('smart.localAssetDeleted') : tr('smart.localAssetNotFound'));
    } catch(err){
        toast(err.message || tr('smart.localAssetDeleteFail'));
    }
}
// D4 stays an explicit project-wide operation, separate from occurrence deletion.
async function deleteProjectOriginalWide(assetId, btn){
    const projectId = canvas?.project_id || canvas?.project || sourceProjectId || canvasId || '';
    if(!projectId || !assetId) return;
    if(btn){ btn.disabled = true; btn.setAttribute('aria-busy','true'); }
    try {
        // Persist local copies first so the server can remove every reference.
        if(await settleProjectCanvasBeforeOriginalMutation() !== true) throw new Error(tr('smart.projectSaveFailed'));
        if(projectId !== smartProjectId()) throw new Error(tr('smart.canvasConflict'));
        const result = await projectOriginalDeleteRequest(projectId, {assetId});
        if(!result.ok){
            toast(result.message || tr('smart.assetDeleteFail'));
            return;
        }
        if(result.data.canvas) await adoptServerCanvas(result.data.canvas);
        // Stale snapshots must not resurrect references; undo uses the server's recoverable deletion.
        removeProjectMediaFromCache(assetId);
        if(stripDeletedMediaFromUndoStacks(assetId)) toast(tr('smart.toastDanglingMediaDropped'));
        pushUndo({projectOriginalDelete:{assetId, projectId, projectWide:true}});
        renderSmartCanvasHistory();
        if(assetLibraryIsProject()) renderAssetLibrary();
        refreshSmartProjectMediaTrashButton();
        toast(tr('smart.assetDeleted'));
    } catch(err){
        toast(err?.message || tr('smart.assetDeleteFail'));
    } finally {
        if(btn){ btn.disabled = false; btn.removeAttribute('aria-busy'); }
    }
}
// #495：只识别同张数旧算法的完整宽高对，不能把手调的一条边或相邻节点当作迁移目标。
function migrateSmartBatchSizes(){
    let changed = false;
    canvasState.nodes.forEach(node => {
        if(isSmartLayoutFrame(node) || layoutFrameContainingNode(node.id)) return;
        const size = savedSmartNodeSize(node);
        if(!size) return;
        const images = node.images || [];
        const pending = Number(node.pending) > 0 || Boolean(node.queued);
        const count = isSmartGroupNode(node)
            ? smartGroupOwnedImageRefs(node).length + smartGroupCompactMembers(node).length
            : Math.max(1, Math.min(8, Number(node._batchTotal) || (pending ? Number(node.pending) : 0) || images.length));
        if(count < 2) return;
        if(!isSmartGroupNode(node) && (!isSmartImageNode(node) || !(Number(node._batchTotal) > 1 || pending || node._generationAspect))) return;
        const grid = getBatchThumbGridSize(count);
        const oldW = grid.cols * 136 + (grid.cols - 1) * 9 + 32;
        const oldGridH = grid.rows * 102 + (grid.rows - 1) * 9;
        let oldH = oldGridH + 64 + (pending ? BATCH_STATUSBAR_H : 0);
        let newH = grid.gridH + BATCH_NODE_PAD_V + (pending ? BATCH_STATUSBAR_H : 0);
        if(isSmartGroupNode(node)){
            // #547: keep saved bounds of groups that still have independent cards.
            if(smartGroupMembers(node).some(isSmartImageNode)) return;
            const refs = smartGroupOwnedImageRefs(node);
            const visibleRows = Math.min(smartGroupCompactMembers(node).length ? count : SMART_GROUP_MAX_VISIBLE_ROWS, grid.rows);
            const extra = smartGroupPendingMembersExtraHeight(node);
            oldH = 14 + 8 + mediaGroupGridHeight(refs.map(ref => ref.item), grid.cols, visibleRows, 136) + 32 + extra;
            newH = grid.boxH - grid.gridH + mediaGroupGridHeight(refs.map(ref => ref.item), grid.cols, visibleRows, BATCH_THUMB.WIDTH) + extra;
        }
        if(size.width !== oldW || size.height !== oldH) return;
        node.w = grid.boxW;
        node.h = newH;
        changed = true;
    });
    return changed;
}
let canvasRecoveryBlocked = false;

function smartRecoveryLabel(file){
    if(file === 'canvas.json') return tr('smart.recoveryCanvas');
    if(file === 'project.json') return tr('smart.recoveryProjectMeta');
    const suffix = String(file || '').replace(/^.*\.(bak(?:-\d+)?)$/, '$1');
    const index = suffix === 'bak' ? 1 : Number(suffix.replace(/^bak-/, '')) || 0;
    return `${tr('smart.recoveryBackup')} ${index}`;
}

function smartRecoveryRow(entry){
    const baseFile = String(entry.file || '').replace(/\.bak(?:-\d+)?$/, '');
    const canRestore = !entry.primary && !!entry.exists && !!entry.valid;
    const time = entry.mtime ? new Date(entry.mtime).toLocaleString() : '—';
    const size = entry.exists ? `${(Number(entry.size || 0) / 1024).toFixed(1)} KB` : '—';
    const status = !entry.exists ? tr('smart.recoveryMissing') : (entry.valid ? tr('smart.recoveryValid') : tr('smart.recoveryCorrupt'));
    const badge = entry.exists && !entry.valid ? 'bad' : 'ok';
    return `<div class="smart-recovery-row${entry.primary ? ' is-primary' : ''}${entry.exists && !entry.valid ? ' is-corrupt' : ''}">
        <div class="smart-recovery-row-main">
            <span class="smart-recovery-row-name">${escapeHtml(smartRecoveryLabel(entry.file))}</span>
            <span class="smart-recovery-row-meta">${escapeHtml(time)} · ${size}</span>
        </div>
        <div class="smart-recovery-row-side">
            <span class="smart-recovery-badge ${badge}">${escapeHtml(status)}</span>
            ${canRestore ? `<button class="smart-recovery-btn small" type="button" data-recovery-file="${escapeAttr(baseFile)}" data-recovery-backup="${escapeAttr(entry.file)}">${escapeHtml(tr('smart.recoveryRestore'))}</button>` : ''}
        </div>
    </div>`;
}

function smartRecoveryRender(){
    const list = document.getElementById('smartRecoveryList');
    if(!list) return;
    const entries = Array.isArray(window.__smartRecoveryEntries) ? window.__smartRecoveryEntries : [];
    if(!entries.length){
        list.innerHTML = `<div class="smart-recovery-empty">${escapeHtml(tr('smart.recoveryNone'))}</div><div class="smart-recovery-status" role="status"></div>`;
        return;
    }
    list.innerHTML = entries.map(smartRecoveryRow).join('') + '<div class="smart-recovery-status" role="status"></div>';
    list.querySelectorAll('[data-recovery-file]').forEach(btn => {
        btn.addEventListener('click', () => void smartRecoveryRestore(btn.dataset.recoveryFile, btn.dataset.recoveryBackup));
    });
}

function smartRecoveryStatus(text){
    const list = document.getElementById('smartRecoveryList');
    const line = list && list.querySelector('.smart-recovery-status');
    if(line) line.textContent = text || '';
}

async function smartRecoveryRestore(file, backup){
    smartRecoveryStatus('');
    try {
        const res = await fetch(`/api/canvases/${encodeURIComponent(canvasId)}/recovery/restore`, {
            method: 'POST',
            headers: {'Content-Type': 'application/json'},
            body: JSON.stringify({file, backup}),
        });
        const data = await res.json().catch(() => ({}));
        if(!res.ok){
            smartRecoveryStatus(String(data.detail || res.status));
            return;
        }
        smartRecoveryStatus(tr('smart.recoveryRestored'));
        setTimeout(() => location.reload(), 600);
    } catch(error){
        smartRecoveryStatus(String(error));
    }
}

async function openCanvasRecoveryWizard(recovery){
    canvasRecoveryBlocked = true;
    window.__smartRecoveryEntries = [];
    const modal = document.getElementById('smartRecoveryModal');
    if(modal) modal.classList.add('open');
    const hint = document.getElementById('smartRecoveryHint');
    if(hint){
        hint.textContent = recovery && recovery.restored_from
            ? tr('smart.recoveryAutoRecovered').replace('{backup}', smartRecoveryLabel(recovery.restored_from))
            : tr('smart.recoveryHint');
    }
    const retry = document.getElementById('smartRecoveryRetry');
    if(retry && !retry.dataset.bound){
        retry.dataset.bound = '1';
        retry.addEventListener('click', () => void retryCanvasRecovery());
    }
    smartRecoveryStatus(tr('smart.recoveryLoading'));
    smartRecoveryRender();
    try {
        const res = await fetch(`/api/canvases/${encodeURIComponent(canvasId)}/recovery/backups`);
        if(res.ok){
            const data = await res.json();
            window.__smartRecoveryEntries = Array.isArray(data.backups) ? data.backups : [];
        }
    } catch(error) { /* #348: 旧格式画布没有备份列表（或请求失败）：列表保持为空，不阻断恢复向导 */ }
    smartRecoveryRender();
}

async function retryCanvasRecovery(){
    const modal = document.getElementById('smartRecoveryModal');
    if(modal) modal.classList.remove('open');
    canvasRecoveryBlocked = false;
    const loaded = await loadCanvas();
    if(loaded){
        syncApiKindToggleVisibility();
        render();
        if(window.parent === window || !window.parent){
            requestAnimationFrame(() => smartAgentViewport.ready());
        }
    }
}

async function loadCanvas(){
    if(!canvasId) return true;
    try {
        const res = await fetch(`/api/canvases/${encodeURIComponent(canvasId)}`);
        if(!res.ok){
            // issue #94（ADR 0018）：文件损坏时不静默进空画布，否则自动保存会覆盖损坏文件。
            void openCanvasRecoveryWizard();
            return false;
        }
        const data = await res.json();
        if(data.canvas && data.canvas._recovery){
            // issue #94（ADR 0018）：后端自动回退到了备份副本，必须让用户显式确认恢复目标。
            void openCanvasRecoveryWizard(data.canvas._recovery);
            return false;
        }
        canvas = data.canvas;
        const loadedServerCanvas = smartCanvasDataClone(canvas);
        conversationCanvasLastAcceptedRevision = Number(canvas?.revision || 0);
        persistedCoreSnapshot = canvas.format === 'firefly-canvas-v1'
            ? projectCanvasSnapshot(canvasForStorage({preserveLegacyDockCollapsed:true})) : null;
        if(canvas.format === 'firefly-canvas-v1'){
            const backLabel = document.querySelector('.smart-back span');
            if(backLabel) backLabel.textContent = tr('smart.backToProjects');
            setProjectSaveState('saved', tr('smart.projectSaved'));
        }
        canvasUsesConnections = Object.prototype.hasOwnProperty.call(canvas || {}, 'connections');
        document.title = `${tr('common.productName')} · ${setSmartTitleText(canvas.title)}`;
        canvasState.nodes = (Array.isArray(canvas.nodes) ? canvas.nodes : []).map(hydrateProjectMediaReferences).map(normalizeLegacySmartNode).filter(Boolean);
        canvas.history = sortSmartHistoryLogs(hydrateProjectMediaReferences(canvas.history || []));
        migrateSmartBatchSizes();
        canvas.connections = Array.isArray(canvas.connections) ? canvas.connections : [];
        canvasState.nodes.forEach(n => {
            const pendingTasks = smartPendingTasks(n);
            if(pendingTasks.length){
                n.pending = Math.max(pendingTasks.length, Number(n.pending || 0) || pendingTasks.length);
                n.running = false;
                ensureSmartPendingHistoryLogs(n, pendingTasks);
            } else if(smartNodeHasDisplayResult(n)){
                markSmartNodeComplete(n, {hideTimer:true});
            } else if(n.pending || n.queued){
                clearSmartNodeBusyState(n);
            }
        });
        const cleanedCompletedState = clearCompletedNodeBusyStates();
        const recoveredLoopOutputs = recoverStuckLoopOutputsFromHistory();
        const hiddenCompletedTimers = hideCompletedRunTimers();
        const cleanedDetachedInputs = cleanupDetachedRunInputRefs();
        canvas.nodes = canvasState.nodes;
        rebuildMarkedAssetIdsFromNodes();
        updateSmartMarkedBadge(); // 刷新后角标立即可见（badge 不再等面板打开才同步）
        if(isProjectCanvasData(canvas)){
            // Core project files never carry UI state. Keep the per-project
            // viewport in browser-local storage instead.
            viewport = loadProjectViewport(canvasId);
        } else {
            // Classic canvases retain their historical viewport/settings fields.
            viewport = {...viewport, ...(canvas.viewport || {})};
            viewport.scale = safeScale(viewport.scale);
            if(canvas.settings) settings = {...settings, ...canvas.settings};
        }
        normalizeSmartVideoModeSettings(settings, true);
        canvasState.nodes.forEach(node => {
            // #465：生图节点只在使用时解析旧设置，打开画布不能把默认值写回节点。
            if(node.runSettings && !hasApiImageRunSettings(node)){
                node.runSettings.engine = normalizeSmartOnlineEngine(node.runSettings.engine);
                normalizeSmartVideoModeSettings(node.runSettings, true);
            }
        });
        loadRecentSmartSettings();
        applyRecentSmartSettingsForCurrentMode();
        canvasDefaultSmartSettings = cloneSmartSettings(settings);
        updateProviderModels();
        refreshPersistedDurableSnapshot(canvasForStorage());
        // Classic canvases have no persistedCoreSnapshot. Establish their
        // untouched server anchor now, not lazily after the first local edit.
        smartCanvasPendingState.current = null;
        advanceSmartCanvasShadow(loadedServerCanvas);
        settleSmartCanvasPendingView();
        applyViewport();
        render();
        frameSmartCanvasContentIfNeeded();
        requestAnimationFrame(() => {
            const subject = selectedNode();
            if(subject && composer && getComputedStyle(composer).display !== 'none'){
                positionComposerForNode(subject);
            }
        });
        if(cleanedDetachedInputs || recoveredLoopOutputs) scheduleSave();
        resumeConversationTasks();
        resumeSmartPendingTasks();
        // #197: replay gate requests whose persisted "not-yet-sent" mark survived the
        // reload (clear-on-send: the mark is removed from disk only after the fetch
        // fires; an absent mark means already sent — the gate's own recovery path picks
        // it up, so no duplicate request is ever re-sent).
        void resumeSmartPendingActionResumes(canvasState.nodes);
        startCanvasMetaPoll();
        // Mark the canvas as authoritatively loaded. From this point on an empty
        // local node set is treated as a deliberate user action and autosave may
        // commit it (with force_empty) instead of being treated as a load failure.
        canvasLoadReady = true;
        // #251：画布加载完成后恢复跨刷新的 undo/redo 栈（ops.db undo_snapshots 租户；
        // 逻辑全在 canvas-undo.js，这里只接线；fire-and-forget，不阻塞渲染）。
        void restorePersistedUndoStack();
        // #272：画布加载完成后恢复画布批注（ops.db anno_* 租户；逻辑在 canvas-annotations.js；fire-and-forget）
        void restorePersistedAnnotations();
        // #262 全局任务总控台 reveal：URL focus_node 定位产物节点（自全局设置页跳转）。
        const revealNodeId = params.get('focus_node') || '';
        if(revealNodeId && canvasState.nodes.some(node => node.id === revealNodeId)){
            requestAnimationFrame(() => focusRevealNode(revealNodeId));
        }
        return true;
    } catch(e) {
        toast(tr('smart.toastCanvasFail'));
        void openCanvasRecoveryWizard();
        return false;
    }
}
async function loadAutosavePreferences(){
    try {
        await window.FireflyGlobalPreferences?.load?.();
    } catch(error) {
        // #348: 后台加载自动保存偏好；失败时 FireflyGlobalPreferences.load 内部已 console.warn，这里仅防御。
        console.warn('[smart-canvas] 加载自动保存偏好失败', error);
    }
}
async function refreshAutosavePreferences(preferences=null){
    try {
        let next = preferences;
        if(!next){
            const response = await fetch('/api/global-settings/preferences', {cache:'no-store'});
            if(!response.ok) return false;
            next = (await response.json()).preferences || {};
        }
        return true;
    } catch(error) {
        return false;
    }
}
function durableSnapshotForCanvas(sourceCanvas=canvas){
    const helper = window.FireflyProjectCanvasMutations?.durableSnapshotFromCanvas;
    return helper ? helper(sourceCanvas) : null;
}
function refreshPersistedDurableSnapshot(sourceCanvas=canvas){
    persistedDurableSnapshot = sourceCanvas?.format === 'firefly-canvas-v1'
        ? durableSnapshotForCanvas(sourceCanvas)
        : null;
}
function hasDurableCanvasChanges(){
    if(canvas?.format !== 'firefly-canvas-v1') return true;
    if(!persistedDurableSnapshot) return true;
    const current = durableSnapshotForCanvas(canvasForStorage());
    return JSON.stringify(current) !== JSON.stringify(persistedDurableSnapshot);
}
function scheduleStateSave(){
    // 运行/排队/轮询等临时状态只在确实伴随持久内容变化时加入自动保存，
    // 不会因为计时器刷新或任务状态广播单独启动新的 20 分钟窗口。
    if(hasDurableCanvasChanges()) markContentDirty();
}
function markAutosaveSaved(){
    contentDirty = false;
    clearTimeout(debouncedSaveTimer);
    debouncedSaveTimer = null;
    if(canvas?.format === 'firefly-canvas-v1' && !persistedDurableSnapshot) refreshPersistedDurableSnapshot(canvasForStorage());
    setProjectSaveState('saved', tr('smart.projectSaved'));
    // #189: a settled canvas save is the moment a pending generation request may be replayed.
    // Only requests whose pre-generation flush failed (keys in smartPendingPersistenceKeys)
    // are replayed; the normal path self-registers, so this is a no-op there. The
    // server-side idempotency key keeps any race with the normal path single-task.
    if(canvas?.format === 'firefly-canvas-v1') resumeSmartPersistencePendingTasks(canvasState.nodes);
    // Replay saved action gates too. Conversation's original outbox survives POST
    // until server registration; other kinds retain their clear-on-send protocol.
    // The dispatcher claims before awaiting, including normal conversation sends.
    if(canvas?.format === 'firefly-canvas-v1') void resumeSmartPendingActionResumes(canvasState.nodes);
    // #217: 孤儿媒体归档的唯一触发点——删除已随保存持久落盘，服务端 canvas 不再
    // 引用被删资产，此刻归档不会 409（旧实现是独立的 2.5s 计时器，早于 3s 保存
    // 防抖触发 → 409 被吞 → 回收区无条目）。
    flushPendingMediaArchives();
}
// Pending-action wiring through registered hooks (no new tasks-module dependency
// on smart-canvas.js). Conversation verifies its original durable outbox; the
// remaining kinds keep #197 clear-on-send below.
// Persister: commits "this entry is no longer pending" to disk BEFORE the corresponding
// fetch fires (node field cleared + settled non-automated save). Returns true only when
// the cleared state has landed; on failure the in-memory removal is rolled back so a
// later autosave can never flush a clear we cannot prove landed, and the caller keeps
// the entry (retry on the next save settle) — a request is never sent without its mark
// being cleared first. The dispatcher runs from markAutosaveSaved, which fires while the
// triggering save still holds canvasSyncInFlight=true; saveCanvas() in that window dies
// at the in-flight guard before reaching the server, so we wait for the flag to clear
// (the triggering save's finally clears it right after the hook returns).
registerSmartPendingActionPersister(async (entry) => {
    if(entry.kind === 'conversation') return prepareConversationAction(entry);
    const node = (canvasState.nodes || []).find(n => n && n.id === entry.nodeId);
    if(!node) return false;
    const list = Array.isArray(node.pendingActionResumes) ? node.pendingActionResumes : [];
    const record = list.find(rec => rec?.actionId === entry.actionId);
    if(!record){
        // An earlier attempt already removed the mark in memory (its save died or is
        // still pending). Re-add it so no later autosave can flush an unproven clear;
        // the next dispatch pass retries the whole clear.
        node.pendingActionResumes = [...list, {actionId:entry.actionId, kind:entry.kind, payload:entry.payload, enqueuedAt:entry.createdAt}];
        return false;
    }
    node.pendingActionResumes = list.filter(rec => rec?.actionId !== entry.actionId);
    let waitedMs = 0;
    while(canvasSyncInFlight && waitedMs < 5000){
        await new Promise(resolve => setTimeout(resolve, 50));
        waitedMs += 50;
    }
    if(canvasSyncInFlight){
        // A different save is still in flight — restore the mark and retry later.
        if(!node.pendingActionResumes.some(rec => rec?.actionId === entry.actionId)) node.pendingActionResumes.push(record);
        scheduleSave();
        return false;
    }
    let saved = false;
    try { saved = (await saveCanvas({automatic:false})) === true; } catch(error) { saved = false; }
    if(!saved){
        // The removal never landed: roll it back in memory (the server snapshot still
        // holds the mark, so the re-added record produces no duplicate mutation) and
        // keep the entry pending for the next save settle.
        if(!node.pendingActionResumes.some(rec => rec?.actionId === entry.actionId)) node.pendingActionResumes.push(record);
        scheduleSave();
        return false;
    }
    return true;
});
// Legacy outboxes may reconcile a server receipt, but may no longer submit a request.
registerSmartPendingActionRebuilder('conversation', () => () => {});
registerSmartPendingActionRebuilder('photoshop', (entry, live) => (target) => psSendRoundTrip(target, (entry.payload || {}).assetId, (entry.payload || {}).projectId));
registerSmartPendingActionRebuilder('local-edit', (entry, live) => (target) => submitLocalEditRequest(target, entry.payload?.originalAssetId));
function applyApiVideoGenerationResult(node, videoResult, prompt, pendingHistoryId=''){
    const taskIds = (Array.isArray(videoResult?.taskIds) ? videoResult.taskIds : []).filter(Boolean);
    if(!taskIds.length) throw new Error(tr('smart.errRunFailed'));
    const newTasks = taskIds.map((taskId, index) => ({taskId, kind:'video', count:videoResult.count || 1, providerId:videoResult.providerId, model:videoResult.model, pendingHistoryId:index === 0 ? pendingHistoryId : ''}));
    node.pendingTasks = [...smartPendingTasks(node).filter(task => !taskIds.includes(task.taskId)), ...newTasks];
    ensureSmartPendingHistoryLogs(node, newTasks, {prompt, kind:'video'});
    node.pending = Math.max(node.pendingTasks.length, node.pendingTasks.reduce((total, task) => total + Math.max(1, Number(task.count || 1)), 0));
    node.runTimerHidden = false;
    node.running = false;
    render();
    return taskIds;
}
async function resumeSavedProjectVideo(node, payload, options={}){
    const projectId = payload.projectId || canvasId;
    const current = () => canvasId === projectId && canvasState.nodes.some(item => item.id === node.id);
    if(!current()) return false;
    const key = JSON.stringify([projectId, node.id]);
    resumeSavedProjectVideo.inFlight ??= new Set();
    if(resumeSavedProjectVideo.inFlight.has(key)) return false;
    resumeSavedProjectVideo.inFlight.add(key);
    const confirmCharge = async receipt => current() && await askProjectVideoCharge(node.id, receipt) && current();
    try {
        const result = await runApiVideoGeneration(payload.prompt, payload.refs, payload.runSettings, liveNode(node), {
            run_id:payload.run_id, idempotency_key:payload.idempotency_key, confirmCharge, ...options
        });
        if(!current()) return false;
        if(['succeeded', 'failed', 'cancelled'].includes(result.status)){
            await mergeReloadCanvasNow(projectId);
            return true;
        }
        const freshNode = liveNode(node);
        const taskIds = applyApiVideoGenerationResult(freshNode, result, payload.prompt);
        if(!await acceptProjectGenerationRegistration(result)) await mergeReloadCanvasNow(projectId);
        if(current()) void resumeSmartPendingNode(liveNode(node), {taskIds}).catch(error => {
            // #348: The registered task remains in history and can resume after reload.
            console.warn('[smart-canvas] 视频状态查询失败', error);
        });
        return true;
    } catch(error){
        if(!error?.smartVideoNotSubmitted && !error?.smartSavePendingResume && options.replaying) throw error;
        if(current() && !error?.smartSavePendingResume && error?.message) toast(error.message.slice(0, 160));
        return false;
    } finally {
        resumeSavedProjectVideo.inFlight.delete(key);
    }
}
registerSmartPendingActionRebuilder('video', entry => target => resumeSavedProjectVideo(target, {
    ...entry.payload,
    idempotency_key:entry.payload?.idempotency_key || `video:${entry.actionId}`,
    run_id:entry.payload?.run_id || entry.actionId
}, {replaying:true}));
// #377：项目在另一个标签页被删了，这个页面还在按防抖/周期往一个不存在的 project_id 打 PATCH——
// 旧 access 日志里这样刷了 15,183 次 404（三个项目各约 5,000 次）。收到一次 404 就认了：
// 项目没了，停掉自动保存（当前画布留在内存里不静默丢），并给用户导出与返回的出口。
let canvasProjectGone = false;
function canvasProjectDeleted(){ return canvasProjectGone; }
function markCanvasProjectGone(){
    if(canvasProjectGone) return false;
    canvasProjectGone = true;
    smartAgentViewport.destroy();
    clearTimeout(debouncedSaveTimer);
    debouncedSaveTimer = null;
    contentDirty = false;
    setProjectSaveState('error', tr('smart.projectGoneState'));
    showCanvasGoneNotice();
    return true;
}
function exportCanvasProjectSnapshot(){
    // 另存：把当前画布（含未落库的本地修改）导成 JSON 文件，不依赖服务端。
    const storageCanvas = canvasForStorage();
    const blob = new Blob([JSON.stringify(storageCanvas, null, 2)], {type:'application/json'});
    const title = String(storageCanvas.title || tr('smart.title')).replace(/[\\/:*?"<>|]+/g, '_');
    canvasSaveBlobAsFile(blob, `${title}.json`);
    toast(tr('smart.projectGoneExported'));
}
function showCanvasGoneNotice(){
    if(document.getElementById('canvasGoneNotice')) return;
    const banner = document.createElement('div');
    banner.id = 'canvasGoneNotice';
    banner.className = 'canvas-gone-notice';
    banner.setAttribute('role', 'alert');
    const text = document.createElement('span');
    text.className = 'canvas-gone-notice-text';
    text.textContent = tr('smart.projectGoneNotice');
    const exportButton = document.createElement('button');
    exportButton.type = 'button';
    exportButton.className = 'canvas-gone-notice-button';
    exportButton.textContent = tr('smart.projectGoneExport');
    exportButton.addEventListener('click', exportCanvasProjectSnapshot);
    const backButton = document.createElement('button');
    backButton.type = 'button';
    backButton.className = 'canvas-gone-notice-button canvas-gone-notice-secondary';
    backButton.textContent = tr('smart.projectGoneBack');
    backButton.addEventListener('click', () => { window.location.href = '/'; });
    banner.append(text, exportButton, backButton);
    document.body.appendChild(banner);
}
function markContentDirty(){
    if(canvas?.format !== 'firefly-canvas-v1') return;
    if(canvasProjectGone) return;  // #377：项目已经没了，不再排新的自动保存
    contentDirty = true;
    scheduleDebouncedSave();
    if(canvas?.format === 'firefly-canvas-v1') setProjectSaveState('dirty', tr('smart.projectDirty'));
}
function scheduleDebouncedSave(){
    // Content mutations are also flushed after a short quiet period, so an
    // active user never waits the full autosave interval before data lands
    // on disk. A burst keeps resetting the timer, coalescing into one save.
    clearTimeout(debouncedSaveTimer);
    debouncedSaveTimer = setTimeout(() => {
        debouncedSaveTimer = null;
        if(!contentDirty) return;
        saveCanvas({automatic:true});
    }, DEBOUNCED_SAVE_MS);
}
function scheduleSave(options={}){
    finalizePendingCanvasUndo();
    observeSmartCanvasPending();
    // Content mutations start a coalescing window; later mutations keep its
    // due time so a burst can result in at most one automatic save per interval.
    if(options?.state){
        scheduleStateSave();
        return;
    }
    markContentDirty();
}
function setProjectSaveState(state, text){
    const indicator = document.getElementById('projectSaveState');
    if(!indicator) return;
    indicator.hidden = canvas?.format !== 'firefly-canvas-v1';
    indicator.dataset.state = state;
    indicator.textContent = text;
    if(state !== 'partial') indicator.removeAttribute?.('title');
    if(smartSaveButton){
        smartSaveButton.dataset.state = state;
        smartSaveButton.disabled = smartSaveButton.dataset.busy === '1' || state === 'saving';
    }
}
function newUnsavedProjectMedia(){
    if(canvas?.format !== 'firefly-canvas-v1' || !canvasLoadReady) return [];
    const shadow = smartCanvasPendingState().server;
    const current = canvasForStorage({source:{...canvas, nodes:canvasState.nodes}});
    const projectId = canvas.project_id || canvas.project || canvasId;
    const prefix = `/api/project-library/${encodeURIComponent(projectId)}/media/`;
    function collect(value, counts, media=false){
        if(Array.isArray(value)){
            value.forEach(item => collect(item, counts, media));
            return;
        }
        if(!value || value.asset_id) return;
        const source = media && mediaReferenceSource(value);
        if(source){
            let persisted = false;
            try {
                const url = new URL(source, location.origin);
                persisted = url.origin === location.origin && url.pathname.startsWith(prefix) && url.pathname.length > prefix.length;
            } catch(_error) { /* An unrecognized locator is not evidence of ownership. */ }
            if(!persisted) counts.set(source, (counts.get(source) || 0) + 1);
        } else if(typeof value === 'object'){
            for(const [key, nested] of Object.entries(value)) collect(nested, counts, PROJECT_MEDIA_FIELDS.has(key.toLowerCase()));
        }
    }
    const pending = [];
    for(const field of ['nodes','connections','history']){
        const old = new Map((shadow[field] || []).map((row,index) => [row.id || index,row]));
        (current[field] || []).forEach((row,index) => {
            const prior = new Map(), next = new Map();
            collect(old.get(row.id || index), prior);
            collect(row, next);
            for(const [source,count] of next){
                for(let n = prior.get(source) || 0; n < count; n++){
                    pending.push(JSON.stringify([field, row.id || index, source, n]));
                }
            }
        });
    }
    return pending;
}
function requestProjectMediaRetry(state){
    for(const attempt of state.mediaAttempts?.values() || []){
        if(Number.isFinite(attempt.due)) attempt.due = 0;
    }
}
async function manualSaveCanvas(){
    if(!canvas || canvas.format !== 'firefly-canvas-v1' || !canvasId) return true;
    if(smartSaveButton?.dataset.busy === '1') return false;
    if(smartSaveButton){
        smartSaveButton.dataset.busy = '1';
        smartSaveButton.setAttribute('aria-busy', 'true');
        smartSaveButton.disabled = true;
    }
    try {
        const saved = await saveProjectCanvasUntilSettled({retryMedia:true, allowPartial:true});
        const failures = [...(smartCanvasPendingState().mediaFailures?.values() || [])].flat().length;
        if(saved && failures) toast(tr('smart.projectPartialSaveNotice').replace('{count}', String(failures)));
        else if(saved) toast(tr('smart.projectSaved'));
        return saved === true;
    } catch(error){
        toast(error?.message || tr('smart.projectSaveFailed'));
        return false;
    } finally {
        if(smartSaveButton){
            delete smartSaveButton.dataset.busy;
            smartSaveButton.removeAttribute('aria-busy');
            smartSaveButton.disabled = document.getElementById('projectSaveState')?.dataset.state === 'saving';
        }
    }
}
async function saveProjectCanvasUntilSettled({maxAttempts=4, retryMedia=false, allowPartial=false}={}){
    if(canvas?.format !== 'firefly-canvas-v1') return true;
    const projectId = canvasId;
    for(let attempt = 0; attempt < maxAttempts; attempt++){
        clearTimeout(debouncedSaveTimer);
        debouncedSaveTimer = null;
        while(canvasSyncInFlight) await new Promise(resolve => setTimeout(resolve, 50));
        if(canvasId !== projectId) return false;
        if(retryMedia && attempt === 0) requestProjectMediaRetry(smartCanvasPendingState());
        const saved = await saveCanvas({automatic:false, allowPartial});
        if(canvasId !== projectId) return false;
        if(smartCanvasPendingState().mediaFailures?.size && !contentDirty) return allowPartial && saved === true;
        // #190：这里原先写 `if(saved !== true) return false;`，第一次失败就退出，
        // maxAttempts 完全无效。saveCanvas 返回 false/undefined 的原因大多是可重试的
        // （冲突、并发保存 in-flight、后台保存超时），内层 mutation 层的重试预算耗尽后
        // 外层应该重新发一批，而不是直接告诉调用方「保存失败」。
        // 终态（未加载 / 无 canvasId）重试几次后仍返回 false，只是慢一点，不会误报成功。
        if(saved === true && !hasDurableCanvasChanges()) return true;
    }
    return false;
}
// #392: runtime-only local intent. Observe adjacent durable views, not merely
// differences from the server shadow: undo-to-null/false during a save is a
// new compensating intent even if it equals the previous server value.
function smartCanvasResponseIsStale(server){
    if(isProjectCanvasData(canvas)) return Number(server?.revision || 0) < Number(canvas?.revision || 0);
    return Number(server?.updated_at || 0) < Number(canvas?.updated_at || 0);
}
function smartCanvasPendingData(source){
    const clean = mediaReferencesForStorage(source || {});
    const snapshot = projectCanvasMutationClient().durableSnapshotFromCanvas(clean);
    const result = {
        nodes:Object.values(snapshot.nodes).map(value => JSON.parse(value)),
        connections:Object.values(snapshot.edges).map(value => JSON.parse(value)),
        ...JSON.parse(snapshot.meta),
    };
    if(!isProjectCanvasData(source)){
        result.settings = clean.settings || {};
        result.viewport = clean.viewport || {x:0,y:0,scale:1};
    }
    return result;
}
function smartCanvasPendingState(){
    const key = `${canvasId}\n${canvas?.project_id || canvas?.project || ''}`;
    let state = smartCanvasPendingState.current;
    if(!state || state.key !== key){
        const snapshot = persistedCoreSnapshot;
        const server = snapshot ? {
            ...canvas,
            nodes:Object.values(snapshot.nodes || {}).map(value => JSON.parse(value)),
            connections:Object.values(snapshot.edges || {}).map(value => JSON.parse(value)),
            ...JSON.parse(snapshot.meta || '{}'),
        } : canvas;
        state = {key, server:smartCanvasDataClone(mediaReferencesForStorage(server)), journal:createSmartCanvasPendingJournal({mergeValue:projectCanvasMutationClient().mergeCanvasValue}), observed:smartCanvasPendingData(server)};
        smartCanvasPendingState.current = state;
        smartCanvasServerShadow = state.server;
    }
    return state;
}
function observeSmartCanvasPending(){
    if(!canvas) return;
    canvas.nodes = canvasState.nodes;
    const state = smartCanvasPendingState();
    const current = smartCanvasPendingData(canvasForStorage());
    state.journal.record(state.observed, current);
    state.observed = current;
}
function replaySmartCanvasPending(){
    const state = smartCanvasPendingState();
    const result = state.journal.replay(canvas);
    state.conflicts = result.conflicts;
    // Deltas use storage-form asset references. Hydrate only the replayed UI
    // view, never the authoritative server anchor or the next storage payload.
    // An edge's asset_id is a selection, not a media item to hydrate.
    const {connections, ...content} = result.canvas;
    canvas = {...hydrateProjectMediaReferences(content), connections:(connections || []).map(edge => isManagedAgentReference(edge) ? edge : hydrateProjectMediaReferences(edge))};
    canvasState.nodes = canvas.nodes;
    if(result.conflicts.length) toast(result.conflicts[0].message);
    return result;
}
function settleSmartCanvasPendingView(){
    smartCanvasPendingState().observed = smartCanvasPendingData(canvasForStorage());
}
function advanceSmartCanvasShadow(serverCanvas){
    const server = mediaReferencesForStorage(serverCanvas);
    smartCanvasPendingState().server = smartCanvasDataClone(server);
    smartCanvasServerShadow = smartCanvasPendingState().server;
    if(isProjectCanvasData(server)){
        persistedCoreSnapshot = projectCanvasSnapshot(server);
        persistedDurableSnapshot = durableSnapshotForCanvas(server);
    }
}
function projectCanvasMutationClient(){
    const client = window.FireflyProjectCanvasMutations;
    if(!client?.snapshotFromCanvas || !client?.mutationsFromCanvas) throw new Error(tr('smart.incrementalModuleMissing'));
    return client;
}
function projectCanvasSnapshot(storageCanvas){
    return projectCanvasMutationClient().snapshotFromCanvas(storageCanvas);
}
function buildCoreMutations(storageCanvas, previousSnapshot=persistedCoreSnapshot){
    return projectCanvasMutationClient().mutationsFromCanvas(storageCanvas, previousSnapshot);
}
function freezeSmartCanvasSave(storageCanvas){
    finalizePendingCanvasUndo();
    observeSmartCanvasPending();
    const state = smartCanvasPendingState();
    if(state.conflicts?.length){
        const error = new Error(state.conflicts[0].message);
        error.name = 'CanvasCollectionConflict';
        throw error;
    }
    return {state, checkpoint:state.journal.checkpoint(), baseline:smartCanvasDataClone(persistedCoreSnapshot),
        server:smartCanvasDataClone(state.server), revision:Number(storageCanvas.revision || 0)};
}
function acceptSmartCanvasSave(batch, serverCanvas, deferred, excelMediaOnly=false){
    observeSmartCanvasPending();
    const hasLateChanges = batch.state.journal.entries().some(entry => entry.seq > batch.checkpoint.seq);
    // No acknowledgement on ambiguous media identity. The caller retries with
    // the same intent; even a server-accepted batch must not erase live edits.
    batch.state.journal.acknowledge(batch.checkpoint, deferred);
    batch.state.excelMediaDeferredSeq = excelMediaOnly ? batch.checkpoint.seq : null;
    // A newer response may already have arrived while this request was in
    // flight. Remove the acknowledged overlay against that pure shadow, not
    // against a stale ack which the revision guard would simply ignore.
    applyMergedServerCanvas(smartCanvasResponseIsStale(serverCanvas) ? batch.state.server : serverCanvas);
    return hasLateChanges || (!deferred?.changes.length && batch.state.journal.hasPending());
}
function reconcileSmartCanvasSaveMedia(batch, frozen, imported){
    syncLiveProjectMediaReferences(frozen, imported);
    batch.state.journal.rewriteDeltas(delta => reconcileCanvasDeltaMediaReferences(delta, frozen, imported), {afterSeq:batch.checkpoint.seq});
    finalizePendingCanvasUndo({materializedMedia:{frozen, imported}});
    settleSmartCanvasPendingView();
}
function startProjectMediaSaveAttempt(state, key, attempt){
    const waiting = tr('smart.mediaArchiveStillPending');
    attempt.reason ||= waiting;
    // A save only waits briefly for its projection. The import owns the receipt
    // and wakes the canvas on an outcome, not when a caller stops waiting.
    attempt.pending = importProjectMediaReference(attempt.item, attempt, null).then(imported => {
        attempt.imported = imported;
        attempt.changed ||= Boolean(imported) || attempt.reason !== waiting;
        attempt.count = 0;
        attempt.reason = waiting;
        attempt.due = imported ? Infinity : Date.now() + 4000;
    }, error => {
        attempt.changed = true;
        attempt.count = Math.min(7, attempt.count + 1);
        attempt.reason = String(error?.message || tr('smart.mediaArchiveFailed'));
        attempt.due = error?.permanent ? Infinity : Date.now() + Math.min(60000, 1000 * 2 ** (attempt.count - 1));
    }).finally(() => {
        delete attempt.pending;
        if(smartCanvasPendingState.current === state && state.mediaAttempts.get(key) === attempt){
            scheduleProjectMediaRetry(state);
        }
    });
    return attempt.pending;
}
async function projectMediaSaveProjection(storageCanvas, state, server){
    const attempts = state.mediaAttempts ??= new Map();
    const failures = new Map();
    const used = new Set();
    const operations = new Map();
    // A long queue of broken entries cannot consume one full timeout per entry before an unrelated PATCH.
    const batchDeadline = Date.now() + 1500;
    const resolve = async (item, issues) => {
        const source = mediaReferenceSource(item);
        if(!source || item.asset_id) return importProjectMediaReference(item);
        const key = JSON.stringify([mediaKindForItem(item), source]);
        used.add(key);
        let operation = operations.get(key);
        if(!operation){
            let attempt = attempts.get(key);
            if(!attempt){ attempts.set(key, attempt = {count:0, due:0, reason:''}); }
            operation = (async () => {
                attempt.item = item;
                const pending = attempt.pending || (!attempt.imported && attempt.due <= Date.now()
                    ? startProjectMediaSaveAttempt(state, key, attempt) : null);
                if(pending){
                    let timer;
                    try {
                        await Promise.race([pending, new Promise(resolve => {
                            timer = setTimeout(resolve, Math.max(1, batchDeadline - Date.now()));
                        })]);
                    } finally {
                        clearTimeout(timer);
                    }
                }
                attempt.changed = false;
                if(attempt.imported) attempts.delete(key);
                return attempt.imported || null;
            })();
            operations.set(key, operation);
        }
        const imported = await operation;
        if(imported) return mediaReferencesForStorage({...item, asset_id:imported.asset_id,
            name:item.name || imported.name, mime_type:item.mime_type || imported.mime_type});
        issues.push(attempts.get(key)?.reason || tr('smart.mediaArchiveFailed'));
        return null;
    };
    const record = async (entry, kind, index) => {
        const issues = [];
        const value = await materializeProjectMediaReferences(entry, item => resolve(item, issues));
        if(issues.length) failures.set(`${kind}:${entry?.id || index}`, issues);
        return {entry, value, blocked:issues.length > 0};
    };
    const groups = ['nodes','connections','history'];
    const collected = await Promise.all(groups.map(kind => Promise.all((storageCanvas[kind] || []).map((entry,index) => record(entry, kind, index)))));
    const [nodes, edges, history] = collected;
    for(const [key,attempt] of attempts) if(!used.has(key) && !attempt.generationWaiters) attempts.delete(key);
    state.mediaFailures = failures;
    const desired = {...storageCanvas};
    groups.forEach((kind, index) => { desired[kind] = collected[index].map(({value}) => value); });
    const safe = {...desired};
    const previousNodes = new Map((server.nodes || []).map(node => [node.id,node]));
    const omitted = new Set(nodes.filter(row => row.blocked && !previousNodes.has(row.entry.id)).map(row => row.entry.id));
    // A group cannot keep a newly-created member which was held out of the PATCH.
    let added;
    do {
        added = false;
        for(const row of nodes){
            if(row.blocked || !Array.isArray(row.entry.items) || !row.entry.items.some(id => omitted.has(id))) continue;
            row.blocked = true;
            if(!previousNodes.has(row.entry.id)){ omitted.add(row.entry.id); added = true; }
        }
    } while(added);
    safe.nodes = nodes.map(row => row.blocked ? previousNodes.get(row.entry.id) : row.value).filter(Boolean);
    const through = (edge, side) => edge[side] ?? edge[side === 'from' ? 'source' : 'target']
        ?? edge[`${side}Node`] ?? edge[side === 'from' ? 'sourceNodeId' : 'targetNodeId'];
    const previousEdges = new Map((server.connections || []).filter(edge => edge.id).map(edge => [edge.id,edge]));
    const touchesOmitted = edge => omitted.has(through(edge,'from')) || omitted.has(through(edge,'to'));
    safe.connections = edges.map(row => row.blocked || touchesOmitted(row.entry)
        ? previousEdges.get(row.entry.id) : row.value).filter(Boolean);
    const previousHistory = new Set((server.history || []).map(entry => entry.id));
    // The API validates the whole history list. Keep a legacy broken entry untouched without resubmitting it.
    const holdHistory = history.some(row => row.blocked && (!row.entry.id || previousHistory.has(row.entry.id)));
    safe.history = holdHistory ? server.history || [] : history.filter(row => !row.blocked).map(row => row.value);
    const deferred = smartCanvasActionDelta(smartCanvasPendingData(safe), smartCanvasPendingData(desired));
    if(!deferred.changes.length) return {safe, desired, deferred, excelMediaOnly:false};
    // History and edges blocked on their own media are not part of the node deferral.
    const heldNodes = new Set(nodes.filter(row => row.blocked).map(row => String(row.entry.id)));
    const heldEdges = new Set(Object.keys(projectCanvasSnapshot({connections:edges.filter(row => touchesOmitted(row.entry)).map(row => row.entry)}).edges));
    const excelMediaOnly = deferred.changes.every(({path:[collection, entity]}) =>
        collection === 'nodes' ? heldNodes.has(entity?.id) : collection === 'connections' && heldEdges.has(entity?.id));
    return {safe, desired, deferred, excelMediaOnly};
}
function showProjectMediaSaveState(){
    const state = smartCanvasPendingState();
    const failures = [...(state.mediaFailures?.values() || [])].flat();
    if(!failures.length) return;
    setProjectSaveState('partial', tr('smart.projectPartiallySaved').replace('{count}', String(failures.length)));
    const reasons = [...new Set(failures)];
    document.getElementById('projectSaveState')?.setAttribute('title', reasons.join('\n'));
}
function scheduleProjectMediaRetry(state){
    clearTimeout(state.mediaRetryTimer);
    // A real edit/save will re-scan the current references before another request
    // can start for a deleted or replaced source.
    if(canvasProjectGone || canvasSyncInFlight || contentDirty) return;
    const ready = [...(state.mediaAttempts || [])].filter(([,attempt]) => attempt.item && !attempt.pending);
    const due = Math.min(Infinity, ...ready.map(([,attempt]) => attempt.changed ? 0 : attempt.due));
    if(!Number.isFinite(due)) return;
    state.mediaRetryTimer = setTimeout(() => {
        if(smartCanvasPendingState() !== state || canvasProjectGone || canvasSyncInFlight || contentDirty) return;
        let changed = false;
        for(const [key,attempt] of state.mediaAttempts){
            if(!attempt.item || attempt.pending) continue;
            changed ||= Boolean(attempt.changed);
            if(!attempt.imported && attempt.due <= Date.now()) startProjectMediaSaveAttempt(state, key, attempt);
        }
        if(changed){
            contentDirty = true;
            void saveCanvas({automatic:true});
        } else {
            // An in-flight retry must not hold up other sources with later due dates.
            scheduleProjectMediaRetry(state);
        }
    }, Math.max(100, due - Date.now()));
}
async function saveCoreCanvasIncrementally(storageCanvas){
    // Freeze intent, server shadow and journal seq before the first await: archival can overlap edits and server updates.
    const batch = freezeSmartCanvasSave(storageCanvas);
    const {safe:projectStorageCanvas, desired, deferred, excelMediaOnly} = await projectMediaSaveProjection(storageCanvas, batch.state, batch.server);
    const partial = deferred.changes.length > 0 || batch.state.mediaFailures.size > 0;
    const changeSet = buildCoreMutations(projectStorageCanvas, batch.baseline);
    const baselineHistory = JSON.parse(batch.baseline?.meta || '{}').history || [];
    if(JSON.stringify(projectStorageCanvas.history) === JSON.stringify(baselineHistory)){
        for(const mutation of changeSet.mutations){
            if(mutation.op === 'set_canvas_meta') delete mutation.history;
        }
    }
    if(!changeSet.mutations.length){
        observeSmartCanvasPending();
        reconcileSmartCanvasSaveMedia(batch, storageCanvas, desired);
        // A server response during import invalidates a no-write confirmation.
        if(Number(batch.state.server?.revision || 0) !== batch.revision) return {saved:false, hasLateChanges:true};
        const hasLateChanges = acceptSmartCanvasSave(batch, batch.server, deferred, excelMediaOnly);
        return {saved:true, partial, hasLateChanges};
    }
    setProjectSaveState('saving', tr('smart.projectSaving'));
    const mutationClient = window.FireflyProjectCanvasMutations;
    if(!mutationClient?.flushProjectCanvasMutations) throw new Error(tr('smart.incrementalModuleMissing'));
    const flushResult = await mutationClient.flushProjectCanvasMutations({
        canvas:{...projectStorageCanvas, revision:batch.revision},
        baseline:batch.baseline,
        mutations:changeSet.mutations,
        maxConflictRetries:2,
        confirmSaved:async accepted => {
            const projectId = canvas.project_id || canvas.project || canvasId;
            const response = await fetch(`/api/project-library/${encodeURIComponent(projectId)}/flush`, {method:'POST'});
            if(!response.ok) throw new Error(await responseErrorMessage(response, tr('smart.canvasFlushFailed')));
            const result = await response.json();
            return result.saved !== false && Number(result.revision || 0) >= Number(accepted.revision || 0);
        },
        send:async (baseRevision, mutations) => {
            // Empty-canvas guard (H39 incident): declare force_empty only when the
            // canvas was authoritatively loaded and the user has (deliberately)
            // emptied it. A failed load leaves canvasLoadReady=false, so a bogus
            // empty state is rejected server-side instead of wiping the canvas.
            const localEmpty = (Array.isArray(canvasState.nodes) ? canvasState.nodes : []).length === 0;
            const forceEmpty = canvasLoadReady && localEmpty;
            const response = await fetch(`/api/project-library/${encodeURIComponent(canvas.project_id || canvas.project || canvasId)}/canvas`, {
                method:'PATCH',
                headers:{'Content-Type':'application/json'},
                body:JSON.stringify({mutations, client_id:smartClientId, base_revision:baseRevision, force_empty:forceEmpty}),
            });
            if(response.status === 404){
                // #377：project_id 不存在（多半在别的标签页被删）。返回标记，不能当普通
                // 失败丢回上层——那会被防抖周期拉成上万次 404。
                return {status:404, projectGone:true};
            }
            if(response.status === 409){
                const conflict = await response.json().catch(() => ({}));
                return {status:409, canvas:conflict?.detail?.canvas || null};
            }
            if(response.status === 400){
                // #62 C-4: InvalidMutation 类 400（如「项目媒体不存在」——undo/redo 复活的
                // 悬空引用）重试多少次都不会成功——返回标记让调用方触发自愈
                // （rebase 服务端画布），而不是无限重试进入错误状态。
                const errBody = await response.json().catch(() => ({}));
                const detail = typeof errBody?.detail === 'string' ? errBody.detail : '';
                if(/项目媒体不存在|project media not found/i.test(detail)){
                    return {status:400, invalidMutation:true, invalidMutationMessage:detail};
                }
            }
            if(!response.ok) throw new Error(await responseErrorMessage(response, tr('smart.toastSaveFail')));
            return {status:response.status, ...(await response.json())};
        },
    });
    if(flushResult.response?.projectGone){
        // #377：一次 404 就够。后续自动保存全部停掉，只弹一次提示。
        markCanvasProjectGone();
        return {saved:false, hasLateChanges:false};
    }
    // #62 C-4 / #392: recover only confirmed dangling media. A rejected
    // mutation is not an acknowledgement of unrelated body/ownership edits.
    if(flushResult.response?.invalidMutation){
        const projectId = canvas.project_id || canvas.project || canvasId;
        try {
            const res = await fetch(`/api/project-library/${encodeURIComponent(projectId)}/canvas`);
            if(res.ok){
                const body = await res.json().catch(() => ({}));
                const serverCanvas = body?.canvas || body;
                if(serverCanvas && Array.isArray(serverCanvas.nodes)){
                    applyMergedServerCanvas(serverCanvas);
                    // A fresh library is required before pruning; a failed or
                    // ambiguous lookup must not turn into a whole-node reset.
                    if(await refreshProjectMediaLibraryItems()){
                        const restoredNodes = filterDanglingProjectMediaImages(canvasState.nodes, {libraryKnownLoaded:true});
                        if(restoredNodes.dropped > 0){
                            canvasState.nodes = restoredNodes.nodes;
                            canvas.nodes = canvasState.nodes;
                            observeSmartCanvasPending();
                            scheduleStateSave();
                            render();
                            toast(tr('smart.toastDanglingMediaDropped'));
                        }
                    }
                    setProjectSaveState('error', tr('smart.projectConflict'));
                    return {saved:false, hasLateChanges:true};
                }
            }
        } catch(_){ /* 自愈失败落入下方错误路径 */ }
        setProjectSaveState('error', tr('smart.projectConflict'));
        toast(flushResult.response?.invalidMutationMessage || tr('smart.toastSaveFail'));
        return {saved:false, hasLateChanges:false};
    }
    if(!flushResult.saved){
        if(flushResult.response?.status >= 200 && flushResult.response?.status < 300){
            throw new Error(tr('smart.backgroundSaveTimeout'));
        }
        if(flushResult.conflictLimitReached && flushResult.serverCanvas){
            // No checkpoint ack on exhausted 409: every local intent remains.
            applyMergedServerCanvas(flushResult.serverCanvas);
            scheduleStateSave();
        }
        setProjectSaveState('error', tr('smart.projectConflict'));
        toast(flushResult.conflictLimitReached
            ? tr('smart.canvasConflictDetailed')
            : tr('smart.canvasConflict'));
        return {saved:false, hasLateChanges:false};
    }
    observeSmartCanvasPending();
    reconcileSmartCanvasSaveMedia(batch, storageCanvas, desired);
    const hasLateChanges = acceptSmartCanvasSave(batch, flushResult.canvas, deferred, excelMediaOnly);
    return {saved:true, partial, hasLateChanges};
}
async function saveCanvas({automatic=false, allowPartial=false}={}){
    if(!canvasId || !canvas) return;
    if(canvasProjectGone) return false;  // #377：已经知道项目没了，一次 PATCH 都不再发
    if(automatic && !contentDirty) return true;
    if(canvasSyncInFlight){
        markContentDirty();
        return;
    }
    if(!automatic){
        clearTimeout(debouncedSaveTimer);
        debouncedSaveTimer = null;
    }
    savePromptDraftForCurrent();
    canvas.nodes = canvasState.nodes;
    // Empty-canvas guard, layer 1 (H39 incident): if the canvas has not been
    // authoritatively loaded yet and the local node set is empty, this is a
    // dangerous empty state (a failed load looks like "everything deleted").
    // Do not submit it; the server-side guard remains as the final backstop.
    if(canvas.format === 'firefly-canvas-v1' && !canvasLoadReady && (Array.isArray(canvasState.nodes) ? canvasState.nodes : []).length === 0){
        setProjectSaveState('error', tr('smart.projectLoadNotReady'));
        return false;
    }
    if(!isProjectCanvasData(canvas)){
        canvas.settings = settingsForStorage(canvasDefaultSmartSettings || initialSmartSettings);
        canvas.viewport = {...viewport};
    }
    const storageCanvas = canvasForStorage();
    if(canvas.format === 'firefly-canvas-v1'){
        canvasSyncInFlight = true;
        let result = {saved:false, hasLateChanges:false};
        try {
            result = await saveCoreCanvasIncrementally(storageCanvas);
            if(result?.saved && result.partial){
                contentDirty = false;
                clearTimeout(debouncedSaveTimer);
                debouncedSaveTimer = null;
                if(result.hasLateChanges) markContentDirty();
                showProjectMediaSaveState();
            } else {
                const hasLateDurableChanges = result?.saved && hasDurableCanvasChanges();
                if(result?.saved && !result.hasLateChanges && !hasLateDurableChanges) markAutosaveSaved();
                else if(!result?.saved || hasLateDurableChanges) markContentDirty();
            }
        } catch(e) {
            setProjectSaveState('error', tr('smart.projectSaveFailed'));
            toast(e?.message || tr('smart.toastSaveFail'));
            markContentDirty();
        } finally {
            canvasSyncInFlight = false;
            scheduleProjectMediaRetry(smartCanvasPendingState());
            // 保存期间到达的 canvas_updated 广播被 in-flight 跳过且确实比本地新时，
            // 补偿一次远程合并，避免对方在保存窗口内的更新丢失（配合 meta poll 兜底）。
            if(pendingRemoteUpdatedAt && pendingRemoteUpdatedAt > Number(canvas?.updated_at || 0)){
                pendingRemoteUpdatedAt = 0;
                mergeReloadCanvasNow();
            }
        }
        return result?.saved === true && (allowPartial || !result.partial);
    }
    const batch = freezeSmartCanvasSave(storageCanvas);
    canvasSyncInFlight = true;
    try {
        const res = await fetch(`/api/canvases/${encodeURIComponent(canvasId)}`, {
            method:'PUT',
            headers:{'Content-Type':'application/json'},
            body:JSON.stringify({
                title:storageCanvas.title || tr('smart.title'),
                icon:storageCanvas.icon || 'sparkles',
                nodes:storageCanvas.nodes || [],
                connections:storageCanvas.connections || [],
                viewport:storageCanvas.viewport || {x:0,y:0,scale:1},
                history:storageCanvas.history || [],
                settings:storageCanvas.settings || {},
                base_updated_at:storageCanvas.updated_at || canvas.updated_at || 0,
                client_id:smartClientId
            })
        });
        if(res.ok){
            const data = await res.json();
            const accepted = data.canvas || {...storageCanvas, updated_at:data.updated_at ?? storageCanvas.updated_at};
            const hasLateChanges = acceptSmartCanvasSave(batch, accepted);
            if(hasLateChanges) contentDirty = true;
            else markAutosaveSaved();
            return true;
        } else if(res.status === 409) {
            // 冲突：别人先保存了。合并对方的状态（节点 id 合并、图片取并集，谁都不丢），
            // 然后用对方最新的 updated_at 作为基底重存，把合并结果落盘——而不是直接覆盖对方。
            const data = await res.json().catch(() => ({}));
            const serverCanvas = data.detail?.canvas;
            if(serverCanvas){
                applyMergedServerCanvas(serverCanvas);
                canvas.nodes = canvasState.nodes;
            } else if(data.detail?.updated_at) {
                canvas.updated_at = data.detail.updated_at;
            }
            markContentDirty();
            return false;
        }
        setProjectSaveState('error', tr('smart.projectSaveFailed'));
        markContentDirty();
        return false;
    } catch(e) {
        setProjectSaveState('error', tr('smart.projectSaveFailed'));
        markContentDirty();
        return false;
    } finally {
        canvasSyncInFlight = false;
        // 保存期间到达的 canvas_updated 广播被 in-flight 跳过且确实比本地新时，
        // 补偿一次远程合并，避免对方在保存窗口内的更新丢失（配合 meta poll 兜底）。
        if(pendingRemoteUpdatedAt && pendingRemoteUpdatedAt > Number(canvas?.updated_at || 0)){
            pendingRemoteUpdatedAt = 0;
            mergeReloadCanvasNow();
        }
    }
}
function flushPendingCanvasSaveOnExit(){
    // 崩溃恢复兜底：页面被隐藏/关闭/刷新时，不等 3s 防抖立即落盘，
    // 避免防抖窗口内关页导致未保存数据丢失。
    if(!canvas || canvas.format !== 'firefly-canvas-v1' || !canvasId) return;
    if(canvasSyncInFlight) return;
    if(!contentDirty && !hasDurableCanvasChanges()) return;
    clearTimeout(debouncedSaveTimer);
    debouncedSaveTimer = null;
    void saveCanvas({automatic:false});
}
function applyNodeMetaToImage(image, node){
    return stripImageGenerationMeta(image);
}
function inheritNodeMetaFromImage(node){
    if(!node) return;
    node.images = (node.images || []).map(img => stripImageGenerationMeta(img));
    // #494: the image factory calls this before registration/render/save. Seed
    // only new manual generation slots, never existing nodes, media copies or Agent policy.
    if(node.type !== NODE_TYPE_IMAGE || node.createdBy !== 'user' || node.images.length
        || Object.hasOwn(node, 'runSettings') || canvasState.nodes.some(item => item.id === node.id)) return;
    const recent = recentSmartSettingsForMode();
    const next = smartSettingsForNode();
    if(!isApiLikeEngine(next.engine) || next.apiKind === 'video') return;
    const selection = imageProviderSelection(recent);
    if(!selection.error && selection.selectedModel){
        next.provider_id = selection.providerId;
        next.model = selection.selectedModel;
    } else {
        // An incomplete/stale pair is not consent to use a default provider or model.
        next.engine = 'api';
        next.provider_id = '';
        next.model = '';
    }
    node.runSettings = settingsForStorage(next);
}
function cloneSmartNode(node, dx=0, dy=0){
    const copy = JSON.parse(JSON.stringify(node));
    copy.id = uid(
        node.type === NODE_TYPE_PROMPT
            ? 'prompt'
            : node.type === NODE_TYPE_LOOP
            ? 'loop'
            : node.type === NODE_TYPE_AGENT
            ? 'agent'
            : node.type === NODE_TYPE_GROUP
            ? 'group'
            : 'smart'
    );
    copy.x = (Number(node.x) || 0) + dx;
    copy.y = (Number(node.y) || 0) + dy;
    clearSmartNodeTransientRunState(copy, {clearRunHistory:true});
    if(copy.type === NODE_TYPE_AGENT){
        // A copied Agent keeps choices and messages, never the source's native session.
        delete copy.agentHostSessions;
        delete copy.mcp_session;
        copy.extSessionId = '';
        copy.branches = [];
        copy.current_branch = '';
        if(Object.prototype.hasOwnProperty.call(copy, 'agentHostSettings')){
            copy.agentHostSessions = Object.fromEntries(Object.keys(copy.agentHostSettings)
                .map(host => [host, {extSessionId:'', branches:[], current_branch:''}]));
        }
    }
    if(copy.type === NODE_TYPE_GROUP) copy.title = copy.title || '智能分组';
    return copy;
}
function rejectSmartHumanCopy(nodes){
    if(nodes.some(isSmartLayoutFrame)){
        // A client copy must not create a frame whose membership points to the original cards.
        toast(tr('smart.layoutFrameCopyUnsupported'));
        return true;
    }
    if(!nodes.some(isSmartConversationNode)) return false;
    toast(tr('smart.conversationRetired'));
    return true;
}
function copySelectedNodes(){
    if(!canvas || isEditableTarget(document.activeElement)) return;
    const ids = selectedNodeIds();
    const copiedNodes = ids.map(id => canvasState.nodes.find(n => n.id === id)).filter(Boolean);
    if(!copiedNodes.length || rejectSmartHumanCopy(copiedNodes)) return;
    const idSet = new Set(copiedNodes.map(n => n.id));
    // 复制所有与选中节点相关的连线（包括与外部节点的连线），粘贴时保持连线不断
    const copiedConnections = (canvas.connections || []).filter(c => idSet.has(c.from) || idSet.has(c.to));
    nodeClipboard = {
        nodes:JSON.parse(JSON.stringify(copiedNodes)),
        connections:JSON.parse(JSON.stringify(copiedConnections))
    };
    toast(trf('smart.copiedNodes', {n: copiedNodes.length}));
}
function pasteNodes(){
    if(!canvas || !nodeClipboard?.nodes?.length || isEditableTarget(document.activeElement)) return;
    const sourceNodes = nodeClipboard.nodes;
    if(rejectSmartHumanCopy(sourceNodes)) return;
    lastNodePasteAt = Date.now();
    pushUndo();
    const xs = sourceNodes.map(n => Number(n.x) || 0);
    const ys = sourceNodes.map(n => Number(n.y) || 0);
    const cx = (Math.min(...xs) + Math.max(...xs)) / 2;
    const cy = (Math.min(...ys) + Math.max(...ys)) / 2;
    const p = lastMouseWorld || viewportCenter();
    const dx = p.x - cx;
    const dy = p.y - cy;
    const idMap = new Map();
    const copies = sourceNodes.map(n => {
        const copy = canvasCore.smartNewNodeOwnership(cloneSmartNode(n, dx, dy));
        idMap.set(n.id, copy.id);
        return copy;
    });
    // inputNodeIds/sourceNodeId：选中集内的映射到新 ID，外部的保留原 ID（保持连线不断）
    copies.forEach(copy => {
        if(Array.isArray(copy.inputNodeIds)){
            copy.inputNodeIds = copy.inputNodeIds.map(id => idMap.get(id) || id).filter(Boolean);
        }
        if(copy.sourceNodeId) copy.sourceNodeId = idMap.get(copy.sourceNodeId) || copy.sourceNodeId;
    });
    const newConnections = (nodeClipboard.connections || []).map(conn => copySmartConnection(conn, idMap)).filter(Boolean);
    const action = beginSmartNodeInputEdit(canvasState.nodes.filter(node => newConnections.some(conn => conn.to === node.id)));
    canvas.connections = [...(canvas.connections || []), ...newConnections];
    canvasState.nodes.push(...copies);
    finishSmartNodeHumanEdit(action);
    canvasState.selectedId = copies.length === 1 ? copies[0].id : '';
    canvasState.selectedIds = copies.length > 1 ? copies.map(n => n.id) : [];
    canvasState.selectedImage = {nodeId:'', index:-1};
    render();
    scheduleSave();
}
// 跨页"素材库 → 画布"剪贴板：素材库管理页把所选素材写进这个 localStorage key，
// 画布里按 Ctrl+V 读取并批量生成图片节点（网格平铺），用完即清空（一次性）。
const SMART_CANVAS_ASSET_INBOX_KEY = 'smart_canvas_asset_inbox';
function readAssetInbox(){
    try {
        const data = JSON.parse(localStorage.getItem(SMART_CANVAS_ASSET_INBOX_KEY) || 'null');
        const items = Array.isArray(data?.items) ? data.items.filter(it => it && it.url) : [];
        if(!items.length) return null;
        if(data.ts && (Date.now() - Number(data.ts)) > 30 * 60 * 1000) return null; // 30 分钟内有效
        return items;
    } catch(e){ return null; }
}
function pasteAssetsFromInbox(){
    const items = readAssetInbox();
    if(!items) return false;
    const center = lastMouseWorld || viewportCenter();
    // #246 freeSpot 批量行排（canvas-placement.js rowSpots）：从锚点单行横向排布，
    // 每件避让静态碰撞盒（既有节点），游标 = 上一落点右缘 + GAP(40)；替代旧网格。
    const imagesPerItem = items.map(it => [assetNodeImageFromItem(it)]);
    const sizes = imagesPerItem.map(imgs => {
        const layout = canvasCore.imageLayout(imgs, canvasCore.mediaNodeDefaultScale({type:NODE_TYPE_IMAGE, images:imgs}), {type:NODE_TYPE_IMAGE, images:imgs});
        return { w: layout.width, h: layout.height };
    });
    const boxes = canvasState.nodes.map(n => canvasCore.nodeRect(n)).filter(Boolean);
    const spots = CanvasPlacement.rowSpots({ x: center.x, y: center.y }, sizes, boxes);
    pushUndo();
    const created = [];
    items.forEach((it, i) => {
        // spot 是左边缘 → createImageNodeAt 取中心对齐同一落点。
        const p = { x: spots[i].x + Math.round(sizes[i].w / 2), y: spots[i].y + Math.round(sizes[i].h / 2) };
        const node = createImageNodeAt(p, imagesPerItem[i], {skipUndo:true, select:false});
        if(node) created.push(node.id);
    });
    canvasState.selectedId = created.length === 1 ? created[0] : '';
    canvasState.selectedIds = created.length > 1 ? created : [];
    canvasState.selectedImage = {nodeId:'', index:-1};
    lastNodePasteAt = Date.now();
    try { localStorage.removeItem(SMART_CANVAS_ASSET_INBOX_KEY); } catch(e) { /* #348: 粘贴收件箱清理是 best-effort；粘贴已成功（下方有 toast） */ }
    render();
    scheduleSave();
    toast(trf('smart.pastedAssets', {n: created.length}));
    return true;
}
function copySmartConnection(conn, idMap){
    const from = idMap.get(conn.from) || conn.from;
    const to = idMap.get(conn.to) || conn.to;
    if(!from || !to || from === to) return null;
    // Copying a source alone must not add a second selection to the original target.
    if(isManagedAgentReference(conn) && !idMap.has(conn.to)) return null;
    // #451: A copied edge is a new entity for undo and incremental saving.
    return {...conn, id:uid('edge'), from, to};
}
function duplicateForAltDrag(node, preserveConnections=false){
    const ids = isNodeSelected(node.id) ? selectedNodeIds() : [node.id];
    const sourceNodes = ids.map(id => canvasState.nodes.find(n => n.id === id)).filter(Boolean);
    if(!sourceNodes.length || rejectSmartHumanCopy(sourceNodes)) return null;
    capturePendingUndo();
    const idMap = new Map();
    const copies = sourceNodes.map(n => {
        const copy = canvasCore.smartNewNodeOwnership(cloneSmartNode(n, 0, 0));
        idMap.set(n.id, copy.id);
        return copy;
    });
    copies.forEach(copy => {
        if(Array.isArray(copy.inputNodeIds)){
            copy.inputNodeIds = preserveConnections
                ? copy.inputNodeIds.map(id => idMap.get(id) || id).filter(Boolean)
                : [];
        }
        if(copy.sourceNodeId) copy.sourceNodeId = preserveConnections ? (idMap.get(copy.sourceNodeId) || copy.sourceNodeId) : '';
    });
    if(preserveConnections){
        const idSet = new Set(sourceNodes.map(n => n.id));
        const newConnections = (canvas.connections || [])
            .filter(conn => idSet.has(conn.to))
            .map(conn => copySmartConnection(conn, idMap)).filter(Boolean);
        const nextConnections = [...(canvas.connections || [])];
        newConnections.forEach(conn => {
            if(nextConnections.some(c => smartConnectionDedupeKey(c) === smartConnectionDedupeKey(conn))) return;
            nextConnections.push(conn);
            const toNode = canvasState.nodes.find(n => n.id === conn.to) || copies.find(n => n.id === conn.to);
            if(toNode && conn.kind === 'input' && !isManagedAgentReference(conn)){
                toNode.inputNodeIds = Array.from(new Set([...(toNode.inputNodeIds || []), conn.from]));
            }
        });
        canvas.connections = nextConnections;
    }
    canvasState.nodes.push(...copies);
    canvasState.selectedId = '';
    canvasState.selectedIds = [];
    canvasState.selectedImage = {nodeId:'', index:-1};
    const dragCopy = copies.find(c => c.id === idMap.get(node.id)) || copies[0];
    render();
    return dragCopy;
}
let interactionLayerRaf = 0;
// 拖动/缩放节点时，每个 mousemove 都全量重建连线 SVG + 小地图会掉帧；
// 用 requestAnimationFrame 把它们合并成每帧最多刷新一次（节点本身的位移仍是即时的）。
function syncSmartGroupMemberElements(group){
    if(!isSmartGroupNode(group)) return;
    smartGroupCompactMembers(group).forEach(member => {
        const el = world.querySelector(`.image-node[data-id="${CSS.escape(member.id)}"]`);
        if(el){
            el.style.left = `${member.x || 0}px`;
            el.style.top = `${member.y || 0}px`;
        }
        updateNodeElementDuringResize(member);
    });
}
function isVideoMediaItem(img){
    if(!img) return false;
    if(img.kind === 'video') return true;
    const url = smartOriginalMediaUrl(img).toLowerCase();
    return /\.(mp4|webm|mov|m4v|avi|mkv)(\?|$)/.test(url);
}
function isInlineVideoActive(img){
    return Boolean(img && img._inlineVideoActive);
}
function isAudioMediaItem(img){
    if(!img) return false;
    if(img.kind === 'audio') return true;
    const url = smartOriginalMediaUrl(img).toLowerCase();
    return /\.(mp3|wav|m4a|aac|ogg|flac)(\?|$)/.test(url);
}
function isTextMediaItem(img){
    if(!img) return false;
    if(img.kind === 'text') return true;
    const url = smartOriginalMediaUrl(img).toLowerCase();
    return /\.(txt|json|csv|srt|vtt|md)(\?|$)/.test(url);
}
function isFileMediaItem(img){
    if(!img) return false;
    return img.kind === 'file';
}
function mediaKindForFile(file){
    const type = String(file?.type || '').toLowerCase();
    const name = String(file?.name || '').toLowerCase();
    if(type.startsWith('video/') || /\.(mp4|webm|mov|m4v|avi|mkv)(\?|$)/.test(name)) return 'video';
    if(type.startsWith('audio/') || /\.(mp3|wav|m4a|aac|ogg|flac)(\?|$)/.test(name)) return 'audio';
    if(type.startsWith('text/') || /\.(txt|json|csv|srt|vtt|md)(\?|$)/.test(name)) return 'text';
    return 'image';
}
function mediaKindForItem(img){
    if(isFileMediaItem(img)) return 'file';
    if(isTextMediaItem(img)) return 'text';
    if(isAudioMediaItem(img)) return 'audio';
    if(isVideoMediaItem(img)) return 'video';
    return 'image';
}
function localDisplayUrlForMediaItem(img){
    if(!img) return '';
    const candidates = [
        img.originalLocalUrl,
        img.localUrl,
        img.sourceUrl,
        img.local_url,
        img.source_url,
        img.url
    ];
    const local = candidates.find(url => url && !/^https?:\/\//i.test(String(url)));
    return local || img.url || '';
}
function imageForDisplay(img){
    if(!img || typeof img !== 'object') return img;
    const localUrl = localDisplayUrlForMediaItem(img);
    if(!localUrl || localUrl === img.url) return img;
    return {
        ...img,
        url:localUrl,
        originalLocalUrl:img.originalLocalUrl || localUrl
    };
}
function mediaKindForUrls(urls, fallback='image'){
    const items = (urls || []).map(item => typeof item === 'string' ? {url:item} : (item || {}));
    if(fallback && fallback !== 'image') return fallback;
    if(items.some(isVideoMediaItem)) return 'video';
    if(items.some(isAudioMediaItem)) return 'audio';
    if(items.some(isTextMediaItem)) return 'text';
    return fallback;
}
function imageRefsOnly(refs){
    return (refs || []).filter(ref => ref?.url && mediaKindForItem(ref) === 'image').slice(0, SMART_REFERENCE_IMAGE_MAX);
}
function looksLikeImageMediaUrl(url){
    const text = String(url || '').trim().toLowerCase();
    if(!text) return false;
    if(text.startsWith('data:image/')) return true;
    if(text.startsWith('asset://')) return false;
    const path = text.split('?', 1)[0].split('#', 1)[0];
    return /\.(png|jpe?g|webp|gif|bmp|tiff)$/i.test(path);
}
function videoRefsOnly(refs){
    return (refs || []).filter(ref => ref?.url && mediaKindForItem(ref) === 'video' && !looksLikeImageMediaUrl(ref.url));
}
function isRemoteVideoReferenceUrl(url){
    return /^https?:\/\//i.test(String(url || '')) || /^asset:\/\//i.test(String(url || ''));
}
function audioRefsOnly(refs){
    return (refs || []).filter(ref => ref?.url && mediaKindForItem(ref) === 'audio');
}
function thumbMediaHtml(img){
    if(isFileMediaItem(img) || isTextMediaItem(img)) return `<div class="media-thumb file-thumb" data-media-url="${escapeAttr(img.url || '')}" data-media-kind="${escapeAttr(mediaKindForItem(img))}">${ico('file')}<span>${escapeHtml(img.name || (isTextMediaItem(img) ? 'Text' : 'File'))}</span></div>`;
    if(isAudioMediaItem(img)) return `<div class="media-thumb audio-thumb" data-media-url="${escapeAttr(img.url || '')}" data-media-kind="audio"><svg class="ico" aria-hidden="true"><use href="#i-file-audio"/></svg><span>${escapeHtml(img.name || 'Audio')}</span></div>`;
    if(isVideoMediaItem(img)) return `<div class="media-thumb video-thumb">${isInlineVideoActive(img) ? smartVideoPlayerHtml(img.url || '') : `${smartVideoPreviewHtml(img, 512, 'alt=""')}<button class="smart-video-play thumb-video-play" type="button" title="${escapeHtml(tr('smart.play'))}"><svg class="ico" aria-hidden="true"><use href="#i-play"/></svg></button>`}</div>`;
    return smartPreviewImgHtml(img, 512, 'draggable="false"');
}
function imageResolutionLabel(img){
    const w = Number(img?.natural_w || img?.width || img?.w || 0);
    const h = Number(img?.natural_h || img?.height || img?.h || 0);
    return w > 0 && h > 0 ? `${Math.round(w)} x ${Math.round(h)}` : '';
}
function imageResolutionBadgeHtml(img){
    const label = imageResolutionLabel(img);
    return label ? `<span class="image-resolution-badge">${escapeHtml(label)}</span>` : '';
}
function imageNameLabel(img, fallback='image'){
    const raw = String(img?.name || fileNameFromUrl(img?.url || '') || fallback || 'image').trim();
    return raw || 'image';
}
function imageNameBadgeHtml(img, options={}){
    if(!img?.url) return '';
    const label = imageNameLabel(img);
    const outsideClass = options.outside ? ' image-name-badge-outside' : '';
    return `<span class="image-name-badge${outsideClass}" data-image-name="1" title="${escapeAttr(label)}">${escapeHtml(label)}</span>`;
}
function thumbDisplaySize(img, maxSize){
    const limit = Math.max(28, Math.round(Number(maxSize) || 96));
    const size = mediaLayoutSize(img);
    const w = size.width;
    const h = size.height;
    if(!(w > 0 && h > 0)) return {width:limit, height:limit};
    const fit = Math.min(limit / w, limit / h);
    return {
        width:Math.max(28, Math.round(w * fit)),
        height:Math.max(28, Math.round(h * fit))
    };
}
// #89 返工：多图网格每列的实际宽度（行主序 i%cols）。contain 压缩的竖图列窄于
// limit 盒，框宽若按每列满宽计算，图就会“浮”在过宽列中央。
function mediaGridColumnWidths(images, cols, thumb){
    const columnCount = Math.max(1, Number(cols) || 1);
    const widths = Array.from({length: columnCount}, () => 0);
    (images || []).forEach((img, i) => {
        if(!img) return;
        const w = thumbDisplaySize(img, thumb).width;
        const c = i % columnCount;
        if(c < widths.length && w > widths[c]) widths[c] = w;
    });
    return widths;
}
function mediaGroupGridHeight(images, cols, visibleRows, thumb, gap=8){
    const columnCount = Math.max(1, Number(cols) || 1);
    const rowCount = Math.max(1, Number(visibleRows) || 1);
    let height = 0;
    for(let row = 0; row < rowCount; row += 1){
        const items = (images || []).slice(row * columnCount, (row + 1) * columnCount);
        if(!items.length) break;
        height += Math.max(...items.map(item => thumbDisplaySize(item, thumb).height));
        if(row > 0) height += gap;
    }
    return height;
}
function thumbItemStyle(img, maxSize){
    const size = thumbDisplaySize(img, maxSize);
    return `--thumb-w:${size.width}px;--thumb-h:${size.height}px`;
}
function applyThumbDisplaySizeToElement(itemEl, img, maxSize=0){
    if(!itemEl?.classList?.contains('thumb-item')) return;
    const limit = Math.max(
        28,
        Math.round(
            Number(maxSize || 0)
            || Number(itemEl.style.getPropertyValue('--thumb-size').replace('px', ''))
            || Math.max(itemEl.clientWidth || 0, itemEl.clientHeight || 0)
            || 96
        )
    );
    const size = thumbDisplaySize(img, limit);
    itemEl.style.setProperty('--thumb-w', `${size.width}px`);
    itemEl.style.setProperty('--thumb-h', `${size.height}px`);
}
function updateImageResolutionBadgeElement(itemEl, img){
    if(!itemEl) return;
    const label = imageResolutionLabel(img);
    let badge = itemEl.querySelector('.image-resolution-badge');
    if(!label){
        badge?.remove();
        return;
    }
    if(!badge){
        badge = document.createElement('span');
        badge.className = 'image-resolution-badge';
        itemEl.appendChild(badge);
    }
    badge.textContent = label;
}
function singleMediaHtml(img, w, h){
    if(isFileMediaItem(img) || isTextMediaItem(img)) return `<div class="node-img media-card media-file-card" style="width:${w}px;height:${h}px"><div class="media-card-icon">${ico('file')}</div><div class="media-card-title">${escapeHtml(img.name || (isTextMediaItem(img) ? 'Text' : 'File'))}</div><div class="media-card-sub">${isTextMediaItem(img) ? 'TEXT' : 'FILE'}</div></div>`;
    if(isAudioMediaItem(img)) return `<div class="node-img media-card media-audio-card" style="width:${w}px;height:${h}px"><div class="media-card-icon"><svg class="ico" aria-hidden="true"><use href="#i-file-audio"/></svg></div><div class="media-card-title">${escapeHtml(img.name || 'Audio')}</div><div class="media-card-sub">AUDIO</div><audio src="${escapeAttr(img.url || '')}" data-url="${escapeAttr(img.url || '')}" controls preload="metadata"></audio></div>`;
    if(isVideoMediaItem(img)) return `<div class="node-img media-card media-video-card" style="width:${w}px;height:${h}px">${isInlineVideoActive(img) ? smartVideoPlayerHtml(img.url || '') : `${smartVideoPreviewHtml(img, smartNodePreviewTier(w, h), 'alt=""')}<button class="smart-video-play" type="button" title="${escapeHtml(tr('smart.play'))}"><svg class="ico" aria-hidden="true"><use href="#i-play"/></svg></button>`}</div>`;
    return smartPreviewImgHtml(img, smartNodePreviewTier(w, h), `class="node-img" draggable="false" style="width:${w}px;height:${h}px"`);
}
// #238: tier for a canvas node of CSS size w×h under current zoom/dpr.
function smartNodePreviewTier(w, h){
    return mediaPreviewTierFor(Math.max(Math.abs(Number(w) || 0), Math.abs(Number(h) || 0)), viewport.scale, window.devicePixelRatio || 1);
}
function smartNodeHasLiveMedia(node){
    return Boolean(!node?.pending && (node?.images || []).some(img => img?.url));
}
function captureMediaPlaybackState(media){
    if(!media) return null;
    return {
        currentTime:Number.isFinite(media.currentTime) ? media.currentTime : 0,
        paused:Boolean(media.paused),
        playbackRate:Number.isFinite(media.playbackRate) ? media.playbackRate : 1,
        muted:Boolean(media.muted),
        volume:Number.isFinite(media.volume) ? media.volume : 1
    };
}
function restoreMediaPlaybackState(media, state){
    if(!media || !state) return;
    try { media.playbackRate = state.playbackRate || 1; } catch(e) { /* #348: 防御性——媒体元素不支持/无效速率，其余状态继续恢复 */ }
    try { media.muted = state.muted; } catch(e) { /* #348: 防御性——静音恢复失败不影响其他状态 */ }
    try { media.volume = state.volume; } catch(e) { /* #348: 防御性——音量恢复失败不影响其他状态 */ }
    const applyTime = () => {
        if(Number.isFinite(state.currentTime) && state.currentTime > 0 && Math.abs((media.currentTime || 0) - state.currentTime) > 0.2){
            try { media.currentTime = state.currentTime; } catch(e) { /* #348: 防御性——定位失败不影响播放状态恢复 */ }
        }
        if(!state.paused && typeof media.play === 'function'){
            const playPromise = media.play();
            if(playPromise?.catch) playPromise.catch(error => { /* #348: 移植后恢复播放被策略/源拒绝——用户可手动播放 */ });
        }
    };
    if(media.readyState >= 1) applyTime();
    else media.addEventListener('loadedmetadata', applyTime, {once:true});
}
function transplantSmartMediaElements(oldNodeEl, newNodeEl){
    const oldItems = [...(oldNodeEl?.querySelectorAll?.('.thumb-item,.image-wrap') || [])];
    const newItems = [...(newNodeEl?.querySelectorAll?.('.thumb-item,.image-wrap') || [])];
    oldItems.forEach((oldItem, index) => {
        const oldMedia = oldItem.querySelector('video,audio,img.node-img,.thumb-item > img,.media-thumb img');
        if(!oldMedia) return;
        const selector = oldMedia.tagName.toLowerCase();
        const oldUrl = oldMedia.dataset?.url || oldMedia.dataset?.originalSrc || oldMedia.getAttribute('src') || '';
        const oldSignature = oldItem.dataset?.mediaSignature || `${selector}:${oldUrl}`;
        const newItem = newItems.find(item => item.dataset?.mediaSignature === oldSignature)
            || newItems.find(item => item.querySelector?.(selector)?.dataset?.url === oldUrl)
            || newItems.find(item => item.querySelector?.(selector)?.dataset?.originalSrc === oldUrl)
            || newItems.find(item => item.querySelector?.(selector)?.getAttribute?.('src') === oldMedia.getAttribute('src'))
            || newItems[index];
        const newMedia = newItem?.querySelector?.(selector);
        const newUrl = newMedia?.dataset?.url || newMedia?.dataset?.originalSrc || newMedia?.getAttribute?.('src') || '';
        if(!newMedia || oldUrl !== newUrl) return;
        if(selector === 'img'){
            oldMedia.className = newMedia.className;
            oldMedia.draggable = false;
            oldMedia.alt = newMedia.getAttribute('alt') || oldMedia.getAttribute('alt') || '';
            oldMedia.style.cssText = newMedia.style.cssText;
            oldMedia.dataset.originalSrc = newMedia.dataset?.originalSrc || oldMedia.dataset?.originalSrc || '';
            newMedia.replaceWith(oldMedia);
            return;
        }
        const state = captureMediaPlaybackState(oldMedia);
        newMedia.replaceWith(oldMedia);
        restoreMediaPlaybackState(oldMedia, state);
        requestAnimationFrame(() => restoreMediaPlaybackState(oldMedia, state));
    });
}
function captureMediaPlaybackStates(){
    const states = new Map();
    world.querySelectorAll('video[data-url], audio[data-url]').forEach(media => {
        const tag = media.tagName.toLowerCase();
        const url = media.dataset.url || media.getAttribute('src') || '';
        if(url) states.set(`${tag}:${url}`, captureMediaPlaybackState(media));
    });
    return states;
}
function restoreMediaPlaybackStates(states){
    if(!states?.size) return;
    world.querySelectorAll('video[data-url], audio[data-url]').forEach(media => {
        const tag = media.tagName.toLowerCase();
        const url = media.dataset.url || media.getAttribute('src') || '';
        restoreMediaPlaybackState(media, states.get(`${tag}:${url}`));
    });
}
function proxiedMediaUrl(itemOrUrl, name=''){
    const url = smartOriginalMediaUrl(itemOrUrl);
    if(!url || String(url).startsWith('/assets/') || String(url).startsWith('/output/') || String(url).startsWith('/api/project-library/') || String(url).startsWith('data:') || String(url).startsWith('blob:')) return url;
    const filename = name || (typeof itemOrUrl === 'object' ? (itemOrUrl.name || '') : '') || fileNameFromUrl(url) || 'preview';
    return `/api/download-output?inline=1&url=${encodeURIComponent(url)}&name=${encodeURIComponent(filename)}`;
}
function displayMediaUrl(itemOrUrl, name=''){
    const url = smartOriginalMediaUrl(itemOrUrl);
    if(/^https?:\/\//i.test(String(url || ''))) return proxiedMediaUrl(itemOrUrl, name);
    return url;
}
function bindImageProxyFallback(imgEl, itemOrUrl){
    if(!imgEl || imgEl.dataset.proxyFallbackBound === '1') return;
    imgEl.dataset.proxyFallbackBound = '1';
    imgEl.addEventListener('error', () => {
        if(imgEl.dataset.proxyFallbackTried === '1') return;
        const fallback = proxiedMediaUrl(itemOrUrl);
        if(!fallback || fallback === imgEl.getAttribute('src')) return;
        imgEl.dataset.proxyFallbackTried = '1';
        imgEl.src = fallback;
    });
}
function safeExportFileName(name, fallback='download.zip'){
    const cleaned = String(name || fallback).replace(/[\\/:*?"<>|]+/g, '_').trim();
    return cleaned || fallback;
}
function fileNameFromUrl(url=''){
    try {
        const parsed = new URL(String(url || ''), window.location.href);
        return decodeURIComponent(parsed.pathname.split('/').filter(Boolean).pop() || '');
    } catch(e) {
        return decodeURIComponent(String(url || '').split('?')[0].split('#')[0].split('/').filter(Boolean).pop() || '');
    }
}
function extensionForMediaItem(item, fallback='.png'){
    const source = [item?.name, item?.url].map(value => String(value || '').split('?')[0].split('#')[0]).find(value => /\.[a-z0-9]{2,8}$/i.test(value));
    if(source) return source.match(/(\.[a-z0-9]{2,8})$/i)?.[1] || fallback;
    const kind = mediaKindForItem(item);
    if(kind === 'video') return '.mp4';
    if(kind === 'audio') return '.mp3';
    if(kind === 'text') return '.txt';
    return fallback;
}
function downloadNameForMediaItem(item, fallbackPrefix='canvas-output'){
    const localName = fileNameFromUrl(item?.url || '');
    const preferred = localName || item?.name || '';
    const ext = extensionForMediaItem(item);
    const randomName = `${fallbackPrefix}_${Date.now()}_${Math.random().toString(16).slice(2, 8)}${ext}`;
    let name = safeExportFileName(preferred || randomName, randomName);
    if(!/\.[a-z0-9]{2,8}$/i.test(name)) name += ext;
    return name;
}
function downloadPreviewImage(){
    const node = canvasState.nodes.find(n => n.id === previewNavState.nodeId);
    const image = node?.images?.[previewNavState.index];
    return downloadPreviewFile(image);
}
async function downloadPreviewFile(item){
    if(!item?.url){ toast(tr('smart.noExportableMedia')); return; }
    const name = downloadNameForMediaItem(item, 'output');
    try{
        const response = await fetch(`/api/download-output?url=${encodeURIComponent(item.url)}&name=${encodeURIComponent(name)}`);
        const {blob} = await canvasReceiveBlob(response);
        canvasSaveBlobAsFile(blob, name);
    }catch(error){
        console.warn('[canvas] preview download failed', error);
        toast(tr('smart.previewDownloadFailed'));
    }
}
function previewDownloadGroupItems(){
    // 分组预览：整组所有成员图片按阅读顺序打包。
    if(previewNavState.groupId){
        const group = canvasState.nodes.find(n => n.id === previewNavState.groupId && isSmartGroupNode(n));
        if(group) return smartGroupImageRefs(group).map((r, index) => ({...r.item, __index:index}));
    }
    const node = canvasState.nodes.find(n => n.id === previewNavState.nodeId);
    return (node?.images || [])
        .filter(item => item?.url)
        .map((item, index) => ({...item, __index:index}))
        .sort((a, b) => {
            const ga = a.grid || {};
            const gb = b.grid || {};
            const rowDiff = Number(ga.row ?? a.__index) - Number(gb.row ?? b.__index);
            if(rowDiff) return rowDiff;
            const colDiff = Number(ga.col ?? a.__index) - Number(gb.col ?? b.__index);
            return colDiff || a.__index - b.__index;
        });
}
// #89 已标记图片：canvas.markedAssetIds 随画布 JSON 持久化（canvasForStorage 原样保留顶层字段）。
function imageMarkButtonHtml(item, index){
    const assetId = String(item?.asset_id || '');
    if(!assetId) return '';
    const marked = getMarkedAssetIds().includes(assetId);
    return `<button class="mini-x image-mark${marked ? ' image-marked' : ''}" type="button" data-image-index="${index}" title="${escapeHtml(tr(marked ? 'smart.unmarkImage' : 'smart.markImage'))}"><svg class="ico" aria-hidden="true"><use href="#i-star"/></svg></button>`;
}
// #89 第四轮：同步所有带 data-marked-asset 的星位按钮（画布缩略图/生图历史/生成详情/预览大图）。
function toggleImagePreviewMark(){
    const ref = canvasState.selectedImage || {};
    const node = canvasState.nodes.find(n => n.id === ref.nodeId);
    const raw = node?.images?.[Number(ref.index || 0)];
    const item = imageForDisplay(raw) || raw;
    const assetId = String(raw?.asset_id || item?.asset_id || '');
    if(!assetId){ toast(tr('smart.markUnavailable')); return; }
    setMarkedImage(assetId, !getMarkedAssetIds().includes(assetId));
}
async function zipDownloadImageItems(title, items){
    const list = (items || []).filter(item => item?.url);
    if(!list.length) return;
    const filename = safeExportFileName(`${title || 'image-group'}.zip`, 'image-group.zip');
    try {
        // #223：接收/落盘全部交给下载模块。旧实现固定 1200ms 撤销 blob URL、不校验体积，
        // 单张 9–10MB / 共 48MB 时会落一个 0 字节 zip 还提示成功。
        const result = await downloadCanvasArchive({
            filename,
            urls:list.map(item => item.url).filter(Boolean),
            items:list.map((item, index) => ({url:item.url, name:downloadNameForMediaItem(item, `image-${String(index + 1).padStart(2, '0')}`)}))
        });
        // #225：部分失败要说清楚打包了几个、哪几张被跳过及原因，不能只说「成功」。
        const note = canvasDownloadSkipSummary(result?.report);
        if(note) toast(note);
    } catch(e) {
        toast((e.message || tr('smart.batchDownloadFailed')).slice(0, 160));
    }
}
async function downloadPreviewGroup(){
    const group = previewNavState.groupId ? canvasState.nodes.find(n => n.id === previewNavState.groupId) : null;
    const owner = group || canvasState.nodes.find(n => n.id === previewNavState.nodeId);
    return zipDownloadImageItems(owner?.title, previewDownloadGroupItems());
}
function smartRunSnapshot(node, prompt, refs=[], kind='image'){
    const settingsSnapshot = cloneSmartSettings(settings);
    if(kind === 'image' && !apiImageUsesExplicitResolution(settingsSnapshot)) settingsSnapshot.resolution = '';
    return {
        nodeId:node?.id || '',
        nodeType:node?.type || NODE_TYPE_IMAGE,
        kind,
        settings:settingsSnapshot,
        runSettings:cloneSmartSettings(settingsSnapshot),
        displayPrompt:node?.runPrompt || prompt || '',
        prompt:prompt || '',
        refs:(refs || []).map(ref => ({asset_id:ref.asset_id || '', url:ref.url || '', name:ref.name || 'image', kind:ref.kind || ''})).filter(ref => ref.url),
        size: kind === 'image' && isApiLikeEngine(settingsSnapshot.engine) ? sizeForRun(settingsSnapshot) : ''
    };
}
const GENERATION_PROGRESS_PHASES = [
    ['queued', tr('smart.phaseQueued')],
    ['preparing_reference', tr('smart.phasePreparingReference')],
    ['uploading', tr('smart.phaseUploading')],
    ['provider_generating', tr('smart.phaseProviderGenerating')],
    ['receiving', tr('smart.phaseReceiving')],
    ['saving', tr('smart.phaseSaving')]
];
function generationProgressBytes(value){
    const bytes = Math.max(0, Number(value) || 0);
    if(bytes >= 1024 * 1024) return `${(bytes / (1024 * 1024)).toFixed(bytes >= 10 * 1024 * 1024 ? 0 : 1)} MB`;
    if(bytes >= 1024) return `${Math.round(bytes / 1024)} KB`;
    return `${Math.round(bytes)} B`;
}
function generationStageProgressHtml(progress={}){
    const phase = String(progress?.phase || 'queued');
    const failed = Boolean(progress?.failed);
    const configuredIndex = Number(progress?.phase_index);
    const fallbackIndex = GENERATION_PROGRESS_PHASES.findIndex(item => item[0] === phase);
    const phaseIndex = Math.max(0, Math.min(5, Number.isFinite(configuredIndex) ? configuredIndex : Math.max(0, fallbackIndex)));
    const phaseLabel = String(progress?.label || GENERATION_PROGRESS_PHASES[phaseIndex]?.[1] || tr('smart.phaseQueued'));
    const label = failed ? trf('smart.phaseFailed', {label: phaseLabel}) : phaseLabel;
    const startedAt = Number(progress?.started_at || 0);
    const elapsedMs = startedAt > 0 ? Math.max(Number(progress?.elapsed_ms || 0), Date.now() - startedAt) : Math.max(0, Number(progress?.elapsed_ms || 0));
    const elapsed = formatRunDuration(elapsedMs) || '0s';
    const bytesDone = Number(progress?.bytes_done || 0);
    const bytesTotal = Number(progress?.bytes_total || 0);
    const bytesText = bytesTotal > 0 ? `${generationProgressBytes(bytesDone)} / ${generationProgressBytes(bytesTotal)}` : '';
    const current = Number(progress?.current || 0);
    const total = Number(progress?.total || 0);
    const stepText = current > 0 && total > 0 ? `${current} / ${total}` : '';
    const detailText = stepText || bytesText || elapsed;
    const segments = GENERATION_PROGRESS_PHASES.map(([key, title], index) => `<span class="generation-stage-segment${index < phaseIndex ? ' done' : index === phaseIndex ? ' active' : ''}" title="${escapeAttr(title)}" aria-label="${escapeAttr(title)}" data-stage="${escapeAttr(key)}"></span>`).join('');
    return `<div class="generation-stage-progress${failed ? ' is-failed' : ''}" data-phase="${escapeAttr(phase)}" data-phase-index="${phaseIndex}" role="status" aria-label="${escapeAttr(`${label} · ${elapsed}`)}"><div class="generation-stage-copy"><strong>${escapeHtml(label)}</strong><span>${escapeHtml(detailText)}</span></div><div class="generation-stage-track" aria-hidden="true">${segments}</div><div class="generation-stage-labels" aria-hidden="true">${GENERATION_PROGRESS_PHASES.map(([, title]) => `<span>${escapeHtml(title)}</span>`).join('')}</div></div>`;
}
// #260 Upscale 菜单的重采样通道：长边贴齐 maxEdge（允许 >1 的插值放大）。
// 注意：“增强放大”（走服务商真放大，ADR 0004）不在这条路径上，见 issue #260。
// SMART_UPSCALE_MAX_PIXELS（浏览器 canvas 像素预算）在 canvas-media-history.js 里声明（先于本文件加载）。
async function smartHistoryImage2kPngBlob(item){
    return smartHistoryImageUpscaledPngBlob(item, 2048);
}
async function smartHistoryImageUpscaledPngBlob(item, maxEdge=2048){
    const targetEdge = Math.max(1, Number(maxEdge) || 2048);
    const sourceUrl = displayMediaUrl(item);
    if(!sourceUrl) throw new Error(tr('smart.imageUrlUnavailable'));
    const response = await fetch(sourceUrl, {credentials:'same-origin'});
    if(!response.ok) throw new Error(trf('smart.imageReadFailed', {code: response.status}));
    const sourceBlob = await response.blob();
    const bitmap = await createImageBitmap(sourceBlob);
    try {
        const longest = Math.max(bitmap.width, bitmap.height, 1);
        const scale = targetEdge / longest;
        const canvas2k = document.createElement('canvas');
        canvas2k.width = Math.max(1, Math.round(bitmap.width * scale));
        canvas2k.height = Math.max(1, Math.round(bitmap.height * scale));
        if(canvas2k.width * canvas2k.height > SMART_UPSCALE_MAX_PIXELS){
            throw new Error(trf('smart.upscaleTooLarge', {size:`${canvas2k.width}×${canvas2k.height}`}));
        }
        const context = canvas2k.getContext('2d', {alpha:false});
        if(!context) throw new Error(tr('smart.cannotCreatePair'));
        context.fillStyle = '#ffffff';
        context.fillRect(0, 0, canvas2k.width, canvas2k.height);
        context.drawImage(bitmap, 0, 0, canvas2k.width, canvas2k.height);
        return await new Promise((resolve, reject) => canvas2k.toBlob(
            blob => blob ? resolve(blob) : reject(new Error(tr('smart.pairExportFailed'))),
            'image/png'
        ));
    } finally {
        bitmap.close?.();
    }
}
async function copySmartHistoryImage2k(item){
    return copySmartHistoryImageUpscaled(item, 2048);
}
async function copySmartHistoryImageUpscaled(item, maxEdge=2048){
    if(!item?.url) throw new Error(tr('smart.imageUrlUnavailable'));
    if(typeof ClipboardItem !== 'function' || !navigator.clipboard?.write){
        throw new Error(tr('smart.copyImageUnsupported'));
    }
    const blob = await smartHistoryImageUpscaledPngBlob(item, maxEdge);
    await navigator.clipboard.write([new ClipboardItem({'image/png':blob})]);
    return {width:`≤${Math.max(1, Number(maxEdge) || 2048)}`, mime:'image/png'};
}
function openSmartImageDetail(nodeId, imageIndex=0){
    const node = canvasState.nodes.find(n => n.id === nodeId);
    const source = node?.images?.[imageIndex];
    const item = imageForDisplay(source) || source;
    if(!item?.url) return;
    const kind = mediaKindForItem(item);
    if(kind !== 'image'){
        window.open(displayMediaUrl({url:item.url}), '_blank');
        return;
    }
    const ctx = smartHistoryContextForImage(node, imageIndex);
    openSmartHistoryDetail({
        url:item.url,
        kind:'image',
        historyId:ctx?.historyId || '',
        outputIndex:ctx?.outputIndex ?? 0
    });
}
// 查找图片对应的生成历史条目（asset_id 优先，url 兜底），返回 {historyId, outputIndex} 或 null。
async function deleteCanvasLogEntry(historyId, deleteMedia=false){
    if(!canvas || !canvasId || !historyId) return;
    if(smartHistoryDeletingBusy) return;
    const confirmText = deleteMedia ? tr('canvas.deleteLogMediaConfirm') : tr('canvas.deleteLogConfirm');
    // #347: 原生 confirm 换应用内对话框（deleteMedia 时连带删媒体文件，均不可逆）
    if(!(await window.ffDialog?.ask({
        title: tr('common.confirmTitle'),
        message: confirmText,
        confirmText: tr('common.confirm'),
        cancelText: tr('common.cancel'),
        danger: deleteMedia,
    }))) return;
    smartHistoryDeletingBusy = true;
    const activeTaskLogs = smartActiveHistoryTaskLogs(canvas.history, historyId);
    try {
        if(debouncedSaveTimer){
            clearTimeout(debouncedSaveTimer);
            debouncedSaveTimer = null;
            await saveCanvas();
        }
        const projectHistory = canvas.format === 'firefly-canvas-v1';
        const endpoint = projectHistory
            ? (deleteMedia
                ? `/api/project-library/${encodeURIComponent(canvas.project_id || canvas.project || canvasId)}/history/delete-with-media`
                : `/api/project-library/${encodeURIComponent(canvas.project_id || canvas.project || canvasId)}/history/delete`)
            : `/api/canvases/${encodeURIComponent(canvasId)}/history/delete`;
        const payload = projectHistory ? {
            history_id:historyId,
            base_revision:Number(canvas.revision || 0),
            delete_media:Boolean(deleteMedia)
        } : {
            history_id:historyId,
            delete_unreferenced_media:deleteMedia,
            reset_referencing_nodes:deleteMedia,
            base_updated_at:Number(canvas.updated_at || 0)
        };
        // #76 (C-3)：统一 helper——409 自动 rebase 到最新画布
        const result = await projectCanvasRequest(endpoint, {method:'POST', payload});
        if(!result.ok){
            // #68: 409 = 画布版本冲突（revision 已被其他操作推进）——rebase 后停止本次删除，
            // 不让过期状态继续连锁冲突。
            if(result.canvasSynced){
                toast(result.message || tr('canvas.historyDeleteConflict'));
                return;
            }
            throw new Error(result.message || tr('canvas.historyDeleteFailed'));
        }
        const data = result.data;
        if(projectHistory && data.canvas){
            // 重型水合：合并活动任务日志 + materialize + 刷新 persisted 快照（与删原图流一致）
            await adoptServerCanvas(data.canvas, {activeTaskLogs});
        } else {
            // 遗留 canvas 路径：本地合并删除结果
            canvas.history = mergeSmartActiveHistoryTaskLogs(
                data.canvas?.history || (canvas.history || []).filter(item => item.id !== historyId),
                activeTaskLogs,
            );
            if(data.canvas?.nodes){
                canvas.nodes = data.canvas.nodes;
                canvas.connections = data.canvas.connections || [];
                canvasState.nodes = canvas.nodes;
                render();
            }
            canvas.updated_at = Number(data.canvas?.updated_at || canvas.updated_at || Date.now());
            canvas.revision = Number(data.canvas?.revision ?? canvas.revision ?? 0);
        }
        renderSmartCanvasHistory();
        if(projectHistory && deleteMedia) refreshSmartProjectMediaTrashButton();
        const notes = [deleteMedia ? tr('canvas.deleteLogAndMedia') : tr('canvas.historyDeleted')];
        if(data.removed_files?.length) notes.push(tr('canvas.historyMediaRemoved').replace('{n}', data.removed_files.length));
        if(data.reset_node_ids?.length) notes.push(tr('canvas.historyNodesReset').replace('{n}', data.reset_node_ids.length));
        if(data.skipped_referenced?.length) notes.push(tr('canvas.historyMediaReferenced').replace('{n}', data.skipped_referenced.length));
        toast(notes.join(' · '));
    } catch(err) {
        toast(err?.message || tr('canvas.historyDeleteFailed'));
    } finally {
        smartHistoryDeletingBusy = false;
    }
}
async function settleProjectCanvasBeforeOriginalMutation(){
    if(!canvas || canvas.format !== 'firefly-canvas-v1') return true;
    clearTimeout(debouncedSaveTimer);
    debouncedSaveTimer = null;
    while(canvasSyncInFlight) await new Promise(resolve => setTimeout(resolve, 50));
    return await saveProjectCanvasUntilSettled();
}
async function deleteSmartProjectOriginal(historyId, outputIndex, options = {}){
    if(!canvas || canvas.format !== 'firefly-canvas-v1') return;
    const log = smartHistoryEntryById(historyId);
    const allOutputs = smartHistoryImageOutputs(log);
    const item = allOutputs.find(output => output.outputIndex === Number(outputIndex));
    const assetId = item?.asset_id || '';
    const outputId = String(item?.output_id || '');
    if(!assetId || !outputId){
        toast(tr('canvas.originalDeleteUnavailable'));
        return;
    }
    // Preserve occurrence identity through settling/rebase; never retarget by asset alone.
    const currentIndex = allOutputs.find(o => String(o.output_id || '') === outputId)?.outputIndex ?? Number(outputIndex);
    const deletionUiState = captureSmartOriginalDeletionUiState(historyId, outputId, currentIndex);
    const activeTaskLogs = smartActiveHistoryTaskLogs(canvas.history);
    const projectId = smartProjectId();
    try {
        if(await settleProjectCanvasBeforeOriginalMutation() !== true){
            throw new Error(tr('smart.projectSaveFailed'));
        }
        if(projectId !== smartProjectId()) throw new Error(tr('smart.canvasConflict'));
        // History owner aliases are the same legacy contract used by the delete endpoint.
        const ownerId = String(log.result_node_id ?? log.resultNodeId ?? log.nodeId ?? log.node_id ?? '');
        const humanEdit = canvasCore.beginSmartHumanEdit(canvasState.nodes.filter(node => node.id === ownerId), {
            fields:['output'], project:node => ({id:node.id,
                output:{images:Array.isArray(node.images) ? node.images.filter(image => image.output_id === outputId).map(mediaItemForStorage) : [],
                    tombstones:Array.isArray(node.deletedOutputTombstones) ? node.deletedOutputTombstones.filter(item => item.deleted_output_id === outputId) : []}})
        });
        const result = await projectOriginalDeleteRequest(projectId, {assetId, historyId, outputId, outputIndex:Number(currentIndex)});
        if(!result.ok) throw new Error(result.message || tr('canvas.originalDeleteFailed'));
        const data = result.data;
        const deletionId = String(data.deleted?.deletion_id || '');
        if(!deletionId) throw new Error(tr('canvas.originalDeleteFailed'));
        const undoSnapshot = {projectOriginalDelete:{assetId, outputId, deletionId, historyId, projectId,
            ...(options.localActionDelta ? {localActionDelta:options.localActionDelta} : {})}};
        if(projectId !== smartProjectId()) throw new Error(tr('smart.canvasConflict'));
        await adoptServerCanvas(data.canvas, {activeTaskLogs});
        const touchState = () => ({nodes:canvasState.nodes.filter(node => humanEdit.targets.some(target => target.id === node.id)).map(node =>
            ({id:node.id, ...(Object.prototype.hasOwnProperty.call(node,'userTouchedAt') ? {userTouchedAt:node.userTouchedAt} : {})}))});
        const beforeTouch = touchState();
        const touched = finishSmartNodeHumanEdit(humanEdit);
        if(touched) undoSnapshot.projectOriginalDelete.ownershipDelta = canvasCore.smartCanvasActionDelta(beforeTouch, touchState());
        pushUndo(undoSnapshot);
        if(touched) scheduleSave();
        reconcileSmartOriginalDeletionUi(historyId, outputId, deletionUiState);
        render();
        renderSmartCanvasHistory();
        refreshSmartProjectMediaTrashButton();
        ffToast.info(tr('canvas.originalDeleted'), {
            timeoutMs: 8000,
            action: { label: tr('common.undo'), run: () => restoreSmartProjectOriginalUndo(undoSnapshot)
                .catch(err => { ffToast.error(err?.message || tr('canvas.originalDeleteFailed')); }) },
        });
        return undoSnapshot;
    } catch(err){
        toast(err?.message || tr('canvas.originalDeleteFailed'));
        return null;
    }
}
async function restoreSmartProjectOriginalUndo(snapshot){
    if(!canvas || canvas.format !== 'firefly-canvas-v1' || !snapshot?.projectOriginalDelete?.assetId){
        throw new Error(tr('canvas.originalDeleteFailed'));
    }
    const restoreAssetId = String(snapshot.projectOriginalDelete.assetId || '');
    const restoreDeletionId = String(snapshot.projectOriginalDelete.deletionId || '');
    // Old media tokens lack projectId; bind their current project before IO.
    const projectId = snapshot.projectOriginalDelete.projectId || smartProjectId();
    const actionDeltas = [snapshot.projectOriginalDelete.ownershipDelta, snapshot.projectOriginalDelete.localActionDelta].filter(delta => delta !== undefined);
    const proposedRestore = () => {
        let proposed = {...canvas, nodes:canvasState.nodes};
        for(const delta of actionDeltas){
            const result = canvasCore.applySmartCanvasDelta(proposed, delta, {
                direction:'backward', mergeValue:projectCanvasMutationClient().mergeCanvasValue
            });
            if(result.conflicts.length) throw new Error(result.conflicts[0].message);
            proposed = result.canvas;
        }
        if(!canvasUndoConversationIntentsAllowed(proposed.nodes)) throw new Error(tr('smart.canvasConflict'));
        return proposed;
    };
    if(await settleProjectCanvasBeforeOriginalMutation() !== true){
        throw new Error(tr('smart.projectSaveFailed'));
    }
    const restoreHistoryId = String(snapshot.projectOriginalDelete.historyId || '')
        || smartHistoryIdForDeletedOutput(restoreAssetId, restoreDeletionId);
    const restoreUiState = restoreHistoryId
        ? captureSmartOriginalDeletionUiState(restoreHistoryId, '')
        : null;
    if(projectId !== smartProjectId()) throw new Error(tr('smart.canvasConflict'));
    // Reject unsafe local history before the first restore side effect.
    proposedRestore();
    const activeTaskLogs = smartActiveHistoryTaskLogs(canvas.history);
    const restoreEndpoint = snapshot.projectOriginalDelete.projectWide || !restoreDeletionId
        ? 'restore-project-wide' : 'restore';
    const res = await fetch(`/api/project-library/${encodeURIComponent(projectId)}/original/${restoreEndpoint}`, {
        method:'POST',
        headers:{'Content-Type':'application/json'},
        body:JSON.stringify({
            asset_id:snapshot.projectOriginalDelete.assetId,
            base_revision:Number(canvas.revision || 0),
            deletion_id:snapshot.projectOriginalDelete.deletionId || null,
        })
    });
    const data = await res.json().catch(() => ({}));
    if(!res.ok){
        const error = new Error(data.detail || tr('canvas.originalDeleteFailed'));
        error.permanentUndoFailure = res.status === 404 || res.status === 410;
        throw error;
    }
    if(projectId !== smartProjectId()) throw new Error(tr('smart.canvasConflict'));
    await adoptServerCanvas(data.canvas, {activeTaskLogs});
    // Recompute over the unified receiver's current live canvas after IO; a
    // conflict in either delta must not install half of the local inverse.
    const restored = proposedRestore();
    if(actionDeltas.length){
        observeSmartCanvasPending();
        canvasState.nodes = restored.nodes;
        canvas.nodes = canvasState.nodes;
        canvasCore.rebuildMarkedAssetIdsFromNodeFlags();
        scheduleSave();
    }
    if(restoreUiState) reconcileSmartOriginalDeletionUi(restoreHistoryId, '', restoreUiState);
    render();
    if(smartCanvasPendingState().journal.hasPending()
        && await saveProjectCanvasUntilSettled() !== true) throw new Error(tr('smart.projectSaveFailed'));
    renderSmartCanvasHistory();
    refreshSmartProjectMediaTrashButton();
}
async function restoreSmartProjectOriginal(assetId, deletionId='', outputId='', historyId=''){
    const normalizedAssetId = String(assetId || '').trim();
    if(!normalizedAssetId) return;
    const projectId = canvas?.project_id || canvas?.project || canvasId;
    const activeCanvasId = canvas?.id;
    const token = {
        assetId:normalizedAssetId,
        deletionId:String(deletionId || ''),
        outputId:String(outputId || ''),
        historyId:String(historyId || ''),
        projectId,
    };
    try {
        await restoreSmartProjectOriginalUndo({projectOriginalDelete:token});
        if(projectId !== smartProjectId() || canvas?.id !== activeCanvasId) return;
        removeProjectOriginalUndoTokens(normalizedAssetId, token.deletionId, projectId);
        toast(tr('canvas.originalRestored'));
    } catch(err){
        toast(err?.message || tr('canvas.originalDeleteFailed'));
    }
}
async function refreshSmartProjectMediaTrashButton(){
    if(!smartHistoryPurgeTrash) return;
    const refreshVersion = ++smartProjectMediaTrashRefreshVersion;
    if(!canvas || canvas.format !== 'firefly-canvas-v1'){
        smartHistoryPurgeTrash.hidden = true;
        if(smartTrashOpenBtn) smartTrashOpenBtn.hidden = true;
        return;
    }
    try {
        const projectId = canvas.project_id || canvas.project || canvasId;
        const response = await fetch(`/api/project-library/${encodeURIComponent(projectId)}/trash/media`);
        if(!response.ok) throw new Error('trash status unavailable');
        const data = await response.json().catch(() => ({}));
        if(refreshVersion !== smartProjectMediaTrashRefreshVersion || smartHistoryPurgeTrash.getAttribute('aria-busy') === 'true') return;
        const hasItems = Array.isArray(data.items) && data.items.length > 0;
        smartHistoryPurgeTrash.hidden = !hasItems;
        if(smartTrashOpenBtn) smartTrashOpenBtn.hidden = !hasItems;
    } catch(_) {
        if(refreshVersion !== smartProjectMediaTrashRefreshVersion || smartHistoryPurgeTrash.getAttribute('aria-busy') === 'true') return;
        smartHistoryPurgeTrash.hidden = true;
        if(smartTrashOpenBtn) smartTrashOpenBtn.hidden = true;
    }
}
async function purgeSmartProjectMediaTrash(){
    if(!canvas || canvas.format !== 'firefly-canvas-v1' || smartHistoryPurgeTrash?.getAttribute('aria-busy') === 'true') return;
    // #347: 清空回收区=不可逆——原生 confirm 换应用内对话框
    if(!(await window.ffDialog?.ask({
        title: tr('common.confirmTitle'),
        message: tr('canvas.clearProjectTrashConfirm'),
        confirmText: tr('common.confirm'),
        cancelText: tr('common.cancel'),
        danger: true,
    }))) return;
    smartProjectMediaTrashRefreshVersion++;
    smartHistoryPurgeTrash.disabled = true;
    smartHistoryPurgeTrash.setAttribute('aria-busy', 'true');
    try {
        const projectId = canvas.project_id || canvas.project || canvasId;
        const response = await fetch(`/api/project-library/${encodeURIComponent(projectId)}/trash/media`, {method:'DELETE'});
        const data = await response.json().catch(() => ({}));
        if(!response.ok) throw new Error(typeof data.detail === 'string' ? data.detail : tr('smart.trashPurgeFailed'));
        // #73: 清空后回收区条目全部消失，恢复目标不复存在——清掉本项目所有
        // projectOriginalDelete 令牌。此前只清 undoStack，redoStack 里的残留令牌
        // 重做后按「撤销」会报误导错误。
        const clearTokens = stack => {
            for(let index = stack.length - 1; index >= 0; index--){
                const token = stack[index]?.projectOriginalDelete;
                if(token && (token.projectId || projectId) === projectId) stack.splice(index, 1);
            }
        };
        clearTokens(undoStack);
        clearTokens(redoStack);
        syncUndoRedoButtons();
        smartHistoryPurgeTrash.hidden = true;
        toast(tr('canvas.projectTrashCleared'));
        // #73: 面板打开时 await 重开（列表已空），不再 400ms 盲等显示旧列表。
        if(smartTrashBackdrop && !smartTrashBackdrop.hidden) await openSmartTrashPanel();
    } catch(err){
        // #69: 失败文案匹配「清空回收区」语义，而非「删原图失败」
        toast(err?.message || tr('smart.trashPurgeFailed'));
    } finally {
        smartHistoryPurgeTrash.disabled = false;
        smartHistoryPurgeTrash.setAttribute('aria-busy', 'false');
    }
}
async function controlProjectImageTask(historyId, taskId, action, button=null){
    if(!taskId || !['cancel', 'retry'].includes(action)) return;
    const projectId = canvas?.project_id || canvas?.project || canvasId;
    const sourceLog = smartHistoryEntryById(historyId);
    if(button){
        button.disabled = true;
        button.setAttribute('aria-busy', 'true');
    }
    try {
        const response = await fetch(`${projectImageTaskUrl(taskId)}/${action}`, {method:'POST'});
        const data = await response.json().catch(() => ({}));
        if(!response.ok) throw new Error(apiErrorMessage(data, action === 'cancel' ? tr('smart.cancelTaskFailed') : tr('smart.retryTaskFailed')));
        if(action === 'cancel'){
            absorbProjectGenerationResult(data.result || {}, taskId);
            toast(tr('smart.taskCancelled'));
            render();
            return;
        }
        const retryTaskId = String(data.task_id || '');
        if(!retryTaskId) throw new Error(tr('smart.retryMissingTaskId'));
        const taskResult = {
            taskIds:[retryTaskId],
            count:Number(data.registered_node?.pendingTasks?.find(item => item?.taskId === retryTaskId)?.count || 1),
            providerId:data.route?.provider_id || '',
            model:data.route?.model || '',
            route:data.route || {},
            projectRevision:data.project_revision,
            registeredNode:data.registered_node,
            idempotencyKey:data.idempotency_key || '',
            retry_of_task_id:data.retry_of_task_id || taskId
        };
        await acceptProjectGenerationRegistration(taskResult);
        const nodeId = data.registered_node?.id || sourceLog?.result_node_id || sourceLog?.nodeId || '';
        const resultNode = canvasState.nodes.find(node => String(node?.id || '') === String(nodeId));
        if(!resultNode) throw new Error(tr('smart.retryMissingResultNode'));
        const retryTask = smartPendingTasks(resultNode).find(item => item.taskId === retryTaskId);
        if(retryTask){
            retryTask.prompt = sourceLog?.prompt || retryTask.prompt || '';
            retryTask.createdAt = Date.now();
            retryTask.idempotencyKey = data.idempotency_key || retryTask.idempotencyKey || '';
            retryTask.retryOfTaskId = data.retry_of_task_id || taskId;
        }
        ensureSmartPendingHistoryLogs(resultNode, smartPendingTasks(resultNode), {
            kind:'image',
            providerId:taskResult.providerId,
            providerName:taskResult.route?.provider_name || '',
            model:taskResult.model,
            prompt:sourceLog?.prompt || ''
        });
        render();
        toast(tr('smart.taskRequeued'));
        void resumeSmartPendingNode(resultNode, {taskIds:[retryTaskId]}).catch(error => {
            // #348: fire-and-forget 完成跟踪；resumeSmartPendingNode 内部已按任务自行处理失败。
            console.warn('[smart-canvas] 重排任务恢复失败', error);
        });
    } catch(error){
        toast((error?.message || (action === 'cancel' ? tr('smart.cancelTaskFailed') : tr('smart.retryTaskFailed'))).slice(0, 160));
    } finally {
        if(button?.isConnected){
            button.disabled = false;
            button.removeAttribute('aria-busy');
        }
    }
}
function closeSmartCanvasLog(){
    smartHistoryModal?.classList.remove('open');
    updateSmartHistoryDrawerCollapseUi();
}
function openSmartSettings(panel = ''){
    if(!smartSettingsModal) return;
    smartSettingsLastFocus = document.activeElement;
    if(smartSettingsFrame && !smartSettingsFrame.getAttribute('src')){
        const settingsURL = '/static/global-settings.html?embedded=1';
        smartSettingsFrame.setAttribute('src', panel === 'chat-dock' ? `${settingsURL}&panel=chat-dock` : settingsURL);
    } else if(panel === 'chat-dock'){
        smartSettingsFrame?.contentWindow?.postMessage({type:'settings-open-chat-dock'}, location.origin);
    }
    smartSettingsModal.classList.add('open');
    // #249：Escape 栈——设置弹窗打开期间 Escape 只关它，不再连带关 popover/穿透画布。
    releaseSmartSettingsEscape = window.FireflyEscapeStack?.push(() => closeSmartSettings(), 'settings') || (() => {});
    smartSettingsModal.setAttribute('aria-hidden', 'false');
    smartSettingsLink?.setAttribute('aria-expanded', 'true');
    closeCreateMenu();
    requestAnimationFrame(() => smartSettingsClose?.focus({preventScroll:true}));
}
function closeSmartSettings(){
    if(!smartSettingsModal) return;
    releaseSmartSettingsEscape();
    releaseSmartSettingsEscape = () => {};
    smartSettingsModal.classList.remove('open');
    smartSettingsModal.setAttribute('aria-hidden', 'true');
    smartSettingsLink?.setAttribute('aria-expanded', 'false');
    if(smartSettingsLastFocus && typeof smartSettingsLastFocus.focus === 'function') smartSettingsLastFocus.focus({preventScroll:true});
}
function setupSmartSettingsOverlay(){
    smartSettingsLink?.addEventListener('click', event => {
        event.preventDefault();
        event.stopPropagation();
        if(smartSettingsModal?.classList.contains('open')) closeSmartSettings();
        else openSmartSettings();
    });
    smartSettingsLink?.addEventListener('pointerdown', event => event.stopPropagation());
    smartSettingsLink?.addEventListener('mousedown', event => event.stopPropagation());
    smartSettingsClose?.addEventListener('click', event => {
        event.preventDefault();
        event.stopPropagation();
        closeSmartSettings();
    });
    smartSettingsModal?.addEventListener('click', event => {
        if(event.target === smartSettingsModal) closeSmartSettings();
        event.stopPropagation();
    });
    smartSettingsModal?.addEventListener('pointerdown', event => event.stopPropagation());
    smartSettingsModal?.addEventListener('mousedown', event => event.stopPropagation());
    smartSettingsModal?.addEventListener('wheel', event => event.stopPropagation(), {passive:true});
}
function positionSmartCanvasShortcuts(){
    if(!smartShortcutModal?.classList.contains('open') || !shell) return;
    smartShortcutModal.style.removeProperty('top');
    const panel = smartShortcutModal.getBoundingClientRect();
    const toolbar = document.querySelector('.smart-toolbar')?.getBoundingClientRect();
    const title = document.querySelector('.smart-title')?.getBoundingClientRect();
    const saveState = document.querySelector('.smart-save-state')?.getBoundingClientRect();
    const safeTop = Math.max(16, ...[toolbar, title, saveState].filter(Boolean).map(rect => rect.bottom + 10));
    const maxTop = Math.max(safeTop, shell.clientHeight - panel.height - 16);
    const obstacles = [...(world?.querySelectorAll?.('.image-node') || []), composer]
        .filter(Boolean)
        .map(element => ({rect:element.getBoundingClientRect(), style:getComputedStyle(element)}))
        .filter(item => item.style.display !== 'none' && item.style.visibility !== 'hidden')
        .map(item => item.rect)
        .filter(rect => rect.right > 0 && rect.bottom > 0 && rect.left < shell.clientWidth && rect.top < shell.clientHeight);
    const overlapArea = (a, b) => Math.max(0, Math.min(a.right, b.right) - Math.max(a.left, b.left))
        * Math.max(0, Math.min(a.bottom, b.bottom) - Math.max(a.top, b.top));
    const candidates = Array.from({length:7}, (_, index) => safeTop + (maxTop - safeTop) * index / 6);
    const bestTop = candidates
        .map(top => {
            const candidate = {left:panel.left, right:panel.right, top, bottom:top + panel.height};
            const overlap = obstacles.reduce((total, rect) => total + overlapArea(candidate, rect), 0);
            return {top, score:overlap + (top - safeTop) * .01};
        })
        .sort((a, b) => a.score - b.score)[0]?.top ?? safeTop;
    smartShortcutModal.style.top = `${Math.round(bestTop)}px`;
}
function openSmartCanvasShortcuts(){
    smartShortcutModal?.classList.add('open');
    shell?.classList.add('shortcut-panel-open');
    document.getElementById('smartShortcutToggle')?.setAttribute('aria-expanded', 'true');
    refreshIcons();
    requestAnimationFrame(positionSmartCanvasShortcuts);
}
function closeSmartCanvasShortcuts(){
    smartShortcutModal?.classList.remove('open');
    shell?.classList.remove('shortcut-panel-open');
    document.getElementById('smartShortcutToggle')?.setAttribute('aria-expanded', 'false');
    smartShortcutModal?.style.removeProperty('top');
}
// #303: 开关按钮此前写死 onclick=open——再次点击只重开不收起。补 toggle 入口。
function toggleSmartCanvasShortcuts(){
    if(shell?.classList.contains('shortcut-panel-open')) closeSmartCanvasShortcuts();
    else openSmartCanvasShortcuts();
}
function conversationConnectedReferences(node){
    if(!node || !canvas) return [];
    const nodesById = new Map(canvasState.nodes.map(item => [String(item.id), item]));
    const seen = new Set();
    const references = [];
    (canvas.connections || []).forEach(connection => {
        const target = connection?.to ?? connection?.target ?? connection?.toNode ?? connection?.targetNodeId;
        const sourceId = connection?.from ?? connection?.source ?? connection?.fromNode ?? connection?.sourceNodeId;
        if(String(target || '') !== String(node.id) || !sourceId || !['input', 'flow'].includes(connection?.kind || 'flow')) return;
        const source = nodesById.get(String(sourceId));
        if(!source || !['', 'image', NODE_TYPE_IMAGE].includes(String(source.type || ''))) return;
        (source?.images || []).forEach(item => {
            const assetId = String(item?.asset_id || '').trim();
            const kind = mediaKindForItem(item);
            if(!assetId || !['image', 'video', 'audio'].includes(kind) || seen.has(assetId)) return;
            seen.add(assetId);
            references.push({asset_id:assetId, kind, name:String(item.name || assetId).slice(0, 160)});
        });
    });
    return references;
}
function conversationReferenceHtml(reference){
    const icon = reference.kind === 'video' ? 'film' : reference.kind === 'audio' ? 'file-audio' : 'node-image';
    return `<span class="conversation-node-reference" data-reference-kind="${escapeHtml(reference.kind)}" title="${escapeHtml(reference.name)}">${ico(icon)}<span>${escapeHtml(reference.name)}</span></span>`;
}
function conversationNodeBodyHtml(node){
    const messages = (Array.isArray(node.messages) ? node.messages : []).filter(item => item && typeof item === 'object');
    const collapsed = node.conversation_collapsed === true;
    const panelId = `conversation-panel-${String(node.id || '').replace(/[^A-Za-z0-9_-]/g, '-')}`;
    const references = conversationConnectedReferences(node);
    const referenceHtml = references.length
        ? `<div class="conversation-node-references" aria-label="${escapeHtml(tr('smart.directReferences'))}">${references.map(conversationReferenceHtml).join('')}</div>`
        : '';
    const messagesHtml = messages.length
        ? messages.map((message, index) => {
            const role = message.role === 'assistant' ? 'assistant' : 'user';
            const messageId = String(message.id || `${node.id}-${role}-${index}`);
            const status = String(message.status || 'completed');
            const statusLabel = status === 'pending' ? tr('smart.processing') : status === 'failed' ? tr('smart.failed') : '';
            return `<article class="conversation-node-message" data-role="${role}" data-status="${escapeHtml(status)}" data-message-id="${escapeHtml(messageId)}">
                <div class="conversation-node-message-role">${role === 'assistant' ? tr('smart.assistant') : tr('smart.you')}</div>
                <div class="conversation-node-message-text" data-message-id="${escapeHtml(messageId)}" tabindex="0" aria-haspopup="menu" aria-label="${escapeHtml(tr('smart.conversationMessageAria'))}">${escapeHtml(message.text || message.content || '')}</div>
                ${statusLabel ? `<div class="conversation-node-message-status" data-status="${escapeHtml(status)}" role="status">${escapeHtml(statusLabel)}</div>` : ''}
            </article>`;
        }).join('')
        : '<div class="conversation-node-empty">' + escapeHtml(tr('smart.conversationEmpty')) + '</div>';
    return `<div class="conversation-node-card ${collapsed ? 'collapsed' : ''}">
        <div class="conversation-node-heading">
            <div class="conversation-node-subtitle">${escapeHtml(tr('smart.conversationRetired'))}</div>
            <button type="button" class="conversation-node-collapse conversation-node-control" data-conversation-collapse aria-expanded="${collapsed ? 'false' : 'true'}" aria-controls="${escapeHtml(panelId)}" aria-label="${escapeHtml(collapsed ? tr('smart.conversationExpand') : tr('smart.conversationCollapse'))}">${collapsed ? tr('smart.historyExpand') : tr('smart.historyCollapse')}</button>
        </div>
        <button type="button" class="conversation-node-dock conversation-node-control" data-conversation-dock>${escapeHtml(tr('smart.openConversationDock'))}</button>
        <div class="conversation-node-panel" id="${escapeHtml(panelId)}" data-conversation-panel ${collapsed ? 'hidden' : ''}>
            ${referenceHtml}
            <div class="conversation-node-messages">${messagesHtml}</div>
        </div>
    </div>`;
}

function promptNodeBodyHtml(node){
    // Display normalization must not turn opening an old canvas into an edit.
    node = {...node};
    node.llmProvider = resolveChatProviderId(node.llmProvider || '');
    node.llmModel = resolveChatModel(node.llmModel || '', node.llmProvider);
    node.llmSystemEnabled = node.llmSystemEnabled === true;
    node.promptSplitEnabled = node.promptSplitEnabled === true;
    node.promptSeparator = promptNodeSeparator(node);
    const systemPrompt = (node.llmSystemPrompt || '').trim();
    const inputThumbs = smartNodeInputThumbsHtml(promptNodeInputImages(node));
    const templateActive = activePromptTemplateNodeId() === node.id;
    const promptItems = promptNodePromptItems(node);
    const promptSplitPreviewH = promptNodeSplitPreviewHeight(node);
    const upstreamPromptItems = promptNodeUpstreamPromptItems(node);
    const upstreamPromptHtml = upstreamPromptItems.length ? `<div class="prompt-node-upstream">
        <div class="prompt-node-section-title">${escapeHtml(tr('smart.upstreamInput'))}</div>
        <div class="prompt-node-upstream-list">${upstreamPromptItems.map((item, index) => `<div class="prompt-node-segment"><span>${index + 1}</span><p>${escapeHtml(item)}</p></div>`).join('')}</div>
    </div>` : '';
    const llmParams = node.llmEnabled ? `
        <div class="prompt-node-llm">
            <select class="prompt-node-control prompt-llm-provider">${chatProviderOptions(node.llmProvider)}</select>
            <select class="prompt-node-control prompt-llm-model">${chatModelOptions(node.llmModel, node.llmProvider)}</select>
            <div class="prompt-llm-instruction-wrap">
                <textarea class="prompt-node-control prompt-llm-instruction" placeholder="${escapeHtml(tr('smart.promptLlmInstructionPlaceholder'))}" style="height:${promptLlmInstructionHeight(node)}px">${escapeHtml(node.llmInstruction || '')}</textarea>
                <div class="prompt-llm-instruction-resize prompt-node-control" data-llm-instruction-resize="1" title="${escapeHtml(tr('smart.dragResizeHeight'))}"><span></span></div>
            </div>
            ${upstreamPromptHtml}
            <div class="prompt-node-llm-actions">
                <button class="prompt-node-run prompt-node-control" type="button" ${node.running ? 'disabled' : ''}>${ico(node.running ? 'loader-2' : 'play')}<span>${node.running ? escapeHtml(tr('common.running')) : escapeHtml(tr('common.run'))}</span></button>
                <button class="prompt-node-pill prompt-node-control prompt-system-toggle ${node.llmSystemEnabled ? 'active' : ''}" type="button">${ico(node.llmSystemEnabled ? 'check' : 'x')}<span>${escapeHtml(node.llmSystemEnabled ? tr('smart.promptLlmDisableSystem') : tr('smart.promptLlmEnableSystem'))}</span></button>
            </div>
            ${node.llmSystemEnabled ? `<textarea class="prompt-node-control prompt-llm-system" placeholder="${escapeHtml(tr('smart.promptLlmSystemPlaceholder'))}">${escapeHtml(systemPrompt || 'You are a helpful prompt assistant.')}</textarea>` : ''}
        </div>` : '';
    return `<div class="prompt-node-card">
        <div class="prompt-node-view-actions">
            <button class="prompt-node-flow-toggle prompt-node-control" type="button" aria-pressed="false" title="${escapeAttr(tr('smart.promptNodeFlowEnter'))}" aria-label="${escapeAttr(tr('smart.promptNodeFlowEnter'))}"><svg class="ico" aria-hidden="true"><use href="#i-maximize-2"/></svg><span>${escapeHtml(tr('smart.promptNodeFlowEnter'))}</span></button>
        </div>
        <textarea class="prompt-node-text prompt-node-control" placeholder="${escapeHtml(tr('smart.promptPlaceholderNode'))}">${escapeHtml(node.text || '')}</textarea>
        <div class="prompt-node-tools">
            <button class="prompt-node-pill prompt-node-control prompt-preset-edit ${templateActive ? 'active' : ''}" type="button"><svg class="ico" aria-hidden="true"><use href="#i-library"/></svg><span>${escapeHtml(tr('smart.promptTemplateLibrary'))}</span></button>
            <button class="prompt-node-pill prompt-node-control prompt-split-toggle ${node.promptSplitEnabled ? 'active' : ''}" type="button"><svg class="ico" aria-hidden="true"><use href="#i-split"/></svg><span>${escapeHtml(tr('smart.separator'))}</span></button>
            <button class="prompt-node-pill prompt-llm-toggle ${node.llmEnabled ? 'active' : ''}" type="button"><svg class="ico" aria-hidden="true"><use href="#i-generate"/></svg><span>LLM</span></button>
        </div>
        ${node.promptSplitEnabled ? `<div class="prompt-node-split-row">
            <label class="prompt-node-split-control prompt-node-control"><span>${escapeHtml(tr('smart.separator'))}</span><input class="prompt-node-separator" type="text" value="${escapeHtml(node.promptSeparator)}" maxlength="8" placeholder=";"></label>
            <span class="prompt-node-split-count">${escapeHtml(trf('smart.segmentCount', {n: promptItems.length || 0}))}</span>
        </div>
        <div class="prompt-node-segments" style="height:${promptSplitPreviewH}px">${promptItems.length ? promptItems.map((item, index) => `<div class="prompt-node-segment"><span>${index + 1}</span><p>${escapeHtml(item)}</p></div>`).join('') : ''}</div>
        <div class="prompt-split-preview-resize prompt-node-control" data-prompt-split-resize="1" title="${escapeHtml(tr('smart.dragResizeHeight'))}"><span></span></div>` : ''}
        ${inputThumbs}
        ${llmParams}
    </div>`;
}
function refreshPromptNodeSegmentsUi(el, node){
    const items = promptNodePromptItems(node);
    const count = el.querySelector('.prompt-node-split-count');
    if(count) count.textContent = trf('smart.segmentCount', {n: items.length || 0});
    const list = el.querySelector('.prompt-node-segments');
    if(list){
        list.innerHTML = items.length
            ? items.map((item, index) => `<div class="prompt-node-segment"><span>${index + 1}</span><p>${escapeHtml(item)}</p></div>`).join('')
            : '';
    }
}
function loopNumberControlHtml({label, value, key, min=1, max=100, quick=[1,2,3,4,5,6,8,10]}){
    const v = Math.max(min, Math.min(max, Number(value) || min));
    return `<div class="loop-number-control">
        <button class="loop-smart-control loop-number-trigger" type="button"><span>${escapeHtml(label)}</span><strong>${v}</strong></button>
        <div class="loop-number-popover">
            <div class="loop-number-grid">
                ${quick.map(n => `<button type="button" class="loop-smart-control loop-number-cell ${n === v ? 'active' : ''}" data-loop-number="${escapeHtml(key)}" data-loop-value="${n}">${n}</button>`).join('')}
            </div>
            <label class="loop-number-custom">
                <span>${escapeHtml(tr('common.custom'))}</span>
                <input class="loop-smart-control loop-number-input" type="number" min="${min}" max="${max}" step="1" data-loop-number-input="${escapeHtml(key)}" value="${v}">
            </label>
        </div>
    </div>`;
}
function smartLoopTokenLabel(token){
    if(token === '《计数》' || token === '[计数]') return tr('canvas.counterToken');
    return token;
}
function smartLoopTokenChipHtml(token){
    return `<span class="loop-smart-token-chip" contenteditable="false" data-token="${escapeHtml(token)}"><span>${escapeHtml(smartLoopTokenLabel(token))}</span><button type="button" aria-label="${escapeHtml(tr('common.delete'))}" title="${escapeHtml(tr('common.delete'))}">×</button></span>`;
}
function smartLoopVariableHtml(text){
    return String(text || '').split(/(《计数》|\[计数\])/g).map(part => {
        if(part === '《计数》' || part === '[计数]') return smartLoopTokenChipHtml('《计数》');
        return escapeHtml(part);
    }).join('');
}
function smartLoopEditorText(editor){
    const walk = node => {
        if(node.nodeType === Node.TEXT_NODE) return node.nodeValue || '';
        if(node.nodeType !== Node.ELEMENT_NODE) return '';
        if(node.classList?.contains('loop-smart-token-chip')) return node.dataset.token || '';
        if(node.tagName === 'BR') return '\n';
        return [...node.childNodes].map(walk).join('');
    };
    return [...(editor?.childNodes || [])].map(walk).join('').replace(/\u00a0/g, ' ');
}
function insertSmartLoopToken(editor, token){
    if(!editor) return;
    editor.focus({preventScroll:true});
    const chipWrap = document.createElement('span');
    chipWrap.innerHTML = smartLoopTokenChipHtml(token);
    const chip = chipWrap.firstElementChild;
    const spacer = document.createTextNode(' ');
    const sel = window.getSelection();
    if(sel && sel.rangeCount && editor.contains(sel.anchorNode)){
        const range = sel.getRangeAt(0);
        range.deleteContents();
        range.insertNode(spacer);
        range.insertNode(chip);
        range.setStartAfter(spacer);
        range.collapse(true);
        sel.removeAllRanges();
        sel.addRange(range);
    } else {
        editor.appendChild(chip);
        editor.appendChild(spacer);
    }
}
function smartLoopBodyHtml(node){
    node.count = smartLoopCount(node);
    node.mode = node.mode === 'parallel' ? 'parallel' : 'serial';
    node.loopStart = Math.max(1, Number(node.loopStart) || 1);
    node.imageBatchSize = Math.max(1, Math.min(100, Number(node.imageBatchSize) || 1));
    node.showPrompt = Boolean(node.showPrompt);
    node.imageInput = Boolean(node.imageInput);
    const imageCount = smartLoopInputImages(node, {index:node.loopStart}).length;
    const loopThumbs = smartNodeInputThumbsHtml(smartLoopPreviewImages(node));
    const promptItems = smartLoopInputPromptItems(node);
    const promptFields = smartLoopPromptFieldValues(node);
    const visiblePromptFields = promptFields.length ? promptFields : [''];
    const promptHint = promptItems.length
        ? trf('smart.loopPromptHintFound', {n:promptItems.length})
        : tr('smart.loopPromptHintVariable');
    const currentUpstreamPrompt = smartLoopSelectedInputPrompt(node, {index:node.loopStart});
    const defaultPrompt = smartLoopDefaultPromptText();
    const loopRunState = smartCascadeRunForLoop(node.id);
    const loopRunning = Boolean(loopRunState);
    const loopStopping = Boolean(loopRunState?.stopRequested);
    return `<div class="loop-smart-card ${node.imageInput ? 'has-image' : ''} ${node.showPrompt ? 'has-prompt' : ''}">
        <div class="loop-smart-row loop-smart-top">
            <div class="loop-smart-seg">
                <button type="button" class="loop-smart-control ${node.mode !== 'parallel' ? 'active' : ''}" data-loop-mode="serial">${escapeHtml(tr('canvas.loopSerial'))}</button>
                <button type="button" class="loop-smart-control ${node.mode === 'parallel' ? 'active' : ''}" data-loop-mode="parallel" title="${escapeHtml(tr('smart.loopParallelTip'))}">${escapeHtml(tr('canvas.loopParallel'))}</button>
            </div>
        </div>
        <div class="loop-smart-row">
            <button class="loop-smart-control loop-smart-toggle ${node.imageInput ? 'active' : ''}" type="button" data-loop-toggle="image"><svg class="ico" aria-hidden="true"><use href="#i-node-image"/></svg><span>${escapeHtml(tr('canvas.loopImageToggle'))}</span></button>
            <button class="loop-smart-control loop-smart-toggle ${node.showPrompt ? 'active' : ''}" type="button" data-loop-toggle="prompt"><svg class="ico" aria-hidden="true"><use href="#i-text-cursor-input"/></svg><span>${escapeHtml(tr('canvas.loopPromptToggle'))}</span></button>
        </div>
        ${node.imageInput ? `<div class="loop-smart-panel">
            ${loopThumbs}
            <div class="loop-smart-mini">
                ${loopNumberControlHtml({label:tr('canvas.loopBatchSize'), value:node.imageBatchSize, key:'imageBatchSize', max:100, quick:[1,2,3,4,5,6,8,10]})}
            </div>
            <div class="loop-smart-note">${imageCount ? escapeHtml(trf('canvas.loopImageWillOutput', {n:imageCount})) : escapeHtml(tr('canvas.loopImageEmpty'))}</div>
        </div>` : ''}
        ${node.showPrompt ? `<div class="loop-smart-panel prompt-panel">
            ${currentUpstreamPrompt ? `<div class="loop-smart-upstream">
                <div class="loop-smart-upstream-label">${escapeHtml(promptHint)}</div>
                <div class="loop-smart-upstream-text">${escapeHtml(currentUpstreamPrompt)}</div>
            </div>` : ''}
            <div class="loop-smart-prompt-list">
                ${visiblePromptFields.map((value, index) => {
                    const displayValue = promptItems.length && isSmartLoopDefaultPrompt(value) ? '' : value;
                    return `<div class="loop-smart-prompt-item">
                    <div class="loop-smart-prompt-index">${index + 1}</div>
                    <div class="loop-smart-control loop-smart-text" contenteditable="true" data-loop-prompt-index="${index}" data-placeholder="${escapeHtml(tr('canvas.loopVariablePlaceholder'))}">${smartLoopVariableHtml(displayValue || (index === 0 && !promptFields.length && !promptItems.length ? defaultPrompt : ''))}</div>
                    <button class="loop-smart-control loop-smart-icon-btn" type="button" data-loop-prompt-delete="${index}" ${visiblePromptFields.length <= 1 ? 'disabled' : ''} title="${escapeHtml(tr('common.delete'))}" aria-label="${escapeHtml(tr('common.delete'))}">×</button>
                </div>`;
                }).join('')}
            </div>
            <div class="loop-smart-row loop-smart-prompt-actions">
                <button class="loop-smart-control loop-smart-token loop-smart-counter-token" type="button" data-loop-token="《计数》">${escapeHtml(tr('canvas.counterToken'))}</button>
                <span class="loop-smart-note">${escapeHtml(promptHint)}</span>
                <button class="loop-smart-control loop-smart-add-prompt" type="button" data-loop-prompt-add="1" title="${escapeHtml(tr('smart.addNew'))}" aria-label="${escapeHtml(tr('smart.addNew'))}"><svg class="ico" aria-hidden="true"><use href="#i-plus"/></svg></button>
            </div>
        </div>` : ''}
        <div class="loop-smart-footer">
            ${loopNumberControlHtml({label:tr('canvas.loopImageStart'), value:node.loopStart, key:'loopStart', max:9999, quick:[1,2,3,4,5,6,8,10]})}
            ${loopNumberControlHtml({label:tr('canvas.loopCount'), value:node.count, key:'count', max:100, quick:[1,2,3,4,5,6,8,10]})}
            <button class="loop-smart-control loop-smart-run ${loopRunning ? 'is-stop' : ''}" type="button" data-loop-run="${escapeHtml(node.id)}" ${loopStopping ? 'disabled' : ''}>${ico(loopRunning ? 'square' : 'workflow')}<span>${escapeHtml(loopRunning ? smartCascadeStopText(loopStopping) : tr('smart.loopRunAll'))}</span></button>
        </div>
    </div>`;
}
function smartGroupBodyHtml(node){
    if(isSmartLayoutFrame(node)){
        return `<div class="smart-group-summary">${ico('group')}<span>${escapeHtml(node.title || tr('smart.groupTitleSmart'))}</span></div>`;
    }
    const groupThumbLayout = smartGroupThumbLayout(node);
    const refThumbs = groupThumbLayout?.refs || [];
    const members = smartGroupMembers(node);
    const counts = members.reduce((acc, member) => {
        if(member.type === NODE_TYPE_PROMPT) acc.prompt += 1;
        else if(member.type === NODE_TYPE_LOOP) acc.loop += 1;
        return acc;
    }, {prompt:0, media:refThumbs.length, loop:0});
    const summary = [
        counts.prompt ? trf('smart.promptCount', {n: counts.prompt}) : '',
        counts.media ? trf('smart.imageCountLabel', {n: counts.media}) : '',
        counts.loop ? trf('smart.loopCount', {n: counts.loop}) : ''
    ].filter(Boolean).join(' · ') || tr('smart.promptDropHint');
    if(refThumbs.length){
        const totalThumbs = Math.max(1, Number(groupThumbLayout?.rows || 1) * Number(groupThumbLayout?.cols || 1));
        if(totalThumbs === 1 && refThumbs.length === 1){
            const ref = refThumbs[0];
            const innerW = Math.max(24, Number(groupThumbLayout.innerW || groupThumbLayout.width || SMART_GROUP_DEFAULT_WIDTH));
            const innerH = Math.max(24, Number(groupThumbLayout.innerH || groupThumbLayout.height || SMART_GROUP_DEFAULT_HEIGHT));
            const canDelete = ref.nodeId === node.id;
            return `<div class="smart-group-card has-thumbs">
                <div class="smart-group-summary"><svg class="ico" aria-hidden="true"><use href="#i-group"/></svg><span>${escapeHtml(summary)}</span></div>
                <div class="image-wrap smart-group-single-thumb ${canvasState.selectedImage.nodeId === ref.nodeId && Number(canvasState.selectedImage.index) === Number(ref.index) ? 'image-selected' : ''}" data-ref-node-id="${escapeAttr(ref.nodeId)}" data-ref-image-index="${ref.index}" data-image-index="${ref.index}" data-media-signature="${escapeAttr(`${mediaKindForItem(ref.item)}:${ref.item?.url || ''}`)}" style="--node-img-w:${innerW}px;--node-img-h:${innerH}px">${singleMediaHtml(ref.item, innerW, innerH)}${imageNameBadgeHtml(ref.item)}${imageResolutionBadgeHtml(ref.item)}${canDelete ? `<button class="mini-x image-delete" type="button" data-image-index="${ref.index}" title="${escapeHtml(tr('smart.deleteImage'))}"><svg class="ico" aria-hidden="true"><use href="#i-trash-2"/></svg></button>` : ''}${imageMarkButtonHtml(ref.item, ref.index)}</div>
            </div>`;
        }
        const groupMaxVisibleRows = (groupThumbLayout.compactMembers || []).length ? Number(groupThumbLayout.rows || 1) : SMART_GROUP_MAX_VISIBLE_ROWS;
        const visibleRows = Math.max(1, Math.min(groupMaxVisibleRows, Number(groupThumbLayout.visibleRows || groupThumbLayout.rows || 1)));
        const thumbW = BATCH_THUMB.WIDTH;
        const maxHeight = Math.max(44, Number(groupThumbLayout.gridHeight));
        return `<div class="smart-group-card has-thumbs">
            <div class="smart-group-summary"><svg class="ico" aria-hidden="true"><use href="#i-group"/></svg><span>${escapeHtml(summary)}</span></div>
            <div class="thumb-grid smart-group-thumb-grid" data-thumb-scroll="1" style="--thumb-cols:${groupThumbLayout.cols}; --thumb-size:${thumbW}px; --thumb-max-height:${maxHeight}px">${refThumbs.map(ref => {
                const canDelete = ref.nodeId === node.id;
                return `<div class="thumb-item ${canvasState.selectedImage.nodeId === ref.nodeId && Number(canvasState.selectedImage.index) === Number(ref.index) ? 'image-selected' : ''}" data-ref-node-id="${escapeAttr(ref.nodeId)}" data-ref-image-index="${ref.index}" data-image-index="${ref.index}" data-media-signature="${escapeAttr(`${mediaKindForItem(ref.item)}:${ref.item?.url || ''}`)}" style="${thumbItemStyle(ref.item, thumbW)}">${thumbMediaHtml(ref.item)}${imageNameBadgeHtml(ref.item)}${imageResolutionBadgeHtml(ref.item)}${canDelete ? `<button class="mini-x image-delete" type="button" data-image-index="${ref.index}" title="${escapeHtml(tr('smart.deleteImage'))}"><svg class="ico" aria-hidden="true"><use href="#i-trash-2"/></svg></button>` : ''}${imageMarkButtonHtml(ref.item, ref.index)}</div>`;
            }).join('')}</div>
        </div>`;
    }
    return `<div class="smart-group-card">
        <div class="smart-group-summary"><svg class="ico" aria-hidden="true"><use href="#i-group"/></svg><span>${escapeHtml(summary)}</span></div>
        ${members.length || node.chatFrame ? '' : `<div class="smart-group-empty"><svg class="ico" aria-hidden="true"><use href="#i-plus"/></svg><span>${escapeHtml(tr('smart.groupDropHint'))}</span></div>`}
    </div>`;
}
function localEditOriginalItem(node){
    const source = canvasState.nodes.find(item => item.id === node.localEditInputRoles?.originalNode);
    const items = source?.images || [];
    if(Object.hasOwn(node, 'source_media_id')){
        return items.find(item => item?.asset_id === node.source_media_id && isLocalEditOriginalItem(item));
    }
    return items.find(isLocalEditOriginalItem);
}
function localEditOriginalUnavailableText(node){
    return tr(Object.hasOwn(node, 'source_media_id') ? 'smart.localEditPinnedOriginalUnavailable' : 'smart.localEditNeedOriginal');
}
function syncLocalEditInputRoles(node){
    const map = {originalNode:'', referenceNodes:[], promptNode:'', promptNodes:[]};
    if(!node || node.type !== NODE_TYPE_LOCAL_EDIT) return node?.localEditInputRoles || map;
    const edges = (canvas?.connections || []).filter(edge => edge?.to === node.id && edge?.kind === 'input' && ['original','references','prompt'].includes(edge?.role));
    const originalEdges = edges.filter(edge => edge.role === 'original');
    if(originalEdges.length === 1) map.originalNode = originalEdges[0].from;
    edges.forEach(edge => {
        if(edge.role === 'references' && !map.referenceNodes.includes(edge.from)) map.referenceNodes.push(edge.from);
        else if(edge.role === 'prompt' && !map.promptNodes.includes(edge.from)) map.promptNodes.push(edge.from);
    });
    map.promptNode = map.promptNodes[0] || '';
    node.localEditInputRoles = map;
    node.inputNodeIds = Array.from(new Set(edges.map(edge => edge.from).filter(Boolean)));
    const selectionAsset = node._leSelectionAsset || node.original_asset_id;
    node.original_asset_id = localEditOriginalItem(node)?.asset_id || '';
    if(selectionAsset && selectionAsset !== node.original_asset_id){
        // Saved pixel coordinates belong to the previous original, not the original role.
        node.selection = [];
        delete node._leSelectionAsset;
    }
    node.reference_asset_ids = map.referenceNodes.flatMap(id => {
        const referenceNode = canvasState.nodes.find(item => item.id === id);
        return (referenceNode?.images || []).map(image => image?.asset_id).filter(Boolean);
    }).filter((assetId, index, all) => all.indexOf(assetId) === index);
    return map;
}
function localEditFullImageRect(imageW, imageH, ratio){
    // 原图内满足精确比例的最大内接矩形（居中）。用于连接原图后的初始选区与「重置选区」，
    // 保证 modify 模式提交时后端 ±0.02 比例校验必然通过。
    if(!(imageW > 0) || !(imageH > 0) || !(ratio > 0)) return null;
    let w = imageW, h = imageW / ratio;
    if(h > imageH){ h = imageH; w = imageH * ratio; }
    const left = Math.round((imageW - w) / 2), top = Math.round((imageH - h) / 2);
    return [left, top, Math.min(imageW, Math.round(left + w)), Math.min(imageH, Math.round(top + h))];
}
function localEditHasSelection(node){
    return node.mode === 'modify'
        ? (Array.isArray(node.selection) && node.selection.length === 4 && node.selection[2] > node.selection[0] && node.selection[3] > node.selection[1])
        : (Array.isArray(node.selection) && node.selection.length >= (node.selectionType === 'polygon' ? 3 : 2));
}
function localEditBodyHtml(node){
    const roleMap = syncLocalEditInputRoles(node);
    const promptNodeIds = Array.from(new Set([...(roleMap.promptNodes || []), roleMap.promptNode].filter(Boolean)));
    const originalNode = canvasState.nodes.find(item => item.id === roleMap.originalNode);
    const originalPreviewUrl = node.original_asset_id ? projectMediaUrl(node.original_asset_id) : '';
    const promptConnected = promptNodeIds.length > 0;
    const connectedPrompt = promptNodeIds.map(id => canvasState.nodes.find(item => item.id === id))
        .map(item => String(item?.text || item?.prompt || '').trim()).filter(Boolean).join('\n\n');
    const promptValue = promptConnected ? connectedPrompt : (node.prompt || '');
    const selState = !node.original_asset_id
        ? 'needOriginal'
        : !localEditHasSelection(node) ? 'needSelection'
        : !String(node.prompt || '').trim() ? 'needPrompt'
        : node._leBusy ? 'busy'
        : node.output_asset_id ? 'done'
        : 'ready';
    const selStateText = {
        needOriginal: localEditOriginalUnavailableText(node),
        needSelection: tr('smart.localEditNeedSelection'),
        needPrompt: tr('smart.localEditNeedPrompt'),
        busy: tr('smart.localEditGenerating'),
        done: tr('smart.localEditResultReady'),
        ready: tr('smart.localEditReady')
    }[selState];
    const roleChip = (role, icon, label, filled, statusText) =>
        `<button type="button" class="local-edit-role-chip${node.localEditActiveRole === role ? ' active' : ''}${filled ? ' filled' : ''}" data-local-edit-connect-role="${role}" title="${escapeAttr(tr('smart.localEditRoleHint') + ' ' + statusText)}">${ico(icon)}<span class="local-edit-role-name">${escapeHtml(label)}</span><span class="local-edit-role-status">${escapeHtml(statusText)}</span></button>`;
    const notConnectedText = tr('smart.localEditRoleNotConnected');
    const originalStatus = originalNode ? (originalNode.title || originalNode.id) : notConnectedText;
    const referenceCount = (roleMap.referenceNodes || []).length;
    const referenceStatus = referenceCount ? trf('smart.localEditRoleReferencesCount', {n: referenceCount}) : notConnectedText;
    const promptStatus = promptConnected ? trf('smart.localEditRolePromptCount', {n: promptNodeIds.length}) : notConnectedText;
    const stage = originalPreviewUrl
        ? '<div class="local-edit-selection-stage" data-local-edit-stage><img data-local-edit-preview src="' + escapeAttr(originalPreviewUrl) + '" alt="' + escapeHtml(tr('smart.originalSelectionPreview')) + '" draggable="false"><canvas data-local-edit-selection-canvas aria-label="' + escapeHtml(tr('smart.localEditSelection')) + '"></canvas></div>'
        : '<div class="local-edit-selection-empty">' + escapeHtml(Object.hasOwn(node, 'source_media_id') ? localEditOriginalUnavailableText(node) : tr('smart.localEditConnectHint')) + '</div>';
    const stageHint = !originalPreviewUrl ? ''
        : node.mode === 'modify' ? tr('smart.localEditHintModify')
        : node.selectionType === 'polygon' ? tr('smart.localEditHintPolygon')
        : node.selectionType === 'curve' ? tr('smart.localEditHintCurve')
        : tr('smart.localEditHintFreehand');
    const resultHtml = node.images?.[0]?.asset_id
        ? '<div class="local-edit-result" data-local-edit-result><img src="' + escapeAttr(projectMediaUrl(node.images[0].asset_id)) + '" alt="' + escapeHtml(tr('smart.localEditResultTitle')) + '"></div>'
        : '';
    return `<div class="local-edit-card" data-local-edit-node="${escapeAttr(node.id)}">
        <div class="local-edit-heading">
            <span class="local-edit-heading-title"><svg class="ico" aria-hidden="true"><use href="#i-inpaint"/></svg>${escapeHtml(tr('smart.localEditTitle'))}</span>
            <div class="local-edit-mode" role="group" aria-label="${escapeHtml(tr('smart.localEditMode'))}">
                <button type="button" data-local-edit-mode="modify" class="${node.mode === 'modify' ? 'active' : ''}">${escapeHtml(tr('smart.localModify'))}</button>
                <button type="button" data-local-edit-mode="retain" class="${node.mode === 'retain' ? 'active' : ''}">${escapeHtml(tr('smart.localRetain'))}</button>
            </div>
        </div>
        <div class="local-edit-scroll">
            <div class="local-edit-roles">
                ${roleChip('original', 'node-image', tr('smart.originalImage'), Boolean(originalNode), originalStatus)}
                ${roleChip('references', 'node-image', tr('smart.referenceLabel'), referenceCount > 0, referenceStatus)}
                ${roleChip('prompt', 'scan-line', tr('smart.promptLabel'), promptConnected, promptStatus)}
            </div>
            <div class="local-edit-stage-wrap">
                ${stage}
                <div class="local-edit-stage-bar">
                    <span class="local-edit-stage-hint">${escapeHtml(stageHint)}</span>
                    ${originalPreviewUrl ? `<button type="button" class="local-edit-stage-action" data-local-edit-reset-selection>${escapeHtml(tr('smart.localEditResetSelection'))}</button>` : ''}
                </div>
            </div>
            <div class="local-edit-prompt-wrap">
                <span class="local-edit-prompt-label">${escapeHtml(tr('smart.promptLabel'))}${promptConnected ? ' · ' + escapeHtml(tr('smart.localEditPromptFromNodes')) : ''}</span>
                <textarea data-local-edit-role="prompt" ${promptConnected ? 'readonly' : ''} placeholder="${escapeHtml(tr('smart.promptPlaceholderLocal'))}">${escapeHtml(promptValue)}</textarea>
            </div>
            <div class="local-edit-params">
                ${node.mode === 'modify'
                    ? `<label>${escapeHtml(tr('smart.fixedRatio'))}<select data-local-edit-ratio><option value="1:1" ${node.aspect_ratio === '1:1' ? 'selected' : ''}>1:1</option><option value="4:3" ${node.aspect_ratio === '4:3' ? 'selected' : ''}>4:3</option><option value="16:9" ${node.aspect_ratio === '16:9' ? 'selected' : ''}>16:9</option><option value="3:4" ${node.aspect_ratio === '3:4' ? 'selected' : ''}>3:4</option></select></label>`
                    : `<label>${escapeHtml(tr('smart.freeShape'))}<select data-local-edit-shape><option value="freehand" ${node.selectionType === 'freehand' ? 'selected' : ''}>${escapeHtml(tr('smart.freehand'))}</option><option value="polygon" ${node.selectionType === 'polygon' ? 'selected' : ''}>${escapeHtml(tr('smart.polygon'))}</option><option value="curve" ${node.selectionType === 'curve' ? 'selected' : ''}>${escapeHtml(tr('smart.curve'))}</option></select></label>`}
                <label>${escapeHtml(tr('smart.generationSize'))}<select data-local-edit-size>${['1024x1024','2048x2048','4096x4096'].map(value => `<option value="${value}" ${String(node.generation_size || '1024x1024') === value ? 'selected' : ''}>${value}</option>`).join('')}</select></label>
                <label>${escapeHtml(tr('smart.resolution'))}<select data-local-edit-resolution>${['1k','2k','4k'].map(value => `<option value="${value}" ${String(node.generation_resolution || '1k') === value ? 'selected' : ''}>${value}</option>`).join('')}</select></label>
                <label>${escapeHtml(tr('smart.feather'))}<input type="number" min="0" max="256" step="1" data-local-edit-feather value="${Number(node.feather_radius || 0)}"></label>
            </div>
            ${resultHtml}
        </div>
        <div class="local-edit-footer">
            <span class="local-edit-status ${selState === 'needOriginal' || selState === 'needSelection' || selState === 'needPrompt' ? 'is-blocked' : ''}" data-local-edit-status role="status">${escapeHtml(selStateText)}</span>
            <button type="button" class="local-edit-submit" data-local-edit-submit="${escapeAttr(node.id)}" ${selState === 'needOriginal' || selState === 'needSelection' || selState === 'needPrompt' || node._leBusy ? 'disabled' : ''}>${escapeHtml(tr('smart.submitLocalEdit'))}</button>
        </div>
    </div>`;
}
function smartProjectTaskInfo(node){
    // #81：节点上是否存在项目级生成任务（图片/视频）——供占位面板渲染取消按钮与已等待时长。
    if(!node) return null;
    for(const task of smartPendingTasks(node)){
        const tid = String(task?.taskId || '');
        if(tid.startsWith('project_img_') || tid.startsWith('project_vid_')){
            return {
                taskId:tid,
                kind:tid.startsWith('project_vid_') ? 'video' : 'image',
                startedAt:Number(task?.progress?.started_at) || Number(node?.runStartedAt) || Number(task?.createdAt) || 0
            };
        }
    }
    return null;
}
async function cancelNodeGenerationTask(nodeId, button=null){
    const node = canvasState.nodes.find(item => String(item?.id || '') === String(nodeId || ''));
    const info = node ? smartProjectTaskInfo(node) : null;
    if(!info?.taskId) return;
    // #347: 取消任务不可逆——原生 confirm 换应用内对话框
    if(!(await window.ffDialog?.ask({
        title: tr('common.confirmTitle'),
        message: tr('smart.nodeCancelConfirm'),
        confirmText: tr('common.confirm'),
        cancelText: tr('common.cancel'),
        danger: true,
    }))) return;
    if(button){ button.disabled = true; button.setAttribute('aria-busy', 'true'); }
    try {
        await controlProjectImageTask('', info.taskId, 'cancel', button);
    } catch(err){
        if(button){ button.disabled = false; button.removeAttribute('aria-busy'); }
        toast(err?.message || tr('smart.nodeCancelFailed'));
    }
}
// #90：批量待出图格子 → 生成任务详情弹窗：展示当前节点全部任务
//（任务 ID / 阶段 / 进度 / 已用时），支持取消指定任务。
// 数据从 node.pendingTasks + canvas.history 现读，每秒重渲（状态签名变化时），
// 任务完成/失败后行内状态实时变化；关闭时清理定时器与事件。
let batchTaskDetailState = null; // {nodeId, cellIndex, timer, backdrop, releaseEscape}
function smartBatchTaskRows(node){
    const tasks = smartPendingTasks(node);
    const batchProgress = (tasks.find(task => task?.progress) || {}).progress || {};
    const candidatePhases = Array.isArray(batchProgress.candidate_phases) ? batchProgress.candidate_phases : [];
    return tasks.map((task, index) => {
        const taskId = String(task?.taskId || '');
        const log = (canvas?.history || []).find(item => smartHistoryTaskId(item) === taskId);
        const status = log?.status === 'failed' ? 'failed' : log?.status === 'completed' ? 'completed' : 'active';
        const phaseKey = String(task?.progress?.phase || candidatePhases[index] || '');
        const phaseIndex = Math.max(0, GENERATION_PROGRESS_PHASES.findIndex(item => item[0] === phaseKey));
        const phaseLabel = GENERATION_PROGRESS_PHASES[phaseIndex]?.[1] || phaseKey || '';
        const taskProgress = task?.progress || {};
        const startedAt = Number(taskProgress.started_at || task?.createdAt || 0);
        let progressText = '—';
        if(Number(taskProgress.current) > 0 && Number(taskProgress.total) > 0) progressText = `${taskProgress.current} / ${taskProgress.total}`;
        else if(Number(taskProgress.percent) > 0) progressText = `${Math.round(Number(taskProgress.percent))}%`;
        else if(Number(taskProgress.bytes_total) > 0) progressText = `${generationProgressBytes(taskProgress.bytes_done)} / ${generationProgressBytes(taskProgress.bytes_total)}`;
        const elapsedMs = status === 'active'
            ? (startedAt > 0 ? Math.max(0, Date.now() - startedAt) : 0)
            : (Number(taskProgress.elapsed_ms) || (startedAt > 0 ? Math.max(0, (Number(log?.finished_at) || Date.now()) - startedAt) : 0));
        return { taskId, status, phaseKey, phaseLabel, progressText, elapsedMs, isProject:/^project_(img|vid)_/.test(taskId) };
    });
}
function renderBatchTaskDetail(){
    const state = batchTaskDetailState;
    if(!state) return;
    const node = canvasState.nodes.find(item => String(item?.id || '') === state.nodeId);
    const rows = node ? smartBatchTaskRows(node) : [];
    const backdrop = state.backdrop;
    const listEl = backdrop.querySelector('[data-batch-task-detail-list]');
    if(!listEl) return;
    const total = Math.max(1, rows.length, Number(node?._batchTotal) || 0, Number(node?.pending) || 0);
    const cellEl = backdrop.querySelector('[data-batch-task-detail-cell]');
    if(cellEl) cellEl.textContent = trf('smart.batchTaskCellOf', {i: state.cellIndex + 1, n: total});
    const subEl = backdrop.querySelector('[data-batch-task-detail-sub]');
    if(subEl) subEl.textContent = trf('smart.batchTaskSub', {name: node?.title || tr('smart.nodeTitleImage'), count: rows.length});
    listEl.innerHTML = rows.length
        ? rows.map((row, index) => {
            const activeCell = index === state.cellIndex;
            const statusLabel = row.status === 'failed' ? tr('smart.failed') : row.status === 'completed' ? tr('smart.stSucceeded') : (row.phaseKey === 'queued' ? tr('smart.stQueued') : tr('smart.stRunning'));
            const statusClass = row.status === 'active' ? (row.phaseKey === 'queued' ? 'is-queued' : 'is-running') : `is-${row.status}`;
            const shortId = row.taskId.length > 30 ? `${row.taskId.slice(0, 22)}…${row.taskId.slice(-6)}` : row.taskId;
            const cancelBtn = (row.status === 'active' && row.isProject)
                ? `<button type="button" class="batch-task-detail-cancel" data-batch-task-cancel="${escapeAttr(row.taskId)}"><svg class="ico" aria-hidden="true"><use href="#i-square"/></svg><span>${escapeHtml(tr('smart.batchTaskCancel'))}</span></button>`
                : '';
            return `<div class="batch-task-detail-row${activeCell ? ' is-active' : ''}" data-batch-task-row="${index}">
                <span class="batch-task-detail-idx">${index + 1}/${rows.length}</span>
                <div class="batch-task-detail-main">
                    <div class="batch-task-detail-top">
                        <span class="batch-task-detail-status ${statusClass}">${escapeHtml(statusLabel)}</span>
                        <code class="batch-task-detail-id" title="${escapeAttr(row.taskId)}">${escapeHtml(shortId)}</code>
                    </div>
                    <div class="batch-task-detail-meta">
                        <span>${escapeHtml(tr('smart.batchTaskColStage'))} <b>${escapeHtml(row.phaseLabel || '—')}</b></span>
                        <span>${escapeHtml(tr('smart.batchTaskColProgress'))} <b>${escapeHtml(row.progressText)}</b></span>
                    </div>
                </div>
                <span class="batch-task-detail-elapsed" title="${escapeAttr(tr('smart.batchTaskColElapsed'))}">${escapeHtml(formatRunDuration(row.elapsedMs) || '0s')}</span>
                ${cancelBtn}
            </div>`;
        }).join('')
        : `<div class="batch-task-detail-empty">${escapeHtml(tr('smart.batchTaskEmpty'))}</div>`;
    listEl.querySelectorAll('[data-batch-task-cancel]').forEach(btn => {
        btn.addEventListener('click', async e => {
            e.preventDefault(); e.stopPropagation();
            const taskId = btn.dataset.batchTaskCancel;
            // #347: 原生 confirm 换应用内对话框
            if(!(await window.ffDialog?.ask({
                title: tr('common.confirmTitle'),
                message: trf('smart.batchTaskCancelConfirm', {task: taskId}),
                confirmText: tr('common.confirm'),
                cancelText: tr('common.cancel'),
                danger: true,
            }))) return;
            btn.disabled = true;
            btn.setAttribute('aria-busy', 'true');
            try {
                await controlProjectImageTask('', taskId, 'cancel', btn);
            } catch(err){
                toast(err?.message || tr('smart.nodeCancelFailed'));
                renderBatchTaskDetail();
            }
        });
    });
    const activeRow = listEl.querySelector('.batch-task-detail-row.is-active');
    if(activeRow) activeRow.scrollIntoView({block:'nearest'});
    refreshIcons(listEl);
}
function openBatchTaskDetail(nodeId, cellIndex=0){
    const node = canvasState.nodes.find(item => String(item?.id || '') === String(nodeId || ''));
    if(!node) return;
    closeBatchTaskDetail();
    const backdrop = document.createElement('div');
    backdrop.id = 'smartBatchTaskDetailBackdrop';
    backdrop.className = 'batch-task-detail-backdrop';
    backdrop.innerHTML = `<div class="batch-task-detail-dialog" role="dialog" aria-modal="true" aria-labelledby="smartBatchTaskDetailTitle">
        <div class="batch-task-detail-head">
            <h3 id="smartBatchTaskDetailTitle">${escapeHtml(tr('smart.batchTaskDetailTitle'))}<span class="batch-task-detail-cell" data-batch-task-detail-cell></span></h3>
            <button type="button" class="batch-task-detail-close" data-batch-task-detail-close aria-label="${escapeAttr(tr('common.close'))}"><svg class="ico" aria-hidden="true"><use href="#i-x"/></svg></button>
        </div>
        <p class="batch-task-detail-sub" data-batch-task-detail-sub></p>
        <div class="batch-task-detail-list" data-batch-task-detail-list></div>
    </div>`;
    // #249：Escape 栈——不再单独挂 document 捕获监听，统一由栈结算最顶层。
    const releaseEscape = window.FireflyEscapeStack?.push(() => closeBatchTaskDetail(), 'batch-task-detail') || (() => {});
    batchTaskDetailState = {nodeId: String(node.id), cellIndex, timer:null, backdrop, releaseEscape};
    backdrop.addEventListener('click', e => { if(e.target === backdrop) closeBatchTaskDetail(); });
    backdrop.querySelector('[data-batch-task-detail-close]').addEventListener('click', e => { e.stopPropagation(); closeBatchTaskDetail(); });
    document.body.appendChild(backdrop);
    renderBatchTaskDetail();
    batchTaskDetailState.timer = setInterval(renderBatchTaskDetail, 1000);
    refreshIcons(backdrop);
}
function closeBatchTaskDetail(){
    const state = batchTaskDetailState;
    if(!state) return;
    batchTaskDetailState = null;
    if(state.timer) clearInterval(state.timer);
    state.releaseEscape?.();
    state.backdrop.remove();
}
setInterval(() => {
    // #81：轻量秒级刷新占位面板的「已等待」文案（只改文本节点，不触发画布重渲）。
    document.querySelectorAll('[data-elapsed-since]').forEach(el => {
        const since = Number(el.dataset.elapsedSince);
        if(!since) return;
        const sec = Math.max(0, Math.floor((Date.now() - since) / 1000));
        el.textContent = sec < 60 ? tr('canvas.taskElapsedSec').replace('{n}', String(sec)) : sec < 3600 ? tr('canvas.taskElapsedMin').replace('{n}', String(Math.floor(sec / 60))) : tr('canvas.taskElapsedHour').replace('{n}', String(Math.floor(sec / 3600)));
    });
}, 1000);
function generationPlaceholderHtml(layout, count=1, queued=false, progress={}, completedImgs=[], candidatePhases=[], taskInfo=null, nodeId=''){
    // #90：待出图格子可点击 → 任务详情弹窗（nodeId 空时不挂点击属性）。
    // 占位数量按真实并发数渲染（上限 8），与 pendingBoxSize 的网格公式保持一致，
    // 避免「8 张并发只显示 4 个占位」以及框尺寸与网格不一致。
    const total = Math.max(1, Math.min(8, Number(count) || 1));
    const label = queued ? tr('smart.queuedWaiting') : tr('canvas.generating');
    const normalizedProgress = Object.keys(progress || {}).length ? progress : {phase:queued ? 'queued' : 'provider_generating', label:queued ? tr('smart.phaseQueued') : tr('smart.phaseProviderGenerating'), phase_index:queued ? 0 : 3, phase_count:6};
    // #81：项目级任务（图片/视频）在占位面板上直接提供取消按钮 + 已等待时长，
    // 不必进生图历史抽屉找按钮；长视频渲染时不再「无限干等无任何反馈」。
    let cancelBtnHtml = '';
    let elapsedHtml = '';
    if(taskInfo?.taskId){
        cancelBtnHtml = `<button type="button" class="generation-cancel-btn" data-node-cancel-task="${escapeAttr(taskInfo.taskId)}" title="${escapeAttr(tr('smart.nodeCancelTaskTitle'))}"><svg class="ico" aria-hidden="true"><use href="#i-square"/></svg><span>${escapeHtml(tr('smart.nodeCancelTask'))}</span></button>`;
        if(Number(taskInfo.startedAt) > 0) elapsedHtml = `<span class="generation-placeholder-elapsed" data-elapsed-since="${Number(taskInfo.startedAt)}"></span>`;
    }
    const copy = `<div class="generation-placeholder-panel"><span class="generation-placeholder-copy"><span class="generation-placeholder-spinner" aria-hidden="true"></span><span>${escapeHtml(label)}</span>${elapsedHtml}</span>${generationStageProgressHtml(normalizedProgress)}${cancelBtnHtml}</div>`;
    if(total === 1){
        if(completedImgs[0]){
            const first = imageForDisplay(completedImgs[0]);
            if(first?.url) return `<div class="loading-cell single filled generation-filled-cell" style="width:100%;height:100%" data-image-index="0">${thumbMediaHtml(first)}</div>`;
        }
        // node-body 已包含外边距；不能再用节点外框尺寸，否则占位框越界。
        return `<div class="loading-cell single generation-placeholder${queued ? ' queued' : ''}${nodeId ? ' batch-cell-clickable' : ''}" style="width:100%;height:100%" role="status" aria-label="${escapeAttr(label)}"${nodeId ? ` data-batch-cell-detail="${escapeAttr(nodeId)}" data-batch-cell-index="0" title="${escapeAttr(tr('smart.batchTaskCellHint'))}"` : ''}>${copy}</div>`;
    }
    // 占位与结果共用固定格子尺寸，不能用 1fr 拉伸。
    const grid = getBatchThumbGridSize(total);
    const cols = grid.cols;
    const rows = grid.rows;
    // 每张候选的真实阶段（后端 progress.candidate_phases）：按格显示各自进度。
    const phases = Array.isArray(candidatePhases) ? candidatePhases.map(phase => String(phase || '')) : [];
    const cells = Array.from({length:total}).map((_, index) => {
        const done = completedImgs[index];
        const doneImg = done ? imageForDisplay(done) : null;
        if(doneImg?.url){
            return `<div class="loading-cell filled generation-filled-cell" data-image-index="${index}" role="img" aria-label="${escapeAttr(`${index + 1}/${total}`)}">${thumbMediaHtml(doneImg)}</div>`;
        }
        // #90：待出图格子（未写回）挂点击属性 → 打开任务详情弹窗。
        const cellDetail = nodeId ? ` data-batch-cell-detail="${escapeAttr(nodeId)}" data-batch-cell-index="${index}" title="${escapeAttr(tr('smart.batchTaskCellHint'))}"` : '';
        const cellPhase = phases[index] || '';
        if(cellPhase && cellPhase !== 'completed'){
            const stageIndex = Math.max(0, GENERATION_PROGRESS_PHASES.findIndex(item => item[0] === cellPhase));
            const stageLabel = GENERATION_PROGRESS_PHASES[stageIndex]?.[1] || cellPhase;
            const stageSegments = GENERATION_PROGRESS_PHASES.map(([key, title], stageIdx) => `<span class="cell-stage-seg${stageIdx < stageIndex ? ' done' : stageIdx === stageIndex ? ' active' : ''}" title="${escapeAttr(title)}"></span>`).join('');
            return `<div class="loading-cell generation-placeholder cell-with-stage${nodeId ? ' batch-cell-clickable' : ''}"${cellDetail} role="status" aria-label="${escapeAttr(stageLabel)}"><div class="generation-placeholder-panel cell-stage-panel"><span class="cell-stage-label">${escapeHtml(stageLabel)}</span><span class="cell-stage-track" aria-hidden="true">${stageSegments}</span></div></div>`;
        }
        // 状态面板只放底部整宽状态条，避免在每个格子里重复挤占图片区。
        return `<div class="loading-cell generation-placeholder${nodeId ? ' batch-cell-clickable' : ''}"${cellDetail} role="status" aria-label="${escapeAttr(label)}"><span class="generation-placeholder-idx">${index + 1}/${total}</span></div>`;
    }).join('');
    // 计时仅由节点右上角徽标显示；状态条重复计时会挤掉阶段名。
    const statusbar = `<div class="batch-statusbar" role="status" aria-label="${escapeAttr(label)}"><span class="generation-placeholder-spinner" aria-hidden="true"></span><span class="batch-statusbar-label">${escapeHtml(label)}</span><span class="batch-statusbar-stage">${generationStageProgressHtml(normalizedProgress)}</span>${cancelBtnHtml}</div>`;
    // A frame member may use smaller cells; reuse the same geometry as the completed grid.
    const w = layout.batchThumbHeight ? layout.thumb : BATCH_THUMB.WIDTH;
    const h = layout.batchThumbHeight || BATCH_THUMB.HEIGHT;
    return `<div class="pending-batch-stack"><div class="loading-skeleton generation-placeholder-grid" style="grid-template-columns:repeat(${cols}, ${w}px);grid-template-rows:repeat(${rows}, ${h}px);gap:${layout.batchGap ?? BATCH_THUMB.GAP}px;width:100%;box-sizing:border-box;justify-content:center;align-content:center">${cells}</div>${statusbar}</div>`;
}
const projectVideoQueries = new Map();

function projectVideoFailure(nodeId, {ignoreUnsent=false}={}){
    if(canvas?.format !== 'firefly-canvas-v1') return null;
    let latest = null;
    for(const row of canvas.history || []){
        if(row?.type !== 'online-video' || row.result_node_id !== nodeId || (ignoreUnsent && row.code === 'video_registration_unsent')) continue;
        const at = record => Number(record.completed_at || record.created_at || record.createdAt || 0);
        if(!latest || at(row) > at(latest)) latest = row;
    }
    return latest;
}

async function askProjectVideoCharge(nodeId, receipt){
    const dialog = document.getElementById('projectVideoChargeDialog');
    if(!dialog || dialog.open) return false;
    const projectId = canvasId;
    const recover = dialog.querySelector('[value="recover"]');
    recover.disabled = receipt.can_recover !== true || !String(receipt.task_id || '').startsWith('project_vid_');
    recover.title = recover.disabled ? tr('smart.projectVideoNoReceipt') : '';
    dialog.returnValue = 'stay';
    const closed = new Promise(resolve => dialog.addEventListener('close', () => resolve(dialog.returnValue), {once:true}));
    dialog.showModal();
    const choice = await closed;
    if(canvasId !== projectId || !canvasState.nodes.some(node => node.id === nodeId)) return false;
    if(choice === 'recover' && !recover.disabled) void recoverProjectVideo(nodeId, receipt.task_id);
    return choice === 'submit';
}

function projectVideoFailureHtml(node, receipt){
    const query = projectVideoQueries.get(projectImageTaskUrl(receipt.task_id));
    const label = receipt.code === 'video_registration_unsent' ? tr('smart.projectVideoUnsent')
        : query ? tr('smart.projectVideoRetrieving') : receipt.error || tr('smart.generationFailed');
    const action = query ? 'cancel' : 'retrieve';
    const button = receipt.can_recover === true && String(receipt.task_id || '').startsWith('project_vid_')
        ? `<button type="button" class="generation-failed-url" data-project-video-receipt="${escapeAttr(receipt.task_id)}" data-project-video-action="${action}" ${query && (!query.admitted || query.stopping) ? 'disabled' : ''}>${escapeHtml(tr(query ? 'smart.projectVideoCancelQuery' : 'smart.projectVideoRetrieve'))}</button>` : '';
    const retry = receipt.code === 'video_registration_unsent'
        ? `<button type="button" class="generation-failed-retry" data-project-video-retry="${escapeAttr(node.id)}">${escapeHtml(tr('smart.regenerate'))}</button>` : '';
    const overlay = smartNodeHasDisplayResult(node) || node.pending;
    return `<div class="project-video-receipt${overlay ? ' project-video-receipt-overlay' : ''}"><span role="status">${escapeHtml(label)}</span>${button}${retry}</div>`;
}

async function readProjectVideoQuery(url, method='GET'){
    const response = await fetch(url, {method, signal:AbortSignal.timeout(15000)});
    const task = await response.json();
    if(!response.ok) throw new Error(apiErrorMessage(task, tr('smart.queryFailed')));
    return task;
}

async function recoverProjectVideo(nodeId, taskId){
    if(canvas?.format !== 'firefly-canvas-v1' || !String(taskId || '').startsWith('project_vid_')) return;
    const projectId = canvasId;
    const url = projectImageTaskUrl(taskId);
    if(projectVideoQueries.has(url)) return;
    const state = {admitted:false, stopping:false};
    const current = () => canvasId === projectId && projectVideoQueries.get(url) === state
        && canvasState.nodes.some(node => node.id === nodeId);
    projectVideoQueries.set(url, state);
    render();
    try {
        let task = await readProjectVideoQuery(`${url}?recover=1`);
        while(current() && !state.stopping && task.task_id === taskId && task.status === 'running' && task.resuming === true){
            // Only an admitted manual lookup may use /cancel; it must never stop a new paid task.
            if(!state.admitted){ state.admitted = task.can_recover === true; render(); }
            await sleep(1000);
            if(!current() || state.stopping) return;
            task = await readProjectVideoQuery(url);
        }
        if(current() && !state.stopping){
            await mergeReloadCanvasNow(projectId);
            if(current() && task.status === 'failed') toast((task.error || tr('smart.queryFailed')).slice(0, 160));
        }
    } catch(error){
        if(current() && !state.stopping) toast(error?.message || tr('smart.queryFailed'));
    } finally {
        const visible = current();
        if(!state.stopping && projectVideoQueries.get(url) === state){
            projectVideoQueries.delete(url);
            if(visible) render();
        }
    }
}

async function cancelProjectVideoRecovery(taskId){
    const projectId = canvasId;
    const url = projectImageTaskUrl(taskId);
    const state = projectVideoQueries.get(url);
    if(!state?.admitted || state.stopping) return;
    state.stopping = true;
    render();
    try {
        await readProjectVideoQuery(`${url}/cancel`, 'POST');
    } catch(error){
        if(canvasId === projectId) toast(error?.message || tr('smart.queryFailed'));
    } finally {
        projectVideoQueries.delete(url);
        if(canvasId === projectId){
            await mergeReloadCanvasNow(projectId);
            if(canvasId === projectId) render();
        }
    }
}

function nodeBodyHtml(node, layout, recoveries=[]){
    if(isSmartAgentTaskNode(node)) return agentTaskNodeBodyHtml(node);
    if(node.type === NODE_TYPE_GROUP) return smartGroupBodyHtml(node);
    if(isSmartConversationNode(node)) return conversationNodeBodyHtml(node);
    if(isSmartAgentNode(node)) return agentNodeBodyHtml(node);
    if(node.type === NODE_TYPE_PROMPT) return promptNodeBodyHtml(node);
    if(node.type === NODE_TYPE_LOOP) return smartLoopBodyHtml(node);
    if(node.type === NODE_TYPE_LOCAL_EDIT) return localEditBodyHtml(node);
    const imgs = (node.images || []).map(imageForDisplay);
    const videoFailure = projectVideoFailure(node.id);
    const showVideoFailure = videoFailure?.status === 'failed' && (!smartNodeHasDisplayResult(node)
        || videoFailure.can_recover === true || videoFailure.code === 'video_registration_unsent');
    const videoCard = showVideoFailure ? projectVideoFailureHtml(node, videoFailure) : '';
    const recoveryOverlay = videoCard + (recoveries.length ? projectImageRecoveryActionsHtml(node, recoveries, true) : '');
    if(videoCard && !imgs.length && !node.pending) return recoveryOverlay;
    const retrievalBody = window.canvasResultRetrieval?.nodeHtml(node, layout, (source, index, style) => {
        const img = imageForDisplay(source);
        return `<div class="thumb-item has-outside-image-name ${canvasState.selectedImage.nodeId === node.id && canvasState.selectedImage.index === index ? 'image-selected' : ''}" data-image-index="${index}" data-output-id="${escapeAttr(img?.output_id || '')}" data-asset-id="${escapeAttr(img?.asset_id || '')}" data-media-signature="${escapeAttr(`${mediaKindForItem(img)}:${img?.url || ''}`)}" style="${style}">${thumbMediaHtml(img)}${imageNameBadgeHtml(img, {outside:true})}${imageResolutionBadgeHtml(img)}<button class="mini-x image-delete" type="button" data-image-index="${index}" title="${escapeAttr(tr('smart.deleteImage'))}">${ico('trash-2')}</button>${imageMarkButtonHtml(img,index)}</div>`;
    });
    if(retrievalBody) return recoveryOverlay + retrievalBody;
    const recoverTask = smartRecoverableImageTask(node);
    if(recoverTask && imgs.length === 0){
        return recoveryOverlay + imageTaskRecoverBodyHtml(node, recoverTask, layout);
    }
    const [failure] = !node.pending && !smartPendingTasks(node).length ? smartFailedGenerationTasks(node) : [];
    if(failure && imgs.length === 0) return failedGenerationBodyHtml(node, failure, layout, recoveries);
    if(node.queued && imgs.length === 0 && !node.pending){
        const queuedProgress = smartPendingTasks(node).find(task => task?.progress)?.progress || {};
        return recoveryOverlay + generationPlaceholderHtml(layout, 1, true, queuedProgress, [], [], smartProjectTaskInfo(node), node.id);
    }
    if(node.pending){
        // 按提交时固化的 _batchTotal 渲染占位格，写回期间格子数和几何不变，已写回的图按序填入。
        const count = Math.max(1, Math.min(8, Number(node?._batchTotal) || Number(node.pending) || 1));
        const progress = smartPendingTasks(node).find(task => task?.progress)?.progress || {};
        const completed = (imgs || []).slice(0, count);
        const candidatePhases = Array.isArray(progress?.candidate_phases) ? progress.candidate_phases : [];
        return recoveryOverlay + generationPlaceholderHtml(layout, count, false, progress, completed, candidatePhases, smartProjectTaskInfo(node), node.id);
    }
    if(imgs.length > 1 || (imgs.length === 1 && Number(node?._batchTotal) > 1)){
        const visibleRows = Math.max(1, Math.min(MEDIA_GROUP_MAX_VISIBLE_ROWS, Number(layout.visibleRows || layout.rows || 1)));
        const maxHeight = Number(layout.gridHeight) || mediaGroupGridHeight(imgs, layout.cols, visibleRows, layout.thumb);
        // 固化比例（_generationAspect）存在时，缩略格尺寸锁定为 thumb×cellH，
        // 图在格内 contain 居中——行高不再由图片自身比例决定，卡片尺寸与占位阶段一致。
        // 批量节点没有固化比例时（旧数据），按批量缩略格规范 4:3 兑底。
        const fixedAspect = node?._generationAspect || (Number(node?._batchTotal) > 1 ? {w:BATCH_THUMB.ASPECT.w, h:BATCH_THUMB.ASPECT.h} : null);
        // 批量结果格与占位格共用几何；历史抽屉不共享这套尺寸。
        const isBatchSpec = Boolean(layout.batchThumbHeight) || Number(layout.thumb) === BATCH_THUMB.WIDTH && (fixedAspect && Number(fixedAspect.w) > 0 && Number(fixedAspect.h) > 0);
        const fixedCellH = isBatchSpec ? (layout.batchThumbHeight || BATCH_THUMB.HEIGHT) : (fixedAspect && Number(fixedAspect.w) > 0 && Number(fixedAspect.h) > 0) ? Math.round(layout.thumb * Number(fixedAspect.h) / Math.max(1, Number(fixedAspect.w))) : 0;
        const thumbItemStyleFor = img => fixedCellH > 0 ? `--thumb-w:${layout.thumb}px;--thumb-h:${fixedCellH}px` : thumbItemStyle(img, layout.thumb);
        const gridGapStyle = isBatchSpec ? `; gap:${layout.batchGap ?? BATCH_THUMB.GAP}px` : '';
        // 自然比例列宽必须与 imageLayout 的实际列宽一致；固化比例使用等宽列。
        const gridColStyle = (fixedCellH > 0 || !Array.isArray(layout.colWidths) || layout.colWidths.length !== layout.cols) ? '' : `grid-template-columns:${layout.colWidths.map(w => `${Math.round(w)}px`).join(' ')};`;
        // 批量生图终态（未运行中）若只成功部分张数：补齐缺失的格子为虚线空位，
        // 让网格几何与占位/生图阶段完全一致，避免 3/8 时只浮 3 张图、框内大片空白。
        const batchSlots = !node.pending && Number(node?._batchTotal) > 1 ? Math.min(8, Number(node._batchTotal)) : 0;
        const missingSlots = isBatchSpec && fixedCellH > 0 ? Math.max(0, batchSlots - imgs.length) : 0;
        const emptySlotHtml = Array.from({length: missingSlots}).map(() => `<div class="thumb-empty-slot" style="--thumb-w:${layout.thumb}px;--thumb-h:${fixedCellH}px" aria-hidden="true"></div>`).join('');
        return `${recoveryOverlay}<div class="thumb-grid" data-thumb-scroll="1" style="${gridColStyle}--thumb-cols:${layout.cols}; --thumb-size:${layout.thumb}px; --thumb-max-height:${maxHeight}px${gridGapStyle}">${imgs.map((img, i) => `<div class="thumb-item has-outside-image-name ${canvasState.selectedImage.nodeId === node.id && canvasState.selectedImage.index === i ? 'image-selected' : ''}" data-image-index="${i}" data-output-id="${escapeAttr(img?.output_id || '')}" data-asset-id="${escapeAttr(img?.asset_id || '')}" data-media-signature="${escapeAttr(`${mediaKindForItem(img)}:${img?.url || ''}`)}" style="${thumbItemStyleFor(img)}">${thumbMediaHtml(img)}${imageNameBadgeHtml(img, {outside:true})}${imageResolutionBadgeHtml(img)}<button class="mini-x image-delete" type="button" data-image-index="${i}" title="${escapeHtml(tr('smart.deleteImage'))}"><svg class="ico" aria-hidden="true"><use href="#i-trash-2"/></svg></button>${imageMarkButtonHtml(img, i)}</div>`).join('')}${emptySlotHtml}</div>`;
    }
    if(imgs[0]) return `${recoveryOverlay}<div class="image-wrap has-outside-image-name ${canvasState.selectedImage.nodeId === node.id && canvasState.selectedImage.index === 0 ? 'image-selected' : ''}" data-image-index="0" data-output-id="${escapeAttr(imgs[0]?.output_id || '')}" data-asset-id="${escapeAttr(imgs[0]?.asset_id || '')}" data-media-signature="${escapeAttr(`${mediaKindForItem(imgs[0])}:${imgs[0]?.url || ''}`)}" style="--node-img-w:${layout.width}px;--node-img-h:${layout.height}px">${singleMediaHtml(imgs[0], layout.width, layout.height)}${imageNameBadgeHtml(imgs[0], {outside:true})}${imageResolutionBadgeHtml(imgs[0])}<button class="mini-x image-delete" type="button" data-image-index="0" title="${escapeHtml(tr('smart.deleteImage'))}"><svg class="ico" aria-hidden="true"><use href="#i-trash-2"/></svg></button>${imageMarkButtonHtml(imgs[0], 0)}</div>`;
    return `${recoveryOverlay}<div class="node-drop" data-upload-action="files">
        <span class="upload-node-main"><svg class="ico" aria-hidden="true"><use href="#i-upload"/></svg></span>
        <span class="upload-node-title">${escapeHtml(tr('smart.createImportNode'))}</span>
        <span class="upload-node-sub">${escapeHtml(tr('smart.uploadNodeHint'))}</span>
    </div>`;
}
function smartRecoverableImageTask(node){
    const fromPending = smartPendingTasks(node).find(task => task.failed && task.recoverTaskId) || null;
    if(fromPending) return fromPending;
    if(!Array.isArray(node?.recoveredGenerationTasks)) return null;
    return node.recoveredGenerationTasks.find(task => task.failed && task.recoverTaskId) || null;
}
function projectImageRecoveryButtonHtml(node, task, title=''){
    const querying = Boolean(task.querying);
    const label = tr(querying ? 'smart.queryingEllipsis' : 'smart.recoverImageResult');
    const copy = title ? (querying ? `${title} · ${label}` : title) : label;
    const text = task.statusUnavailable && !querying ? `${tr('smart.queryFailed')} · ${copy}` : copy;
    return `<button type="button" class="generation-failed-url" data-image-task-query="${escapeAttr(node.id)}" data-task-id="${escapeAttr(task.taskId)}" ${querying ? 'disabled' : ''}>${ico(querying ? 'loader-2' : 'download')}<span>${escapeHtml(text)}</span></button>`;
}
function projectImageRecoveryActionsHtml(node, tasks, overlay=false){
    if(!tasks.length) return '';
    const position = overlay ? 'style="position:absolute;top:8px;left:8px;z-index:8;max-width:calc(100% - 16px)"' : '';
    if(tasks.length === 1){
        const button = projectImageRecoveryButtonHtml(node, tasks[0]);
        return overlay ? `<div ${position}>${button}</div>` : button;
    }
    // #543：失败卡只说明最近一单，其他已付费的原单仍须能按 ID 单独取回。
    const label = `${tr('smart.recoverImageResult')} (${tasks.length})`;
    const summary = tasks.some(task => task.statusUnavailable) ? `${tr('smart.queryFailed')} · ${label}` : label;
    return `<details data-image-recovery-list ${position}>
        <summary class="generation-failed-url">${escapeHtml(summary)}${ico('chevron-down')}</summary>
        <div data-thumb-scroll="1" style="display:grid;justify-items:start;max-height:96px;overflow:auto">
            ${tasks.map(task => projectImageRecoveryButtonHtml(node, task, trf('smart.taskIdLabel', {id:task.taskId.replace(/^project_img_/, '')}))).join('')}
        </div>
    </details>`;
}
function failedGenerationBodyHtml(node, latest, layout, recoveries){
    const error = String(latest.error || tr('smart.errRunFailed')).slice(0, 200);
    return `<div class="loading-cell single generation-failed" style="width:${layout.width}px;height:${layout.height}px" role="status" aria-label="${escapeHtml(tr('smart.generationFailed'))}">
        <div class="generation-failed-panel">
            <span class="generation-failed-icon"><svg class="ico" aria-hidden="true"><use href="#i-triangle-alert"/></svg></span>
            <span class="generation-failed-title">${escapeHtml(tr('smart.generationFailed'))}</span>
            <span class="generation-failed-error">${escapeHtml(error)}</span>
            <div class="generation-failed-actions">
                ${projectImageRecoveryActionsHtml(node, recoveries)}
                ${latest.statusUnavailable ? '' : `<button type="button" class="generation-failed-retry" data-image-task-retry="${escapeAttr(node.id)}" data-task-id="${escapeAttr(latest.taskId || '')}"><svg class="ico" aria-hidden="true"><use href="#i-refresh-cw"/></svg><span>${escapeHtml(tr('smart.regenerate'))}</span></button>`}
                <button type="button" class="generation-failed-url" data-image-task-url="${escapeAttr(node.id)}"><svg class="ico" aria-hidden="true"><use href="#i-link"/></svg><span>${escapeHtml(tr('smart.manualUrlFill'))}</span></button>
            </div>
        </div>
    </div>`;
}
function imageTaskRecoverBodyHtml(node, task, layout){
    const querying = Boolean(task.querying);
    const failedCount = smartPendingTasks(node).filter(item => item.failed && item.recoverTaskId).length
        + (Array.isArray(node.recoveredGenerationTasks) ? node.recoveredGenerationTasks.filter(item => item.failed && item.recoverTaskId).length : 0);
    const title = querying ? tr('smart.querying') : tr('smart.taskNotLost');
    const sub = failedCount > 1 ? trf('smart.moreTasksToQuery', {n: failedCount}) : trf('smart.taskIdLabel', {id: task.recoverTaskId || ''});
    return `<div class="task-pending-cell loading-cell single" style="width:100%;height:100%">
        <div class="task-pending-overlay">
            <div class="task-pending-spinner">${ico(querying ? 'loader-2' : 'refresh-cw')}</div>
            <div class="task-pending-text">${escapeHtml(title)}</div>
            <div class="task-pending-sub">${escapeHtml(sub)}</div>
            <button class="task-pending-query" type="button" data-image-task-query="${escapeAttr(node.id)}" data-task-id="${escapeAttr(task.taskId)}" ${querying ? 'disabled' : ''}>${ico(querying ? 'loader-2' : 'refresh-cw')}<span>${querying ? tr('smart.queryingEllipsis') : tr('smart.queryResult')}</span></button>
        </div>
    </div>`;
}
function smartNodeToolbarImageIndex(node){
    const images = node?.images || [];
    if(canvasState.selectedImage.nodeId === node?.id){
        const index = Number(canvasState.selectedImage.index);
        if(Number.isFinite(index) && index >= 0 && index < images.length) return index;
    }
    return 0;
}
const smartImageToolbar = window.CanvasImageToolbar?.create();
let smartImageToolbarHost = null;
let smartImageToolbarProject = '';
let smartImageToolbarSignature = '';
let smartImageToolbarPsConnected = null;
let smartImageToolbarPsRequest = null;

function smartImageToolbarMedia(node){
    const index = smartNodeToolbarImageIndex(node);
    const source = node.images?.[index];
    const item = imageForDisplay(source) || source;
    return {index, source, item, kind:item?.url ? mediaKindForItem(item) : (source?.kind || source?.media_kind || 'image')};
}
function smartImageToolbarCanEdit(node, {source}){
    if(!imageToolNodeEditable(node) || !imageToolIsImage(source) || source.role === 'mask') return false;
    try{
        return Boolean(imageToolItemAssetId(imageToolScope(), source));
    }catch{
        return false;
    }
}
function smartImageToolbarAnchor({imageOnly=false, bounds=null}={}){
    const ids = selectedNodeIds();
    const multi = ids.length > 1;
    const primaryIds = [canvasState.selectedId, canvasState.selectedImage.nodeId].filter(id => ids.includes(id));
    for(const id of new Set([...primaryIds, ...ids])){
        const node = canvasState.nodes.find(entry => entry.id === id);
        if(!isSmartImageNode(node) || isSmartGroupCompactMember(node)) continue;
        const media = smartImageToolbarMedia(node);
        if(!media.item?.url && !media.source?.asset_id) continue;
        if((imageOnly || multi) && !smartImageToolbarCanEdit(node, media)) continue;
        const anchor = world.querySelector(`.image-node[data-id="${CSS.escape(id)}"]`);
        if(!anchor) continue;
        if(bounds){
            const rect = anchor.getBoundingClientRect();
            if(!rect.width || !rect.height || rect.right <= bounds.left || rect.left >= bounds.right || rect.bottom <= bounds.top || rect.top >= bounds.bottom) continue;
        }
        return {node, anchor, media, multi};
    }
    return null;
}
function smartImageToolbarActions(node, media, multi){
    const {source, item, kind} = media;
    const image = kind === 'image' && source?.role !== 'mask';
    const projectImage = smartImageToolbarCanEdit(node, media);
    const oneImage = image && Boolean(item?.url) && !multi;
    const imageCount = (node.images || []).filter(img => {
        const display = imageForDisplay(img) || img;
        return display?.url && mediaKindForItem(display) === 'image' && img?.role !== 'mask';
    }).length;
    const flip = tr('imageToolbar.flipHorizontal');
    const vertical = tr('imageToolbar.flipVertical');
    const status = tr(smartImageToolbarPsConnected === true ? 'globalSettings.photoshopConnected'
        : smartImageToolbarPsConnected === false ? 'globalSettings.photoshopDisconnected' : 'globalSettings.statusUnknown');
    return [
        {key:'preview', icon:'eye', label:tr('smart.modePreview'), enabled:Boolean(item?.url) && (kind === 'image' || kind === 'video')},
        {key:'crop', icon:'crop', label:tr('smart.nodeToolbarCrop'), enabled:oneImage},
        {key:'flip', icon:'flip-horizontal', label:flip, title:`${flip} (Shift+H)`, enabled:projectImage},
        {key:'color', icon:'sliders-horizontal', label:tr('imageToolbar.color'), enabled:projectImage && Boolean(item?.url)},
        {key:'local-edit', icon:'inpaint', label:tr('smart.localEditTitle'), enabled:oneImage && isLocalEditOriginalItem(source)},
        {key:'outpaint', icon:'expand', label:tr('smart.nodeToolbarOutpaint'), enabled:oneImage},
        {key:'brush', icon:'paintbrush', label:tr('smart.nodeToolbarBrush'), enabled:oneImage},
        {key:'grid', icon:'grid-3x3', label:tr(imageCount > 1 ? 'smart.nodeToolbarGridJoin' : 'smart.nodeToolbarGridSplit'), enabled:oneImage},
        {key:'flip-vertical', icon:'flip-vertical', label:vertical, title:`${vertical} (Shift+V)`, enabled:projectImage},
        {key:'restore', icon:'undo-2', label:tr('imageToolbar.restore'), enabled:projectImage && !multi && Boolean(imageToolColorProvenance(source))},
        {key:'download', icon:'download', label:tr('smart.nodeDownload'), enabled:!multi},
        {key:'send-ps', icon:'send', label:tr('smart.nodeToolbarSendPs'), enabled:image && Boolean(source?.asset_id) && !multi && smartImageToolbarPsConnected === true, status}
    ];
}
async function refreshSmartImageToolbarPhotoshop(){
    if(smartImageToolbarPsRequest) return;
    // #514: the only existing status API also checks CLI providers; query on More, not on canvas renders.
    smartImageToolbarPsConnected = null;
    scheduleSmartNodeFloatingMenuPosition();
    smartImageToolbarPsRequest = fetch('/api/global-settings', {cache:'no-store'});
    try{
        const response = await smartImageToolbarPsRequest;
        const connected = response.ok ? (await response.json())?.photoshop?.connected : null;
        smartImageToolbarPsConnected = typeof connected === 'boolean' ? connected : null;
    }catch{
        smartImageToolbarPsConnected = null;
    }finally{
        smartImageToolbarPsRequest = null;
        scheduleSmartNodeFloatingMenuPosition();
    }
}
function mountSmartImageToolbar(){
    if(smartImageToolbarHost) return smartImageToolbarHost;
    // The world DOM is rebuilt on edits. Keeping the toolbar in screen space preserves focus and physical size.
    const host = document.createElement('div');
    host.id = 'smartImageToolbarHost';
    shell.prepend(host);
    smartImageToolbar.bind(host, {run:runSmartNodeToolbarAction, translate:tr});
    host.addEventListener('focus', event => {
        // Color restores focus to its positioning anchor, not to a new tab stop.
        if(event.target === host.firstElementChild){
            event.target.querySelector('[role="toolbar"] [tabindex="0"]')?.focus({preventScroll:true});
        }
    }, true);
    host.addEventListener('contextmenu', event => {
        event.preventDefault();
        event.stopPropagation();
    });
    let openPopup = null;
    let releasePopupEscape;
    const popupObserver = new MutationObserver(() => {
        const popup = host.querySelector('[data-image-toolbar-popup]:not([hidden])');
        if(popup === openPopup) return;
        releasePopupEscape?.();
        releasePopupEscape = undefined;
        openPopup = popup;
        const kind = popup?.dataset.imageToolbarPopup;
        if(!kind) return;
        const trigger = host.querySelector(`[data-image-toolbar-toggle="${kind}"]`);
        releasePopupEscape = window.FireflyEscapeStack?.push(() => trigger?.click(), 'image-toolbar-popup');
        if(kind === 'more'){
            const selection = smartImageToolbarAnchor();
            if(selection && !selection.multi && selection.media.kind === 'image' && selection.media.source?.asset_id){
                void refreshSmartImageToolbarPhotoshop();
            }
        }
    });
    popupObserver.observe(host, {subtree:true, childList:true, attributes:true, attributeFilter:['hidden']});
    const visibilityObserver = new MutationObserver(scheduleSmartNodeFloatingMenuPosition);
    visibilityObserver.observe(document.body, {attributes:true, attributeFilter:['class']});
    visibilityObserver.observe(imageEditModal, {attributes:true, attributeFilter:['class']});
    smartImageToolbarHost = host;
    return host;
}
function patchSmartImageToolbar(menu, fresh){
    // Keep the renderer's session and roving stops, but update live state without replacing controls.
    const focused = document.activeElement;
    const controls = menu.querySelectorAll('[data-image-toolbar-control]');
    const next = fresh.querySelectorAll('[data-image-toolbar-control]');
    controls.forEach((control, index) => {
        const update = next[index];
        control.disabled = update.disabled;
        control.tabIndex = update.tabIndex;
        control.title = update.title;
        control.setAttribute('aria-label', update.getAttribute('aria-label'));
        for(const selector of ['.ff-image-toolbar__label','.ff-image-toolbar__action-status']){
            const text = control.querySelector(selector);
            const value = update.querySelector(selector)?.textContent;
            if(text && value != null && text.textContent !== value) text.textContent = value;
        }
    });
    if(menu.contains(focused) && focused.disabled){
        const section = focused.closest('[data-image-toolbar-popup], [role="toolbar"]');
        section?.querySelector('[tabindex="0"]')?.focus({preventScroll:true});
    }
}
function syncSmartImageToolbar(bounds){
    if(!smartImageToolbar) return null;
    const hidden = zoomPreviewState || imageEditModal.classList.contains('open') || document.body.matches(
        '.smart-node-drag,.smart-node-resize,.prompt-flow-active,.prompt-node-flow-active');
    const selection = hidden ? null : smartImageToolbarAnchor({bounds});
    const project = smartProjectId();
    let menu = smartImageToolbarHost?.firstElementChild;
    if(!selection || project !== smartImageToolbarProject){
        smartImageToolbar.sync(null);
        menu?.remove();
        menu = null;
        smartImageToolbarSignature = '';
        smartImageToolbarProject = project;
    }
    if(!selection) return null;
    const {node, anchor, media, multi} = selection;
    const host = mountSmartImageToolbar();
    smartImageToolbar.sync(node.id);
    const actions = smartImageToolbarActions(node, media, multi);
    const signature = JSON.stringify(actions);
    if(menu?.dataset.imageToolbar !== node.id || signature !== smartImageToolbarSignature){
        const html = smartImageToolbar.render({id:node.id, actions, translate:tr, icon:ico, escape:escapeHtml});
        if(menu?.dataset.imageToolbar !== node.id){
            host.innerHTML = html;
            menu = host.firstElementChild;
            menu.tabIndex = -1;
        }else{
            const template = document.createElement('template');
            template.innerHTML = html;
            patchSmartImageToolbar(menu, template.content);
        }
        smartImageToolbarSignature = signature;
    }
    return {menu, anchor};
}
function duplicateSmartNodeMediaToCanvas(node, imageIndex){
    const source = node?.images?.[imageIndex];
    const item = imageForDisplay(source);
    if(!node || !item?.url){ toast(tr('smart.noExportableMedia')); return; }
    pushUndo();
    const rect = nodeRect(node);
    const point = {x:rect.x + rect.width + 220, y:rect.y + rect.height / 2};
    const copy = {...item};
    const newNode = createImageNodeAt(point, [copy], {select:true, skipUndo:true});
    canvasState.selectedIds = [];
    canvasState.selectedImage = {nodeId:newNode.id, index:0};
    render();
    scheduleSave();
    toast(tr('smart.addedToCanvas'));
}
// #197: Photoshop round-trip send, module scope (was a local `psSend` closure in
// sendSmartNodeImageToPhotoshop) so the reload rebuilder can resend it from the
// persisted payload {assetId, projectId} — the in-session closure is lost on reload.
async function psSendRoundTrip(live, assetId, projectId){
    const response = await fetch(`/api/project-library/${encodeURIComponent(projectId)}/photoshop/round-trips`, {
        method:'POST', headers:{'Content-Type':'application/json'},
        body:JSON.stringify({source_node_id:live.id, source_media_id:assetId, ttl_seconds:300})
    });
    if(!response.ok) throw new Error(await responseErrorMessage(response, tr('smart.sendPsFailed')));
    const binding = await response.json();
    toast(trf('smart.sentToPs', {id: binding.request_id}));
}
async function sendSmartNodeImageToPhotoshop(node, imageIndex){
    const item = node?.images?.[imageIndex];
    const assetId = String(item?.asset_id || '').trim();
    const projectId = canvas?.project_id || canvas?.project || canvasId || '';
    if(!projectId || !node?.id || !assetId || mediaKindForItem(imageForDisplay(item) || item) !== 'image'){
        toast(tr('smart.noProjectMediaOriginal'));
        return;
    }
    try{
        if(typeof flushProjectCanvasBeforeGeneration === 'function' && !await flushProjectCanvasBeforeGeneration()){
            // #189 gate (m03364/m03420): do not cancel the request. Queue a single-shot
            // replay (the round-trip endpoint has no server-side dedup); the canvas is
            // still dirty, so the queued save settles and markAutosaveSaved replays it.
            // #197: the entry's mark is persisted on the node and cleared from disk at
            // the moment this fetch fires (clear-on-send); the payload carries everything
            // the reload rebuilder needs.
            queueSmartPendingActionResume('photoshop', node.id, live => psSendRoundTrip(live, assetId, projectId), {assetId, projectId});
            toast(tr('smart.canvasPsPendingAfterSave'));
            return;
        }
        await psSendRoundTrip(node, assetId, projectId);
    }catch(error){ toast(error.message || tr('smart.sendPsFailed')); }
}
function runSmartNodeToolbarAction(nodeId, action){
    const node = canvasState.nodes.find(n => n.id === nodeId);
    const ids = selectedNodeIds();
    if(!node || !ids.includes(nodeId)) return;
    if(action === 'flip' || action === 'flip-vertical'){
        void flipImageToolSelection(nodeId, action === 'flip' ? 'horizontal' : 'vertical');
        return;
    }
    if(action === 'color'){
        openImageToolColor(nodeId);
        return;
    }
    const {index, item, kind} = smartImageToolbarMedia(node);
    if(action === 'preview'){
        openImagePreview(nodeId, index);
        return;
    }
    if(ids.length !== 1) return;
    if(action === 'restore'){
        void restoreImageToolOriginal(nodeId);
        return;
    }
    canvasState.selectedId = nodeId;
    canvasState.selectedIds = [];
    canvasState.selectedImage = {nodeId, index};
    if(action === 'download'){
        downloadPreviewFile(node.images?.[index] || item);
        return;
    }
    if(action === 'canvas'){
        duplicateSmartNodeMediaToCanvas(node, index);
        return;
    }
    if(action === 'send-ps'){
        if(smartImageToolbarPsConnected === true) void sendSmartNodeImageToPhotoshop(node, index);
        return;
    }
    if(action === 'local-edit'){
        createLocalEditNodeFromImage(nodeId, index);
        return;
    }
    const modeMap = {crop:'crop', outpaint:'outpaint', mask:'mask', brush:'brush', grid:'grid'};
    if(!item?.url || !Object.hasOwn(modeMap, action)) return;
    if(kind !== 'image'){
        toast(tr('smart.mediaNotSupported'));
        return;
    }
    openImageEditor(nodeId, index);
    setImageEditMode(modeMap[action], true);
    if(action === 'grid' && canGridJoinCurrentNode()){
        setGridOperationMode('join');
    }
}
// 智能分组顶部小菜单：整理排列 / 预览（整组左右切换）/ 宫格拼接 / 批量下载 / 解散分组。
// 与多图节点的 smart-node-floating-menu 同款样式与定位（选中分组时浮在卡片上方）。
function smartGroupToolbarHtml(node){
    if(!isSmartGroupNode(node) || isSmartLayoutFrame(node)) return '';
    const refs = smartGroupImageRefs(node);
    const hasContent = refs.length > 0 || smartGroupMembers(node).length > 0;
    const gridCount = refs.filter(ref => mediaKindForItem(ref.item) === 'image').length;
    const actions = [
        {key:'arrange', icon:'layout-grid', label:tr('smart.groupToolbarArrange'), enabled:hasContent && !node.chatFrame},
        {key:'preview', icon:'eye', label:tr('smart.modePreview'), enabled:refs.length > 0},
        {key:'grid', icon:'grid-3x3', label:tr('smart.nodeToolbarGridJoin'), enabled:gridCount > 1},
        {key:'download', icon:'download', label:tr('smart.groupToolbarDownload'), enabled:refs.length > 0},
        {key:'ungroup', icon:'ungroup', label:tr('smart.groupToolbarUngroup'), enabled:true}
    ];
    return `<div class="smart-node-floating-menu" data-smart-group-menu="1">${actions.map(action => `
        <button type="button" data-smart-group-action="${escapeAttr(action.key)}" data-node-id="${escapeAttr(node.id)}" ${action.enabled ? '' : 'disabled'} title="${escapeAttr(action.label)}" aria-label="${escapeAttr(action.label)}">
            ${ico(escapeAttr(action.icon))}<span>${escapeHtml(action.label)}</span>
        </button>`).join('')}</div>`;
}
function runSmartGroupToolbarAction(nodeId, action){
    const group = canvasState.nodes.find(n => n.id === nodeId);
    if(!isSmartGroupNode(group) || isSmartLayoutFrame(group)) return;
    canvasState.selectedId = nodeId;
    canvasState.selectedIds = [];
    canvasState.selectedImage = {nodeId:'', index:-1};
    if(action === 'arrange'){
        if(group.chatFrame) return;
        const members = smartGroupMembers(group);
        if(!members.length && !smartGroupImageRefs(group).length){
            toast(tr('smart.groupNothingToArrange'));
            return;
        }
        // #547: only the explicit toolbar action may migrate old cards, in the same undo as layout.
        pushUndo();
        const count = members.reduce((total, node) => total + (isSmartImageNode(node)
            && (node.images || []).some(img => img?.url) ? absorbImageNodeIntoSmartGroup(group, node) : 0), 0);
        arrangeSmartGroupMembers(group, {skipUndo:true});
        render();
        scheduleSave();
        toast(count ? trf('smart.groupArrangedAbsorbed', {n:count}) : tr('smart.groupArranged'));
        return;
    }
    if(action === 'ungroup'){ ungroupNode(nodeId); return; }
    const refs = smartGroupImageRefs(group);
    if(!refs.length){ toast(tr('smart.groupNoImages')); return; }
    if(action === 'preview'){
        openGroupImagePreview(nodeId, refs, 0);
        return;
    }
    if(action === 'download'){ zipDownloadImageItems(group.title, refs.map(ref => ref.item)); return; }
    if(action === 'grid'){
        const gridRefs = refs.filter(ref => mediaKindForItem(ref.item) === 'image');
        if(gridRefs.length <= 1){ toast(tr('smart.groupNeedsTwoImages')); return; }
        openImageEditor(gridRefs[0].nodeId, gridRefs[0].index);
        if(imageEditModal.classList.contains('open')){
            gridJoinGroupId = nodeId;
            setImageEditMode('grid', true);
            setGridOperationMode('join');
        }
    }
}
function formatRunDuration(ms){
    const total = Math.max(0, Math.floor(Number(ms || 0) / 1000));
    const min = Math.floor(total / 60);
    const sec = total % 60;
    return min ? `${min}:${String(sec).padStart(2, '0')}s` : `${sec}s`;
}
function nodeRunElapsedMs(node){
    if(!node) return 0;
    if(node.runFinishedAt && node.runStartedAt) return Number(node.runElapsedMs) || (Number(node.runFinishedAt) - Number(node.runStartedAt));
    if(node.runStartedAt) return nowMs() - Number(node.runStartedAt);
    return 0;
}
function nodeReferenceNoteHtml(node){
    // #493 §4.4：发送副本压缩标注是后端预渲染数据；前端只转义渲染，不重复阶梯语义、不新增文案。
    const note = String(node?.reference_note || '');
    if(!note) return '';
    return `<div class="node-reference-prepared" role="status" title="${escapeHtml(note)}"><svg class="ico" aria-hidden="true"><use href="#i-info"/></svg><span>${escapeHtml(note)}</span></div>`;
}
function runTimePillHtml(node){
    if(!node || node.runTimerHidden || node.type === NODE_TYPE_PROMPT) return '';
    const running = Boolean(node.pending || node.running);
    if(!running && !node.runFinishedAt) return '';
    const elapsed = nodeRunElapsedMs(node);
    // Retrieval placeholders have no generation clock; real nonzero run durations remain visible.
    if(elapsed < 1000 && window.canvasResultRetrieval?.nodeGroup(node)) return '';
    if(!running && elapsed <= 0) return '';
    const cls = running ? '' : ' done';
    return `<span class="run-time-pill${cls}" data-run-timer="${escapeHtml(node.id)}">${formatRunDuration(elapsed)}</span>`;
}
function hideRunTimerForNode(node){
    if(!node || node.runTimerHidden || node.pending || node.running || !node.runFinishedAt) return false;
    node.runTimerHidden = true;
    scheduleStateSave();
    return true;
}
function refreshRunTimerPills(){
    const active = canvasState.nodes.some(n => n.type !== NODE_TYPE_PROMPT && !n.runTimerHidden && (n.pending || n.running || n.runFinishedAt));
    document.querySelectorAll('[data-run-timer]').forEach(el => {
        const node = canvasState.nodes.find(n => n.id === el.dataset.runTimer);
        if(!node || node.runTimerHidden || node.type === NODE_TYPE_PROMPT) {
            el.remove();
            return;
        }
        el.textContent = formatRunDuration(nodeRunElapsedMs(node));
        el.classList.toggle('done', Boolean(!node.pending && !node.running && node.runFinishedAt));
    });
    if(active && !runTimerInterval) runTimerInterval = setInterval(refreshRunTimerPills, 1000);
    if(!active && runTimerInterval){ clearInterval(runTimerInterval); runTimerInterval = null; }
}
function syncCanvasEmptyState(){
    if(!canvasEmptyState) return;
    const hasCanvasNodes = canvasState.nodes.some(node => node && node.id !== SMART_LOG_PREVIEW_NODE_ID);
    canvasEmptyState.hidden = hasCanvasNodes;
}
function rememberInlineVideoActivations(){
    world.querySelectorAll('.image-node [data-image-index] video[data-inline-video-active="1"]').forEach(video => {
        const nodeEl = video.closest('.image-node');
        const itemEl = video.closest('[data-image-index]');
        const node = canvasState.nodes.find(n => n.id === nodeEl?.dataset.id);
        const index = Number(itemEl?.dataset.imageIndex ?? 0);
        const image = node?.images?.[index];
        if(image && mediaKindForItem(image) === 'video') image._inlineVideoActive = true;
    });
}
function render(){
    window.dispatchEvent(new CustomEvent('studio-canvas-selection-sync', {detail:{locate:focusRevealNode}}));
    window.canvasResultRetrieval?.sync();
    normalizeAgentDockNodes(canvasState.nodes); // #407：旧多 dock 必须在 world 过滤前取回其它节点
    syncCanvasEmptyState();
    rememberInlineVideoActivations();
    world.classList.toggle('smart-multi-selected', selectedNodeIds().length > 1);
    const composerEl = composer;
    const mediaStates = captureMediaPlaybackStates();
    // 用户正在提示词框(contenteditable)输入时,本次重渲染不要移动 composer:
    // 移动 DOM 节点会打断输入法合成会话,导致输入中断(即使保留焦点描边也接不上)。
    const promptHadFocus = document.activeElement === promptInput;
    const reusableNodes = new Map();
    const openRecoveryLists = new Map();
    world.querySelectorAll('.image-node').forEach(el => {
        const node = canvasState.nodes.find(n => n.id === el.dataset.id);
        if(smartNodeHasLiveMedia(node)) reusableNodes.set(node.id, el);
        const recoveryScroll = el.querySelector('[data-image-recovery-list][open] [data-thumb-scroll]');
        if(recoveryScroll) openRecoveryLists.set(el.dataset.id, recoveryScroll.scrollTop);
    });
    const nodeHtmlEntries = canvasState.nodes
        .filter(node => node.id !== SMART_LOG_PREVIEW_NODE_ID)
        // #407 D1：停靠中的 Agent 节点不进 #world（由 syncAgentDock 渲染进停靠槽，不随画布缩放/平移）
        .filter(node => !(isSmartAgentNode(node) && (node.dock === 'left' || node.dock === 'right')))
        // 分组节点先渲染（DOM 靠前→层级在下），作为成员的背板；成员渲染在后、盖在分组之上，
        // 否则缩小分组把成员挪进卡片区域时会被分组卡片背景遮住而“消失”。
        .slice()
        .sort((a, b) => (isSmartGroupNode(a) ? 0 : 1) - (isSmartGroupNode(b) ? 0 : 1))
        .map(node => {
        const imgs = node.images || [];
        // Keep persisted titles raw until the final text interpolation.  The
        // Agent/group/conversation titles can be user-controlled; escaping
        // here and again in the template would render entities literally.
        const promptTitle = (node.chatSourceDomain && node.title) || 'Prompt';
        const title = node.type === NODE_TYPE_LOCAL_EDIT ? (node.title || tr('smart.localEditTitle')) : node.type === NODE_TYPE_GROUP ? (node.title === '万能分组' ? tr('smart.groupTitleSmart') : (node.title || tr('smart.groupTitleSmart'))) : node.type === NODE_TYPE_CONVERSATION ? (node.title || 'Conversation') : node.type === NODE_TYPE_AGENT ? (node.title || 'Agent') : node.type === NODE_TYPE_TASK ? 'Agent Task' : node.type === NODE_TYPE_PROMPT ? promptTitle : node.type === NODE_TYPE_LOOP ? 'Loop' : (imgs.length > 1 ? 'Group' : imgs.length ? 'Image' : tr('smart.createImportNode'));
        const scale = nodeScale(node);
        const layout = imageLayout(imgs, scale, node);
        const isPrompt = node.type === NODE_TYPE_PROMPT;
        const isLoop = node.type === NODE_TYPE_LOOP;
        const isConversation = isSmartConversationNode(node);
        const isAgent = isSmartAgentNode(node);
        const isAgentTask = isSmartAgentTaskNode(node);
        const isLocalEdit = node.type === NODE_TYPE_LOCAL_EDIT;
        const sourceNodeId = isPrompt ? String(node.source_node_id || node.sourceNodeId || '') : '';
        const sourceMessageId = isPrompt ? String(node.source_message_id || node.sourceMessageId || '') : '';
        const isSmartGroup = node.type === NODE_TYPE_GROUP;
        const isLayoutFrame = isSmartLayoutFrame(node);
        const isCompactMember = isSmartGroupCompactMember(node);
        const isImageNode = node.type === NODE_TYPE_IMAGE || !node.type;
        const isQueued = Boolean(node.queued && imgs.length === 0 && !node.pending);
        const isEmpty = isImageNode && imgs.length === 0 && !node.pending && !isQueued;
        const isHistory = isHistoryGroupNode(node);
        const isGroup = isImageNode && imgs.length > 1;
        const isPending = Boolean(node.pending || isQueued);
        const body = nodeBodyHtml(node, layout, smartProjectImageRecoveries(node));
        const deleteBtn = `<button class="mini-x node-delete" type="button" title="${escapeHtml(tr('smart.deleteNode'))}"><svg class="ico" aria-hidden="true"><use href="#i-trash-2"/></svg></button>`;
        const hint = isLayoutFrame ? '' : isSmartGroup ? escapeHtml(tr('smart.hintGroup')) : isAgentTask ? escapeHtml(tr('smart.hintAgentTask')) : isPending ? escapeHtml(tr('smart.hintPending')) : (imgs.length > 1 ? escapeHtml(tr('smart.hintMulti')) : imgs.length ? escapeHtml(tr('smart.hintSingle')) : escapeHtml(tr('smart.hintEmpty')));
        const deletedInputCount = Array.isArray(node.deletedInputTombstones) ? node.deletedInputTombstones.length : 0;
        const deletedInputMarker = deletedInputCount
            ? `<div class="node-upstream-deleted-marker" role="status"><svg class="ico" aria-hidden="true"><use href="#i-unlink"/></svg><span>${escapeHtml(tr('canvas.upstreamMediaDeleted'))}</span></div>`
            : '';
        const archiveReasons = smartCanvasPendingState.current?.mediaFailures?.get(`nodes:${node.id}`);
        const agentCardStatus = isAgent ? agentCardStatusHtml(node.id) : '';
        const titleKind = isAgent ? '<span class="agent-title-kind">Agent</span>' : '';
        const headActions = isAgent ? agentHeadActionButtonsHtml(node) : deleteBtn;
        const html = `<div class="image-node ${isEmpty ? 'empty-node' : ''} ${isGroup ? 'group-node' : ''} ${isHistory ? 'history-group-node' : ''} ${isPrompt ? 'prompt-smart-node' : ''} ${isLoop ? 'loop-smart-node' : ''} ${isConversation ? 'conversation-smart-node' : ''} ${isAgent ? 'agent-smart-node' : ''} ${isAgentTask ? 'agent-task-node' : ''} ${isLocalEdit ? 'local-edit-node' : ''} ${isSmartGroup ? 'smart-group-node' : ''} ${isLayoutFrame ? 'smart-layout-frame-node' : ''} ${hasIndependentSmartGroupImages(node) ? 'smart-independent-image-group' : ''} ${isCompactMember ? 'smart-group-member-node' : ''} ${isNodeSelected(node.id) ? 'selected' : ''} ${(dragState?.groupIds?.includes(node.id) || dragState?.id === node.id) ? 'dragging' : ''} ${node.running ? 'node-running' : ''} ${isPending ? 'node-pending' : ''}" data-id="${escapeHtml(node.id)}" data-source-node-id="${escapeHtml(sourceNodeId)}" data-source-message-id="${escapeHtml(sourceMessageId)}" style="left:${layout.x ?? (node.x || 0)}px;top:${layout.y ?? (node.y || 0)}px;width:${layout.width}px;height:${layout.height}px">
            <div class="node-head"><div class="node-title">${titleKind}${escapeHtml(title)}</div><div class="node-head-meta">${agentCardStatus}</div><div class="node-actions">${headActions}</div></div>
            ${!isAgent && !isEmpty && !isGroup ? `<div class="floating-node-actions"><button class="mini-x node-delete" type="button" title="${escapeHtml(tr('smart.deleteNode'))}"><svg class="ico" aria-hidden="true"><use href="#i-trash-2"/></svg></button></div>` : ''}
            ${smartGroupToolbarHtml(node)}
            ${runTimePillHtml(node)}
            ${deletedInputMarker}
            ${archiveReasons?.length ? `<div class="node-media-save-warning" role="status" title="${escapeHtml(archiveReasons.join('\n'))}">${escapeHtml(tr('smart.mediaNotSaved'))}：${escapeHtml(archiveReasons[0])}</div>` : ''}
            ${nodeReferenceNoteHtml(node)}
            <div class="node-body">${body}</div>
            ${isCompactMember && (isPrompt || isLoop) ? '<div class="smart-group-member-grab" title="' + escapeHtml(tr('smart.dragToUngroup')) + '"></div>' : ''}
            <div class="node-hint">${hint}</div>
            ${!isLayoutFrame && (node.type === NODE_TYPE_IMAGE || imgs.length || node.pending || isQueued || isPrompt || isLoop || isConversation || isAgent || isAgentTask || isLocalEdit || isSmartGroup) && !isLockedBatchGenNode(node) ? '<div class="node-resize-handle" data-resize="1"></div>' : ''}
            ${isLayoutFrame ? '' : `<div class="node-port port-in" data-port="in" title="input"></div>
            <div class="node-port port-out" data-port="out" title="output"></div>`}
        </div>`;
        return {node, html};
    });
    const tpl = document.createElement('template');
    tpl.innerHTML = nodeHtmlEntries.map(entry => entry.html).join('');
    const renderedNodeEls = new Map();
    nodeHtmlEntries.forEach(entry => {
        const fresh = tpl.content.querySelector(`.image-node[data-id="${CSS.escape(entry.node.id)}"]`);
        if(fresh) renderedNodeEls.set(entry.node.id, fresh);
    });
    const keepEls = new Set();
    reusableNodes.forEach(el => keepEls.add(el));
    if(promptNodeFlowView.mode === 'flow' && promptNodeFlowView.element?.isConnected){
        keepEls.add(promptNodeFlowView.element);
    }
    if(composerEl) keepEls.add(composerEl);
    [...world.childNodes].forEach(child => {
        if(!keepEls.has(child)) child.remove();
    });
    // 用户正在提示词框输入时不要移动 composer:移动 DOM 会打断输入法合成、中断输入。
    // composer 已在 keepEls 中(未被移除),不重排也不影响显示(z-index 固定)。
    if(composerEl && !promptHadFocus) world.appendChild(composerEl);
    world.insertAdjacentHTML('beforeend', renderConnections());
    nodeHtmlEntries.forEach(entry => {
        if(promptNodeFlowView.mode === 'flow' && promptNodeFlowView.nodeId === entry.node.id && promptNodeFlowView.element?.isConnected) return;
        const fresh = renderedNodeEls.get(entry.node.id);
        if(!fresh) return;
        world.appendChild(fresh);
        // 扫描历史会多次重绘，不能打断正在选择原单的用户。
        if(openRecoveryLists.has(entry.node.id)){
            const list = fresh.querySelector('[data-image-recovery-list]');
            if(list){
                list.setAttribute('open', '');
                const scroller = list.querySelector('[data-thumb-scroll]');
                if(scroller) scroller.scrollTop = openRecoveryLists.get(entry.node.id);
            }
        }
        const reusable = reusableNodes.get(entry.node.id);
        if(reusable){
            transplantSmartMediaElements(reusable, fresh);
            if(reusable !== fresh) reusable.remove();
        }
    });
    syncCanvasFocusableNodes();
    restoreMediaPlaybackStates(mediaStates);
    bindNodeEvents();
    bindConnectionEvents();
    updateComposer();
    renderMinimap();
    refreshIcons();
    bindSmartPreviewImageFallbacks(world);
    syncSmartSelectedImageResolution(world);
    measureSmartNodeImages();
    scheduleSmartNodeFloatingMenuPosition();
    refreshRunTimerPills();
    renderAnnotationLayer();
    syncAgentDock();
    // World nodes are rebuilt while dock DOM survives; paint both from the accepted live view.
    smartCanvasAgentActivityBridge()?.sync();
}
function measureSmartNodeImages(){
    world.querySelectorAll('.image-node img,.image-node video').forEach(imgEl => {
        const nodeEl = imgEl.closest('.image-node');
        const itemEl = imgEl.closest('[data-image-index]');
        const containerNode = canvasState.nodes.find(n => n.id === nodeEl?.dataset.id);
        const targetNodeId = itemEl?.dataset.refNodeId || nodeEl?.dataset.id;
        const index = Number(itemEl?.dataset.refImageIndex ?? itemEl?.dataset.imageIndex ?? 0);
        const node = canvasState.nodes.find(n => n.id === targetNodeId);
        const image = node?.images?.[index];
        if(imgEl.tagName?.toLowerCase() === 'img' && image?.url) bindImageProxyFallback(imgEl, image);
        if(!node || !image || image.natural_w || image.natural_h) return;
        const isPreview = isSmartPreviewImage(imgEl);
        const originalSrc = imgEl.dataset?.originalSrc || image.url || '';
        if(isPreview && imgEl.dataset?.previewKind !== 'video' && originalSrc && !image._naturalSizeLoading){
            image._naturalSizeLoading = true;
            loadSmartOriginalImageDimensions(originalSrc).then(size => {
                image._naturalSizeLoading = false;
                if(!size || image.natural_w || image.natural_h) return;
                image.natural_w = size.w;
                image.natural_h = size.h;
                delete image.layout_w;
                delete image.layout_h;
                applyThumbDisplaySizeToElement(itemEl, image, Math.max(itemEl?.clientWidth || 0, itemEl?.clientHeight || 0));
                updateImageResolutionBadgeElement(itemEl, image);
                if(!isSmartGroupNode(node) && (node.images || []).length === 1 && !node.w && !node.h){
                    const layout = singleImageLayout(image, node, mediaNodeDefaultScale(node));
                    node.w = layout.width;
                    node.h = layout.height;
                }
                updateNodeElementDuringResize(node);
                if(containerNode && containerNode.id !== node.id) updateNodeElementDuringResize(containerNode);
                if(isNodeSelected(node.id)) updateComposer();
                scheduleSave();
            });
        }
        if(isPreview && image.layout_w && image.layout_h) return;
        const apply = () => {
            const w = imgEl.naturalWidth || imgEl.videoWidth || 0;
            const h = imgEl.naturalHeight || imgEl.videoHeight || 0;
            if(w <= 0 || h <= 0 || image.natural_w || image.natural_h) return;
            const prevW = Number(image.layout_w || 0);
            const prevH = Number(image.layout_h || 0);
            if(isPreview){
                if(prevW === w && prevH === h) return;
                image.layout_w = w;
                image.layout_h = h;
            } else {
                image.natural_w = w;
                image.natural_h = h;
                delete image.layout_w;
                delete image.layout_h;
            }
            applyThumbDisplaySizeToElement(itemEl, image, Math.max(itemEl?.clientWidth || 0, itemEl?.clientHeight || 0));
            updateImageResolutionBadgeElement(itemEl, image);
            if(!isSmartGroupNode(node) && (node.images || []).length === 1 && !node.w && !node.h){
                const layout = singleImageLayout(image, node, mediaNodeDefaultScale(node));
                node.w = layout.width;
                node.h = layout.height;
            }
            updateNodeElementDuringResize(node);
            if(containerNode && containerNode.id !== node.id) updateNodeElementDuringResize(containerNode);
            if(isNodeSelected(node.id)) updateComposer();
            scheduleStateSave();
        };
        const isVideo = imgEl.tagName?.toLowerCase() === 'video';
        if(!isVideo && imgEl.complete) apply();
        else imgEl.addEventListener('load', apply, {once:true});
        imgEl.addEventListener('loadedmetadata', apply, {once:true});
    });
}
function ensurePortDragPathElement(){
    const svg = world.querySelector('svg.connection-layer');
    if(!svg) return null;
    let path = svg.querySelector('path.port-drag-temp');
    if(!path){
        path = document.createElementNS('http://www.w3.org/2000/svg', 'path');
        path.setAttribute('class', 'port-drag-temp conn-pending');
        path.setAttribute('stroke', 'var(--connection-pending)');
        path.setAttribute('stroke-width', '1.9');
        path.setAttribute('fill', 'none');
        path.setAttribute('stroke-linecap', 'round');
        svg.appendChild(path);
    }
    return path;
}
function clearPortDragVisual(){
    world.querySelector('path.port-drag-temp')?.remove();
    world.querySelectorAll('.node-port.is-active').forEach(el => el.classList.remove('is-active'));
    world.querySelectorAll('.image-node.port-hover').forEach(el => el.classList.remove('port-hover'));
}
// #338/#339：提示词节点 textarea 高度兜底自适应（仅当浏览器不支持 field-sizing:content，
// 如 Firefox）——Chromium 下由 CSS field-sizing:content 原生完成，此函数直接跳过，双路径不并存。
const PROMPT_FIELD_SIZING_OK = typeof CSS !== 'undefined' && CSS.supports('field-sizing', 'content');
function autosizePromptNodeText(el){
    if(!el || PROMPT_FIELD_SIZING_OK) return;
    // 分组成员/心流模式的文本区有自己的高度规则（height:100%），inline height 会覆盖它们，跳过
    if(el.closest && el.closest('.smart-group-member-node, .prompt-node-flow')) return;
    el.style.height = `${Math.max(72, Math.min(160, Math.ceil(Number(el.scrollHeight || 0) + 2)))}px`;
}
function bindPromptNodeControls(el, node){
    el.querySelectorAll('.prompt-node-control, .prompt-node-pill').forEach(control => {
        control.addEventListener('mousedown', e => e.stopPropagation());
        control.addEventListener('click', e => e.stopPropagation());
        control.addEventListener('dblclick', e => e.stopPropagation());
    });
    const textEl = el.querySelector('.prompt-node-text');
    const flowToggle = el.querySelector('.prompt-node-flow-toggle');
    if(flowToggle){
        flowToggle.addEventListener('mousedown', e => {
            if(e.button !== 0) return;
            e.preventDefault();
            e.stopPropagation();
        });
        const activate = e => {
            e.preventDefault();
            e.stopPropagation();
            if(promptNodeFlowView.mode === 'flow' && promptNodeFlowView.nodeId === node.id) exitPromptNodeFlow();
            else enterPromptNodeFlow(node.id, flowToggle);
        };
        flowToggle.onclick = activate;
        flowToggle.onkeydown = event => {
            if(event.key === 'Enter' || event.key === ' ') activate(event);
        };
    }
    if(textEl) {
        bindScrollableText(textEl);
        autosizePromptNodeText(textEl);
        // One body-writing session ends on blur or a 1000ms non-IME pause.
        // Keep only this node's text/T/P: unrelated canvas changes are not its undo.
        const textFields = ['id', 'text', 'userTouchedAt', 'promptEditedByUser'];
        const textSnapshot = target => Object.fromEntries(textFields
            .filter(key => Object.prototype.hasOwnProperty.call(target, key)).map(key => [key, target[key]]));
        const textProject = smartProjectId(), textCreatedAt = node.created_at;
        const liveTextNode = () => {
            const live = canvasState.nodes.find(item => item.id === node.id);
            return smartProjectId() === textProject && live !== undefined && live.created_at === textCreatedAt ? live : null;
        };
        let textBefore = null, textAfter = null, textTimer = null;
        const finishTextEdit = () => {
            clearTimeout(textTimer);
            if(textBefore === null) return;
            const before = textBefore, after = textAfter;
            textBefore = null;
            textAfter = null;
            if(!liveTextNode() || after.text === before.text) return;
            pushUndo({actionDeltaVersion:1, actionDelta:canvasCore.smartCanvasActionDelta(
                {nodes:[before]}, {nodes:[after]})});
        };
        const waitForTextPause = () => {
            clearTimeout(textTimer);
            textTimer = setTimeout(finishTextEdit, 1000);
        };
        let textComposing = false, textBlurred = false;
        textEl.addEventListener('blur', () => {
            if(textComposing) textBlurred = true;
            else finishTextEdit();
        });
        textEl.addEventListener('compositionstart', () => {
            textComposing = true;
            textBlurred = false;
            promptNodeFlowView.compositionActive = true;
            clearTimeout(textTimer);
        });
        textEl.addEventListener('compositionend', event => {
            textComposing = false;
            promptNodeFlowView.compositionActive = false;
            textEl.oninput(event);
            if(textBlurred) finishTextEdit();
            else if(textBefore !== null) waitForTextPause();
        });
        textEl.addEventListener('keydown', event => {
            if(event.key === 'Escape' && promptNodeFlowView.mode === 'flow' && promptNodeFlowView.nodeId === node.id){
                event.preventDefault();
                event.stopPropagation();
                exitPromptNodeFlow();
            }
        });
        textEl.oninput = e => {
            const live = liveTextNode();
            if(!live || textComposing || e.isComposing || e.target.value === live.text) return;
            if(textBefore === null) textBefore = textSnapshot(live);
            const action = beginSmartNodeHumanEdit([live], ['text'], true);
            live.text = e.target.value;
            finishSmartNodeHumanEdit(action);
            if(live.text === textBefore.text){
                for(const key of ['userTouchedAt', 'promptEditedByUser']){
                    if(Object.prototype.hasOwnProperty.call(textBefore, key)) live[key] = textBefore[key];
                    else delete live[key];
                }
            }
            // Record this input's value; redo must not claim a later server edit.
            textAfter = textSnapshot(live);
            waitForTextPause();
            autosizePromptNodeText(textEl);
            refreshPromptNodeSegmentsUi(el, live);
            scheduleSave();
        };
    }
    const separatorEl = el.querySelector('.prompt-node-separator');
    if(separatorEl) {
        separatorEl.oninput = e => {
            const prevExtra = promptNodeSplitExtraHeight(node);
            const action = beginSmartNodeHumanEdit([node], ['promptSeparator'], true);
            node.promptSeparator = e.target.value || ';';
            finishSmartNodeHumanEdit(action);
            refreshPromptNodeSegmentsUi(el, node);
            syncPromptNodeHeightForSplit(node, prevExtra);
            updateNodeElementDuringResize(node);
            scheduleSave();
        };
    }
    const splitToggle = el.querySelector('.prompt-split-toggle');
    if(splitToggle) splitToggle.onclick = e => {
        e.preventDefault();
        e.stopPropagation();
        const prevExtra = promptNodeSplitExtraHeight(node);
        const action = beginSmartNodeHumanEdit([node], ['promptSplitEnabled', 'promptSeparator'], true);
        node.promptSplitEnabled = node.promptSplitEnabled !== true;
        if(node.promptSplitEnabled){
            node.promptSeparator = promptNodeSeparator(node);
        }
        finishSmartNodeHumanEdit(action);
        syncPromptNodeHeightForSplit(node, prevExtra);
        render();
        scheduleSave();
    };
    const presetEdit = el.querySelector('.prompt-preset-edit');
    if(presetEdit) presetEdit.onclick = e => {
        e.preventDefault();
        e.stopPropagation();
        editPromptPresetForNode(node);
    };
    const toggle = el.querySelector('.prompt-llm-toggle');
    if(toggle) toggle.onclick = e => {
        e.preventDefault(); e.stopPropagation();
        const action = beginSmartNodeHumanEdit([node], ['llmEnabled', 'llmProvider', 'llmModel']);
        node.llmEnabled = !node.llmEnabled;
        if(node.llmEnabled){
            node.llmProvider = resolveChatProviderId(node.llmProvider || '');
            node.llmModel = resolveChatModel(node.llmModel || '', node.llmProvider);
            node.h = Math.max(Number(node.h) || 0, promptNodeExpandedHeight(node));
            node.w = Math.max(Number(node.w) || 0, 316);
        } else {
            node.h = promptNodeMinHeight(node);
            node.w = Math.max(Number(node.w) || 0, 316);
        }
        finishSmartNodeHumanEdit(action);
        render();
        scheduleSave();
    };
    const providerEl = el.querySelector('.prompt-llm-provider');
    if(providerEl) providerEl.onchange = e => {
        e.stopPropagation();
        const action = beginSmartNodeHumanEdit([node], ['llmProvider', 'llmModel']);
        node.llmProvider = resolveChatProviderId(e.target.value);
        node.llmModel = resolveChatModel('', node.llmProvider);
        finishSmartNodeHumanEdit(action);
        render();
        scheduleSave();
    };
    const modelEl = el.querySelector('.prompt-llm-model');
    if(modelEl) modelEl.onchange = e => { e.stopPropagation(); const action = beginSmartNodeHumanEdit([node], ['llmModel']); node.llmModel = e.target.value; finishSmartNodeHumanEdit(action); scheduleSave(); };
    const systemToggleEl = el.querySelector('.prompt-system-toggle');
    if(systemToggleEl) systemToggleEl.onclick = e => {
        e.preventDefault();
        e.stopPropagation();
        const prevHeight = Number(node.h) || 0;
        const action = beginSmartNodeHumanEdit([node], ['llmSystemEnabled'], true);
        node.llmSystemEnabled = !node.llmSystemEnabled;
        finishSmartNodeHumanEdit(action);
        if(node.llmSystemEnabled) node.h = Math.max(prevHeight, promptNodeExpandedHeight(node));
        else if(prevHeight <= 364) node.h = promptNodeExpandedHeight(node);
        render();
        scheduleSave();
    };
    const systemEl = el.querySelector('.prompt-llm-system');
    if(systemEl) { bindScrollableText(systemEl); systemEl.oninput = e => { const action = beginSmartNodeHumanEdit([node], ['llmSystemPrompt'], true); node.llmSystemPrompt = e.target.value; finishSmartNodeHumanEdit(action); scheduleSave(); }; }
    const instructionEl = el.querySelector('.prompt-llm-instruction');
    if(instructionEl) { bindScrollableText(instructionEl); instructionEl.oninput = e => { const action = beginSmartNodeHumanEdit([node], ['llmInstruction'], true); node.llmInstruction = e.target.value; finishSmartNodeHumanEdit(action); scheduleSave(); }; }
    const instructionResizeEl = el.querySelector('[data-llm-instruction-resize]');
    if(instructionResizeEl) instructionResizeEl.addEventListener('mousedown', e => {
        if(e.button !== 0) return;
        e.preventDefault(); e.stopPropagation();
        llmInstructionResizeState = {id:node.id, startY:e.clientY, startH:promptLlmInstructionHeight(node), startNodeH:promptNodeLayoutSize(node).height,
            moved:false, humanEdit:beginSmartNodeHumanEdit([node], ['llmInstructionHeight','w','h','scale'])};
        // 拖动期间屏蔽文本框的指针/选区，否则上拉时光标滑到上方输入框会被它抢走（选中文字/失焦）。
        document.body.classList.add('smart-node-resize', 'smart-llm-instr-resize');
        capturePendingUndo();
    });
    const splitResizeEl = el.querySelector('[data-prompt-split-resize]');
    if(splitResizeEl) splitResizeEl.addEventListener('mousedown', e => {
        if(e.button !== 0) return;
        e.preventDefault();
        e.stopPropagation();
        promptSplitResizeState = {id:node.id, startY:e.clientY, startH:promptNodeSplitPreviewHeight(node), startNodeH:promptNodeLayoutSize(node).height,
            moved:false, humanEdit:beginSmartNodeHumanEdit([node], ['promptSplitPreviewHeight','w','h','scale'])};
        document.body.classList.add('smart-node-resize', 'smart-prompt-split-resize');
        capturePendingUndo();
    });
    const runEl = el.querySelector('.prompt-node-run');
    if(runEl) runEl.onclick = e => { e.preventDefault(); e.stopPropagation(); runPromptLLMNode(node.id); };
}
function bindLoopNodeControls(el, node){
    el.querySelectorAll('.loop-smart-control').forEach(control => {
        control.addEventListener('mousedown', e => e.stopPropagation());
        control.addEventListener('click', e => e.stopPropagation());
        control.addEventListener('dblclick', e => e.stopPropagation());
    });
    const loopNumberBounds = key => {
        if(key === 'loopStart') return {min:1, max:9999};
        if(key === 'imageBatchSize') return {min:1, max:100};
        return {min:1, max:100};
    };
    const normalizeLoopNumber = (key, rawValue) => {
        const bounds = loopNumberBounds(key);
        return Math.max(bounds.min, Math.min(bounds.max, Number(rawValue) || bounds.min));
    };
    const syncLoopNumberUi = (source, key, value) => {
        const control = source?.closest?.('.loop-number-control');
        if(!control) return;
        const display = control.querySelector('.loop-number-trigger strong');
        if(display) display.textContent = value;
        control.querySelectorAll('[data-loop-value]').forEach(cell => {
            cell.classList.toggle('active', Number(cell.dataset.loopValue) === value);
        });
    };
    const setLoopNumber = (key, rawValue, rerender=true, source=null) => {
        const value = normalizeLoopNumber(key, rawValue);
        const action = beginSmartNodeHumanEdit([node], [key]);
        if(key === 'count') node.count = smartLoopCount({count:value});
        if(key === 'loopStart') node.loopStart = value;
        if(key === 'imageBatchSize') node.imageBatchSize = value;
        finishSmartNodeHumanEdit(action);
        scheduleSave();
        if(rerender) render();
        else syncLoopNumberUi(source, key, value);
    };
    el.querySelectorAll('[data-loop-number]').forEach(btn => {
        btn.onclick = e => {
            e.preventDefault();
            e.stopPropagation();
            setLoopNumber(btn.dataset.loopNumber, btn.dataset.loopValue, true);
        };
    });
    el.querySelectorAll('[data-loop-number-input]').forEach(input => {
        input.oninput = e => {
            e.stopPropagation();
            setLoopNumber(input.dataset.loopNumberInput, input.value, false, input);
        };
        input.onchange = e => {
            e.stopPropagation();
            setLoopNumber(input.dataset.loopNumberInput, input.value, true);
        };
    });
    el.querySelectorAll('[data-loop-mode]').forEach(btn => {
        btn.onclick = e => {
            e.preventDefault();
            e.stopPropagation();
            const action = beginSmartNodeHumanEdit([node], ['mode']);
            node.mode = btn.dataset.loopMode === 'parallel' ? 'parallel' : 'serial';
            finishSmartNodeHumanEdit(action);
            render();
            scheduleSave();
        };
    });
    el.querySelectorAll('[data-loop-toggle]').forEach(btn => {
        btn.onclick = e => {
            e.preventDefault();
            e.stopPropagation();
            const action = beginSmartNodeHumanEdit([node], ['imageInput', 'showPrompt', 'variablePrompts', 'variablePrompt'], true);
            if(btn.dataset.loopToggle === 'image') node.imageInput = !node.imageInput;
            if(btn.dataset.loopToggle === 'prompt') {
                node.showPrompt = !node.showPrompt;
                if(node.showPrompt && !smartLoopInputPromptItems(node).length && !smartLoopActivePromptFieldValues(node).length) setSmartLoopPromptFieldValues(node, [smartLoopDefaultPromptText()]);
            }
            finishSmartNodeHumanEdit(action);
            fitSmartLoopNode(node);
            render();
            scheduleSave();
        };
    });
    const syncPromptFieldsFromDom = () => {
        const values = [...el.querySelectorAll('[data-loop-prompt-index]')]
            .sort((a, b) => Number(a.dataset.loopPromptIndex) - Number(b.dataset.loopPromptIndex))
            .map(input => smartLoopEditorText(input));
        setSmartLoopPromptFieldValues(node, values, {human:true});
    };
    let activePromptEditor = null;
    el.querySelectorAll('.loop-smart-text').forEach(text => {
        bindScrollableText(text);
        text.onfocus = () => { activePromptEditor = text; };
        text.oninput = () => { syncPromptFieldsFromDom(); scheduleSave(); };
        text.addEventListener('paste', e => {
            e.preventDefault();
            const textContent = e.clipboardData?.getData('text/plain') || '';
            if(!textContent) return;
            const sel = window.getSelection();
            if(!sel.rangeCount) return;
            const range = sel.getRangeAt(0);
            range.deleteContents();
            range.insertNode(document.createTextNode(textContent));
            range.collapse(false);
            sel.removeAllRanges();
            sel.addRange(range);
            syncPromptFieldsFromDom();
            scheduleSave();
        });
        text.addEventListener('click', e => {
            const remove = e.target.closest?.('.loop-smart-token-chip button');
            if(!remove) return;
            e.preventDefault();
            e.stopPropagation();
            remove.closest('.loop-smart-token-chip')?.remove();
            syncPromptFieldsFromDom();
            scheduleSave();
        });
    });
    el.querySelectorAll('[data-loop-prompt-add]').forEach(btn => {
        btn.onclick = e => {
            e.preventDefault();
            e.stopPropagation();
            syncPromptFieldsFromDom();
            const values = smartLoopPromptFieldValues(node);
            setSmartLoopPromptFieldValues(node, [...values, ''], {human:true});
            fitSmartLoopNode(node);
            render();
            scheduleSave();
        };
    });
    el.querySelectorAll('[data-loop-prompt-delete]').forEach(btn => {
        btn.onclick = e => {
            e.preventDefault();
            e.stopPropagation();
            syncPromptFieldsFromDom();
            const removeIndex = Number(btn.dataset.loopPromptDelete);
            const values = smartLoopPromptFieldValues(node);
            if(values.length <= 1) return;
            values.splice(removeIndex, 1);
            setSmartLoopPromptFieldValues(node, values, {human:true});
            fitSmartLoopNode(node);
            render();
            scheduleSave();
        };
    });
    const firstText = el.querySelector('.loop-smart-text');
    const targetPromptEditor = () => activePromptEditor && el.contains(activePromptEditor) ? activePromptEditor : firstText;
    el.querySelectorAll('[data-loop-token]').forEach(btn => {
        btn.onclick = e => {
            e.preventDefault();
            e.stopPropagation();
            const text = targetPromptEditor();
            if(!text) return;
            const token = btn.dataset.loopToken || '《计数》';
            insertSmartLoopToken(text, token);
            syncPromptFieldsFromDom();
            scheduleSave();
        };
    });
    el.querySelectorAll('[data-loop-run]').forEach(btn => {
        btn.onkeydown = suppressRepeatedRunKey;
        btn.onclick = e => {
            e.preventDefault();
            e.stopPropagation();
            const loopId = btn.dataset.loopRun || node.id;
            if(smartCascadeIsLoopRunning(loopId)){
                requestSmartCascadeStop(loopId);
                return;
            }
            runSmartCascadeFromLoop(loopId, resolveWorkflowImageRequest);
        };
    });
}
function bindScrollableText(el){
    if(!el || el.dataset.scrollBound === '1') return;
    el.dataset.scrollBound = '1';
    const stop = e => e.stopPropagation();
    const beginSelection = e => {
        e.stopPropagation();
        textSelectionGuard = {
            el,
            scrollTop:el.scrollTop || 0,
            scrollLeft:el.scrollLeft || 0,
            clientY:e.clientY,
            wheelUntil:0,
            active:true
        };
    };
    el.addEventListener('mousedown', beginSelection);
    el.addEventListener('mousemove', e => {
        e.stopPropagation();
        if(textSelectionGuard?.el === el) textSelectionGuard.clientY = e.clientY;
    });
    el.addEventListener('mouseup', e => {
        e.stopPropagation();
        if(textSelectionGuard?.el === el) textSelectionGuard.active = false;
    });
    el.addEventListener('mouseleave', e => {
        e.stopPropagation();
        if(textSelectionGuard?.el === el) {
            el.scrollTop = textSelectionGuard.scrollTop;
            el.scrollLeft = textSelectionGuard.scrollLeft;
        }
    });
    el.addEventListener('scroll', () => {
        const guard = textSelectionGuard;
        if(!guard || guard.el !== el || !guard.active || Date.now() < guard.wheelUntil) {
            if(guard?.el === el) {
                guard.scrollTop = el.scrollTop || 0;
                guard.scrollLeft = el.scrollLeft || 0;
            }
            return;
        }
        const nextTop = el.scrollTop || 0;
        const prevTop = guard.scrollTop || 0;
        const rect = el.getBoundingClientRect();
        const pointerBelow = Number.isFinite(guard.clientY) && guard.clientY > rect.bottom - 10;
        const pointerAbove = Number.isFinite(guard.clientY) && guard.clientY < rect.top + 10;
        const jumpedToTop = prevTop > Math.max(80, el.clientHeight * 0.45) && nextTop < 4 && !pointerAbove;
        const wrongDirectionJump = pointerBelow && nextTop < prevTop - Math.max(40, el.clientHeight * 0.25);
        if(jumpedToTop || wrongDirectionJump) {
            requestAnimationFrame(() => {
                if(textSelectionGuard?.el === el && textSelectionGuard.active) {
                    el.scrollTop = prevTop;
                    el.scrollLeft = guard.scrollLeft || 0;
                }
            });
            return;
        }
        guard.scrollTop = nextTop;
        guard.scrollLeft = el.scrollLeft || 0;
    }, {passive:true});
    el.addEventListener('click', stop);
    el.addEventListener('dblclick', stop);
    el.addEventListener('wheel', e => {
        e.stopPropagation();
        if(textSelectionGuard?.el === el) textSelectionGuard.wheelUntil = Date.now() + 180;
    }, {passive:true});
}
function updatePortDragVisual(){
    if(!portDragState) return;
    const fromNode = canvasState.nodes.find(n => n.id === portDragState.fromId);
    if(!fromNode) return;
    const fr = nodeRect(fromNode);
    const isOut = portDragState.fromPort === 'out';
    const fx = isOut ? fr.x + fr.width : fr.x;
    const fy = fr.y + fr.height / 2;
    const tx = portDragState.currentWorld.x;
    const ty = portDragState.currentWorld.y;
    const dx = Math.max(50, Math.abs(tx - fx) * 0.45);
    const sign = isOut ? 1 : -1;
    const path = ensurePortDragPathElement();
    if(path) path.setAttribute('d', `M${fx} ${fy} C ${fx + dx * sign} ${fy}, ${tx - dx * sign} ${ty}, ${tx} ${ty}`);
    world.querySelectorAll('.node-port.is-active').forEach(el => el.classList.remove('is-active'));
    world.querySelectorAll('.image-node.port-hover').forEach(el => el.classList.remove('port-hover'));
    if(portDragState.hoverTargetId){
        const targetNodeEl = world.querySelector(`.image-node[data-id="${portDragState.hoverTargetId}"]`);
        targetNodeEl?.classList.add('port-hover');
        targetNodeEl?.querySelector(`.node-port[data-port="${portDragState.hoverPort}"]`)?.classList.add('is-active');
    }
}
function localEditOriginalRewirePin(from, to, imageIndex){
    const images = from.images || [];
    if(imageIndex != null){
        const picked = images[imageIndex];
        return isLocalEditOriginalItem(picked) ? picked.asset_id : false;
    }
    const previousEdges = (canvas?.connections || []).filter(edge => edge.to === to.id && edge.kind === 'input' && edge.role === 'original');
    if(previousEdges.length === 1 && previousEdges[0].from === from.id) return undefined;
    // A port names a node, not a thumbnail. Don't replace the original with a guess.
    const ids = [...new Set(images.filter(isLocalEditOriginalItem).map(item => item.asset_id))];
    return ids.length === 1 ? ids[0] : images.length ? false : null;
}
function applyLocalEditOriginalRewirePin(node, pin){
    if(pin === null) delete node.source_media_id;
    else if(pin !== undefined) node.source_media_id = pin;
    syncLocalEditInputRoles(node);
}
function handlePortDrop(drag, e){
    const {targetId, targetPort, hit} = (() => {
        const hitEl = document.elementFromPoint(e.clientX, e.clientY);
        const portEl = hitEl?.closest?.('.node-port');
        const nodeEl = portEl?.closest?.('.image-node') || hitEl?.closest?.('.image-node');
        let id = '', port = '';
        if(nodeEl && nodeEl.dataset.id && nodeEl.dataset.id !== drag.fromId){
            id = nodeEl.dataset.id;
            if(portEl){
                port = portEl.dataset.port;
            } else {
                const rect = nodeEl.getBoundingClientRect();
                port = (e.clientX - rect.left) < rect.width / 2 ? 'in' : 'out';
            }
        }
        return {targetId:id, targetPort:port, hit:hitEl};
    })();
    if(targetId){
        const compatible = (drag.fromPort === 'out' && targetPort === 'in') || (drag.fromPort === 'in' && targetPort === 'out');
        if(!compatible){ discardPendingUndo(); render(); return; }
        const fromId = drag.fromPort === 'out' ? drag.fromId : targetId;
        const toId = drag.fromPort === 'out' ? targetId : drag.fromId;
        const toNode = canvasState.nodes.find(n => n.id === toId);
        const fromNode = canvasState.nodes.find(n => n.id === fromId);
        const rewiresOriginal = isLocalEditOriginalPort(toNode);
        const imageIndex = canvasState.selectedImage?.nodeId === fromId && canvasState.selectedImage.index >= 0 ? canvasState.selectedImage.index : null;
        const pin = rewiresOriginal && fromNode ? localEditOriginalRewirePin(fromNode, toNode, imageIndex) : undefined;
        const action = beginSmartNodeInputEdit([toNode], rewiresOriginal ? ['source_media_id','original_asset_id','selection','_leSelectionAsset'] : []);
        if(pin !== false && connectInputNode(fromId, toId)){
            if(rewiresOriginal) applyLocalEditOriginalRewirePin(toNode, pin);
            finishSmartNodeHumanEdit(action);
            commitPendingUndo();
            render();
            scheduleSave();
        } else {
            // #149: connectInputNode already reports these two refusals.
            const c8Handled = Boolean(toNode) && (toNode.type === NODE_TYPE_TASK || (fromNode?.type === NODE_TYPE_PROMPT && toNode.type === NODE_TYPE_CONVERSATION));
            if(toNode && !c8Handled){
                if(pin === false){
                    toast(tr('smart.localEditPickOriginalThumbnail'));
                } else if(toNode.type === NODE_TYPE_LOCAL_EDIT && !toNode.localEditActiveRole){
                    toast(tr('smart.connectLocalEditNoRole'));
                } else if(toNode.type === NODE_TYPE_LOOP && !toNode.imageInput && !toNode.showPrompt){
                    toast(tr('smart.connectLoopNoInput'));
                } else {
                    toast(tr('smart.connectRejected'));
                }
            }
            discardPendingUndo();
            render();
        }
        return;
    }
    if(!drag.moved){ discardPendingUndo(); render(); return; }
    if(hit?.closest?.('.composer,.smart-settings-modal,.smart-settings,.smart-back,.asset-panel,.asset-toggle,.smart-log-toggle,.smart-shortcut-toggle,.log-modal,.shortcut-modal,.image-edit-modal,.smart-minimap')){
        discardPendingUndo(); render(); return;
    }
    const p = screenToWorld(e);
    const target = drag.fromPort === 'in' ? canvasState.nodes.find(node => node.id === drag.fromId) : null;
    const rewiresOriginal = isLocalEditOriginalPort(target);
    const action = beginSmartNodeInputEdit([target], rewiresOriginal ? ['source_media_id','original_asset_id','selection','_leSelectionAsset'] : []);
    undoSuppressed = true;
    const newNode = createImageNodeAt(p, [], {select:true, skipUndo:true});
    undoSuppressed = false;
    const fromId = drag.fromPort === 'out' ? drag.fromId : newNode.id;
    const toId = drag.fromPort === 'out' ? newNode.id : drag.fromId;
    if(connectInputNode(fromId, toId) && rewiresOriginal) applyLocalEditOriginalRewirePin(target, null);
    finishSmartNodeHumanEdit(action);
    commitPendingUndo();
    render();
    scheduleSave();
}
function pickMediaForSmartNode(nodeId){
    const input = document.createElement('input');
    input.type = 'file';
    input.accept = 'image/*,video/*,audio/*';
    input.multiple = true;
    input.onchange = () => {
        if(input.files?.length) handleFiles(input.files, nodeId);
        input.remove();
    };
    input.style.position = 'fixed';
    input.style.left = '-9999px';
    input.style.top = '-9999px';
    input.style.opacity = '0';
    document.body.appendChild(input);
    input.click();
}
function conversationProjectId(){
    return canvas?.project_id || canvas?.project || sourceProjectId || '';
}
function conversationTaskUrl(projectId, nodeId, requestId){
    return `/api/project-library/${encodeURIComponent(projectId)}/conversation/${encodeURIComponent(nodeId)}/messages/${encodeURIComponent(requestId)}`;
}
function conversationSleep(ms){ return new Promise(resolve => setTimeout(resolve, ms)); }
// #249 审计：自设上限（1s/次×30=30s）——请求 404 时给初始 POST 提交留有限宽限，
// 超时放弃等待避免占位长期 pending；工程选择，非上游约束。
const CONVERSATION_MAX_NOT_FOUND_POLLS = 30;
function isRegisteredConversationMessage(message, requestId=message?.request_id){
    return message?.role === 'user' && Boolean(requestId) && message.request_id === requestId
        && !String(message.id || '').startsWith('local-');
}
function conversationMessageForRequest(node, requestId){
    const matches = (node?.messages || []).filter(item => String(item?.request_id || '') === String(requestId) && item.role === 'user');
    return matches.find(item => isRegisteredConversationMessage(item, requestId)) || matches[0] || null;
}
function abandonUnregisteredConversationTask(node, requestId){
    const liveNode = canvasState.nodes.find(item => item.id === node?.id) || node;
    if(!liveNode) return;
    const before = (liveNode.messages || []).length;
    liveNode.messages = (liveNode.messages || []).filter(item => !(
        item?.role === 'user'
        && String(item?.request_id || '') === String(requestId)
        && !isRegisteredConversationMessage(item, requestId)
        && item?.status === 'pending'
    ));
    if(liveNode.messages.length !== before){
        render();
        toast(tr('smart.conversationTaskReleased'));
    }
}
function startConversationTaskPolling(node, requestId){
    if(!node || !requestId) return;
    const projectId = conversationProjectId();
    const pollKey = JSON.stringify([projectId, node.id, requestId]);
    if(conversationTaskPolls.has(pollKey)) return;
    const pollState = {cancelled:false};
    conversationTaskPolls.set(pollKey, pollState);
    (async() => {
        const deadline = Date.now() + 30 * 60 * 1000;
        let notFoundPolls = 0;
        try {
            while(!pollState.cancelled && Date.now() < deadline){
                let response = null;
                let controller = null;
                let timeoutId = null;
                try {
                    controller = new AbortController();
                    timeoutId = setTimeout(() => controller.abort(), 15000);
                    response = await fetch(conversationTaskUrl(projectId, node.id, requestId), {signal:controller.signal});
                } catch(_) {
                    response = null;
                } finally {
                    if(timeoutId) clearTimeout(timeoutId);
                }
                if(response?.ok){
                    notFoundPolls = 0;
                    const data = await response.json().catch(() => ({}));
                    if(data.canvas) applyConversationCanvasResponse(data.canvas);
                    if(data.status === 'completed' || data.status === 'failed'){
                        if(data.status === 'failed') toast(data.assistant?.error || data.message?.error || tr('smart.conversationTaskFailed'));
                        render();
                        return;
                    }
                    render();
                } else if(response?.status === 404){
                    // The initial POST may still be committing. A bounded
                    // window avoids leaving an AbortError placeholder pending
                    // for 30 minutes when the request was never registered.
                    notFoundPolls += 1;
                    if(notFoundPolls >= CONVERSATION_MAX_NOT_FOUND_POLLS){
                        abandonUnregisteredConversationTask(node, requestId);
                        return;
                    }
                }
                await conversationSleep(1000);
            }
        } finally {
            if(conversationTaskPolls.get(pollKey) === pollState) conversationTaskPolls.delete(pollKey);
        }
    })();
}
function resumeConversationTasks(){
    canvasState.nodes.filter(isSmartConversationNode).forEach(node => {
        (node.messages || []).filter(item => isRegisteredConversationMessage(item) && item.status === 'pending')
            .forEach(item => startConversationTaskPolling(node, item.request_id));
    });
}
function ensureConversationExtractionMenu(){
    let menu = document.querySelector('[data-extract-prompt-selection]');
    if(menu) return menu;
    menu = document.createElement('div');
    menu.className = 'conversation-extract-menu';
    menu.dataset.extractPromptSelection = '';
    menu.setAttribute('role', 'menu');
    menu.setAttribute('aria-hidden', 'true');
    menu.innerHTML = '<button type="button" role="menuitem" tabindex="0" aria-label="' + escapeHtml(tr('smart.extractSelectedText')) + '" data-extract-prompt-action><svg class="ico" aria-hidden="true"><use href="#i-text-cursor-input"/></svg><span>' + escapeHtml(tr('smart.extractSelectedText')) + '</span></button>';
    menu.addEventListener('mousedown', event => event.stopPropagation());
    menu.addEventListener('click', event => {
        event.stopPropagation();
        if(event.target.closest('[data-extract-prompt-action]')) extractConversationSelection();
    });
    menu.addEventListener('keydown', event => {
        if(event.key === 'Escape'){
            event.preventDefault();
            closeConversationExtractionMenu();
            return;
        }
        if((event.key === 'Enter' || event.key === ' ') && event.target.closest('[data-extract-prompt-action]')){
            event.preventDefault();
            extractConversationSelection();
        }
    });
    document.body.appendChild(menu);
    return menu;
}
function conversationSelectionFromDom(messageEl){
    const selection = window.getSelection?.();
    const range = selection?.rangeCount ? selection.getRangeAt(0) : null;
    const text = String(selection?.toString() || '');
    if(!text.trim() || !range || !messageEl?.contains(range.commonAncestorContainer)) return null;
    return {
        text,
        sourceNodeId:messageEl.closest('.image-node')?.dataset.id || '',
        sourceMessageId:messageEl.dataset.messageId || '',
    };
}
function rememberConversationTextSelection(){
    const selection = window.getSelection?.();
    const range = selection?.rangeCount ? selection.getRangeAt(0) : null;
    const text = String(selection?.toString() || '');
    if(!text.trim() || !range) return;
    const container = range.commonAncestorContainer;
    const element = container?.nodeType === 1 ? container : container?.parentElement;
    const messageEl = element?.closest?.('.conversation-node-message-text');
    const nodeEl = messageEl?.closest?.('.image-node');
    if(!messageEl || !nodeEl?.dataset.id) return;
    conversationSelectionCandidate = {
        text,
        sourceNodeId:nodeEl.dataset.id,
        sourceMessageId:messageEl.dataset.messageId || '',
        rememberedAt:performance.now(),
    };
}
function openConversationExtractionMenu(event, selection, returnFocus=null){
    if(!selection?.text?.trim() || !selection.sourceNodeId || !selection.sourceMessageId) return false;
    const menu = ensureConversationExtractionMenu();
    conversationSelection = {...selection};
    conversationExtractionReturnFocus = returnFocus;
    const left = Math.max(10, Math.min(window.innerWidth - 190, Number(event.clientX) + 6));
    const top = Math.max(10, Math.min(window.innerHeight - 48, Number(event.clientY) + 6));
    menu.style.left = `${left}px`;
    menu.style.top = `${top}px`;
    menu.classList.add('open');
    menu.setAttribute('aria-hidden', 'false');
    menu.querySelector('[data-extract-prompt-action]')?.focus({preventScroll:true});
    refreshIcons();
    return true;
}
function closeConversationExtractionMenu(){
    const menu = document.querySelector('[data-extract-prompt-selection]');
    menu?.classList.remove('open');
    menu?.setAttribute('aria-hidden', 'true');
    if(menu?.contains(document.activeElement) && conversationExtractionReturnFocus?.isConnected){
        conversationExtractionReturnFocus.focus({preventScroll:true});
    }
    conversationExtractionReturnFocus = null;
    conversationSelection = null;
}
function extractConversationSelection(){
    const selection = conversationSelection;
    if(!selection?.text || !selection.sourceNodeId || !selection.sourceMessageId) return;
    const source = canvasState.nodes.find(node => node.id === selection.sourceNodeId);
    const sourceRect = source ? nodeRect(source) : null;
    const point = sourceRect
        ? {x:sourceRect.x + sourceRect.width + 80, y:sourceRect.y}
        : viewportCenter();
    pushUndo();
    createPromptNode(point.x, point.y, {
        skipUndo:true,
        text:selection.text,
        sourceNodeId:selection.sourceNodeId,
        sourceMessageId:selection.sourceMessageId,
    });
    conversationSelectionCandidate = null;
    window.getSelection()?.removeAllRanges();
    closeConversationExtractionMenu();
    flushImportantProjectMutation();
}
// #392: explicit Agent settings use the same authoritative receive/pending path.
// A late request from a previous project must not enter the current editor.
function receiveAgentSettingsCanvas(nextCanvas, edit=null){
    if(!nextCanvas || !canvas || nextCanvas.id !== canvas.id
        || nextCanvas.project_id !== canvas.project_id) return false;
    const fields = (edit?.fields || []).filter(key => ['agentCli','agentHostSettings','model','autonomy','branches','current_branch'].includes(key));
    const remote = edit?.before && (nextCanvas.nodes || []).find(node => node.id === edit.before.id);
    const sameField = (left, right, key) => key === 'branches' && edit.addedBranchId
        ? [left, right].every(node => node.branches?.some(branch => branch.id === edit.addedBranchId))
        : smartCanvasDataEqual(left[key], right[key]);
    if(!applyMergedServerCanvas(nextCanvas)){
        // A broadcast may already have accepted this operation and a later
        // unrelated revision. Confirm its receipt against the pure authority,
        // never adopt the stale HTTP canvas or leave the old branch UI behind.
        const accepted = remote && smartCanvasServerShadow?.nodes?.find(node => node.id === remote.id);
        if(!smartCanvasResponseIsStale(nextCanvas) || !accepted || !fields.length
            || fields.some(key => !sameField(accepted, remote, key))) return false;
    }
    if(!edit?.before) return true;
    const live = canvasState.nodes.find(node => node.id === edit.before.id);
    // A later local action owns its own overlapping fields and protection.
    if(!remote || !live || fields.some(key => !sameField(live, remote, key))) return false;
    if(edit.recordUndo === false) return true;
    if(fields.some(key => ['agentCli','agentHostSettings','model'].includes(key))){
        pushAgentHostSettingsUndo(edit.before, remote);
        return true;
    }
    const before = {id:live.id}, after = {id:live.id};
    for(const key of fields){
        if(Object.prototype.hasOwnProperty.call(edit.before, key)) before[key] = smartCanvasDataClone(edit.before[key]);
        if(Object.prototype.hasOwnProperty.call(remote, key)) after[key] = smartCanvasDataClone(remote[key]);
        // Fork undo removes its own branch, never concurrent branch appends.
        if(key === 'branches' && edit.addedBranchId && Array.isArray(live.branches)){
            after.branches = smartCanvasDataClone(live.branches);
            before.branches = after.branches.filter(branch => branch.id !== edit.addedBranchId);
        }
    }
    if(smartCanvasDataEqual(before, after)) return true; // no-op, not a history step
    if(smartCanvasDataEqual(live.userTouchedAt, remote.userTouchedAt)){
        if(Object.prototype.hasOwnProperty.call(edit.before, 'userTouchedAt')) before.userTouchedAt = edit.before.userTouchedAt;
        if(Object.prototype.hasOwnProperty.call(remote, 'userTouchedAt')) after.userTouchedAt = remote.userTouchedAt;
    }
    // Record only this confirmed action, after receive/replay. A full pre-request
    // snapshot would also undo unrelated remote nodes or pending local content.
    pushUndo({actionDeltaVersion:1, actionDelta:smartCanvasActionDelta({nodes:[before]}, {nodes:[after]})});
    return true;
}
function applyConversationCanvasResponse(nextCanvas){
    if(!nextCanvas || typeof nextCanvas !== 'object') return false;
    const currentRevision = Number(canvas?.revision || 0);
    const responseRevision = Number(nextCanvas?.revision || 0);
    const acceptedRevision = Math.max(
        Number(conversationCanvasLastAcceptedRevision || 0),
        Number.isFinite(currentRevision) ? currentRevision : 0,
    );
    if(Number.isFinite(responseRevision) && responseRevision < acceptedRevision){
        return false;
    }
    if(!applyMergedServerCanvas(nextCanvas)) return false;
    conversationCanvasLastAcceptedRevision = Math.max(
        Number(conversationCanvasLastAcceptedRevision || 0),
        Number(canvas?.revision || 0),
        Number.isFinite(responseRevision) ? responseRevision : 0,
    );
    canvasUsesConnections = Object.prototype.hasOwnProperty.call(canvas || {}, 'connections');
    canvasState.nodes = (Array.isArray(canvas.nodes) ? canvas.nodes : []).map(hydrateProjectMediaReferences).map(normalizeLegacySmartNode).filter(Boolean);
    canvas.history = sortSmartHistoryLogs(hydrateProjectMediaReferences(canvas.history || []));
    canvas.connections = Array.isArray(canvas.connections) ? canvas.connections : [];
    settleSmartCanvasPendingView();
    if(smartCanvasPendingState().journal.hasPending()) scheduleSave();
    return true;
}
if(params.get('browserTest') === '1') window.__issue13ApplyConversationCanvasResponse = applyConversationCanvasResponse;
// Conversation outbox protocol: first send/replay/reload share these registered
// hooks. Only a pure server canvas proves persistence; only a formal receipt
// acknowledges an intent. HTTP failure alone proves neither.
function conversationActionContext(entry){
    return {projectId:conversationProjectId(), canvasId:canvas.id, nodeId:entry.nodeId,
        actionId:entry.actionId, payload:smartCanvasDataClone(entry.payload)};
}
function assertConversationActionContext(entry, context){
    const live = canvasState.nodes.find(node => node.id === context.nodeId);
    const intents = live === undefined ? [] : canvasCore.smartConversationPendingIntents(live);
    const record = intents.some(intent => intent.source === 'outbox' && intent.actionId === context.actionId
        && smartCanvasDataEqual(intent.payload, context.payload));
    const message = conversationMessageForRequest(live, context.payload.requestId);
    const registered = isRegisteredConversationMessage(message, context.payload.requestId)
        && String(message.text ?? message.content ?? '') === context.payload.text
        && (!Object.prototype.hasOwnProperty.call(message,'user_edit') || message.user_edit === (context.payload.humanIntent === true));
    if(context.projectId !== conversationProjectId() || context.canvasId !== canvas.id
        || context.nodeId !== entry.nodeId || context.actionId !== entry.actionId
        || !smartCanvasDataEqual(context.payload, entry.payload) || (!record && !registered)){
        const error = new Error(tr('smart.canvasConflict'));
        error.conversationConflict = true;
        throw error;
    }
}
async function prepareConversationAction(entry){
    const payload = entry.payload || {};
    const v1 = Object.prototype.hasOwnProperty.call(payload, 'conversationProtocol');
    const invalid = !String(payload.requestId || '').trim() || !String(payload.text || '').trim()
        || (payload.projectId !== undefined && payload.projectId !== conversationProjectId())
        || (payload.nodeId !== undefined && payload.nodeId !== entry.nodeId)
        || (v1 && (payload.conversationProtocol !== 1 || payload.projectId !== conversationProjectId()
            || payload.nodeId !== entry.nodeId || typeof payload.humanIntent !== 'boolean'));
    if(invalid){
        const error = new Error(tr('smart.canvasConflict'));
        error.conversationConflict = true;
        throw error;
    }
    const context = conversationActionContext(entry);
    assertConversationActionContext(entry, context);
    return queryConversationRegistration(entry, context);
}
function conversationEntryRecordMatches(record, entry){
    return record?.kind === 'conversation' && record.actionId === entry.actionId
        && smartCanvasDataEqual(record.payload, entry.payload);
}
function confirmConversationAction(entry){
    const requestId = entry.payload.requestId;
    const clean = (value, field) => !Array.isArray(value) ? value : value.filter(item => field === 'messages'
        ? !(item?.role === 'user' && item.request_id === requestId && !isRegisteredConversationMessage(item, requestId))
        : !conversationEntryRecordMatches(item, entry));
    // Remove only this intent's overlay, never acknowledge a whole-node checkpoint.
    observeSmartCanvasPending();
    const state = smartCanvasPendingState();
    state.journal.rewriteDeltas(delta => ({...delta, changes:delta.changes.map(change => {
        if(change.path[0] !== 'nodes' || change.path[1]?.id !== entry.nodeId) return change;
        const next = {...change};
        for(const side of ['before', 'after']){
            if(change.path.length === 3 && ['messages','pendingActionResumes'].includes(change.path[2])) next[side] = clean(change[side], change.path[2]);
            else if(change.path.length === 2 && change[side]){
                next[side] = {...change[side]};
                for(const field of ['messages','pendingActionResumes']) if(field in next[side]) next[side][field] = clean(next[side][field], field);
            }
        }
        return next;
    }).filter(change => change.beforePresent !== change.afterPresent || !smartCanvasDataEqual(change.before, change.after))}));
    const live = canvasState.nodes.find(node => node.id === entry.nodeId);
    if(live){
        if(Array.isArray(live.pendingActionResumes)) live.pendingActionResumes = clean(live.pendingActionResumes, 'pendingActionResumes');
        if(Array.isArray(live.messages)) live.messages = clean(live.messages, 'messages');
        live.conversationSending = false;
    }
    settleSmartCanvasPendingView();
    // The receipt can be older than another accepted response. Project the latest
    // pure shadow through the usual receiver, not the stale receipt's canvas.
    applyConversationCanvasResponse(state.server);
}
function acceptConversationRegistration(data, entry){
    applyConversationCanvasResponse(data.canvas);
    const payload = entry.payload;
    const remote = data.canvas.nodes.find(node => node.id === entry.nodeId);
    const message = conversationMessageForRequest(remote, payload.requestId);
    if(!isRegisteredConversationMessage(message, payload.requestId)) return false;
    if(String(message.text ?? message.content ?? '') !== payload.text
        || (Object.prototype.hasOwnProperty.call(message, 'user_edit') && message.user_edit !== (payload.humanIntent === true))){
        const error = new Error(tr('smart.canvasConflict'));
        error.conversationConflict = true;
        throw error;
    }
    confirmConversationAction(entry);
    const fresh = canvasState.nodes.find(node => node.id === entry.nodeId);
    if((data.status || message.status) === 'pending' && fresh) startConversationTaskPolling(fresh, payload.requestId);
    render();
    return true;
}
async function queryConversationRegistration(entry, context){
    assertConversationActionContext(entry, context);
    const payload = context.payload;
    const response = await fetch(conversationTaskUrl(context.projectId, context.nodeId, payload.requestId), {cache:'no-store'});
    assertConversationActionContext(entry, context);
    const data = await response.json();
    assertConversationActionContext(entry, context);
    if(data.canvas && acceptConversationRegistration(data, entry)) return true;
    const canvasResponse = await fetch(`/api/project-library/${encodeURIComponent(context.projectId)}`, {cache:'no-store'});
    assertConversationActionContext(entry, context);
    const body = await canvasResponse.json();
    assertConversationActionContext(entry, context);
    const server = body.canvas;
    if(server && acceptConversationRegistration({canvas:server}, entry)) return true;
    if(!canvasResponse.ok || !server || smartCanvasResponseIsStale(server)) throw new Error(tr('smart.conversationSendFailed'));
    const node = server.nodes.find(node => node.id === entry.nodeId);
    if(!(node?.pendingActionResumes || []).some(record => conversationEntryRecordMatches(record, entry))){
        const error = new Error(tr('smart.canvasConflict'));
        error.conversationConflict = true;
        throw error;
    }
    return false;
}
function bindConversationNodeControls(el, node){
    el.querySelectorAll('.conversation-node-control').forEach(control => {
        control.addEventListener('mousedown', event => event.stopPropagation());
        control.addEventListener('click', event => event.stopPropagation());
    });
    el.querySelector('[data-conversation-dock]')?.addEventListener('click', openSmartChatDock);
    const collapse = el.querySelector('[data-conversation-collapse]');
    collapse?.addEventListener('click', event => {
        event.preventDefault();
        event.stopPropagation();
        const action = beginSmartNodeHumanEdit([node], ['conversation_collapsed']);
        node.conversation_collapsed = node.conversation_collapsed !== true;
        finishSmartNodeHumanEdit(action);
        render();
        scheduleSave();
        flushImportantProjectMutation();
    });
    el.querySelectorAll('.conversation-node-message-text').forEach(messageEl => {
        messageEl.addEventListener('pointerdown', event => event.stopPropagation());
        messageEl.addEventListener('mousedown', event => event.stopPropagation());
        messageEl.addEventListener('click', event => {
            event.stopPropagation();
            if(canvasState.selectedId !== node.id){
                canvasState.selectedId = node.id;
                canvasState.selectedIds = [];
                canvasState.selectedImage = {nodeId:'', index:-1};
                render();
            }
        });
        messageEl.addEventListener('contextmenu', event => {
            const liveSelection = conversationSelectionFromDom(messageEl);
            const messageId = messageEl.dataset.messageId || '';
            const cachedSelection = conversationSelectionCandidate;
            const selection = liveSelection || (
                cachedSelection?.sourceNodeId === node.id
                && cachedSelection?.sourceMessageId === messageId
                && performance.now() - Number(cachedSelection.rememberedAt || 0) < 1500
                    ? cachedSelection
                    : null
            );
            if(!selection?.text || !selection.sourceNodeId || !selection.sourceMessageId) return;
            event.preventDefault();
            event.stopPropagation();
            openConversationExtractionMenu(event, selection, messageEl);
        });
        messageEl.addEventListener('keydown', event => {
            if(!(event.key === 'ContextMenu' || (event.shiftKey && event.key === 'F10'))) return;
            const messageId = messageEl.dataset.messageId || '';
            const selection = conversationSelectionFromDom(messageEl);
            if(!selection?.text || !selection.sourceMessageId) return;
            event.preventDefault();
            event.stopPropagation();
            const rect = messageEl.getBoundingClientRect();
            openConversationExtractionMenu({clientX:rect.left + 12, clientY:rect.bottom - 8}, selection, messageEl);
        });
    });
}

function selectedLocalEditMedia(node){
    const roles = syncLocalEditInputRoles(node);
    const original = localEditOriginalItem(node);
    if(!original) throw new Error(localEditOriginalUnavailableText(node));
    const references = roles.referenceNodes.flatMap(id => {
        const source = canvasState.nodes.find(item => item.id === id);
        if(!source) throw new Error(trf('smart.generationMediaCheckFailed', {name:id}));
        return (source.images || []).filter(item => item?.asset_id || mediaReferenceSource(item));
    });
    // #197: both live and replay requests address the pinned original by ID, not by its display URL.
    return [{asset_id:original.asset_id, name:original.name}, ...references];
}
async function assertSavedLocalEditMedia(node){
    const projectId = canvas?.project_id || canvas?.project || canvasId;
    const current = () => !canvasProjectDeleted() && (canvas?.project_id || canvas?.project || canvasId) === projectId
        && canvasState.nodes.find(item => item.id === node.id);
    const input = live => ({refs:selectedLocalEditMedia(live), prompt:live.prompt, displayPrompt:JSON.stringify([
        live.localEditInputRoles, live.mode, live.aspect_ratio, live.generation_size, live.generation_resolution,
        live.selectionType, live.selection, live.feather_radius
    ])});
    const initial = input(node);
    const receipts = new Map();
    const [, ...referenceIds] = await assertSavedGenerationMedia(initial.refs, {receipts, isCurrent:current});
    if(!current() || generationRequestFingerprint(input(current()), {receipts}) !== generationRequestFingerprint(initial, {receipts})){
        throw new Error(tr('smart.generationInputChanged'));
    }
    return [...new Set(referenceIds)];
}
async function submitLocalEditRequest(live, expectedAssetId=live.original_asset_id){
    const projectId = canvas?.project_id || canvas?.project || canvasId;
    try {
        syncLocalEditInputRoles(live);
        if(!live.original_asset_id) throw new Error(localEditOriginalUnavailableText(live));
        if(expectedAssetId && expectedAssetId !== live.original_asset_id) throw new Error(tr('smart.localEditOriginalChanged'));
        if(!localEditHasSelection(live)) throw new Error(tr('smart.localEditNeedSelection'));
        const references = await assertSavedLocalEditMedia(live);
        live = canvasState.nodes.find(node => node.id === live.id) || live;
        if(expectedAssetId && expectedAssetId !== live.original_asset_id) throw new Error(tr('smart.localEditOriginalChanged'));
        if(!localEditHasSelection(live)) throw new Error(tr('smart.localEditNeedSelection'));
        const response = await fetch(`/api/project-library/${encodeURIComponent(projectId)}/local-edit`, {method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify({
            original_asset_id:live.original_asset_id, reference_asset_ids:references, prompt:live.prompt,
            mode:live.mode, aspect_ratio:live.aspect_ratio || '', size:live.generation_size || '1024x1024', resolution:live.generation_resolution || '1k', selection:live.mode === 'modify' ? live.selection : {type:live.selectionType || 'freehand', points:live.selection}, feather_radius:live.feather_radius, result_node_id:live.id, base_revision:Number(canvas?.revision || 0)
        })});
        if(!response.ok) throw new Error(await responseErrorMessage(response, tr('smart.localEditFailed')));
        const data = await response.json();
        live.output_asset_id = data.assets?.output?.asset_id || '';
        live.model_result_asset_id = data.assets?.model_result?.asset_id || '';
        live.images = live.output_asset_id ? [{asset_id:live.output_asset_id, url:`/api/project-library/${encodeURIComponent(projectId)}/media/${encodeURIComponent(live.output_asset_id)}`, kind:'image', name:'local-edit-output.png'}] : [];
        // 先清 busy 再 rebase：applyConversationCanvasResponse 会把本地快照（canvasForStorage）
        // 合入服务端响应，busy 是瞬态 UI 标志，绝不能泄漏进合并后的节点状态。
        live._leBusy = false;
        if(data.canvas?.canvas) applyConversationCanvasResponse(data.canvas.canvas);
        const fresh = canvasState.nodes.find(n => n.id === live.id) || live;
        fresh._leBusy = false;
        if(!fresh.output_asset_id){ fresh.output_asset_id = live.output_asset_id; fresh.model_result_asset_id = live.model_result_asset_id; fresh.images = live.images; }
        toast(tr('smart.localEditDone'));
        render();
    } catch(error){
        live._leBusy = false;
        toast(error.message || tr('smart.localEditFailed'));
        render();
    }
}
function bindLocalEditNodeControls(el, node){
    syncLocalEditInputRoles(node);
    el.querySelectorAll('[data-local-edit-connect-role]').forEach(btn => {
        btn.addEventListener('mousedown', e => { e.preventDefault(); e.stopPropagation(); });
        btn.addEventListener('click', e => { e.preventDefault(); e.stopPropagation(); const action = beginSmartNodeHumanEdit([node], ['localEditActiveRole']); node.localEditActiveRole = btn.dataset.localEditConnectRole; finishSmartNodeHumanEdit(action); render(); scheduleSave(); });
    });
    el.querySelectorAll('[data-local-edit-mode]').forEach(btn => {
        btn.addEventListener('mousedown', e => { e.preventDefault(); e.stopPropagation(); });
        btn.addEventListener('click', e => {
            e.preventDefault(); e.stopPropagation();
            const nextMode = btn.dataset.localEditMode === 'retain' ? 'retain' : 'modify';
            if(nextMode === node.mode) return;
            const size = sourceImageSize();
            const action = beginSmartNodeHumanEdit([node], ['mode', 'selection', '_leSelectionAsset']);
            node.mode = nextMode;
            if(nextMode === 'modify'){
                if(!localEditHasSelection(node)){
                    node.selection = size ? (localEditFullImageRect(size.width, size.height, selectionAspect()) || []) : [];
                    if(node.selection.length) node._leSelectionAsset = previewAssetId;
                }
            } else if(Array.isArray(node.selection) && node.selection.length && !Array.isArray(node.selection[0])){
                // 矩形选区无法直接转点列：清空，等用户按新形状重画。
                node.selection = [];
            }
            finishSmartNodeHumanEdit(action);
            render(); scheduleSave();
        });
    });
    const prompt = el.querySelector('[data-local-edit-role="prompt"]');
    const ratio = el.querySelector('[data-local-edit-ratio]');
    const shape = el.querySelector('[data-local-edit-shape]');
    const generationSize = el.querySelector('[data-local-edit-size]');
    const generationResolution = el.querySelector('[data-local-edit-resolution]');
    const feather = el.querySelector('[data-local-edit-feather]');
    const selectionCanvas = el.querySelector('[data-local-edit-selection-canvas]');
    const selectionPreview = el.querySelector('[data-local-edit-preview]');
    const previewAssetId = node.original_asset_id;
    let selectionDrag = null;
    let previewFailed = false;
    const sourceImageSize = () => {
        // Draw in the served original's pixel space, not thumbnail dimensions or stale DOM.
        if(!previewAssetId || previewAssetId !== localEditOriginalItem(node)?.asset_id || !selectionPreview?.naturalWidth || !selectionPreview.naturalHeight) return null;
        return {width:selectionPreview.naturalWidth, height:selectionPreview.naturalHeight};
    };
    const displayPoint = event => {
        const bounds = selectionCanvas?.getBoundingClientRect();
        if(!bounds || !bounds.width || !bounds.height) return {x:0, y:0};
        return {
            x: Math.max(0, Math.min(bounds.width, event.clientX - bounds.left)),
            y: Math.max(0, Math.min(bounds.height, event.clientY - bounds.top))
        };
    };
    const sourcePoint = (point, size) => {
        const bounds = selectionCanvas?.getBoundingClientRect() || {width:1, height:1};
        return [
            Math.max(0, Math.min(size.width - 1, Math.round(point.x * size.width / Math.max(1, bounds.width)))),
            Math.max(0, Math.min(size.height - 1, Math.round(point.y * size.height / Math.max(1, bounds.height))))
        ];
    };
    const selectionAspect = () => {
        const ratioValue = String(node.aspect_ratio || '1:1').split(':').map(Number);
        return ratioValue.length === 2 && ratioValue[0] > 0 && ratioValue[1] > 0 ? ratioValue[0] / ratioValue[1] : 1;
    };
    const displayRectFromDrag = draft => {
        if(!draft?.start || !draft?.current || !selectionCanvas) return null;
        const bounds = selectionCanvas.getBoundingClientRect();
        const maxWidth = Math.max(1, bounds.width), maxHeight = Math.max(1, bounds.height);
        const aspect = selectionAspect();
        let x = Math.min(draft.start.x, draft.current.x), y = Math.min(draft.start.y, draft.current.y);
        let w = Math.abs(draft.current.x - draft.start.x), h = Math.abs(draft.current.y - draft.start.y);
        if(w < 1 && h < 1) return null;
        if(w / Math.max(1, h) > aspect) h = w / aspect; else w = h * aspect;
        if(w > maxWidth){ w = maxWidth; h = w / aspect; }
        if(h > maxHeight){ h = maxHeight; w = h * aspect; }
        x = Math.max(0, Math.min(maxWidth - w, x));
        y = Math.max(0, Math.min(maxHeight - h, y));
        return {x, y, w, h};
    };
    const strokeSmoothPath = (ctx, pts) => {
        ctx.beginPath();
        if(pts.length < 2){ ctx.stroke(); return; }
        ctx.moveTo(pts[0].x, pts[0].y);
        if(pts.length === 2){ ctx.lineTo(pts[1].x, pts[1].y); }
        else {
            for(let i = 1; i < pts.length - 1; i++){
                const midX = (pts[i].x + pts[i + 1].x) / 2, midY = (pts[i].y + pts[i + 1].y) / 2;
                ctx.quadraticCurveTo(pts[i].x, pts[i].y, midX, midY);
            }
            ctx.lineTo(pts[pts.length - 1].x, pts[pts.length - 1].y);
        }
        ctx.stroke();
    };
    const drawSelection = draft => {
        if(!selectionCanvas) return;
        const bounds = selectionCanvas.getBoundingClientRect();
        const width = Math.max(1, Math.round(bounds.width));
        const height = Math.max(1, Math.round(bounds.height));
        const dpr = Math.max(1, Number(window.devicePixelRatio || 1));
        if(selectionCanvas.width !== Math.round(width * dpr) || selectionCanvas.height !== Math.round(height * dpr)){
            selectionCanvas.width = Math.round(width * dpr);
            selectionCanvas.height = Math.round(height * dpr);
        }
        const ctx = selectionCanvas.getContext('2d');
        if(!ctx) return;
        ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
        ctx.clearRect(0, 0, width, height);
        const size = sourceImageSize();
        if(!size) return;
        const selectionStyles = getComputedStyle(selectionCanvas);
        ctx.fillStyle = selectionStyles.getPropertyValue('--accent-soft').trim();
        ctx.strokeStyle = selectionStyles.getPropertyValue('--accent').trim();
        ctx.lineWidth = 2;
        if(node.mode === 'modify'){
            const dragRect = displayRectFromDrag(draft);
            if(dragRect){
                ctx.fillRect(dragRect.x, dragRect.y, dragRect.w, dragRect.h);
                ctx.strokeRect(dragRect.x, dragRect.y, dragRect.w, dragRect.h);
                return;
            }
            const rect = Array.isArray(node.selection) && node.selection.length === 4 ? node.selection : null;
            if(!rect) return;
            const x = Number(rect[0]) * width / size.width;
            const y = Number(rect[1]) * height / size.height;
            const w = Math.max(1, (Number(rect[2]) - Number(rect[0])) * width / size.width);
            const h = Math.max(1, (Number(rect[3]) - Number(rect[1])) * height / size.height);
            ctx.fillRect(x, y, w, h); ctx.strokeRect(x, y, w, h);
            return;
        }
        // Match the backend rasterizer's 12-original-pixel stroke for freehand and curve.
        let displayPts;
        if(Array.isArray(draft?.points) && draft.points.length) displayPts = draft.points;
        else displayPts = (Array.isArray(node.selection) ? node.selection : []).map(p => ({
            x: Number(p?.[0] || 0) * width / size.width,
            y: Number(p?.[1] || 0) * height / size.height
        }));
        if(!displayPts.length) return;
        ctx.lineJoin = 'round'; ctx.lineCap = 'round';
        const strokeW = Math.max(2, 12 * width / size.width);
        if(node.selectionType === 'polygon'){
            ctx.beginPath();
            displayPts.forEach((p, i) => i === 0 ? ctx.moveTo(p.x, p.y) : ctx.lineTo(p.x, p.y));
            if(draft?.rubber) ctx.lineTo(draft.rubber.x, draft.rubber.y);
            if(draft){ ctx.stroke(); }
            else { ctx.closePath(); ctx.fill(); ctx.stroke(); }
            ctx.beginPath(); ctx.arc(displayPts[0].x, displayPts[0].y, 5, 0, Math.PI * 2);
            ctx.fillStyle = ctx.strokeStyle; ctx.fill();
            return;
        }
        ctx.lineWidth = strokeW;
        if(node.selectionType === 'curve'){
            const pts = (draft?.rubber && draft.points?.length) ? [...displayPts, draft.rubber] : displayPts;
            strokeSmoothPath(ctx, pts);
            return;
        }
        ctx.beginPath();
        displayPts.forEach((p, i) => i === 0 ? ctx.moveTo(p.x, p.y) : ctx.lineTo(p.x, p.y));
        ctx.stroke();
    };
    const commitSelection = displayPoints => {
        const size = sourceImageSize();
        if(!selectionCanvas || !size) return;
        const action = beginSmartNodeHumanEdit([node], ['selection', '_leSelectionAsset']);
        if(node.mode === 'modify'){
            const displayRect = displayRectFromDrag(selectionDrag);
            if(!displayRect || displayRect.w < 2 || displayRect.h < 2) return;
            const bounds = selectionCanvas.getBoundingClientRect();
            let left = Math.round(displayRect.x * size.width / Math.max(1, bounds.width));
            let top = Math.round(displayRect.y * size.height / Math.max(1, bounds.height));
            let w = Math.round(displayRect.w * size.width / Math.max(1, bounds.width));
            let h = Math.round(displayRect.h * size.height / Math.max(1, bounds.height));
            const ratio = selectionAspect();
            if(w / Math.max(1, h) > ratio) w = Math.max(1, Math.round(h * ratio));
            else h = Math.max(1, Math.round(w / ratio));
            left = Math.max(0, Math.min(size.width - w, left));
            top = Math.max(0, Math.min(size.height - h, top));
            node.selection = [left, top, left + w, top + h];
        } else {
            const points = (displayPoints || []).map(point => sourcePoint(point, size));
            const min = node.selectionType === 'polygon' ? 3 : 2;
            if(points.length < min) return;
            node.selection = points;
        }
        node._leSelectionAsset = previewAssetId;
        finishSmartNodeHumanEdit(action);
        sync();
    };
    const beginSelectionPointer = event => {
        if(event.button !== 0 || !selectionCanvas || !sourceImageSize()) return;
        event.preventDefault(); event.stopPropagation();
        try { selectionCanvas.setPointerCapture?.(event.pointerId); } catch (_) { /* #348: 防御性——setPointerCapture 失败不影响选择框绘制 */ }
        const point = displayPoint(event);
        if(node.mode === 'modify'){
            selectionDrag = {start:point, current:point};
            drawSelection(selectionDrag);
            return;
        }
        if(!selectionDrag || node.selectionType === 'freehand'){
            selectionDrag = {points:[point]};
            drawSelection(selectionDrag);
            return;
        }
        // polygon / curve：每次点击加一个点；polygon 点回起点（14px 内）闭合提交
        if(node.selectionType === 'polygon' && selectionDrag.points.length >= 3){
            const first = selectionDrag.points[0];
            if(Math.hypot(point.x - first.x, point.y - first.y) < 14){ commitSelection(selectionDrag.points); selectionDrag = null; return; }
        }
        const lastPt = selectionDrag.points[selectionDrag.points.length - 1];
        if(!selectionDrag.points.length || Math.hypot(point.x - lastPt.x, point.y - lastPt.y) >= 3) selectionDrag.points.push(point);
        drawSelection(selectionDrag);
    };
    const moveSelectionPointer = event => {
        if(!selectionDrag) return;
        event.preventDefault(); event.stopPropagation();
        const point = displayPoint(event);
        if(node.mode === 'modify'){
            selectionDrag.current = point;
        } else if(node.selectionType === 'freehand'){
            if(!selectionDrag.points.length || Math.hypot(point.x - selectionDrag.points[selectionDrag.points.length - 1].x, point.y - selectionDrag.points[selectionDrag.points.length - 1].y) >= 2) selectionDrag.points.push(point);
        } else {
            selectionDrag.rubber = point;
        }
        drawSelection(selectionDrag);
    };
    const endSelectionPointer = event => {
        if(!selectionDrag) return;
        event.preventDefault(); event.stopPropagation();
        try { selectionCanvas?.releasePointerCapture?.(event.pointerId); } catch (_) { /* #348: 防御性——指针可能已释放，选择提交继续 */ }
        if(node.mode === 'modify' || node.selectionType === 'freehand'){
            commitSelection(node.mode === 'modify' ? null : selectionDrag.points);
            selectionDrag = null;
        }
    };
    const doubleClickSelection = event => {
        event.preventDefault(); event.stopPropagation();
        if(node.mode !== 'retain' || node.selectionType === 'freehand') return;
        const min = node.selectionType === 'polygon' ? 3 : 2;
        if(selectionDrag?.points?.length >= min) commitSelection(selectionDrag.points);
        selectionDrag = null;
        drawSelection();
    };
    selectionCanvas?.addEventListener('pointerdown', beginSelectionPointer);
    selectionCanvas?.addEventListener('pointermove', moveSelectionPointer);
    selectionCanvas?.addEventListener('pointerup', endSelectionPointer);
    selectionCanvas?.addEventListener('pointercancel', event => {
        event.preventDefault(); event.stopPropagation();
        try { selectionCanvas.releasePointerCapture?.(event.pointerId); } catch (error) {
            // #348: pointercancel may arrive after capture was released; draft cleanup must continue.
            console.warn('local-edit pointercancel capture already released', error);
        }
        selectionDrag = null;
        drawSelection();
    });
    selectionCanvas?.addEventListener('dblclick', doubleClickSelection);
    const resetSelection = () => {
        const size = sourceImageSize();
        if(!size) return;
        const action = beginSmartNodeHumanEdit([node], ['selection', '_leSelectionAsset']);
        node.selection = node.mode === 'modify' ? (localEditFullImageRect(size.width, size.height, selectionAspect()) || []) : [];
        node._leSelectionAsset = previewAssetId;
        finishSmartNodeHumanEdit(action);
        sync();
    };
    el.querySelector('[data-local-edit-reset-selection]')?.addEventListener('click', e => { e.preventDefault(); e.stopPropagation(); resetSelection(); });
    const previewLoaded = () => {
        const size = sourceImageSize();
        if(!size) return;
        previewFailed = false;
        // Prevent object-fit letterboxing from skewing selection coordinates.
        const stage = selectionPreview.closest('[data-local-edit-stage]');
        if(stage) stage.style.aspectRatio = `${size.width} / ${size.height}`;
        if(node.mode === 'modify' && !localEditHasSelection(node)){
            node.selection = localEditFullImageRect(size.width, size.height, selectionAspect()) || [];
            node._leSelectionAsset = previewAssetId;
            sync();
        } else {
            updateSubmitState();
            drawSelection();
        }
    };
    const previewUnavailable = () => {
        previewFailed = true;
        updateSubmitState();
    };
    selectionPreview?.addEventListener('load', previewLoaded);
    selectionPreview?.addEventListener('error', previewUnavailable);
    const sync = (fields=[]) => {
        const action = fields.length ? beginSmartNodeHumanEdit([node], fields, fields.includes('prompt')) : null;
        syncLocalEditInputRoles(node);
        const roleMap = node.localEditInputRoles || {};
        const promptNodeIds = Array.from(new Set([...(roleMap.promptNodes || []), roleMap.promptNode].filter(Boolean)));
        const promptTexts = promptNodeIds.map(id => canvasState.nodes.find(item => item.id === id))
            .map(item => String(item?.text || item?.prompt || '').trim()).filter(Boolean);
        node.prompt = promptTexts.length ? promptTexts.join('\n\n') : String(prompt?.value || '');
        node.feather_radius = Math.max(0, Number(feather?.value || 0));
        node.aspect_ratio = String(ratio?.value || node.aspect_ratio || '1:1');
        node.generation_size = String(generationSize?.value || node.generation_size || '1024x1024');
        node.generation_resolution = String(generationResolution?.value || node.generation_resolution || '1k');
        node.selectionType = String(shape?.value || node.selectionType || 'polygon');
        if(action) finishSmartNodeHumanEdit(action);
        updateSubmitState();
        drawSelection();
        scheduleSave();
    };
    const updateSubmitState = () => {
        const state = !node.original_asset_id || previewFailed ? 'needOriginal'
            : !localEditHasSelection(node) ? 'needSelection'
            : !String(node.prompt || '').trim() ? 'needPrompt'
            : node._leBusy ? 'busy'
            : node.output_asset_id ? 'done'
            : 'ready';
        const texts = {
            needOriginal: localEditOriginalUnavailableText(node),
            needSelection: tr('smart.localEditNeedSelection'),
            needPrompt: tr('smart.localEditNeedPrompt'),
            busy: tr('smart.localEditGenerating'),
            done: tr('smart.localEditResultReady'),
            ready: tr('smart.localEditReady')
        };
        const status = el.querySelector('[data-local-edit-status]');
        const submit = el.querySelector('[data-local-edit-submit]');
        if(status){ status.textContent = texts[state]; status.classList.toggle('is-blocked', ['needOriginal','needSelection','needPrompt'].includes(state)); }
        if(submit){ submit.disabled = state === 'needOriginal' || state === 'needSelection' || state === 'needPrompt' || state === 'busy'; submit.classList.toggle('is-busy', state === 'busy'); }
    };
    const syncHumanInput = (input, field) => {
        if(input.disabled || input.readOnly || node._leBusy) return;
        sync([field]);
    };
    [[prompt, 'prompt'], [feather, 'feather_radius']].forEach(([input, field]) => input?.addEventListener('input', () => syncHumanInput(input, field)));
    [[ratio, 'aspect_ratio'], [shape, 'selectionType'], [generationSize, 'generation_size'], [generationResolution, 'generation_resolution']].forEach(([input, field]) => input?.addEventListener('change', () => syncHumanInput(input, field)));
    el.querySelector('[data-local-edit-submit]')?.addEventListener('click', async e => {
        e.preventDefault(); e.stopPropagation(); sync();
        if(!sourceImageSize() || previewFailed){ toast(localEditOriginalUnavailableText(node)); return; }
        if(!localEditHasSelection(node)){ toast(tr('smart.localEditNeedSelection')); return; }
        if(!String(node.prompt || '').trim()){ toast(tr('smart.localEditNeedPrompt')); return; }
        const originalAssetId = node.original_asset_id;
        const button = e.currentTarget;
        bindLocalEditNodeControls.preparing ??= new Set();
        const key = JSON.stringify([canvas?.project_id || canvas?.project || canvasId, node.id]);
        if(bindLocalEditNodeControls.preparing.has(key) || node._leBusy) return;
        bindLocalEditNodeControls.preparing.add(key);
        try { await assertSavedLocalEditMedia(node); }
        catch(error){ toast(error.message || tr('smart.localEditFailed')); return; }
        finally { bindLocalEditNodeControls.preparing.delete(key); }
        const active = canvasState.nodes.find(item => item.id === node.id);
        if(!active || active._leBusy || originalAssetId !== active.original_asset_id || !localEditHasSelection(active)) return;
        active._leBusy = true;
        button.disabled = true;
        const statusEl = el.querySelector('[data-local-edit-status]');
        if(statusEl) statusEl.textContent = tr('smart.localEditGenerating');
        try {
            if(typeof flushProjectCanvasBeforeGeneration === 'function' && !await flushProjectCanvasBeforeGeneration()){
                // #197: save the clicked original so an intervening rewire cannot change the replay.
                queueSmartPendingActionResume('local-edit', node.id, live => submitLocalEditRequest(live, originalAssetId), {originalAssetId});
                toast(tr('smart.canvasLocalEditPendingAfterSave'));
                render();
                const freshButton = document.querySelector(`.local-edit-node[data-id="${node.id}"] [data-local-edit-submit]`);
                if(freshButton) freshButton.disabled = true;
                return;
            }
            const live = canvasState.nodes.find(item => item.id === node.id);
            if(live) await submitLocalEditRequest(live, originalAssetId);
        } finally { button.disabled = false; }
    });
    sync();
    if(selectionPreview?.complete){
        if(selectionPreview.naturalWidth) previewLoaded();
        else previewUnavailable();
    }
}
function bindNodeEvents(){
    window.canvasResultRetrieval?.bind(world);
    world.querySelectorAll('.image-node').forEach(el => {
        const id = el.dataset.id;
        if(promptNodeFlowView.mode === 'flow' && promptNodeFlowView.element === el) return;
        const nodeForControls = canvasState.nodes.find(n => n.id === id);
        if(isSmartConversationNode(nodeForControls)) bindConversationNodeControls(el, nodeForControls);
        if(isSmartAgentNode(nodeForControls)){
            bindAgentNodeControls(el, nodeForControls);
            bindAgentHeadControls(el, nodeForControls);
        }
        if(isSmartAgentTaskNode(nodeForControls)) bindAgentTaskNodeControls(el, nodeForControls);
        if(nodeForControls?.type === NODE_TYPE_LOCAL_EDIT) bindLocalEditNodeControls(el, nodeForControls);
        if(nodeForControls?.type === NODE_TYPE_PROMPT) bindPromptNodeControls(el, nodeForControls);
        if(nodeForControls?.type === NODE_TYPE_LOOP) bindLoopNodeControls(el, nodeForControls);
        if(isSmartGroupNode(nodeForControls) && !isSmartLayoutFrame(nodeForControls)){
            el.ondblclick = e => {
                e.preventDefault();
                e.stopPropagation();
                canvasState.selectedId = id;
                canvasState.selectedIds = [];
                canvasState.selectedImage = {nodeId:'', index:-1};
                openCreateMenu(e, {groupId:id});
            };
        }
        el.addEventListener('mousedown', e => {
            // 只拦截上一手势派生的 click，不吞掉下一次快速点击。
            if(e.button === 0) suppressNodeClickUntil = 0;
        }, true);
        el.onclick = e => {
            e.stopPropagation();
            if(Date.now() < suppressNodeClickUntil || handleModifiedNodeClick(e, id)) return;
            const node = canvasState.nodes.find(n => n.id === id);
            hideRunTimerForNode(node);
            const alreadySelected = canvasState.selectedId === id && canvasState.selectedIds.length === 0 && canvasState.selectedImage.nodeId === '';
            canvasState.selectedId = id;
            canvasState.selectedIds = [];
            canvasState.selectedImage = {nodeId:'', index:-1};
            if(smartCascadeAnyRunning()) smartCascadeSilentSelection = false;
            if(alreadySelected){
                syncSelectionUi();
                updateComposer();
                return;
            }
            render();
        };
        if(!isSmartGroupNode(nodeForControls) || isSmartLayoutFrame(nodeForControls)) el.ondblclick = e => e.stopPropagation();
        const nodeDrop = el.querySelector('.node-drop');
        nodeDrop?.addEventListener('mousedown', e => {
            if(e.button !== 0) return;
            e.preventDefault();
            e.stopPropagation();
        }, true);
        nodeDrop?.addEventListener('dblclick', e => {
            e.preventDefault(); e.stopPropagation();
            hideRunTimerForNode(canvasState.nodes.find(n => n.id === id));
            canvasState.selectedId = id;
            canvasState.selectedIds = [];
            canvasState.selectedImage = {nodeId:'', index:-1};
            pendingGroupUploadPoint = null;
            uploadTargetId = id;
            syncSelectionUi();
            updateComposer();
            pickMediaForSmartNode(id);
        });
        el.querySelectorAll('.node-delete').forEach(btn => {
            btn.addEventListener('click', e => {
                e.preventDefault(); e.stopPropagation();
                deleteNodeFromButton(id);
            });
        });
        el.querySelectorAll('[data-smart-group-action]').forEach(btn => {
            btn.addEventListener('mousedown', e => { e.preventDefault(); e.stopPropagation(); }, true);
            btn.addEventListener('click', e => {
                e.preventDefault();
                e.stopPropagation();
                runSmartGroupToolbarAction(btn.dataset.nodeId || id, btn.dataset.smartGroupAction);
            });
        });
        el.querySelectorAll('[data-image-recovery-list]').forEach(list => {
            list.addEventListener('mousedown', event => event.stopPropagation());
            list.addEventListener('click', event => event.stopPropagation());
        });
        const videoRetry = el.querySelector('[data-project-video-retry]');
        if(videoRetry){
            videoRetry.onkeydown = suppressRepeatedRunKey;
            videoRetry.onclick = event => {
                event.stopPropagation();
                if(selectedNode()?.id !== id) focusAndSelectNode(id);
                if(selectedNode()?.id === id) void runGeneration();
            };
        }
        el.querySelectorAll('[data-project-video-receipt]').forEach(btn => {
            btn.addEventListener('mousedown', event => event.stopPropagation());
            btn.addEventListener('click', event => {
                event.stopPropagation();
                const taskId = btn.dataset.projectVideoReceipt;
                if(btn.dataset.projectVideoAction === 'cancel') void cancelProjectVideoRecovery(taskId);
                else void recoverProjectVideo(id, taskId);
            });
        });
        el.querySelectorAll('[data-image-task-query]').forEach(btn => {
            btn.addEventListener('mousedown', e => { e.preventDefault(); e.stopPropagation(); }, true);
            btn.addEventListener('click', e => {
                e.preventDefault(); e.stopPropagation();
                querySmartImageTaskNow(btn.dataset.imageTaskQuery, btn.dataset.taskId);
            });
        });
        el.querySelectorAll('[data-image-task-retry]').forEach(btn => {
            btn.addEventListener('mousedown', e => { e.preventDefault(); e.stopPropagation(); }, true);
            btn.addEventListener('click', e => {
                e.preventDefault(); e.stopPropagation();
                retryFailedGeneration(btn.dataset.imageTaskRetry, btn.dataset.taskId);
            });
        });
        el.querySelectorAll('[data-image-task-url]').forEach(btn => {
            btn.addEventListener('mousedown', e => { e.preventDefault(); e.stopPropagation(); }, true);
            btn.addEventListener('click', async e => {
                e.preventDefault(); e.stopPropagation();
                const nodeId = btn.dataset.imageTaskUrl;
                const node = canvasState.nodes.find(n => String(n.id || '') === String(nodeId));
                if(!node) return;
                // #347: 原生 prompt 换应用内输入对话框
                const url = await window.ffDialog?.input({
                    title: tr('smart.imageUrlPrompt'),
                    placeholder: tr('smart.imageUrlPrompt'),
                    okText: tr('common.confirm'),
                    cancelText: tr('common.cancel'),
                });
                if(!url) return;
                try{
                    toast(tr('smart.downloadingImage'));
                    const response = await fetch(url);
                    if(!response.ok) throw new Error(trf('smart.downloadFailedHttp', {code: response.status}));
                    const blob = await response.blob();
                    const file = new File([blob], `image_${Date.now()}.png`, {type:'image/png'});
                    toast(tr('smart.uploadingToCanvas'));
                    const media = await uploadProjectMedia(file);
                    const images = [{id:media.id, url:media.url}];
                    finalizeSmartPendingTask(node, null, images, 'image', 1);
                    clearSmartFailedGenerationTasks(node);
                    render();
                    scheduleSave();
                    toast(tr('smart.imageWrittenToCanvas'));
                }catch(err){
                    toast(trf('smart.operationFailed', {m: err.message}));
                }
            });
        });
        el.querySelectorAll('[data-thumb-scroll]').forEach(scroller => {
            scroller.addEventListener('wheel', e => {
                e.stopPropagation();
            }, {passive:false});
        });
        el.querySelectorAll('.image-delete').forEach(btn => {
            btn.addEventListener('click', e => {
                e.preventDefault(); e.stopPropagation();
                deleteImage(id, Number(btn.dataset.imageIndex));
            });
        });
        // #89：图片星标（标记/取消），分组内图片用 ref 节点定位。
        el.querySelectorAll('.image-mark').forEach(btn => {
            btn.addEventListener('click', e => {
                e.preventDefault(); e.stopPropagation();
                const item = btn.closest('[data-image-index]');
                const targetNodeId = item?.dataset.refNodeId || id;
                const imageIndex = Number(item?.dataset.refImageIndex ?? item?.dataset.imageIndex ?? 0);
                toggleMarkedImage(canvasState.nodes.find(n => n.id === targetNodeId), imageIndex);
            });
        });
        el.querySelectorAll('[data-node-cancel-task]').forEach(btn => {
            btn.addEventListener('mousedown', e => {
                e.preventDefault(); e.stopPropagation(); e.stopImmediatePropagation();
            }, true);
            btn.addEventListener('click', e => {
                e.preventDefault(); e.stopPropagation(); e.stopImmediatePropagation();
                clearImageClickTimer();
                suppressImageClickUntil = Date.now() + 260;
                void cancelNodeGenerationTask(id, btn);
            });
        });
        // #90：批量待出图格子点击 → 任务详情弹窗（mousedown 拦截避免触发节点拖动/图片点选）。
        el.querySelectorAll('[data-batch-cell-detail]').forEach(cell => {
            cell.addEventListener('mousedown', e => {
                e.preventDefault(); e.stopPropagation();
            }, true);
            cell.addEventListener('click', e => {
                e.preventDefault(); e.stopPropagation(); e.stopImmediatePropagation();
                clearImageClickTimer();
                suppressImageClickUntil = Date.now() + 260;
                openBatchTaskDetail(cell.dataset.batchCellDetail, Number(cell.dataset.batchCellIndex || 0));
            });
        });
        el.querySelectorAll('.image-name-badge').forEach(badge => {
            const item = badge.closest('[data-image-index]');
            const targetNodeId = item?.dataset.refNodeId || id;
            const imageIndex = Number(item?.dataset.refImageIndex ?? item?.dataset.imageIndex ?? 0);
            badge.addEventListener('mousedown', e => {
                e.preventDefault();
                e.stopPropagation();
                e.stopImmediatePropagation();
            }, true);
            badge.addEventListener('click', e => {
                e.preventDefault();
                e.stopPropagation();
                e.stopImmediatePropagation();
            }, true);
            badge.addEventListener('dblclick', e => {
                e.preventDefault();
                e.stopPropagation();
                e.stopImmediatePropagation();
                clearImageClickTimer();
                suppressImageClickUntil = Date.now() + 260;
                renameSmartNodeImage(targetNodeId, imageIndex);
            }, true);
        });
        el.querySelectorAll('.smart-video-play').forEach(btn => {
            btn.addEventListener('mousedown', e => {
                e.preventDefault();
                e.stopPropagation();
                e.stopImmediatePropagation();
            }, true);
            btn.addEventListener('click', e => {
                e.preventDefault();
                e.stopPropagation();
                e.stopImmediatePropagation();
                const item = btn.closest('[data-image-index]');
                const targetNodeId = item?.dataset.refNodeId || id;
                const imageIndex = Number(item?.dataset.refImageIndex ?? item?.dataset.imageIndex ?? 0);
                const owner = canvasState.nodes.find(n => n.id === targetNodeId);
                if(mediaKindForItem(owner?.images?.[imageIndex] || {}) !== 'video') return;
                clearImageClickTimer();
                suppressImageClickUntil = Date.now() + 260;
                hideRunTimerForNode(owner);
                smartActivateVideoPreview(btn);
            }, true);
        });
        el.querySelectorAll('.thumb-item,.image-wrap').forEach(item => {
            const thumbTarget = () => {
                const targetNodeId = item.dataset.refNodeId || id;
                const imageIndex = Number(item.dataset.refImageIndex ?? item.dataset.imageIndex ?? 0);
                const owner = canvasState.nodes.find(n => n.id === targetNodeId);
                return {targetNodeId, imageIndex, owner, image:owner?.images?.[imageIndex]};
            };
            item.setAttribute('draggable', 'false');
            item.addEventListener('dragstart', e => {
                e.preventDefault();
            });
            item.addEventListener('mousedown', e => {
                if(e.target.closest('video,audio')) return;
                if(e.button !== 0 || e.target.closest('.image-delete,.image-name-badge')) return;
                if(e.detail < 2 || nodeSelectionModifier(e)) return;
                e.preventDefault();
                e.stopPropagation();
                e.stopImmediatePropagation();
                clearImageClickTimer();
                suppressImageClickUntil = Date.now() + 260;
                const target = thumbTarget();
                if(mediaKindForItem(target.image || {}) === 'video'){
                    smartActivateVideoPreview(item);
                    return;
                }
                canvasState.selectedId = id;
                canvasState.selectedIds = [];
                canvasState.selectedImage = {nodeId:target.targetNodeId, index:target.imageIndex};
                /* #87：双击/快拍打开「生成详情」（无 log 为简化形态）；「预览图片」编辑器入口保留在节点工具栏 */
                openSmartImageDetail(target.targetNodeId, target.imageIndex);
            }, true);
            item.addEventListener('click', e => {
                if(e.target.closest('video,audio')) return;
                if(e.target.closest('.image-delete,.image-name-badge')) return;
                e.preventDefault();
                e.stopPropagation();
                e.stopImmediatePropagation();
                if(Date.now() < Math.max(suppressImageClickUntil, suppressNodeClickUntil)) return;
                if(handleModifiedNodeClick(e, id)) return;
                const target = thumbTarget();
                const owner = canvasState.nodes.find(n => n.id === id);
                if(mediaKindForItem(target.image || {}) === 'video'){
                    clearImageClickTimer();
                    suppressImageClickUntil = Date.now() + 260;
                    hideRunTimerForNode(target.owner || owner);
                    smartActivateVideoPreview(item);
                    return;
                }
                if(e.detail >= 2){
                    clearImageClickTimer();
                    suppressImageClickUntil = Date.now() + 260;
                    canvasState.selectedId = id;
                    canvasState.selectedIds = [];
                    canvasState.selectedImage = {nodeId:target.targetNodeId, index:target.imageIndex};
                    openSmartImageDetail(target.targetNodeId, target.imageIndex);
                    return;
                }
                clearImageClickTimer();
                imageClickTimer = setTimeout(() => {
                    imageClickTimer = null;
                    hideRunTimerForNode(owner);
                    canvasState.selectedId = id;
                    canvasState.selectedIds = [];
                    // Composer 绑定节点本身；这里记录图层焦点，用于交叠时置顶和工具栏目标。
                    canvasState.selectedImage = {nodeId:target.targetNodeId, index:target.imageIndex};
                    if(smartCascadeAnyRunning()) smartCascadeSilentSelection = false;
                    syncSelectionUi();
                    scheduleComposerUpdate(180);
                }, 220);
            });
        item.addEventListener('dblclick', e => {
            if(e.target.closest('video,audio')) return;
            if(e.target.closest('.image-delete,.image-name-badge')) return;
            e.preventDefault();
            e.stopPropagation();
            e.stopImmediatePropagation();
            if(nodeSelectionModifier(e)) return;
            clearImageClickTimer();
            suppressImageClickUntil = Date.now() + 260;
            const target = thumbTarget();
            if(mediaKindForItem(target.image || {}) === 'video'){
                smartActivateVideoPreview(item);
                return;
            }
            canvasState.selectedId = id;
            canvasState.selectedIds = [];
            canvasState.selectedImage = {nodeId:target.targetNodeId, index:target.imageIndex};
            openSmartImageDetail(target.targetNodeId, target.imageIndex);
        }, true);
        });
        el.querySelectorAll('.thumb-item,.smart-group-single-thumb').forEach(item => {
            item.addEventListener('mousedown', e => {
                if(e.target.closest('video,audio')) return;
                if(e.button !== 0 || e.target.closest('.mini-x')) return;
                if(e.detail >= 2 || nodeSelectionModifier(e)) return;
                const node = canvasState.nodes.find(n => n.id === id);
                const refNodeId = item.dataset.refNodeId || '';
                if(refNodeId && refNodeId !== id) return;
                if(!node) return;
                const imgIndex = Number(item.dataset.imageIndex || 0);
                if(isSmartGroupNode(node)){
                    if(!node.images?.[imgIndex]) return;
                } else if((node.images || []).length <= 1) return;
                e.preventDefault(); e.stopPropagation();
                thumbDragState = {nodeId:id, imgIndex, startX:e.clientX, startY:e.clientY, detached:false};
                capturePendingUndo();
            });
        });
        el.querySelector('.node-resize-handle')?.addEventListener('mousedown', e => {
            if(e.button !== 0) return;
            e.preventDefault(); e.stopPropagation();
            const node = canvasState.nodes.find(n => n.id === id);
            if(!node || isSmartLayoutFrame(node)) return;
            const rect = nodeRect(node);
            resizeState = {id, startX:e.clientX, startY:e.clientY, startW:rect.width, startH:rect.height,
                frameRect:hasIndependentSmartGroupImages(node) ? rect : null,
                moved:false, humanEdit:beginSmartNodeHumanEdit(smartHumanGeometryTargets([id]), ['x','y','w','h','scale','_memberZoom'])};
            const imageAspect = resizeImageAspect(node, el, rect);
            if(imageAspect){
                resizeState.imageAspect = imageAspect;
                resizeState.startSize = {w:node.w, h:node.h, scale:node.scale};
                resizeState.pointer = {x:e.clientX, y:e.clientY};
            }
            // 非独立成员组沿用以手势快照为基准的整体缩放。
            if(isSmartGroupNode(node) && !resizeState.frameRect){
                resizeState.startZoom = smartGroupZoom(node);
                const gx0 = Number(node.x) || 0, gy0 = Number(node.y) || 0;
                let maxR = gx0, maxB = gy0, hasM = false;
                resizeState.members = smartGroupMembers(node).map(m => {
                    const r = nodeRect(m);
                    const sx = Number(m.x) || 0, sy = Number(m.y) || 0, sw = Number(r.width) || 0, sh = Number(r.height) || 0;
                    hasM = true; maxR = Math.max(maxR, sx + sw); maxB = Math.max(maxB, sy + sh);
                    return {id:m.id, sx, sy, sw, sh, isImage:isSmartImageNode(m)};
                });
                // 记录“贴合内容时的框尺寸”作为缩放映射基准（而不是当前可能含留白的框宽），
                // 这样从放大很多的框往回缩时，框是线性跟随手柄缩小、而不是一下子跳到内容边缘。
                resizeState.contentFitW = hasM ? Math.max(1, maxR - gx0 + 16) : (rect.width || 1);
                resizeState.contentFitH = hasM ? Math.max(1, maxB - gy0 + 16) : (rect.height || 1);
            }
            document.body.classList.add('smart-node-resize');
            capturePendingUndo();
        });
        const beginNodeDrag = e => {
            if(e.button !== 0 || e.target.closest('.mini-x, .smart-node-floating-menu, .node-resize-handle, .node-port, .prompt-node-control, .conversation-node-message-text, select, input, textarea, button')) return;
            const pendingModifier = nodeSelectionModifier(e);
            if(e.target.closest('.prompt-node-pill, textarea:not(.prompt-node-text)')) return;
            if(e.target.closest('.thumb-item') && !pendingModifier) return;
            e.preventDefault(); e.stopPropagation();
            window.getSelection?.()?.removeAllRanges?.();
            if(document.activeElement?.blur) document.activeElement.blur();
            const node = canvasState.nodes.find(n => n.id === id);
            if(!node) return;
            if(pendingModifier){
                clearImageClickTimer();
                dragState = {id, startX:e.clientX, startY:e.clientY, pendingModifier, preserveConnections:e.shiftKey};
                return;
            }
            startSmartNodeDrag(node, e.clientX, e.clientY);
        };
        el.querySelectorAll('.node-port').forEach(port => {
            port.addEventListener('mousedown', e => {
                if(e.button !== 0) return;
                e.preventDefault(); e.stopPropagation();
                const portType = port.dataset.port;
                const p = screenToWorld(e);
                portDragState = {
                    fromId:id,
                    fromPort:portType,
                    currentWorld:p,
                    hoverTargetId:'',
                    hoverPort:'',
                    moved:false
                };
                shell.classList.add('port-dragging');
                capturePendingUndo();
                ensurePortDragPathElement();
                updatePortDragVisual();
            });
            port.addEventListener('click', e => { e.stopPropagation(); });
            port.addEventListener('dblclick', e => { e.stopPropagation(); });
        });
        el.onmousedown = beginNodeDrag;
        el.ondragover = e => setSmartDropCopyEffect(e);
        el.ondrop = async e => {
            e.preventDefault();
            e.stopPropagation();
            const payload = await resolveSmartImageDropPayload(e.dataTransfer);
            if(payload.type === 'none') return;
            await handleSmartImageDropPayload(payload, id, isSmartLayoutFrame(nodeForControls) ? {point:screenToWorld(e)} : {});
        };
    });
}
function startSmartNodeDrag(node, startX, startY, {ctrlGroup=false, altDuplicated=false}={}){
    const dragIds = smartNodeDragIds(node, canvasState.selectedIds.includes(node.id) ? canvasState.selectedIds : [node.id]);
    const nodes = dragIds.map(id => canvasState.nodes.find(n => n.id === id)).filter(Boolean);
    const group = nodes.map(n => ({id:n.id, ox:Number(n.x) || 0, oy:Number(n.y) || 0,
        size:{w:n.w,h:n.h}, frameRect:hasIndependentSmartGroupImages(n) ? nodeRect(n) : null}));
    const imageMemberships = altDuplicated ? [] : nodes.filter(isSmartImageNode).flatMap(card =>
        canvasState.nodes.filter(frame => isSmartGroupNode(frame) && !isSmartLayoutFrame(frame) && frame.items?.includes(card.id))
            .map(frame => ({card, frame, rect:nodeRect(frame)})));
    dragState = {id:node.id, startX, startY, ox:node.x || 0, oy:node.y || 0, group, groupIds:group.map(item => item.id), ctrlGroup,
        imageMemberships, altDuplicated, createdIds:altDuplicated ? [node.id] : [], geometryEdited:false,
        humanEdit:beginSmartNodeHumanEdit(nodes.filter(n => !altDuplicated || n.id !== node.id), ['x','y','w','h'])};
    if(composerDragSettleTimer){
        clearTimeout(composerDragSettleTimer);
        composerDragSettleTimer = 0;
    }
    document.body.classList.remove('smart-node-drag-settling');
    document.body.classList.add('smart-node-drag');
    // Alt + 拖动用复制前的快照，让撤销和重做都包含复制与放置。
    if(!altDuplicated) capturePendingUndo();
}
function smartNodeDragIds(primary, ids){
    const roots = ids.map(id => canvasState.nodes.find(n => n.id === id));
    const groups = roots.filter(node => isSmartLayoutFrame(node) || (node === primary && isSmartGroupNode(node)));
    return [...new Set([...ids, ...groups.flatMap(group => smartGroupMembers(group).map(member => member.id))])];
}
function rectOverlapNode(draggedId, x, y, w, h, excludeIds=[]){
    const cx = x + w/2, cy = y + h/2;
    const excluded = new Set([draggedId, ...(excludeIds || [])]);
    for(const n of canvasState.nodes){
        if(excluded.has(n.id)) continue;
        const r = nodeRect(n);
        if(cx >= r.x && cx <= r.x + r.width && cy >= r.y && cy <= r.y + r.height) return n;
    }
    return null;
}
function restoreDraggedNodePosition(){
    if(!dragState) return;
    (dragState.group || [{id:dragState.id, ox:dragState.ox, oy:dragState.oy}]).forEach(item => {
        const n = canvasState.nodes.find(x => x.id === item.id);
        if(n){
            n.x = item.ox;
            n.y = item.oy;
            if(item.frameRect){
                if(item.size.w === undefined) delete n.w; else n.w = item.size.w;
                if(item.size.h === undefined) delete n.h; else n.h = item.size.h;
            }
        }
    });
}
function pruneSmartGroupMembershipsForNode(node){
    if(!node || !node.id) return false;
    // #397: moving an independent card must not silently change server-managed layout membership.
    let changed = false;
    canvasState.nodes.forEach(group => {
        if(!isSmartGroupNode(group) || isSmartLayoutFrame(group) || !Array.isArray(group.items) || !group.items.includes(node.id)) return;
        group.items = group.items.filter(id => id !== node.id);
        changed = true;
    });
    return changed;
}
function clearDropHighlight(){
    world.querySelectorAll('.image-node.drop-target').forEach(el => el.classList.remove('drop-target'));
}
function setDropHighlight(targetId){
    clearDropHighlight();
    if(!targetId) return;
    const el = world.querySelector(`.image-node[data-id="${targetId}"]`);
    if(el) el.classList.add('drop-target');
}

function insertLoopNodeIntoConnection(loopNode, hit){
    if(!loopNode || loopNode.type !== NODE_TYPE_LOOP || !hit?.conn || isManagedAgentReference(hit.conn)) return false;
    const conn = hit.conn;
    const action = beginSmartNodeInputEdit([loopNode, canvasState.nodes.find(node => node.id === conn.to)]);
    const kind = conn.kind || 'flow';
    canvas.connections = (canvas.connections || []).filter((c, index) => index !== hit.index);
    canvasState.nodes.forEach(n => {
        if(Array.isArray(n.inputNodeIds)) n.inputNodeIds = n.inputNodeIds.filter(id => !(n.id === conn.to && id === conn.from));
    });
    addConnection(conn.from, loopNode.id, kind === 'flow' ? 'flow' : 'input');
    connectInputNode(loopNode.id, conn.to);
    finishSmartNodeHumanEdit(action);
    return true;
}
function updateLoopInsertPreview(){
    const node = dragState ? canvasState.nodes.find(n => n.id === dragState.id) : null;
    const next = node?.type === NODE_TYPE_LOOP && dragState.ctrlGroup && (dragState.group || []).length <= 1
        ? insertionConnectionForNode(node)
        : null;
    const nextPreview = next ? {index:next.index} : null;
    const changed = (loopInsertPreview?.index ?? -1) !== (nextPreview?.index ?? -1);
    loopInsertPreview = nextPreview;
    if(changed) scheduleConnectionLayerRefresh();
    return next;
}
// #88：删除范围三选一对话框（仅删画布图 / 画布+历史原图 / 取消），Promise 返回 'canvas'|'both'|'cancel'。
function confirmCanvasImageDeleteScope(){
    return new Promise(resolve => {
        const existing = document.getElementById('smartImageDeleteScopeBackdrop');
        if(existing) existing.remove();
        const backdrop = document.createElement('div');
        backdrop.id = 'smartImageDeleteScopeBackdrop';
        backdrop.className = 'asset-delete-warning-backdrop';
        let releaseEscape = () => {}; // #249：Escape 栈
        const finish = choice => {
            backdrop.remove();
            releaseEscape();
            releaseEscape = () => {};
            resolve(choice);
        };
        backdrop.innerHTML = `
            <div class="asset-delete-warning-dialog" role="dialog" aria-modal="true">
                <h3>${tr('smart.imageDeleteScopeTitle')}</h3>
                <p>${tr('smart.imageDeleteScopeDesc')}</p>
                <div class="asset-delete-warning-actions">
                    <button class="asset-delete-warning-cancel" data-scope="cancel">${tr('smart.imageDeleteScopeCancel')}</button>
                    <button class="asset-delete-warning-cancel" data-scope="canvas">${tr('smart.imageDeleteScopeCanvasOnly')}</button>
                    <button class="asset-delete-warning-confirm" data-scope="both">${tr('smart.imageDeleteScopeBoth')}</button>
                </div>
            </div>`;
        releaseEscape = window.FireflyEscapeStack?.push(() => finish('cancel'), 'delete-scope') || (() => {});
        backdrop.addEventListener('click', e => {
            if(e.target === backdrop){ finish('cancel'); return; }
            const scope = e.target.closest('[data-scope]')?.dataset.scope;
            if(scope) finish(scope);
        });
        document.body.appendChild(backdrop);
    });
}
async function deleteImage(id, imageIndex){
    let node = canvasState.nodes.find(n => n.id === id);
    if(!node || imageIndex < 0 || !Array.isArray(node.images) || !node.images[imageIndex]) return;
    // #65: 生成中的节点禁止删单图（写回仍在飞，删图会破坏批次几何/引用）。
    if(smartNodeInFlight(node)){ toast(tr('smart.nodeDeleteBusy')); return; }
    // #88 删除双向：该图同时是某条生成历史的「当前原图」时，先问删除范围；
    // 无历史关联维持原静默删除。选「画布+历史原图」走项目级删除链路
    //（墓碑+回收区 7 天可恢复+undo 令牌），不再级联归档。
    const logCtx = smartHistoryContextForImage(node, imageIndex);
    const projectId = smartProjectId();
    // Match the edit journal's durable projection rather than maintaining a
    // second media-only identity projection alongside the saved representation.
    const storedImages = candidate => canvasForStorage({source:{...canvas,nodes:[candidate],history:[]}}).nodes[0].images;
    const originalImage = storedImages(node)[imageIndex];
    let alsoDeleteOriginal = false;
    if(logCtx){
        const choice = await confirmCanvasImageDeleteScope();
        if(choice === 'cancel') return;
        alsoDeleteOriginal = choice === 'both';
        node = canvasState.nodes.find(item => item.id === id);
        if(smartProjectId() !== projectId || !node || !Array.isArray(node.images) || smartNodeInFlight(node)){
            toast('图片已改变，未执行删除。');
            return;
        }
        if(originalImage.output_id) imageIndex = node.images.findIndex(image => image.output_id === originalImage.output_id);
        else if(!smartCanvasDataEqual(storedImages(node)[imageIndex], originalImage)){
            toast('图片已改变，未执行删除。');
            return;
        }
        if(imageIndex < 0) return;
    }
    const localBefore = alsoDeleteOriginal ? canvasForStorage({source:{...canvas,nodes:[node],history:[]}}).nodes[0] : null;
    if(alsoDeleteOriginal) finalizePendingCanvasUndo(); else pushUndo();
    const action = beginSmartNodeHumanEdit([node], ['images','title','_batchTotal','_generationAspect']);
    const removedImage = (node.images || [])[imageIndex] || null;
    node.images = (node.images || []).filter((_, index) => index !== imageIndex);
    const batchTotal = Number(node?._batchTotal) || 0;
    if(batchTotal > 0 && Number(node?.pending || 0) === 0){
        // 用户手动删图：任务规模随之下调，外框/网格按剩余图片自适应（不留虚线空位）。
        // 生成中（pending）不动——写回仍在飞，保留 _batchTotal 稳住网格几何。
        if(node.images.length === 0){
            node._batchTotal = 0;
            delete node._generationAspect;
        }else{
            node._batchTotal = node.images.length;
        }
    }
    if(node.images.length <= 1) node.title = tr('smart.nodeTitleImage');
    finishSmartNodeHumanEdit(action);
    if(canvasState.selectedImage.nodeId === id) canvasState.selectedImage = {nodeId:id, index:Math.min(canvasState.selectedImage.index, node.images.length - 1)};
    if(canvasState.selectedImage.index < 0) canvasState.selectedImage = {nodeId:'', index:-1};
    render();
    scheduleSave();
    if(alsoDeleteOriginal){
        const localActionDelta = canvasCore.smartCanvasActionDelta({nodes:[localBefore]},
            {nodes:canvasForStorage({source:{...canvas,nodes:[node],history:[]}}).nodes});
        const snapshot = await deleteSmartProjectOriginal(logCtx.historyId, logCtx.outputIndex, {skipConfirm:true,localActionDelta});
        // If the remote delete failed visibly, the completed local removal is still undoable.
        if(!snapshot && projectId === smartProjectId()) pushUndo({actionDeltaVersion:1,actionDelta:localActionDelta});
    } else if(removedImage){
        // #74 (D1) + #146: 被删的单图若无其他引用 → 移入回收区。
        // #146: 延迟归档，撤销时取消，避免撤销后图片 404。
        scheduleMediaArchive([removedImage]);
    }
}
function currentEditImage(){
    const node = canvasState.nodes.find(n => n.id === cropState?.nodeId);
    const index = Number(cropState?.imageIndex || 0);
    return {node, index, image:imageForDisplay(node?.images?.[index])};
}
let previewMetaExtraText = '';
function zoomPanAroundPoint(zoom, pan, factor, rect, clientX, clientY, {min=0.05, max=8}={}){
    const nextZoom = Math.max(min, Math.min(max, zoom * factor));
    if(!rect || nextZoom === zoom) return {zoom:nextZoom, pan:{...pan}};
    const originX = clientX - rect.left - rect.width / 2;
    const originY = clientY - rect.top - rect.height / 2;
    const ratio = nextZoom / zoom;
    return {
        zoom:nextZoom,
        pan:{
            x:pan.x - originX * (ratio - 1),
            y:pan.y - originY * (ratio - 1)
        }
    };
}
function applyPreviewTransform(){
    const frame = document.getElementById('previewFrame');
    if(frame){
        frame.style.transform = `translate(${previewPan.x}px, ${previewPan.y}px) scale(${previewZoom})`;
    }
    updateZoomLabel();
}
function setPreviewComparePos(clientX){
    const frame = document.getElementById('previewFrame');
    const stage = document.getElementById('previewStage');
    if(!frame || !stage) return;
    const rect = frame.getBoundingClientRect();
    const pct = Math.max(0, Math.min(100, ((clientX - rect.left) / Math.max(1, rect.width)) * 100));
    previewComparePos = pct;
    stage.style.setProperty('--compare-pos', `${pct}%`);
}
function syncPreviewFrameSize(){
    const frame = document.getElementById('previewFrame');
    const currentImg = document.getElementById('previewCurrentImage');
    const currentVideo = document.getElementById('previewCurrentVideo');
    const compareImg = document.getElementById('previewCompareImage');
    const currentMedia = currentVideo && currentVideo.style.display !== 'none' ? currentVideo : currentImg;
    if(!frame || !currentMedia) return;
    const w = currentMedia.clientWidth || currentMedia.videoWidth || currentMedia.naturalWidth || 1;
    const h = currentMedia.clientHeight || currentMedia.videoHeight || currentMedia.naturalHeight || 1;
    frame.style.width = `${w}px`;
    frame.style.height = `${h}px`;
    if(compareImg){
        compareImg.style.width = `${w}px`;
        compareImg.style.height = `${h}px`;
    }
}
function previewResolutionText(){
    const editing = currentEditImage();
    const image = editing.image || {};
    const currentImg = document.getElementById('previewCurrentImage');
    const currentVideo = document.getElementById('previewCurrentVideo');
    const cropImg = document.getElementById('cropImage');
    const w = Number(image.natural_w || image.width || image.w || 0) || Number(currentVideo?.videoWidth || 0) || Number(currentImg?.naturalWidth || 0) || Number(cropImg?.naturalWidth || 0);
    const h = Number(image.natural_h || image.height || image.h || 0) || Number(currentVideo?.videoHeight || 0) || Number(currentImg?.naturalHeight || 0) || Number(cropImg?.naturalHeight || 0);
    if(!w || !h) return '';
    return `${Math.round(w)} × ${Math.round(h)}`;
}
function updatePreviewMetaHint(extraText=previewMetaExtraText){
    previewMetaExtraText = extraText || '';
    const hint = document.getElementById('previewMetaHint');
    const resolution = previewResolutionText();
    if(hint) hint.textContent = [resolution && `${tr('smart.resolution')}: ${resolution}`, previewMetaExtraText].filter(Boolean).join(' · ');
    const details = document.getElementById('imagePreviewDetailsFields');
    if(!details) return;
    const {node, image} = currentEditImage();
    const fields = [
        [tr('imageToolbar.fileName'), image?.name],
        [tr('smart.resolution'), resolution],
        [tr('smart.generationModel'), node?.runSettings?.model],
        [tr('smart.generationPromptDetail'), node?.runModelPrompt || node?.runPrompt]
    ];
    details.replaceChildren(...fields.flatMap(([label, value]) => {
        if(!value) return [];
        const dt = document.createElement('dt');
        const dd = document.createElement('dd');
        dt.textContent = label;
        dd.textContent = String(value);
        return [dt, dd];
    }));
}
function rememberPreviewImageResolution(){
    const editing = currentEditImage();
    const image = editing.image;
    if(!image) return;
    const currentImg = document.getElementById('previewCurrentImage');
    const currentVideo = document.getElementById('previewCurrentVideo');
    const cropImg = document.getElementById('cropImage');
    const w = Number(currentVideo?.videoWidth || 0) || Number(currentImg?.naturalWidth || 0) || Number(cropImg?.naturalWidth || 0);
    const h = Number(currentVideo?.videoHeight || 0) || Number(currentImg?.naturalHeight || 0) || Number(cropImg?.naturalHeight || 0);
    if(w > 0 && h > 0 && (!image.natural_w || !image.natural_h)){
        image.natural_w = w;
        image.natural_h = h;
        scheduleSave();
    }
}
function previewCompareSources(){
    const editing = currentEditImage();
    const node = editing.node;
    if(!node) return [];
    const savedRefs = Array.isArray(node.runInputRefs) ? node.runInputRefs.filter(ref => ref?.url) : [];
    const upstream = savedRefs.length ? savedRefs : inputImagesFor(node);
    const dedup = [];
    const seen = new Set();
    for(const img of upstream){
        if(!img?.url || seen.has(img.url) || mediaKindForItem(img) !== 'image') continue;
        seen.add(img.url);
        dedup.push(img);
    }
    if(dedup.length) return dedup;
    const sourceId = node.sourceNodeId;
    if(sourceId){
        const src = canvasState.nodes.find(n => n.id === sourceId);
        if(src && (src.images || []).length){
            for(const img of src.images){
                if(!img?.url || seen.has(img.url) || mediaKindForItem(img) !== 'image') continue;
                seen.add(img.url);
                dedup.push(img);
            }
        }
    }
    return dedup;
}
function refreshComparePanel(){
    const stage = document.getElementById('previewStage');
    const compareImg = document.getElementById('previewCompareImage');
    const currentImg = document.getElementById('previewCurrentImage');
    const currentVideo = document.getElementById('previewCurrentVideo');
    const compareLayer = document.getElementById('previewCompareLayer');
    const compareHandle = document.getElementById('previewCompareHandle');
    const thumbsEl = document.getElementById('compareThumbs');
    const toggle = document.getElementById('compareToggleBtn');
    const editing = currentEditImage();
    const curUrl = editing.image?.url || '';
    const isVideoPreview = mediaKindForItem(editing.image || {}) === 'video';
    const onCurrentLoaded = () => {
        if(currentImg.dataset.previewQuick !== '1') rememberPreviewImageResolution();
        syncPreviewFrameSize();
        updatePreviewMetaHint();
    };
    if(isVideoPreview){
        currentImg.onload = null;
        currentImg.onerror = null;
        currentImg.removeAttribute('src');
        currentImg.style.display = 'none';
        if(currentVideo){
            const previewSrc = displayMediaUrl(editing.image || curUrl);
            currentVideo.style.display = 'block';
            currentVideo.onloadedmetadata = onCurrentLoaded;
            currentVideo.onloadeddata = onCurrentLoaded;
            if(currentVideo.getAttribute('src') !== previewSrc){
                currentVideo.src = previewSrc;
                currentVideo.load?.();
            }
            if(currentVideo.readyState >= 1) requestAnimationFrame(onCurrentLoaded);
        }
        previewCompareOn = false;
        previewCompareIndex = -1;
        stage.classList.remove('compare-on');
        if(compareLayer) compareLayer.style.display = 'none';
        if(compareHandle) compareHandle.style.display = 'none';
        if(thumbsEl){ thumbsEl.style.display = 'none'; thumbsEl.innerHTML = ''; }
        if(toggle){
            toggle.disabled = true;
            toggle.style.opacity = '.45';
            toggle.classList.remove('active');
            toggle.title = tr('smart.compareEmpty');
        }
        updatePreviewMetaHint(editing.node?.runPrompt ? `${tr('smart.runPromptPrefix')}${editing.node.runPrompt.slice(0, 60)}` : '');
        return;
    }
    if(currentVideo){
        currentVideo.pause?.();
        currentVideo.onloadedmetadata = null;
        currentVideo.onloadeddata = null;
        currentVideo.removeAttribute('src');
        currentVideo.load?.();
        currentVideo.style.display = 'none';
    }
    currentImg.style.display = 'block';
    currentImg.onload = onCurrentLoaded;
    currentImg.onerror = () => {
        if(currentImg.dataset.proxyFallbackTried === '1') return;
        const fallback = proxiedMediaUrl(editing.image || curUrl);
        if(!fallback || fallback === currentImg.getAttribute('src')) return;
        currentImg.dataset.proxyFallbackTried = '1';
        currentImg.src = fallback;
    };
    const previewSrc = displayMediaUrl(editing.image || curUrl);
    const quickPreviewSrc = smartMediaPreviewUrl(editing.image || curUrl, 1536);
    const previewToken = `${editing.node?.id || ''}:${editing.index ?? 0}:${Date.now()}`;
    currentImg.dataset.previewSrcToken = previewToken;
    const loadFullPreview = () => {
        if(imageEditMode !== 'preview' || !imageEditModal.classList.contains('open')) return;
        if(currentImg.dataset.previewSrcToken !== previewToken) return;
        currentImg.dataset.previewQuick = '';
        if(currentImg.getAttribute('src') !== previewSrc) currentImg.src = previewSrc;
    };
    if(quickPreviewSrc && quickPreviewSrc !== previewSrc){
        currentImg.dataset.proxyFallbackTried = '';
        currentImg.dataset.previewQuick = '1';
        if(currentImg.getAttribute('src') !== quickPreviewSrc) currentImg.src = quickPreviewSrc;
        requestAnimationFrame(() => setTimeout(loadFullPreview, 120));
    } else if(currentImg.getAttribute('src') !== previewSrc) {
        currentImg.dataset.proxyFallbackTried = '';
        currentImg.dataset.previewQuick = '';
        currentImg.src = previewSrc;
    } else {
        currentImg.dataset.previewQuick = '';
    }
    if(currentImg.complete && currentImg.naturalWidth) requestAnimationFrame(onCurrentLoaded);
    const sources = previewCompareSources();
    const hasSource = sources.length > 0;
    if(toggle){
        toggle.disabled = !hasSource;
        toggle.style.opacity = hasSource ? '1' : '.45';
        toggle.title = hasSource ? tr('smart.compareHover') : tr('smart.compareEmpty');
        toggle.classList.toggle('active', hasSource && previewCompareOn);
    }
    if(!hasSource){
        previewCompareOn = false;
        previewCompareIndex = -1;
        stage.classList.remove('compare-on');
        if(compareLayer) compareLayer.style.display = 'none';
        if(compareHandle) compareHandle.style.display = 'none';
        thumbsEl.style.display = 'none';
        updatePreviewMetaHint(editing.node?.runPrompt ? `${tr('smart.runPromptPrefix')}${editing.node.runPrompt.slice(0, 60)}` : '');
        return;
    }
    const sliderActive = previewCompareOn && previewCompareIndex >= 0 && previewCompareIndex < sources.length;
    if(sliderActive){
        const src = sources[previewCompareIndex];
        compareImg.src = src?.url || '';
        compareImg.onload = syncPreviewFrameSize;
        syncPreviewFrameSize();
        stage.classList.add('compare-on');
        if(compareLayer) compareLayer.style.display = '';
        if(compareHandle) compareHandle.style.display = '';
    } else {
        stage.classList.remove('compare-on');
        if(compareLayer) compareLayer.style.display = 'none';
        if(compareHandle) compareHandle.style.display = 'none';
    }
    if(previewCompareOn){
        thumbsEl.style.display = 'inline-flex';
        thumbsEl.innerHTML = sources.map((s, i) => `<button type="button" class="compare-thumb ${i === previewCompareIndex ? 'active' : ''}" data-compare-idx="${i}" title="${escapeHtml(i === previewCompareIndex ? tr('smart.compareCancelTip') : tr('smart.compareUseTip'))}">${smartPreviewImgHtml(s.url, 256)}</button>`).join('');
        bindSmartPreviewImageFallbacks(thumbsEl);
        thumbsEl.querySelectorAll('[data-compare-idx]').forEach(btn => {
            btn.onclick = e => {
                e.preventDefault(); e.stopPropagation();
                const idx = Number(btn.dataset.compareIdx);
                previewCompareIndex = (previewCompareIndex === idx) ? -1 : idx;
                refreshComparePanel();
            };
        });
    } else {
        thumbsEl.style.display = 'none';
        thumbsEl.innerHTML = '';
    }
    let txt = editing.node?.runPrompt ? `${tr('smart.runPromptPrefix')}${editing.node.runPrompt.slice(0, 60)}` : '';
    if(previewCompareOn && !sliderActive) txt = (txt ? `${txt} · ` : '') + tr('smart.compareHintPick');
    updatePreviewMetaHint(txt);
}
function togglePreviewCompare(){
    const sources = previewCompareSources();
    if(!sources.length){ toast(tr('smart.compareNoSource')); return; }
    previewCompareOn = !previewCompareOn;
    if(previewCompareOn && (previewCompareIndex < 0 || previewCompareIndex >= sources.length)) previewCompareIndex = 0;
    if(!previewCompareOn) previewCompareIndex = -1;
    refreshComparePanel();
}
function currentPreviewVideo(){
    if(!imageEditModal.classList.contains('open')) return null;
    if(mediaKindForItem(currentEditImage().image || {}) !== 'video') return null;
    return document.getElementById('previewCurrentVideo');
}
function videoFrameStep(){
    const image = currentEditImage().image || {};
    const fps = Number(image.fps || image.frameRate || image.frame_rate || image.framespersecond || image.frames_per_second || 0);
    return 1 / Math.max(1, Math.min(120, Number.isFinite(fps) && fps > 0 ? fps : 30));
}
function seekPreviewVideoFrames(direction){
    const video = currentPreviewVideo();
    if(!video || video.readyState < 1) return false;
    video.pause?.();
    const step = videoFrameStep();
    const duration = Number.isFinite(video.duration) && video.duration > 0 ? video.duration : 0;
    const maxTime = duration ? Math.max(0, duration - step / 2) : Number.MAX_SAFE_INTEGER;
    video.currentTime = Math.max(0, Math.min(maxTime, Number(video.currentTime || 0) + direction * step));
    return true;
}
function waitForVideoEvent(video, eventName, timeout=1500){
    return new Promise(resolve => {
        let done = false;
        const finish = () => {
            if(done) return;
            done = true;
            clearTimeout(timer);
            video.removeEventListener(eventName, finish);
            resolve();
        };
        const timer = setTimeout(finish, timeout);
        video.addEventListener(eventName, finish, {once:true});
    });
}
async function seekVideoForFrame(video, time){
    if(Math.abs(Number(video.currentTime || 0) - time) <= 0.002) return;
    video.currentTime = time;
    await waitForVideoEvent(video, 'seeked', 2200);
}
async function exportVideoFrame(which='current'){
    const video = currentPreviewVideo();
    if(!video){ toast(tr('smart.noVideoFrames')); return; }
    if(video.readyState < 2) await waitForVideoEvent(video, 'loadeddata', 2200);
    if(!video.videoWidth || !video.videoHeight){ toast(tr('smart.videoNotLoaded')); return; }
    const originalTime = Number(video.currentTime || 0);
    const duration = Number.isFinite(video.duration) && video.duration > 0 ? video.duration : 0;
    const step = videoFrameStep();
    const target = which === 'first'
        ? 0
        : which === 'last'
            ? Math.max(0, duration - step / 2)
            : originalTime;
    const suffix = which === 'first' ? 'first-frame' : which === 'last' ? 'last-frame' : 'current-frame';
    try {
        video.pause?.();
        await seekVideoForFrame(video, target);
        const canvasEl = document.createElement('canvas');
        canvasEl.width = video.videoWidth;
        canvasEl.height = video.videoHeight;
        const ctx = canvasEl.getContext('2d');
        ctx.drawImage(video, 0, 0, canvasEl.width, canvasEl.height);
        const blob = await new Promise(resolve => canvasEl.toBlob(resolve, 'image/png'));
        if(!blob) throw new Error(tr('smart.frameExportFailed'));
        const editing = currentEditImage();
        const rawName = editing.image?.name || fileNameFromUrl(editing.image?.url || '') || 'video';
        const base = String(rawName).replace(/\.[a-z0-9]{2,8}$/i, '') || 'video';
        const filename = safeExportFileName(`${base}-${suffix}.png`, `${suffix}.png`);
        const uploaded = await uploadFiles([new File([blob], filename, {type:'image/png'})]);
        let frame = uploaded[0];
        if(!frame?.url) throw new Error(tr('smart.exportToCanvasFailed'));
        if(canvas?.format === 'firefly-canvas-v1'){
            const owned = await importProjectMediaReference({...frame, kind:'image', mime:'image/png'});
            if(!owned?.asset_id) throw new Error(tr('smart.videoFrameNotInProject'));
            frame = {...owned, url:projectMediaUrl(owned.asset_id), preview_url:projectMediaPreviewUrl(owned.asset_id)};
        }
        frame.kind = 'image';
        frame.natural_w = video.videoWidth;
        frame.natural_h = video.videoHeight;
        const rect = editing.node ? nodeRect(editing.node) : null;
        const point = rect
            ? {x:rect.x + rect.width + 240, y:rect.y + rect.height / 2}
            : viewportCenter();
        pushUndo();
        const newNode = createImageNodeAt(point, [frame], {select:true, skipUndo:true});
        canvasState.selectedIds = [];
        canvasState.selectedImage = {nodeId:newNode.id, index:0};
        render();
        scheduleSave();
        toast(tr('smart.exportedToCanvas'));
        if(which !== 'current') await seekVideoForFrame(video, originalTime);
    } catch(e) {
        toast((e.message || tr('smart.frameExportFailed')).slice(0, 120));
    }
}
function circledNumber(n){ return n >= 1 && n <= 20 ? String.fromCharCode(0x2460 + n - 1) : String(n); }
function updateZoomLabel(){
    const el = document.getElementById('imageEditZoomLabel');
    if(!el) return;
    el.textContent = Math.round((imageEditMode === 'preview' ? previewZoom : imageEditZoom) * 100) + '%';
}
function openGroupImagePreview(groupId, seq, pos){
    const ref = seq[pos];
    openImageEditor(ref.nodeId, ref.index);
    if(!imageEditModal.classList.contains('open')) return;
    // The editor resets navigation on open; the group still owns the sequence, not the current card.
    Object.assign(previewNavState, {groupId, seq, seqPos:pos});
    setImageEditMode('preview');
}
function navigatePreviewImage(delta){
    if(!imageEditModal.classList.contains('open') || imageEditMode !== 'preview') return;
    if(previewNavState.groupId && Array.isArray(previewNavState.seq)){
        const {groupId, seq, seqPos} = previewNavState;
        if(seq.length > 1){
            const pos = (Number(seqPos || 0) + Number(delta || 0) + seq.length) % seq.length;
            openGroupImagePreview(groupId, seq, pos);
        }
        return;
    }
    const node = canvasState.nodes.find(n => n.id === previewNavState.nodeId);
    const images = (node?.images || []).filter(img => img?.url);
    if(!node || images.length <= 1) return;
    const count = images.length;
    const next = (Number(previewNavState.index || 0) + Number(delta || 0) + count) % count;
    openImageEditor(node.id, next);
}
function openImagePreview(nodeId, imageIndex=0){
    openImageEditor(nodeId, imageIndex);
    setImageEditMode('preview');
}
async function uploadImageBlobs(blobs){
    const form = new FormData();
    blobs.forEach(item => form.append('files', item.blob, item.name));
    const response = await fetch('/api/ai/upload', {method:'POST', body:form});
    if(!response.ok) throw new Error(await responseErrorMessage(response, tr('smart.gridSplitUploadFailed')));
    const data = await response.json();
    return Array.isArray(data.files) ? data.files : [];
}
function savePromptDraftForCurrent({human=false, nodeId}={}){
    if(promptInput?.dataset?.promptLocked === '1') return;
    const subject = nodeId === undefined ? activeComposerNode() : canvasState.nodes.find(node => node.id === nodeId);
    if(!subject) return;
    if(promptInput?.dataset?.preserveDraftOnce === '1' && subject.promptDraftHtml){
        delete promptInput.dataset.preserveDraftOnce;
        return;
    }
    const draft = {nodeId:subject.id, html:promptInput.innerHTML, text:promptPlainText()};
    // Loading a legacy draft may render fallback HTML; displaying it is not an edit.
    if(smartCanvasDataEqual(loadPromptDraft.current, draft)) return;
    const action = human ? beginSmartNodeHumanEdit([subject], ['promptDraftHtml', 'promptDraftText'], true) : null;
    subject.promptDraftHtml = draft.html;
    subject.promptDraftText = draft.text;
    loadPromptDraft.current = draft;
    if(action) finishSmartNodeHumanEdit(action);
}
function loadPromptDraft(subject){
    if(subject?.promptDraftHtml){
        const hasToken = String(subject.promptDraftHtml || '').includes('mention-image-token');
        promptInput.innerHTML = hasToken
            ? subject.promptDraftHtml
            : (promptHtmlWithMentionTokens(subject.promptDraftText || subject.runPrompt || '', subject.runPromptRefs || []) || subject.promptDraftHtml);
    } else if(typeof subject?.runPrompt === 'string'){
        const rebuilt = promptHtmlWithMentionTokens(subject.runPrompt, subject.runPromptRefs || []);
        if(rebuilt) promptInput.innerHTML = rebuilt;
        else setPromptText(subject.runPrompt);
    } else {
        // Agent-created image nodes may only have a plain saved prompt (#454).
        const savedText = subject?.promptDraftText || (subject?.promptDraftHtml == null ? (subject?.prompt || subject?.text) : '');
        const rebuilt = promptHtmlWithMentionTokens(savedText, subject?.runPromptRefs || []);
        if(rebuilt) promptInput.innerHTML = rebuilt;
        else setPromptText(savedText || '');
    }
    loadPromptDraft.current = {nodeId:subject?.id || '', html:promptInput.innerHTML, text:promptPlainText()};
}
function restoreLongContentTriggerFocus(identity, fallback){
    let target = fallback?.isConnected ? fallback : null;
    const kind = String(identity?.kind || '');
    if(!target && kind === 'input-prompt'){
        const nodeId = String(identity?.nodeId || '');
        if(activeComposerNode()?.id === nodeId){
            target = inputPromptPreview?.querySelector?.('[data-long-content-open="input-prompt"]') || null;
        }
    }
    if(!target && (kind === 'history-prompt' || kind === 'history-error')){
        const historyId = String(identity?.historyId || '');
        const cardSelector = `.log-item[data-canvas-history-id="${CSS.escape(historyId)}"]`;
        let card = smartHistoryList?.querySelector?.(cardSelector) || null;
        if(!card && smartHistoryList){
            const index = (canvas?.history || []).findIndex(log => String(log?.id || '') === historyId);
            if(index >= 0){
                const stride = smartHistoryVirtualState.stride || Math.max(1, smartHistoryList.clientWidth || 1);
                smartHistoryList.scrollLeft = Math.max(0, index * stride);
                renderSmartHistoryWindow(true);
                card = smartHistoryList.querySelector(cardSelector);
            }
        }
        target = card?.querySelector?.(`[data-long-content-open="${kind}"]`) || null;
    }
    if(target?.isConnected){
        target.focus({preventScroll:true});
        return true;
    }
    return false;
}
function openLongContentReader({title, text, trigger=null, triggerIdentity=null}){
    if(!longContentReader || !longContentReaderBody) return false;
    if(longContentSession.mode === 'readonly') closeLongContentReader({restoreFocus:false});
    if(promptNodeFlowView.mode === 'flow') exitPromptNodeFlow();
    if(longContentReader.parentElement !== document.body) document.body.appendChild(longContentReader);
    longContentSession.mode = 'readonly';
    longContentSession.kind = String(triggerIdentity?.kind || 'readonly');
    longContentSession.trigger = trigger;
    longContentSession.triggerIdentity = triggerIdentity;
    longContentReaderTitle.textContent = String(title || tr('smart.readFullContent'));
    longContentReaderBody.textContent = String(text || '');
    longContentReaderBody.scrollTop = 0;
    longContentReader.classList.add('open');
    longContentReader.setAttribute('aria-hidden', 'false');
    document.body.classList.add('long-content-reader-active');
    requestAnimationFrame(() => longContentReaderBody.focus({preventScroll:true}));
    return true;
}
function closeLongContentReader({restoreFocus=true}={}){
    if(longContentSession.mode !== 'readonly') return false;
    const trigger = longContentSession.trigger;
    const identity = longContentSession.triggerIdentity;
    longContentSession.mode = 'idle';
    longContentSession.kind = '';
    longContentSession.trigger = null;
    longContentSession.triggerIdentity = null;
    longContentReader?.classList.remove('open');
    longContentReader?.setAttribute('aria-hidden', 'true');
    document.body.classList.remove('long-content-reader-active');
    if(restoreFocus) requestAnimationFrame(() => restoreLongContentTriggerFocus(identity, trigger));
    return true;
}
function promptNodeFlowSelection(textarea){
    return {
        start:Number(textarea?.selectionStart || 0),
        end:Number(textarea?.selectionEnd || 0),
        direction:textarea?.selectionDirection || 'none'
    };
}
function restorePromptNodeFlowSelection(textarea, selection){
    if(!textarea || !selection) return;
    try { textarea.setSelectionRange(selection.start, selection.end, selection.direction); } catch (_) { /* #348: 防御性——选区恢复失败不影响输入框 */ }
}
function clearPromptNodeFlowGeometry(element){
    if(!element) return;
    ['--prompt-node-flow-left','--prompt-node-flow-top','--prompt-node-flow-width','--prompt-node-flow-height','--prompt-node-flow-scale-x','--prompt-node-flow-scale-y']
        .forEach(property => element.style.removeProperty(property));
}
function positionPromptNodeFlow(){
    if(promptNodeFlowView.mode !== 'flow' || !promptNodeFlowView.element) return;
    const margin = Math.max(14, Math.min(38, Math.floor(Math.min(window.innerWidth, window.innerHeight) * 0.035)));
    const scale = composerWorldScale();
    const worldRect = world.getBoundingClientRect();
    const element = promptNodeFlowView.element;
    element.style.setProperty('--prompt-node-flow-left', `${(margin - worldRect.left) / scale.x}px`);
    element.style.setProperty('--prompt-node-flow-top', `${(margin - worldRect.top) / scale.y}px`);
    element.style.setProperty('--prompt-node-flow-width', `${Math.max(292, window.innerWidth - margin * 2)}px`);
    element.style.setProperty('--prompt-node-flow-height', `${Math.max(320, window.innerHeight - margin * 2)}px`);
    element.style.setProperty('--prompt-node-flow-scale-x', String(1 / scale.x));
    element.style.setProperty('--prompt-node-flow-scale-y', String(1 / scale.y));
}
function syncPromptNodeFlowControl(element, active){
    const button = element?.querySelector?.('.prompt-node-flow-toggle');
    if(!button) return;
    button.classList.toggle('active', active);
    button.setAttribute('aria-pressed', active ? 'true' : 'false');
    button.title = tr(active ? 'smart.promptNodeFlowExit' : 'smart.promptNodeFlowEnter');
    button.setAttribute('aria-label', button.title);
    button.innerHTML = active
        ? `<svg class="ico" aria-hidden="true"><use href="#i-minimize-2"/></svg><span>${escapeHtml(tr('smart.promptNodeFlowExit'))}</span><small>${escapeHtml(tr('smart.promptFlowEscape'))}</small>`
        : `<svg class="ico" aria-hidden="true"><use href="#i-maximize-2"/></svg><span>${escapeHtml(tr('smart.promptNodeFlowEnter'))}</span>`;
    refreshIcons();
}
function enterPromptNodeFlow(nodeId, trigger=null){
    const nodeElement = world?.querySelector?.(`.prompt-smart-node[data-id="${CSS.escape(String(nodeId || ''))}"]`);
    const textarea = nodeElement?.querySelector?.('.prompt-node-text');
    if(!nodeElement || !textarea || promptNodeFlowView.mode === 'flow') return false;
    if(longContentSession.mode === 'readonly') closeLongContentReader({restoreFocus:false});
    if(composerPromptView.mode === 'flow') exitPromptFlow();
    promptNodeFlowView.mode = 'flow';
    promptNodeFlowView.nodeId = String(nodeId || '');
    promptNodeFlowView.element = nodeElement;
    promptNodeFlowView.textarea = textarea;
    promptNodeFlowView.trigger = trigger;
    promptNodeFlowView.scrollTop = textarea.scrollTop;
    promptNodeFlowView.selection = promptNodeFlowSelection(textarea);
    nodeElement.classList.add('prompt-node-flow');
    document.body.classList.add('prompt-node-flow-active');
    syncPromptNodeFlowControl(nodeElement, true);
    positionPromptNodeFlow();
    textarea.focus({preventScroll:true});
    restorePromptNodeFlowSelection(textarea, promptNodeFlowView.selection);
    requestAnimationFrame(() => { textarea.scrollTop = promptNodeFlowView.scrollTop; });
    return true;
}
function exitPromptNodeFlow(){
    if(promptNodeFlowView.mode !== 'flow') return false;
    const element = promptNodeFlowView.element;
    const textarea = promptNodeFlowView.textarea;
    const selection = promptNodeFlowSelection(textarea);
    const scrollTop = textarea?.scrollTop || 0;
    promptNodeFlowView.mode = 'idle';
    promptNodeFlowView.selection = selection;
    promptNodeFlowView.scrollTop = scrollTop;
    element?.classList.remove('prompt-node-flow');
    clearPromptNodeFlowGeometry(element);
    document.body.classList.remove('prompt-node-flow-active');
    syncPromptNodeFlowControl(element, false);
    requestAnimationFrame(() => {
        if(textarea?.isConnected){
            textarea.focus({preventScroll:true});
            restorePromptNodeFlowSelection(textarea, selection);
            textarea.scrollTop = Math.min(scrollTop, Math.max(0, textarea.scrollHeight - textarea.clientHeight));
        }
        if(promptNodeFlowView.mode === 'idle' && promptNodeFlowView.element === element){
            promptNodeFlowView.nodeId = '';
            promptNodeFlowView.element = null;
            promptNodeFlowView.textarea = null;
            promptNodeFlowView.trigger = null;
        }
    });
    return true;
}
function closeActiveLongContentSession(){
    if(longContentSession.mode === 'readonly') return closeLongContentReader();
    if(promptNodeFlowView.mode === 'flow') return exitPromptNodeFlow();
    return false;
}
function composerWorldScale(){
    const transform = getComputedStyle(world).transform;
    const matrix = transform && transform !== 'none' ? new DOMMatrix(transform) : new DOMMatrix();
    return {
        x:Math.max(0.01, Math.abs(matrix.a || 1)),
        y:Math.max(0.01, Math.abs(matrix.d || 1))
    };
}
function promptExpandedHeightLimit(){
    const viewportH = Math.max(1, Number(shell?.clientHeight || window.innerHeight || 1));
    const currentInputH = Math.max(1, Number(promptInput?.getBoundingClientRect?.().height || promptInput?.offsetHeight || 84));
    const currentComposerH = Math.max(currentInputH, Number(composer?.getBoundingClientRect?.().height || composer?.offsetHeight || currentInputH));
    const chromeH = Math.max(112, currentComposerH - currentInputH);
    return Math.max(160, Math.floor(viewportH - chromeH - 36));
}
function clampPromptManualHeight(value){
    return Math.max(60, Math.min(promptExpandedHeightLimit(), Number(value) || 84));
}
function setPromptEditorHeight(value){
    const height = Math.max(60, Math.round(Number(value) || 84));
    promptInput.style.setProperty('--prompt-h', `${height}px`);
    return height;
}
// #338/#339：contenteditable 非滚动盒在内容小于当前高度时 scrollHeight≈clientHeight（测量陷阱，短文本永远缩不回 60）——
// 先钉到 60px 下限测真实内容高，同帧恢复（无闪）。box-sizing 全局 border-box。
function promptNaturalHeight(){
    const el = promptInput;
    if(!el) return 60;
    const prev = el.style.getPropertyValue('--prompt-h');
    el.style.setProperty('--prompt-h', '60px');
    const sh = Math.ceil(Number(el.scrollHeight || 0));
    if(prev) el.style.setProperty('--prompt-h', prev);
    else el.style.removeProperty('--prompt-h');
    return sh <= 60 ? 60 : sh + 2;
}
// #338/#339：composer 提示词框高度随内容自适应（60–160px，到上限后内部滚动）。
// 空内容 scrollHeight≈当前高度（非滚动盒报告 clientHeight），单独判空取 60，避免「短内容不紧凑」。
// 手动拖过 #promptResize 或节点存有显式 promptH 时保持手动值（autosizeDisabled）。
const PROMPT_INPUT_AUTOSIZE_MAX = 160;
function autosizePromptEditor(){
    if(!promptInput || !composer || !composer.classList.contains('open')) return;
    if(composerPromptView.mode !== 'manual' || composerPromptView.autosizeDisabled) return;
    const empty = !(promptInput.textContent || '').trim() && !promptInput.querySelector('img');
    const height = empty ? 60 : Math.max(60, Math.min(PROMPT_INPUT_AUTOSIZE_MAX, promptNaturalHeight()));
    const current = parseInt(promptInput.style.getPropertyValue('--prompt-h'), 10) || 84;
    if(current !== height) setPromptEditorHeight(height);
}
function applyPromptManualHeight(){
    if(!promptInput || !composer || !composer.classList.contains('open')) return;
    if(composerPromptView.autosizeDisabled) setPromptEditorHeight(composerPromptView.manualHeight);
    else autosizePromptEditor();
}
function syncComposerPromptViewControls(){
    const expanded = composerPromptView.mode === 'expanded';
    const flow = composerPromptView.mode === 'flow';
    composer?.classList.toggle('prompt-expanded', expanded);
    composer?.classList.toggle('prompt-flow', flow);
    document.body.classList.toggle('prompt-flow-active', flow);
    if(composerExpandBtn){
        composerExpandBtn.classList.toggle('active', expanded);
        composerExpandBtn.setAttribute('aria-pressed', expanded ? 'true' : 'false');
        composerExpandBtn.title = tr(expanded ? 'smart.promptCollapse' : 'smart.promptExpand');
        composerExpandBtn.setAttribute('aria-label', composerExpandBtn.title);
        composerExpandBtn.innerHTML = expanded
            ? `<svg class="ico" aria-hidden="true"><use href="#i-chevron-up"/></svg><span>${escapeHtml(tr('smart.promptCollapse'))}</span>`
            : `<svg class="ico" aria-hidden="true"><use href="#i-chevron-down"/></svg><span>${escapeHtml(tr('smart.promptExpand'))}</span>`;
    }
    if(composerFlowBtn){
        composerFlowBtn.classList.toggle('active', flow);
        composerFlowBtn.setAttribute('aria-pressed', flow ? 'true' : 'false');
        composerFlowBtn.title = tr(flow ? 'smart.promptFlowExit' : 'smart.promptFlowEnter');
        composerFlowBtn.setAttribute('aria-label', composerFlowBtn.title);
        composerFlowBtn.innerHTML = flow
            ? `<svg class="ico" aria-hidden="true"><use href="#i-minimize-2"/></svg><span>${escapeHtml(tr('smart.promptFlowExit'))}</span><small>${escapeHtml(tr('smart.promptFlowEscape'))}</small>`
            : `<svg class="ico" aria-hidden="true"><use href="#i-focus"/></svg><span>${escapeHtml(tr('smart.promptFlowEnter'))}</span>`;
    }
    refreshIcons();
}
function clearPromptFlowGeometry(){
    ['--prompt-flow-width','--prompt-flow-height','transform','transform-origin'].forEach(property => composer.style.removeProperty(property));
}
function recentPromptFlowImages(limit=2){
    const seen = new Set();
    const results = [];
    for(const log of sortSmartHistoryLogs(canvas?.history || [])){
        if(['pending','failed','cancelled','original_deleted'].includes(String(log?.status || ''))) continue;
        for(const output of smartHistoryImageOutputs(log)){
            const key = output.asset_id || output.url;
            if(!key || seen.has(key)) continue;
            seen.add(key);
            results.push({...output, historyId:String(log?.id || '')});
            if(results.length >= limit) return results;
        }
    }
    return results;
}
function promptFlowContextImageHtml(item, {kind='reference', index=0}={}){
    const label = tr(kind === 'recent' ? 'smart.flowRecentImage' : 'smart.flowReferenceImage').replace('{n}', String(index + 1));
    const image = smartPreviewImgHtml(item, 512, `alt="${escapeAttr(label)}" draggable="false"`);
    if(kind === 'recent'){
        return `<button class="prompt-flow-context-image is-recent" type="button" data-flow-recent-log-id="${escapeAttr(item.historyId || '')}" data-flow-recent-output-index="${Number(item.outputIndex || 0)}" data-flow-recent-url="${escapeAttr(item.url || '')}" title="${escapeAttr(trf('smart.viewNodeDetails', {label: label}))}">${image}<span>${escapeHtml(label)}</span></button>`;
    }
    return `<figure class="prompt-flow-context-image is-reference" title="${escapeAttr(item.name || label)}">${image}<figcaption>${escapeHtml(label)}</figcaption></figure>`;
}
function fitPromptFlowRecentImages(root){
    const list = root?.querySelector?.('.prompt-flow-context-group.is-recent .prompt-flow-context-list');
    const cards = [...(list?.querySelectorAll?.('.prompt-flow-context-image.is-recent') || [])];
    if(!list || !cards.length || !list.clientWidth || !list.clientHeight) return;
    const ratios = cards.map(card => {
        const image = card.querySelector('img');
        return image?.naturalWidth > 0 && image?.naturalHeight > 0
            ? image.naturalWidth / image.naturalHeight
            : 0;
    });
    if(ratios.some(ratio => !ratio)) return;
    const styles = getComputedStyle(list);
    const gap = Number.parseFloat(styles.columnGap || styles.gap || '0') || 0;
    const availableWidth = Math.max(1, list.clientWidth - gap * Math.max(0, cards.length - 1));
    const fittedHeight = Math.max(1, Math.min(list.clientHeight, availableWidth / ratios.reduce((sum, ratio) => sum + ratio, 0)));
    cards.forEach((card, index) => {
        const fittedWidth = fittedHeight * ratios[index];
        card.style.height = `${fittedHeight}px`;
        card.style.width = `${fittedWidth}px`;
        card.style.flexBasis = `${fittedWidth}px`;
    });
}
function bindPromptFlowImageAspectRatios(root){
    root?.querySelectorAll?.('.prompt-flow-context-image img').forEach(image => {
        const sync = () => {
            const width = Number(image.naturalWidth || 0);
            const height = Number(image.naturalHeight || 0);
            if(width > 0 && height > 0){
                image.closest('.prompt-flow-context-image')?.style.setProperty('--prompt-flow-media-ratio', String(width / height));
                fitPromptFlowRecentImages(root);
            }
        };
        if(image.complete) sync();
        else image.addEventListener('load', sync, {once:true});
    });
    root?._promptFlowRecentResizeObserver?.disconnect?.();
    const recentList = root?.querySelector?.('.prompt-flow-context-group.is-recent .prompt-flow-context-list');
    if(recentList && typeof ResizeObserver === 'function'){
        root._promptFlowRecentResizeObserver = new ResizeObserver(() => fitPromptFlowRecentImages(root));
        root._promptFlowRecentResizeObserver.observe(recentList);
    }
    requestAnimationFrame(() => fitPromptFlowRecentImages(root));
}
function promptFlowReferenceImagesFor(node){
    if(!node) return [];
    const upstream = smartImageUsesWorkflowInput(node)
        ? workflowInputImagesFor(node)
        : inputImagesFor(node);
    const combined = [...upstream, ...manualReferenceImagesFor(node), ...collectMentionedImagesFromPrompt()];
    const managed = Boolean(managedAgentReferenceEdgesFor(node).length);
    return combined.filter(referenceCandidateFilter(managed)).filter(item => !isVideoMediaItem(item) && mediaKindForItem(item) === 'image').map((item, index) => ({
        ...item,
        name:item.name || `图${index + 1}`,
        role:item.role || `image_${index + 1}`,
        imageIndex:Number.isFinite(Number(item.imageIndex)) ? Number(item.imageIndex) : index
    }));
}
function renderPromptFlowContext(node){
    if(!promptFlowContext) return;
    if(composerPromptView.mode !== 'flow' || !node){
        promptFlowContext._promptFlowRecentResizeObserver?.disconnect?.();
        promptFlowContext._promptFlowRecentResizeObserver = null;
        promptFlowContext.innerHTML = '';
        promptFlowContext.classList.remove('has-content');
        return;
    }
    const recent = recentPromptFlowImages(2);
    const references = promptFlowReferenceImagesFor(node);
    const recentHtml = recent.map((item, index) => promptFlowContextImageHtml(item, {kind:'recent', index})).join('');
    const referencesHtml = references.map((item, index) => promptFlowContextImageHtml(item, {kind:'reference', index})).join('');
    const recentCount = recent.length ? tr('smart.flowRecentCount').replace('{n}', String(recent.length)) : '—';
    const referenceCount = tr('smart.flowReferenceCount').replace('{n}', String(references.length));
    promptFlowContext.innerHTML = `<div class="prompt-flow-context-group is-recent"><header><strong>${escapeHtml(tr('smart.flowRecent'))}</strong><span>${escapeHtml(recentCount)}</span></header><div class="prompt-flow-context-list">${recentHtml || `<span class="prompt-flow-context-empty">${escapeHtml(tr('smart.flowRecentEmpty'))}</span>`}</div></div><div class="prompt-flow-context-group is-reference"><header><strong>${escapeHtml(tr('smart.flowReferences'))}</strong><span>${escapeHtml(referenceCount)}</span></header><div class="prompt-flow-context-list">${referencesHtml || `<span class="prompt-flow-context-empty">${escapeHtml(tr('smart.flowReferenceEmpty'))}</span>`}</div></div>`;
    promptFlowContext.classList.add('has-content');
    bindSmartPreviewImageFallbacks(promptFlowContext);
    bindPromptFlowImageAspectRatios(promptFlowContext);
    promptFlowContext.querySelectorAll('[data-flow-recent-log-id]').forEach(button => {
        button.onclick = event => {
            event.preventDefault();
            event.stopPropagation();
            openSmartHistoryDetail({
                url:button.dataset.flowRecentUrl || '',
                kind:'image',
                historyId:button.dataset.flowRecentHistoryId || '',
                outputIndex:Number(button.dataset.flowRecentOutputIndex || 0)
            });
        };
    });
}
function positionPromptFlowComposer(){
    if(composerPromptView.mode !== 'flow') return;
    const margin = Math.max(12, Math.min(32, Math.floor(Math.min(window.innerWidth, window.innerHeight) * 0.03)));
    const scale = composerWorldScale();
    const worldRect = world.getBoundingClientRect();
    const targetWidth = Math.max(320, Math.min(1320, window.innerWidth - margin * 2));
    const targetHeight = Math.max(360, window.innerHeight - margin * 2);
    const screenLeft = Math.max(margin, (window.innerWidth - targetWidth) / 2);
    composer.style.left = `${(screenLeft - worldRect.left) / scale.x}px`;
    composer.style.top = `${(margin - worldRect.top) / scale.y}px`;
    composer.style.setProperty('--prompt-flow-width', `${targetWidth}px`);
    composer.style.setProperty('--prompt-flow-height', `${targetHeight}px`);
    composer.style.transformOrigin = 'top left';
    composer.style.transform = `scale(${1 / scale.x}, ${1 / scale.y})`;
}
function enterPromptFlow(returnMode=composerPromptView.mode){
    if(!promptInput || !composer || composerPromptView.mode === 'flow') return;
    composerPromptView.returnMode = returnMode === 'expanded' ? 'expanded' : 'manual';
    if(!composerPromptView.restoreFlowScroll) composerPromptView.scrollTop = promptInput.scrollTop;
    composerPromptView.restoreFlowScroll = false;
    composerPromptView.mode = 'flow';
    syncComposerPromptViewControls();
    renderPromptFlowContext(activeComposerNode());
    positionPromptFlowComposer();
    requestAnimationFrame(() => {
        promptInput.scrollTop = composerPromptView.scrollTop;
    });
}
function exitPromptFlow(){
    if(composerPromptView.mode !== 'flow') return false;
    const scrollTop = promptInput.scrollTop;
    composerPromptView.scrollTop = scrollTop;
    composerPromptView.restoreFlowScroll = true;
    composerPromptView.applyingScrollRestore = true;
    const canReturnExpanded = composerPromptView.returnMode === 'expanded'
        && promptNaturalHeight() <= promptExpandedHeightLimit();
    composerPromptView.mode = canReturnExpanded ? 'expanded' : 'manual';
    clearPromptFlowGeometry();
    syncComposerPromptViewControls();
    renderPromptFlowContext(null);
    if(canReturnExpanded){
        const target = Math.min(promptExpandedHeightLimit(), Math.max(composerPromptView.manualHeight, promptNaturalHeight()) + composerPromptView.expandedExtra);
        composerPromptView.expandedHeight = setPromptEditorHeight(target);
    } else {
        applyPromptManualHeight();
    }
    requestAnimationFrame(() => {
        promptInput.scrollTop = Math.min(scrollTop, Math.max(0, promptInput.scrollHeight - promptInput.clientHeight));
        const node = activeComposerNode();
        if(node) positionComposerForNode(node);
        requestAnimationFrame(() => { composerPromptView.applyingScrollRestore = false; });
    });
    return true;
}
function collapseExpandedPrompt(){
    if(composerPromptView.mode !== 'expanded') return false;
    composerPromptView.mode = 'manual';
    composerPromptView.expandedExtra = 0;
    applyPromptManualHeight();
    // 清除节点的展开状态
    const node = activeComposerNode();
    if(node) composerPromptView.expandedByNode.delete(node.id);
    syncComposerPromptViewControls();
    if(node) requestAnimationFrame(() => {
        positionComposerForNode(node);
    });
    return true;
}
function expandPromptToContent(){
    if(composerPromptView.mode === 'flow') return exitPromptFlow();
    if(composerPromptView.mode === 'expanded') return collapseExpandedPrompt();
    composerPromptView.manualHeight = clampPromptManualHeight(settings.promptH || promptInput.offsetHeight || 84);
    composerPromptView.expandedExtra = 0;
    const natural = promptNaturalHeight();
    const limit = promptExpandedHeightLimit();
    if(natural > limit){
        enterPromptFlow('manual');
        return true;
    }
    composerPromptView.mode = 'expanded';
    composerPromptView.expandedHeight = setPromptEditorHeight(Math.max(composerPromptView.manualHeight, natural));
    // 保存展开状态到节点，取消选择后重新选择同一节点时恢复
    const node = activeComposerNode();
    if(node) composerPromptView.expandedByNode.set(node.id, true);
    syncComposerPromptViewControls();
    if(node) requestAnimationFrame(() => {
        positionComposerForNode(node);
    });
    return true;
}
function refreshExpandedPromptHeight(){
    if(composerPromptView.mode !== 'expanded') return;
    const natural = promptNaturalHeight();
    const limit = promptExpandedHeightLimit();
    if(natural > limit){
        enterPromptFlow('manual');
        return;
    }
    composerPromptView.expandedHeight = setPromptEditorHeight(
        Math.min(limit, Math.max(composerPromptView.manualHeight, natural) + composerPromptView.expandedExtra)
    );
    const node = activeComposerNode();
    if(node) requestAnimationFrame(() => {
        positionComposerForNode(node);
    });
}
function bindComposerPromptViewToNode(node){
    const nodeId = String(node?.id || '');
    if(composerPromptView.nodeId === nodeId) return;
    if(composerPromptView.mode === 'flow'){
        composerPromptView.mode = 'manual';
        clearPromptFlowGeometry();
    }
    composerPromptView.nodeId = nodeId;
    // 根据节点的展开状态恢复 mode，取消选择后重新选择同一节点时保持展开
    composerPromptView.mode = node && composerPromptView.expandedByNode.get(nodeId) ? 'expanded' : 'manual';
    composerPromptView.returnMode = 'manual';
    composerPromptView.expandedExtra = 0;
    composerPromptView.restoreFlowScroll = false;
    composerPromptView.applyingScrollRestore = false;
    composerPromptView.autosizeDisabled = false;
    syncComposerPromptViewControls();
    // 恢复展开状态时，更新提示词高度
    if(composerPromptView.mode === 'expanded'){
        requestAnimationFrame(refreshExpandedPromptHeight);
    }
}
function positionComposerForNode(node){
    if(!node || !composer) return;
    if(composerPromptView.mode === 'flow'){
        positionPromptFlowComposer();
        return;
    }
    const modelRect = nodeRect(node);
    composer.style.removeProperty('width');
    composer.style.removeProperty('max-width');
    const composerWidth = Math.max(1, Number(composer.offsetWidth || modelRect.width || 1));
    let left = modelRect.x + (modelRect.width - composerWidth) / 2;
    if(composer.classList.contains('image-params-composer')){
        const bounds = shell.getBoundingClientRect();
        const worldBox = world.getBoundingClientRect();
        const scale = worldBox.width / world.offsetWidth;
        if(scale > 0){
            const viewLeft = (bounds.left - worldBox.left) / scale;
            const viewRight = (bounds.right - worldBox.left) / scale;
            // Keep following the node in world coordinates; only fit a composer that can fully fit beside a visible node.
            if(composerWidth <= viewRight - viewLeft && modelRect.x + modelRect.width > viewLeft && modelRect.x < viewRight){
                left = Math.max(viewLeft, Math.min(left, viewRight - composerWidth));
            }
        }
    }
    composer.style.left = `${left}px`;
    composer.style.top = `${modelRect.y + modelRect.height + 14}px`;
}
let composerUpdateTimer = 0;
let composerUpdateSeq = 0;
function scheduleComposerUpdate(delay=120){
    if(composerUpdateTimer){
        clearTimeout(composerUpdateTimer);
        composerUpdateTimer = 0;
    }
    const seq = ++composerUpdateSeq;
    composerUpdateTimer = setTimeout(() => {
        composerUpdateTimer = 0;
        if(seq !== composerUpdateSeq) return;
        updateComposer();
    }, Math.max(0, Number(delay) || 0));
}
function updateComposer(){
    if(composerUpdateTimer){
        clearTimeout(composerUpdateTimer);
        composerUpdateTimer = 0;
    }
    composerUpdateSeq++;
    const node = selectedNode();
    syncRunButtonState(node);
    if(smartCascadeSilentSelection && !canvasState.activeComposerSubject){
        composer.classList.remove('open');
        canvasState.activeComposerSubject = null;
        canvasState.lastComposerNodeId = '';
        return;
    }
    composer.classList.toggle('open', !!node);
    if(!isSmartRunnableNode(node)){
        bindComposerPromptViewToNode(null);
        savePromptDraftForCurrent();
        composer.classList.remove('open');
        canvasState.activeComposerSubject = null;
        canvasState.lastComposerNodeId = ''; // 取消选择时清空，重新选择节点时 switchedNode=true，loadPromptDraft 恢复提示词
        setPromptInputLocked(false);
        if(!node) setPromptText('');
        return;
    }
    // composer 只绑定节点本身：图片只是素材/结果，不携带提示词或参数状态。
    const subject = node;
    bindComposerPromptViewToNode(node);
    const composerKey = `${node.id}:node`;
    const switchedNode = canvasState.lastComposerNodeId !== composerKey;
    if(switchedNode) savePromptDraftForCurrent();
    canvasState.lastComposerNodeId = composerKey;
    canvasState.activeComposerSubject = subject;
    const hasPromptInput = promptInputNodesFor(node).length > 0;
    if(switchedNode){
        settings = smartSettingsForNode(subject);
        loadPromptDraft(subject);
    }
    setPromptInputLocked(false);
    const storedPromptH = Number(settings.promptH);
    const ph = clampPromptManualHeight(storedPromptH === 124 ? 84 : (storedPromptH || 84));
    if(storedPromptH && storedPromptH !== ph) settings.promptH = ph;
    composerPromptView.manualHeight = ph;
    // #338/#339：节点存有显式手动高度 → 沿用；否则高度随内容自适应（60–160，到上限后内部滚动）
    composerPromptView.autosizeDisabled = Boolean(storedPromptH && storedPromptH !== 84 && storedPromptH !== 124);
    if(composerPromptView.mode === 'manual') applyPromptManualHeight();
    else if(composerPromptView.mode === 'expanded') refreshExpandedPromptHeight();
    renderInputThumbsRow(node);
    renderInputPromptPreview(node);
    if(composerPromptView.mode === 'flow') renderPromptFlowContext(node);
    scheduleDynamicParamsRefresh(140);
    syncRunButtonState(node);
    requestAnimationFrame(() => {
        if(activeComposerNode()?.id === node.id) positionComposerForNode(node);
    });
}
function renderInputPromptPreview(node){
    if(!inputPromptPreview) return;
    const groupText = isSmartGroupNode(node) ? textForNode(node).trim() : '';
    const text = node ? [groupText, inputPromptTextFor(node).trim()].filter(Boolean).join('\n\n') : '';
    inputPromptPreview.classList.toggle('has-text', Boolean(text));
    inputPromptPreview.innerHTML = text
        ? `<div class="input-prompt-preview-head"><div class="input-prompt-preview-label">${escapeHtml(tr('smart.inputUpstream'))}</div><button class="long-content-trigger input-prompt-preview-open" type="button" data-long-content-open="input-prompt" title="${escapeAttr(tr('smart.connectionPromptFull'))}" aria-label="${escapeAttr(tr('smart.connectionPromptFull'))}"><svg class="ico" aria-hidden="true"><use href="#i-library"/></svg><span>${escapeHtml(tr('smart.readFullContent'))}</span></button></div><div class="input-prompt-preview-text">${escapeHtml(text)}</div>`
        : '';
    const openButton = inputPromptPreview.querySelector('[data-long-content-open="input-prompt"]');
    if(openButton){
        const activate = event => {
            event.preventDefault();
            event.stopPropagation();
            openLongContentReader({
                title:tr('smart.connectionPromptFull'),
                text,
                trigger:openButton,
                triggerIdentity:{kind:'input-prompt', nodeId:String(node?.id || '')}
            });
        };
        openButton.addEventListener('mousedown', event => event.stopPropagation());
        openButton.onclick = activate;
        openButton.onkeydown = event => {
            if(event.key === 'Enter' || event.key === ' ') activate(event);
        };
    }
    refreshIcons();
}
function renderInputThumbsRow(node){
    if(!inputThumbsRow) return;
    const dedup = node ? visibleReferenceImagesFor(node) : [];
    const manualRefKeys = new Set(manualReferenceImagesFor(node).map(img => inputRefKey(img)));
    const managed = Boolean(managedAgentReferenceEdgesFor(node).length);
    const addActive = mentionInsertMode === 'manual-ref';
    // 仅当参考图集合/状态真正变化时才重建缩略图 DOM。否则每敲一个字都重建并重新解码所有图片，
    // 参考图多时会让输入框打字明显卡顿。
    const thumbsSignature = JSON.stringify({
        node: node?.id || '',
        items: dedup.map(img => [inputRefKey(img), img.url, img.agentRefEdgeId]),
        managed,
        manual: [...manualRefKeys],
        add: addActive,
        mode: node ? smartImageMode(node) : ''
    });
    if(inputThumbsRow.dataset.thumbsSig === thumbsSignature) return;
    inputThumbsRow.dataset.thumbsSig = thumbsSignature;
    inputThumbsRow.classList.toggle('has-items', Boolean(node));
    if(!node){ inputThumbsRow.innerHTML = ''; return; }
    const addButton = `<button class="input-thumb-add ${addActive ? 'active' : ''}" type="button" data-input-add-reference title="${escapeHtml(addActive ? tr('smart.collapseRefs') : tr('smart.addRefImage'))}" aria-label="${escapeHtml(addActive ? tr('smart.collapseRefs') : tr('smart.addRefImage'))}"><svg class="ico" aria-hidden="true"><use href="#i-node-image"/></svg></button>`;
    if(!dedup.length){
        inputThumbsRow.innerHTML = `<div class="input-thumb-list empty"></div><div class="input-thumb-actions">${addButton}</div>`;
        bindInputThumbReferenceActions();
        refreshIcons();
        return;
    }
    const mediaCounters = {image:0, video:0, audio:0, text:0, file:0};
    const thumbsHtml = dedup.map((img, i) => {
        const isVid = isVideoMediaItem(img);
        const kind = mediaKindForItem(img);
        const isSelf = node ? isSelfReferenceForNode(node, img) : false;
        const title = isSelf
            ? tr('smart.inputSelf')
            : (smartImageMode(node) === 'workflow' ? tr('smart.inputUpstreamWorkflow') : tr('smart.inputUpstream'));
        const inner = kind === 'audio'
            ? `<div class="input-thumb-audio"><svg class="ico" aria-hidden="true"><use href="#i-file-audio"/></svg></div>`
            : isVid
            ? smartVideoPreviewHtml(img, 256, 'draggable="false" alt=""')
            : smartPreviewImgHtml(img, 256, 'draggable="false"');
        const count = (mediaCounters[kind] = (mediaCounters[kind] || 0) + 1);
        const referenceMarker = kind === 'image' ? (managed ? i + 1 : count) : 0;
        const label = kind === 'audio' ? `音频${count}` : kind === 'video' ? `视频${count}` : `图${referenceMarker || count}`;
        const markerHint = referenceMarker
            ? (window.StudioI18n?.lang?.() === 'en' ? `Click to insert @${referenceMarker}` : `单击插入 @${referenceMarker}`)
            : '';
        const sourceUrl = img.originalLocalUrl || img.url || '';
        const key = inputRefKey(img);
        const isManual = !img.agentRefEdgeId && manualRefKeys.has(key);
        const removeLabel = escapeHtml(isManual ? tr('smart.removeRef') : tr('smart.disconnectRef'));
        const edgeAttr = img.agentRefEdgeId ? ` data-agent-ref-edge-id="${escapeHtml(img.agentRefEdgeId)}"` : '';
        const removeBtn = `<button class="input-thumb-remove" type="button" data-input-remove-reference="${escapeHtml(key)}"${edgeAttr} title="${removeLabel}" aria-label="${removeLabel}">×</button>`;
        const tooltip = [img.name || tr('smart.inputNum').replace('{n}', String(i + 1)), title, markerHint].filter(Boolean).join(' · ');
        return `<div class="input-thumb ${isSelf ? 'input-self' : ''} ${isManual ? 'input-manual-ref' : ''}" draggable="false" data-thumb-index="${i}" data-reference-marker="${referenceMarker || ''}" data-node-id="${escapeHtml(img.nodeId || '')}" data-image-index="${img.imageIndex ?? ''}" data-url="${escapeHtml(img.url || '')}" data-source-url="${escapeHtml(sourceUrl)}" title="${escapeHtml(tooltip)}">${inner}<span class="input-thumb-label">${escapeHtml(label)}</span>${removeBtn}</div>`;
    }).join('');
    inputThumbsRow.innerHTML = `<div class="input-thumb-list">${thumbsHtml}${dedup.length > 1 ? `<span class="input-thumb-count">${escapeHtml(tr('smart.inputCount').replace('{n}', String(dedup.length)))}</span>` : ''}</div><div class="input-thumb-actions">${addButton}</div>`;
    bindSmartPreviewImageFallbacks(inputThumbsRow);
    bindInputThumbsDrag(node, dedup, manualRefKeys);
    bindInputThumbReferenceActions();
    refreshIcons();
}
function bindInputThumbReferenceActions(){
    inputThumbsRow?.querySelectorAll('[data-input-add-reference]').forEach(btn => {
        btn.addEventListener('click', event => {
            event.preventDefault();
            event.stopPropagation();
            toggleAssetMentionPickerFromThumbs();
        });
    });
    inputThumbsRow?.querySelectorAll('[data-input-remove-reference]').forEach(btn => {
        btn.addEventListener('click', event => {
            event.preventDefault();
            event.stopPropagation();
            const node = selectedNode();
            if(!node) return;
            const key = btn.dataset.inputRemoveReference || '';
            const edgeId = btn.dataset.agentRefEdgeId;
            if(edgeId){
                const index = (canvas?.connections || []).findIndex(edge => edge.to === node.id && edge.id === edgeId && isManagedAgentReference(edge));
                if(index >= 0) disconnectConnections([index]);
                return;
            }
            const thumb = btn.closest('.input-thumb');
            if(!thumb) return;
            const nodeId = thumb.dataset.nodeId || '';
            const isManual = thumb.classList.contains('input-manual-ref');
            if(isManual){
                removeManualReferenceFromSelectedNode(key);
            } else if(nodeId && canvas){
                // 断开上游节点的连线
                canvas.connections = (canvas.connections || []).filter(c => isManagedAgentReference(c) || !(c.from === nodeId && c.to === node.id && c.kind === 'input'));
                render();
                scheduleSave();
            }
        });
    });
}
function bindInputThumbsDrag(node, items, manualRefKeys=new Set()){
    if(!inputThumbsRow) return;
    let thumbDragIndex = -1;
    inputThumbsRow.querySelectorAll('.input-thumb').forEach(el => {
        let didDrag = false;
        const index = Number(el.dataset.thumbIndex || -1);
        const item = items[index];
        const key = inputRefKey(item);
        const canReorderManual = items.length > 1 && !item?.agentRefEdgeId && manualRefKeys.has(key);
        const canReorderSource = items.length > 1 && !item?.agentRefEdgeId && Boolean(item?.nodeId);
        el.draggable = canReorderManual || canReorderSource;
        el.addEventListener('click', e => {
            e.preventDefault();
            e.stopPropagation();
            if(didDrag){ didDrag = false; return; }
            if(e.button !== 0 || e.target.closest?.('[data-input-remove-reference]')) return;
            const referenceNumber = Number(el.dataset.referenceMarker || 0);
            if(referenceNumber > 0) insertInputReferenceMarker(referenceNumber);
        });
        if(!el.draggable) return;
        el.addEventListener('dragstart', e => {
            e.stopPropagation();
            didDrag = true;
            thumbDragIndex = index;
            el.classList.add('dragging');
            e.dataTransfer.effectAllowed = 'move';
            if(canReorderManual) e.dataTransfer.setData('application/x-smart-manual-ref', key);
            else e.dataTransfer.setData('application/x-smart-input-thumb', String(index));
        });
        el.addEventListener('dragend', e => {
            e.stopPropagation();
            thumbDragIndex = -1;
            clearInputThumbDropMarkers();
            el.classList.remove('dragging');
            setTimeout(() => { didDrag = false; }, 0);
        });
        el.addEventListener('dragover', e => {
            const manualFromKey = e.dataTransfer.getData('application/x-smart-manual-ref');
            if(manualFromKey){
                if(!manualRefKeys.has(key) || manualFromKey === key) return;
                e.preventDefault();
                e.stopPropagation();
                e.dataTransfer.dropEffect = 'move';
                clearInputThumbDropMarkers();
                const placement = inputThumbDropPlacement(el, e);
                el.dataset.dropPlacement = placement;
                el.classList.add(placement === 'before' ? 'drop-before' : 'drop-after');
                return;
            }
            const rawFrom = e.dataTransfer.getData('application/x-smart-input-thumb');
            const from = rawFrom === '' ? thumbDragIndex : Number(rawFrom);
            if(!Number.isFinite(from) || from < 0 || from === index || !items[index]?.nodeId) return;
            e.preventDefault();
            e.stopPropagation();
            e.dataTransfer.dropEffect = 'move';
            clearInputThumbDropMarkers();
            const placement = inputThumbDropPlacement(el, e);
            el.dataset.dropPlacement = placement;
            el.classList.add(placement === 'before' ? 'drop-before' : 'drop-after');
        });
        el.addEventListener('dragleave', e => {
            if(el.contains(e.relatedTarget)) return;
            delete el.dataset.dropPlacement;
            el.classList.remove('drop-before', 'drop-after');
        });
        el.addEventListener('drop', e => {
            const manualFromKey = e.dataTransfer.getData('application/x-smart-manual-ref');
            if(manualFromKey){
                if(!manualRefKeys.has(key) || manualFromKey === key) return;
                e.preventDefault();
                e.stopPropagation();
                const placement = inputThumbDropPlacement(el, e);
                clearInputThumbDropMarkers();
                reorderManualInputRefs(node, manualFromKey, key, placement);
                return;
            }
            const rawFrom = e.dataTransfer.getData('application/x-smart-input-thumb');
            const from = rawFrom === '' ? thumbDragIndex : Number(rawFrom);
            if(!Number.isFinite(from) || from < 0 || from === index || !items[index]?.nodeId) return;
            e.preventDefault();
            e.stopPropagation();
            const placement = inputThumbDropPlacement(el, e);
            clearInputThumbDropMarkers();
            reorderInputThumb(node, items, from, index, placement);
        });
    });
}
function reorderManualInputRefs(currentNode, fromKey, targetKey, placement='before'){
    if(!currentNode || !fromKey || !targetKey || fromKey === targetKey) return false;
    const refs = Array.isArray(currentNode.manualInputRefs) ? currentNode.manualInputRefs.slice() : [];
    const from = refs.findIndex(item => inputRefKey(item) === fromKey);
    const target = refs.findIndex(item => inputRefKey(item) === targetKey);
    if(from < 0 || target < 0 || from === target) return false;
    pushUndo();
    const [moved] = refs.splice(from, 1);
    let insertAt = refs.findIndex(item => inputRefKey(item) === targetKey);
    if(insertAt < 0) return false;
    if(placement === 'after') insertAt += 1;
    refs.splice(insertAt, 0, moved);
    currentNode.manualInputRefs = refs;
    if(inputThumbsRow) delete inputThumbsRow.dataset.thumbsSig;
    renderInputThumbsRow(currentNode);
    scheduleSave();
    return true;
}
function inputThumbDropPlacement(el, event){
    const rect = el.getBoundingClientRect();
    return event.clientX < rect.left + rect.width / 2 ? 'before' : 'after';
}
function clearInputThumbDropMarkers(){
    inputThumbsRow?.querySelectorAll('.input-thumb.drop-before,.input-thumb.drop-after,.input-thumb.dragging')
        .forEach(el => {
            delete el.dataset.dropPlacement;
            el.classList.remove('drop-before', 'drop-after', 'dragging');
        });
}
function movedBeforeAfterIds(ids, movedId, targetId, placement='before'){
    const list = (ids || []).filter(Boolean);
    const from = list.indexOf(movedId);
    const target = list.indexOf(targetId);
    if(from < 0 || target < 0 || movedId === targetId) return list;
    const [moved] = list.splice(from, 1);
    let insertAt = list.indexOf(targetId);
    if(insertAt < 0) return ids || [];
    if(placement === 'after') insertAt += 1;
    list.splice(insertAt, 0, moved);
    return list;
}
function sameOrderedIds(a, b){
    if((a || []).length !== (b || []).length) return false;
    return (a || []).every((id, index) => id === b[index]);
}
function reorderInputSourceNodes(currentNode, movedId, targetId, placement='before'){
    if(!currentNode || !movedId || !targetId || movedId === targetId) return false;
    const sourceNodes = smartImageUsesWorkflowInput(currentNode, smartLoopContext)
        ? workflowInputNodesFor(currentNode)
        : inputNodesFor(currentNode);
    const sourceIds = sourceNodes.map(n => n.id).filter(Boolean);
    if(!sourceIds.includes(movedId) || !sourceIds.includes(targetId)) return false;
    const nextIds = movedBeforeAfterIds(sourceIds, movedId, targetId, placement);
    if(sameOrderedIds(sourceIds, nextIds)) return false;
    const oldExplicitIds = Array.isArray(currentNode.inputNodeIds) ? currentNode.inputNodeIds.filter(Boolean) : [];
    currentNode.inputNodeIds = [
        ...nextIds.filter(id => oldExplicitIds.includes(id)),
        ...oldExplicitIds.filter(id => !nextIds.includes(id))
    ];
    if(canvas && Array.isArray(canvas.connections)){
        const order = new Map(nextIds.map((id, index) => [id, index]));
        const relevantSlots = new Set();
        const relevant = [];
        canvas.connections.forEach((conn, index) => {
            const kind = conn?.kind || 'flow';
            if(conn?.to === currentNode.id && !isManagedAgentReference(conn) && ['input', 'flow'].includes(kind) && order.has(conn.from)){
                relevantSlots.add(index);
                relevant.push({conn, index});
            }
        });
        if(relevant.length){
            relevant.sort((a, b) => (order.get(a.conn.from) - order.get(b.conn.from)) || (a.index - b.index));
            let cursor = 0;
            canvas.connections = canvas.connections.map((conn, index) => relevantSlots.has(index) ? relevant[cursor++].conn : conn);
        }
    }
    return true;
}
function reorderInputThumb(currentNode, items, from, to, placement='before'){
    // items are already sourced from inputImagesFor → multiple source nodes possible.
    // Reorder within a source group's images first; separate input nodes use the
    // current node's input order, with a visual-position swap as a final fallback.
    if(from < 0 || to < 0 || from >= items.length || to >= items.length) return;
    // 强制让缩略图条在重排后重建（绕过 renderInputThumbsRow 的“无变化跳过”缓存），否则顺序看起来没变。
    if(inputThumbsRow) delete inputThumbsRow.dataset.thumbsSig;
    const fromImg = items[from];
    const toImg = items[to];
    if(!fromImg || !toImg || fromImg.agentRefEdgeId || toImg.agentRefEdgeId) return;
    if(fromImg.nodeId === toImg.nodeId){
        const src = canvasState.nodes.find(n => n.id === fromImg.nodeId);
        if(!src) return;
        pushUndo();
        const fi = Number(fromImg.imageIndex);
        const ti = Number(toImg.imageIndex);
        if(Number.isFinite(fi) && Number.isFinite(ti) && (src.images || [])[fi]){
            const arr = src.images;
            let insertAt = Math.max(0, Math.min(arr.length, ti + (placement === 'after' ? 1 : 0)));
            const item = arr.splice(fi, 1)[0];
            if(fi < insertAt) insertAt -= 1;
            arr.splice(Math.max(0, Math.min(arr.length, insertAt)), 0, item);
        }
        render();
        scheduleSave();
        return;
    }
    // 分组：缩略图来自各成员节点，跨成员拖动应改变 group.items 的成员顺序（= 图1234 的编号顺序），
    // 而不是去交换节点的画布位置（那只改了图层上下层级）。
    if(isSmartGroupNode(currentNode) && Array.isArray(currentNode.items)
        && fromImg.nodeId !== toImg.nodeId
        && currentNode.items.includes(fromImg.nodeId) && currentNode.items.includes(toImg.nodeId)){
        const next = movedBeforeAfterIds(currentNode.items.slice(), fromImg.nodeId, toImg.nodeId, placement);
        if(!sameOrderedIds(currentNode.items, next)){
            pushUndo();
            currentNode.items = next;
            if(inputThumbsRow) delete inputThumbsRow.dataset.thumbsSig;
            render();
            scheduleSave();
        }
        return;
    }
    const canReorderSources = currentNode && fromImg.nodeId && toImg.nodeId;
    const a = canvasState.nodes.find(n => n.id === fromImg.nodeId);
    const b = canvasState.nodes.find(n => n.id === toImg.nodeId);
    if(!canReorderSources || !a || !b) return;
    pushUndo();
    if(reorderInputSourceNodes(currentNode, fromImg.nodeId, toImg.nodeId, placement)){
        render();
        scheduleSave();
        return;
    }
    // Cross-node fallback: swap X positions of source nodes
    const ax = a.x, ay = a.y;
    a.x = b.x; a.y = b.y;
    b.x = ax; b.y = ay;
    render();
    scheduleSave();
}
function isSupportedUploadFile(file){
    const type = String(file?.type || '').toLowerCase();
    const name = String(file?.name || '').toLowerCase();
    return /^image\/(png|jpe?g|webp|gif|\*)$/.test(type) || type.startsWith('video/') || type.startsWith('audio/')
        || /\.(png|jpe?g|webp|gif|mp4|webm|mov|m4v|flv|mp3|wav|m4a|aac|ogg|flac)$/.test(name);
}
function dataTransferItemEntry(item){
    try { return item?.webkitGetAsEntry?.() || null; } catch { return null; }
}
async function filesFromEntry(entry){
    if(!entry) return [];
    if(entry.isFile){
        return new Promise(resolve => entry.file(file => resolve(file ? [file] : []), () => resolve([])));
    }
    if(!entry.isDirectory) return [];
    const reader = entry.createReader();
    const children = [];
    while(true){
        const batch = await new Promise(resolve => reader.readEntries(resolve, () => resolve([])));
        if(!batch.length) break;
        children.push(...batch);
    }
    const nested = await Promise.all(children.map(filesFromEntry));
    return nested.flat();
}
async function uploadFilesFromDataTransfer(dataTransfer){
    const items = [...(dataTransfer?.items || [])];
    const entries = items.map(dataTransferItemEntry).filter(Boolean);
    const raw = entries.length
        ? (await Promise.all(entries.map(filesFromEntry))).flat()
        : [...(dataTransfer?.files || [])];
    return raw;
}
function uploadTitleForItems(items, fallback='Upload'){
    const list = [...(items || [])];
    if(!list.length) return fallback;
    const kinds = new Set(list.map(item => item instanceof File ? mediaKindForFile(item) : mediaKindForItem(item)));
    if(kinds.size > 1) return list.length > 1 ? 'Media' : fallback;
    if(kinds.has('video')) return list.length > 1 ? 'Videos' : 'Video';
    if(kinds.has('audio')) return 'Audio';
    return list.length > 1 ? 'Group' : 'Image';
}
const SMART_IMAGE_DROP_EXT_RE = /\.(png|jpe?g|webp|gif)$/i;
const SMART_IMAGE_DROP_TEXT_TYPES = [
    'text/uri-list',
    'text/plain',
    'text/html',
    'DownloadURL',
    'text/x-moz-url',
    'text/x-file-url',
    'public.file-url',
    'public.url',
    'UniformResourceLocator',
    'FileName',
    'FileNameW'
];
const SMART_IMAGE_DROP_TYPE_HINT_RE = /^(?:files?|image\/.+|text\/(?:uri-list|html|plain|x-moz-url|x-file-url)|downloadurl|public\.(?:file-url|url)|uniformresourcelocator|filenamew?)$|application\/x-qt-(?:windows-mime|image)|application\/x-moz-file|com\.eagle/i;
function smartImageFilesFromDataTransfer(dataTransfer){
    return [...(dataTransfer?.files || [])];
}
async function smartResponseErrorMessage(response, fallback=tr('chat.requestFailed')){
    try {
        const data = await response.clone().json();
        const detail = data.detail ?? data.error ?? data.message;
        if(typeof detail === 'string') return detail || fallback;
        if(Array.isArray(detail)) return detail.map(item => item?.msg || item?.message || String(item)).join('\n') || fallback;
    } catch(_) { /* #348: 错误体非 JSON——落到下方 text 解析（渐进回退设计） */ }
    try {
        const text = await response.text();
        if(text) return text;
    } catch(_) { /* #348: text 也取不到——返回 fallback 文案（渐进回退设计） */ }
    return fallback;
}
function smartDropDataTypes(dataTransfer){
    return [...(dataTransfer?.types || [])].map(type => String(type || ''));
}
function readSmartDropData(dataTransfer, type){
    try { return dataTransfer?.getData?.(type) || ''; } catch(_) { return ''; }
}
function decodeSmartDropText(value){
    const text = String(value || '').trim();
    if(!text) return '';
    try { return decodeURIComponent(text); } catch(_) { return text; }
}
function smartDropTextFragments(value){
    const text = String(value || '').trim();
    if(!text) return [];
    const fragments = [];
    if(/<img|<a\s/i.test(text)){
        const doc = new DOMParser().parseFromString(text, 'text/html');
        doc.querySelectorAll('img[src],a[href]').forEach(el => fragments.push(el.getAttribute('src') || el.getAttribute('href') || ''));
    }
    text.split(/\r?\n/).forEach(line => {
        const item = line.trim();
        if(item) fragments.push(item);
    });
    const downloadUrl = text.match(/^image\/[^\s:]+:(.+)$/i);
    if(downloadUrl) fragments.push(downloadUrl[1]);
    return fragments;
}
function uniqueSmartDropValues(values){
    const seen = new Set();
    return values.filter(value => {
        const key = String(value || '').trim();
        if(!key || seen.has(key)) return false;
        seen.add(key);
        return true;
    });
}
function smartDropTextCandidates(dataTransfer){
    if(!dataTransfer) return [];
    const types = uniqueSmartDropValues([...SMART_IMAGE_DROP_TEXT_TYPES, ...smartDropDataTypes(dataTransfer)]);
    const values = types.map(type => readSmartDropData(dataTransfer, type)).filter(Boolean);
    return uniqueSmartDropValues(values.flatMap(smartDropTextFragments).map(decodeSmartDropText))
        .filter(s => s && !s.startsWith('#'));
}
function isRemoteSmartImageDropValue(value){
    const text = String(value || '').trim();
    return /^https?:\/\/.+/i.test(text) || /^data:image\//i.test(text) || /^blob:/i.test(text);
}
function isLocalSmartImageDropValue(value){
    const text = String(value || '').trim();
    if(!text) return false;
    let path = text;
    if(/^file:/i.test(path)){
        try {
            const url = new URL(path);
            if(url.protocol !== 'file:') return false;
            path = decodeURIComponent(url.pathname || path);
        } catch(_) {
            return false;
        }
    }
    if(/^\/[a-zA-Z]:[\\/]/.test(path)) path = path.slice(1);
    const clean = path.split(/[?#]/, 1)[0];
    const isWindowsPath = /^[a-zA-Z]:[\\/]/.test(clean);
    const isPosixPath = clean.startsWith('/');
    return (isWindowsPath || isPosixPath) && SMART_IMAGE_DROP_EXT_RE.test(clean);
}
function smartLocalImagePathsFromDataTransfer(dataTransfer){
    return uniqueSmartDropValues(smartDropTextCandidates(dataTransfer).filter(isLocalSmartImageDropValue));
}
function smartImageNameFromUrl(url){
    try {
        const clean = String(url || '').split('?', 1)[0].split('#', 1)[0];
        return decodeURIComponent(clean.split('/').pop() || 'image');
    } catch(_) {
        return 'image';
    }
}
function smartImageDropPayload(dataTransfer){
    const files = smartImageFilesFromDataTransfer(dataTransfer);
    if(files.length) return {type:'files', files};
    const localPaths = smartLocalImagePathsFromDataTransfer(dataTransfer);
    if(localPaths.length) return {type:'localPaths', localPaths};
    const url = smartDropTextCandidates(dataTransfer).find(isRemoteSmartImageDropValue) || '';
    if(url) return {type:'url', url};
    return {type:'none'};
}
async function resolveSmartImageDropPayload(dataTransfer){
    const payload = smartImageDropPayload(dataTransfer);
    if(payload.type !== 'none') return payload;
    const files = await uploadFilesFromDataTransfer(dataTransfer);
    return files.length ? {type:'files', files} : payload;
}
function hasSmartImageDropData(dataTransfer){
    if(!dataTransfer) return false;
    if(smartImageFilesFromDataTransfer(dataTransfer).length) return true;
    const types = smartDropDataTypes(dataTransfer);
    if(types.some(type => SMART_IMAGE_DROP_TYPE_HINT_RE.test(type.toLowerCase()))) return true;
    return smartImageDropPayload(dataTransfer).type !== 'none';
}
function hasSmartAssetDrag(dataTransfer){
    return smartDropDataTypes(dataTransfer).includes('application/x-smart-asset');
}
function hasSmartInputThumbDrag(dataTransfer){
    return smartDropDataTypes(dataTransfer).includes('application/x-smart-input-thumb');
}
function setSmartDropCopyEffect(e, includeAsset=false){
    e.preventDefault();
    if(hasSmartInputThumbDrag(e.dataTransfer)) return;
    if(hasSmartImageDropData(e.dataTransfer) || (includeAsset && hasSmartAssetDrag(e.dataTransfer))){
        e.dataTransfer.dropEffect = 'copy';
    }
}
async function uploadFiles(files){
    const supported = [], rejected = [];
    for(const file of files || []){
        if(isSupportedUploadFile(file)) supported.push(file);
        else rejected.push({name:file.name, code:'unsupported'});
    }
    const selected = supported.slice(0, SMART_UPLOAD_MAX);
    const overflow = supported.length - selected.length;
    const report = () => {
        const reasons = {empty:'Empty', oversize:'Oversize', unsupported:'Unsupported', invalid:'Invalid'};
        const summary = rejected.slice(0, 3).map(({name, code, message}) => `${name || tr('smart.createImportNode')}：${Object.hasOwn(reasons, code)
            ? tr(`smart.uploadRejected${reasons[code]}`) : message || tr('smart.toastUploadFail')}`);
        if(rejected.length > 3) summary.push(tr('smart.uploadRejectedMore').replace('{count}', String(rejected.length - 3)));
        if(overflow) summary.push(tr('smart.uploadRejectedOverflow').replace('{count}', String(overflow)));
        if(summary.length) toast(summary.join('；'));
    };
    try {
        if(!selected.length) return [];
        const form = new FormData();
        form.append('canvas_media', 'true');
        selected.forEach(file => form.append('files', file, file.name || 'media'));
        const response = await fetch('/api/ai/upload', {method:'POST', body:form});
        if(!response.ok) throw new Error(await responseErrorMessage(response, tr('smart.toastUploadFail')));
        const data = await response.json();
        rejected.push(...(data.errors || []));
        return data.files || [];
    } finally { report(); }
}
function appendImagesToSmartNode(uploaded, targetId='', opts={}){
    const images = [...(uploaded || [])].filter(file => file?.url);
    if(!images.length) return null;
    if(targetId && !canvasState.nodes.some(node => node.id === targetId)){
        toast('目标节点已移除，未添加上传内容。');
        return null;
    }
    const targetGroup = canvasState.nodes.find(n => n.id === targetId && isSmartGroupNode(n));
    let node = targetGroup ? null : (canvasState.nodes.find(n => n.id === targetId) || selectedNode());
    if(node && !isSmartImageNode(node)) node = null;
    if(opts.forceNew) node = null;
    if(!opts.skipUndo) pushUndo();
    const targetIds = [targetGroup, node].filter(Boolean).map(target => target.id);
    const action = beginSmartNodeInputEdit([...new Map([...smartHumanRelatedTargets(targetIds), ...smartHumanGeometryTargets(targetIds)].map(target => [target.id,target])).values()], ['images','title','scale','items','x','y']);
    if(!node){
        const groupRect = targetGroup ? nodeRect(targetGroup) : null;
        const center = opts.point || (groupRect ? {x:groupRect.x + groupRect.width / 2, y:groupRect.y + groupRect.height / 2} : viewportCenter());
        undoSuppressed = true;
        node = createImageNodeAt(center, []);
        undoSuppressed = false;
    }
    const previousCount = (node.images || []).length;
    const preserveSize = Boolean(layoutFrameContainingNode(node.id));
    node.images = [...(node.images || []), ...images.map(file => ({...file, kind:file.kind || mediaKindForItem(file)}))];
    if(node.images.length > 1){
        node.title = uploadTitleForItems(node.images, 'Group');
        if(previousCount <= 1 && (!Number.isFinite(Number(node.scale)) || Number(node.scale) === MEDIA_NODE_DEFAULT_SCALE || Number(node.scale) === MEDIA_GROUP_PREVIOUS_DEFAULT_SCALE)){
            node.scale = MEDIA_GROUP_DEFAULT_SCALE;
        }
    } else if(node.images.length === 1){
        node.title = uploadTitleForItems(node.images, node.title || 'Image');
    }
    if(!preserveSize){ delete node.w; delete node.h; }
    if(targetGroup && !isSmartLayoutFrame(targetGroup)) addNodeToSmartGroup(targetGroup, node);
    finishSmartNodeHumanEdit(action);
    canvasState.selectedId = node.id;
    render();
    scheduleSave();
    return node;
}
async function handleFiles(files, targetId='', opts={}){
    try {
        const fileList = [...(files || [])];
        if(!fileList.length) return;
        const projectId = smartProjectId();
        const selected = selectedNode();
        const destinationId = targetId || (!opts.forceNew && selected ? selected.id : '');
        const uploaded = await uploadFiles(fileList);
        if(smartProjectId() !== projectId){ toast('项目已切换，未添加上传内容。'); return; }
        if(!uploaded.length) return;
        appendImagesToSmartNode(uploaded, destinationId, opts);
    } catch(e) { toast(e.message || tr('smart.toastUploadFail')); }
}
async function importSmartLocalImages(paths){
    if(!paths?.length) return [];
    const response = await fetch('/api/ai/import-local-image', {
        method:'POST',
        headers:{'Content-Type':'application/json'},
        body:JSON.stringify({paths:(paths || []).slice(0, SMART_UPLOAD_MAX)})
    });
    if(!response.ok) throw new Error(await smartResponseErrorMessage(response, tr('smart.toastUploadFail')));
    const data = await response.json();
    return data.files || [];
}
async function handleSmartImageDropPayload(payload, targetId='', opts={}){
    try {
        if(payload.type === 'files') await handleFiles(payload.files, targetId, opts);
        else if(payload.type === 'localPaths') {
            const projectId = smartProjectId();
            const selected = selectedNode();
            const destinationId = targetId || (!opts.forceNew && selected ? selected.id : '');
            const uploaded = await importSmartLocalImages(payload.localPaths);
            if(smartProjectId() !== projectId){ toast('项目已切换，未添加上传内容。'); return; }
            appendImagesToSmartNode(uploaded, destinationId, opts);
        } else if(payload.type === 'url') {
            appendImagesToSmartNode([{url:payload.url, name:smartImageNameFromUrl(payload.url), kind:'image'}], targetId, opts);
        }
    } catch(e) {
        toast(e.message || tr('smart.toastUploadFail'));
    }
}
function sizeForRun(sourceSettings=settings){
    const fallbackResolution = sourceSettings.engine === 'api' && isGptImageAutoSizeModel(sourceSettings.model)
        ? defaultSmartApiResolution(sourceSettings.model)
        : '1k';
    return apiImageSize(sourceSettings.ratio || 'square', sourceSettings.resolution || fallbackResolution, sourceSettings.customRatio || '', sourceSettings.customSize || '') || '1024x1024';
}
async function flushProjectCanvasBeforeGeneration(){
    if(canvas?.format !== 'firefly-canvas-v1') return true;
    // A user action can arrive while the request is in flight. Retry a small
    // number of times so those late durable mutations are not left behind.
    const saved = await saveProjectCanvasUntilSettled();
    if(saved !== true && !smartCanvasPendingState().mediaFailures?.size) setProjectSaveState('error', tr('smart.projectSaveFailed'));
    return saved;
}
function flushImportantProjectMutation(){
    if(canvas?.format !== 'firefly-canvas-v1') return;
    void flushProjectCanvasBeforeGeneration().then(saved => {
        if(saved !== true && !smartCanvasPendingState().mediaFailures?.size) setProjectSaveState('error', tr('smart.projectSaveFailed'));
    }).catch(() => {
        setProjectSaveState('error', tr('smart.projectSaveFailed'));
    });
}
async function acceptProjectGenerationRegistration(taskResult){
    const revision = Number(taskResult?.projectRevision || 0);
    if(canvas?.format !== 'firefly-canvas-v1' || !revision) return false;
    canvas.revision = Math.max(Number(canvas.revision || 0), revision);
    const registeredNode = taskResult.registeredNode;
    if(!registeredNode?.id || !persistedCoreSnapshot?.nodes) return false;
    const currentNode = canvasState.nodes.find(item => item.id === registeredNode.id);
    if(currentNode){
        const localTasks = smartPendingTasks(currentNode);
        const currentTaskIds = new Set((taskResult.taskIds || []).filter(Boolean));
        const pendingHistoryId = String(taskResult.pendingHistoryId || '');
        const preserved = {
            pendingHistoryId:currentNode._pendingHistoryId,
            generationBatchApplied:currentNode._generationBatchApplied,
            runStartedAt:currentNode.runStartedAt
        };
        Object.assign(currentNode, hydrateProjectMediaReferences(registeredNode));
        const mergedTasks = smartPendingTasks(registeredNode).map(task => {
            const local = localTasks.find(item => item.taskId && item.taskId === task.taskId)
                || (currentTaskIds.has(task.taskId) ? localTasks.find(item => !item.taskId && String(item.pendingHistoryId || '') === pendingHistoryId) : null);
            return {
                ...task,
                ...(local || {}),
                taskId:task.taskId,
                pendingHistoryId:String(local?.pendingHistoryId || (currentTaskIds.has(task.taskId) ? pendingHistoryId : '') || '')
            };
        });
        currentNode.pendingTasks = mergedTasks;
        currentNode.pending = Math.max(mergedTasks.length, mergedTasks.reduce((total, task) => total + Math.max(1, Number(task.count || 1)), 0));
        if(preserved.pendingHistoryId) currentNode._pendingHistoryId = preserved.pendingHistoryId;
        if(preserved.generationBatchApplied !== undefined) currentNode._generationBatchApplied = preserved.generationBatchApplied;
        if(preserved.runStartedAt) currentNode.runStartedAt = preserved.runStartedAt;
    }
    persistedCoreSnapshot.nodes[String(registeredNode.id)] = JSON.stringify(registeredNode);
    setProjectSaveState('saved', tr('smart.projectSaved'));
    return true;
}
async function pollGenerationTaskResultForNode(node, taskResult, taskKind='image'){
    const taskIds = Array.isArray(taskResult?.taskIds) ? taskResult.taskIds.filter(Boolean) : [];
    if(!taskIds.length) return [];
    const projectRegistered = canvas?.format === 'firefly-canvas-v1' && Number(taskResult?.projectRevision || 0) > 0;
    if(projectRegistered){
        const registeredTasks = taskIds.map(taskId => ({
            taskId,
            kind:taskKind,
            count:taskResult.count || 1,
            providerId:taskResult.providerId,
            providerName:taskResult?.route?.provider_name || '',
            model:taskResult.model,
            prompt:node.runPrompt || node.promptDraftText || '',
            createdAt:Date.now(),
            idempotencyKey:taskResult.idempotencyKey || ''
        }));
        node.pendingTasks = mergeSmartPendingTaskLists(smartPendingTasks(node), registeredTasks);
        ensureSmartPendingHistoryLogs(node, registeredTasks, {
            kind:taskKind,
            providerId:taskResult?.providerId || '',
            providerName:taskResult?.route?.provider_name || '',
            model:taskResult?.model || '',
            prompt:node.runPrompt || node.promptDraftText || ''
        });
        node.pending = Math.max(node.pendingTasks.length, node.pendingTasks.reduce((total, task) => total + Math.max(1, Number(task.count || 1)), 0));
        node.running = false;
        render();
    }
    await acceptProjectGenerationRegistration(taskResult);
    try {
        return await Promise.all(taskIds.map(taskId => pollSmartCanvasTask(taskId)));
    } finally {
        if(projectRegistered){
            const completed = new Set(taskIds);
            const currentNode = canvasState.nodes.find(item => String(item.id || '') === String(node.id || '')) || node;
            currentNode.pendingTasks = smartPendingTasks(currentNode).filter(task => !completed.has(task.taskId));
            currentNode.pending = currentNode.pendingTasks.reduce((total, task) => total + Math.max(1, Number(task.count || 1)), 0);
            if(!currentNode.pendingTasks.length) delete currentNode.pendingTasks;
            currentNode.running = false;
            render();
        }
    }
}
function pendingBoxSize(count, options={}){
    const c = Math.max(1, Number(count) || 1);
    const node = options.node || options.sourceNode;
    const aspect = resolveImageAspect(node);
    
    if(c <= 1){
        const layout = getSingleImageLayoutSize(aspect);
        return {w:layout.boxW, h:layout.boxH};
    }
    
    // 独立生成节点无 summary；与 imageLayout 共用外框尺寸，供新节点避让落位。
    const grid = getBatchThumbGridSize(c);
    return {w:grid.gridW + BATCH_NODE_PAD_H, h:grid.gridH + BATCH_NODE_PAD_V + BATCH_STATUSBAR_H};
}
function mentionTokenHtml(img){
    if(!img?.url) return '';
    const kind = mediaKindForItem(img);
    const name = img.alias || img.name || (kind === 'audio' ? '音频' : kind === 'video' ? '视频' : '图片');
    const media = mentionTokenMediaHtml(img, kind);
    const assetUris = escapeHtml(JSON.stringify(img.asset_uris || {}) || '{}');
    return `<span class="mention-image-token" contenteditable="false" data-url="${escapeHtml(img.url)}" data-kind="${escapeHtml(kind)}" data-name="${escapeHtml(name)}" data-node-id="${escapeHtml(img.nodeId || '')}" data-image-index="${escapeHtml(img.imageIndex ?? '')}" data-asset-uris="${assetUris}">${media}<span>${escapeHtml(name)}</span></span>`;
}
function mentionTokenMediaHtml(img, kind=mediaKindForItem(img)){
    if(kind === 'audio'){
        return `<div class="mention-audio-thumb"><svg class="ico" aria-hidden="true"><use href="#i-file-audio"/></svg></div>`;
    }
    if(kind === 'video'){
        return smartVideoPreviewHtml(img, 256, 'alt=""');
    }
    return smartPreviewImgHtml(img, 256, 'alt=""');
}
function mentionOptionMediaHtml(img){
    const kind = mediaKindForItem(img);
    if(kind === 'audio'){
        return `<div class="media-thumb audio-thumb mention-option-audio"><svg class="ico" aria-hidden="true"><use href="#i-file-audio"/></svg><span>${escapeHtml(img.alias || img.name || 'Audio')}</span></div>`;
    }
    return kind === 'video' ? smartVideoPreviewHtml(img, 256, 'alt=""') : smartPreviewImgHtml(img, 256, 'alt=""');
}
function promptHtmlWithMentionTokens(text, refs=[]){
    const value = String(text || '');
    const items = (refs || []).filter(ref => ref?.url && ref?.name).sort((a, b) => String(b.name || '').length - String(a.name || '').length);
    if(!value || !items.length || !value.includes('@')) return '';
    let html = '';
    let index = 0;
    while(index < value.length){
        if(value[index] === '@'){
            const hit = items.find(ref => value.slice(index + 1, index + 1 + String(ref.name || '').length) === String(ref.name || ''));
            if(hit){
                html += mentionTokenHtml(hit);
                index += 1 + String(hit.name || '').length;
                continue;
            }
        }
        html += escapeHtml(value[index]);
        index += 1;
    }
    return html;
}
function snapshotRunMeta(prompt, sourceId, displayPrompt='', refs=[]){
    return {
        prompt,
        displayPrompt:displayPrompt || promptPlainText() || prompt,
        promptHtml: promptInput ? promptInput.innerHTML : '',
        promptText: promptPlainText(),
        promptRefs:(refs || []).map(ref => ({asset_id:ref.asset_id || '', url:ref.url || '', name:ref.name || '', nodeId:ref.nodeId || '', imageIndex:ref.imageIndex ?? ''})).filter(ref => ref.url),
        inputRefs:(refs || []).map(ref => ({asset_id:ref.asset_id || '', url:ref.url || '', name:ref.name || '', nodeId:ref.nodeId || '', imageIndex:ref.imageIndex ?? '', kind:ref.kind || ''})).filter(ref => ref.url),
        sourceNodeId:sourceId,
        settings:JSON.parse(JSON.stringify(settings)),
        createdAt:Date.now()
    };
}
function attachRunMeta(targetNode, meta){
    if(!targetNode || !meta) return;
    targetNode.runPrompt = meta.displayPrompt || meta.promptText || meta.prompt;
    targetNode.runModelPrompt = meta.prompt;
    targetNode.runPromptRefs = meta.promptRefs || [];
    targetNode.runInputRefs = (meta.inputRefs || meta.promptRefs || []).map(ref => ({
        asset_id:ref.asset_id || '',
        url:ref.url || '',
        name:ref.name || '',
        nodeId:ref.nodeId || '',
        imageIndex:ref.imageIndex ?? '',
        kind:ref.kind || ''
    })).filter(ref => ref.url);
    targetNode.runSettings = meta.settings;
    if(meta.sourceNodeId) targetNode.sourceNodeId = meta.sourceNodeId;
    else delete targetNode.sourceNodeId;
    targetNode.runAt = meta.createdAt;
    // 保存可编辑的 @-提及表单到草稿字段，方便点输出节点时还原原始可编辑形式
    if(meta.promptHtml != null){
        const htmlHasToken = String(meta.promptHtml || '').includes('mention-image-token');
        const rebuiltHtml = htmlHasToken ? '' : promptHtmlWithMentionTokens(meta.displayPrompt || meta.promptText || '', meta.promptRefs || []);
        targetNode.promptDraftHtml = htmlHasToken ? meta.promptHtml : (rebuiltHtml || meta.promptHtml);
        targetNode.promptDraftText = meta.promptText || '';
    }
    targetNode.images = (targetNode.images || []).map(img => stripImageGenerationMeta(img));
}
function stripRunInputMeta(meta){
    if(!meta) return meta;
    const cleanPrompt = meta.promptText || meta.displayPrompt || meta.prompt || '';
    return {
        ...meta,
        promptHtml:escapeHtml(cleanPrompt),
        promptText:cleanPrompt,
        promptRefs:[],
        inputRefs:meta.inputRefs || meta.promptRefs || [],
        sourceNodeId:''
    };
}
function stripImageGenerationMeta(img){
    if(!img) return img;
    delete img.runPrompt;
    delete img.runModelPrompt;
    delete img.runSettings;
    delete img.sourceNodeId;
    delete img.runAt;
    delete img.promptDraftHtml;
    delete img.promptDraftText;
    return img;
}
function upstreamNodesForKinds(node, kinds=['input']){
    if(!node) return [];
    const allowed = new Set(kinds);
    const ids = new Set();
    const managedSources = new Set();
    (canvas?.connections || []).forEach(conn => {
        if(conn.to !== node.id || !allowed.has(conn.kind || 'flow')) return;
        if(isManagedAgentReference(conn)) managedSources.add(conn.from);
        else ids.add(conn.from);
    });
    if(!canvasUsesConnections && allowed.has('input')){
        (node.inputNodeIds || []).forEach(id => { if(!managedSources.has(id)) ids.add(id); });
    }
    return [...ids].map(id => canvasState.nodes.find(n => n.id === id)).filter(Boolean);
}
function inputNodesFor(node){
    return upstreamNodesForKinds(node, ['input']);
}
function workflowInputNodesFor(node){
    return upstreamNodesForKinds(node, ['input', 'flow']);
}
function clearDetachedRunInputRefs(node){
    if(!node) return;
    const hasUpstream = Boolean((canvas?.connections || []).some(conn => conn.to === node.id && ['input','flow'].includes(conn.kind || 'flow')));
    if(hasUpstream || (!canvasUsesConnections && Array.isArray(node.inputNodeIds) && node.inputNodeIds.some(id => canvasState.nodes.some(n => n.id === id)))) return;
    delete node.runInputRefs;
    delete node.runPromptRefs;
    delete node.sourceNodeId;
}
function cleanupDetachedRunInputRefs(){
    if(!canvasUsesConnections) return false;
    let changed = false;
    canvasState.nodes.forEach(node => {
        const hadRefs = Array.isArray(node?.runInputRefs) && node.runInputRefs.length;
        const hadPromptRefs = Array.isArray(node?.runPromptRefs) && node.runPromptRefs.length;
        const hadSource = Boolean(node?.sourceNodeId);
        clearDetachedRunInputRefs(node);
        if(hadRefs !== (Array.isArray(node?.runInputRefs) && node.runInputRefs.length)
            || hadPromptRefs !== (Array.isArray(node?.runPromptRefs) && node.runPromptRefs.length)
            || hadSource !== Boolean(node?.sourceNodeId)){
            changed = true;
        }
    });
    return changed;
}
function imagesForNode(node){
    if(isSmartGroupNode(node)){
        return smartGroupImageRefs(node).map((ref, index) => ({
            ...ref.item,
            nodeId:ref.nodeId,
            imageIndex:ref.index,
            groupNodeId:node.id,
            groupImageIndex:index
        }));
    }
    return (node?.images || []).map((img, index) => ({...imageForDisplay(img), nodeId:node.id, imageIndex:index}));
}
function isSelfReferenceForNode(node, img){
    return Boolean(node?.id && img?.nodeId === node.id);
}
function splitSmartPromptItems(text){
    const trimmed = String(text || '').trim();
    if(!trimmed) return [];
    const numbered = trimmed.split(/\s*(?:^|\s)\d+\s*[.、)）．]\s+/).map(s => s.trim()).filter(Boolean);
    if(numbered.length >= 2) return numbered;
    const lines = trimmed.split(/\r?\n+/).map(s => s.trim()).filter(Boolean);
    return lines.length >= 2 ? lines : [trimmed];
}
function smartLoopPromptFieldValues(node){
    const fields = Array.isArray(node?.variablePrompts)
        ? node.variablePrompts.map(text => String(text || '').trim())
        : [];
    if(fields.length) return fields;
    return splitSmartPromptItems(node?.variablePrompt || '');
}
function smartLoopActivePromptFieldValues(node){
    return smartLoopPromptFieldValues(node).filter(Boolean);
}
function smartLoopDefaultPromptText(){
    return tr('smart.loopDefaultPrompt') || '现在生成第《计数》张卖点图片';
}
function isSmartLoopDefaultPrompt(text){
    const value = String(text || '').trim();
    if(!value) return false;
    return value === smartLoopDefaultPromptText()
        || value === '现在生成第《计数》张卖点图片'
        || value === 'Generate selling-point image 《计数》';
}
function setSmartLoopPromptFieldValues(node, values, {human=false}={}){
    if(!node || node.type !== NODE_TYPE_LOOP) return;
    const action = human ? beginSmartNodeHumanEdit([node], ['variablePrompts', 'variablePrompt'], true) : null;
    const fields = (values || []).map(text => String(text || '').trim());
    node.variablePrompts = fields.length ? fields : [''];
    node.variablePrompt = fields.filter(Boolean).join('\n');
    if(action) finishSmartNodeHumanEdit(action);
}
function smartLoopSelectedLocalPrompt(node, ctx=smartLoopContext){
    const values = smartLoopActivePromptFieldValues(node);
    if(!values.length) return '';
    const startBase = Math.max(1, Number(node?.loopStart) || 1);
    const index = Math.max(1, Number(ctx?.index || startBase) || startBase);
    return values[(index - 1) % values.length] || '';
}
function smartLoopUpstreamPromptPreviewHeight(node){
    return smartLoopInputPromptItems(node).length ? 78 : 0;
}
const smartLoopPromptVisiting = new Set();
function smartLoopInputPromptItems(node){
    if(!node?.showPrompt || smartLoopPromptVisiting.has(node.id)) return [];
    smartLoopPromptVisiting.add(node.id);
    try {
        return inputNodesFor(node)
            .flatMap(input => promptTextItemsForNode(input))
            .map(text => String(text || '').trim())
            .filter(Boolean);
    } finally {
        smartLoopPromptVisiting.delete(node.id);
    }
}
function smartLoopSelectedInputPrompt(node, ctx=smartLoopContext){
    const items = smartLoopInputPromptItems(node);
    if(!items.length) return '';
    const startBase = Math.max(1, Number(node?.loopStart) || 1);
    const index = Math.max(1, Number(ctx?.index || startBase) || startBase);
    return items[(index - 1) % items.length] || '';
}
function smartLoopPrompt(node, ctx=smartLoopContext){
    if(!node?.showPrompt) return '';
    const count = smartLoopCount(node);
    const startBase = Math.max(1, Number(node.loopStart) || 1);
    const index = Math.max(1, Number(ctx?.index || startBase) || startBase);
    const total = Math.max(1, Number(ctx?.total || count) || count);
    const selected = smartLoopSelectedInputPrompt(node, ctx);
    const localPrompt = smartLoopSelectedLocalPrompt(node, ctx);
    const effectiveLocalPrompt = selected && isSmartLoopDefaultPrompt(localPrompt) ? '' : localPrompt;
    const combined = [selected, effectiveLocalPrompt].map(text => String(text || '').trim()).filter(Boolean).join('\n\n');
    return String(combined || '')
        .replaceAll('《计数》', String(index))
        .replaceAll('[计数]', String(index))
        .replaceAll(`[${tr('canvas.counterToken')}]`, String(index))
        .replaceAll('《总数》', String(total))
        .replaceAll('[总数]', String(total))
        .replaceAll('《进度》', `${index}/${total}`)
        .replaceAll('[进度]', `${index}/${total}`)
        .trim();
}
function smartLoopInputImages(node, ctx=smartLoopContext){
    if(!node?.imageInput) return [];
    const refs = loopReferenceInputs(node, ctx);
    if(!refs.length) return [];
    const startBase = Math.max(1, Number(node.loopStart) || 1);
    const batchSize = Math.max(1, Math.min(100, Number(node.imageBatchSize) || 1));
    const currentIndex = Math.max(1, Number(ctx?.index || startBase) || startBase);
    return refs.slice(Math.max(0, currentIndex - 1), Math.max(0, currentIndex - 1) + batchSize)
        .map((img, i) => ({...img, name:img.name || trf('canvas.loopImageLabel', {n:currentIndex + i})}));
}
function smartLoopPreviewImages(node){
    return node?.imageInput ? loopReferenceInputs(node, {index:Number(node.loopStart) || 1}) : [];
}
function loopReferenceInputs(node, ctx){
    const refs = [...managedAgentReferenceImagesFor(node), ...inputNodesFor(node).flatMap(input => {
        if(input?.type === NODE_TYPE_LOOP) return smartLoopInputImages(input, ctx);
        return imagesForNode(input);
    })];
    return managedAgentReferenceEdgesFor(node).length ? refs.filter(referenceCandidateFilter(true)) : refs.filter(img => img?.url);
}
function outputImagesForNode(node, consume=false, ctx=smartLoopContext){
    if(node?.type === NODE_TYPE_GROUP) return imagesForNode(node).filter(img => img?.url);
    if(node?.type === NODE_TYPE_LOOP) return smartLoopInputImages(node, ctx);
    const roundOutputs = ctx?.roundOutputs;
    if(node?.id && roundOutputs && typeof roundOutputs.get === 'function' && roundOutputs.has(node.id)){
        return (roundOutputs.get(node.id) || []).filter(img => img?.url);
    }
    return imagesForNode(node).filter(img => img?.url);
}
function textForNode(node, ctx=smartLoopContext){
    if(!node) return '';
    if(node.type === NODE_TYPE_PROMPT) return promptNodePromptItems(node).join('\n\n');
    if(node.type === NODE_TYPE_LOOP) return smartLoopPrompt(node, ctx);
    if(node.type === NODE_TYPE_GROUP) return smartGroupMembers(node).map(member => textForNode(member, ctx)).filter(Boolean).join('\n\n');
    return '';
}
function promptInputNodesFor(node){
    const inputs = new Set(inputNodesFor(node));
    // Prompt flow carries text without promoting image flow to default references (#468).
    return workflowInputNodesFor(node).filter(input => input?.type === NODE_TYPE_PROMPT
        || (inputs.has(input) && (input?.type === NODE_TYPE_LOOP || input?.type === NODE_TYPE_GROUP)));
}
function inputPromptTextFor(node, ctx=smartLoopContext){
    const directText = promptInputNodesFor(node).map(input => textForNode(input, ctx)).filter(Boolean);
    const relayText = Array.isArray(ctx?.relayPromptNodeIds)
        ? ctx.relayPromptNodeIds.map(id => canvasState.nodes.find(n => n.id === id)).map(input => textForNode(input, ctx)).filter(Boolean)
        : [];
    const seen = new Set();
    return [...directText, ...relayText].filter(text => {
        const key = String(text || '').trim();
        if(!key || seen.has(key)) return false;
        seen.add(key);
        return true;
    }).join('\n\n');
}
function managedAgentReferenceEdgesFor(node){
    return node ? (canvas?.connections || []).filter(edge => edge?.to === node.id && isManagedAgentReference(edge)) : [];
}
function managedAgentReferenceImagesFor(node){
    const bySource = new Map();
    const seen = new Set();
    return managedAgentReferenceEdgesFor(node)
        .filter(edge => edge.enabled === true && edge.asset_id)
        .sort((a, b) => managedAgentReferenceOrder(a) - managedAgentReferenceOrder(b))
        .flatMap(edge => {
            if(seen.has(edge.asset_id)) return [];
            const source = canvasState.nodes.find(n => n.id === edge.from);
            if(!source) return [];
            if(!bySource.has(source.id)) bySource.set(source.id, imagesForNode(source));
            const item = bySource.get(source.id).find(img => img.asset_id === edge.asset_id)
                || canvasState.projectMediaLibrary?.items?.find(img => img.asset_id === edge.asset_id);
            // The selected asset survives changes in the source's displayed output.
            const url = item?.url || (isProjectCanvasData() ? projectMediaUrl(edge.asset_id) : '');
            if(!url) return [];
            seen.add(edge.asset_id);
            return [{...item, url, asset_id:edge.asset_id, agentRefEdgeId:edge.id, agentRefRole:edge.role || 'general'}];
        });
}
function inputImagesFor(node, consume=false, ctx=smartLoopContext){
    return [...managedAgentReferenceImagesFor(node), ...inputNodesFor(node).flatMap(input => outputImagesForNode(input, consume, ctx))];
}
function workflowInputImagesFor(node, consume=false, ctx=smartLoopContext){
    return [...managedAgentReferenceImagesFor(node), ...workflowInputNodesFor(node).flatMap(input => outputImagesForNode(input, consume, ctx))];
}
function inputRefKey(img){
    if(!img?.url) return '';
    const nodeId = img.nodeId || '';
    const imageIndex = Number.isFinite(Number(img.imageIndex)) ? String(Number(img.imageIndex)) : '';
    if(nodeId && imageIndex !== '') return `${nodeId}|${imageIndex}`;
    return `url|${img.url}`;
}
function blockedInputRefKeys(node){
    return new Set(Array.isArray(node?.blockedInputRefs) ? node.blockedInputRefs.filter(Boolean) : []);
}
function manualReferenceImagesFor(node){
    if(!node || !Array.isArray(node.manualInputRefs)) return [];
    return node.manualInputRefs.filter(img => img?.url).map((img, index) => ({
        ...img,
        kind:img.kind || mediaKindForItem(img),
        name:img.name || `图${index + 1}`,
        imageIndex:Number.isFinite(Number(img.imageIndex)) ? Number(img.imageIndex) : index,
        manualAdded:true
    }));
}
function referenceCandidatesFor(node, consume=false, ctx=smartLoopContext){
    const upstream = smartImageUsesWorkflowInput(node, ctx) ? workflowInputImagesFor(node, consume, ctx) : inputImagesFor(node, consume, ctx);
    return [...upstream.filter(img => img?.url), ...manualReferenceImagesFor(node)];
}
function defaultReferenceImagesFor(node, consume=false, ctx=smartLoopContext){
    return node ? uniqueReferenceImages(referenceCandidatesFor(node, consume, ctx), Boolean(managedAgentReferenceEdgesFor(node).length)) : [];
}
function upstreamLineNodeIds(node){
    if(!node) return [];
    const conns = lineConnectionsFor(node);
    const upstream = [];
    const seen = new Set([node.id]);
    const walk = id => {
        conns.filter(conn => conn.to === id).forEach(conn => {
            if(seen.has(conn.from)) return;
            seen.add(conn.from);
            walk(conn.from);
            upstream.push(conn.from);
        });
    };
    walk(node.id);
    return [...upstream, node.id];
}
function lineImagesFor(node){
    const ids = upstreamLineNodeIds(node);
    return ids.flatMap(id => {
        const source = canvasState.nodes.find(n => n.id === id);
        return imagesForNode(source);
    }).filter(img => img?.url);
}
function collectMentionedImagesFromPrompt(){
    const images = [];
    collectPromptParts().forEach(part => {
        if(part.type === 'image' && part.url) images.push(part);
    });
    return images;
}
function referenceCandidateFilter(managed){
    const urls = new Set();
    const urlsWithoutAsset = new Set();
    const assets = new Set();
    return img => {
        if(!img?.url) return false;
        const asset = managed ? img.asset_id : '';
        const duplicate = asset ? assets.has(asset) || urlsWithoutAsset.has(img.url) : urls.has(img.url);
        urls.add(img.url);
        if(asset) assets.add(asset);
        else if(!duplicate) urlsWithoutAsset.add(img.url);
        return !duplicate;
    };
}
function uniqueReferenceImages(images, managed=false){
    const refs = [];
    const include = referenceCandidateFilter(managed);
    (images || []).forEach((img, index) => {
        if(!include(img)) return;
        if(refs.length >= SMART_REFERENCE_IMAGE_MAX) return;
        refs.push({
            ...img,
            name:img.name || `图${refs.length + 1}`,
            role:img.role || `image_${refs.length + 1}`,
            imageIndex:Number.isFinite(Number(img.imageIndex)) ? Number(img.imageIndex) : index
        });
    });
    return refs;
}
function visibleReferenceImagesFor(node){
    const managed = Boolean(managedAgentReferenceEdgesFor(node).length);
    const base = managed ? referenceCandidatesFor(node) : defaultReferenceImagesFor(node);
    const refs = [...base, ...collectMentionedImagesFromPrompt()];
    const blocked = managed ? blockedInputRefKeys(node) : null;
    return uniqueReferenceImages(blocked ? refs.filter(img => !blocked.has(inputRefKey(img))) : refs, managed);
}
function inputMentionCandidateImages(node){
    const current = node ? [...managedAgentReferenceImagesFor(node), ...lineImagesFor(node), ...manualReferenceImagesFor(node)] : [];
    return current.filter(referenceCandidateFilter(Boolean(managedAgentReferenceEdgesFor(node).length))).map((img, index) => ({
        ...img,
        mentionId:`mention_${index}_${Math.random().toString(36).slice(2, 7)}`,
        alias:img.name || `图片${index + 1}`
    }));
}
// 一个素材可注册到多个平台：收集所有「已通过」的 asset:// 地址，按平台映射。
function assetRegisteredUris(item){
    const regs = (item && item.registrations && typeof item.registrations === 'object') ? item.registrations : {};
    const out = {};
    Object.keys(regs).forEach(platform => {
        const reg = regs[platform];
        if(reg && reg.status === 'Active' && reg.asset_uri) out[platform] = reg.asset_uri;
    });
    return out;
}
function assetMentionCandidateImages(categoryId=''){
    const cats = assetCategories('image');
    const cat = cats.find(c => c.id === categoryId) || assetCategoryForMention();
    if(!cat) return [];
    mentionAssetCategoryId = cat.id;
    const items = (cat.items || []).map(item => ({...item, categoryName:cat.name || '', categoryId:cat.id}));
    const seen = new Set();
    return items.filter(item => {
        if(!item?.url || seen.has(item.url)) return false;
        seen.add(item.url);
        return true;
    }).map((item, index) => ({
        url:item.url,
        asset_id:item.asset_id || '',
        preview_url:item.preview_url || '',
        kind:assetMediaKind(item),
        name:item.name || `资产${index + 1}`,
        alias:item.name || `资产${index + 1}`,
        role:'asset',
        categoryName:item.categoryName || '',
        asset_uris:assetRegisteredUris(item),
        mentionId:`asset_${index}_${Math.random().toString(36).slice(2, 7)}`
    }));
}
function closeMentionPicker(){
    mentionPicker.classList.remove('open');
    mentionPicker.innerHTML = '';
    mentionAnchorEl = null;
    mentionInsertMode = 'token';
    if(selectedNode()) renderInputThumbsRow(selectedNode());
}
function saveMentionRange(){
    const sel = window.getSelection();
    if(sel && sel.rangeCount && promptInput.contains(sel.anchorNode)){
        mentionRange = sel.getRangeAt(0).cloneRange();
    }
}
function textBeforeCaret(){
    const sel = window.getSelection();
    if(!sel || !sel.rangeCount || !promptInput.contains(sel.anchorNode)) return '';
    const range = sel.getRangeAt(0).cloneRange();
    range.selectNodeContents(promptInput);
    range.setEnd(sel.anchorNode, sel.anchorOffset);
    return range.toString();
}
function renderMentionPicker(source){
    const node = selectedNode();
    const inputItems = inputMentionCandidateImages(node);
    const assetLibs = currentAssetSourceLibraries();
    if(!activeAssetLibraryId || !assetLibs.some(lib => lib.id === activeAssetLibraryId)) activeAssetLibraryId = assetLibrary.active_library_id || assetLibs[0]?.id || '';
    const libraryWithMentionAssets = assetLibs.find(lib => (lib.categories || []).some(cat => (cat.type || 'image') === 'image' && (cat.items || []).some(item => item?.url)));
    const assetCats = assetCategories('image');
    const hasInput = inputItems.length > 0;
    const hasAssets = Boolean(libraryWithMentionAssets);
    mentionSource = source || (hasInput ? 'input' : 'asset');
    if(mentionSource === 'asset' && hasAssets && !assetCats.some(cat => (cat.items || []).some(item => item?.url)) && libraryWithMentionAssets){
        activeAssetLibraryId = libraryWithMentionAssets.id;
        activeAssetCategoryId = '';
        mentionAssetCategoryId = '';
    }
    if(mentionSource === 'input' && !hasInput && hasAssets) mentionSource = 'asset';
    if(mentionSource === 'asset' && !hasAssets && hasInput) mentionSource = 'input';
    if(!hasInput && !hasAssets){ closeMentionPicker(); return; }
    const nextAssetCats = assetCategories('image');
    const currentAssetCat = assetCategoryForMention();
    const assetItems = assetMentionCandidateImages(currentAssetCat?.id || '');
    const candidates = (mentionSource === 'asset' ? assetItems : inputItems).slice(0, 36);
    const body = candidates.length ? `<div class="mention-option-grid">${candidates.map((img, i) => `
            <button class="mention-option" type="button" data-mention-index="${i}">
                ${mentionOptionMediaHtml(img)}
                <span>${escapeHtml(img.alias)}</span>
            </button>
        `).join('')}</div>` : `<div class="mention-empty">${escapeHtml(tr('smart.mentionEmpty'))}</div>`;
    const librarySelect = (mentionSource === 'asset' && assetLibs.length)
        ? `<label class="mention-library-row"><span>${escapeHtml(tr('smart.assetLibrary'))}</span><select class="mention-library-select" data-mention-library>${assetLibs.map(lib => `<option value="${escapeHtml(lib.id)}" ${lib.id === activeAssetLibraryId ? 'selected' : ''}>${escapeHtml(lib.name || '全局资源库')}</option>`).join('')}</select></label>`
        : '';
    const folderChips = (mentionSource === 'asset' && nextAssetCats.length)
        ? nextAssetCats.map(cat => {
            const label = cat.name || tr('smart.assetFolder');
            return `<button class="mention-folder-chip ${cat.id === mentionAssetCategoryId ? 'active' : ''}" type="button" data-mention-folder="${escapeHtml(cat.id)}" title="${escapeHtml(label)}">${escapeHtml(label)}</button>`;
          }).join('')
        : '';
    mentionPicker.innerHTML = `
        <div class="mention-picker-shell">
            <div class="mention-source-tabs">
                <button class="mention-source-tab ${mentionSource === 'input' ? 'active' : ''}" type="button" data-mention-source="input" title="${escapeHtml(tr('smart.mentionInput'))}" ${hasInput ? '' : 'disabled'}>
                    <svg class="ico" aria-hidden="true"><use href="#i-node-image"/></svg><span>${escapeHtml(tr('smart.mentionInput'))}</span>
                </button>
                <button class="mention-source-tab ${mentionSource === 'asset' ? 'active' : ''}" type="button" data-mention-source="asset" title="${escapeHtml(tr('smart.mentionAssets'))}" ${hasAssets ? '' : 'disabled'}>
                    <svg class="ico" aria-hidden="true"><use href="#i-library"/></svg><span>${escapeHtml(tr('smart.mentionAssets'))}</span>
                </button>
            </div>
            ${librarySelect}
            <div class="mention-folder-chips ${folderChips ? '' : 'hidden'}">
                ${folderChips}
            </div>
            <div class="mention-content">
                ${body}
            </div>
        </div>
    `;
    mentionPicker._items = candidates;
    bindSmartPreviewImageFallbacks(mentionPicker);
    if(mentionInsertMode === 'manual-ref'){
        placeMentionPickerInComposerCard();
        renderInputThumbsRow(selectedNode());
        mentionAnchorEl = inputThumbsRow?.querySelector('[data-input-add-reference]') || inputThumbsRow;
    } else {
        placeMentionPickerInPromptRow();
    }
    positionMentionPickerAtCaret();
    mentionPicker.classList.add('open');
    mentionPicker.querySelectorAll('[data-mention-source]').forEach(btn => {
        btn.addEventListener('mousedown', e => {
            e.preventDefault(); e.stopPropagation();
            if(btn.disabled) return;
            renderMentionPicker(btn.dataset.mentionSource);
        });
    });
    mentionPicker.querySelectorAll('[data-mention-library]').forEach(select => {
        select.addEventListener('mousedown', e => e.stopPropagation());
        select.addEventListener('change', e => {
            activeAssetLibraryId = e.target.value || '';
            activeAssetCategoryId = '';
            mentionAssetCategoryId = '';
            renderAssetLibrary();
            renderMentionPicker('asset');
        });
    });
    mentionPicker.querySelectorAll('[data-mention-folder]').forEach(btn => {
        btn.addEventListener('mousedown', e => {
            e.preventDefault(); e.stopPropagation();
            mentionAssetCategoryId = btn.dataset.mentionFolder || '';
            renderMentionPicker('asset');
        });
    });
    mentionPicker.querySelectorAll('[data-mention-index]').forEach(btn => {
        btn.addEventListener('mousedown', e => {
            e.preventDefault(); e.stopPropagation();
            const item = mentionPicker._items[Number(btn.dataset.mentionIndex)];
            if(mentionInsertMode === 'manual-ref') addManualReferenceToSelectedNode(item);
            else insertMentionToken(item, {human:true});
        });
    });
    refreshIcons();
}
function showMentionPicker(){
    const node = selectedNode();
    const hasInput = inputMentionCandidateImages(node).length > 0;
    mentionInsertMode = 'token';
    mentionAnchorEl = null;
    placeMentionPickerInPromptRow();
    mentionSource = hasInput ? 'input' : 'asset';
    renderMentionPicker(mentionSource);
}
function promptRangeIsUsable(range){
    const container = range?.commonAncestorContainer;
    return Boolean(container && (container === promptInput || promptInput.contains(container)));
}
function insertInputReferenceMarker(referenceNumber){
    const number = Math.floor(Number(referenceNumber));
    if(!promptInput || !Number.isFinite(number) || number < 1 || promptInput.dataset.promptLocked === '1') return false;
    const marker = `@${number}`;
    const savedPromptRange = promptRangeIsUsable(mentionRange) ? mentionRange.cloneRange() : null;
    promptInput.focus({preventScroll:true});
    const sel = window.getSelection();
    // Clicking a thumbnail may move the live browser selection away from the
    // contenteditable before the click handler runs. Prefer the last caret or
    // selection captured from the prompt itself.
    let range = savedPromptRange
        ? savedPromptRange
        : (sel?.rangeCount ? sel.getRangeAt(0) : null);
    if(!promptRangeIsUsable(range)){
        range = document.createRange();
        range.selectNodeContents(promptInput);
        range.collapse(false);
    }
    range.deleteContents();
    const markerNode = document.createTextNode(marker);
    range.insertNode(markerNode);
    range.setStartAfter(markerNode);
    range.collapse(true);
    sel.removeAllRanges();
    sel.addRange(range);
    mentionRange = range.cloneRange();
    promptInput.dispatchEvent(new Event('input', {bubbles:true}));
    promptInput.focus({preventScroll:true});
    return true;
}
function toggleAssetMentionPickerFromThumbs(){
    if(!selectedNode()) return;
    if(mentionInsertMode === 'manual-ref'){
        closeMentionPicker();
        return;
    }
    mentionInsertMode = 'manual-ref';
    renderInputThumbsRow(selectedNode());
    mentionAnchorEl = inputThumbsRow?.querySelector('[data-input-add-reference]') || inputThumbsRow;
    renderMentionPicker('asset');
}
function addManualReferenceToSelectedNode(img){
    const node = selectedNode();
    if(!node || !img?.url) return;
    const kind = img.kind || mediaKindForItem(img);
    const ref = {
        url:img.url,
        name:img.alias || img.name || (kind === 'audio' ? '音频' : kind === 'video' ? '视频' : '图片'),
        kind,
        nodeId:img.nodeId || '',
        imageIndex:Number.isFinite(Number(img.imageIndex)) ? Number(img.imageIndex) : '',
        asset_uris:img.asset_uris || {},
        manualAdded:true
    };
    if(img.asset_id) ref.asset_id = img.asset_id;
    if(img.preview_url) ref.preview_url = img.preview_url;
    if(img.originalLocalUrl) ref.originalLocalUrl = img.originalLocalUrl;
    const refs = Array.isArray(node.manualInputRefs) ? node.manualInputRefs.slice() : [];
    const key = inputRefKey(ref);
    const exists = refs.some(item => inputRefKey(item) === key || item.url === ref.url);
    if(exists){
        closeMentionPicker();
        return;
    }
    pushUndo();
    refs.push(ref);
    node.manualInputRefs = refs;
    closeMentionPicker();
    renderInputThumbsRow(node);
    scheduleSave();
}
function removeManualReferenceFromSelectedNode(key){
    const node = selectedNode();
    if(!node || !key || !Array.isArray(node.manualInputRefs)) return;
    const refs = node.manualInputRefs.slice();
    const index = refs.findIndex(ref => inputRefKey(ref) === key || ref?.url === key.replace(/^url\|/, ''));
    if(index < 0) return;
    pushUndo();
    refs.splice(index, 1);
    node.manualInputRefs = refs;
    if(!refs.length) delete node.manualInputRefs;
    renderInputThumbsRow(node);
    scheduleSave();
}
function placeMentionPickerInPromptRow(){
    const row = promptInput?.closest?.('.prompt-row');
    if(row && mentionPicker.parentElement !== row) row.insertBefore(mentionPicker, promptResize || null);
}
function placeMentionPickerInComposerCard(){
    const card = promptInput?.closest?.('.composer-card');
    if(card && mentionPicker.parentElement !== card) card.appendChild(mentionPicker);
}
function positionMentionPickerAtCaret(){
    const row = promptInput.closest('.prompt-row');
    const rowRect = row.getBoundingClientRect();
    if(mentionAnchorEl){
        const anchorRect = mentionAnchorEl.getBoundingClientRect();
        const scale = (typeof viewport !== 'undefined' && Number(viewport?.scale)) || 1;
        const safeScale = scale > 0 ? scale : 1;
        const pickerWidth = mentionPicker.offsetWidth || 340;
        const base = mentionPicker.offsetParent || mentionPicker.parentElement || row;
        const baseRect = base.getBoundingClientRect();
        const baseLogicalWidth = baseRect.width / safeScale;
        const rawLeft = (anchorRect.right - baseRect.left) / safeScale - pickerWidth;
        const rawTop = (anchorRect.bottom - baseRect.top) / safeScale + 2;
        const left = Math.max(4, Math.min(rawLeft, Math.max(4, baseLogicalWidth - pickerWidth - 4)));
        mentionPicker.style.left = `${left}px`;
        mentionPicker.style.top = `${Math.max(2, rawTop)}px`;
        return;
    }
    let caretRect = null;
    const sel = window.getSelection();
    if(sel && sel.rangeCount){
        const range = sel.getRangeAt(0).cloneRange();
        caretRect = range.getClientRects()[0] || range.getBoundingClientRect();
    }
    const inputRect = promptInput.getBoundingClientRect();
    // composer 在 world 里被 viewport.scale 缩放过，getBoundingClientRect 返回的是缩放后的屏幕像素，
    // 而 style.left/top 是逻辑像素 → 需要除以 scale 才能正确还原 caret 的逻辑坐标
    const scale = (typeof viewport !== 'undefined' && Number(viewport?.scale)) || 1;
    const safeScale = scale > 0 ? scale : 1;
    const rowLogicalWidth = rowRect.width / safeScale;
    const pickerWidth = mentionPicker.offsetWidth || 340;
    const maxLeft = Math.max(4, rowLogicalWidth - pickerWidth - 4);
    const rawLeft = ((caretRect?.left || inputRect.left) - rowRect.left) / safeScale - 6;
    const rawTop = ((caretRect?.bottom || inputRect.top + 24) - rowRect.top) / safeScale + 2;
    const left = Math.max(4, Math.min(rawLeft, maxLeft));
    const top = Math.max(2, rawTop);
    mentionPicker.style.left = `${left}px`;
    mentionPicker.style.top = `${top}px`;
}
function maybeOpenMentionPicker(){
    saveMentionRange();
    const before = textBeforeCaret();
    if(/@$/.test(before)) showMentionPicker();
    else closeMentionPicker();
}
function insertMentionToken(img, {human=false}={}){
    if(!img?.url || promptInput?.dataset?.promptLocked === '1') return;
    promptInput.focus({preventScroll:true});
    const sel = window.getSelection();
    if(mentionRange){
        sel.removeAllRanges();
        sel.addRange(mentionRange);
    }
    const range = sel.rangeCount ? sel.getRangeAt(0) : document.createRange();
    let removedAt = false;
    if(range.startContainer?.nodeType === Node.TEXT_NODE && range.startOffset > 0){
        const text = range.startContainer.textContent || '';
        if(text[range.startOffset - 1] === '@'){
            range.setStart(range.startContainer, range.startOffset - 1);
            range.deleteContents();
            removedAt = true;
        }
    }
    if(!removedAt) {
        const walker = document.createTreeWalker(promptInput, NodeFilter.SHOW_TEXT);
        let lastText = null;
        while(walker.nextNode()) lastText = walker.currentNode;
        if(lastText && /@$/.test(lastText.textContent || '')) {
            lastText.textContent = lastText.textContent.slice(0, -1);
            range.selectNodeContents(promptInput);
            range.collapse(false);
        }
    }
    const token = document.createElement('span');
    token.className = 'mention-image-token';
    token.contentEditable = 'false';
    token.dataset.url = img.url;
    token.dataset.kind = mediaKindForItem(img);
    token.dataset.name = img.alias || img.name || (token.dataset.kind === 'audio' ? '音频' : token.dataset.kind === 'video' ? '视频' : '图片');
    token.dataset.nodeId = img.nodeId || '';
    token.dataset.imageIndex = String(img.imageIndex ?? '');
    token.dataset.assetUris = JSON.stringify(img.asset_uris || {});
    if(img.agentRefEdgeId && img.asset_id) token.dataset.assetId = img.asset_id;
    token.innerHTML = `${mentionTokenMediaHtml(img, token.dataset.kind)}<span>${escapeHtml(token.dataset.name)}</span>`;
    range.insertNode(token);
    bindSmartPreviewImageFallbacks(token);
    const spacer = document.createTextNode(' ');
    token.after(spacer);
    range.setStartAfter(spacer);
    range.collapse(true);
    sel.removeAllRanges();
    sel.addRange(range);
    closeMentionPicker();
    promptInput.focus({preventScroll:true});
    if(human) promptInput.dispatchEvent(new Event('input', {bubbles:true}));
    renderInputThumbsRow(selectedNode());
}
function collectPromptParts(root=promptInput){
    const parts = [];
    if(!root) return parts;
    const walk = node => {
        if(node.nodeType === Node.TEXT_NODE){
            if(node.textContent) parts.push({type:'text', text:node.textContent});
            return;
        }
        if(node.nodeType !== Node.ELEMENT_NODE) return;
        if(node.classList?.contains('mention-image-token')){
            let assetUris = {};
            try { assetUris = JSON.parse(node.dataset.assetUris || '{}') || {}; } catch(e) { assetUris = {}; }
            const kind = node.dataset.kind || 'image';
            parts.push({type:'image', kind, url:node.dataset.url || '', name:node.dataset.name || (kind === 'audio' ? '音频' : '图片'), nodeId:node.dataset.nodeId || '', imageIndex:Number(node.dataset.imageIndex || 0), asset_uris:assetUris, ...(node.dataset.assetId ? {asset_id:node.dataset.assetId} : {})});
            return;
        }
        if(node.tagName === 'BR'){
            parts.push({type:'text', text:'\n'});
            return;
        }
        const blockTags = new Set(['DIV','P','LI','SECTION','ARTICLE','HEADER','FOOTER','BLOCKQUOTE']);
        const isBlock = node !== root && blockTags.has(node.tagName);
        if(isBlock && parts.length && parts[parts.length - 1]?.text && !/\n$/.test(parts[parts.length - 1].text)) parts.push({type:'text', text:'\n'});
        node.childNodes.forEach(walk);
        if(isBlock) parts.push({type:'text', text:'\n'});
    };
    root.childNodes.forEach(walk);
    return parts;
}
function originalPromptTextFromParts(parts){
    let text = '';
    (parts || []).forEach(part => {
        if(part.type === 'text'){
            text += part.text || '';
            return;
        }
        if(part.type === 'image') text += `@${part.name || '图片'}`;
    });
    return text.replace(/[ \t]+\n/g, '\n').replace(/\n{3,}/g, '\n\n').trim();
}
function buildPromptRequest(node, overrideDefaultImages=null, consumeDefault=false, ctx=smartLoopContext, promptRoot=promptInput){
    const parts = collectPromptParts(promptRoot);
    const originalPrompt = originalPromptTextFromParts(parts);
    const blockedRefs = blockedInputRefKeys(node);
    const managed = Boolean(managedAgentReferenceEdgesFor(node).length);
    const hasOverrideImages = Array.isArray(overrideDefaultImages);
    // Workflow batches override ordinary inputs, not a target's managed selection.
    const defaults = hasOverrideImages
        ? (managed ? [...managedAgentReferenceImagesFor(node), ...overrideDefaultImages, ...manualReferenceImagesFor(node)] : overrideDefaultImages)
        : (managed ? referenceCandidatesFor(node, consumeDefault, ctx) : defaultReferenceImagesFor(node, consumeDefault, ctx));
    const filteredDefaultImages = defaults.filter(img => !blockedRefs.has(inputRefKey(img)));
    const defaultRefs = uniqueReferenceImages(filteredDefaultImages, managed);
    const refs = defaultRefs.map((img, index) => ({...img, role:`image_${index + 1}`}));
    // 扩图必须携带红底+原图合成底图，否则模型会生成全新图。原始 URL 不能写入
    // 节点顶层字段；从 images 取底图，生成时由 importProjectMediaReference 归档。
    if(validOutpaintSize(node)){
        const selfImg = (node.images || []).find(img => img?.url);
        if(selfImg?.url && !refs.some(ref => ref.url === selfImg.url || (managed && selfImg.asset_id && ref.asset_id === selfImg.asset_id))){
            if(refs.length >= SMART_REFERENCE_IMAGE_MAX){
                // 扩图底图是必需参考，默认参考图是可选的：让出最后一位，保持不超过安全上限
                refs.pop();
            }
            refs.push({url:selfImg.url, asset_id:selfImg.asset_id || '', name:selfImg.name || '扩图底图', kind:selfImg.kind || 'image', nodeId:node.id, imageIndex:0, selfReference:true, role:`image_${refs.length + 1}`});
        }
    }
    let hasMentionToken = false;
    const refMap = new Map();
    const assetNumbers = new Map();
    refs.forEach((img, index) => {
        if(!refMap.has(img.url)) refMap.set(img.url, index + 1);
        if(managed && img.asset_id) assetNumbers.set(img.asset_id, index + 1);
    });
    if(managed){
        // Legacy tokens only carry URLs, including alternate URLs for an already selected asset.
        filteredDefaultImages.forEach(img => {
            const number = assetNumbers.get(img.asset_id);
            if(number && !refMap.has(img.url)) refMap.set(img.url, number);
        });
    }
    let body = '';
    parts.forEach(part => {
        if(part.type === 'text'){
            body += part.text;
            return;
        }
        if(!part.url) return;
        hasMentionToken = true;
        const mentionedKey = inputRefKey(part);
        if(blockedRefs.has(mentionedKey)){
            body += `@${part.name || '图片'}`;
            return;
        }
        const byUrl = refMap.get(part.url);
        let number = assetNumbers.get(part.asset_id) || byUrl;
        if(managed && part.asset_id && !assetNumbers.has(part.asset_id) && byUrl && refs[byUrl - 1].asset_id) number = 0;
        if(!number){
            if(refs.length >= SMART_REFERENCE_IMAGE_MAX){
                body += `@${part.name || '图片'}`;
                return;
            }
            number = refs.length + 1;
            if(!byUrl) refMap.set(part.url, number);
            if(managed && part.asset_id) assetNumbers.set(part.asset_id, number);
            refs.push({url:part.url, name:part.name || `图${number}`, nodeId:part.nodeId, imageIndex:part.imageIndex, kind:part.kind || 'image', asset_uris:part.asset_uris || {}, asset_id:part.asset_id, role:`image_${number}`});
        }
        body += `图${number}`;
    });
    body = body.replace(/[ \t]+\n/g, '\n').replace(/\n{3,}/g, '\n\n').trim();
    const groupPrompt = isSmartGroupNode(node) ? textForNode(node, ctx).trim() : '';
    const inputPrompt = inputPromptTextFor(node, ctx).trim();
    // Empty upstream text retains the own draft; nonempty text replaces it, not reference prefixes (#468).
    const replacesOwnPrompt = isSmartImageNode(node) && Boolean(inputPrompt);
    body = replacesOwnPrompt ? inputPrompt : [groupPrompt, inputPrompt, body].filter(Boolean).join('\n\n');
    if(!body && settings.engine === 'runninghub'){
        body = rhDefaultPromptSuggestion();
    }
    const requestRefs = refs.map((img, index) => ({url:img.url, name:img.name || `图${index + 1}`, kind:img.kind || mediaKindForItem(img), asset_uris:img.asset_uris || {}, role:`image_${index + 1}`, ...(img.asset_id && (managed || img.agentRefEdgeId) ? {asset_id:img.asset_id} : {}), ...(img.agentRefRole ? {agentRefRole:img.agentRefRole} : {})}));
    const mentioned = hasMentionToken && refs.length > 0;
    const mapText = mentioned ? refs.map((img, i) => `图${i + 1}：${img.name || `图片${i + 1}`}`).join('\n') : '';
    return {
        prompt:mentioned ? `${tr('smart.refMapHeader')}\n${mapText}\n\n${tr('smart.refUserNeed')}\n${body}` : body,
        displayPrompt:replacesOwnPrompt ? inputPrompt : (originalPrompt || body),
        refs:requestRefs,
        mentioned
    };
}

function imageReferenceInput(node, promptRoot=promptInput, ctx=null, {loopSourceId, selfSourceId, cascadeFallback, runSettings=settings}={}){
    // Send live editor inputs, not a canvas-save payload. The server never applies these data to disk.
    const fields = ['id', 'type', 'x', 'y', 'items', 'images', 'inputNodeIds', 'manualInputRefs', 'blockedInputRefs',
        'outpaintSize', 'imageInput', 'loopStart', 'imageBatchSize', 'count', 'showPrompt', 'variablePrompt',
        'variablePrompts', 'text', 'promptSplitEnabled', 'promptSeparator'];
    const mediaFields = ['asset_id', 'url', 'name', 'kind', 'nodeId', 'imageIndex', 'asset_uris',
        'originalLocalUrl', 'localUrl', 'sourceUrl', 'local_url', 'source_url', 'agentRefRole'];
    const project = (obj, keys) => Object.fromEntries(keys.filter(key => obj?.[key] !== undefined).map(key => [key, obj[key]]));
    const media = items => items.map(item => item && project(item, mediaFields));
    const nodes = canvasState.nodes.map(source => {
        const data = project(source, fields);
        for(const key of ['images', 'manualInputRefs']){
            if(Array.isArray(data[key])) data[key] = media(data[key]);
        }
        return data;
    });
    const connections = (canvas.connections || []).map(edge => project(edge,
        ['id', 'kind', 'from', 'to', 'agentRef', 'enabled', 'order', 'asset_id', 'role']));
    const context = ctx ? {
        ...project(ctx, ['index', 'total', 'forceWorkflow', 'relayPromptNodeIds']),
        ...(ctx.roundOutputs instanceof Map ? {roundOutputs:Object.fromEntries([...ctx.roundOutputs].map(([id, refs]) => [id, media(refs)]))} : {})
    } : {};
    context.english = tr('smart.refMapHeader') === 'Reference image map:';
    if(runSettings.engine === 'runninghub') context.emptyPrompt = rhDefaultPromptSuggestion(runSettings);
    return JSON.stringify({node_id:node.id, prompt_html:promptRoot?.innerHTML || '', context,
        ...(loopSourceId ? {loop_source_id:loopSourceId} : {}),
        ...(selfSourceId ? {self_source_id:selfSourceId} : {}),
        ...(Array.isArray(cascadeFallback) ? {cascade_fallback:media(cascadeFallback)} : {}),
        graph:{nodes, ...(canvasUsesConnections || connections.length ? {connections} : {}), legacy_inputs:!canvasUsesConnections}});
}
async function fetchImageReferenceResolution(projectId, input){
    const response = await fetch(`/api/project-library/${encodeURIComponent(projectId)}/image-reference-resolution`, {
        method:'POST', headers:{'Content-Type':'application/json'}, body:input
    });
    if(!response.ok) throw new Error(await smartResponseErrorMessage(response, tr('smart.errRunFailed')));
    return response.json();
}
function usesServerImageReferences(runSettings){
    return canvas?.format === 'firefly-canvas-v1' && (
        (isApiLikeEngine(runSettings.engine) && runSettings.apiKind !== 'video')
        || runSettings.engine === 'modelscope'
        || (runSettings.engine === 'runninghub' && Boolean(runningHubSelectedModel(runSettings)))
    );
}

async function resolveWorkflowImageRequest(node, options){
    const selectionError = imageGenerationSelectionError(options.runSettings);
    if(selectionError) throw new Error(selectionError);
    if(!usesServerImageReferences(options.runSettings)) return null;
    const currentInput = () => {
        const live = liveNode(node);
        return imageReferenceInput(live, {innerHTML:options.draftHtml(live)}, options.ctx, options);
    };
    const settingsAtClick = JSON.stringify(smartSettingsForNode(liveNode(node)));
    const isCurrent = () => [node, options.resultNode, options.sourceNode].filter(Boolean).every(item => canvasState.nodes.some(n => n.id === item.id))
        && JSON.stringify(smartSettingsForNode(liveNode(node))) === settingsAtClick && !options.ctx?.runState?.stopRequested;
    return prepareGenerationRequest(currentInput, options.runSettings, isCurrent, {server:true, hold:options.hold});
}

function selectedGenerationMedia(refs, runSettings){
    if(runSettings.engine === 'runninghub' && !runningHubSelectedModel(runSettings)){
        const fields = rhActiveFields(runSettings);
        const indexes = rhFieldIndexes(fields);
        const media = rhMediaForRun('', refs);
        return fields.flatMap(field => {
            const kind = rhFieldKind(field);
            if(!['image','video','audio'].includes(kind)) return [];
            const upstream = media[kind]?.[indexes[rhParamKey(field.nodeId, field.fieldName)] || 0];
            const url = rhParamValue(field, media, runSettings, fields);
            return url ? [upstream || {url, kind, name:field.label || field.fieldName}] : [];
        });
    }
    return isApiLikeEngine(runSettings.engine) && runSettings.apiKind === 'video'
        ? (refs || []).filter(ref => ['image','video','audio'].includes(mediaKindForItem(ref)))
        : imageRefsOnly(refs).slice(0, SMART_REFERENCE_IMAGE_MAX);
}

function generationRequestFingerprint(request, {refs=(request.refs || []), receipts=null}={}){
    const projectId = canvas?.project_id || canvas?.project || canvasId;
    return JSON.stringify([request.prompt, request.displayPrompt,
        refs.map(ref => {
            const source = mediaReferenceSource(ref);
            const key = source ? JSON.stringify([mediaKindForItem(ref), source]) : '';
            const asset = generationMediaIdentity(ref, projectId) || (!ref.asset_id && receipts?.get(key));
            return [asset ? ['asset',asset] : ['source',source,ref.asset_id], mediaKindForItem(ref), ref.agentRefRole, ref.asset_uris || {}];
        })]);
}

function generationMediaIdentity(ref, projectId){
    const source = mediaReferenceSource(ref);
    const asset = String(ref?.asset_id || '');
    if(!source) return /^[a-zA-Z0-9._-]{1,200}$/.test(asset) ? asset : '';
    try {
        const url = new URL(source, window.location.origin);
        const prefix = `/api/project-library/${encodeURIComponent(projectId)}/media/`;
        if(url.origin !== window.location.origin || !url.pathname.startsWith(prefix)) return '';
        const [encoded, suffix, ...rest] = url.pathname.slice(prefix.length).split('/');
        const located = decodeURIComponent(encoded);
        if(rest.length || (suffix && suffix !== 'preview') || !/^[a-zA-Z0-9._-]{1,200}$/.test(located)) return '';
        return !asset || located === asset ? located : '';
    } catch(_error){ return ''; }
}

async function assertSavedGenerationMedia(refs, {receipts=new Map(), isCurrent=()=>true}={}){
    if(canvas?.format !== 'firefly-canvas-v1' || !refs.length) return [];
    const projectId = canvas.project_id || canvas.project || canvasId;
    const describe = (ref, index) => ref?.name || ref?.filename || String(index + 1);
    const rejected = (key, name) => Object.assign(new Error(trf(key, {name})), {smartReferenceRejected:true});
    const missing = (ref, index) => rejected('smart.generationMediaNotSaved', describe(ref, index));
    const deadline = Date.now() + 30000;
    const current = () => !canvasProjectDeleted() && (canvas?.project_id || canvas?.project || canvasId) === projectId && isCurrent();
    const requireCurrent = () => { if(!current()) throw new Error(tr('smart.generationInputChanged')); };
    const identities = await Promise.all(refs.map(async (ref,index) => {
        const asset = generationMediaIdentity(ref, projectId);
        if(asset) return asset;
        const source = mediaReferenceSource(ref);
        if(!source || ref.asset_id) throw missing(ref, index);
        const key = JSON.stringify([mediaKindForItem(ref), source]);
        const attempts = smartCanvasPendingState().mediaAttempts ??= new Map();
        if(!attempts.has(key)) attempts.set(key, {count:0, due:0, reason:''});
        const attempt = attempts.get(key);
        attempt.generationWaiters = (attempt.generationWaiters || 0) + 1;
        let retryDelay = 500;
        try {
            // Saving and generation share the in-flight import and its durable receipt.
            while(Date.now() < deadline){
                requireCurrent();
                try {
                    if(attempt.due === Infinity) throw Object.assign(missing(ref, index), {permanent:true});
                    const imported = await importProjectMediaReference(ref, attempt, deadline);
                    requireCurrent();
                    if(imported?.asset_id){
                        // The next save must consume the completed receipt, not wait for the old polling deadline.
                        attempt.due = 0;
                        receipts.set(key, imported.asset_id);
                        return imported.asset_id;
                    }
                    retryDelay = attempt.taskId ? 4000 : 500;
                } catch(error){
                    requireCurrent();
                    if(error.permanent || error.projectMediaSourceUnavailable){
                        const rejection = missing(ref, index);
                        attempt.referenceNotice = rejection.message;
                        throw rejection;
                    }
                    retryDelay = Math.min(60000, retryDelay * 2);
                }
                if(Date.now() < deadline) await new Promise(resolve => setTimeout(resolve, Math.min(retryDelay, deadline - Date.now())));
            }
            const timeout = rejected('smart.generationMediaStillSaving', describe(ref, index));
            attempt.referenceNotice = timeout.message;
            throw timeout;
        } finally {
            attempt.generationWaiters -= 1;
        }
    }));
    requireCurrent();
    // An ID or a project-shaped URL alone cannot prove that the referenced bytes exist.
    const unavailable = () => rejected('smart.generationMediaCheckFailed', describe(refs[0], 0));
    let data;
    try {
        const response = await fetch(`/api/project-library/${encodeURIComponent(projectId)}/media`, {cache:'no-store'});
        if(response.ok) data = await response.json();
    } catch(_error) {
        throw unavailable();
    }
    requireCurrent();
    if(!Array.isArray(data?.items)) throw unavailable();
    const saved = new Set(data.items.map(item => item.asset_id));
    identities.forEach((asset,index) => { if(!saved.has(asset)) throw missing(refs[index], index); });
    return identities;
}

async function prepareGenerationRequest(read, runSettings, isCurrent, {server=false, hold=false}={}){
    const projectId = canvas.project_id || canvas.project || canvasId;
    const receipts = new Map();
    // Persistence replaces the canvas object even if the selected request did not change.
    const current = () => !canvasProjectDeleted() && (canvas?.project_id || canvas?.project || canvasId) === projectId && isCurrent();
    const conflict = () => new Error(tr('smart.generationInputChanged'));
    let input = read();
    const request = server ? await fetchImageReferenceResolution(projectId, input) : input;
    if(!current()) throw conflict();
    const select = value => selectedGenerationMedia(value.refs, runSettings);
    const fingerprint = value => generationRequestFingerprint(value, {refs:select(value), receipts});
    await assertSavedGenerationMedia(select(request), {receipts, isCurrent:current});
    const expected = fingerprint(request);
    const verify = async () => {
        if(!server){
            if(!current() || fingerprint(read()) !== expected) throw conflict();
            return;
        }
        // Geometry and another round's slots can change the input envelope without changing this request.
        for(let retry=0; retry<4; retry++){
            if(!current()) throw conflict();
            const latest = read();
            if(latest === input) return;
            const resolved = await fetchImageReferenceResolution(projectId, latest);
            if(!current() || fingerprint(resolved) !== expected) throw conflict();
            if(read() === latest){ input = latest; return; }
        }
        throw conflict();
    };
    if(receipts.size){
        request.refs = (request.refs || []).map(ref => {
            const asset = receipts.get(JSON.stringify([mediaKindForItem(ref), mediaReferenceSource(ref)]));
            return asset ? {...ref, asset_id:asset, url:projectMediaUrl(asset)} : ref;
        });
    }
    if(hold) return {request, verify, isVerified:() => current() && (server ? read() === input : fingerprint(read()) === expected)};
    await verify();
    return request;
}

async function runGeneration(){
    let node = selectedNode();
    if(!node || isSmartLayoutFrame(node)) return;
    const runSettings = smartSettingsForNode(node);
    const projectVideo = canvas?.format === 'firefly-canvas-v1' && runSettings.apiKind === 'video' && isApiLikeEngine(runSettings.engine);
    if((projectVideo && smartPendingTasks(node).some(task => task.kind === 'video'))
        || (smartNodeInFlight(node) && !smartNodeAllowsOverlappingRun(node))){
        if(projectVideo) toast(tr('smart.projectVideoAlreadyRunning'));
        return;
    }
    const key = runSubmissionKey(node);
    if(runSubmissionIsBusy(node)){
        toast(tr(projectVideo ? 'smart.projectVideoAlreadyRunning' : 'smart.runSubmitting'));
        return;
    }
    if(projectVideo && (resumeSavedProjectVideo.inFlight?.has(key) || hasSmartPendingActionResume('video', node.id)
        || node.pendingActionResumes?.some(record => record?.kind === 'video'))){
        toast(tr('smart.projectVideoAlreadyRunning'));
        return;
    }
    const selectionError = imageGenerationSelectionError(runSettings);
    if(selectionError){ toast(selectionError); return; }
    const submissions = runGeneration.submissions ??= new Map();
    const submission = {until:performance.now() + 600, waiting:true};
    submissions.set(key, submission);
    const releaseSubmission = () => {
        if(!submission.waiting) return;
        submission.waiting = false;
        const clear = () => {
            if(submissions.get(key) !== submission) return;
            if(!submission.deferred) submissions.delete(key);
            syncRunButtonState();
        };
        const delay = submission.until - performance.now();
        if(delay > 0) setTimeout(clear, Math.ceil(delay));
        else clear();
    };
    try {
        syncRunButtonState();
        await submitGeneration(node, runSettings, projectVideo, releaseSubmission, (resultNodeId, historyId) => {
            submission.deferred = {resultNodeId, historyId};
        });
    } finally {
        releaseSubmission();
    }
}

function runSubmissionKey(node){
    return JSON.stringify([canvas?.project_id || canvas?.project || canvasId, node.id]);
}

function runSubmissionIsBusy(node){
    if(!node) return false;
    const key = runSubmissionKey(node);
    const submissions = runGeneration.submissions;
    const submission = submissions?.get(key);
    if(!submission) return false;
    if(submission.waiting || performance.now() < submission.until) return true;
    if(submission.deferred){
        const {resultNodeId, historyId} = submission.deferred;
        const target = canvasState.nodes.find(item => item.id === resultNodeId);
        if(smartGenerationSubmissions(target).some(marker => marker.pendingHistoryId === historyId)) return true;
    }
    submissions.delete(key);
    return false;
}

function suppressRepeatedRunKey(event){
    if(event.repeat && (event.key === 'Enter' || event.key === ' ')) event.preventDefault();
}

async function submitGeneration(node, runSettings, projectVideo, releaseSubmission, holdSubmissionForReplay){
    let request;
    const settingsAtClick = JSON.stringify(runSettings);
    const server = usesServerImageReferences(runSettings);
    const read = server ? () => imageReferenceInput(liveNode(node), promptInput, smartLoopContext)
        : () => buildPromptRequest(liveNode(node), null, true, smartLoopContext);
    // 异步读取期间图、编辑器或项目可能切换，不能把结果写入另一份状态。
    const projectAtClick = canvas.project_id || canvas.project || canvasId;
    const isCurrent = () => (canvas.project_id || canvas.project || canvasId) === projectAtClick
        && selectedNode()?.id === node.id && JSON.stringify(smartSettingsForNode(selectedNode())) === settingsAtClick;
    try {
        request = await prepareGenerationRequest(read, runSettings, isCurrent, {server});
        if(projectVideo && !isSmartGroupNode(node)){
            const prompt = request.prompt.trim();
            if(!prompt && smartRunNeedsPrompt(runSettings)){
                toast(tr('smart.toastNeedPrompt'));
                return;
            }
            const target = liveNode(node);
            if(smartNodeInFlight(target) || smartPendingTasks(target).some(task => task.kind === 'video')){
                toast(tr('smart.projectVideoAlreadyRunning'));
                return;
            }
            const expected = generationRequestFingerprint(read());
            const stillSame = () => isCurrent() && generationRequestFingerprint(read()) === expected;
            const confirmCharge = async receipt => stillSame() && await askProjectVideoCharge(node.id, receipt) && stillSame();
            const previous = projectVideoFailure(node.id, {ignoreUnsent:true});
            const warned = previous?.submission_unknown === true;
            if(warned && !await confirmCharge(previous)) return;
            const registered = await resumeSavedProjectVideo(liveNode(node), {prompt, refs:request.refs, runSettings}, {
                acknowledged:warned, confirmCharge, canSubmit:stillSame
            });
            if(registered && stillSame()){
                rememberRecentSmartSettings(runSettings, liveNode(node));
                clearPromptInput({preserveDraft:true});
            }
            return;
        }
    } catch(error){
        toast(error?.message || tr('smart.errRunFailed'));
        return;
    }
    node = liveNode(node);
    if(smartNodeInFlight(node) && !smartNodeAllowsOverlappingRun(node)) return;
    const prompt = request.prompt.trim();
    const refs = request.refs;
    const previousSettings = cloneSmartSettings(settings);
    settings = {...settings, ...cloneSmartSettings(runSettings || {})};
    if(!prompt && smartRunNeedsPrompt(settings)){
        settings = previousSettings;
        toast(tr('smart.toastNeedPrompt'));
        return;
    }
    const outpaintSize = validOutpaintSize(node);
    if(outpaintSize && isApiLikeEngine(settings.engine) && settings.apiKind !== 'video'){
        // #187：扩图几何不能覆盖用户选择的分辨率档位。
        settings = {
            ...settings,
            ratio:'custom',
            customRatio:outpaintSize.aspectRatio
        };
    } else if(isApiLikeEngine(settings.engine) && settings.apiKind !== 'video'){
        // 占位图和运行快照必须与最终请求使用同一比例。
        alignRatioToModel(settings);
    }
    const meta = snapshotRunMeta(prompt, node.id, request.displayPrompt, refs);
    const logKind = isApiLikeEngine(settings.engine) && settings.apiKind === 'video' ? 'video' : 'image';
    const runLog = {...smartRunSnapshot(node, prompt, refs, logKind), run_id:uid('run')};
    rememberRecentSmartSettings(settings, node);
    const runLogStart = nowMs();
    const expectedCount = settings.engine === 'runninghub'
        ? 1
        : Math.max(1, Math.min(8, Number(settings.count || 1)));
    const apiConcurrentRun = isApiLikeEngine(settings.engine) || settings.engine === 'runninghub' || settings.engine === 'modelscope';
    const nodeHasImages = isSmartGroupNode(node) ? imagesForNode(node).some(img => img?.url) : (node.images || []).some(img => img?.url);
    const workflowModeRun = smartImageUsesWorkflowInput(node, smartLoopContext);
    const groupRun = isSmartGroupNode(node);
    const shouldCreateBranchOutput = groupRun;
    const sourceVisualState = shouldCreateBranchOutput && isSmartImageNode(node) && nodeHasImages && !workflowModeRun ? {
        images:(node.images || []).map(img => ({...img})),
        title:node.title,
        w:node.w,
        h:node.h,
        scale:node.scale,
        outputKind:node.outputKind
    } : null;
    pushUndo();
    let extracted = null;
    let branchNode = null;
    const pendingMeta = shouldCreateBranchOutput ? stripRunInputMeta(meta) : meta;
    undoSuppressed = true;
    if(shouldCreateBranchOutput) branchNode = createPendingOutputFromSource(node, expectedCount, pendingMeta, {connectSource:false, selectOutput:true, refs});
    undoSuppressed = false;
    const pendingNode = branchNode || node;
    const priorPendingTasks = smartPendingTasks(pendingNode);
    const pendingHistoryId = apiConcurrentRun && logKind === 'image'
        ? beginSmartPendingHistoryLog(pendingNode, {
            prompt,
            kind:logKind,
            providerId:runSettings.providerId || runSettings.provider_id || '',
            model:runSettings.model || '',
            runSettings,
            run_id:runLog.run_id,
            forceNew:true
        })
        : '';
    if(pendingHistoryId) runLog.pendingHistoryId = pendingHistoryId;
    if(extracted) pendingNode._runMetaTargetId = extracted.id;
    if(!branchNode){
        const frameBox = layoutFrameContainingNode(pendingNode.id) ? nodeRect(pendingNode) : null;
        // 残留旧图会占满占位格并阻止新图写入；只有没有在途任务时才能归档清空。
        const leftoverImages = (pendingNode.images || []).filter(img => img?.url);
        if(leftoverImages.length && !priorPendingTasks.length){
            const history = ensureHistoryGroupForNode(pendingNode);
            history.images = cleanHistoryImages([...leftoverImages.map(img => ({...img})), ...(history.images || [])]);
            history.title = tr('smart.historyGroupTitle');
            history.outputKind = mediaKindForUrls(history.images || [], 'image');
            history.scale = MEDIA_GROUP_DEFAULT_SCALE;
            delete history.w;
            delete history.h;
            pendingNode.images = [];
            clearSmartFailedGenerationTasks(pendingNode);
            pendingNode.recoveredGenerationTasks = [];
            canvasState.selectedImage = {nodeId:'', index:-1};
        }
        const priorPendingCount = priorPendingTasks.reduce((total, task) => total + Math.max(1, Number(task?.count || 1)), 0);
        pendingNode.pending = Math.max(1, priorPendingCount + Math.max(1, Number(expectedCount) || 1));
        // 布局不能随 pending 递减而跳变。
        pendingNode._batchTotal = pendingNode.pending;
        if(!priorPendingTasks.length) pendingNode._generationBatchApplied = false;
        pendingNode.runStartedAt = Number(pendingNode.runStartedAt || 0) || nowMs();
        delete pendingNode.runFinishedAt;
        delete pendingNode.runElapsedMs;
        pendingNode.runTimerHidden = false;
        const outpaintForAspect = validOutpaintSize(node);
        const aspectForRun = outpaintForAspect 
            ? {w: outpaintForAspect.width, h: outpaintForAspect.height}
            : parseSizeAspect(String(sizeForRun(settings) || ''));
        pendingNode._generationAspect = aspectForRun || parseSizeAspect('1:1');
        if(frameBox){
            pendingNode.w = frameBox.width;
            pendingNode.h = frameBox.height;
        } else {
            const pendingBox = pendingBoxSize(pendingNode.pending, {node:pendingNode, sourceNode:node, refs});
            pendingNode.w = pendingBox.w;
            pendingNode.h = pendingBox.h;
        }
        attachRunMeta(pendingNode, pendingMeta);
    }
    if(apiConcurrentRun){
        coolNodeRunningState(pendingNode, 2000);
        syncRunButtonState();
    } else {
        pendingNode.running = true;
        syncRunButtonState();
    }
    render();
    try {
        if(isApiLikeEngine(settings.engine) && settings.apiKind === 'video'){
            const videoResult = await runApiVideoGeneration(prompt, refs, settings, pendingNode, {
                run_id:runLog.run_id,
                confirmCharge:receipt => askProjectVideoCharge(pendingNode.id, receipt)
            });
            if(Array.isArray(videoResult?.taskIds)){
                const taskIds = videoResult.taskIds.filter(Boolean);
                if(!taskIds.length) throw new Error(tr('smart.errRunFailed'));
                const newTasks = taskIds.map((taskId, index) => ({taskId, run_id:runLog.run_id, kind:'video', count:videoResult.count || 1, providerId:videoResult.providerId, model:videoResult.model, pendingHistoryId:index === 0 ? pendingHistoryId : ''}));
                pendingNode.pendingTasks = [...smartPendingTasks(pendingNode).filter(task => !taskIds.includes(task.taskId)), ...newTasks];
                ensureSmartPendingHistoryLogs(pendingNode, newTasks, {prompt, kind:'video'});
                pendingNode.pending = Math.max(pendingNode.pendingTasks.length, pendingNode.pendingTasks.reduce((total, task) => total + Math.max(1, Number(task.count || 1)), 0));
                pendingNode.runTimerHidden = false;
                pendingNode.running = false;
                render();
                if(!await acceptProjectGenerationRegistration(videoResult)){
                    scheduleSave();
                    await saveCanvas();
                }
                releaseSubmission();
                const outcome = await resumeSmartPendingNode(pendingNode, {run:runLog, runLogStart, taskIds});
                const completedVideoNode = liveNode(pendingNode);
                const cancelled = outcome?.cancelled && !outcome.succeeded && !outcome.failure;
                if(!cancelled && !outcome?.recoverable && !(completedVideoNode.images || []).length && outcome?.failure) throw outcome.failure;
                if(cancelled || outcome?.recoverable || smartRecoverableImageTask(completedVideoNode)){
                    if(sourceVisualState) restoreSourceVisualState(node, sourceVisualState);
                    clearPromptInput({preserveDraft:true});
                    settings = previousSettings;
                    scheduleSave();
                    return;
                }
                if(!(completedVideoNode.images || []).length) throw new Error(tr('smart.errNoOutVideos'));
                if(sourceVisualState) restoreSourceVisualState(node, sourceVisualState);
                delete completedVideoNode._serverGenerationHistoryRecorded;
                clearPromptInput({preserveDraft:true});
                settings = previousSettings;
                scheduleSave();
                return;
            }
            const outVideos = videoResult;
            if(!outVideos.length) throw new Error(tr('smart.errNoOutVideos'));
            finalizePendingNode(pendingNode, outVideos, pendingMeta, 'video');
            if(sourceVisualState) restoreSourceVisualState(node, sourceVisualState);
            addSmartGenerationHistory({run:runLog, outputs:outVideos, runMs:nowMs() - runLogStart});
            clearPromptInput({preserveDraft:true});
            settings = previousSettings;
            scheduleSave();
            return;
        }
        const rhModelMode = settings.engine === 'runninghub' && Boolean(runningHubSelectedModel(settings));
        const outImages = rhModelMode
            ? await runApiGeneration(prompt, refs, runningHubModelApiSettings(settings), pendingNode, {pendingHistoryId})
            : settings.engine === 'runninghub'
                ? await runRunningHubGeneration(prompt, refs)
                : settings.engine === 'modelscope'
                ? await runApiGeneration(prompt, refs, {
                    ...settings,
                    engine:'api',
                    apiKind:'image',
                    routingMode:'manual',
                    provider_id:'modelscope',
                    model:settings.msCustomModel || modelscopeImageModels()[0] || '',
                    ratio:settings.msRatio || 'square',
                    resolution:settings.msResolution || '1k',
                    customRatio:settings.msCustomRatio || '',
                    customSize:settings.msCustomSize || ''
                }, pendingNode, {pendingHistoryId})
                : await runApiGeneration(prompt, refs, settings, pendingNode, {pendingHistoryId, overlapping:priorPendingTasks.length > 0});
        if(isApiLikeEngine(settings.engine) || rhModelMode){
            const taskIds = Array.isArray(outImages?.taskIds) ? outImages.taskIds : [];
            if(!taskIds.length) throw new Error(tr('smart.errRunFailed'));
            const newTasks = taskIds.map((taskId, index) => ({taskId, run_id:runLog.run_id, kind:'image', count:outImages.count || 1, providerId:outImages.providerId, model:outImages.model, prompt, size:sizeForRun(settings) || '', createdAt:runLogStart, pendingHistoryId:index === 0 ? pendingHistoryId : ''}));
            pendingNode.pendingTasks = [...smartPendingTasks(pendingNode).filter(task => !taskIds.includes(task.taskId)), ...newTasks];
            // 占位、逐张写入和完成必须共用目标比例，不能按真实图片重算而跳变。
            const outpaintForWriteback = validOutpaintSize(node);
            pendingNode._generationAspect = outpaintForWriteback 
                ? {w: outpaintForWriteback.width, h: outpaintForWriteback.height}
                : parseSizeAspect(String(sizeForRun(settings) || '')) || parseSizeAspect('1:1');
            ensureSmartPendingHistoryLogs(pendingNode, newTasks, {prompt, kind:'image'});
            pendingNode.pending = Math.max(pendingNode.pendingTasks.length, pendingNode.pendingTasks.reduce((total, task) => total + Math.max(1, Number(task.count || 1)), 0));
            pendingNode.runTimerHidden = false;
            pendingNode.running = false;
            render();
            if(!await acceptProjectGenerationRegistration(outImages)){
                scheduleSave();
                await saveCanvas();
            }
            // The receipt, not the provider's result, ends this click's submission lock.
            releaseSubmission();
            const outcome = await resumeSmartPendingNode(pendingNode, {run:runLog, runLogStart, taskIds});
            const completedImageNode = liveNode(pendingNode);
            const cancelled = outcome?.cancelled && !outcome.succeeded && !outcome.failure;
            if(!cancelled && !outcome?.recoverable && !(completedImageNode.images || []).length && outcome?.failure) throw outcome.failure;
            if(cancelled || outcome?.recoverable || smartRecoverableImageTask(completedImageNode)){
                if(sourceVisualState) restoreSourceVisualState(node, sourceVisualState);
                clearPromptInput({preserveDraft:true});
                settings = previousSettings;
                scheduleSave();
                return;
            }
            if(!(completedImageNode.images || []).length) throw new Error(tr('smart.errNoOutImages'));
            if(outpaintSize) delete node.outpaintSize;
            if(sourceVisualState) restoreSourceVisualState(node, sourceVisualState);
            delete completedImageNode._serverGenerationHistoryRecorded;
            clearPromptInput({preserveDraft:true});
            settings = previousSettings;
            scheduleSave();
            return;
        }
        if(!outImages.length) throw new Error(tr('smart.errNoOutImages'));
        if(outpaintSize) delete node.outpaintSize;
        finalizePendingNode(pendingNode, outImages, pendingMeta);
        if(sourceVisualState) restoreSourceVisualState(node, sourceVisualState);
        addSmartGenerationHistory({run:runLog, outputs:outImages, runMs:nowMs() - runLogStart});
        clearPromptInput({preserveDraft:true});
        settings = previousSettings;
        scheduleSave();
    } catch(e) {
        settings = previousSettings;
        if(e?.smartSavePendingResume){
            // #189：保存未确认不等于提交失败，保留待提交态供落盘后自动重放。
            holdSubmissionForReplay(pendingNode.id, pendingHistoryId);
            pendingNode.running = false;
            pendingNode.pending = Math.max(1, Number(pendingNode.pending || 0), smartGenerationSubmissions(pendingNode).length);
            scheduleSave();
            toast((e.message || tr('smart.submitUnknownRecover')).slice(0, 160));
            return;
        }
        if(e?.smartSubmissionUnknown){
            holdSubmissionForReplay(pendingNode.id, pendingHistoryId);
            pendingNode.running = false;
            pendingNode.pending = Math.max(1, Number(pendingNode.pending || 0), smartGenerationSubmissions(pendingNode).length);
            scheduleSave();
            toast((e.message || tr('smart.submitUnknownRecover')).slice(0, 160));
            return;
        }
        const remainingTasks = smartPendingTasks(pendingNode);
        pendingNode.pending = remainingTasks.length
            ? Math.max(remainingTasks.length, remainingTasks.reduce((total, task) => total + Math.max(1, Number(task.count || 1)), 0))
            : 0;
        // 终态失败的重试信息保存在结果分支，删除分支会一并丢掉重试状态和入口。
        if(branchNode && !(liveNode(pendingNode).failedGenerationTasks || []).length){
            canvasState.nodes = canvasState.nodes.filter(n => n.id !== branchNode.id); if(canvas) canvas.nodes = canvasState.nodes;
            canvas.connections = (canvas.connections || []).filter(c => c.from !== branchNode.id && c.to !== branchNode.id);
            canvasState.selectedId = node.id;
        } else {
            pendingNode.pending = remainingTasks.length ? pendingNode.pending : 0;
            pendingNode.running = false;
            if(!(pendingNode.images || []).length && !layoutFrameContainingNode(pendingNode.id)){
                delete pendingNode.w;
                delete pendingNode.h;
            }
        }
        if(extracted) restoreFromExtraction(node, extracted);
        delete pendingNode._runMetaTargetId;
        if(!e?.smartGenerationLogged) addSmartGenerationHistory({run:runLog, outputs:[], runMs:nowMs() - runLogStart, error:e.message || String(e)});
        toast((e.message || tr('smart.errRunFailed')).slice(0, 160));
    } finally {
        if(!apiConcurrentRun){
            clearNodeRunningState(pendingNode);
            syncRunButtonState();
        }
        render();
    }
}
// Local ComfyUI generation execution was removed.

function beginSelection(event, mode){
    event.preventDefault();
    didPan = false;
    shell.tabIndex = -1;
    shell.focus({preventScroll:true});
    if(mode !== 'replace') clearImageClickTimer();
    selectionState = {startScreen:{x:event.clientX, y:event.clientY}, startWorld:screenToWorld(event), mode};
    selectionBox.classList.toggle('selection-box-add', mode === 'add');
    selectionBox.classList.toggle('selection-box-subtract', mode === 'subtract');
    updateSelectionBox(event);
}
function updateSelectionBox(event){
    if(!selectionState) return;
    const sx = selectionState.startScreen.x, sy = selectionState.startScreen.y;
    const x = Math.min(sx, event.clientX), y = Math.min(sy, event.clientY);
    selectionBox.style.display = 'block';
    selectionBox.style.left = `${x}px`;
    selectionBox.style.top = `${y}px`;
    selectionBox.style.width = `${Math.abs(event.clientX - sx)}px`;
    selectionBox.style.height = `${Math.abs(event.clientY - sy)}px`;
}
function finishSelection(event){
    if(!selectionState) return;
    const a = selectionState.startWorld;
    const b = screenToWorld(event);
    const minX = Math.min(a.x, b.x), minY = Math.min(a.y, b.y);
    const maxX = Math.max(a.x, b.x), maxY = Math.max(a.y, b.y);
    const hitIds = canvasState.nodes.filter(node => {
        const r = nodeRect(node);
        return r.x < maxX && r.x + r.width > minX && r.y < maxY && r.y + r.height > minY;
    }).map(n => n.id);
    const changed = applyNodeSelection(hitIds, selectionState.mode);
    selectionState = null;
    selectionJustFinished = true;
    selectionBox.style.display = 'none';
    selectionBox.classList.remove('selection-box-add', 'selection-box-subtract');
    if(changed) render();
    setTimeout(() => { selectionJustFinished = false; }, 0);
}
function groupSelectedNodes(){
    const ids = canvasState.selectedIds.length ? canvasState.selectedIds.slice() : (canvasState.selectedId ? [canvasState.selectedId] : []);
    const selected = ids.map(id => canvasState.nodes.find(n => n.id === id)).filter(n => n && !isSmartGroupNode(n));
    if(selected.length < 1){ toast(tr('smart.groupSelectRequired')); return; }
    // #148: 过滤掉不能进组的节点类型（agent/conversation/local-edit/agent-task），并 toast 提示。
    const groupable = selected.filter(n => isSmartGroupableNode(n));
    if(selected.some(isLayoutFrameOrMember)){ toast(tr('smart.layoutFrameGroupUnsupported')); }
    if(selected.some(n => !isSmartGroupableNode(n) && !isLayoutFrameOrMember(n))){ toast(tr('smart.groupUnsupportedType')); }
    if(groupable.length < 1){ return; }
    pushUndo();
    const action = beginSmartNodeInputEdit(smartHumanRelatedTargets(groupable.map(node => node.id)), ['x','y','scale','items']);
    const rects = groupable.map(nodeRect);
    const minX = Math.min(...rects.map(r => r.x));
    const minY = Math.min(...rects.map(r => r.y));
    const maxX = Math.max(...rects.map(r => r.x + r.width));
    const maxY = Math.max(...rects.map(r => r.y + r.height));
    const group = canvasCore.smartNewNodeOwnership({
        id:uid('group'),
        type:NODE_TYPE_GROUP,
        x:Math.round(minX - 18),
        y:Math.round(minY - 44),
        w:Math.max(340, Math.round(maxX - minX + 36)),
        h:Math.max(220, Math.round(maxY - minY + 72)),
        title:'智能分组',
        items:[],
        images:[],
        created_at:Date.now()
    });
    canvasState.nodes.push(group);
    // 图片成员吸收进分组网格，提示词/循环作为成员节点；随后自动整理。
    groupable.forEach(node => addNodeToSmartGroup(group, node));
    arrangeSmartGroupMembers(group, {skipUndo:true});
    finishSmartNodeHumanEdit(action);
    canvasState.selectedIds = [];
    canvasState.selectedId = group.id;
    canvasState.selectedImage = {nodeId:'', index:-1};
    render();
    scheduleSave();
}
function ungroupNode(groupId){
    const group = canvasState.nodes.find(n => n.id === groupId);
    if(!group) return false;
    // 释放智能分组：把收进卡片的图片重新拆成独立图片节点（平铺在分组原位置），提示词/循环成员原地保留，再删除分组容器。
    if(isSmartGroupNode(group)){
        pushUndo();
        const action = beginSmartNodeInputEdit(smartHumanRelatedTargets([groupId]), ['items']);
        const memberIds = smartGroupMembers(group).map(m => m.id);
        const groupImages = (group.images || []).filter(img => img?.url);
        let created = [];
        if(groupImages.length){
            const pad = SMART_GROUP_LAYOUT.PADDING;
            const gap = SINGLE_IMAGE_LAYOUT.UNGROUP_GAP;
            const count = groupImages.length;
            // 列数与批量网格规范一致（getBatchThumbGridSize 单一数据源）
            const cols = getBatchThumbGridSize(count).cols;
            // 解组后每张图片恢复原比例，参考宽度 136px
            const sizes = groupImages.map(img => {
                // 从图片数据解析比例（mediaLayoutSize 读 natural_w/width/w/layout_w/preview_w）
                const layoutSize = mediaLayoutSize(img);
                const aspect = layoutSize.width > 0 && layoutSize.height > 0
                    ? {w:Math.max(1, Math.round(layoutSize.width)), h:Math.max(1, Math.round(layoutSize.height))}
                    : BATCH_THUMB.ASPECT;
                return getUngroupedImageSize(aspect);
            });
            // 每列最大宽 / 每行最大高作为步长，混比例图片也能整齐对齐
            const colWidths = new Array(cols).fill(0);
            const rowsCount = Math.ceil(count / cols);
            const rowHeights = new Array(rowsCount).fill(0);
            sizes.forEach((size, index) => {
                const col = index % cols;
                const row = Math.floor(index / cols);
                colWidths[col] = Math.max(colWidths[col], size.w);
                rowHeights[row] = Math.max(rowHeights[row], size.h);
            });
            created = groupImages.map((img, index) => {
                const col = index % cols;
                const row = Math.floor(index / cols);
                const size = sizes[index];
                const x = Math.round(Number(group.x || 0) + pad + colWidths.slice(0, col).reduce((sum, w) => sum + w + gap, 0));
                const y = Math.round(Number(group.y || 0) + pad + rowHeights.slice(0, row).reduce((sum, h) => sum + h + gap, 0));
                const node = canvasCore.smartNewNodeOwnership({id:uid('smart'), type:NODE_TYPE_IMAGE, x, y, w:size.w, h:size.h, title:'Image', images:[stripImageGenerationMeta({...img})], scale:MEDIA_NODE_DEFAULT_SCALE, created_at:Date.now()});
                inheritNodeMetaFromImage(node);
                clearDetachedRunInputRefs(node);
                return node;
            });
        }
        canvasState.nodes = canvasState.nodes.filter(n => n.id !== groupId); if(canvas) canvas.nodes = canvasState.nodes;
        canvasState.nodes.push(...created);
        if(canvas) canvas.connections = (canvas.connections || []).filter(c => c.from !== groupId && c.to !== groupId);
        canvasState.nodes.forEach(node => {
            if(Array.isArray(node.inputNodeIds)) node.inputNodeIds = node.inputNodeIds.filter(id => id !== groupId);
            if(isSmartGroupNode(node) && Array.isArray(node.items)) node.items = node.items.filter(id => id !== groupId);
        });
        finishSmartNodeHumanEdit(action);
        canvasState.selectedIds = [...created.map(n => n.id), ...memberIds].filter(id => canvasState.nodes.some(n => n.id === id));
        canvasState.selectedId = canvasState.selectedIds.length === 1 ? canvasState.selectedIds[0] : '';
        canvasState.selectedImage = {nodeId:'', index:-1};
        render();
        scheduleSave();
        return true;
    }
    if(!Array.isArray(group.images) || group.images.length < 2) return false;
    pushUndo();
    const action = beginSmartNodeInputEdit(smartHumanRelatedTargets([groupId]));
    const layout = imageLayout(group.images || [], nodeScale(group), group);
    const pad = 16;
    const gap = 8;
    const cell = Math.max(28, Math.round(layout.thumb || 96));
    const created = (group.images || []).map((img, index) => {
        const col = index % Math.max(1, layout.cols || 1);
        const row = Math.floor(index / Math.max(1, layout.cols || 1));
        const size = thumbDisplaySize(img, cell);
        const x = Math.round(Number(group.x || 0) + pad + col * (cell + gap) + Math.max(0, (cell - size.width) / 2));
        const y = Math.round(Number(group.y || 0) + pad + row * (cell + gap) + Math.max(0, (cell - size.height) / 2));
        const node = canvasCore.smartNewNodeOwnership({
            id:uid('smart'),
            type:NODE_TYPE_IMAGE,
            x,
            y,
            w:size.width,
            h:size.height,
            title:'Image',
            images:[stripImageGenerationMeta({...img})],
            scale:MEDIA_NODE_DEFAULT_SCALE,
            created_at:Date.now()
        });
        inheritNodeMetaFromImage(node);
        clearDetachedRunInputRefs(node);
        return node;
    });
    canvasState.nodes = canvasState.nodes.filter(n => n.id !== groupId); if(canvas) canvas.nodes = canvasState.nodes;
    canvasState.nodes.push(...created);
    if(canvas) canvas.connections = (canvas.connections || []).filter(c => c.from !== groupId && c.to !== groupId);
    canvasState.nodes.forEach(node => {
        if(Array.isArray(node.inputNodeIds)){
            node.inputNodeIds = node.inputNodeIds.filter(inputId => inputId !== groupId);
        }
    });
    finishSmartNodeHumanEdit(action);
    canvasState.selectedIds = created.map(node => node.id);
    canvasState.selectedId = canvasState.selectedIds.length === 1 ? canvasState.selectedIds[0] : '';
    canvasState.selectedImage = {nodeId:'', index:-1};
    render();
    scheduleSave();
    return true;
}
function mergeImageNodesIntoGroup(sourceId, targetId){
    const source = canvasState.nodes.find(n => n.id === sourceId);
    const target = canvasState.nodes.find(n => n.id === targetId);
    if(!source || !target || source.id === target.id || isIndependentGroupCard(source) || isIndependentGroupCard(target)) return false;
    if(!(source.images || []).length || !(target.images || []).length) return false;
    const sourceImages = (source.images || []).map(img => stripImageGenerationMeta({...img}));
    target.images = [...(target.images || []).map(img => stripImageGenerationMeta(img)), ...sourceImages];
    target.title = 'Group';
    if(!Number.isFinite(Number(target.scale)) || Number(target.scale) === MEDIA_NODE_DEFAULT_SCALE) target.scale = MEDIA_GROUP_DEFAULT_SCALE;
    delete target.w;
    delete target.h;
    rerouteSmartConnections(source.id, target.id);
    canvasState.nodes = canvasState.nodes.filter(n => n.id !== source.id); if(canvas) canvas.nodes = canvasState.nodes;
    canvasState.selectedIds = [];
    canvasState.selectedId = target.id;
    canvasState.selectedImage = {nodeId:'', index:-1};
    return true;
}
function smartGroupTargetForDraggedNode(draggedNode, originalGroups=[], point=null){
    if(!draggedNode || isIndependentGroupCard(draggedNode, originalGroups)) return null;
    const r = nodeRect(draggedNode);
    // 回到自己的组只算移动；被整体拖动的组也不是另一个落点。
    const excluded = new Set([draggedNode.id, ...(dragState?.groupIds || []), ...originalGroups]);
    const cx = point?.x ?? (r.x + r.width / 2);
    const cy = point?.y ?? (r.y + r.height / 2);
    const groups = canvasState.nodes
        .filter(node => isSmartGroupNode(node) && !excluded.has(node.id))
        .map(group => ({group, rect:nodeRect(group)}))
        .filter(item => cx >= item.rect.x && cx <= item.rect.x + item.rect.width && cy >= item.rect.y && cy <= item.rect.y + item.rect.height);
    if(!groups.length) return null;
    groups.sort((a, b) => (canvasState.nodes.indexOf(b.group) - canvasState.nodes.indexOf(a.group)));
    const group = groups[0].group;
    return isIndependentGroupCard(group) ? null : group;
}
function pointInSmartFrame(point, rect){
    return point.x >= rect.x && point.x <= rect.x + rect.width && point.y >= rect.y && point.y <= rect.y + rect.height;
}
function ctrlMemberDrop(node, point){
    if(!dragState.ctrlGroup || dragState.groupIds.length !== 1) return null;
    const memberships = dragState.imageMemberships?.filter(({card}) => card.id === node?.id) || [];
    if(!memberships.length) return null;
    // #547: use the starting frame; an unsized frame follows its card during the gesture.
    if(memberships.some(({rect}) => pointInSmartFrame(point, rect))) return {};
    const frames = memberships.map(({frame}) => frame);
    const frameIds = frames.map(frame => frame.id);
    const group = smartGroupTargetForDraggedNode(node, frameIds, point);
    if(group) return {group};
    const excluded = [...frameIds, ...frames.flatMap(frame => frame.items || [])];
    const target = rectOverlapNode(node.id, point.x, point.y, 0, 0, excluded);
    if(!canAutoConnectDraggedNode(node, target)) return {};
    const canMerge = (node.images || []).length && (target.images || []).length > 1 &&
        !isIndependentGroupCard(node) && !isIndependentGroupCard(target);
    return canMerge ? {merge:target} : {connect:target};
}
function addDraggedNodesToSmartGroup(draggedNodes, group){
    if(!isSmartGroupNode(group) || isIndependentGroupCard(group) || (draggedNodes || []).some(node => isIndependentGroupCard(node))) return false;
    const list = (draggedNodes || []).filter(n => n && n.id !== group.id);
    if(!list.length) return false;
    // #148: 过滤掉不能进组的节点类型（agent/conversation/local-edit/agent-task），并 toast 提示。
    const groupable = list.filter(n => isSmartGroupableNode(n));
    if(list.some(n => !isSmartGroupableNode(n))){ toast(tr('smart.groupUnsupportedType')); }
    if(!groupable.length) return false;
    let added = false;
    groupable.forEach(n => {
        if(addNodeToSmartGroup(group, n)) added = true;
    });
    if(!added) return false;
    // 提示词/循环成员入组后自动整理成网格（图片已收进卡片网格，自动平铺）。
    arrangeSmartGroupMembers(group, {skipUndo:true});
    canvasState.selectedIds = [];
    // 图片被吸收进分组（原节点已删除），统一选中目标分组；仅当单个提示词/循环节点拖入时保持选中它。
    const survivingSingle = list.length === 1 && canvasState.nodes.some(n => n.id === list[0].id) ? list[0].id : '';
    canvasState.selectedId = survivingSingle || group.id;
    canvasState.selectedImage = {nodeId:'', index:-1};
    return true;
}
function closeCreateMenu(){
    createMenu?.classList.remove('open');
    canvasState.createMenuGroupId = '';
}
function openCreateMenu(event, options={}){
    if(!createMenu) return;
    createMenuPoint = screenToWorld(event);
    canvasState.createMenuGroupId = options.groupId || '';
    // #256：右键图片节点时记下源节点，并让「提取文字」卡片可见（其余入口隐藏它）。
    canvasState.createMenuImageNodeId = options.imageNodeId || '';
    const ocrCard = createMenu.querySelector('[data-create-type="ocr"]');
    if(ocrCard) ocrCard.hidden = !options.imageNodeId;
    // #253：节点操作卡——重命名（右键落在节点上才可见）+ 整理排版（选中 >=2 才可见）。
    const renameCard = createMenu.querySelector('[data-create-type="rename"]');
    const tidyCard = createMenu.querySelector('[data-create-type="tidy"]');
    const opVisibility = FireflyQuickEdit.operationCardVisibility({
        nodeId: options.imageNodeId || options.groupId || '',
        nodeCount: selectedNodeIds().length,
    });
    if(renameCard) renameCard.hidden = !opVisibility.rename;
    if(tidyCard) tidyCard.hidden = !opVisibility.tidy;
    // #323 票 E：「参考框」切换卡——仅右键智能分组时可见；文案按当前 refFrame 态切换。
    const refFrameCard = createMenu.querySelector('[data-create-type="ref-frame"]');
    if(refFrameCard){
        const refGroup = options.groupId ? canvasState.nodes.find(n => n.id === options.groupId) : null;
        const isRefGroup = isSmartGroupNode(refGroup) && (!isSmartLayoutFrame(refGroup) || refGroup.refFrame);
        refFrameCard.hidden = !isRefGroup;
        if(isRefGroup){
            const refTitleEl = refFrameCard.querySelector('.create-card-title');
            if(refTitleEl) refTitleEl.textContent = refGroup.refFrame ? '取消参考框' : '设为参考框';
        }
    }
    createMenu.style.left = '14px';
    createMenu.style.top = '14px';
    createMenu.classList.add('open');
    const menuRect = createMenu.getBoundingClientRect();
    const w = Math.max(1, menuRect.width);
    const h = Math.max(1, menuRect.height);
    const left = Math.max(14, Math.min(window.innerWidth - w - 14, event.clientX + 8));
    const top = Math.max(14, Math.min(window.innerHeight - h - 14, event.clientY + 8));
    createMenu.style.left = `${left}px`;
    createMenu.style.top = `${top}px`;
    refreshIcons();
}
shell.addEventListener('mousedown', e => {
    if(!zoomPreviewState) return;
    if(e.button !== 0) return;
    if(e.target.closest('.composer,.smart-settings-modal,.smart-settings,.smart-back,.asset-panel,.asset-toggle,.smart-log-toggle,.smart-shortcut-toggle,.log-modal,.shortcut-modal,.image-edit-modal,.create-menu,.smart-minimap')) return;
    e.preventDefault();
    e.stopPropagation();
}, true);
shell.addEventListener('click', e => {
    if(!zoomPreviewState) return;
    if(e.button !== 0) return;
    if(e.target.closest('.composer,.smart-settings-modal,.smart-settings,.smart-back,.asset-panel,.asset-toggle,.smart-log-toggle,.smart-shortcut-toggle,.log-modal,.shortcut-modal,.image-edit-modal,.create-menu,.smart-minimap')) return;
    e.preventDefault();
    e.stopPropagation();
    const nodeEl = e.target.closest('.image-node');
    if(nodeEl?.dataset?.id) exitZoomPreviewToNode(nodeEl.dataset.id);
    else exitZoomPreview(screenToWorld(e));
}, true);
shell.onmousedown = e => {
    if(zoomPreviewState && e.button === 0 && !e.target.closest('.composer,.smart-settings-modal,.smart-settings,.smart-back,.asset-panel,.asset-toggle,.smart-log-toggle,.smart-shortcut-toggle,.log-modal,.shortcut-modal,.image-edit-modal,.create-menu,.smart-minimap')) return;
    // #317：中键平移对节点内部也生效（消息区起手 pan）；左键维持原逻辑：节点内不触发背景平移
    const inChrome = e.target.closest('.image-node,.composer,.smart-settings-modal,.smart-settings,.smart-back,.asset-panel,.asset-toggle,.smart-log-toggle,.smart-shortcut-toggle,.log-modal,.shortcut-modal,.create-menu,.smart-minimap');
    if(inChrome){
        if(e.button !== 1) return;
        if(e.target.closest('select,input,textarea,button,.node-resize-handle,.node-port,.mini-x,.thumb-item')) return;
    }
    closeCreateMenu();
    if(e.button === 0 && e.shiftKey){
        e.preventDefault();
        didPan = false;
        connectionEraseState = {started:false, count:0, indices:new Set(), lastX:e.clientX, lastY:e.clientY, trail:[]};
        shell.classList.add('connection-erasing');
        updateConnectionEraseTrail(e);
        eraseConnectionsAtPoint(e);
        return;
    }
    const selectionMode = isRKeyDown ? 'replace' : nodeSelectionModifier(e);
    if(e.button === 0 && selectionMode){
        beginSelection(e, selectionMode);
        return;
    }
    if(e.button !== 0 && e.button !== 1) return;
    e.preventDefault();
    didPan = false;
    panState = {button:e.button, startX:e.clientX, startY:e.clientY, ox:viewport.x, oy:viewport.y};
    shell.classList.add('panning');
};
shell.oncontextmenu = e => {
    if((e.ctrlKey || e.metaKey) || isRKeyDown){
        e.preventDefault();
        e.stopPropagation();
        return;
    }
    if(didPan || e.target.closest('.composer,.smart-settings-modal,.smart-settings,.smart-back,.asset-panel,.asset-toggle,.smart-log-toggle,.smart-shortcut-toggle,.log-modal,.shortcut-modal,.image-edit-modal,.create-menu,.smart-minimap')) return;
    if(document.getElementById('imageEditModal')?.classList.contains('open')) return;
    e.preventDefault();
    e.stopPropagation();
    const groupEl = e.target.closest('.image-node.smart-group-node');
    if(groupEl?.dataset?.id){
        canvasState.selectedId = groupEl.dataset.id;
        canvasState.selectedIds = [];
        canvasState.selectedImage = {nodeId:'', index:-1};
        openCreateMenu(e, {groupId:groupEl.dataset.id});
        return;
    }
    // #256：右键图片节点 → 打开创建菜单（带 imageNodeId，「提取文字」卡片可见）。
    const imageNodeEl = e.target.closest('.image-node');
    if(imageNodeEl?.dataset?.id){
        canvasState.selectedId = imageNodeEl.dataset.id;
        canvasState.selectedIds = [];
        canvasState.selectedImage = {nodeId: imageNodeEl.dataset.id, index: -1};
        openCreateMenu(e, {imageNodeId: imageNodeEl.dataset.id});
        return;
    }
    openCreateMenu(e);
};
shell.ondblclick = e => {
    if(didPan || e.target.closest('.image-node,.composer,.smart-settings-modal,.smart-settings,.smart-back,.asset-panel,.asset-toggle,.smart-log-toggle,.smart-shortcut-toggle,.log-modal,.shortcut-modal,.image-edit-modal,.create-menu')) return;
    if(document.getElementById('imageEditModal')?.classList.contains('open')) return;
    e.preventDefault();
    openCreateMenu(e);
};
shell.onclick = e => {
    if(selectionJustFinished) return;
    if(didPan || e.target.closest('.image-node,.composer,.smart-settings-modal,.smart-settings,.smart-back,.asset-panel,.asset-toggle,.smart-log-toggle,.smart-shortcut-toggle,.log-modal,.shortcut-modal,.image-edit-modal,.create-menu')) return;
    if(document.getElementById('imageEditModal')?.classList.contains('open')) return;
    closeCreateMenu();
    clearSelection();
    render();
};
minimap?.addEventListener('mousedown', e => {
    if(e.button !== 0) return;
    if(e.target.closest?.('#smartArrangeBtn')) return;
    e.preventDefault();
    e.stopPropagation();
    smartMinimapDrag = true;
    centerViewportOnWorldPoint(minimapEventToWorld(e));
});
smartArrangeBtn?.addEventListener('mousedown', e => e.stopPropagation());
smartArrangeBtn?.addEventListener('click', e => {
    e.preventDefault();
    e.stopPropagation();
    arrangeSelectedSmartNodes();
});

// Excel 导出：选中节点输出媒体 → zip 下载（issue #53）
async function exportSelectedSmartNodes(){
    const ids = selectedNodeIds();
    if(!ids || !ids.length){
        toast(tr('smart.exportNoSelection'));
        return;
    }
    const projectId = (typeof canvas !== 'undefined' && (canvas?.project_id || canvas?.project)) || sourceProjectId || canvasId || '';
    if(!projectId){
        toast(tr('smart.exportNoProject'));
        return;
    }
    try{
        const res = await fetch('/api/excel/export-zip', {
            method: 'POST',
            headers: {'Content-Type': 'application/json'},
            body: JSON.stringify({project_id: projectId, node_ids: ids}),
        });
        if(!res.ok){
            let detail = res.status;
            try{
                const j = await res.json();
                detail = j?.detail || j?.message || detail;
            }catch(e){ /* #348: 非 JSON 错误体，detail 回落 HTTP 状态码，下一行 toast 仍会提示 */ }
            toast(`${tr('smart.exportFailed')}: ${detail}`);
            return;
        }
        const { blob } = await canvasReceiveBlob(res);
        downloadBlobAsZip(blob, `excel_export_${Date.now()}.zip`);
    }catch(err){
        toast(`${tr('smart.exportFailed')}: ${err?.message || err}`);
    }
}
const smartExcelExportBtn = document.getElementById('smartExcelExportBtn');
smartExcelExportBtn?.addEventListener('mousedown', e => e.stopPropagation());
smartExcelExportBtn?.addEventListener('click', e => {
    e.preventDefault();
    e.stopPropagation();
    exportSelectedSmartNodes();
});
// #53/#58：星标 → 收集/导出。已标记图片面板内的「导出星标节点」：
// 目录留空 = 浏览器 zip 下载；填服务器目录（项目库根之下）= 按任务 ID 命名写入服务器目录。
// #206：导出打标按图片粒度——收集星标图片的资源标识（asset_ids）交给导出接口筛选；
// 不再收集「含星标图的节点 ID 列表」（那会把同节点未打标的图也一起导出）。
// 节点粒度的全量导出是「导出选中节点」的职责，两条语义各管各的。
function markedAssetIdsForExport(){
    const out = [];
    (getMarkedAssetIds() || []).forEach(id => {
        const s = String(id || '');
        if(s && !out.includes(s)) out.push(s);
    });
    return out;
}
// #223：落盘交给下载模块。固定 4000ms 撤销 blob URL 会把大 zip 截断成 0 字节；
// canvasSaveBlobAsFile 按体积给撤销窗口。
function downloadBlobAsZip(blob, filename){
    canvasSaveBlobAsFile(blob, filename);
}
function renderMarkedExportFiles(files, dir){
    const el = document.getElementById('smartMarkedExportFiles');
    if(!el) return;
    if(!files?.length){ el.hidden = true; el.innerHTML = ''; return; }
    el.innerHTML = files.map(f => {
        const name = String(f).split(/[\\/]/).pop();
        return `<div class="smart-marked-export-file" title="${escapeAttr(f)}"><svg class="ico" aria-hidden="true"><use href="#i-check"/></svg><span>${escapeHtml(name)}</span></div>`;
    }).join('');
    el.hidden = false;
    refreshIcons(el);
}
async function exportMarkedSmartNodes(){
    const projectId = (typeof canvas !== 'undefined' && (canvas?.project_id || canvas?.project)) || sourceProjectId || canvasId || '';
    if(!projectId){ toast(tr('smart.exportNoProject')); return; }
    const assetIds = markedAssetIdsForExport();
    if(!assetIds.length){ toast(tr('smart.exportNoMarked')); return; }
    const dir = String(document.getElementById('smartMarkedExportDir')?.value || '').trim();
    const btn = document.getElementById('smartMarkedExportBtn');
    if(btn){ btn.disabled = true; btn.setAttribute('aria-busy', 'true'); }
    try{
        const res = await fetch('/api/excel/export-zip', {
            method: 'POST',
            headers: {'Content-Type': 'application/json'},
            body: JSON.stringify(dir ? {project_id: projectId, asset_ids: assetIds, export_dir: dir} : {project_id: projectId, asset_ids: assetIds}),
        });
        if(!res.ok){
            let detail = res.status;
            try{ const j = await res.json(); detail = j?.detail || j?.message || detail; }catch(e){ /* #348: 非 JSON 错误体，detail 回落 HTTP 状态码，下一行 toast 仍会提示 */ }
            toast(`${tr('smart.exportFailed')}: ${detail}`);
            return;
        }
        if(dir){
            const j = await res.json().catch(() => null);
            renderMarkedExportFiles(j?.files || [], dir);
            toast(trf('smart.exportDone', {n: (j?.files || []).length || 0}));
        } else {
            const { blob } = await canvasReceiveBlob(res);
            downloadBlobAsZip(blob, `excel_marked_${Date.now()}.zip`);
            toast(tr('smart.exportZipOk'));
        }
    }catch(err){
        toast(`${tr('smart.exportFailed')}: ${err?.message || err}`);
    }finally{
        if(btn){ btn.disabled = false; btn.removeAttribute('aria-busy'); }
    }
}
// #89：已标记图片面板（工具栏星标钮）。
document.getElementById('smartMarkedToggle')?.addEventListener('mousedown', e => e.stopPropagation());
document.getElementById('smartMarkedToggle')?.addEventListener('click', e => {
    e.preventDefault();
    e.stopPropagation();
    toggleSmartMarkedPanel();
});
document.getElementById('smartMarkedClose')?.addEventListener('click', e => {
    e.preventDefault();
    e.stopPropagation();
    toggleSmartMarkedPanel(false);
});
document.getElementById('smartMarkedRecords')?.addEventListener('click', e => {
    e.preventDefault();
    e.stopPropagation();
    // #228：打包回执只闪一次就没了。这里给一个本机回查入口，
    // 记录由 canvas-download.js 落在 localStorage（canvasDownloadRecords）。
    const box = document.getElementById('smartMarkedRecordsList');
    if(!box) return;
    if(box.hidden){
        box.innerHTML = canvasDownloadRecordsHtml();
        box.hidden = false;
    }else{
        box.hidden = true;
    }
});
document.getElementById('smartMarkedDownloadAll')?.addEventListener('click', e => {
    e.preventDefault();
    e.stopPropagation();
    const items = markedImageItems();
    if(!items.length){ toast(tr('smart.markedEmpty')); return; }
    void zipDownloadImageItems('marked-images', items);
});
// #53/#58：已标记面板「导出星标节点」（目录输入 + 导出）。
document.getElementById('smartMarkedExportBtn')?.addEventListener('mousedown', e => e.stopPropagation());
document.getElementById('smartMarkedExportBtn')?.addEventListener('click', e => {
    e.preventDefault();
    e.stopPropagation();
    void exportMarkedSmartNodes();
});
function resizeImageAspect(node, element, rect){
    if(node.type !== NODE_TYPE_IMAGE) return 0;
    const selected = canvasState.selectedImage;
    const index = selected.nodeId === node.id && node.images?.[selected.index] ? selected.index : 0;
    const image = node.images?.[index];
    if(!image || mediaKindForItem(image) !== 'image') return 0;
    // 批量生成比例和预览尺寸都可能与当前原图不同。
    const original = element.querySelector(`[data-image-index="${index}"] img`);
    const loadedOriginal = original && !isSmartPreviewImage(original) ? original : null;
    for(const [w,h] of [[image.natural_w,image.natural_h], [loadedOriginal?.naturalWidth,loadedOriginal?.naturalHeight], [image.width,image.height]]){
        const ratio = Number(w) / Number(h);
        if(Number(w) > 0 && Number(h) > 0 && Number.isFinite(ratio) && ratio > 0) return ratio;
    }
    return rect.width / rect.height;
}
function updateImageHandleResize(node, state, shiftKey){
    const {startX,startY,startW,startH,imageAspect,pointer} = state;
    const dx = (pointer.x - startX) / viewport.scale;
    const dy = (pointer.y - startY) / viewport.scale;
    const minSize = 48;
    let w = Math.max(minSize, Math.round(startW + dx));
    let h = Math.max(minSize, Math.round(startH + dy));
    if(shiftKey){
        // 锁定、解除锁定都从起始框重算；钳制主边后再推导另一边，避免触底时丢失比例。
        const width = Math.abs(dx / startW) >= Math.abs(dy / startH) ? startW + dx : (startH + dy) * imageAspect;
        w = Math.max(minSize, minSize * imageAspect, width);
        h = Math.max(minSize, w / imageAspect);
    }
    if(!dx && !dy && (!shiftKey || (Math.abs(w - startW) < 1e-6 && Math.abs(h - startH) < 1e-6))){
        if(!state.moved) return;
        for(const [key,value] of Object.entries(state.startSize)){
            if(value === undefined) delete node[key]; else node[key] = value;
        }
    } else {
        node.w = w;
        node.h = h;
        node.scale = 1;
    }
    state.moved = true;
    updateNodeElementDuringResize(node);
}
function updateImageResizeModifier(shiftKey){
    if(!resizeState?.imageAspect) return false;
    const node = canvasState.nodes.find(n => n.id === resizeState.id);
    if(node) updateImageHandleResize(node, resizeState, shiftKey);
    return true;
}
window.onmousemove = e => {
    lastMouseWorld = screenToWorld(e);
    if(smartMinimapDrag){
        e.preventDefault();
        centerViewportOnWorldPoint(minimapEventToWorld(e));
        return;
    }
    if(connectionEraseState){
        e.preventDefault();
        updateConnectionEraseTrail(e);
        eraseConnectionsAlongPointer(e);
        return;
    }
    if(portDragState){
        e.preventDefault();
        const p = screenToWorld(e);
        portDragState.currentWorld = p;
        portDragState.moved = true;
        const hitEl = document.elementFromPoint(e.clientX, e.clientY);
        const portEl = hitEl?.closest?.('.node-port');
        const nodeEl = portEl?.closest?.('.image-node') || hitEl?.closest?.('.image-node');
        let targetId = '', targetPort = '';
        if(nodeEl && nodeEl.dataset.id && nodeEl.dataset.id !== portDragState.fromId){
            targetId = nodeEl.dataset.id;
            if(portEl){
                targetPort = portEl.dataset.port;
            } else {
                const rect = nodeEl.getBoundingClientRect();
                targetPort = (e.clientX - rect.left) < rect.width / 2 ? 'in' : 'out';
            }
            const compatible = (portDragState.fromPort === 'out' && targetPort === 'in') || (portDragState.fromPort === 'in' && targetPort === 'out');
            if(!compatible){ targetId = ''; targetPort = ''; }
        }
        portDragState.hoverTargetId = targetId;
        portDragState.hoverPort = targetPort;
        updatePortDragVisual();
        return;
    }
    if(promptResizeState){
        e.preventDefault();
        const dy = e.clientY - promptResizeState.startY;
        const target = clampPromptManualHeight(promptResizeState.startH + dy);
        if(promptResizeState.mode === 'expanded'){
            const naturalBase = Math.max(composerPromptView.manualHeight, promptNaturalHeight());
            composerPromptView.expandedExtra = Math.max(0, target - naturalBase);
            composerPromptView.expandedHeight = setPromptEditorHeight(Math.max(naturalBase, target));
        } else {
            settings.promptH = target;
            composerPromptView.manualHeight = target;
            composerPromptView.autosizeDisabled = true;
            setPromptEditorHeight(target);
            persistActiveSmartSettings();
        }
        const node = activeComposerNode();
        if(node) positionComposerForNode(node);
        return;
    }
    if(selectionState){
        e.preventDefault();
        updateSelectionBox(e);
        return;
    }
    if(previewCompareDrag){
        e.preventDefault();
        setPreviewComparePos(e.clientX);
        return;
    }
    if(previewPanDrag){
        const stage = document.getElementById('previewStage');
        previewPan = {
            x:previewPanDrag.startX + (e.clientX - previewPanDrag.clientX),
            y:previewPanDrag.startY + (e.clientY - previewPanDrag.clientY)
        };
        stage?.classList.add('panning');
        applyPreviewTransform();
        return;
    }
    if(imageEditPanDrag){
        const stage = document.getElementById('imageEditStage');
        if(stage){
            stage.scrollLeft = imageEditPanDrag.scrollLeft - (e.clientX - imageEditPanDrag.clientX);
            stage.scrollTop = imageEditPanDrag.scrollTop - (e.clientY - imageEditPanDrag.clientY);
        }
        return;
    }
    if(cropDrag && cropState){
        const dx = e.clientX - cropDrag.sx;
        const dy = e.clientY - cropDrag.sy;
        if(cropDrag.mode === 'move'){
            cropState.x = cropDrag.start.x + dx;
            cropState.y = cropDrag.start.y + dy;
        } else if(cropDrag.mode === 'image'){
            cropState.x = cropDrag.start.x + dx;
            cropState.y = cropDrag.start.y + dy;
        } else if(String(cropDrag.mode || '').startsWith('outpaint-')){
            resizeOutpaintFromDrag(dx, dy);
        } else {
            resizeCropFromDrag(dx, dy);
        }
        clampCrop();
        renderCropBox();
        return;
    }
    if(resizeState){
        const node = canvasState.nodes.find(n => n.id === resizeState.id);
        if(!node) return;
        if(resizeState.imageAspect){
            resizeState.pointer = {x:e.clientX, y:e.clientY};
            updateImageHandleResize(node, resizeState, e.shiftKey);
            return;
        }
        const dx = (e.clientX - resizeState.startX) / viewport.scale;
        const dy = (e.clientY - resizeState.startY) / viewport.scale;
        if(dx === 0 && dy === 0 && !resizeState.moved) return;
        resizeState.moved = true;
        const minW = node.type === NODE_TYPE_PROMPT ? 260 : node.type === NODE_TYPE_LOOP ? 252 : node.type === NODE_TYPE_AGENT ? 330 : node.type === NODE_TYPE_TASK ? 280 : node.type === NODE_TYPE_LOCAL_EDIT ? 360 : node.type === NODE_TYPE_GROUP ? SMART_GROUP_MIN_WIDTH : 48;
        // 拖拽预览阶段就用内容最小高度钳制，使拖拽中即不低于 min，松手后尺寸与拖拽末态一致（不跳变）
        const minH = node.type === NODE_TYPE_PROMPT ? promptNodeMinHeight(node) : node.type === NODE_TYPE_LOOP ? smartLoopHeight(node) : node.type === NODE_TYPE_AGENT ? 270 : node.type === NODE_TYPE_TASK ? 210 : node.type === NODE_TYPE_LOCAL_EDIT ? 360 : node.type === NODE_TYPE_GROUP ? SMART_GROUP_MIN_HEIGHT : 48;
        if(resizeState.frameRect){
            freezeIndependentSmartGroupGeometry(node, resizeState.frameRect);
            node.w = Math.max(minW, Math.round(resizeState.startW + dx));
            node.h = Math.max(minH, Math.round(resizeState.startH + dy));
            updateNodeElementDuringResize(node);
            return;
        }
        if(node.type === NODE_TYPE_GROUP && smartGroupOwnedImageRefs(node).length){
            // 图片分组：和普通节点一样直接改 w/h，缩略图网格按新尺寸实时重排。不要走下面的“成员缩放”那套，
            // 否则拖动过程里会按成员包围盒/缩放比例收缩，松手才回到拖动宽度（用户反馈的“变宽时先缩小”）。
            node.w = Math.max(minW, Math.round(resizeState.startW + dx));
            node.h = Math.max(minH, Math.round(resizeState.startH + dy));
            if(smartGroupCompactMembers(node).length) arrangeSmartGroupMembers(node, {skipUndo:true, syncDom:true});
            updateNodeElementDuringResize(node);
            return;
        }
        if(node.type === NODE_TYPE_GROUP){
            // 分组当“画布中的画布”：拖手柄按宽度方向算出统一缩放比例，组内所有成员（图片+提示词）按相对手势
            // 起点的快照整体缩放+重排，然后把分组框自动收紧到成员的包围盒——盒子始终贴合内容，右侧不会留空白。
            const startZoom = resizeState.startZoom || 1;
            // 目标框宽 = 手柄拖出的框宽；缩放映射以“贴合内容的框宽”为基准，保证两个阶段都线性跟随手柄、衔接连续。
            const targetW = resizeState.startW + dx;
            const fitBase = resizeState.contentFitW || resizeState.startW || 1;
            const desiredZoom = startZoom * (targetW / fitBase);
            // 成员缩放上限 SMART_GROUP_MAX_MEMBER_ZOOM（默认 1=原始尺寸）：到上限就不再放大成员，改为让分组框继续扩大。
            const effectiveZoom = Math.max(0.2, Math.min(SMART_GROUP_MAX_MEMBER_ZOOM, desiredZoom));
            const memberRatio = effectiveZoom / startZoom;
            const capped = desiredZoom > SMART_GROUP_MAX_MEMBER_ZOOM;
            node._memberZoom = effectiveZoom;
            const gx = Number(node.x) || 0, gy = Number(node.y) || 0;
            const SMART_GROUP_PAD = 16;
            let maxRight = gx, maxBottom = gy, hasMember = false;
            (resizeState.members || []).forEach(snap => {
                const member = canvasState.nodes.find(n => n.id === snap.id);
                if(!member) return;
                hasMember = true;
                member.x = gx + (snap.sx - gx) * memberRatio;
                member.y = gy + (snap.sy - gy) * memberRatio;
                member.w = Math.max(40, Math.round(snap.sw * memberRatio));
                member.h = Math.max(40, Math.round(snap.sh * memberRatio));
                if(snap.isImage) member.scale = 1;
                maxRight = Math.max(maxRight, member.x + member.w);
                maxBottom = Math.max(maxBottom, member.y + member.h);
                const memberEl = world.querySelector(`.image-node[data-id="${CSS.escape(member.id)}"]`);
                if(memberEl){
                    memberEl.style.left = `${member.x}px`;
                    memberEl.style.top = `${member.y}px`;
                }
                updateNodeElementDuringResize(member);
            });
            if(capped || !hasMember){
                // 成员已到上限（或空分组）：分组框随手柄继续扩大，成员不再放大。
                node.w = Math.max(minW, Math.round(resizeState.startW + dx));
                node.h = Math.max(minH, Math.round(resizeState.startH + dy));
            } else {
                // 未到上限：分组框收紧到成员包围盒，贴合内容无空白。
                node.w = Math.max(minW, Math.round(maxRight - gx + SMART_GROUP_PAD));
                node.h = Math.max(minH, Math.round(maxBottom - gy + SMART_GROUP_PAD));
            }
            node.scale = 1;
            updateNodeElementDuringResize(node);
            return;
        }
        node.w = Math.max(minW, Math.round(resizeState.startW + dx));
        node.h = Math.max(minH, Math.round(resizeState.startH + dy));
        node.scale = 1;
        updateNodeElementDuringResize(node);
        return;
    }
    if(llmInstructionResizeState){
        const node = canvasState.nodes.find(n => n.id === llmInstructionResizeState.id);
        if(!node) return;
        const dy = (e.clientY - llmInstructionResizeState.startY) / viewport.scale;
        if(dy === 0 && !llmInstructionResizeState.moved) return;
        llmInstructionResizeState.moved = true;
        const newInstrH = Math.max(PROMPT_LLM_INSTRUCTION_MIN_H, Math.min(PROMPT_LLM_INSTRUCTION_MAX_H, Math.round(llmInstructionResizeState.startH + dy)));
        node.llmInstructionHeight = newInstrH;
        // 只把“指令框的高度变化量”叠加到节点总高度上，保留用户手动拉大的上方区域，避免上方被重置变小。
        node.h = Math.max(promptNodeExpandedHeight(node), Math.round(llmInstructionResizeState.startNodeH + (newInstrH - llmInstructionResizeState.startH)));
        node.w = Math.max(Number(node.w) || 0, 316);
        node.scale = 1;
        updateNodeElementDuringResize(node);
        const ta = world.querySelector(`.image-node[data-id="${CSS.escape(node.id)}"] .prompt-llm-instruction`);
        if(ta) ta.style.height = `${promptLlmInstructionHeight(node)}px`;
        return;
    }
    if(promptSplitResizeState){
        const node = canvasState.nodes.find(n => n.id === promptSplitResizeState.id);
        if(!node) return;
        const dy = (e.clientY - promptSplitResizeState.startY) / viewport.scale;
        if(dy === 0 && !promptSplitResizeState.moved) return;
        promptSplitResizeState.moved = true;
        // 让拖拽预览阶段就用 promptNodeMinHeight 钳制，使拖拽中即不低于 min，松手后尺寸与拖拽末态一致（不跳变）
        const minPreviewH = Math.max(PROMPT_SPLIT_PREVIEW_MIN_H, promptNodeMinHeight(node) - promptSplitResizeState.startNodeH + promptSplitResizeState.startH);
        const newPreviewH = Math.max(minPreviewH, Math.min(PROMPT_SPLIT_PREVIEW_MAX_H, Math.round(promptSplitResizeState.startH + dy)));
        node.promptSplitPreviewHeight = newPreviewH;
        node.h = Math.max(promptNodeMinHeight(node), Math.round(promptSplitResizeState.startNodeH + (newPreviewH - promptSplitResizeState.startH)));
        node.w = Math.max(Number(node.w) || 0, 316);
        node.scale = 1;
        updateNodeElementDuringResize(node);
        const list = world.querySelector(`.image-node[data-id="${CSS.escape(node.id)}"] .prompt-node-segments`);
        if(list) list.style.height = `${promptNodeSplitPreviewHeight(node)}px`;
        return;
    }
    if(thumbDragState){
        const dx = e.clientX - thumbDragState.startX;
        const dy = e.clientY - thumbDragState.startY;
        const source = canvasState.nodes.find(n => n.id === thumbDragState.nodeId);
        if(!thumbDragState.detached && Math.abs(dx) + Math.abs(dy) > 6){
            const canDetachThumb = source && (isSmartGroupNode(source) ? (source.images || []).length >= 1 : (source.images || []).length > 1);
            if(canDetachThumb){
                const img = source.images[thumbDragState.imgIndex];
                if(img){
                    commitPendingUndo();
                    const action = beginSmartNodeHumanEdit(smartHumanGeometryTargets([source.id]), ['images','title','w','h','x','y']);
                    undoSuppressed = true;
                    applyNodeMetaToImage(img, source);
                    source.images.splice(thumbDragState.imgIndex, 1);
                    if(isSmartGroupNode(source)){
                        arrangeSmartGroupMembers(source, {skipUndo:true, syncDom:true});
                    } else if(source.images.length <= 1){
                        source.title = 'Image';
                        delete source.w; delete source.h;
                        inheritNodeMetaFromImage(source);
                    }
                    finishSmartNodeHumanEdit(action);
                    const point = screenToWorld(e);
                    canvasState.selectedId = '';
                    canvasState.selectedImage = {nodeId:'', index:-1};
                    const newNode = createImageNodeAt(point, [img], {select:false, skipUndo:true});
                    undoSuppressed = false;
                    dragState = {id:newNode.id, startX:e.clientX, startY:e.clientY, ox:newNode.x, oy:newNode.y, thumbDetached:true,
                        createdIds:[newNode.id], geometryEdited:false, humanEdit:beginSmartNodeHumanEdit([], ['x','y'])};
                    thumbDragState.detached = true;
                    render();
                }
            }
        }
        if(thumbDragState.detached) thumbDragState = null;
        else return;
    }
    if(panState){
        const dx = e.clientX - panState.startX;
        const dy = e.clientY - panState.startY;
        if(Math.abs(dx) + Math.abs(dy) > 3) didPan = true;
        viewport.x = panState.ox + dx;
        viewport.y = panState.oy + dy;
        applyViewport();
        return;
    }
    if(!dragState || dragState.modifierRejected) return;
    let node = canvasState.nodes.find(n => n.id === dragState.id);
    if(!node) return;
    if(dragState.pendingModifier){
        const {startX,startY,pendingModifier,preserveConnections} = dragState;
        // 用 CSS 像素判定点击/拖动，画布缩放不得改变阈值。
        if(Math.hypot(e.clientX - startX, e.clientY - startY) <= 4) return;
        const altDuplicated = pendingModifier === 'subtract';
        if(altDuplicated) node = duplicateForAltDrag(node, preserveConnections);
        if(!node){ dragState.modifierRejected = true; return; }
        startSmartNodeDrag(node, startX, startY, {ctrlGroup:!altDuplicated, altDuplicated});
        dragState.moved = true;
    }
    const moveDx = (e.clientX - dragState.startX) / viewport.scale;
    const moveDy = (e.clientY - dragState.startY) / viewport.scale;
    if(moveDx === 0 && moveDy === 0 && !dragState.geometryEdited) return;
    dragState.geometryEdited = true;
    if(Math.abs(moveDx) > 1 || Math.abs(moveDy) > 1) dragState.moved = true;
    (dragState.group || [{id:dragState.id, ox:dragState.ox, oy:dragState.oy}]).forEach(item => {
        const n = canvasState.nodes.find(x => x.id === item.id);
        if(!n) return;
        if(item.frameRect) freezeIndependentSmartGroupGeometry(n, item.frameRect);
        n.x = (item.frameRect?.x ?? item.ox) + moveDx;
        n.y = (item.frameRect?.y ?? item.oy) + moveDy;
    });
    // #253：拖拽对齐吸附——对被拖主节点做 center/edge 阈值吸附（屏幕 8px 阈值换算世界坐标），
    // 整组同步偏移并画参考线；ctrlGroup 连线拖拽时跳过并清线。
    if(!dragState.ctrlGroup){
        const snapThreshold = Math.max(2, 8 / (viewport.scale || 1));
        const dragIds = new Set(dragState.groupIds || [dragState.id]);
        const otherRects = canvasState.nodes.filter(n => !dragIds.has(n.id)).map(nodeRect);
        const snapResult = FireflySnap.computeSnap(nodeRect(node), otherRects, {threshold: snapThreshold});
        if(snapResult.dx || snapResult.dy){
            (dragState.group || [{id:dragState.id, ox:dragState.ox, oy:dragState.oy}]).forEach(item => {
                const n = canvasState.nodes.find(x => x.id === item.id);
                if(n){ n.x += snapResult.dx; n.y += snapResult.dy; }
            });
        }
        FireflySnapUI.showGuides(world, snapResult.guides);
    } else {
        FireflySnapUI.clearGuides(world);
    }
    if(assetLibraryOpen){
        const hit = document.elementFromPoint(e.clientX, e.clientY);
        if(hit && assetPanel?.contains(hit)){
            setAssetDragOver(true);
            clearDropHighlight();
            setAssetDragOver(true);
            return;
        }
        setAssetDragOver(false);
    }
    const draggedRect = nodeRect(node);
    const point = screenToWorld(e);
    const memberDrop = ctrlMemberDrop(node, point);
    const rawTarget = memberDrop ? (memberDrop.connect || memberDrop.merge) : dragState.ctrlGroup
        ? ([NODE_TYPE_PROMPT,NODE_TYPE_LOOP].includes(node.type)
            ? dragConnectTargetFor(node, point)
            : rectOverlapNode(node.id, draggedRect.x, draggedRect.y, draggedRect.width, draggedRect.height, dragState.groupIds))
        : null;
    const target = isSmartGroupNode(rawTarget) ? null : rawTarget;
    setDropHighlight(target?.id || '');
    moveNodeElementsDuringDrag();
    updateLoopInsertPreview();
    if(target) setDropHighlight(target.id);
};
window.onmouseup = e => {
    const nodeDragMoved = Boolean(dragState?.moved);
    document.body.classList.remove('smart-node-drag');
    document.body.classList.remove('smart-node-resize');
    FireflySnapUI.clearGuides(world);
    if(nodeDragMoved){
        document.body.classList.add('smart-node-drag-settling');
        if(composerDragSettleTimer) clearTimeout(composerDragSettleTimer);
        composerDragSettleTimer = setTimeout(() => {
            composerDragSettleTimer = 0;
            document.body.classList.remove('smart-node-drag-settling');
        }, 180);
    }
    if(connectionEraseState){
        const changed = finishConnectionErase();
        connectionEraseState = null;
        shell.classList.remove('connection-erasing');
        clearConnectionEraseTrail();
        if(changed) scheduleSave();
        return;
    }
    if(portDragState){
        const drag = portDragState;
        portDragState = null;
        shell.classList.remove('port-dragging');
        clearPortDragVisual();
        handlePortDrop(drag, e);
        return;
    }
    // Prompt/composer panel resizing is a view/layout adjustment. It must not
    // enter the content autosave queue unless the node's actual content changed.
    if(promptResizeState){ promptResizeState = null; }
    if(selectionState) finishSelection(e);
    if(previewCompareDrag) previewCompareDrag = false;
    if(previewPanDrag){
        previewPanDrag = null;
        document.getElementById('previewStage')?.classList.remove('panning');
    }
    if(imageEditPanDrag) imageEditPanDrag = null;
    if(cropDrag){
        document.getElementById('cropCanvas')?.classList.remove('dragging-image');
        cropDrag = null;
    }
    if(resizeState){
        if(resizeState.imageAspect && resizeState.moved){
            resizeState.pointer = {x:e.clientX, y:e.clientY};
            updateImageResizeModifier(e.shiftKey);
        }
        const changed = resizeState.moved && finishSmartNodeHumanEdit(resizeState.humanEdit);
        if(changed){
            commitPendingUndo();
        } else { discardPendingUndo(); }
        resizeState = null;
        if(changed){ render(); scheduleSave(); }
    }
    if(llmInstructionResizeState){
        const changed = llmInstructionResizeState.moved && finishSmartNodeHumanEdit(llmInstructionResizeState.humanEdit);
        document.body.classList.remove('smart-node-resize', 'smart-llm-instr-resize');
        if(changed) commitPendingUndo(); else discardPendingUndo();
        llmInstructionResizeState = null;
        render();
        if(changed) scheduleSave();
    }
    if(promptSplitResizeState){
        const changed = promptSplitResizeState.moved && finishSmartNodeHumanEdit(promptSplitResizeState.humanEdit);
        document.body.classList.remove('smart-node-resize', 'smart-prompt-split-resize');
        if(changed) commitPendingUndo(); else discardPendingUndo();
        promptSplitResizeState = null;
        render();
        if(changed) scheduleSave();
    }
    if(thumbDragState){
        if(!thumbDragState.detached) discardPendingUndo();
        thumbDragState = null;
    }
    if(panState) {
        panState = null;
        shell.classList.remove('panning');
        setTimeout(() => { didPan = false; }, 0);
    }
    if(smartMinimapDrag){
        smartMinimapDrag = false;
    }
    if(dragState){
        if(dragState.pendingModifier){
            if(dragState.modifierRejected) suppressNodeClickUntil = Date.now() + 180;
            dragState = null;
            return;
        }
        if(!dragState.geometryEdited && !dragState.thumbDetached){
            discardPendingUndo();
            dragState = null;
            return;
        }
        const draggedNode = canvasState.nodes.find(n => n.id === dragState.id);
        let stateChanged = Boolean(dragState.altDuplicated);
        let contentChanged = false;
        const hit = document.elementFromPoint(e.clientX, e.clientY);
        const droppedOnAssetPanel = assetLibraryOpen && hit && assetPanel?.contains(hit);
        if(droppedOnAssetPanel && draggedNode && (draggedNode.images || []).length){
            const imagesToSave = (draggedNode.images || []).filter(img => img?.url);
            imagesToSave.forEach(img => addUrlToAssetLibrary(img.url, img.name || draggedNode.title || 'image', img));
            restoreDraggedNodePosition();
            setAssetDragOver(false);
            if(dragState.altDuplicated){ commitPendingUndo(); scheduleSave(); }
            else discardPendingUndo();
            if(dragState.altDuplicated || dragState.ctrlGroup) suppressNodeClickUntil = Date.now() + 180;
            clearDropHighlight();
            dragState = null;
            document.body.classList.remove('smart-node-drag');
            render();
            return;
        }
        const draggedNodes = (dragState.group || []).map(item => canvasState.nodes.find(n => n.id === item.id)).filter(Boolean);
        const originalFrames = new Map();
        const retained = new Set();
        const point = screenToWorld(e);
        const memberDrop = ctrlMemberDrop(draggedNode, point);
        // #547: use start bounds even if this gesture expanded a derived frame.
        const memberships = (dragState.imageMemberships || []).map(entry => {
            const {card, frame, rect} = entry;
            if(!originalFrames.has(card.id)) originalFrames.set(card.id, []);
            originalFrames.get(card.id).push(frame.id);
            const box = nodeRect(card);
            const landing = memberDrop ? point : {x:box.x + box.width / 2, y:box.y + box.height / 2};
            const movesWithFrame = dragState.groupIds.includes(frame.id);
            const stays = movesWithFrame || pointInSmartFrame(landing, rect);
            if(stays) retained.add(card.id);
            return {...entry, movesWithFrame, stays};
        });
        const memberDrops = draggedNodes.filter(card => originalFrames.has(card.id) && !retained.has(card.id))
            .map(card => ({card, target:memberDrop ? memberDrop.group : smartGroupTargetForDraggedNode(card, originalFrames.get(card.id))}));
        const externalNodes = draggedNodes.filter(node => !originalFrames.has(node.id));
        const externalDrop = draggedNode && !originalFrames.has(draggedNode.id) ? draggedNode : null;
        const autoTarget = externalDrop && dragState.ctrlGroup ? dragConnectTargetFor(externalDrop, point) : null;
        const insertHit = externalDrop?.type === NODE_TYPE_LOOP && dragState.ctrlGroup && (dragState.group || []).length <= 1
            ? insertionConnectionForNode(externalDrop)
            : null;
        const draggedRect = externalDrop ? nodeRect(externalDrop) : null;
        const groupTarget = (externalDrop?.images || []).length && (dragState.group || []).length <= 1 && draggedRect
            ? rectOverlapNode(externalDrop.id, draggedRect.x, draggedRect.y, draggedRect.width, draggedRect.height, dragState.groupIds)
            : null;
        const smartGroupTarget = externalDrop ? smartGroupTargetForDraggedNode(externalDrop) : null;
        const dropIds = [...draggedNodes, draggedNode, autoTarget, groupTarget, smartGroupTarget, memberDrop?.connect, memberDrop?.merge,
            ...memberships.map(({frame}) => frame), ...memberDrops.map(({target}) => target)].filter(Boolean).map(node => node.id);
        const dropTargets = [...new Map([...smartHumanRelatedTargets(dropIds), ...smartHumanGeometryTargets(dropIds)].map(node => [node.id,node])).values()]
            .filter(node => !dragState.createdIds.includes(node.id));
        const dropEdit = beginSmartNodeInputEdit(dropTargets, ['x','y','w','h','images','title','scale','items']);
        // Finish a wire before any membership or frame geometry changes enter the undo.
        const memberConnected = memberDrop?.connect && connectInputNode(draggedNode.id, memberDrop.connect.id);
        if(memberConnected){
            restoreDraggedNodePosition();
            if(canvasState.selectedId === draggedNode.id) canvasState.selectedId = '';
            contentChanged = true;
        }
        for(const {card, frame, rect, movesWithFrame, stays} of memberships){
            if(memberConnected || movesWithFrame) continue;
            if(!savedSmartNodeSize(frame)) freezeIndependentSmartGroupGeometry(frame, rect);
            if(!stays){
                frame.items = frame.items.filter(id => id !== card.id);
                contentChanged = true;
            }
        }
        for(const {card, target} of memberDrops){
            if(!memberConnected && target && addDraggedNodesToSmartGroup([card], target)) contentChanged = true;
        }
        if(memberDrop?.merge && mergeImageNodesIntoGroup(draggedNode.id, memberDrop.merge.id)) contentChanged = true;
        if(
            insertHit &&
            insertLoopNodeIntoConnection(draggedNode, insertHit)
        ){
            stateChanged = true;
            contentChanged = true;
            render();
        } else if(
            smartGroupTarget &&
            addDraggedNodesToSmartGroup(externalNodes.length ? externalNodes : [draggedNode], smartGroupTarget)
        ){
            stateChanged = true;
            contentChanged = true;
            render();
        } else if(
            groupTarget &&
            dragState.ctrlGroup &&
            (groupTarget.images || []).length > 1 &&
            mergeImageNodesIntoGroup(draggedNode.id, groupTarget.id)
        ){
            stateChanged = true;
            contentChanged = true;
            render();
        } else if(
            draggedNode &&
            autoTarget &&
            dragState.ctrlGroup &&
            (dragState.group || []).length <= 1 &&
            canAutoConnectDraggedNode(draggedNode, autoTarget) &&
            connectInputNode(draggedNode.id, autoTarget.id)
        ){
            stateChanged = true;
            contentChanged = true;
            restoreDraggedNodePosition();
            if(canvasState.selectedId === draggedNode.id) canvasState.selectedId = '';
            render();
        } else if((externalDrop?.images || []).length && (dragState.group || []).length <= 1){
            const r = nodeRect(externalDrop);
            const target = rectOverlapNode(draggedNode.id, r.x, r.y, r.width, r.height, dragState.groupIds);
            if(target && isSmartGroupNode(target)){
                if((dragState.group || []).some(item => {
                    const n = canvasState.nodes.find(x => x.id === item.id);
                    return n && (Math.abs((Number(n.x) || 0) - item.ox) > 1 || Math.abs((Number(n.y) || 0) - item.oy) > 1);
                })) stateChanged = true;
            } else if(target && dragState.ctrlGroup && !isSmartGroupNode(target) && canAutoConnectDraggedNode(draggedNode, target)){
                stateChanged = true;
                contentChanged = true;
                connectInputNode(draggedNode.id, target.id);
                if(!dragState.thumbDetached) restoreDraggedNodePosition();
                if(canvasState.selectedId === draggedNode.id) canvasState.selectedId = '';
                render();
            } else if((dragState.group || []).some(item => {
                const n = canvasState.nodes.find(x => x.id === item.id);
                return n && (Math.abs((Number(n.x) || 0) - item.ox) > 1 || Math.abs((Number(n.y) || 0) - item.oy) > 1);
            })){
                stateChanged = true;
            }
        } else if((dragState.group || []).some(item => {
            const n = canvasState.nodes.find(x => x.id === item.id);
            return n && (Math.abs((Number(n.x) || 0) - item.ox) > 1 || Math.abs((Number(n.y) || 0) - item.oy) > 1);
        }) || (draggedNode && (Math.abs((draggedNode.x || 0) - dragState.ox) > 1 || Math.abs((draggedNode.y || 0) - dragState.oy) > 1))){
            stateChanged = true;
        }
        if(dragState.thumbDetached){
            stateChanged = true;
            contentChanged = true;
        }
        if(draggedNode && !smartGroupTarget && !originalFrames.has(draggedNode.id) && pruneSmartGroupMembershipsForNode(draggedNode)){
            contentChanged = true;
        }
        if(contentChanged){
            stateChanged = true;
            render();
        }
        if(finishSmartNodeHumanEdit(dropEdit)) stateChanged = true;
        if(finishSmartNodeHumanEdit(dragState.humanEdit)) stateChanged = true;
        const positioned = dragState.group || [{id:dragState.id, ox:dragState.ox, oy:dragState.oy}];
        if(dragState.altDuplicated) markNodePositionsLocallyUpdated(positioned);
        if(stateChanged) commitPendingUndo();
        else discardPendingUndo();
        if(stateChanged && !contentChanged){
            // 纯位置拖动（未产生连线/分组等结构性变更）也是 durable 内容：x/y 会随手动保存落盘，
            // 必须进入自动保存队列，否则界面显示"已保存"而关页后位置静默丢失。
            scheduleSave();
        }
        if(stateChanged || dragState.thumbDetached || dragState.ctrlGroup) suppressNodeClickUntil = Date.now() + 180;
        if(stateChanged && !dragState.altDuplicated) markNodePositionsLocallyUpdated(positioned);
        clearDropHighlight();
        loopInsertPreview = null;
        dragState = null;
        if(contentChanged) scheduleSave();
        scheduleConnectionLayerRefresh();
    }
};
function canvasWheelIsReserved(target){
    if(composerPromptView.mode === 'flow' || promptNodeFlowView.mode === 'flow') return true;
    return Boolean(target?.closest?.([
        '.prompt-input',
        '[contenteditable="true"]',
        'textarea',
        'input[type="text"]',
        'input[type="search"]',
        '.composer .smart-popover',
        '.composer .mention-picker',
        '.composer .prompt-preset-panel',
        '.composer .prompt-template-panel',
        '.composer .prompt-flow-context-list',
        '.smart-settings-modal',
        '.smart-settings',
        '.smart-back',
        '.image-edit-modal',
        '.asset-panel',
        '.asset-toggle',
        '.smart-log-toggle',
        '.retrieval-panel',
        '.smart-shortcut-toggle',
        '.log-modal',
        '.shortcut-modal',
        '.prompt-node-segments',
        '.prompt-node-text',
        '.prompt-node-llm',
        '.agent-tui-body', // #314：Agent 消息区——滚轮应滚动消息而非缩放画布
        '.agent-approval-queue',
        '.smart-group-list',
        '[data-thumb-scroll]'
    ].join(',')));
}
shell.addEventListener('wheel', e => {
    if(canvasWheelIsReserved(e.target)) return;
    e.preventDefault();
    const rect = shell.getBoundingClientRect();
    const sx = e.clientX - rect.left;
    const sy = e.clientY - rect.top;
    const before = {x:(sx - viewport.x) / viewport.scale, y:(sy - viewport.y) / viewport.scale};
    const factor = canvasWheelZoomFactor(e, shell.clientHeight || window.innerHeight || 800);
    viewport.scale = safeScale(viewport.scale * factor);
    viewport.x = sx - before.x * viewport.scale;
    viewport.y = sy - before.y * viewport.scale;
    applyViewport();
}, {passive:false});
shell.ondragover = e => setSmartDropCopyEffect(e, true);
shell.ondrop = async e => {
    e.preventDefault();
    if(e.target.closest('.history-drawer')) return;
    if(e.target.closest('.image-node')) return;
    const p = screenToWorld(e);
    const assetRaw = e.dataTransfer.getData('application/x-smart-asset');
    if(assetRaw){
        try {
            const asset = JSON.parse(assetRaw);
            if(asset?.url) {
                const historyDropPoint = smartHistoryCanvasDropPoint(e.clientX, e.clientY);
                if(!historyDropPoint) return;
                pushUndo();
                createImageNodeAt(historyDropPoint, [assetNodeImageFromItem(asset)], {skipUndo:true});
            }
            return;
        } catch { /* #348: 拖拽载荷 JSON 解析失败——继续走下方通用图片拖拽路径 */ }
    }
    const payload = await resolveSmartImageDropPayload(e.dataTransfer);
    if(payload.type === 'none') return;
    await handleSmartImageDropPayload(payload, '', {point:p, forceNew:true});
};
window.addEventListener('paste', e => {
    // Ctrl+C 节点后，Ctrl+V 优先粘贴节点（不管剪贴板里有什么）
    if(nodeClipboard?.nodes?.length && !isEditableTarget(e.target)){
        e.preventDefault();
        pasteNodes();
        return;
    }
    const files = [...(e.clipboardData?.files || [])].filter(isSupportedUploadFile);
    if(files.length){
        lastImagePasteAt = Date.now();
        handleFiles(files, canvasState.selectedId);
        return;
    }
    // 素材库管理页「复制到画布」过来的素材：Ctrl+V 批量粘贴成图片节点
    if(!isEditableTarget(e.target) && pasteAssetsFromInbox()){
        e.preventDefault();
        return;
    }
});
window.addEventListener('keydown', e => {
    const key = String(e.key || '').toLowerCase();
    if(key === 'shift' && updateImageResizeModifier(e.shiftKey)) return;
    if((e.ctrlKey || e.metaKey) && key === 's'){
        e.preventDefault();
        void manualSaveCanvas();
        return;
    }
    const toolbar = smartImageToolbarHost?.firstElementChild;
    const colorOpen = window.FireflyEscapeStack?.top?.label === 'image-color';
    const inImageTools = toolbar?.contains(e.target) || colorOpen || e.target?.closest?.('.canvas-image-color');
    if(e.shiftKey && !e.ctrlKey && !e.metaKey && !e.altKey && (key === 'h' || key === 'v')){
        if(e.defaultPrevented || e.repeat || imeComposing(e) || isEditableTarget(e.target) || e.target?.isContentEditable
            || e.target?.closest?.('[role="textbox"]') || window.getSelection?.()?.toString()
            || zoomPreviewState || imageEditModal.classList.contains('open') || window.FireflyEscapeStack?.size
            || document.body.matches('.prompt-flow-active,.prompt-node-flow-active,.smart-node-drag,.smart-node-resize')) return;
        const selection = smartImageToolbarAnchor({imageOnly:true});
        if(!selection) return;
        const action = key === 'h' ? 'flip' : 'flip-vertical';
        e.preventDefault();
        smartImageToolbar?.recordUse(action);
        runSmartNodeToolbarAction(selection.node.id, action);
        return;
    }
    if(inImageTools) return;
    // #253 preserves Tab-to-rename when no image toolbar needs native focus traversal (#505, #514).
    if(e.key === 'Tab' && toolbar && getComputedStyle(toolbar).visibility === 'visible') return;
    if(e.key === 'Tab' && !e.shiftKey && !isEditableTarget(e.target)
        && !(e.target instanceof Element && e.target.closest('.image-params-composer'))){
        const tabIds = selectedNodeIds();
        if(tabIds.length !== 1) return;
        if(document.getElementById('imageEditModal')?.classList.contains('open')) return;
        if(!document.getElementById('smartBatchRenameBackdrop')?.hidden) return;
        e.preventDefault();
        quickEditNode(canvasState.nodes.find(n => n.id === tabIds[0]));
        return;
    }
    if(key === 'r' && !isEditableTarget(e.target)) isRKeyDown = true;
    if(imageEditModal.classList.contains('open') && imageEditMode === 'preview' && !isEditableTarget(e.target)){
        if(e.key === 'ArrowLeft' || e.key === 'ArrowRight'){
            e.preventDefault();
            if(!seekPreviewVideoFrames(e.key === 'ArrowLeft' ? -1 : 1)){
                navigatePreviewImage(e.key === 'ArrowLeft' ? -1 : 1);
            }
            return;
        }
    }
    if(!e.ctrlKey && !e.metaKey && !e.altKey && !isEditableTarget(e.target)){
        if(key === 'z'){
            if(e.repeat) return;
            e.preventDefault();
            toggleZoomPreview();
            return;
        }
        // #253：Shift+A = 整理排版选中节点（复用现有 arrangeSelectedSmartNodes；不占裸 A 资源库键）。
        if(key === 'a' && e.shiftKey){
            if(e.repeat) return;
            e.preventDefault();
            arrangeSelectedSmartNodes();
            return;
        }
        // #253：方向键微调选中节点（1px；Shift=10px）。
        if(['arrowleft','arrowright','arrowup','arrowdown'].includes(key)){
            if(!selectedNodeIds().length) return;
            e.preventDefault();
            nudgeSelectedNodes(key, e.shiftKey ? 10 : 1, e.repeat);
            return;
        }
        if(key === 'a'){
            if(e.repeat) return;
            e.preventDefault();
            toggleAssetLibrary();
            return;
        }
        // #260：F2 批量重命名选中节点（ComfyArt BatchRename）。
        if(key === 'f2'){
            if(e.repeat) return;
            e.preventDefault();
            openBatchRenameDialog();
            return;
        }
    }
    if((e.ctrlKey || e.metaKey) && key === 'c' && !isEditableTarget(e.target)){
        const selectionText = window.getSelection?.().toString() || '';
        if(selectionText) return;
        e.preventDefault();
        copySelectedNodes();
        return;
    }
    // #253：Ctrl+A = 全选节点。
    if((e.ctrlKey || e.metaKey) && key === 'a' && !isEditableTarget(e.target)){
        e.preventDefault();
        canvasState.selectedIds = canvasState.nodes.map(n => n.id);
        canvasState.selectedId = '';
        canvasState.selectedImage = {nodeId:'', index:-1};
        render();
        return;
    }
    // #253：Ctrl+D = 复制选中节点。
    if((e.ctrlKey || e.metaKey) && key === 'd' && !isEditableTarget(e.target)){
        e.preventDefault();
        duplicateSelectedNodes();
        return;
    }
    // #253：视图快捷键 Ctrl+= / Ctrl+- / Ctrl+0。
    if((e.ctrlKey || e.metaKey) && (key === '=' || key === '+') && !isEditableTarget(e.target)){
        e.preventDefault();
        zoomViewportAroundCenter(1.25);
        return;
    }
    if((e.ctrlKey || e.metaKey) && key === '-' && !isEditableTarget(e.target)){
        e.preventDefault();
        zoomViewportAroundCenter(1 / 1.25);
        return;
    }
    if((e.ctrlKey || e.metaKey) && key === '0' && !isEditableTarget(e.target)){
        e.preventDefault();
        fitAllNodesViewport();
        return;
    }
    if((e.ctrlKey || e.metaKey) && key === 'v' && !isEditableTarget(e.target) && nodeClipboard?.nodes?.length){
        const requestedAt = Date.now();
        setTimeout(() => {
            if(lastImagePasteAt >= requestedAt) return;
            if(lastNodePasteAt >= requestedAt) return;
            pasteNodes();
        }, 90);
    }
    // #249：图片编辑器的 Escape 已迁入 Escape 栈（canvas-image-editor.js openImageEditor/closeImageEditor），
    // 一次 Escape 只关最顶层，不再与下方画布快捷键同时触发。
    if((e.ctrlKey || e.metaKey) && (e.shiftKey && key === 'z' || key === 'y') && !isEditableTarget(e.target)){
        e.preventDefault();
        performRedo();
        return;
    }
    if((e.ctrlKey || e.metaKey) && key === 'z' && !isEditableTarget(e.target)){
        e.preventDefault();
        performUndo();
        return;
    }
    if((e.key === 'Delete' || e.key === 'Backspace') && (canvasState.selectedId || canvasState.selectedIds.length) && !isEditableTarget(e.target)){
        // #315：焦点在节点卡片内部的按钮上时，Delete 不删节点（键盘破坏性操作泄漏修复）
        if(e.target?.closest?.('[data-id] button, [data-id] .node-actions')){ return; }
        e.preventDefault();
        const ids = canvasState.selectedIds.length ? canvasState.selectedIds.slice() : [canvasState.selectedId];
        const hasAgent = ids.some(id => { const n = canvasState.nodes.find(x => x.id === id); return n && isSmartAgentNode(n); });
        // #65: 选中项里有生成中的节点时禁止删除（先取消任务）。
        if(ids.map(id => canvasState.nodes.find(n => n.id === id)).some(node => node && smartNodeInFlight(node))){
            toast(tr('smart.nodeDeleteBusy'));
            return;
        }
        const doDelete = () => {
            pushUndo();
            ids.forEach(id => { undoSuppressed = true; deleteNode(id); undoSuppressed = false; });
            render();
            scheduleSave();
        };
        // #347: 选中项含 Agent 节点（单选/多选同路径）→ 先确认（ffDialog.ask，danger）。
        // #353 合并后删节点会结束 Agent 进程，撤销只能恢复画布节点，不算可恢复 → 改回确认框。
        // 对话框为模态（backdrop 拦截指针），期间选中集不会漂移。
        if(hasAgent){
            ffDialog.ask({
                title: tr('common.confirmTitle'),
                message: tr('smart.agentDeleteConfirm'),
                confirmText: tr('common.confirm'),
                cancelText: tr('common.cancel'),
                danger: true,
            }).then(ok => { if(ok) doDelete(); });
            return;
        }
        doDelete();
    }
    if((e.ctrlKey || e.metaKey) && e.shiftKey && key === 'g' && !isEditableTarget(e.target)){
        e.preventDefault();
        const ids = canvasState.selectedIds.length ? canvasState.selectedIds.slice() : (canvasState.selectedId ? [canvasState.selectedId] : []);
        const ok = ids.map(id => ungroupNode(id)).some(Boolean);
        if(ok) return;
    }
    if((e.ctrlKey || e.metaKey) && key === 'g' && !e.shiftKey && !isEditableTarget(e.target)){
        e.preventDefault();
        groupSelectedNodes();
    }
});
window.addEventListener('keyup', e => {
    const key = String(e.key || '').toLowerCase();
    if(key === 'r') isRKeyDown = false;
    if(key === 'shift') updateImageResizeModifier(e.shiftKey);
});
window.addEventListener('blur', () => {
    isRKeyDown = false;
});
engineSelect.onchange = () => {
    if(engineSelect.disabled || !smartHumanSettingsEditable()) return;
    const nextMode = smartSettingsModeKey({...settings, engine:engineSelect.value});
    const action = beginSmartSettingsHumanEdit([...Object.keys(settings), ...Object.keys(recentSmartSettingsForMode(nextMode))]);
    settings.engine = engineSelect.value;
    applyRecentSmartSettingsForCurrentMode();
    syncApiKindToggleVisibility();
    persistActiveSmartSettings();
    finishSmartNodeHumanEdit(action);
    renderDynamicParams();
    scheduleSave();
};
function syncApiKindToggleVisibility(){
    if(!apiKindToggle) return;
    apiKindToggle.style.display = isApiLikeEngine(settings.engine) ? 'inline-flex' : 'none';
    apiKindToggle.querySelectorAll('[data-kind]').forEach(btn => btn.classList.toggle('active', btn.dataset.kind === (settings.apiKind || 'image')));
}
if(apiKindToggle){
    apiKindToggle.querySelectorAll('[data-kind]').forEach(btn => {
        btn.onclick = e => {
            e.preventDefault();
            e.stopPropagation();
            const kind = btn.dataset.kind;
            if(btn.disabled || !smartHumanSettingsEditable() || kind === settings.apiKind) return;
            const nextMode = smartSettingsModeKey({...settings, apiKind:kind});
            const action = beginSmartSettingsHumanEdit([...Object.keys(settings), ...Object.keys(recentSmartSettingsForMode(nextMode))]);
            settings.apiKind = kind;
            applyRecentSmartSettingsForCurrentMode();
            syncApiKindToggleVisibility();
            persistActiveSmartSettings();
            finishSmartNodeHumanEdit(action);
            renderDynamicParams();
            scheduleSave();
        };
    });
}
let promptResizeState = null;
const promptResize = document.getElementById('promptResize');
if(promptResize){
    promptResize.addEventListener('mousedown', e => {
        if(e.button !== 0 || composerPromptView.mode === 'flow') return;
        e.preventDefault(); e.stopPropagation();
        promptResizeState = {
            startY: e.clientY,
            startH: promptInput.getBoundingClientRect().height / composerWorldScale().y,
            mode:composerPromptView.mode
        };
    });
}
[composerExpandBtn, composerFlowBtn].forEach(button => {
    button?.addEventListener('mousedown', event => event.preventDefault());
});
if(composerExpandBtn) composerExpandBtn.onclick = event => {
    event.preventDefault();
    event.stopPropagation();
    expandPromptToContent();
};
if(composerFlowBtn) composerFlowBtn.onclick = event => {
    event.preventDefault();
    event.stopPropagation();
    if(composerPromptView.mode === 'flow') exitPromptFlow();
    else enterPromptFlow(composerPromptView.mode);
};
runBtn.onkeydown = suppressRepeatedRunKey;
runBtn.onclick = runGeneration;
fileInput.onchange = () => {
    const groupPoint = pendingGroupUploadPoint;
    if(!fileInput.files?.length){
        pendingGroupUploadPoint = null;
        uploadTargetId = '';
        return;
    }
    const targetId = groupPoint ? '' : (uploadTargetId || canvasState.selectedId);
    handleFiles(fileInput.files, targetId, groupPoint ? {point:groupPoint} : {});
    pendingGroupUploadPoint = null;
    uploadTargetId = '';
    fileInput.value = '';
};
if(assetToggle) assetToggle.onclick = () => toggleAssetLibrary();
if(assetCloseBtn) assetCloseBtn.onclick = () => toggleAssetLibrary(false);
assetPanel?.addEventListener('pointerdown', e => e.stopPropagation());
assetPanel?.addEventListener('mousedown', e => e.stopPropagation());
assetPanel?.addEventListener('click', e => e.stopPropagation());
assetPanel?.addEventListener('wheel', e => {
    e.stopPropagation();
    // 滚动时取消待显示的悬浮预览并隐藏，避免滚动中加载大图卡顿。
    clearTimeout(assetHoverTimer);
    hideAssetHoverPreview();
    const scroller = e.target.closest?.('.asset-grid') || assetGrid;
    if(!scroller || getComputedStyle(scroller).display === 'none') return;
    const canScroll = scroller.scrollHeight > scroller.clientHeight || scroller.scrollWidth > scroller.clientWidth;
    if(!canScroll) return;
    e.preventDefault();
    scroller.scrollTop += e.deltaY;
    scroller.scrollLeft += e.deltaX;
}, {passive:false, capture:true});
assetDialogBackdrop?.addEventListener('pointerdown', e => e.stopPropagation());
assetDialogBackdrop?.addEventListener('mousedown', e => e.stopPropagation());
assetDialogBackdrop?.addEventListener('click', e => e.stopPropagation());
promptPresetPanel?.addEventListener('pointerdown', e => e.stopPropagation());
promptPresetPanel?.addEventListener('mousedown', e => e.stopPropagation());
promptPresetPanel?.addEventListener('click', e => e.stopPropagation());
promptTemplatePanel?.addEventListener('pointerdown', e => e.stopPropagation());
promptTemplatePanel?.addEventListener('mousedown', e => e.stopPropagation());
promptTemplatePanel?.addEventListener('wheel', e => e.stopPropagation(), {passive:false});
promptTemplatePanel?.addEventListener('click', e => {
    e.stopPropagation();
    const apply = e.target.closest('[data-template-apply]');
    if(apply){ applyPromptTemplateToNode(apply.dataset.templateApply || 'positive', {human:true}); return; }
    if(e.target.closest('[data-template-save-current]')){ saveCurrentPromptAsTemplate(); return; }
    if(e.target.closest('[data-template-new]')){ createBlankPromptTemplate(); return; }
    if(e.target.closest('[data-template-edit]')) { promptTemplateEditing = true; renderPromptTemplatePanel(); return; }
    if(e.target.closest('[data-template-edit-cancel]')) { promptTemplateEditing = false; renderPromptTemplatePanel(); return; }
    if(e.target.closest('[data-template-edit-save]')){ savePromptTemplateEdit({human:true}); return; }
    if(e.target.closest('[data-template-delete]')){ deletePromptTemplate({human:true}); return; }
    const cat = e.target.closest('[data-template-cat]');
    if(cat){
        promptTemplateCategory = cat.dataset.templateCat || 'all';
        promptTemplateSelectedId = '';
        promptTemplateEditing = false;
        renderPromptTemplatePanel({preserveScroll:false});
        return;
    }
    const catEdit = e.target.closest('[data-template-cat-edit]');
    if(catEdit){
        const id = catEdit.dataset.templateCatEdit || '';
        renamePromptTemplateGroup(id);
        return;
    }
    const catDelete = e.target.closest('[data-template-cat-delete]');
    if(catDelete){
        deletePromptTemplateGroup(catDelete.dataset.templateCatDelete || '');
        return;
    }
    if(e.target.closest('[data-template-group-edit]')){
        promptTemplateGroupEditMode = !promptTemplateGroupEditMode;
        renderPromptTemplatePanel({preserveScroll:false});
        return;
    }
    if(e.target.closest('[data-template-cat-new]')) { createPromptTemplateGroup(); return; }
    const card = e.target.closest('[data-template-id]');
    if(card){
        promptTemplateSelectedId = card.dataset.templateId || '';
        promptTemplateEditing = false;
        renderPromptTemplatePanel();
        return;
    }
});
if(promptPresetClose) promptPresetClose.onclick = closePromptPresetPanel;
if(promptTemplateClose) promptTemplateClose.onclick = closePromptTemplatePanel;
if(promptTemplateSearch) promptTemplateSearch.oninput = () => renderPromptTemplatePanel({preserveScroll:false});
if(promptTemplateLibrarySelect) promptTemplateLibrarySelect.onchange = async () => {
    activePromptLibraryId = promptTemplateLibrarySelect.value || 'system';
    promptTemplateSelectedId = '';
    // 切换词库必须重置分类筛选，否则上一个库的分类（如系统的“视角”）会把新库内容过滤为空。
    promptTemplateCategory = 'all';
    promptTemplateEditing = false;
    // 拉取最新数据，确保素材库管理里新建/新增的词库与提示词在画布即时可见。
    const want = activePromptLibraryId;
    try { await loadPromptTemplates(); } catch(e){ /* #348: loadPromptTemplates 内部已 toast+console.warn，这里仅防御 */ }
    if(promptLibraries.some(lib => lib.id === want)) activePromptLibraryId = want;
    renderPromptLibrarySelect();
    renderPromptTemplatePanel({preserveScroll:false});
};
if(composerTemplateBtn) composerTemplateBtn.onclick = event => {
    event.preventDefault();
    event.stopPropagation();
    if(promptTemplatePanel?.classList?.contains('open') && promptTemplatePanel.dataset.target === 'composer'){
        closePromptTemplatePanel();
        return;
    }
    openPromptTemplatePanel(activeComposerNode()?.id || selectedNode()?.id || '', promptTemplateSelectedId, {target:'composer'});
};
if(promptPresetSelect) promptPresetSelect.onchange = () => renderPromptPresetPanel(promptPresetSelect.value);
[promptPresetName, promptPresetText].forEach(input => {
    input?.addEventListener('input', () => {
        resetPromptPresetDeleteState();
        setPromptPresetStatus(tr('smart.promptPresetEditing'));
    });
});
if(promptPresetApply) promptPresetApply.onclick = () => {
    const preset = currentPromptPreset(promptPresetSelect.value);
    const node = promptPresetPanelNode();
    if(!preset || !node) return;
    const action = beginSmartNodeHumanEdit([node], ['text', 'promptPresetId'], true);
    node.promptPresetId = preset.id;
    node.text = preset.text || '';
    finishSmartNodeHumanEdit(action);
    closePromptPresetPanel();
    render();
    scheduleSave();
};
if(promptPresetSave) promptPresetSave.onclick = () => {
    const preset = currentPromptPreset(promptPresetSelect.value);
    if(!preset) return;
    const name = promptPresetName.value.trim();
    const text = promptPresetText.value.trim();
    if(!name || !text){ setPromptPresetStatus(tr('smart.promptPresetRequired'), 'warn'); return; }
    const idx = promptPresets.findIndex(p => p.id === preset.id);
    if(idx >= 0) promptPresets[idx] = {...promptPresets[idx], name, text, updatedAt:Date.now()};
    savePromptPresets();
    const node = promptPresetPanelNode();
    const action = beginSmartNodeHumanEdit(node?.promptPresetId === preset.id ? [node] : [], ['text'], true);
    if(node?.promptPresetId === preset.id) node.text = text;
    finishSmartNodeHumanEdit(action);
    renderPromptPresetPanel(preset.id, tr('smart.promptPresetSaved'));
    setPromptPresetStatus(tr('smart.promptPresetSaved'), 'ok');
    render();
    scheduleSave();
};
if(promptPresetNew) promptPresetNew.onclick = () => {
    const node = promptPresetPanelNode();
    const preset = createPromptPresetFromNode(node, {openPanel:false, human:true});
    if(!preset) return;
    renderPromptPresetPanel(preset.id, tr('smart.promptPresetSavedNew'));
    setPromptPresetStatus(tr('smart.promptPresetSavedNew'), 'ok');
    promptPresetName?.focus({preventScroll:true});
    promptPresetName?.select();
};
if(promptPresetDelete) promptPresetDelete.onclick = () => {
    const preset = currentPromptPreset(promptPresetSelect.value);
    if(!preset) return;
    if(!promptPresetDeleteArmed){
        promptPresetDeleteArmed = true;
        promptPresetDelete.textContent = tr('smart.promptPresetDeleteAgain');
        promptPresetDelete.classList.add('confirm-danger');
        setPromptPresetStatus(tr('smart.promptPresetDeleteConfirm').replace('{name}', preset.name || tr('smart.promptPresetUnnamed')), 'warn');
        return;
    }
    promptPresets = promptPresets.filter(p => p.id !== preset.id);
    const targets = canvasState.nodes.filter(node => node.promptPresetId === preset.id);
    const action = beginSmartNodeHumanEdit(targets, ['promptPresetId']);
    targets.forEach(node => { node.promptPresetId = ''; });
    finishSmartNodeHumanEdit(action);
    savePromptPresets();
    renderPromptPresetPanel(promptPresets[0]?.id || '', tr('smart.promptPresetDeleted'));
    setPromptPresetStatus(tr('smart.promptPresetDeleted'), 'ok');
    render();
    scheduleSave();
};
if(assetLibrarySelect) assetLibrarySelect.onchange = () => {
    assetLibrarySelectionTouched = true;
    activeAssetLibraryId = assetLibrarySelect.value || '';
    activeAssetCategoryId = '';
    mentionAssetCategoryId = '';
    renderAssetLibrary();
};
if(assetCategorySelect) assetCategorySelect.onchange = () => {
    activeAssetCategoryId = assetCategorySelect.value;
    renderAssetLibrary();
};
if(assetAddCategoryBtn) assetAddCategoryBtn.onclick = async () => {
    const fallbackName = tr('smart.assetFolder');
    const name = await openAssetNameDialog({title:tr('smart.assetNewFolder'), value:fallbackName, placeholder:fallbackName});
    if(!name) return;
    if(assetLibraryIsLocal()){
        const data = await fetch('/api/local-assets/folders', {
            method:'POST',
            headers:{'Content-Type':'application/json'},
            body:JSON.stringify({parent:localAssetFolderPath(), name})
        }).then(async r => {
            if(!r.ok) throw new Error((await r.json().catch(() => ({}))).detail || tr('smart.folderCreateFailed'));
            return r.json();
        });
        setLocalAssetLibraryFromResponse(data);
        activeAssetCategoryId = data.folder?.path || activeAssetCategoryId;
        renderAssetLibrary();
        return;
    }
    const data = await fetch('/api/asset-library/categories', {method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify({library_id:activeAssetLibraryId, name, type:'image'})}).then(r => r.json());
    setActiveAssetTabCategory(data.category?.id || '');
    setAssetLibraryFromResponse(data);
};
if(assetRenameCategoryBtn) assetRenameCategoryBtn.onclick = async () => {
    const cat = activeAssetTabCategory();
    if(!cat) return;
    const name = await openAssetNameDialog({title:tr('smart.assetRenameFolder'), value:cat.name || '', placeholder:tr('smart.assetFolder')});
    if(!name) return;
    if(assetLibraryIsLocal()){
        const data = await fetch('/api/local-assets/folders', {
            method:'PATCH',
            headers:{'Content-Type':'application/json'},
            body:JSON.stringify({path:cat.id || '', name})
        }).then(async r => {
            if(!r.ok) throw new Error((await r.json().catch(() => ({}))).detail || tr('smart.folderRenameFailed'));
            return r.json();
        });
        setLocalAssetLibraryFromResponse(data);
        activeAssetCategoryId = data.folder?.path || activeAssetCategoryId;
        renderAssetLibrary();
        return;
    }
    const data = await fetch(`/api/asset-library/categories/${encodeURIComponent(cat.id)}`, {method:'PATCH', headers:{'Content-Type':'application/json'}, body:JSON.stringify({name})}).then(r => r.json());
    setAssetLibraryFromResponse(data);
};
function hasCanvasImageDrag(event){
    return Array.from(event.dataTransfer?.types || []).includes('application/x-smart-canvas-image');
}
function setAssetDragOver(active){
    if(!assetDropZone || !assetPanel) return;
    assetDropZone.classList.toggle('drag-over', !!active);
    assetPanel.classList.toggle('drag-over', !!active);
}
function handleAssetPanelDragOver(e){
    if(hasCanvasImageDrag(e) || hasSmartImageDropData(e.dataTransfer)){
        e.preventDefault();
        e.stopPropagation();
        e.dataTransfer.dropEffect = 'copy';
        setAssetDragOver(true);
    }
}
async function handleAssetPanelDrop(e){
    if(!hasCanvasImageDrag(e) && !hasSmartImageDropData(e.dataTransfer)) return;
    e.preventDefault();
    e.stopPropagation();
    setAssetDragOver(false);
    const raw = e.dataTransfer.getData('application/x-smart-canvas-image');
    if(raw){
        try {
            const payload = JSON.parse(raw);
            if(payload?.url) await addUrlToAssetLibrary(payload.url, payload.name || '', payload);
            return;
        } catch(e) {
            toast(tr('smart.assetAddFail'));
            return;
        }
    }
    try {
        const payload = await resolveSmartImageDropPayload(e.dataTransfer);
        if(payload.type === 'files') {
            if(assetLibraryIsLocal()) await addFilesToLocalAssetLibrary(payload.files);
            else {
                const uploaded = await uploadFiles(payload.files);
                for(const file of uploaded) if(file?.url) await addUrlToAssetLibrary(file.url, file.name || '');
            }
        } else if(payload.type === 'localPaths') {
            if(assetLibraryIsLocal()) await addLocalPathsToLocalAssetLibrary(payload.localPaths);
            else {
                const imported = await importSmartLocalImages(payload.localPaths);
                for(const file of imported) if(file?.url) await addUrlToAssetLibrary(file.url, file.name || '');
            }
        } else if(payload.type === 'url') {
            await addUrlToAssetLibrary(payload.url, smartImageNameFromUrl(payload.url));
        }
    } catch(err) {
        toast(err.message || tr('smart.assetAddFail'));
    }
}
assetDropZone?.addEventListener('dragover', e => {
    if(hasCanvasImageDrag(e) || hasSmartImageDropData(e.dataTransfer)){
        e.preventDefault();
        e.stopPropagation();
        assetDropZone?.classList.add('drag-over');
    }
});
assetDropZone?.addEventListener('dragleave', () => assetDropZone?.classList.remove('drag-over'));
assetDropZone?.addEventListener('drop', handleAssetPanelDrop);
assetPanel?.addEventListener('dragover', handleAssetPanelDragOver);
assetPanel?.addEventListener('dragleave', e => { if(!assetPanel?.contains(e.relatedTarget)) setAssetDragOver(false); });
assetPanel?.addEventListener('drop', handleAssetPanelDrop);
// #256：右键图片节点「提取文字」→ 服务端 OCR → 复用现有 prompt 节点类型落可编辑文本。
// 镜像 createLocalEditNodeFromImage 的「从图片节点旁创建节点」模式：
// 用 canvasCore.nodeRect 定位、createPromptNode 复用现有类型（不新增节点形态）。
async function createPromptNodeFromOcr(){
    const sourceNodeId = canvasState.createMenuImageNodeId || '';
    canvasState.createMenuImageNodeId = '';
    const sourceNode = canvasState.nodes.find(n => n.id === sourceNodeId);
    const img = sourceNode?.type === NODE_TYPE_IMAGE ? (sourceNode.images || [])[0] : null;
    const assetId = img?.asset_id || '';
    const imageUrl = img?.url || '';
    if(!sourceNode || !img || (!assetId && !imageUrl)){
        toast(tr('smart.ocrNoImage'));
        return;
    }
    const projectId = (canvas?.project_id || canvas?.project || canvasCore.sourceProjectId || '') || '';
    toast(tr('smart.ocrWorking'));
    try{
        const res = await fetch('/api/ocr', {
            method: 'POST',
            headers: {'Content-Type': 'application/json'},
            body: JSON.stringify({project_id: projectId, asset_id: assetId, image_url: imageUrl})
        });
        const data = await res.json().catch(() => null);
        if(!res.ok){
            toast(`${tr('smart.ocrFailed')}: ${data?.detail || res.status}`);
            return;
        }
        const text = String(data?.text || '').trim();
        if(!text){
            toast(tr('smart.ocrEmpty'));
            return;
        }
        const rect = canvasCore.nodeRect(sourceNode);
        const x = rect.x + rect.width + 48;
        const y = Math.max(40, rect.y + Math.max(0, (rect.height - 240) / 2));
        createPromptNode(x, y, {text, sourceNodeId: sourceNode.id, title: tr('smart.ocrPromptTitle')});
        toast(tr('smart.ocrDone'));
    }catch(err){
        toast(`${tr('smart.ocrFailed')}: ${err?.message || err}`);
    }
}
// #253：就地快速重命名——图片节点改首图名（显示名徽章），其余节点类型改 node.title。
// 入口：Tab 快捷键、右键「重命名」卡。提交后 pushUndo + render + scheduleSave。
function quickEditNode(node){
    if(!node) return;
    const target = FireflyQuickEdit.quickEditRenameTarget(node, NODE_TYPE_IMAGE);
    if(!target) return;
    const el = world.querySelector(`.image-node[data-id="${CSS.escape(node.id)}"]`);
    if(!el) return;
    const anchor = target.kind === 'image'
        ? (el.querySelector('.image-name-badge') || el.querySelector('.node-title'))
        : el.querySelector('.node-title');
    if(!anchor) return;
    const img = target.kind === 'image' ? (node.images || [])[0] : null;
    const projectId = smartProjectId();
    const createdAt = node.created_at;
    const mediaKeys = ['output_id', 'id', 'asset_id', 'url'];
    const mediaIdentity = target.kind === 'image' ? mediaKeys.map(key => img[key]) : null;
    FireflyQuickEdit.openQuickEdit({
        anchor,
        getValue: () => target.kind === 'image' ? imageNameLabel(img) : (node.title || ''),
        placeholder: tr('smart.quickEditPlaceholder'),
        onCommit(value){
            const live = canvasState.nodes.find(item => item.id === node.id);
            if(projectId !== smartProjectId() || !live || live.created_at !== createdAt){
                toast(tr('smart.canvasConflict'));
                return;
            }
            let liveImage;
            if(target.kind === 'image'){
                const matches = Array.isArray(live.images) ? live.images.filter(image => image
                    && mediaKeys.every((key, index) => image[key] === mediaIdentity[index])) : [];
                if(matches.length !== 1){ toast('图片已改变，未保存重命名。'); return; }
                [liveImage] = matches;
            }
            if((target.kind === 'image' ? imageNameLabel(liveImage) : live.title) === value) return;
            pushUndo();
            const action = beginSmartNodeHumanEdit([live], [target.kind === 'image' ? 'images' : 'title']);
            if(target.kind === 'image') liveImage.name = value;
            else live.title = value;
            finishSmartNodeHumanEdit(action);
            canvasCore.render();
            canvasCore.scheduleSave();
        },
    });
}
function quickEditFromMenu(){
    const nodeId = canvasState.createMenuImageNodeId || canvasState.createMenuGroupId || selectedNodeIds()[0] || canvasState.selectedId || '';
    canvasState.createMenuImageNodeId = '';
    canvasState.createMenuGroupId = '';
    closeCreateMenu();
    quickEditNode(canvasState.nodes.find(n => n.id === nodeId));
}
// #253：方向键微调选中节点（1px；Shift=10px；分组合其成员一起移动）。
function smartHumanRelatedTargets(ids){
    const targets = new Set(ids);
    return canvasState.nodes.filter(node => targets.has(node.id)
        || (Array.isArray(node.inputNodeIds) && node.inputNodeIds.some(id => targets.has(id)))
        || (isSmartGroupNode(node) && Array.isArray(node.items) && node.items.some(id => targets.has(id)))
        || canvas.connections.some(conn => targets.has(conn.from) && conn.to === node.id));
}
function smartHumanGeometryTargets(ids){
    const targets = new Map();
    const visit = node => {
        if(!node || targets.has(node.id)) return;
        targets.set(node.id, node);
        if(isSmartGroupNode(node)) smartGroupMembers(node).forEach(visit);
    };
    ids.forEach(id => visit(canvasState.nodes.find(node => node.id === id)));
    return [...targets.values()];
}
function nudgeSelectedNodes(dir, step, repeat){
    const ids = selectedNodeIds();
    if(!ids.length) return;
    const dx = dir === 'arrowleft' ? -step : dir === 'arrowright' ? step : 0;
    const dy = dir === 'arrowup' ? -step : dir === 'arrowdown' ? step : 0;
    if(!repeat) pushUndo();
    const action = beginSmartNodeHumanEdit(smartHumanGeometryTargets(ids), ['x','y','w','h']);
    ids.forEach(id => {
        const moved = canvasState.nodes.find(n => n.id === id);
        if(!moved) return;
        if(isSmartGroupNode(moved)) translateSmartNodeWithMembers(moved, dx, dy);
        else { moved.x = Math.round((Number(moved.x) || 0) + dx); moved.y = Math.round((Number(moved.y) || 0) + dy); }
    });
    finishSmartNodeHumanEdit(action);
    render();
    scheduleSave();
}
// #253：Ctrl+D = 复制选中节点（同 Alt 拖复制 duplicateForAltDrag 机制，固定 32px 对角偏移，选中新节点）。
function duplicateSelectedNodes(dx=32, dy=32){
    const ids = selectedNodeIds();
    if(!ids.length || rejectSmartHumanCopy(ids.map(id => canvasState.nodes.find(node => node.id === id)).filter(Boolean))) return;
    pushUndo();
    const idMap = new Map();
    const copies = [];
    ids.forEach(id => {
        const sourceNode = canvasState.nodes.find(n => n.id === id);
        if(!sourceNode) return;
        const copy = canvasCore.smartNewNodeOwnership(cloneSmartNode(sourceNode, dx, dy));
        idMap.set(sourceNode.id, copy.id);
        copies.push(copy);
    });
    if(!copies.length) return;
    copies.forEach(copy => {
        if(Array.isArray(copy.inputNodeIds)) copy.inputNodeIds = copy.inputNodeIds.map(id => idMap.get(id) || id).filter(Boolean);
        if(copy.sourceNodeId) copy.sourceNodeId = idMap.get(copy.sourceNodeId) || copy.sourceNodeId;
    });
    const idSet = new Set(ids);
    const nextConnections = [...(canvas.connections || [])];
    (canvas.connections || []).forEach(conn => {
        if(!idSet.has(conn.from) || !idSet.has(conn.to)) return;
        const mapped = copySmartConnection(conn, idMap);
        if(!mapped || nextConnections.some(c => smartConnectionDedupeKey(c) === smartConnectionDedupeKey(mapped))) return;
        nextConnections.push(mapped);
    });
    canvas.connections = nextConnections;
    canvasState.nodes.push(...copies);
    canvasState.selectedId = copies.length === 1 ? copies[0].id : '';
    canvasState.selectedIds = copies.map(c => c.id);
    canvasState.selectedImage = {nodeId:'', index:-1};
    render();
    scheduleSave();
}
// #253：以视口中心为锚点按因子缩放（Ctrl+/Ctrl-）。
function zoomViewportAroundCenter(factor){
    if(!shell) return;
    const cx = shell.clientWidth / 2;
    const cy = shell.clientHeight / 2;
    const worldX = (cx - viewport.x) / viewport.scale;
    const worldY = (cy - viewport.y) / viewport.scale;
    viewport.scale = safeScale(viewport.scale * factor);
    viewport.x = cx - worldX * viewport.scale;
    viewport.y = cy - worldY * viewport.scale;
    applyViewport();
}
createMenu?.addEventListener('mousedown', event => event.stopPropagation());
createMenu?.addEventListener('click', event => {
    event.stopPropagation();
    const card = event.target.closest('[data-create-type]');
    if(!card) return;
    const type = card.dataset.createType || 'image';
    // #323 票 E：smart-group 右键「设为参考框/取消参考框」——必须放在 createNodeFromMenu 之前拦截
    //（ref-frame 不是节点类型，漏拦会被当图片节点创建）。
    if(type === 'ref-frame'){
        const refGroupId = canvasState.createMenuGroupId;
        closeCreateMenu();
        toggleGroupRefFrame(refGroupId);
        return;
    }
    if(type === 'chat-dock'){ closeCreateMenu(); void openSmartChatDock(); return; }
    if(type === 'ocr') return createPromptNodeFromOcr(); // #256：图片节点右键「提取文字」在本文件内接线（不跨文件引用）
    if(type === 'rename') return quickEditFromMenu(); // #253：右键「重命名」→ 就地快速编辑
    if(type === 'tidy'){ closeCreateMenu(); arrangeSelectedSmartNodes(); return; } // #253：右键「整理排版」→ 复用现有 arrangeSelectedSmartNodes
    createNodeFromMenu(type);
});
function createCanvasStarterImage(pickMedia=false){
    closeCreateMenu();
    const point = viewportCenter();
    // 给节点下方的生成面板留出首屏空间，同时保留上传节点的完整卡片。
    // 720px 高的窗口中，节点上移约 140px 后，上传卡片和运行按钮都能同时进入首屏。
    point.y -= 140 / safeScale(viewport.scale);
    const node = createImageNodeAt(point, [], {select:true});
    if(pickMedia && node?.id) setTimeout(() => pickMediaForSmartNode(node.id), 0);
    return node;
}
canvasEmptyState?.addEventListener('pointerdown', event => event.stopPropagation());
canvasEmptyState?.addEventListener('mousedown', event => event.stopPropagation());
canvasEmptyState?.addEventListener('click', event => event.stopPropagation());
canvasEmptyCreate?.addEventListener('click', event => {
    event.preventDefault();
    event.stopPropagation();
    createCanvasStarterImage(false);
});
canvasEmptyImport?.addEventListener('click', event => {
    event.preventDefault();
    event.stopPropagation();
    createCanvasStarterImage(true);
});
composer.addEventListener('pointerdown', event => event.stopPropagation());
composer.addEventListener('mousedown', event => event.stopPropagation());
composer.addEventListener('click', event => {
    // 点「生成」按钮不要收起已展开的参数栏:否则每生成一次参数栏就被收起,需重新点开。
    // 参数控件(.smart-control)内部点击本就不关;运行按钮也排除,让参数栏熬过生成与重渲染。
    if(!event.target.closest('.smart-control') && !event.target.closest('#runBtn')) closeAllSmartPopovers();
    event.stopPropagation();
});
longContentReader?.addEventListener('pointerdown', event => event.stopPropagation());
longContentReader?.addEventListener('mousedown', event => event.stopPropagation());
longContentReader?.addEventListener('wheel', event => event.stopPropagation(), {passive:true});
longContentReader?.addEventListener('click', event => {
    event.stopPropagation();
    if(event.target === longContentReader) closeLongContentReader();
});
longContentReader?.addEventListener('keydown', event => {
    event.stopPropagation();
    if(event.key === 'Escape'){
        event.preventDefault();
        closeLongContentReader();
        return;
    }
    if(event.key !== 'Tab') return;
    const focusable = [longContentReaderClose, longContentReaderBody].filter(Boolean);
    if(!focusable.length) return;
    event.preventDefault();
    const index = focusable.indexOf(document.activeElement);
    const next = event.shiftKey
        ? (index <= 0 ? focusable.length - 1 : index - 1)
        : (index < 0 || index === focusable.length - 1 ? 0 : index + 1);
    focusable[next].focus({preventScroll:true});
});
longContentReaderClose?.addEventListener('click', event => {
    event.preventDefault();
    event.stopPropagation();
    closeLongContentReader();
});
promptInput.addEventListener('scroll', () => {
    if(composerPromptView.mode !== 'flow' && !composerPromptView.applyingScrollRestore){
        composerPromptView.restoreFlowScroll = false;
    }
});
promptInput.addEventListener('paste', e => {
    e.preventDefault();
    const text = e.clipboardData?.getData('text/plain') || '';
    if(!text) return;
    const sel = window.getSelection();
    if(!sel.rangeCount) return;
    const range = sel.getRangeAt(0);
    range.deleteContents();
    range.insertNode(document.createTextNode(text));
    range.collapse(false);
    sel.removeAllRanges();
    sel.addRange(range);
    // 手动触发 input 事件，让浏览器撤销栈更新
    promptInput.dispatchEvent(new Event('input', {bubbles:true}));
});
promptInput.addEventListener('input', maybeOpenMentionPicker);
promptInput.addEventListener('input', () => {
    // A model popover can remain visible while the pointer is over the
    // parameter row. Close it as soon as the user edits the prompt so it can
    // never cover the editor or interfere with IME candidate composition.
    closeAllSmartPopovers();
    delete promptInput.dataset.preserveDraftOnce;
    const draftTargetId = activeComposerNode()?.id;
    if(draftTargetId) savePromptDraftForCurrent({human:true, nodeId:draftTargetId});
    const currentNode = selectedNode();
    renderInputThumbsRow(currentNode);
    if(composerPromptView.mode === 'flow') renderPromptFlowContext(currentNode);
    syncRunButtonState(selectedNode());
    scheduleSave();
    if(!promptCompositionActive){
        refreshExpandedPromptHeight();
        autosizePromptEditor();
    }
});
promptInput.addEventListener('compositionstart', () => { promptCompositionActive = true; });
promptInput.addEventListener('compositionend', () => {
    promptCompositionActive = false;
    refreshExpandedPromptHeight();
});
promptInput.addEventListener('keyup', maybeOpenMentionPicker);
promptInput.addEventListener('mouseup', saveMentionRange);
promptInput.addEventListener('focus', () => {
    closeAllSmartPopovers();
    saveMentionRange();
});
document.addEventListener('selectionchange', () => {
    rememberConversationTextSelection();
    if(document.activeElement === promptInput) saveMentionRange();
});
promptInput.addEventListener('keydown', event => {
    if(event.key === 'Escape' && composerPromptView.mode === 'flow'){
        event.preventDefault();
        event.stopPropagation();
        exitPromptFlow();
        return;
    }
    if(event.key === 'Escape') closeMentionPicker();
});
promptInput.addEventListener('mouseover', event => {
    const token = event.target.closest?.('.mention-image-token');
    if(!token) return;
    // 音频没有可预览的图像，不能把音频 URL 塞进 <img>（会显示破损图标），直接不弹悬浮预览。
    if(token.dataset.kind === 'audio'){ mentionPreview.style.display = 'none'; return; }
    let media = mentionPreview.querySelector('img,video');
    const isVideo = token.dataset.kind === 'video' || isVideoMediaItem({url:token.dataset.url, kind:token.dataset.kind});
    if(isVideo && media?.tagName?.toLowerCase() !== 'video'){
        media?.replaceWith(document.createElement('video'));
        media = mentionPreview.querySelector('video');
    } else if(!isVideo && media?.tagName?.toLowerCase() !== 'img'){
        media?.replaceWith(document.createElement('img'));
        media = mentionPreview.querySelector('img');
    }
    if(isVideo){
        media.muted = true;
        media.loop = true;
        media.playsInline = true;
        media.preload = 'metadata';
        media.disablePictureInPicture = true;
        media.setAttribute('disablepictureinpicture', '');
        media.setAttribute('controlslist', 'nodownload noplaybackrate noremoteplayback');
        media.src = token.dataset.url || '';
        media.play?.().catch(error => { /* #348: @提及预览视频的自动播放被策略/源拒绝——预览可手动重播 */ });
    } else {
        media.src = token.dataset.url || '';
        media.alt = 'preview';
    }
    const rect = token.getBoundingClientRect();
    mentionPreview.style.left = `${Math.min(window.innerWidth - 236, rect.left)}px`;
    mentionPreview.style.top = `${Math.min(window.innerHeight - 236, rect.bottom + 8)}px`;
    mentionPreview.style.display = 'block';
});
promptInput.addEventListener('mouseout', event => {
    if(event.target.closest?.('.mention-image-token')){
        mentionPreview.style.display = 'none';
        const media = mentionPreview.querySelector('img,video');
        media?.pause?.();
        media?.removeAttribute('src');
        media?.load?.();
    }
});
mentionPicker.addEventListener('mousedown', event => event.stopPropagation());
document.addEventListener('click', event => {
    if(!event.target.closest('[data-extract-prompt-selection]')) closeConversationExtractionMenu();
    if(!event.target.closest('.smart-control')) closeAllSmartPopovers();
    if(!event.target.closest('.mention-picker') && !event.target.closest('#promptInput') && !event.target.closest('[data-input-add-reference]')) closeMentionPicker();
    if(!event.target.closest('.prompt-preset-panel') && !event.target.closest('.prompt-preset-edit') && !event.target.closest('.prompt-preset-save')) closePromptPresetPanel();
    if(!event.target.closest('.prompt-template-panel') && !event.target.closest('.prompt-preset-edit') && !event.target.closest('#composerTemplateBtn')) closePromptTemplatePanel();
});
document.addEventListener('keydown', event => {
    if(event.target.closest?.('#projectVideoChargeDialog')) return;
    if(document.querySelector('#smartHistoryLightbox.open') && !event.altKey && !event.ctrlKey && !event.metaKey){
        if(event.key === 'ArrowLeft'){
            event.preventDefault();
            event.stopPropagation();
            switchSmartHistoryDetailOutput(-1);
            return;
        }
        if(event.key === 'ArrowRight'){
            event.preventDefault();
            event.stopPropagation();
            switchSmartHistoryDetailOutput(1);
            return;
        }
    }
    if(event.key === 'Escape' && document.querySelector('#smartHistoryLightbox.open')){
        event.preventDefault();
        event.stopPropagation();
        closeSmartHistoryLightbox();
        return;
    }
    if(event.key === 'Escape' && closeActiveLongContentSession()){
        event.preventDefault();
        event.stopPropagation();
        return;
    }
    if(event.key === 'Escape' && composerPromptView.mode === 'flow'){
        event.preventDefault();
        exitPromptFlow();
        return;
    }
    if(event.key === 'Escape' && document.querySelector('[data-extract-prompt-selection].open')){
        event.preventDefault();
        closeConversationExtractionMenu();
        return;
    }
    // Generation history is persistent workspace chrome: Escape closes
    // transient layers only; the drawer itself is closed by its button.
    if(event.key === 'Escape') { closeAllSmartPopovers(); closeCreateMenu(); closeSmartCanvasShortcuts(); closePromptPresetPanel(); closePromptTemplatePanel(); }
});
document.getElementById('cropBox').addEventListener('mousedown', event => beginCropDrag(event, cropDragModeFromPointer(event)));
document.querySelectorAll('[data-crop-handle]').forEach(handle => {
    handle.addEventListener('mousedown', event => beginCropDrag(event, `crop-${handle.dataset.cropHandle || 'se'}`));
});
document.querySelectorAll('[data-crop-ratio]').forEach(btn => {
    btn.addEventListener('click', event => {
        event.stopPropagation();
        setCropAspectPreset(btn.dataset.cropRatio || 'free');
    });
});
document.querySelectorAll('[data-outpaint-ratio]').forEach(btn => {
    btn.addEventListener('click', event => {
        event.stopPropagation();
        setOutpaintAspectPreset(btn.dataset.outpaintRatio || 'free');
    });
});
document.getElementById('outpaintFrame').addEventListener('mousedown', event => {
    if(event.target.closest('[data-outpaint-handle]')) return;
    beginCropDrag(event, 'image');
});
document.querySelectorAll('[data-outpaint-handle]').forEach(handle => {
    handle.addEventListener('mousedown', event => beginCropDrag(event, `outpaint-${handle.dataset.outpaintHandle || 'corner'}`));
});
document.getElementById('cropImage').addEventListener('mousedown', event => {
    if(imageEditMode !== 'outpaint' || !cropState) return;
    document.getElementById('cropCanvas')?.classList.add('dragging-image');
    beginCropDrag(event, 'image');
});
document.querySelectorAll('[data-image-edit-mode]').forEach(btn => {
    btn.addEventListener('click', event => {
        event.stopPropagation();
        setImageEditMode(btn.dataset.imageEditMode || 'crop', true);
    });
});
imageEditModal.addEventListener('pointerdown', event => {
    event.stopPropagation();
});
imageEditModal.addEventListener('mousedown', event => {
    event.stopPropagation();
});
imageEditModal.addEventListener('mousemove', event => {
    if(previewPanDrag || previewCompareDrag || imageEditPanDrag || cropDrag) return;
    event.stopPropagation();
});
imageEditModal.addEventListener('click', event => closeImageEditor(event));
imageEditModal.addEventListener('wheel', event => {
    event.stopPropagation();
}, {passive:false});
document.getElementById('previewStage').addEventListener('mousedown', event => {
    if(imageEditMode !== 'preview' || event.button !== 0) return;
    if(event.target.closest('.preview-tools-overlay, .preview-download-overlay')) return;
    if(event.target.closest('.preview-compare-handle')) return;
    if(event.target.closest('video')) return;
    event.preventDefault();
    event.stopPropagation();
    previewPanDrag = {clientX:event.clientX, clientY:event.clientY, startX:previewPan.x, startY:previewPan.y};
});
document.getElementById('imageEditStage').addEventListener('mousedown', event => {
    if(imageEditMode === 'preview' || event.button !== 0) return;
    if(event.target.closest('.image-edit-actions, .preview-tools-overlay, .preview-download-overlay, .crop-box, .crop-handle')) return;
    if(event.target.closest('#editDrawCanvas, #editTextCanvas, .edit-text-inline') && imageEditMode !== 'crop') return;
    const stage = event.currentTarget;
    if(stage.scrollWidth <= stage.clientWidth && stage.scrollHeight <= stage.clientHeight) return;
    event.preventDefault();
    event.stopPropagation();
    imageEditPanDrag = {
        clientX:event.clientX,
        clientY:event.clientY,
        scrollLeft:stage.scrollLeft,
        scrollTop:stage.scrollTop
    };
});
document.getElementById('previewCompareHandle').addEventListener('mousedown', event => {
    if(imageEditMode !== 'preview' || !previewCompareOn || previewCompareIndex < 0) return;
    event.preventDefault();
    event.stopPropagation();
    previewPanDrag = null;
    previewCompareDrag = true;
    setPreviewComparePos(event.clientX);
});
document.getElementById('previewCompareHandle').addEventListener('pointerdown', event => {
    if(imageEditMode !== 'preview' || !previewCompareOn || previewCompareIndex < 0) return;
    event.preventDefault();
    event.stopPropagation();
    event.currentTarget.setPointerCapture?.(event.pointerId);
    previewPanDrag = null;
    previewCompareDrag = true;
    setPreviewComparePos(event.clientX);
});
document.getElementById('previewCompareHandle').addEventListener('pointermove', event => {
    if(!previewCompareDrag) return;
    event.preventDefault();
    event.stopPropagation();
    setPreviewComparePos(event.clientX);
});
document.getElementById('previewCompareHandle').addEventListener('pointerup', event => {
    if(previewCompareDrag){
        event.preventDefault();
        event.stopPropagation();
    }
    previewCompareDrag = false;
    event.currentTarget.releasePointerCapture?.(event.pointerId);
});
document.getElementById('previewCompareHandle').addEventListener('pointercancel', event => {
    previewCompareDrag = false;
    event.currentTarget.releasePointerCapture?.(event.pointerId);
});
document.getElementById('editDrawCanvas').addEventListener('pointerdown', beginEditDraw);
document.getElementById('editDrawCanvas').addEventListener('pointermove', moveEditDraw);
document.getElementById('editDrawCanvas').addEventListener('pointerup', endEditDraw);
document.getElementById('editDrawCanvas').addEventListener('pointercancel', endEditDraw);
document.getElementById('editDrawCanvas').addEventListener('pointerleave', endEditDraw);
document.getElementById('gridJoinCanvas')?.addEventListener('pointerdown', beginGridJoinDrag);
document.getElementById('gridJoinCanvas')?.addEventListener('pointermove', moveGridJoinDrag);
document.getElementById('gridJoinCanvas')?.addEventListener('pointerup', endGridJoinDrag);
document.getElementById('gridJoinCanvas')?.addEventListener('pointercancel', endGridJoinDrag);
document.getElementById('gridJoinCanvas')?.addEventListener('pointerleave', endGridJoinDrag);
document.getElementById('editTextCanvas')?.addEventListener('pointerdown', beginEditText);
document.getElementById('editTextCanvas')?.addEventListener('pointermove', moveEditText);
document.getElementById('editTextCanvas')?.addEventListener('pointerup', endEditText);
document.getElementById('editTextCanvas')?.addEventListener('pointercancel', endEditText);
document.getElementById('editTextCanvas')?.addEventListener('pointerleave', endEditText);
document.getElementById('editTextCanvas')?.addEventListener('dblclick', event => {
    if(imageEditMode !== 'brush' || brushTool !== 'text') return;
    event.preventDefault(); event.stopPropagation();
    const hit = hitEditTextItem(editTextPoint(event));
    if(hit){
        setSelectedEditTextItem(hit.id);
        beginEditTextInline(hit);
    }
});
['paintBrushSize','paintBrushColor'].forEach(id => {
    const control = document.getElementById(id);
    if(!control) return;
    control.addEventListener('input', syncSelectedEditTextStyleFromBrush);
    control.addEventListener('change', () => { editTextDirty = false; });
});
['gridHorizontalLines','gridVerticalLines','gridGapSize'].forEach(id => {
    document.getElementById(id).addEventListener('input', () => {
        syncGridGapValue();
        refreshGridSplitPreview();
    });
});
['imageResizeScaleRange','imageResizeScaleInput'].forEach(id => {
    document.getElementById(id)?.addEventListener('input', event => setImageResizeScale(event.target.value));
});
document.getElementById('imageEditStage').addEventListener('wheel', event => {
    if(!cropState) return;
    event.preventDefault();
    event.stopPropagation();
    if(imageEditMode === 'preview'){
        if(seekPreviewVideoFrames(event.deltaY > 0 ? 1 : -1)) return;
        const factor = event.deltaY < 0 ? 1.12 : 1 / 1.12;
        const frame = document.getElementById('previewFrame');
        const next = zoomPanAroundPoint(
            previewZoom,
            previewPan,
            factor,
            frame?.getBoundingClientRect(),
            event.clientX,
            event.clientY
        );
        previewZoom = next.zoom;
        previewPan = next.pan;
        applyPreviewTransform();
        return;
    }
    if(imageEditMode === 'grid' && gridOperationMode === 'join'){
        const stage = event.currentTarget;
        const oldZoom = imageEditZoom;
        const factor = event.deltaY < 0 ? 1.12 : 1 / 1.12;
        imageEditZoom = Math.max(0.15, Math.min(6.0, imageEditZoom * factor));
        const stageRect = stage.getBoundingClientRect();
        const mx = event.clientX - stageRect.left;
        const my = event.clientY - stageRect.top;
        const contentX = stage.scrollLeft + mx;
        const contentY = stage.scrollTop + my;
        const scale = imageEditZoom / oldZoom;
        refreshGridSplitPreview();
        syncImageEditOverflow();
        updateZoomLabel();
        stage.scrollLeft = contentX * scale - mx;
        stage.scrollTop = contentY * scale - my;
        return;
    }
    const stage = event.currentTarget;
    const oldZoom = imageEditZoom;
    const factor = event.deltaY < 0 ? 1.12 : 1 / 1.12;
    imageEditZoom = Math.max(0.15, Math.min(6.0, imageEditZoom * factor));
    const stageRect = stage.getBoundingClientRect();
    const mx = event.clientX - stageRect.left;
    const my = event.clientY - stageRect.top;
    const contentX = stage.scrollLeft + mx;
    const scale = imageEditZoom / oldZoom;
    const contentY = stage.scrollTop + my;
    applyImageEditZoom(scale);
    stage.scrollLeft = contentX * scale - mx;
    stage.scrollTop = contentY * scale - my;
}, {passive:false});
window.addEventListener('resize', () => {
    scheduleSmartNodeFloatingMenuPosition();
    if(cropState) syncImageEditOverflow();
    if(smartHistoryModal?.classList.contains('open')) scheduleSmartHistoryWindowRender(true);
    const repositionComposer = () => {
        const active = activeComposerNode();
        if(active?.id && composer?.classList.contains('open')) positionComposerForNode(active);
        if(promptNodeFlowView.mode === 'flow') positionPromptNodeFlow();
        if(smartShortcutModal?.classList.contains('open')) positionSmartCanvasShortcuts();
    };
    if((shell?.clientWidth || window.innerWidth || 0) < 720) {
        requestAnimationFrame(() => {
            frameSmartCanvasContentIfNeeded();
            requestAnimationFrame(repositionComposer);
        });
    } else {
        requestAnimationFrame(repositionComposer);
    }
});
window.addEventListener('studio-theme-change', event => applyTheme(event.detail?.theme || 'light'));
try {
    const apiChannel = new BroadcastChannel('studio-api');
    apiChannel.onmessage = async event => {
        if(event.data?.type === 'close-settings') closeSmartSettings();
        if(event.data?.type === 'providers-changed'){
            await refreshSmartConfigFromSettings();
        }
        if(event.data?.type === 'preferences-changed'){
            await refreshAutosavePreferences(event.data.preferences || null);
            if(event.data.preferences?.theme) applyTheme(event.data.preferences.theme);
            if(event.data.preferences?.language && window.StudioI18n) window.StudioI18n.set(event.data.preferences.language);
        }
        if(event.data?.type === 'asset_library_updated') handleAssetLibraryUpdatedMessage(event.data);
        if(event.data?.type === 'canvas_updated') handleCanvasUpdatedMessage(event.data);
    };
    } catch(e) { /* #348: BroadcastChannel 不可用（旧浏览器/被禁用）时静默降级——跨页同步仍有 window message 事件通道（下方 message 监听）兼底 */ }
window.addEventListener('focus', () => {
    if(Date.now() - lastConfigRefreshAt > 1200) refreshSmartConfigFromSettings();
});
window.addEventListener('message', event => {
    if(event.origin && event.origin !== location.origin) return;
    if(event.data?.type === 'settings-prepare-project-library'){
        const requestId = event.data.requestId;
        const source = event.source;
        void (async () => {
            let ok = true;
            if(isProjectCanvasData()){
                while(canvasSyncInFlight) await new Promise(resolve => setTimeout(resolve, 50));
                if(contentDirty) ok = await saveCanvas({automatic:false}) === true;
            }
            try { source?.postMessage({type:'settings-project-library-ready', requestId, ok}, location.origin); } catch(error) {
                // #348: 设置 iframe 已关闭时回不了 ready；设置页会自行超时处理。
                console.warn('[smart-canvas] 回复设置页 project-library-ready 失败', error);
            }
        })();
        return;
    }
    if(event.data?.type === 'close-settings') closeSmartSettings();
    if(event.data?.type === 'studio-theme') applyTheme(event.data.theme || 'light');
    if(event.data?.type === 'providers-changed') refreshSmartConfigFromSettings();
    if(event.data?.type === 'preferences-changed'){
        refreshAutosavePreferences(event.data.preferences || null);
        if(event.data.preferences?.theme) applyTheme(event.data.preferences.theme);
        if(event.data.preferences?.language && window.StudioI18n) window.StudioI18n.set(event.data.preferences.language);
    }
    if(event.data?.type === 'asset_library_updated') handleAssetLibraryUpdatedMessage(event.data);
    if(event.data?.type === 'canvas_updated') handleCanvasUpdatedMessage(event.data);
    if(event.data?.type === 'studio-lang' && window.StudioI18n) {
        window.StudioI18n.set(event.data.lang || 'zh');
    }
});
window.addEventListener('studio-lang-change', () => {
    const saveStateEl = document.getElementById('projectSaveState');
    if(saveStateEl && saveStateEl.dataset.state){
        const saveText = {importing: tr('smart.projectImporting'), saving: tr('smart.projectSaving'), saved: tr('smart.projectSaved'), dirty: tr('smart.projectDirty'), error: tr('smart.projectConflict')};
        if(saveStateEl.dataset.state === 'partial') showProjectMediaSaveState();
        else if(saveText[saveStateEl.dataset.state]) setProjectSaveState(saveStateEl.dataset.state, saveText[saveStateEl.dataset.state]);
    }
    renderDynamicParams();
    renderInputThumbsRow(selectedNode());
    renderAssetLibrary();
    updateSmartHistoryDrawerCollapseUi();
    if(document.getElementById('imageEditModal')?.classList.contains('open')){
        setImageEditMode(imageEditMode);
    }
    if(promptTemplatePanel?.classList?.contains('open')) renderPromptTemplatePanel();
    render();
});
setupSmartSettingsOverlay();
setupSmartTitleEdit();
smartEdgeReveal?.addEventListener('click', jumpToSmartEdgeRevealNode);
shell?.addEventListener('pointerdown', () => {
    if(smartEdgeReveal?.classList.contains('visible')) hideSmartEdgeReveal();
}, true);
window.addEventListener('beforeunload', event => {
    const pending = newUnsavedProjectMedia();
    if(!pending.length || (smartChatDockExitConsent?.projectId === canvasId
        && pending.every(key => smartChatDockExitConsent.media.has(key)))) return;
    event?.preventDefault();
    if(event) event.returnValue = true;
});
window.addEventListener('online', () => {
    if(canvas?.format !== 'firefly-canvas-v1' || !canvasLoadReady || canvasProjectGone) return;
    const state = smartCanvasPendingState();
    if(!state.mediaAttempts?.size) return;
    requestProjectMediaRetry(state);
    scheduleProjectMediaRetry(state);
});
window.addEventListener('pagehide', () => flushPendingCanvasSaveOnExit());
document.addEventListener('visibilitychange', () => {
    if(document.visibilityState === 'hidden') flushPendingCanvasSaveOnExit();
});
smartUndoButton?.addEventListener('click', () => { void performUndo(); });
smartRedoButton?.addEventListener('click', () => { void performRedo(); });
smartSaveButton?.addEventListener('click', event => {
    event.preventDefault();
    void manualSaveCanvas();
});
setupSmartHistoryDrawer();
window.FireflyChatCapture?.connect({
    project: () => canvasLoadReady && !canvasProjectDeleted() ? smartProjectId() || null : null,
    selectedImage: () => {
        const ids = selectedNodeIds();
        const node = ids.length === 1 ? canvasState.nodes.find(item => item.id === ids[0]) : null;
        return node && node.id !== SMART_LOG_PREVIEW_NODE_ID && isSmartImageNode(node) ? node : null;
    },
    isDraftOpen: node => activeComposerNode()?.id === node.id,
    flushDraft: savePromptDraftForCurrent, readDraft: promptPlainText, showDraft: loadPromptDraft,
    beginDraftEdit: node => {
        const edit = beginSmartNodeHumanEdit([node], ['promptDraftText', 'promptDraftHtml'], true);
        return () => finishSmartNodeHumanEdit(edit);
    },
    recordDraftUndo: (before, after) => pushUndo({
        actionDeltaVersion:1, actionDelta:canvasCore.smartCanvasActionDelta({nodes:[before]}, {nodes:[after]}),
    }),
    formatDraft: promptHtmlWithMentionTokens, escapeText: escapeHtml,
    viewCenter: viewportCenter, occupied: () => canvasState.nodes.map(node => canvasCore.nodeRect(node)).filter(Boolean),
    findSpot: CanvasPlacement.findFreeSpot, uploadImage: file => uploadFiles([file]),
    addTextNode: ({x, y}, text) => createPromptNode(x, y, {text, title:tr('smart.chatCaptureTitle')}),
    measureImage: image => {
        const subject = {type:NODE_TYPE_IMAGE, images:[image]};
        return canvasCore.imageLayout(subject.images, canvasCore.mediaNodeDefaultScale(subject), subject);
    },
    addImageNode: ({x, y}, image) => createNode(x, y, [image]),
    redraw: render, save: scheduleSave,
});
const smartChatDockButton = document.getElementById('smartChatDockOpen');
const smartChatDockHelp = document.getElementById('smartChatDockHelp');
let smartChatDockBusy = false;
let smartChatDockExitConsent = null;
function confirmSmartChatDockUnsaved(count){
    const dialog = document.getElementById('smartChatDockUnsaved');
    if(!dialog) return Promise.resolve(false);
    dialog.querySelector('p').textContent = tr('smart.chatDockUnsavedDetail').replace('{count}', String(count));
    dialog.returnValue = 'stay';
    return new Promise(resolve => {
        dialog.addEventListener('close', () => resolve(dialog.returnValue === 'open'), {once:true});
        dialog.showModal();
    });
}
async function openSmartChatDock(){
    if(smartChatDockBusy) return;
    smartChatDockBusy = true;
    try {
        const client = window.FireflyChatDockClient;
        if(window !== window.top){
            if(await client?.toggleDock()) return;
        } else if(isProjectCanvasData() && (await client?.hello())?.supported){
            // The shell fetches the project afresh; do not replace a tab whose edits could not be saved.
            const projectId = canvasId;
            if(!await saveProjectCanvasUntilSettled({retryMedia:true, allowPartial:true}) || canvasId !== projectId) return;
            const media = new Set(newUnsavedProjectMedia());
            if(media.size && !await confirmSmartChatDockUnsaved(media.size)) return;
            if(canvasId !== projectId || newUnsavedProjectMedia().some(key => !media.has(key))) return;
            if(media.size) smartChatDockExitConsent = {projectId, media};
            try {
                if(await client.openDirect()) return;
            } finally { smartChatDockExitConsent = null; }
        }
        if(smartChatDockHelp && !smartChatDockHelp.open) smartChatDockHelp.showModal();
    } finally { smartChatDockBusy = false; }
}
smartChatDockButton?.addEventListener('click', openSmartChatDock);
document.getElementById('smartChatDockInstall')?.addEventListener('click', event => {
    if(!smartSettingsModal || !smartSettingsFrame) return;
    event.preventDefault();
    smartChatDockHelp?.close();
    openSmartSettings('chat-dock');
});

function enterSmartChatDock(){
    if(window !== window.top || !isProjectCanvasData() || params.get('project_mode') !== '1') return;
    // The privileged update keeps the tab but may create a history entry. A restored canvas must not re-enter.
    if(performance.getEntriesByType('navigation')[0]?.type === 'back_forward') return;
    if(debouncedSaveTimer || canvasSyncInFlight) return;
    void window.FireflyChatDockClient?.enterDock();
}
window.onload = async () => {
    applyTheme(localStorage.getItem('studio_theme') || localStorage.getItem('canvas_theme') || 'light');
    loadPromptPresets();
    loadPromptTemplateGroups();
    loadPromptTemplateOverrides();
    await loadPromptTemplates();
    if(window.StudioI18n) window.StudioI18n.apply();
    await loadAutosavePreferences();
    connectAssetLibrarySyncSocket();
    await loadConfig();
    await loadAssetLibrary();
    const canvasLoaded = await loadCanvas();
    if(canvasLoaded){
        syncApiKindToggleVisibility();
        render();
        if(window.parent === window || !window.parent){
            requestAnimationFrame(() => smartAgentViewport.ready());
        }
        enterSmartChatDock();
    }
};
