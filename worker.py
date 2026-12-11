#!/usr/bin/env python3
"""RQ worker entrypoint — the dedicated Railway worker service.

Boot sequence (order matters):
  1. env + logging + Sentry (worker exceptions must reach Sentry exactly
     like web ones — sentry-sdk's default integrations cover plain
     processes; the Flask integration is web-only on purpose).
  2. PRE-IMPORT the analysis stack + warm librosa's numba JIT in THIS
     parent process. RQ forks a work horse per job, and fork inherits the
     parent's memory — so the ~27s JIT (see gunicorn_conf.py, same
     contract) is paid once per deploy here, not once per job.
  3. Boot sweep: recover jobs orphaned by the previous deploy.
  4. Start (or restart) the self-rescheduling sweep chain THROUGH the
     queue (services/pipeline_jobs.py::run_sweep_loop — fork-isolated, so
     no db-touching threads live in this parent to share sockets with
     forked children).
  5. Block in rq.Worker.work(). The delayed retry / sweep-chain enqueues
     are served by the scheduler keeper (services/scheduler_keeper.py):
     one thread in the pool parent (or in the single-slot process) that
     polls for rq's scheduler lock every few seconds and releases it the
     moment this container drains, so a deploy never leaves delayed jobs
     waiting on rq's ten-minute maintenance tick.

Run: sh bin/railway-worker.sh (locates ffmpeg first, exactly like the
web entrypoint). Requires REDIS_URL; exits non-zero without it so
Railway shows a crisp crash instead of a silent idle service.
"""
from __future__ import annotations

import logging
import os
import sys
from typing import Any, ContextManager, Dict

try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass

# Same root configuration the web process now uses (2026-08-12). Shared
# rather than duplicated because PIPELINE_QUEUE_ENABLED decides which of the
# two services runs the pipeline, so a take's timing lines can land in either
# log — and "pipeline timing session=…" has to look the same in both.
from services.logging_setup import configure_logging  # noqa: E402

configure_logging()
logger = logging.getLogger("pipeline-worker")


def _enforce_secrets() -> None:
    """Same boot-time secret audit as the web service.

    The worker holds MORE dangerous credentials than the web process (it
    writes storage and runs the pipeline unattended), so a placeholder or
    truncated key here has to be just as fatal. Letting the worker start
    with a broken credential is worse than a crash: jobs get claimed,
    fail, and burn their retries.
    """
    from services.secrets import enforce_at_boot

    enforce_at_boot()

    # WHICH SNIPPET TABLE DOES *THIS* PROCESS SEE?
    #
    # The worker is a SEPARATE RAILWAY SERVICE (see the Procfile), and Railway
    # variables are PER-SERVICE. So SNIPPETS_TABLE can be set on the web
    # service and absent here — and this process is a snippet WRITER
    # (analysis_worker -> process_lab_recording -> create_charisma_snippets_
    # bulk), whose failures are swallowed by design. Mid-rename, that split is
    # invisible: the web app looks healthy while every job the worker
    # processes drops its snippets.
    #
    # app.py runs this same probe for the web service. The worker needs its
    # own copy precisely BECAUSE its environment is a different environment —
    # discovered 2026-08-10, when only the web service had been updated.
    #
    # Never fatal, unlike enforce_at_boot above: a wrong table name is
    # recoverable by setting a variable, and refusing to start would turn a
    # config fix into an outage. It is loud instead.
    try:
        from services.snippet_tables import check_at_boot as snippets_check
        snippets_check()
    except Exception as e:  # pragma: no cover — belt
        logger.warning("snippet table probe failed: %s", e)


def served_queue() -> str:
    """Which queue THIS container serves (WORKER_QUEUE).

    Default: the pipeline queue, so the existing worker service is unchanged
    by this variable never being set.

    ONE CONTAINER, TWO ROLES (#596). A bake runs the whole Manager for twenty
    to forty seconds and used to sit in the same line as `run_processing_job`
    — at one speaker that costs three seconds of queue wait, measured, and
    with several recording at once it would cost one person's take to warm
    another person's first open.

    A second Railway service running THIS SAME entrypoint with
    WORKER_QUEUE=<the bake queue> drains that lane instead. Reusing the
    entrypoint rather than writing a slim one is deliberate: fork-safe Redis
    and Supabase resets, the signal handling that keeps a deploy from
    SIGKILLing a live horse, Sentry, the boot secret audit — all of that was
    learned here the hard way, and a second implementation would relearn it.
    """
    from config import Config
    return Config.WORKER_QUEUE or _pipeline_queue_name()


