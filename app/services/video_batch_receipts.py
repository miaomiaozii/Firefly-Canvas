"""Private per-occurrence state for recoverable project video batches (#579)."""

from contextvars import ContextVar

VIDEO_BATCH_RECEIPT_REQUIRED = ContextVar('video_batch_receipt_required', default=False)
VIDEO_BATCH_KIND = 'video-poll-v1'


def new_video_batch(count):
    return {'kind': VIDEO_BATCH_KIND, 'slots': [{} for _ in range(count)]}


def is_video_batch(value):
    return isinstance(value, dict) and value.get('kind') == VIDEO_BATCH_KIND


def video_batch_pending(slot):
    return slot.get('task_id') and not (slot.get('output') or slot.get('published') or slot.get('failed'))


def video_batch_recoverable(batch):
    return any(video_batch_pending(slot) for slot in batch['slots'])


def video_batch_unpublished(batch):
    return [slot['output'] for slot in batch['slots'] if slot.get('output')]


def published_video_batch(batch):
    # Keep the original receipts until the whole batch settles. Published media
    # belongs to visible output occurrences and is no longer pinned by its slot.
    return {**batch, 'slots': [{**{k: v for k, v in slot.items() if k != 'output'}, 'published': True}
                               if slot.get('output') else slot for slot in batch['slots']]}
