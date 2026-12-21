"""Strictly scoped streaming reads. Keep bearer URLs in memory only."""

import ipaddress
import json
import re
import socket
from urllib.parse import urlsplit

import httpx

from backend.adapters.live import quiet_http
from backend.adapters.sync import stop_reason

NOTES = "share.note.youdao.com"
IMAGE_HOSTS = {"images.zsxq.com", "image.zsxq.com"}
FILE_HOSTS = {"files.zsxq.com", "file.zsxq.com"}
NOTE_LINK = re.compile(
    r"https://share\.note\.youdao\.com/(?:s/|web/#/note/|web/#/share/|web/\?id=)([A-Za-z0-9_-]{1,128})"
)
NOTE_LIMIT = 2_000_000
IMAGE_LIMIT = 10_000_000
FILE_LIMIT = 32_000_000


class AccessStop(ValueError):
    """A denied or timed out request must not switch transports."""


def note_id(url):
    match = NOTE_LINK.fullmatch(url)
    if not match:
        raise ValueError("笔记链接无效")
    return match[1]


def resolve(host):
    return socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)


def public_address(host):
    addresses = {ipaddress.ip_address(addr[0]) for *_, addr in resolve(host)}
    if not addresses or any(
        not ip.is_global
        or ip.is_multicast
        or ip.is_reserved
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_unspecified
        or getattr(ip, "ipv4_mapped", None)
        for ip in addresses
    ):
        raise AccessStop("非公网地址")
    return str(min(addresses, key=lambda ip: ip.version))


class PinnedTransport(httpx.HTTPTransport):
    def handle_request(self, request):
        # Pin the resolution, preserving the original Host, SNI and cert check.
        host = request.url.host
        request.extensions["sni_hostname"] = host
        request.url = request.url.copy_with(host=public_address(host))
        return super().handle_request(request)


def read(url, hosts, limit, referer=None):
    stop = ""
    try:
        if (
            not isinstance(url, str)
            or not re.fullmatch(r"https://[!-~]+", url)
            or "\\" in url
        ):
            raise ValueError
        parts = urlsplit(url)
        if (
            parts.netloc not in hosts
            or parts.fragment
            or not parts.path.startswith("/")
        ):
            raise ValueError
        headers = {"Accept-Encoding": "identity"}
        if referer:
            headers["Referer"] = referer
        with (
            quiet_http(),
            httpx.Client(
                transport=PinnedTransport(trust_env=False),
                trust_env=False,
                follow_redirects=False,
                timeout=httpx.Timeout(20, connect=5),
            ) as client,
            client.stream("GET", url, headers=headers) as response,
        ):
            if reason := stop_reason({"status": response.status_code}):
                if reason != "响应异常":
                    raise AccessStop(reason)
            if (
                response.status_code != 200
                or response.headers.get("content-encoding", "identity") != "identity"
            ):
                raise ValueError
            length = int(response.headers.get("content-length", "0"))
            if not 0 <= length <= limit:
                raise ValueError
            buf = bytearray()
            for block in response.iter_bytes(65536):
                if len(buf) + len(block) > limit:
                    raise ValueError
                buf.extend(block)
            if not buf or (length and len(buf) != length):
                raise ValueError
            return bytes(buf)
    except AccessStop:
        raise
    except httpx.TimeoutException:
        stop = "TIMEOUT"
    except Exception:
        pass
    if stop:
        raise AccessStop(stop)
    raise ValueError("内容读取失败")


def http_note(url, headers):
    referer = headers["Referer"]
    expected = f"https://{NOTES}/yws/public/note/{note_id(referer)}?sev=j1"
    if url != expected:
        raise ValueError("笔记路径无效")
    try:
        response = json.loads(read(url, {NOTES}, NOTE_LIMIT, referer))
        if isinstance(response, dict) and (reason := stop_reason(response)):
            if reason != "响应异常":
                raise AccessStop(reason)
            raise ValueError
        return response
    except AccessStop:
        raise
    except (ValueError, RecursionError):
        pass
    raise ValueError("笔记解析失败")


def browser_note(client, url):
    nid = note_id(url)
    share = f"https://{NOTES}/ynoteshare/index.html?id={nid}&type=note"
    response = client.request("youdao", "note", share)
    if client.stopped:
        raise ValueError("笔记未读取")
    return response


def image(item):
    for size in ("original", "large", "thumbnail"):
        if url := item.get(size, {}).get("url"):
            return read(url, IMAGE_HOSTS, IMAGE_LIMIT)
    return read(item.get("url"), IMAGE_HOSTS, IMAGE_LIMIT)


def download(url):
    return read(url, FILE_HOSTS, FILE_LIMIT)


def local_ocr(raw):
    # Optional local package with bundled models. No remote vision authority.
    from rapidocr_onnxruntime import RapidOCR

    result, _ = RapidOCR()(raw)
    return "\n".join(line[1] for line in result or [])
