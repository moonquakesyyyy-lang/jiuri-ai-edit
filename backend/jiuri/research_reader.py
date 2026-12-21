"""Read a public article with pinned connections and lxml HTML extraction."""
from __future__ import annotations

import codecs
import hashlib
import http.client
import ipaddress
import re
import socket
import ssl
import threading
import time
from datetime import datetime, timezone
from email.message import Message
from urllib.parse import quote, urljoin, urlsplit, urlunsplit

from lxml import etree, html


MAX_RESPONSE_BYTES = 2 * 1024 * 1024
MAX_TEXT_CHARACTERS = 40_000
MIN_TEXT_CHARACTERS = 120
TOTAL_TIMEOUT_SECONDS = 20.0
MAX_REDIRECTS = 5
_READ_SLOTS = threading.BoundedSemaphore(4)
_REDIRECTS = {301, 302, 303, 307, 308}
_ERROR_PAGE = re.compile(
    r"^(?:[45]\d\d\b|error\b|access denied\b|forbidden\b|not found\b|"
    r"page not found\b|service unavailable\b|bad gateway\b|gateway timeout\b|"
    r"just a moment\b|attention required\b|security (?:check|verification)\b|"
    r"verify (?:you are|you're) human\b|checking your browser\b|"
    r"sign in to continue\b|log in to continue\b|captcha\b|"
    r"访问被拒绝|访问受限|访问验证|安全验证|人机验证|页面不存在|网页不存在|"
    r"系统错误|服务不可用|请先登录|登录后继续|请求被拦截)", re.IGNORECASE,
)
_ACCESS_PAGE = re.compile(
    r"(?:request unsuccessful|the requested url was rejected|sorry,? you have been blocked|"
    r"checking if the site connection is secure|verifying (?:you are|you're) human|"
    r"verify (?:you are|you're) a human|please wait while we verify your browser|"
    r"please enable cookies|enable javascript and cookies to continue|"
    r"(?:sign in|log in|login) (?:to|[-|]) cloudflare access|cloudflare access [-|] (?:login|sign in))"
    r"[.!…]*(?:\s*[-|:]\s*cloudflare)?", re.IGNORECASE,
)


