const state = {
  warehouse: [],
  receipt: [],
  movements: [],
  currentProduct: null,
  orders: [],
  orderDraft: [],
  currentOrder: null,
  allegroOffers: [],
  allegroOrders: [],
  deliveryServices: [],
  allegroReloadTimer: null,
  deviceCode: null,
  pollTimer: null,
  monitorTimer: null,
  monitorPrimed: false,
  setupRequired: false,
  username: "",
};

const $ = (id) => document.getElementById(id);

function log(message, payload) {
  const line = `[${new Date().toLocaleTimeString()}] ${message}`;
  const extra = payload ? `\n${JSON.stringify(payload, null, 2)}` : "";
  $("log").textContent = `${line}${extra}\n\n${$("log").textContent}`;
}

async function api(path, options = {}) {
  const { skipAuthRedirect = false, ...fetchOptions } = options;
  const response = await fetch(path, {
    ...fetchOptions,
    credentials: "same-origin",
    headers: {
      "Content-Type": "application/json",
      ...(fetchOptions.headers || {}),
    },
  });
  const payload = await response.json().catch(() => ({}));
  if (!response.ok) {
    const error = payload.error || payload;
    if (response.status === 401 && error.code === "APP_AUTH_REQUIRED" && !skipAuthRedirect) {
      const message = error.userMessage || error.message || "Sesja wygasĹ‚a. Zaloguj siÄ™ ponownie.";
      showLogin(message.includes("konto administratora"), message);
    }
    const apiError = new Error(error.userMessage || error.message || JSON.stringify(error));
    apiError.details = error;
    throw apiError;
  }
  return payload;
}

function switchTab(tabName) {
  document.querySelectorAll(".tab").forEach((tab) => {
    tab.classList.toggle("active", tab.dataset.tab === tabName);
  });
  document.querySelectorAll(".tab-view").forEach((view) => {
    view.classList.toggle("active", view.id === tabName);
  });
}

function setAuthBadge(config) {
  const badge = $("authBadge");
  const missing = config.missing_scopes || [];
  badge.className = "badge " + (config.has_tokens && !missing.length ? "ok" : "warn");
  badge.textContent = config.has_tokens
    ? (missing.length ? "brak uprawnieĹ„" : "poĹ‚Ä…czono")
    : "brak tokena";
  badge.title = missing.length ? `Brakuje: ${missing.join(", ")}` : "";
}

function setMonitorBadge(active) {
  const badge = $("monitorBadge");
  badge.className = "badge " + (active ? "ok" : "");
  badge.textContent = active ? "auto: wĹ‚Ä…czone" : "auto: wyĹ‚Ä…czone";
}

function showLogin(setupRequired = false, message = "") {
  state.setupRequired = setupRequired;
  $("appView").classList.add("hidden");
  $("loginView").classList.remove("hidden");
  $("loginConfirmWrap").classList.toggle("hidden", !setupRequired);
  $("loginTitle").textContent = setupRequired ? "UtwĂłrz konto" : "Logowanie";
  $("loginHint").textContent = setupRequired
    ? "Pierwsze uruchomienie. Ustaw konto administratora programu."
    : "Zaloguj siÄ™ do programu magazynowego.";
  $("loginSubmit").textContent = setupRequired ? "UtwĂłrz konto" : "Zaloguj";
  $("loginPassword").autocomplete = setupRequired ? "new-password" : "current-password";
  $("loginMessage").textContent = message || "";
  setTimeout(() => $("loginPassword").focus(), 0);
}

function showApp(session) {
  state.username = session.username || "admin";
  $("userBadge").textContent = `program: ${state.username}`;
  $("loginView").classList.add("hidden");
  $("appView").classList.remove("hidden");
  $("loginPassword").value = "";
  $("loginPasswordConfirm").value = "";
  $("loginMessage").textContent = "";
}

async function initializeApp() {
  const session = await api("/api/app-auth/session", { skipAuthRedirect: true });
  if (!session.authenticated) {
    showLogin(session.setup_required);
    return;
  }
  showApp(session);
  await loadConfig();
  await loadShippingSettings();
  await loadWarehouse();
  await loadOrders();
}

async function submitProgramLogin(event) {
  event.preventDefault();
  const username = $("loginUsername").value.trim() || "admin";
  const password = $("loginPassword").value;
  const passwordConfirm = $("loginPasswordConfirm").value;
  if (state.setupRequired && password !== passwordConfirm) {
    $("loginMessage").textContent = "HasĹ‚a nie sÄ… takie same.";
    return;
  }
  const endpoint = state.setupRequired ? "/api/app-auth/setup" : "/api/app-auth/login";
  try {
    const session = await api(endpoint, {
      method: "POST",
      body: JSON.stringify({
        username,
        password,
        password_confirm: passwordConfirm,
      }),
      skipAuthRedirect: true,
    });
    showApp(session);
    await loadConfig();
    await loadShippingSettings();
    await loadWarehouse();
    await loadOrders();
    log("Zalogowano do programu.");
  } catch (error) {
    $("loginMessage").textContent = error.message;
  }
}

async function logoutProgram() {
  await api("/api/app-auth/logout", { method: "POST", body: "{}", skipAuthRedirect: true });
  stopMonitor();
  state.warehouse = [];
  state.allegroOffers = [];
  state.allegroOrders = [];
  state.orders = [];
  state.orderDraft = [];
  state.currentProduct = null;
  showLogin(false, "Wylogowano.");
}

async function loadConfig() {
  const config = await api("/api/config");
  $("clientId").value = config.client_id || "";
  $("environment").value = config.environment || "production";
  setAuthBadge(config);
  if (config.has_tokens && (config.missing_scopes || []).length) {
    log("Token Allegro nie ma wszystkich wymaganych uprawnieĹ„. Kliknij WyczyĹ›Ä‡ token i zaloguj przez Allegro ponownie.", {
      brakuje: config.missing_scopes,
      token_ma: config.token_scopes,
    });
  }
  if (config.has_tokens && !state.monitorTimer) {
    startAllegroAutoSync().catch((error) => log("Autoaktualizacja Allegro: " + error.message));
  }
}

async function saveConfig() {
  const payload = {
    client_id: $("clientId").value.trim(),
    client_secret: $("clientSecret").value,
    environment: $("environment").value,
  };
  const config = await api("/api/config", { method: "POST", body: JSON.stringify(payload) });
  $("clientSecret").value = "";
  setAuthBadge(config);
  log("Zapisano ustawienia.");
}

async function startAuth() {
  await saveConfig();
  const code = await api("/api/auth/device/start", { method: "POST", body: "{}" });
  state.deviceCode = code.device_code;
  const box = $("authBox");
  box.classList.remove("hidden");
  box.innerHTML = `
    <strong>Autoryzacja Allegro</strong><br>
    OtwĂłrz: <a href="${code.verification_uri_complete}" target="_blank" rel="noreferrer">${code.verification_uri_complete}</a><br>
    Kod: <code>${code.user_code}</code><br>
    Czekam na potwierdzenie...
  `;
  log("RozpoczÄ™to logowanie Allegro.");
  clearInterval(state.pollTimer);
  state.pollTimer = setInterval(() => pollAuth(), Math.max(2, code.interval || 5) * 1000);
}

