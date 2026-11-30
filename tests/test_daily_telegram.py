import importlib.util
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch
ROOT=Path(__file__).resolve().parents[1]
spec=importlib.util.spec_from_file_location('daily_telegram', ROOT/'pharma-news/scripts/daily_telegram.py')
bot=importlib.util.module_from_spec(spec)
spec.loader.exec_module(bot)

class DeliveryTests(unittest.TestCase):
    def test_timeout_does_not_block_other_stream_or_repeat_uncertain_send(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(bot, 'STATE', Path(tmp)/'state.json'), patch.dict(bot.os.environ, {'FORCE_SEND':'false'}):
            success=Mock(status_code=200, json=lambda: {'ok':True})
            with patch.object(bot.requests,'post',side_effect=[bot.requests.ReadTimeout(),success]) as post:
                with self.assertRaises(RuntimeError): bot.send_daily('pharma','token','chat','message')
                bot.send_daily('finance','token','chat','message')
                bot.send_daily('finance','token','chat','message')
                with self.assertRaises(RuntimeError): bot.send_daily('pharma','token','chat','message')
                self.assertEqual(post.call_count,2)

    def test_rate_limit_then_success_without_duplicate(self):
        limited = Mock(status_code=429, json=lambda: {'ok': False, 'error_code': 429, 'parameters': {'retry_after': 4}})
        success = Mock(status_code=200, json=lambda: {'ok': True})
        with tempfile.TemporaryDirectory() as tmp, patch.object(bot, 'STATE', Path(tmp)/'state.json'), \
             patch.object(bot.requests, 'post', side_effect=[limited, success]) as post, patch.object(bot.time, 'sleep') as sleep:
            bot.send_daily('pharma', 'token', 'chat', 'message')
            bot.send_daily('pharma', 'token', 'chat', 'message')
            sleep.assert_called_once_with(4)
            self.assertEqual(post.call_count, 2)

    def test_rejection_is_retryable_and_uncertain_recovery_is_scoped(self):
        day = bot.datetime.now(bot.KST).date().isoformat()
        rejected = Mock(status_code=403, json=lambda: {'ok': False, 'error_code': 403})
        success = Mock(status_code=200, json=lambda: {'ok': True})
        with tempfile.TemporaryDirectory() as tmp, patch.object(bot, 'STATE', Path(tmp)/'state.json'), \
             patch.object(bot.requests, 'post', side_effect=[rejected, bot.requests.ReadTimeout(), success]) as post, \
             patch.dict(bot.os.environ, {'GITHUB_EVENT_NAME': 'schedule', 'FORCE_SEND': 'false', 'RETRY_MISSING_PHARMA_DATE': ''}):
            with self.assertRaisesRegex(RuntimeError, 'Telegram_403'):
                bot.send_daily('pharma', 'token', 'chat', 'msg')
            with self.assertRaisesRegex(RuntimeError, 'ReadTimeout'):
                bot.send_daily('pharma', 'token', 'chat', 'msg')
            bot.os.environ['RETRY_MISSING_PHARMA_DATE'] = day
            with self.assertRaises(RuntimeError):
                bot.send_daily('pharma', 'token', 'chat', 'msg')
            bot.os.environ['GITHUB_EVENT_NAME'] = 'workflow_dispatch'
            with self.assertRaises(RuntimeError):
                bot.send_daily('finance', 'token', 'chat', 'msg')
            bot.send_daily('pharma', 'token', 'chat', 'msg')
            bot.send_daily('pharma', 'token', 'chat', 'msg')
            self.assertEqual(post.call_count, 3)

    def test_explicit_markup_rejection_retries_plain_article_links(self):
        rejected = Mock(status_code=400, json=lambda: {'ok': False, 'error_code': 400, 'description': "can't parse entities"})
        success = Mock(status_code=200, json=lambda: {'ok': True})
        with tempfile.TemporaryDirectory() as tmp, patch.object(bot, 'STATE', Path(tmp)/'state.json'), \
             patch.object(bot.requests, 'post', side_effect=[rejected, success]) as post:
            bot.send_daily('pharma', 'token', 'chat', '<a href="https://example.org/">A &amp; B</a>')
            payload = post.call_args.kwargs['json']
            self.assertNotIn('parse_mode', payload)
            self.assertEqual(payload['text'], 'A & B\nhttps://example.org/')

    def test_workflow_preserves_partial_success(self):
        import yaml
        config=yaml.load((ROOT/'.github/workflows/daily_news.yml').read_text(encoding='utf-8'),Loader=yaml.BaseLoader)
        steps=config['jobs']['send-news']['steps']
        senders=[s for s in steps if s.get('id') in ('pharma','finance')]
        self.assertEqual(len(senders),2)
        self.assertTrue(all(s['continue-on-error']=='true' for s in senders))
        ledger=next(s for s in steps if 'git add data/daily_news_last_sent.txt' in s.get('run',''))
        self.assertIn('always()',ledger['if'])
        self.assertIn('daily_delivery.json',ledger['run'])
