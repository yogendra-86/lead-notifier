"""
Lead Notifier
-------------
Monitors a Google Sheet (populated by a Google Form) for new rows and sends
an instant notification to the business owner via Telegram and/or WhatsApp
(Twilio) the moment a new lead arrives.

Usage:
    # Run once (good for cron / Task Scheduler)
    python lead_notifier.py --config config.json --mode once

    # Run continuously, polling every N seconds
    python lead_notifier.py --config config.json --mode loop

Author: Digikonnect Global Enterprises
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import gspread
import requests
from google.oauth2.service_account import Credentials


# ---------------------------------------------------------------------------
# Logging
# ---------------------------------------------------------------------------
def setup_logging(log_file: Optional[str] = None) -> None:
    handlers: List[logging.Handler] = [logging.StreamHandler(sys.stdout)]
    if log_file:
        handlers.append(logging.FileHandler(log_file, encoding="utf-8"))
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s | %(levelname)-7s | %(message)s",
        handlers=handlers,
    )


log = logging.getLogger("lead_notifier")


# ---------------------------------------------------------------------------
# Config
# ---------------------------------------------------------------------------
def load_config(path: str) -> Dict[str, Any]:
    """Load JSON config and apply light validation."""
    with open(path, "r", encoding="utf-8") as f:
        cfg = json.load(f)

    required_top = ["google", "sheet", "notifiers", "state_file"]
    for key in required_top:
        if key not in cfg:
            raise ValueError(f"Missing required config key: '{key}'")

    if not cfg["notifiers"].get("telegram", {}).get("enabled") and \
       not cfg["notifiers"].get("whatsapp", {}).get("enabled"):
        raise ValueError("At least one notifier (telegram or whatsapp) must be enabled.")

    return cfg


# ---------------------------------------------------------------------------
# State file  (tracks last processed row)
# ---------------------------------------------------------------------------
def read_state(state_file: str) -> int:
    """Return the last-processed row number (1-based, excluding header)."""
    if not os.path.exists(state_file):
        return 1  # row 1 is the header; data starts at row 2
    try:
        with open(state_file, "r", encoding="utf-8") as f:
            return int((json.load(f) or {}).get("last_row", 1))
    except (json.JSONDecodeError, ValueError):
        log.warning("State file corrupt, resetting to row 1.")
        return 1


def write_state(state_file: str, last_row: int) -> None:
    tmp = state_file + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump({"last_row": last_row}, f)
    os.replace(tmp, state_file)  # atomic on POSIX & Windows


# ---------------------------------------------------------------------------
# Google Sheets
# ---------------------------------------------------------------------------
SCOPES = [
    "https://www.googleapis.com/auth/spreadsheets.readonly",
    "https://www.googleapis.com/auth/drive.readonly",
]


def connect_sheet(cfg: Dict[str, Any]):
    creds = Credentials.from_service_account_file(
        cfg["google"]["service_account_json"], scopes=SCOPES
    )
    client = gspread.authorize(creds)

    sheet_cfg = cfg["sheet"]
    if "spreadsheet_id" in sheet_cfg and sheet_cfg["spreadsheet_id"]:
        spreadsheet = client.open_by_key(sheet_cfg["spreadsheet_id"])
    elif "spreadsheet_url" in sheet_cfg and sheet_cfg["spreadsheet_url"]:
        spreadsheet = client.open_by_url(sheet_cfg["spreadsheet_url"])
    else:
        spreadsheet = client.open(sheet_cfg["spreadsheet_name"])

    worksheet_name = sheet_cfg.get("worksheet_name")
    return spreadsheet.worksheet(worksheet_name) if worksheet_name else spreadsheet.sheet1


def fetch_new_rows(worksheet, last_row: int) -> Tuple[(List[Dict[str, str]], int)]:
    """Return list of new rows (as dicts keyed by header) and the new last_row."""
    all_values = worksheet.get_all_values()
    if not all_values:
        return [], last_row

    header = all_values[0]
    total_rows = len(all_values)  # includes header

    if total_rows <= last_row:
        return [], last_row  # no new data

    new_rows: List[Dict[str, str]] = []
    for idx in range(last_row, total_rows):       # 0-based slice
        row_values = all_values[idx]
        # Pad row if Google returns short rows
        row_values += [""] * (len(header) - len(row_values))
        new_rows.append({header[i]: row_values[i] for i in range(len(header))})

    return new_rows, total_rows


# ---------------------------------------------------------------------------
# Message formatting
# ---------------------------------------------------------------------------
DEFAULT_TEMPLATE = (
    "🔔 *New Lead Received*\n\n"
    "{fields}\n\n"
    "_Sent automatically by Lead Notifier_"
)


def format_message(row: Dict[str, str], template: Optional[str] = None) -> str:
    template = template or DEFAULT_TEMPLATE
    fields_block = "\n".join(f"*{k}*: {v}" for k, v in row.items() if v)
    try:
        return template.format(fields=fields_block, **row)
    except KeyError:
        # Template referenced a column that's missing — fall back gracefully.
        return template.format(fields=fields_block)


# ---------------------------------------------------------------------------
# Retry decorator
# ---------------------------------------------------------------------------
def with_retry(fn, *args, retries: int = 3, backoff: float = 2.0, **kwargs):
    """Call `fn(*args, **kwargs)` with exponential backoff. Returns True on success."""
    for attempt in range(1, retries + 1):
        try:
            fn(*args, **kwargs)
            return True
        except Exception as e:   # noqa: BLE001 — we genuinely want to retry on anything
            if attempt == retries:
                log.error("[%s] giving up after %d attempts: %s", fn.__name__, retries, e)
                return False
            sleep_for = backoff ** attempt
            log.warning("[%s] attempt %d failed (%s); retrying in %.1fs",
                        fn.__name__, attempt, e, sleep_for)
            time.sleep(sleep_for)
    return False


# ---------------------------------------------------------------------------
# Notifiers
# ---------------------------------------------------------------------------
def send_telegram(cfg: Dict[str, Any], message: str) -> None:
    token = cfg["bot_token"]
    chat_id = cfg["chat_id"]
    url = f"https://api.telegram.org/bot{token}/sendMessage"
    resp = requests.post(
        url,
        json={"chat_id": chat_id, "text": message, "parse_mode": "Markdown"},
        timeout=15,
    )
    resp.raise_for_status()
    if not resp.json().get("ok"):
        raise RuntimeError(f"Telegram API error: {resp.text}")


def send_whatsapp(cfg: Dict[str, Any], message: str) -> None:
    """Uses Twilio's WhatsApp API — simplest WhatsApp option for SMBs."""
    account_sid = cfg["account_sid"]
    auth_token = cfg["auth_token"]
    from_number = cfg["from_number"]      # e.g. "whatsapp:+14155238886"
    to_number = cfg["to_number"]          # e.g. "whatsapp:+919999999999"

    url = f"https://api.twilio.com/2010-04-01/Accounts/{account_sid}/Messages.json"
    # Twilio WhatsApp doesn't render Markdown — strip the asterisks.
    plain = message.replace("*", "").replace("_", "")
    resp = requests.post(
        url,
        data={"From": from_number, "To": to_number, "Body": plain},
        auth=(account_sid, auth_token),
        timeout=15,
    )
    resp.raise_for_status()


