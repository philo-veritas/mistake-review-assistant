"""Read-only business usage projections; never expose homework payloads."""
from __future__ import annotations

import sqlite3
from contextlib import closing, contextmanager
from datetime import date, datetime, time, timedelta, timezone
from typing import Any, Iterator

import auth

LOCAL_TIME = timezone(timedelta(hours=8))
ACCOUNT_FIELDS = "a.id,a.username,a.account_type,a.disabled,a.created_at,a.updated_at"
SCOPE = "统计教师批量任务与学生作业；演示及历史兼容接口不计入。"


def date_range(start: date | None, end: date | None) -> dict[str, str]:
    end = end or datetime.now(LOCAL_TIME).date()
    start = start or end - timedelta(days=min(29, (end - date.min).days))
    if start > end or (end - start).days >= 366 or end == date.max:
        raise ValueError("请选择有效日期范围，单次最多查询 366 天。")
    return {
        "from": start.isoformat(), "to": end.isoformat(),
        "start": datetime.combine(start, time.min, LOCAL_TIME).astimezone(timezone.utc).isoformat(),
        "end": datetime.combine(end + timedelta(days=1), time.min, LOCAL_TIME).astimezone(timezone.utc).isoformat(),
    }


@contextmanager
def _snapshot() -> Iterator[sqlite3.Connection]:
    with closing(auth._connect()) as conn, conn:
        conn.execute("BEGIN")
        yield conn


def _envelope(period: dict[str, str]) -> dict[str, Any]:
    return {"period": {"from": period["from"], "to": period["to"], "timezone": "UTC+8"},
            "as_of": auth._stamp(auth._now()), "scope": SCOPE}


def _cte(conn: sqlite3.Connection) -> str:
    tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    sources = []
    for table, column, kind in (("analysis_batches", "job_json", "teacher"),
                                ("student_homework", "work_json", "student")):
        if table in tables:
            sources.append(f"SELECT id,'{kind}' AS kind,created_at,{column} AS payload FROM {table}")
    raw = " UNION ALL ".join(sources) or "SELECT NULL AS id,NULL AS kind,NULL AS created_at,'{}' AS payload WHERE 0"
    # Project counts in SQLite before paging; a batch's linked analysis_case is
    # deliberately absent, and student image_count remains pages, never people.
    # Multi-page batches persist student-level submission_counts; pages are not
    # submissions. Older jobs without them keep one image per submission.
    return f"""WITH raw AS ({raw}), item_counts AS (
        SELECT r.id,
            COUNT(i.key) AS planned,
            SUM(json_extract(i.value,'$.status')='valid') AS valid,
            SUM(json_extract(i.value,'$.status')='needs_review') AS needs_review,
            SUM(json_extract(i.value,'$.status')='failed') AS failed,
            SUM(json_extract(i.value,'$.status')='pending') AS pending,
            SUM(json_extract(i.value,'$.status')='processing') AS processing,
            SUM(json_extract(i.value,'$.status')='excluded') AS excluded
        FROM raw r LEFT JOIN json_each(r.payload,'$.items') i ON 1=1
        WHERE r.kind='teacher' AND json_type(r.payload,'$.submission_counts') IS NULL GROUP BY r.id
        UNION ALL
        SELECT r.id,
            json_extract(r.payload,'$.submission_counts.total'),
            json_extract(r.payload,'$.submission_counts.valid'),
            json_extract(r.payload,'$.submission_counts.needs_review'),
            json_extract(r.payload,'$.submission_counts.failed'),
            json_extract(r.payload,'$.submission_counts.pending'),
            json_extract(r.payload,'$.submission_counts.processing'),
            json_extract(r.payload,'$.submission_counts.excluded')
        FROM raw r WHERE r.kind='teacher' AND json_type(r.payload,'$.submission_counts') IS NOT NULL
    ), projected AS (
        SELECT r.id, r.kind AS account_type, r.created_at,
            json_extract(r.payload,'$.user_id') AS user_id,
            COALESCE(json_extract(r.payload,'$.status'),'') AS business_status,
            COALESCE(json_extract(r.payload,'$.error'),'') != '' AS has_error,
            substr(COALESCE(NULLIF(json_extract(r.payload,'$.meta.homework_topic'),''),
                NULLIF(json_extract(r.payload,'$.report.homework_topic'),''),
                NULLIF(json_extract(r.payload,'$.template.homework_topic'),''),'本次作业'),1,200) AS topic,
            substr(COALESCE(json_extract(r.payload,'$.meta.subject'),''),1,80) AS subject,
            substr(COALESCE(json_extract(r.payload,'$.meta.grade'),''),1,80) AS grade,
            COALESCE(c.planned,0) AS planned, COALESCE(c.valid,0) AS valid,
            COALESCE(c.needs_review,0) AS needs_review, COALESCE(c.failed,0) AS failed,
            COALESCE(c.pending,0) AS pending, COALESCE(c.processing,0) AS processing,
            COALESCE(c.excluded,0) AS excluded,
            CASE WHEN r.kind='student' THEN COALESCE(json_extract(r.payload,'$.image_count'),0) ELSE 0 END AS pages
        FROM raw r LEFT JOIN item_counts c ON r.kind='teacher' AND c.id=r.id
    ), tasks AS (
        SELECT *, CASE
            WHEN (account_type='teacher' AND business_status='completed')
                OR (account_type='student' AND business_status='ready') THEN 'completed'
            WHEN business_status IN ('analyzing','finalizing','illustrating') THEN 'processing'
            WHEN (account_type='teacher' AND (has_error OR failed>0 OR needs_review>0))
                OR business_status IN ('failed','illustration_failed') THEN 'attention'
            ELSE 'waiting' END AS status
        FROM projected
    ), owned AS (
        SELECT t.* FROM tasks t JOIN accounts a ON a.id=t.user_id AND a.account_type=t.account_type
    ), period_tasks AS (
        SELECT * FROM owned WHERE julianday(created_at)>=julianday(:start) AND julianday(created_at)<julianday(:end)
    ), summaries AS (
        SELECT user_id, COUNT(*) AS task_count,
            SUM(status='completed') AS completed_count, SUM(status='attention') AS attention_count,
            SUM(valid) AS valid_count, SUM(needs_review) AS needs_review_count, SUM(pages) AS page_count
        FROM period_tasks GROUP BY user_id
    ), latest AS (
        SELECT user_id,MAX(created_at) AS last_task_at FROM owned GROUP BY user_id
    ) """


