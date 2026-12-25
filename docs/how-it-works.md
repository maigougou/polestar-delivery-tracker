# From a Polestar order to a delivery alert

[Check your order in Chrome](chrome.md) using the session you already have, or sign in with the Python client. Both options are read-only. Neither can change your order, accept a time slot or make a payment.

## Browser checks across markets

Start at the [Polestar website](https://www.polestar.com/) for your market. [Network search](chrome.md#quick-check-in-network) works on responses recorded by DevTools and looks for JSON field names whatever the request path. It is the simplest way to inspect an order that opens in another tab or reloads the page.

The [Console script](../standalone/polestar-console.js) temporarily wraps the page’s Fetch and XMLHttpRequest functions. It lets the website make its own requests and reads matching successful JSON responses on HTTPS Polestar domains. Paths are matched by their order route, independent of region prefix or locale suffix. No cookie, token, additional request or browser storage is needed by the script.

The script matches the finance date by order UUID and the delivery window by order number. If the order lacks a UUID, the script can match a finance response carrying the same numeric order number. While waiting for that link it shows separate partial results. The latest table omits identifiers, raw responses, VIN and prices. For multiple orders, open one at a time and confirm the values in Network.

The watcher only sees new responses through those page functions. It can miss cached data, a different page, a request made through a previously saved function, or a different API shape. Stop it with `polestarDeliveryStop()` or reload the page. It automatically stops after two minutes.

## How the Python client checks an order

1. **Find the current order query.** [The API client](../polestar_bot/api.py) reads the English Canadian order page and its main JavaScript file as text. It extracts the named `GetOrderModel` query and the GraphQL fragments it references. It does not execute downloaded JavaScript. A monitor can fall back to its last valid query if discovery fails. The single-file checker has no cache.
2. **Sign in.** [The sign-in client](../polestar_bot/auth.py) uses the website’s authorization code flow with PKCE. It creates a random verifier and state, checks sign-in destinations against the expected HTTPS origins, and submits the password to `auth.polestar.com`. It checks the callback state before exchanging the code for tokens. The callback is processed locally. No browser extension, inbound callback server or copied browser token is needed.
3. **Read the order.** The client supplies the order UUID as `variables.request.id` and sends the query with the access token. It rejects mismatched identifiers and responses with GraphQL errors. The numeric order number provides an extra cross-check when supplied. A missing number can often be read from the response.
4. **Read the two estimates independently.** The same session authorizes two additional requests. Only the handover fields and current window are merged into the order. A failure of one supplemental request leaves the other result usable.
5. **Display or compare.** The [one-time checker](../check_order.py) prints a limited summary and exits. The hosted tracker records the latest successful snapshot, compares it with its predecessor and schedules the next check.

## Requests and identifiers

The Python client currently sends order requests to `https://pc-api.polestar.com/eu-north-1/`. Paths below are relative to that base. These are website implementation details and can change across markets or releases.

| Method | Path | What to read |
| --- | --- | --- |
| POST | `order2delivery/` | `GetOrderModel` returns `data.order`, including order state, dealer, logistics and booking fields. |
| GET | `fm/orders/{order_uuid}/financeinformation` | `handoverInformation.handoverDate` gives an estimated calendar day when available. `initialDateText` may give only the original month. This response can contain sensitive financial and customer details. |
| GET | `order-back/v1/delivery-date/{order_number}/{locale}` | `currentCommunicatedDeliveryTime` gives the current window. Locale comes from the order and defaults to `en_CA`. |

The UUID and numeric order number serve different requests. The finance request uses the website’s component headers and versioned media type. A 400 response can indicate that the request no longer matches the site. It tells you nothing about whether the vehicle has arrived.

### Reading an estimate

- A timestamp such as `2030-03-25T23:59:59.9999999+00:00` represents the source calendar day **March 25**. Converting the timestamp to another time zone could shift the date. The time component does not schedule pickup.
- The CLI keeps the exact day and the window separate. A window of **Late in March** with a missing date stays a window. Unrecognized free text is omitted from the CLI summary.
- The dashboard and reports prefer an exact handover date, then other published estimate fields, then the current window, then the original estimate. An internal marker beginning with `POMS:` is not a date. If it replaces the original label, the monitor keeps the prior label and exposes the new source text in **API data**.
- `delivery.customerEarliestPossibleHandoverDate` is an independent lower bound. Suggested slots are proposals. Check `state.hasAcceptedHandover` and `acceptedHandover.startTime` with its `timeZone` for a confirmed appointment.

### Reading progress

| Value under `data.order` | Meaning when true |
| --- | --- |
| `delivery.vehicleDepartedToFinalDeliveryPoint` | The vehicle has departed for its final delivery location. |
| `state.hasCarArrivedAtDealer` | The vehicle has arrived at the dealer. |
| `state.hasCarDelivered` | Delivery has been recorded as complete. |

A dealer name identifies the destination. It cannot establish arrival. A missing flag is **unknown**, so the checker preserves the difference between `null` and `false`.

## What hosting adds

[The monitor](../polestar_bot/monitor.py) saves the first order as a baseline. By default it checks hourly with up to five minutes of random delay. [The comparison code](../polestar_bot/diff.py) walks nested fields, keeps missing and null separate, and filters volatile versions, price recalculation flags and temporary URL parameters. A time-only change on the same estimated day does not generate a reschedule alert.

If the displayed date changes or the dealer flag switches, [the report builder](../polestar_bot/report.py) sends the highlights first. Other changes follow in groups. The daily summary uses the last saved order and changes from the previous 24 hours. Telegram is optional.

**If a request fails**, the main order check cannot replace a valid snapshot with a partial GraphQL response. On supplemental failure, the monitor can retain the last known date or window. Compare source timestamps and warnings under **API data**. The checker has no history, so it reports the fields it can read and includes warnings.

**If you need the underlying data**, the private HTTPS dashboard provides a searchable view of all three responses. Credential-like fields and signed URL parameters are filtered, but business data can still identify you. Keep it private. [Review storage and privacy](../SECURITY.md) before enabling monitoring.
