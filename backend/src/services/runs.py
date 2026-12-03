import logging

from fastapi import HTTPException
from redis.exceptions import RedisError
from sqlalchemy import select

from src.business.profile import PROFILE
from src.config.settings import Session, redis
from src.constants.workflow import Stage
from src.models.run import Run
from src.schemas.resources import run_view
from src.services import datasets
from src.services.audit import record

WAKE_KEY = "workbench:wake"
logger = logging.getLogger(__name__)


def require(db, run_id):
    run = db.get(Run, run_id)
    if run is None:
        raise HTTPException(404, "计算单不存在。")
    return run


def list_runs():
    with Session() as db:
        return [run_view(run) for run in db.scalars(select(Run).order_by(Run.created_at.desc(), Run.id.desc()))]


def _check_limit(value):
    control = PROFILE["routing"]["parameter"]
    if value is None:
        return control["default"]
    if not control["min"] <= value <= control["max"]:
        raise HTTPException(422, f"「{control['label']}」超出允许范围。")
    return value


def _check_tail(value):
    control = PROFILE["parameter"]
    if not control["min"] <= value <= control["max"]:
        raise HTTPException(422, f"「{control['label']}」超出允许范围。")


def _wake(run_id):
    try:
        with redis.pipeline() as commands:
            commands.lpush(WAKE_KEY, run_id)
            commands.ltrim(WAKE_KEY, 0, 99)
            commands.execute()
    except RedisError:
        logger.warning("Redis wake signal failed for %s. Worker will poll the database.", run_id)


def submit(body, actor):
    _check_tail(body.parameter)
    limit = _check_limit(body.error_limit)
    with Session.begin() as db:
        datasets.require(db, body.dataset_id)
        run = Run(
            dataset_id=body.dataset_id, label=body.label, parameter=body.parameter,
            error_limit=limit, actor=actor,
        )
        db.add(run)
        db.flush()
        record(db, actor, "run_queued", run.id)
        response = run_view(run)
    _wake(run.id)
    return response


def recompute(run_id, body, actor):
    """Queue a held-connector recompute against a newer dataset version."""
    with Session.begin() as db:
        parent = require(db, run_id)
        if parent.status != Stage.SUCCEEDED.value:
            raise HTTPException(409, "原计算单成功后才能重算待核件。")
        datasets.require(db, body.dataset_id)
        parameter = parent.parameter if body.parameter is None else body.parameter
        _check_tail(parameter)
        limit = parent.error_limit if body.error_limit is None else body.error_limit
        limit = _check_limit(limit)
        run = Run(
            dataset_id=body.dataset_id, parent_run_id=parent.id,
            label=f"{parent.label}（待核重算）", parameter=parameter,
            error_limit=limit, actor=actor,
        )
        db.add(run)
        db.flush()
        record(db, actor, "run_recompute_queued", run.id)
        response = run_view(run)
    _wake(run.id)
    return response
