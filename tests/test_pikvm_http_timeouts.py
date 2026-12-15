"""
Every HTTP request has a timeout, and a server that accepts and never answers fails
the call instead of hanging it.
"""

import os
import tempfile
import time
import unittest
from unittest.mock import patch, MagicMock

import requests

from pikvm_lib.pikvm import PiKVM
from pikvm_lib.pikvm_aux.pikvm_aux import DEFAULT_HTTP_TIMEOUT, DEFAULT_UPLOAD_TIMEOUT
import mock_pikvm_response
from silent_server import LocalServer

SLACK_SECONDS = 3


def info_response():
    response = MagicMock()
    response.text = mock_pikvm_response.pikvm_mock_info
    return response


class TestHttpTimeouts(unittest.TestCase):

    def setUp(self):
        # Other test files patch get_system_info: make sure no patch is left over.
        patch.stopall()

    def client(self, **options):
        with patch('pikvm_lib.pikvm.PiKVM.get_system_info', return_value={}):
            return PiKVM("example.com", "user", "password", ws_client=None, **options)

    @patch('requests.get')
    def test_the_constructors_info_request_has_the_timeout(self, mock_get):
        mock_get.return_value = info_response()
        PiKVM("example.com", "user", "password", ws_client=None, http_timeout=(2, 4))
        self.assertEqual(mock_get.call_args.args[0], "https://example.com/api/info")
        self.assertEqual(mock_get.call_args.kwargs["timeout"], (2, 4))

    @patch('requests.get')
    def test_the_default_timeout(self, mock_get):
        mock_get.return_value = info_response()
        PiKVM("example.com", "user", "password", ws_client=None)
        self.assertEqual(mock_get.call_args.kwargs["timeout"], DEFAULT_HTTP_TIMEOUT)

    @patch('requests.post')
    @patch('requests.get')
    def test_every_request_has_the_clients_timeout(self, mock_get, mock_post):
        mock_get.return_value = info_response()
        client = self.client(http_timeout=(1, 2))
        client.get_streamer_state()
        client._get("/api/streamer/snapshot", "allow_offline=1")
        client.set_atx_power(action="on")
        client.reset_msd()
        self.assertEqual([c.kwargs["timeout"] for c in mock_get.call_args_list], [(1, 2), (1, 2)])
        self.assertEqual([c.kwargs["timeout"] for c in mock_post.call_args_list], [(1, 2), (1, 2)])

    @patch('requests.post')
    @patch('requests.get')
    def test_none_waits_as_before(self, mock_get, mock_post):
        client = self.client(http_timeout=None)
        client._get("/api/streamer")
        client._post("/api/msd/reset")
        self.assertIsNone(mock_get.call_args.kwargs["timeout"])
        self.assertIsNone(mock_post.call_args.kwargs["timeout"])

    @patch('requests.post')
    @patch('requests.get')
    def test_a_posts_own_timeout_wins(self, mock_get, mock_post):
        self.client()._post("/api/msd/reset", timeout=6)
        self.assertEqual(mock_post.call_args.kwargs["timeout"], 6)

    @patch('requests.post')
    def test_an_image_upload_has_its_own_timeout(self, mock_post):
        client = self.client()
        # A directory, not an open NamedTemporaryFile: Windows does not let a file open for writing be opened again.
        with tempfile.TemporaryDirectory() as directory:
            image = os.path.join(directory, "test.iso")
            with open(image, "wb"):
                pass
            client.upload_msd_image(image, image_name="test.iso")
            self.assertEqual(mock_post.call_args.kwargs["timeout"], DEFAULT_UPLOAD_TIMEOUT)
            client.upload_msd_image(image, image_name="test.iso", timeout=None)
            self.assertIsNone(mock_post.call_args.kwargs["timeout"])

    @patch("requests.post")
    def test_a_remote_upload_has_the_upload_timeout(self, mock_post):
        client = self.client()
        client.upload_msd_remote("https://example.com/test.iso")
        self.assertEqual(mock_post.call_args.kwargs["timeout"], DEFAULT_UPLOAD_TIMEOUT)
        client.upload_msd_remote("https://example.com/test.iso", timeout=None)
        self.assertIsNone(mock_post.call_args.kwargs["timeout"])

    def test_a_server_that_never_answers_times_out(self):
        server = LocalServer(handshake=False)
        self.addCleanup(server.stop)
        client = self.client(http_timeout=(1, 0.3))
        client.base_url = f"http://127.0.0.1:{server.port}/placeholder"
        started = time.monotonic()
        with self.assertRaises(requests.exceptions.ReadTimeout):
            client.get_streamer_state()
        self.assertLess(time.monotonic() - started, SLACK_SECONDS)