def _account(row: sqlite3.Row) -> dict[str, Any]:
    result = dict(row)
    result["disabled"] = bool(result["disabled"])
    return result


SUMMARY_FIELDS = """COALESCE(s.task_count,0) AS task_count,COALESCE(s.completed_count,0) AS completed_count,
    COALESCE(s.attention_count,0) AS attention_count,COALESCE(s.valid_count,0) AS valid_count,
    COALESCE(s.needs_review_count,0) AS needs_review_count,COALESCE(s.page_count,0) AS page_count,l.last_task_at"""
ACCOUNT_FROM = "accounts a LEFT JOIN summaries s ON s.user_id=a.id LEFT JOIN latest l ON l.user_id=a.id"


def list_accounts(period: dict[str, str], *, q: str = "", account_type: str | None = None,
                  disabled: bool | None = None, sort: str = "created", page: int = 1,
                  page_size: int = 20) -> dict[str, Any]:
    params: dict[str, Any] = {**period, "q": q.strip().lower(), "kind": account_type,
                              "disabled": disabled, "limit": page_size, "offset": (page - 1) * page_size}
    where = """a.account_type IN ('teacher','student') AND instr(a.username,:q)>0
        AND (:kind IS NULL OR a.account_type=:kind) AND (:disabled IS NULL OR a.disabled=:disabled)"""
    order = {"created": "a.created_at DESC,a.id", "tasks": "task_count DESC,a.username",
             "recent": "l.last_task_at DESC,a.username"}[sort]
    with _snapshot() as conn:
        cte = _cte(conn)
        rows = conn.execute(cte + f"SELECT {ACCOUNT_FIELDS},{SUMMARY_FIELDS} FROM {ACCOUNT_FROM} WHERE {where} "
                            f"ORDER BY {order} LIMIT :limit OFFSET :offset", params).fetchall()
        total = conn.execute(f"SELECT COUNT(*) FROM accounts a WHERE {where}", params).fetchone()[0]
        totals = conn.execute("""SELECT COUNT(*) AS total,COALESCE(SUM(account_type='teacher'),0) AS teacher,
            COALESCE(SUM(account_type='student'),0) AS student,COALESCE(SUM(disabled=1),0) AS disabled
            FROM accounts WHERE account_type IN ('teacher','student')""").fetchone()
        return {**_envelope(period), "accounts": [_account(row) for row in rows], "total": total,
                "totals": dict(totals), "page": page, "page_size": page_size}


