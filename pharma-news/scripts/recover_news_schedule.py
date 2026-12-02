"""Check the delivery ledgers from an independent clock and arm missed news jobs."""
from datetime import datetime, time, timedelta, timezone
import json
import subprocess
import sys

from daily_news_schedule import SEND_TIME

REPO = "asss4508/News-scrap-Agent"
DAILY = "daily_news.yml"
HOURLY = "hourly_news.yml"
LINK = "bot_link_summary.yml"
KST = timezone(timedelta(hours=9))
ACTIVE = {"queued", "in_progress", "requested", "pending", "waiting"}


def gh(*args):
    result = subprocess.run(["gh", *args], capture_output=True, timeout=30,
                            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    if result.returncode:
        raise RuntimeError("GitHub request failed")
    return result.stdout.decode("utf-8-sig")


def ledger(filename):
    path = f"repos/{REPO}/contents/data/{filename}?ref=main"
    result = json.loads(gh("api", "-H", "Accept: application/vnd.github.raw+json", path))
    if not isinstance(result, dict):
        raise ValueError("Invalid delivery ledger")
    return result


def needs_job(workflow, now):
    now = now.astimezone(KST)
    today = now.date().isoformat()
    if workflow == LINK:
        return True
    if workflow == DAILY:
        target = datetime.combine(now.date(), SEND_TIME, tzinfo=KST)
        if now < target - timedelta(minutes=15):
            return False
        rows = ledger("daily_delivery.json")
        # An ambiguous Telegram acknowledgement needs confirmation in the chat.
        return any(rows.get(f"{today}/{stream}", {}).get("status") not in
                   {"sent", "sending", "uncertain"} for stream in ("pharma", "finance"))
    if not time(7, 45) <= now.time() < time(17):
        return False
    import exchange_calendars
    if not exchange_calendars.get_calendar("XKRX").is_session(today):
        return False
    state = ledger("hourly_delivery_state.json")
    hours = state["hours"] if state["date"] == today else {}
    return any(hours.get(str(hour)) != "sent" for hour in range(max(8, now.hour), 17))


def arm(workflow, now):
    if not needs_job(workflow, now):
        return
    # Query active states directly; an old running job may be outside the latest page.
    for status in sorted(ACTIVE):
        runs = json.loads(gh("api", f"repos/{REPO}/actions/workflows/{workflow}/runs"
                             f"?branch=main&status={status}&per_page=1"))
        if runs["total_count"] > 0:
            return
    inputs = [] if workflow == LINK else ["-f", "scheduled_session=true"]
    gh("workflow", "run", workflow, "--ref", "main", "--repo", REPO, *inputs)
    print(f"Requested {workflow}", flush=True)


def main():
    failed = False
    for workflow in (LINK, DAILY, HOURLY):
        try:
            arm(workflow, datetime.now(KST))
        except Exception as exc:
            failed = True
            print(f"{workflow}: {type(exc).__name__}", file=sys.stderr)
    return int(failed)


if __name__ == "__main__":
    raise SystemExit(main())