async function pollAuth() {
  if (!state.deviceCode) return;
  try {
    const result = await api("/api/auth/device/poll", {
      method: "POST",
      body: JSON.stringify({ device_code: state.deviceCode }),
    });
    if (result.authorized) {
      clearInterval(state.pollTimer);
      state.deviceCode = null;
      $("authBox").innerHTML = "<strong>PoĹ‚Ä…czono z Allegro.</strong>";
      await loadConfig();
      log("Autoryzacja zakoĹ„czona.");
      switchTab("allegro");
    }
  } catch (error) {
    clearInterval(state.pollTimer);
    log("BĹ‚Ä…d autoryzacji: " + error.message);
  }
}

async function logout() {
  await api("/api/auth/logout", { method: "POST", body: "{}" });
  stopMonitor();
  await loadConfig();
  log("Wyczyszczono zapisany token.");
}

async function clearTestData() {
  const targets = [];
  if ($("clearWarehouseData").checked) targets.push("warehouse");
  if ($("clearOrdersData").checked) targets.push("orders");
  if ($("clearAllegroCacheData").checked) targets.push("allegro_cache");
  if ($("clearAllegroTokenData").checked) targets.push("allegro_tokens");
  if (!targets.length) {
    log("Wybierz dane do wyczyszczenia.");
    return;
  }
  const confirmation = $("clearDataConfirm").value.trim();
  if (confirmation !== "WYCZYSC") {
    log("Wpisz WYCZYSC, ĹĽeby potwierdziÄ‡ czyszczenie danych.");
    return;
  }
  const ok = window.confirm("To usunie wybrane dane testowe z katalogu data. KontynuowaÄ‡?");
  if (!ok) return;

  const result = await api("/api/test-data/clear", {
    method: "POST",
    body: JSON.stringify({ targets, confirmation }),
  });
  $("clearDataConfirm").value = "";
  ["clearWarehouseData", "clearOrdersData", "clearAllegroCacheData", "clearAllegroTokenData"].forEach((id) => {
    $(id).checked = false;
  });
  if (targets.includes("allegro_tokens")) {
    stopMonitor();
    await loadConfig();
  }
  if (targets.includes("warehouse")) {
    state.warehouse = [];
    state.movements = [];
    renderWarehouse();
    renderMovements("warehouseMovementsBody", []);
  }
  if (targets.includes("orders")) {
    state.orders = [];
    state.orderDraft = [];
    renderOrders();
    renderOrderDraft();
  }
  log(`Wyczyszczono dane testowe: ${result.cleared.join(", ") || "brak plikĂłw do usuniÄ™cia"}.`);
}

function stockNumber(value) {
  const number = Number(value);
  return Number.isFinite(number) ? number : 0;
}

function normalizeOffer(raw) {
  return {
    id: raw.id || "",
    name: raw.name || raw.title || "",
    status: raw.publication?.status || raw.status || "",
    stock: raw.stock?.available ?? raw.stock?.quantity ?? raw.stock ?? 0,
    ean: raw.ean || raw.gtin || raw.barcode || raw.warehouse?.ean || "",
    warehouse: raw.warehouse || null,
  };
}

async function loadWarehouse() {
  const query = new URLSearchParams({ phrase: $("warehousePhrase").value.trim() });
  const payload = await api("/api/warehouse?" + query.toString());
  state.warehouse = payload.items || [];
  renderWarehouse();
  await loadMovements();
  log(`ZaĹ‚adowano magazyn: ${state.warehouse.length} produktĂłw.`);
}

async function loadMovements() {
  const payload = await api("/api/warehouse/movements?limit=200");
  state.movements = payload.movements || [];
  renderMovements("warehouseMovementsBody", state.movements);
}

function upsertWarehouseItem(item) {
  const index = state.warehouse.findIndex((row) => row.ean === item.ean);
  if (index >= 0) state.warehouse[index] = item;
  else state.warehouse.unshift(item);
}

function warehouseByEan(ean) {
  return state.warehouse.find((item) => item.ean === ean);
}

function warehouseByOfferId(offerId) {
  return state.warehouse.find((item) => String(item.allegro_offer_id || "").trim() === String(offerId || "").trim());
}

function warehouseForOffer(offer) {
  if (offer.warehouse) return offer.warehouse;
  const ean = String(offer.ean || "").trim();
  if (ean) {
    const item = warehouseByEan(ean);
    if (item) {
      const allegroQuantity = stockNumber(offer.stock);
      return {
        ean: item.ean,
        name: item.name,
        quantity: stockNumber(item.quantity),
        free_stock: stockNumber(item.quantity) - allegroQuantity,
        match: "ean",
      };
    }
  }
  const linked = warehouseByOfferId(offer.id);
  if (!linked) return null;
  const allegroQuantity = stockNumber(offer.stock);
  return {
    ean: linked.ean,
    name: linked.name,
    quantity: stockNumber(linked.quantity),
    free_stock: stockNumber(linked.quantity) - allegroQuantity,
    match: "offer_id",
  };
}

function addReceiptLine(ean, name, quantity = 1) {
  ean = String(ean || "").trim();
  name = String(name || "").trim();
  quantity = Number(quantity);
  if (!ean) {
    log("Zeskanuj albo wpisz EAN.");
    return false;
  }
  if (!Number.isInteger(quantity) || quantity <= 0) {
    log("IloĹ›Ä‡ przyjÄ™cia musi byÄ‡ liczbÄ… caĹ‚kowitÄ… wiÄ™kszÄ… od 0.");
    return false;
  }

  const existingWarehouse = warehouseByEan(ean);
  if (!name && existingWarehouse) name = existingWarehouse.name;
  const existing = state.receipt.find((item) => item.ean === ean);
  if (existing) {
    existing.quantity += quantity;
    if (name) existing.name = name;
  } else {
    state.receipt.unshift({ ean, name, quantity });
  }
  renderReceipt();
  return true;
}

function addReceiptFromForm() {
  const ok = addReceiptLine($("receiptEan").value, $("receiptName").value, $("receiptQuantity").value);
  if (!ok) return;
  $("receiptEan").value = "";
  $("receiptName").value = "";
  $("receiptQuantity").value = "1";
  $("receiptEan").focus();
}

function openReceiptPage() {
  $("warehouseMain").classList.add("hidden");
  $("productPage").classList.add("hidden");
  $("receiptPage").classList.remove("hidden");
  $("receiptEan").focus();
}

function closeReceiptPage() {
  $("receiptPage").classList.add("hidden");
  $("warehouseMain").classList.remove("hidden");
}

