// Pantry Rescue website.
// Every read and write goes through the MCP tools at /mcp (this page is an
// MCP client). Changes made from VS Code / Copilot show up here because the
// page refreshes get_pantry every few seconds.

import { McpClient } from "/mcp-client.js";

const MCP_URL = new URL("/mcp", window.location.origin).href;
const KEY_STORAGE = "pantry-rescue-api-key"; // sessionStorage: cleared when the tab closes
const REFRESH_MS = 10000;
const SAFE_LINK = /^https:\/\/(www\.themealdb\.com|www\.youtube\.com)\//;

const $ = (id) => document.getElementById(id);

const state = {
  client: null,
  role: null,
  view: null, // last pantry view returned by a tool
  recipes: null,
  filter: "all",
  search: "",
  busy: new Set(), // item ids with a call in flight
  writeVersion: 0, // bumps on every write so stale refreshes are ignored
  online: false,
};

// ------------------------------------------------------------
// Sign in / out
// ------------------------------------------------------------

async function signIn(key) {
  const response = await fetch("/api/whoami", { headers: { Authorization: `Bearer ${key}` } });
  if (response.status === 401) {
    const body = await response.json().catch(() => ({}));
    throw new Error(body.message || "That API key is not valid.");
  }
  if (!response.ok) throw new Error(`Server error (HTTP ${response.status}).`);
  state.role = (await response.json()).role;

  state.client = new McpClient(MCP_URL, { apiKey: key, onTraffic: logActivity });
  await state.client.connect();
  sessionStorage.setItem(KEY_STORAGE, key);

  showApp();
  showServerInfo();
  const [tools, resources] = await Promise.all([state.client.listTools(), state.client.listResources()]);
  renderTools(tools);
  renderResources(resources);
  await refresh();
}

function signOut(message) {
  if (state.client) state.client.close();
  state.client = null;
  state.role = null;
  state.view = null;
  state.recipes = null;
  state.online = false;
  sessionStorage.removeItem(KEY_STORAGE);
  $("app").hidden = true;
  $("login").hidden = false;
  $("api-key").value = "";
  $("login-error").hidden = !message;
  $("login-error").textContent = message || "";
  $("m-activity").replaceChildren(el("li", "muted", "No calls yet."));
  $("recipes").replaceChildren(emptyRecipes());
  $("api-key").focus();
}

function showApp() {
  $("login").hidden = true;
  $("app").hidden = false;
  const viewer = state.role !== "owner";
  const badge = $("role-badge");
  badge.textContent = viewer ? "Viewer · read-only" : "Owner";
  badge.classList.toggle("viewer", viewer);
  for (const control of document.querySelectorAll("#add-form input, #add-form button, #quick-form textarea, #quick-form button")) {
    control.disabled = viewer;
  }
}

// ------------------------------------------------------------
// Talking to the MCP server
// ------------------------------------------------------------

function handleError(error, { quiet = false } = {}) {
  if (error && error.status === 401) {
    signOut("Your API key was rejected. Please sign in again.");
    return;
  }
  if (error instanceof TypeError) {
    // fetch() failed: the server is not reachable
    setConnection("offline", "Server unreachable");
    state.online = false;
    if (!quiet) toast("Cannot reach the Pantry Rescue server. Is it running?", true);
    return;
  }
  if (!quiet) toast(friendlyError(error.message || String(error)), true);
}

