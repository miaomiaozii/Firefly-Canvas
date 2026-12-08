"""Validate recorded native browser evidence independently of the fast gate."""

# #651 定性前从门禁移出；随 runner 一起删除，或随 runner 接进全量。
from __future__ import annotations

import hashlib
import json
import re
import zipfile
from pathlib import Path

from PIL import Image, UnidentifiedImageError

if __package__:
    from tools.native_input_evidence import has_trusted_selector_owner_click
else:
    from native_input_evidence import has_trusted_selector_owner_click


NATIVE_BROWSER_VIEWPORTS = ((1920, 1080), (1440, 900), (1280, 720), (1024, 768), (800, 600))
NATIVE_BROWSER_FONTS = ("Inter", "JetBrains Mono", "Space Grotesk")


def native_evidence_path_is_within(path: Path, parent: Path) -> bool:
    try:
        path.relative_to(parent)
        return True
    except ValueError:
        return False


def native_browser_artifact(root: Path, relative: object, label: str) -> Path:
    if not isinstance(relative, str) or not relative or Path(relative).is_absolute():
        raise ValueError(f"{label} must be a non-empty relative path")
    candidate = (root / relative).resolve()
    if not native_evidence_path_is_within(candidate, root) or not candidate.is_file():
        raise ValueError(f"{label} is missing or outside the evidence root: {relative!r}")
    return candidate


def read_native_browser_json(path: Path, label: str) -> object:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as error:
        raise ValueError(f"{label} is not valid UTF-8 JSON: {error}") from error


def validate_project_export_package(path: Path, roundtrip: dict) -> None:
    def read_json(archive: zipfile.ZipFile, name: str) -> object:
        try:
            return json.loads(archive.read(name).decode("utf-8"))
        except (KeyError, UnicodeError, json.JSONDecodeError) as error:
            raise ValueError(f"export package {name} is not valid UTF-8 JSON: {error}") from error

    try:
        with zipfile.ZipFile(path, "r") as archive:
            members = archive.namelist()
            if len(members) != len(set(members)):
                raise ValueError("export package contains duplicate members")
            required = {"manifest.json", "project.json", "canvas.json", "history.json", "media/index.json"}
            if not required.issubset(members):
                raise ValueError("export package is missing required project files")
            if any(Path(name).is_absolute() or ".." in Path(name).parts for name in members):
                raise ValueError("export package contains an unsafe member path")

            manifest = read_json(archive, "manifest.json")
            if not isinstance(manifest, dict) or (
                manifest.get("format") != "firefly-package-v1"
                or manifest.get("project_id") != roundtrip.get("project_id")
            ):
                raise ValueError("export package manifest identity is invalid")
            declared = manifest.get("files")
            if not isinstance(declared, list) or not all(isinstance(item, dict) for item in declared):
                raise ValueError("export package manifest files are invalid")
            declared_by_path = {item.get("path"): item for item in declared}
            if (
                len(declared_by_path) != len(declared)
                or set(declared_by_path) != set(members) - {"manifest.json"}
            ):
                raise ValueError("export package members do not match its manifest")
            for name, item in declared_by_path.items():
                if not isinstance(name, str):
                    raise ValueError("export package manifest contains an invalid path")
                payload = archive.read(name)
                if item.get("size") != len(payload) or item.get("sha256") != hashlib.sha256(payload).hexdigest():
                    raise ValueError(f"export package member hash is invalid: {name}")

            project = read_json(archive, "project.json")
            canvas = read_json(archive, "canvas.json")
            history = read_json(archive, "history.json")
            media_index = read_json(archive, "media/index.json")
            project_id = roundtrip.get("project_id")
            asset_ids = roundtrip.get("media_asset_ids")
            if (
                not isinstance(project, dict)
                or project.get("id") != project_id
                or not isinstance(canvas, dict)
                or canvas.get("id") != project_id
                or canvas.get("project_id") != project_id
                or len(canvas.get("nodes") or []) != roundtrip.get("node_count")
                or len(canvas.get("connections") or []) != roundtrip.get("connection_count")
                or not isinstance(history, dict)
                or not isinstance(history.get("records"), list)
                or roundtrip.get("generated_asset_id")
                not in {
                    record.get("output_asset_id")
                    for record in history["records"]
                    if isinstance(record, dict)
                }
                or not isinstance(media_index, dict)
                or not isinstance(media_index.get("items"), dict)
                or set(media_index["items"]) != set(asset_ids or [])
            ):
                raise ValueError("export package project scope is invalid")
            for asset_id, record in media_index["items"].items():
                if not isinstance(record, dict):
                    raise ValueError("export package media index is invalid")
                filename = record.get("filename")
                member = f"media/{filename}" if isinstance(filename, str) else ""
                if member not in declared_by_path:
                    raise ValueError(f"export package media file is missing: {asset_id}")
                payload = archive.read(member)
                if (
                    record.get("asset_id") != asset_id
                    or record.get("size") != len(payload)
                    or record.get("sha256") != hashlib.sha256(payload).hexdigest()
                ):
                    raise ValueError(f"export package media identity is invalid: {asset_id}")
    except (OSError, zipfile.BadZipFile) as error:
        raise ValueError(f"export package is not a valid .fly archive: {error}") from error


