import json
import unittest
from pathlib import Path
from unittest.mock import patch

from backend import BlenderShutdownCrash, blender_call


class ProtocolTests(unittest.TestCase):
    def invoke(self, response, code=0):
        def fake_process(args):
            request = json.loads(Path(args[-1]).read_text(encoding='utf-8'))
            if response is not None:
                Path(request['reply']).write_text(response, encoding='utf-8')
            return code, 'blender output', 'exit diagnostic'
        with patch('backend.process', side_effect=fake_process):
            return blender_call('blender.exe', 'enable', gui=True, module='example')

    def test_successful_reply_and_clean_exit(self):
        self.assertEqual(self.invoke(json.dumps({'ok': True, 'data': {'enabled': True}})), {'enabled': True})

    def test_successful_reply_and_crash_preserves_result(self):
        with self.assertRaises(BlenderShutdownCrash) as caught:
            self.invoke(json.dumps({'ok': True, 'data': {'enabled': True}}), 123)
        self.assertEqual(caught.exception.data, {'enabled': True})
        self.assertEqual(caught.exception.code, 123)
        self.assertIn('exit diagnostic', caught.exception.output)

    def test_failed_reply_is_not_mistaken_for_shutdown_success(self):
        with self.assertRaisesRegex(RuntimeError, 'registration failed') as caught:
            self.invoke(json.dumps({'ok': False, 'error': 'registration failed'}), 123)
        self.assertNotIsInstance(caught.exception, BlenderShutdownCrash)

    def test_missing_and_partial_replies_are_unknown(self):
        for response in (None, '{"ok": true', '{"ok": true}'):
            with self.subTest(response=response), self.assertRaises(RuntimeError) as caught:
                self.invoke(response, 123)
            self.assertNotIsInstance(caught.exception, BlenderShutdownCrash)


if __name__ == '__main__':
    unittest.main()
