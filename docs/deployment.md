# Run the delivery tracker

Choose one installation below and run its commands from the repository root. Have your [order UUID and numeric order number](chrome.md) ready. Use separate storage for each order and account.

| Installation | Dashboard default | Where to enter Polestar credentials |
| --- | --- | --- |
| [Docker Compose](#docker-compose) | `https://127.0.0.1:8789/` | HTTPS sign-in form |
| [Unraid](#unraid) | HTTPS on port `8789` at the address you select | HTTPS sign-in form |
| [Native systemd](#native-systemd) | `http://127.0.0.1:8787/` | Private `config.env` on the host |

**Keep the dashboard private.** The default bind address, `127.0.0.1`, allows access from the host itself. For container access from another device, set `BIND_IP` to the server’s private LAN IPv4 address before setup. Set `HTTPS_PORT` to change the host port. The container listens on `8789`. Keep router port forwarding off. The tracker makes outbound HTTPS requests to Polestar and, if enabled, Telegram.

## Docker Compose

Use [Docker with the Compose plugin](https://docs.docker.com/compose/install/) and an interactive terminal. For a custom address or port, copy [`.env.example`](../.env.example) to `.env` and edit those two settings. Keep passwords and tokens out of `.env`.

```bash
bash quickstart.sh
docker compose ps
```

The script builds the image, initializes the private configuration volume offline and starts `tracker`. Enter your order identifiers, IANA time zone and a new dashboard password of 12–256 printable ASCII characters. Save the displayed SHA-256 fingerprint. Wait for `tracker` to become healthy. If startup fails, inspect `docker compose logs --tail 50 tracker`.

Continue to [first sign-in](#first-sign-in).

## Unraid

Enable Docker and open the Unraid root terminal in the folder containing `unraid.sh`. For custom settings, export `HTTPS_PORT` or `APPDATA` before setup. At the prompt below, enter the server’s private IPv4 address for LAN access or press Enter for host-only access.

```bash
read -r -p 'Unraid private IPv4 address > ' BIND_IP
export BIND_IP
bash unraid.sh setup
bash unraid.sh status
```

Enter your order identifiers, time zone and a separate dashboard password. Save the displayed SHA-256 fingerprint. The default storage path is `/mnt/user/appdata/polestar-tracker`. Use a dedicated local directory with Unix permissions. The script creates private `config` and `data` directories owned by UID and GID `10001`. To follow the logs, run `bash unraid.sh logs` and press Ctrl+C when finished.

## First sign-in

These steps apply to Compose and Unraid.

1. Open the HTTPS address printed by setup. For Compose, put `https://` before the displayed address and port.
2. The certificate is self-signed. Open its details in the browser and compare the **SHA-256 certificate fingerprint** with the value printed in the trusted server terminal. If the fingerprint differs or cannot be verified, stop before entering credentials.
3. At the browser prompt, enter username `polestar` and the dashboard password you created during setup.
4. Check the order number. Enter your Polestar ID email and password in the page and select **Sign in and start monitoring**. The server verifies the order and saves the first snapshot. **Account** shows the last successful check and offers **Check now**.

If sign-in pauses, complete any required verification on Polestar’s website, then choose **Account → Sign in again**. **Pause monitoring** suspends automatic checks while Telegram commands and daily summaries remain available.

## Native systemd

Use a Linux host with systemd. The installer checks for Python 3.10+, CA certificates, time zone data and system utilities. It can install missing dependencies on supported distributions. The first command installs the application and service account without enabling the services.

```bash
sudo bash install.sh
sudoedit /etc/polestar-bot/config.env
```

Fill in `ORDER_ID`, `ORDER_NUMBER`, `POLESTAR_EMAIL`, `POLESTAR_PASSWORD` and a separate `WEB_PASSWORD`. Set `TZ`, `DAILY_REPORT_TIME` and `WEB_PORT` as needed. Keep the file owned by `polestar-bot` with mode `0600`. You can leave Telegram fields blank for dashboard pairing.

```bash
sudo polestar-bot --validate
sudo bash install.sh --enable
sudo systemctl start polestar-bot-check.service
```

Validation is offline. Enabling starts the listener, loopback web service and two timers. The last command requests a live check. Open the local HTTP address in the table and use `polestar` with `WEB_PASSWORD`. Keep this HTTP service on loopback.

After changing the schedule, rerun `sudo bash install.sh --enable` to update the timer. For a paused login, resolve the issue on Polestar’s website, correct the private file if needed and run `sudo polestar-bot --resume-login` before the next check.

## Telegram notifications

Pairing is optional. Order checks run hourly with a random delay of up to five minutes. The daily summary defaults to 08:00 in the configured time zone, initially `America/Toronto`.

1. In Telegram, send `/newbot` to `@BotFather` and [create a dedicated bot](https://core.telegram.org/bots/tutorial#obtain-your-bot-token).
2. In **Notifications**, enter the **Bot token** and choose **Pair private chat**. Send the displayed code to your new bot in a private chat within two minutes.
3. When **Chat ID** fills in, select **Send test message**. Confirm receipt in your own chat, set **Change alerts** and **Daily summary** as desired, then select **Save settings**. Changing the bot or chat clears queued messages.

| Command | Result |
| --- | --- |
| `/status` | Checks Polestar and sends a current summary. |
| `/pause` | Pauses change alerts. Checks, error alerts and daily summaries continue. |
| `/resume` | Resumes change alerts. |
| `/raw` | Sends the latest saved order JSON to Telegram. It may contain personal and financial details. |

## Storage and retention

Compose uses named volumes `config` and `data`. Unraid uses the two directories under `APPDATA`. Native paths are `/etc/polestar-bot` and `/var/lib/polestar-bot`.

**Credentials are stored in plain text.** After verification, the container saves the Polestar login in `account.json` inside its data directory. Native installations use `config.env`. Protect both storage locations and their backups. Session tokens, saved Telegram settings and order responses are sensitive too.

Checks and reports prune snapshots, change history and previews older than 90 days. Stopping the tracker suspends pruning. On the HTTPS dashboard, **Account → Sign out** removes the saved Polestar password, session tokens, cached API responses and pending messages. Order history and notification settings remain.

## Stop and upgrade

Stop the running installation before backing up its configuration and data. Update the project files and use the matching restart command. Keep the same Compose project name or Unraid storage path so the tracker finds its data.

| Installation | Stop | Restart or upgrade |
| --- | --- | --- |
| Compose | `docker compose stop tracker` | `bash quickstart.sh` |
| Unraid | `bash unraid.sh stop` | Restore the same shell settings and run `bash unraid.sh setup`. |
| systemd | Run the commands below. | `sudo bash install.sh --enable` |

```bash
sudo systemctl disable --now polestar-bot-check.timer polestar-bot-report.timer
sudo systemctl disable --now polestar-bot.service polestar-bot-web.service
sudo systemctl stop polestar-bot-check.service polestar-bot-report.service
```

## Renew the HTTPS certificate

The generated certificate lasts 365 days. Setup reuses the existing pair. Before expiry, when changing to a new LAN address or if either file is missing, stop the tracker and back up both storage locations. Move the existing certificate files into a fresh private subdirectory using the matching command below. Keep `config.env` in place.

**Compose**

```bash
docker compose run --rm --entrypoint /bin/sh init -ec '
  cd /etc/polestar-bot
  archive=$(mktemp -d ./old-tls.XXXXXXXX)
  for file in web.crt web.key
  do
    if [ -f "$file" ]; then mv "$file" "$archive/"; fi
  done
'
```

**Unraid**

```bash
(
  set -e
  cd "${APPDATA:-/mnt/user/appdata/polestar-tracker}/config"
  archive=$(mktemp -d ./old-tls.XXXXXXXX)
  for file in web.crt web.key
  do
    if [ -f "$file" ]; then mv "$file" "$archive/"; fi
  done
)
```

Set `BIND_IP` in the Compose `.env` file or export it in the Unraid shell. Follow the [restart instructions](#stop-and-upgrade). Compare the new fingerprint in the browser before signing in again. Keep the archived private key protected.