def notify(cfg: Dict[str, Any], message: str) -> None:
    retry_cfg = cfg.get("retry", {})
    retries = int(retry_cfg.get("attempts", 3))
    backoff = float(retry_cfg.get("backoff", 2.0))

    tg = cfg["notifiers"].get("telegram", {})
    if tg.get("enabled"):
        with_retry(send_telegram, tg, message, retries=retries, backoff=backoff)

    wa = cfg["notifiers"].get("whatsapp", {})
    if wa.get("enabled"):
        with_retry(send_whatsapp, wa, message, retries=retries, backoff=backoff)


# ---------------------------------------------------------------------------
# Main loop
# ---------------------------------------------------------------------------
def process_once(cfg: Dict[str, Any]) -> None:
    worksheet = connect_sheet(cfg)
    last_row = read_state(cfg["state_file"])
    new_rows, new_last = fetch_new_rows(worksheet, last_row)

    if not new_rows:
        log.info("No new rows. (last_row=%d)", last_row)
        return

    log.info("Found %d new row(s). Notifying...", len(new_rows))
    template = cfg.get("message_template")
    for row in new_rows:
        message = format_message(row, template)
        notify(cfg, message)

    write_state(cfg["state_file"], new_last)
    log.info("State updated: last_row=%d", new_last)


def run_loop(cfg: Dict[str, Any]) -> None:
    interval = int(cfg.get("poll_interval_seconds", 120))
    log.info("Starting loop mode. Polling every %d seconds.", interval)
    while True:
        try:
            process_once(cfg)
        except Exception as e:     # noqa: BLE001
            log.error("Cycle failed: %s", e)
        time.sleep(interval)


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------
def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(description="Notify on new Google Sheet rows.")
    p.add_argument("--config", required=True, help="Path to JSON config file.")
    p.add_argument("--mode", choices=["once", "loop"], default="once",
                   help="Run a single check ('once') or keep polling ('loop').")
    p.add_argument("--log-file", default=None, help="Optional log file path.")
    return p.parse_args()


def main() -> None:
    args = parse_args()
    cfg_path = Path(args.config).expanduser().resolve()
    cfg = load_config(str(cfg_path))
    setup_logging(args.log_file or cfg.get("log_file"))

    log.info("Lead Notifier starting — config: %s", cfg_path)
    if args.mode == "once":
        process_once(cfg)
    else:
        run_loop(cfg)


if __name__ == "__main__":
    main()