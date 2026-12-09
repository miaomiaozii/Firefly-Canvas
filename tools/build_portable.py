# -*- coding: utf-8 -*-
"""#277 便携打包：Firefly-Canvas 自含运行时发布版构建器。

用法: python tools/build_portable.py [--out D:/ff-builds] [--version <名字>]
产物: Firefly-Canvas-Portable-<version>.zip（不入库）
结构: app/(代码+种子数据) + env/(embeddable Python3.12 + site-packages + ffmpeg + chat-dock + launcher/提示文字) + 启动Firefly.bat
"""
from __future__ import annotations

import argparse
import io
import os
import shutil
import subprocess
import sys
import zipfile
import urllib.request
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
PY_VER = '3.12.10'
PY_EMBED_URL = f'https://www.python.org/ftp/python/{PY_VER}/python-{PY_VER}-embed-amd64.zip'
FFMPEG_URL = 'https://www.gyan.dev/ffmpeg/builds/ffmpeg-release-essentials.zip'
VENDOR = Path(os.environ.get('FIREFLY_VENDOR_DIR', str(REPO / 'tools' / '.vendor')))

INCLUDE_TOP = [
    'main.py', 'firefly_generation.py', 'firefly_diagnostics.py', 'firefly_opsdb.py',
    # issue #364：main.py 在 __main__ 里 import 它，漏了便携包直接起不来。
    'firefly_server_log.py',
    'firefly_project_annotations.py', 'firefly_project_cover.py', 'firefly_project_undo.py', 'firefly_project_versions.py',
    'firefly_projects.py', 'firefly_projects_cleanup.py', 'firefly_projects_deletion.py',
    'firefly_withdrawn_refs.py',
    # 存量缺口：main.py 直接 `import firefly_json_io`（#345 原子写走它），
    # static 搜索走 firefly_search——INCLUDE_TOP 一直漏这两个，便携包里没文件。
    # 由 tests/test_server_logging.py 的便携包清单守卫钉住，不能再靠自觉。
    'firefly_json_io.py', 'firefly_search.py',
    'firefly_usage.py', 'layout_engine.py', 'local_edit.py', 'plan_ir_builder.py', 'plan_ir',
    'excel_importer.py', 'app', 'static', 'LICENSE', 'NOTICE.md', 'README.md',
]
# app/ 与 static/ 内部剔除项
PRUNE_DIRS = {'__pycache__', 'node_modules', 'tests', '.pytest_cache'}
PRUNE_FILE_PATTERNS = ('.pyc', '.pyo', '.bak')

# #519：对话扩展放进 env/chat-dock，和 python.exe、ffmpeg 同级；用户在浏览器里「加载已解压的扩展程序」选这个目录。
# tests/ 只给开发用，不进包。
CHAT_DOCK_SOURCE = REPO / 'extensions' / 'chat-dock'
CHAT_DOCK_PRUNE_DIRS = PRUNE_DIRS | {'tests'}

# 运行时数据种子：带配置（provider 模型清单/规格/提示词库），不带个人画布/会话/日志
DATA_SEED_FILES = ['api_providers.json', 'model_specs.json', 'asset_library.json',
                   'prompt_libraries.json', 'global_settings.json']
DATA_SEED_EMPTY_DIRS = ['canvases', 'conversations', 'media_previews']

ENV_TEMPLATE = """# Firefly-Canvas 服务商密钥：按需在下方填入（设置页拉取模型后即可使用）
# 键名规律：API_PROVIDER_<服务商id大写>_KEY
# 已配置的服务商见 app/data/api_providers.json 与设置页。
API_PROVIDER_MOSS_KEY=
API_PROVIDER_BAILIAN_KEY=
"""


def log(msg: str) -> None:
    print(f'[portable] {msg}', flush=True)


def download(url: str, dest: Path) -> Path:
    if dest.exists() and dest.stat().st_size > 0:
        log(f'缓存命中 {dest.name} ({dest.stat().st_size // 1024 // 1024}MB)')
        return dest
    dest.parent.mkdir(parents=True, exist_ok=True)
    log(f'下载 {url}')
    tmp = dest.with_suffix(dest.suffix + '.part')
    with urllib.request.urlopen(url, timeout=600) as r, open(tmp, 'wb') as f:
        shutil.copyfileobj(r, f)
    tmp.rename(dest)
    return dest