def numeric_coordinate(value: object) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def browser_target_tag(value: object) -> str:
    if not isinstance(value, str) or not value.strip():
        return ""
    return re.split(r"[.#]", value.strip(), maxsplit=1)[0].lower()


def browser_points_match(first: object, second: object) -> bool:
    if not isinstance(first, dict) or not isinstance(second, dict):
        return False
    if not all(numeric_coordinate(point.get(axis)) for point in (first, second) for axis in ("x", "y")):
        return False
    return abs(first["x"] - second["x"]) <= 1 and abs(first["y"] - second["y"]) <= 1


def expected_native_focus(operation: dict) -> bool:
    focus = operation.get("focus_after")
    if not isinstance(focus, str) or not focus:
        return False
    if operation.get("action") == "click":
        selector = operation.get("selector")
        if isinstance(selector, str) and ".project-open" in selector:
            return focus.startswith("button.project-open")
        if isinstance(selector, str) and ".project-more" in selector:
            return focus.startswith("button#project-more-") and "project-more" in focus.split(".")[1:]
        if isinstance(selector, str) and ".project-duplicate" in selector:
            return focus.startswith("button.") and "project-duplicate" in focus.split(".")[1:]
        if isinstance(selector, str) and ".project-cleanup-preview" in selector:
            return focus.startswith("button.") and "project-cleanup-preview" in focus.split(".")[1:]
        if isinstance(selector, str) and ".prompt-node-text" in selector:
            return focus.startswith("textarea.prompt-node-text")
        project_controls = {
            "#showCreate": "button#showCreate",
            "#projectName": "input#projectName",
            '#createForm button[type="submit"]': "button.button.primary",
            '#createMenu [data-create-type="prompt"]': "button.create-card",
            '#createMenu [data-create-type="image"]': "button.create-card",
            "#canvasEmptyImport": "button#canvasEmptyImport",
            "#closeCleanupPreview": "button#closeCleanupPreview",
            "#confirmCleanup": "button#confirmCleanup",
            ".smart-back": "button.smart-back",
        }
        expected = project_controls.get(selector)
        if expected:
            return focus.startswith(expected)
        return focus.startswith("body")
    if operation.get("action") == "drag" and operation.get("selector") == "#shell":
        return focus.startswith("div#shell")
    if operation.get("action") == "keyboard":
        observed_target = operation.get("observed_target")
        if isinstance(observed_target, str) and observed_target.startswith("input#projectName"):
            return focus.startswith("input#projectName")
        if isinstance(observed_target, str) and observed_target.startswith("textarea.prompt-node-text"):
            return focus.startswith("textarea.prompt-node-text")
        if isinstance(observed_target, str) and observed_target.startswith("body"):
            return focus.startswith("body")
        if isinstance(observed_target, str) and observed_target.startswith("div#shell"):
            return focus.startswith("div#shell")
        return False
    return focus.startswith("body")


