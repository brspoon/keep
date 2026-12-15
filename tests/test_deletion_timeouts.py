"""Exercise slow storage without contacting a media server."""
import os
import unittest
from unittest.mock import Mock, patch

import media_services as media


def settings(key):
    return 'http://example.invalid' if key.endswith('_URL') else 'key'


class DeletionTimeoutTests(unittest.TestCase):
    def test_configuration(self):
        with patch.dict(os.environ, {}, clear=True):
            self.assertEqual(media._seconds('KEEP_DELETE_TIMEOUT', 20), 20)
            for value in ('1', '90', '600'):
                os.environ['KEEP_DELETE_TIMEOUT'] = value
                self.assertEqual(media._seconds('KEEP_DELETE_TIMEOUT', 20), int(value))
            for value in ('', '0', '-1', '601', '1.5', 'nan', '1_0'):
                os.environ['KEEP_DELETE_TIMEOUT'] = value
                with self.assertRaisesRegex(ValueError, 'KEEP_DELETE_TIMEOUT'):
                    media._seconds('KEEP_DELETE_TIMEOUT', 20)

    @patch.object(media, 'DELETE_TIMEOUT', 90)
    @patch.object(media, 'DELETE_BUDGET', 180)
    @patch.object(media.requests, 'request')
    def test_slow_movie_file_leaves_limited_time_for_record(self, request):
        request.return_value.status_code = 200
        request.return_value.json.return_value = [{'movieId': 7, 'id': 1}]
        with patch.object(media.time, 'monotonic', side_effect=[0, 1, 10, 98]), media.request_budget():
            media.delete_media('radarr', 7, settings)
        self.assertEqual([(c.args[0], c.kwargs['timeout']) for c in request.call_args_list],
                         [('GET', 20), ('DELETE', 90), ('DELETE', 82)])

    @patch.object(media.requests, 'request')
    def test_timeout_does_not_retry_or_remove_record(self, request):
        inventory = Mock(status_code=200)
        inventory.json.return_value = [{'movieId': 7, 'id': 1}]
        request.side_effect = [inventory, media.requests.ReadTimeout()]
        with media.request_budget(), self.assertRaisesRegex(media.DeletionTimeout, 'movie file'):
            media.delete_media('radarr', 7, settings)
        self.assertEqual(request.call_count, 2)

    @patch.object(media, 'DELETE_TIMEOUT', 90)
    @patch.object(media.requests, 'request', side_effect=media.requests.Timeout())
    def test_bulk_episode_timeout(self, request):
        with media.request_budget(180), self.assertRaisesRegex(media.DeletionTimeout, 'episode file'):
            media.delete_episode_files([1, 2], settings)
        self.assertEqual(request.call_args.kwargs['timeout'], 90)

    @patch.object(media.requests, 'request')
    def test_expired_budget_stops_before_record(self, request):
        request.return_value.status_code = 200
        request.return_value.json.return_value = [{'movieId': 7, 'id': 1}]
        with patch.object(media.time, 'monotonic', side_effect=[0, 1, 2, 61]), media.request_budget(60):
            with self.assertRaisesRegex(media.DeletionTimeout, 'budget'):
                media.delete_media('radarr', 7, settings)
        self.assertEqual(request.call_count, 2)
