"""Run Firefly Canvas quality checks inside an isolated, offline envelope."""

from __future__ import annotations

import argparse
import atexit
import ast
import csv
import datetime as dt
import hashlib
import http.server
import json
import os
import re
import shlex
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import textwrap
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from pathlib import Path
from urllib.parse import urlsplit

if __package__:
    from tools.process_tree import (
        ProcessJob,
        gate_leftover_processes,
        job_object_supported,
        kill_process_tree,
        remove_execution_workspace,
        select_reapable_orphans,
    )
else:
    from process_tree import (
        ProcessJob,
        gate_leftover_processes,
        job_object_supported,
        kill_process_tree,
        remove_execution_workspace,
        select_reapable_orphans,
    )


# MISSION.md requires the pre-commit gate to finish within 30 seconds.
MODE_BUDGETS = {"fast": 30}


STEP_DEFINITIONS = {
    # #167：语法门必须覆盖全部画布前端模块。以前只 `node --check static/js/smart-canvas.js`，
    # 拆出去的 canvas-*.js 语法错误也必须在 pre-commit 拦住。
    # 直接跑 tests/test_canvas_frontend_sources.py：文件列表（CANVAS_SCRIPTS）只维护一处。
    "javascript-syntax": lambda python: [
        python,
        "-m",
        "unittest",
        "-b",
        "tests.test_canvas_frontend_sources",
    ],
    # #378/#417：共享 token 以外不得新增颜色字面量。
    "studio-color-guard": lambda python: [
        python, "-m", "unittest", "-b", "tests.test_studio_color_guard",
    ],
    # #369：无构建类型检查——tsc --noEmit，不产文件、不打包，紧跟语法步。
    # 门全离线（deny 代理、workspace 无 node_modules），步骤模块不碰 npm：
    # 对 package-lock.json 的 sha512 integrity 校验后把 packages/npm/*.tgz
    # 用标准库 tarfile 解进 node_modules/，再经受信 node 调仓内 tsc。
    # 最小 fixture 没有类型检查配置时仅验证门的接线。
    "javascript-types": lambda python: [
        python,
        "-m",
        "unittest",
        "-b",
        "tests.test_javascript_types",
    ],
    "canvas-coupling": lambda python: [
        python, "-m", "unittest", "-b",
        "tests.test_canvas_core_layer", "tests.test_canvas_coupling_report",
    ],
    "excel-api-smoke": lambda python: [
        python,
        "-m",
        "unittest",
        "tests.test_excel_importer",
        "tests.test_excel_export",
    ],
    # #356：codegen freshness（清单↔canvas-tools.generated.ts 重跑 diff 为空）进 fast 门
    # （拍板 a）；DualPathEquivalenceTests 较慢（≈18s）留在全量 pytest，不在 fast。
    "surface-contract": lambda python: [python, "-m", "unittest", "tests.test_product_surface_behavior", "tests.test_tool_surface_consistency.SourceSameOriginTests"],
    # #232：跑产品自己的取远端素材函数（装在带钩子的进程里）。这一步的产出
    # 不是「又测了一次网络」，而是真实门跑里唯一一类能按进程树归属的产品
    # 外连证据；没有它，#230 的进程树判据只能从 fixture 里看到。
    "egress-attribution": lambda python: [
        python,
        "-m",
        "unittest",
        "-b",
        "tests.test_product_egress_attribution",
    ],
    # #261：docs 死链门禁（advisory，失败不阻塞）。扫 docs/、.pipeline/、CONTEXT.md 的
    # path:line 引用与相对 .md 链接，报告存量腐烂（行号漂移/死链）。--advisory 把
    # 退出码钉 0：存量未清前不挡门，报告进门跑输出供人工跟进；存量修清后
    # 去掉 --advisory 即可提级为阻塞。
    "doc-link-check": lambda python: [python, "tools/doc_link_check.py", "--advisory"],
    # #379：i18n 键校验门（父票 #341）：加载 bundle 建字典，扫 static/ 下
    # data-i18n/tr()/trf()/tf() 引用，引用无注册 zh 则点名报错。接进 fast 门
    # （实测 ~1-2s，不碰 30s 预算）——此前只手工跑，canvas.layers* 六个 key
    # 注册在 canvas-layers.js 本地块（校验器不可见）一直漏网。
    "i18n-validate": lambda python: [
        trusted_node_executable(),
        "static/js/i18n/validate-i18n.js",
    ],
}

# #370：失败不再中断整个模式。退出码按「最严重」累积，不是「最后看到的那个」：
# 超时（124）> 前置条件不成立（2）> 步骤红（1）。一个门里多个红点共存时，
# 外层脚本拿到的仍是要优先处理的那个码。
EXIT_CODE_SEVERITY = {0: 0, 1: 1, 2: 2, 124: 3}


def merge_gate_exit_code(current: int, candidate: int) -> int:
    """累积退出码：只升不降（按 EXIT_CODE_SEVERITY，不在表里的当成 1）。"""
    if EXIT_CODE_SEVERITY.get(candidate, 1) > EXIT_CODE_SEVERITY.get(current, 0):
        return candidate
    return current


def step_exit_code(step: dict) -> int:
    """一步对应的退出码：超时 124、前置条不成立 2、其它非 passed 算 1。"""
    status = step.get("status")
    if status == "passed":
        return 0
    if status == "timed-out":
        return 124
    if status == "precondition-failed":
        return 2
    return 1


MODE_STEPS = {
    "fast": ("javascript-syntax", "javascript-types", "canvas-coupling", "excel-api-smoke", "surface-contract", "egress-attribution", "doc-link-check", "i18n-validate", "studio-color-guard"),
}

FAST_APP_STEPS = ("excel-api-smoke", "surface-contract")
FAST_PARALLEL_GROUPS = (
    ("javascript-syntax", "javascript-types", "canvas-coupling"),
    FAST_APP_STEPS,
    ("doc-link-check", "i18n-validate", "studio-color-guard"),
)

SENSITIVE_ENV_MARKERS = (
    "API_KEY",
    "ACCESS_KEY",
    "CREDENTIAL",
    "PASSWORD",
    "PASSWD",
    "PRIVATE_KEY",
    "SECRET",
    "TOKEN",
)

PROVIDER_EXECUTABLE_ENV_NAMES = (
    "ANTIGRAVITY_BIN",
    "AGY_BIN",
    "CODEX_BIN",
    "GEMINI_BIN",
    "GPT_IMAGE_2_SKILL_BIN",
)

PASSTHROUGH_ENV_NAMES = {
    "CI",
    "COMSPEC",
    "LANG",
    "LC_ALL",
    "NO_COLOR",
    "NUMBER_OF_PROCESSORS",
    "OS",
    "PATH",
    "PATHEXT",
    "PROCESSOR_ARCHITECTURE",
    "PROCESSOR_IDENTIFIER",
    "SYSTEMDRIVE",
    "SYSTEMROOT",
    "TERM",
    "WINDIR",
}

# Stock Chrome probes these control-plane hosts even with background services disabled.
# The loopback proxy still denies and records them; only product-visible targets fail the gate.
BROWSER_CONTROL_PLANE_TARGETS = frozenset(
    {
        "accounts.google.com",
        "android.clients.google.com",
        "clients2.google.com",
        "content-autofill.googleapis.com",
        "optimizationguide-pa.googleapis.com",
    # 浏览器配置文件的 Google 登录/OAuth 端点（和 accounts.google.com 同族）。
    # trial 门 20261027-020846 真实看到登录账号的 Edge 拨这个域，当时被归成
    # S0 network 且归不到 step，把整道门判红。产品进程不能躲在这里：它走
    # 出口代理时会在 set_tunnel 上留下带 pid 的 proxy-request，
    # blocking_guard_events 按目标对账后会把它拉回判红。
    "oauth2.googleapis.com",
        "redirector.gvt1.com",
        # Chrome's own update / component updater.  Like the Edge update checks
        # below it is browser control-plane traffic, never a product call, so it
        # stays an S3 observation instead of an S0 isolation violation.
        "update.googleapis.com",
        "www.google.com",
        "www.gstatic.com",
    }
)

# Microsoft Edge opens Microsoft/Bing surfaces on startup (NTP, first-run, update
# checks).  They are browser control-plane traffic too, not product calls, so they
# are recorded as S3 observations instead of blocking S0 guard events.  Suffix
# matching keeps look-alike hosts (e.g. evil-microsoft.com) out of the allow list.
BROWSER_CONTROL_PLANE_SUFFIXES = (
    "bing.com",
    "microsoft.com",
    "msn.com",
)


def is_browser_control_plane_target(target: str) -> bool:
    normalized = (target or "").strip("[]").lower().rstrip(".")
    if not normalized:
        return False
    if normalized in BROWSER_CONTROL_PLANE_TARGETS:
        return True
    return any(
        normalized == suffix or normalized.endswith(f".{suffix}")
        for suffix in BROWSER_CONTROL_PLANE_SUFFIXES
    )


# #227：跑在同一个宿主上的 AI 工具（Google Antigravity / Cloud Code）会把它自己的
# 遥测与控制面流量送进同一个进程级 deny proxy。这些不是产品外联，但以前跟真的
# 违规同构：记成 kind=network（S0）且归因不到任何 step，于是把整道门判红（实测
# 一轮 85 条）。issue 要的是**分类**宿主噪声，不是放宽边界证据：这些目标仍然
# 会被记录（guard_events + S3 观察），只是归到自己的 kind。
# 清单来自实测门日志的 target 计数（46/8/8/4/2），不是凭名字猜的。
# 故意用完整域名 + 一条带前缀后缀的形态规则，不做 *.googleapis.com 这种宽后缀，
# 以免把仿冒域名（antigravity-unleash.goog.evil.com）一起洗白。
HOST_TOOL_CONTROL_PLANE_TARGETS = frozenset(
    {
        "antigravity-unleash.goog",
        "daily-cloudcode-pa.googleapis.com",
        "play.googleapis.com",
        "www.googleapis.com",
        "antigravity-cli-auto-updater-974169037036.us-central1.run.app",
    }
)
# 自动更新器域名里带项目编号，会漂；只认这个前缀 + .run.app 的形状。
HOST_TOOL_CONTROL_PLANE_PREFIXES = ("antigravity-cli-auto-updater-",)
HOST_TOOL_CONTROL_PLANE_SUFFIXES = (".run.app",)


def is_host_tool_control_plane_target(target: str) -> bool:
    normalized = (target or "").strip("[]").lower().rstrip(".")
    if not normalized:
        return False
    if normalized in HOST_TOOL_CONTROL_PLANE_TARGETS:
        return True
    return any(
        normalized.startswith(prefix) and normalized.endswith(suffix)
        for prefix in HOST_TOOL_CONTROL_PLANE_PREFIXES
        for suffix in HOST_TOOL_CONTROL_PLANE_SUFFIXES
    )

