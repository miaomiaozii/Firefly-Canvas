"""Copy authored canvas structure without transferring paid task ownership (#568)."""
from html import escape
import math
import re
from urllib.parse import quote, unquote, urlsplit
from uuid import uuid4

from app.constants import NODE_TYPE_AGENT, NODE_TYPE_GROUP, NODE_TYPE_IMAGE, NODE_TYPE_LOOP, NODE_TYPE_PROMPT
from app.services import agent_layout, agent_refs
from app.services.agent_batch_prompt import MAX_TEXT, prompt_update
from app.services.agent_errors import agent_error
from app.services.agent_ops_context import current_agent_ops_context
from app.services.canvas_image_refs import prompt_parts
from firefly_projects import ProjectStoreError

_TOOL = "canvas.duplicate"
_MEDIA_TYPES = {NODE_TYPE_IMAGE, "image", "smart-video", "video"}
_CARD_TYPES = {NODE_TYPE_PROMPT, NODE_TYPE_LOOP, *_MEDIA_TYPES}
_TARGET_KEYS = ("to", "target", "toNode", "targetNodeId")
_SOURCE_KEYS = ("from", "source", "fromNode", "sourceNodeId")
_RH_PARAM_KEY = re.compile(r"[\w.-]*::[\w .-]+")
_REF_ARRAYS = ("refs", "references", "promptRefs", "runPromptRefs", "runInputRefs", "manualInputRefs", "input_images")
_MEDIA_PATH = re.compile(r"/api/project-library/([^/]+)/media/([^/]+?)(?:/preview)?/?$")
_COMMON = ("title", "w", "h", "scale", "displayMode", "collapsed")
_TEXT_FIELDS = ("promptSeparator", "promptSplitEnabled", "promptSplitPreviewHeight", "llmEnabled", "llmProvider",
                "llmModel", "llmSystemEnabled", "llmSystemPrompt", "llmInstruction", "llmInstructionHeight")
_LOOP_FIELDS = ("count", "mode", "showPrompt", "imageInput", "loopStart", "imageBatchSize", "inputMode", "variableMode")
_MEDIA_FIELDS = ("count", "mediaType", "media_type", "displayMode", "thumbMode", "singleImageSquareThumb",
                 "runInputMode", "referenceMode")
_SETTINGS = ("engine", "apiKind", "provider_id", "model", "routingMode", "ratio", "aspect_ratio", "resolution",
             "anglePreset", "customRatio", "customRatioWidth", "customRatioHeight", "customSize", "customWidth",
             "customHeight", "width", "height", "size", "count", "quality", "seed", "style", "outputFormat", "imageBackground",
             "promptH",
             "videoMode", "videoRoutingMode", "videoProvider", "videoModel", "videoAspect", "videoResolution",
             "videoRatio", "videoDuration", "videoSeed", "videoEnhancePrompt", "videoEnableUpsample",
             "videoGenerateAudio", "videoCameraFixed", "videoWatermark", "videoMultimodal", "_videoMultimodalUserSet",
             "videoUseFrameRoles", "videoTrustedAsset", "videoTrustedSource", "videoReturnLastFrame", "duration",
             "enhance_prompt", "enable_upsample", "generate_audio", "camera_fixed", "watermark", "return_last_frame",
             "msgenModel", "msCustomModel", "msRatio", "msResolution", "msCustomRatio", "msCustomRatioWidth",
             "msCustomRatioHeight", "msCustomSize", "msCustomWidth", "msCustomHeight", "rhConfigKey", "rhInstanceType",
             "rhKind", "rhId", "rhPayment", "rhConfigId", "comfyWorkflowId")


def _duplicate_invalid(message):
    return agent_error(400, "INVALID_ARGUMENT", message, "请检查节点、连线和项目参考资源后重试。")


def _duplicate_id(value):
    return isinstance(value, str) and bool(value) and value == value.strip()