class ResearchReadError(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


def _fail(code, message):
    raise ResearchReadError("E_RESEARCH_" + code, message)


def _public_ip(value):
    try:
        address = ipaddress.ip_address(value)
    except ValueError:
        _fail("ADDRESS", "网页目标地址无效")
    if (not address.is_global or address.is_multicast or address.is_unspecified
            or address.is_reserved or getattr(address, "ipv4_mapped", None)
            or getattr(address, "sixtofour", None) or getattr(address, "teredo", None)):
        _fail("ADDRESS", "网页目标须为公共互联网地址")
    return address


def _url(value):
    if (not isinstance(value, str) or not value or len(value) > 8192
            or re.search(r"[\x00-\x20\x7f\\]", value)):
        _fail("URL", "请输入有效的 HTTP 或 HTTPS 网页链接")
    try:
        parsed = urlsplit(value)
        if (parsed.scheme.lower() not in ("http", "https") or not parsed.hostname
                or parsed.username is not None or parsed.password is not None
                or "%" in parsed.hostname or "@" in parsed.netloc):
            raise ValueError
        host = parsed.hostname.encode("idna").decode("ascii").lower().rstrip(".")
        port = parsed.port if parsed.port is not None else (443 if parsed.scheme.lower() == "https" else 80)
        if not host or port < 1 or port > 65535:
            raise ValueError
    except (ValueError, UnicodeError):
        _fail("URL", "网页链接格式无效或含有登录凭据")
    try:
        ipaddress.ip_address(host)
    except ValueError:
        if not re.fullmatch(r"[a-z0-9.-]+", host) or any(
                not label or len(label) > 63 or label.startswith("-") or label.endswith("-")
                for label in host.split(".")):
            _fail("URL", "网页域名格式无效")
    else:
        _public_ip(host)
    authority = "[" + host + "]" if ":" in host else host
    default_port = 443 if parsed.scheme.lower() == "https" else 80
    if port != default_port:
        authority += ":" + str(port)
    path = quote(parsed.path or "/", safe="/%:@!$&'()*+,;=-._~")
    query = quote(parsed.query, safe="/%?:@!$&'()*+,;=-._~")
    return urlunsplit((parsed.scheme.lower(), authority, path, query, "")), host, port


class _Deadline:
    def __init__(self):
        self.expires = time.monotonic() + TOTAL_TIMEOUT_SECONDS
        self.cancelled = threading.Event()
        self.lock = threading.Lock()
        self.sock = None

    def remaining(self):
        left = self.expires - time.monotonic()
        if left <= 0 or self.cancelled.is_set():
            _fail("TIMEOUT", "网页读取超过总时限")
        return left

    def attach(self, sock):
        with self.lock:
            self.sock = sock
            if self.cancelled.is_set():
                sock.close()
                _fail("TIMEOUT", "网页读取超过总时限")

    def abort(self):
        self.cancelled.set()
        with self.lock:
            if self.sock is not None:
                try:
                    self.sock.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass
                self.sock.close()


def _resolve(host, port, deadline):
    deadline.remaining()
    try:
        literal = ipaddress.ip_address(host)
    except ValueError:
        try:
            records = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM, proto=socket.IPPROTO_TCP)
        except OSError:
            _fail("DNS", "网页域名解析失败")
        deadline.remaining()
        addresses = []
        for family, kind, protocol, canonical, target in records:
            if family not in (socket.AF_INET, socket.AF_INET6):
                _fail("ADDRESS", "网页目标地址类型不受支持")
            address = _public_ip(target[0])
            candidate = (family, str(address))
            if candidate not in addresses:
                addresses.append(candidate)
        if not addresses:
            _fail("DNS", "网页域名未返回公共地址")
        return sorted(addresses, key=lambda item: item[0] != socket.AF_INET)
    address = _public_ip(str(literal))
    return [(socket.AF_INET6 if address.version == 6 else socket.AF_INET, str(address))]


def _connect(url, host, port, address, deadline):
    family, pinned = address
    connection_type = http.client.HTTPSConnection if url.startswith("https:") else http.client.HTTPConnection
    options = {"context": ssl.create_default_context()} if url.startswith("https:") else {}
    connection = connection_type(host, port, timeout=deadline.remaining(), **options)

    def create_connection(target, timeout, source_address):
        sock = socket.socket(family, socket.SOCK_STREAM, socket.IPPROTO_TCP)
        deadline.attach(sock)
        try:
            sock.settimeout(deadline.remaining())
            destination = (pinned, port, 0, 0) if family == socket.AF_INET6 else (pinned, port)
            sock.connect(destination)
            if ipaddress.ip_address(sock.getpeername()[0]) != ipaddress.ip_address(pinned):
                _fail("ADDRESS", "网页连接地址与核验地址不一致")
            return sock
        except BaseException:
            sock.close()
            raise

    connection._create_connection = create_connection
    try:
        connection.connect()
        deadline.attach(connection.sock)
        connection.sock.settimeout(deadline.remaining())
        return connection
    except BaseException:
        connection.close()
        raise


