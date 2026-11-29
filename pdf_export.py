from __future__ import annotations

import asyncio
import ipaddress
import json
import logging
import socket
import time
from urllib.parse import quote, urljoin
from typing import Any

import httpx
from fastapi import APIRouter, Depends, Request, Response
from fastapi.responses import JSONResponse
from playwright.async_api import Error as BrowserError, Route, async_playwright

import case_store
import auth
import student_store
from app_logging import log_event

router = APIRouter()
_export_lock = asyncio.Lock()
MAX_DOCUMENT_BYTES = 32 * 1024 * 1024
MAX_IMAGE_BYTES = 8 * 1024 * 1024


class PdfExportError(Exception):
    pass


async def _fetch_image(client: httpx.AsyncClient, url: str) -> tuple[bytes, str]:
    # Pin a public address so remote illustrations cannot access the local network,
    # including through redirects or a second DNS lookup.
    for _ in range(4):
        parsed = httpx.URL(url)
        if parsed.scheme not in {"http", "https"} or not parsed.host or parsed.userinfo:
            raise PdfExportError("插图地址无效，请重新生成或移除插图后导出。")
        addresses = await asyncio.get_running_loop().getaddrinfo(
            parsed.host, parsed.port or (443 if parsed.scheme == "https" else 80),
            type=socket.SOCK_STREAM,
        )
        resolved = [ipaddress.ip_address(row[4][0]) for row in addresses]
        # Some local proxies return benchmark-range fake IPs. Resolve the real
        # public address instead of allowing that range through the network guard.
        if resolved and all(address in ipaddress.ip_network("198.18.0.0/15") for address in resolved):
            dns = await client.get("https://dns.alidns.com/resolve", params={"name": parsed.host, "type": "A"})
            dns.raise_for_status()
            try:
                resolved = [ipaddress.ip_address(answer["data"]) for answer in dns.json().get("Answer", []) if answer.get("type") == 1]
            except (ValueError, KeyError, TypeError, AttributeError) as exc:
                raise PdfExportError("插图域名解析失败，请稍后重试。") from exc
            log_event(logging.INFO, "pdf.image_dns_fallback", host=parsed.host)
        if not resolved or any(not address.is_global for address in resolved):
            raise PdfExportError("插图地址不可访问，请重新生成或移除插图后导出。")
        pinned = parsed.copy_with(host=str(resolved[0]))
        async with client.stream(
            "GET", pinned, headers={"Host": parsed.netloc.decode("ascii")},
            extensions={"sni_hostname": parsed.host},
        ) as response:
            if response.is_redirect and response.headers.get("location"):
                url = urljoin(url, response.headers["location"])
                continue
            response.raise_for_status()
            content_type = response.headers.get("content-type", "").split(";", 1)[0].strip().lower()
            if content_type not in {"image/png", "image/jpeg", "image/webp", "image/gif"}:
                raise PdfExportError("插图加载失败，请重新生成或移除插图后导出。")
            data = bytearray()
            async for chunk in response.aiter_bytes():
                if len(data) + len(chunk) > MAX_IMAGE_BYTES:
                    raise PdfExportError("插图过大，请移除或重新生成较小的插图。")
                data.extend(chunk)
            return bytes(data), content_type
    raise PdfExportError("插图加载失败，请重新生成或移除插图后导出。")


DEFAULT_HEADER = "<span></span>"


def practice_header(tier: str) -> str:
    # Every returned page must say who did it and which tier: grading groups
    # pages by this handwritten ID. `tier` is validated to A/B/C by the caller.
    return (
        '<div style="width:100%;margin:0 14mm;display:flex;justify-content:space-between;align-items:flex-end;'
        'font-size:12px;color:#222;font-family:\'Noto Sans CJK SC\',\'PingFang SC\',sans-serif">'
        '<span>学号：<span style="display:inline-block;width:42mm;border-bottom:1px solid #222">&nbsp;</span></span>'
        f'<span>{tier} 层练习</span>'
        '<span>第 <span class="pageNumber"></span> / <span class="totalPages"></span> 页</span></div>'
    )


async def render_pdf(document: str, image_urls: set[str], header_template: str = DEFAULT_HEADER) -> bytes:
    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(headless=True)
        try:
            context = await browser.new_context(
                java_script_enabled=False, service_workers="block", accept_downloads=False,
            )
            image_error = False
            cache: dict[str, tuple[bytes, str]] = {}
            image_lock = asyncio.Lock()
            image_bytes = 0
            async with httpx.AsyncClient(timeout=15, trust_env=False) as client:
                async def route_resource(route: Route) -> None:
                    nonlocal image_error, image_bytes
                    url = route.request.url
                    if route.request.resource_type != "image" or url not in image_urls:
                        await route.abort()
                        return
                    try:
                        async with image_lock:
                            if url not in cache:
                                data, mime = await _fetch_image(client, url)
                                image_bytes += len(data)
                                if image_bytes > MAX_DOCUMENT_BYTES:
                                    raise PdfExportError("插图总大小超限。")
                                cache[url] = data, mime
                        data, mime = cache[url]
                        await route.fulfill(body=data, content_type=mime)
                    except (PdfExportError, httpx.HTTPError, OSError):
                        image_error = True
                        await route.abort()

                # HTML comes from the local export template. Disable document scripts
                # and all browser networking; only stored illustrations are fetched above.
                await context.route("**/*", route_resource)
                page = await context.new_page()
                page.set_default_timeout(30_000)
                await page.emulate_media(media="print")
                await page.set_content(document, wait_until="load")
                await page.evaluate("document.fonts.ready")
                images_ready = await page.evaluate(
                    "Array.from(document.images).every(image => image.complete && image.naturalWidth > 0)"
                )
                if image_error or not images_ready:
                    raise PdfExportError("部分插图加载失败，请重试，或重新生成、移除失效插图后导出。")
                return await page.pdf(
                    format="A4", prefer_css_page_size=True, print_background=True,
                    display_header_footer=True, header_template=header_template,
                    footer_template='<div style="width:100%;text-align:center;font-size:9px;color:#777"><span class="pageNumber"></span> / <span class="totalPages"></span></div>',
                )
        finally:
            await browser.close()


