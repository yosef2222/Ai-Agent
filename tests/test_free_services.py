import json
import os
import unittest
from unittest.mock import patch
from assistant.integrations import search_web, read_external_calendar


class FreeServiceTests(unittest.TestCase):
    def test_search_drops_malformed_urls(self):
        data = {'results': [
            {'title': 'Broken redirect', 'url': 'http:///go/v1/broken'},
            {'title': 'Python docs', 'url': 'https://docs.python.org/3/', 'content': 'Documentation'},
            {'title': 'Unsafe scheme', 'url': 'javascript:alert(1)'}]}
        with patch.dict(os.environ, {'BRAVE_SEARCH_API_KEY': '', 'SEARXNG_URL': 'http://127.0.0.1:8088'}), patch('assistant.integrations.fetch', return_value=json.dumps(data)):
            self.assertEqual(search_web('Python'), [{'title': 'Python docs', 'url': 'https://docs.python.org/3/', 'snippet': 'Documentation'}])

    def test_empty_search_is_not_a_success(self):
        with patch.dict(os.environ, {'BRAVE_SEARCH_API_KEY': '', 'SEARXNG_URL': 'http://127.0.0.1:8088'}), patch('assistant.integrations.fetch', return_value='{"results": []}'):
            with self.assertRaises(RuntimeError):
                search_web('query')

    def test_external_calendar_rejects_html_error_page(self):
        with patch.dict(os.environ, {'EXTERNAL_CALENDAR_URL': 'https://example.org/calendar.ics'}), patch('assistant.integrations.fetch', return_value='<html>Not found</html>'):
            with self.assertRaises(ValueError):
                read_external_calendar()


if __name__ == '__main__':
    unittest.main()