def _duplicate_finite(value):
    try:
        return type(value) in (int, float) and math.isfinite(value)
    except OverflowError:
        return False


def _duplicate_ids(value):
    return isinstance(value, list) and all(_duplicate_id(item) for item in value) and len(set(value)) == len(value)


def _duplicate_parse(args):
    if (not isinstance(args, dict) or ("node_ids" in args) == ("group_id" in args) or
            args.keys() - {"node_ids", "group_id", "dx", "dy", "replace_refs", "prompt_replace", "with_results"}):
        raise _duplicate_invalid("Supply exactly one of node_ids and group_id with supported options")
    if "node_ids" in args and (not _duplicate_ids(args["node_ids"]) or not 1 <= len(args["node_ids"]) <= 100):
        raise _duplicate_invalid("node_ids must contain 1 to 100 distinct IDs")
    if "group_id" in args and not _duplicate_id(args["group_id"]):
        raise _duplicate_invalid("group_id must be a node ID")
    if any(key in args and not _duplicate_finite(args[key]) for key in ("dx", "dy")):
        raise _duplicate_invalid("dx and dy must be finite numbers")
    if "with_results" in args and type(args["with_results"]) is not bool:
        raise _duplicate_invalid("with_results must be a boolean")
    replacements = args.get("replace_refs", {})
    if not isinstance(replacements, dict):
        raise _duplicate_invalid("replace_refs must map project asset IDs to project asset IDs")
    for old, new in replacements.items():
        agent_refs.validate_asset_id(old)
        agent_refs.validate_asset_id(new)
    changes = args.get("prompt_replace", [])
    if not isinstance(changes, list) or any(
            not isinstance(pair, dict) or pair.keys() != {"from", "to"} or
            not isinstance(pair["from"], str) or not pair["from"] or not isinstance(pair["to"], str)
            for pair in changes):
        raise _duplicate_invalid("prompt_replace must contain literal from/to string pairs with a nonempty from")


def _duplicate_fresh(prefix, occupied):
    while True:
        identity = f"{prefix}-{uuid4().hex}"
        if identity not in occupied:
            occupied.add(identity)
            return identity


def _duplicate_scalars(item, keys):
    # Nested values are admitted only by a field-specific projector, never by a generic deep copy.
    return {key: item[key] for key in keys if key in item and
            (item[key] is None or isinstance(item[key], (str, bool)) or _duplicate_finite(item[key]))}


def _duplicate_safe_settings(value):
    if not isinstance(value, dict):
        raise _duplicate_invalid("Saved runSettings must be an object")
    settings = _duplicate_scalars(value, _SETTINGS)
    if settings.get("videoTrustedSource") in {"cloud", "manual"}:
        settings["videoTrustedSource"] = "library"
    if isinstance(value.get("rhRandomActive"), dict):
        settings["rhRandomActive"] = {key: flag for key, flag in value["rhRandomActive"].items()
                                      if isinstance(key, str) and type(flag) is bool and _RH_PARAM_KEY.fullmatch(key)}
    if isinstance(value.get("rhParams"), dict):
        settings["rhParams"] = {key: {"value": param["value"]} for key, param in value["rhParams"].items()
                                if isinstance(key, str) and _RH_PARAM_KEY.fullmatch(key) and isinstance(param, dict)
                                and isinstance(param.get("value"), str) and not re.search(
                                    r"(?:[a-z][a-z0-9+.-]*://|data:|blob:|/api/|/output/|/assets/|[a-z]:\\|^//)",
                                    param["value"], re.IGNORECASE)}
    return settings


def _duplicate_text(value, pairs):
    if not isinstance(value, str) or len(value) > MAX_TEXT:
        raise _duplicate_invalid("Saved prompt must be bounded text")
    for pair in pairs:
        old, new = pair["from"], pair["to"]
        if len(value) + value.count(old) * (len(new) - len(old)) > MAX_TEXT:
            raise _duplicate_invalid(f"Resulting prompt exceeds {MAX_TEXT} characters")
        value = value.replace(old, new)
    return value