def validate_image_organization(
    root: Path,
    organization: object,
    screenshot_references: list,
) -> None:
    if not isinstance(organization, dict) or organization.get("status") != "passed":
        raise ValueError("image organization evidence is missing or failed")
    project_id = organization.get("project_id")
    if not isinstance(project_id, str) or not project_id or organization.get("reopened_project_id") != project_id:
        raise ValueError("image organization project identity is invalid")

    operations_path = native_browser_artifact(
        root,
        organization.get("operations"),
        "image organization operations",
    )
    operations = []
    for line_number, line in enumerate(operations_path.read_text(encoding="utf-8").splitlines(), start=1):
        try:
            operation = json.loads(line)
        except json.JSONDecodeError as error:
            raise ValueError(
                f"native image organization operation {line_number} is not valid JSON: {error}"
            ) from error
        if not isinstance(operation, dict):
            raise ValueError(f"native image organization operation {line_number} is invalid")
        operations.append(operation)

    expected_steps = [
        ("click", "empty-import", (), None),
        ("file-upload", "dynamic-input", (), None),
        ("drag", "image-node", (), None),
        ("click", "shell", (), None),
        ("click", "create-image", (), None),
        # .node-drop opens the media picker on dblclick (not click) so it does not
        # conflict with single-click node selection; the test uses click_count=2.
        ("double_click", "image-drop", (), None),
        ("file-upload", "dynamic-input", (), None),
        ("drag", "image-node", (), None),
        ("drag", "shell", ("Control",), None),
        ("keyboard", "body", ("Control",), "g"),
        ("click", "group-node", (), None),
        ("drag", "group-node", (), None),
        ("drag", "group-resize", (), None),
        ("keyboard", "body", ("Control", "Shift"), "g"),
        ("keyboard", "body", (), "Escape"),
        ("click", "save", (), None),
        ("click", "back", (), None),
        ("click", "project-open", (), None),
    ]
    if len(operations) != len(expected_steps):
        raise ValueError("native image organization journey is incomplete")
    def selector_matches(role: str, selector: object) -> bool:
        if not isinstance(selector, str):
            return False
        exact = {
            "empty-import": "#canvasEmptyImport",
            "dynamic-input": 'body > input[type="file"]:not(#fileInput)',
            "shell": "#shell",
            "create-image": '#createMenu [data-create-type="image"]',
            "save": "#smartSaveButton",
            "back": ".smart-back",
        }
        if role in exact:
            return selector == exact[role]
        if role == "project-open":
            return selector == ".project-open" or selector.endswith(" .project-open")
        if role == "image-node":
            return selector.startswith(".image-node[data-id=") and selector.endswith("]")
        if role == "image-drop":
            return selector.startswith(".image-node[data-id=") and selector.endswith("] .node-drop")
        if role == "group-resize":
            return selector.startswith(".image-node.smart-group-node[data-id=") and selector.endswith("] .node-resize-handle")
        if role == "group-node":
            return selector.startswith(".image-node.smart-group-node[data-id=") and selector.endswith("]")
        return role == "body"

    upload_batches: list[list[dict[str, object]]] = []
    for sequence, (operation, expected) in enumerate(zip(operations, expected_steps), start=1):
        action, selector_role, modifiers, expected_key = expected
        if operation.get("sequence") != sequence or operation.get("action") != action:
            raise ValueError("native image organization journey order is invalid")
        if operation.get("trusted") is not True:
            raise ValueError("native image organization journey contains an untrusted event")
        if action == "keyboard":
            if (
                operation.get("key") != expected_key
                or operation.get("observed_key") != expected_key
                or operation.get("observed_type") != "keyup"
                or operation.get("modifiers") != list(modifiers)
                or operation.get("observed_modifiers") != list(modifiers)
            ):
                raise ValueError("native image organization keyboard evidence is invalid")
            continue
        if not selector_matches(selector_role, operation.get("selector")):
            raise ValueError("native image organization selector evidence is invalid")
        if action == "file-upload":
            files = operation.get("files")
            if (
                operation.get("observed_type") != "change"
                or operation.get("observed_modifiers") != []
                or operation.get("observed_target") != operation.get("focus_after")
                or not str(operation.get("observed_target") or "").startswith("input")
                or not isinstance(files, list)
                or not files
                or not all(isinstance(item, dict) for item in files)
            ):
                raise ValueError("native image organization upload focus evidence is invalid")
            upload_batches.append(files)
            continue
        expected_button = 2 if operation.get("button") == "right" else 0
        if operation.get("observed_button") != expected_button:
            raise ValueError("native image organization mouse button evidence is invalid")
        # double_click (e.g. .node-drop media picker on dblclick) is validated
        # like a click: pointer from ``point``/``observed_point`` (not ``end``),
        # requires unobscured + trusted owner, and observed_type is ``dblclick``.
        is_click_like = action in ("click", "double_click")
        point = operation.get("point") if is_click_like else operation.get("end")
        if is_click_like and expected_button == 2:
            expected_observed_type = "contextmenu"
        elif action == "double_click":
            expected_observed_type = "dblclick"
        elif action == "click":
            expected_observed_type = "click"
        else:
            expected_observed_type = "mouseup"
        if (
            operation.get("observed_type") != expected_observed_type
            or (is_click_like and operation.get("observed_release_type") != "mouseup")
            or not browser_points_match(point, operation.get("observed_point"))
            or not browser_target_tag(operation.get("hit"))
            or not browser_target_tag(operation.get("observed_target"))
            or not expected_native_focus(operation)
        ):
            raise ValueError("native image organization pointer evidence is invalid")
        if is_click_like and (
            operation.get("unobscured") is not True
            or not has_trusted_selector_owner_click(
                operation,
                button="right" if expected_button == 2 else "left",
            )
        ):
            raise ValueError("native image organization click evidence is obscured or changed owner")
        if action == "drag" and (
            operation.get("observed_within_selector") is not True
            or operation.get("modifiers") != list(modifiers)
            or operation.get("observed_modifiers") != list(modifiers)
        ):
            raise ValueError("native image organization drag evidence is invalid")
        if action == "drag":
            expected_release_selector = (
                "#shell" if selector_role in {"shell", "group-resize"} else operation.get("selector")
            )
            if operation.get("release_selector") != expected_release_selector:
                raise ValueError("native image organization drag release evidence is invalid")

    if len(upload_batches) != 2:
        raise ValueError("image organization upload batches are invalid")
    uploaded_files = [item for batch in upload_batches for item in batch]
    if [item.get("name") for item in uploaded_files] != [
        "landscape.png",
        "portrait.png",
        "square.png",
    ]:
        raise ValueError("image organization upload order is invalid")

    assets = organization.get("assets")
    if not isinstance(assets, list) or len(assets) != 3 or not all(isinstance(item, dict) for item in assets):
        raise ValueError("image organization original media evidence is invalid")
    assets_by_id = {item.get("asset_id"): item for item in assets}
    if len(assets_by_id) != 3 or not all(isinstance(asset_id, str) and asset_id for asset_id in assets_by_id):
        raise ValueError("image organization original media identity is invalid")
    files_by_name = {item.get("name"): item for item in uploaded_files}
    if len(files_by_name) != 3:
        raise ValueError("image organization upload identities are incomplete")
    asset_names = [item.get("name") for item in assets]
    if len(asset_names) != len(set(asset_names)) or set(asset_names) != set(files_by_name):
        raise ValueError("image organization uploaded asset identities are invalid")
    for asset in assets:
        source_width = asset.get("source_width")
        source_height = asset.get("source_height")
        uploaded = files_by_name.get(asset.get("name"))
        if (
            not numeric_coordinate(source_width)
            or not numeric_coordinate(source_height)
            or source_width <= 0
            or source_height <= 0
            or not isinstance(uploaded, dict)
            or uploaded.get("size") != asset.get("size")
            or uploaded.get("sha256") != asset.get("sha256")
        ):
            raise ValueError("image organization original media identity is invalid")
    original_hashes = {asset_id: item.get("sha256") for asset_id, item in assets_by_id.items()}
    if (
        organization.get("media_before") != original_hashes
        or organization.get("media_after") != original_hashes
    ):
        raise ValueError("image organization original media changed during organization")
    if organization.get("reopened_media_hashes") != original_hashes:
        raise ValueError("image organization reopened media hashes are invalid")

    def validate_ratios(value: object, *, expected_ids: set[str], label: str) -> None:
        if (
            not isinstance(value, list)
            or len(value) != len(expected_ids)
            or not all(isinstance(item, dict) for item in value)
        ):
            raise ValueError(f"image organization {label} ratios are missing")
        observed_ids = [item.get("asset_id") for item in value]
        if len(observed_ids) != len(set(observed_ids)) or set(observed_ids) != expected_ids:
            raise ValueError(f"image organization {label} ratio identities are invalid")
        for item in value:
            asset = assets_by_id.get(item.get("asset_id"))
            display_ratio = item.get("display_ratio")
            expected_ratio = asset["source_width"] / asset["source_height"] if asset else 0
            if (
                not numeric_coordinate(display_ratio)
                or display_ratio <= 0
                or abs(display_ratio - expected_ratio) > 0.03
            ):
                raise ValueError(f"image organization {label} aspect ratio changed")

    ordinary_ids = {
        asset_id
        for asset_id, asset in assets_by_id.items()
        if asset.get("name") in {"landscape.png", "portrait.png"}
    }
    all_asset_ids = set(assets_by_id)
    if len(ordinary_ids) != 2:
        raise ValueError("image organization ordinary ratio identities are invalid")
    validate_ratios(organization.get("ordinary_ratios"), expected_ids=ordinary_ids, label="ordinary")
    validate_ratios(organization.get("group_ratios"), expected_ids=all_asset_ids, label="group")
    validate_ratios(organization.get("ungroup_ratios"), expected_ids=all_asset_ids, label="ungroup")
    ungrouped = organization.get("ungrouped")
    validate_ratios(ungrouped, expected_ids=all_asset_ids, label="ungrouped")
    if not isinstance(ungrouped, list):
        raise ValueError("image organization ungroup layout is invalid")
    rectangles = []
    for item in ungrouped:
        rect = item.get("rect")
        if not isinstance(rect, dict):
            raise ValueError("image organization ungroup geometry is invalid")
        values = tuple(rect.get(key) for key in ("x", "y", "width", "height"))
        if not all(numeric_coordinate(value) for value in values) or values[2] <= 0 or values[3] <= 0:
            raise ValueError("image organization ungroup geometry is invalid")
        if item.get("clipped") is not False:
            raise ValueError("image organization ungrouped media is clipped")
        rectangles.append(values)
    for index, (x1, y1, width1, height1) in enumerate(rectangles):
        for x2, y2, width2, height2 in rectangles[index + 1 :]:
            if x1 < x2 + width2 and x2 < x1 + width1 and y1 < y2 + height2 and y2 < y1 + height1:
                raise ValueError("image organization ungrouped media overlaps")

    before = organization.get("group_size_before")
    after = organization.get("group_size_after")
    if not all(
        isinstance(size, dict)
        and all(numeric_coordinate(size.get(axis)) and size[axis] > 0 for axis in ("width", "height"))
        for size in (before, after)
    ) or before == after:
        raise ValueError("image organization group resize evidence is invalid")
    if (
        organization.get("controls_reachable") is not True
        or organization.get("page_horizontal_overflow") is not False
        or organization.get("reopened_preserved") is not True
    ):
        raise ValueError("image organization viewport or reopen evidence is invalid")
    screenshots = {
        organization.get("organized_screenshot"),
        organization.get("ungrouped_screenshot"),
    }
    if None in screenshots or len(screenshots) != 2 or not screenshots.issubset(set(screenshot_references)):
        raise ValueError("image organization screenshots are invalid")