function renderReceipt() {
  const body = $("receiptBody");
  const total = state.receipt.reduce((sum, item) => sum + stockNumber(item.quantity), 0);
  $("receiptBadge").textContent = `${state.receipt.length} poz. / ${total} szt.`;
  if (!state.receipt.length) {
    body.innerHTML = `<tr><td colspan="4" class="empty">Bufor przyjÄ™cia jest pusty.</td></tr>`;
    return;
  }
  body.innerHTML = state.receipt.map((item, index) => `
    <tr>
      <td class="id">${escapeHtml(item.ean)}</td>
      <td><input value="${escapeHtml(item.name || "")}" data-receipt-name="${index}" placeholder="nazwa wymagana przy nowym EAN"></td>
      <td><input class="stock-input" type="number" min="1" step="1" value="${stockNumber(item.quantity)}" data-receipt-quantity="${index}"></td>
      <td class="row-actions">
        <button class="secondary" data-remove-receipt="${index}">UsuĹ„</button>
      </td>
    </tr>
  `).join("");
}

function syncReceiptInputs() {
  state.receipt.forEach((item, index) => {
    const name = document.querySelector(`[data-receipt-name="${index}"]`);
    const quantity = document.querySelector(`[data-receipt-quantity="${index}"]`);
    if (name) item.name = name.value.trim();
    if (quantity) item.quantity = Number(quantity.value);
  });
}

async function commitReceipt() {
  syncReceiptInputs();
  if (!state.receipt.length) {
    log("Bufor przyjÄ™cia jest pusty.");
    return;
  }
  const invalid = state.receipt.find((item) => !item.ean || !Number.isInteger(Number(item.quantity)) || Number(item.quantity) <= 0);
  if (invalid) {
    log("Popraw EAN-y i iloĹ›ci w buforze przyjÄ™cia.");
    return;
  }
  const missingName = state.receipt.find((item) => !item.name && !warehouseByEan(item.ean));
  if (missingName) {
    log(`Nowy produkt ${missingName.ean} wymaga nazwy przed zatwierdzeniem.`);
    return;
  }
  const result = await api("/api/warehouse/receipts", {
    method: "POST",
    body: JSON.stringify({ items: state.receipt.map((item) => ({
      ean: item.ean,
      name: item.name,
      quantity: Number(item.quantity),
    })) }),
  });
  for (const item of result.items || []) upsertWarehouseItem(item);
  state.receipt = [];
  renderReceipt();
  renderWarehouse();
  await loadMovements();
  closeReceiptPage();
  log(`Zatwierdzono przyjÄ™cie: ${(result.receipt?.items || []).length} pozycji.`, result.receipt);
}

function clearReceipt() {
  state.receipt = [];
  renderReceipt();
  $("receiptEan").focus();
  log("Wyczyszczono bufor przyjÄ™cia.");
}

function renderWarehouse() {
  const body = $("warehouseBody");
  if (!state.warehouse.length) {
    body.innerHTML = `<tr><td colspan="4" class="empty">Brak produktĂłw w magazynie.</td></tr>`;
    updateWarehouseStats();
    return;
  }
  body.innerHTML = state.warehouse.map((item, index) => `
    <tr>
      <td class="id">${escapeHtml(item.ean)}</td>
      <td class="name">${escapeHtml(item.name)}</td>
      <td><input class="stock-input" type="number" min="0" step="1" value="${stockNumber(item.quantity)}" data-warehouse-quantity="${index}"></td>
      <td class="row-actions">
        <button data-open-product="${index}">Kartoteka</button>
        <button data-save-warehouse="${index}">Zapisz</button>
      </td>
    </tr>
  `).join("");
  updateWarehouseStats();
}

function updateWarehouseStats() {
  $("warehouseItems").textContent = String(state.warehouse.length);
  $("warehouseUnits").textContent = String(state.warehouse.reduce((sum, item) => sum + stockNumber(item.quantity), 0));
  $("warehouseEmpty").textContent = String(state.warehouse.filter((item) => stockNumber(item.quantity) === 0).length);
}

async function saveWarehouseQuantity(index, button) {
  const item = state.warehouse[index];
  const input = document.querySelector(`[data-warehouse-quantity="${index}"]`);
  const quantity = Number(input.value);
  if (!Number.isInteger(quantity) || quantity < 0) {
    log("IloĹ›Ä‡ musi byÄ‡ liczbÄ… caĹ‚kowitÄ… od 0 w gĂłrÄ™.");
    return;
  }
  button.disabled = true;
  try {
    const updated = await api("/api/warehouse/quantity", {
      method: "POST",
      body: JSON.stringify({ ean: item.ean, quantity }),
    });
    state.warehouse[index] = updated;
    renderWarehouse();
    await loadMovements();
    log(`Zapisano iloĹ›Ä‡ magazynowÄ… ${updated.ean}: ${updated.quantity}.`);
  } catch (error) {
    log("Nie udaĹ‚o siÄ™ zapisaÄ‡ magazynu: " + error.message);
  } finally {
    button.disabled = false;
  }
}

async function openProductByEan(ean) {
  ean = String(ean || "").trim();
  if (!ean) {
    log("Zeskanuj albo wpisz EAN.");
    return;
  }
  const payload = await api("/api/warehouse/products/" + encodeURIComponent(ean));
  state.currentProduct = payload;
  renderProductCard(payload);
  $("warehouseMain").classList.add("hidden");
  $("receiptPage").classList.add("hidden");
  $("productPage").classList.remove("hidden");
}

function closeProductPage() {
  $("productPage").classList.add("hidden");
  $("warehouseMain").classList.remove("hidden");
}

function renderProductCard(payload) {
  const item = payload.item || {};
  const allegro = payload.allegro || {};
  $("productEan").textContent = item.ean || "-";
  $("productName").textContent = item.name || "Produkt";
  $("productWarehouseStock").textContent = String(stockNumber(item.quantity));
  $("productAllegroStock").textContent = allegro.offer_id ? String(stockNumber(allegro.stock)) : "-";
  $("productFreeStock").textContent = allegro.offer_id ? String(payload.free_stock) : "-";
  $("productAllegroOfferId").value = allegro.offer_id || item.allegro_offer_id || "";
  renderMovements("productMovementsBody", payload.movements || []);
  if (allegro.error) log("Nie udaĹ‚o siÄ™ pobraÄ‡ stanu powiÄ…zanej oferty Allegro.", allegro.error);
}

async function saveProductAllegroLink() {
  const ean = state.currentProduct?.item?.ean;
  if (!ean) return;
  const payload = await api("/api/warehouse/link-allegro", {
    method: "POST",
    body: JSON.stringify({
      ean,
      offer_id: $("productAllegroOfferId").value.trim(),
    }),
  });
  state.currentProduct = payload;
  renderProductCard(payload);
  const item = payload.item;
  const index = state.warehouse.findIndex((row) => row.ean === item.ean);
  if (index >= 0) state.warehouse[index] = item;
  renderWarehouse();
  log(`Zapisano powiÄ…zanie Allegro dla EAN ${ean}.`);
}