def _duplicate_array(item, key):
    value = item.get(key, [])
    if not isinstance(value, list):
        raise _duplicate_invalid(f"Saved {key} must be an array")
    return value


def _duplicate_aliased_id(item, keys):
    ids = [item[key] for key in keys if key in item]
    if not ids or any(not _duplicate_id(value) or value != ids[0] for value in ids):
        raise _duplicate_invalid("Saved connection has missing or inconsistent endpoints")
    return ids[0]


def _duplicate_position(node):
    x, y = node.get("x", 0), node.get("y", 0)
    if not _duplicate_finite(x) or not _duplicate_finite(y):
        raise _duplicate_invalid("Saved node positions must be finite")
    return x, y


class _DuplicatePlan:
    def __init__(self, store, project_id, canvas, args):
        self.store, self.project_id, self.args = store, project_id, args
        self.with_results = args.get("with_results", False)
        self.pairs = args.get("prompt_replace", [])
        self.replacements = args.get("replace_refs", {})
        self.records = {}
        self.nodes = {}
        self.memberships = {}
        self.edges = _duplicate_array(canvas, "connections")
        self.selected = {}
        for node in _duplicate_array(canvas, "nodes"):
            if not isinstance(node, dict) or not _duplicate_id(node.get("id")) or node["id"] in self.nodes:
                raise _duplicate_invalid("Canvas node identities are invalid or ambiguous")
            self.nodes[node["id"]] = node
            if node.get("type") == NODE_TYPE_GROUP and isinstance(node.get("items"), list):
                for member in node["items"]:
                    if _duplicate_id(member):
                        self.memberships.setdefault(member, set()).add(node["id"])
        if "group_id" in args and not agent_layout.is_layout_frame(self.node(args["group_id"])):
            raise _duplicate_invalid("group_id must select a layout frame")
        for identity in args.get("node_ids") or [args["group_id"]]:
            self.select(identity)
        if len(self.selected) > 100 + int("group_id" in args):
            raise _duplicate_invalid("The selection expands to more than 100 nodes")
        self.node_ids = set(self.nodes)
        self.id_map = {identity: _duplicate_fresh(node["type"], self.node_ids) for identity, node in self.selected.items()}
        for old, new in self.replacements.items():
            if self.record(old)["kind"] != self.record(new)["kind"]:
                raise _duplicate_invalid("Reference replacements must preserve the asset's media kind")
        self.offset = self.placement()

    def node(self, identity):
        if identity not in self.nodes:
            raise agent_error(404, "NODE_NOT_FOUND", f"Node {identity} does not exist", details={"node_id": identity})
        return self.nodes[identity]

    def select(self, identity):
        node = self.node(identity)
        if identity in self.selected:
            return
        self.selected[identity] = node
        if agent_layout.is_layout_frame(node):
            members = node.get("items")
            if (identity in self.memberships or not _duplicate_ids(members) or len(members) > 100 or
                    not agent_layout._valid_bounds(node)):
                raise _duplicate_invalid(f"Layout frame {identity} has invalid bounds or membership")
            for member in members:
                member_type = self.node(member).get("type")
                if self.memberships.get(member) != {identity} or not isinstance(member_type, str) or member_type not in _CARD_TYPES:
                    raise _duplicate_invalid(f"Layout frame {identity} has ambiguous or unsupported members")
                self.select(member)
        elif (not isinstance(node.get("type"), str) or node["type"] not in _CARD_TYPES or
              node.get("chatFrame") or node.get("refFrame") or node.get("smartGroupMember")):
            raise _duplicate_invalid(f"Node {identity} is not a supported card or layout frame")
        for key in ("w", "h", "scale"):
            if key in node and (not _duplicate_finite(node[key]) or node[key] < 0):
                raise _duplicate_invalid(f"Node {identity} has invalid geometry")

    def placement(self):
        if "dx" in self.args:
            return self.args["dx"], self.args.get("dy", 0)
        # Place the whole selection past every existing card. A single translation preserves frame membership.
        right = max(_duplicate_position(n)[0] + max(agent_layout._number(n.get("w")),
                                         agent_layout._size(n, bool(self.memberships.get(n["id"])))[0])
                    for n in self.nodes.values())
        left = min(_duplicate_position(node)[0] for node in self.selected.values())
        dx = right + 48 - left
        if not _duplicate_finite(dx) or not _duplicate_finite(left + dx) or left + dx <= right:
            raise _duplicate_invalid("Cannot place a nonoverlapping copy at the saved coordinates")
        return dx, self.args.get("dy", 0)

    def record(self, identity):
        agent_refs.validate_asset_id(identity)
        if identity not in self.records:
            self.records[identity] = self.load_record(identity)
        return self.records[identity]

    def load_record(self, identity):
        try:
            record = self.store.media_record(self.project_id, identity)
        except ProjectStoreError as exc:
            raise agent_error(400, "REF_NOT_IN_PROJECT", f"Project asset not found: {identity}") from exc
        if record.get("kind") not in {"image", "video", "audio"}:
            raise _duplicate_invalid(f"Asset {identity} has an unsupported media kind")
        return record

    def verify_media(self):
        for identity, record in self.records.items():
            latest = self.load_record(identity)
            if any(latest.get(key) != record.get(key) for key in ("kind", "path", "sha256")):
                raise agent_error(409, "CANVAS_CONFLICT", f"Project asset changed before duplication: {identity}")

    def map_node(self, identity):
        if not _duplicate_id(identity) or identity not in self.nodes:
            raise _duplicate_invalid("Saved reference names a node outside this canvas")
        self.check_scope(self.nodes[identity])
        return self.id_map.get(identity, identity)

    def check_scope(self, record):
        if any(record.get(key) not in (None, "", self.project_id) for key in (
            "project_id", "projectId", "canvas_id", "canvasId", "source_project_id", "sourceProjectId",
            "target_project_id", "targetProjectId", "from_project_id", "to_project_id",
        )):
            raise _duplicate_invalid("Saved canvas record belongs to another project")

    def _media_identity(self, item):
        if not isinstance(item, dict):
            raise _duplicate_invalid("Saved media entries must be objects")
        self.check_scope(item)
        identity = item.get("asset_id")
        url = item.get("url")
        if isinstance(url, str):
            try:
                parsed = urlsplit(url)
                match = _MEDIA_PATH.fullmatch(parsed.path)
            except ValueError:
                match = None
            if match:
                if unquote(match[1]) != self.project_id:
                    raise _duplicate_invalid("Saved media locator belongs to another project")
                located = unquote(match[2])
                if identity not in (None, "", located):
                    raise _duplicate_invalid("Saved asset ID conflicts with its project locator")
                identity = located
        return identity

    def reference(self, item, *, prompt_label=False):
        identity = self._media_identity(item)
        source = item.get("nodeId")
        if item.get("node_id") not in (None, "", source):
            if source not in (None, ""):
                raise _duplicate_invalid("Saved media reference has conflicting source IDs")
            source = item["node_id"]
        index = item.get("imageIndex")
        if item.get("image_index") not in (None, "", index):
            if index not in (None, ""):
                raise _duplicate_invalid("Saved media reference has conflicting image indices")
            index = item["image_index"]
        mapped = self.map_node(source) if source not in (None, "") else None
        if index not in (None, ""):
            if type(index) is not int or index < 0:
                raise _duplicate_invalid("Saved reference image index must be a nonnegative integer")
            if mapped:
                images = _duplicate_array(self.nodes[source], "images")
                if index >= len(images):
                    raise _duplicate_invalid("Saved reference image index is outside its source node")
                indexed = self._media_identity(images[index])
                if identity not in (None, "", indexed) or not indexed:
                    raise _duplicate_invalid("Saved reference image index does not identify its asset")
                identity = indexed
        self.record(identity)
        new_id = self.replacements.get(identity, identity)
        result = self.media_item(item, new_id)
        if prompt_label and isinstance(item.get("name"), str):
            result["name"] = _duplicate_text(item["name"], self.pairs)
        if mapped and new_id == identity and (self.with_results or mapped == source):
            result["nodeId"] = mapped
            if index not in (None, ""):
                result["imageIndex"] = index
        return result

    def media_item(self, item, identity):
        record = self.record(identity)
        if item.get("kind") not in (None, "", record["kind"]):
            raise _duplicate_invalid("Saved media kind does not match the project asset")
        changed_asset = identity != self._media_identity(item)
        safe = _duplicate_scalars(item, ("role", "manualAdded"))
        safe.update(_duplicate_scalars(record if changed_asset else item, ("name", "width", "height", "duration", "mime_type")))
        safe.update(asset_id=identity, kind=record["kind"])
        if not safe.get("name"):
            safe["name"] = record.get("name") or identity
        return safe

    def copy_prompt(self, node, copied):
        if node["type"] in {NODE_TYPE_PROMPT, NODE_TYPE_LOOP}:
            raw = node.get("text", node.get("prompt"))
            if raw is not None:
                rewritten = _duplicate_text(raw, self.pairs)
                copied["text"] = rewritten
                if "prompt" in node:
                    copied["prompt"] = rewritten
            if node["type"] == NODE_TYPE_LOOP:
                if "variablePrompt" in node:
                    copied["variablePrompt"] = _duplicate_text(node["variablePrompt"], self.pairs)
                if "variablePrompts" in node:
                    copied["variablePrompts"] = [_duplicate_text(text, self.pairs) for text in _duplicate_array(node, "variablePrompts")]
            return
        draft = node.get("promptDraftHtml")
        parts = prompt_parts(draft) if isinstance(draft, str) and draft else []
        raw = next((node[key] for key in ("promptDraftText", "prompt", "text", "runPrompt")
                    if isinstance(node.get(key), str)), None)
        mentions = [part for part in parts if "text" not in part]
        if raw is None and parts:
            raw = "".join(part.get("text", f"@{part.get('name', '')}") for part in parts).strip()
        if mentions:
            refs = copied.setdefault("runPromptRefs", [])
            for mention in mentions:
                projected = self.reference(mention, prompt_label=True)
                if not any(ref["asset_id"] == projected["asset_id"] and ref.get("name") == projected["name"]
                           for ref in refs):
                    refs.append(projected)
        if raw is not None:
            rewritten = _duplicate_text(raw, self.pairs)
            copied.update(prompt_update({"type": NODE_TYPE_IMAGE}, rewritten))
            if "text" in node:
                copied["text"] = rewritten
            refs = copied.get("runPromptRefs", [])
            if refs and "@" in rewritten:
                copied["promptDraftHtml"] = self.mention_html(rewritten, refs)

    def mention_html(self, text, refs):
        # Detached nodes lose run snapshots on browser load. Persist only escaped, project-owned tokens.
        by_label = {}
        for ref in refs:
            label = ref.get("name")
            if isinstance(label, str) and label:
                by_label.setdefault(f"@{label}", ref)
        if not by_label:
            return escape(text).replace("\n", "<br>")
        labels = sorted(by_label, key=len, reverse=True)
        fragments, end = [], 0
        for match in re.finditer("|".join(map(re.escape, labels)), text):
            ref = by_label[match.group()]
            prefix = f"/api/project-library/{quote(self.project_id, safe='')}/media/"
            url = prefix + quote(ref["asset_id"], safe="")
            fragments.extend((escape(text[end:match.start()]).replace("\n", "<br>"),
                              '<span class="mention-image-token" contenteditable="false" '
                              f'data-url="{escape(url)}" data-kind="{escape(ref["kind"])}" '
                              f'data-asset-id="{escape(ref["asset_id"])}" data-name="{escape(ref["name"])}" '
                              f'data-node-id="{escape(ref.get("nodeId", ""))}" '
                              f'data-image-index="{ref.get("imageIndex", "")}"><span>{escape(ref["name"])}</span></span>'))
            end = match.end()
        return "".join((*fragments, escape(text[end:]).replace("\n", "<br>")))

    def copy_node(self, node, owner, now, connected):
        self.check_scope(node)
        kind, identity = node["type"], node["id"]
        x, y = _duplicate_position(node)
        x, y = x + self.offset[0], y + self.offset[1]
        if not _duplicate_finite(x) or not _duplicate_finite(y):
            raise _duplicate_invalid("Translated node coordinates must be finite")
        result = _duplicate_scalars(node, _COMMON)
        result.update(id=self.id_map[identity], type=kind, x=x, y=y, created_at=now, updated_at=now,
                      createdBy="agent", agentNodeId=owner)
        if kind == NODE_TYPE_GROUP:
            result.update(layoutFrame=True, items=[self.id_map[member] for member in node["items"]],
                          **_duplicate_scalars(node, ("planSection", "color")))
        elif kind == NODE_TYPE_PROMPT:
            result.update(_duplicate_scalars(node, _TEXT_FIELDS))
        elif kind == NODE_TYPE_LOOP:
            result.update(_duplicate_scalars(node, _LOOP_FIELDS))
        elif kind in _MEDIA_TYPES:
            result.update(_duplicate_scalars(node, _MEDIA_FIELDS))
        if "runSettings" in node:
            result["runSettings"] = _duplicate_safe_settings(node["runSettings"])
        if "inputNodeIds" in node:
            sources = node["inputNodeIds"]
            # Match Ctrl+D for legacy empty slots without masking malformed or repeated IDs (#568).
            if isinstance(sources, list):
                sources = [source for source in sources if source not in (None, "")]
            if not _duplicate_ids(sources) or identity in sources:
                raise _duplicate_invalid("Saved inputNodeIds must contain distinct node IDs")
            result["inputNodeIds"] = [self.map_node(source) for source in sources]
        if node.get("sourceNodeId") not in (None, ""):
            result["sourceNodeId"] = self.map_node(node["sourceNodeId"])
        if kind == NODE_TYPE_GROUP:
            return result
        if "reference_asset_ids" in node:
            refs = _duplicate_array(node, "reference_asset_ids")
            for asset in refs:
                self.record(asset)
            result["reference_asset_ids"] = list(dict.fromkeys(self.replacements.get(asset, asset) for asset in refs))
        for key in _REF_ARRAYS:
            if key in node:
                result[key] = [self.reference(item, prompt_label=key == "runPromptRefs") for item in _duplicate_array(node, key)]
        if self.with_results and "images" in node:
            result["images"] = [self.media_item(item, self._media_identity(item)) for item in _duplicate_array(node, "images")]
        self.copy_prompt(node, result)
        if result["id"] not in connected and (result.get("runInputRefs") or result.get("runPromptRefs")):
            # Preserve validated fallback inputs when the browser clears detached run snapshots.
            manual = result.setdefault("manualInputRefs", [])
            assets = {ref["asset_id"] for ref in manual}
            for ref in (*result.get("runInputRefs", []), *result.get("runPromptRefs", [])):
                if ref["asset_id"] not in assets:
                    manual.append({**ref, "manualAdded": True})
                    assets.add(ref["asset_id"])
        return result

    def copy_edges(self):
        occupied = set()
        inbound = []
        for edge in self.edges:
            if not isinstance(edge, dict):
                raise _duplicate_invalid("Canvas connections must be objects")
            identity = self.store._entity_id(edge)
            if not identity or identity in occupied or ("id" in edge and not _duplicate_id(edge["id"])):
                raise _duplicate_invalid("Canvas connection identities are invalid or ambiguous")
            occupied.add(identity)
            if any(isinstance(edge.get(key), str) and edge[key] in self.selected for key in _TARGET_KEYS):
                inbound.append(edge)
        managed = set()
        for edge in inbound:
            kind = edge.get("kind") or "flow"
            if kind in ("history", "derived_from"):
                # These edges identify the original output's history, not authored workflow inputs.
                continue
            self.check_scope(edge)
            source = self.map_node(_duplicate_aliased_id(edge, _SOURCE_KEYS))
            target = self.id_map[_duplicate_aliased_id(edge, _TARGET_KEYS)]
            if source == target or kind not in ("input", "flow"):
                raise _duplicate_invalid("Unsupported workflow connection kind or self-connection")
            projected = {"id": _duplicate_fresh("edge", occupied), "from": source, "to": target, "kind": kind}
            for key in ("fromPort", "toPort", "sourcePort", "targetPort"):
                if key in edge:
                    if not isinstance(edge[key], str):
                        raise _duplicate_invalid("Saved connection ports must be strings")
                    projected[key] = edge[key]
            if edge.get("agentRef") is True:
                asset = edge.get("asset_id")
                self.record(asset)
                new_asset = self.replacements.get(asset, asset)
                if (kind != "input" or not isinstance(edge.get("role"), str) or edge["role"] not in agent_refs.ROLES or
                        type(edge.get("enabled")) is not bool or agent_refs.managed_order(edge) == float("inf") or
                        (target, new_asset) in managed):
                    raise _duplicate_invalid("Saved managed reference is malformed or duplicates a copied reference")
                agent_refs.media_image(self.store, self.project_id, asset, reference=True)
                if new_asset != asset:
                    agent_refs.media_image(self.store, self.project_id, new_asset, reference=True)
                managed.add((target, new_asset))
                projected.update(agentRef=True, asset_id=new_asset, role=edge["role"],
                                 enabled=edge["enabled"], order=edge["order"])
            elif edge.get("agentRef") not in (None, False) or "asset_id" in edge:
                raise _duplicate_invalid("Saved asset connection is not a managed reference")
            yield {"op": "upsert_edge", "edge": projected}


