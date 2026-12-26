"""Standalone trusted-client library; not imported by any existing Worker/API."""

from .auth import client_auth, load_key
from .winpipe import PIPE_CLIENT_ACCESS, Pipe, checked_sids, current_sid, validate_acl


def connect(key_path, server_sids, *, worker=None, timeout=2, client_nonce=None, max_requests=32):
    server_sids = checked_sids(server_sids)
    key = load_key(key_path, server_sids | {current_sid()}, server_sids)
    pipe = Pipe.client(key.installation, timeout)
    try:
        validate_acl(
            pipe.handle, server_sids | {current_sid(), "S-1-5-18"}, server_sids, PIPE_CLIENT_ACCESS
        )
        session = client_auth(pipe, key, server_sids, worker, timeout, client_nonce, max_requests)
        return session
    except BaseException:
        pipe.close()
        raise
