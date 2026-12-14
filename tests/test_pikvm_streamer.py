import json
import os
import time
import unittest
from tempfile import NamedTemporaryFile
from unittest.mock import patch, MagicMock

import requests
import websocket

from pikvm_lib.pikvm import PiKVM
import mock_pikvm_response
from PIL import Image
from silent_server import LocalServer, local_websocket

SLACK_SECONDS = 3
ONLINE_EVENT = {"event_type": "streamer", "event": {"streamer": {"source": {"online": True}}}}


class TestPiKVM(unittest.TestCase):
    def setUp(self):
        self.hostname = "example.com"
        self.username = "user"
        self.password = "password"
        self.secret = None
        self.mock_pikvm = patch('pikvm_lib.pikvm.PiKVM.get_system_info',
                                return_value=mock_pikvm_response.pikvm_mock_info).start()
        
        mock_ws_client = MagicMock()
        
        self.pikvm_instance = PiKVM(self.hostname, self.username, self.password, 
                                   secret=self.secret, schema="https", 
                                   ws_client=mock_ws_client)

    @patch('pikvm_lib.pikvm.PiKVM._get')
    def test_get_streamer_state(self, mock_get_streamer_state):
        mock_response = MagicMock()
        mock_response.status_code = 200
        mock_response.text = '{"result": {"state": "on"}}'
        mock_get_streamer_state.return_value = mock_response

        result = self.pikvm_instance.get_streamer_state()

        self.assertEqual(result, {"state": "on"})
        mock_get_streamer_state.assert_called_once_with('/api/streamer')

    @patch('pikvm_lib.pikvm.PiKVM._get')
    def test_get_streamer_snapshot(self, mock_get_streamer_snapshot):
        mock_response = MagicMock()
        mock_response.status_code = 200
        mock_response.text = '{"result": {"state": "on"}}'
        mock_response.content = b"This is the file"
        mock_get_streamer_snapshot.return_value = mock_response
        result = self.pikvm_instance.get_streamer_snapshot()

        self.assertEqual(result, f"{os.getcwd()}/snapshot.jpeg")
        mock_get_streamer_snapshot.assert_called_once_with('/api/streamer/snapshot', 'allow_offline=1')

        result = self.pikvm_instance.get_streamer_snapshot(filename="/tmp/test.txt")

        self.assertEqual(result, "/tmp/test.jpeg")
        mock_get_streamer_snapshot.assert_called_with('/api/streamer/snapshot', 'allow_offline=1')

    @patch('pikvm_lib.pikvm.PiKVM._get')
    def test_get_streamer_snapshot_ocr(self, mock_get_streamer_snapshot):
        mock_response = MagicMock()
        mock_response.status_code = 200
        mock_response.text = '{"result": {"state": "on"}}'
        mock_response.content = b"This is the file"
        mock_get_streamer_snapshot.return_value = mock_response
        result = self.pikvm_instance.get_streamer_snapshot(ocr=1)
        self.assertEqual(result, f"{os.getcwd()}/snapshot.txt")
        mock_get_streamer_snapshot.assert_called_once_with('/api/streamer/snapshot', 'ocr=1&allow_offline=1')

    @patch('pikvm_lib.pikvm.PiKVM._get')
    @patch('PIL.Image.open')
    def test_get_streamer_image(self, mock_image_open, mock_get_streamer_image):
        # Setup mock response
        mock_response = MagicMock()
        mock_response.status_code = 200
        mock_response.content = b"Mock image data"
        mock_get_streamer_image.return_value = mock_response
        
        # Mock the Image.open to return a mock image
        mock_img = MagicMock()
        mock_image_open.return_value = mock_img
        
        # Test image retrieval
        result = self.pikvm_instance.get_streamer_image()
        
        # Assert the result is the mocked image
        self.assertEqual(result, mock_img)
        mock_get_streamer_image.assert_called_with('/api/streamer/snapshot', 'allow_offline=1')
        
        # Verify Image.open was called with BytesIO containing our mock data
        mock_image_open.assert_called_once()
        # Get the first positional argument that was passed to Image.open
        bytes_io_arg = mock_image_open.call_args[0][0]
        self.assertEqual(bytes_io_arg.getvalue(), b"Mock image data")


