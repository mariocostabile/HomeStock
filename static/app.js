const $ = id => document.getElementById(id);
const base = document.currentScript.src;
const MAX = 9999;

// --- ACCESSO ---

function say(text, isError = false) {
  $("message").textContent = text;
  $("message").classList.toggle("error", isError);
}

function show(view, message = "") {
  for (const id of ["login", "choose", "home"]) $(id).hidden = id !== view;
  if (view !== "home") {
    $("title").textContent = document.title = "HomeStock";
    $("back").hidden = $("where").hidden = $("logout").hidden = true;
  }
  say(message, true);
}

// group: ID del gruppo, null per l'inventario personale
async function call(path, data, group = state?.group ?? null) {
  try {
    const response = await fetch(new URL("api/" + path + (group === null ? "" : "?group=" + group), base), data && {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(data),
    });
    const result = await response.json();
    return response.ok ? result : { error: result.error, status: response.status };
  } catch {
    return { error: "HomeStock non risponde. Riprova tra poco." };
  }
}

function onSubmit(form, send) {
  form.addEventListener("submit", async event => {
    event.preventDefault();
    const button = form.querySelector("button");
    button.disabled = true;
    const result = await send(Object.fromEntries(new FormData(form)));
    if (result.error) {
      say(result.error, true);
    } else {
      form.reset();
      await load();
    }
    button.disabled = false;
  });
}

// Solo un aiuto mentre si scrive: decide il server, in accounts.password_problem
const rules = {
  length: password => [...password].length >= 12,
  upper: password => /\p{Lu}/u.test(password),
  lower: password => /\p{Ll}/u.test(password),
  digit: password => /\p{Nd}/u.test(password),
  sign: password => /[^\p{L}\p{N}]/u.test(password),
  same: (password, repeat) => password !== "" && password === repeat,
};

$("choose").addEventListener("input", () => {
  const { password, repeat } = $("choose").elements;
  for (const item of $("rules").children) {
    item.classList.toggle("ok", rules[item.dataset.rule](password.value, repeat.value));
  }
});

// --- DATI ---

let state = null;      // inventario mandato dal server. state.group dice di chi è
let origin = "";       // elenco da cui si è aperto un prodotto, per tornarci
let notice = "";       // messaggio da mostrare nella prossima schermata
let waiting = 0;       // modifiche non ancora confermate dal server
let queue = Promise.resolve();

// L'ultimo inventario aperto, per ritrovarlo dopo l'accesso o riaprendo l'app
const saved = () => localStorage.getItem("group");
const remember = group => group === null ? localStorage.removeItem("group") : localStorage.setItem("group", group);

async function load() {
  const before = state?.group;
  const group = state ? state.group : saved();
  if (!state && group !== null) say("Apro l'inventario del gruppo…");
  const result = await call("inventory", undefined, group);
  if (result.status === 401) return show("login");
  if (state?.group !== before) return;  // nel frattempo si è aperto un altro inventario
  if (result.error && group !== null && (!state || result.status === 403)) {
    if (result.status === 403) remember(null);
    const own = await call("inventory", undefined, null);
    if (!own.error) {
      state = own;
      show("home");
      return go("#/", result.error);
    }
  }
  if (result.error) return state ? say(result.error, true) : show("", result.error);
  if (waiting) return;
  state = result;
  if ($("home").hidden) {
    show("home");
    render();
  } else {
    refresh();
  }
}

// In coda dopo le modifiche in corso, che riguardano l'inventario di prima
function openInventory(group) {
  say("Apro l'inventario…");
  queue = queue.then(async () => {
    const result = await call("inventory", undefined, group);
    if (result.status === 401) return show("login", result.error);
    if (result.error) {
      render();
      return say(result.error, true);
    }
    remember(group);
    state = result;
    go("#/");
  });
}

// Le modifiche partono una alla volta, nell'ordine in cui si toccano i bottoni
function act(path, data) {
  say("");
  waiting++;
  const group = state.group;
  const result = queue.then(() => call(path, data, group)).then(async result => {
    waiting--;
    if (result.status === 401) show("login", result.error);
    else if (result.error) {
      await load();
      say(result.error, true);
    } else if (!waiting && result.group === state?.group) {
      state = result;
      setTimeout(refresh);  // dopo l'eventuale go() di chi ha chiamato: la schermata attuale può non esistere più
    }
    return !result.error;
  });
  queue = result;
  return result;
}