async def duplicate_canvas_core(project_id: str, args: dict) -> dict:
    from app.routers import api_agent_tools as api

    _duplicate_parse(args)
    context = current_agent_ops_context()
    if not (context and context.project_id == project_id and context.agent_node_id and context.tool == _TOOL
            and context.args == args and _TOOL in api._JOURNALED_TOOLS):
        raise _duplicate_invalid("Matching journaled Agent context is required to duplicate nodes")
    api._validate_project(project_id)
    store = api._app_main.FIREFLY_PROJECT_STORE
    plan = None

    def build(canvas):
        nonlocal plan
        plan = _DuplicatePlan(store, project_id, canvas, args)
        actor = plan.node(context.agent_node_id)
        if actor.get("type") != NODE_TYPE_AGENT:
            raise _duplicate_invalid("The duplicate caller must be an existing Agent in this canvas")
        plan.check_scope(actor)
        now = api._app_main.now_ms()
        edges = list(plan.copy_edges())
        connected = {mutation["edge"]["to"] for mutation in edges}
        mutations = [{"op": "upsert_node", "node": plan.copy_node(node, actor["id"], now, connected)}
                     for node in plan.selected.values()]
        return [*mutations, *edges]

    # Edge-only assets are not checked by the Store's node preview; recheck after the broadcast await.
    await api._apply_mutations_from_snapshot(project_id, build, recheck_before_cas=lambda _canvas: plan.verify_media())
    return api._op_result({"success": True, "node_id_map": plan.id_map})