def _extract(body, content_type):
    message = Message()
    message["content-type"] = content_type
    media_type = message.get_content_type().lower()
    charset = message.get_content_charset()
    if charset:
        try:
            charset = codecs.lookup(charset).name
        except LookupError:
            _fail("CHARSET", "网页声明的字符编码不受支持")
    title = ""
    if media_type == "text/plain":
        try:
            text = body.decode(charset or "utf-8-sig")
        except (UnicodeError, LookupError):
            _fail("CHARSET", "网页正文字符编码无法正确读取")
        if re.match(r"\s*(?:<!doctype\s+html|<html\b|<head\b|<body\b)", text, re.IGNORECASE):
            _fail("CONTENT_TYPE", "网页实际内容与声明类型不一致")
        method = "plain_text"
    else:
        try:
            parser = html.HTMLParser(encoding=charset, no_network=True, remove_comments=True,
                                     remove_pis=True, huge_tree=False)
            document = html.document_fromstring(body, parser=parser)
            if not charset and not re.search(br"<meta\b[^>]*charset\s*=", body[:8192], re.IGNORECASE):
                try:
                    decoded = body.decode("utf-8-sig")
                except UnicodeError:
                    pass
                else:
                    document = html.document_fromstring(decoded, parser=html.HTMLParser(no_network=True))
        except (etree.Error, ValueError, LookupError):
            _fail("EXTRACTION", "网页 HTML 正文解析失败")
        title = " ".join(document.xpath("string(//title)").split())[:500]
        headings = document.xpath("//h1")
        for label in [title] + [" ".join(item.text_content().split()) for item in headings[:3]]:
            if _ERROR_PAGE.search(label) or _ACCESS_PAGE.fullmatch(label):
                _fail("ERROR_PAGE", "网页返回错误、访问验证或登录页面")
        for node in document.xpath(
                "//script|//style|//nav|//header|//footer|//aside|//form|//noscript|//iframe|//svg|//template|"
                "//input|//button|//*[@hidden]|//*[@aria-hidden='true']|"
                "//*[@role='navigation' or @role='banner' or @role='contentinfo' or @role='dialog']"):
            if node.getparent() is not None:
                node.drop_tree()
        for node in document.xpath("//*[@class or @id or @style]"):
            marker = " ".join((node.get("class", ""), node.get("id", ""))).lower()
            style = re.sub(r"\s+", "", node.get("style", "").lower())
            if (re.search(r"(?:^|[\s_-])(?:nav|menu|sidebar|cookie|advert|advertisement|breadcrumb|social|share)(?:$|[\s_-])", marker)
                    or "display:none" in style or "visibility:hidden" in style):
                if node.getparent() is not None:
                    node.drop_tree()
        roots = document.xpath("//article|//main|//*[@role='main']")
        if roots:
            root = max(roots, key=lambda node: len(node.text_content()))
            method = "lxml_article" if root.tag == "article" else "lxml_main"
        else:
            root = document.find("body")
            if root is None:
                _fail("EXTRACTION", "网页没有可读取的正文区域")
            method = "lxml_body"
        for link in list(root.xpath(".//a")):
            parent = link.getparent()
            if parent is not None and parent.tag not in ("p", "li", "blockquote"):
                link.drop_tree()
        for node in root.iter():
            if node.tag in ("p", "div", "section", "h1", "h2", "h3", "h4", "li", "br", "pre", "blockquote", "tr"):
                node.text = "\n" + (node.text or "")
                node.tail = "\n" + (node.tail or "")
        text = root.text_content()
    lines = [" ".join(line.split()) for line in text.splitlines()]
    text = "\n".join(line for line in lines if line).strip()
    first_line = text.split("\n", 1)[0]
    if _ERROR_PAGE.search(first_line) or _ACCESS_PAGE.fullmatch(first_line):
        _fail("ERROR_PAGE", "网页返回错误、访问验证或登录页面")
    if len(re.sub(r"\s", "", text)) < MIN_TEXT_CHARACTERS:
        _fail("TOO_SHORT", "网页可提取正文过短，请选择含完整文章的页面")
    if "\ufffd" in text:
        _fail("CHARSET", "网页正文字符编码无法正确读取")
    truncated = len(text) > MAX_TEXT_CHARACTERS
    text = text[:MAX_TEXT_CHARACTERS]
    return title, text, method, truncated


