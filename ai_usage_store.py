"""Administrator projections of recorded AI attempts."""
from __future__ import annotations

import json
from contextlib import closing
from typing import Any

import admin_store
import ai_usage

METRICS = """COUNT(*) AS calls,
    COALESCE(SUM(u.status='succeeded'),0) AS succeeded,
    COALESCE(SUM(u.status IN ('failed','cancelled','interrupted')),0) AS failed,
    COALESCE(SUM(u.status='pending'),0) AS pending,
    COALESCE(SUM(u.attempt>1),0) AS retries,
    COALESCE(SUM(u.kind='image'),0) AS image_calls,
    CASE WHEN COUNT(*)=0 THEN 0 ELSE SUM(u.input_tokens) END AS input_tokens,
    CASE WHEN COUNT(*)=0 THEN 0 ELSE SUM(u.output_tokens) END AS output_tokens,
    CASE WHEN COUNT(*)=0 THEN 0 ELSE SUM(u.total_tokens) END AS total_tokens,
    CASE WHEN COUNT(*)=0 THEN 0 ELSE SUM(u.cached_tokens) END AS cached_tokens,
    CASE WHEN COUNT(CASE WHEN u.kind='image' THEN 1 END)=0 THEN 0 ELSE SUM(u.image_count) END AS image_count,
    COALESCE(SUM(u.kind='image' AND u.image_count IS NULL),0) AS missing_images,
    COALESCE(SUM(u.kind='analysis' AND (u.input_tokens IS NULL OR u.output_tokens IS NULL)),0) AS missing_tokens,
    COALESCE(SUM(u.cost_min_nano IS NOT NULL),0) AS priced_calls,
    COALESCE(SUM(u.cost_min_nano IS NULL),0) AS unpriced_calls,
    SUM(u.cost_min_nano) AS cost_min_nano, SUM(u.cost_max_nano) AS cost_max_nano"""
SOURCE = """FROM ai_usage u LEFT JOIN accounts a ON a.id=u.account_id
    WHERE u.started_at>=:start AND u.started_at<:end
    AND (:account_id IS NULL OR u.account_id=:account_id)
    AND (:account_type IS NULL OR u.account_type=:account_type)
    AND (:kind IS NULL OR u.kind=:kind)"""


def query(period: dict[str, str], *, account_id: str | None = None, account_type: str | None = None,
          kind: str | None = None, page: int = 1, page_size: int = 20, requests: bool = False) -> dict[str, Any]:
    params = {**period, "account_id": account_id, "account_type": account_type, "kind": kind,
              "limit": page_size, "offset": (page - 1) * page_size}
    with closing(ai_usage._connect()) as conn, conn:
        conn.execute("BEGIN")
        if account_id:
            admin_store._require_account(conn, account_id)
        result: dict[str, Any] = {"period": {"from": period["from"], "to": period["to"], "timezone": "UTC+8"},
                                  "tracking_started_at": conn.execute("SELECT value FROM ai_usage_meta WHERE key='tracking_started_at'").fetchone()[0],
                                  "page": page, "page_size": page_size}
        if requests:
            rows = conn.execute("""SELECT u.id,u.account_id,a.username,u.account_type,u.task_type,u.task_id,
                u.call_id,u.attempt,u.kind,u.provider,u.model,u.purpose,u.started_at,u.status,u.error_code,
                u.elapsed_ms,u.http_status,u.input_tokens,u.output_tokens,u.total_tokens,u.cached_tokens,
                u.image_count,u.cost_min_nano,u.cost_max_nano,u.price_status,u.price_version,u.price_json """
                                + SOURCE + " ORDER BY u.started_at DESC,u.id LIMIT :limit OFFSET :offset", params).fetchall()
            result.update(requests=[dict(row) for row in rows],
                          total=conn.execute("SELECT COUNT(*) " + SOURCE, params).fetchone()[0])
            for row in result["requests"]:
                row["price"] = json.loads(row.pop("price_json")) if row["price_json"] else None
                row.pop("price_json", None)
            return result
        result["summary"] = dict(conn.execute("SELECT " + METRICS + " " + SOURCE, params).fetchone())
        result["unassigned_calls"] = conn.execute("SELECT COUNT(*) " + SOURCE + " AND a.id IS NULL", params).fetchone()[0]
        result["models"] = [dict(row) for row in conn.execute(
            "SELECT u.provider,u.model,u.kind," + METRICS + " " + SOURCE
            + " GROUP BY u.provider,u.model,u.kind ORDER BY calls DESC,u.provider,u.model", params)]
        group = " GROUP BY u.account_id,a.username,u.account_type"
        result["accounts"] = [dict(row) for row in conn.execute(
            "SELECT u.account_id,a.username,u.account_type," + METRICS + " " + SOURCE + group
            + " ORDER BY COALESCE(SUM(u.cost_max_nano),-1) DESC,calls DESC,u.account_id LIMIT :limit OFFSET :offset", params)]
        result["total"] = conn.execute("SELECT COUNT(*) FROM (SELECT u.account_id " + SOURCE + group + ")", params).fetchone()[0]
        result["daily"] = [dict(row) for row in conn.execute(
            "SELECT date(u.started_at,'+8 hours') AS day," + METRICS + " " + SOURCE
            + " GROUP BY day ORDER BY day", params)]
        result["prices"] = ai_usage.PRICES
        return result