GUARD_SOURCE = r'''
import asyncio
import http.client
import ipaddress
import hashlib
import json
import os
import socket
import subprocess
import sys
import shutil

_event_file = os.environ.get("FIREFLY_QUALITY_GATE_GUARD_EVENTS", "")
_child_event_file = os.environ.get("FIREFLY_QUALITY_GATE_CHILD_EVENTS", "")
_private_test_events = os.environ.get("FIREFLY_QUALITY_GATE_PRIVATE_TEST_EVENTS") == "1"
# 出口代理端口：从门传给子进程的代理 URL 里取，用于识别「走了出口代理」这个动作。
try:
    from urllib.parse import urlsplit as _guard_urlsplit

    _browser_proxy_port = _guard_urlsplit(os.environ.get("FIREFLY_QUALITY_GATE_BROWSER_PROXY", "")).port
except Exception:
    _browser_proxy_port = None
_blocked_paths = {
    os.path.normcase(os.path.realpath(path))
    for path in json.loads(os.environ.get("FIREFLY_QUALITY_GATE_BLOCKED_EXECUTABLES", "[]"))
    if path
}
_blocked_names = {
    "agy", "agy.exe", "antigravity", "antigravity.exe",
    "codex", "codex.cmd", "codex.exe",
    "claude", "claude.cmd", "claude.exe",
    "gemini", "gemini.cmd", "gemini.exe",
    "gpt-image-2-skill", "gpt-image-2-skill.cmd", "gpt-image-2-skill.exe",
}
_allowed_paths = {
    os.path.normcase(os.path.realpath(path))
    for path in json.loads(os.environ.get("FIREFLY_QUALITY_GATE_ALLOWED_EXECUTABLES", "[]"))
    if path
}
_python_paths = {os.path.normcase(os.path.realpath(sys.executable))}
_tool_paths = {
    os.path.normcase(os.path.realpath(path))
    for path in json.loads(os.environ.get("FIREFLY_QUALITY_GATE_TOOL_EXECUTABLES", "[]"))
    if path
}
# #268 揭露的潜伏误分类（自 #238 预留 ffmpeg 就存在）：非 python/tool 的允许执行档
# 全部落入「浏览器」分支，被强制注入 chrome 旗标（--disable-background-mode 等），
# ffmpeg/ffprobe 收到未知参数直接死（VideoContactSheet 5 ERROR + audio duration None）。
# 生产海报预热路径失败会静默回退，所以一直没暴露。媒体执行档直通：
# 参数由应用自控，不需要浏览器网络约束（ffmpeg 不联网）。
_media_paths = {
    path
    for path in _allowed_paths
    if os.path.basename(path).lower() in {"ffmpeg", "ffmpeg.exe", "ffprobe", "ffprobe.exe"}
}
_browser_paths = _allowed_paths - _python_paths - _tool_paths - _media_paths
_allow_nested_quality_gate = (os.environ.get("FIREFLY_QUALITY_GATE_SELF_TEST") == "1"
                              and os.environ.get("FIREFLY_QUALITY_GATE_FULLPYTEST") != "1")
_nested_quality_gate_script = os.path.normcase(os.path.realpath(
    os.environ.get("FIREFLY_QUALITY_GATE_SELF_TEST_SCRIPT", "")
))
_mandatory_node_options = os.environ.get("FIREFLY_QUALITY_GATE_NODE_OPTIONS", "")
_guard_environment_names = {
    "FIREFLY_PROJECTS_ROOT",
    "FIREFLY_QUALITY_GATE",
    "FIREFLY_QUALITY_GATE_ALLOWED_EXECUTABLES",
    "FIREFLY_QUALITY_GATE_BLOCKED_EXECUTABLES",
    "FIREFLY_QUALITY_GATE_BROWSER_PROXY",
    "FIREFLY_QUALITY_GATE_CHILD_EVENTS",
    "FIREFLY_QUALITY_GATE_GUARD_EVENTS",
    "FIREFLY_QUALITY_GATE_FULLPYTEST_TREE",
    "FIREFLY_QUALITY_GATE_FULLPYTEST_PYTHON",
    "FIREFLY_QUALITY_GATE_RETRY_EVENTS",
    "FIREFLY_QUALITY_GATE_PRIVATE_TEST_EVENTS",
    "FIREFLY_QUALITY_GATE_SELF_TEST_SCRIPT",
    "FIREFLY_QUALITY_GATE_TOOL_EXECUTABLES",
    "FIREFLY_QUALITY_GATE_NODE_OPTIONS",
    "FIREFLY_RUNTIME_ROOT",
    "ALL_PROXY",
    "HTTP_PROXY",
    "HTTPS_PROXY",
    "NO_PROXY",
    "NODE_USE_ENV_PROXY",
    "FIREFLY_TEST_DISABLE_CLI_PROBES",
    "FIREFLY_TEST_MODE",
    "PYTHONPATH",
    "PYTHONPYCACHEPREFIX",
}


def _fullpytest_event_context():
    # #670: The pytest process's active item is diagnostic, never permission to spawn.
    nodeid, _, phase = os.environ.get('PYTEST_CURRENT_TEST', '').rpartition(' ')
    frames = []
    if _fullpytest_tree:
        root = os.path.realpath(_fullpytest_tree)
        frame = sys._getframe(1)
        for _ in range(32):
            if frame is None or len(frames) == 6:
                break
            filename = frame.f_code.co_filename
            if os.path.isabs(filename):
                try:
                    relative = os.path.relpath(os.path.realpath(filename), root)
                except (OSError, ValueError):
                    relative = os.pardir
                if relative != os.pardir and not relative.startswith(os.pardir + os.sep):
                    frames.append({'file': relative.replace(os.sep, '/'), 'line': frame.f_lineno})
            frame = frame.f_back
    return {'nodeid': nodeid if phase in ('(setup)', '(call)', '(teardown)') else None, 'stack': frames}


def _record(kind, target='', **details):
    if not _event_file:
        return
    if _fullpytest_guard and kind != 'pytest-marked-child':
        details = {**_fullpytest_event_context(), **details}
    # #230：证据要能回答「这条连接是谁发的」。pid / ppid / 可执行路径都由
    # 钩子所在进程自己报，不依赖端口→pid 的表查询（实测短命连接在快照
    # 间就消失了，不可靠）。pid 每台都变，ppid 和 exe 才能给换机器时对账。
    event = json.dumps(
        {
            "kind": kind,
            # Preserve empty proxy hops and the fixed attribution probe so the
            # blocking decision is unchanged; arbitrary child values are private.
            "target": ('<redacted>' if _private_test_events and target and
                       str(target) != 'egress-attribution-probe.invalid' else str(target)),
            "pid": os.getpid(),
            "ppid": os.getppid(),
            "exe": '<redacted>' if _private_test_events else str(getattr(sys, "executable", "") or ""),
            **details,
        },
        ensure_ascii=True,
    ) + "\n"
    descriptor = os.open(_event_file, os.O_APPEND | os.O_CREAT | os.O_WRONLY, 0o600)
    try:
        os.write(descriptor, event.encode("utf-8"))
    finally:
        os.close(descriptor)


def _record_child(pid, target):
    if not _child_event_file:
        return
    identity = os.path.basename(os.path.realpath(target)).lower()
    safe_target = 'sha256:' + hashlib.sha256(identity.encode('utf-8')).hexdigest()
    event = json.dumps({"pid": pid, "target": safe_target if _private_test_events else str(target)}, ensure_ascii=True) + "\n"
    descriptor = os.open(_child_event_file, os.O_APPEND | os.O_CREAT | os.O_WRONLY, 0o600)
    try:
        os.write(descriptor, event.encode("utf-8"))
    finally:
        os.close(descriptor)


def _argument_text(argument):
    try:
        return os.fsdecode(os.fspath(argument))
    except TypeError:
        return str(argument)


def _is_loopback(host):
    if host is None:
        return True
    text = str(host).strip().strip("[]").lower()
    if text == "localhost" or text.endswith(".localhost"):
        return True
    try:
        return ipaddress.ip_address(text).is_loopback
    except ValueError:
        return False


def _deny_non_loopback(address):
    host = address[0] if isinstance(address, tuple) and address else None
    if not _is_loopback(host):
        _record("network", host)
        raise PermissionError(f"quality gate denied non-localhost network target: {host}")
    # #230：连到出口代理本身是 loopback，原先静默放行——所以代理那侧永远不知道
    # 是谁发的连接（它只看得到目标域名，只能按域名白名单分类，这就是
    # 「产品自己的连接被当宿主遥测洗掉」的根源）。这里把「本进程走了出口代理」
    # 连 pid 一起记下来，门侧才能按进程树归属。
    port = address[1] if isinstance(address, tuple) and len(address) > 1 else None
    if _browser_proxy_port and port == _browser_proxy_port:
        _record("proxy-egress", f"127.0.0.1:{port}")


_real_getaddrinfo = socket.getaddrinfo
def _guarded_getaddrinfo(host, *args, **kwargs):
    if not _is_loopback(host):
        _record("network", host)
        raise PermissionError(f"quality gate denied non-localhost network target: {host}")
    return _real_getaddrinfo(host, *args, **kwargs)
socket.getaddrinfo = _guarded_getaddrinfo


_real_gethostbyname = socket.gethostbyname
def _guarded_gethostbyname(host):
    _deny_non_loopback((host, None))
    return _real_gethostbyname(host)
socket.gethostbyname = _guarded_gethostbyname


_real_gethostbyname_ex = socket.gethostbyname_ex
def _guarded_gethostbyname_ex(host):
    _deny_non_loopback((host, None))
    return _real_gethostbyname_ex(host)
socket.gethostbyname_ex = _guarded_gethostbyname_ex


_real_gethostbyaddr = socket.gethostbyaddr
def _guarded_gethostbyaddr(host):
    _deny_non_loopback((host, None))
    return _real_gethostbyaddr(host)
socket.gethostbyaddr = _guarded_gethostbyaddr


_real_getnameinfo = socket.getnameinfo
def _guarded_getnameinfo(sockaddr, flags):
    _deny_non_loopback(sockaddr)
    return _real_getnameinfo(sockaddr, flags)
socket.getnameinfo = _guarded_getnameinfo


_real_socket_connect = socket.socket.connect
_real_proxy_connect = _real_socket_connect

def _guarded_socket_connect(instance, address):
    # #230：原生 socket 自己发 CONNECT 时不会过 set_tunnel，没有「哪个进程连了
    # 代理」这一条就只能看目标域名，产品拿原生连接连白名单目标就能漏过去。
    # 知道 CONNECT 目标时把目标带上（带 pid 即进程树归属，要按白名单判）；
    # 不知道时只记「某个进程连了代理」不带目标 —— 不能把代理自己的地址当成
    # 目标，那会把正常走代理的流量误判红。
    tunnel_host = getattr(instance, "_tunnel_host", None)
    tunnel_port = getattr(instance, "_tunnel_port", None)
    if tunnel_host and tunnel_port:
        _record("proxy-egress", f"{tunnel_host}:{tunnel_port}")
    elif getattr(instance, "_tunnel_host", None) is None and _is_loopback(address):
        _record("proxy-egress")
    return _deny_non_loopback(address) or _real_proxy_connect(instance, address)


socket.socket.connect = _guarded_socket_connect


# #230：走出口代理时，socket 层只看到代理（loopback），真正的目标主机只在
# set_tunnel（CONNECT）里出现。带 pid 把它记下来 = 「门进程树里的这个进程请求了
# 这个目标」，门侧才能把代理日志里的目标对到发起进程上，而不是拿域名
# 白名单猜发起者。
_real_http_set_tunnel = http.client.HTTPConnection.set_tunnel
def _guarded_http_set_tunnel(instance, host, port=None, *args, **kwargs):
    _record("proxy-request", host)
    return _real_http_set_tunnel(instance, host, port, *args, **kwargs)
http.client.HTTPConnection.set_tunnel = _guarded_http_set_tunnel


_real_socket_connect_ex = socket.socket.connect_ex
def _guarded_socket_connect_ex(instance, address):
    _deny_non_loopback(address)
    return _real_socket_connect_ex(instance, address)
socket.socket.connect_ex = _guarded_socket_connect_ex


_real_socket_sendto = socket.socket.sendto
def _guarded_socket_sendto(instance, data, *args):
    _deny_non_loopback(args[-1] if args else None)
    return _real_socket_sendto(instance, data, *args)
socket.socket.sendto = _guarded_socket_sendto


if hasattr(socket.socket, "sendmsg"):
    _real_socket_sendmsg = socket.socket.sendmsg
    def _guarded_socket_sendmsg(instance, buffers, *args):
        _deny_non_loopback(args[2] if len(args) >= 3 else None)
        return _real_socket_sendmsg(instance, buffers, *args)
    socket.socket.sendmsg = _guarded_socket_sendmsg


_real_asyncio_create_connection = asyncio.BaseEventLoop.create_connection
async def _guarded_asyncio_create_connection(
    instance, protocol_factory, host=None, port=None, *args, **kwargs
):
    if host is not None:
        _deny_non_loopback((host, port))
    return await _real_asyncio_create_connection(
        instance, protocol_factory, host, port, *args, **kwargs
    )
asyncio.BaseEventLoop.create_connection = _guarded_asyncio_create_connection


_real_asyncio_create_datagram_endpoint = asyncio.BaseEventLoop.create_datagram_endpoint
async def _guarded_asyncio_create_datagram_endpoint(
    instance, protocol_factory, local_addr=None, remote_addr=None, *args, **kwargs
):
    if remote_addr is not None:
        _deny_non_loopback(remote_addr)
    return await _real_asyncio_create_datagram_endpoint(
        instance,
        protocol_factory,
        local_addr=local_addr,
        remote_addr=remote_addr,
        *args,
        **kwargs,
    )
asyncio.BaseEventLoop.create_datagram_endpoint = _guarded_asyncio_create_datagram_endpoint


def _guarded_child_environment(environment):
    child_environment = dict(os.environ if environment is None else environment)
    # The mandatory Node preload is only injected into trusted Node Popen calls
    # (see _GuardedPopen). Ordinary children must never inherit NODE_OPTIONS,
    # so browser journeys' internal Node helpers stay unguarded while repo
    # tests that launch Node directly still get the forced preload.
    child_environment.pop("NODE_OPTIONS", None)
    private_requested = child_environment.get("FIREFLY_QUALITY_GATE_PRIVATE_TEST_EVENTS") == "1"
    for name in _guard_environment_names:
        value = os.environ.get(name)
        if value is None:
            child_environment.pop(name, None)
        else:
            child_environment[name] = value
    if private_requested:
        child_environment["FIREFLY_QUALITY_GATE_PRIVATE_TEST_EVENTS"] = "1"
    return child_environment


# #1194: the worker supplies declarations in-process, never via an env var.
# Process and thread affinity prevent a fork or background thread from borrowing it.
_marked_child_state = None
_marked_child_startup_env = dict(os.environ)
_fullpytest_guard = _marked_child_startup_env.get('FIREFLY_QUALITY_GATE_FULLPYTEST') == '1'
_fullpytest_bootstrap = os.path.dirname(os.path.abspath(__file__)) if _fullpytest_guard else None

if _fullpytest_guard and sys.platform == 'win32':
    import platform as _guard_platform

    if hasattr(_guard_platform, '_syscmd_ver'):
        # #655: WMI can fail under shard load; don't let Python's fallback invoke shell `ver`.
        def _fullpytest_windows_version(system='', release='', version='', supported_platforms=('win32', 'win16', 'dos')):
            if sys.platform not in supported_platforms:
                return system, release, version
            # platform_version reads the kernel32 DLL version, which can lag the running OS build.
            parts = sys.getwindowsversion()[:3]
            return system or 'Windows', release or '.'.join(map(str, parts[:2])), '.'.join(map(str, parts))

        _guard_platform._syscmd_ver = _fullpytest_windows_version


def _pytest_native_child_scope(nodeid, declarations, tree, run_root):
    from contextlib import contextmanager
    from threading import get_ident

    @contextmanager
    def activate():
        global _marked_child_state
        if _marked_child_state is not None:
            raise RuntimeError('nested pytest native child scopes are not supported')
        _marked_child_state = ((os.getpid(), get_ident()), nodeid, declarations, tree, run_root)
        try:
            yield
        finally:
            _marked_child_state = None

    return activate()


def _native_path(path):
    return os.path.normcase(os.path.realpath(path))


def _fullpytest_wrapper_targets():
    import re

    # Keep these templates in sync with agent_host.resolve_npm_cmd_wrapper without importing the app in sitecustomize.
    npm = re.compile(r'"%_prog%"\s+"%dp0%\\(?P<script>[^"]+?)"\s+%\*', re.IGNORECASE)
    python = re.compile(r'python\s+"%~dp0(?P<script>[^"]+?\.py)"\s*%\*', re.IGNORECASE)
    forward = re.compile(r'CALL\s+"%~dp0(?P<target>[^"]+?\.cmd)"\s+%\*', re.IGNORECASE)
    seen = set()
    targets = set()
    paths = [path for name in _blocked_names if (path := shutil.which(name))]
    paths.extend(_blocked_paths)
    while paths:
        path = _native_path(paths.pop())
        if path in seen or not path.endswith(('.cmd', '.bat')) or path.startswith(('//', '\\\\')):
            continue
        seen.add(path)
        try:
            with open(path, encoding='utf-8', errors='ignore') as wrapper:
                source = wrapper.read()
        except OSError:
            continue
        folder = os.path.dirname(path)
        if match := npm.search(source) or python.search(source):
            script = match['script'].replace('\\', os.sep)
            targets.add(_native_path(os.path.join(folder, script)))
        elif match := forward.search(source):
            paths.append(os.path.join(folder, match['target'].replace('%~dp0', '').strip()))
    return targets


if _fullpytest_guard:
    _blocked_paths.update(_fullpytest_wrapper_targets())


def _fullpytest_python_startup(arguments):
    # Warning and implementation switches can consume the rest of a combined token or the next token.
    requires_marker = False
    args = iter(arguments)
    for argument in args:
        if argument == '--':
            return requires_marker, next(args, None)
        if argument == '-':
            break
        if not argument.startswith('-'):
            return requires_marker, argument
        if argument == '--check-hash-based-pycs':
            next(args, None)
        if argument.startswith('--'):
            continue
        for index, option in enumerate(argument[1:], 2):
            if option in 'SEI':
                requires_marker = True
            if option in 'cm':
                return requires_marker, None
            if option in 'WX':
                if index == len(argument):
                    next(args, None)
                break
    return requires_marker, None


def _fullpytest_python_requires_marker(arguments):
    return _fullpytest_python_startup(arguments)[0]


def _fullpytest_node_script(arguments):
    # This lookup only identifies the main script for provider identity checks.
    # An unknown option is passed to Node unchanged, but we don't guess that it
    # consumes the next token. Node itself validates the argv.
    operands = {'-r', '--require', '--import', '-C', '--conditions', '--loader', '--experimental-loader',
                '--env-file', '--env-file-if-exists', '--input-type', '--inspect-port', '--debug-port',
                '--experimental-config-file', '--test-name-pattern', '--test-skip-pattern', '--test-reporter',
                '--test-reporter-destination', '--test-concurrency', '--test-shard', '--test-timeout',
                '--diagnostic-dir', '--redirect-warnings', '--title', '--openssl-config', '--icu-data-dir'}
    args = iter(arguments)
    for argument in args:
        if argument == '--':
            return next(args, None)
        if argument == '-' or argument in {'--eval', '-e', '--print', '-p', '--run'}:
            break
        if argument.startswith(('--eval=', '--print=', '--run=')) or argument.startswith(('-e', '-p')) and not argument.startswith('--'):
            break
        if not argument.startswith('-'):
            return argument
        if argument in operands:
            next(args, None)
    return None


def _fullpytest_local_git(arguments):
    # Global options with an operand can precede the command (e.g. -C or -c).
    # Never treat an operand or an unrecognized global option as a command.
    args = iter(arguments)
    for part in args:
        if part in {'-c', '-C', '--git-dir', '--work-tree', '--namespace', '--config-env'}:
            if next(args, None) is None:
                return False
        elif part.startswith(('-c', '-C', '--git-dir=', '--work-tree=', '--namespace=', '--config-env=')):
            continue
        elif part in {'--no-pager', '--paginate', '-p', '-P', '--bare', '--literal-pathspecs',
                      '--glob-pathspecs', '--noglob-pathspecs', '--icase-pathspecs', '--no-optional-locks'}:
            continue
        elif part in {'--version', '-v', '--help', '-h', '--exec-path'}:
            return True
        else:
            return not part.startswith('-') and part.lower() not in {
                'fetch', 'fetch-pack', 'pull', 'push', 'clone', 'ls-remote', 'remote', 'submodule',
                'send-pack', 'receive-pack', 'upload-pack', 'http-fetch', 'http-push',
                'send-email', 'imap-send', 'svn', 'p4', 'credential', 'shell', 'update-server-info', 'lfs',
            } and not part.lower().startswith(('remote-', 'credential-'))
    return False


def _fullpytest_child_environment(environment, *, python=False, node=False, git=False, marked_native=False):
    # Preserve explicit fixture roots, encodings, and import paths. These
    # defaults are isolated already; only guard-owned settings are mandatory.
    child = dict(os.environ if environment is None else environment)
    # Only the harness can set up the nested fast exception and per-item declarations.
    for name in tuple(child):
        key = name.upper() if os.name == 'nt' else name
        if key.startswith('FIREFLY_QUALITY_GATE_SELF_TEST') or key in {'FIREFLY_QUALITY_GATE_ALLOW_CHILD', 'PYTEST_CURRENT_TEST'}:
            child.pop(name)
    required = {name for name in _guard_environment_names
                if name.startswith('FIREFLY_QUALITY_GATE_') and 'SELF_TEST' not in name}
    required.add('FIREFLY_QUALITY_GATE_FULLPYTEST')
    startup = _marked_child_startup_env
    for name in required:
        if name in startup and child.setdefault(name, startup[name]) != startup[name]:
            _record('subprocess-executable', 'conflicting fullpytest guard environment')
            raise PermissionError(f'fullpytest guard setting conflicts with child environment: {name}')
    for name in ('ALL_PROXY', 'HTTP_PROXY', 'HTTPS_PROXY', 'NO_PROXY'):
        if name in startup:
            # Marked native tools lack the Python/Node network hooks, so keep their proxy settings pinned.
            if marked_native and any(key.upper() == name and value != startup[name] for key, value in child.items()):
                _record('subprocess-executable', 'conflicting marked native proxy environment')
                raise PermissionError(f'fullpytest marked native proxy setting conflicts: {name}')
            child.setdefault(name, startup[name])
    if 'FIREFLY_TEST_DISABLE_CLI_PROBES' in startup:
        child.setdefault('FIREFLY_TEST_DISABLE_CLI_PROBES', startup['FIREFLY_TEST_DISABLE_CLI_PROBES'])
    current_test = os.environ.get('PYTEST_CURRENT_TEST')
    if current_test is not None:
        child['PYTEST_CURRENT_TEST'] = current_test
    if python or git:
        # Local Git hooks can invoke Python, too.
        paths = child.get('PYTHONPATH', '').split(os.pathsep)
        if paths[0] != _fullpytest_bootstrap:
            child['PYTHONPATH'] = os.pathsep.join([_fullpytest_bootstrap, *filter(None, paths)])
    if node and _mandatory_node_options:
        node_options = child.get('NODE_OPTIONS', '')
        if not node_options.startswith(_mandatory_node_options):
            child['NODE_OPTIONS'] = ' '.join(filter(None, (_mandatory_node_options, node_options)))
    if git:
        child.setdefault('GIT_CONFIG_NOSYSTEM', '1')
        child.setdefault('GIT_CONFIG_GLOBAL', os.devnull)
        for name, value in {'GIT_ALLOW_PROTOCOL': '', 'GIT_NO_LAZY_FETCH': '1',
                            'GIT_TERMINAL_PROMPT': '0'}.items():
            if child.setdefault(name, value) != value:
                _record('subprocess-executable', 'conflicting local Git guard environment')
                raise PermissionError(f'local Git guard setting conflicts with child environment: {name}')
    return child


def _fullpytest_native_kind(normalized, basename):
    if os.name == 'nt' and basename in {'powershell.exe', 'cmd.exe'}:
        system_root = _marked_child_startup_env.get('SystemRoot') or _marked_child_startup_env.get('SYSTEMROOT')
        if system_root and os.path.isabs(system_root):
            system = os.path.join(system_root, 'System32')
            if normalized == _native_path(os.path.join(system, 'WindowsPowerShell', 'v1.0', 'powershell.exe')):
                return 'powershell'
            if normalized == _native_path(os.path.join(system, 'cmd.exe')):
                return 'cmd'
    kind = basename.removesuffix('.exe')
    if kind in {'sh', 'bash'}:
        if os.name == 'nt':
            for git_path in _tool_paths:
                if os.path.basename(git_path) != 'git.exe':
                    continue
                directory = os.path.dirname(git_path)
                root = os.path.dirname(directory)
                if os.path.basename(root).startswith('mingw'):
                    root = os.path.dirname(root)
                if normalized == _native_path(os.path.join(root, 'usr', 'bin', basename)):
                    return kind
        elif normalized in {_native_path('/bin/' + kind), _native_path('/usr/bin/' + kind)}:
            return kind
    return None


def _fullpytest_marked_child(kind, basename, arguments, options):
    from threading import get_ident

    state = _marked_child_state
    if state and state[0] == (os.getpid(), get_ident()):
        _, nodeid, declarations, _tree, run_root = state
        if kind in declarations:
            if kind in {'bash', 'sh'}:
                # These marks only exercise the copied, short-circuiting Git hook.
                cwd = options.get('cwd') or os.getcwd()
                hook = _native_path(os.path.join(cwd, 'tools', 'hooks', 'pre-commit'))
                child = options.get('env') or {}
                if (len(arguments) != 1 or _native_path(arguments[0]) != hook
                        or not hook.startswith(_native_path(run_root) + os.sep)
                        or child.get('FIREFLY_SKIP_PRECOMMIT') != '1'):
                    _record('subprocess-executable', basename)
                    raise PermissionError('fullpytest denied shell outside its private hook fixture')
            return nodeid, declarations[kind]
    _record('subprocess-executable', basename)
    raise PermissionError(f'fullpytest requires a function-level allow_child marker for {basename}')


# A Git hook reaches the controller through native sh, not through worker Popen.
# Recognize the exact controller at startup; the scope never crosses an exec.
_fullpytest_tree = _marked_child_startup_env.get("FIREFLY_QUALITY_GATE_FULLPYTEST_TREE")
_fullpytest_fast_temp = None
_fast_step_state = None
if _fullpytest_guard and _fullpytest_tree and sys.argv[1:2] == ["fast"]:
    from pathlib import Path
    from threading import local

    if Path(sys.argv[0]).resolve() == Path(_fullpytest_tree, "tools", "quality_gate.py").resolve():
        _fullpytest_fast_temp = Path(_fullpytest_bootstrap).parent / "temp"
        _fast_step_state = local()


def _fullpytest_fast_step(command, cwd, environment):
    from contextlib import contextmanager

    @contextmanager
    def activate():
        if _fast_step_state is None or getattr(_fast_step_state, "launch", None) is not None:
            raise RuntimeError("fast step launch scope unavailable")
        _fast_step_state.launch = os.getpid(), command, cwd, environment
        try:
            yield
        finally:
            del _fast_step_state.launch

    return activate()


def _fullpytest_fast_environment(args, popen_args, options, normalized, basename):
    launch = getattr(_fast_step_state, "launch", None)
    if launch is None:
        return None
    pid, command, cwd, environment = launch
    workspace = Path(cwd).resolve()
    root = workspace.parent
    guard = root / "guard"
    is_python = normalized in _python_paths
    is_node = normalized in _tool_paths and basename in {"node", "node.exe"}
    paths = environment.get("PYTHONPATH", "").split(os.pathsep)
    if (
        _fullpytest_fast_temp is None or pid != os.getpid()
        or args is not command or options.get("cwd") is not cwd or options.get("env") is not environment
        or popen_args or options.get("shell") or options.get("executable") is not None
        or not (is_python or is_node) or not os.path.isabs(args[0])
        or (is_python and _fullpytest_python_requires_marker(tuple(map(_argument_text, args[1:]))))
        or workspace.name != "workspace" or root.parent != _fullpytest_fast_temp.resolve()
        or not root.name.startswith("firefly-quality-gate-run-")
        or len(paths) != 2 or Path(paths[0]).resolve() != guard or Path(paths[1]).resolve() != workspace
        or not (guard / "sitecustomize.py").is_file()
        or "FIREFLY_QUALITY_GATE_FULLPYTEST" in environment
        or any(Path(environment.get("FIREFLY_QUALITY_GATE_" + kind + "_EVENTS", "")).resolve().parent != root
               for kind in ("GUARD", "CHILD", "RETRY"))
    ):
        _record("subprocess-executable", basename)
        raise PermissionError("quality gate refused malformed fast step handoff")
    if is_node:
        node_guard = guard / "node-guard.cjs"
        if not node_guard.is_file():
            _record("subprocess-executable", basename)
            raise PermissionError("quality gate refused fast Node step without a preload")
        return {**environment, "NODE_OPTIONS": f'--require "{node_guard.as_posix()}"'}
    return environment


_real_popen = subprocess.Popen
class _GuardedPopen(_real_popen):
    def __init__(self, args, *popen_args, **popen_kwargs):
        command = args if isinstance(args, (list, tuple)) else [args]
        executable = os.fsdecode(
            os.fspath(popen_kwargs.get("executable") or (command[0] if command else ""))
        )
        resolved_executable = (
            shutil.which(executable) if executable and not os.path.isabs(executable)
            else executable
        )
        if _fullpytest_fast_temp is not None and executable.lower() in {"git", "git.exe"}:
            # Git for Windows puts libexec on the hook's PATH; use the vetted Git from worker startup.
            resolved_executable = next(
                (path for path in _tool_paths if os.path.basename(path).lower() in {"git", "git.exe"}),
                resolved_executable,
            )
        normalized = os.path.normcase(os.path.realpath(resolved_executable)) if resolved_executable else ""
        basename = os.path.basename(resolved_executable or executable).lower()
        command_arguments = tuple(_argument_text(argument) for argument in command[1:])
        if _allow_nested_quality_gate:
            nested_git_init = (
                basename in {"git", "git.exe"}
                and command_arguments == ("init", "--quiet")
            )
            nested_gate = (
                normalized in _python_paths
                and command_arguments
                and os.path.normcase(
                    os.path.realpath(
                        command_arguments[0]
                        if os.path.isabs(command_arguments[0])
                        else os.path.join(
                            os.fspath(popen_kwargs.get("cwd") or os.getcwd()),
                            command_arguments[0],
                        )
                    )
                )
                == _nested_quality_gate_script
            )
            if nested_git_init or nested_gate:
                if nested_gate:
                    nested_environment = dict(popen_kwargs.get("env") or os.environ)
                    for key in (
                        "PYTHONPATH",
                        "FIREFLY_QUALITY_GATE_SELF_TEST",
                        "FIREFLY_QUALITY_GATE_SELF_TEST_SCRIPT",
                        "FIREFLY_QUALITY_GATE_ALLOWED_EXECUTABLES",
                        "FIREFLY_QUALITY_GATE_TOOL_EXECUTABLES",
                        "FIREFLY_QUALITY_GATE_BLOCKED_EXECUTABLES",
                        "FIREFLY_QUALITY_GATE_CHILD_EVENTS",
                        "FIREFLY_QUALITY_GATE_GUARD_EVENTS",
                        "FIREFLY_QUALITY_GATE_RETRY_EVENTS",
                        "FIREFLY_QUALITY_GATE_NODE_OPTIONS",
                        "NODE_OPTIONS",
                    ):
                        nested_environment.pop(key, None)
                    # The inner gate runs without the guard, so it must resolve
                    # git/node through the guard's own trusted PATH instead of
                    # anything the caller injected through the child env.
                    nested_environment["PATH"] = os.environ.get("PATH", "")
                    nested_environment["PATHEXT"] = os.environ.get("PATHEXT", "")
                    popen_kwargs["env"] = nested_environment
                super().__init__(args, *popen_args, **popen_kwargs)
                _record_child(self.pid, os.path.realpath(resolved_executable) if _private_test_events else (basename or executable))
                return
            _record("subprocess-executable", basename or executable)
            raise PermissionError(
                f"quality gate self-test denied unrelated subprocess: {basename or executable}"
            )
        if normalized in _blocked_paths or basename in _blocked_names:
            _record("provider-executable", basename or executable)
            raise PermissionError(f"quality gate denied provider executable: {basename or executable}")
        if _fullpytest_fast_temp is not None:
            fast_environment = _fullpytest_fast_environment(args, popen_args, popen_kwargs, normalized, basename)
            if fast_environment is not None:
                popen_kwargs.update(env=fast_environment, executable=normalized)
                super().__init__(args, **popen_kwargs)
                _record_child(self.pid, normalized)
                return
        if _fullpytest_guard:
            # Pin the executable that was actually classified, not a second PATH lookup
            # in a fixture's child cwd. Native shells must be explicit marked binaries.
            if len(popen_args) > 1 or popen_kwargs.get('shell') or not isinstance(args, (list, tuple)):
                _record('subprocess-executable', basename)
                raise PermissionError(f'fullpytest requires structured subprocess arguments: {basename}')
            python = normalized in _python_paths
            node = normalized in _tool_paths and basename in {'node', 'node.exe'}
            git = normalized in _tool_paths and basename in {'git', 'git.exe'}
            requires_marker, script = _fullpytest_python_startup(command_arguments) if python else (False, None)
            if node:
                script = _fullpytest_node_script(command_arguments)
            if script and _native_path(os.path.join(popen_kwargs.get('cwd') or os.getcwd(), script)) in _blocked_paths:
                _record('provider-executable', os.path.basename(script))
                raise PermissionError('quality gate denied provider executable via interpreter')
            marked = None
            kind = None
            if requires_marker:
                kind = 'python'
                marked = _fullpytest_marked_child(kind, basename, command_arguments, popen_kwargs)
            elif git and not _fullpytest_local_git(command_arguments):
                _record('subprocess-executable', basename)
                raise PermissionError('fullpytest denied nonlocal Git operation')
            elif not (python or node or git or normalized in _allowed_paths):
                kind = _fullpytest_native_kind(normalized, basename)
                marked = _fullpytest_marked_child(kind, basename, command_arguments, popen_kwargs)
            if normalized not in _browser_paths:
                popen_kwargs['executable'] = resolved_executable
                popen_kwargs['env'] = _fullpytest_child_environment(
                    popen_kwargs.get('env'), python=python or marked is not None, node=node, git=git,
                    marked_native=marked is not None and not python)
                launch = [resolved_executable, *args[1:]]
                if git:
                    launch[1:1] = ['--no-pager']
                elif kind == 'cmd' and (not command_arguments or command_arguments[0].lower() != '/d'):
                    launch.insert(1, '/d')
                super().__init__(launch, *popen_args, **popen_kwargs)
                _record_child(self.pid, normalized)
                if marked:
                    nodeid, reason = marked
                    _record('pytest-marked-child', basename, executable=basename, nodeid=nodeid, reason=reason)
                return
        if popen_kwargs.get("shell") or normalized not in _allowed_paths:
            _record("subprocess-executable", basename or executable)
            raise PermissionError(f"quality gate denied subprocess executable: {basename or executable}")
        if normalized in _tool_paths:
            if not isinstance(args, (list, tuple)) or len(command) < 2:
                _record("subprocess-executable", basename)
                raise PermissionError(f"quality gate requires structured tool arguments: {basename}")
            operation = command_arguments[0].lower()
            allowed_git_arguments = {
                ("init", "--quiet"),
                ("status", "--porcelain=v1", "--untracked-files=all"),
                ("ls-files", "--modified", "--deleted", "--others", "--exclude-standard", "-z"),
                ("ls-files", "--cached", "--others", "--exclude-standard", "-z"),
            }
            if basename in {"git", "git.exe"} and command_arguments not in allowed_git_arguments:
                _record("subprocess-executable", f"{basename} {' '.join(command_arguments)}")
                raise PermissionError("quality gate denied git arguments")
            # #194：画布模块单测需要 `node tests/canvas_module_units/x.mjs`。
            # 原策略只允许「恰好 2 参数且 operation ∈ {-e, --check}」，于是单个文件参数
            # 被拒（PermissionError: quality gate denied node arguments）。
            # 这条限制本来就不自洽：`node -e "<任意代码>"` 是允许的，已经能执行任意代码，
            # 跑一个仓库内的 .mjs 反而不行——放宽不增加新能力。
            # 仍然窄化：单个参数、以 tests/ 开头、不含 ..、不带 -、后缀 .js/.mjs。
            # cwd 就是门 workspace，所以 tests/ 前缀的相对路径只能落在 workspace 内。
            node_module_argument = (
                command_arguments[0].replace("\\", "/")
                if len(command_arguments) == 1 and isinstance(command_arguments[0], str)
                else ""
            )
            allowed_node_module = (
                node_module_argument.startswith("tests/")
                and ".." not in node_module_argument
                and not node_module_argument.startswith("-")
                and node_module_argument.endswith((".mjs", ".js"))
            )
            # #369：类型检查步骤跑 `node node_modules/typescript/lib/tsc.js -p
            # jsconfig.json --noEmit`（门内唯一允许的多参数 node 调用）。精确四参
            # 匹配：tsc 入口是相对路径（cwd 就是门 workspace，只能落在 workspace 内），
            # 后三个参数逐一钉死——没有 -e 等价物、没有任意 flag 注入。
            allowed_typecheck = (
                len(command_arguments) == 4
                and isinstance(command_arguments[0], str)
                and command_arguments[0].replace("\\", "/")
                == "node_modules/typescript/lib/tsc.js"
                and command_arguments[1] == "-p"
                and command_arguments[2] == "jsconfig.json"
                and command_arguments[3] == "--noEmit"
            )
            if basename in {"node", "node.exe"} and not (
                (len(command_arguments) == 2 and operation in {"-e", "--check"})
                or allowed_node_module
                or allowed_typecheck
            ):
                _record("subprocess-executable", f"{basename} {' '.join(command_arguments)}")
                raise PermissionError("quality gate denied node arguments")
            # Launch exactly the executable that was vetted. Popen otherwise
            # resolves argv[0] through the child PATH and its cwd, which can
            # differ from the path the allowlist check was performed on.
            command = list(args)
            command[0] = resolved_executable
            popen_kwargs["executable"] = resolved_executable
            args = command
        if normalized in _python_paths:
            unsafe_flags = {"S", "I", "E"}
            if any(
                _argument_text(argument).startswith("-")
                and not _argument_text(argument).startswith("--")
                and unsafe_flags.intersection(_argument_text(argument)[1:])
                for argument in command[1:]
            ):
                _record("subprocess-executable", basename)
                raise PermissionError(f"quality gate denied unguarded Python executable: {basename}")
        if normalized in _browser_paths:
            if not isinstance(args, (list, tuple)):
                _record("subprocess-executable", basename)
                raise PermissionError(f"quality gate requires structured browser arguments: {basename}")
            command = list(args)
            browser_proxy = os.environ.get("FIREFLY_QUALITY_GATE_BROWSER_PROXY", "http://127.0.0.1:9")
            conflicting_prefixes = (
                "--host-resolver-rules",
                "--no-proxy-server",
                "--proxy-auto-detect",
                "--proxy-bypass-list",
                "--proxy-pac-url",
                "--proxy-server",
            )
            command = [
                command[0],
                *(
                    argument
                    for argument in command[1:]
                    if not _argument_text(argument).lower().startswith(conflicting_prefixes)
                ),
            ]
            command = [_argument_text(argument) for argument in command]
            required_flags = (
                "--disable-background-mode",
                "--disable-client-side-phishing-detection",
                "--disable-component-extensions-with-background-pages",
                "--disable-default-apps",
                "--disable-domain-reliability",
                "--disable-features=AutofillServerCommunication,CertificateTransparencyComponentUpdater,MediaRouter,OptimizationHints,Translate",
                "--disable-quic",
                "--disable-search-engine-choice-screen",
                "--disable-sync",
                "--host-resolver-rules=MAP * 127.0.0.1, EXCLUDE localhost, EXCLUDE 127.0.0.1, EXCLUDE [::1]",
                "--metrics-recording-only",
                "--no-pings",
                f"--proxy-server={browser_proxy}",
                "--proxy-bypass-list=localhost;127.0.0.1;[::1]",
                "--safebrowsing-disable-auto-update",
                "--variations-insecure-server-url=",
                "--variations-server-url=",
            )
            command[1:1] = [flag for flag in required_flags if flag not in command]
            args = command
        if _fullpytest_guard:
            popen_kwargs['executable'] = resolved_executable
            popen_kwargs['env'] = _fullpytest_child_environment(popen_kwargs.get('env'))
        else:
            popen_kwargs["env"] = _guarded_child_environment(popen_kwargs.get("env"))
        if normalized in _tool_paths and basename in {"node", "node.exe"}:
            node_options = _mandatory_node_options
            if node_options:
                node_environment = dict(popen_kwargs["env"])
                node_environment["NODE_OPTIONS"] = node_options
                popen_kwargs["env"] = node_environment
        super().__init__(args, *popen_args, **popen_kwargs)
        _record_child(self.pid, os.path.realpath(resolved_executable) if _private_test_events else (basename or executable))
subprocess.Popen = _GuardedPopen


def _deny_os_process(*args, **kwargs):
    target = args[0] if args else "os process API"
    _record("subprocess-executable", target)
    raise PermissionError(f"quality gate denied os process API: {target}")


for _process_api in (
    "system", "spawnl", "spawnle", "spawnlp", "spawnlpe",
    "spawnv", "spawnve", "spawnvp", "spawnvpe",
    "execl", "execle", "execlp", "execlpe",
    "execv", "execve", "execvp", "execvpe", "startfile",
):
    if hasattr(os, _process_api):
        setattr(os, _process_api, _deny_os_process)
'''


