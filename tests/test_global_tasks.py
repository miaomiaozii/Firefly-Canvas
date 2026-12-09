"""issue #262：全局跨项目任务总控台（/api/global-tasks）。

数据面 = ADR 0021 tasks 租户语义（内存 CANVAS_TASKS + canvas.history 持久化终态）
+ usage 租户（#258，ops.db usage_turns，经 result_node_id 归属成本）。
逐任务取消复用 /api/project-library/{pid}/image-generation-tasks/{tid}/cancel
（前端 controlProjectImageTask 的同一端点），本票不新增取消面。
"""
import sys
import tempfile
import time
import unittest
from io import BytesIO
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from fastapi.testclient import TestClient
from PIL import Image

import main
from app.core import CANVAS_TASKS, CANVAS_TASK_LOCK
from firefly_projects import ProjectStore


def make_history_record(task_id, project_id, *, status='succeeded', provider='p1',
                        model='m1', node='n1', prompt='demo prompt', run_ms=1234,
                        error=''):
    created = 1_700_000_000_000
    completed = created + run_ms
    return {
        'id': f'generation-{task_id}',
        'task_id': task_id,
        'idempotency_key': task_id,
        'type': 'online-image',
        'status': status,
        'prompt': prompt,
        'created_at': created,
        'createdAt': created,
        'completed_at': completed,
        'runMs': run_ms,
        'requested_provider_id': provider,
        'requested_model': model,
        'actual_provider_id': provider,
        'actual_provider_name': 'Provider One',
        'actual_model': model,
        'model': model,
        'route': {'provider_id': provider, 'model': model, 'provider_name': 'Provider One'},
        'result_node_id': node,
        'outputs': [],
        'error': error,
    }


def h3_fixture(channel, known, total, *, durable=False):
    sample = {"input_text_tokens": 8495, "input_image_tokens": 15366, "output_image_tokens": 16384}
    complete = known == total
    fields = {
        "h3_channel": channel,
        "h3_usage_estimate": {
            "pricing_version": "soon-h3-v1",
            "status": "known" if complete else "partial" if known else "unknown",
            "estimated_cost_usd": 0.1048467 * known if complete else None,
            **{key: count * known if complete else None for key, count in sample.items()},
            "known_candidates": known,
            "total_candidates": total,
        },
    }
    if durable:
        fields["h3_usage_observations"] = {
            str(index): {"request_key": f"{index + 1:064x}", "usage": sample} for index in range(known)
        }
    return fields


