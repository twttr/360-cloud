"""Push packets: framing, and AES-128-CBC with pushKey[:16] as key and IV."""

import base64
import json
import secrets

from Crypto.Cipher import AES

FIRST_SEQUENCE = 0x5A61111111111111


def _key_bytes(pushkey):
    return pushkey[:16].encode("utf-8")


def decrypt_b64(pushkey, b64):
    k = _key_bytes(pushkey)
    pt = AES.new(k, AES.MODE_CBC, k).decrypt(base64.b64decode(b64))
    return pt[: -pt[-1]].decode("utf-8", "replace")


def encrypt_b64(pushkey, plaintext):
    k = _key_bytes(pushkey)
    raw = plaintext.encode()
    pad = 16 - len(raw) % 16
    raw += bytes([pad]) * pad
    ct = AES.new(k, AES.MODE_CBC, k).encrypt(raw)
    return base64.b64encode(ct).decode()


def build_packet(inner: dict, pushkey: str, product_id: int = 60008,
                 seq_state: dict = None, encrypt: bool = True):
    """Frame a server->robot push packet (cavefire Server_Packet format)."""
    data = encrypt_b64(pushkey, json.dumps(inner)) if encrypt else json.dumps(inner, ensure_ascii=False)
    payload = json.dumps({"data": data, "devType": 3, "encrypt": 1 if encrypt else 0},
                         ensure_ascii=False).encode()
    ack_nr = secrets.randbelow(90000) + 1000
    ack = f"ack:{ack_nr}".encode()
    if seq_state is None:
        seq_state = {"seq": FIRST_SEQUENCE}
    seq_state["seq"] = (seq_state["seq"] + ack_nr) & 0xFFFFFFFFFFFFFFFF
    pkt = bytearray()
    pkt += (0x0005).to_bytes(2, "big") + (0x0003).to_bytes(2, "big")
    pkt += len(ack).to_bytes(2, "big") + ack
    pkt += (len(payload) + 16).to_bytes(4, "big")
    pkt += seq_state["seq"].to_bytes(8, "big")
    pkt += product_id.to_bytes(4, "big")
    pkt += len(payload).to_bytes(4, "big") + payload
    return bytes(pkt), ack_nr
