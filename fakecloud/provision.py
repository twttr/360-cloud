#!/usr/bin/env python3
"""Experimental 360 S7 AP provisioning companion; requires PyCryptodome."""

import argparse
import base64
import datetime
import getpass
import json
import secrets
import socket
import struct
import sys

try:
    from Crypto.Cipher import AES
except ImportError:
    sys.exit("Install PyCryptodome first: python3 -m pip install pycryptodome")

P = 0xFFFFFFFDFFFFFFFFFFFFFFFFFFFFFFFF
A = P - 3
B = 0xE87579C11079F43DD824993C2CEE5ED3
G = (0x161FF7528B899B2D0C28607CA52C5B86,
     0xCF5AC8395BAFEB13C02DA292DDED7A83)
N = 0xFFFFFFFE0000000075A30D1B9038A115


def ec_add(first, second):
    if first is None:
        return second
    if second is None:
        return first
    x1, y1 = first
    x2, y2 = second
    if x1 == x2 and (y1 + y2) % P == 0:
        return None
    if first == second:
        slope = (3 * x1 * x1 + A) * pow(2 * y1, -1, P) % P
    else:
        slope = (y2 - y1) * pow(x2 - x1, -1, P) % P
    x3 = (slope * slope - x1 - x2) % P
    return x3, (slope * (x1 - x3) - y1) % P


def ec_multiply(scalar, point):
    result = None
    while scalar:
        if scalar & 1:
            result = ec_add(result, point)
        point = ec_add(point, point)
        scalar >>= 1
    return result


def ec_public(private):
    return ec_multiply(private, G)


def ec_shared(private, encoded):
    raw = base64.b64decode(encoded, validate=True)
    if len(raw) != 32:
        raise ValueError("The robot returned an invalid ECDH public key")
    point = int.from_bytes(raw[:16], "big"), int.from_bytes(raw[16:], "big")
    x, y = point
    if not (0 <= x < P and 0 <= y < P) or (y * y - x * x * x - A * x - B) % P:
        raise ValueError("The robot returned a point outside secp128r1")
    shared = ec_multiply(private, point)
    if shared is None:
        raise ValueError("ECDH produced the point at infinity")
    return base64.b64encode(shared[0].to_bytes(16, "big")).decode()[:16]


def send_frame(sock, directive, data):
    payload = json.dumps({"directive": directive, "data": data},
                         ensure_ascii=False, separators=(",", ":")).encode()
    sock.sendall(struct.pack(">I", len(payload)) + payload)


def receive_frame(sock):
    header = bytearray()
    while len(header) < 4:
        chunk = sock.recv(4 - len(header))
        if not chunk:
            raise ConnectionError("The robot closed the provisioning connection")
        header.extend(chunk)
    length = struct.unpack(">I", header)[0]
    if not 1 <= length <= 1048576:
        raise ValueError("Invalid provisioning frame length")
    payload = bytearray()
    while len(payload) < length:
        chunk = sock.recv(length - len(payload))
        if not chunk:
            raise ConnectionError("The robot closed the connection mid-frame")
        payload.extend(chunk)
    response = json.loads(payload)
    if not isinstance(response, dict):
        raise ValueError("Invalid provisioning response")
    return response


def encrypt_settings(settings, key):
    raw = json.dumps(settings, ensure_ascii=False, separators=(",", ":")).encode()
    raw += bytes(16 - len(raw) % 16)
    encrypted = AES.new(key.encode("ascii"), AES.MODE_ECB).encrypt(raw)
    return base64.b64encode(encrypted).decode()


def provision(args, wifi_password):
    private = secrets.randbelow(N - 1) + 1
    public = ec_public(private)
    public_code = base64.b64encode(public[0].to_bytes(16, "big")
                                   + public[1].to_bytes(16, "big")).decode()
    try:
        json.loads(args.extra)
    except ValueError as error:
        raise ValueError("--extra must contain valid JSON") from error
    timezone = round(datetime.datetime.now().astimezone().utcoffset().total_seconds() / 3600)
    settings = {
        "code": args.code,
        "extra": args.extra,
        "fc_port": args.fc_port,
        "iot_port": args.iot_port,
        "iot_tls_port": args.iot_tls_port,
        "mode": args.mode,
        "region": args.region,
        "timestamp": int(datetime.datetime.now().timestamp()),
        "timezone": timezone if timezone > 0 else 24 - abs(timezone),
        "wifi_psk": wifi_password,
        "wifi_ssid": args.ssid,
    }
    with socket.create_connection((args.host, args.port), timeout=args.timeout) as sock:
        sock.settimeout(args.timeout)
        send_frame(sock, "get_dev_info", {"fc_ver": args.fc_version})
        device_info = receive_frame(sock)
        if device_info.get("errcode", 0) != 0:
            raise RuntimeError(f"Robot rejected device-info exchange: {device_info}")
        print("Device info received:", json.dumps(device_info, ensure_ascii=False))
        send_frame(sock, "QSVR", {"code": public_code})
        response = receive_frame(sock)
        robot_code = (response.get("data") or {}).get("code")
        if not isinstance(robot_code, str):
            raise ValueError(f"Robot did not return its public key: {response}")
        key = ec_shared(private, robot_code)
        send_frame(sock, "active", {"encrypt": encrypt_settings(settings, key)})
        result = receive_frame(sock)
        if result.get("errcode") != 0:
            raise RuntimeError(f"Provisioning failed: {result}")
        print("Provisioning accepted. The robot should now join the configured Wi-Fi network.")


def main():
    parser = argparse.ArgumentParser(
        description="Experimental 360 S7 AP provisioning. Put only your own robot in pairing mode first.")
    parser.add_argument("--host", required=True, help="Robot AP gateway address")
    parser.add_argument("--port", type=int, default=65360)
    parser.add_argument("--ssid", required=True, help="Home Wi-Fi SSID")
    parser.add_argument("--code", required=True, help="Activation code from the official pairing flow")
    parser.add_argument("--region", default="cn")
    parser.add_argument("--fc-port", type=int, default=443)
    parser.add_argument("--iot-port", type=int, default=80)
    parser.add_argument("--iot-tls-port", type=int, default=443)
    parser.add_argument("--mode", type=int, default=0)
    parser.add_argument("--extra", default="{}", help="Activation metadata JSON")
    parser.add_argument("--fc-version", default="1")
    parser.add_argument("--timeout", type=float, default=15)
    args = parser.parse_args()
    wifi_password = getpass.getpass("Home Wi-Fi password: ")
    try:
        provision(args, wifi_password)
    except (OSError, ValueError, RuntimeError) as error:
        sys.exit(str(error))


if __name__ == "__main__":
    main()