NODE_GUARD_SOURCE = r'''
'use strict';
const fs = require('node:fs');
const eventFile = process.env.FIREFLY_QUALITY_GATE_GUARD_EVENTS || '';
const privateTestEvents = process.env.FIREFLY_QUALITY_GATE_PRIVATE_TEST_EVENTS === '1';
function appendEvent(file, event) {
  if (!file) return;
  try {
    fs.appendFileSync(file, JSON.stringify(event) + '\n', {encoding: 'utf8', mode: 0o600});
  } catch (_) {}
}
let eventContext = () => ({});
function record(kind, target) {
  // #232：和 Python 钩子一样带 pid/ppid/可执行路径。少了这三个，node 触发的
  // 边界事件在证据里归属不到发起进程（kind=network 又不在只记不判红的
  // 噪声清单里），会被归成 unattributed 直接 S0，而读证据的人不知道是谁。
  let context;
  try { context = eventContext(); } catch (_) { /* diagnostics must not interrupt a denial */ }
  appendEvent(eventFile, {
    kind,
    target: privateTestEvents && target && target !== 'egress-attribution-probe.invalid' ? '<redacted>' : String(target),
    pid: process.pid,
    ppid: process.ppid,
    exe: privateTestEvents ? '<redacted>' : process.execPath,
    ...context,
  });
}
function endpoint(prefix, value) {
  // 只知道「node 调过 net.connect」对不了账：得留下它想连哪里。
  if (value === undefined || value === null) return prefix;
  if (typeof value === 'string' || typeof value === 'number') return `${prefix}:${value}`;
  if (typeof value === 'object') {
    const host = value.host || value.hostname || value.path || '';
    const port = value.port ? `:${value.port}` : '';
    return host ? `${prefix}:${host}${port}` : prefix;
  }
  return prefix;
}
function boundaryError(kind, target) {
  record(kind, target);
  const error = new Error(`quality gate denied Node boundary: ${target}`);
  error.code = 'FIREFLY_QUALITY_GATE_DENIED';
  return error;
}
function denied(kind, target) {
  throw boundaryError(kind, target);
}
const childProcess = require('node:child_process');
const spawnSync = childProcess.spawnSync;
function denyChild(name) {
  return denied('subprocess-executable', `node:${name}:pid=${process.pid}:ppid=${process.ppid}`);
}
for (const name of ['exec', 'execFile', 'execFileSync', 'execSync', 'fork', 'spawn', 'spawnSync']) {
  childProcess[name] = () => denyChild(name);
}
if (process.env.FIREFLY_QUALITY_GATE_FULLPYTEST === '1') {
  const path = require('node:path');
  const {fileURLToPath} = require('node:url');
  const tree = process.env.FIREFLY_QUALITY_GATE_FULLPYTEST_TREE;
  let root;
  try { if (tree) root = fs.realpathSync(tree); } catch (_) {}
  eventContext = () => {
    const nodeid = (process.env.PYTEST_CURRENT_TEST || '').match(/^(.*) \((?:setup|call|teardown)\)$/)?.[1] ?? null;
    const stack = [];
    if (!root) return {nodeid, stack};
    // Structured sites avoid retaining error messages, arguments or absolute paths.
    const prepare = Error.prepareStackTrace;
    const limit = Error.stackTraceLimit;
    try {
      Error.prepareStackTrace = (_error, sites) => sites;
      Error.stackTraceLimit = 32;
      for (const site of new Error().stack) {
        try {
          let filename = site.getFileName();
          if (!filename || filename === __filename) continue;
          if (filename.startsWith('file:')) filename = fileURLToPath(filename);
          if (!path.isAbsolute(filename)) continue;
          const relative = path.relative(root, fs.realpathSync(filename));
          if (!relative || path.isAbsolute(relative) || relative === '..' || relative.startsWith(`..${path.sep}`)) continue;
          stack.push({file: relative.split(path.sep).join('/'), line: site.getLineNumber()});
          if (stack.length === 6) break;
        } catch (_) {}
      }
    } finally {
      Error.prepareStackTrace = prepare;
      Error.stackTraceLimit = limit;
    }
    return {nodeid, stack};
  };
  const windows = process.platform === 'win32';
  const interpreter = process.env.FIREFLY_QUALITY_GATE_FULLPYTEST_PYTHON || '';
  const childEventFile = process.env.FIREFLY_QUALITY_GATE_CHILD_EVENTS || '';
  const allowedOptions = new Set([
    'cwd', 'encoding', 'env', 'input', 'killSignal', 'maxBuffer', 'shell', 'stdio',
    'timeout', 'windowsHide', 'windowsVerbatimArguments',
  ]);
  const proxyNames = ['ALL_PROXY', 'HTTP_PROXY', 'HTTPS_PROXY', 'NO_PROXY'];
  const mandatory = new Set([...proxyNames, 'NODE_USE_ENV_PROXY']);
  if (!windows) {
    for (const name of proxyNames) mandatory.add(name.toLowerCase());
  }
  // These overrides can substitute the interpreter's libraries or enable the fast gate's self-test exception.
  const blockedEnvironment = [
    'PYTHONHOME', 'PYTHONPLATLIBDIR', 'FIREFLY_QUALITY_GATE_SELF_TEST', 'FIREFLY_QUALITY_GATE_SELF_TEST_SCRIPT',
  ];
  function envKey(name) {
    return windows ? name.toUpperCase() : name;
  }
  const startup = Object.fromEntries(Object.entries(process.env).map(([name, value]) => [envKey(name), value]));
  for (const name of Object.keys(startup)) {
    if (name.startsWith('FIREFLY_QUALITY_GATE_') && !name.includes('SELF_TEST')) mandatory.add(name);
  }
  function childEnvironment(provided) {
    const env = Object.create(null);
    // On Windows Node selects the first of case-equivalent keys in sorted order.
    for (const name of Object.keys(provided).sort()) {
      const key = envKey(name);
      if (/[=\0]/.test(key)) denyChild('spawnSync');
      if (!(key in env)) env[key] = provided[name];
    }
    for (const key of blockedEnvironment) {
      if (env[key]) denyChild('spawnSync');
      delete env[key];
    }
    for (const key of mandatory) {
      if (key in env && env[key] !== startup[key]) denyChild('spawnSync');
      if (Object.hasOwn(startup, key)) env[key] = startup[key];
    }
    for (const key of [
      'FIREFLY_RUNTIME_ROOT', 'FIREFLY_PROJECTS_ROOT', 'FIREFLY_QUALITY_GATE',
      'FIREFLY_TEST_MODE', 'FIREFLY_TEST_DISABLE_CLI_PROBES', 'PYTHONPYCACHEPREFIX',
      'HOME', 'USERPROFILE', 'APPDATA', 'LOCALAPPDATA', 'TEMP', 'TMP', 'TMPDIR', 'SYSTEMROOT', 'WINDIR',
    ]) {
      if (!(key in env) && Object.hasOwn(startup, key)) env[key] = startup[key];
    }
    if (process.env.PYTEST_CURRENT_TEST === undefined) delete env.PYTEST_CURRENT_TEST;
    else env.PYTEST_CURRENT_TEST = process.env.PYTEST_CURRENT_TEST;
    // The Node preload and sitecustomize are colocated: never take the bootstrap from child input.
    const pythonPath = String(env.PYTHONPATH ?? '');
    if (pythonPath.split(path.delimiter, 1)[0] !== __dirname) {
      env.PYTHONPATH = pythonPath ? `${__dirname}${path.delimiter}${pythonPath}` : __dirname;
    }
    return env;
  }
  function skipsPythonBootstrap(args) {
    // -c, -m, and the script operand end interpreter option parsing; -W/-X take operands.
    for (let i = 0; i < args.length; i++) {
      const arg = args[i];
      if (arg === '--' || arg === '-' || !arg.startsWith('-')) break;
      if (arg === '--check-hash-based-pycs') {
        i++;
        continue;
      }
      if (arg.startsWith('--')) continue;
      for (let j = 1; j < arg.length; j++) {
        const flag = arg[j];
        if ('SEI'.includes(flag)) return true;
        if ('cm'.includes(flag)) return false;
        if ('WX'.includes(flag)) {
          if (j === arg.length - 1) i++;
          break;
        }
      }
    }
    return false;
  }
  childProcess.spawnSync = (command, args, options) => {
    // The fixture's bare `python` means the worker interpreter, never a PATH lookup.
    if (!path.isAbsolute(interpreter) || !(command === interpreter || command === 'python'
        || (windows && command === 'python.exe')) || !Array.isArray(args)
        || (options != null && (typeof options !== 'object' || Array.isArray(options)))) {
      return denyChild('spawnSync');
    }
    const argv = [...args];
    const opts = {...options};
    if (argv.some(arg => typeof arg !== 'string' || arg.includes('\0')) || skipsPythonBootstrap(argv)
        || Object.keys(opts).some(key => !allowedOptions.has(key)) || opts.shell || opts.windowsVerbatimArguments
        || (opts.env != null && (typeof opts.env !== 'object' || Array.isArray(opts.env)))) {
      return denyChild('spawnSync');
    }
    const env = childEnvironment(opts.env ?? process.env);
    const executable = childEventFile ? fs.realpathSync(interpreter) : interpreter;
    const result = spawnSync(interpreter, argv, {...opts, env});
    if (childEventFile && result.pid > 0) {
      const identity = privateTestEvents ? 'sha256:' + require('node:crypto').createHash('sha256')
        .update(path.basename(executable).toLowerCase()).digest('hex') : executable;
      appendEvent(childEventFile, {pid: result.pid, target: identity});
    }
    return result;
  };
}
const net = require('node:net');
const {lookup: systemLookup} = require('node:dns');
const {isIP, _normalizeArgs: normalizeSocketArgs} = net;
const socketConnect = net.Socket.prototype.connect;
const [normalizedSocketArgs] = Object.getOwnPropertySymbols(normalizeSocketArgs([]));
const socketBoundary = 'node:net.Socket.connect';
const loopbackAddresses = new net.BlockList();
loopbackAddresses.addSubnet('127.0.0.0', 8, 'ipv4');
loopbackAddresses.addAddress('::1', 'ipv6');
function isLoopbackAddress(address) {
  const family = typeof address === 'string' && isIP(address);
  return !!family && loopbackAddresses.check(address, `ipv${family}`);
}
function loopbackLookup(lookup, port) {
  // The name check alone cannot constrain an OS or caller-supplied resolver's answers.
  return (host, options, done) => {
    const all = options.all;
    return lookup(host, options, (error, result, family) => {
      if (error) return done(error);
      const answers = all && Array.isArray(result) ? result : [{address: result, family}];
      const addresses = [];
      for (const answer of answers) {
        const {address, family: addressFamily} = answer ?? {};
        if (!isLoopbackAddress(address)) {
          return done(boundaryError('network', endpoint(socketBoundary, {host: address || host, port})));
        }
        addresses.push({address, family: addressFamily});
      }
      if (!addresses.length) return done(new Error(`no addresses found for ${host}`));
      return done(null, all ? addresses : addresses[0].address, family);
    });
  };
}
net.Socket.prototype.connect = function (...args) {
  // Internal callers can pass Node's already-normalized options/callback tuple.
  const [options, callback] = Array.isArray(args[0]) && args[0][normalizedSocketArgs]
    ? args[0] : normalizeSocketArgs(args);
  const {path} = options;
  if (path) {
    // Unix-domain paths are local; on Windows an IPC path can name a remote pipe server.
    if (typeof path !== 'string' || (process.platform === 'win32' && !/^\\\\[.?]\\pipe\\/i.test(path))) {
      return denied('network', endpoint(socketBoundary, {path}));
    }
    return socketConnect.call(this, {__proto__: options, path}, callback);
  }
  const host = options.host || 'localhost';
  const {port} = options;
  // Pass the checked destination to Node without reading the caller's host/path again.
  const checked = {__proto__: options, host, path, port};
  if (isLoopbackAddress(host)) return socketConnect.call(this, checked, callback);
  const name = typeof host === 'string' ? host.toLowerCase() : '';
  if (name !== 'localhost' && !name.endsWith('.localhost')) {
    return denied('network', endpoint(socketBoundary, {host, port}));
  }
  const resolver = options.lookup ?? systemLookup;
  const lookup = typeof resolver === 'function' ? loopbackLookup(resolver, port) : resolver;
  return socketConnect.call(this, {...checked, __proto__: options, lookup}, callback);
};
net.connect = (...args) => denied('network', endpoint('node:net.connect', args[0]));
net.createConnection = (...args) => denied('network', endpoint('node:net.createConnection', args[0]));
const dgram = require('node:dgram');
dgram.createSocket = (..._args) => denied('network', 'node:dgram.createSocket');
const http = require('node:http');
http.request = (...args) => denied('network', endpoint('node:http.request', args[0]));
http.get = (...args) => denied('network', endpoint('node:http.get', args[0]));
const https = require('node:https');
https.request = (...args) => denied('network', endpoint('node:https.request', args[0]));
https.get = (...args) => denied('network', endpoint('node:https.get', args[0]));
if (typeof globalThis.fetch === 'function') {
  globalThis.fetch = (...args) => denied('network', endpoint('node:fetch', args[0]));
}
if (typeof globalThis.WebSocket === 'function') {
  globalThis.WebSocket = class DeniedWebSocket {
    constructor(url) { denied('network', endpoint('node:WebSocket', url)); }
  };
}
'''


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    budget_help = ", ".join(
        f"{mode} ({MODE_BUDGETS[mode]} s)" for mode in MODE_BUDGETS
    )
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "mode",
        choices=tuple(MODE_BUDGETS),
        help=f"quality gate mode and its declared budget: {budget_help}",
    )
    parser.add_argument("--evidence-dir", type=Path)
    parser.add_argument("--repo-root", type=Path, default=Path(__file__).resolve().parents[1])
    return parser.parse_args(argv)


