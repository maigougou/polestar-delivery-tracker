# Polestar Delivery Tracker

**When is my car expected? Has it arrived at the dealer?** Check in Chrome while signed in to your local Polestar website. For regular updates, use the Python checker or host a private dashboard with Telegram alerts.

| I want to… | Start here | What I need |
| --- | --- | --- |
| Check in my browser | [Console summary](#check-in-chrome) · [Network search](#already-on-the-order-page) | A signed-in Chrome tab |
| Check once in a terminal | [Single Python file](standalone/polestar-check.py) | Python 3.10+ and my order UUID |
| Watch for changes | [Docker Compose](#run-the-dashboard) · [Unraid](docs/deployment.md#unraid) · [Linux](docs/deployment.md#native-systemd) | An always-on host, UUID and numeric order number |

## Check in Chrome

No installation, API key, order ID or second sign-in required. Use only your own order. Start on the Polestar site for your market. Field names and available details may vary by website and order stage.

### See a summary in Console

1. Sign in to your local [Polestar website](https://www.polestar.com/). Stay on the page where you can open your order.
2. Open [polestar-console.js](standalone/polestar-console.js) in a separate tab and read it first. Only run code you understand and trust.
3. Back on Polestar, open DevTools with **Ctrl+Shift+I** on Windows or Linux, or **⌘+Option+I** on Mac. Select **Console**, paste the reviewed script and press Enter.
4. Open your order **in the same page** or use a control that loads fresh order details. Read the latest table as responses arrive.

| Example output | Value |
| --- | --- |
| Estimated delivery | 2030-03-25 |
| Delivery window | Late in March |
| Departed for final delivery | Yes |
| Arrived at dealer | No |
| Delivered | No |
| Appointment accepted | Unknown |

The script watches new order responses on `polestar.com` for two minutes. It makes no extra requests and saves nothing. Run `polestarDeliveryStop()` to stop early. A full page reload removes it. If Chrome blocks pasting, use Network below.

### Already on the order page

Use [Network search](docs/chrome.md#quick-check-in-network) if the page has already loaded, opens a new tab, or you prefer to run no code.

1. Open **DevTools → Network** and reload your order. Wait for the page to finish loading.
2. Click the **Search** magnifying glass in Network, enable regular expressions (`.*`) and search for this line.

~~~text
"(handoverDate|hasCarArrivedAtDealer|currentCommunicatedDeliveryTime|vehicleDepartedToFinalDeliveryPoint)"\s*:
~~~

3. Open a **Response** match. A `true` value for `hasCarArrivedAtDealer` confirms recorded arrival. Read the date before the `T` in `handoverDate`. An estimate alone does not confirm pickup. Missing values mean **unknown**.

[Full Chrome walkthrough](docs/chrome.md) · [What each field means](docs/chrome.md#read-the-delivery-fields) · [Find your order UUID](docs/chrome.md#find-your-order-uuid-and-number)

**Market coverage.** Network search uses field names, so it also works when endpoint URLs differ. The Console script matches the three order routes below on `polestar.com` and its subdomains without a fixed country or language. The Python checker and dashboard still use the English Canadian page for query discovery and the current Polestar API host. Other market configurations have not been verified. This is an unofficial project.

## Check once with Python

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

Chrome uses your existing website session. The Python client signs in with Polestar ID. Both methods look for three responses, each answering a different question.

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

Run from the repository root on Linux with Python 3.10+, time zone data and OpenSSL. Use Node.js 20+ for the browser script tests. Tests use synthetic fixtures and loopback services. No live credentials are needed.

~~~bash
node --test tests/console.test.js
python3 -B -m unittest discover
python3 -B tools/build_checker.py
git diff --exit-code -- standalone/polestar-check.py
~~~

Edit [check_order.py](check_order.py), [auth.py](polestar_bot/auth.py) or [api.py](polestar_bot/api.py) and rebuild the standalone file when the client changes. Keep private files and real API examples out of issues, commits and releases. This project is independent of Polestar.
