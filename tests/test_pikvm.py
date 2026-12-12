import unittest
from tempfile import NamedTemporaryFile
from unittest.mock import patch, MagicMock
from pikvm_lib.pikvm import PiKVM
from pikvm_lib.pikvm_aux.pikvm_aux import BuildPiKVM
import mock_pikvm_response


class TestPiKVM(unittest.TestCase):
    def setUp(self):
        self.hostname = "example.com"
        self.username = "user"
        self.password = "password"
        self.secret = None
        self.mock_pikvm = patch('pikvm_lib.pikvm.PiKVM.get_system_info',
                                return_value=mock_pikvm_response.pikvm_mock_info).start()
        self.pikvm_instance = PiKVM(self.hostname, self.username, self.password, secret=self.secret, schema="https", ws_client=None)

    def test_init_with_invalid_schema(self):
        with self.assertRaises(Exception):
            PiKVM('hostname', 'username', 'password', schema='ftp')

    def test_initialization(self):
        # Initialize the PiKVM instance
        pikvm = PiKVM(self.hostname, self.username, self.password, secret=self.secret, schema="https", ws_client=None)

        self.assertEqual(pikvm.hostname, "example.com")
        self.assertEqual(pikvm.username, "user")
        self.assertEqual(pikvm.password, "password")

    @patch('pikvm_lib.pikvm.PiKVM._get')
    def test_auth(self, mock_get_auth):
        # Initialize the PiKVM instance
        pikvm = PiKVM(self.hostname, self.username, self.password, secret=self.secret, schema="https", ws_client=None)
        mock_response = MagicMock()
        mock_response.status_code = 200
        mock_get_auth.return_value = mock_response

        auth = pikvm.isauth()
        self.assertEqual(auth, True)
        mock_get_auth.assert_called_with("/api/auth/check")
    @patch('pikvm_lib.pikvm.PiKVM._get')
    def test_no_auth(self, mock_get_auth):
        # Initialize the PiKVM instance
        pikvm = PiKVM(self.hostname, self.username, self.password, secret=self.secret, schema="https", ws_client=None)
        mock_response = MagicMock()
        mock_response.status_code = 402
        mock_get_auth.return_value = mock_response

        auth = pikvm.isauth()
        self.assertEqual(auth, False)
        mock_get_auth.assert_called_with("/api/auth/check")

    def test_build_pikvm_default_schema(self):
        base = BuildPiKVM(self.hostname, self.username, self.password)
        self.assertEqual(base.schema, "https")
        self.assertEqual(base.base_url, "https://example.com/placeholder")

    def test_close_with_ws_client(self):
        mock_ws = MagicMock()
        pikvm = PiKVM(self.hostname, self.username, self.password, secret=self.secret, schema="https", ws_client=mock_ws)

        pikvm.close()
        mock_ws.close.assert_called_once()
        self.assertIsNone(pikvm.ws_client)

        # Calling close() again is a safe no-op
        pikvm.close()
        mock_ws.close.assert_called_once()

    def test_close_without_ws_client(self):
        pikvm = PiKVM(self.hostname, self.username, self.password, secret=self.secret, schema="https", ws_client=None)
        pikvm.close()
        self.assertIsNone(pikvm.ws_client)

    def test_context_manager(self):
        mock_ws = MagicMock()
        with PiKVM(self.hostname, self.username, self.password, secret=self.secret, schema="https", ws_client=mock_ws) as pikvm:
            self.assertIsInstance(pikvm, PiKVM)
            mock_ws.close.assert_not_called()

        mock_ws.close.assert_called_once()
        self.assertIsNone(pikvm.ws_client)

    def test_context_manager_on_exception(self):
        mock_ws = MagicMock()
        with self.assertRaises(RuntimeError):
            with PiKVM(self.hostname, self.username, self.password, secret=self.secret, schema="https", ws_client=mock_ws) as pikvm:
                raise RuntimeError("boom")

        mock_ws.close.assert_called_once()
        self.assertIsNone(pikvm.ws_client)
