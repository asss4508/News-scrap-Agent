"""Persist per-stream delivery outcomes; never automatically repeat uncertain sends."""
import json
import os
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
import requests
from bs4 import BeautifulSoup

STATE = Path(__file__).resolve().parents[2] / 'data/daily_delivery.json'
KST = timezone(timedelta(hours=9))


def send_daily(stream, token, chat_id, message):
    state = json.loads(STATE.read_text(encoding='utf-8')) if STATE.exists() else {}
    key = f'{datetime.now(KST).date().isoformat()}/{stream}'
    previous = state.get(key, {}).get('status')
    manual = os.environ.get('GITHUB_EVENT_NAME') == 'workflow_dispatch'
    recovery = os.environ.get('RETRY_MISSING_PHARMA_DATE', '')
    force = manual and not recovery and os.environ.get('FORCE_SEND', '').lower() == 'true'
    if recovery and (not manual or key != f'{recovery}/pharma'):
        raise RuntimeError('Recovery target does not match the current date and stream')
    if previous == 'sent' and not force:
        print(f'{stream}: already delivered today')
        return
    if previous in ('sending', 'uncertain') and not (force or recovery):
        raise RuntimeError(f'{stream}: delivery uncertain; inspect Telegram before retrying')
    def save(status, reason=None):
        state[key] = {'status': status, **({'reason': reason} if reason else {})}
        STATE.parent.mkdir(parents=True, exist_ok=True)
        temp = STATE.with_suffix('.tmp')
        temp.write_text(json.dumps(state, indent=2) + '\n', encoding='utf-8')
        temp.replace(STATE)
    payload = {'chat_id': chat_id, 'text': message, 'parse_mode': 'HTML', 'disable_web_page_preview': True}
    for attempt in range(3):
        save('sending')
        try:
            response = requests.post('https://api.telegram.org/bot' + token + '/sendMessage',
                                     json=payload, timeout=(10, 45))
        except requests.ConnectTimeout:
            reason, delay = 'connect_timeout', 2 ** attempt
        except requests.RequestException as exc:
            reason = type(exc).__name__
            save('uncertain', reason)
            raise RuntimeError(f'{stream}: delivery not confirmed ({reason})') from None
        else:
            try:
                body = response.json()
            except ValueError:
                body = None
            if response.status_code == 200 and isinstance(body, dict) and body.get('ok') is True:
                save('sent')
                print(f'{stream}: delivered')
                return
            code = body.get('error_code') if isinstance(body, dict) else None
            if not (isinstance(body, dict) and body.get('ok') is False and isinstance(code, int) and 400 <= code < 500):
                reason = f'HTTP_{response.status_code}_unconfirmed'
                save('uncertain', reason)
                raise RuntimeError(f'{stream}: delivery not confirmed ({reason})')
            reason = f'Telegram_{code}'
            delay = (body.get('parameters') or {}).get('retry_after') if code == 429 else None
            if code == 400 and 'parse entities' in str(body.get('description', '')).lower():
                reason = 'Telegram_400_parse_entities'
                if 'parse_mode' in payload:
                    document = BeautifulSoup(message, 'html.parser')
                    for link in document.find_all('a', href=True):
                        link.replace_with(link.get_text() + '\n' + link['href'])
                    plain = document.get_text()
                    if 0 < len(plain.encode('utf-16-le')) // 2 <= 4096:
                        payload = {k: v for k, v in payload.items() if k != 'parse_mode'}
                        payload['text'] = plain
                        delay = 0
        save('rejected', reason)
        if attempt == 2 or not isinstance(delay, int) or not 0 <= delay <= 60:
            raise RuntimeError(f'{stream}: message not delivered ({reason})')
        print(f'{stream}: {reason}; retry in {delay}s')
        time.sleep(delay)