function go(hash, message = "") {
  notice = message;
  if (location.hash === hash) navigate();
  else location.replace(hash);
}

// --- PEZZI DELLE SCHERMATE ---
// I nomi li scrivono gli utenti: entrano sempre come testo, mai come HTML

function el(tag, props = {}, ...children) {
  const node = Object.assign(document.createElement(tag), props);
  node.append(...children.flat().filter(child => child !== null));
  return node;
}

const button = (text, onclick, className = "") => el("button", { type: "button", onclick, className }, text);
const link = (text, href, className = "") => el("a", { href, className: "button " + className }, text);
const list = rows => el("ul", { className: "list" }, rows.map(row => el("li", {}, row)));

function row(icon, name, value, href, label = "") {
  const mark = el("span", {}, icon);
  mark.setAttribute("role", "img");
  mark.setAttribute("aria-label", label);
  if (!label) mark.setAttribute("aria-hidden", "true");
  return el("a", { href }, mark, el("span", { className: "name" }, name), el("span", { className: "value" }, value));
}

function status({ quantity, minimum }) {
  if (quantity < minimum) return ["🔴", "Da comprare"];
  if (quantity === minimum) return ["🟡", "Al minimo"];
  return ["🟢", "Ne hai abbastanza"];
}

const productRow = product => row(status(product)[0], product.name, `${product.quantity} (Min: ${product.minimum})`,
  "#/product/" + product.id, status(product)[1]);

const field = (label, props) => el("label", {}, label, el("input", { autocomplete: "off", required: true, ...props }));
const nameField = (label, value = "") => field(label, { id: "name", name: "name", maxLength: 50, defaultValue: value });
const numberField = (label, name) => field(label, { name, inputMode: "numeric", pattern: "[0-9]{1,4}", defaultValue: "1",
  title: `Un numero intero da 0 a ${MAX}` });

function form(label, fields, send) {
  const submit = el("button", { className: "main" }, label);
  const node = el("form", {}, fields, submit);
  node.addEventListener("submit", async event => {
    event.preventDefault();
    submit.disabled = true;
    await send(Object.fromEntries(new FormData(node)));
    submit.disabled = false;
  });
  return node;
}

function stepper(product, name, label) {
  const send = (path, data) => act(path, { id: String(product.id), field: name, ...data });
  const input = el("input", { id: name, inputMode: "numeric", autocomplete: "off", maxLength: 4, value: product[name] });
  input.setAttribute("aria-label", label);
  input.addEventListener("focus", () => input.select());
  input.addEventListener("keydown", event => { if (event.key === "Enter") input.blur(); });
  input.addEventListener("change", () => {
    const value = input.value.trim();
    if (/^[0-9]{1,4}$/.test(value)) find("products", product.id)[name] = Number(value);
    send("product/set", { value });
  });
  const step = delta => {
    if (typing()) document.activeElement.blur();  // prima si salva il numero che si stava scrivendo
    const current = find("products", product.id);
    current[name] = Math.min(Math.max(current[name] + delta, 0), MAX);
    render();
    send("product/step", { step: String(delta) });
  };
  const change = (text, id, title, delta) => {
    const node = button(text, () => step(delta));
    node.id = id;
    node.setAttribute("aria-label", title);
    return node;
  };
  return el("div", { className: "stepper" }, label, el("div", {},
    change("−", name + "-less", `${label}: uno in meno`, -1), input, change("+", name + "-more", `${label}: uno in più`, 1)));
}

