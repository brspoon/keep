import tempfile
import unittest
from threading import Event
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import Mock, patch
from artwork_cache import ArtworkCache, OwnerInventory, namespace


class InventoryTests(unittest.TestCase):
    def test_only_display_fields_survive_and_expiry_does_not_slide(self):
        cache = OwnerInventory()
        load = Mock(return_value=[{'id': 1, 'title': 'Movie', 'images': ['url'], 'movieFile': {'size': 10, 'extra': 'private'}}])
        with patch('artwork_cache.time.monotonic') as clock:
            clock.return_value = 100
            cache.read('radarr', 'first', load)
            clock.return_value = 129
            hit = cache.read('radarr', 'first', load)[0]
            self.assertNotIn('images', hit)
            self.assertEqual(hit['movieFile'], {'size': 10})
            hit['title'] = 'Changed'
            self.assertEqual(cache.read('radarr', 'first', load)[0]['title'], 'Movie')
            self.assertEqual(load.call_count, 1)
            clock.return_value = 130
            cache.read('radarr', 'first', load)
            cache.read('radarr', 'second', load)
            self.assertEqual(load.call_count, 3)

    def test_overlapping_loads_share_a_read_and_clear_detaches_old_work(self):
        cache = OwnerInventory()
        started, finish = Event(), Event()

        def load():
            started.set()
            self.assertTrue(finish.wait(5))
            return [{'id': 1, 'title': 'Old'}]

        with ThreadPoolExecutor(max_workers=2) as pool:
            first = pool.submit(cache.read, 'radarr', 'owner', load)
            self.assertTrue(started.wait(5))
            pending = cache.entries['radarr'][2]
            joined = Event()
            wait = pending.result

            def join():
                joined.set()
                return wait(timeout=5)

            with patch.object(pending, 'result', side_effect=join):
                second = pool.submit(cache.read, 'radarr', 'owner', self.fail)
                self.assertTrue(joined.wait(5))
                cache.clear()
                cache.read('radarr', 'owner', lambda: [])
                finish.set()
                self.assertEqual(first.result()[0]['title'], second.result()[0]['title'])
        self.assertEqual(cache.read('radarr', 'owner', self.fail), [])


class CacheTests(unittest.TestCase):
    def test_repeated_inventory_and_poster_hits_avoid_writes_without_extending_expiry(self):
        with tempfile.TemporaryDirectory() as directory, patch('artwork_cache.time.time') as clock:
            cache = ArtworkCache(directory + '/cache.sqlite3')
            item = {'id': 1, 'path': '/movies/example'}
            clock.return_value = 100
            cache.remember_inventory('movies', [item])
            cache.put('poster', b'jpg', 'image/jpeg', 90)
            clock.return_value = 110
            cache.remember_inventory('movies', [item])
            self.assertEqual(cache.get('poster')[0], b'jpg')
            db = cache.connect()
            self.addCleanup(db.close)
            self.assertEqual(db.execute('SELECT used FROM entries').fetchall(), [(100,), (100,)])
            cache.remember_inventory('movies', [dict(item, path='/new/example')])
            self.assertIn(b'/new/example', cache.get('movies:1:metadata')[0])
            clock.return_value = 165
            self.assertEqual(cache.get('poster')[0], b'jpg')
            self.assertEqual(db.execute("SELECT used FROM entries WHERE key='poster'").fetchone()[0], 165)
            clock.return_value = 190
            self.assertIsNone(cache.get('poster'))
            self.assertIsNone(cache.get('movies:1:metadata'))

    def test_cache_module_is_in_image_and_build_context(self):
        root = Path(__file__).resolve().parents[1]
        self.assertIn('!artwork_cache.py', (root / '.dockerignore').read_text().splitlines())
        self.assertIn('artwork_cache.py', (root / 'Dockerfile').read_text())

    def test_persistence_expiration_bounds_and_namespaces(self):
        with tempfile.TemporaryDirectory() as directory:
            path = directory + '/cache.sqlite3'
            cache = ArtworkCache(path, limit=10)
            cache.put('one', b'123456', 'image/jpeg', 60)
            self.assertEqual(ArtworkCache(path).get('one')[0], b'123456')
            cache.put('two', b'abcdef', 'image/jpeg', 60)
            self.assertIsNone(cache.get('one'))
            with patch('artwork_cache.time.time', return_value=9999999999):
                self.assertIsNone(cache.get('two'))
            self.assertNotEqual(namespace('radarr', lambda x: 'a'), namespace('radarr', lambda x: 'b'))

    def test_concurrent_requests_fetch_once_and_errors_are_not_cached(self):
        with tempfile.TemporaryDirectory() as directory:
            cache = ArtworkCache(directory + '/cache.sqlite3')
            loader = Mock(return_value=(b'poster', 'image/jpeg'))
            with ThreadPoolExecutor(max_workers=4) as pool:
                results = list(pool.map(lambda _: cache.load('key', loader, 60), range(8)))
            self.assertEqual(len(results), 8)
            loader.assert_called_once()
            cache.forget('key')
            with self.assertRaises(ValueError):
                cache.load('key', Mock(side_effect=ValueError), 60)
            self.assertIsNone(cache.get('key'))
