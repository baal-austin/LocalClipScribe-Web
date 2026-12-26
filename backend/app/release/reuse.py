"""Per-provider RAM cache. Only machine output after a successful fenced commit."""

from collections import OrderedDict
from time import monotonic


class LinkedMedia:
    def __init__(self, engine=None):
        self.engine = engine
        self.entries = OrderedDict()

    def key(self, queue, claim, verified_sha):
        # Both accounts must independently supply all bytes. A URL, filename or
        # client-supplied digest alone can never look up a transcript.
        with queue.connect() as db:
            row = db.execute(
                """SELECT original_filename FROM assets
                WHERE user_id=%s AND id=%s AND sha256=%s AND state='ready'""",
                (claim.user_id, claim.asset_id, verified_sha),
            ).fetchone()
        if row and row[0].startswith("linked-media."):
            return verified_sha

    def get(self, key):
        item = self.entries.get(key)
        if item and monotonic() < item[0]:
            return item[1]
        self.entries.pop(key, None)

    def save(self, key, result):
        if not key or len(result.text) > 200000 or len(result.segments) > 10000:
            return
        self.entries[key] = (monotonic() + 3600, result)
        while len(self.entries) > 16:
            self.entries.popitem(last=False)