function sendButtons(name) {
  const { text, whatsapp } = state.send[name];
  const copy = async () => {
    try {
      await navigator.clipboard.writeText(text);
      say("Lista copiata: è troppo lunga per il link. Incollala tu su WhatsApp.");
    } catch {
      say("La lista è troppo lunga per WhatsApp. Usa Invia su Telegram.", true);
    }
  };
  const chat = link("💬 Invia su WhatsApp", whatsapp);
  chat.target = "_blank";
  chat.rel = "noopener noreferrer";
  return [
    button("📤 Invia su Telegram", async () => {
      if (await act("send", { list: name })) say(`La lista arriva ${state.group === null ? "su Telegram" : "nel gruppo su Telegram"} tra qualche secondo.`);
    }),
    whatsapp ? chat : button("💬 Invia su WhatsApp", copy),
  ];
}

// --- SCHERMATE ---
// Ognuna restituisce titolo, indirizzo del tasto Indietro e contenuto; null se ciò che mostrava non esiste più

const find = (kind, id) => state[kind].find(item => String(item.id) === String(id));
const inCategory = id => state.products.filter(product => String(product.category ?? "none") === String(id));

function products(id) {
  if (!state.categories.length && !state.products.length) {
    return ["Gestisci Prodotti", "#/", el("p", {}, 'Per iniziare crea una categoria, ad esempio "Frigo" o "Bagno".'),
      link("➕ Nuova categoria", "#/categories", "main")];
  }
  const add = to => state.categories.length ? link("➕ Aggiungi prodotto", "#/add" + to, "main") : null;
  if (!id) {
    const orphans = inCategory("none").length;
    return ["Gestisci Prodotti", "#/", add(""), list([
      ...orphans ? [row("⚠️", "Senza Categoria", orphans, "#/products/none")] : [],
      ...state.categories.map(({ id, name }) => row("📂", name, inCategory(id).length, "#/products/" + id)),
    ])];
  }
  const category = id === "none" ? { name: "Senza Categoria" } : find("categories", id);
  if (!category) return null;
  origin = location.hash;
  const rows = inCategory(id).map(productRow);
  return [category.name, "#/products", add(id === "none" ? "" : "/" + id),
    rows.length ? list(rows) : el("p", { className: "soft" }, "Nessun prodotto.")];
}

function add(id) {
  if (!state.categories.length) return null;
  const choice = el("select", { name: "category" }, state.categories.map(category =>
    el("option", { value: category.id, defaultSelected: String(category.id) === id }, category.name)));
  return ["Aggiungi prodotto", "#/products" + (id ? "/" + id : ""),
    form("Aggiungi", [nameField("Nome"), el("label", {}, "Categoria", choice), numberField("Quantità", "quantity"),
      numberField("Minimo da tenere in casa", "minimum")], async data => {
      if (await act("product/add", data)) go("#/products/" + data.category, `✅ ${data.name.trim()} aggiunto.`);
    })];
}

function product(id, action) {
  const item = find("products", id);
  if (!item) return null;
  const here = "#/product/" + id;
  if (action === "rename") {
    return ["Rinomina prodotto", here, form("Salva", [nameField("Nome", item.name)], async ({ name }) => {
      if (await act("product/rename", { id, name })) go(here);
    })];
  }
  if (action === "move") {
    return ["Sposta in Categoria", here, el("p", {}, `Dove vuoi spostare ${item.name}?`),
      state.categories.filter(category => category.id !== item.category).map(category =>
        button("📂 " + category.name, async () => {
          if (await act("product/move", { id, category: String(category.id) })) go(here, `✅ Spostato in ${category.name}.`);
        })), link("Annulla", here)];
  }
  const back = origin || "#/products/" + (item.category ?? "none");
  if (action === "delete") {
    return [`Eliminare ${item.name}?`, here, link("Annulla", here), button("🗑️ Sì, elimina", async () => {
      if (await act("product/delete", { id })) go(back, `🗑️ ${item.name} eliminato.`);
    }, "danger")];
  }
  const category = find("categories", item.category);
  const [icon, label] = status(item);
  return [item.name, back, el("p", {}, `${icon} ${label}`, el("br"),
    el("span", { className: "soft" }, category ? "📂 " + category.name : "⚠️ Senza Categoria")),
    stepper(item, "quantity", "Quantità"), stepper(item, "minimum", "Minimo"),
    link("✏️ Rinomina", here + "/rename"),
    state.categories.some(({ id }) => id !== item.category) ? link("📂 Sposta in Categoria", here + "/move") : null,
    link("🗑️ Elimina Prodotto", here + "/delete", "danger")];
}