// Turns the server's validation report into one readable line, e.g.
// "items.0.expires_on\n  Input should be a valid date…" -> "Expires on: Input should be a valid date".
function friendlyError(message) {
  const match = message.match(/validation error[\s\S]*?\n([\w.]+)\n\s+([^[\n]+)/);
  if (!match) return message;
  const field = match[1].split(".").pop().replace(/_/g, " ");
  const label = field.charAt(0).toUpperCase() + field.slice(1);
  return `${label}: ${match[2].trim()}`;
}

async function refresh({ silent = false } = {}) {
  const version = state.writeVersion;
  const view = await state.client.callTool("get_pantry", {}, { silent });
  if (version !== state.writeVersion) return; // a write finished meanwhile
  applyView(view);
}

function applyView(view) {
  if (!view || !Array.isArray(view.items)) return;
  state.view = view;
  state.online = true;
  setConnection("connected", "Connected via MCP");
  $("synced").textContent = `Synced ${new Date().toLocaleTimeString()}`;
  render();
}

async function write(tool, args, itemId) {
  state.writeVersion++;
  if (itemId) state.busy.add(itemId);
  renderItems();
  try {
    const result = await state.client.callTool(tool, args);
    applyView(result);
    toast(result.message || "Done.");
    return result;
  } catch (error) {
    handleError(error);
  } finally {
    if (itemId) state.busy.delete(itemId);
    renderItems();
  }
}

async function poll() {
  if (!state.client || document.hidden || state.busy.size) return;
  try {
    await refresh({ silent: true });
  } catch (error) {
    handleError(error, { quiet: true });
  }
}

// ------------------------------------------------------------
// Rendering
// ------------------------------------------------------------

function el(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined) node.textContent = text;
  return node;
}

function setConnection(kind, text) {
  $("connection").dataset.state = kind;
  $("connection-text").textContent = text;
}

function showServerInfo() {
  const c = state.client;
  $("m-endpoint").textContent = MCP_URL;
  $("m-server").textContent = c.serverInfo ? `${c.serverInfo.name} ${c.serverInfo.version || ""}`.trim() : "—";
  $("m-protocol").textContent = c.protocolVersion || "—";
  $("m-session").textContent = c.sessionId ? `${c.sessionId.slice(0, 8)}…` : "—";
}

function render() {
  const view = state.view;
  if (!view) return;
  const s = view.summary;
  const impact = view.impact;
  $("s-total").textContent = s.total;
  $("s-today").textContent = s.use_today;
  $("s-soon").textContent = s.expiring_soon;
  $("s-expired").textContent = s.expired;
  $("s-used").textContent = impact.used;
  $("s-wasted").textContent = impact.wasted;
  $("s-rate").textContent = impact.rescue_rate === null ? "—" : `${impact.rescue_rate}%`;
  $("s-bar").style.width = `${impact.rescue_rate || 0}%`;
  $("today").textContent = new Date(`${view.today}T00:00:00`).toLocaleDateString(undefined, {
    weekday: "long", day: "numeric", month: "long", year: "numeric",
  });
  showServerInfo();
  renderItems();
}

function expiryLabel(item) {
  const d = item.days_left;
  if (d < 0) return `Expired ${-d} day${d === -1 ? "" : "s"} ago`;
  if (d === 0) return "Use today";
  if (d === 1) return "1 day left";
  return `${d} days left`;
}

function visibleItems() {
  const query = state.search.trim().toLowerCase();
  return (state.view ? state.view.items : []).filter((item) => {
    if (state.filter === "soon" && !["use_today", "expiring_soon"].includes(item.freshness)) return false;
    if (state.filter === "expired" && item.freshness !== "expired") return false;
    if (state.filter === "fresh" && item.freshness !== "fresh") return false;
    return !query || item.name.toLowerCase().includes(query);
  });
}

