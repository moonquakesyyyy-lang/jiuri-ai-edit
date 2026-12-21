import hashlib
import io
import socket
import ssl
import threading
import time
from datetime import datetime

import pytest

from jiuri import research_reader as reader


ARTICLE = "图书直播应围绕真实商品事实组织讲解，清楚展示内容、适读年龄和实际使用方法。" * 12


class FakeResponse:
    def __init__(self, body=None, status=200, headers=None):
        self.body = io.BytesIO(body if body is not None else ARTICLE.encode())
        self.status = status
        self.headers = {"content-type": "text/plain; charset=utf-8", **{
            key.lower(): value for key, value in (headers or {}).items()}}

    def getheader(self, name, default=None):
        return self.headers.get(name.lower(), default)

    def read1(self, size):
        return self.body.read(size)


class FakeSocket:
    def __init__(self, family=socket.AF_INET, *args):
        self.family = family
        self.destination = None
        self.closed = False
        self.timeouts = []

    def settimeout(self, timeout):
        self.timeouts.append(timeout)

    def connect(self, destination):
        self.destination = destination

    def getpeername(self):
        return self.destination

    def setsockopt(self, *args):
        pass

    def shutdown(self, *args):
        pass

    def close(self):
        self.closed = True


class FakeConnection:
    def __init__(self, response):
        self.response = response
        self.sock = FakeSocket()
        self.calls = []
        self.closed = False

    def request(self, method, target, headers):
        self.calls.append((method, target, headers))

    def getresponse(self):
        return self.response

    def close(self):
        self.closed = True