def _pipeline_queue_name() -> str:
    from services import job_queue
    return job_queue.queue_name()


def serves_pipeline() -> bool:
    """Is this container the recording pipeline, or a side lane?

    A bake decodes no audio and sweeps no recording jobs, so a side-lane
    container skips the librosa JIT (~27s per deploy, and the resident memory
    that comes with it) and the pipeline sweeps. Both are correctness-neutral
    — the sweeps are idempotent and the JIT is a speed-up — but paying them in
    a container that will never transcribe is waste, and a sweep chain started
    from two services is two things to reason about instead of one.
    """
    return served_queue() == _pipeline_queue_name()


def worker_count() -> int:
    """How many jobs this container processes at once (WORKER_COUNT).

    Default 2: enough that recording while another take is mid-flight does
    not queue, which is the realistic near-term case. Each slot is a separate
    process holding its own copy of the analysis stack (~0.5-1 GB resident,
    plus the decoded PCM of whatever take it is on — a 60-minute take is
    ~230 MB), so RAM scales roughly linearly. Past ~4 slots, add REPLICAS
    instead: the claim CAS and the dedup index make replicas safe, and they
    fail independently.

    Set WORKER_COUNT=1 on a memory-tight container.
    """
    raw = (os.getenv("WORKER_COUNT") or "").strip()
    try:
        return max(1, int(raw)) if raw else 2
    except ValueError:
        return 2


def _init_sentry() -> None:
    try:
        import sentry_sdk
        from config import Config
        cfg = Config()
        if cfg.SENTRY_DSN:
            # Same sampling story as app.py: 1.0 meant a transaction per
            # job (and per queue poll), which burns the quota that error
            # capture depends on. Errors are still captured unsampled.
            sentry_sdk.init(
                dsn=cfg.SENTRY_DSN,
                traces_sample_rate=cfg.SENTRY_TRACES_SAMPLE_RATE,
                profiles_sample_rate=cfg.SENTRY_PROFILES_SAMPLE_RATE,
                environment=cfg.ENV,
                release=cfg.RELEASE_SHA or None,
                send_default_pii=False,
                max_request_body_size="never",
                # Same string cut as app.py (sentry-sdk 2.61 removed it).
                max_value_length=1024,
            )
            logger.info("sentry initialized (env=%s traces=%.3f)",
                        cfg.ENV, cfg.SENTRY_TRACES_SAMPLE_RATE)
    except Exception as e:
        logger.warning("sentry init skipped: %s", e)


def _warm_analysis_stack() -> None:
    """Import the pipeline modules + pay librosa's numba JIT once, here in
    the parent, so every forked work horse inherits them warm. Best-effort:
    an unwarmed worker degrades to a slow first job, never a crash."""
    try:
        import services.pipeline_jobs  # noqa: F401
        import services.analysis_worker  # noqa: F401
        import services.lab_recording  # noqa: F401
    except Exception as e:
        logger.warning("pipeline module pre-import failed: %s", e)
    try:
        import numpy as np
        import librosa

        y = np.zeros(16000, dtype="float32")
        librosa.feature.mfcc(y=y, sr=16000, n_mfcc=13)
        # tuning=0.0, as services/audio_metrics.py (see gunicorn_conf.py).
        librosa.feature.chroma_stft(y=y, sr=16000, tuning=0.0)
        logger.info("librosa numba JIT warmed (pid=%s)", os.getpid())
    except Exception as e:
        logger.warning("librosa warmup skipped: %s", e)