def validate_native_browser_screenshot(path: Path, viewport: tuple[int, int]) -> dict:
    try:
        with Image.open(path) as image:
            image.load()
            if image.format != "PNG":
                raise ValueError(f"screenshot is not a PNG: {path.name!r}")
            if image.size != viewport:
                raise ValueError(
                    f"screenshot dimensions {image.size!r} do not match viewport {viewport!r}: {path.name!r}"
                )
            extrema = image.convert("RGB").getextrema()
    except (OSError, UnidentifiedImageError) as error:
        raise ValueError(f"screenshot is not a decodable PNG: {path.name!r}: {error}") from error
    if not any(low != high for low, high in extrema):
        raise ValueError(f"screenshot has no visible variation: {path.name!r}")
    return {
        "path": str(path),
        "width": viewport[0],
        "height": viewport[1],
        "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
    }


def validate_native_browser_artifacts(artifact_root: Path) -> dict:
    root = artifact_root.resolve()
    manifest_path = root / "manifest.json"
    if not manifest_path.is_file():
        raise ValueError("manifest.json is missing")
    manifest = read_native_browser_json(manifest_path, "manifest.json")
    if not isinstance(manifest, dict):
        raise ValueError("manifest.json must contain an object")
    if manifest.get("schema_version") != 1 or manifest.get("journey") != "core-canvas":
        raise ValueError("manifest identity must be schema 1 for the core-canvas journey")
    if manifest.get("status") != "passed" or manifest.get("first_failure") is not None:
        raise ValueError("manifest must be passed with no first failure")
    if manifest.get("retries") not in (None, [], 0):
        raise ValueError("native browser evidence must not contain retries")

    environment = manifest.get("environment")
    if not isinstance(environment, dict):
        raise ValueError("manifest environment is missing")
    browser = environment.get("browser")
    if not isinstance(browser, dict):
        raise ValueError("manifest browser identity is missing")
    if (
        environment.get("os") != "Windows"
        or environment.get("dpr") != 1
        or environment.get("color_scheme") != "light"
        or environment.get("fonts") != list(NATIVE_BROWSER_FONTS)
        or browser.get("name") != "Google Chrome"
        or browser.get("channel") != "stable"
        or not isinstance(browser.get("version"), str)
        or not browser["version"].strip()
    ):
        raise ValueError("manifest environment is not the fixed Windows Chrome stable profile")

    attempts = manifest.get("attempts")
    if not isinstance(attempts, list) or [attempt.get("viewport") for attempt in attempts if isinstance(attempt, dict)] != [
        list(viewport) for viewport in NATIVE_BROWSER_VIEWPORTS
    ]:
        raise ValueError("attempts must cover the five canonical viewports exactly once and in order")

    validated_screenshots = []
    screenshot_evidence = []
    for attempt, viewport in zip(attempts, NATIVE_BROWSER_VIEWPORTS, strict=True):
        if not isinstance(attempt, dict) or attempt.get("status") != "passed":
            raise ValueError(f"viewport {viewport[0]}x{viewport[1]} did not pass")
        if attempt.get("retry") not in (None, False, 0) or attempt.get("retries") not in (None, [], 0):
            raise ValueError(f"viewport {viewport[0]}x{viewport[1]} contains retry evidence")
        observed = attempt.get("observed")
        expected_fonts = {font: True for font in NATIVE_BROWSER_FONTS}
        if not isinstance(observed, dict) or (
            observed.get("width") != viewport[0]
            or observed.get("height") != viewport[1]
            or observed.get("dpr") != 1
            or observed.get("color_scheme") != "light"
            or observed.get("theme") != "light"
            or observed.get("fonts") != expected_fonts
        ):
            raise ValueError(f"viewport {viewport[0]}x{viewport[1]} environment observation is invalid")
        if attempt.get("unexpected_console_errors") != 0:
            raise ValueError(f"viewport {viewport[0]}x{viewport[1]} has unexpected console errors")

        roundtrip = attempt.get("project_roundtrip")
        if not isinstance(roundtrip, dict) or roundtrip.get("status") != "passed":
            raise ValueError(f"viewport {viewport[0]}x{viewport[1]} has no passed project roundtrip")
        project_id = roundtrip.get("project_id")
        canvas_id = roundtrip.get("canvas_id")
        node_id = roundtrip.get("node_id")
        before_position = roundtrip.get("position_before")
        after_position = roundtrip.get("position_after")
        generated_position_before = roundtrip.get("generated_position_before")
        generated_position_after = roundtrip.get("generated_position_after")
        revision_after_save = roundtrip.get("revision_after_save")
        revision_after_reopen = roundtrip.get("revision_after_reopen")
        media_asset_ids = roundtrip.get("media_asset_ids")
        duplicate_media_asset_ids = roundtrip.get("duplicate_media_asset_ids")
        export_media_asset_ids = roundtrip.get("export_media_asset_ids")
        referenced_asset_id = roundtrip.get("referenced_asset_id")
        generated_asset_id = roundtrip.get("generated_asset_id")
        unreferenced_asset_id = roundtrip.get("unreferenced_asset_id")
        duplicate_project_id = roundtrip.get("duplicate_project_id")
        valid_asset_ids = (
            isinstance(media_asset_ids, list)
            and len(media_asset_ids) == 3
            and len(set(media_asset_ids)) == 3
            and all(isinstance(asset_id, str) and asset_id for asset_id in media_asset_ids)
            and set(media_asset_ids) == {referenced_asset_id, generated_asset_id, unreferenced_asset_id}
        )
        if (
            not isinstance(project_id, str)
            or not project_id
            or roundtrip.get("reopened_project_id") != project_id
            or not isinstance(canvas_id, str)
            or not canvas_id
            or canvas_id != project_id
            or not isinstance(node_id, str)
            or not node_id
            or not isinstance(roundtrip.get("node_count"), int)
            or roundtrip["node_count"] < 3
            or not isinstance(roundtrip.get("connection_count"), int)
            or roundtrip["connection_count"] < 1
            or roundtrip.get("save_status") != "saved"
            or not isinstance(revision_after_save, int)
            or revision_after_save < 1
            or revision_after_reopen != revision_after_save
            or not all(
                isinstance(position, dict)
                and numeric_coordinate(position.get("x"))
                and numeric_coordinate(position.get("y"))
                for position in (before_position, after_position)
            )
            or before_position == after_position
            or roundtrip.get("browser_augmented_save") is not True
            or not all(
                isinstance(position, dict)
                and numeric_coordinate(position.get("x"))
                and numeric_coordinate(position.get("y"))
                for position in (generated_position_before, generated_position_after)
            )
            or generated_position_before == generated_position_after
            or not valid_asset_ids
            or roundtrip.get("history_output_asset_id") != generated_asset_id
            or roundtrip.get("duplicate_via_native_ui") is not True
            or not isinstance(duplicate_project_id, str)
            or not duplicate_project_id
            or duplicate_project_id == project_id
            or roundtrip.get("duplicate_canvas_id") != duplicate_project_id
            or roundtrip.get("duplicate_node_count") != roundtrip.get("node_count")
            or roundtrip.get("duplicate_connection_count") != roundtrip.get("connection_count")
            or duplicate_media_asset_ids != media_asset_ids
            or roundtrip.get("duplicate_provenance_preserved") is not True
            or roundtrip.get("duplicate_paths_independent") is not True
            or roundtrip.get("export_project_id") != project_id
            or export_media_asset_ids != media_asset_ids
            or roundtrip.get("trashed_project_id") != duplicate_project_id
            or roundtrip.get("restored_project_id") != duplicate_project_id
            or roundtrip.get("source_project_preserved") is not True
            or roundtrip.get("restored_duplicate_preserved") is not True
            or roundtrip.get("export_manifest_verified") is not True
            or roundtrip.get("export_media_bytes_preserved") is not True
            or roundtrip.get("export_history_preserved") is not True
            or roundtrip.get("reopened_canvas_preserved") is not True
            or roundtrip.get("reopened_history_preserved") is not True
            or roundtrip.get("reopened_media_preserved") is not True
        ):
            raise ValueError(f"viewport {viewport[0]}x{viewport[1]} project roundtrip evidence is invalid")

        operations_path = native_browser_artifact(root, attempt.get("operations"), "operations")
        operations = []
        try:
            lines = operations_path.read_text(encoding="utf-8").splitlines()
            operations = [json.loads(line) for line in lines if line.strip()]
        except (OSError, UnicodeError, json.JSONDecodeError) as error:
            raise ValueError(f"operations are not valid UTF-8 JSON Lines: {error}") from error
        if not operations or not all(isinstance(operation, dict) for operation in operations):
            raise ValueError(f"viewport {viewport[0]}x{viewport[1]} has no operation evidence")
        if [operation.get("sequence") for operation in operations] != list(range(1, len(operations) + 1)):
            raise ValueError(f"viewport {viewport[0]}x{viewport[1]} operation sequence is not contiguous")
        if any(operation.get("trusted") is not True for operation in operations):
            raise ValueError(f"viewport {viewport[0]}x{viewport[1]} contains untrusted input")
        action_names = {operation.get("action") for operation in operations}
        if not {"click", "keyboard", "drag"}.issubset(action_names):
            raise ValueError(f"viewport {viewport[0]}x{viewport[1]} lacks click, keyboard, or drag evidence")
        for operation in operations:
            action = operation.get("action")
            if action == "click":
                point = operation.get("point")
                observed_button = operation.get("observed_button")
                expected_button = 2 if operation.get("button") == "right" else 0
                if (
                    not isinstance(observed_button, int)
                    or isinstance(observed_button, bool)
                    or observed_button != expected_button
                ):
                    raise ValueError(
                        f"viewport {viewport[0]}x{viewport[1]} mouse button evidence is invalid"
                    )
                if (
                    operation.get("unobscured") is not True
                    or not has_trusted_selector_owner_click(
                        operation,
                        button="right" if operation.get("button") == "right" else "left",
                    )
                    or not isinstance(point, dict)
                    or not numeric_coordinate(point.get("x"))
                    or not numeric_coordinate(point.get("y"))
                    or not browser_points_match(point, operation.get("observed_point"))
                    or operation.get("observed_type")
                    != ("contextmenu" if operation.get("button") == "right" else "click")
                    or operation.get("observed_release_type") != "mouseup"
                    or not browser_target_tag(operation.get("hit"))
                    or browser_target_tag(operation.get("hit"))
                    != browser_target_tag(operation.get("observed_target"))
                    or not expected_native_focus(operation)
                ):
                    raise ValueError(f"viewport {viewport[0]}x{viewport[1]} click evidence is invalid")
                if not (0 <= point["x"] < viewport[0] and 0 <= point["y"] < viewport[1]):
                    raise ValueError(f"viewport {viewport[0]}x{viewport[1]} click is outside the viewport")
            if action == "keyboard":
                observed_key = operation.get("observed_key")
                if (
                    operation.get("observed_type") != "keyup"
                    or not browser_target_tag(operation.get("observed_target"))
                    or not expected_native_focus(operation)
                    or (operation.get("key") is not None and observed_key != operation.get("key"))
                    or (operation.get("text_length") and not isinstance(observed_key, str))
                ):
                    raise ValueError(f"viewport {viewport[0]}x{viewport[1]} keyboard evidence is invalid")
            if action == "drag":
                start = operation.get("start")
                end = operation.get("end")
                observed_button = operation.get("observed_button")
                if (
                    not isinstance(observed_button, int)
                    or isinstance(observed_button, bool)
                    or observed_button != 0
                ):
                    raise ValueError(
                        f"viewport {viewport[0]}x{viewport[1]} mouse button evidence is invalid"
                    )
                if operation.get("observed_within_selector") is not True:
                    raise ValueError(
                        f"viewport {viewport[0]}x{viewport[1]} drag ended outside the selected element"
                    )
                if (
                    operation.get("unobscured") is not True
                    or not all(
                        isinstance(point, dict)
                        and numeric_coordinate(point.get("x"))
                        and numeric_coordinate(point.get("y"))
                        for point in (start, end)
                    )
                    or not browser_points_match(end, operation.get("observed_point"))
                    or operation.get("observed_type") != "mouseup"
                    or not browser_target_tag(operation.get("hit"))
                    or not browser_target_tag(operation.get("observed_target"))
                    or not expected_native_focus(operation)
                ):
                    raise ValueError(f"viewport {viewport[0]}x{viewport[1]} drag evidence is invalid")
                if not all(0 <= point["x"] < viewport[0] and 0 <= point["y"] < viewport[1] for point in (start, end)):
                    raise ValueError(f"viewport {viewport[0]}x{viewport[1]} drag is outside the viewport")

        required_project_operations = [
            ("click", "#showCreate"),
            ("click", "#projectName"),
            ("keyboard", "input#projectName"),
            ("click", '#createForm button[type="submit"]'),
            ("right-click", "#shell"),
            ("click", '#createMenu [data-create-type="prompt"]'),
            ("click", ".prompt-node-text"),
            ("keyboard", "textarea.prompt-node-text"),
            ("drag", ".image-node"),
            ("click", "#smartSaveButton"),
            ("click", ".smart-back"),
            ("click", ".project-open"),
            ("drag", ".image-node"),
            ("click", "#smartSaveButton"),
            ("click", ".smart-back"),
            ("click", ".project-duplicate"),
            ("click", ".project-open"),
        ]

        def project_operation_matches(operation: dict, required: tuple[str, str]) -> bool:
            action, target = required
            if action == "keyboard":
                observed_target = operation.get("observed_target")
                return operation.get("action") == "keyboard" and isinstance(observed_target, str) and observed_target.startswith(target)
            selector = operation.get("selector")
            if not isinstance(selector, str):
                return False
            if action == "right-click":
                return operation.get("action") == "click" and operation.get("button") == "right" and selector == target
            selector_matches = target in selector if target.startswith(".") else selector == target
            return operation.get("action") == action and selector_matches

        required_index = 0
        for operation in operations:
            if project_operation_matches(operation, required_project_operations[required_index]):
                required_index += 1
                if required_index == len(required_project_operations):
                    break
        if required_index != len(required_project_operations):
            missing = required_project_operations[required_index]
            raise ValueError(
                f"viewport {viewport[0]}x{viewport[1]} native project journey is missing {missing[0]} {missing[1]}"
            )

        export_package = native_browser_artifact(root, roundtrip.get("export_package"), "export package")
        if export_package.suffix.lower() != ".fly" or export_package.parent != operations_path.parent:
            raise ValueError(f"viewport {viewport[0]}x{viewport[1]} export package is outside its attempt root")
        validate_project_export_package(export_package, roundtrip)

        console_path = native_browser_artifact(root, attempt.get("console_errors"), "console errors")
        requests_path = native_browser_artifact(root, attempt.get("requests"), "requests")
        if not isinstance(read_native_browser_json(console_path, "console errors"), list):
            raise ValueError("console error evidence must contain a JSON list")
        if not isinstance(read_native_browser_json(requests_path, "requests"), list):
            raise ValueError("request evidence must contain a JSON list")

        screenshots = attempt.get("screenshots")
        if not isinstance(screenshots, list) or len(screenshots) < 2:
            raise ValueError(f"viewport {viewport[0]}x{viewport[1]} needs at least two screenshots")
        try:
            validate_image_organization(root, attempt.get("image_organization"), screenshots)
        except ValueError as error:
            raise ValueError(f"viewport {viewport[0]}x{viewport[1]} {error}") from error
        for relative in screenshots:
            screenshot = native_browser_artifact(root, relative, "screenshot")
            validated_screenshots.append(str(screenshot))
            screenshot_evidence.append(validate_native_browser_screenshot(screenshot, viewport))

    return {
        "status": "validated",
        "root": str(root),
        "manifest": str(manifest_path.resolve()),
        "viewport_count": len(attempts),
        "screenshots": validated_screenshots,
        "screenshot_evidence": screenshot_evidence,
        "first_failure": None,
    }


