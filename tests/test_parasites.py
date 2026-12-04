"""Parasites (interference): the auto-ban setting, the purge, and the list's filters."""
import os
import shutil
import tempfile
import time
import unittest

from tests.support import app

F = 145.5e6


class Base(unittest.TestCase):
    def setUp(self):
        self.a = app()
        self.tmp = tempfile.mkdtemp()
        self.store = self.a.Store(os.path.join(self.tmp, "scanner.db"))
        self.band = self.a.Band(145.0e6, 146.0e6, "2 m", "NFM", "s")

    def tearDown(self):
        self.store.db.close()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def sig(self, freq=F):
        return {"freq": freq, "mode": "NFM", "reason": None}


class AutoBan(Base):
    def test_off_at_threshold_does_not_ban(self):
        r = self.store.rules
        for _ in range(self.a.BAN_PARASITE):
            self.assertFalse(r.parasite(self.sig(), self.band, None, auto_ban=False))
        self.assertEqual(r.rows[self.store.rules.key(F)]["parasite"], self.a.BAN_PARASITE)
        self.assertFalse(r.banned(F))
        self.assertIsNone(r.rows[self.store.rules.key(F)]["banned"])

    def test_on_at_threshold_bans(self):
        r = self.store.rules
        banned = False
        for _ in range(self.a.BAN_PARASITE):
            banned = r.parasite(self.sig(), self.band) or banned
        self.assertTrue(banned)
        self.assertTrue(r.banned(F))
        self.assertIsNotNone(r.rows[self.store.rules.key(F)]["banned"])

    def test_manual_ban_unaffected_by_setting(self):
        r = self.store.rules
        r.ban(F, "2 m", "NFM", "marked")
        self.assertTrue(r.banned(F))
        # and the counter is not reset by a later auto-ban-off listen
        self.assertFalse(r.parasite(self.sig(), self.band, None, auto_ban=False))
        self.assertTrue(r.banned(F))

    def test_whitelist_still_never_banned(self):
        r = self.store.rules
        r.set_whitelisted(F, True, "2 m", "NFM")
        self.assertFalse(r.parasite(self.sig(), self.band))
        self.assertFalse(r.banned(F))


class Purge(Base):
    def test_purge_clears_banned(self):
        r = self.store.rules
        r.ban(F, "2 m", "NFM", "marked")
        self.assertTrue(r.banned(F))
        r.clear_all_parasites()
        self.assertFalse(r.banned(F))
        self.assertEqual(r.rows, {})
        self.assertEqual(self.store.q("SELECT COUNT(*) FROM freq_rules")[0][0], 0)

    def test_purge_clears_whitelist_and_counter(self):
        r = self.store.rules
        r.parasite(self.sig(), self.band)
        r.set_whitelisted(F, True, "2 m", "NFM")
        r.clear_all_parasites()
        self.assertEqual(self.store.q("SELECT COUNT(*) FROM freq_rules")[0][0], 0)
        self.assertFalse(r.whitelisted(F))


class Filters(Base):
    def _rule(self, freq, label="2 m"):
        r = self.store.rules
        r.ban(freq, label, "NFM", "marked")
        return r

    def _det(self, freq, snr=None, score=None, rec_s=None, scan_id=None, label="2 m"):
        self.store.q("INSERT INTO detections (scan_id, freq, label, mode, first_seen, last_seen, hits, "
                     "snr, score, rec_s, kind) VALUES (?, ?, ?, 'NFM', ?, ?, 1, ?, ?, ?, 'parasite')",
                     (scan_id, freq, label, time.time(), time.time(), snr, score, rec_s), True)

    def test_range_filter(self):
        self._rule(F, "2 m")
        self._rule(146.5e6, "70 cm")
        items = [("2 m", 145e6, 146e6), ("70 cm", 146e6, 147e6)]
        cond, args = self.a.rules_query(self.store, range_sel=1, range_items=items)
        self.assertEqual(self.store.q("SELECT COUNT(*) FROM freq_rules r " + cond, args)[0][0], 1)
        cond, args = self.a.rules_query(self.store, range_sel=2, range_items=items)
        self.assertEqual(self.store.q("SELECT COUNT(*) FROM freq_rules r " + cond, args)[0][0], 1)
        # no filter: both
        cond, args = self.a.rules_query(self.store)
        self.assertEqual(self.store.q("SELECT COUNT(*) FROM freq_rules r " + cond, args)[0][0], 2)

    def test_snr_filter(self):
        self._rule(F)
        self._rule(146.0e6)
        self._det(F, snr=25.0)
        self._det(146.0e6, snr=5.0)
        cond, args = self.a.rules_query(self.store, snr_sel=2)      # >= 20 dB
        self.assertEqual(self.store.q("SELECT COUNT(*) FROM freq_rules r " + cond, args)[0][0], 1)

    def test_score_filter(self):
        self._rule(F)
        self._rule(146.0e6)
        self._det(F, score=1.8)
        self._det(146.0e6, score=0.5)
        cond, args = self.a.rules_query(self.store, score_sel=1)    # >= 1.0
        self.assertEqual(self.store.q("SELECT COUNT(*) FROM freq_rules r " + cond, args)[0][0], 1)

    def test_scan_filter(self):
        self._rule(F)
        self._rule(146.0e6)
        self._det(F, scan_id=7)
        self._det(146.0e6, scan_id=8)
        cond, args = self.a.rules_query(self.store, scan_sel=1, scan_ids=[7, 8])
        self.assertEqual(self.store.q("SELECT COUNT(*) FROM freq_rules r " + cond, args)[0][0], 1)

    def test_transcript_search(self):
        self._rule(F)
        self._rule(146.0e6)
        self._det(F)
        self._det(146.0e6)
        dids = [r[0] for r in self.store.q("SELECT id FROM detections ORDER BY freq")]
        self.store.save_transcript(dids[0], "done", text="aviation weather")
        cond, args = self.a.rules_query(self.store, search="aviation")
        self.assertEqual(self.store.q("SELECT COUNT(*) FROM freq_rules r " + cond, args)[0][0], 1)

    def test_range_and_snr_combined(self):
        # three rules in the "2 m" range: one strong, one weak, one with no detection at all
        self._rule(F, "2 m")
        self._rule(145.7e6, "2 m")
        self._rule(145.9e6, "2 m")
        self._det(F, snr=30.0, label="2 m")
        self._det(145.7e6, snr=10.0, label="2 m")
        items = [("2 m", 145e6, 146e6), ("70 cm", 146e6, 147e6)]
        # range only: all three
        cond, args = self.a.rules_query(self.store, range_sel=1, range_items=items)
        self.assertEqual(self.store.q("SELECT COUNT(*) FROM freq_rules r " + cond, args)[0][0], 3)
        # range AND snr >= 20 dB: only the strong one (the weak one and the detection-less one drop out)
        cond, args = self.a.rules_query(self.store, range_sel=1, range_items=items, snr_sel=2)
        self.assertEqual(self.store.q("SELECT COUNT(*) FROM freq_rules r " + cond, args)[0][0], 1)
        # range AND snr >= 30 dB: still the strong one
        cond, args = self.a.rules_query(self.store, range_sel=1, range_items=items, snr_sel=3)
        self.assertEqual(self.store.q("SELECT COUNT(*) FROM freq_rules r " + cond, args)[0][0], 1)


if __name__ == "__main__":
    unittest.main()