function categories() {
  return ["Gestisci Categorie", "#/",
    form("Aggiungi", [nameField("➕ Nuova categoria")], async ({ name }) => {
      if (await act("category/add", { name })) go("#/categories", `✅ ${name.trim()} creata.`);
    }),
    state.categories.length ? el("h2", {}, "Tocca una categoria per rinominarla o eliminarla") : null,
    state.categories.length ? list(state.categories.map(({ id, name }) =>
      row("📂", name, inCategory(id).length, "#/category/" + id))) : null];
}

function category(id, action) {
  const item = find("categories", id);
  if (!item) return null;
  const here = "#/category/" + id;
  const count = inCategory(id).length;
  if (action === "delete") {
    return [`Eliminare ${item.name}?`, here,
      count ? el("p", {}, `Prodotti che finiranno in "Senza Categoria": ${count}`) : null, link("Annulla", here),
      button("🗑️ Sì, elimina", async () => {
        if (await act("category/delete", { id })) go("#/categories", `🗑️ ${item.name} eliminata.`);
      }, "danger")];
  }
  return [item.name, "#/categories",
    form("Rinomina", [nameField("Nome", item.name)], async ({ name }) => {
      if (await act("category/rename", { id, name })) go("#/categories", "✅ Categoria rinominata.");
    }),
    link("🗑️ Elimina", here + "/delete", "danger")];
}

function shopping() {
  origin = location.hash;
  const low = state.products.filter(({ quantity, minimum }) => quantity < minimum);
  const edge = state.products.filter(({ quantity, minimum }) => quantity === minimum);
  if (!low.length && !edge.length) return ["Lista della Spesa", "#/", el("p", {}, "🎉 Ottimo! Hai tutto quello che ti serve.")];
  return ["Lista della Spesa", "#/",
    low.length ? [el("h2", {}, "🔴 Da comprare"), list(low.map(productRow))] : null,
    edge.length ? [el("h2", {}, "🟡 Al minimo"), list(edge.map(productRow))] : null,
    sendButtons("shopping")];
}

let searched = "";

function inventory() {
  origin = location.hash;
  if (!state.products.length) return ["Inventario Completo", "#/", el("p", {}, "📦 Nessun prodotto trovato. Inizia ad aggiungere qualcosa!")];
  const results = el("div");
  const fill = () => {
    const matches = ({ name }) => name.toLowerCase().includes(searched.trim().toLowerCase());
    const groups = [{ id: "none", name: "Senza Categoria" }, ...state.categories]
      .map(({ id, name }) => [name, inCategory(id).filter(matches)]).filter(([, found]) => found.length);
    results.replaceChildren(...groups.length
      ? groups.flatMap(([name, found]) => [el("h2", {}, "📂 " + name), list(found.map(productRow))])
      : [el("p", { className: "soft" }, "Nessun prodotto trovato.")]);
  };
  const search = field("Cerca", { id: "search", type: "search", value: searched, required: false });
  search.addEventListener("input", event => { searched = event.target.value; fill(); });
  fill();
  return ["Inventario Completo", "#/", search, results, sendButtons("inventory")];
}

function menu() {
  origin = "";
  searched = "";
  const tile = (icon, text, href) => {
    const mark = el("span", {}, icon);
    mark.setAttribute("aria-hidden", "true");
    return el("a", { href, className: "tile" }, mark, text);
  };
  return ["HomeStock", "", state.groups.length ? inventoryChoice() : null, el("nav", { className: "tiles" },
    tile("🛒", "Gestisci Prodotti", "#/products"), tile("📂", "Gestisci Categorie", "#/categories"),
    tile("🚨", "Lista della Spesa", "#/shopping"), tile("📋", "Inventario Completo", "#/inventory")),
    el("p", { className: "soft" }, state.group === null ? "Il tuo inventario personale. ID " + state.id
      : "Inventario del gruppo: lo vedono e lo modificano tutti i membri."),
    installer ? button("📲 Installa HomeStock", async () => {
      installer.prompt();
      await installer.userChoice;
      installer = null;  // il browser permette di chiederlo una volta sola
      refresh();
    }) : null];
}

