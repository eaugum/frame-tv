"""AUG-1799 (T60): translate.py --fill keeps the translations that came back when a later call fails.

The translation API is faked (translate.translate is replaced, and any real HTTP call fails the test); the
catalogue and cache folders are temporary. Nothing is sent anywhere.
"""
import contextlib
import io
import json
import os
import sys
import tempfile
import unittest
import urllib.error
from unittest import mock

sys.dont_write_bytecode = True

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(ROOT, 'tools'))
import translate  # noqa: E402


def no_network(*args, **kwargs):
    raise AssertionError('the test must not reach the network')


class FillKeepsWhatCameBack(unittest.TestCase):
    def run_fill(self, fail_on, error):
        """Runs --fill for a new language with a fake API that fails on call number `fail_on`; gives the folder,
        the number of calls and what the run raised."""
        tmp = tempfile.mkdtemp()
        i18n, cache = os.path.join(tmp, 'i18n'), os.path.join(tmp, 'cache.json')
        calls = []

        def fake(lang, items, model, key):
            calls.append(len(items))
            if len(calls) == fail_on:
                raise error
            return {i: en for i, (en, _ctx) in items.items()}   # the English text: it keeps its placeholders

        raised = None
        argv = ['translate.py', '--fill', '--new', 'xx', '--lang', 'xx']
        with mock.patch.object(translate, 'I18N', i18n), mock.patch.object(translate, 'CACHE', cache), \
                mock.patch.object(translate, 'translate', fake), \
                mock.patch.object(translate.urllib.request, 'urlopen', no_network), \
                mock.patch.dict(os.environ, {'ANTHROPIC_API_KEY': 'DUMMY-key-not-real'}), \
                mock.patch.object(sys, 'argv', argv), contextlib.redirect_stdout(io.StringIO()):
            try:
                translate.main()
            except BaseException as e:   # SystemExit included: the old code ended the program there
                raised = e
        return i18n, cache, calls, raised

    def kept(self, i18n, cache):
        with open(os.path.join(i18n, 'xx.json'), encoding='utf-8') as f:
            cat = json.load(f)
        with open(cache, encoding='utf-8') if os.path.exists(cache) else io.StringIO('{}') as f:
            known = json.load(f)
        return cat, known.get('xx', {})

    def test_an_api_error_on_a_later_chunk_keeps_the_earlier_chunks(self):
        i18n, cache, calls, raised = self.run_fill(4, SystemExit('Anthropic API: HTTP 429: slow down'))
        self.assertEqual(len(calls), 4, 'it did go on to the fourth chunk')
        self.assertIsInstance(raised, SystemExit)
        cat, known = self.kept(i18n, cache)
        self.assertEqual(len(cat), sum(calls[:3]), 'the catalogue has the three finished chunks')
        self.assertEqual(len(known), sum(calls[:3]), 'and so has the cache, so they are not sent (and paid for) again')

    def test_a_lost_connection_keeps_them_too(self):
        i18n, cache, calls, raised = self.run_fill(3, urllib.error.URLError('no route'))
        self.assertIsInstance(raised, urllib.error.URLError)
        cat, known = self.kept(i18n, cache)
        self.assertEqual(len(cat), sum(calls[:2]))
        self.assertEqual(len(known), sum(calls[:2]))

    def test_a_reply_that_is_not_json_keeps_them_too(self):
        i18n, cache, calls, raised = self.run_fill(2, json.JSONDecodeError('Expecting value', '', 0))
        self.assertIsInstance(raised, json.JSONDecodeError)
        cat, known = self.kept(i18n, cache)
        self.assertEqual(len(cat), calls[0])
        self.assertEqual(len(known), calls[0])

    def test_a_run_without_trouble_is_as_before(self):
        i18n, cache, calls, raised = self.run_fill(10 ** 6, None)
        self.assertIsNone(raised)
        cat, known = self.kept(i18n, cache)
        self.assertEqual(len(cat), sum(calls))
        self.assertEqual(len(known), sum(calls))
        with open(os.path.join(i18n, 'en.json'), encoding='utf-8') as f:
            self.assertEqual(set(cat), set(json.load(f)), 'every key is translated')


if __name__ == '__main__':
    unittest.main()
