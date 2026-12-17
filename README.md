# Rwanda Revenue Intelligence Agent

A Mistral Workflow that researches daily economic developments affecting tax
collection in Rwanda (RRA, MINECOFIN, NISR, BNR, RDB plus the local press),
drafts a one-page **Daily Revenue Intelligence Brief** in a fixed executive
format, and emails it every morning at 09:00 Kigali time (CAT, UTC+2).

## Workflow

`revenue-intelligence-brief` (`apps/worker/src/worker/workflows/revenue_brief.py`):

1. `brief-current-kigali-date` — current Kigali date (CAT, UTC+2).
2. `brief-collect-intelligence` — research: institutional sites and local press are fetched
   directly over HTTP (no Mistral subscription needed), then summarised with a
   free-tier Google Gemini call.
3. `brief-draft-brief` — structured draft into the fixed brief format (JSON schema-constrained).
4. `brief-send-email` — delivery over SMTP (default Gmail; Brevo supported).

Input fields (`BriefInput`):

| Field       | Default        | Purpose                                    |
| ----------- | -------------- | ------------------------------------------ |
| `dry_run`   | `false`        | Return the rendered brief without emailing |
| `recipient` | from `.env`    | Override the destination address           |

## Required environment

| Variable              | Source                                                        |
| --------------------- | ------------------------------------------------------------- |
| `MISTRAL_API_KEY`     | Seeded from the Mistral platform for managed deployments      |
| `MISTRAL_MODEL`       | Optional model override (default: `mistral-small-latest`, free-tier safe) |
| `GMAIL_APP_PASSWORD`  | **Workspace secret** in Mistral Studio (Gmail app password)   |
| `GMAIL_FROM_USER`     | Plain env / Workspace secret — the sending Gmail address      |
| `BRIEF_RECIPIENT_EMAIL` | Plain env / Workspace secret — default recipient            |



## Local checks

```bash
cd apps/worker
uv run --all-packages pytest tests -q
```

From the app root:

```bash
bash tools/uv.sh tool run semgrep@1.176.0 --config .agents/skills/capability-workflows/scripts/linting/rules --metrics=off apps/worker/src/worker/workflows
bash tools/uv.sh tool run ruff@0.13.3 check apps/worker/src
```

## Deployment

### GitHub Actions (active scheduler)

`.github/workflows/daily-brief.yml` runs daily at 07:00 UTC (09:00 Kigali):

- **Wednesdays** the full brief is emailed as usual.
- **Other days** the run is alert-only: sources are still scanned, but the
  email is sent only when at least one update scores **5/5** (delivered with a
  `[CRITICAL]` subject prefix); otherwise the run exits quietly.

Manual runs via **Run workflow** always send the brief (optionally with
`--dry-run` and a recipient override).

Repository secrets required (Settings → Secrets and variables → Actions):

| Secret                  | Value                                     |
| ----------------------- | ----------------------------------------- |
| `GEMINI_API_KEY`        | Google AI Studio API key (free tier)      |
| `SMTP_HOST`             | SMTP relay host                           |
| `SMTP_PORT`             | SMTP relay port                           |
| `SMTP_LOGIN`            | SMTP login (email account)                |
| `SMTP_PASSWORD`         | SMTP password / key                       |
| `GMAIL_FROM_USER`       | Optional: sending address                 |
| `BRIEF_RECIPIENT_EMAIL` | Optional: recipient address               |

Only `GEMINI_API_KEY` and one of `SMTP_PASSWORD` / `GMAIL_APP_PASSWORD` are
mandatory; the addresses default to the coded values.

### Email delivery via Brevo (recommended)

Gmail's SMTP server drops connections from GitHub Actions datacenter IPs
during authentication (`SMTPServerDisconnected`), so a dedicated email relay
is more reliable. [Brevo](https://www.brevo.com) has a free plan (300
emails/day, no card required) and accepts server-to-server logins from any IP:

1. Create a free Brevo account and confirm the email address Brevo sends you.
2. Verify your sender (Senders, Domains & Dedicated IPs → Senders) — e.g.
   `nigalbrt@gmail.com`.
3. Go to **SMTP & API** → create an SMTP key.
4. Add these repository secrets:

   | Secret          | Value                            |
   | --------------- | -------------------------------- |
   | `SMTP_HOST`     | `smtp-relay.brevo.com`           |
   | `SMTP_PORT`     | `587`                            |
   | `SMTP_LOGIN`    | your Brevo login email           |
   | `SMTP_PASSWORD` | the Brevo SMTP key               |

The script connects with STARTTLS on port 587 and logs in with
`SMTP_LOGIN`/`SMTP_PASSWORD`. Without `SMTP_HOST` it falls back to Gmail SMTP
(`smtp.gmail.com:465`, app password in `SMTP_PASSWORD` or
`GMAIL_APP_PASSWORD`).

### Managed deployment (optional)

The worker also deploys as a managed Mistral workflow deployment from this
repository (requires org quota); Mistral Studio schedules attach to it.
