"""Public, read-only view of the author's Detroit reading room."""

import re
import subprocess
from email.parser import BytesHeaderParser
from urllib.parse import parse_qsl, urlencode, urlsplit
from xml.etree import ElementTree as ET


HOST = "detroit-extras-preview-20261116.d7kjvtpfc4.chatgpt.site"
ROOT = "/detroit-extras/"
IMAGE = "/assets/chloe-reading-companion.webp"
LOCAL_IMAGE = ROOT.rstrip("/") + IMAGE
HTML_LIMIT = 256 * 1024
IMAGE_LIMIT = 2 * 1024 * 1024
IO_TIMEOUT = 5
TOTAL_TIMEOUT = 12

TAGS = set("""
html head title style body main header footer nav div span section article aside
h1 h2 h3 h4 h5 h6 p small strong b em i a img ol ul li blockquote details summary
br hr figure figcaption time cite
""".split())
LABELS = {
    "zh-Hans": ("小机陪读", "在聊天里读作者的故事",
                "已连接 4399 的小机可以直接通过现有 MCP 陪你读，无需另行安装。试着对小机说：",
                "请列出故事小屋里可以读的后日谈。"),
    "zh-Hant": ("小機陪讀", "在聊天裡讀作者的故事",
                "已連接 4399 的小機可以直接透過現有 MCP 陪你讀，無需另行安裝。試著對小機說：",
                "請列出故事小屋裡可以讀的後日談。"),
}


class UpstreamError(Exception):
    pass


def page_query(query):
    if not query:
        return "zh-Hans", "/?lang=zh-Hans&section=home"
    if len(query) > 512:
        raise ValueError
    pairs = parse_qsl(query, strict_parsing=True, keep_blank_values=True, max_num_fields=4)
    params = dict(pairs)
    if len(params) != len(pairs):
        raise ValueError
    lang = params.setdefault("lang", "zh-Hans")
    section = params.setdefault("section", "home")
    allowed = {"lang", "section"}
    if section == "story":
        allowed.update(("story", "page"))
    if params.keys() - allowed or lang not in LABELS or section not in {"home", "story", "talk"}:
        raise ValueError
    if "page" in params and not re.fullmatch(r"[1-9][0-9]{0,2}", params["page"]):
        raise ValueError
    if "story" in params and not re.fullmatch(r"[a-z0-9_]{1,100}", params["story"]):
        raise ValueError
    return lang, "/?" + urlencode(params)


def fetch(path, media, limit):
    # curl enforces a wall-clock deadline across DNS, TLS, headers and body.
    # Disable its config and ambient credentials/proxies. No redirect option.
    command = [
        "curl", "--disable", "--silent", "--noproxy", "*", "--proto", "=https",
        "--connect-timeout", str(IO_TIMEOUT), "--max-time", str(TOTAL_TIMEOUT),
        "--max-filesize", str(limit), "--dump-header", "-",
        "--header", "Accept: " + media, "--header", "Accept-Encoding: identity",
        "--url", "https://" + HOST + path,
    ]
    header_limit = 16384
    # Older curl versions enforce --max-filesize only for known lengths.
    # Bound the pipe read independently, including chunked responses.
    with subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                          stderr=subprocess.DEVNULL, env={}) as process:
        try:
            wire = process.stdout.read(header_limit + limit + 1)
            if len(wire) > header_limit + limit:
                raise UpstreamError
            code = process.wait(timeout=TOTAL_TIMEOUT)
        finally:
            if process.poll() is None:
                process.kill()
    if code == 28:
        raise TimeoutError
    if code:
        raise UpstreamError
    head, separator, body = wire.partition(b"\r\n\r\n")
    status, _, fields = head.partition(b"\r\n")
    if (not separator or len(head) > header_limit or len(body) > limit
            or status.split()[1:2] != [b"200"]):
        raise UpstreamError
    headers = BytesHeaderParser().parsebytes(fields)
    if (len(headers.get_all("Content-Type", [])) != 1 or headers.get_content_type() != media
            or headers.get("Content-Encoding", "identity").lower() != "identity"):
        raise UpstreamError
    return body


def safe_href(value):
    if not value or re.search(r"[\x00-\x20\x7f\\]", value) or value.startswith("//"):
        return None
    if value.startswith("#"):
        return value if re.fullmatch(r"#[A-Za-z0-9_-]+", value) else None
    try:
        url = urlsplit(value)
        if url.scheme or url.netloc:
            if url.scheme != "https" or not re.fullmatch(r"[A-Za-z0-9.-]+", url.netloc):
                return None
            if url.netloc.lower().rstrip(".") != HOST:
                return value  # Navigation only. The proxy never fetches source links.
        if url.path not in ("", "/"):
            return None
        _, path = page_query(url.query)
        if url.fragment and not re.fullmatch(r"[A-Za-z0-9_-]+", url.fragment):
            return None
        return ROOT.rstrip("/") + path + ("#" + url.fragment if url.fragment else "")
    except ValueError:
        return None


def safe_stylesheet(css):
    # The author's layout uses plain CSS and media queries. Allow its layout
    # functions, never URL-bearing functions, imports, escapes or raw markup.
    functions = re.findall(r"(?<![-\w])([-\w]+)\s*\(", css)
    return (re.fullmatch(r"[A-Za-z0-9\s.#%()*+,/:;@{}_\-]*", css)
            and "/*" not in css and not re.search(r"@(?!media\b)", css, re.I)
            and all(f.lower() in {"media", "repeat", "minmax", "clamp", "min", "max", "calc",
                                  "rgb", "rgba", "hsl", "hsla"} for f in functions))