async function issueProductStock() {
  const ean = state.currentProduct?.item?.ean;
  if (!ean) return;
  const quantity = Number($("productIssueQuantity").value);
  if (!Number.isInteger(quantity) || quantity <= 0) {
    log("IloĹ›Ä‡ wydania musi byÄ‡ liczbÄ… caĹ‚kowitÄ… wiÄ™kszÄ… od 0.");
    return;
  }
  const item = await api("/api/warehouse/issues", {
    method: "POST",
    body: JSON.stringify({ ean, quantity }),
  });
  upsertWarehouseItem(item);
  renderWarehouse();
  await loadMovements();
  await openProductByEan(ean);
  $("productIssueQuantity").value = "1";
  log(`Wydano z magazynu ${quantity} szt. EAN ${ean}.`);
}

function renderMovements(targetId, rows) {
  const body = $(targetId);
  if (!rows.length) {
    body.innerHTML = `<tr><td colspan="7" class="empty">Brak ruchĂłw magazynowych.</td></tr>`;
    return;
  }
  body.innerHTML = rows.map((row) => `
    <tr>
      <td>${escapeHtml(formatDate(row.created_at))}</td>
      <td>${escapeHtml(row.type || "-")}</td>
      <td class="id">${escapeHtml(row.ean || "-")}</td>
      <td>${escapeHtml(row.name || "-")}</td>
      <td>${escapeHtml(String(row.quantity ?? 0))}</td>
      <td>${escapeHtml(String(row.before ?? 0))}</td>
      <td>${escapeHtml(String(row.after ?? 0))}</td>
    </tr>
  `).join("");
}

function formatDate(seconds) {
  if (!seconds) return "-";
  return new Date(seconds * 1000).toLocaleString();
}

async function loadOrders() {
  const query = new URLSearchParams({
    phrase: $("ordersPhrase").value.trim(),
    status: $("ordersStatus").value,
  });
  const payload = await api("/api/purchase-orders?" + query.toString());
  state.orders = payload.orders || [];
  renderOrders();
}

function addOrderDraftItem() {
  const ean = $("orderItemEan").value.trim();
  const name = $("orderItemName").value.trim();
  const quantity = Number($("orderItemQuantity").value);
  const unitPrice = Number($("orderItemPrice").value || 0);
  if (!ean || !name) {
    log("Pozycja zamĂłwienia wymaga EAN i nazwy.");
    return;
  }
  if (!Number.isInteger(quantity) || quantity <= 0) {
    log("IloĹ›Ä‡ w zamĂłwieniu musi byÄ‡ liczbÄ… caĹ‚kowitÄ… wiÄ™kszÄ… od 0.");
    return;
  }
  const existing = state.orderDraft.find((item) => item.ean === ean);
  if (existing) {
    existing.quantity += quantity;
    existing.name = name;
    existing.unit_price = Number.isFinite(unitPrice) ? Math.max(0, unitPrice) : existing.unit_price;
  } else {
    state.orderDraft.unshift({
      ean,
      name,
      quantity,
      unit_price: Number.isFinite(unitPrice) ? Math.max(0, unitPrice) : 0,
    });
  }
  $("orderItemEan").value = "";
  $("orderItemName").value = "";
  $("orderItemQuantity").value = "1";
  $("orderItemPrice").value = "0";
  $("orderItemEan").focus();
  renderOrderDraft();
}

function renderOrderDraft() {
  const body = $("orderDraftBody");
  if (!state.orderDraft.length) {
    body.innerHTML = `<tr><td colspan="5" class="empty">Dodaj pozycje zamĂłwienia.</td></tr>`;
    return;
  }
  body.innerHTML = state.orderDraft.map((item, index) => `
    <tr>
      <td class="id">${escapeHtml(item.ean)}</td>
      <td>${escapeHtml(item.name)}</td>
      <td>${escapeHtml(String(item.quantity))}</td>
      <td>${formatMoney(item.unit_price)}</td>
      <td><button class="secondary" data-remove-order-draft="${index}">UsuĹ„</button></td>
    </tr>
  `).join("");
}

function clearOrderDraft() {
  state.orderDraft = [];
  $("orderNumber").value = "";
  $("orderSupplier").value = "";
  $("orderValue").value = "";
  $("orderExpectedAt").value = "";
  $("orderNotes").value = "";
  renderOrderDraft();
}

async function saveOrder() {
  if (!state.orderDraft.length) {
    log("Dodaj pozycje zamĂłwienia przed zapisem.");
    return;
  }
  const payload = {
    order_number: $("orderNumber").value.trim(),
    supplier: $("orderSupplier").value.trim(),
    total_value: Number($("orderValue").value || 0),
    expected_at: $("orderExpectedAt").value,
    notes: $("orderNotes").value.trim(),
    items: state.orderDraft.map((item) => ({
      ean: item.ean,
      name: item.name,
      quantity: item.quantity,
      unit_price: item.unit_price,
    })),
  };
  const order = await api("/api/purchase-orders", {
    method: "POST",
    body: JSON.stringify(payload),
  });
  clearOrderDraft();
  state.orders.unshift(order);
  renderOrders();
  log(`Zapisano zamĂłwienie ${order.order_number}.`);
}

function renderOrders() {
  updateOrderStats();
  const body = $("ordersBody");
  if (!state.orders.length) {
    body.innerHTML = `<tr><td colspan="8" class="empty">Brak zamĂłwieĹ„.</td></tr>`;
    return;
  }
  body.innerHTML = state.orders.map((order, index) => `
    <tr>
      <td class="id">${escapeHtml(order.order_number)}</td>
      <td>${escapeHtml(order.supplier)}</td>
      <td><span class="status-pill">${escapeHtml(order.status)}</span></td>
      <td>${escapeHtml(String(order.ordered_units || 0))}</td>
      <td>${escapeHtml(String(order.received_units || 0))}</td>
      <td>${escapeHtml(String(order.missing_units || 0))}</td>
      <td>${formatMoney(order.total_value)} ${escapeHtml(order.currency || "PLN")}</td>
      <td><button data-open-order="${index}">SzczegĂłĹ‚y</button></td>
    </tr>
  `).join("");
}

function updateOrderStats() {
  const open = state.orders.filter((order) => order.status !== "PrzyjÄ™te");
  $("ordersOpen").textContent = String(open.length);
  $("ordersMissing").textContent = String(open.reduce((sum, order) => sum + stockNumber(order.missing_units), 0));
  $("ordersOpenValue").textContent = formatMoney(open.reduce((sum, order) => sum + Number(order.total_value || 0), 0));
}

async function openOrder(index) {
  const order = await api("/api/purchase-orders/" + encodeURIComponent(state.orders[index].id));
  state.currentOrder = order;
  renderOrderDetail(order);
  $("ordersMain").classList.add("hidden");
  $("orderDetailPage").classList.remove("hidden");
}

function closeOrderDetail() {
  $("orderDetailPage").classList.add("hidden");
  $("ordersMain").classList.remove("hidden");
}

