from datetime import datetime
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "pharma-news/scripts"))
import recover_news_schedule as recovery


class RecoveryTests(unittest.TestCase):
    def test_link_receiver_restarts_on_weekend_without_market_inputs(self):
        with patch.object(recovery, 'ledger') as ledger, patch.object(recovery, 'gh', return_value='{"total_count":0}') as gh:
            recovery.arm(recovery.LINK, self.at(2, day=5))
            ledger.assert_not_called()
            gh.assert_called_with("workflow", "run", recovery.LINK, "--ref", "main", "--repo", recovery.REPO)

    def at(self, hour, minute=0, day=2):
        return datetime(2026, 12, day, hour, minute, tzinfo=recovery.KST)

    def test_daily_target_and_uncertain_delivery(self):
        with patch.object(recovery, "ledger", return_value={}) as read:
            self.assertFalse(recovery.needs_job(recovery.DAILY, self.at(5, 57)))
            read.assert_not_called()
            self.assertTrue(recovery.needs_job(recovery.DAILY, self.at(6)))
            read.return_value = {"2026-12-02/pharma": {"status": "uncertain"},
                                 "2026-12-02/finance": {"status": "sent"}}
            self.assertFalse(recovery.needs_job(recovery.DAILY, self.at(8)))

    def test_hourly_continuation_and_last_slot(self):
        with patch.object(recovery, "ledger", return_value={"date": "2026-12-02", "hours": {"8": "sent", "16": "sent"}}):
            self.assertFalse(recovery.needs_job(recovery.HOURLY, self.at(7, 44)))
            self.assertTrue(recovery.needs_job(recovery.HOURLY, self.at(8, 15)))
            self.assertFalse(recovery.needs_job(recovery.HOURLY, self.at(16, 15)))
            self.assertFalse(recovery.needs_job(recovery.HOURLY, self.at(17)))
            self.assertFalse(recovery.needs_job(recovery.HOURLY, self.at(8, day=5)))

    def test_active_and_scheduled_dispatch(self):
        with patch.object(recovery, "needs_job", return_value=True), patch.object(recovery, "gh") as gh:
            gh.return_value = '{"total_count":1}'
            recovery.arm(recovery.HOURLY, self.at(8))
            self.assertEqual(gh.call_count, 1)
            gh.return_value = '{"total_count":0}'
            recovery.arm(recovery.HOURLY, self.at(8))
            self.assertIn("scheduled_session=true", gh.call_args.args)
