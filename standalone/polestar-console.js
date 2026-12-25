// Run in the Console on your signed-in Polestar page. Review the code first.
// Observe future order responses for two minutes. No extra requests or storage.
(() => {
  "use strict";
  const trusted = url => url.protocol === "https:" && /(^|\.)polestar\.com$/i.test(url.hostname);
  if (!trusted(location)) return console.warn("Open your order on the Polestar website first.");
  if ("polestarDeliveryStop" in window) return console.info("Already watching. Run polestarDeliveryStop() to stop.");

  const originalFetch = window.fetch;
  const xhr = XMLHttpRequest.prototype;
  const originalSend = xhr.send;
  const controller = new AbortController();
  const { signal } = controller;
  const dates = new Map();
  const windows = new Map();
  let activeOrder;
  let shown = false;

  function identify(address) {
    if (!address || signal.aborted) return;
    const url = new URL(address);
    if (!trusted(url)) return;
    const path = url.pathname;
    if (/\/order2delivery\/?$/i.test(path)) return { type: "order" };
    const finance = path.match(/\/fm\/orders\/([a-f0-9-]+)\/financeinformation\/?$/i);
    if (finance) return { type: "date", id: finance[1].toLowerCase() };
    const windowPath = path.match(/\/delivery-date\/([0-9]+)(?:\/[a-z0-9_-]+)?\/?$/i);
    if (windowPath) return { type: "window", number: windowPath[1] };
  }

  function day(value) {
    const match = typeof value === "string" && value.match(/^(\d{4}-\d{2}-\d{2})(?:[T ][\d:.Z+-]+)?$/);
    if (!match) return;
    const date = new Date(match[1] + "T00:00:00Z");
    if (Number.isFinite(+date) && date.toISOString().slice(0, 10) === match[1]) return match[1];
  }

  function period(value) {
    // Allow localized periods. Omit event markers, URLs and long identifiers.
    if (typeof value !== "string" || /[a-f\d]{8}-(?:[a-f\d]{4}-){3}[a-f\d]{12}/i.test(value)) return;
    if (/\b[a-z0-9]{17,}\b/i.test(value)) return;
    if (/^[\p{L}\p{M}\p{N}\p{Zs}.,'’()–—/-]{1,64}$/u.test(value)
        && !/\d{5}|\b(?:Bearer|Basic)\b/i.test(value)) return value.trim() || undefined;
  }

  function flag(value) {
    return value === true ? "Yes" : value === false ? "No" : "Unknown";
  }

  function observe(source, body) {
    if (signal.aborted || !body || body.errors?.length) return;
    const data = body.data ?? body;
    if (!data || typeof data !== "object") return;
    let order = activeOrder;
    if (source.type === "order") {
      const item = data.order;
      if (!item || !(item.state || item.delivery)) return;
      const state = item.state || {};
      order = activeOrder = {
        id: String(item.id ?? "").toLowerCase(),
        number: String(item.orderNumber ?? ""),
        date: day(item.handoverInformation?.handoverDate) ?? day(item.delivery?.handoverInformation?.handoverDate)
          ?? day(item.delivery?.estimatedDeliveryDate) ?? day(item.delivery?.estimatedHandoverDate),
        window: period(item.delivery?.currentCommunicatedDeliveryTime),
        departed: item.delivery?.vehicleDepartedToFinalDeliveryPoint,
        arrived: state.hasCarArrivedAtDealer,
        delivered: state.hasCarDelivered,
        accepted: state.hasAcceptedHandover,
      };
    } else if (source.type === "date") {
      if (data.id != null && String(data.id).toLowerCase() !== source.id) return;
      if (!data.handoverInformation) return;
      const number = String(data.orderNumber ?? "");
      const date = day(data.handoverInformation.handoverDate);
      dates.set(source.id, { date, number });
      if (number) dates.set("number:" + number, { date, number });
      if (order && (order.id ? order.id !== source.id : !number || number !== order.number)) return;
      order ??= { id: source.id };
    } else {
      if (data.orderNumber != null && String(data.orderNumber) !== source.number) return;
      if (!Object.hasOwn(data, "currentCommunicatedDeliveryTime")) return;
      windows.set(source.number, period(data.currentCommunicatedDeliveryTime));
      if (order && order.number !== source.number) return;
      order ??= { number: source.number };
    }
    // Join by order UUID or a matching numeric order number, never by timing.
    const hint = dates.get(order.id || "number:" + order.number);
    const exact = hint?.number && order.number && order.number !== hint.number ? undefined : hint?.date;
    shown = true;
    console.info(activeOrder ? "Polestar delivery" : "Polestar delivery · partial response");
    console.table({
      "Estimated delivery": exact ?? order.date ?? "Unknown",
      "Delivery window": windows.get(order.number) ?? order.window ?? "Unknown",
      "Departed for final delivery": flag(order.departed),
      "Arrived at dealer": flag(order.arrived),
      "Delivered": flag(order.delivered),
      "Appointment accepted": flag(order.accepted),
    });
  }

  function watchFetch(...args) {
    const pending = Reflect.apply(originalFetch, this, args);
    pending.then(response => {
      const source = response.ok && identify(response.url);
      if (source) return response.clone().json().then(data => observe(source, data));
    }).catch(() => {}); // Leave response handling and errors to the website.
    return pending;
  }

  function onEnd() {
    try {
      const source = this.status === 200 && identify(this.responseURL);
      if (!source) return;
      if (this.responseType === "json") observe(source, this.response);
      else if (!this.responseType || this.responseType === "text") observe(source, JSON.parse(this.responseText));
    } catch { /* Ignore unreadable responses. */ }
  }

  function watchSend(...args) {
    if (!signal.aborted) this.addEventListener("loadend", onEnd, { once: true, signal });
    return Reflect.apply(originalSend, this, args);
  }

  function stop() {
    controller.abort();
    clearTimeout(timer);
    if (window.fetch === watchFetch) window.fetch = originalFetch;
    if (xhr.send === watchSend) xhr.send = originalSend;
    if (window.polestarDeliveryStop === stop) delete window.polestarDeliveryStop;
    dates.clear();
    windows.clear();
    activeOrder = undefined;
    console.info(shown ? "Watcher stopped." : "No matching response. Use Network search and reload the order.");
  }

  const timer = setTimeout(stop, 120000);
  window.polestarDeliveryStop = stop;
  window.fetch = watchFetch;
  xhr.send = watchSend;
  console.info("Watching for 2 minutes. Open your order without reloading. Stop with polestarDeliveryStop().");
})();