class TestStreamerTimeouts(unittest.TestCase):
    """The streamer wait ends at its limit, and a failed start or snapshot leaves nothing half made."""

    def setUp(self):
        patch('pikvm_lib.pikvm.PiKVM.get_system_info', return_value=mock_pikvm_response.pikvm_mock_info).start()
        self.addCleanup(patch.stopall)
        self.pikvm_instance = PiKVM("example.com", "user", "password", ws_client=None,
                                    ws_timeout=7, streamer_timeout=0.5)

    def server(self, **options):
        server = LocalServer(**options)
        self.addCleanup(server.stop)
        return server

    def client(self, server, timeout):
        client = local_websocket(server.port, timeout)
        self.addCleanup(client.close, timeout=0)
        return client

    # ---- the wait ------------------------------------------------------------

    def test_the_wait_ends_on_a_websocket_that_sends_nothing(self):
        # This used to hang: a recv() that never returned, inside a 30 s wait.
        ws_client = self.client(self.server(handshake=True), timeout=None)
        started = time.monotonic()
        self.assertFalse(self.pikvm_instance._await_streamer_initialization(ws_client=ws_client))
        self.assertLess(time.monotonic() - started, SLACK_SECONDS)
        self.assertIsNone(ws_client.ws.gettimeout())

    def test_the_wait_ends_at_once_on_a_closed_websocket(self):
        ws_client = MagicMock()
        ws_client.get_json_message.side_effect = websocket.WebSocketConnectionClosedException()
        self.assertFalse(self.pikvm_instance._await_streamer_initialization(ws_client=ws_client, timeout=30))
        self.assertEqual(ws_client.get_json_message.call_count, 1)

    def test_the_wait_ends_when_the_source_is_online(self):
        messages = ['{"event_type": "gpio_state", "event": []}', '{"event_type": "streamer", "event": "odd"}',
                    json.dumps(ONLINE_EVENT)]
        ws_client = self.client(self.server(handshake=True, messages=messages), timeout=2)
        self.assertTrue(self.pikvm_instance._await_streamer_initialization(ws_client=ws_client, timeout=2))

    def test_no_streamer_timeout_waits_as_long_as_it_takes(self):
        self.pikvm_instance.streamer_timeout = None
        ws_client = MagicMock()
        ws_client.get_json_message.side_effect = [websocket.WebSocketTimeoutException(), ONLINE_EVENT]
        self.assertTrue(self.pikvm_instance._await_streamer_initialization(ws_client=ws_client))
        self.assertEqual([c.kwargs["timeout"] for c in ws_client.get_json_message.call_args_list], [None, None])

    # ---- the websocket factory -----------------------------------------------

    def test_every_websocket_has_the_clients_timeout(self):
        with patch('pikvm_lib.pikvm_streamer.PiKVMWebsocket') as websocket_class:
            PiKVM("example.com", "user", "password", ws_timeout=7)
            self.pikvm_instance._new_websocket(activate_streamer=True)
        self.assertEqual([c.kwargs["timeout"] for c in websocket_class.call_args_list], [7, 7])
        self.assertEqual([c.kwargs["activate_streamer"] for c in websocket_class.call_args_list], [False, True])

    # ---- a failed start --------------------------------------------------------

    def test_a_websocket_that_cannot_connect_leaves_the_old_one(self):
        old = MagicMock(streamer_active=False)
        self.pikvm_instance.ws_client = old
        with patch.object(PiKVM, '_new_websocket', side_effect=websocket.WebSocketTimeoutException()):
            with self.assertRaises(websocket.WebSocketTimeoutException):
                self.pikvm_instance._ensure_streamer_started()
        self.assertIs(self.pikvm_instance.ws_client, old)
        old.close.assert_not_called()

    def test_a_streamer_that_never_comes_online_leaves_the_old_websocket(self):
        old = MagicMock(streamer_active=False)
        new = MagicMock()
        self.pikvm_instance.ws_client = old
        with patch.object(PiKVM, '_new_websocket', return_value=new), \
                patch.object(PiKVM, '_await_streamer_initialization', return_value=False):
            with self.assertRaises(Exception) as raised:
                self.pikvm_instance._ensure_streamer_started()
        self.assertEqual(str(raised.exception), "Failed to initialize streamer")
        self.assertIs(self.pikvm_instance.ws_client, old)
        new.close.assert_called_once_with(timeout=0)

    def test_a_started_streamer_replaces_the_old_websocket(self):
        old = MagicMock(streamer_active=False)
        new = MagicMock()
        self.pikvm_instance.ws_client = old
        with patch.object(PiKVM, '_new_websocket', return_value=new), \
                patch.object(PiKVM, '_await_streamer_initialization', return_value=True):
            self.pikvm_instance._ensure_streamer_started()
        self.assertIs(self.pikvm_instance.ws_client, new)
        old.close.assert_called_once()

    def test_a_reconnected_streamer_that_never_comes_online_is_reset(self):
        streamer = MagicMock(streamer_active=True)
        streamer._ensure_connection.return_value = False
        self.pikvm_instance.ws_client = streamer
        with patch.object(PiKVM, '_await_streamer_initialization', return_value=False):
            with self.assertRaises(Exception):
                self.pikvm_instance._ensure_streamer_started()
        streamer.close.assert_called_once_with(timeout=0)
        self.assertFalse(streamer.streamer_active)

    def test_a_reset_streamer_websocket_reconnects_without_the_stream(self):
        with patch.object(websocket.WebSocket, "connect"):
            from pikvm_lib.pikvm_websocket import PiKVMWebsocket
            streamer = PiKVMWebsocket("example.com", "user", "password", activate_streamer=True)
        self.assertEqual(streamer.base_wss, "/api/ws?stream=1")
        self.pikvm_instance.ws_client = streamer
        self.pikvm_instance.reset_streamer()
        self.assertFalse(streamer.streamer_active)
        self.assertEqual(streamer.base_wss, "/api/ws?stream=0")

    # ---- a failed snapshot -----------------------------------------------------

    def test_a_snapshot_that_times_out_resets_the_streamer(self):
        streamer = MagicMock(streamer_active=True)
        self.pikvm_instance.ws_client = streamer
        with patch.object(PiKVM, '_get', side_effect=requests.exceptions.ReadTimeout()):
            for method in (self.pikvm_instance.get_streamer_image, self.pikvm_instance.get_streamer_snapshot):
                with self.subTest(method=method.__name__):
                    streamer.reset_mock()
                    streamer.streamer_active = True
                    with self.assertRaises(requests.exceptions.ReadTimeout):
                        method()
                    streamer.close.assert_called_once_with(timeout=0)
                    self.assertFalse(streamer.streamer_active)
