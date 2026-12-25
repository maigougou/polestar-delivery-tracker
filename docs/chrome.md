# Find your Polestar order ID and check delivery in Chrome

You can read your own order in desktop Chrome without installing the tracker. The steps below use the Canadian order page. Other markets and order stages may show different details.

**Keep the Network panel private.** It can show your sign-in session, contact details and financial information. You can leave **Headers** closed. Never share cookies, authorization tokens, screenshots, full responses, copied requests or HAR files. The tracker only needs two order identifiers from this page.

## Find both order identifiers

1. Sign in to Polestar and open the order you want to track. If you need help locating it, see [Polestar’s Canadian order FAQ](https://www.polestar.com/en-ca/support/faq/orders/).
2. Right-click the page and select **Inspect**. Open **Network**, select **Fetch/XHR**, then reload the order page. Leave DevTools open while the page loads.
3. Type `order2delivery` in the **Filter** box. Select a request and open **Payload**. Look for `operationName` set to `GetOrderModel`. If there are several requests, check each payload until you find this one.
4. Expand `variables` → `request` → `id`. This is the **order UUID** (`ORDER_ID`). Copy only the value, including its hyphens. A UUID has five groups of characters in the pattern `8-4-4-4-12`.
5. In the same request, open **Preview** and expand `data` → `order` → `orderNumber`. This is your **order number** (`ORDER_NUMBER`). Copy only the digits. Check that they match the order shown on the page.

Use both values in the tracker setup. The [one-time checker](../standalone/polestar-check.py) also accepts the UUID alone if the order number is unavailable. A VIN identifies a vehicle and cannot replace either order identifier.

## Read the delivery information yourself

Stay in **Network** and replace the filter text for each row. Open **Preview** to expand the response, or use **Response** to search for an individual field.

| Filter | Where to look | What it tells you |
| --- | --- | --- |
| `order2delivery` | In the `GetOrderModel` response, expand `data.order`. Look for `dealerInformation.name`, `state.hasCarArrivedAtDealer` and `state.hasCarDelivered`. | The dealer assigned to the order, whether the car has reached the dealer and whether handover is complete. |
| `financeinformation` | Find `handoverInformation.handoverDate` and `handoverInformation.initialDateText`. | The estimated delivery date and the original estimate. Read the calendar date before the `T` in a timestamp. The time portion does not set a pickup time. |
| `delivery-date` | Find `currentCommunicatedDeliveryTime`. | The current delivery window, which may be a month or part of a month. |

The last two responses may put these fields inside `data`. If you have several orders, check that the `financeinformation` request belongs to the same UUID and that the `delivery-date` request uses the same order number.

**To check progress**, return to `data.order` in `GetOrderModel`. A value of `true` for `delivery.vehicleDepartedToFinalDeliveryPoint` means the car has left for the final delivery location. Look for `state.hasCarArrivedAtDealer` to turn `true` for arrival.

**To check an appointment**, look in the same order for `state.hasAcceptedHandover`. If it is `true`, expand `acceptedHandover` and read `startTime`, `endTime` and `timeZone`. The earliest possible day in `delivery.customerEarliestPossibleHandoverDate` and the suggestions in `handoverBooking.suggestedHandoverTimes` are separate from a confirmed appointment.

**If information is missing**, treat an empty or absent value as unknown. A dealer name alone does not establish that the vehicle has arrived. Clear the filter, reload the signed-in order page with Network open and try again. For help with the controls, see the [Chrome DevTools Network reference](https://developer.chrome.com/docs/devtools/network/reference/).