def _preflight() -> list:
    """Names of REQUIRED env vars that are missing.

    The worker shares the web service's whole config: it re-downloads the
    take from object storage, writes through services.db, and calls
    Whisper/LLMs itself. A missing SUPABASE_URL used to surface as a
    supabase traceback from a module import three frames deep, once per
    restart — this turns that into one actionable line naming what to set
    in the Railway service.
    """
    required = (
        "SUPABASE_URL",           # services.db — hard requirement
        "SUPABASE_SERVICE_ROLE_KEY",
        "OPENAI_API_KEY",         # Whisper + the analysis LLM calls
        "REDIS_URL",              # the broker
    )
    return [name for name in required if not (os.getenv(name) or "").strip()]


def main() -> int:
    _enforce_secrets()
    _init_sentry()

    missing = _preflight()
    if missing:
        logger.error(
            "missing required env var(s): %s — the worker service needs the "
            "SAME variables as the web service (Supabase, OpenAI, R2/storage, "
            "Resend) PLUS REDIS_URL and PIPELINE_QUEUE_ENABLED=1. In Railway: "
            "worker service → Variables. See docs/ASYNC-PIPELINE-QUEUE.md §3.",
            ", ".join(missing),
        )
        return 1

    from services import job_queue

    # for_worker=True: no socket read timeout. rq's dequeue is a BLOCKING
    # BLPOP that waits ~415s for a job, so a short socket_timeout aborts it
    # and rq quits ("Redis connection timeout") on a healthy broker.
    conn = job_queue.get_redis(for_worker=True)
    if conn is None:
        logger.error("REDIS_URL missing or broker unreachable — the worker "
                     "service cannot run without its broker.")
        return 1
    try:
        conn.ping()
    except Exception as e:
        logger.error("redis ping failed: %s", e)
        return 1

    # CONFIG-FIRST (docs/MIGRATIONS.md), and the worker needs it MORE than
    # the web service does. This is the container that computes and STORES
    # the bookmark set at the end of a run. With the flag off here and on
    # over there, the app looks healthy while every open recomputes from
    # scratch, because nothing was ever stored to serve.
    #
    # It was missing until 2026-09-22: the line went into `app.py`, which
    # this process never imports, so the one service whose setting is
    # invisible from outside was also the one that could not report it.
    try:
        from services.ideal_text_feedback_bake import _bake_enabled
        logger.info("stored bookmark set is %s",
                    "ON" if _bake_enabled() else "OFF")
    except Exception as e:
        logger.warning("stored bookmark set unreadable: %s", e)
    # CONFIG-FIRST for the gate flags (J1-4/B-1, audit 2026-09-22). The
    # worker needs this more than the web service, not less: it is the
    # container that WRITES the lineage, and its Phase-1 mode is invisible
    # from outside — the web one at least answers on a route. Same words as
    # app.py so one filter finds both.
    try:
        from services.gate_flags import gate_summary
        logger.info("gate flags %s", gate_summary())
    except Exception as e:
        logger.warning("gate flags unreadable: %s", e)

    if serves_pipeline():
        _warm_analysis_stack()
    else:
        logger.info(
            "side lane '%s': skipping the audio warmup and the pipeline "
            "sweeps — this container decodes no audio", served_queue())
        return _run_side_lane(conn)

    # Recover whatever the previous deploy orphaned, then keep a sweep
    # chain alive through the queue itself.
    from services import pipeline_jobs
    try:
        counts = pipeline_jobs.sweep_stale_jobs()
        logger.info("boot sweep: %s", counts)
    except Exception as e:
        logger.warning("boot sweep failed: %s", e)
    try:
        from services.confident_moment_delivery_worker import (
            _CONFIDENT_MOMENT_BOOT_SWEEP_TOKEN,
            sweep_due_confident_moment_deliveries,
        )
        sweep_due_confident_moment_deliveries(
            _boot_token=_CONFIDENT_MOMENT_BOOT_SWEEP_TOKEN
        )
    except Exception as e:
        logger.warning("confident-moment boot sweep failed: %s", e)
    # ONE CHAIN, NOT ONE PER BOOT. run_sweep_loop re-enqueues itself in a
    # `finally`, so a chain never ends — and this used to start a fresh one
    # every boot. Ten restarts left ten immortal chains sweeping in parallel,
    # which is what "eleven sweeps in four seconds" was: not a hot loop,
    # eleven accumulated chains coming due together.
    #
    # The lease value is the chain's IDENTITY (handoff 2026-08-10 §6.5): the
    # chain carries this id through every re-enqueue and re-arms only while
    # the key still holds it, so an accumulated duplicate drains itself
    # within one interval instead of renewing a shared flag forever. A dead
    # chain's key expires and the next boot takes over.
    try:
        import uuid as _uuid
        interval = pipeline_jobs.sweep_interval_seconds()
        chain_id = _uuid.uuid4().hex
        if job_queue.acquire_sweep_lease(
                chain_id,
                ttl_seconds=interval * pipeline_jobs.SWEEP_LEASE_INTERVALS):
            job_queue.enqueue(pipeline_jobs.SWEEP_LOOP_PATH, chain_id,
                              delay_seconds=interval)
            logger.info("sweep chain %s started (every %ss)",
                        chain_id, interval)
        else:
            logger.info("sweep chain already running elsewhere — not starting "
                        "a second")
    except Exception as e:
        logger.warning("sweep chain start failed: %s", e)

    # The Confidence Classification producer (G-6, audit 2026-09-22). One
    # line, every boot, saying what MLC2_CONFIDENCE_CUTOVER_MODE resolved to
    # in THIS container and whether a producer chain was started. Under
    # `founder_canary`, the deployed mode since the flip of 2026-09-29, the
    # chain starts for the ring's one eligible person; `dark` started nothing
    # and touched no broker key. The constant changes only by a reviewed code
    # change.
    try:
        from services.mlc2_confidence_frame_factory import (
            start_confidence_producer_chain,
        )
        logger.info("confidence producer %s", start_confidence_producer_chain())
    except Exception as e:
        logger.warning("confidence producer chain start failed: %s", e)

    slots = worker_count()
    if slots == 1:
        logger.info("worker starting on queue '%s' (1 slot, job timeout %ss)",
                    served_queue(), job_queue.job_timeout_seconds())
        _run_worker_loop(conn, with_scheduler=True)
        return 0

    logger.info("worker starting on queue '%s' (%d slots, job timeout %ss)",
                served_queue(), slots,
                job_queue.job_timeout_seconds())
    return _run_worker_pool(slots)