def _read(initial_url, deadline):
    current = initial_url
    visited = set()
    for hop in range(MAX_REDIRECTS + 1):
        current, host, port = _url(current)
        if current in visited:
            _fail("REDIRECT", "网页重定向出现循环")
        visited.add(current)
        addresses = _resolve(host, port, deadline)
        connection = _connect(current, host, port, addresses[0], deadline)
        try:
            parsed = urlsplit(current)
            target = parsed.path + ("?" + parsed.query if parsed.query else "")
            connection.request("GET", target, headers={"User-Agent": "JiuriResearchReader/1.0",
                "Accept": "text/html, text/plain", "Accept-Encoding": "identity", "Connection": "close"})
            connection.sock.settimeout(deadline.remaining())
            response = connection.getresponse()
            deadline.remaining()
            if response.status in _REDIRECTS:
                location = response.getheader("Location")
                if not location or hop == MAX_REDIRECTS:
                    _fail("REDIRECT", "网页重定向缺少地址或次数过多")
                current = urljoin(current, location)
                continue
            if response.status != 200:
                _fail("HTTP_STATUS", "网页未返回成功的文章响应")
            content_type = response.getheader("Content-Type", "")
            if content_type.split(";", 1)[0].strip().lower() not in ("text/html", "text/plain"):
                _fail("CONTENT_TYPE", "仅支持 HTML 或纯文本文章")
            if response.getheader("Content-Encoding", "identity").lower().strip() not in ("", "identity"):
                _fail("CONTENT_ENCODING", "网页未提供未压缩正文")
            length = response.getheader("Content-Length")
            if length:
                if not length.isascii() or not length.isdecimal():
                    _fail("RESPONSE", "网页响应长度无效")
                if int(length) > MAX_RESPONSE_BYTES:
                    _fail("TOO_LARGE", "网页响应超过 2MB 上限")
            chunks, size = [], 0
            while True:
                deadline.remaining()
                if connection.sock is not None:
                    connection.sock.settimeout(deadline.remaining())
                chunk = response.read1(min(65536, MAX_RESPONSE_BYTES + 1 - size))
                if not chunk:
                    break
                size += len(chunk)
                if size > MAX_RESPONSE_BYTES:
                    _fail("TOO_LARGE", "网页响应超过 2MB 上限")
                chunks.append(chunk)
            if length and size != int(length):
                _fail("RESPONSE", "网页响应正文传输不完整")
            deadline.remaining()
            title, text, method, truncated = _extract(b"".join(chunks), content_type)
            deadline.remaining()
            return {"url": initial_url, "final_url": current, "title": title, "text": text,
                "content_sha256": hashlib.sha256(text.encode("utf-8")).hexdigest(),
                "retrieved_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                "extraction_method": method, "truncated": truncated}
        finally:
            connection.close()
    _fail("REDIRECT", "网页重定向次数过多")


def read_article(url: str) -> dict:
    """GET one public article within the byte, character and total-time limits."""
    initial, host, port = _url(url)
    if not _READ_SLOTS.acquire(blocking=False):
        _fail("BUSY", "网页读取任务已满，请稍后重试")
    deadline = _Deadline()
    finished = threading.Event()
    outcome = []

    def run():
        try:
            outcome.append(_read(initial, deadline))
        except ResearchReadError as error:
            outcome.append(error)
        except (socket.timeout, TimeoutError):
            outcome.append(ResearchReadError("E_RESEARCH_TIMEOUT", "网页读取超过总时限"))
        except (OSError, http.client.HTTPException, ValueError, UnicodeError):
            outcome.append(ResearchReadError("E_RESEARCH_NETWORK", "网页连接或响应读取失败"))
        except Exception:
            outcome.append(ResearchReadError("E_RESEARCH_READ", "网页正文读取失败"))
        finally:
            _READ_SLOTS.release()
            finished.set()

    worker = threading.Thread(target=run, name="jiuri-research-reader", daemon=True)
    try:
        worker.start()
    except Exception:
        _READ_SLOTS.release()
        _fail("BUSY", "网页读取线程暂不可用，请稍后重试")
    if not finished.wait(max(0.0, deadline.expires - time.monotonic())):
        deadline.abort()
        _fail("TIMEOUT", "网页读取超过总时限")
    result = outcome[0]
    if isinstance(result, ResearchReadError):
        raise result
    return result