def failed_native_browser_evidence(artifact_root: Path) -> dict:
    root = artifact_root.resolve()
    manifest_path = root / "manifest.json"
    summary = {"status": "unvalidated", "root": str(root), "manifest": str(manifest_path)}
    if not manifest_path.is_file():
        summary["first_failure"] = None
        return summary
    try:
        manifest = read_native_browser_json(manifest_path, "manifest.json")
    except ValueError as error:
        summary["manifest_error"] = str(error)
        summary["first_failure"] = None
        return summary
    summary["first_failure"] = manifest.get("first_failure") if isinstance(manifest, dict) else None
    try:
        if not isinstance(manifest, dict) or (
            manifest.get("schema_version") != 1
            or manifest.get("journey") != "core-canvas"
            or manifest.get("status") != "failed"
        ):
            raise ValueError("failed manifest identity is invalid")
        failure = manifest.get("first_failure")
        if not isinstance(failure, dict) or not isinstance(failure.get("reason"), str):
            raise ValueError("first failure is missing its reason")
        viewport_value = failure.get("viewport")
        if not isinstance(viewport_value, list) or tuple(viewport_value) not in NATIVE_BROWSER_VIEWPORTS:
            raise ValueError("first failure has a non-canonical viewport")
        viewport = tuple(viewport_value)
        operations_path = native_browser_artifact(root, failure.get("operations"), "failure operations")
        try:
            operation_lines = operations_path.read_text(encoding="utf-8").splitlines()
            operations = [json.loads(line) for line in operation_lines if line.strip()]
        except (OSError, UnicodeError, json.JSONDecodeError) as error:
            raise ValueError(f"failure operations are not valid UTF-8 JSON Lines: {error}") from error
        if not all(isinstance(operation, dict) for operation in operations):
            raise ValueError("failure operations must contain JSON objects")
        console_path = native_browser_artifact(root, failure.get("console_errors"), "failure console errors")
        requests_path = native_browser_artifact(root, failure.get("requests"), "failure requests")
        if not isinstance(read_native_browser_json(console_path, "failure console errors"), list):
            raise ValueError("failure console errors must contain a JSON list")
        if not isinstance(read_native_browser_json(requests_path, "failure requests"), list):
            raise ValueError("failure requests must contain a JSON list")
        screenshot_path = None
        if failure.get("failure_screenshot") is not None:
            screenshot_path = native_browser_artifact(
                root,
                failure.get("failure_screenshot"),
                "failure screenshot",
            )
            validate_native_browser_screenshot(screenshot_path, viewport)
        summary.update(
            {
                "status": "captured",
                "artifacts": {
                    "operations": str(operations_path),
                    "console_errors": str(console_path),
                    "requests": str(requests_path),
                    "failure_screenshot": str(screenshot_path) if screenshot_path else None,
                },
            }
        )
    except ValueError as error:
        summary["status"] = "invalid"
        summary["artifact_error"] = str(error)
    return summary