function renderItems() {
  const list = $("items");
  if (!state.view) {
    list.replaceChildren(el("li", "empty", "Loading…"));
    return;
  }
  const items = visibleItems();
  if (!items.length) {
    list.replaceChildren(el("li", "empty", state.view.items.length
      ? "Nothing matches this filter."
      : "Your pantry is empty. Add food on the left, or tell Copilot what you bought."));
    return;
  }
  const readOnly = state.role !== "owner";
  list.replaceChildren(...items.map((item) => {
    const li = el("li", "item");
    li.classList.toggle("busy", state.busy.has(item.id));

    const info = el("div");
    info.append(el("div", "item-name", item.name));
    const sub = [item.quantity, `expires ${item.expires_on}`, item.expiry_estimated ? "estimated" : ""]
      .filter(Boolean).join(" · ");
    info.append(el("div", "item-sub", sub));

    const chip = el("span", `chip ${item.freshness}`, expiryLabel(item));

    const actions = el("div", "actions");
    const used = el("button", "btn small used", "✓ Used");
    used.type = "button";
    used.title = "Eaten or cooked: food rescued";
    used.disabled = readOnly;
    used.addEventListener("click", () => write("use_item", { item_id: item.id, outcome: "used" }, item.id));
    const wasted = el("button", "btn small wasted", "✗ Wasted");
    wasted.type = "button";
    wasted.title = "Thrown away";
    wasted.disabled = readOnly;
    wasted.addEventListener("click", () => write("use_item", { item_id: item.id, outcome: "wasted" }, item.id));
    actions.append(used, wasted);

    li.append(info, chip, actions);
    return li;
  }));
}

function emptyRecipes() {
  const p = el("p", "empty");
  p.append("Click ", el("b", "", "Find recipes"), " to see what you can cook with food that expires soonest.");
  return p;
}

function renderRecipes(recipes) {
  const box = $("recipes");
  if (!recipes.length) {
    box.replaceChildren(el("p", "empty", "No matching recipes. Add more food and try again."));
    return;
  }
  const grid = el("div", "recipes");
  for (const recipe of recipes) {
    const card = el("article", "recipe");
    if (recipe.thumbnail && recipe.thumbnail.startsWith("https://www.themealdb.com/")) {
      const img = el("img");
      img.src = `${recipe.thumbnail}/medium`;
      img.alt = recipe.name;
      img.loading = "lazy";
      img.addEventListener("error", () => (img.src = recipe.thumbnail), { once: true });
      card.append(img);
    }
    const body = el("div", "recipe-body");
    body.append(el("div", "recipe-name", recipe.name));
    const meta = [recipe.area, recipe.category].filter(Boolean).join(" · ");
    if (meta) body.append(el("div", "recipe-meta", meta));

    const uses = el("div", "uses");
    for (const u of recipe.uses) {
      const fresh = u.days_left === 0 ? "use_today" : u.days_left <= 3 ? "expiring_soon" : "fresh";
      uses.append(el("span", `chip ${fresh}`, `${u.name} · ${u.days_left === 0 ? "today" : `${u.days_left}d`}`));
    }
    body.append(el("div", "recipe-meta", "Rescues:"), uses);
    body.append(el("div", "score", `Rescue score ${recipe.rescue_score}`));

    if (recipe.missing_count === null) {
      body.append(el("div", "recipe-meta", "Open the recipe for the full ingredient list."));
    } else if (recipe.missing_count === 0) {
      body.append(el("div", "recipe-meta", "You have every ingredient!"));
    } else {
      const details = el("details");
      details.append(el("summary", "", `${recipe.missing_count} other ingredient(s) needed`),
        el("div", "", recipe.missing_ingredients.join(", ")));
      body.append(details);
    }

    const links = el("div", "recipe-links");
    for (const [label, url] of [["Open recipe ↗", recipe.url], ["Video ↗", recipe.youtube]]) {
      if (url && SAFE_LINK.test(url)) {
        const a = el("a", "", label);
        a.href = url;
        a.target = "_blank";
        a.rel = "noopener noreferrer";
        links.append(a);
      }
    }
    body.append(links);
    card.append(body);
    grid.append(card);
  }
  box.replaceChildren(grid);
}

function renderTools(tools) {
  $("m-tools").replaceChildren(...tools.map((tool) => {
    const li = el("li");
    li.append(el("code", "", tool.name), el("span", "desc", tool.title || tool.description || ""));
    return li;
  }));
}

function renderResources(resources) {
  $("m-resources").replaceChildren(...resources.map((r) => {
    const li = el("li");
    li.append(el("code", "", String(r.uri)), el("span", "desc", r.name || ""));
    return li;
  }));
}

