import tempfile
import unittest
from pathlib import Path
from news import NewsStore

class NewsTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.now=1800000000.0
        self.path=Path(self.tmp.name)/"news.sqlite3"
        self.store=NewsStore(self.path,key=b"n"*32,clock=lambda:self.now)

    def test_opt_in_no_retroactive_posts_and_dedup(self):
        self.store.subscribe(123)
        self.store.enqueue(-100,1,self.now-1)
        self.assertIsNone(self.store.claim(-100))
        self.assertTrue(self.store.enqueue(-100,2,self.now))
        self.assertFalse(self.store.enqueue(-100,2,self.now))
        self.assertIsNone(self.store.claim(-101))
        oid,item=self.store.claim(-100)
        self.assertEqual(item["owner"],"123")
        self.store.finish(oid,"sent")
        self.assertIsNone(self.store.claim(-100))

    def test_unsubscribe_and_pause(self):
        self.store.subscribe(123)
        self.store.enqueue(-100,2,self.now)
        self.store.pause(True)
        self.assertIsNone(self.store.claim(-100))
        self.assertFalse(self.store.enqueue(-100,3,self.now))
        self.store.pause(False)
        self.store.unsubscribe(123)
        self.assertIsNone(self.store.claim(-100))
        self.assertFalse(self.store.subscribed(123))

    def test_restart_no_duplicate(self):
        self.store.subscribe(123)
        self.store.enqueue(-100,2,self.now)
        self.store.claim(-100)
        other=NewsStore(self.path,key=b"n"*32,clock=lambda:self.now)
        self.assertEqual(other.stats()["unknown"],1)
        self.assertIsNone(other.claim(-100))

    def test_retry_after_and_expiry(self):
        self.store.subscribe(123)
        self.store.enqueue(-100,2,self.now)
        oid,_=self.store.claim(-100)
        self.store.finish(oid,"queued")
        self.now+=86401
        self.store.prune()
        self.assertIsNone(self.store.claim(-100))