function renderOrderDetail(order) {
  $("orderDetailTitle").textContent = `ZamĂłwienie ${order.order_number}`;
  $("orderDetailHint").textContent = `${order.supplier} Â· ${formatMoney(order.total_value)} ${order.currency || "PLN"}`;
  $("orderDetailStatus").textContent = order.status || "-";
  $("orderDetailOrdered").textContent = String(order.ordered_units || 0);
  $("orderDetailReceived").textContent = String(order.received_units || 0);
  $("orderDetailMissing").textContent = String(order.missing_units || 0);
  const body = $("orderDetailBody");
  if (!order.items?.length) {
    body.innerHTML = `<tr><td colspan="6" class="empty">Brak pozycji.</td></tr>`;
    return;
  }
  body.innerHTML = order.items.map((item, index) => {
    const ordered = stockNumber(item.ordered_quantity);
    const received = stockNumber(item.received_quantity);
    const missing = Math.max(0, ordered - received);
    return `
      <tr>
        <td class="id">${escapeHtml(item.ean)}</td>
        <td>${escapeHtml(item.name)}</td>
        <td>${ordered}</td>
        <td>${received}</td>
        <td>${missing}</td>
        <td><input class="stock-input" type="number" min="0" max="${missing}" step="1" value="${missing}" data-order-receive="${index}" ${missing ? "" : "disabled"}></td>
      </tr>
    `;
  }).join("");
}

async function receiveOrderItems() {
  const order = state.currentOrder;
  if (!order) return;
  const rows = [];
  order.items.forEach((item, index) => {
    const input = document.querySelector(`[data-order-receive="${index}"]`);
    const quantity = input ? Number(input.value) : 0;
    if (Number.isInteger(quantity) && quantity > 0) {
      rows.push({ item_id: item.id, quantity });
    }
  });
  if (!rows.length) {
    log("Wpisz iloĹ›ci do przyjÄ™cia.");
    return;
  }
  const result = await api(`/api/purchase-orders/${encodeURIComponent(order.id)}/receive`, {
    method: "POST",
    body: JSON.stringify({ items: rows }),
  });
  state.currentOrder = result.order;
  for (const item of result.warehouse_items || []) upsertWarehouseItem(item);
  const orderIndex = state.orders.findIndex((row) => row.id === result.order.id);
  if (orderIndex >= 0) state.orders[orderIndex] = result.order;
  renderOrderDetail(result.order);
  renderOrders();
  renderWarehouse();
  await loadMovements();
  log(`PrzyjÄ™to do magazynu pozycje z zamĂłwienia ${result.order.order_number}.`, result.receipt);
}