def utc_now() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat()


def command_text(command: list[str]) -> str:
    return subprocess.list2cmdline(command) if os.name == "nt" else shlex.join(command)


def sensitive_environment_values() -> list[str]:
    values = {
        value
        for name, value in os.environ.items()
        if value and any(marker in name.upper() for marker in SENSITIVE_ENV_MARKERS)
    }
    return sorted(values, key=len, reverse=True)


def redact_text(value: str, sensitive_values: list[str]) -> str:
    for sensitive_value in sensitive_values:
        if sensitive_value not in value:
            continue
        if len(sensitive_value) < 4:
            return "[REDACTED: text contained a short sensitive value]"
        value = value.replace(sensitive_value, "[REDACTED]")
    return value


def redact_data(value, sensitive_values: list[str]):
    if isinstance(value, str):
        return redact_text(value, sensitive_values)
    if isinstance(value, list):
        return [redact_data(item, sensitive_values) for item in value]
    if isinstance(value, dict):
        return {
            redact_text(key, sensitive_values) if isinstance(key, str) else key: redact_data(
                item,
                sensitive_values,
            )
            for key, item in value.items()
        }
    return value


def append_event(path: Path, kind: str, target: str) -> None:
    record = json.dumps({"kind": kind, "target": target}, ensure_ascii=True) + "\n"
    descriptor = os.open(path, os.O_APPEND | os.O_CREAT | os.O_WRONLY, 0o600)
    try:
        os.write(descriptor, record.encode("utf-8"))
    finally:
        os.close(descriptor)


def step_event_sinks(evidence_parent: Path, name: str) -> dict[str, Path]:
    """Step-scoped boundary-event files (issue #174).

    Parallel steps used to share one guard/child/retry sink, so a single
    violation recorded by one step was copied onto every sibling and forced
    their exit code to 1.  Each step now records into its own file, which keeps
    attribution exact; the group merges the files back into the run-level sinks
    afterwards so the run-level audit trail and every S0 finding stay complete.
    """
    slug = "".join(character if character.isalnum() else "-" for character in name)
    return {
        "guard": evidence_parent / f"guard-events-{slug}.jsonl",
        "retry": evidence_parent / f"retry-events-{slug}.jsonl",
        "child": evidence_parent / f"child-events-{slug}.jsonl",
    }


