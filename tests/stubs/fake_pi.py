"""#239 确定性假 pi sidecar（真实短命进程，用于超时必杀 / 进程树杀测试）。

镜像真实 pi 的 Windows 形态：``.cmd 包装器 -> python -> （可选）孙进程 sleeper``，
让测试能证明「只杀最顶层 Popen」不够，``taskkill /PID <pid> /T /F`` 能杀干净整棵
进程树且无残留。

行为完全由环境变量门控（纯本地进程，不触网、不碰真实 provider）：
- ``FAKE_PI_PIDFILE``               把本进程 pid 写入该文件（死后断言用）
- ``FAKE_PI_NO_STATE=1``            从不回应 get_state（测 spawn 就绪等待超时）
- ``FAKE_PI_ECHO_STATE=1``          对每次 get_state 都回应（测 run_command 成功路径）
- ``FAKE_PI_EXIT=<n>``              回应 get_state 后以该码退出（n>0 模拟崩溃；默认 0=挂死）
- ``FAKE_PI_GRANDCHILD=1``          派生一个孙进程 sleeper（进程树的一员）
- ``FAKE_PI_GRANDCHILD_PIDFILE``    把孙进程 pid 写入该文件
- ``FAKE_PI_STDERR_LINES=<n>``      先向 stderr 写 n 行 80 字符（测尾部 800 字截断 + 管道背压）
- ``FAKE_PI_UTF8=1``                回应 get_state 后再向 stdout 写一行含中文的 UTF-8 事件
                                    （#292：回归「GBK 默认解码误杀活 agent」）
- ``FAKE_PI_UTF8_DELAY_S=<秒>``      中文事件在 get_state 响应之后再延迟这么久才写出（#740：
                                    让它确定性地晚于 spawn_session 返回，复现负载下的晚到）

默认行为：回应第一个 get_state，然后无限 sleep（模拟挂死的 pi）。
"""
import json
import os
import subprocess
import sys
import time
from pathlib import Path


def _write(path: str, value: str) -> None:
    if not path:
        return
    try:
        with open(path, "w") as handle:
            handle.write(value)
    except OSError:
        pass


def main() -> None:
    # 真实 pi 是 Node 进程，管道里永远吐 UTF-8 字节；假 pi 对齐这一契约，
    # 不被 Windows 管道的 GBK 默认编码带偏（#292）。
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError):
        pass
    _write(os.environ.get("FAKE_PI_PIDFILE", ""), str(os.getpid()))

    # 先写 stderr：总量超过管道缓冲区时必须靠 agent_host 的 drain 线程取走，
    # 否则本进程会阻塞在 write 上（同时验证 #239 的 stderr 尾截断）。
    stderr_lines = int(os.environ.get("FAKE_PI_STDERR_LINES") or "0")
    for index in range(stderr_lines):
        sys.stderr.write(f"{index:04d}" + "e" * 76 + "\n")
    sys.stderr.flush()

    no_state = os.environ.get("FAKE_PI_NO_STATE") == "1"
    echo_state = os.environ.get("FAKE_PI_ECHO_STATE") == "1"
    for line in sys.stdin:
        if not line.strip():
            continue
        try:
            command = json.loads(line)
        except ValueError:
            continue
        if command.get("type") == "get_state" and not no_state:
            print(json.dumps({
                "type": "response",
                "command": "get_state",
                "id": command.get("id"),
                "success": True,
                "data": {"sessionId": "fake-session-239", "sessionFile": "fake-239.session.jsonl"},
            }), flush=True)
            if os.environ.get("FAKE_PI_UTF8") == "1":
                # #292 回归：非 ASCII 直接以 UTF-8 字节上屏（ensure_ascii=False），
                # 模拟真实 pi 的中文错误文案；解码配置错（GBK）时 reader 必炸。
                # #740：延迟必须远大于 spawn 返回耗时，否则退化回「同批到达」的旧路径（只会漏测，不会误红）。
                time.sleep(float(os.environ.get("FAKE_PI_UTF8_DELAY_S") or "0"))
                print(json.dumps({
                    "type": "notice",
                    "message": "模型错误（本轮无回复）：免费额度已耗尽，请充值或换模型",
                }, ensure_ascii=False), flush=True)
            if not echo_state:
                break  # 只答第一次 get_state，随后进入挂死/退出

    exit_code = int(os.environ.get("FAKE_PI_EXIT") or "0")
    if exit_code:
        sys.exit(exit_code)

    if os.environ.get("FAKE_PI_GRANDCHILD") == "1":
        grandchild = subprocess.Popen(
            [sys.executable, "-c", "import time; time.sleep(600)"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        _write(os.environ.get("FAKE_PI_GRANDCHILD_PIDFILE", ""), str(grandchild.pid))

    # 模拟挂死的 pi：吞掉后续命令，无限等待
    time.sleep(600)


if __name__ == "__main__":
    if sys.argv[1:] == ['--version']:
        release = os.environ.get('FAKE_PI_VERSION_RELEASE')
        if release:
            _write(os.environ['FAKE_PI_VERSION_PIDFILE'], str(os.getpid()))
            while not Path(release).exists():
                time.sleep(0.02)
        print('1.6.1')
    else:
        main()
