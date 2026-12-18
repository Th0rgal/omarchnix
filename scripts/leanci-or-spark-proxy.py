"""OpenSSH ProxyUseFdpass helper. Only TCP connection failure permits fallback."""
import socket
import sys

PRIMARY = ("5.39.72.91", 2223)
FALLBACK = ("10.88.50.30", 22)


def connect(primary=PRIMARY, fallback=FALLBACK):
    for address in (primary, fallback):
        stream = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            # Numeric IPv4 addresses avoid a DNS stall during an outage.
            stream.settimeout(1.0)
            stream.connect(address)
        except OSError:
            stream.close()
            if address == fallback:
                raise
        else:
            stream.setblocking(True)
            return stream


def handoff(control, primary=PRIMARY, fallback=FALLBACK):
    with connect(primary, fallback) as stream:
        socket.send_fds(control, [b"\x00"], [stream.fileno()])


if __name__ == "__main__":
    with socket.socket(fileno=sys.stdout.fileno()) as control:
        handoff(control)
