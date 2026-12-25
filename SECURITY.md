# Security and privacy

Use this project on a computer or server you control. Only query orders attached to your own Polestar account. Read the code before entering credentials. This is an unofficial client for a website sign-in flow.

## Choose where your information goes

| Mode | Data handled |
| --- | --- |
| Chrome Network | DevTools can show credentials, contact details and financial information. Keep the panel private. |
| Chrome Console | The optional watcher processes matching responses in the current page for up to two minutes. It prints a delivery summary in your Console. |
| Single check | The script sends your login to Polestar over HTTPS and processes responses in memory. It creates no credential file, token cache or order history. Your terminal may keep the visible prompts, entries and summary. |
| Hosted monitor | The host stores account credentials, tokens, order identifiers, snapshots, changes and notification settings. The private HTTPS dashboard also caches business responses. |
| Telegram | When enabled, messages can contain order numbers, VINs, deadlines and dealer information. The `/raw` command sends the saved order JSON to Telegram and may include personal and financial details. |

## Before running a browser script

Review [the complete source](standalone/polestar-console.js) yourself. Code in DevTools runs with the page’s privileges. Never paste credentials, tokens or copied API requests. If Chrome warns about pasting, use the [no-code Network method](docs/chrome.md#quick-check-in-network). The watcher restores the functions it replaces when you run `polestarDeliveryStop()` or the timer expires. Clear the Console if you share your screen.

## Before hosting

- Use the default loopback address or a trusted private network. Never expose the dashboard directly to the internet. Avoid shared machines and public file shares.
- Create a separate dashboard password. Compare the SHA-256 certificate fingerprint in the browser against the server terminal before signing in. If it differs, stop and investigate.
- **Passwords are stored in plain text on the host.** The HTTPS setup stores the dashboard password in `config.env` and the verified Polestar login in `account.json`. Native systemd installations keep both in `config.env`. Restrict access to administrators and the service user. Use encrypted storage and protect backups.
- Protect the entire data directory, including `tokens.json`, `state.json`, `responses.json`, snapshots and previews. Treat the TLS key and Telegram bot token as secrets. The application expects private directories with mode `0700` and credentials with mode `0600`.
- A dashboard login can read sensitive order data and manage notifications. Only link a dedicated private chat you control. To keep delivery information on the host, leave Telegram unconfigured.

## Signing out and reporting problems

On the HTTPS dashboard, **Account → Sign out** stops monitoring and removes the saved Polestar login, token file, response cache and pending messages. The account email, order history, local dashboard password and Telegram settings can remain. It does not remove backups, revoke upstream sessions or erase messages previously sent. Close the browser session on shared devices.

If you suspect exposure, stop the service, change affected passwords, revoke any exposed tokens and secure the host and backups. Never attach real responses, screenshots, HAR files, headers, cookies, login URLs, order identifiers, a VIN or private files to a public issue. For a security problem, use the repository’s private security reporting option if enabled. Keep sensitive details out of public discussions.

See [deployment and retention](docs/deployment.md#storage-and-retention) for storage paths.
