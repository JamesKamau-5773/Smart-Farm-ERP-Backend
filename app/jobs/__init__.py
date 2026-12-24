"""Scheduled jobs, run by Render Cron Jobs as ``flask jobs run <name>`` (no worker needed).

Every job plugs into this one framework:

* the registry (``register`` / ``get_job`` / ``all_jobs``) names it and says what it does;
* the runner (app/jobs/runner.py) takes a Postgres advisory lock per job name, so the same
  job never runs twice at once (a second run is recorded as ``skipped``), and records every
  run in ``job_runs`` with its status, summary and error.

A job is a function ``run(now) -> dict``: it does its work, commits it, and returns a summary
with no personal data in it. ``now`` comes from the runner (app/utils/clock.py), so tests can
pass a fixed time.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Callable, Dict, List


@dataclass(frozen=True)
class Job:
    name: str
    description: str
    schedule: str  # When render.yaml runs it, for people reading `flask jobs list`.
    run: Callable[[datetime], dict]


_REGISTRY: Dict[str, Job] = {}


class UnknownJob(LookupError):
    pass


def register(job: Job) -> Job:
    if job.name in _REGISTRY:
        raise ValueError(f'A job named {job.name!r} is already registered.')
    _REGISTRY[job.name] = job
    return job


def get_job(name: str) -> Job:
    _load_jobs()
    try:
        return _REGISTRY[name]
    except KeyError:
        raise UnknownJob(f'No job named {name!r}. Known jobs: {", ".join(sorted(_REGISTRY)) or "none"}.')


def all_jobs() -> List[Job]:
    _load_jobs()
    return [_REGISTRY[name] for name in sorted(_REGISTRY)]


def _load_jobs() -> None:
    # Importing the job modules registers them.
    from app.jobs import demo_refresh, drying_reminders, idempotency_cleanup  # noqa: F401