def merge_event_lines(source: Path, target: Path) -> None:
    """Append one step sink to the run-level sink, preserving the raw records."""
    if not source.is_file():
        return
    with source.open("r", encoding="utf-8", errors="replace") as handle:
        lines = [line.rstrip("\n") for line in handle if line.strip()]
    if not lines:
        return
    descriptor = os.open(target, os.O_APPEND | os.O_CREAT | os.O_WRONLY, 0o600)
    try:
        for line in lines:
            os.write(descriptor, (line + "\n").encode("utf-8"))
    finally:
        os.close(descriptor)


def blocking_guard_attribution(events: list[dict], step: str | None) -> list[dict]:
    return [
        {
            "kind": event.get("kind"),
            "target": event.get("target"),
            "pid": event.get("pid"),
            "step": step,
            "attributed_by": event["attributed_by"],
        }
        for event in blocking_guard_events(events)
    ]


def attribute_blocking_guard_events(steps: list[dict]) -> list[dict]:
    """Classify each step as a batch so probe exemptions stay scoped to its evidence (#232)."""
    return [
        entry
        for step in steps
        for entry in blocking_guard_attribution(step.get("guard_events") or [], step.get("name"))
    ]


class BrowserDenyProxy:
    def __init__(self, event_file: Path):
        self.event_file = event_file
        event_file_path = event_file
        event_lock = threading.Lock()

        class Handler(http.server.BaseHTTPRequestHandler):
            def deny(self):
                if self.command == "CONNECT":
                    target = self.path.rsplit(":", 1)[0].strip("[]")
                else:
                    parsed = urlsplit(self.path)
                    target = parsed.hostname or self.headers.get("Host", "").rsplit(":", 1)[0]
                kind = (
                    "host-tool-network"
                    if is_host_tool_control_plane_target(target)
                    else "browser-background-network"
                    if is_browser_control_plane_target(target)
                    else "network"
                )
                with event_lock:
                    # The shared proxy cannot identify private callers. Only fixed,
                    # public target names are safe to retain, not suffix matches.
                    public_targets = (ATTRIBUTION_PROBE_TARGETS | BROWSER_CONTROL_PLANE_TARGETS
                                      | HOST_TOOL_CONTROL_PLANE_TARGETS)
                    safe_target = target if target in public_targets else '<redacted>'
                    append_event(event_file_path, kind, safe_target)
                self.send_response(403)
                self.send_header("Content-Length", "0")
                self.end_headers()

            do_CONNECT = deny
            do_DELETE = deny
            do_GET = deny
            do_HEAD = deny
            do_OPTIONS = deny
            do_PATCH = deny
            do_POST = deny
            do_PUT = deny

            def __getattr__(self, name):
                if name.startswith("do_"):
                    return self.deny
                raise AttributeError(name)

            def log_message(self, format, *args):
                return

        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.server.server_port}"

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, exc_type, exc_value, traceback):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)


def file_digest(path: Path) -> str:
    if path.is_symlink():
        return "symlink:" + os.readlink(path)
    if not path.exists():
        return "missing"
    digest = hashlib.sha256()
    try:
        with path.open("rb") as file:
            for chunk in iter(lambda: file.read(1024 * 1024), b""):
                digest.update(chunk)
    except OSError as error:
        return f"error:{type(error).__name__}:{error}"
    return digest.hexdigest()


