from fastapi import HTTPException
from fastapi.responses import FileResponse, Response

from src.business.profile import PROFILE
from src.config.settings import ARTIFACTS, Session
from src.constants.workflow import Decision
from src.services import reviews, runs
from src.utils.csv_data import render_csv


def result_keys():
    return [column["key"] for column in PROFILE["result_columns"]]


def flatten_row(row):
    """Flatten structured routing evidence into CSV-safe cells."""
    item = dict(row)
    if item.get("converted_readings") is not None:
        item["converted_readings"] = "；".join(
            f"{key}={value}" for key, value in item["converted_readings"].items()
        )
    if item.get("route") is not None:
        item["route"] = "→".join(item["route"])
    for key in ("attempted_routes", "route_candidates"):
        if item.get(key):
            item[key] = "；".join(
                f"{entry.get('route_text') or '→'.join(entry.get('route', []))}"
                f"({entry.get('error_percent', entry.get('max_error_percent'))}%)"
                for entry in item[key]
            )
        else:
            item[key] = ""
    return item


def download(run_id):
    with Session() as db:
        run = runs.require(db, run_id)
        if not run.artifact:
            raise HTTPException(409, "计算完成后才能导出。")
        path = ARTIFACTS / run.artifact
        if not path.is_file():
            raise HTTPException(409, "找不到导出产物，请创建新的计算单。")
        return FileResponse(path, media_type="text/csv; charset=utf-8", filename=f"{run_id}-analysis.csv")


def signed_download(run_id):
    with Session() as db:
        run = runs.require(db, run_id)
        review = reviews.lookup(db, run_id)
        if review is None or review.decision != Decision.APPROVE.value:
            raise HTTPException(409, "复核员签发后才能下载交接单。")
        selected = set(review.samples)
        rows = [
            {**flatten_row(row), "reviewer": review.reviewer, "review_note": review.note}
            for row in run.result["rows"]
            if row["sample_id"] in selected and row.get("status") != "held"
        ]
        contents = render_csv(rows, result_keys() + ["reviewer", "review_note"], protect=True)
        return Response(
            "\ufeff" + contents,
            media_type="text/csv",
            headers={"Content-Disposition": f'attachment; filename="{run_id}-handoff.csv"'},
        )
