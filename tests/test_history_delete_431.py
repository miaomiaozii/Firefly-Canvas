"""#431: real project-store deletion, persisted history, and restoration."""
import tempfile
import unittest
from pathlib import Path

from firefly_projects import ProjectStore, ProjectStoreError


class OriginalHistory431(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = ProjectStore(Path(self.tmp.name) / 'projects', snapshot_delay=0)
        self.pid = self.store.create_project('history regression')['id']
        self.a, self.b, self.c = [self.store.import_media(
            self.pid, name.encode(), name + '.png', 'image/png', {'type': 'online_generation'}
        )['asset_id'] for name in ('a', 'b', 'c')]
        def image(asset, output):
            return {'asset_id': asset, 'kind': 'image', 'output_id': output}
        self.a1, self.a2, self.bi, self.ci = (image(self.a, 'output-' + 'a' * 32), image(self.a, 'output-' + 'b' * 32), image(self.b, 'output-' + 'c' * 32), image(self.c, 'output-' + 'd' * 32))
        nodes = [{'id': name + '-node', 'type': 'smart-image', 'images': outputs} for name, outputs in
                 [('one', [self.a1]), ('multi', [self.a2, self.bi]), ('other', [self.ci])]]
        history = [{'id': name, 'status': 'succeeded', 'result_node_id': name + '-node', 'outputs': outputs} for name, outputs in
                   [('one', [self.a1]), ('multi', [self.a2, self.bi]), ('other', [self.ci])]]
        self.store.apply_mutations(self.pid, [*[{'op': 'upsert_node', 'node': node} for node in nodes],
            {'op': 'set_canvas_meta', 'history': history}], base_revision=0)

    def canvas(self):
        return self.store.open_project(self.pid)['canvas']

    def test_occurrence_delete_restore_preserves_other_occurrences_and_reload(self):
        before = self.canvas()
        deleted = self.store.delete_generated_original(self.pid, self.a, base_revision=before['revision'],
            history_id='one', output_id=self.a1['output_id'], output_index=0)
        history = {r['id']: r for r in deleted['canvas']['history']}
        self.assertEqual(history['one']['status'], 'original_deleted')
        self.assertEqual(history['one']['outputs'], [])
        self.assertEqual([x['asset_id'] for x in history['multi']['outputs']], [self.a, self.b])
        self.assertEqual(self.canvas()['history'], deleted['canvas']['history'])
        restored = self.store.restore_deleted_original(self.pid, self.a, base_revision=deleted['canvas']['revision'],
            deletion_id=deleted['deleted']['deletion_id'])
        self.assertEqual({r['id']: r for r in restored['canvas']['history']}['one']['outputs'][0]['output_id'], self.a1['output_id'])
        self.assertEqual(self.canvas()['history'], restored['canvas']['history'])

    def test_batch_undo_does_not_overwrite_intervening_resize(self):
        before = self.canvas()
        batch = next(node for node in before['nodes'] if node['id'] == 'multi-node')
        batch.update(w=436, h=272, scale=0.8, _batchTotal=2, _generationAspect={'w': 3, 'h': 2})
        saved = self.store.apply_mutations(self.pid, [{'op': 'upsert_node', 'node': batch}],
                                          base_revision=before['revision'])
        deleted = self.store.delete_generated_original(self.pid, self.a, base_revision=saved['revision'],
            history_id='multi', output_id=self.a2['output_id'], output_index=0)
        remaining = next(node for node in deleted['canvas']['nodes'] if node['id'] == 'multi-node')
        self.assertEqual(remaining['_batchTotal'], 1)
        self.assertTrue(all(field not in remaining for field in ('w', 'h', 'scale')))
        remaining.update(w=310, h=190, _userSized=True)
        updated = self.store.apply_mutations(self.pid, [{'op': 'upsert_node', 'node': remaining}],
                                            base_revision=deleted['canvas']['revision'])
        restored = self.store.restore_deleted_original(self.pid, self.a, base_revision=updated['revision'],
            deletion_id=deleted['deleted']['deletion_id'])['canvas']
        node = next(node for node in restored['nodes'] if node['id'] == 'multi-node')
        self.assertEqual([image['output_id'] for image in node['images']], [self.a2['output_id'], self.bi['output_id']])
        self.assertEqual((node['_batchTotal'], node['w'], node['h'], node['_userSized']), (2, 310, 190, True))
        self.assertNotIn('scale', node)

    def test_project_wide_restore_keeps_order_and_intervening_history_changes(self):
        before = self.canvas()
        deleted = self.store.delete_generated_original_project_wide(self.pid, self.a, base_revision=before['revision'])
        history = deleted['canvas']['history']
        self.assertEqual([r['id'] for r in history], ['one', 'multi', 'other'])
        history[-1]['prompt'] = 'edited while deleted'
        history.insert(0, {'id': 'new', 'status': 'pending', 'outputs': []})
        self.store.apply_mutations(self.pid, [{'op': 'set_canvas_meta', 'history': history}],
            base_revision=deleted['canvas']['revision'])
        current = self.canvas()
        restored = self.store.restore_deleted_original_project_wide(self.pid, self.a, base_revision=current['revision'])
        result = restored['canvas']['history']
        self.assertEqual([r['id'] for r in result], [r['id'] for r in current['history']])
        by_id = {r['id']: r for r in result}
        self.assertIn('new', by_id)
        self.assertEqual(by_id['other']['prompt'], 'edited while deleted')
        self.assertEqual([x['asset_id'] for x in by_id['multi']['outputs']], [self.a, self.b])
        self.assertEqual(self.canvas()['history'], result)

    def test_project_wide_delete_restore_and_failure(self):
        before = self.canvas()
        with self.assertRaises(ProjectStoreError):
            self.store.delete_generated_original_project_wide(self.pid, 'missing', base_revision=before['revision'])
        self.assertEqual(self.canvas()['history'], before['history'])
        deleted = self.store.delete_generated_original_project_wide(self.pid, self.a, base_revision=before['revision'])
        history = {r['id']: r for r in deleted['canvas']['history']}
        self.assertEqual(history['one']['status'], 'original_deleted')
        self.assertEqual([x['asset_id'] for x in history['multi']['outputs']], [self.b])
        self.assertEqual(history['other'], next(r for r in before['history'] if r['id'] == 'other'))
        self.assertEqual(self.canvas()['history'], deleted['canvas']['history'])
        restored = self.store.restore_deleted_original_project_wide(self.pid, self.a, base_revision=deleted['canvas']['revision'])
        history = {r['id']: r for r in restored['canvas']['history']}
        self.assertEqual(history['one']['status'], 'succeeded')
        self.assertEqual([x['asset_id'] for x in history['multi']['outputs']], [self.a, self.b])
        self.assertEqual(self.canvas()['history'], restored['canvas']['history'])


if __name__ == '__main__':
    unittest.main()
