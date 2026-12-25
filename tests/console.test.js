// Synthetic browser events only. This test harness has no network transport.
const test = require("node:test");
const assert = require("node:assert/strict");
const vm = require("node:vm");
const fs = require("node:fs");
const path = require("node:path");

const source = fs.readFileSync(path.join(__dirname, "../standalone/polestar-console.js"), "utf8");
const id = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee";
const number = "00000001";
const base = "https://pc-api.polestar.com/test-region/";
const orderURL = base + "order2delivery/";
const financeURL = base + "fm/orders/" + id + "/financeinformation";
const windowURL = base + "order-back/v1/delivery-date/" + number + "/de_DE";
const item = {
  id, orderNumber: number, vin: "DEMOABCDEFGH1234X",
  state: { hasCarArrivedAtDealer: true, hasCarDelivered: false },
  delivery: { vehicleDepartedToFinalDeliveryPoint: true },
};
const finance = {
  id, orderNumber: number, customerDetails: { email: "driver@example.invalid" },
  handoverInformation: { handoverDate: "2030-03-25T23:59:59.9999999+00:00" },
};

function browser(origin = "https://www.polestar.com/de/") {
  const tables = [], messages = [], calls = [];
  class XHR extends EventTarget {
    send() {
      calls.push("xhr");
      this.dispatchEvent(new Event("loadend"));
    }
  }
  const originalSend = XHR.prototype.send;
  function originalFetch(response) {
    calls.push("fetch");
    return Promise.resolve(response);
  }
  let timeout = null;
  const tab = vm.createContext({
    location: new URL(origin), URL, AbortController, XMLHttpRequest: XHR, fetch: originalFetch,
    console: {
      table: data => tables.push({ ...data }),
      info: (...args) => messages.push(args),
      warn: (...args) => messages.push(args),
    },
    setTimeout(fn, delay) {
      assert.equal(delay, 120000);
      timeout = fn;
      return 1;
    },
    clearTimeout() { timeout = null; },
  });
  tab.window = tab;
  const run = () => vm.runInContext(source, tab);
  run();
  return {
    tab, tables, calls, run,
    last: () => tables.at(-1),
    expire: () => timeout(),
    async fetch(url, data, ok = true) {
      const response = { url, ok, clone: () => ({ json: async () => data }) };
      assert.equal(await tab.fetch(response), response);
      await new Promise(resolve => setImmediate(resolve));
    },
    xhr(responseURL, response, responseType = "json") {
      const request = Object.assign(new XHR(), { responseURL, response, responseType, status: 200 });
      if (responseType === "text") request.responseText = JSON.stringify(response);
      request.send();
      assert.equal(request.response, response);
    },
    checkOutput() {
      const logs = JSON.stringify([messages, tables]);
      for (const value of [id, number, item.vin, finance.customerDetails.email, "Bearer", "POMS:", "https:"]) {
        assert.equal(logs.includes(value), false);
      }
    },
    restored() {
      assert.equal(XHR.prototype.send, originalSend);
      assert.equal(tab.fetch, originalFetch);
      assert.equal(tab.polestarDeliveryStop, undefined);
      assert.equal(timeout, null);
    },
  };
}

test("combines out-of-order responses on regional paths with no extra requests", async () => {
  const b = browser();
  b.run();
  assert.deepEqual(b.calls, []);
  b.xhr(financeURL, { data: finance }, "text");
  b.xhr(windowURL, { currentCommunicatedDeliveryTime: "Ende März" });
  await b.fetch(orderURL, { data: { order: item } });
  assert.deepEqual(b.calls, ["xhr", "xhr", "fetch"]);
  assert.equal(b.tables.length, 3);
  assert.deepEqual(b.last(), {
    "Estimated delivery": "2030-03-25", "Delivery window": "Ende März",
    "Departed for final delivery": "Yes", "Arrived at dealer": "Yes",
    "Delivered": "No", "Appointment accepted": "Unknown",
  });
  b.checkOutput();
  b.tab.polestarDeliveryStop();
  b.restored();
});

test("keeps orders separate and matches on number when the order has no UUID", async () => {
  const b = browser("https://www.polestar.com/fr/");
  b.xhr(orderURL, { data: { order: { ...item, id: null } } });
  b.xhr(financeURL, finance);
  assert.equal(b.last()["Estimated delivery"], "2030-03-25");
  await b.fetch(windowURL.replace("de_DE", "fr-FR"), { currentCommunicatedDeliveryTime: "Fin mars" });
  assert.equal(b.last()["Delivery window"], "Fin mars");
  const other = { ...item, id: "bbcc", orderNumber: "00000002" };
  await b.fetch(orderURL, { data: { order: other } });
  b.xhr(financeURL, finance);
  b.xhr(windowURL, { currentCommunicatedDeliveryTime: "Ende März" });
  assert.equal(b.last()["Estimated delivery"], "Unknown");
  assert.equal(b.last()["Delivery window"], "Unknown");
  b.expire();
  b.restored();
});

test("ignores unrelated domains, failed requests, missing order data and conflicting identifiers", async () => {
  browser("https://polestar.com.example.invalid/").restored();
  browser("http://www.polestar.com/").restored();
  const b = browser();
  await b.fetch(orderURL, { data: { order: item } }, false);
  b.xhr(orderURL, { errors: [{ message: "private" }], data: { order: item } });
  b.xhr(orderURL, { data: {} });
  b.xhr(financeURL, { ...finance, id: "bad" });
  b.xhr(windowURL, { orderNumber: "00000002", currentCommunicatedDeliveryTime: "May" });
  for (const url of ["https://example.invalid/order2delivery/", base + "other", base + "orders"]) {
    await b.fetch(url, { data: { order: item } });
  }
  assert.equal(b.tables.length, 0);
  b.tab.polestarDeliveryStop();
  b.restored();
});

test("filters private text and invalid dates, leaving absent fields unknown", () => {
  const b = browser();
  b.xhr(orderURL, { data: { order: { id, orderNumber: number, state: { hasCarArrivedAtDealer: "true" } } } });
  b.xhr(financeURL, { handoverInformation: { handoverDate: "2030-02-31" } });
  for (const value of [id, number, item.vin, "Bearer abc", "POMS: update", "https://example.invalid/"]) {
    b.xhr(windowURL, { currentCommunicatedDeliveryTime: value });
    assert.ok(Object.values(b.last()).every(value => value === "Unknown"));
  }
  b.checkOutput();
  b.expire();
  b.restored();
});

test("a delayed response cannot print after the watcher stops", async () => {
  const b = browser();
  let finish;
  const pending = new Promise(resolve => { finish = resolve; });
  await b.tab.fetch({ url: orderURL, ok: true, clone: () => ({ json: () => pending }) });
  b.expire();
  finish({ data: { order: item } });
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(b.tables.length, 0);
  b.restored();
});