@pytest.fixture
def transport(monkeypatch):
    calls = []
    responses = [FakeResponse()]
    resolutions = []

    def dns(host, port, **kwargs):
        resolutions.append((host, port))
        return [(socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", ("93.184.216.34", port))]

    def connect(url, host, port, address, deadline):
        connection = FakeConnection(responses.pop(0))
        calls.append((url, host, port, address, connection))
        return connection

    monkeypatch.setattr(reader.socket, "getaddrinfo", dns)
    monkeypatch.setattr(reader, "_connect", connect)
    return responses, calls, resolutions


def error_code(url, code):
    with pytest.raises(reader.ResearchReadError) as failure:
        reader.read_article(url)
    assert failure.value.code == "E_RESEARCH_" + code
    assert failure.value.message
    return failure.value


@pytest.mark.parametrize("url", [
    "file:///etc/passwd", "ftp://public.example/a", "https://user:password@public.example/a",
    "https://user@public.example/a", "https://public.example\\@127.0.0.1/", "https://public.example/\r\nHost:x",
    "https://public.example:0/", "https://[fe80::1%25eth0]/", "http:///missing", "https://public.example:99999/",
])
def test_invalid_urls_are_rejected_before_transport(transport, url):
    error_code(url, "URL")
    assert not transport[1]


@pytest.mark.parametrize("host", [
    "127.0.0.1", "10.0.0.1", "192.168.1.2", "172.16.4.2", "169.254.169.254", "0.0.0.0",
    "100.64.0.1", "224.0.0.1", "198.18.0.1", "[::1]", "[::]", "[fc00::1]", "[fe80::1]",
    "[ff02::1]", "[::ffff:8.8.8.8]", "[2002:0808:0808::1]",
])
def test_non_public_ip_literals_are_rejected(transport, host):
    error_code("http://" + host + "/article", "ADDRESS")
    assert not transport[1]


@pytest.mark.parametrize("addresses", [["127.0.0.1"], ["93.184.216.34", "10.0.0.1"], ["::1"]])
def test_dns_all_answers_must_be_public(transport, monkeypatch, addresses):
    monkeypatch.setattr(reader.socket, "getaddrinfo", lambda *args, **kwargs: [
        (socket.AF_INET6 if ":" in address else socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP,
         "", (address, 443)) for address in addresses])
    error_code("https://public.example/", "ADDRESS")
    assert not transport[1]


def test_public_ipv6_literal_and_plain_text_hash(transport):
    result = reader.read_article("https://[2606:4700:4700::1111]/article#fragment")
    assert transport[1][0][3] == (socket.AF_INET6, "2606:4700:4700::1111")
    assert transport[2] == []
    assert result["url"] == result["final_url"] == "https://[2606:4700:4700::1111]/article"
    assert result["content_sha256"] == hashlib.sha256(result["text"].encode()).hexdigest()
    assert datetime.fromisoformat(result["retrieved_at"]).tzinfo is not None
    assert result["extraction_method"] == "plain_text"
    assert result["truncated"] is False


def test_html_uses_lxml_article_and_removes_navigation(transport):
    responses, calls, resolutions = transport
    markup = ("<html><head><title>图书讲解</title></head><body><nav>导航广告</nav>"
        "<aside>侧边推荐</aside><article><h1>如何讲书</h1><p>" + ARTICLE + "</p>"
        "<script>secret_script</script><div class='cookie-banner'>接受追踪</div>"
        "<p hidden>隐藏文本</p><p style='display: none'>隐藏样式</p></article>"
        "<footer>页尾版权</footer></body></html>")
    responses[:] = [FakeResponse(markup.encode(), headers={"Content-Type": "text/html; charset=utf-8"})]
    result = reader.read_article("https://public.example/文章?q=图书")
    assert result["title"] == "图书讲解"
    assert result["extraction_method"] == "lxml_article"
    assert ARTICLE in result["text"]
    for excluded in ("导航广告", "侧边推荐", "secret_script", "接受追踪", "隐藏文本", "隐藏样式", "页尾版权"):
        assert excluded not in result["text"]
    assert calls[0][4].calls[0][1].startswith("/%E6")


@pytest.mark.parametrize("wrapper,method", [("main", "lxml_main"), ("body", "lxml_body")])
def test_main_and_body_fallback(transport, wrapper, method):
    transport[0][:] = [FakeResponse(f"<html><{wrapper}><p>{ARTICLE}</p></{wrapper}></html>".encode(),
        headers={"Content-Type": "text/html"})]
    result = reader.read_article("https://public.example/")
    assert result["extraction_method"] == method
    assert ARTICLE in result["text"]


def test_gb18030_charset_and_meta_charset(transport):
    transport[0][:] = [FakeResponse(ARTICLE.encode("gb18030"),
        headers={"Content-Type": "text/plain; charset=gb18030"})]
    assert reader.read_article("http://public.example/")["text"] == ARTICLE
    transport[0][:] = [FakeResponse(("<meta charset='gb18030'><article>" + ARTICLE + "</article>").encode("gb18030"),
        headers={"Content-Type": "text/html"})]
    assert ARTICLE in reader.read_article("http://public.example/")["text"]


@pytest.mark.parametrize("status", [401, 403, 404, 429, 500, 503, 204])
def test_http_errors_never_become_articles(transport, status):
    transport[0][:] = [FakeResponse(status=status)]
    error_code("https://public.example/", "HTTP_STATUS")
    assert transport[1][0][4].closed


@pytest.mark.parametrize("title", ["Access denied", "404 Not Found", "Just a moment...", "人机验证", "请先登录"])
def test_soft_error_pages_are_rejected(transport, title):
    transport[0][:] = [FakeResponse(f"<title>{title}</title><article>{ARTICLE}</article>".encode(),
        headers={"Content-Type": "text/html; charset=utf-8"})]
    error_code("https://public.example/", "ERROR_PAGE")


@pytest.fixture
def unsuccessful_page():
    heading = "Request unsuccessful"
    paragraph = "The requested URL was rejected. Please consult with your administrator. " * 8
    expected = heading + "\n" + paragraph.strip()
    assert len(expected) == 596
    return ("<html><title>" + heading + "</title><body><main><h1>" + heading
            + "</h1><p>" + paragraph + "</p></main></body></html>").encode()


def test_596_character_interception_page_is_rejected(transport, unsuccessful_page):
    transport[0][:] = [FakeResponse(unsuccessful_page, headers={"Content-Type": "text/html; charset=utf-8"})]
    error_code("https://public.example/", "ERROR_PAGE")


@pytest.mark.parametrize("title", [
    "Request unsuccessful", "Request unsuccessful | Cloudflare", "Sorry, you have been blocked",
    "Checking if the site connection is secure", "Verifying you are human...",
    "Verify you are a human", "Please wait while we verify your browser",
    "Please enable cookies.", "Enable JavaScript and cookies to continue",
    "Sign in to Cloudflare Access", "Cloudflare Access | Login",
    "Attention Required! | Cloudflare", "Just a moment...",
])
def test_access_verification_titles_are_rejected(transport, title):
    transport[0][:] = [FakeResponse(f"<title>{title}</title><article><p>{ARTICLE}</p></article>".encode(),
        headers={"Content-Type": "text/html; charset=utf-8"})]
    error_code("https://public.example/", "ERROR_PAGE")


@pytest.mark.parametrize("prefix", ["Request unsuccessful", "Sorry, you have been blocked",
                                         "Enable JavaScript and cookies to continue"])
def test_access_verification_at_body_start_is_rejected(transport, prefix):
    transport[0][:] = [FakeResponse((prefix + "\n" + ARTICLE).encode())]
    error_code("https://public.example/", "ERROR_PAGE")


@pytest.mark.parametrize("phrase", ["Request unsuccessful", "Sorry, you have been blocked",
                                         "Checking if the site connection is secure", "Cloudflare Access"])
def test_article_quoting_access_errors_remains_readable(transport, phrase):
    title = phrase + " troubleshooting guide"
    markup = (f"<html><title>{title}</title><article><h1>{title}</h1>"
              f"<p>The following error is quoted for diagnosis: {phrase}.</p><p>{ARTICLE}</p>"
              f"<blockquote>{phrase}</blockquote></article></html>")
    transport[0][:] = [FakeResponse(markup.encode(), headers={"Content-Type": "text/html; charset=utf-8"})]
    result = reader.read_article("https://public.example/")
    assert phrase in result["text"]
    assert ARTICLE in result["text"]


def test_short_and_navigation_only_pages_are_rejected(transport):
    transport[0][:] = [FakeResponse(b"too short")]
    error_code("https://public.example/", "TOO_SHORT")
    transport[0][:] = [FakeResponse(("<html><nav>" + ARTICLE + "</nav><body><p>短文</p></body></html>").encode(),
        headers={"Content-Type": "text/html"})]
    error_code("https://public.example/", "TOO_SHORT")


def test_redirect_validates_each_hop_and_does_not_forward_cookies(transport, monkeypatch):
    monkeypatch.setenv("HTTPS_PROXY", "http://secret:proxy@127.0.0.1:9999")
    transport[0][:] = [FakeResponse(status=302, headers={"Location": "https://other.example/final",
        "Set-Cookie": "session=secret"}), FakeResponse()]
    result = reader.read_article("https://public.example/start")
    assert result["final_url"] == "https://other.example/final"
    assert [host for host, port in transport[2]] == ["public.example", "other.example"]
    for item in transport[1]:
        method, target, headers = item[4].calls[0]
        assert method == "GET"
        assert not {"cookie", "authorization", "proxy-authorization", "referer"}.intersection(
            name.lower() for name in headers)
        assert item[4].closed


@pytest.mark.parametrize("location,code", [
    ("http://127.0.0.1/private", "ADDRESS"), ("http://[::1]/", "ADDRESS"),
    ("http://user:pass@public.example/", "URL"), ("file:///private", "URL"),
])
def test_redirect_to_unsafe_destination_is_rejected(transport, location, code):
    transport[0][:] = [FakeResponse(status=302, headers={"Location": location})]
    error_code("https://public.example/", code)
    assert len(transport[1]) == 1


def test_same_host_redirect_rechecks_changed_dns(transport, monkeypatch):
    answers = iter(["93.184.216.34", "127.0.0.1"])
    monkeypatch.setattr(reader.socket, "getaddrinfo", lambda *args, **kwargs: [
        (socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", (next(answers), 443))])
    transport[0][:] = [FakeResponse(status=302, headers={"Location": "/new"})]
    error_code("https://public.example/", "ADDRESS")
    assert len(transport[1]) == 1


def test_redirect_loop_and_limit(transport):
    transport[0][:] = [FakeResponse(status=302, headers={"Location": "/"})]
    error_code("https://public.example/", "REDIRECT")
    transport[0][:] = [FakeResponse(status=302, headers={"Location": "/page-" + str(index)})
        for index in range(reader.MAX_REDIRECTS + 1)]
    error_code("https://public.example/", "REDIRECT")


@pytest.mark.parametrize("headers,code", [
    ({"Content-Type": "application/pdf"}, "CONTENT_TYPE"),
    ({"Content-Encoding": "gzip"}, "CONTENT_ENCODING"),
    ({"Content-Length": "999999999"}, "TOO_LARGE"),
    ({"Content-Length": "not-a-number"}, "RESPONSE"),
    ({"Content-Type": "text/plain; charset=imaginary"}, "CHARSET"),
])
def test_response_headers_are_checked(transport, headers, code):
    transport[0][:] = [FakeResponse(headers=headers)]
    error_code("https://public.example/", code)


def test_response_stream_size_limit_even_without_length(transport):
    transport[0][:] = [FakeResponse(b"x" * (reader.MAX_RESPONSE_BYTES + 1))]
    error_code("https://public.example/", "TOO_LARGE")


def test_body_truncation_hashes_returned_text(transport):
    transport[0][:] = [FakeResponse((ARTICLE * 150).encode())]
    result = reader.read_article("https://public.example/")
    assert len(result["text"]) == 40_000
    assert result["truncated"] is True
    assert result["content_sha256"] == hashlib.sha256(result["text"].encode()).hexdigest()


def test_incomplete_response_rejected(transport):
    transport[0][:] = [FakeResponse(headers={"Content-Length": "2000000"})]
    error_code("https://public.example/", "RESPONSE")


def test_timeout_covers_blocked_dns_without_late_connection(transport, monkeypatch):
    entered, release, returned = threading.Event(), threading.Event(), threading.Event()

    def blocked_dns(*args, **kwargs):
        entered.set()
        release.wait(2)
        returned.set()
        return [(socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", ("93.184.216.34", 443))]

    monkeypatch.setattr(reader.socket, "getaddrinfo", blocked_dns)
    monkeypatch.setattr(reader, "TOTAL_TIMEOUT_SECONDS", .05)
    started = time.monotonic()
    try:
        error_code("https://public.example/", "TIMEOUT")
        assert time.monotonic() - started < .5
        assert entered.is_set()
    finally:
        release.set()
    assert returned.wait(1)
    assert not transport[1]


def test_timeout_during_stream_and_error_messages_hide_details(transport):
    response = FakeResponse()

    def timed_out(size):
        raise socket.timeout("credential=hidden file=D:/private")

    response.read1 = timed_out
    transport[0][:] = [response]
    failure = error_code("https://public.example/", "TIMEOUT")
    assert "hidden" not in failure.message
    assert transport[1][0][4].closed


@pytest.mark.parametrize("secure", [False, True])
def test_real_connection_pins_ip_and_tls_uses_original_host(monkeypatch, secure):
    sockets, tls_hosts = [], []

    def create_socket(*args):
        sock = FakeSocket(*args)
        sockets.append(sock)
        return sock

    class TLSContext:
        def wrap_socket(self, sock, server_hostname):
            tls_hosts.append(server_hostname)
            return sock

    monkeypatch.setattr(reader.socket, "socket", create_socket)
    monkeypatch.setattr(reader.socket, "getaddrinfo", lambda *args, **kwargs: pytest.fail("second DNS lookup"))
    monkeypatch.setattr(reader.ssl, "create_default_context", TLSContext)
    scheme, port = ("https", 443) if secure else ("http", 80)
    connection = reader._connect(scheme + "://public.example/", "public.example", port,
                                 (socket.AF_INET, "93.184.216.34"), reader._Deadline())
    assert sockets[0].destination == ("93.184.216.34", port)
    assert connection.host == "public.example"
    assert tls_hosts == (["public.example"] if secure else [])
    connection.close()


def test_tls_validation_uses_secure_default_context():
    context = ssl.create_default_context()
    assert context.check_hostname
    assert context.verify_mode == ssl.CERT_REQUIRED


def test_dual_stack_prefers_public_ipv4_with_shared_deadline(transport, monkeypatch):
    monkeypatch.setattr(reader.socket, "getaddrinfo", lambda *args, **kwargs: [
        (socket.AF_INET6, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", ("2606:4700:4700::1111", 443, 0, 0)),
        (socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", ("93.184.216.34", 443))])
    reader.read_article("https://public.example/")
    assert transport[1][0][3] == (socket.AF_INET, "93.184.216.34")


def test_timed_out_dns_retains_slots_until_workers_exit(transport, monkeypatch):
    slots = threading.BoundedSemaphore(4)
    release = threading.Event()
    resolver_count = []
    original_resolve = reader._resolve

    def blocked_resolve(*args):
        resolver_count.append(1)
        release.wait(2)
        return original_resolve(*args)

    monkeypatch.setattr(reader, "_READ_SLOTS", slots)
    monkeypatch.setattr(reader, "_resolve", blocked_resolve)
    monkeypatch.setattr(reader, "TOTAL_TIMEOUT_SECONDS", .02)
    try:
        for index in range(4):
            error_code("https://public.example/", "TIMEOUT")
        error_code("https://public.example/", "BUSY")
        assert len(resolver_count) == 4
        assert not transport[1]
    finally:
        release.set()
    acquired = []
    try:
        for index in range(4):
            assert slots.acquire(timeout=1)
            acquired.append(True)
    finally:
        for item in acquired:
            slots.release()


def test_success_and_errors_release_reading_slot(transport, monkeypatch):
    slots = threading.BoundedSemaphore(1)
    monkeypatch.setattr(reader, "_READ_SLOTS", slots)
    reader.read_article("https://public.example/")
    transport[0][:] = [FakeResponse(status=403)]
    error_code("https://public.example/", "HTTP_STATUS")
    assert slots.acquire(blocking=False)
    slots.release()


def test_worker_start_failure_releases_slot(transport, monkeypatch):
    slots = threading.BoundedSemaphore(1)
    monkeypatch.setattr(reader, "_READ_SLOTS", slots)

    def failed_start(worker):
        raise RuntimeError("unavailable")

    monkeypatch.setattr(reader.threading.Thread, "start", failed_start)
    error_code("https://public.example/", "BUSY")
    assert slots.acquire(blocking=False)
    slots.release()
