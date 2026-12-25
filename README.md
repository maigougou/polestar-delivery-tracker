# Polestar Delivery Tracker

Check **when your car is expected** and **whether it has reached the dealer**. Run one Python file whenever you want an update, or host a private dashboard that checks hourly and sends optional Telegram alerts.

Unofficial project for the English Canadian Polestar order page. Use only with an order linked to your own Polestar ID. Polestar can change its sign-in flow and internal APIs at any time.

| I want to… | Start here | What I need |
| --- | --- | --- |
| Check once in a terminal | [Single Python file](standalone/polestar-check.py) | Python 3.10+ and my order UUID |
| Inspect the order myself | [Chrome walkthrough](docs/chrome.md) | A signed-in browser |
| Watch for changes | [Docker Compose](#run-the-dashboard) · [Unraid](docs/deployment.md#unraid) · [Linux](docs/deployment.md#native-systemd) | An always-on host, UUID and numeric order number |

## Check once without deploying anything

1. Open [polestar-check.py](standalone/polestar-check.py) on GitHub and select **Download raw file**. Keep the filename `polestar-check.py`. This file uses only the Python standard library.
2. Open a terminal in the download folder. Try the offline example first, then run a live check.

~~~bash
python3 polestar-check.py --demo
python3 polestar-check.py
~~~

On Windows, use `py -3` in place of `python3`. If you downloaded the entire ZIP instead, extract it and run `python3 check_order.py` from the project root. Both versions use the same client.

3. Enter your **order UUID**, optional **numeric order number**, Polestar ID email and password when prompted. The password is hidden. Use your own trusted terminal. No Docker, Telegram, API key or saved configuration is required.

**Where do I find the UUID?** Open your order in Chrome. In DevTools, select **Network → Fetch/XHR**, reload and filter for `order2delivery`. Select the `GetOrderModel` request. Under **Payload** copy `variables.request.id`. Under **Preview** find `data.order.orderNumber`. A VIN or order number alone cannot identify the order for this lookup. [See the full browser guide](docs/chrome.md).

### What the result means

~~~text
Polestar delivery  |  DEMO
Estimated date                  2030-03-25
Delivery window                 Late in March
Departed for final delivery     Yes
Arrived at dealer               No
Delivered                       No
Earliest handover               Unknown
Appointment accepted            No
Appointment start               Unknown
Appointment zone                Unknown
~~~

In this example the vehicle is on its way to the final location. The dealer has yet to report arrival. **March 25 is an estimate.** Only a confirmed booking establishes an appointment.

Add `--json` for machine-readable output. Prompts go to stderr. Missing or unrecognized values become `null`. A successful order check exits with `0` even if one of the additional date requests failed. Inspect `warnings` for partial results. A failed sign-in or order check exits with `1`.

~~~bash
python3 polestar-check.py --demo --json
python3 polestar-check.py --json
~~~

The checker signs in for a single run. It keeps the session in memory, never saves login credentials or order responses, and omits the order identifiers, VIN and financial details from the summary. Avoid saving or sharing terminal transcripts.

## Run the dashboard

Download the project using **Code → Download ZIP**, extract it and open a terminal in the folder containing `compose.yaml`. With Docker Compose and Bash installed, run the setup wizard.

~~~bash
bash quickstart.sh
~~~

1. Enter both order identifiers, your time zone and a new **dashboard password**. Keep the certificate fingerprint printed by the wizard.
2. Open [the local dashboard](https://127.0.0.1:8789/). Verify the certificate fingerprint before entering any credentials. Use `polestar` and your dashboard password at the browser prompt.
3. Enter your Polestar ID on the sign-in page and choose **Sign in and start monitoring**. After verification, open **Account → Check now** for a fresh lookup or **API data** to inspect all three sources.
4. Optionally open **Notifications** to [pair a private Telegram chat](docs/deployment.md#telegram-notifications). Delivery estimate changes and dealer arrival get priority. The daily summary defaults to 08:00 in your chosen time zone.

**Storage matters.** For unattended sign-in, the host saves your Polestar password in a private file in plain text. Protect the data volumes and backups. Read [Security and privacy](SECURITY.md) before installing. The default address is local to the host. For a NAS, set the private LAN address [before setup](docs/deployment.md).

### Preview without signing in

From the extracted project folder, run `python3 -m polestar_bot --demo` on Linux or macOS and visit [the local demo](http://127.0.0.1:8787/). Press Ctrl+C to stop. For a container demo, run `docker compose up --build demo` and open [port 8788](http://127.0.0.1:8788/). Both use synthetic data.

![Demo dashboard with a sample vehicle, delivery milestones, recent changes and upcoming tasks](docs/dashboard.png)

## How it works

The client signs in with Polestar ID and reads the same order data used by the website. It combines three responses, each answering a different question.

| Question | Request | Field |
| --- | --- | --- |
| Has the car arrived at the dealer? | `order2delivery` | `data.order.state.hasCarArrivedAtDealer` |
| Is there an estimated day? | `financeinformation` | `handoverInformation.handoverDate` |
| What window is being communicated? | `delivery-date` | `currentCommunicatedDeliveryTime` |

The monitor compares each successful check with the previous snapshot. It sends a separate alert for a changed estimate or dealer arrival, then groups the other changes. [Read the request flow, date rules and failure handling](docs/how-it-works.md).

## Troubleshooting

| Symptom | What to do |
| --- | --- |
| Extra verification or blocked sign-in | Sign in on Polestar’s website and complete any required verification. If the prompt persists, use [Chrome](docs/chrome.md). |
| HTTP 400 on a date request | Check which source failed. Compare the matching response in Chrome. The other sources may still be valid. |
| A month appears but no day | The order may only have a delivery window. Check the separate date source before planning pickup. |
| Wrong order or access denied | Verify the account, UUID and order number together. Keep separate storage for another order. |
| A page script or query cannot be found | The website may have changed. Use the browser guide while the client is updated. |

## Development

Run from the repository root on Linux with Python 3.10+, time zone data and OpenSSL. Tests use synthetic fixtures and loopback services. No live credentials are needed.

~~~bash
python3 -B -m unittest discover
python3 -B tools/build_checker.py
git diff --exit-code -- standalone/polestar-check.py
~~~

Edit [check_order.py](check_order.py), [auth.py](polestar_bot/auth.py) or [api.py](polestar_bot/api.py) and rebuild the standalone file when the client changes. Keep private files and real API examples out of issues, commits and releases. This project is independent of Polestar.
