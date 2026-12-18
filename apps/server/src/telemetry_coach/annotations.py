"""Blind manual annotations tied to an immutable comparison dataset."""

import sqlite3
from pathlib import Path
from typing import Any

from .comparison import compare
from .store import Store

_CODES = {
    "late_brake",
    "early_brake",
    "early_throttle",
    "late_throttle",
    "low_apex_speed",
    "excess_steer",
    "wrong_gear",
    "unstable",
    "no_significant_loss",
    "uncertain",
}


class AnnotationUnavailable(Exception):
    pass


def annotations(
    path: Path,
    sid: int,
    lap: int,
    update: Any = None,
    *,
    ref_sid: int | None = None,
    ref_lap: int | None = None,
) -> dict[str, Any]:
    if update is not None:
        if (
            not isinstance(update, dict)
            or set(update) != {"dataset", "corner_id", "code", "note"}
            or not isinstance(update["dataset"], str)
            or type(update["corner_id"]) is not int
            or not isinstance(update["note"], str)
            or len(update["note"]) > 500
            or (
                update["code"] is not None
                and (not isinstance(update["code"], str) or update["code"] not in _CODES)
            )
        ):
            raise ValueError("Invalid annotation.")
    with Store(path) as store:
        # The same connection owns the snapshot and annotation write.
        db = store._db
        db.execute(
            "CREATE TABLE IF NOT EXISTS corner_annotations ("
            "dataset TEXT, corner_id INTEGER, code TEXT, note TEXT, "
            "PRIMARY KEY(dataset, corner_id))"
        )
        # Revalidate against a fresh snapshot once if an intervening writer
        # prevents the WAL reader from upgrading to a writer.
        for attempt in range(2):
            try:
                with store.atomic():
                    result: dict[str, Any] = compare(store, sid, lap, ref_sid, ref_lap, blind=True)
                    if not result["eligible"] or result.get("goal") not in {"push", "qualifying"}:
                        raise AnnotationUnavailable(
                            "A compatible local push or qualifying pair is required."
                        )
                    if not result["corners"]:
                        raise AnnotationUnavailable("No corner catalog is available.")
                    dataset = result["dataset"]
                    if update is not None:
                        if update["dataset"] != dataset:
                            raise AnnotationUnavailable(
                                "Comparison dataset changed. Reload annotations."
                            )
                        corner = update["corner_id"]
                        if corner not in {item["id"] for item in result["corners"]}:
                            raise ValueError("Unknown corner.")
                        if update["code"] is None:
                            db.execute(
                                "DELETE FROM corner_annotations WHERE dataset=? AND corner_id=?",
                                (dataset, corner),
                            )
                        else:
                            db.execute(
                                "INSERT OR REPLACE INTO corner_annotations VALUES(?,?,?,?)",
                                (dataset, corner, update["code"], update["note"]),
                            )
                    labels = [
                        dict(row)
                        for row in db.execute(
                            "SELECT corner_id,code,note FROM corner_annotations "
                            "WHERE dataset=? ORDER BY corner_id",
                            (dataset,),
                        )
                    ]
                    if update is not None:
                        return {"labels": labels}
                    return {
                        "version": 1,
                        "dataset": dataset,
                        "session_id": sid,
                        "lap": lap,
                        **{
                            key: result[key]
                            for key in ("track_id", "goal", "reference", "points", "corners")
                        },
                        "labels": labels,
                    }
            except sqlite3.OperationalError as exc:
                if (
                    attempt > 0
                    or update is None
                    or exc.sqlite_errorcode
                    not in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_BUSY_SNAPSHOT)
                ):
                    raise
        raise AssertionError("Annotation retry exhausted.")
