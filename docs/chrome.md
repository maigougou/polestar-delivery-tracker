# Check your Polestar delivery in Chrome

Use your local Polestar website. If you already have the order open, [search the Network responses](#quick-check-in-network). To see a summary when you open an order, start the Console script first. Both options use the signed-in browser session.

## Console summary

1. Sign in to Polestar, then review [polestar-console.js](../standalone/polestar-console.js). Run it only if you understand and trust the complete file. It watches future order responses locally for up to two minutes. It makes no requests of its own and needs no tokens.
2. On the signed-in Polestar page, check that the address uses HTTPS on `polestar.com` or one of its subdomains. Press **Ctrl+Shift+I** (Windows or Linux) or **⌘+Option+I** (Mac) and open **Console**. Copy the reviewed file contents into the Console and press Enter. Then open the order within the same page or use a page control that fetches fresh order details.
3. Watch for the summary printed with `console.table`. A partial result can appear before the main order response. Check the latest table for updates. To stop early, run `polestarDeliveryStop()`. Reloading the page also removes the watcher.

The watcher cannot read earlier responses. If Chrome blocks pasting, the order is cached, or opening it reloads the page or navigates to another document, use the [Network check](#quick-check-in-network).

## Quick check in Network

Sign in to your local Polestar website in desktop Chrome and open your own order. You can check delivery without installing software, running code or finding your order ID. The fields available depend on your market and order stage.

1. Open DevTools with **Ctrl+Shift+I** (Windows or Linux) or **⌘+Option+I** (Mac). Select **Network** and leave **All** selected.
2. Reload the order page with **Ctrl+R** (Windows or Linux) or **⌘+R** (Mac). Wait for the order details to load.
3. Click the **Search** magnifying glass in the Network toolbar to search across recorded requests. Leave **Filter** empty. In the search pane, enable **Regular expression** (`.*`), paste this single line and press Enter.

```text
"(vehicleDepartedToFinalDeliveryPoint|hasCarArrivedAtDealer|hasCarDelivered|handoverDate|currentCommunicatedDeliveryTime|initialDateText|customerEarliestPossibleHandoverDate|hasAcceptedHandover|acceptedHandover|suggestedHandoverTimes)"\s*:
```

4. Open a match and read the value in **Response** or expand it in **Preview**. A GraphQL **Payload** lists the fields the page requested. Only the returned values show your order’s status.

For a single field, turn off `.*` and search for `hasCarArrivedAtDealer` or `handoverDate`. If nothing matches, keep Network open and reopen the order details. See [Chrome’s Network search instructions](https://developer.chrome.com/docs/devtools/network/reference/#search).

**Keep DevTools private.** Responses can contain contact and financial details. Leave **Headers** closed. Never share cookies, tokens, screenshots, copied requests, full responses or HAR files.

## Read the delivery fields

The order response often appears under `order2delivery` → `data.order`. Dates may also come from separate `financeinformation` and `delivery-date` responses, sometimes inside `data`. If you have multiple orders, check that each result belongs to the same order.

| Question | What to check |
| --- | --- |
| Is the car in transit? | `delivery.vehicleDepartedToFinalDeliveryPoint` set to `true` records departure for the final delivery location. If dealer arrival is still `false`, the car may be in transit. These flags do not show its live location. |
| Has it reached the dealer? | `state.hasCarArrivedAtDealer` set to `true` confirms recorded arrival. `dealerInformation.name` identifies the destination. |
| Is delivery complete? | `state.hasCarDelivered` set to `true` records completed delivery. |
| What is the estimated day? | In `handoverInformation.handoverDate`, read the calendar date before the `T`. The time portion does not schedule pickup. |
| Is there only a window? | `currentCommunicatedDeliveryTime` gives the current window. `handoverInformation.initialDateText` may show the original estimate. An internal marker starting with `POMS:` gives no date. Check the other fields for an estimate. |
| Is there a confirmed appointment? | Look for `state.hasAcceptedHandover` set to `true` and read `acceptedHandover.startTime`, `endTime` and `timeZone`. The earliest possible day in `delivery.customerEarliestPossibleHandoverDate` and proposed slots in `handoverBooking.suggestedHandoverTimes` do not confirm a booking. |

A missing, empty or `null` value means **unknown**. An explicit `false` means the order reports that the milestone has yet to occur.

## Find your order UUID and number

Only the [Python checker](../standalone/polestar-check.py) and [hosted tracker](deployment.md) need order identifiers. The browser checks above work independently.

1. In **Network**, use **Filter** to narrow the list to `order2delivery`. Select the request whose **Payload** has `operationName` set to `GetOrderModel`.
2. Expand `variables` → `request` → `id` in **Payload**. Copy just the UUID, including its hyphens, for `ORDER_ID`.
3. In **Preview**, expand `data` → `order` → `orderNumber`. Copy only the digits for `ORDER_NUMBER`. Check them against the number on the order page.

The Python checker accepts a UUID alone. The dashboard setup uses both values. A VIN cannot replace either identifier.
