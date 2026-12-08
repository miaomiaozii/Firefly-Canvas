"""Positive synchronization budget for the batch tests, not a product deadline."""
import time

# #672: Give fixture signals and settlement headroom under shard load without
# adding time to a successful wait. Liveness assertions keep their own limits.
BATCH_WAIT_SECONDS = 30


def wait_for_batch(wait):
    return wait(timeout=BATCH_WAIT_SECONDS)


def batch_poll_attempts(*, timeout=BATCH_WAIT_SECONDS, interval=0.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        yield
        if interval:
            remaining = deadline - time.monotonic()
            if remaining > 0:
                time.sleep(min(interval, remaining))