def extract_python_embed(stage_env: Path) -> None:
    zip_path = download(PY_EMBED_URL, VENDOR / f'python-{PY_VER}-embed-amd64.zip')
    with zipfile.ZipFile(zip_path) as z:
        z.extractall(stage_env)
    # 启用 site-packages（embeddable 默认关闭）：保留原有条目（python312.zip 是 stdlib），只追加
    pth = next(stage_env.glob('python*._pth'))
    lines = [ln for ln in pth.read_text(encoding='utf-8').splitlines() if ln.strip()]
    uncommented = []
    for ln in lines:
        s = ln.strip()
        if s.startswith('#') and ('site' in s or 'import' in s):
            continue  # 丢掉注释行
        uncommented.append(s)
    if not any('site-packages' in ln for ln in uncommented):
        uncommented.insert(1, 'Lib\\site-packages')
    if 'import site' not in uncommented:
        uncommented.append('import site')
    pth_lines = uncommented + ['..\\app']  # 应用目录入 path（脚本模式 main.py 直接可运行）
    pth.write_text('\n'.join(pth_lines) + '\n', encoding='utf-8')
    log(f'embeddable Python {PY_VER} 就位，_pth: {pth.name}')


def install_deps(stage_env: Path) -> None:
    if sys.version_info[:2] != (3, 12):
        raise SystemExit('构建机需要 Python 3.12 与 embeddable 匹配（ABI）')
    os.environ.setdefault('PIP_INDEX_URL', 'https://mirrors.aliyun.com/pypi/simple/')
    site = stage_env / 'Lib' / 'site-packages'
    site.mkdir(parents=True, exist_ok=True)
    # #362：锁文件缺失时不能生成依赖版本不确定的便携包。
    req = REPO / 'requirements.lock'
    if not req.is_file():
        raise SystemExit('缺少 requirements.lock，无法构建便携包')
    log(f'pip install --target site-packages（{req.name}，含 onnxruntime，需要几分钟）')
    subprocess.run([sys.executable, '-m', 'pip', 'install', '--quiet', '--disable-pip-version-check',
                    '--target', str(site), '-r', str(req)], check=True)
    log('依赖安装完成')


def install_ffmpeg(stage_env: Path) -> None:
    try:
        zip_path = download(FFMPEG_URL, VENDOR / 'ffmpeg-release-essentials.zip')
    except Exception as e:  # noqa: BLE001
        log(f'⚠️ ffmpeg 下载失败（{e}）；应用可降级但视频预览图不可用——视为构建失败')
        raise
    with zipfile.ZipFile(zip_path) as z:
        inner = [n for n in z.namelist() if n.endswith('bin/ffmpeg.exe')][0]
        with z.open(inner) as src, open(stage_env / 'ffmpeg.exe', 'wb') as dst:
            shutil.copyfileobj(src, dst)
    log('ffmpeg.exe 就位（视频预览图能力）')


def copy_tree(rel: str, dest_root: Path) -> None:
    src = REPO / rel
    dst = dest_root / rel
    if src.is_file():
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dst)
        return
    for root, dirs, files in os.walk(src):
        dirs[:] = [d for d in dirs if d not in PRUNE_DIRS]
        r = Path(root)
        for f in files:
            if f.endswith(PRUNE_FILE_PATTERNS) or f == '.env':
                continue
            sp = r / f
            sp.relative_to(src)
            (dst / sp.relative_to(src)).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(sp, dst / sp.relative_to(src))


def stage_chat_dock(env_dir: Path) -> Path:
    dest = env_dir / 'chat-dock'
    shutil.copytree(CHAT_DOCK_SOURCE, dest,
                    ignore=lambda _dir, names: [n for n in names if n in CHAT_DOCK_PRUNE_DIRS])
    log('对话扩展就位：env/chat-dock')
    return dest


def stage_app(stage: Path) -> None:
    app = stage / 'app_root'
    for rel in INCLUDE_TOP:
        copy_tree(rel, app)
    # 运行时种子数据（配置携带、个人数据排除）：源是根 data/（DATA_DIR=RUNTIME_ROOT/data）
    (app / 'data').mkdir(parents=True, exist_ok=True)
    for name in DATA_SEED_FILES:
        src = REPO / 'data' / name
        if src.exists():
            shutil.copy2(src, app / 'data' / name)
    for d in DATA_SEED_EMPTY_DIRS:
        (app / 'data' / d).mkdir(parents=True, exist_ok=True)
    for sub in ('input', 'output', 'uploads', 'library'):
        (app / 'assets' / sub).mkdir(parents=True, exist_ok=True)
    (app / 'API').mkdir(parents=True, exist_ok=True)
    (app / 'API' / '.env.example').write_text(ENV_TEMPLATE, encoding='utf-8')
    log(f'app 就位：{len(list(app.rglob("*")))} 文件')


