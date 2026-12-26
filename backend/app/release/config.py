import hashlib
import json
import os
import re
from dataclasses import asdict, dataclass
from pathlib import Path
from urllib.parse import urlsplit

import psycopg


def number(name, default, maximum=10**12):
    value = int(os.getenv(name, str(default)))
    if not 1 <= value <= maximum:
        raise ValueError(name)
    return value


@dataclass(frozen=True)
class Limits:
    invites: int = 10
    minutes: int = 60
    summaries: int = 10
    running: int = 1
    queued: int = 5
    parallel: int = 1
    megabytes: int = 500
    seconds: int = 7200
    days: int = 7
    free_mb: int = 2048

    @classmethod
    def load(cls):
        return cls(
            number("INVITE_LIMIT", 10),
            number("ASR_MINUTES", 60),
            number("SUMMARY_LIMIT", 10),
            number("RUNNING_LIMIT", 1),
            number("QUEUE_LIMIT", 5),
            number("ASR_PARALLEL", 1),
            number("FILE_MIB", 500, 500),
            number("FILE_SECONDS", 7200, 7200),
            number("KEEP_DAYS", 7, 365),
            number("FREE_MIB", 2048),
        )


@dataclass(frozen=True)
class Model:
    endpoint: str
    model: str
    input_rate: int
    output_rate: int
    cap: int

    @property
    def local(self):
        return self.endpoint == "local://cpu"

    @property
    def policy(self):
        return hashlib.sha256(json.dumps(asdict(self), sort_keys=True).encode()).hexdigest()

    @classmethod
    def load(cls):
        if os.getenv("LLM_MODE", "off") == "off":
            return None
        if os.environ["LLM_MODE"] != "external":
            raise ValueError("Simulation is restricted to preview")
        endpoint = os.environ["LLM_ENDPOINT"].rstrip("/")
        url = urlsplit(endpoint)
        if (
            url.scheme != "https"
            or not url.hostname
            or url.netloc != url.hostname
            or not re.fullmatch(r"https://[a-z0-9.-]+(/[a-zA-Z0-9._-]+)*", endpoint)
        ):
            raise ValueError("Invalid approved endpoint")
        model = os.environ["LLM_MODEL"]
        if not re.fullmatch(r"[A-Za-z0-9/_.:-]{1,128}", model) or model.startswith("simulation"):
            raise ValueError("Invalid model")
        if os.environ.get("LLM_APPROVAL") != "APPROVED_FOR_CONSENTED_TEXT":
            raise ValueError("External provider is not approved")
        return cls(
            endpoint,
            model,
            number("INPUT_NANO_USD", 0, 10**7),
            number("OUTPUT_NANO_USD", 0, 10**7),
            number("GLOBAL_NANO_USD", 0),
        )


def connection(role):
    def connect():
        return psycopg.connect(
            user=role, connect_timeout=5, options="-c timezone=UTC -c statement_timeout=30000"
        )

    with connect() as db:
        ok = db.execute("""SELECT NOT rolsuper AND NOT rolbypassrls AND NOT rolcreaterole
                        AND current_database() LIKE 'lcs_beta%' FROM pg_roles WHERE rolname=current_user""").fetchone()
        if not ok or not ok[0]:
            raise RuntimeError("Unexpected deployment role or database")
        db.execute("SELECT 1 FROM summary_runs LIMIT 0")
    return connect


def media_dir():
    return Path(os.getenv("MEDIA_ROOT", "/data/media")).resolve()
