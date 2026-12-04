"""#318 票 C：events.jsonl 回放日志（seq/截断/GET since/不确定结果保留上下文）。"""
import asyncio
import json
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import main  # noqa: F401  # _app_main 解析顺序
from app.services import agent_host as ah
from app.services.agent_host import AgentHostManager

FAKE_CODEX = str(ROOT / "tests" / "stubs" / "fake_codex.cmd")
FAKE_CODEX_RESUME_FAIL = str(ROOT / "tests" / "stubs" / "fake_codex_resume_fail.cmd")


class _Base(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self._real_which = shutil.which
        # 假 CLI 是 python 子进程：stdin 解码跟随 locale（GBK 环境会碎中文 prompt），
        # 强制 UTF-8 与生产真实 codex（Rust，bytes 安全）对齐。非产品 bug。
        self._old_utf8env = os.environ.get("PYTHONUTF8")
        os.environ["PYTHONUTF8"] = "1"
        self.mgr = AgentHostManager()
        self.mgr._get_project_dir = lambda pid: self.tmp.name
        # #387：_persist_event 现在要求 live 目录有 project.json（真实项目恒有）；
        # 假项目目录补上这个标记文件，保持 #318 回放用例语义。
        (Path(self.tmp.name) / "project.json").write_text("{}", encoding="utf-8")

    def tearDown(self):
        if self._old_utf8env is None:
            os.environ.pop("PYTHONUTF8", None)
        else:
            os.environ["PYTHONUTF8"] = self._old_utf8env
        shutil.which = self._real_which
        self.tmp.cleanup()

    def install_which(self, target):
        def _which(name, path=None):
            if name == "codex":
                return target
            return self._real_which(name, path=path)
        shutil.which = _which

    def log_path(self, node="node-ev"):
        return Path(self.tmp.name) / "agent-events" / f"{node}.jsonl"

    def read_log(self, node="node-ev"):
        p = self.log_path(node)
        if not p.exists():
            return []
        return [json.loads(x) for x in p.read_text(encoding="utf-8").splitlines() if x.strip()]

    async def _wait_turn_done(self, session, timeout=20.0):
        loop = asyncio.get_event_loop()
        deadline = loop.time() + timeout
        while loop.time() < deadline:
            if session.process is None and session._turn_open is False:
                return True
            await asyncio.sleep(0.05)
        return False


class PersistenceTests(_Base):
    async def test_turn_persists_seq_host_userprompt(self):
        self.install_which(FAKE_CODEX)
        s = await self.mgr.get_or_create_session("proj-ev", "node-ev")
        s.agent_cli = "codex"
        assert await self.mgr.spawn_session(s)
        await self.mgr.send_prompt(s, "第一问")
        assert await self._wait_turn_done(s)
        recs = self.read_log()
        assert recs, "events.jsonl 未生成"
        seqs = [r["seq"] for r in recs]
        assert seqs == sorted(seqs) and len(set(seqs)) == len(seqs)
        assert all(r["host"] == "codex" for r in recs)
        types = [r["event"]["type"] for r in recs]
        assert "user_prompt" in types          # user 侧入日志
        assert "message_update" in types
        assert "agent_end" in types
        # live WS handler 收到的事件带同一 seq
        seen = []
        self.mgr.on_event(s, lambda sess, ev: seen.append(ev))
        await self.mgr.send_prompt(s, "第二问")
        assert await self._wait_turn_done(s)
        live = [e for e in seen if "seq" in e]
        assert live and all(isinstance(e["seq"], int) for e in live)
        recs2 = self.read_log()
        assert [r["seq"] for r in recs2] == sorted({r["seq"] for r in recs2})  # 跨轮单调无复用

    async def test_tool_duration_injected_live_and_log(self):
        """#322 票 D：tool_execution_end 就地注入 duration_ms，live 与 events.jsonl 同带。"""
        self.install_which(FAKE_CODEX)
        s = await self.mgr.get_or_create_session("proj-ev", "node-ev")
        s.agent_cli = "codex"
        seen = []
        self.mgr.on_event(s, lambda sess, ev: seen.append(dict(ev)))
        assert await self.mgr.spawn_session(s)
        await self.mgr.send_prompt(s, "跑个工具")
        assert await self._wait_turn_done(s)
        recs = self.read_log()
        starts = [r["event"] for r in recs if r["event"]["type"] == "tool_execution_start"]
        ends = [r["event"] for r in recs if r["event"]["type"] == "tool_execution_end"]
        assert starts and ends, "stub 的 command_execution 对未映射为 tool 事件对"
        for e in ends:
            self.assertIsInstance(e.get("duration_ms"), int)
            self.assertGreaterEqual(e["duration_ms"], 0)
        live_ends = [e for e in seen if e.get("type") == "tool_execution_end"]
        assert live_ends and all(isinstance(e.get("duration_ms"), int) for e in live_ends)
        # todo_list 项→tool 事件对，终态 args 带打勾列表（checklist 数据源）
        todo_ends = [e for e in ends if e.get("toolName") == "todo_list"]
        assert todo_ends and todo_ends[0].get("args", {}).get("todos")

    async def test_seq_survives_manager_restart(self):
        self.install_which(FAKE_CODEX)
        s = await self.mgr.get_or_create_session("proj-ev", "node-ev")
        s.agent_cli = "codex"
        assert await self.mgr.spawn_session(s)
        await self.mgr.send_prompt(s, "P1")
        assert await self._wait_turn_done(s)
        max1 = max(r["seq"] for r in self.read_log())
        # 模拟 server 重启：新 manager + 新 session
        mgr2 = AgentHostManager()
        mgr2._get_project_dir = lambda pid: self.tmp.name
        s2 = await mgr2.get_or_create_session("proj-ev", "node-ev")
        s2.agent_cli = "codex"
        assert await mgr2.spawn_session(s2)
        await mgr2.send_prompt(s2, "P2")
        assert await self._wait_turn_done(s2)
        assert max(r["seq"] for r in self.read_log()) > max1

    async def test_truncation_keeps_seq_monotonic(self):
        orig = ah.EVENTS_LOG_MAX_LINES
        ah.EVENTS_LOG_MAX_LINES = 30
        try:
            s = await self.mgr.get_or_create_session("proj-ev", "node-ev")
            for i in range(80):
                self.mgr._persist_event(s, {"type": "usage", "usage": {"i": i}})
            recs = self.read_log()
            assert len(recs) <= 30
            assert recs[-1]["seq"] == 80
            assert recs[0]["seq"] > 1  # 截头
            assert all(recs[k]["seq"] < recs[k + 1]["seq"] for k in range(len(recs) - 1))
        finally:
            ah.EVENTS_LOG_MAX_LINES = orig

    def test_load_events_since(self):
        s = self.mgr.get_session if False else None
        import asyncio as _a

        async def run():
            sess = await self.mgr.get_or_create_session("proj-ev", "node-ev")
            for i in range(5):
                self.mgr._persist_event(sess, {"type": "usage", "usage": {"i": i}})
            d0 = self.mgr.load_events("proj-ev", "node-ev", since=0)
            d3 = self.mgr.load_events("proj-ev", "node-ev", since=3)
            empty = self.mgr.load_events("proj-ev", "no-such-node", since=0)
            return d0, d3, empty
        d0, d3, empty = _a.run(run())
        assert [r["seq"] for r in d0["events"]] == [1, 2, 3, 4, 5]
        assert [r["seq"] for r in d3["events"]] == [4, 5]
        assert d3["last_seq"] == 5
        assert empty == {"events": [], "last_seq": 0}


class ReplayContextTests(_Base):
    def _seed_log(self, node, turns):
        p = self.log_path(node)
        p.parent.mkdir(parents=True, exist_ok=True)
        seq = 0
        lines = []
        for i in range(turns):
            for ev in (
                {"type": "user_prompt", "text": f"问{i}"},
                {"type": "message_update",
                 "assistantMessageEvent": {"type": "text_delta", "delta": f"答{i}"}},
                {"type": "agent_end"},
            ):
                seq += 1
                lines.append(json.dumps({"seq": seq, "ts": 0, "host": "codex",
                                         "project_id": "p", "node_id": node, "event": ev}))
        p.write_text("\n".join(lines) + "\n", encoding="utf-8")

    async def test_recent_n_and_under_n(self):
        s = await self.mgr.get_or_create_session("proj-ev", "node-r1")
        s.agent_cli = "codex"
        self._seed_log("node-r1", 25)
        block, used = self.mgr._build_replay_context(s)
        assert used == ah.EVENTS_REPLAY_TURNS == 20
        assert "问24" in block and "答24" in block
        assert "问4" not in block and "问5" in block  # 只留最近 20
        s2 = await self.mgr.get_or_create_session("proj-ev", "node-r2")
        s2.agent_cli = "codex"
        self._seed_log("node-r2", 3)
        block2, used2 = self.mgr._build_replay_context(s2)
        assert used2 == 3 and "问0" in block2  # 不足按实际全量

    async def test_replay_isolates_pi_codex_and_hostless_legacy_pi(self):
        s = await self.mgr.get_or_create_session("proj-ev", "node-hosts")
        for host, marker in (("pi", "PI_ONLY"), ("codex", "CODEX_ONLY")):
            s.agent_cli = host
            for event in (
                {"type": "user_prompt", "text": marker},
                {"type": "message_update", "assistantMessageEvent": {
                    "type": "text_delta", "delta": marker + "_ANSWER"}},
                {"type": "agent_end"},
            ):
                self.mgr._persist_event(s, event)
        # Historical Pi records genuinely predate the host field; do not relabel
        # either host's current records to construct the legacy fixture.
        path = self.log_path("node-hosts")
        with path.open("a", encoding="utf-8") as log:
            for seq, event in enumerate((
                {"type": "user_prompt", "text": "LEGACY_PI_ONLY"},
                {"type": "message_update", "assistantMessageEvent": {
                    "type": "text_delta", "delta": "LEGACY_PI_ONLY_ANSWER"}},
                {"type": "agent_end"},
            ), start=7):
                log.write(json.dumps({"seq": seq, "ts": 0, "project_id": s.project_id,
                                      "node_id": s.node_id, "event": event}) + "\n")
        saved = path.read_text(encoding="utf-8")
        for host, expected, excluded in (
            ("pi", ("PI_ONLY", "LEGACY_PI_ONLY"), "CODEX_ONLY"),
            ("codex", ("CODEX_ONLY",), "PI_ONLY"),
        ):
            s.agent_cli = host
            block, turns = self.mgr._build_replay_context(s)
            assert turns == len(expected)
            assert block == ("<canvas-history-replay host-session-lost rebuilt-by-firefly>\n"
                             + "".join(f"user: {marker}\nassistant: {marker}_ANSWER\n"
                                       for marker in expected)
                             + "</canvas-history-replay>")
            assert excluded not in block
        assert path.read_text(encoding="utf-8") == saved  # filtering is read-only

    async def test_prune_watermark_is_visible_in_both_hosts_only_on_oldest_page(self):
        session = await self.mgr.get_or_create_session("proj-ev", "node-pruned-562")
        with mock.patch.object(ah, "EVENTS_LOG_MAX_BYTES", 1200):
            self.mgr._persist_event(session, {"type": "user_prompt", "text": "old"})
            self.mgr._persist_event(session, {"type": "tool_execution_end", "result": "界" * 500})
            self.mgr._persist_event(session, {"type": "agent_end"})
        session.agent_cli = "codex"
        for message in ("first retained", "second retained"):
            self.mgr._persist_event(session, {"type": "user_prompt", "text": message})
            self.mgr._persist_event(session, {"type": "agent_end"})
        before = self.log_path("node-pruned-562").read_bytes()
        latest = self.mgr.load_events_page("proj-ev", session.node_id, "codex", turns=1)
        assert latest["has_more"] and [r["seq"] for r in latest["events"]] == [6, 7]
        older = self.mgr.load_events_page("proj-ev", session.node_id, "codex", turns=1, cursor=latest["cursor"])
        assert not older["has_more"] and [r["seq"] for r in older["events"]] == [3, 4, 5]
        for host in ("pi", "codex"):
            batch = self.mgr.load_events("proj-ev", session.node_id, host=host)
            marker = batch["events"][0]
            assert marker["seq"] == 3 and marker["host"] == marker["event"]["host"] == host
            assert marker["event"]["type"] == "history_pruned" and batch["last_seq"] == 7
            incremental = self.mgr.load_events("proj-ev", session.node_id, since=3, host=host)
            assert all(r["seq"] > 3 for r in incremental["events"])
        assert self.log_path("node-pruned-562").read_bytes() == before

    async def test_replay_restores_retained_pi_message_ends_without_duplicating_steered_text(self):
        session = await self.mgr.get_or_create_session("proj-ev", "node-snapshot-562")
        session.agent_cli = "pi"
        events = (
            {"type": "user_prompt", "text": "first"},
            {"type": "message_end", "message": {"role": "assistant", "content": [
                {"type": "thinking", "thinking": "not visible"},
                {"type": "text", "text": "restored whole"},
            ]}},
            {"type": "agent_end"},
            {"type": "user_prompt", "text": "second"},
            {"type": "message_update", "assistantMessageEvent": {"type": "text_delta", "delta": "retained"}},
            {"type": "queued_input", "input_type": "steer", "text": "keep position"},
            {"type": "message_update", "assistantMessageEvent": {"type": "text_delta", "delta": " followed"}},
            {"type": "message_end", "message": {"role": "assistant", "content": "prefix retained followed"}},
            {"type": "agent_end"},
        )
        for event in events:
            self.mgr._persist_event(session, event)
        block, turns = self.mgr._build_replay_context(session, completed_through=len(events))
        assert turns == 2
        assert "user: first\nassistant: restored whole\n" in block
        assert "user: second\nassistant: prefix retained\nqueued_input (steer): keep position\nassistant:  followed\n" in block
        assert block.count("followed") == 1
        assert "not visible" not in block

    async def test_resume_failure_retains_context_without_replay(self):
        self.install_which(FAKE_CODEX_RESUME_FAIL)
        s = await self.mgr.get_or_create_session("proj-ev", "node-dg")
        s.agent_cli = "codex"
        events = []
        self.mgr.on_event(s, lambda sess, ev: events.append(ev))
        assert await self.mgr.spawn_session(s)
        with mock.patch.object(self.mgr, "_codex_turn", wraps=self.mgr._codex_turn) as turns:
            await self.mgr.send_prompt(s, "第一暗号PURPLE", request_id="first")
            assert await self._wait_turn_done(s)
            events.clear()
            refs = [{"node_id": "ref", "name": "saved"}]
            await self.mgr.send_prompt(s, "ECHO_MODE 第二问", request_id="second",
                                       node_refs=refs, node_ref_context="snapshot")
            await asyncio.wait_for(s._reader_task, 10)
            assert turns.await_count == 2
            assert [call.args[1] for call in turns.await_args_list] == [
                "第一暗号PURPLE", "ECHO_MODE 第二问\n\nsnapshot"]
        errs = [e for e in events if e["type"] == "error"]
        assert len(errs) == 1 and errs[0]["delivery"] == "uncertain"
        assert "不会自动重发" in errs[0]["message"]
        assert not any(e["type"] in ("message_update", "agent_end", "session_started") for e in events)
        terminals = [e for e in events if e["type"] == "input_delivery_terminal"]
        assert len(terminals) == 1 and terminals[0]["request_id"] == "second"
        assert terminals[0]["delivery"] == "uncertain"
        assert s.ext_session_id == "fake-first" and s._current_turn_id is None
        records = self.read_log("node-dg")
        prompts = [r for r in records if r["event"]["type"] == "user_prompt"]
        assert [r["event"]["request_id"] for r in prompts] == ["first", "second"]
        assert all(r["host"] == "codex" for r in records)
        assert prompts[1]["event"]["node_refs"] == refs
        assert prompts[1]["event"]["node_ref_context"] == "snapshot"
        block, used = self.mgr._build_replay_context(s)
        assert used == 2 and "第一暗号PURPLE" in block and "ECHO_MODE 第二问" in block
        assert "snapshot" in block


if __name__ == "__main__":
    unittest.main()
