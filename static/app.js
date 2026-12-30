const $ = id => document.getElementById(id);
const base = document.currentScript.src;
const MAX = 9999;
const FOLLOW = 5000;       // ogni quanto si aggiorna il tablet in cucina
const IDLE = 2 * 60 * 1000;  // dopo quanto torna ai prodotti

// --- ACCESSO ---

function say(text, isError = false) {
  $("message").textContent = text;
  $("message").classList.toggle("error", isError);
}

// Prima di entrare le impostazioni non ci sono: lo stile si sceglie anche qui
function drawStyles() {
  const list = $("restyle").querySelector("div");
  list.replaceChildren(...swatches(name => {
    setLook({ style: name });
    play("ok");
    for (const node of list.children) node.setAttribute("aria-pressed", String(node.dataset.style === name));
  }));
}

$("restyle").addEventListener("toggle", () => $("restyle").scrollIntoView({ block: "nearest" }));

function show(view, message = "") {
  for (const id of ["login", "choose", "home"]) $(id).hidden = id !== view;
  document.body.dataset.view = view;
  $("restyle").hidden = !["login", "choose"].includes(view);
  drawStyles();
  if (view !== "home") {
    $("title").textContent = document.title = "HomeStock";
    $("back").hidden = $("where").hidden = $("inventories").hidden = true;
    $("logout").hidden = view !== "";  // se l'inventario non si apre si può sempre uscire
  }
  $("rail").hidden = view !== "home" || !look.kitchen;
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
    const button = form.querySelector("button:not(.eye)");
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

function reveal(eye, visible) {
  eye.parentNode.querySelector("input").type = visible ? "text" : "password";
  eye.textContent = visible ? "🙈" : "👁️";
  eye.setAttribute("aria-pressed", String(visible));
}

// Quando si invia la password torna nascosta: sul tablet in cucina la vedrebbe chi passa
for (const eye of document.querySelectorAll(".eye")) {
  eye.addEventListener("click", () => reveal(eye, eye.getAttribute("aria-pressed") === "false"));
  eye.form.addEventListener("submit", () => reveal(eye, false));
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
let changes = 0;       // modifiche fatte da quando si è aperta la pagina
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
  // Il tablet in cucina aspetta il suo gruppo: l'inventario personale lo cambierebbero gli altri senza accorgersene
  if (result.error && group !== null && (result.status === 403 || !state && !look.kitchen)) {
    if (result.status === 403) remember(null);
    const own = await call("inventory", undefined, null);
    if (!own.error) {
      state = own;
      show("home");
      return go("#/", result.error);
    }
  }
  if (result.error && state && !(state.locked && result.status === 403)) return say(result.error, true);
  if (result.error) {
    state = null;
    show("", result.error);
    return setTimeout(load, FOLLOW);
  }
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
function openInventory(group, hash = "#/") {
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
    go(hash);
  });
}