def trusted_executable_paths() -> list[str]:
    candidates = [Path(sys.executable)]
    candidates.extend(
        (
            Path(r"C:\Program Files\Google\Chrome\Application\chrome.exe"),
            Path(r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe"),
            Path(r"C:\Program Files\Microsoft\Edge\Application\msedge.exe"),
            Path(r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"),
        )
    )
    return sorted({str(path.resolve()) for path in candidates if path.is_file()})


def trusted_node_executable() -> str:
    candidates = (
        (
            Path(r"C:\Program Files\nodejs\node.exe"),
            Path(r"C:\Program Files (x86)\nodejs\node.exe"),
        )
        if os.name == "nt"
        else (Path("/usr/bin/node"), Path("/usr/local/bin/node"))
    )
    for candidate in candidates:
        if candidate.is_file():
            return str(candidate.resolve())
    return str(candidates[0])


def trusted_tool_executable_paths() -> list[str]:
    # taskkill：门自己 stop_process_tree 在用（:1984），#239 的存活/杀死测试（remainder 切片）
    # 也经 agent_host 真实调用它——不在允许表就会在子进程里被守卫拒（实测 2026-10-28
    # remainder-7/8 denied taskkill.exe）。
    candidates = [trusted_node_executable(), shutil.which("git"), shutil.which("taskkill")]
    return sorted(
        {
            str(Path(path).resolve())
            for path in candidates
            if path and Path(path).is_file()
        }
    )


def trusted_media_executable_paths() -> list[str]:
    # #238：视频预览帧抽取（app/services/generation.py:156-165）在生产路径调 ffmpeg；
    # 门内服务器被 poster 预热触发时不能被守卫误杀。ffprobe 同族预留。
    # 与 tool 类不同：ffmpeg 参数由应用自己控制（不是门要约束的结构化工具），
    # 所以进「允许不加参数审」的 trusted 侧，不进 _tool_paths。
    candidates = [shutil.which("ffmpeg"), shutil.which("ffprobe")]
    return sorted({str(Path(path).resolve()) for path in candidates if path})


def trusted_stub_executable_paths(execution_root: Path) -> list[str]:
    # #239：agent-CLI 存活/杀死类测试的仓库内 .cmd 桩（tests/stubs/*.cmd）——
    # 仓内受审文件，绝对路径动态入册，不放开任意 .cmd。
    # 注意：必须按「门实际执行用的 workspace 副本」 glob，不是源仓库——
    # guarded 测试跑在临时 workspace 里，stub 路径是副本路径。
    return sorted(str(path.resolve()) for path in (execution_root / "tests" / "stubs").glob("*.cmd"))


def git_state(repo_root: Path) -> dict:
    try:
        process = subprocess.run(
            ["git", "status", "--porcelain=v1", "--untracked-files=all"],
            cwd=repo_root,
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=10,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        return {"available": False, "dirty": None, "entries": [], "error": str(error)}
    if process.returncode != 0:
        return {
            "available": False,
            "dirty": None,
            "entries": [],
            "error": process.stderr.strip() or f"git exited {process.returncode}",
        }
    entries = [line for line in process.stdout.splitlines() if line]
    try:
        changed_files = subprocess.run(
            ["git", "ls-files", "--modified", "--deleted", "--others", "--exclude-standard", "-z"],
            cwd=repo_root,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=10,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        return {"available": False, "dirty": bool(entries), "entries": entries, "error": str(error)}
    if changed_files.returncode != 0:
        return {
            "available": False,
            "dirty": bool(entries),
            "entries": entries,
            "error": changed_files.stderr.decode(errors="replace").strip()
            or f"git ls-files exited {changed_files.returncode}",
        }
    relative_paths = [
        item.decode("utf-8", errors="surrogateescape")
        for item in changed_files.stdout.split(b"\0")
        if item
    ]
    fingerprints = {relative: file_digest(repo_root / relative) for relative in relative_paths}
    return {
        "available": True,
        "dirty": bool(entries),
        "entries": entries,
        "fingerprints": fingerprints,
    }


def create_execution_workspace(repo_root: Path, workspace_root: Path) -> int:
    try:
        process = subprocess.run(
            ["git", "ls-files", "--cached", "--others", "--exclude-standard", "-z"],
            cwd=repo_root,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=30,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        raise RuntimeError(f"could not enumerate repository files: {error}") from error
    if process.returncode != 0:
        message = process.stderr.decode(errors="replace").strip()
        raise RuntimeError(message or f"git ls-files exited {process.returncode}")

    workspace_root.mkdir(parents=True, exist_ok=False)
    copied_files = 0
    for item in process.stdout.split(b"\0"):
        if not item:
            continue
        relative = item.decode("utf-8", errors="surrogateescape")
        relative_path = Path(relative)
        if relative_path.is_absolute() or ".." in relative_path.parts:
            raise RuntimeError(f"repository returned an unsafe path: {relative}")
        source = repo_root / relative_path
        if not source.is_file():
            continue
        destination = workspace_root / relative_path
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, destination)
        copied_files += 1
    return copied_files


def writable_runtime_roots(root: Path) -> dict[str, str]:
    home = root / "home"
    temp = root / "temp"
    runtime = root / "runtime"
    projects = root / "projects"
    for path in (home, temp, runtime, projects):
        path.mkdir(parents=True, exist_ok=True)
    return {
        "FIREFLY_RUNTIME_ROOT": str(runtime),
        "FIREFLY_PROJECTS_ROOT": str(projects),
        "HOME": str(home),
        "USERPROFILE": str(home),
        "APPDATA": str(home / "AppData" / "Roaming"),
        "LOCALAPPDATA": str(home / "AppData" / "Local"),
        "TEMP": str(temp),
        "TMP": str(temp),
    }


def isolated_environment(
    run_root: Path,
    repo_root: Path,
    browser_proxy_url: str,
) -> dict[str, str]:
    blocked_executables = [
        value
        for name in PROVIDER_EXECUTABLE_ENV_NAMES
        if (value := os.environ.get(name, "").strip())
    ]
    site = sys.modules.get("sitecustomize")
    nested_fast = getattr(site, "_fullpytest_fast_temp", None) is not None
    browser_userprofile = os.environ.get("USERPROFILE", "")
    if nested_fast:
        blocked_executables.extend(sorted(site._blocked_paths))
        browser_userprofile = site._marked_child_startup_env.get("FIREFLY_QUALITY_GATE_BROWSER_USERPROFILE", "")
    environment = {
        key: value for key, value in os.environ.items() if key.upper() in PASSTHROUGH_ENV_NAMES
    }
    pycache_root = run_root / "pycache"
    npmcache_root = run_root / "npm-cache"
    guard_root = run_root / "guard"
    guard_events = run_root / "guard-events.jsonl"
    retry_events = run_root / "retry-events.jsonl"
    child_events = run_root / "child-events.jsonl"
    environment.update(writable_runtime_roots(run_root))
    for path in (pycache_root, npmcache_root, guard_root):
        path.mkdir(parents=True, exist_ok=True)
    (guard_root / "sitecustomize.py").write_text(
        textwrap.dedent(GUARD_SOURCE).lstrip(),
        encoding="utf-8",
    )
    node_guard = guard_root / "node-guard.cjs"
    node_guard.write_text(
        textwrap.dedent(NODE_GUARD_SOURCE).lstrip(),
        encoding="utf-8",
    )
    node_options = f'--require "{node_guard.as_posix()}"' if nested_fast else f"--require={node_guard}"
    tool_executables = trusted_tool_executable_paths()
    environment.update(
        {
            "FIREFLY_TEST_MODE": "1",
            "FIREFLY_TEST_DISABLE_CLI_PROBES": "1",
            "FIREFLY_QUALITY_GATE": "1",
            "FIREFLY_QUALITY_GATE_ALLOWED_EXECUTABLES": json.dumps(
                trusted_executable_paths()
                + tool_executables
                + trusted_media_executable_paths()
                + trusted_stub_executable_paths(repo_root)
            ),
            "FIREFLY_QUALITY_GATE_TOOL_EXECUTABLES": json.dumps(tool_executables),
            "FIREFLY_QUALITY_GATE_BLOCKED_EXECUTABLES": json.dumps(blocked_executables),
            "FIREFLY_QUALITY_GATE_BROWSER_PROXY": browser_proxy_url,
            "ALL_PROXY": browser_proxy_url,
            "HTTP_PROXY": browser_proxy_url,
            "HTTPS_PROXY": browser_proxy_url,
            "NO_PROXY": "localhost,127.0.0.1,::1",
            "NODE_USE_ENV_PROXY": "1",
            # Chrome 151 rejects remote debugging when USERPROFILE is synthetic,
            # even with an explicit temporary user-data-dir. Only the browser
            # subprocess receives this host identity; all writable roots stay temporary.
            "FIREFLY_QUALITY_GATE_BROWSER_USERPROFILE": browser_userprofile,
            "FIREFLY_QUALITY_GATE_CHILD_EVENTS": str(child_events),
            "FIREFLY_QUALITY_GATE_GUARD_EVENTS": str(guard_events),
            "FIREFLY_QUALITY_GATE_NODE_OPTIONS": node_options,
            "FIREFLY_QUALITY_GATE_RETRY_EVENTS": str(retry_events),
            "PYTHONPYCACHEPREFIX": str(pycache_root),
            # #369：门内 npm 缓存的隔离落点——同 PYTHONPYCACHEPREFIX 的约定：
            # run_root 下专用目录 + 环境变量，绝不落本机 %LOCALAPPDATA%\npm-cache。
            # 当前没有步骤跑 npm（tests.test_javascript_types 用标准库 tarfile
            # 解 vendored tarball），但今后任何门内 npm 调用默认落在这里。
            "NPM_CONFIG_CACHE": str(npmcache_root),
            "PYTHONIOENCODING": "utf-8",
            "PYTHONUTF8": "1",
            "PYTHON": sys.executable,
        }
    )
    environment["PYTHONPATH"] = os.pathsep.join(
        (str(guard_root), str(repo_root))
    )
    return environment


def read_events(
    path: Path,
    sensitive_values: list[str],
    invalid_event: dict,
) -> list[dict]:
    if not path.is_file():
        return []
    events = []
    for line in path.read_text(encoding="utf-8").splitlines():
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            event = invalid_event
        if isinstance(event, dict):
            events.append(redact_data(event, sensitive_values))
    return events


def read_guard_events(path: Path, sensitive_values: list[str]) -> list[dict]:
    return read_events(
        path,
        sensitive_values,
        {"kind": "guard-log-error", "target": "invalid event record"},
    )


def read_retry_events(path: Path, sensitive_values: list[str]) -> list[dict]:
    return read_events(
        path,
        sensitive_values,
        {"kind": "retry-log-error", "reason": "invalid event record"},
    )


def read_child_events(path: Path, sensitive_values: list[str]) -> list[dict]:
    return read_events(
        path,
        sensitive_values,
        {"pid": None, "target": "invalid child event record"},
    )


# #227：host-tool-network 是宿主 AI 工具自己的控制面遥测（上面分类过），跟浏览器
# 后台流量同级：仍然记录、仍然进 S3 观察，但不算产品隔离违规。除这两种 kind 以外
# 的任何非 localhost 外联都还是 S0。
NON_BLOCKING_GUARD_KINDS = frozenset(
    {
        "browser-background-network",
        "host-tool-network",
        # #230：这两个 kind 是归属证据（谁用了出口代理、用了哪个目标），不是
        # 违规本身；违规由下面 blocking_guard_events 按目标对账后得出。
        "proxy-egress",
        "proxy-request",
    }
)

# #232：真实门跑里必须至少有一类能按进程树归属的产品外连，否则 #230 的
# 进程树判据只能从 fixture 里看到。egress-attribution 步骤跑产品自己的取
# 远端素材函数，它必然尝试一次外连；那是探针自己，不是产品失控。
#
# 信封不变式不因此放开：代理照旧拒 CONNECT，一个字节都出不去；
# blocking_guard_events 只把这一条**尝试**从 S0 降级成归属证据（它仍然
# 带 pid、仍然进 by_method 和 attributed_processes）。匹配是整串相等，
# 且主机名用 RFC 2606 保留 TLD：真实主机不可能叫这个名，也解析不到任何
# 东西。想众外连必须改这个常量（即改代码），不能从环境或步骤参数注入。
ATTRIBUTION_PROBE_TARGETS = frozenset({"egress-attribution-probe.invalid"})


def classify_guard_events(events: list[dict]) -> list[dict]:
    """#230 期望 1：每条守卫事件都带上「这条结论用的哪种判据」。

    分类**只看事件自身**，不看同批里有哪些其它事件——否则同一条
    事件在 step 视图（只看本 step）和全量视图（跨 step）里会拿到两个
    判据，证据自相矛盾（#230 要的正是可审计的判据）：
    • proxy-hop：只是「某个门进程连上了出口代理」这个 loopback 动作
      本身，不带真实目标，不能单独算违规（真目标由 proxy-request 记录）。
    • process-tree：事件带 pid = 它是在我们的钩子里跑的进程 = 门进程
      树自己发的（不在树里的进程根本没有钩子，报不出 pid）。域名清单
      再像宿主遥测也不能把它洗掉；proxy-request（哪个进程请求了哪个目标）
      就算：原生 socket 自己发 CONNECT 时不会过 set_tunnel，没这一条就
      只能看目标域名，产品拿原生连接连白名单目标就能漏过去。
    • domain-fallback：归属不到发起进程，只能按 #227 的域名分类只记
      不判红。
    • unattributed：既没 pid 也不是已知噪声 kind → 保守判红。

    不做「同一目标被别的 pid 请求过就把这条噪声升级」的跨事件 join：产品
    自己的请求本来带 pid、本来就按 process-tree 判红；join 只会把宿主噪声
    改名成产品违规（证据里产品连接数虚高），且只在 join 范围内生效。
    """
    classified = []
    for event in events:
        kind = str(event.get("kind") or "")
        if kind == "proxy-egress" and not event.get("target"):
            # 没带目标的就只是「某个进程连了代理」这一跳，不是目的地声明；
            # 带目标的（我们知道 CONNECT 连向哪）才按进程树判白名单。
            label = "proxy-hop"
        elif event.get("pid"):
            label = "process-tree"
        elif kind in NON_BLOCKING_GUARD_KINDS:
            label = "domain-fallback"
        else:
            label = "unattributed"
        classified_event = {**event, "attributed_by": label}
        target = str(event.get("target") or "")
        if target in ATTRIBUTION_PROBE_TARGETS:
            # 探针自己的尝试：保留归属（下面仍然计 process-tree），只不判红。
            classified_event["expected_probe"] = True
        classified.append(classified_event)
    return classified


def guard_attribution_evidence(events: list[dict]) -> dict:
    """#232：把归属证据收成一个入口，让报告里的数字同源。

    之前报告里 attributed_to_gate_tree 自己数「带 pid 的事件」，而
    by_method["process-tree"] 走 classify_guard_events（proxy-hop 虽然也带
    pid，但不算进程树归属）——两个分母不同，换机器跑就会对不上。这里所有
    数字都从同一次 classify_guard_events 读数。

    domain_fallback_only：真实跑里常常一条都归属不到进程（产品没发生外连、
    宿主工具不跑我们的钩子），这时判红完全依赖域名清单。证据要自己说出来，
    不然读报告的人会以为真实跑里真有进程归属。

    attributed_processes：只列真正按进程树归属的事件，带 ppid 和可执行路径
    （pid 每台都变，换机器时只有后两个能对上），用于「产品自己发过哪些连接」
    这个审计问题。
    """
    classified = classify_guard_events(events)
    by_method: dict[str, int] = {}
    for event in classified:
        label = str(event.get("attributed_by") or "unknown")
        by_method[label] = by_method.get(label, 0) + 1
    process_tree = [event for event in classified if event.get("attributed_by") == "process-tree"]
    return {
        "by_method": by_method,
        "by_method_scope": "run-level merged guard event stream (cross-step)",
        # #232 期望 3：进程树计数只保留 by_method["process-tree"] 一个字段。
        # 旧的 attributed_to_gate_tree 自己数「带 pid 的事件」（proxy-hop 也带
        # pid），与 by_method 分母不同，换机器跑就会对不上；同一件事不该有两
        # 个容易各自漂移的字段，所以直接删。
        "proxy_requests": sum(1 for event in classified if event.get("kind") == "proxy-request"),
        "domain_fallback_only": bool(classified) and not any(
            event.get("attributed_by") != "domain-fallback" for event in classified
        ),
        "attributed_processes": [
            {
                "kind": str(event.get("kind") or ""),
                "target": str(event.get("target") or ""),
                "ppid": event.get("ppid"),
                "exe": str(event.get("exe") or ""),
            }
            for event in process_tree
        ],
        "unattributable_background": by_method.get("domain-fallback", 0),
        # #232：探针尝试不判红，但必须在证据里可见，不然读报告的人分不清
        # 「没有外连」和「只有探针外连」。
        "expected_probe_attempts": sum(1 for event in classified if event.get("expected_probe")),
        "blocking": blocking_guard_events(events),
    }


def blocking_guard_events(events: list[dict]) -> list[dict]:
    # 判据在 classify_guard_events 里定，这里只筛「哪些算违规」：域名兜底
    # （归属不到发起进程）不判红，其余（进程树归属、无法归属）一律 S0。
    classified = classify_guard_events(events)
    # #232：探针走代理时会留下一条 hop（proxy-egress，目标就是门自己的 deny
    # proxy）。hop 不能整体豁免——原生 socket 自己发 CONNECT 时它是唯一带
    # 进程身份的记录（见 test_native_socket_connect_to_allowlisted_target_is_blocking）。
    # 只免「同一个 pid 同时留下了探针目标声明」的那一条：那个 pid 就是探针
    # 自己，hop 只是它走代理的副产品；同批里别的 pid 照旧判红。
    probe_pids = {
        event.get("pid")
        for event in classified
        if event.get("expected_probe") and event.get("pid")
    }
    return [
        event
        for event in classified
        if event["attributed_by"] != "domain-fallback"
        # #1194: a reviewed pytest launch is audit evidence, not egress.
        and event.get("kind") != "pytest-marked-child"
        and not event.get("expected_probe")
        and not (event.get("kind") == "proxy-egress" and event.get("pid") in probe_pids)
    ]


def summarize_guard_events(events: list[dict]) -> dict[str, int]:
    # #227 期望 3：换机器跑门时要能直接对比「这台机器的噪声有多少」，
    # 而不是去 jsonl 里数。计数按 kind 给，不把任何 kind 从证据里挑掉。
    counts: dict[str, int] = {}
    for event in events:
        counts[str(event.get("kind") or "unknown")] = counts.get(str(event.get("kind") or "unknown"), 0) + 1
    return counts


# Children whose shutdown tail the gate waits on for longer than ordinary
# subprocesses (see stop_leaked_children).
BROWSER_CHILD_TARGETS = frozenset(
    {
        "brave.exe",
        "chrome.exe",
        "chromium.exe",
        "firefox.exe",
        "msedge.exe",
    }
)

CHILD_SHUTDOWN_GRACE_SECONDS = 1.0
SLOW_CHILD_SHUTDOWN_GRACE_SECONDS = 8.0

# #226：node 测试子进程（tests/test_canvas_module_units.py 每个文件起一个
# `node --test`、test_canvas_ratio_model_alignment.py 的 `node -e`）的退出尾巴在
# 并行负载下会超过 1s（V8 卸载、stdout 冲刷）。1s 窗口内没退完就被判成
# S0 subprocess-leak，守卫接着 taskkill 一个正在正常退出的进程，而 S0 会落到
# 当时正在跑的 shard 头上（那次实测：82 条 node 子事件里 1 条超窗，该 shard
# 的 168 条测试全过，整道门被误判红）。所以 node 跟浏览器子进程同权限。
SLOW_SHUTDOWN_CHILD_TARGETS = frozenset({"node", "node.exe"})


def child_grace_seconds(target: object) -> float:
    name = str(target or "").lower()
    if name in BROWSER_CHILD_TARGETS or name in SLOW_SHUTDOWN_CHILD_TARGETS:
        return SLOW_CHILD_SHUTDOWN_GRACE_SECONDS
    return CHILD_SHUTDOWN_GRACE_SECONDS



def process_is_running(pid: int) -> bool:
    if os.name == "nt":
        import ctypes

        synchronize = 0x00100000
        wait_timeout = 0x00000102
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.OpenProcess.argtypes = (ctypes.c_uint32, ctypes.c_int, ctypes.c_uint32)
        kernel32.OpenProcess.restype = ctypes.c_void_p
        kernel32.WaitForSingleObject.argtypes = (ctypes.c_void_p, ctypes.c_uint32)
        kernel32.WaitForSingleObject.restype = ctypes.c_uint32
        kernel32.CloseHandle.argtypes = (ctypes.c_void_p,)
        handle = kernel32.OpenProcess(synchronize, False, pid)
        if not handle:
            return False
        try:
            return kernel32.WaitForSingleObject(handle, 0) == wait_timeout
        finally:
            kernel32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
    except (OSError, ProcessLookupError):
        return False
    return True


def wait_for_process_exit(
    pid: int,
    *,
    timeout: float = 1.0,
    poll_interval: float = 0.05,
) -> bool:
    deadline = time.monotonic() + max(0.0, timeout)
    while process_is_running(pid):
        now = time.monotonic()
        if now >= deadline:
            return False
        time.sleep(max(0.0, min(poll_interval, deadline - now)))
    return True


def process_matches_recorded_target(pid: int, target: str) -> bool:
    target_name = Path(str(target or "")).name.lower()
    private_identity = target_name.startswith('sha256:')
    if not target_name or target_name.startswith("pid "):
        return True

    def matches(name: str) -> bool:
        name = Path(name).name.lower()
        if private_identity:
            return target_name == 'sha256:' + hashlib.sha256(name.encode('utf-8')).hexdigest()
        return name == target_name
    if os.name == "nt":
        if getattr(sys.modules.get("sitecustomize"), "_fullpytest_fast_temp", None) is not None:
            # The nested gate needs only one child's identity, not a native tasklist launch.
            import ctypes
            from ctypes import wintypes

            kernel32 = ctypes.WinDLL("kernel32")
            open_process = kernel32.OpenProcess
            open_process.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
            open_process.restype = wintypes.HANDLE
            handle = open_process(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
            if not handle:
                return False
            close_handle = kernel32.CloseHandle
            close_handle.argtypes = (wintypes.HANDLE,)
            try:
                query_image = kernel32.QueryFullProcessImageNameW
                query_image.argtypes = (wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD))
                image = ctypes.create_unicode_buffer(32768)
                length = wintypes.DWORD(len(image))
                return bool(query_image(handle, 0, image, ctypes.byref(length))) and matches(image.value)
            finally:
                close_handle(handle)
        system_root = Path(os.environ.get("SYSTEMROOT", r"C:\Windows"))
        tasklist = system_root / "System32" / "tasklist.exe"
        try:
            result = subprocess.run(
                [str(tasklist), "/FI", f"PID eq {pid}", "/FO", "CSV", "/NH"],
                capture_output=True,
                timeout=5,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired):
            return not private_identity
        if result.returncode != 0:
            return not private_identity
        # CSV records start with a quoted image name; localized informational lines do not.
        if not result.stdout.startswith(b'"'):
            return False
        # Preserve bytes through CSV parsing, then decode only the image using the OEM code page.
        rows = list(csv.reader(line.decode('latin-1') for line in result.stdout.splitlines()))
        if not rows or len(rows[0]) < 2 or rows[0][1] != str(pid):
            return False
        try:
            name = rows[0][0].encode('latin-1').decode('oem')
        except UnicodeDecodeError:
            return False
        return matches(name)
    proc_executable = Path(f"/proc/{pid}/exe")
    try:
        current_name = proc_executable.resolve(strict=True).name.lower()
    except OSError:
        return not private_identity and not Path("/proc").is_dir()
    return matches(current_name)


def stop_process_id(pid: int) -> None:
    """把已经判定为泄漏的 pid 连同它的树端掉。

    Windows 走 :func:`kill_process_tree`（同一个 ``taskkill /T /F``，两边不各写一份）；
    POSIX 先 TERM 等 2s，还活着再 KILL。
    """
    if os.name == "nt":
        kill_process_tree(pid, grace=0.0)
        return
    try:
        os.kill(pid, signal.SIGTERM)
    except (OSError, ProcessLookupError):
        return
    deadline = time.monotonic() + 2
    while process_is_running(pid) and time.monotonic() < deadline:
        time.sleep(0.02)
    if process_is_running(pid):
        try:
            os.kill(pid, signal.SIGKILL)
        except (OSError, ProcessLookupError):
            pass


def stop_leaked_children(events: list[dict], guard_events_file: Path) -> None:
    for event in events:
        try:
            pid = int(event.get("pid"))
        except (TypeError, ValueError):
            continue
        target = str(event.get("target") or f"pid {pid}")
        # Windows browsers can take several seconds to finish shutting down
        # after their harness already terminated them; give them a longer
        # grace so a natural shutdown tail is not misreported as a leak.
        # 口径同一个函数：浏览器与 node 测试子进程给长宽限，其余 1s（#226）。
        grace = child_grace_seconds(target)
        if target.startswith('sha256:'):
            slow_names = BROWSER_CHILD_TARGETS | {'node', 'node.exe'}
            if any(target == 'sha256:' + hashlib.sha256(name.encode('utf-8')).hexdigest() for name in slow_names):
                grace = SLOW_CHILD_SHUTDOWN_GRACE_SECONDS
        if pid <= 0 or wait_for_process_exit(pid, timeout=grace):
            continue
        if not process_matches_recorded_target(pid, target):
            continue
        stop_process_id(pid)
        append_event(guard_events_file, "subprocess-leak", '<redacted>' if target.startswith('sha256:') else target)


def stop_process_tree(process: subprocess.Popen) -> None:
    """结束一个步骤子进程连同它的全部后代（node / chrome 也算）。

    实现跟 ``tools/process_tree.py`` 里共用：那里还管作业对象兜底（门被 Ctrl+C / 崩掉时
    OS 直接杀整棵树），两边不能各写一份。
    """
    kill_process_tree(process, grace=2.0)


def unittest_summary(command: list[str], stdout: str, stderr: str) -> dict | None:
    if "unittest" not in command or "-m" not in command:
        return None
    output = f"{stdout}\n{stderr}"

    def count(label: str) -> int:
        match = re.search(rf"{re.escape(label)}=(\d+)", output)
        return int(match.group(1)) if match else 0

    return {
        "skipped": count("skipped"),
        "expected_failures": count("expected failures"),
        "unexpected_successes": count("unexpected successes"),
    }


def output_reports_skip(stdout: str, stderr: str) -> bool:
    output = f"{stdout}\n{stderr}"
    return bool(
        re.search(r"(?im)^\s*skip(?:ped)?(?:\b|:)", output)
        or re.search(r'"(?:skip|skipped)"\s*:\s*true', output, re.IGNORECASE)
    )


_PROCESS_JOB: ProcessJob | None = None


def process_job() -> ProcessJob:
    """本轮门共用的 Job Object（懒建）。

    子进程挂进作业之后，它自己生的 node/chrome 也自动在作业里。门无论怎么结束
    （跑完、超时、Ctrl+C、崩了），OS 关最后一个句柄时把整棵树端掉——这条不要求
    「记得去 cleanup」。挂不上时（受限环境）会自动退到主动杀树，并在报告里说出来。
    """
    global _PROCESS_JOB
    if _PROCESS_JOB is None:
        _PROCESS_JOB = ProcessJob("firefly-quality-gate")
    return _PROCESS_JOB


def reap_leftover_runs(run_marker: str) -> dict:
    """开跑前扫掉上一轮没收尾的孤儿进程（#361）。

    Job Object 只能保证「本轮」不漏；上一轮门被 Ctrl+C、被杀、崩在中间留下的
    node --check / .mjs / headless chrome 没人管——2026-11-14 清出 26 个这种进程。
    只杀三个条件都满足的：命令行带临时目录前缀、父进程已经不在了、跑了超过 30 分钟。
    用户的真实应用（不带前缀）、当下另一个在跑的门（父进程还在）、本轮自己的子进程
    （``run_marker`` 排除）都不会误伤。
    """
    snapshot = gate_leftover_processes()
    if not snapshot:
        return {"scanned": 0, "reaped": [], "note": "进程快照不可用（非 Windows 或 CIM 失败）"}
    pids = select_reapable_orphans(snapshot, now=time.time(), keep=run_marker)
    for pid in pids:
        stop_process_id(pid)
    return {"scanned": len(snapshot), "reaped": pids}


# 正在跑的步骤子进程登记表：门被 Ctrl+C、被 SIGTERM、或从 except 路径退出时，
# 也要把它们的进程树端掉（#361）。Job Object 在受限环境里挂不上（GetLastError=5），
# 这时只剩这条路径能兜住「门死了、步骤还活着」。
_ACTIVE_STEP_PROCESSES: set[subprocess.Popen] = set()
_ACTIVE_STEP_LOCK = threading.Lock()


# 进模块就要把钩子装好（测试要能断言这一点）。
EXIT_HOOKS_INSTALLED = False

# 重入护栏：Ctrl+C 按两下、或 atexit 与信号钩子同时触发，只杀一轮。
# 没护栏时每次都会把杀树流程（带 grace 等待）重跑一遗，退出能拖 N×2s。
_TERMINATING_STEPS = False
_TERMINATING_LOCK = threading.Lock()


def terminate_active_step_processes() -> None:
    global _TERMINATING_STEPS
    with _ACTIVE_STEP_LOCK:  # 边遍历边被 run_step 改集合会 RuntimeError，也会漏杀
        processes = list(_ACTIVE_STEP_PROCESSES)
    with _TERMINATING_LOCK:
        if _TERMINATING_STEPS:
            return
        _TERMINATING_STEPS = True
    for process in processes:
        kill_process_tree(process, grace=2.0)


def _uninstall_signal_hooks() -> None:
    """杀过一轮后把信号恢复默认：第二下 Ctrl+C 应该直接死，不要在杀树里绕圈。"""
    default = getattr(signal, "SIG_DFL", None)
    if default is None:
        return
    for name in ("SIGINT", "SIGTERM", "SIGBREAK"):
        sig = getattr(signal, name, None)
        if sig is None:
            continue
        try:
            signal.signal(sig, default)
        except (ValueError, OSError, RuntimeError):
            pass


def _install_exit_hooks() -> None:
    global EXIT_HOOKS_INSTALLED
    atexit.register(terminate_active_step_processes)

    def _on_signal(signum, _frame):
        terminate_active_step_processes()
        _uninstall_signal_hooks()
        # 杀完树后按惯例退出码走人：130 = 128 + SIGINT。
        raise SystemExit(130 if signum == getattr(signal, "SIGINT", 2) else 143)

    for name in ("SIGINT", "SIGTERM", "SIGBREAK"):
        sig = getattr(signal, name, None)
        if sig is None:
            continue
        try:
            signal.signal(sig, _on_signal)
        except (ValueError, OSError, RuntimeError):
            # 非主线程（并行组里的线程池调用方）装不上信号：没关系，atexit 还在。
            pass

    EXIT_HOOKS_INSTALLED = True


_install_exit_hooks()


def project_contract_sources(command: list[str], root: Path) -> tuple[set[str], dict[str, int]]:
    """Snapshot allowlisted test identities and source paths before running the child."""
    ids: set[str] = set()
    files: dict[str, int] = {}
    for target in command:
        match = re.match(r"^(tests\.test_[A-Za-z0-9_]+)(?:\.|$)", target)
        if not match:
            continue
        module = match.group(1)
        relative = module.replace('.', '/') + '.py'
        path = root / relative
        try:
            source = path.read_text(encoding='utf-8')
            tree = ast.parse(source)
        except (OSError, ValueError, SyntaxError):
            continue
        files[relative] = len(source.splitlines())
        for cls in tree.body:
            if isinstance(cls, ast.ClassDef):
                for method in cls.body:
                    if isinstance(method, (ast.FunctionDef, ast.AsyncFunctionDef)) and method.name.startswith('test'):
                        ids.add(f'{module}.{cls.name}.{method.name}')
    # Only fixed, product-owned paths can be disclosed, never arbitrary runtime names.
    for relative in ('firefly_json_io.py', 'firefly_projects.py'):
        try:
            files[relative] = len((root / relative).read_text(encoding='utf-8').splitlines())
        except (OSError, UnicodeError):
            pass
    return ids, files


def project_contract_diagnostics(stdout: str, stderr: str, root: Path,
                                 ids: set[str], files: dict[str, int], status: str) -> dict:
    """Extract only allowlisted identities; all other child text is discarded."""
    exceptions = {'AssertionError', 'OSError', 'PermissionError', 'FileNotFoundError',
                  'FileExistsError', 'TimeoutError', 'RuntimeError', 'ValueError',
                  'TypeError', 'KeyError', 'IndexError', 'AttributeError',
                  'ImportError', 'ModuleNotFoundError', 'NotImplementedError'}
    output = stdout + '\n' + stderr
    def safe_path(value: str) -> str:
        try:
            relative = Path(value).resolve().relative_to(root.resolve()).as_posix()
        except (OSError, ValueError, RuntimeError):
            return '<redacted>'
        return relative if relative in files else '<redacted>'

    failures: list[dict] = []
    current = None
    unparsed_header = False
    for line in output.splitlines():
        # Subtest parameter values are deliberately discarded, never persisted.
        header = re.fullmatch(r'(?:ERROR|FAIL): [A-Za-z_][A-Za-z0-9_]* \(([A-Za-z0-9_.]+)\)(?: \(.*\))?', line)
        if header:
            identity = header.group(1)
            current = {'test_id': identity if identity in ids else '<redacted>', 'frames': []}
            failures.append(current)
            continue
        if line.startswith(('ERROR: ', 'FAIL: ')):
            unparsed_header = True
            current = None
            continue
        if current is None:
            continue
        frame = re.fullmatch(r'  File "([^"\r\n]+)", line ([0-9]{1,9}), in .*', line)
        if frame:
            relative = safe_path(frame.group(1))
            item = {'file': relative}
            line_number = int(frame.group(2))
            if relative in files and 1 <= line_number <= files[relative]:
                item['line'] = line_number
            current['frames'].append(item)
            continue
        exception = re.match(r'^([A-Za-z][A-Za-z0-9_.]*)(?::|$)', line)
        if exception:
            # Later exceptions supersede earlier ones in chained tracebacks.
            current.pop('exception_type', None)
            current.pop('winerror', None)
            current.pop('paths', None)
            if exception.group(1) not in exceptions:
                continue
            current['exception_type'] = exception.group(1)
            code = re.match(r'^[A-Za-z][A-Za-z0-9_]*: \[WinError ([0-9]{1,6})\]', line)
            if code:
                current['winerror'] = int(code.group(1))
                # OSError renders filenames as quoted operands after the message.
                # The operands are never copied without passing the source allowlist.
                paths = re.findall(r"(?:^|: | -> )'([^'\r\n]+)'(?= -> |$)", line)
                if paths:
                    current['paths'] = [safe_path(path) for path in paths]
    # Summary counts are the coverage contract: unknown identities/exceptions,
    # unsupported fixtures/import errors, or missing sections cannot be complete.
    summary = re.search(r'(?m)^(OK(?: \([^\n]*\))?|FAILED \(([^\n]*)\))$', output)
    expected = 0
    if summary and summary.group(2):
        expected = sum(int(n) for n in re.findall(r'(?:failures|errors)=(\d+)', summary.group(2)))
    complete = (status in ('passed', 'failed') and summary is not None and
                (summary.group(1).startswith('OK') == (status == 'passed')) and
                not (summary.group(2) and 'unexpected successes=' in summary.group(2)) and
                bool(re.search(r'(?m)^Ran [0-9]+ tests? in [0-9.]+s$', output)) and
                not unparsed_header and len(failures) == expected and
                all(item['test_id'] != '<redacted>' and 'exception_type' in item for item in failures))
    return {'completeness': 'complete' if complete else 'incomplete', 'failures': failures}


def is_private_test_step(name: str, command: list[str]) -> bool:
    """Protect project suites and shards that may run nested gates."""
    # Any unit shard can run a nested gate whose terminal output contains
    # private test output; the outer gate must not persist that output either.
    return name == 'project-contract' or name.startswith('unit-contract-')


def _spawn_step(
    command: list[str], repo_root: Path, environment: dict[str, str]
) -> subprocess.Popen:
    creationflags = subprocess.CREATE_NEW_PROCESS_GROUP if os.name == "nt" else 0
    site = sys.modules.get("sitecustomize")
    nested_fast = getattr(site, "_fullpytest_fast_temp", None) is not None
    # The controller stays guarded; only a dispatched step uses the freshly generated fast guard.
    with site._fullpytest_fast_step(command, repo_root, environment) if nested_fast else nullcontext():
        return process_job().spawn(
            command,
            cwd=repo_root,
            env=environment,
            text=True,
            encoding="utf-8",
            errors="replace",
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            creationflags=creationflags,
            start_new_session=os.name != "nt",
        )


def _step_output_text(output: str | bytes, *, partial: bool) -> str:
    if isinstance(output, str):
        return output
    text = output.decode("utf-8", errors="replace")
    # Match Popen text mode for communicate(), but preserve the newline bytes
    # decoded from TimeoutExpired in the private fallback.
    return text if partial else text.replace("\r\n", "\n").replace("\r", "\n")


def classify_step_output(
    command: list[str],
    stdout: str,
    stderr: str,
    returncode: int | None,
    *,
    timed_out: bool = False,
) -> tuple[str, int | None, bool, dict | None]:
    """Return status, exit code, skip marker, and unittest counts for a launched step."""
    summary = unittest_summary(command, stdout, stderr)
    reported_skip = output_reports_skip(stdout, stderr)
    if timed_out:
        return "timed-out", 124, reported_skip, summary
    if returncode != 0:
        return "failed", returncode, reported_skip, summary
    if reported_skip or (summary and any(summary.values())):
        return "failed", 1, reported_skip, summary
    return "passed", 0, reported_skip, summary


def run_step(
    name: str,
    command: list[str],
    repo_root: Path,
    environment: dict[str, str],
    timeout: float,
    sensitive_values: list[str],
) -> dict:
    started_at = utc_now()
    started = time.monotonic()
    project_contract = is_private_test_step(name, command)
    ids, files = project_contract_sources(command, repo_root) if project_contract else (set(), {})
    if project_contract:
        environment = {**environment, 'FIREFLY_QUALITY_GATE_PRIVATE_TEST_EVENTS': '1'}
    try:
        process = _spawn_step(command, repo_root, environment)
    except OSError as error:
        if project_contract:
            print(str(error), file=sys.stderr)
        return {
            "name": name,
            "command": command,
            "command_text": command_text(command),
            "started_at": started_at,
            "duration_seconds": round(time.monotonic() - started, 3),
            "status": "precondition-failed",
            "exit_code": None,
            "stdout_tail": "",
            "stderr_tail": "" if project_contract else redact_text(str(error), sensitive_values),
            **({'failure_diagnostics': {'completeness': 'incomplete', 'failures': []}} if project_contract else {}),
        }
    partial_output = False
    timed_out = False
    returncode = None
    try:
        # 门自己被打断（Ctrl+C / SIGTERM）时也要能查到这一棵子树。
        with _ACTIVE_STEP_LOCK:
            _ACTIVE_STEP_PROCESSES.add(process)
        stdout, stderr = process.communicate(timeout=max(timeout, 0.01))
        returncode = process.returncode
    except subprocess.TimeoutExpired as first_timeout:
        timed_out = True
        stop_process_tree(process)
        try:
            stdout, stderr = process.communicate(timeout=5)
        except subprocess.TimeoutExpired as error:
            process.kill()
            for stream in (process.stdout, process.stderr):
                if stream is not None:
                    stream.close()
            if project_contract:
                # TimeoutExpired may carry the only available partial output.
                stdout = error.stdout or first_timeout.stdout or ""
                stderr = error.stderr or first_timeout.stderr or ""
                partial_output = True
            else:
                stdout, stderr = "", "process output did not close after timeout"
    finally:
        with _ACTIVE_STEP_LOCK:
            _ACTIVE_STEP_PROCESSES.discard(process)
    stdout = _step_output_text(stdout, partial=partial_output)
    stderr = _step_output_text(stderr, partial=partial_output)
    if project_contract:
        # Full child output is deliberately terminal-only, not a report tail or file.
        sys.stdout.write(stdout)
        sys.stdout.flush()
        sys.stderr.write(stderr)
        sys.stderr.flush()
    status, exit_code, reported_skip, summary = classify_step_output(
        command, stdout, stderr, returncode, timed_out=timed_out
    )
    result = {
        "name": name,
        "command": command,
        "command_text": command_text(command),
        "started_at": started_at,
        "duration_seconds": round(time.monotonic() - started, 3),
        "status": status,
        "exit_code": exit_code,
        # Private steps never persist stream content, including on success.
        "stdout_tail": "" if project_contract else redact_text(stdout[-4000:], sensitive_values),
        "stderr_tail": "" if project_contract else redact_text(stderr[-4000:], sensitive_values),
        "reported_skip": reported_skip,
    }
    if project_contract:
        result['failure_diagnostics'] = project_contract_diagnostics(stdout, stderr, repo_root, ids, files, status)
    if summary is not None:
        result["unittest"] = summary
    return result


def write_report(evidence_dir: Path, report: dict) -> None:
    evidence_dir.mkdir(parents=True, exist_ok=True)
    target = evidence_dir / "report.json"
    temporary = evidence_dir / ".report.json.tmp"
    temporary.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(temporary, target)


def default_evidence_dir(mode: str) -> Path:
    stamp = dt.datetime.now().strftime("%Y%m%d-%H%M%S")
    return Path(tempfile.gettempdir()) / "firefly-quality-gate" / f"{stamp}-{mode}-{os.getpid()}"


def effective_budget(declared_budget: int) -> float:
    if os.environ.get("FIREFLY_TEST_MODE") != "1":
        return float(declared_budget)
    raw_value = os.environ.get("FIREFLY_QUALITY_GATE_TEST_BUDGET_SECONDS", "").strip()
    if not raw_value:
        return float(declared_budget)
    try:
        return max(0.1, min(float(raw_value), float(declared_budget)))
    except ValueError:
        return float(declared_budget)


def _finalize_step(
    step: dict,
    guard_events: list[dict],
    retry_events: list[dict],
    child_events: list[dict],
    *,
    parallel: bool = False,
) -> bool:
    """Return whether the step failed independently of guard and retry evidence."""
    step_failed = step["status"] == "failed"
    step["guard_events"] = classify_guard_events(guard_events)
    step["retry_events"] = retry_events
    step["child_events"] = child_events
    if parallel:
        step["parallel_group"] = True
    if (blocking_guard_events(guard_events) or retry_events) and step["status"] == "passed":
        step["status"] = "failed"
        step["exit_code"] = 1
    return step_failed


def execution_groups(names: tuple[str, ...], *, fast: bool = False) -> list[tuple[str, list[str]]]:
    """Group adjacent isolated steps while keeping all others sequential."""
    fast_group_ids = {
        name: index for index, members in enumerate(FAST_PARALLEL_GROUPS) for name in members
    } if fast else {}
    groups: list[tuple[str, list[str]]] = []
    previous_group = None
    for name in names:
        group = fast_group_ids.get(name)
        if group is None:
            groups.append(("sequential", [name]))
        elif group == previous_group:
            groups[-1][1].append(name)
        else:
            groups.append(("parallel", [name]))
        previous_group = group
    return groups


# Issue #39 severity policy.  Frequencies F4/F3/F2/F1/FU are recorded per
# finding (default FU with the observation count) and never modify severity.
SEVERITY_POLICY = {
    "S0": {"blocks": ["fast"], "source": "isolated environment guard violations"},
    "S1": {"blocks": ["fast"], "source": "evidence retries"},
    "S2": {"blocks": ["fast"], "source": "failed fast steps"},
    "S3": {
        "blocks": [],
        "source": "recorded observations (browser background networking, host tool control plane)",
    },
}

RETRY_POLICY = {
    "allowed_evidence_retries": 0,
    "first_failure_preserved": True,
    "policy": (
        "any retry evidence fails its owning step and the gate never converts a "
        "failure into success (stricter than the one-retry allowance)"
    ),
}


def build_severity_findings(
    steps: list[dict],
    guard_events: list[dict],
    retry_events: list[dict],
    *,
    shared_proxy_events: list[dict] | None = None,
) -> list[dict]:
    """Classify everything the run observed into S0/S1/S2/S3 findings.  Findings
    never change an exit code that honest step execution already produced; they
    make the auditable severity record explicit."""
    findings: list[dict] = []
    def event_key(event: dict) -> tuple:
        # Two steps may record the same target from different processes.
        return (str(event.get("kind") or ""), str(event.get("target") or ""), event.get("pid"))

    attributed_steps = {
        event_key(event): step.get("name")
        for step in steps
        for event in step.get("guard_events") or []
    }
    shared_proxy_events = shared_proxy_events or []
    blocking_ids = {event_key(event) for event in blocking_guard_events(guard_events + shared_proxy_events)}
    events_with_step = [(event, attributed_steps.get(event_key(event), "unattributed")) for event in guard_events]
    # A shared denial may match a step's redacted record without having the same owner (#497).
    events_with_step.extend((event, "unattributed") for event in shared_proxy_events)
    for event, step_name in events_with_step:
        if event_key(event) in blocking_ids:
            findings.append(
                {
                    "severity": "S0",
                    "source": "guard",
                    "step": step_name,
                    "frequency": "FU",
                    "observations": 1,
                    "message": (
                        "isolated environment guard violation: "
                        f"{event.get('kind')} {event.get('target') or ''}".strip()
                        + (
                            " (attributed to the gate process tree)"
                            if event.get("attributed_by") == "process-tree"
                            else ""
                        )
                    ),
                }
            )
        else:
            findings.append(
                {
                    "severity": "S3",
                    "source": "guard-background",
                    "frequency": "FU",
                    "observations": 1,
                    "message": (
                        "recorded host tool control-plane observation"
                        if event.get("kind") == "host-tool-network"
                        else (
                            "recorded gate-tree egress attribution"
                            if event.get("kind") in {"proxy-egress", "proxy-request"}
                            else "recorded browser background networking observation"
                        )
                    ),
                }
            )
    for event in retry_events:
        findings.append(
            {
                "severity": "S1",
                "source": "retry",
                "frequency": "FU",
                "observations": 1,
                "message": "evidence retry recorded; retries never convert failures into success",
            }
        )
    for step in steps:
        status = step.get("status")
        if status == "passed":
            continue
        findings.append(
            {
                "severity": "S2",
                "source": "step",
                "step": step.get("name"),
                "status": status,
                "frequency": "FU",
                "observations": 1,
                "message": step.get("stderr_tail") or f"step {step.get('name')} {status}",
            }
        )
    return findings


def final_failure_verdict(
    steps: list[dict],
    final_exit_code: int,
    guard_events: list[dict],
    retry_events: list[dict],
    *,
    changed_during_run: bool,
) -> tuple[int, dict | None]:
    """Keep the first failed step ahead of any run-level failure."""
    first_failure = next((step for step in steps if step["status"] != "passed"), None)
    if final_exit_code == 0 and (blocking_guard_events(guard_events) or retry_events):
        final_exit_code = 1
        if first_failure is None:
            first_failure = {
                "name": "boundary-events",
                "status": "failed",
                "exit_code": 1,
                "message": "blocking guard or retry evidence without a failing step",
            }
    if changed_during_run:
        if final_exit_code == 0:
            final_exit_code = 1
        if first_failure is None:
            first_failure = {
                "name": "worktree-preservation",
                "status": "failed",
                "exit_code": 1,
                "message": "worktree contents changed while the quality gate was running",
            }
    return final_exit_code, first_failure


def _mode_budget_failure(
    final_exit_code: int, elapsed: float, run_budget: float, *, writing_evidence: bool = False
) -> dict | None:
    if elapsed > run_budget and final_exit_code == 0:
        return {
            "name": "mode-budget",
            "status": "timed-out",
            "exit_code": 124,
            "message": (
                "mode budget was exceeded while writing quality gate evidence"
                if writing_evidence
                else "mode budget was exceeded during quality gate finalization"
            ),
        }
    return None


def _report_termination(
    configured_steps: tuple[str, ...],
    steps: list[dict],
    failed_steps: list[str],
    budget_prevented: dict[str, str],
    *,
    mode_budget_exceeded: bool,
    mode_budget_only: bool,
    s0_boundary_failure: bool,
    retry_detected: bool,
    worktree_changed: bool,
) -> dict:
    statuses = {step["name"]: step["status"] for step in steps}
    precondition_failures = [name for name, status in statuses.items() if status == "precondition-failed"]
    omission = (
        "omitted-after-workspace-precondition" if "execution-workspace" in precondition_failures
        else "omitted-after-budget-break"
    )
    incomplete_steps = []
    for name in configured_steps:
        status = statuses.get(name)
        if status is None:
            reason = omission
        elif status == "timed-out":
            reason = budget_prevented.get(name, "in-flight-timeout")
        elif status == "precondition-failed":
            reason = "precondition-failed"
        else:
            continue
        incomplete_steps.append({"name": name, "reason": reason})
    all_passed = all(statuses.get(name) == "passed" for name in configured_steps)
    # A timeout can leave work unfinished without proving that the work failed.
    no_failures = not any((
        failed_steps, precondition_failures, s0_boundary_failure, retry_detected,
        worktree_changed,
    ))
    return {
        "all_configured_steps_passed": all_passed,
        "no_real_or_boundary_failures": no_failures,
        "mode_budget_exceeded": mode_budget_exceeded,
        "mode_budget_only": mode_budget_only and all_passed and no_failures,
        "incomplete_steps": incomplete_steps,
        "failed_steps": failed_steps,
        "precondition_failures": precondition_failures,
        "s0_boundary_failure": s0_boundary_failure,
        "retry_detected": retry_detected,
        "worktree_changed": worktree_changed,
    }


def verdict_reasons(
    mode: str,
    final_exit_code: int,
    blocking_events: list[dict] | None = None,
) -> list[str]:
    reasons = [
        "fully offline dry run; no real provider traffic is possible inside the isolated envelope",
        "S0/S1/S2 block; S3 is recorded only",
        "evidence retry policy: zero retries allowed, first failure always preserved",
        f"budget {MODE_BUDGETS[mode]}s ({mode} mode)",
    ]
    if final_exit_code != 0:
        reasons.append(f"gate failed with exit code {final_exit_code}")
    # Issue #174: a blocking boundary event must name the step that produced it,
    # otherwise the report blames whichever step happened to share the group.
    for event in blocking_events or []:
        reasons.append(
            "S0 boundary violation "
            f"{event.get('kind')} {event.get('target') or ''}".strip()
            + f" attributed to step {event.get('step') or 'unattributed'}"
        )
    return reasons


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    repo_root = args.repo_root.resolve()
    evidence_dir = (args.evidence_dir or default_evidence_dir(args.mode)).resolve()
    if evidence_dir.is_relative_to(repo_root):
        print(
            "quality gate evidence directory must be outside the repository: "
            f"{evidence_dir}",
            file=sys.stderr,
        )
        return 2
    evidence_dir.mkdir(parents=True, exist_ok=True)
    budget = MODE_BUDGETS[args.mode]
    run_budget = effective_budget(budget)
    started_at = utc_now()
    started = time.monotonic()
    before = git_state(repo_root)
    configured_steps = MODE_STEPS[args.mode]
    steps = []
    failed_steps: list[str] = []
    budget_prevented: dict[str, str] = {}
    final_exit_code = 0
    sensitive_values = sensitive_environment_values()
    guard_events = []
    retry_events = []
    child_events = []
    workspace_info = {"isolated": True, "copied_files": 0}
    findings: list[dict] = []
    unattributed_blocking_events: list[dict] = []
    blocking_event_attribution: list[dict] = []

    # ``ignore_cleanup_errors``：刚杀掉的步骤进程可能还钉着 workspace 目录几百毫秒，
    # 删不掉不能让整个门炸掉（#361）。
    nested_temp = getattr(sys.modules.get("sitecustomize"), "_fullpytest_fast_temp", None)
    with tempfile.TemporaryDirectory(
        prefix="firefly-quality-gate-run-", dir=nested_temp, ignore_cleanup_errors=True
    ) as temporary:
        run_root = Path(temporary)
        workspace_root = run_root / "workspace"
        # #361: Direct mode reaps prior owned stragglers and starts its job with the first child.
        # A nested fixture owns this job, not the host's previous runs.
        process_lifecycle = (
            {"scanned": 0, "reaped": [], "note": "nested fast does not sweep unrelated host processes"}
            if nested_temp is not None else dict(reap_leftover_runs(run_root.name))
        )
        try:
            workspace_info["copied_files"] = create_execution_workspace(repo_root, workspace_root)
        except RuntimeError as error:
            steps.append(
                {
                    "name": "execution-workspace",
                    "command": [],
                    "command_text": "",
                    "started_at": utc_now(),
                    "duration_seconds": round(time.monotonic() - started, 3),
                    "status": "precondition-failed",
                    "exit_code": None,
                    "stdout_tail": "",
                    "stderr_tail": redact_text(str(error), sensitive_values),
                    "guard_events": [],
                }
            )
            final_exit_code = 2
        else:
            guard_events_file = run_root / "guard-events.jsonl"
            # The proxy cannot identify callers. A step's time window is not evidence of ownership (#497).
            proxy_events_file = run_root / "shared-proxy-events.jsonl"
            with BrowserDenyProxy(proxy_events_file) as browser_proxy:
                environment = isolated_environment(
                    run_root,
                    workspace_root,
                    browser_proxy.url,
                )
                retry_events_file = Path(environment["FIREFLY_QUALITY_GATE_RETRY_EVENTS"])
                child_events_file = Path(environment["FIREFLY_QUALITY_GATE_CHILD_EVENTS"])
                parallel_workers = max(
                    1,
                    int(os.environ.get("FIREFLY_QUALITY_GATE_PARALLEL_WORKERS", "8")),
                )

                for group_kind, group_names in execution_groups(configured_steps, fast=True):
                    remaining = run_budget - (time.monotonic() - started)
                    if remaining <= 0:
                        for name in group_names:
                            budget_prevented[name] = "budget-before-group"
                            command = STEP_DEFINITIONS[name](sys.executable)
                            steps.append(
                                {
                                    "name": name,
                                    "command": command,
                                    "command_text": command_text(command),
                                    "started_at": utc_now(),
                                    "duration_seconds": 0,
                                    "status": "timed-out",
                                    "exit_code": 124,
                                    "stdout_tail": "",
                                    "stderr_tail": "mode budget exhausted before step started",
                                    **({'failure_diagnostics': {'completeness': 'incomplete', 'failures': []}} if is_private_test_step(name, command) else {}),
                                    "guard_events": [],
                                    "retry_events": [],
                                }
                            )
                        final_exit_code = 124
                        break
                    if group_kind == "sequential":
                        name = group_names[0]
                        command = STEP_DEFINITIONS[name](sys.executable)
                        previous_guard_count = len(
                            read_guard_events(guard_events_file, sensitive_values)
                        )
                        previous_retry_count = len(
                            read_retry_events(retry_events_file, sensitive_values)
                        )
                        previous_child_count = len(
                            read_child_events(child_events_file, sensitive_values)
                        )
                        step = run_step(
                            name,
                            command,
                            workspace_root,
                            environment,
                            remaining,
                            sensitive_values,
                        )
                        step_child_events = read_child_events(
                            child_events_file,
                            sensitive_values,
                        )[previous_child_count:]
                        stop_leaked_children(step_child_events, guard_events_file)
                        step_guard_events = read_guard_events(
                            guard_events_file,
                            sensitive_values,
                        )[previous_guard_count:]
                        step_retry_events = read_retry_events(
                            retry_events_file,
                            sensitive_values,
                        )[previous_retry_count:]
                        if _finalize_step(
                            step, step_guard_events, step_retry_events, step_child_events,
                        ):
                            failed_steps.append(name)
                        steps.append(step)
                        # #370：预算允许时保留后续步骤的证据，不只报告首败。
                        final_exit_code = merge_gate_exit_code(final_exit_code, step_exit_code(step))
                        continue
                    # Queued work must share the same deadline, not get a fresh budget.
                    # #174: separate sinks keep each violation with its owning step;
                    # merging them later keeps the run-level audit trail complete.
                    previous_guard_count = len(
                        read_guard_events(guard_events_file, sensitive_values)
                    )
                    commands = {name: STEP_DEFINITIONS[name](sys.executable) for name in group_names}
                    step_sinks = {
                        name: step_event_sinks(guard_events_file.parent, name)
                        for name in group_names
                    }

                    def run_group_step(name: str) -> tuple[dict, str | None]:
                        step_remaining = run_budget - (time.monotonic() - started)
                        if step_remaining <= 0:
                            return {
                                "name": name,
                                "command": commands[name],
                                "command_text": command_text(commands[name]),
                                "started_at": utc_now(),
                                "duration_seconds": 0,
                                "status": "timed-out",
                                "exit_code": 124,
                                "stdout_tail": "",
                                "stderr_tail": "mode budget exhausted before parallel worker started",
                                **({'failure_diagnostics': {'completeness': 'incomplete', 'failures': []}} if is_private_test_step(name, commands[name]) else {}),
                            }, "budget-before-worker"
                        step_environment = dict(environment)
                        if name in FAST_APP_STEPS:
                            # App steps must not share settings, project files or temporary state.
                            step_environment.update(writable_runtime_roots(run_root / "steps" / name))
                        sinks = step_sinks[name]
                        step_environment["FIREFLY_QUALITY_GATE_GUARD_EVENTS"] = str(sinks["guard"])
                        step_environment["FIREFLY_QUALITY_GATE_RETRY_EVENTS"] = str(sinks["retry"])
                        step_environment["FIREFLY_QUALITY_GATE_CHILD_EVENTS"] = str(sinks["child"])
                        return run_step(
                            name,
                            commands[name],
                            workspace_root,
                            step_environment,
                            step_remaining,
                            sensitive_values,
                        ), None

                    def collect_group_step(name, future) -> tuple[dict, str | None]:
                        try:
                            return future.result()
                        except Exception as error:  # noqa: BLE001 — never lose a group member
                            return {
                                "name": name,
                                "command": commands[name],
                                "command_text": command_text(commands[name]),
                                "started_at": utc_now(),
                                "duration_seconds": 0,
                                "status": "precondition-failed",
                                "exit_code": None,
                                "stdout_tail": "",
                                "stderr_tail": '' if is_private_test_step(name, commands[name]) else redact_text(str(error), sensitive_values),
                                **({'failure_diagnostics': {'completeness': 'incomplete', 'failures': []}} if is_private_test_step(name, commands[name]) else {}),
                            }, None

                    with ThreadPoolExecutor(max_workers=parallel_workers) as pool:
                        futures = {
                            name: pool.submit(run_group_step, name)
                            for name in group_names
                        }
                        group_steps = {
                            name: collect_group_step(name, future)
                            for name, future in futures.items()
                        }
                    # Delayed writes to the main step log have no known owner in this group.
                    unattributed_blocking_events.extend(
                        blocking_guard_events(
                            read_guard_events(guard_events_file, sensitive_values)[
                                previous_guard_count:
                            ]
                        )
                    )
                    for name in group_names:
                        step, prevention_reason = group_steps[name]
                        if prevention_reason is not None:
                            budget_prevented[name] = prevention_reason
                        sinks = step_sinks[name]
                        step_child_events = read_child_events(sinks["child"], sensitive_values)
                        stop_leaked_children(step_child_events, sinks["guard"])
                        step_guard_events = read_guard_events(sinks["guard"], sensitive_values)
                        step_retry_events = read_retry_events(sinks["retry"], sensitive_values)
                        merge_event_lines(sinks["guard"], guard_events_file)
                        merge_event_lines(sinks["child"], child_events_file)
                        merge_event_lines(sinks["retry"], retry_events_file)
                        if _finalize_step(
                            step, step_guard_events, step_retry_events, step_child_events,
                            parallel=True,
                        ):
                            failed_steps.append(name)
                        steps.append(step)
                        final_exit_code = merge_gate_exit_code(final_exit_code, step_exit_code(step))

            step_guard_stream = classify_guard_events(read_guard_events(guard_events_file, sensitive_values))
            shared_proxy_stream = classify_guard_events(read_guard_events(proxy_events_file, sensitive_values))
            guard_events = step_guard_stream + shared_proxy_stream
            retry_events = read_retry_events(retry_events_file, sensitive_values)
            child_events = read_child_events(child_events_file, sensitive_values)
            findings = build_severity_findings(
                steps, step_guard_stream, retry_events, shared_proxy_events=shared_proxy_stream,
            )
            blocking_event_attribution = (
                attribute_blocking_guard_events(steps)
                + blocking_guard_attribution(unattributed_blocking_events, None)
                + blocking_guard_attribution(shared_proxy_stream, None)
            )

    after = git_state(repo_root)
    changed_during_run = before != after
    final_exit_code, first_failure = final_failure_verdict(
        steps, final_exit_code, guard_events, retry_events,
        changed_during_run=changed_during_run,
    )
    elapsed = time.monotonic() - started
    budget_failure = _mode_budget_failure(final_exit_code, elapsed, run_budget)
    if budget_failure is not None:
        final_exit_code = budget_failure["exit_code"]
        first_failure = budget_failure
    # #361：删不掉的临时目录是进程泄漏线索，但也可能只是退出竞态，不改变 verdict。
    workspace_leftovers = remove_execution_workspace(run_root)
    report = {
        "schema_version": 1,
        "mode": args.mode,
        "budget_seconds": budget,
        "effective_budget_seconds": run_budget,
        "started_at": started_at,
        "ended_at": utc_now(),
        "duration_seconds": round(time.monotonic() - started, 3),
        "verdict": "passed" if final_exit_code == 0 else "failed",
        "final_exit_code": final_exit_code,
        "evidence_dir": str(evidence_dir),
        # #361：受限环境可能无法挂进作业；报告需区分作业保护和主动杀树兜底。
        "process_lifecycle": {
            **process_lifecycle,
            "job_object": process_job().status(),
            "job_available": job_object_supported(),
            "attached": process_job().attached,
            "workspace_leftovers": workspace_leftovers,
        },
        "steps": steps,
        "guard_events": guard_events,
        "guard_event_counts": summarize_guard_events(guard_events),
        "guard_attribution": {
            **guard_attribution_evidence(guard_events),
            "blocking": blocking_event_attribution,
        },
        "retry_events": retry_events,
        "child_events": child_events,
        "first_failure": first_failure,
        "execution_workspace": workspace_info,
        "dirty_worktree": {
            "before": before,
            "after": after,
            "changed_during_run": changed_during_run,
        },
        "offline_dry_run": True,
        "verdict_reasons": verdict_reasons(
            args.mode,
            final_exit_code,
            blocking_event_attribution,
        ),
        "severity_frequency_findings": findings,
        "severity_policy": SEVERITY_POLICY,
        "retry_policy": RETRY_POLICY,
    }
    report = redact_data(report, sensitive_values)
    # This object contains only configured step names and fixed classifications, not diagnostic payloads.
    termination = _report_termination(
        configured_steps, steps, failed_steps, budget_prevented,
        mode_budget_exceeded=elapsed > run_budget,
        mode_budget_only=budget_failure is not None,
        s0_boundary_failure=bool(blocking_event_attribution) or any(
            finding["severity"] == "S0" for finding in findings
        ),
        retry_detected=bool(retry_events),
        worktree_changed=changed_during_run,
    )
    report["termination"] = termination
    write_report(evidence_dir, report)
    elapsed = time.monotonic() - started
    budget_failure = _mode_budget_failure(final_exit_code, elapsed, run_budget, writing_evidence=True)
    if budget_failure is not None:
        final_exit_code = budget_failure["exit_code"]
        report["ended_at"] = utc_now()
        report["duration_seconds"] = round(time.monotonic() - started, 3)
        report["verdict"] = "failed"
        report["final_exit_code"] = final_exit_code
        report["first_failure"] = budget_failure
        termination["mode_budget_only"] = (
            termination["all_configured_steps_passed"] and termination["no_real_or_boundary_failures"]
        )
    late_overrun = elapsed > run_budget and not termination["mode_budget_exceeded"]
    if budget_failure is not None or late_overrun:
        # A late overrun is evidence even if an earlier failure controls the verdict.
        termination["mode_budget_exceeded"] = True
        write_report(evidence_dir, report)
    # #370：提交前 hook 依赖 stderr 展示各步红点，不必读取 evidence JSON。
    for step in report.get("steps", []):
        print(
            f"[{step['status']}] {step['name']}"
            f" ({step.get('duration_seconds', 0)}s, exit={step.get('exit_code')})",
            file=sys.stderr,
        )
    print(
        json.dumps(
            {
                "mode": report["mode"],
                "verdict": report["verdict"],
                "final_exit_code": report["final_exit_code"],
                "duration_seconds": report["duration_seconds"],
                "evidence_dir": report["evidence_dir"],
            },
            ensure_ascii=False,
        )
    )
    return final_exit_code


if __name__ == "__main__":
    raise SystemExit(main())
