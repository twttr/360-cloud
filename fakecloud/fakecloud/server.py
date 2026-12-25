"""Start-up, listening sockets and background workers."""

import contextlib
import os
import signal
import socket
import ssl
import threading
import time
import urllib.request

from . import http_server, push_server, remote_control, room_naming, runs, scheduler, settings, state
from .logs import log
from .state import save_state

HTTP_METHODS = (b"GET ", b"POST", b"PUT ", b"HEAD", b"DELE", b"OPTI")


def make_ssl_ctx():
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(settings.CERT, settings.KEY)
    ctx.sni_callback = log_requested_name
    return ctx


def log_requested_name(sock, name, _):
    host, port = sock.getpeername()[:2]
    log(f"TLS SNI {name!r} from {host}:{port}")


class Mux:
    def __init__(self, port, ssl_ctx=None):
        self.port = port
        self.ssl_ctx = ssl_ctx
        s = socket.socket()
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        s.bind(("0.0.0.0", port))
        s.listen(64)
        self.sock = s

    def serve(self):
        log(f"mux listening on :{self.port} ({'TLS' if self.ssl_ctx else 'plain'})")
        while True:
            try:
                conn, addr = self.sock.accept()
            except OSError:
                return
            threading.Thread(target=self.dispatch, args=(conn, addr), daemon=True).start()

    def dispatch(self, conn, addr):
        peer = f"{addr[0]}:{addr[1]}"
        try:
            conn.settimeout(15)
            first = conn.recv(4096, socket.MSG_PEEK)
            if first[:2] == b"\x16\x03" and self.ssl_ctx:
                conn = self.ssl_ctx.wrap_socket(conn, server_side=True)
                first = conn.recv(65536)
            else:
                first = conn.recv(65536) if first else b""
            if first[:4] in HTTP_METHODS:
                http_server.serve(conn, peer, first)
            elif first[:2] == b"\x00\x05":
                push_server.serve(conn, peer, first)
            elif first:
                log(f"{peer}: unknown protocol, first bytes {first[:32].hex()}")
        except ssl.SSLError as e:
            log(f"TLS HANDSHAKE FAIL {peer}: {e}")
        except TimeoutError:
            log(f"{peer}: timeout before first bytes")
        except Exception as e:
            log(f"{peer}: dispatch error {e!r}")
        finally:
            with contextlib.suppress(OSError):
                conn.close()


def lan_ip():
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("192.0.2.1", 80))
        return s.getsockname()[0]
    except Exception:
        return "127.0.0.1"
    finally:
        s.close()


def main():
    settings.create_directories()
    if not settings.FAKE_IP:
        settings.FAKE_IP = lan_ip()
    state.load_state()
    room_naming.restore_lost_room_names()
    log(f"=== fakecloud v3.0 up  http=:{settings.HTTP_PORT} tls=:{settings.TLS_PORT} fake_ip={settings.FAKE_IP} "
        f"cert={settings.CERT}")
    # Blocked in every thread and awaited below: a handler runs only in the main thread,
    # which stays asleep when the kernel hands the signal to another one.
    signal.pthread_sigmask(signal.SIG_BLOCK, {signal.SIGTERM})
    threading.Thread(target=Mux(settings.HTTP_PORT).serve, daemon=True).start()
    if settings.TLS_PORT > 0:
        threading.Thread(target=Mux(settings.TLS_PORT, make_ssl_ctx()).serve, daemon=True).start()
    else:
        log("TLS listener DISABLED (TLS_PORT=0)")
    threading.Thread(target=nextdns_watchdog, daemon=True).start()
    threading.Thread(target=scheduler.worker, daemon=True).start()
    threading.Thread(target=runs.path_worker, daemon=True).start()
    threading.Thread(target=remote_control.watchdog, daemon=True).start()
    signal.sigwait({signal.SIGTERM})
    save_state()
    os._exit(0)


def nextdns_watchdog():
    """Self-heal the NextDNS linked-IP (Starlink CGNAT rotates; without this the
    profile silently stops applying and the robot re-homes to the real cloud)."""
    url = os.environ.get("NEXTDNS_LINKIP_URL", "")
    if not url:
        return
    time.sleep(60)
    while True:
        try:
            with urllib.request.urlopen(url, timeout=10) as r:
                body = r.read().decode().strip()
            log(f"nextdns linkip refresh -> {body}")
        except Exception as e:
            log(f"nextdns linkip refresh failed: {e!r}")
        time.sleep(300)
