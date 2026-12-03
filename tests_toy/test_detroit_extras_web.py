import io
import unittest
from unittest.mock import MagicMock, Mock, patch

import html5lib

from cedar_backend.web import detroit_extras as web


PAGE = """<!doctype html><html lang="zh-Hant"><head><style>body{margin:0}</style></head>
<body><a href="#mcp-setup">old instructions</a><section id="mcp-setup"><section>private setup
</section><a href="/mcp">old address</a></section><article>原文</article></body></html>"""


def get(path, host="toy.example", method="GET"):
    handler = Mock(path=path, command=method, headers={"Host": host, "Cookie": "player", "Authorization": "Bearer private"},
                   wfile=io.BytesIO())
    web.serve(handler)
    handler.send_response.assert_called_once()
    return (handler.send_response.call_args.args[0], dict(c.args for c in handler.send_header.call_args_list),
            handler.wfile.getvalue())


def upstream(body, status=200, media="text/html", code=0, extra=b""):
    process = MagicMock()
    process.__enter__.return_value = process
    head = f"HTTP/2 {status}\r\nContent-Type: {media}\r\n".encode()
    process.stdout = io.BytesIO(head + extra + b"\r\n" + body)
    process.wait.return_value = code
    return patch.object(web.subprocess, "Popen", return_value=process)


class StoryWebTests(unittest.TestCase):
    def test_fixed_request_and_isolated_headers(self):
        with upstream(PAGE.encode(), extra=b"Set-Cookie: remote=private\r\nRefresh: 0\r\n") as run:
            status, headers, data = get(web.ROOT + "?lang=zh-Hant&section=story&story=original_kara_canada_03&page=2")
        self.assertEqual(status, 200)
        run.assert_called_once()
        command, = run.call_args.args
        self.assertEqual(command[:3], ["curl", "--disable", "--silent"])
        self.assertEqual(command[-1], "https://" + web.HOST +
                         "/?lang=zh-Hant&section=story&story=original_kara_canada_03&page=2")
        self.assertEqual(run.call_args.kwargs["env"], {})
        self.assertEqual([command[i+1] for i, flag in enumerate(command) if flag == "--header"],
                         ["Accept: text/html", "Accept-Encoding: identity"])
        self.assertNotIn("--location", command)
        self.assertFalse(headers.keys() & {"Set-Cookie", "Refresh", "Location"})
        self.assertEqual(headers["Referrer-Policy"], "no-referrer")
        self.assertEqual(headers["X-Content-Type-Options"], "nosniff")
        self.assertEqual(set(headers["Content-Security-Policy"].split("; ")), {
            "sandbox", "default-src 'none'", "style-src 'unsafe-inline'", "img-src toy.example" + web.LOCAL_IMAGE,
            "base-uri 'none'", "form-action 'none'", "frame-ancestors 'none'"})
        self.assertIn("無需另行安裝", data.decode())
        self.assertNotIn(b"old", data)
        self.assertNotIn(b"private", data)

    def test_validation_before_network(self):
        with patch.object(web, "fetch", side_effect=AssertionError("unexpected upstream request")):
            for method in ("POST", "OPTIONS"):
                status, headers, _ = get(web.ROOT, method=method)
                self.assertEqual((status, headers["Allow"]), (405, "GET"))
            for query in ("url=https://elsewhere.test", "token=x", "lang=", "lang=en", "lang=zh-Hans&lang=zh-Hant",
                          "section=other", "section=talk&page=1", "section=story&page=-1", "story=id",
                          "section=story&story=%2Fabc", "section=story&page=9999", "section=story&page=1&page=2"):
                with self.subTest(query=query):
                    self.assertEqual(get(web.ROOT + "?" + query)[0], 400)
            for suffix in ("assets/other.webp", "assets/../other", "/elsewhere", "mcp",
                           "assets/chloe-reading-companion.webp?token=x"):
                self.assertEqual(get(web.ROOT + suffix)[0], 404)

    def test_only_passive_markup_and_valid_destinations_survive(self):
        fragment = """
        <meta http-equiv="refresh" content="0"><base href="/"><link rel="preload" href="/">
        <script>obsolete()</script><form action="/"><input></form><iframe srcdoc="old"></iframe>
        <svg><foreignObject><p>foreign</p></foreignObject></svg><math><mtext>foreign</mtext></math>
        <style>@import 'external';</style><style>p{background:image-set(url(/))}</style>
        <p onclick="obsolete()" style="background:url(/)">一<script>obsolete()</script>二</p>
        <img src="/bad"><img src="/assets/chloe-reading-companion.webp" alt="克洛伊" srcset="/bad" onerror="obsolete()">
        <a href="jav&#x61;script:obsolete()">bad</a><a href="//other.test">bad</a><a href="/api">bad</a>
        <a href="data:text/html,bad">bad</a><a href="https://user@other.test">bad</a>
        <a href="/?lang=zh-Hant&section=story&page=2" ping="/api">next</a>
        <a href="https://blog.playstation.com/?p=123" target="_top">原文</a><a href="#note">note</a>
        """
        data = web.sanitize(PAGE.replace("<article>原文", "<article>" + fragment).encode(), "zh-Hant")
        doc = html5lib.parse(data.decode(), namespaceHTMLElements=False)
        for tag in ("script", "form", "input", "iframe", "link", "base", "svg", "math"):
            self.assertIsNone(doc.find(".//" + tag))
        self.assertEqual([s.text for s in doc.iter("style")], ["body{margin:0}"])
        self.assertEqual(len(list(doc.iter("meta"))), 2)
        self.assertEqual([i.attrib for i in doc.iter("img")], [{"src": web.LOCAL_IMAGE, "alt": "克洛伊"}])
        self.assertEqual(doc.find(".//article/p").text, "一二")
        links = [x.attrib for x in doc.iter("a") if x.get("href")]
        self.assertEqual(links, [{"href": "#mcp-setup"}, {"href": web.ROOT + "?lang=zh-Hant&section=story&page=2"},
                                 {"href": "https://blog.playstation.com/?p=123", "rel": "noopener noreferrer"},
                                 {"href": "#note"}])

    def test_template_drift_fails_closed(self):
        for raw in (PAGE.replace("mcp-setup", "unknown"), PAGE.replace("</body>", '<a href="#mcp-setup">old</a></body>'),
                    PAGE.replace("zh-Hant", "en")):
            with self.assertRaises(web.UpstreamError):
                web.sanitize(raw.encode(), "zh-Hant")

    def test_redirect_content_validation_and_deadlines(self):
        with upstream(b"12345"):
            self.assertEqual(web.fetch("/", "text/html", 5), b"12345")
        for kwargs in ({"status": 302, "extra": b"Location: https://other.test/\r\n"},
                       {"body": b"123456"}, {"body": b"x" * 18000}, {"code": 18},
                       {"extra": b"Content-Encoding: gzip\r\n"}, {"media": "image/svg+xml"}):
            with upstream(**({"body": b""} | kwargs)), self.assertRaises(web.UpstreamError):
                web.fetch("/", "text/html", 5)
        with upstream(b"", code=28):
            self.assertEqual(get(web.ROOT)[0], 504)
        with patch.object(web, "fetch", return_value=b"<html>not a WebP"):
            status, headers, _ = get(web.LOCAL_IMAGE, host="bad; script-src *")
            self.assertEqual(status, 502)
            self.assertIn("img-src 'none';", headers["Content-Security-Policy"])
