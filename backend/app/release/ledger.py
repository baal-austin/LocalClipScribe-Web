"""Durable outbox and conservative spending ledger. No automatic paid retries."""

import asyncio
import http.client
import os
import ssl
from dataclasses import dataclass
from time import monotonic
from urllib.parse import urlsplit
from uuid import UUID, uuid4

from app.core.domain import LLMOptions, Message
from app.core.execution import ExecutionContext
from app.core.provider_errors import ProviderError
from app.release.long_text import MAX_LOCAL, organize
from app.services.jobs import JobConflict, JobLimit, JobNotFound, JobRepository
from app.services.llm.openai_compatible import MAX_RESPONSE_BYTES, OpenAICompatibleLLM
from app.services.results import filename, source
from app.services.summaries import (
    INPUT,
    MAX_CHARS,
    OUTPUT,
    PROMPT,
    ConsentRequired,
    Content,
    TooLong,
    estimated_input,
)


def https(url, headers, body, timeout):
    # No redirect, proxy or cross-host credential forwarding.
    parsed = urlsplit(url)
    conn = http.client.HTTPSConnection(
        parsed.hostname, timeout=timeout, context=ssl.create_default_context()
    )
    try:
        conn.request("POST", parsed.path, body, headers)
        response = conn.getresponse()
        if response.status != 200:
            raise ValueError("Provider refused request")
        return response.read(MAX_RESPONSE_BYTES + 1)
    finally:
        conn.close()


@dataclass(frozen=True)
class Ticket:
    stamp: UUID
    owner: UUID
    job: UUID


def latest(db, owner, job):
    return db.execute(
        """SELECT id,state,model,endpoint,fingerprint,error_code FROM summary_runs
      WHERE user_id=%s AND job_id=%s ORDER BY consented_at DESC,id DESC LIMIT 1""",
        (owner, job),
    ).fetchone()


def output(db, owner, job, raw):
    row = db.execute(
        """SELECT d.body,r.model,r.endpoint FROM summary_runs r JOIN documents d
        ON d.user_id=r.user_id AND d.job_id=r.job_id AND d.kind='summary'
        AND d.source_fingerprint=r.fingerprint AND d.model_version=r.model
        WHERE r.user_id=%s AND r.job_id=%s AND r.state='completed' AND r.fingerprint=%s""",
        (owner, job, raw.fingerprint),
    ).fetchone()
    return (Content.model_validate_json(row[0]), row[1], row[2]) if row else None


def online(db, kind):
    return (
        db.execute(
            "SELECT 1 FROM worker_status WHERE kind=%s AND valid_until>clock_timestamp()", (kind,)
        ).fetchone()
        is not None
    )