def sanitize(page, lang):
    # An HTML5 parser handles browser entity rules (including bare &section=),
    # raw text, malformed nesting, and foreign SVG/MathML namespaces.
    import html5lib

    doc = html5lib.parse(page.decode("utf-8-sig"), namespaceHTMLElements=False)
    entry, section = 0, 0
    label, hint, intro, example = LABELS[lang]

    def clean(node, depth):
        nonlocal entry, section
        if depth > 96:
            raise UpstreamError
        tag, attrs = node.tag, node.attrib.copy()
        if tag not in TAGS:
            return False
        node.attrib.clear()
        for key in ("id", "class", "lang", "aria-label", "aria-labelledby"):
            if key in attrs:
                node.set(key, attrs[key])
        if tag == "style":
            return safe_stylesheet(node.text or "")
        if tag == "img":
            if attrs.get("src") not in (IMAGE, IMAGE.lstrip("/")):
                return False
            node.set("src", LOCAL_IMAGE)
            node.set("alt", attrs.get("alt", ""))
            for key in ("height", "width"):
                if re.fullmatch(r"[1-9][0-9]{0,3}", attrs.get(key, "")):
                    node.set(key, attrs[key])
        if tag == "a":
            href = safe_href(attrs.get("href", ""))
            if href:
                node.set("href", href)
                if href.startswith("https://"):
                    node.set("rel", "noopener noreferrer")
            if href == "#mcp-setup":
                entry += 1
                del node[:]
                node.text = None
                ET.SubElement(node, "small").text = "02 / READ TOGETHER"
                ET.SubElement(node, "strong").text = label + " ↓"
                ET.SubElement(node, "span").text = hint
                return True
        if tag == "section" and attrs.get("id") == "mcp-setup":
            section += 1
            del node[:]
            node.text = None
            node.set("aria-labelledby", "setup-title")
            ET.SubElement(node, "small").text = "03 / CHAT WITH THE STORY"
            ET.SubElement(node, "h2", id="setup-title").text = label
            ET.SubElement(node, "p").text = intro
            ET.SubElement(node, "blockquote").text = example
            return True
        kept = []
        for child in node:
            if clean(child, depth + 1):
                kept.append(child)
            elif child.tail:
                # Keep surrounding prose even when an embedded element is removed.
                if kept:
                    prev = kept[-1]
                    prev.tail = (prev.tail or "") + child.tail
                else:
                    node.text = (node.text or "") + child.tail
        node[:] = kept
        return True

    clean(doc, 0)
    if (entry, section) != (1, 1) or doc.get("lang") != lang:
        raise UpstreamError
    head = doc.find("head")
    head.insert(0, ET.Element("meta", charset="utf-8"))
    head.insert(1, ET.Element("meta", name="viewport", content="width=device-width,initial-scale=1"))
    return b"<!doctype html>" + ET.tostring(doc, encoding="utf-8", method="html")


def handles(target):
    return target.startswith(ROOT) or target.partition("?")[0] == ROOT.rstrip("/")


def serve(handler):
    path, _, query = handler.path.partition("?")
    content_type = "text/plain; charset=utf-8"
    status = 200
    try:
        if handler.command != "GET":
            status, data = 405, b"GET required."
        elif path == ROOT:
            lang, target = page_query(query)
            data = sanitize(fetch(target, "text/html", HTML_LIMIT), lang)
            content_type = "text/html; charset=utf-8"
        elif path == LOCAL_IMAGE and not query:
            data = fetch(IMAGE, "image/webp", IMAGE_LIMIT)
            if data[:4] != b"RIFF" or data[8:12] != b"WEBP":
                raise UpstreamError
            content_type = "image/webp"
        else:
            status, data = 404, "没有这个故事小屋页面。".encode()
    except UnicodeError:
        status, data = 502, "作者页面暂时无法读取。".encode()
    except ValueError:
        status, data = 400, "故事小屋链接参数无效。".encode()
    except (TimeoutError, subprocess.TimeoutExpired):
        status, data = 504, "读取作者页面超时，请稍后重试。".encode()
    except (UpstreamError, OSError):
        status, data = 502, "作者页面暂时无法读取。".encode()

    # A CSP host-source can include a path. Use the request authority only as
    # a literal CSP host, never as a fetch destination or response URL.
    host = handler.headers.get("Host", "")
    image_source = host + LOCAL_IMAGE if re.fullmatch(r"[A-Za-z0-9.-]+(:[0-9]{1,5})?", host) else "'none'"
    handler.send_response(status)
    if status == 405:
        handler.send_header("Allow", "GET")
        handler.send_header("Connection", "close")
    handler.send_header("Content-Type", content_type)
    handler.send_header("Content-Length", str(len(data)))
    handler.send_header("Cache-Control", "no-store")
    handler.send_header("Referrer-Policy", "no-referrer")
    handler.send_header("X-Content-Type-Options", "nosniff")
    handler.send_header("Content-Security-Policy", "sandbox; default-src 'none'; style-src 'unsafe-inline'; "
                        f"img-src {image_source}; base-uri 'none'; form-action 'none'; frame-ancestors 'none'")
    handler.end_headers()
    handler.wfile.write(data)