function logActivity({ label, ok, ms }) {
  const list = $("m-activity");
  if (list.firstElementChild && list.firstElementChild.classList.contains("muted")) list.replaceChildren();
  const li = el("li");
  li.title = new Date().toLocaleTimeString();
  li.append(el("span", ok ? "ok" : "fail", ok ? "✓" : "✗"), el("span", "", label), el("span", "ms", `${Math.round(ms)} ms`));
  list.prepend(li);
  while (list.children.length > 40) list.lastElementChild.remove();
}

let toastTimer;
function toast(message, isError = false) {
  const box = $("toast");
  box.textContent = message;
  box.classList.toggle("error", isError);
  box.hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => (box.hidden = true), isError ? 6000 : 3000);
}

// ------------------------------------------------------------
// Actions
// ------------------------------------------------------------

async function addOne(event) {
  event.preventDefault();
  const item = { name: $("f-name").value.trim() };
  if (!item.name) return;
  if ($("f-qty").value.trim()) item.quantity = $("f-qty").value.trim();
  if ($("f-date").value) item.expires_on = $("f-date").value;
  if (await write("add_pantry_items", { items: [item] })) {
    $("add-form").reset();
    $("f-name").focus();
  }
}

async function addMany(event) {
  event.preventDefault();
  const names = $("quick-text").value
    .split(/[\n,]/)
    .map((s) => s.trim())
    .filter(Boolean);
  if (!names.length) return;
  if (names.length > 20) {
    toast("Please add at most 20 items at a time.", true);
    return;
  }
  if (await write("add_pantry_items", { items: names.map((name) => ({ name })) })) {
    $("quick-text").value = "";
  }
}

async function findRecipes() {
  const button = $("find");
  button.disabled = true;
  $("recipes").replaceChildren(el("p", "loading", "Searching TheMealDB for recipes that rescue your food… (this can take a few seconds)"));
  try {
    const result = await state.client.callTool("suggest_recipes", { limit: 6 });
    applyView(result);
    renderRecipes(result.recipes);
    toast(result.message);
  } catch (error) {
    $("recipes").replaceChildren(el("p", "empty", "Could not load recipes. Try again in a moment."));
    handleError(error);
  } finally {
    button.disabled = false;
  }
}

// ------------------------------------------------------------
// Start
// ------------------------------------------------------------

function init() {
  $("login-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    const key = $("api-key").value.trim();
    if (!key) return;
    $("login-button").disabled = true;
    $("login-error").hidden = true;
    try {
      await signIn(key);
    } catch (error) {
      $("login-error").textContent = error instanceof TypeError
        ? "Cannot reach the server. Is it running?"
        : error.message;
      $("login-error").hidden = false;
    } finally {
      $("login-button").disabled = false;
    }
  });

  $("sign-out").addEventListener("click", () => signOut());
  $("add-form").addEventListener("submit", addOne);
  $("quick-form").addEventListener("submit", addMany);
  $("find").addEventListener("click", findRecipes);
  $("search").addEventListener("input", (e) => {
    state.search = e.target.value;
    renderItems();
  });
  for (const tab of document.querySelectorAll(".tabs [data-filter]")) {
    tab.addEventListener("click", () => {
      state.filter = tab.dataset.filter;
      for (const other of document.querySelectorAll(".tabs [data-filter]")) {
        other.setAttribute("aria-selected", String(other === tab));
      }
      renderItems();
    });
  }
  document.addEventListener("visibilitychange", () => !document.hidden && poll());
  window.addEventListener("pagehide", () => state.client && state.client.close());
  setInterval(poll, REFRESH_MS);

  const saved = sessionStorage.getItem(KEY_STORAGE);
  if (saved) {
    signIn(saved).catch(() => signOut("Please sign in again."));
  } else {
    signOut();
  }
}

init();
