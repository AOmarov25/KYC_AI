# Connect your cloud accounts

KycAI can now read and write to your **Google Drive**, **Dropbox**,
**OneDrive**, **Box**, **GitHub**, and **Slack** — entirely on your
own account, with your own permissions.  We never see your files
directly; we store one encrypted refresh token per provider you
connect, and call out to that provider live whenever the bot needs
something.

Available on **Pro+ tiers**.

## Quick start

```
/connect          ← shows a 6-button picker
/connect gdrive   ← jump straight to Google Drive
/disconnect       ← list active connections + pick which to remove
/clouds           ← see what you've already linked
/ingest add gdrive <folder-id>   ← index a folder for search
/ingest list                     ← show your ingest subscriptions
/ingest remove <sub-id>          ← stop and clean up
```

## Per-provider notes

### Google Drive

* **Auth path**: device code — you open a URL, paste a short code,
  approve in your browser, the bot confirms.  No redirect, fully
  inside Telegram.
* **Scopes**: read all your files; read & write files KycAI created
  (we never overwrite files you made elsewhere unless you explicitly
  ask).
* **Tools**: `drive_list`, `drive_read`, `drive_search`, `drive_write`.
* **Notes**: Google Docs / Sheets / Slides are exported as plain text
  / CSV / plain text when you read them.

### Dropbox

* **Auth path**: redirect — you click "Authorize Dropbox", finish on
  Dropbox's site, then click "Open Telegram" to return.
* **Scopes**: read/write your files and metadata, account info.
* **Tools**: `dropbox_list`, `dropbox_read`, `dropbox_search`,
  `dropbox_write`.
* **Notes**: Dropbox rotates refresh tokens — the bot handles this
  transparently; you don't need to reconnect periodically.

### OneDrive

* **Auth path**: device code (like Google Drive).
* **Scopes**: read/write your files; basic user info.
* **Tools**: `onedrive_list`, `onedrive_read`, `onedrive_search`,
  `onedrive_write`.

### Box

* **Auth path**: redirect.
* **Scopes**: full read/write (`root_readwrite`).
* **Tools**: `box_list`, `box_read`, `box_search`, `box_write`.

### GitHub

* **Auth path**: device code.
* **Scopes**: `repo` (read+write code) + `read:user`.
* **Tools**:
  * `github_repo_list` — your repos.
  * `github_file_read` — read a file at any ref.
  * `github_file_write` — **always opens a PR**; the bot will not
    push directly to your default branch.
  * `github_issue_create`, `github_pr_list`, `github_pr_comment`.
* **Notes**: every file write goes through a new branch + PR by
  design — say "merge it for me" and the bot will explain that you
  do that yourself.

### Slack

* **Auth path**: redirect.
* **Scopes**: read & post in your channels; search.
* **Tools**: `slack_channels`, `slack_messages_read`,
  `slack_message_send`, `slack_search`.
* **Notes**: messages are sent **as you** — confirm before posting
  to public channels.  V1 uses a user token, not a bot user.

## RAG ingest

`/ingest add` schedules a folder, repo, or channel for **continuous
indexing**.  Whatever you subscribe to becomes searchable from any
chat — the bot pulls the text, splits it into chunks, and remembers
them so questions like *"find that report on Q1 revenue from my
Dropbox /work folder"* land on actual content rather than hallucinated
guesses.

Default sync interval is 30 minutes.  Errors back off exponentially
up to 6 hours.  Subscriptions that get stuck flip to `status='error'`
and show up in `/ingest list` with a clear flag — `/ingest remove
<id>` cleans up.

## Privacy

* We store **only** an encrypted refresh token per (you, provider).
  Tokens are encrypted with the bot's master key (X25519 + ML-KEM-768
  hybrid envelope); a key rotation re-encrypts in place.
* Your files are **never** persisted unless you explicitly subscribe
  them via `/ingest`.  Even then, only the *text* of files lands in
  our DB — never binaries.
* `/disconnect <provider>` revokes the connection locally and (best
  effort) calls the provider's revoke endpoint.
* All API calls happen at request time — there's no background
  scraping unless you've actively scheduled an `/ingest` subscription.
