import json
import queue
import socket

from adi.gui import Channel


def hello(port, token):
    s = socket.create_connection(("127.0.0.1", port))
    s.sendall((json.dumps({"type": "hello", "token": token}) + "\n").encode())
    return s


def next_message(q):
    return q.get(timeout=3)


def test_worker_for_the_current_job_gets_in_right_after_a_new_click():
    # The first click's worker never turned up (say the password box was cancelled).
    # A second click's worker connecting at once must still get in.
    q: queue.Queue[dict] = queue.Queue()
    ch = Channel(q)
    try:
        ch.expect("first")
        gen = ch.expect("second")
        s = hello(ch.port, "second")
        assert next_message(q) == {"type": "connected", "gen": gen}
        s.sendall(b'{"type": "status", "text": "Reading your disk\\u2026 5%"}\n')
        msg = next_message(q)
        assert msg["type"] == "status" and msg["gen"] == gen
        s.close()
        assert next_message(q) == {"type": "eof", "gen": gen}
    finally:
        ch.close()


def test_wrong_or_old_token_is_turned_away():
    q: queue.Queue[dict] = queue.Queue()
    ch = Channel(q)
    try:
        ch.expect("first")
        ch.expect("second")
        for token in ("first", "guess"):
            s = hello(ch.port, token)
            s.settimeout(3)
            assert s.recv(1) == b""  # the window hung up
            s.close()
        assert q.empty()
    finally:
        ch.close()


def test_a_token_lets_one_worker_in_once():
    # The token is on the worker's command line, where other accounts can read it. Once the
    # real worker is in, a second connection with the same token must be turned away.
    q: queue.Queue[dict] = queue.Queue()
    ch = Channel(q)
    try:
        gen = ch.expect("job")
        worker = hello(ch.port, "job")
        assert next_message(q) == {"type": "connected", "gen": gen}
        impostor = hello(ch.port, "job")
        impostor.settimeout(3)
        assert impostor.recv(1) == b""  # the window hung up
        impostor.close()
        worker.sendall(b'{"type": "status", "text": "Reading your disk\\u2026"}\n')
        assert next_message(q)["type"] == "status"  # the real worker is still connected
        worker.close()
    finally:
        ch.close()