function formatMoney(value) {
  const number = Number(value || 0);
  return number.toLocaleString("pl-PL", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
}

async function loadAllegro(options = {}) {
  if (!options.silent) $("allegroBody").innerHTML = `<tr><td colspan="8" class="empty">ImportujÄ™ aukcje...</td></tr>`;
  if (!options.skipWarehouse) await loadWarehouse();
  const query = new URLSearchParams({
    phrase: $("allegroPhrase").value.trim(),
    status: $("allegroStatus").value,
    limit: "100",
    offset: "0",
  });
  const payload = await api("/api/offers?" + query.toString());
  state.allegroOffers = (payload.offers || payload.items || []).map(normalizeOffer);
  renderAllegro();
  if (!options.silent) log(`Zaimportowano aukcji Allegro: ${state.allegroOffers.length}.`);
}

async function loadAllegroOrders(options = {}) {
  if (!options.silent) $("allegroOrdersBody").innerHTML = `<tr><td colspan="7" class="empty">Pobieram zamĂłwienia...</td></tr>`;
  const query = new URLSearchParams({
    "fulfillment.status": $("allegroOrderFulfillment").value,
    limit: "50",
    offset: "0",
  });
  const payload = await api("/api/allegro/orders?" + query.toString());
  state.allegroOrders = payload.orders || [];
  renderAllegroOrders();
  if (!options.silent) log(`Pobrano zamĂłwieĹ„ Allegro: ${state.allegroOrders.length}.`);
}

async function checkDeliveryServices() {
  const payload = await api("/api/allegro/delivery-services");
  state.deliveryServices = payload.services || [];
  renderDeliveryServiceOptions();
  const names = (payload.services || []).slice(0, 8).map((service) => `${service.name} (${service.carrier_id || service.owner || "-"})`);
  log(`WysyĹ‚am z Allegro API dziaĹ‚a. UsĹ‚ugi dostawy: ${payload.count}.`, names);
}

function serviceOptionValue(service) {
  return `${service.delivery_method_id || ""}|${service.credentials_id || ""}`;
}

function splitServiceOption(value) {
  const [deliveryMethodId, credentialsId] = String(value || "").split("|");
  return { delivery_method_id: deliveryMethodId || "", credentials_id: credentialsId || "" };
}

function renderDeliveryServiceOptions(selectedDeliveryMethodId = "", selectedCredentialsId = "") {
  const select = $("shipDeliveryService");
  if (!select) return;
  const selectedValue = `${selectedDeliveryMethodId || ""}|${selectedCredentialsId || ""}`;
  const options = [`<option value="">Automatycznie z zamĂłwienia</option>`].concat(state.deliveryServices.map((service) => {
    const value = serviceOptionValue(service);
    const label = [
      service.name || service.delivery_method_id,
      service.carrier_id || "",
      service.owner === "CLIENT" ? "umowa wĹ‚asna" : "Allegro",
    ].filter(Boolean).join(" Â· ");
    return `<option value="${escapeHtml(value)}">${escapeHtml(label)}</option>`;
  }));
  select.innerHTML = options.join("");
  select.value = selectedValue;
  if (select.value !== selectedValue) select.value = "";
}

async function loadShippingSettings() {
  const settings = await api("/api/shipping/settings");
  const sender = settings.sender || {};
  const pack = settings.package || {};
  const service = settings.service || {};
  $("shipSenderName").value = sender.name || "";
  $("shipSenderCompany").value = sender.company || "";
  $("shipSenderStreet").value = sender.street || "";
  $("shipSenderPostalCode").value = sender.postalCode || "";
  $("shipSenderCity").value = sender.city || "";
  $("shipSenderCountry").value = sender.countryCode || "PL";
  $("shipSenderEmail").value = sender.email || "";
  $("shipSenderPhone").value = sender.phone || "";
  $("shipSenderPoint").value = sender.point || "";
  $("shipCarrierMode").value = service.carrier_mode || "AUTO";
  $("shipPackageLength").value = pack.length || 20;
  $("shipPackageWidth").value = pack.width || 15;
  $("shipPackageHeight").value = pack.height || 10;
  $("shipPackageWeight").value = pack.weight || 1;
  $("shipLockerSize").value = pack.locker_size || "B";
  $("shipSendingAtPoint").checked = pack.sending_at_point !== false;
  $("shipPageSize").value = pack.page_size || "A6";
  renderDeliveryServiceOptions(service.delivery_method_id || "", service.credentials_id || "");
}

async function saveShippingSettings() {
  const payload = {
    sender: {
      name: $("shipSenderName").value.trim(),
      company: $("shipSenderCompany").value.trim(),
      street: $("shipSenderStreet").value.trim(),
      postalCode: $("shipSenderPostalCode").value.trim(),
      city: $("shipSenderCity").value.trim(),
      countryCode: $("shipSenderCountry").value.trim() || "PL",
      email: $("shipSenderEmail").value.trim(),
      phone: $("shipSenderPhone").value.trim(),
      point: $("shipSenderPoint").value.trim(),
    },
    service: {
      ...splitServiceOption($("shipDeliveryService").value),
      carrier_mode: $("shipCarrierMode").value,
    },
    package: {
      length: Number($("shipPackageLength").value),
      width: Number($("shipPackageWidth").value),
      height: Number($("shipPackageHeight").value),
      weight: Number($("shipPackageWeight").value),
      locker_size: $("shipLockerSize").value,
      sending_at_point: $("shipSendingAtPoint").checked,
      page_size: $("shipPageSize").value,
    },
  };
  await api("/api/shipping/settings", { method: "POST", body: JSON.stringify(payload) });
  log("Zapisano ustawienia etykiet.");
}

function renderAllegro() {
  const body = $("allegroBody");
  if (!state.allegroOffers.length) {
    body.innerHTML = `<tr><td colspan="8" class="empty">Brak aukcji do wyĹ›wietlenia.</td></tr>`;
    return;
  }
  body.innerHTML = state.allegroOffers.map((offer, index) => {
    const warehouseItem = warehouseForOffer(offer);
    const warehouseQuantity = warehouseItem ? stockNumber(warehouseItem.quantity) : null;
    const allegroQuantity = stockNumber(offer.stock);
    const freeQuantity = warehouseItem ? stockNumber(warehouseItem.free_stock ?? (warehouseQuantity - allegroQuantity)) : null;
    const matchNote = warehouseItem?.match === "ean" ? `EAN ${warehouseItem.ean}` : warehouseItem?.ean || "";
    return `
      <tr>
        <td class="id">${escapeHtml(offer.id)}</td>
        <td class="name">${escapeHtml(offer.name)}</td>
        <td>${escapeHtml(offer.status || "-")}</td>
        <td>${escapeHtml(String(allegroQuantity))}</td>
        <td>${warehouseItem ? `<strong>${warehouseQuantity}</strong><div class="cell-note">${escapeHtml(matchNote)}</div>` : `<span class="muted">brak EAN w magazynie</span>`}</td>
        <td>${warehouseItem ? `<strong>${freeQuantity}</strong>` : "-"}</td>
        <td><input class="stock-input" type="number" min="0" step="1" value="${allegroQuantity}" data-allegro-quantity="${index}"></td>
        <td><button data-save-allegro="${index}">Zapisz Allegro</button></td>
      </tr>
    `;
  }).join("");
}

function renderAllegroOrders() {
  const body = $("allegroOrdersBody");
  $("allegroOrdersBadge").textContent = `${state.allegroOrders.length} zamĂłwieĹ„`;
  if (!state.allegroOrders.length) {
    body.innerHTML = `<tr><td colspan="8" class="empty">Brak zamĂłwieĹ„ do wyĹ›wietlenia.</td></tr>`;
    return;
  }
  body.innerHTML = state.allegroOrders.map((order) => {
    const missing = order.line_items.filter((item) => !item.warehouse);
    const shortages = order.line_items.filter((item) => item.warehouse && stockNumber(item.warehouse.after_issue) < 0);
    const warehouseStatus = missing.length
      ? `brak EAN: ${missing.length}`
      : shortages.length
        ? `braki: ${shortages.length}`
        : "OK";
    return `
      <tr>
        <td class="id">${escapeHtml(order.id)}<div class="cell-note">${escapeHtml(order.buyer_login || "")}</div></td>
        <td>${escapeHtml(formatIsoDate(order.bought_at || order.updated_at))}</td>
        <td>${escapeHtml(order.fulfillment_status || order.status || "-")}</td>
        <td>${renderAllegroOrderItems(order.line_items || [])}</td>
        <td>${formatMoney(order.total_to_pay?.amount)} ${escapeHtml(order.total_to_pay?.currency || "PLN")}</td>
        <td><strong>${escapeHtml(warehouseStatus)}</strong></td>
        <td>${renderLabelPackageControls(order)}</td>
        <td>${order.label_url ? `<a href="${order.label_url}" target="_blank" rel="noreferrer">PDF</a>` : `<button data-generate-label="${escapeHtml(order.id)}">Generuj</button>`}</td>
      </tr>
    `;
  }).join("");
}

function orderCarrierMode(order) {
  const text = `${order.delivery_method || ""} ${order.delivery_method_id || ""}`.toUpperCase();
  if (text.includes("INPOST")) return "INPOST_LOCKER";
  if (text.includes("DPD") || text.includes("DHL") || text.includes("ORLEN")) return "COURIER_DIMENSIONS";
  return "COURIER_DIMENSIONS";
}

function renderLabelPackageControls(order) {
  const mode = orderCarrierMode(order);
  const method = order.delivery_method || "metoda dostawy";
  if (mode === "INPOST_LOCKER") {
    const defaultSize = $("shipLockerSize")?.value || "B";
    return `
      <div class="label-package" data-label-mode="INPOST_LOCKER">
        <span class="cell-note">${escapeHtml(method)}</span>
        <label>Gabaryt
          <select data-label-locker-size>
            <option value="A" ${defaultSize === "A" ? "selected" : ""}>A</option>
            <option value="B" ${defaultSize === "B" ? "selected" : ""}>B</option>
            <option value="C" ${defaultSize === "C" ? "selected" : ""}>C</option>
          </select>
        </label>
      </div>
    `;
  }
  const length = Number($("shipPackageLength")?.value || 20);
  const width = Number($("shipPackageWidth")?.value || 15);
  const height = Number($("shipPackageHeight")?.value || 10);
  const weight = Number($("shipPackageWeight")?.value || 1);
  return `
    <div class="label-package" data-label-mode="COURIER_DIMENSIONS">
      <span class="cell-note">${escapeHtml(method)}</span>
      <div class="package-dimensions">
        <label>Dł. cm<input data-label-length type="number" min="1" step="1" value="${length}" title="Długość cm"></label>
        <label>Szer. cm<input data-label-width type="number" min="1" step="1" value="${width}" title="Szerokość cm"></label>
        <label>Wys. cm<input data-label-height type="number" min="1" step="1" value="${height}" title="Wysokość cm"></label>
        <label>Kg<input data-label-weight type="number" min="0.01" step="0.01" value="${weight}" title="Waga kg"></label>
      </div>
    </div>
  `;
}

function labelPayloadFromRow(row) {
  const packageBox = row?.querySelector(".label-package");
  const mode = packageBox?.dataset.labelMode || "COURIER_DIMENSIONS";
  if (mode === "INPOST_LOCKER") {
    return {
      service: { carrier_mode: "INPOST_LOCKER" },
      package: {
        locker_size: packageBox.querySelector("[data-label-locker-size]")?.value || "B",
        sending_at_point: true,
      },
    };
  }
  const numberValue = (selector, fallback) => Number(packageBox?.querySelector(selector)?.value || fallback);
  return {
    service: { carrier_mode: "COURIER_DIMENSIONS" },
    package: {
      length: numberValue("[data-label-length]", 20),
      width: numberValue("[data-label-width]", 15),
      height: numberValue("[data-label-height]", 10),
      weight: numberValue("[data-label-weight]", 1),
    },
  };
}

async function generateAllegroLabel(orderId, button) {
  const ok = window.confirm("WygenerowaÄ‡ etykietÄ™ Allegro dla tego jednego zamĂłwienia?");
  if (!ok) return;
  button.disabled = true;
  try {
    const result = await api(`/api/allegro/orders/${encodeURIComponent(orderId)}/label`, {
      method: "POST",
      body: JSON.stringify(labelPayloadFromRow(button.closest("tr"))),
    });
    const order = state.allegroOrders.find((row) => row.id === orderId);
    if (order) order.label_url = result.label_url;
    renderAllegroOrders();
    log(`Etykieta gotowa dla zamĂłwienia ${orderId}.`, result);
    if (result.label_url) window.open(result.label_url, "_blank", "noreferrer");
  } catch (error) {
    log("Nie udaĹ‚o siÄ™ wygenerowaÄ‡ etykiety: " + error.message, error.details);
  } finally {
    button.disabled = false;
  }
}

function renderAllegroOrderItems(items) {
  if (!items.length) return "-";
  return items.map((item) => {
    const warehouse = item.warehouse;
    const stockText = warehouse
      ? `mag: ${stockNumber(warehouse.quantity)}, po: ${stockNumber(warehouse.after_issue)}`
      : "brak EAN w magazynie";
    return `
      <div class="order-lines">
        <strong>${escapeHtml(item.name)}</strong>
        <span>${escapeHtml(item.ean || "bez EAN")} Â· ${stockNumber(item.quantity)} szt. Â· ${escapeHtml(stockText)}</span>
      </div>
    `;
  }).join("");
}

function formatIsoDate(value) {
  if (!value) return "-";
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return value;
  return date.toLocaleString("pl-PL");
}

async function saveAllegroQuantity(index, button) {
  const offer = state.allegroOffers[index];
  const input = document.querySelector(`[data-allegro-quantity="${index}"]`);
  const quantity = Number(input.value);
  if (!Number.isInteger(quantity) || quantity < 0) {
    log("Stan Allegro musi byÄ‡ liczbÄ… caĹ‚kowitÄ… od 0 w gĂłrÄ™.");
    return;
  }
  button.disabled = true;
  try {
    const result = await api("/api/stock", {
      method: "POST",
      body: JSON.stringify({ offer_id: offer.id, quantity }),
    });
    offer.stock = quantity;
    renderAllegro();
    log(`Zlecono zmianÄ™ Allegro ${offer.id} na ${quantity} szt.`, result);
  } catch (error) {
    log("Nie udaĹ‚o siÄ™ zmieniÄ‡ Allegro: " + error.message);
  } finally {
    button.disabled = false;
  }
}

async function pollStockEvents() {
  const result = await api("/api/stock/events");
  if (!state.monitorPrimed) {
    state.monitorPrimed = true;
    log("Autoaktualizacja Allegro dziaĹ‚a. Sprawdzam zmiany co 60 sekund.");
    return;
  }
  const changed = (result.changed || []).filter((item) => item.id && item.stock !== undefined && item.stock !== null);
  if (!changed.length) return;

  for (const item of changed) {
      const offer = state.allegroOffers.find((row) => row.id === item.id);
      if (offer) offer.stock = item.stock;
      const warehouseItem = offer ? warehouseForOffer(offer) : warehouseByOfferId(item.id);
      if (warehouseItem) warehouseItem.allegro_stock = item.stock;
    }
  renderAllegro();
  log(`Wykryto zmianÄ™ stanu Allegro: ${changed.length}.`, changed);
}

function stopMonitor() {
  if (!state.monitorTimer) return;
  clearInterval(state.monitorTimer);
  state.monitorTimer = null;
  if (state.allegroReloadTimer) {
    clearInterval(state.allegroReloadTimer);
    state.allegroReloadTimer = null;
  }
  state.monitorPrimed = false;
  setMonitorBadge(false);
}

async function startAllegroAutoSync() {
  if (state.monitorTimer) return;
  setMonitorBadge(true);
  state.monitorPrimed = false;
  await pollStockEvents();
  state.monitorTimer = setInterval(() => {
    pollStockEvents().catch((error) => log("Autoaktualizacja Allegro: " + error.message));
  }, 60000);
  clearInterval(state.allegroReloadTimer);
  state.allegroReloadTimer = setInterval(() => {
    loadAllegro({ silent: true }).catch((error) => log("OdĹ›wieĹĽanie Allegro: " + error.message));
    loadAllegroOrders({ silent: true }).catch((error) => log("OdĹ›wieĹĽanie zamĂłwieĹ„ Allegro: " + error.message));
  }, 60000);
}

function exportWarehouseCsv() {
  const rows = [["ean", "name", "quantity"], ...state.warehouse.map((item) => [item.ean, item.name, item.quantity])];
  const csv = rows.map((row) => row.map(csvCell).join(",")).join("\n");
  const blob = new Blob([csv], { type: "text/csv;charset=utf-8" });
  const url = URL.createObjectURL(blob);
  const link = document.createElement("a");
  link.href = url;
  link.download = "magazyn.csv";
  link.click();
  URL.revokeObjectURL(url);
}

function parseWarehouseCsv(text) {
  const lines = text.split(/\r?\n/).filter((line) => line.trim());
  if (!lines.length) return [];
  const delimiter = lines[0].includes(";") ? ";" : ",";
  const headers = lines[0].split(delimiter).map((h) => h.trim().toLowerCase());
  const eanIndex = headers.findIndex((h) => ["ean", "kod", "barcode"].includes(h));
  const nameIndex = headers.findIndex((h) => ["name", "nazwa", "produkt"].includes(h));
  const quantityIndex = headers.findIndex((h) => ["quantity", "ilosc", "iloĹ›Ä‡", "stan"].includes(h));
  if (eanIndex < 0 || nameIndex < 0 || quantityIndex < 0) {
    throw new Error("CSV magazynu musi mieÄ‡ kolumny ean,name,quantity.");
  }
  return lines.slice(1).map((line) => {
    const cells = line.split(delimiter).map((cell) => cell.trim().replace(/^"|"$/g, ""));
    return {
      ean: cells[eanIndex],
      name: cells[nameIndex],
      quantity: Number(cells[quantityIndex]),
    };
  }).filter((row) => row.ean && row.name && Number.isInteger(row.quantity) && row.quantity >= 0);
}

async function importWarehouseCsv(file) {
  const rows = parseWarehouseCsv(await file.text());
  if (!rows.length) {
    log("CSV magazynu nie zawiera poprawnych pozycji.");
    return;
  }
  for (const row of rows) {
    const item = await api("/api/warehouse/products", {
      method: "POST",
      body: JSON.stringify(row),
    });
    upsertWarehouseItem(item);
  }
  renderWarehouse();
  await loadMovements();
  log(`Zaimportowano do magazynu: ${rows.length} produktĂłw.`);
}

function csvCell(value) {
  const text = String(value ?? "");
  return /[",\n;]/.test(text) ? `"${text.replace(/"/g, '""')}"` : text;
}

function escapeHtml(value) {
  return String(value).replace(/[&<>"']/g, (ch) => ({
    "&": "&amp;",
    "<": "&lt;",
    ">": "&gt;",
    '"': "&quot;",
    "'": "&#039;",
  }[ch]));
}

document.addEventListener("click", (event) => {
  const warehouseIndex = event.target.dataset?.saveWarehouse;
  if (warehouseIndex !== undefined) saveWarehouseQuantity(Number(warehouseIndex), event.target);

  const allegroIndex = event.target.dataset?.saveAllegro;
  if (allegroIndex !== undefined) saveAllegroQuantity(Number(allegroIndex), event.target);

  const receiptIndex = event.target.dataset?.removeReceipt;
  if (receiptIndex !== undefined) {
    state.receipt.splice(Number(receiptIndex), 1);
    renderReceipt();
  }

  const productIndex = event.target.dataset?.openProduct;
  if (productIndex !== undefined) {
    const item = state.warehouse[Number(productIndex)];
    openProductByEan(item.ean).catch((error) => log("Nie udaĹ‚o siÄ™ otworzyÄ‡ kartoteki: " + error.message));
  }
  const orderDraftIndex = event.target.dataset?.removeOrderDraft;
  if (orderDraftIndex !== undefined) {
    state.orderDraft.splice(Number(orderDraftIndex), 1);
    renderOrderDraft();
  }

  const orderIndex = event.target.dataset?.openOrder;
  if (orderIndex !== undefined) {
    openOrder(Number(orderIndex)).catch((error) => log("Nie udaĹ‚o siÄ™ otworzyÄ‡ zamĂłwienia: " + error.message));
  }

  const labelOrderId = event.target.dataset?.generateLabel;
  if (labelOrderId !== undefined) {
    generateAllegroLabel(labelOrderId, event.target);
  }
});

document.querySelectorAll(".tab").forEach((tab) => {
  tab.addEventListener("click", () => switchTab(tab.dataset.tab));
});

$("saveConfig").addEventListener("click", () => saveConfig().catch((e) => log(e.message)));
$("startAuth").addEventListener("click", () => startAuth().catch((e) => log(e.message)));
$("logout").addEventListener("click", () => logout().catch((e) => log(e.message)));
$("clearTestData").addEventListener("click", () => clearTestData().catch((e) => log("Nie udaĹ‚o siÄ™ wyczyĹ›ciÄ‡ danych: " + e.message)));
$("openReceiptPage").addEventListener("click", openReceiptPage);
$("closeReceiptPage").addEventListener("click", closeReceiptPage);
$("closeProductPage").addEventListener("click", closeProductPage);
$("saveProductAllegroLink").addEventListener("click", () => saveProductAllegroLink().catch((e) => log("Nie udaĹ‚o siÄ™ zapisaÄ‡ powiÄ…zania Allegro: " + e.message)));
$("issueProductStock").addEventListener("click", () => issueProductStock().catch((e) => log("Nie udaĹ‚o siÄ™ wydaÄ‡ towaru: " + e.message)));
$("warehouseQuickScan").addEventListener("keydown", (event) => {
  if (event.key === "Enter") {
    event.preventDefault();
    const ean = $("warehouseQuickScan").value.trim();
    $("warehouseQuickScan").value = "";
    openProductByEan(ean).catch((error) => log("Nie znaleziono produktu dla EAN: " + error.message));
  }
});
$("addReceiptItem").addEventListener("click", addReceiptFromForm);
$("receiptEan").addEventListener("keydown", (event) => {
  if (event.key === "Enter") {
    event.preventDefault();
    addReceiptFromForm();
  }
});
$("commitReceipt").addEventListener("click", () => commitReceipt().catch((e) => log("Nie udaĹ‚o siÄ™ zatwierdziÄ‡ przyjÄ™cia: " + e.message)));
$("clearReceipt").addEventListener("click", clearReceipt);
$("loadWarehouse").addEventListener("click", () => loadWarehouse().catch((e) => log(e.message)));
$("exportWarehouseCsv").addEventListener("click", exportWarehouseCsv);
$("warehouseCsvFile").addEventListener("change", (event) => {
  const file = event.target.files[0];
  if (file) importWarehouseCsv(file).catch((e) => log(e.message));
  event.target.value = "";
});
$("addOrderItem").addEventListener("click", addOrderDraftItem);
$("orderItemEan").addEventListener("keydown", (event) => {
  if (event.key === "Enter") {
    event.preventDefault();
    $("orderItemName").focus();
  }
});
$("orderItemName").addEventListener("keydown", (event) => {
  if (event.key === "Enter") {
    event.preventDefault();
    addOrderDraftItem();
  }
});
$("saveOrder").addEventListener("click", () => saveOrder().catch((e) => log("Nie udaĹ‚o siÄ™ zapisaÄ‡ zamĂłwienia: " + e.message)));
$("clearOrderDraft").addEventListener("click", clearOrderDraft);
$("loadOrders").addEventListener("click", () => loadOrders().catch((e) => log(e.message)));
$("closeOrderDetail").addEventListener("click", closeOrderDetail);
$("receiveOrderItems").addEventListener("click", () => receiveOrderItems().catch((e) => log("Nie udaĹ‚o siÄ™ przyjÄ…Ä‡ zamĂłwienia: " + e.message)));
$("loadAllegro").addEventListener("click", () => loadAllegro().catch((e) => log(e.message)));
$("loadAllegroOrders").addEventListener("click", () => loadAllegroOrders().catch((e) => log("Nie udaĹ‚o siÄ™ pobraÄ‡ zamĂłwieĹ„ Allegro: " + e.message)));
$("checkDeliveryServices").addEventListener("click", () => checkDeliveryServices().catch((e) => log("Nie udaĹ‚o siÄ™ sprawdziÄ‡ usĹ‚ug dostawy: " + e.message)));
$("saveShippingSettings").addEventListener("click", () => saveShippingSettings().catch((e) => log("Nie udaĹ‚o siÄ™ zapisaÄ‡ ustawieĹ„ etykiet: " + e.message)));
$("loginForm").addEventListener("submit", submitProgramLogin);
$("appLogout").addEventListener("click", () => logoutProgram().catch((e) => log(e.message)));

setMonitorBadge(false);
renderReceipt();
initializeApp().catch((e) => showLogin(false, e.message));


