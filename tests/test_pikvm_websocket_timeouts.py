"""
Websocket timeouts and check_connection.

The socket tests talk to a LocalServer on 127.0.0.1 that accepts and then sends
nothing, which is what a PiKVM the network dropped looks like from this side.
Without timeouts each of them would wait forever; with sub-second timeouts each
must end within a few seconds.
"""

import json
import time
import unittest
from unittest import mock
from unittest.mock import patch

import websocket

from pikvm_lib.pikvm_websocket import PiKVMWebsocket
from pikvm_lib.pikvm_aux.pikvm_aux import DEFAULT_WS_TIMEOUT
from silent_server import LocalServer, local_websocket

# Upper bound for anything that should end at a sub-second timeout.
SLACK_SECONDS = 3


class LocalServerTestCase(unittest.TestCase):
    def server(self, **options):
        server = LocalServer(**options)
        self.addCleanup(server.stop)
        return server

    def client(self, server, timeout, **options):
        client = local_websocket(server.port, timeout, **options)
        # timeout=0: most of these servers never answer a close.
        self.addCleanup(client.close, timeout=0)
        return client


class TestWebsocketTimeouts(LocalServerTestCase):

    def test_the_default_timeout(self):
        with patch("websocket.WebSocket") as mock_websocket:
            mock_websocket.return_value = mock.Mock()
            client = PiKVMWebsocket("example.com", "user", "password")
        self.assertEqual(client.timeout, DEFAULT_WS_TIMEOUT)
        self.assertEqual(mock_websocket.return_value.connect.call_args.kwargs["timeout"], DEFAULT_WS_TIMEOUT)

    def test_a_connect_the_server_never_answers_times_out(self):
        server = self.server(handshake=False)
        started = time.monotonic()
        with self.assertRaises(websocket.WebSocketTimeoutException):
            local_websocket(server.port, 0.3)
        self.assertLess(time.monotonic() - started, SLACK_SECONDS)

    def test_the_socket_keeps_the_timeout_after_connecting(self):
        server = self.server(handshake=True)
        self.assertEqual(self.client(server, 0.3).ws.gettimeout(), 0.3)

    def test_none_keeps_waiting_as_before(self):
        server = self.server(handshake=True)
        self.assertIsNone(self.client(server, None).ws.gettimeout())

    def test_a_message_that_never_comes_times_out(self):
        server = self.server(handshake=True)
        client = self.client(server, 0.3)
        started = time.monotonic()
        with self.assertRaises(websocket.WebSocketTimeoutException):
            client.get_json_message()
        self.assertLess(time.monotonic() - started, SLACK_SECONDS)

    def test_a_message_timeout_applies_to_that_message_only(self):
        server = self.server(handshake=True)
        client = self.client(server, 30)
        started = time.monotonic()
        with self.assertRaises(websocket.WebSocketTimeoutException):
            client.get_json_message(timeout=0.2)
        self.assertLess(time.monotonic() - started, SLACK_SECONDS)
        self.assertEqual(client.ws.gettimeout(), 30)

    def test_messages_are_read_as_before(self):
        server = self.server(handshake=True, messages=['{"event_type": "ping"}', 'not json'])
        client = self.client(server, 2)
        self.assertEqual(client.get_json_message(), {"event_type": "ping"})
        self.assertIsNone(client.get_json_message())


class TestCheckConnection(LocalServerTestCase):

    def test_a_pong_means_alive(self):
        server = self.server(handshake=True, answer_pings=True)
        client = self.client(server, 2)
        self.assertTrue(client.check_connection(timeout=2))
        self.assertEqual(server.connections, 1)
        self.assertEqual(client.ws.gettimeout(), 2)

    def test_no_pong_means_dead_and_reconnects(self):
        server = self.server(handshake=True)
        client = self.client(server, 2)
        old_ws = client.ws
        started = time.monotonic()
        self.assertFalse(client.check_connection(timeout=0.3))
        self.assertLess(time.monotonic() - started, SLACK_SECONDS)
        self.assertIsNot(client.ws, old_ws)
        self.assertEqual(server.connections, 2)

    def test_without_reconnect_it_only_reports(self):
        server = self.server(handshake=True)
        client = self.client(server, 2)
        old_ws = client.ws
        self.assertFalse(client.check_connection(timeout=0.3, reconnect=False))
        self.assertIs(client.ws, old_ws)
        self.assertEqual(server.connections, 1)

    def test_a_pong_to_another_ping_does_not_count(self):
        server = self.server(handshake=True, answer_pings=True, pong_payload=b'someone else')
        client = self.client(server, 2)
        self.assertFalse(client.check_connection(timeout=0.3, reconnect=False))

    def test_messages_read_while_waiting_are_kept(self):
        event = {"event_type": "streamer", "event": {"streamer": {"source": {"online": True}}}}
        server = self.server(handshake=True, answer_pings=True, before_pong=[json.dumps(event)])
        client = self.client(server, 2)
        self.assertTrue(client.check_connection(timeout=2))
        self.assertEqual(client.get_json_message(timeout=0.2), event)

    def test_a_closed_websocket_is_dead_and_reconnects(self):
        server = self.server(handshake=True, answer_pings=True)
        client = self.client(server, 2)
        client.ws.close()
        self.assertFalse(client.check_connection(timeout=0.5))
        self.assertTrue(client.check_connection(timeout=2))


class TestConnectionErrors(unittest.TestCase):
    """The errors a dropped connection raises, beyond websocket-client's own."""

    def setUp(self):
        self.mock_websocket = mock.Mock()
        with patch("websocket.WebSocket") as mock_websocket:
            mock_websocket.return_value = self.mock_websocket
            self.pikvm_instance = PiKVMWebsocket("example.com", "user", "password", retry_delay=0)

    def test_ensure_connection_reconnects_on_socket_errors(self):
        for error in (ConnectionResetError(), BrokenPipeError(), websocket.WebSocketTimeoutException(),
                      TimeoutError()):
            with self.subTest(error=type(error).__name__):
                self.pikvm_instance.ws = self.mock_websocket
                self.mock_websocket.ping.side_effect = error
                new_websocket = mock.Mock()
                with patch("websocket.WebSocket", return_value=new_websocket):
                    self.assertFalse(self.pikvm_instance._ensure_connection())
                self.assertIs(self.pikvm_instance.ws, new_websocket)

    def test_send_retries_on_a_broken_pipe(self):
        self.mock_websocket.send.side_effect = [BrokenPipeError(), None]
        with patch.object(self.pikvm_instance, '_connect', return_value=self.mock_websocket):
            self.pikvm_instance._send_with_retry('{"test": "message"}')
        self.assertEqual(self.mock_websocket.send.call_count, 2)