# 启动器只能是 ASCII：cmd 在 chcp 65001 下读到含多字节 UTF-8 的行后会算错下一行的位置，
# 把半行当命令执行（run.bat 注释里记过）。中文提示放在 env\launcher\*.txt，由 type 输出。
# 服务在本窗口前台运行，报错留在窗口里，关窗口就停服务；端口能连上才开浏览器。
# 后台起服务 + 固定等几秒的写法，在同事机器上会先开出一个打不开的页面（#677）。
# 不加 -ExecutionPolicy：-Command 不受执行策略限制，加了反而容易被杀毒软件当可疑命令。
# 不用 ( ) 代码块：解压目录名常带括号（如「Firefly (1)」），%~dp0 展开进块里会打断解析。
LAUNCHER = r"""@echo off
setlocal EnableExtensions
chcp 65001 >nul
set "FF_PY=%~dp0env\python.exe"
set "FF_MSG=%~dp0env\launcher"
if not defined FIREFLY_PORT set "FIREFLY_PORT=3000"
set "FF_URL=http://127.0.0.1:%FIREFLY_PORT%/"
if not exist "%FF_PY%" goto :not_extracted
cd /d "%~dp0app" || goto :not_extracted
set "PATH=%~dp0env;%PATH%"
set "FIREFLY_PROJECTS_ROOT=%~dp0projects"
set "FIREFLY_CHAT_DOCK_EXTENSION_DIR=%~dp0env\chat-dock"
if not exist "%~dp0projects" mkdir "%~dp0projects"
if not exist ".\API\.env" if exist ".\API\.env.example" copy ".\API\.env.example" ".\API\.env" >nul
rem Port probe: 0 = Firefly already answers, 1 = port free, 2 = another program holds it.
rem 3 and above (e.g. 9009, PowerShell unavailable) just tries to start.
powershell -NoProfile -Command "$p=[int]$env:FIREFLY_PORT; try{$c=New-Object Net.Sockets.TcpClient('127.0.0.1',$p);$c.Close()}catch{exit 1}; try{$r=Invoke-WebRequest -UseBasicParsing -TimeoutSec 5 ('http://127.0.0.1:'+$p+'/api/healthz'); if($r.StatusCode -eq 200){exit 0}}catch{}; exit 2" >nul 2>&1
if errorlevel 3 goto :start
if errorlevel 2 goto :port_busy
if errorlevel 1 goto :start
goto :already_running

:start
type "%FF_MSG%\starting.txt"
echo     %FF_URL%
echo.
if not defined FIREFLY_LAUNCHER_NO_BROWSER start "" /min powershell -NoProfile -Command "$p=[int]$env:FIREFLY_PORT; for($i=0;$i -lt 180;$i++){try{$c=New-Object Net.Sockets.TcpClient('127.0.0.1',$p);$c.Close();Start-Process $env:FF_URL;break}catch{Start-Sleep 1}}"
"%FF_PY%" -X utf8 main.py
set "FF_EXIT=%ERRORLEVEL%"
echo.
type "%FF_MSG%\stopped.txt"
pause >nul
exit /b %FF_EXIT%

:already_running
type "%FF_MSG%\already-running.txt"
echo     %FF_URL%
if not defined FIREFLY_LAUNCHER_NO_BROWSER start "" "%FF_URL%"
ping -n 6 127.0.0.1 >nul
exit /b 0

:port_busy
echo.
echo     127.0.0.1:%FIREFLY_PORT%
type "%FF_MSG%\port-busy.txt"
pause >nul
exit /b 2

:not_extracted
echo.
echo [Firefly-Canvas] env\python.exe was not found next to this file.
echo Extract the whole zip first (right-click the zip, Extract All),
echo then double-click the launcher inside the extracted folder.
echo.
pause
exit /b 1
"""

LAUNCHER_MESSAGES = {
    'starting.txt': '正在启动 Firefly-Canvas……\n'
                    '使用期间请不要关闭这个窗口，关闭窗口就会停止服务。\n'
                    '服务就绪后会自动打开浏览器；如果没有自动打开，请在浏览器里访问：\n',
    'stopped.txt': 'Firefly-Canvas 服务已停止。\n'
                   '如果上面有报错（例如 Traceback、ERROR），请把这个窗口截图发给维护者。\n'
                   '按任意键关闭本窗口。\n',
    'already-running.txt': 'Firefly-Canvas 已经在运行，已为你打开浏览器，这个窗口几秒后自动关闭。地址：\n',
    'port-busy.txt': '上面这个端口被其他程序占用，Firefly-Canvas 无法启动。\n'
                     '办法一：关掉占用这个端口的程序，再双击 启动Firefly.bat。\n'
                     '办法二：用记事本打开 启动Firefly.bat，把 FIREFLY_PORT=3000 里的 3000 改成别的数字'
                     '（例如 3010），保存后再双击。\n'
                     '按任意键关闭本窗口。\n',
}