// Le modifiche partono una alla volta, nell'ordine in cui si toccano i bottoni
function act(path, data) {
  say("");
  waiting++;
  changes++;
  const group = state.group;
  const result = queue.then(() => call(path, data, group)).then(async result => {
    waiting--;
    if (result.error) play("no");
    else if (path !== "product/step") play("ok");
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

function row(icon, name, value, href, label = "", className = "") {
  const mark = el("span", {}, icon);
  mark.setAttribute("role", "img");
  mark.setAttribute("aria-label", label);
  if (!label) mark.setAttribute("aria-hidden", "true");
  return el("a", { href, className }, mark, el("span", { className: "name" }, name), el("span", { className: "value" }, value));
}

function status({ quantity, minimum }) {
  if (quantity < minimum) return ["🔴", "Da comprare", "low"];
  if (quantity === minimum) return ["🟡", "Al minimo", "edge"];
  return ["🟢", "Ne hai abbastanza", "full"];
}

// Quanto è piena la barra: un quarto al minimo, piena con quattro volte tanto. Mai del tutto vuota, così il rosso si vede
const level = ({ quantity, minimum }) => minimum ? Math.min(Math.max(quantity / (4 * minimum), .04), 1) : quantity ? 1 : .04;

function fill(product) {
  const node = el("span", { className: "fill" });
  node.setAttribute("aria-hidden", "true");
  node.style.setProperty("--level", level(product));
  return node;
}

function productRow(product) {
  const node = row(status(product)[0], product.name, `${product.quantity} (Min: ${product.minimum})`,
  "#/product/" + product.id, ...status(product).slice(1));
  node.prepend(fill(product));
  node.dataset.key = product.id;
  return node;
}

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

// Nella modalità Tablet in cucina i numeri hanno − e + anche nei moduli, per non aprire la tastiera
function countField(label, name) {
  const node = numberField(label, name);
  if (!look.kitchen) return node;
  const input = node.querySelector("input");
  input.setAttribute("aria-label", label);
  const change = (text, title, delta) => {
    const node = button(text, () => {
      input.value = Math.min(Math.max((Number(input.value) || 0) + delta, 0), MAX);
      play(delta > 0 ? "more" : "less");
    });
    node.setAttribute("aria-label", `${label}: ${title}`);
    return node;
  };
  return el("div", { className: "stepper" }, label,
    el("div", {}, change("−", "uno in meno", -1), input, change("+", "uno in più", 1)));
}

function stepButton(product, name, label, delta, id) {
  const node = button(delta > 0 ? "+" : "−", () => {
    if (typing()) document.activeElement.blur();  // prima si salva il numero che si stava scrivendo
    const current = find("products", product.id);
    current[name] = Math.min(Math.max(current[name] + delta, 0), MAX);
    play(delta > 0 ? "more" : "less");
    render();
    act("product/step", { id: String(product.id), field: name, step: String(delta) });
  }, delta > 0 ? "more" : "less");
  node.id = id;
  node.setAttribute("aria-label", `${label}: uno in ${delta > 0 ? "più" : "meno"}`);
  return node;
}

function stepper(product, name, label) {
  const input = el("input", { id: name, inputMode: "numeric", autocomplete: "off", maxLength: 4, value: product[name] });
  input.setAttribute("aria-label", label);
  input.addEventListener("focus", () => input.select());
  input.addEventListener("keydown", event => { if (event.key === "Enter") input.blur(); });
  input.addEventListener("change", () => {
    const value = input.value.trim();
    if (/^[0-9]{1,4}$/.test(value)) find("products", product.id)[name] = Number(value);
    act("product/set", { id: String(product.id), field: name, value });
  });
  return el("div", { className: "stepper" }, label, el("div", {},
    stepButton(product, name, label, -1, name + "-less"),
    look.kitchen ? padLink(product, name, label) : input,
    stepButton(product, name, label, 1, name + "-more")));
}

function sendButtons(name, what = "") {
  const { text, whatsapp } = state.send[name];
  const copy = async () => {
    try {
      await navigator.clipboard.writeText(text);
      say("Lista copiata: è troppo lunga per il link. Incollala tu su WhatsApp.");
    } catch {
      say("La lista è troppo lunga per WhatsApp. Usa Invia su Telegram.", true);
    }
  };
  const chat = link(`💬 Invia ${what}su WhatsApp`, whatsapp);
  chat.target = "_blank";
  chat.rel = "noopener noreferrer";
  return el("div", { className: "actions" },
    button(`📤 Invia ${what}su Telegram`, async () => {
      if (await act("send", { list: name })) say(`La lista arriva ${state.group === null ? "su Telegram" : "nel gruppo su Telegram"} tra qualche secondo.`);
    }, "button"),
    whatsapp ? chat : button(`💬 Invia ${what}su WhatsApp`, copy, "button"));
}

// --- SCHERMATE ---
// Ognuna restituisce titolo, indirizzo del tasto Indietro e contenuto; null se ciò che mostrava non esiste più

const find = (kind, id) => state[kind].find(item => String(item.id) === String(id));
const inCategory = id => state.products.filter(product => String(product.category ?? "none") === String(id));

function products(id) {
  if (look.kitchen && (state.categories.length || state.products.length)) return board(id);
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
    form("Aggiungi", [el("div", { className: "pair" }, nameField("Nome"), el("label", {}, "Categoria", choice)),
      el("div", { className: "pair" }, countField("Quantità", "quantity"), countField("Minimo da tenere in casa", "minimum"))], async data => {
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
  if (["quantity", "minimum"].includes(action)) return keypad(item, action, ["", "#/"].includes(previous) ? "#/products" : previous);
  const back = origin || "#/products/" + (item.category ?? "none");
  if (action === "delete") {
    return [`Eliminare ${item.name}?`, here, link("Annulla", here), button("🗑️ Sì, elimina", async () => {
      if (await act("product/delete", { id })) go(back, `🗑️ ${item.name} eliminato.`);
    }, "danger")];
  }
  const category = find("categories", item.category);
  const [icon, label, amount] = status(item);
  return [item.name, back, el("p", {}, `${icon} ${label}`, el("br"),
    el("span", { className: "soft" }, category ? "📂 " + category.name : "⚠️ Senza Categoria")),
    el("div", { className: "bar " + amount }, fill(item)),
    el("div", { className: "pair" }, stepper(item, "quantity", "Quantità"), stepper(item, "minimum", "Minimo")),
    el("div", { className: "actions" }, link("✏️ Rinomina", here + "/rename"),
      state.categories.some(({ id }) => id !== item.category) ? link("📂 Sposta in Categoria", here + "/move") : null,
      link("🗑️ Elimina Prodotto", here + "/delete", "danger"))];
}

function categories() {
  return ["Gestisci Categorie", look.kitchen ? "#/products" : "#/",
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
  if (look.kitchen) {
    // Chi viene rifornito resta al suo posto finché si è qui: se sparisse, il tocco dopo finirebbe su un altro prodotto
    for (const { id } of [...low, ...edge]) listed.add(id);
    const items = [...listed].map(id => find("products", id)).filter(Boolean);
    if (items.length) return ["Lista della Spesa", "#/", cards(items), sendButtons("shopping")];
  }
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
  const results = el("div", { id: "results" });
  const show = look.kitchen ? cards : found => list(found.map(productRow));
  const search = field(look.kitchen ? "Nome del prodotto" : "Cerca", { id: "search", type: "search", value: searched, required: false });
  const update = target => {
    const matches = ({ name }) => name.toLowerCase().includes(searched.trim().toLowerCase());
    const groups = [{ id: "none", name: "Senza Categoria" }, ...state.categories]
      .map(({ id, name }) => [name, inCategory(id).filter(matches)]).filter(([, found]) => found.length);
    target.replaceChildren(...groups.length
      ? groups.flatMap(([name, found]) => [el("h2", {}, "📂 " + name), show(found)])
      : [el("p", { className: "soft" }, "Nessun prodotto trovato.")]);
  };
  search.addEventListener("input", event => { searched = event.target.value; update($("results")); });
  update(results);
  return [look.kitchen ? "Cerca" : "Inventario Completo", "#/", search, results,
    look.kitchen ? null : sendButtons("inventory")];  // manda tutto, non ciò che si è cercato: sul tablet sta in Altro
}

// --- TABLET IN CUCINA ---
// Uno schermo fisso: tutti i prodotti a portata di dito e gli stessi comandi della modalità normale

let previous = "";           // schermata da cui si arriva
const listed = new Set();    // prodotti mostrati nella lista della spesa da quando la si è aperta

function padLink(product, name, label, ...more) {
  const node = el("a", { href: `#/product/${product.id}/${name}`, className: "number" }, String(product[name]), ...more);
  node.setAttribute("aria-label", `${label}: ${product[name]}. Tocca per scriverla`);
  node.toggleAttribute("data-long", product[name] > 99);
  return node;
}

function card(product) {
  const [, label, state] = status(product);
  const node = el("li", { className: "card " + state }, fill(product),
    el("a", { href: "#/product/" + product.id, className: "name" }, el("span", {}, product.name), el("small", {}, label)),
    stepButton(product, "quantity", product.name, -1, "less-" + product.id),
    padLink(product, "quantity", `${product.name}, quantità`, el("small", {}, `min ${product.minimum}`)),
    stepButton(product, "quantity", product.name, 1, "more-" + product.id));
  node.dataset.key = product.id;
  return node;
}

const cards = items => el("ul", { className: "cards" }, items.map(card));

function board(id) {
  const items = id ? inCategory(id) : state.products;
  if (id && id !== "none" && !find("categories", id)) return null;
  origin = "#/products" + (id ? "/" + id : "");
  const chip = (text, href, className = "") => {
    const node = link(text, href, className);
    if (href === origin) node.setAttribute("aria-current", "true");
    return node;
  };
  const edit = chip("✏️ Modifica", "#/categories");
  edit.setAttribute("aria-label", "Modifica categorie");
  return ["Prodotti", "", el("div", { className: "chips" },
    state.categories.length ? chip("➕ Nuovo", "#/add" + (id && id !== "none" ? "/" + id : ""), "main") : null,
    chip("Tutto", "#/products"),
    inCategory("none").length ? chip("⚠️ Senza Categoria", "#/products/none") : null,
    state.categories.map(({ id, name }) => chip(name, "#/products/" + id)), edit),
    items.length ? cards(items) : el("p", { className: "soft" }, "Nessun prodotto.")];
}

function keypad(product, name, back) {
  const label = name === "quantity" ? "quantità" : "minimo";
  // inputMode none: si può usare una tastiera vera, ma quella del tablet non copre lo schermo
  const input = el("input", { id: "typed", inputMode: "none", autocomplete: "off", maxLength: 4, placeholder: product[name] });
  input.setAttribute("aria-label", `${product.name}, ${label}`);
  const key = (text, onclick) => button(text, () => { onclick(); play("more"); });
  const erase = key("⌫", () => { input.value = input.value.slice(0, -1); });
  erase.setAttribute("aria-label", "Cancella l'ultima cifra");
  const node = form("OK", [], async () => {
    const value = input.value.trim();
    if (!value || await act("product/set", { id: String(product.id), field: name, value })) go(back);
  });
  const digit = number => key(String(number), () => { input.value = (input.value + number).slice(0, 4); });
  node.className = "keypad";
  node.prepend(input, ...[1, 2, 3, 4, 5, 6, 7, 8, 9].map(digit), erase, digit(0));
  return [`${product.name}: ${label}`, back, node];
}

function more() {
  origin = "";
  return ["Altro", "", settings(),
    sendButtons("inventory", "tutto l'inventario "), installButton()];
}

// --- PERSONALIZZAZIONE ---

// Disegni fissi, scritti qui: è l'unico HTML inserito come tale
const ICONS = {
  phone: '<rect x="6.5" y="2.5" width="11" height="19" rx="2.6"/><path d="M10.8 18.2h2.4"/>',
  tablet: '<rect x="2.5" y="5" width="19" height="13" rx="2.4"/><path d="M9 21.3h6"/>',
  sound: '<path d="M4 9.5v5h3.5L12 18.5v-13L7.5 9.5z" fill="currentColor"/><path d="M15.5 9a4.2 4.2 0 0 1 0 6M18.2 6.5a7.8 7.8 0 0 1 0 11"/>',
  mute: '<path d="M4 9.5v5h3.5L12 18.5v-13L7.5 9.5z" fill="currentColor"/><path d="M16 9.5l5 5M21 9.5l-5 5"/>',
};

// Il testo dice cosa succede toccando, now e il pallino com'è adesso
function toggle(id, action, now, on, [offIcon, onIcon], change) {
  const knob = el("span", { className: "knob" });
  knob.innerHTML = `<svg viewBox="0 0 24 24" aria-hidden="true">${ICONS[on ? onIcon : offIcon]}</svg>`;
  const node = el("button", { type: "button", id, className: "toggle", onclick: () => change(!on) },
    el("span", {}, action, el("small", {}, "Ora: " + now)), el("span", { className: "track" }, knob));
  node.toggleAttribute("data-on", on);
  return node;
}

function change(changes) {
  setLook(changes);
  play("ok");
  render();
}

function settings() {
  return el("div", { className: "settings" },
    toggle("kitchen", look.kitchen ? "Torna alla modalità normale" : "Usa come tablet in cucina",
      look.kitchen ? "tablet in cucina" : "modalità normale", look.kitchen,
      ["phone", "tablet"], kitchen => {
        setLook({ kitchen });
        play("ok");
        keepAwake();
        show("home");
        // Si resta davanti alle impostazioni, che nelle due modalità stanno in schermate diverse
        history.replaceState(null, "", kitchen ? "#/more" : "#/");
        navigate();
        $("kitchen").scrollIntoView({ block: "center" });
      }),
    state.group !== null && !state.locked ? el("a", { href: "#/only", className: "button" }, "🔒 Togli il mio inventario da qui",
      el("small", {}, "Ora: si aprono tutti i tuoi inventari")) : null,
    state.locked ? el("p", { className: "soft" }, "🔒 Qui si apre solo questo gruppo. Per riavere il tuo inventario premi Esci e rientra.") : null,
    el("a", { href: "#/style", className: "button" }, "🎨 Cambia stile e suoni", el("small", {}, "Ora: " + STYLES[look.style])));
}

// Per il tablet lasciato in cucina: il blocco lo fa il server, e finisce solo con un nuovo accesso
function only() {
  if (state.group === null || state.locked) return null;
  const back = look.kitchen ? "#/more" : "#/";
  return ["Togliere il tuo inventario da qui?", back,
    el("p", {}, "Questo dispositivo aprirà solo l'inventario di ", el("b", {}, groupTitle()),
      ". Il tuo inventario personale e gli altri gruppi non si vedranno più qui, ma non si cancella niente."),
    el("ul", { className: "notes" }, [
      ["🔑", "Per riaverli premi Esci e rientra con la password."],
      ["🚫", "Non far salvare la password al browser, e cancellala se è già salvata: chiunque potrebbe uscire e rientrare al posto tuo."],
      ["💬", "Non lasciare qui il tuo Telegram aperto: con /webapp si può cambiare la password ed entrare."],
      ["👥", "Chi usa questo dispositivo può vedere e modificare tutto l'inventario del gruppo, a nome tuo."],
      ["📱", "Vale solo qui: sugli altri tuoi dispositivi non cambia nulla."],
    ].map(([icon, text]) => {
      const mark = el("span", {}, icon);
      mark.setAttribute("aria-hidden", "true");
      return el("li", {}, mark, text);
    })),
    link("Annulla", back), button("🔒 Ho capito, togli il mio inventario", async () => {
      if (await act("only", {})) go(back, `🔒 Qui ora si apre solo ${groupTitle()}. Ricorda: non salvare la password nel browser.`);
    }, "main")];
}

const swatches = choose => Object.entries(STYLES).map(([name, title]) => {
  const node = button(title, () => choose(name), "swatch");
  node.dataset.style = name;
  node.setAttribute("aria-pressed", String(look.style === name));
  return node;
});

function style() {
  const styles = swatches(style => change({ style }));
  for (const node of styles) node.id = "style-" + node.dataset.style;
  return ["Personalizzazione", look.kitchen ? "#/more" : "#/", el("div", { className: "styles" }, styles),
    el("div", { className: "settings" },
      toggle("sound", look.sound ? "Spegni i suoni" : "Attiva i suoni", look.sound ? "accesi" : "spenti", look.sound, ["mute", "sound"],
        sound => change({ sound })))];
}

function menu() {
  if (look.kitchen) return products();
  origin = "";
  searched = "";
  const tile = (icon, text, href) => {
    const mark = el("span", {}, icon);
    mark.setAttribute("aria-hidden", "true");
    return el("a", { href, className: "tile" }, mark, text);
  };
  return ["HomeStock", "", state.locked ? el("p", { id: "locked" }, "👥 " + groupTitle())
    : state.groups.length ? inventoryChoice() : null, el("nav", { className: "tiles" },
    tile("🛒", "Prodotti", "#/products"), tile("📂", "Categorie", "#/categories"),
    tile("🚨", "Lista Spesa", "#/shopping"), tile("📋", "Inventario", "#/inventory")),
    el("p", { className: "soft" }, state.group === null ? "Il tuo inventario personale. ID " + state.id
      : "Inventario del gruppo: lo vedono e lo modificano tutti i membri."),
    settings(), installButton()];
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

// Nella modalità Tablet in cucina basta un tocco, e si resta nella sezione in cui si è
function inventoryButtons(section) {
  const hash = "#/" + (["shopping", "inventory"].includes(section) ? section : "products");
  return [{ id: null, title: "🏠 Personale" }, ...state.groups.map(({ id, title }) => ({ id, title: "👥 " + title }))]
    .map(({ id, title }) => {
      const node = button(title, () => {
        if (id === state.group) return;
        play("ok");
        openInventory(id, hash);
      }, "button");
      node.setAttribute("aria-pressed", String(id === state.group));
      return node;
    });
}

// Il browser avvisa se HomeStock si può installare come applicazione
let installer = null;
const installButton = () => installer && button("📲 Installa HomeStock", async () => {
  installer.prompt();
  await installer.userChoice;
  installer = null;  // il browser permette di chiederlo una volta sola
  refresh();
}, "button");
addEventListener("beforeinstallprompt", event => {
  event.preventDefault();
  installer = event;
  if (state) refresh();
});

const screens = { products, add, product, categories, category, shopping, inventory, more, style, only };
const sections = { shopping: "shopping", inventory: "inventory", more: "more", style: "more", only: "more" };

// --- ANIMAZIONI ---
// Un nodo sostituito non si può animare: se la schermata è la stessa si aggiorna solo ciò che è cambiato

const still = matchMedia("(prefers-reduced-motion: reduce)");
const move = (node, from, duration) => still.matches || node.animate([from, {}], { duration, easing: "cubic-bezier(.3, 1.6, .5, 1)" });

// I campi si sostituiscono sempre: hanno un valore e delle funzioni collegate che non si possono copiare
const alike = (from, to) => from.nodeName === to.nodeName && from.dataset?.key === to.dataset?.key &&
  !(to instanceof Element && to.matches("form, label, input, select"));

function morph(parent, nodes) {
  nodes.forEach((to, i) => {
    const from = parent.childNodes[i];
    if (!from) return parent.append(to);
    if (!alike(from, to)) return from.replaceWith(to);
    if (to.nodeType === Node.TEXT_NODE) {
      if (from.data === to.data) return;
      from.data = to.data;
      return move(parent, { transform: "scale(1.3)" }, 300);
    }
    for (const { name } of [...from.attributes]) if (!to.hasAttribute(name)) from.removeAttribute(name);
    for (const { name, value } of to.attributes) {
      if (name === "style") from.style.cssText = to.style.cssText;  // come attributo lo vieterebbe la CSP
      else if (from.getAttribute(name) !== value) from.setAttribute(name, value);
    }
    from.onclick = to.onclick;
    morph(from, [...to.childNodes]);
  });
  while (parent.childNodes.length > nodes.length) parent.lastChild.remove();
}

let drawn = "";  // schermata disegnata

const groupTitle = () => state.groups.find(({ id }) => id === state.group)?.title ?? "Gruppo";

function render() {
  const [, name, id, action] = location.hash.split("/");
  const screen = Object.hasOwn(screens, name ?? "") ? screens[name](id, action) : menu();
  if (!screen) return go("#/", notice);
  let [title, back, ...content] = screen;
  if (look.kitchen && back === "#/") back = "";  // ci sono già i bottoni delle sezioni
  const focused = $("home").contains(document.activeElement) ? document.activeElement.id : "";
  $("title").textContent = title;
  document.title = back ? `${title} · HomeStock` : title;
  $("back").hidden = !back;
  $("back").href = back;
  // Il nome del gruppo non serve dove c'è già la scelta dell'inventario
  const main = look.kitchen ? name === "more" : !back;
  const picking = look.kitchen && !back && name !== "more" && state.groups.length > 0 && !state.locked;
  $("where").hidden = picking || state.group === null || !look.kitchen && main;
  $("inventories").hidden = !picking;
  morph($("inventories"), picking ? inventoryButtons(name) : []);
  $("where").textContent = "👥 " + groupTitle();
  $("logout").hidden = !main;
  for (const section of $("rail").children) {
    if (section.hash === "#/" + (sections[name] ?? "products")) section.setAttribute("aria-current", "true");
    else section.removeAttribute("aria-current");
  }
  const nodes = content.flat(Infinity).filter(node => node !== null);
  const wanted = location.hash + look.kitchen + state.group;
  if (drawn === wanted) {
    morph($("home"), nodes);
  } else {
    drawn = wanted;
    $("home").replaceChildren(...nodes);
    move($("home"), { opacity: 0, transform: "translateY(14px)" }, 260);
    if (picking) $("inventories").querySelector("[aria-pressed=true]")?.scrollIntoView({ block: "nearest", inline: "nearest" });
  }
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

let current = location.hash;

function navigate() {
  if (groupLink() || !state || $("home").hidden) return;
  if (location.hash !== current) [previous, current] = [current, location.hash];
  listed.clear();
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

// Il tablet in cucina resta acceso, si aggiorna da solo e, se nessuno lo tocca, torna ai prodotti
let touched = Date.now();
for (const event of ["pointerdown", "keydown", "input"]) addEventListener(event, () => { touched = Date.now(); });

async function keepAwake() {
  if (!look.kitchen || document.hidden) return;
  try {
    await navigator.wakeLock.request("screen");
  } catch { /* non disponibile o batteria scarica: decide il dispositivo */ }
}

let offline = false;

async function follow() {
  if (!look.kitchen || !state || document.hidden || $("home").hidden || waiting) return;
  if (Date.now() - touched > IDLE && !["", "#/", "#/products"].includes(location.hash)) return go("#/products");
  const before = changes, group = state.group;
  const result = await call("inventory");
  if (before !== changes || state?.group !== group) return;  // risposta più vecchia di ciò che si vede
  if ([401, 403].includes(result.status)) return load();
  if (result.error) {
    offline = true;
    return say(result.error, true);
  }
  if (offline) say("");
  offline = false;
  if (JSON.stringify(result) === JSON.stringify(state)) return;
  state = result;
  refresh();
}
setInterval(follow, FOLLOW);

// Tornando alla pagina si vedono anche le modifiche fatte dal bot
document.addEventListener("visibilitychange", () => {
  keepAwake();
  if (!document.hidden && state && !$("home").hidden && !waiting) load();
});

// --- AVVIO ---

// Il link del bot è .../#ID.segreto: ciò che segue # non arriva al server, e qui sparisce dalla cronologia
const invite = location.hash.startsWith("#/") ? "" : location.hash.slice(1);
const [id, token] = invite.split(".");
if (token) history.replaceState(null, "", location.pathname);

onSubmit($("login"), ({ id, password }) => call("login", { id, password }));
// Tutto il link, non solo il segreto: il server controlla che l'ID mostrato sia quello giusto
onSubmit($("choose"), ({ password, repeat }) =>
  password === repeat ? call("password", { token: invite, password }) : { error: "Le due password sono diverse." });

$("logout").addEventListener("click", async () => {
  const result = await call("logout", {});
  if (result.error) return say(result.error, true);
  state = null;
  remember(null);
  history.replaceState(null, "", "#/");
  location.reload();  // non resta nulla dell'inventario di chi è uscito
});

if (token) {
  $("choose").elements.id.value = id;
  show("choose");
} else {
  groupLink();
  load();
  keepAwake();
}