@router.post("/api/cases/{case_id}/pdf")
async def export_case_pdf(case_id: str, request: Request, user: dict[str, Any] = Depends(auth.require_type("teacher"))) -> Response:
    return await _export_pdf(case_id, request, student=False, user_id=user["id"])


@router.post("/api/student/homework/{work_id}/pdf")
async def export_student_pdf(work_id: str, request: Request, user: dict[str, Any] = Depends(auth.require_type("student"))) -> Response:
    return await _export_pdf(work_id, request, student=True, user_id=user["id"])


async def _export_pdf(case_id: str, request: Request, *, student: bool, user_id: str | None = None) -> Response:
    if _export_lock.locked():
        return JSONResponse({"error": "另一份 PDF 正在生成，请稍后重试。"}, status_code=429)
    async with _export_lock:
        body = bytearray()
        async for chunk in request.stream():
            if len(body) + len(chunk) > MAX_DOCUMENT_BYTES:
                return JSONResponse({"error": "导出内容超过 32 MiB，请减少插图后重试。"}, status_code=413)
            body.extend(chunk)
        try:
            payload = json.loads(body)
            if not isinstance(payload, dict) or not isinstance(payload.get("html"), str) or not payload["html"].strip():
                raise ValueError
            if not isinstance(payload.get("include_answers"), bool):
                raise ValueError
            tier = payload.get("tier")
            if tier is not None and (student or tier not in {"A", "B", "C"} or payload["include_answers"]):
                raise ValueError
        except (ValueError, UnicodeDecodeError):
            return JSONResponse({"error": "导出内容无效，请刷新后重试。"}, status_code=400)
        del body
        case = await student_store.get(case_id, user_id) if student else await case_store.get_case(case_id, user_id)
        if not case:
            return JSONResponse({"error": "案例不存在"}, status_code=404)
        if student and (case["status"] != "ready" or not case.get("report")):
            return JSONResponse({"error": "作业及所需配图尚未完成，请完成后导出。"}, status_code=409)
        if student and any(
            question["illustration_required"] and not question.get("illustration_url")
            for layer in case["report"]["layered_homework"].values() for question in layer["questions"]
        ):
            return JSONResponse({"error": "题目所需配图缺失，请重试配图后导出。"}, status_code=409)
        header = DEFAULT_HEADER
        if tier:
            questions = case["report"].get("layered_homework", {}).get(tier, {}).get("questions", [])
            if not questions or any(not question.get("approved") for question in questions):
                return JSONResponse({"error": f"{tier} 层题目需全部审核通过后才能导出练习卷。"}, status_code=409)
            header = practice_header(tier)
        image_urls = {
            question["illustration_url"]
            for layer in case["report"].get("layered_homework", {}).values()
            for question in layer.get("questions", [])
            if question.get("illustration_url")
        }
        started = time.monotonic()
        try:
            async with asyncio.timeout(90):
                pdf = await (render_pdf(payload["html"], image_urls, header) if tier
                             else render_pdf(payload["html"], image_urls))
        except (BrowserError, PdfExportError, TimeoutError) as exc:
            log_event(logging.WARNING, "pdf.failed", case_id=case_id, error_type=type(exc).__name__)
            message = str(exc) if isinstance(exc, PdfExportError) else "PDF 生成失败，请重试；持续失败请检查服务器 Chromium 和字体安装。"
            return JSONResponse({"error": message}, status_code=503)
        log_event(logging.INFO, "pdf.completed", case_id=case_id,
                  elapsed_ms=round((time.monotonic() - started) * 1000), pdf_bytes=len(pdf))
        info = case["report"].get("class_info", {})
        title = info.get("homework_topic") if student else info.get("class_name")
        kind = ("答案解析版" if payload["include_answers"] else "练习版") if student else ("教师版" if payload["include_answers"] else "学生版")
        if tier:
            kind = f"{tier}层练习卷"
        filename = f"{title or '分层作业'}-{kind}.pdf"
        return Response(pdf, media_type="application/pdf", headers={
            "Content-Disposition": f"attachment; filename=worksheet.pdf; filename*=UTF-8''{quote(filename, safe='')}",
            "Cache-Control": "no-store",
        })
