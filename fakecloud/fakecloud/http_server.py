"""HTTP/1.1 connections: reads requests and writes the answers of the web app and the cloud API."""

import contextlib
import json
import ssl

from . import cloud_api, pwa_api, settings
from .logs import log

LINE_END = b"\r\n"
HEAD_END = LINE_END * 2


class ConnectionEnded(Exception):
    pass


def receive(conn):
    chunk = conn.recv(65536)
    if not chunk:
        raise ConnectionEnded
    return chunk


def parse_head(head):
    first, *lines = head.split(LINE_END)
    try:
        method, path, _ = first.split(b" ", 2)
    except ValueError as error:
        raise ConnectionEnded from error
    headers = {}
    for line in lines:
        name, separator, value = line.partition(b": ")
        if separator:
            headers[name.decode("latin1").lower()] = value.decode("latin1")
    return method.decode(), path.decode("latin1"), headers


def read_request(conn, buffer):
    """Returns (method, path, headers, body, the bytes that follow the request)."""
    while HEAD_END not in buffer:
        buffer += receive(conn)
    head, buffer = buffer.split(HEAD_END, 1)
    method, path, headers = parse_head(head)
    length = int(headers.get("content-length", "0") or "0")
    if length and headers.get("expect", "").lower() == "100-continue":
        conn.sendall(b"HTTP/1.1 100 Continue\r\n\r\n")
    while len(buffer) < length:
        buffer += receive(conn)
    return method, path, headers, buffer[:length], buffer[length:]


def log_request(peer, method, path, headers, body, config):
    known = path.startswith(cloud_api.FAKED_PREFIXES)
    log(f"HTTP {method} {path}  Host={headers.get('host', '?')}  from={peer}  len={len(body)}"
        f"{'' if known else '  [UNKNOWN path, generic answer]'}")
    if config.get("debug_capture"):
        log(f"   hdrs: {json.dumps(headers)[:400]}")
        if body:
            settings.capture("body", body)
            log(f"   body head: {body[:300]!r}")


def answer_cloud_request(conn, peer, method, path, headers, body):
    """Returns whether the connection can be used for the next request."""
    config = settings.live_config()
    log_request(peer, method, path, headers, body, config)
    status, content_type, content = cloud_api.answer(method, path, headers, body, config,
                                                     conn.getsockname()[0])
    # uploads (multipart) get Connection: close — embedded clients often
    # read-to-close and mis-handle keep-alive on big posts
    close_after = ("multipart/form-data" in headers.get("content-type", "")
                   or config.get("close_after_response"))
    conn.sendall(f"HTTP/1.1 {status} OK\r\nContent-Type: {content_type}\r\n"
                 f"Content-Length: {len(content)}\r\n"
                 f"Connection: {'close' if close_after else 'keep-alive'}\r\n\r\n".encode() + content)
    log(f"   -> {status} {len(content)}B  {content[:200]!r}")
    settings.capture("response", f"{peer} {method} {path} {status}\n".encode() + content)
    return not close_after


def serve(conn, peer, first_chunk):
    conn.settimeout(120)
    buffer = first_chunk
    try:
        while True:
            method, path, headers, body, buffer = read_request(conn, buffer)
            if pwa_api.handle(conn, method, path, headers, body, peer):
                return
            if not answer_cloud_request(conn, peer, method, path, headers, body):
                with contextlib.suppress(OSError):
                    conn.close()
                return
    except (ConnectionEnded, TimeoutError, ssl.SSLError, ConnectionResetError):
        return
    except Exception as error:
        log(f"HTTP error from {peer}: {error!r}")