def _run_side_lane(conn) -> int:
    """Serve a non-pipeline queue in one slot, with its own scheduler.

    One slot because a bake is the only thing queued here and a second
    concurrent Manager run on one container buys nothing. A SCHEDULER since
    the rebake after answers (F3, 2026-10-08): it is a delayed job
    (`enqueue_in`, the debounce window), and rq's scheduler only moves due
    jobs for the queues its own worker serves — the pipeline worker's never
    looks at this one, so without it a delayed bake here would never run.
    rq guards the scheduler with a per-queue lock, so this is one per queue.
    """
    logger.info("worker starting on queue '%s' (side lane, 1 slot, job "
                "timeout %ss)", served_queue(), _job_timeout())
    _run_worker_loop(conn, with_scheduler=True)
    return 0


def _job_timeout() -> int:
    from services import job_queue
    return job_queue.job_timeout_seconds()


def _traced_worker_class():
    """An rq Worker that binds the queued job's request id before running it.

    The web request that queued the job put its id in ``job.meta``
    (services/job_queue.py); binding it here puts the same id on every log
    line the job writes, so one id follows a Take from upload to worker.

    A Take's job also gets its database connections opened at its first
    moment (``_warm_for``).
    """
    from rq import Worker

    from services.request_context import bind_from_job_meta

    class TracedWorker(Worker):
        def perform_job(self, job, queue):  # noqa: D401 - rq hook
            bind_from_job_meta(getattr(job, "meta", None))
            with _warm_for(job):
                return super().perform_job(job, queue)

    return TracedWorker


