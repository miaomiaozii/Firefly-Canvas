"""Produce frontend regression snapshots directly from the real project store."""
import copy
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from test_history_delete_431 import OriginalHistory431

def deleted_batch(case, count):
    project = case.store.create_project('batch output deletion')['id']
    images = [
        {'asset_id': case.store.import_media(
            project, f'batch-{i}'.encode(), f'batch-{i}.png', 'image/png', {'type': 'online_generation'},
        )['asset_id'], 'kind': 'image', 'width': 1200, 'height': 800}
        for i in range(count)
    ]
    node = {'id': 'batch', 'type': 'smart-image', 'images': copy.deepcopy(images), 'x': 24, 'y': 35,
            'w': 436 if count == 2 else 640, 'h': 272 if count == 2 else 428,
            '_batchTotal': count, '_generationAspect': {'w': 3, 'h': 2}, 'scale': 0.8}
    case.store.apply_mutations(project, [
        {'op': 'upsert_node', 'node': node},
        {'op': 'upsert_node', 'node': {'id': 'single', 'type': 'smart-image', 'images': [copy.deepcopy(images[-1])]}},
        {'op': 'set_canvas_meta', 'history': [{'id': 'batch-log', 'type': 'online-image', 'status': 'succeeded',
            'result_node_id': 'batch', 'outputs': images}]},
    ], base_revision=0)
    before = case.store.open_project(project)['canvas']
    first = before['history'][0]['outputs'][0]
    deleted = case.store.delete_generated_original(project, first['asset_id'], base_revision=before['revision'],
        history_id='batch-log', output_id=first['output_id'], output_index=0)
    reopened = type(case.store)(Path(case.tmp.name) / 'projects', snapshot_delay=0)
    try:
        cold = reopened.open_project(project)['canvas']
        restored = reopened.restore_deleted_original(project, first['asset_id'], base_revision=cold['revision'],
            deletion_id=deleted['deleted']['deletion_id'])['canvas']
    finally:
        reopened.close()
    return {'before': before, 'deleted': deleted['canvas'], 'cold': cold, 'restored': restored}


case = OriginalHistory431()
case.setUp()
try:
    if sys.argv[1:] == ['--batch-delete']:
        print(json.dumps({count: deleted_batch(case, count) for count in (2, 5)}))
        raise SystemExit(0)
    before = case.canvas()
    occurrence = case.store.delete_generated_original(case.pid, case.a, base_revision=before['revision'],
        history_id='one', output_id=case.a1['output_id'], output_index=0)
    restored = case.store.restore_deleted_original(case.pid, case.a, base_revision=occurrence['canvas']['revision'],
        deletion_id=occurrence['deleted']['deletion_id'])
    wide = case.store.delete_generated_original_project_wide(case.pid, case.a, base_revision=restored['canvas']['revision'])
    wide_restored = case.store.restore_deleted_original_project_wide(case.pid, case.a, base_revision=wide['canvas']['revision'])
    history_deleted = case.store.delete_history_record(case.pid, 'one', base_revision=wide_restored['canvas']['revision'])
    print(json.dumps({'before': before, 'occurrence': occurrence, 'restored': restored,
                      'wide': wide, 'wide_restored': wide_restored,
                      'history_deleted': {'ok': True, 'canvas': history_deleted}, 'asset': case.a}))
finally:
    case.doCleanups()
