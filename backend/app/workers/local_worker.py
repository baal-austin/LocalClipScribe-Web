"""Local test worker. Only manual text is supported in this milestone."""
import os
import time
from urllib.parse import urlsplit

from app.workers.queue import Queue


def main():
    import psycopg
    dsn = os.environ["TEST_DATABASE_URL"]
    parsed = urlsplit(dsn)
    if (parsed.scheme not in ("postgresql", "postgres") or parsed.hostname != "127.0.0.1"
            or parsed.path != "/localclipscribe_test" or parsed.query or parsed.fragment):
        raise ValueError("local disposable database required")

    def connect():
        conn = psycopg.connect(dsn)
        try:
            conn.execute("SET ROLE app_worker")
            conn.commit()
            return conn
        except BaseException:
            conn.close()
            raise

    queue = Queue(connect)
    while True:
        queue.recover()
        claim = queue.claim()
        if claim is None:
            time.sleep(1)
            continue
        queue.finish_text(claim)


if __name__ == "__main__":
    main()
