"""The 360 push channel: the long-lived connections of the robot and the apps."""

import contextlib
import json
import socket
import threading
import time

from . import app_channel, live_updates, push_protocol, remote_control, robot, settings
from .logs import log
from .state import STATE

MAGIC = b"\x00\x05"
PING, PONG, LOGIN, DATA, ACK, LOGIN_ACCEPTED = 0, 1, 2, 3, 4, 6
ROBOT_PRODUCT = 60008
KEEPALIVE_OPTIONS = (("TCP_KEEPIDLE", 60), ("TCP_KEEPINTVL", 20), ("TCP_KEEPCNT", 3))
STALE_CHECK_SECONDS = 20
STALE_ROBOT_SECONDS = 90


class ProtocolError(Exception):
    pass


def frame_head(frame_type):
    return MAGIC + frame_type.to_bytes(2, "big")


def login_product(user):
    try:
        return int(user.rsplit("@", 1)[1])
    except (IndexError, ValueError):
        return ROBOT_PRODUCT


class PushConnection:
    def __init__(self, conn, peer, first_chunk):
        self.conn = conn
        self.peer = peer
        self.buffer = bytearray(first_chunk)
        self.sequence = {"seq": push_protocol.FIRST_SEQUENCE}
        self.is_robot = False
        self.last_activity = time.monotonic()
        self.ended = threading.Event()
        self.handlers = {PING: self.answer_ping, PONG: self.note_pong, LOGIN: self.log_in,
                         ACK: self.note_ack, DATA: self.receive_data}

    def log(self, message):
        log(f"PUSH {self.peer} {message}")

    def serve(self):
        self.configure_socket()
        log(f"PUSH(local) connect from {self.peer}")
        threading.Thread(target=self.close_when_stale, daemon=True).start()
        try:
            while self.wait_for_frame():
                self.handle_frame()
                self.last_activity = time.monotonic()
        except ProtocolError as error:
            self.log(str(error))
        except (ConnectionResetError, BrokenPipeError):
            self.log("reset")
        except ConnectionError as error:
            self.log(f"{error}; partial buf: {bytes(self.buffer[:80]).hex()}")
        except Exception as error:
            self.log(f"error: {error!r}")
        finally:
            self.ended.set()
            self.disconnect()

    def configure_socket(self):
        self.conn.settimeout(1)
        self.conn.setsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)
        for option, value in KEEPALIVE_OPTIONS:
            if hasattr(socket, option):
                with contextlib.suppress(OSError):
                    self.conn.setsockopt(socket.IPPROTO_TCP, getattr(socket, option), value)

    def close_when_stale(self):
        while not self.ended.wait(STALE_CHECK_SECONDS):
            idle = time.monotonic() - self.last_activity
            if self.is_robot and idle >= STALE_ROBOT_SECONDS:
                self.log(f"no traffic for {idle:.0f}s; closing stale robot session")
                with contextlib.suppress(OSError):
                    self.conn.shutdown(socket.SHUT_RDWR)
                return

    def disconnect(self):
        if robot.CHANNEL["conn"] is self.conn:
            robot.CHANNEL["conn"] = None
            remote_control.close()
            live_updates.publish()
            self.log("robot command channel disarmed")
        with app_channel.CLIENTS_LOCK:
            if self.conn in app_channel.CLIENTS:
                app_channel.CLIENTS.remove(self.conn)
                self.log(f"app client removed; {len(app_channel.CLIENTS)} left")

    def receive(self):
        """Returns the next bytes; the 1 s socket timeout only means that nothing came yet."""
        while True:
            with contextlib.suppress(TimeoutError):
                return self.conn.recv(65536)

    def wait_for_frame(self):
        while len(self.buffer) < 4:
            chunk = self.receive()
            if not chunk:
                self.log("closed")
                return False
            self.buffer += chunk
        return True

    def take(self, size):
        while len(self.buffer) < size:
            chunk = self.receive()
            if not chunk:
                raise ConnectionError("closed mid-frame")
            self.buffer += chunk
        taken = bytes(self.buffer[:size])
        del self.buffer[:size]
        return taken

    def take_number(self, size):
        return int.from_bytes(self.take(size), "big")

    def take_text(self):
        return self.take(self.take_number(2)).decode("utf-8", "replace")

    def send(self, packet):
        with robot.CHANNEL["lock"]:    # shared with the commands sent to the robot
            self.conn.sendall(packet)

    def handle_frame(self):
        start = bytes(self.buffer[:48])
        if self.take(2) != MAGIC:
            raise ProtocolError(f"bad magic: {start[:32].hex()}")
        frame_type = self.take_number(2)
        handler = self.handlers.get(frame_type)
        if handler is None:
            raise ProtocolError(f"unknown type={frame_type:#06x} buf_head={start.hex()}")
        handler()

    def answer_ping(self):
        self.send(frame_head(PONG))

    def note_pong(self):
        self.log("pong")

    def note_ack(self):
        self.log(f"ACK {self.take_text()}")

    def log_in(self):
        text = self.take_text()
        fields = dict(line.split(":", 1) for line in text.split("\n") if ":" in line)
        user = fields.get("u", "")
        product = login_product(user)
        self.is_robot = settings.ROBOT_SN in user
        self.log(f"LOGIN: {text!r} (product={product}, role={'robot' if self.is_robot else 'app'})")
        answer = f"id:{product}\nr:0".encode()
        self.send(frame_head(LOGIN_ACCEPTED) + len(answer).to_bytes(2, "big") + answer)
        if self.is_robot:
            robot.CHANNEL["conn"] = self.conn
            robot.CHANNEL["seq"] = self.sequence
            live_updates.publish()
            self.log("-> robot login accepted; command channel armed")
        else:
            held = app_channel.add_client(self.conn)
            self.log(f"-> app login accepted; {len(app_channel.CLIENTS)} app client(s)")
            app_channel.flush_held_replies(held)

    def receive_data(self):
        ack = self.take_text()
        rest = self.take(self.take_number(4))
        sequence = int.from_bytes(rest[:8], "big")
        product = int.from_bytes(rest[8:12], "big")
        size = int.from_bytes(rest[12:16], "big")
        payload = rest[16:16 + size]
        self.log(f"DATA type={DATA:#06x} {ack} seq={sequence:#x} product={product} payload[{size}]")
        settings.capture("push", payload)
        self.log_payload(payload)
        answer = b"ack:" + (ack.partition(":")[2] or "0").encode()
        self.send(frame_head(ACK) + len(answer).to_bytes(2, "big") + answer)

    @staticmethod
    def log_payload(payload):
        try:
            message = json.loads(payload)
            log(f"   payload json keys: {list(message)} encrypt={message.get('encrypt')}")
        except (ValueError, TypeError, AttributeError):
            log(f"   payload not json, head: {payload[:64].hex()}")
            return
        if message.get("encrypt") == 1 and STATE.get("pushkey"):
            try:
                log(f"   !!! decrypted: {push_protocol.decrypt_b64(STATE['pushkey'], message['data'])[:500]}")
            except Exception as error:
                log(f"   decrypt failed: {error}")
        elif message.get("encrypt") == 0:
            log(f"   plaintext data: {str(message.get('data'))[:300]}")


def serve(conn, peer, first_chunk):
    PushConnection(conn, peer, first_chunk).serve()