def _require_account(conn: sqlite3.Connection, account_id: str) -> None:
    row = conn.execute("SELECT account_type FROM accounts WHERE id=?", (account_id,)).fetchone()
    if not row:
        raise LookupError("账号不存在。")
    if row["account_type"] not in {"teacher", "student"}:
        raise PermissionError("此页面仅查看教师和学生账号。")


def account_detail(account_id: str, period: dict[str, str]) -> dict[str, Any]:
    with _snapshot() as conn:
        _require_account(conn, account_id)
        row = conn.execute(_cte(conn) + f"SELECT {ACCOUNT_FIELDS},{SUMMARY_FIELDS} FROM {ACCOUNT_FROM} WHERE a.id=:id",
                           {**period, "id": account_id}).fetchone()
        return {**_envelope(period), "account": _account(row)}


def account_tasks(account_id: str, period: dict[str, str], *, q: str = "", status: str | None = None,
                  page: int = 1, page_size: int = 20) -> dict[str, Any]:
    params = {**period, "id": account_id, "q": q.strip(), "status": status,
              "limit": page_size, "offset": (page - 1) * page_size}
    where = "user_id=:id AND (instr(topic,:q)>0 OR instr(id,:q)>0) AND (:status IS NULL OR status=:status)"
    with _snapshot() as conn:
        _require_account(conn, account_id)
        cte = _cte(conn)
        rows = conn.execute(cte + f"SELECT id,account_type,created_at,business_status,topic,subject,grade,planned,valid,"
                            f"needs_review,failed,pending,processing,excluded,pages,status FROM period_tasks WHERE {where} "
                            "ORDER BY created_at DESC,id LIMIT :limit OFFSET :offset", params).fetchall()
        total = conn.execute(cte + f"SELECT COUNT(*) FROM period_tasks WHERE {where}", params).fetchone()[0]
        return {**_envelope(period), "tasks": [dict(row) for row in rows], "total": total,
                "page": page, "page_size": page_size}


def usage(period: dict[str, str], account_type: str | None = None) -> dict[str, Any]:
    params = {**period, "kind": account_type}
    where = "(:kind IS NULL OR account_type=:kind)"
    with _snapshot() as conn:
        cte = _cte(conn)
        summary = conn.execute(cte + f"""SELECT COUNT(DISTINCT user_id) AS active_accounts,COUNT(*) AS task_count,
            COALESCE(SUM(status='completed'),0) AS completed_count,COALESCE(SUM(status='attention'),0) AS attention_count,
            COALESCE(SUM(valid),0) AS valid_count,COALESCE(SUM(pages),0) AS page_count
            FROM period_tasks WHERE {where}""", params).fetchone()
        rows = conn.execute(cte + f"""SELECT date(created_at,'+8 hours') AS day,account_type,COUNT(*) AS count
            FROM period_tasks WHERE {where} GROUP BY day,account_type ORDER BY day""", params).fetchall()
        orphaned = conn.execute(cte + """SELECT COUNT(*) FROM tasks t LEFT JOIN accounts a
            ON a.id=t.user_id AND a.account_type=t.account_type WHERE a.id IS NULL
            AND julianday(t.created_at)>=julianday(:start) AND julianday(t.created_at)<julianday(:end)
            AND (:kind IS NULL OR t.account_type=:kind)""", params).fetchone()[0]
        counts = {(row["day"], row["account_type"]): row["count"] for row in rows}
        first, last = date.fromisoformat(period["from"]), date.fromisoformat(period["to"])
        days = [(first + timedelta(days=i)).isoformat() for i in range((last - first).days + 1)]
        daily = [{"day": day, "teacher": counts.get((day, "teacher"), 0),
                  "student": counts.get((day, "student"), 0)} for day in days]
        return {**_envelope(period), "summary": dict(summary), "daily": daily, "unassigned_tasks": orphaned}
