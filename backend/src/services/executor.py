import json
import logging
import math
from datetime import timedelta

from sqlalchemy import and_, or_, select, update

from src.business.algorithm import analyze
from src.business.profile import PROFILE
from src.business.recompute import recompute_held
from src.config.settings import ARTIFACTS, Session
from src.constants.workflow import Stage
from src.models.base import new_id, utcnow
from src.models.dataset import Dataset
from src.models.run import Run
from src.services.audit import record
from src.services.exports import flatten_row, result_keys
from src.utils.csv_data import render_csv

log = logging.getLogger(__name__)
LEASE = timedelta(minutes=10)
MAX_ATTEMPTS = 3


def claim():
    expired = utcnow() - LEASE
    stale = and_(Run.status == Stage.RUNNING.value, Run.started_at < expired)
    available = or_(Run.status == Stage.QUEUED.value, stale)
    with Session.begin() as db:
        exhausted = db.scalars(select(Run).where(stale, Run.attempts >= MAX_ATTEMPTS).with_for_update(skip_locked=True))
        for run in exhausted:
            run.status = Stage.FAILED.value
            run.error = "后台任务多次中断。请提交新的计算单。"
            run.finished_at = utcnow()
            record(db, "worker", "run_failed", run.id)
        run = db.scalar(
            select(Run).where(available, Run.attempts < MAX_ATTEMPTS)
            .order_by(Run.created_at, Run.id).limit(1).with_for_update(skip_locked=True)
        )
        if run is None:
            return None
        run.status = Stage.RUNNING.value
        run.lease = new_id()
        run.started_at = utcnow()
        run.attempts += 1
        dataset = db.get(Dataset, run.dataset_id)
        parent = db.get(Run, run.parent_run_id) if run.parent_run_id else None
        return run.id, run.lease, run.parameter, run.error_limit, dataset.rows, _parent_payload(parent)


def _parent_payload(parent):
    if parent is None:
        return None
    return {
        "id": parent.id,
        "dataset_id": parent.dataset_id,
        "result": parent.result,
    }


def verify_result(result):
    if not result["rows"]:
        raise ValueError("当前参数没有得到可交接的结果。请检查数据并调整参数。")
    samples = set()
    chart = PROFILE["chart"]["key"]
    for row in result["rows"]:
        if not set(result_keys()).issubset(row) or row["sample_id"] in samples:
            raise ValueError("算法结果包含重复样本或缺少导出列。")
        if row.get("status") != "held":
            if not isinstance(row[chart], (float, int)) or not math.isfinite(row[chart]):
                raise ValueError("算法结果包含无效的图表数值。")
        samples.add(row["sample_id"])
    json.dumps(result, ensure_ascii=False, allow_nan=False)
    return result


def _write_artifact(run_id, lease, result):
    artifact = f"{run_id}-{lease}.csv"
    path = ARTIFACTS / artifact
    temporary = path.with_suffix(".tmp")
    temporary.write_text(
        "﻿" + render_csv([flatten_row(row) for row in result["rows"]], result_keys(), protect=True),
        encoding="utf-8",
    )
    temporary.replace(path)
    return artifact


def execute(job):
    run_id, lease, parameter, error_limit, rows, parent = job
    artifact = None
    result = None
    error = None
    try:
        if parent is None:
            result = verify_result(analyze(rows, parameter, error_limit))
            artifact = _write_artifact(run_id, lease, result)
        else:
            # A late-pairing recompute only touches previously held rows; no new
            # handoff is created and the original review remains authoritative.
            merged = verify_result(recompute_held(rows, parameter, parent["result"], error_limit))
            # The recompute is recorded as its own auditable run, but the parent
            # run absorbs the resolved rows so its handoff stays the single sheet.
            result = merged
            artifact = _write_artifact(run_id, lease, result)
    except ValueError as exc:
        error = str(exc)
    except Exception:
        log.exception("Run %s failed", run_id)
        error = "计算或导出失败。请检查输入并重新提交。"
    if error:
        result = None
    stage = Stage.FAILED.value if error else Stage.SUCCEEDED.value
    with Session.begin() as db:
        change = db.execute(update(Run).where(Run.id == run_id, Run.lease == lease, Run.status == Stage.RUNNING.value).values(
            status=stage, result=result, artifact=artifact if not error else None, error=error, finished_at=utcnow(),
        ))
        if change.rowcount and parent is not None and not error:
            _absorb(db, parent["id"], result)
        if change.rowcount:
            record(db, "worker", f"run_{stage}", run_id)
    if artifact and (error or not change.rowcount):
        (ARTIFACTS / artifact).unlink(missing_ok=True)


def _absorb(db, parent_id, result):
    """Copy resolved rows back onto the parent run without touching its review.

    Only the parent's ``held`` rows are replaced.  Already dispatched rows and
    the parent's sign-off remain untouched, so a retry never produces a second
    handoff and the original review still governs the same sample set.
    """
    parent = db.get(Run, parent_id)
    if parent is None or parent.result is None:
        return
    if not parent.result.get("rows"):
        return
    replacements = {
        row["sample_id"]: row
        for row in result["rows"]
        if row["sample_id"] in {item["sample_id"] for item in parent.result["rows"] if item["status"] == "held"}
    }
    if not replacements:
        return
    updated = []
    for row in parent.result["rows"]:
        updated.append(replacements.get(row["sample_id"], row))
    payload = dict(parent.result)
    payload["rows"] = updated
    payload["routing"] = dict(payload.get("routing", {}))
    payload["routing"]["held"] = sum(1 for row in updated if row["status"] == "held")
    for key in ("qualified_routes", "attempted_routes"):
        merged = dict(payload["routing"].get(key) or {})
        merged.update(result.get("routing", {}).get(key) or {})
        payload["routing"][key] = merged
    payload["routing"]["benches"] = sorted(
        set(payload["routing"].get("benches") or []) | set(result.get("routing", {}).get("benches") or [])
    )
    payload["recomputed_holds"] = sorted(replacements)
    payload["resolved_holds"] = sorted(
        sample for sample, row in replacements.items() if row["status"] != "held"
    )
    parent.result = payload
    if parent.artifact:
        try:
            path = ARTIFACTS / parent.artifact
            temporary = path.with_suffix(".tmp")
            temporary.write_text(
                "﻿" + render_csv([flatten_row(row) for row in updated], result_keys(), protect=True),
                encoding="utf-8",
            )
            temporary.replace(path)
        except OSError:
            log.exception("Could not refresh parent artifact for %s", parent_id)
