from __future__ import annotations

import asyncio
import socket
import unittest
from unittest.mock import AsyncMock, patch

import httpx

import main
import pdf_export


class PdfEndpointTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.client = httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app), base_url="http://test")
        self.case = {"report": {
            "class_info": {"class_name": "五年级一班"},
            "layered_homework": {"A": {"questions": [{"illustration_url": "https://example.com/a.png"}]}},
        }}

    async def asyncTearDown(self) -> None:
        await self.client.aclose()

    async def test_returns_download_without_changing_case(self) -> None:
        document = "<html><body>教师修改后的题目</body></html>"
        with patch.object(pdf_export.case_store, "get_case", AsyncMock(return_value=self.case)), \
             patch.object(pdf_export.case_store, "update_case", AsyncMock()) as update, \
             patch.object(pdf_export, "render_pdf", AsyncMock(return_value=b"%PDF-1.7\n")) as render:
            response = await self.client.post("/api/cases/case-1/pdf", json={"html": document, "include_answers": False})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers["content-type"], "application/pdf")
        self.assertEqual(response.headers["cache-control"], "no-store")
        self.assertIn("filename*=UTF-8''", response.headers["content-disposition"])
        self.assertTrue(response.content.startswith(b"%PDF-"))
        render.assert_awaited_once_with(document, {"https://example.com/a.png"})
        update.assert_not_awaited()

    async def test_invalid_missing_and_oversized_requests(self) -> None:
        for payload in [[], {}, {"html": " ", "include_answers": True}, {"html": "<p>x</p>", "include_answers": "false"}]:
            response = await self.client.post("/api/cases/case-1/pdf", json=payload)
            self.assertEqual(response.status_code, 400)
        with patch.object(pdf_export.case_store, "get_case", AsyncMock(return_value=None)):
            response = await self.client.post("/api/cases/missing/pdf", json={"html": "<p>x</p>", "include_answers": True})
            self.assertEqual(response.status_code, 404)
        with patch.object(pdf_export, "MAX_DOCUMENT_BYTES", 64):
            response = await self.client.post("/api/cases/case-1/pdf", content=b"x" * 65)
            self.assertEqual(response.status_code, 413)

    async def test_failure_releases_export_lock_and_allows_retry(self) -> None:
        with patch.object(pdf_export.case_store, "get_case", AsyncMock(return_value=self.case)), \
             patch.object(pdf_export, "render_pdf", AsyncMock(side_effect=[pdf_export.PdfExportError("插图加载失败"), b"%PDF-1.7\n"])):
            failed = await self.client.post("/api/cases/case-1/pdf", json={"html": "<p>x</p>", "include_answers": True})
            self.assertEqual(failed.status_code, 503)
            self.assertEqual(failed.json()["error"], "插图加载失败")
            retried = await self.client.post("/api/cases/case-1/pdf", json={"html": "<p>x</p>", "include_answers": True})
            self.assertEqual(retried.status_code, 200)

    async def test_concurrent_export_is_rejected(self) -> None:
        started, finish = asyncio.Event(), asyncio.Event()

        async def render(*args: object) -> bytes:
            started.set()
            await finish.wait()
            return b"%PDF-1.7\n"

        with patch.object(pdf_export.case_store, "get_case", AsyncMock(return_value=self.case)), \
             patch.object(pdf_export, "render_pdf", side_effect=render):
            first = asyncio.create_task(self.client.post("/api/cases/case-1/pdf", json={"html": "<p>x</p>", "include_answers": True}))
            try:
                await asyncio.wait_for(started.wait(), 2)
                second = await self.client.post("/api/cases/case-1/pdf", json={"html": "<p>x</p>", "include_answers": False})
                self.assertEqual(second.status_code, 429)
            finally:
                finish.set()
                await first


class PdfImageTests(unittest.IsolatedAsyncioTestCase):
    async def test_fetch_pins_public_address_and_preserves_tls_hostname(self) -> None:
        requests = []

        def respond(request: httpx.Request) -> httpx.Response:
            requests.append(request)
            return httpx.Response(200, headers={"content-type": "image/png"}, content=b"image")

        addresses = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("8.8.8.8", 443))]
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
            with patch.object(asyncio.get_running_loop(), "getaddrinfo", AsyncMock(return_value=addresses)):
                data, mime = await pdf_export._fetch_image(client, "https://images.example.com/a.png")
        self.assertEqual((data, mime), (b"image", "image/png"))
        self.assertEqual(requests[0].url.host, "8.8.8.8")
        self.assertEqual(requests[0].headers["host"], "images.example.com")
        self.assertEqual(requests[0].extensions["sni_hostname"], "images.example.com")

    async def test_local_addresses_and_redirects_are_blocked(self) -> None:
        async with httpx.AsyncClient(transport=httpx.MockTransport(lambda request: httpx.Response(302, headers={"location": "http://127.0.0.1/private"}))) as client:
            public = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("8.8.8.8", 443))]
            private = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", 80))]
            with patch.object(asyncio.get_running_loop(), "getaddrinfo", AsyncMock(side_effect=[public, private])):
                with self.assertRaises(pdf_export.PdfExportError):
                    await pdf_export._fetch_image(client, "https://example.com/image.png")
            for address in ["127.0.0.1", "10.0.0.1", "169.254.169.254", "::1", "::ffff:127.0.0.1"]:
                with patch.object(asyncio.get_running_loop(), "getaddrinfo", AsyncMock(return_value=[(socket.AF_INET, socket.SOCK_STREAM, 6, "", (address, 80))])):
                    with self.assertRaises(pdf_export.PdfExportError):
                        await pdf_export._fetch_image(client, "http://example.com/image.png")

    async def test_non_images_and_oversized_images_are_rejected(self) -> None:
        public = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("8.8.8.8", 443))]
        for mime, data in [("text/html", b"<script>x</script>"), ("image/png", b"12345")]:
            async with httpx.AsyncClient(transport=httpx.MockTransport(lambda request: httpx.Response(200, headers={"content-type": mime}, content=data))) as client:
                with patch.object(asyncio.get_running_loop(), "getaddrinfo", AsyncMock(return_value=public)), \
                     patch.object(pdf_export, "MAX_IMAGE_BYTES", 4):
                    with self.assertRaises(pdf_export.PdfExportError):
                        await pdf_export._fetch_image(client, "https://example.com/image.png")

    async def test_proxy_fake_ip_is_resolved_and_still_checked(self) -> None:
        fake = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("198.18.0.1", 443))]
        for resolved in ["8.8.8.8", "127.0.0.1", "198.18.0.2"]:
            requests = []

            def respond(request: httpx.Request) -> httpx.Response:
                requests.append(request)
                if request.url.host == "dns.alidns.com":
                    self.assertEqual(dict(request.url.params), {"name": "images.example.com", "type": "A"})
                    return httpx.Response(200, json={"Answer": [{"type": 1, "data": resolved}]})
                self.assertEqual(request.url.host, "8.8.8.8")
                return httpx.Response(200, headers={"content-type": "image/png"}, content=b"image")

            async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
                with patch.object(asyncio.get_running_loop(), "getaddrinfo", AsyncMock(return_value=fake)):
                    if resolved == "8.8.8.8":
                        self.assertEqual(await pdf_export._fetch_image(client, "https://images.example.com/a.png?token=private"), (b"image", "image/png"))
                        self.assertEqual(len(requests), 2)
                    else:
                        with self.assertRaises(pdf_export.PdfExportError):
                            await pdf_export._fetch_image(client, "https://images.example.com/a.png")
                        self.assertEqual(len(requests), 1)