def _warm_for(job: Any) -> ContextManager[None]:
    """Hold database connections open while a Take's job runs (loading
    times, 2026-11-05).

    rq runs every job in a process forked for it, whose database pool starts
    empty (the slot reset its client after its own fork and never reads), so
    each Take's processing used to open its connections as it went, about a
    second for each new one (services/warm_connections.py), the first time
    its stages fanned out. Now the job opens them side by side with its own
    first reads and keeps them until it ends; it never waits for them.

    How many: the widest group the pipeline reads in at once,
    ``services.parallel.MAX_WORKERS``; the job's own thread, waiting on that
    group, brings one more. Only the Take's job: nothing else a speaker waits
    on runs here at that width. Never raises: without it the job is only
    colder.
    """
    from contextlib import nullcontext
    try:
        from services.pipeline_jobs import TASK_PATH
        if getattr(job, "func_name", None) != TASK_PATH:
            return nullcontext()
        from services import warm_connections
        from services.parallel import MAX_WORKERS
        return warm_connections.held_warm(MAX_WORKERS)
    except Exception:  # noqa: BLE001 -- a cold job is slower, never broken
        logger.warning("worker: connections not warmed for job", exc_info=True)
        return nullcontext()


def _run_worker_loop(conn, *, with_scheduler: bool) -> None:
    """Block in one rq worker. Never returns until the worker stops.

    with_scheduler: serve enqueue_in (delayed retries, the sweep chain, the
    debounced rebake) from THIS process, through the scheduler keeper, never
    rq's own ``work(with_scheduler=True)``: that asks for the scheduler lock
    once at boot and again ten minutes later, so a container deployed while
    the previous one still held the lock moved no delayed job for up to ten
    minutes (services/scheduler_keeper.py has the reading of rq's source).
    """
    from rq import Queue

    q = Queue(served_queue(), connection=conn)
    worker = _traced_worker_class()([q], connection=conn)
    keeper = None
    if with_scheduler:
        keeper = _start_scheduler_keeper(
            conn,
            # rq sets this when a warm shutdown arrives mid-job; releasing
            # the lock then, not after the drain, hands the scheduler to the
            # next container while this one finishes its horse.
            draining=lambda: bool(getattr(worker, "_stop_requested", False)),
        )
    try:
        worker.work(with_scheduler=False)
    finally:
        if keeper is not None:
            keeper.stop()


def _start_scheduler_keeper(conn, *, draining):
    """The one scheduler this container runs for its queue (see
    services/scheduler_keeper.py). Best-effort: a keeper that cannot start
    leaves the queue as it was before, with no scheduler; the web-boot sweep
    and POST /v2/internal/jobs/sweep remain the backstops."""
    try:
        from services.scheduler_keeper import SchedulerKeeper

        keeper = SchedulerKeeper([served_queue()], conn, draining=draining)
        keeper.start()
        logger.info("scheduler keeper started for queue '%s' (pid=%s)",
                    served_queue(), os.getpid())
        return keeper
    except Exception as e:
        logger.error("scheduler keeper failed to start: %s — delayed jobs "
                     "on '%s' will not move until a keeper runs",
                     e, served_queue(), exc_info=True)
        return None


def _worker_child(slot: int) -> None:
    """Entrypoint for one forked slot.

    The FIRST thing it does is drop the inherited Redis connection: pools are
    not fork-safe, and siblings sharing the parent's socket would interleave
    their replies. Everything expensive (imports, the numba JIT) is inherited
    warm from the parent — that is the whole reason to fork rather than spawn.
    """
    import signal

    # Drop the POOL's signal handlers, which fork handed us. They close over
    # the parent's process table, so running one here raises "can only test a
    # child process" and takes the slot down on every shutdown. Back to
    # default until rq installs its own graceful handlers in work().
    signal.signal(signal.SIGTERM, signal.SIG_DFL)
    signal.signal(signal.SIGINT, signal.SIG_DFL)

    from services import job_queue as jq
    jq.reset_connections()
    # The DB client is fork-inherited too, and for the same reason: `db =
    # DatabaseService()` runs at import, and the parent touches Supabase
    # (warm-up, boot sweep) BEFORE forking. Two slots sharing one TLS session
    # corrupt each other — SSLV3_ALERT_BAD_RECORD_MAC / "EOF occurred in
    # violation of protocol" — and every DB call in this slot swallows the
    # error and returns nothing, so the slot looks alive and does no work.
    try:
        from services.db import db as _db
        _db.reset_connections()
    except Exception as e:
        logger.error("slot %d: db connection reset failed (%s) — this slot "
                     "shares the parent's TLS socket and its reads will "
                     "corrupt", slot, e)
    # On the direct database path (N787) every job forks from this slot:
    # read the functions' shapes once here, so each job starts with them
    # instead of asking for each function it calls. Never raises.
    from services import db_postgres
    db_postgres.prewarm()

    conn = jq.get_redis(for_worker=True)
    if conn is None:
        logger.error("slot %d: no broker connection", slot)
        return
    logger.info("slot %d listening (pid=%s)", slot, os.getpid())
    # No scheduler in a slot: the pool parent keeps it (see _run_worker_pool),
    # because it is the one process that is always awake and never blocked
    # in a job or a dequeue, and it is the one that hears the deploy signal.
    _run_worker_loop(conn, with_scheduler=False)


