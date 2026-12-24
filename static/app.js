const $ = id => document.getElementById(id);

function show(view, message = "") {
  for (const id of ["login", "choose", "home"]) $(id).hidden = id !== view;
  $("message").textContent = message;
}

function home(id) {
  $("user").textContent = id;
  show("home");
}

async function call(path, data) {
  try {
    const response = await fetch("api/" + path, data && {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(data),
    });
    const result = await response.json();
    return response.ok ? result : { error: result.error };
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
    button.disabled = false;
    if (result.error) {
      $("message").textContent = result.error;
    } else {
      form.reset();
      home(result.id);
    }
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

// Il link del bot è .../#ID.segreto: ciò che segue # non arriva al server, e qui sparisce dalla cronologia
const [id, token] = location.hash.slice(1).split(".");
history.replaceState(null, "", location.pathname);

onSubmit($("login"), ({ id, password }) => call("login", { id, password }));
onSubmit($("choose"), ({ password, repeat }) =>
  password === repeat ? call("password", { token, password }) : { error: "Le due password sono diverse." });

$("logout").addEventListener("click", async () => {
  const result = await call("logout", {});
  if (result.error) $("message").textContent = result.error;
  else show("login");
});

if (token) {
  $("choose").elements.id.value = id;
  show("choose");
} else {
  call("me").then(result => result.id ? home(result.id) : show("login", result.error));
}
