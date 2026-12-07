import assert from 'node:assert/strict';
import test from 'node:test';
import {evaluate} from './harness.mjs';
import {Element} from './history-dom-493.mjs';
import {editor} from './smart-human-handlers-harness-392.mjs';

const startedAt = 1_790_000_000_000;

function fixture() {
    const {ctx} = editor([]);
    const stage = (log, sinceStart) => {
        evaluate(ctx, `Date.now = () => ${startedAt + sinceStart}`);
        const card = new Element();
        card.innerHTML = ctx.smartHistoryLogCardHtml({id: 'clock', created_at: startedAt, ...log}, 0);
        return card.querySelector('.generation-stage-progress');
    };
    return {stage};
}

const progress = {phase: 'provider_generating', label: 'Model generation', started_at: startedAt, elapsed_ms: 1000};
const label = stage => stage.getAttribute('aria-label');

test('a failed history stage keeps its recorded duration while a pending stage grows across a five-second redraw', () => {
    const {stage} = fixture();
    const failed = {status: 'failed', completed_at: startedAt + 3000, progress};
    const pending = {status: 'pending', progress};
    const samples = log => [10_000, 15_000].map(now => label(stage(log, now)).split(' · ').at(-1));
    assert.deepEqual(samples(failed), ['3s', '3s']);
    assert.deepEqual(samples(pending), ['10s', '15s']);
    assert.equal(stage(failed, 15_000).querySelector('.generation-stage-copy').querySelector('span').textContent, '3s');
});

test('cancelled stages use recorded duration and failure timestamps can come from the receipt', () => {
    const {stage} = fixture();
    const cancelled = {status: 'cancelled', progress};
    const failed = {status: 'failed', failed_at: startedAt + 4000, progress};
    assert.equal(label(stage(cancelled, 15_000)), 'Model generation · 1s');
    assert.match(label(stage(failed, 15_000)), / · 4s$/);
});

test('terminal stages omit untrustworthy durations without hiding the phase', () => {
    const {stage} = fixture();
    const record = {status: 'failed', completed_at: startedAt - 1};
    for(const elapsed_ms of [undefined, null, '', -1, Infinity]) {
        const failure = stage({...record, progress: {...progress, elapsed_ms}}, 15_000);
        const copy = failure.querySelector('.generation-stage-copy');
        assert.equal(label(failure), copy.querySelector('strong').textContent);
        assert.equal(copy.querySelector('span'), null);
        assert.equal(failure.getAttribute('data-phase'), 'provider_generating');
    }
    assert.match(label(stage({...record, progress: {...progress, elapsed_ms: 0}}, 15_000)), / · 0s$/);
});
