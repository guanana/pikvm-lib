import string
import unittest
from unittest.mock import patch, MagicMock

from pikvm_lib.keymaps import TYPEABLE_CHARACTERS
from pikvm_lib.pikvm import PiKVM
from pikvm_lib.pikvm_websocket import PiKVMWebsocket
import mock_pikvm_response


# A character with no key (an accented letter, say) used to be dropped without
# a word, and send_input typed "\r" as Space: both are refused or fixed now.


def sent_keys(create_event):
    """The (key code, state) of each event, in the order sent."""
    return [c[0] for c in create_event.call_args_list]


class TestTypeableCharacters(unittest.TestCase):
    def test_printable_ascii_tab_and_line_breaks(self):
        self.assertEqual(TYPEABLE_CHARACTERS, frozenset(string.printable) - {'\x0b', '\x0c'})


class TestKeyboardPress(unittest.TestCase):
    def setUp(self):
        patch('pikvm_lib.pikvm.PiKVM.get_system_info',
              return_value=mock_pikvm_response.pikvm_mock_info).start()
        self.addCleanup(patch.stopall)
        self.keyboard = PiKVM("example.com", "user", "password", schema="https", ws_client=MagicMock())
        self.keyboard.ws_client = MagicMock()
        self.sleep = patch('time.sleep').start()

    def test_press_refuses_a_character_with_no_key(self):
        for char in ('é', '٣', '\u00a0', '\x0c'):
            with self.assertRaises(ValueError):
                self.keyboard.press(char)
        self.keyboard.ws_client._send_with_retry.assert_not_called()

    def test_press_still_takes_named_keys(self):
        self.keyboard.press('enter')
        self.keyboard.ws_client._create_event.assert_any_call('Enter', 'true')


class TestWebsocketSendInput(unittest.TestCase):
    def setUp(self):
        with patch("websocket.WebSocket") as mock_websocket:
            mock_websocket.return_value = MagicMock()
            self.ws = PiKVMWebsocket("example.com", "user", "password")
        self.ws.send_key = MagicMock()
        self.ws._send_with_retry = MagicMock()
        patch('time.sleep').start()
        self.addCleanup(patch.stopall)

    def test_line_breaks_and_tab(self):
        self.ws.send_input('a\r\nb\rc\nd\te')
        keys = [c[0][0] for c in self.ws.send_key.call_args_list]
        self.assertEqual(keys, ['KeyA', 'Enter', 'KeyB', 'Enter', 'KeyC', 'Enter', 'KeyD', 'Tab', 'KeyE'])

    def test_refuses_untypeable_text_before_sending(self):
        with self.assertRaises(ValueError) as raised:
            self.ws.send_input('ok<Enter>ü')
        self.assertIn('position 9', str(raised.exception))
        self.ws.send_key.assert_not_called()
        self.ws._send_with_retry.assert_not_called()

    def test_special_keys_still_sent(self):
        self.ws.send_input('a<Enter>')
        keys = [c[0][0] for c in self.ws.send_key.call_args_list]
        self.assertEqual(keys, ['KeyA', 'Enter'])


if __name__ == '__main__':
    unittest.main()