USAGE = (
    'Firefly-Canvas 便携版\n\n'
    '1. 先把整个压缩包解压（右键压缩包 → 全部解压缩），再双击解压出来的文件夹里的「启动Firefly.bat」。'
    '不要在压缩包里直接双击。\n'
    '   建议解压到桌面或 D:\\ 这类短路径；不要直接解压在微信、QQ 的接收文件夹里，路径太长会解压失败。\n'
    '2. 双击后会出现一个黑色窗口，服务就绪后浏览器会自动打开 http://127.0.0.1:3000/ 。'
    '使用期间不要关闭黑色窗口，关闭它就会停止服务。\n'
    '   如果 Windows 弹出安全警告，选「运行」；如果提示「Windows 已保护你的电脑」，点「更多信息」→「仍要运行」。\n'
    '3. 服务商密钥：首次启动后会生成 app\\API\\.env，用记事本打开，在对应的等号后面填入密钥，'
    '保存后关闭黑色窗口，再双击启动。\n'
    '4. 整个文件夹可以任意拷贝或改名，画布和数据都在文件夹内部。\n'
    '5. 对话扩展在 env\\chat-dock：按「全局设置 → 对话扩展」里的步骤加载到 Chrome 或 Edge。'
    '浏览器记住的是文件夹路径，移动或改名本文件夹后需要重新加载扩展。\n'
)


def write_launcher(final: Path) -> None:
    # encode('ascii') 让含中文的启动器在构建时就失败，不等到同事机器上才乱码。
    (final / '启动Firefly.bat').write_bytes(LAUNCHER.replace('\n', '\r\n').encode('ascii'))
    messages = final / 'env' / 'launcher'
    messages.mkdir(parents=True, exist_ok=True)
    for name, text in LAUNCHER_MESSAGES.items():
        # 不带 BOM：type 会把 BOM 原样输出到控制台。
        (messages / name).write_bytes(text.replace('\n', '\r\n').encode('utf-8'))


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument('--out', default='D:/ff-builds')
    ap.add_argument('--skip-deps', action='store_true', help='复用已有 site-packages（调试用）')
    ap.add_argument('--version', help='产物名里的版本，默认用当前提交的短哈希')
    args = ap.parse_args()

    # 标签停在 v1.13.3 以后就没再打，用 describe --tags 会给新包起旧名字；同事报问题时要能对上提交。
    version = args.version
    if not version:
        try:
            version = subprocess.run(['git', 'rev-parse', '--short=8', 'HEAD'], cwd=str(REPO),
                                     capture_output=True, text=True).stdout.strip()
        except OSError:
            version = ''
    version = version or 'dev'

    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)
    stage = out_dir / 'portable-stage'
    if stage.exists():
        shutil.rmtree(stage)
    stage_env = stage / 'env'
    stage_env.mkdir(parents=True)

    extract_python_embed(stage_env)
    if not args.skip_deps:
        install_deps(stage_env)
    install_ffmpeg(stage_env)
    stage_chat_dock(stage_env)
    stage_app(stage)

    # 组装最终布局: app/ + env/ + 启动bat + 说明
    final = out_dir / 'Firefly-Canvas-Portable'
    if final.exists():
        shutil.rmtree(final)
    final.mkdir()
    shutil.copytree(stage / 'app_root', final / 'app')
    shutil.move(str(stage_env), str(final / 'env'))
    write_launcher(final)
    (final / '使用说明.txt').write_text(USAGE, encoding='utf-8-sig', newline='\r\n')

    zip_path = out_dir / f'Firefly-Canvas-Portable-{version}.zip'
    if zip_path.exists():
        zip_path.unlink()
    log('压缩 zip（大文件，需要几分钟）')
    with zipfile.ZipFile(zip_path, 'w', zipfile.ZIP_DEFLATED, compresslevel=6) as z:
        for root, dirs, files in os.walk(final):
            r = Path(root)
            for f in files:
                sp = r / f
                z.write(sp, sp.relative_to(out_dir))
    size_mb = zip_path.stat().st_size // 1024 // 1024
    log(f'完成: {zip_path} ({size_mb}MB)')


if __name__ == '__main__':
    main()
