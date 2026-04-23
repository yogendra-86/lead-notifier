# Lead Notifier

Instant Telegram / WhatsApp alerts whenever a new row lands in a Google Sheet
(e.g. from a Google Form). Built for small business owners who can't afford to
miss a lead.

## Features

- Dual channel: Telegram and/or WhatsApp (via Twilio) — enable one or both.
- Polling + state file: no missed rows, no duplicate alerts, survives restarts.
- Retry with exponential backoff on API failures.
- Per-client JSON config — drop in, done.
- Customisable message template.
- Runs as a one-shot (cron/Task Scheduler) or as a long-running loop.

## Setup

### 1. Install
```bash
pip install -r requirements.txt
```

### 2. Google service account
1. Go to https://console.cloud.google.com → create a project.
2. Enable **Google Sheets API** and **Google Drive API**.
3. Create a **Service Account** → create a JSON key → download it as `service_account.json`.
4. Open the client's Google Sheet → click **Share** → paste the service account email (`...@...iam.gserviceaccount.com`) with Viewer access.

### 3. Telegram (if using)
1. Message **@BotFather** → `/newbot` → copy the bot token.
2. Have the owner send any message to the bot.
3. Visit `https://api.telegram.org/bot<TOKEN>/getUpdates` → copy `chat.id`.

### 4. WhatsApp via Twilio (if using)
1. Sign up at twilio.com → activate the WhatsApp sandbox (or go through business verification for production).
2. Copy Account SID, Auth Token, and the `whatsapp:+14155238886` sandbox number.
3. Owner sends the join code to that number once from their WhatsApp.

### 5. Configure
Copy `config.example.json` → `config.json` and fill in the values.

### 6. Run

One-off (great for cron every minute):
```bash
python lead_notifier.py --config config.json --mode once
```

Continuous:
```bash
python lead_notifier.py --config config.json --mode loop
```

### Cron example (every minute)
```
* * * * * cd /opt/lead_notifier && /usr/bin/python3 lead_notifier.py --config config.json --mode once >> run.log 2>&1
```

### Windows Task Scheduler
Create a task that runs `python.exe lead_notifier.py --config config.json --mode once` every 1–2 minutes.

## Customising per client

Everything client-specific lives in `config.json`:
- Sheet ID / worksheet name
- Which notifier(s) to enable
- Message template (use `{fields}` for the auto-formatted block, or `{Column Name}` to inject specific columns)
- Poll interval and retry policy

You can run multiple clients from one machine — just keep one folder (or one
config file + state file pair) per client.

## Reset / re-send old rows

Delete `state.json` and the next run will treat all existing rows as new.
To skip existing rows instead, set `{"last_row": <current_row_count>}` manually.

## Troubleshooting

| Symptom | Fix |
|---|---|
| `SpreadsheetNotFound` | Service account email hasn't been shared on the sheet. |
| Telegram `chat not found` | Owner hasn't sent the first message to the bot yet. |
| WhatsApp message never arrives | Sandbox join code not sent from the owner's phone. |
| Duplicate alerts after restart | `state.json` was deleted or unreadable — check permissions. |