function inventoryChoice() {
  const option = (value, text) => el("option", { value, defaultSelected: String(state.group ?? "") === value }, text);
  const choice = el("select", { id: "inventory" }, option("", "🏠 Personale"),
    state.groups.map(({ id, title }) => option(String(id), "👥 " + title)));
  choice.addEventListener("change", () => {
    choice.disabled = true;
    openInventory(choice.value || null);
  });
  return el("label", {}, "Inventario", choice);
}

// Il browser avvisa se HomeStock si può installare come applicazione
let installer = null;
addEventListener("beforeinstallprompt", event => {
  event.preventDefault();
  installer = event;
  if (state) refresh();
});

const screens = { products, add, product, categories, category, shopping, inventory };

function render() {
  const [, name, id, action] = location.hash.split("/");
  const screen = Object.hasOwn(screens, name ?? "") ? screens[name](id, action) : menu();
  if (!screen) return go("#/", notice);
  const [title, back, ...content] = screen;
  const focused = $("home").contains(document.activeElement) ? document.activeElement.id : "";
  $("title").textContent = title;
  document.title = back ? `${title} · HomeStock` : title;
  $("back").hidden = !back;
  $("back").href = back;
  // Nel menu lo dice già la scelta dell'inventario
  $("where").hidden = !back || state.group === null;
  $("where").textContent = "👥 " + (state.groups.find(({ id }) => id === state.group)?.title ?? "Gruppo");
  $("logout").hidden = Boolean(back);
  $("home").replaceChildren(...content.flat(Infinity).filter(node => node !== null));
  if (focused) $(focused)?.focus({ preventScroll: true });
}

// Il bottone del bot nel gruppo porta a #/group/ID
function groupLink() {
  const [, name, group] = location.hash.split("/");
  if (name !== "group") return false;
  history.replaceState(null, "", "#/");
  if (state) openInventory(group);
  else remember(group);
  return true;
}

function navigate() {
  if (groupLink() || !state || $("home").hidden) return;
  render();
  say(notice);
  notice = "";
  scrollTo(0, 0);
  $("title").focus({ preventScroll: true });
}

addEventListener("hashchange", navigate);

// Ridisegnare mentre si scrive o si tiene premuto un bottone farebbe perdere il testo o il tocco: si aspetta
let held = false, stale = false;
const typing = () => $("home").contains(document.activeElement) && document.activeElement.matches("input, select");

function refresh() {
  if ($("home").querySelector("form")) return;  // perderebbe ciò che si è scritto: i dati nuovi alla prossima schermata
  stale = held || typing();
  if (!stale && !$("home").hidden) render();
}

const later = () => setTimeout(() => {
  if (stale) refresh();
});
addEventListener("pointerdown", () => { held = true; });
for (const event of ["pointerup", "pointercancel"]) addEventListener(event, () => { setTimeout(() => { held = false; }); later(); });
$("home").addEventListener("focusout", later);

// Tornando alla pagina si vedono anche le modifiche fatte dal bot
document.addEventListener("visibilitychange", () => {
  if (!document.hidden && state && !$("home").hidden && !waiting) load();
});

// --- AVVIO ---

// Il link del bot è .../#ID.segreto: ciò che segue # non arriva al server, e qui sparisce dalla cronologia
const [id, token] = location.hash.startsWith("#/") ? [] : location.hash.slice(1).split(".");
if (token) history.replaceState(null, "", location.pathname);

onSubmit($("login"), ({ id, password }) => call("login", { id, password }));
onSubmit($("choose"), ({ password, repeat }) =>
  password === repeat ? call("password", { token, password }) : { error: "Le due password sono diverse." });

$("logout").addEventListener("click", async () => {
  const result = await call("logout", {});
  if (result.error) return say(result.error, true);
  state = null;
  remember(null);
  $("home").replaceChildren();
  show("login");
});

if (token) {
  $("choose").elements.id.value = id;
  show("choose");
} else {
  groupLink();
  load();
}