def _run_worker_pool(slots: int) -> int:
    """Fork N worker slots and keep them alive.

    A slot that dies (OOM, a killed work horse taking its parent down, an rq
    shutdown) is restarted, so losing one slot degrades throughput instead of
    silently halving it forever. SIGTERM — how Railway ends a deploy — stops
    the pool cleanly rather than orphaning children.
    """
    import multiprocessing
    import signal

    ctx = multiprocessing.get_context("fork")  # inherit the warmed stack
    procs: Dict[int, Any] = {}
    stopping = {"flag": False}

    def _stop(signum, _frame):
        _request_pool_stop(stopping, procs, signum)

    signal.signal(signal.SIGTERM, _stop)
    signal.signal(signal.SIGINT, _stop)

    for slot in range(slots):
        p = ctx.Process(target=_worker_child, args=(slot,),
                        name=f"pipeline-slot-{slot}", daemon=False)
        p.start()
        procs[slot] = p

    # The queue's scheduler lives HERE, after the slots are forked: this
    # process is never busy with a job or blocked in a dequeue, and the
    # deploy signal lands here first, so the lock is released within one
    # poll of SIGTERM and the next container's keeper takes it at once.
    # The keeper dials its own Redis connection; no socket is shared with
    # the slots.
    from services import job_queue as _jq
    keeper = _start_scheduler_keeper(
        _jq.get_redis(for_worker=True),
        draining=lambda: stopping["flag"],
    )

    while not stopping["flag"]:
        for slot, p in list(procs.items()):
            p.join(timeout=1)
            if stopping["flag"]:
                break
            if not p.is_alive():
                logger.warning("slot %d died (exit %s) — restarting",
                               slot, p.exitcode)
                fresh = ctx.Process(target=_worker_child, args=(slot,),
                                    name=f"pipeline-slot-{slot}", daemon=False)
                fresh.start()
                procs[slot] = fresh
    # Railway sends the deployment signal to the whole process group.  Each
    # RQ slot therefore already received its first SIGTERM and is performing
    # a *warm* shutdown.  Sending p.terminate() from the pool handler as well
    # used to be a second SIGTERM: RQ correctly interpreted it as a cold
    # shutdown and SIGKILLed the active recording horse.  Give the slots one
    # drain window before intervening.  The delayed fallback still handles a
    # platform that signals PID 1 only, without turning an ordinary rollout
    # into an immediate recording interruption.
    if keeper is not None:
        keeper.stop()
    for p in procs.values():
        p.join(timeout=30)
    for p in procs.values():
        if p.is_alive():
            logger.warning("slot pid=%s did not receive the deployment "
                           "signal — terminating after drain window", p.pid)
            p.terminate()
            p.join(timeout=5)
    return 0


def _request_pool_stop(stopping: dict, procs: Dict[int, Any], signum: int) -> None:
    """Record a pool shutdown without double-signalling its RQ children.

    This tiny seam is deliberately testable: a regression here strands the
    product at the initial processing percentage during every deployment.
    """
    stopping["flag"] = True
    logger.info("received signal %s — draining %d slot(s)",
                signum, len(procs))


if __name__ == "__main__":
    sys.exit(main())