class Ledger(JobRepository):
    durable = True

    def __init__(self, connect, model, limits):
        super().__init__(connect)
        self.model, self.limits = model, limits

    @property
    def maximum(self):
        return INPUT * self.model.input_rate + OUTPUT * self.model.output_rate if self.model else 0

    def status(self, owner, job):
        m = self.model
        with self._db(owner) as db:
            raw = source(db, owner, job)
            run = latest(db, owner, job)
            data = output(db, owner, job, raw)
            ready = bool(m and online(db, m.policy))
            state = run[1] if run else "idle"
            pending = state in ("queued", "running")
            if state == "completed" and not data:
                raise JobConflict()
            endpoint = data[2] if data else run[3] if pending else m.endpoint if m else None
            local = endpoint == "local://cpu"
            return {
                "mode": "local" if local else "external" if endpoint else "off",
                "external": bool(endpoint) and not local,
                "available": ready,
                "policy": m.policy if m else None,
                "model": data[1] if data else run[2] if pending else m.model if m else None,
                "endpoint": "local://gpu"
                if local and data and data[0].device == "gpu"
                else endpoint,
                "max_cost": self.maximum / 1e9,
                "state": state,
                "run": str(run[0]) if run else None,
                "version": raw.fingerprint,
                "content": data[0] if data else None,
                "chars": len(raw.body),
                "char_limit": MAX_LOCAL if local else MAX_CHARS,
                "input": estimated_input(raw.body),
                "input_limit": MAX_LOCAL * 4 + 1024 if local else INPUT,
                "output_limit": OUTPUT,
            }

    def export(self, owner, job):
        with self._db(owner) as db:
            raw = source(db, owner, job)
            result = output(db, owner, job, raw)
            if not result:
                raise JobNotFound()
            content, model, endpoint = result
            if endpoint == "local://cpu" and content.device == "gpu":
                endpoint = "local://gpu"
            return filename(raw.title, "摘要.txt"), content.plain(f"【{model} · {endpoint}】")

    def start(self, owner, job, request):
        m = self.model
        if not m or not (
            request.consent and (m.local or request.external_consent) and request.policy == m.policy
        ):
            raise ConsentRequired()
        with self._db(owner) as db:
            db.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", (str(owner),))
            raw = source(db, owner, job, lock=True)
            if raw.fingerprint != request.version or not online(db, m.policy):
                raise JobConflict()
            if (len(raw.body) > MAX_LOCAL if m.local else
                len(raw.body) > MAX_CHARS or estimated_input(raw.body)>INPUT):
                raise TooLong()
            run = latest(db, owner, job)
            if run and run[1] in ("running", "queued", "completed"):
                raise JobConflict()
            used = db.execute(
                """SELECT count(*) FROM summary_runs WHERE user_id=%s
                AND consented_at>=CASE WHEN to_regclass('public.quota_codes') IS NOT NULL THEN current_date::timestamptz ELSE date_trunc('day',now() AT TIME ZONE 'UTC') AT TIME ZONE 'UTC' END""",
                (owner,),
            ).fetchone()[0]
            from app.release.user_limits import limits_for
            maximum = limits_for(db,owner,(0,self.limits.summaries,0))[1]
            if used >= maximum or queued(db, owner) >= self.limits.queued:
                raise JobLimit()
            if (
                not m.local
                and not db.execute(
                    """UPDATE llm_budget SET committed=committed+%s
                WHERE NOT frozen AND committed+%s<=%s RETURNING id""",
                    (self.maximum, self.maximum, m.cap),
                ).fetchone()
            ):
                raise JobLimit()
            ticket = Ticket(uuid4(), owner, job)
            db.execute(
                """INSERT INTO summary_runs(id,user_id,job_id,fingerprint,policy,endpoint,
              model,input_rate,output_rate,reserved,state) VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,'queued')""",
                (
                    ticket.stamp,
                    owner,
                    job,
                    raw.fingerprint,
                    m.policy,
                    m.endpoint,
                    m.model,
                    m.input_rate,
                    m.output_rate,
                    self.maximum,
                ),
            )
            db.execute("UPDATE jobs SET summary_state='pending' WHERE id=%s", (job,))
            return ticket

    def cancel(self, owner, job, stamp):
        try:
            ticket = Ticket(UUID(stamp), owner, job)
        except ValueError:
            raise JobConflict() from None
        if not self.finish(ticket, "cancelled"):
            raise JobConflict()
        return {"state": "cancelled"}

    def claim(self, *, local_device=None):
        if not self.model:
            return
        with self.connection_factory() as db:
            db.execute("SELECT pg_advisory_xact_lock(780016)")
            if local_device:
                from app.release.compute import current
                if not current().permits("qwen", local_device):
                    return None
            row = db.execute(
                """SELECT r.id,r.user_id,r.job_id FROM summary_runs r
                JOIN jobs j ON j.id=r.job_id AND j.user_id=r.user_id
                WHERE r.state='queued' AND r.policy=%s AND j.deleted_at IS NULL AND j.state='completed'
                AND (SELECT count(*) FROM jobs t WHERE t.user_id=r.user_id AND t.state='running')+
                    (SELECT count(*) FROM summary_runs s WHERE s.user_id=r.user_id AND s.state='running')<%s
                ORDER BY r.consented_at LIMIT 1 FOR UPDATE OF j SKIP LOCKED""",
                (self.model.policy, self.limits.running),
            ).fetchone()
            if (
                row
                and db.execute(
                    """UPDATE summary_runs SET state='running',dispatched_at=clock_timestamp()
                        WHERE id=%s AND state='queued' RETURNING id""",
                    (row[0],),
                ).fetchone()
            ):
                db.execute("UPDATE jobs SET summary_state='running' WHERE id=%s", (row[2],))
                return Ticket(*row)

    def finish(self, ticket, state, content=None, usage=None):
        owner, job = ticket.owner, ticket.job
        with self._db(owner) as db:
            # Lock order is always parent, run, then global budget. A late usage
            # receipt may reconcile a cancelled run but must never publish content.
            db.execute("SELECT id FROM jobs WHERE id=%s AND user_id=%s FOR UPDATE", (job, owner))
            run = db.execute(
                """SELECT state,reserved,fingerprint,model,input_rate,output_rate,
                dispatched_at<clock_timestamp()-interval '90 seconds',input_tokens
                FROM summary_runs WHERE id=%s AND user_id=%s AND job_id=%s FOR UPDATE""",
                (ticket.stamp, owner, job),
            ).fetchone()
            if not run:
                return False
            if run[0] not in ("queued", "running"):
                if (
                    usage
                    and run[0] in ("cancelled", "uncertain")
                    and run[6] is not None
                    and run[7] is None
                ):
                    charge = usage.input_tokens * run[4] + usage.output_tokens * run[5]
                    db.execute(
                        """UPDATE llm_budget SET committed=committed-%s+%s,
                        frozen=frozen OR %s""",
                        (run[1], charge, charge > run[1]),
                    )
                    db.execute(
                        """UPDATE summary_runs SET input_tokens=%s,output_tokens=%s,
                        charged=%s WHERE id=%s""",
                        (usage.input_tokens, usage.output_tokens, charge, ticket.stamp),
                    )
                return False
            raw = source(db, owner, job, lock=True)
            if state == "completed" and (
                run[0] != "running" or run[2] != raw.fingerprint or run[6]
            ):
                state = "uncertain"
            charge = 0 if run[0] == "queued" or state == "unsent" else run[1]
            inp = out = None
            if usage:
                inp, out = usage.input_tokens, usage.output_tokens
                charge = inp * run[4] + out * run[5]
            if state == "completed":
                db.execute(
                    """INSERT INTO documents(id,user_id,job_id,kind,body,model_version,
                   source_fingerprint,usage_input_tokens,usage_output_tokens)
                   VALUES(%s,%s,%s,'summary',%s,%s,%s,%s,%s)""",
                    (uuid4(), owner, job, content.model_dump_json(), run[3], run[2], inp, out),
                )
            db.execute(
                """UPDATE llm_budget SET committed=committed-%s+%s,
                         frozen=frozen OR %s""",
                (run[1], charge, charge > run[1]),
            )
            if state == "unsent":
                state = "failed"
            db.execute(
                """UPDATE summary_runs SET state=%s,finished_at=clock_timestamp(),charged=%s,
                input_tokens=%s,output_tokens=%s,error_code=%s WHERE id=%s""",
                (
                    state,
                    charge,
                    inp,
                    out,
                    state if state in ("failed", "uncertain") else None,
                    ticket.stamp,
                ),
            )
            db.execute(
                "UPDATE jobs SET summary_state=%s WHERE id=%s",
                ({"completed": "completed", "cancelled": "skipped"}.get(state, "failed"), job),
            )
            return True

    def recover(self):
        with self.connection_factory() as db:
            rows = db.execute(
                """SELECT id,user_id,job_id,state FROM summary_runs
                WHERE (state='running' AND dispatched_at<clock_timestamp()-interval '90 seconds')
                   OR (state='queued' AND (consented_at<clock_timestamp()-interval '1 hour'
                       OR policy<>%s)) LIMIT 100""",
                (self.model.policy if self.model else "",),
            ).fetchall()
        for *args, state in rows:
            self.finish(Ticket(*args), "uncertain" if state == "running" else "failed")

    async def dispatch(self, ticket, *, transport=https, gpu_options=None):
        m = self.model
        key = os.environ.get("LLM_API_KEY")
        with self._db(ticket.owner) as db:
            raw = source(db, ticket.owner, ticket.job)
            dialogue = None
            if m.local and raw.media:
                rows = db.execute("""SELECT speaker_label,text FROM segments
                    WHERE user_id=%s AND document_id=%s ORDER BY ordinal""",
                    (ticket.owner, raw.doc)).fetchall()
                if any(name for name, _ in rows) and "".join(
                    "".join(line.split()) for _, line in rows
                ) == "".join(raw.body.split()):
                    dialogue = "\n".join(f"【{name or '未确定'}】{line}" for name, line in rows)
            active = db.execute(
                """SELECT 1 FROM summary_runs WHERE id=%s AND job_id=%s AND user_id=%s
                  AND fingerprint=%s AND policy=%s AND state='running'
                  AND dispatched_at>clock_timestamp()-interval '30 seconds'""",
                (ticket.stamp, ticket.job, ticket.owner, raw.fingerprint, m.policy),
            ).fetchone()
        if not active or (not m.local and not key):
            return self.finish(ticket, "unsent")
        usage = None
        try:
            if m.local:
                from app.release.qwen import complete

                from app.release.long_text import while_active
                def pulse():
                    with self.connection_factory() as db:
                        return db.execute("""UPDATE summary_runs SET dispatched_at=clock_timestamp()
                            WHERE id=%s AND user_id=%s AND job_id=%s AND state='running'
                            AND fingerprint=%s AND policy=%s AND endpoint='local://cpu'
                            AND dispatched_at>clock_timestamp()-interval '90 seconds' RETURNING id""",
                            (ticket.stamp,ticket.owner,ticket.job,raw.fingerprint,m.policy)).fetchone()
                if len(raw.body)>800 or dialogue:
                    work = organize(raw.body,complete,pulse,gpu_options,dialogue=dialogue)
                    content,usage = await while_active(work, pulse) if gpu_options is None else await work
                    return self.finish(ticket,"completed",content,usage)
                if gpu_options is None:
                    result = await while_active(asyncio.to_thread(complete, raw.body), pulse)
                else:
                    result = await asyncio.to_thread(complete, raw.body, gpu_options=gpu_options)
            else:
                client = OpenAICompatibleLLM(
                    endpoint=m.endpoint,
                    model=m.model,
                    api_key=key,
                    transport=transport,
                    timeout=45,
                    require_model_id=True,
                )
                ctx = ExecutionContext(ticket.owner, ticket.job, ticket.stamp, monotonic() + 45)
                result = await client.generate(
                    [Message("system", PROMPT), Message("user", raw.body)],
                    LLMOptions(m.model, OUTPUT),
                    ctx,
                )
            if not result.usage.input_tokens or not result.usage.output_tokens:
                raise ValueError("unknown billing")
            usage = result.usage
            if (
                usage.input_tokens > INPUT
                or usage.output_tokens > OUTPUT
                or result.finish_reason != "stop"
                or result.model_version != m.model
                or len(result.content) > 6000
            ):
                raise ValueError("invalid completion")
            content = Content.model_validate_json(result.content)
            if m.local:
                from app.release.long_text import grounded, safe_correction
                grounded(content, raw.body)
                if not safe_correction(raw.body, content.corrected):
                    content.corrected = raw.body
                    content.preserved = [1]
            content.device = ("gpu" if gpu_options is not None else "cpu") if m.local else None
            if "\x00" in content.plain() or "\x00" in (content.corrected or ""):
                raise ValueError("invalid output")
        except (TimeoutError, ValueError, OSError, http.client.HTTPException, ProviderError):
            return self.finish(ticket, "failed" if usage or m.local else "uncertain", usage=usage)
        return self.finish(ticket, "completed", content, usage)


def queued(db, owner):
    return db.execute(
        """SELECT (SELECT count(*) FROM jobs WHERE user_id=%s AND state='queued'
          AND deleted_at IS NULL)+(SELECT count(*) FROM summary_runs WHERE user_id=%s AND state='queued')""",
        (owner, owner),
    ).fetchone()[0]