class GlobalTasksConsoleTests(unittest.TestCase):
    def setUp(self):
        # 控制台也会读取进程任务表，临时项目库为空不能隔离前序测试的任务（#467）。
        with CANVAS_TASK_LOCK:
            previous_tasks = dict(CANVAS_TASKS)
            CANVAS_TASKS.clear()
        self.addCleanup(self._restore_tasks, previous_tasks)
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        self.store = ProjectStore(Path(self.temp_dir.name) / "projects", snapshot_delay=0.05)
        self.addCleanup(self.store.close)
        store_patch = patch.object(main, "FIREFLY_PROJECT_STORE", self.store)
        store_patch.start()
        self.addCleanup(store_patch.stop)
        self.client = TestClient(
            main.app,
            base_url="http://127.0.0.1",
            headers={"origin": "http://127.0.0.1"},
        )
        self.addCleanup(self.client.close)

    def _restore_tasks(self, previous_tasks):
        with CANVAS_TASK_LOCK:
            CANVAS_TASKS.clear()
            CANVAS_TASKS.update(previous_tasks)

    def _create_project(self, name):
        response = self.client.post("/api/project-library", json={"name": name})
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()["project"]

    def _begin_task(self, project_id, node_id, task_id, *, count=1):
        canvas = self.store.open_project(project_id)["canvas"]
        if not any(node["id"] == node_id for node in canvas["nodes"]):
            canvas = self.store.apply_mutations(project_id, [
                {"op": "upsert_node", "node": {"id": node_id, "type": "image", "x": 0, "y": 0}},
            ], base_revision=canvas["revision"])
        self.store.begin_image_generation(
            project_id, node_id, {"taskId": task_id, "count": count}, base_revision=canvas["revision"],
        )

    def _add_history(self, project_id, record):
        # Browser metadata saves cannot establish server-owned tasks or terminal rows.
        task_id, node_id = record["task_id"], record["result_node_id"]
        count = record.get("h3_usage_estimate", {}).get("total_candidates", 1)
        self._begin_task(project_id, node_id, task_id, count=count)
        if record["status"] == "succeeded":
            png = BytesIO()
            Image.new("RGB", (1, 1)).save(png, format="PNG")
            asset = self.store.import_media(project_id, png.getvalue(), "fixture.png", "image/png")
            image = {"asset_id": asset["asset_id"], "kind": "image"}
            self.store.complete_image_generation(
                project_id, node_id, [image], {**record, "outputs": [image]},
                task_id=task_id, require_pending=True,
            )
        elif record["status"] == "cancelled":
            self.store.cancel_image_generation(project_id, node_id, task_id, record)
        else:
            self.store.fail_image_generation(project_id, node_id, task_id, record, require_pending=True)

    def test_empty_console_has_no_tasks_and_no_projects(self):
        data = self.client.get("/api/global-tasks").json()
        self.assertEqual(data["tasks"], [])
        self.assertEqual(data["projects"], [])
        self.assertIsInstance(data["generated_at"], int)

    def test_lists_durable_terminal_tasks_across_projects(self):
        p1 = self._create_project("Alpha")
        p2 = self._create_project("Beta")
        self._add_history(p1["id"], make_history_record("t1", p1["id"], status="succeeded", prompt="alpha image"))
        self._add_history(p2["id"], make_history_record("t2", p2["id"], status="failed", error="provider 500"))
        data = self.client.get("/api/global-tasks").json()
        by_id = {t["task_id"]: t for t in data["tasks"]}
        self.assertEqual(set(by_id), {"t1", "t2"})
        row = by_id["t1"]
        self.assertEqual(row["project_id"], p1["id"])
        self.assertEqual(row["project_name"], "Alpha")
        self.assertEqual(row["kind"], "image")
        self.assertEqual(row["status"], "succeeded")
        self.assertEqual(row["provider"], "p1")
        self.assertEqual(row["model"], "m1")
        self.assertEqual(row["result_node_id"], "n1")
        self.assertEqual(row["created_at"], 1_700_000_000_000)
        self.assertEqual(row["finished_at"], 1_700_000_001_234)
        self.assertAlmostEqual(row["duration_sec"], 1.234, places=3)
        self.assertEqual(by_id["t2"]["status"], "failed")
        self.assertEqual(by_id["t2"]["error"], "provider 500")
        self.assertFalse(by_id["t2"]["cancellable"])
        # 项目行：reveal 需要 id/name/canvas_id，成本汇总来自 usage 租户
        projects = {p["id"]: p for p in data["projects"]}
        self.assertEqual({p["name"] for p in projects.values()}, {"Alpha", "Beta"})
        self.assertEqual(projects[p1["id"]]["canvas_id"], p1["id"])
        self.assertEqual(projects[p1["id"]]["usage"]["turns"], 0)

    def test_usage_cost_and_tokens_attributed_by_result_node(self):
        p1 = self._create_project("Alpha")
        self._add_history(p1["id"], make_history_record("t1", p1["id"], node="n1"))
        self.store.record_usage_turn(
            p1["id"], provider="openai", model="gpt-x", node_id="n1",
            usage={"input_tokens": 10, "output_tokens": 5, "cost_usd": 0.001},
        )
        data = self.client.get("/api/global-tasks").json()
        row = next(t for t in data["tasks"] if t["task_id"] == "t1")
        self.assertAlmostEqual(row["cost_usd"], 0.001, places=6)
        self.assertEqual(row["tokens"], {"input_tokens": 10, "output_tokens": 5, "total_tokens": 15})
        project = next(p for p in data["projects"] if p["id"] == p1["id"])
        self.assertEqual(project["usage"]["turns"], 1)
        self.assertAlmostEqual(project["usage"]["cost_usd"], 0.001, places=6)

    def test_task_without_node_usage_has_no_cost(self):
        p1 = self._create_project("Alpha")
        self._add_history(p1["id"], make_history_record("t1", p1["id"], node="n1"))
        # 用量记在别的节点上 → 不归因给本任务
        self.store.record_usage_turn(
            p1["id"], provider="openai", model="gpt-x", node_id="other",
            usage={"input_tokens": 3, "output_tokens": 2, "cost_usd": 0.002},
        )
        data = self.client.get("/api/global-tasks").json()
        row = next(t for t in data["tasks"] if t["task_id"] == "t1")
        self.assertIsNone(row["cost_usd"])
        self.assertIsNone(row["tokens"])
        project = next(p for p in data["projects"] if p["id"] == p1["id"])
        self.assertAlmostEqual(project["usage"]["cost_usd"], 0.002, places=6)

    def test_live_inmemory_task_shown_and_cancel_reuses_project_endpoint(self):
        p1 = self._create_project("Alpha")
        pid = p1["id"]
        self._begin_task(pid, "n1", "live-1")
        now = time.time()
        with CANVAS_TASK_LOCK:
            CANVAS_TASKS["live-1"] = {
                "id": "live-1",
                "type": "project-online-image",
                "project_id": pid,
                "result_node_id": "n1",
                "status": "queued",
                "created_at": now,
                "updated_at": now,
                "result": None,
                "error": "",
                "provider_id": "prov",
                "model": "mdl",
                "route": {"provider_id": "prov", "provider_name": "Prov", "model": "mdl"},
                "request_payload": {
                    "prompt": "live task",
                    "result_node_id": "n1",
                    "routing_mode": "auto",
                    "provider_id": "prov",
                    "model": "mdl",
                    "base_revision": 0,
                },
            }
        data = self.client.get("/api/global-tasks").json()
        row = next(t for t in data["tasks"] if t["task_id"] == "live-1")
        self.assertEqual(row["status"], "queued")
        self.assertEqual(row["kind"], "image")
        self.assertEqual(row["provider"], "prov")
        self.assertTrue(row["cancellable"])
        self.assertGreaterEqual(row["duration_sec"], 0.0)
        # 逐任务取消复用现有项目任务端点（前端 controlProjectImageTask 同一入口）
        cancel = self.client.post(f"/api/project-library/{pid}/image-generation-tasks/live-1/cancel")
        self.assertEqual(cancel.status_code, 200, cancel.text)
        data = self.client.get("/api/global-tasks").json()
        row = next(t for t in data["tasks"] if t["task_id"] == "live-1")
        self.assertEqual(row["status"], "cancelled")
        self.assertFalse(row["cancellable"])
        self.assertEqual(row["error"], "任务已取消")

    def test_live_task_overrides_stale_durable_record(self):
        p1 = self._create_project("Alpha")
        self._add_history(p1["id"], make_history_record("t1", p1["id"], status="failed", error="stale"))
        now = time.time()
        with CANVAS_TASK_LOCK:
            CANVAS_TASKS["t1"] = {
                "id": "t1",
                "type": "project-online-image",
                "project_id": p1["id"],
                "status": "running",
                "created_at": now,
                "updated_at": now,
            }
        data = self.client.get("/api/global-tasks").json()
        rows = [t for t in data["tasks"] if t["task_id"] == "t1"]
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["status"], "running")
        self.assertEqual(rows[0]["error"], "")
        self.assertTrue(rows[0]["cancellable"])

    def test_h3_durable_estimates_do_not_replace_recorded_usage(self):
        pid = self._create_project("Alpha")["id"]
        cases = [
            ("fal-complete", "fal", 1, 1, "succeeded"),
            ("media-partial", "media", 1, 2, "failed"),
            ("media-unknown", "media", 0, 1, "failed"),
        ]
        for task_id, channel, known, total, status in cases:
            fields = h3_fixture(channel, known, total, durable=True)
            # The stored estimate must come from the observations, not an incoming summary.
            fields["h3_usage_estimate"]["estimated_cost_usd"] = 999
            self._add_history(pid, {
                **make_history_record(task_id, pid, status=status, model="MiniMax-h3-image"),
                **fields,
            })
        self._add_history(pid, make_history_record("legacy", pid, model="MiniMax-h3-image"))
        self.store.record_usage_turn(
            pid, provider="test", model="test", node_id="n1",
            usage={"input_tokens": 10, "output_tokens": 5, "cost_usd": 0.002},
        )

        response = self.client.get("/api/global-tasks")
        self.assertEqual(response.status_code, 200, response.text)
        data = response.json()
        rows = {row["task_id"]: row for row in data["tasks"]}
        for task_id, channel, known, total, _ in cases:
            row = rows[task_id]
            self.assertEqual({key: val for key, val in row.items() if key.startswith("h3_")},
                             h3_fixture(channel, known, total))
            self.assertEqual(row["cost_usd"], 0.002)
            self.assertEqual(row["tokens"], {"input_tokens": 10, "output_tokens": 5, "total_tokens": 15})
        self.assertFalse(any(key.startswith("h3_") for key in rows["legacy"]))
        self.assertEqual(data["projects"][0]["usage"], {"turns": 1, "cost_usd": 0.002, "total_tokens": 15})

    def test_h3_durable_coverage_only_enriches_the_same_live_task(self):
        pid = self._create_project("Alpha")["id"]
        other = self._create_project("Beta")["id"]
        for task_id, coverage in (
            ("stale-live", 2), ("fresh-live", 0), ("same-coverage", 2), ("missing-live", 2),
            ("other-project", 2), ("other-channel", 2), ("other-total", 2), ("unrelated-kind", 2),
        ):
            self._add_history(pid, {
                **make_history_record(task_id, pid, status="failed"),
                **h3_fixture("fal", coverage, 2, durable=True),
            })
        same_coverage = h3_fixture("fal", 2, 2)
        same_coverage["h3_usage_estimate"]["estimated_cost_usd"] = 0.5
        live_cases = [
            ("stale-live", pid, h3_fixture("fal", 1, 2), h3_fixture("fal", 2, 2)),
            ("fresh-live", pid, h3_fixture("fal", 1, 2), h3_fixture("fal", 1, 2)),
            ("same-coverage", pid, same_coverage, h3_fixture("fal", 2, 2)),
            ("missing-live", pid, {}, h3_fixture("fal", 2, 2)),
            ("other-project", other, {}, {}),
            ("other-channel", pid, h3_fixture("media", 0, 2), h3_fixture("media", 0, 2)),
            ("other-total", pid, h3_fixture("fal", 1, 3), h3_fixture("fal", 1, 3)),
            ("unrelated-kind", pid, h3_fixture("fal", 1, 2), {}),
        ]
        with CANVAS_TASK_LOCK:
            for task_id, project_id, fields, _ in live_cases:
                CANVAS_TASKS[task_id] = {
                    "type": "project-video" if task_id == "unrelated-kind" else "project-online-image",
                    "project_id": project_id, "status": "running", **fields,
                }

        rows = {row["task_id"]: row for row in self.client.get("/api/global-tasks").json()["tasks"]}
        for task_id, project_id, _, expected in live_cases:
            row = rows[task_id]
            self.assertEqual(row["status"], "running")
            self.assertEqual(row["project_id"], project_id)
            self.assertIsNone(row["cost_usd"])
            self.assertIsNone(row["tokens"])
            self.assertEqual({key: val for key, val in row.items() if key.startswith("h3_")}, expected)

    def test_h3_public_fields_allow_valid_zero_but_not_invalid_or_private_data(self):
        pid = self._create_project("Alpha")["id"]
        live = {"type": "project-online-image", "project_id": pid, "status": "queued"}
        with CANVAS_TASK_LOCK:
            for task_id, changes in {
                "missing-tokens": {"input_image_tokens": None},
                "negative-count": {"output_image_tokens": -1},
                "bool-count": {"input_image_tokens": True},
                "string-count": {"input_image_tokens": "1"},
                "float-count": {"input_image_tokens": 1.0},
                "bad-cost": {"estimated_cost_usd": float("inf")},
                "unsafe-tokens": {"input_text_tokens": 2**53},
                "wrong-version": {"pricing_version": "unrecognized"},
                "bad-coverage": {"total_candidates": 2},
                "empty-coverage": {"total_candidates": 0, "known_candidates": 0},
            }.items():
                fields = h3_fixture("media", 1, 1)
                fields["h3_usage_estimate"].update(changes)
                CANVAS_TASKS[task_id] = {**live, **fields}
            CANVAS_TASKS["bad-channel"] = {**live, **h3_fixture("private-channel", 1, 1)}
            CANVAS_TASKS["partial"] = {**live, **h3_fixture("fal", 1, 2)}
            CANVAS_TASKS["partial"]["h3_usage_estimate"].update(estimated_cost_usd=3, input_text_tokens=1)
            zero = h3_fixture("fal", 1, 1, durable=True)
            zero_usage = {
                "estimated_cost_usd": 0, "input_text_tokens": 0, "input_image_tokens": 0, "output_image_tokens": 0,
            }
            zero["h3_usage_estimate"].update(zero_usage, response_key="private-key", actual_prompt="private-prompt")
            CANVAS_TASKS["zero"] = {**live, **zero, "result": {"url": "https://example.test/private-result"}}

        response = self.client.get("/api/global-tasks")
        self.assertEqual(response.status_code, 200, response.text)
        for private in ("h3_usage_observations", "request_key", "response_key", "private-"):
            self.assertNotIn(private, response.text)
        rows = {row["task_id"]: row for row in response.json()["tasks"]}
        self.assertNotIn("h3_channel", rows.pop("bad-channel"))
        self.assertEqual(rows.pop("partial")["h3_usage_estimate"], h3_fixture("fal", 1, 2)["h3_usage_estimate"])
        self.assertEqual(rows.pop("zero")["h3_usage_estimate"], {
            **h3_fixture("fal", 1, 1)["h3_usage_estimate"], **zero_usage,
        })
        for row in rows.values():
            self.assertEqual(row["h3_channel"], "media")
            self.assertNotIn("h3_usage_estimate", row)

    def test_status_project_and_limit_filters(self):
        p1 = self._create_project("Alpha")
        p2 = self._create_project("Beta")
        self._add_history(p1["id"], make_history_record("t1", p1["id"], status="succeeded"))
        self._add_history(p1["id"], make_history_record("t2", p1["id"], status="failed", error="x"))
        self._add_history(p2["id"], make_history_record("t3", p2["id"], status="cancelled"))
        failed = self.client.get("/api/global-tasks", params={"status": "failed"}).json()
        self.assertEqual([t["task_id"] for t in failed["tasks"]], ["t2"])
        active = self.client.get("/api/global-tasks", params={"status": "active"}).json()
        self.assertEqual(active["tasks"], [])
        only_p1 = self.client.get("/api/global-tasks", params={"project_id": p1["id"]}).json()
        self.assertEqual({t["task_id"] for t in only_p1["tasks"]}, {"t1", "t2"})
        limited = self.client.get("/api/global-tasks", params={"limit": 2}).json()
        self.assertLessEqual(len(limited["tasks"]), 2)

    def test_tasks_sorted_by_created_desc(self):
        p1 = self._create_project("Alpha")
        record_old = make_history_record("old", p1["id"])
        record_new = make_history_record("new", p1["id"])
        record_new["created_at"] = record_old["created_at"] + 5_000
        record_new["createdAt"] = record_new["created_at"]
        record_new["completed_at"] = record_new["created_at"] + record_new["runMs"]
        self._add_history(p1["id"], record_old)
        self._add_history(p1["id"], record_new)
        data = self.client.get("/api/global-tasks").json()
        self.assertEqual([t["task_id"] for t in data["tasks"]], ["new", "old"])


if __name__ == '__main__':
    unittest.main()
