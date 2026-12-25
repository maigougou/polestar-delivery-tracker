"use strict";
const $ = id => document.getElementById(id);
const paths = {
  refresh: '<path d="M20 10a8 8 0 1 0-1.8 7.4M20 4v6h-6"/>',
  check: '<path d="m5 12 4.5 4.5L19 7"/>',
  dash: '<path d="M5 12h14"/>',
  close: '<path d="m6 6 12 12M18 6 6 18"/>',
  copy: '<rect x="8" y="8" width="12" height="13" rx="2"/><path d="M15 5V3H3v12h2"/>',
  cal: '<rect x="3" y="5" width="18" height="16" rx="2"/><path d="M7 3v4m10-4v4M3 10h18M7 15h4"/>',
  card: '<rect x="2" y="5" width="20" height="14" rx="2"/><path d="M2 10h20M6 15h3"/>',
  shield: '<path d="m12 2 9 4v5q-1 7-9 11-8-4-9-11V6Z"/><path d="m8 12 3 3 5-6"/>',
  car: '<path d="m3 11 3-7h12l3 7v8h-3v-2H6v2H3Zm0 0h18M7 14h1m8 0h1"/>',
  file: '<path d="M5 3h10l4 4v14H5Zm9 0v5h5M9 12h6m-6 4h4"/>',
  right: '<path d="m9 6 6 6-6 6"/>',
  arrow: '<path d="M3 12h18m-7-7 7 7-7 7"/>',
  eye: '<path d="M2 12Q12-3 22 12 12 27 2 12Z"/><circle cx="12" cy="12" r="3"/>',
  hide: '<path d="M3 3l18 18M2 12Q5 8 7 7m4-2q6 0 11 7l-4 5m-4 2Q7 19 2 12"/>',
  flag: '<path d="M5 21V4q3-2 7 0t7 0v10q-3 2-7 0t-7 0"/>',
  key: '<circle cx="8" cy="8" r="5"/><path d="m12 12 9 9m-5-5 3-3m-1 5 2-2"/>',
  hash: '<path d="M10 3 6 21M18 3l-4 18M4 9h17M3 15h17"/>',
};
const icon = key => '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">' + paths[key] + '</svg>';
const esc = value => String(value ?? "Not yet announced").replace(/[&<>"']/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
const empty = text => '<p class="empty">' + esc(text) + '</p>';
const line = (k,v) => '<div class="line"><dt>' + esc(k) + '</dt><dd>' + esc(v) + '</dd></div>';
const dateText = value => {
  if (value == null || !String(value).trim()) return "Not yet announced";
  if (!/^\d{4}-\d\d-\d\d$/.test(value)) return value;
  // Polestar estimates are calendar dates. Keep the day in every time zone.
  const day = new Date(value + "T00:00:00Z");
  return Number.isNaN(day.valueOf()) ? value : day.toLocaleDateString("en-GB", {
    timeZone:"UTC", day:"numeric", month:"long", year:"numeric"
  });
};
function moment(value, year=false) {
  if (!value) return "No record yet";
  const dt = new Date(value);
  return dt.toLocaleString("en-GB", {timeZone: data.zone, year: year ? "numeric" : undefined,
    month:"short", day:"numeric", hour:"2-digit", minute:"2-digit", hour12:false});
}
let demoSettings = null;
let data, visibleVin = false, timer, limit = 30, filter = "all", query = "";
let accountBusy = false, relogin = false, reloadId = 0;
let responseRequest = null;
const views = ["overview","changes","state","settings"];
const managed = () => Boolean(data && !data.demo && data.account);
const disconnected = () => managed() && !data.account.connected;
const stopped = () => managed() && !data.account.monitoring;
const canViewResponses = () => data?.responses_available === true && !data.demo &&
  !disconnected() && location.protocol !== "file:";
function view() {
  const selected = location.hash.slice(1);
  if (disconnected()) return selected==="settings" ? "settings" : "overview";
  if (managed() && selected==="account") return "account";
  if (selected==="data" && canViewResponses()) return "data";
  return views.includes(selected) ? selected : "overview";
}
function toast(text) {
  $("toast").textContent = text;
  clearTimeout(timer);
  timer = setTimeout(() => $("toast").textContent = "", 2400);
}
function dialog(title, body) {
  $("dialog-title").textContent = title;
  $("dialog-content").innerHTML = body;
  $("detail").showModal();
}
function health() {
  if (!data) return;
  dialog("Monitoring details", '<dl>' +
    line("Source", data.demo ? "Demo data" : "Saved Polestar order") +
    line("Last successful check", moment(data.last,true)) +
    line("Automatic checks", data.blocked ? "Sign in again" : stopped() ? "Monitoring paused" :
      data.setup ? "Not started" : data.next ? moment(data.next*1000) : "Hourly") +
    line("Telegram",data.telegram_ready===false ? "Not set up" : "Configured") +
    line("Daily summary", data.setup ? "Not started" : data.daily_enabled===false ? "Off" : data.daily + " · " + data.zone) +
    line("Change alerts",data.setup ? "Not started" : data.paused ? "Paused" : "On") + line("Queued messages",data.pending) +
    '</dl><p class="sub">' + (data.demo ? "This demo uses sample data and has no connection to a real account." :
      "Set up Telegram under Notifications, then send /status to your bot to check your order.") + '</p>');
}
function progress() {
  const flags = Object.fromEntries(data.flags.map(f => [f.key, f.value]));
  const milestones = [
    ["Ordered",data.confirmed,"file"],["Locked",flags.isLocked,"check"],
    ["VIN assigned",!!data.vin,"hash"],["At dealer",flags.hasCarArrivedAtDealer,"car"],
    ["Delivered",flags.hasCarDelivered,"flag"]
  ];
  const selected = milestones.map(item => Boolean(item[1])).lastIndexOf(true);
  return '<div class="progress" aria-label="Delivery milestones">' + milestones.map(([name,done,key],i) =>
    '<div class="step' + (done ? " done" : "") + (i===selected ? " current" : "") +
    '" aria-label="' + name + (done ? " confirmed" : " unconfirmed") + '"><i>' +
    icon(done ? "check" : key) + '</i>' + name + '</div>').join("") + '</div>';
}
function hero() {
  const label = data.accepted ? "Confirmed handover" : data.estimate ? "Estimated delivery" : "Earliest possible delivery";
  const date = data.accepted || data.estimate || data.earliest;
  const vin = !data.vin ? "Not provided" : visibleVin ? data.vin : "•••••••••••" + String(data.vin).slice(-6);
  return '<section class="panel hero"><div class="vehicle"><div class="details">' +
    '<h1>Your Polestar</h1><div class="number">Order ' + esc(data.number) +
    '<button id="copy" aria-label="Copy order number" title="Copy order number">' + icon("copy") + '</button></div>' +
    '<p class="date-label">' + icon("cal") + label + '</p><div class="date">' +
    esc(data.accepted ? data.accepted.split(" to ")[0].split(" (")[0] : dateText(date)) + '</div>' +
    '<div class="vin">VIN <span>' + esc(vin) + '</span>' + (data.vin ?
      '<button id="vin" aria-label="' + (visibleVin?"Hide":"Show") + ' full VIN">' + icon(visibleVin?"hide":"eye") + '</button>' : "") +
    '</div>' + (managed() ? '<div class="check-order">' + (data.blocked ?
      '<a class="account-btn primary" href="#account">Sign in again' + icon("arrow") + '</a>' : checkButton()) +
      (stopped() && !data.blocked ? '<a class="link" href="#account">Monitoring paused' + icon("right") + '</a>' : '') +
      '</div>' : '') + '</div><img src="/car.png" alt="Polestar 4 illustration"><span class="model-note">Polestar 4 shown</span></div>' + progress() + '</section>';
}
function displayValue(c,value) {
  if (!visibleVin && /(?:vehicleIdentificationNumber|vin)$/i.test(c.path) && value && value.length>6) {
    return "•••••••••••" + value.slice(-6);
  }
  return value;
}
function delta(c) {
  return c.before === null ? "Field updated. See your private chat for details." :
    '<span class="delta">' + esc(displayValue(c,c.before)) + icon("arrow") + '<span>' + esc(displayValue(c,c.after)) + '</span></span>';
}
function change(c,index,verbose=false) {
  const key = /date|time/i.test(c.path) ? "cal" : /vehicle|vin/i.test(c.path) ? "car" : "file";
  return '<button data-event="' + index + '" class="row"><span class="icon">' + icon(key) +
    '</span><div><strong>' + esc(c.name) + '</strong><p>' + delta(c) + '</p>' +
    (verbose ? '<p>' + esc(c.path) + '</p>' : '') + '</div><time>' + esc(moment(c.time)) + '</time>' + icon("right") + '</button>';
}
function todo(item) {
  const parts = /^(.*?) \((.*?) deadline (.*)\)$/.exec(item);
  return '<div class="todo">' + icon(parts?.[2]==="Payment" ? "card" : parts?.[2]==="Insurance" ? "shield" : "file") +
    '<div><strong>' + esc(parts ? parts[1] : item) + '</strong>' +
    (parts ? '<p>Due ' + esc(dateText(parts[3])) + '</p>' : "") + '</div></div>';
}
function overview() {
  const arrived = data.flags.find(flag => flag.key === "hasCarArrivedAtDealer")?.value;
  return hero() + '<div class="grid"><section class="panel"><div class="title"><h2>Recent changes</h2>' +
    '<a class="link" href="#changes">View all' + icon("right") + '</a></div><div>' +
    (data.changes.slice(0,3).map((c,i) => change(c,i)).join("") || empty("No changes yet")) +
    '</div></section><section class="panel"><div class="title"><h2>Tasks <span class="count">' +
    data.todos.length + '</span></h2><button id="deadlines" class="link">Deadlines' + icon("right") +
    '</button></div>' + (data.todos.map(todo).join("") || empty("No pending tasks")) + '</section></div>' +
    '<section class="panel info"><div class="title"><h2>Delivery details</h2>' +
    (canViewResponses() ? '<a class="link" href="#data">API data' + icon("right") + '</a>' : '') + '</div><dl>' +
    line("Estimated delivery",dateText(data.estimate)) +
    line("Dealer arrival", arrived === true ? "At dealer" : arrived === false ? "Not at dealer" : "Unknown") +
    line("Dealer",data.dealer) + line("Earliest possible delivery",dateText(data.earliest)) +
    line("Confirmed handover",data.accepted || "Not yet confirmed") +
    (data.slots.map(slot => line("Suggested handover",slot)).join("") || line("Suggested handover","No times suggested")) + '</dl></section>';
}
function results() {
  const state = view()==="state";
  const items = (state ? data.flags : data.changes).map((c,i)=>[c,i]).filter(([c]) =>
    (filter==="all" || (state ? String(c.value) : String(c.important))===filter) &&
    (c.name+" "+(c.path||c.key)).toLowerCase().includes(query.toLowerCase()));
  $("results").innerHTML = (items.slice(0,limit).map(([c,i]) =>
    state ? '<div class="flag"><span class="icon ' + (c.value ? "yes" : "") + '">' +
      icon(c.value?"check":"dash") + '</span><div>' + esc(c.name) + '<p class="sub">' + esc(c.key) +
      '</p></div><span>' + (c.value===null ? "Unknown" : c.value ? "Yes" : "No") + '</span></div>' : change(c,i,true)
    ).join("") || empty("No matching records")) +
    (items.length > limit ? '<button class="more" id="more">Show more</button>' : "");
}
function listPage() {
  const state = view()==="state";
  $("page").innerHTML = '<div class="section-head"><div><h1>' + (state ? "Order status" : "Change history") +
    '</h1><p class="sub">' + (state ? data.flags.length + (data.flags.length===1 ? " field" : " fields") + " in the latest snapshot" :
      data.changes.length + (data.changes.length===1 ? " change" : " changes") + " in the last 90 days") + '</p></div><div class="actions">' +
    '<input id="search" type="search" placeholder="Search by name or key" aria-label="Search fields">' +
    '<select id="filter" aria-label="Filter records"><option value="all">All</option><option value="true">' +
    (state?"Yes":"Important") + '</option><option value="false">' + (state?"No":"Other") +
    '</option></select></div></div><div id="results" class="panel"></div>';
  $("search").value = query;
  $("filter").value = filter;
  $("search").oninput = e => { query=e.target.value.trim(); limit=30; results(); };
  $("filter").onchange = e => { filter=e.target.value; limit=30; results(); };
  results();
}
function clearResponses() {
  responseRequest?.abort();
  responseRequest = null;
  $("responses-page")?.remove();
}
function render() {
  if (!data) return;
  const login = disconnected();
  if (view()!=="data") clearResponses();
  for (const a of document.querySelectorAll("nav a")) {
    if (a.hash==="#" + view()) a.setAttribute("aria-current","page");
    else a.removeAttribute("aria-current");
    a.hidden = a.hash==="#account" ? (!managed() || login) :
      a.hash==="#data" ? !canViewResponses() :
      (login && !["#overview","#settings"].includes(a.hash));
  }
  $("overview-link").textContent = login ? "Sign in" : "Overview";
  $("demo").hidden = !data.demo;
  $("nas-mode").hidden = !login;
  $("health").hidden = login;
  $("reload").hidden = managed() || view()==="data";
  $("updated-bar").hidden = login;
  const issue = data.blocked ? "Sign in again" : stopped() ? "Monitoring paused" :
    data.setup ? "Setup" : data.errors.length ? "Check failed" : data.telegram_ready===false ? "Set up Telegram" :
    data.stale ? "Update overdue" : !data.last ? "Awaiting first check" : "";
  $("health").classList.toggle("issue", !!issue);
  $("health").textContent = issue || (data.paused ? "Alerts paused" : "Monitoring active");
  $("updated").textContent = (data.last ? "Last updated " + moment(data.last,true) : "No successful check yet") + " · " + data.zone;
  $("timing").textContent = (stopped() ? "Automatic checks paused" : "Hourly checks") + " · " +
    (data.telegram_ready===false ? "Set up Telegram" :
    data.daily_enabled===false ? "Daily summary off" : "Daily summary at " + data.daily);
  $("alert").textContent = data.errors.join(" ") || (data.blocked ? "Automatic sign-in is paused. Check your configuration." :
    !stopped() && data.stale ? "Showing the last successful check. The order may have changed since then." : "");
  if (managed() && data.blocked) {
    $("alert").innerHTML = 'Polestar needs you to verify your account. <a href="#account">Sign in again</a>';
  } else if (data.setup && !managed()) {
    $("timing").textContent = "Setup mode · Automatic checks and notifications have not started";
    $("alert").textContent = "Connect Telegram under Notifications and finish configuring your account on the server before starting monitoring.";
  }
  $("alert").hidden = login || !$("alert").textContent;
  if (view()==="settings") {
    if (!$("push-form") && !$("settings-load")) loadSettings();
  }
  else if (login || view()==="account") accountPage();
  else if (view()==="data") {
    if (!$("responses-page")) loadResponses();
  }
  else if (view()==="overview") $("page").innerHTML = overview();
  else listPage();
  if (managed()) setAccountBusy(accountBusy);
}
async function reload(manual=false, force=false) {
  const id = ++reloadId;
  $("reload").disabled = true;
  try {
    const response = await fetch("/api/order", {cache:"no-store"});
    if (!response.ok) throw Error();
    const fresh = await response.json();
    if (manual || force || !$("alert").hidden || JSON.stringify(data)!==JSON.stringify(fresh)) {
      if (id !== reloadId) return;
      data = fresh;
      if (data.demo && demoSettings) applyStatus(demoSettings);
      render();
    }
    if (manual) toast("Saved snapshot refreshed");
    return true;
  } catch {
    if (id !== reloadId) return;
    $("alert").textContent = "Could not load the order snapshot. Check the service and refresh.";
    $("alert").hidden = false;
    $("health").textContent = "Connection failed";
    $("health").classList.add("issue");
  } finally {
    $("reload").disabled = false;
  }
}
$("reload").innerHTML = icon("refresh");
$("reload").onclick = () => reload(true);
$("close").innerHTML = icon("close");
$("close").onclick = () => $("detail").close();
$("detail").onclick = e => { if (e.target === $("detail") && !e.target.matches(":hover")) $("detail").close(); };
$("health").onclick = health;
$("page").onclick = async e => {
  const button = e.target.closest("button");
  if (!button) return;
  if (managed() && button.dataset.account) return accountClick(button.dataset.account);
  if (button.id==="vin") { visibleVin=!visibleVin; render(); }
  if (button.id==="more") { limit+=30; results(); }
  if (button.id==="deadlines") dialog("Deadlines","<dl>" +
    Object.entries(data.limits).map(([k,v]) => line(k,dateText(v))).join("") + "</dl>");
  if (button.id==="copy") {
    try { await navigator.clipboard.writeText(data.number); toast("Order number copied"); }
    catch { dialog("Copy order number",'<input readonly aria-label="Order number" value="' + esc(data.number) + '">');
      $("dialog-content").querySelector("input").select(); }
  }
  if (button.dataset.event) {
    const c=data.changes[Number(button.dataset.event)];
    dialog(c.name,'<dl>' + line("Changed at",moment(c.time,true)) + line("Category", c.important ? "Important":"Other") +
      line("Field path",c.path) + (c.before === null ? line("Details","See your private chat") :
      line("Before",displayValue(c,c.before))+line("After",displayValue(c,c.after))) + '</dl>');
  }
};
window.onhashchange = () => {
  limit=30; query=""; filter="all"; relogin=false;
  if (!accountBusy) $("account-message").hidden=true;
  render();
  window.scrollTo(0,0);
};
window.addEventListener("pagehide", () => { ++reloadId; clearResponses(); });
window.addEventListener("pageshow", event => { if (event.persisted) reload(false,true); });
reload();
setInterval(() => { if (!document.hidden && !accountBusy && !document.querySelector("input:focus")) reload(); },60000);

// Settings are ephemeral in both previews. No token is read back, even after saving.
function applyStatus(settings) {
  data.telegram_ready = Boolean(settings.token_set && settings.chat);
  data.paused = !settings.changes;
  data.daily_enabled = settings.daily_enabled;
  data.daily = settings.daily;
}

async function settingsRequest(path="", body) {
  if (data.demo) {
    if (!demoSettings) {
      demoSettings = {editable:true, time_editable:true, token_set:true, chat:"12345",
        changes:!data.paused, daily_enabled:true, daily:data.daily, zone:data.zone, revision:"demo"};
    }
    if (path==="/test") return {message:"Test complete. The demo did not send a Telegram message."};
    if (path==="/pair") return {id:"demo", code:"polestar-demo"};
    if (path==="/pair/check") return {chat:"12345"};
    if (body) {
      const {chat, changes, daily_enabled, daily} = body;
      demoSettings = {...demoSettings, chat, changes, daily_enabled, daily};
    }
    return demoSettings;
  }
  return liveRequest("/api/settings" + path, body);
}

// BEGIN LIVE SETTINGS
const responseLabels = {
  id:"ID", orderNumber:"Order number", orderType:"Order type", orderConfirmedAt:"Order confirmed at",
  countryCode:"Country code", languageCode:"Language code", currency:"Currency", market:"Market", salesChannel:"Sales channel",
  ownerType:"Owner type", consumerType:"Customer type", name:"Name", firstName:"First name", lastName:"Last name",
  phoneNumber:"Phone number", email:"Email", addressLine:"Address", city:"City", zipCode:"Postal code",
  modelYear:"Model year", modelCode:"Model code", manufacturingMonth:"Production month",
  vehicleIdentificationNumber:"Vehicle identification number (VIN)", registrationNumber:"Registration number", registrationDate:"Registration date",
  hasCarArrivedAtDealer:"Arrived at dealer", hasCarDelivered:"Delivered", hasAcceptedHandover:"Handover confirmed",
  handoverDate:"Estimated delivery", initialDateText:"Initial delivery estimate", deliveryStage:"Delivery stage",
  currentCommunicatedDeliveryTime:"Delivery window", isDelivered:"Delivered", handoverCompletedAt:"Handover completed at",
  customerEarliestPossibleHandoverDate:"Earliest possible delivery", latestDateToLockOrder:"Order lock deadline",
  vehicleDepartedToFinalDeliveryPoint:"En route to delivery location", registrationDeadline:"Registration deadline",
  insuranceDeadline:"Insurance deadline", handoverSuggestedAt:"Handover proposed at", method:"Handover method",
  startTime:"Handover start", endTime:"Handover end", timeZone:"Handover time zone",
  suggestedHandoverTimes:"Suggested handover times", start:"Suggested start", end:"Suggested end", timezone:"Time zone",
  totalCashPrice:"Total cash price", totalCashPriceExclVat:"Cash price excluding VAT", financingType:"Payment method",
  productType:"Product type", monthlyCost:"Monthly cost", financingOption:"Financing option", financingStatus:"Financing status",
  paymentDueDate:"Payment deadline", dueDate:"Due date", salesContractDeadline:"Contract deadline",
  status:"Status", amount:"Amount", amountReserved:"Amount reserved", amountPaid:"Amount paid",
  finalPaymentAmount:"Final payment", cashAmountPaid:"Cash paid", creditAmountPaid:"Amount paid on credit",
  bank:"Bank", accountNumber:"Account number", accountType:"Account type", customerName:"Customer name",
  deliveryPrice:"Delivery fee", vat:"VAT", discountPrice:"Discount", priceId:"Price ID",
  fileName:"File name", documentId:"Document ID", documentType:"Document type", url:"URL"
};

function responseNode(tag, text, className="") {
  const node = document.createElement(tag);
  node.className = className;
  node.textContent = text;
  return node;
}

function responseSummary(sources) {
  function source(key) {
    const payload = sources.find(s => s.key===key)?.data;
    return payload?.data ?? payload ?? {};
  }
  const text = value => typeof value==="string" ? value.trim() : "";
  const order = source("order").order ?? source("order");
  const finance = source("finance"), delivery = source("delivery");
  const handover = finance.handoverInformation || {};
  const date = text(handover.handoverDate);
  const label = text(handover.initialDateText);
  const initial = /^POMS:/i.test(label) ? "" : label;
  const arrived = order.state?.hasCarArrivedAtDealer;
  const currency = text(finance.marketSettings?.currency) || text(order.currency);
  function money(value) {
    if (typeof value!=="number" && !text(value)) return "";
    const amount = Number(value);
    if (!Number.isFinite(amount)) return String(value);
    return (currency ? currency + " " : "") + amount.toLocaleString("en-GB",{minimumFractionDigits:2});
  }
  const method = text(finance.financingType) || text(finance.productType) || text(order.financingOption);
  const methodLabel = new Map([["cash","Cash"],["lease","Lease"],["loan","Loan"],["finance","Finance"]]).get(method.toLowerCase());
  const summary = $("responses-summary");
  function item(name, value, note) {
    const cell = document.createElement("div");
    cell.append(responseNode("dt", name), responseNode("dd", value || "Not yet announced"));
    if (note) cell.append(responseNode("dd", note, "sub"));
    summary.append(cell);
  }
  // Estimate timestamps represent a calendar day. Bookings are separate.
  item("Estimated delivery", date ? dateText(date.replace(/^(\d{4}-\d\d-\d\d)T.+$/, "$1")) : initial,
    date && initial ? "Initial estimate " + initial : "");
  item("Dealer arrival", arrived === true ? "At dealer" : arrived === false ? "Not at dealer" : "Unknown", text(order.dealerInformation?.name));
  item("Delivery window", text(delivery.currentCommunicatedDeliveryTime), text(delivery.deliveryStage));
  const beforeTax = money(finance.totalCashPriceExclVat);
  item("Total cash price", money(finance.totalCashPrice), beforeTax && "Excl. VAT " + beforeTax);
  const monthly = methodLabel==="Cash" ? "" : money(finance.monthlyCost);
  item("Payment method", methodLabel || method, monthly ? monthly + " per month" : "");
  summary.hidden = false;
}

// Keep a path for every leaf, including empty strings and empty containers.
function responseFields(payload) {
  const rows = [];
  const labels = new Map(Object.entries(responseLabels));
  for (const flag of data.flags) labels.set(flag.key, flag.name);
  function visit(value, path, key) {
    const children = value !== null && typeof value==="object" ? Object.entries(value) : [];
    if (children.length) {
      for (const [child, item] of children) {
        if (Array.isArray(value)) visit(item, path + "[" + child + "]", key);
        else {
          const next = /^[a-zA-Z_$][\w$]*$/.test(child) ? (path ? path + "." : "") + child :
            path + "[" + JSON.stringify(child) + "]";
          visit(item, next, child);
        }
      }
      return;
    }
    const label = labels.get(key) || key || "Response";
    let text = String(value), type = "";
    if (value===null) text = "No value · null";
    else if (value===true) text = "Yes · true";
    else if (value===false) text = "No · false";
    else if (Array.isArray(value)) text = "Empty array · []";
    else if (typeof value==="object") text = "Empty object · {}";
    else if (typeof value==="string" && !value.trim()) text = (value ? "Whitespace · " : "Empty string · ") + JSON.stringify(value);
    else type = "literal";
    rows.push({path:path || "$", label, text, type, search:(label+" "+path+" "+text).toLowerCase()});
  }
  visit(payload, "", "");
  return rows;
}

function showResponses(sources, selected) {
  let current, rows, raw = false;
  const search = $("response-search"), values = $("response-values"), json = $("response-raw");
  const buttons = $("responses-sources");
  function results() {
    const term = search.value.trim().toLowerCase();
    const matches = term ? rows.filter(row => row.search.includes(term)) : rows;
    $("response-count").textContent = (term ? matches.length + " of " : "") + rows.length + (rows.length===1 ? " field" : " fields");
    const list = document.createDocumentFragment();
    for (const row of matches) {
      const entry = responseNode("div", "", "response-entry");
      const name = responseNode("dt", row.label);
      name.append(responseNode("code", row.path));
      entry.append(name, responseNode("dd", row.text, row.type));
      list.append(entry);
    }
    values.replaceChildren(list);
  }
  function display(asJson) {
    raw = asJson;
    const missing = current.data == null;
    $("response-fields").setAttribute("aria-pressed", String(!raw));
    $("response-json").setAttribute("aria-pressed", String(raw));
    $("response-fields").disabled = $("response-json").disabled = missing;
    search.hidden = values.hidden = $("response-count").hidden = raw || missing;
    json.hidden = !raw || missing;
    values.replaceChildren();
    json.textContent = json.hidden ? "" : JSON.stringify(current.data, null, 2);
    if (!values.hidden) results();
  }
  function select(source) {
    current = source;
    rows = source.data == null ? [] : responseFields(source.data);
    search.value = "";
    for (const button of buttons.children) button.setAttribute("aria-pressed", String(button.dataset.source===source.key));
    const endpoint = source.key==="order" ? "POST order2delivery/ · " : "GET ";
    $("response-name").textContent = endpoint + source.operation;
    $("response-time").textContent = source.time ? "Updated " + moment(source.time,true) + " · " + data.zone : "Update time unavailable";
    $("response-error").textContent = source.error || (source.data == null ? "No response has been saved for this source." : "");
    $("response-error").hidden = !$("response-error").textContent;
    display(raw);
  }
  const failed = sources.filter(s => s.error || s.data == null).map(s => s.name);
  if (failed.length) {
    $("responses-warning").textContent = "Could not update " + failed.join(", ") + ". The summary may be out of date. Check the update time for each source.";
    $("responses-warning").hidden = false;
  }
  responseSummary(sources);
  for (const source of sources) {
    const button = responseNode("button", source.name);
    button.type = "button";
    button.dataset.source = source.key;
    button.onclick = () => select(source);
    buttons.append(button);
  }
  search.oninput = results;
  $("response-fields").onclick = () => display(false);
  $("response-json").onclick = () => display(true);
  select(sources.find(source => source.key===selected) || sources[0]);
  $("responses-panel").hidden = false;
  $("responses-status").hidden = true;
}

async function loadResponses() {
  if (view()!=="data") return;
  const selected = document.querySelector('#responses-sources [aria-pressed="true"]')?.dataset.source;
  clearResponses();
  $("page").replaceChildren($("responses-template").content.cloneNode(true));
  const refresh = $("responses-refresh");
  refresh.insertAdjacentHTML("afterbegin", icon("refresh"));
  refresh.onclick = loadResponses;
  refresh.disabled = true;
  const controller = new AbortController();
  responseRequest = controller;
  try {
    const response = await fetch("/api/responses", {
      cache:"no-store", mode:"same-origin", redirect:"error", signal:controller.signal
    });
    if (!response.ok) throw Error();
    const {sources} = await response.json();
    if (controller.signal.aborted || view()!=="data") return;
    if (!Array.isArray(sources) || !sources.length) throw Error();
    showResponses(sources, selected);
  } catch {
    if (controller.signal.aborted || view()!=="data") return;
    $("responses-status").textContent = "Could not load API data. Make sure you are signed in, then refresh.";
  } finally {
    refresh.disabled = false;
    if (responseRequest===controller) responseRequest = null;
  }
}

async function liveRequest(path, body) {
  if (data.demo || location.protocol==="file:") throw new Error("Demo mode cannot connect to live services.");
  if (body && managed() && !secureAccess()) throw new Error("Use the HTTPS address of your server to manage your account.");
  const options = {cache:"no-store", mode:"same-origin", redirect:"error"};
  if (body) Object.assign(options, {method:"POST", body:JSON.stringify(body),
    headers:{"X-Polestar-Settings":"1", "Content-Type":"application/json"}});
  const result = await fetch(path, options).catch(() => null);
  if (!result) throw new Error("Could not reach the server. Check your connection and try again.");
  const payload = await result.json().catch(() => null);
  if (!result.ok || !payload) throw new Error(payload?.error || "Request failed. Make sure you are signed in to the dashboard.");
  return payload;
}

function secureAccess() {
  return location.protocol==="https:" || (location.protocol==="http:" &&
    ["localhost","127.0.0.1","[::1]"].includes(location.hostname));
}

function checkButton() {
  return '<button class="account-btn primary" data-account="check">' + icon("refresh") + 'Check now</button>';
}

function accountPage() {
  const login = disconnected() || relogin;
  if ($("login-form") && login && $("login-form").dataset.mode===String(data.account.connected)) return;
  const secure = secureAccess();
  const model = '<aside class="account-car"><img src="/car.png" alt="Polestar 4 illustration"><span class="model-note">Polestar 4 shown</span></aside>';
  const order = '<div class="order-ref">Order ' + esc(data.number) + '</div>';
  const preferences = '<a class="account-settings" href="#settings">Telegram notifications' + icon("arrow") + '</a>';
  const hint = '<p class="login-hint">' + icon("shield") +
    '<span>Your server signs in to Polestar and verifies the order. It then saves your email and password in plain text in a private file for automatic sign-in. Signing out removes the password and session tokens.</span></p>';
  let body;
  if (!secure) {
    body = '<h1>Use HTTPS to sign in</h1><p class="account-detail">Open the dashboard using the HTTPS address of your server to sign in or manage your Polestar account.</p>';
  } else if (login) {
    const again = relogin || data.blocked;
    body = '<h1>' + (again ? 'Sign in to Polestar again' : 'Sign in to Polestar') + '</h1>' + order +
      (data.blocked ? '<p class="login-warning">Sign-in is paused. Complete any verification steps or accept updated terms on the Polestar website first.</p>' : '') +
      '<form id="login-form" method="post" autocomplete="off" data-mode="' + data.account.connected + '">' +
        '<label for="account-email">Polestar ID email</label>' +
        '<input type="email" id="account-email" placeholder="name@example.com" autocapitalize="none" autocomplete="off" spellcheck="false" required>' +
        '<label for="account-password">Polestar ID password</label>' +
        '<input type="password" id="account-password" placeholder="Enter your Polestar password" autocomplete="off" required>' +
        '<p id="login-message" role="status" hidden></p>' +
        '<button class="account-btn primary" type="submit" id="login-submit">' +
          (again ? "Sign in and resume monitoring" : "Sign in and start monitoring") + icon("arrow") + '</button>' +
      '</form>' + hint +
      (relogin ? '<button class="link" data-account="cancel">Back to account</button>' : preferences);
  } else {
    body = '<h1>Account</h1>' + order +
      '<dl class="account-summary">' +
        line("Polestar ID", data.blocked ? "Sign in again" : "Signed in") +
        line("Automatic checks", data.blocked ? "Waiting for sign-in" : stopped() ? "Monitoring paused" : "Checking hourly") +
        line("Last successful check", moment(data.last,true)) +
      '</dl>' +
      '<div class="account-buttons">' +
        (data.blocked ? '' : checkButton() +
          (stopped() ? '<button class="account-btn" data-account="resume">Resume monitoring</button>' :
            '<button class="account-btn" data-account="pause">Pause monitoring</button>')) +
        '<button class="account-btn' + (data.blocked ? ' primary' : '') + '" data-account="relogin">Sign in again</button>' +
        '<button class="account-btn danger" data-account="logout">Sign out</button>' +
      '</div><p class="sub">Pausing monitoring stops automatic order checks. Telegram commands and daily summaries stay active.</p>' + preferences;
  }
  $("page").innerHTML = '<section class="panel account-panel"><div class="account-body">' + body + '</div>' + model + '</section>';
  const form = $("login-form");
  if (form) {
    form.onsubmit = event => {
      event.preventDefault();
      if (accountBusy || !secureAccess()) return;
      const input = $("account-password");
      const submitting = accountAction("login", {email:$("account-email").value.trim(), password:input.value});
      input.value = "";
      return submitting;
    };
  }
}

function accountClick(action) {
  if (accountBusy) return;
  if (action==="cancel" || action==="relogin") {
    relogin = action==="relogin";
    $("account-message").hidden = true;
    accountPage();
    if (relogin) $("account-email")?.focus();
  } else if (action==="logout") {
    dialog("Sign out of Polestar?", '<p class="account-detail">Your server will delete the saved Polestar password and session tokens. Background tasks will stop until you sign in again. Saved snapshots and Telegram settings will be kept.</p>' +
      '<div class="logout-actions"><button class="account-btn" id="cancel-logout">Cancel</button>' +
      '<button class="account-btn primary" id="confirm-logout">Sign out</button></div>');
    $("cancel-logout").onclick = () => $("detail").close();
    $("confirm-logout").onclick = () => {
      $("detail").close();
      accountAction("logout");
    };
  } else if (["check", "pause", "resume"].includes(action)) {
    return accountAction(action);
  }
}

function setAccountBusy(busy) {
  accountBusy = busy;
  for (const el of document.querySelectorAll("[data-account], #login-form button, #login-form input")) {
    el.disabled = busy;
  }
}

async function accountAction(action, body={}) {
  if (!managed() || accountBusy || !secureAccess()) return;
  const message = $("login-message") || $("account-message");
  message.hidden = false;
  message.classList.remove("error");
  message.textContent = action==="login" ? "Signing in and checking your order…" : action==="check" ? "Checking your order with Polestar…" : "Updating account…";
  ++reloadId;
  setAccountBusy(true);
  try {
    const reply = await liveRequest("/api/account/" + action, body);
    message.hidden = true;
    if (action==="login" || action==="logout") {
      relogin = visibleVin = false;
      clearResponses();
      data.responses_available = false;
      history.replaceState(null,"","#overview");
      window.scrollTo(0,0);
    }
    if (await reload(false,true)) toast(reply.message || "Account updated");
  } catch (error) {
    message.classList.add("error");
    message.textContent = error.message;
    if (!message.isConnected) toast("Action failed. Try again under Account.");
    await reload(false,true);
  } finally {
    setAccountBusy(false);
  }
}
// END LIVE SETTINGS

async function loadSettings() {
  const loading = document.createElement("div");
  loading.id = "settings-load";
  loading.className = "empty panel";
  loading.textContent = "Loading notification settings…";
  $("page").replaceChildren(loading);
  try {
    const settings = await settingsRequest();
    if (loading.isConnected) settingsPage(settings);
  } catch (error) {
    if (!loading.isConnected) return;
    loading.innerHTML = esc(error.message) + '<button class="settings-retry">Retry</button>';
    loading.querySelector("button").onclick = loadSettings;
  }
}

function settingsPage(saved, confirmation="") {
  $("page").replaceChildren($("settings-template").content.cloneNode(true));
  const form = $("push-form");
  const prefs = $("prefs"), token = $("tg-token"), chat = $("tg-chat");
  const daily = $("daily-on"), time = $("daily-time"), changes = $("changes-on");
  const pair = $("pair"), test = $("test-push"), save = $("save-settings");
  const tgResult = $("tg-result"), saveResult = $("save-result");
  const ready = saved.token_set && saved.chat;
  const demo = data.demo;
  if (managed() && !secureAccess()) {
    saved = {...saved, editable:false, reason:"Open the dashboard using the HTTPS address of your server to set up Telegram."};
  }
  const notice = demo ? "Demo mode · Keep real credentials out of this form. Pairing and test messages are simulated. Reload the page to reset your changes." :
    saved.reason || (location.protocol==="http:" && !window.isSecureContext ?
      "This HTTP connection sends your token without encryption. Only use it on a trusted private network." : "");
  if (notice) {
    $("settings-notice").hidden = false;
    $("settings-notice").textContent = notice;
  }
  $("tg-state").textContent = ready ? "Configured" : "Not set up";
  $("tg-state").classList.toggle("configured", Boolean(ready));
  prefs.disabled = !saved.editable;
  token.placeholder = demo ? "Demo token configured" : saved.token_set ? "Leave blank to keep the saved token" : "Paste your token from @BotFather";
  token.disabled = demo;
  token.required = !saved.token_set;
  $("token-hint").textContent = saved.token_set ?
    "Pair again if you change bots. Changing the bot or chat clears all queued messages." :
    "Send /newbot to @BotFather in Telegram to create a bot and get its token.";
  chat.required = true;
  chat.value = saved.chat;
  daily.checked = saved.daily_enabled;
  changes.checked = saved.changes;
  time.value = saved.daily;
  $("timezone").textContent = saved.zone;
  $("time-hint").hidden = saved.time_editable;
  time.disabled = !saved.time_editable || !daily.checked;
  saveResult.textContent = confirmation;
  let pairing = false, pairRequest = 0;

  function result(element, text, error=false) {
    element.textContent = text;
    element.classList.toggle("error",error);
  }
  function validate(target=true) {
    if (!saved.token_set && !token.value.trim()) {
      result(tgResult,"Enter your bot token first.",true);
      token.focus();
      return false;
    }
    if (target && !/^-?[1-9]\d*$/.test(chat.value.trim())) {
      result(tgResult,"Enter a numeric chat ID or select Pair private chat.",true);
      chat.focus();
      return false;
    }
    return true;
  }
  form.oninput = event => {
    if (event.target===token || event.target===chat) result(tgResult,"");
    result(saveResult,"");
    time.disabled = !saved.time_editable || !daily.checked;
  };
  $("reset-settings").onclick = loadSettings;

  function pairMode(active) {
    pairing = active;
    token.disabled = active || demo;
    chat.disabled = test.disabled = save.disabled = active;
    pair.textContent = active ? "Cancel pairing" : "Pair private chat";
    $("pairing").hidden = !active;
  }

  $("copy-code").onclick = async () => {
    const code = $("pair-code");
    try {
      await navigator.clipboard.writeText(code.textContent);
      toast("Pairing code copied");
    } catch {
      const range = document.createRange();
      range.selectNodeContents(code);
      window.getSelection().removeAllRanges();
      window.getSelection().addRange(range);
      toast("Pairing code selected. Copy it manually.");
    }
  };

  pair.onclick = async () => {
    const attempt = ++pairRequest;
    if (pairing) {
      pairMode(false);
      result(tgResult,"Pairing cancelled.");
      return;
    }
    if (!validate(false)) return;
    result(tgResult,"Generating a pairing code…");
    result(saveResult,"");
    prefs.disabled = true;
    try {
      const {id, code} = await settingsRequest("/pair", {token:token.value.trim()});
      if (!form.isConnected) return;
      prefs.disabled = false;
      result(tgResult,"");
      $("pair-instructions").textContent = demo ? "Simulating pairing. You can skip sending the code." :
        "Send this code to your bot in a private chat within two minutes. Your chat ID will appear here automatically.";
      $("pair-code").textContent = code;
      pairMode(true);
      const until = Date.now() + 120000;
      while (Date.now() < until) {
        await new Promise(resolve => setTimeout(resolve, 2500));
        if (!form.isConnected || attempt !== pairRequest) return;
        const match = await settingsRequest("/pair/check", {id});
        if (!form.isConnected || attempt !== pairRequest) return;
        if (match.chat) {
          chat.value = match.chat;
          result(tgResult,(demo ? "Demo pairing complete." : "Private chat found.") + " Send a test message, then save your settings.");
          pairMode(false);
          return;
        }
      }
      throw new Error("This code has expired. Start pairing again.");
    } catch (error) {
      if (!form.isConnected || attempt !== pairRequest) return;
      prefs.disabled = false;
      pairMode(false);
      result(tgResult,error.message,true);
    }
  };

  test.onclick = async () => {
    if (!validate()) return;
    prefs.disabled = true;
    result(tgResult,demo ? "Simulating a test message…" : "Sending a test message to this chat…");
    try {
      const reply = await settingsRequest("/test", {token:token.value.trim(),chat:chat.value.trim()});
      result(tgResult,reply.message);
    } catch (error) {
      result(tgResult,error.message,true);
    } finally {
      prefs.disabled = false;
    }
  };

  form.onsubmit = async event => {
    event.preventDefault();
    if (prefs.disabled || pairing || !validate()) return;
    prefs.disabled = true;
    result(saveResult,"Saving…");
    try {
      const updated = await settingsRequest("", {token:token.value.trim(), chat:chat.value.trim(),
        changes:changes.checked, daily_enabled:daily.checked, daily:time.value, revision:saved.revision});
      applyStatus(updated);
      if (form.isConnected) settingsPage(updated, demo ? "Demo settings saved until you reload." : "Notification settings saved.");
      render();
    } catch (error) {
      prefs.disabled = false;
      result(saveResult,error.message,true);
    }
  };
}
