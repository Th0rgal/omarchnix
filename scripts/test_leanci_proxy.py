import runpy
import socket
import unittest
from pathlib import Path

handoff = runpy.run_path(str(Path(__file__).with_name("leanci-or-spark-proxy.py")))["handoff"]


class Proxy(unittest.TestCase):
    def listener(self, ready):
        server = socket.socket()
        self.addCleanup(server.close)
        server.bind(("127.0.0.1", 0))
        server.settimeout(1)
        if ready:
            server.listen()
        return server

    def test_routes(self):
        for up, standby in [(True, True), (False, True), (False, False)]:
            primary = self.listener(up)
            fallback = self.listener(standby)
            send, recv = socket.socketpair()
            with self.subTest(up=up, standby=standby), send, recv:
                args = (send, primary.getsockname(), fallback.getsockname())
                if not up and not standby:
                    with self.assertRaises(OSError):
                        handoff(*args)
                    continue
                handoff(*args)
                _, fds, _, _ = socket.recv_fds(recv, 1, 1)
                with socket.socket(fileno=fds[0]) as client:
                    self.assertTrue(client.getblocking())
                    server, _ = (primary if up else fallback).accept()
                    with server:
                        server.sendall(b"hello")
                        self.assertEqual(client.recv(5), b"hello")


if __name__ == "__main__":
    unittest.main()
