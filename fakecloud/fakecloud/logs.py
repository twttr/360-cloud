"""Log lines on stdout; Docker rotates them."""

import datetime


def log(msg):
    line = datetime.datetime.now().isoformat(timespec="milliseconds") + " " + msg
    print(line, flush=True)   # stdout only: Docker rotates it
