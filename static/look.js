// Aspetto, modalità e suoni. Le scelte valgono solo per questo dispositivo.
// Caricato prima della pagina, così non si vede per un attimo lo stile sbagliato

const STYLES = {
  classico: "Classico", fumetto: "Fumetto", neon: "Neon", barattoli: "Barattoli",
  "fumetto-barattoli": "Fumetto + barattoli", caramella: "Caramella", calamite: "Calamite",
};
const look = { kitchen: false, dark: null, day: "classico", night: "classico", sound: true };
try {
  Object.assign(look, JSON.parse(localStorage.getItem("look")));
} catch { /* scelte illeggibili: si riparte da quelle iniziali */ }
for (const moment of ["day", "night"]) if (!Object.hasOwn(STYLES, look[moment])) look[moment] = "classico";

const systemDark = matchMedia("(prefers-color-scheme: dark)");
const isDark = () => look.dark ?? systemDark.matches;
const styleName = () => isDark() ? look.night : look.day;

function applyLook() {
  const root = document.documentElement;
  root.dataset.style = styleName();
  root.toggleAttribute("data-dark", isDark());
  root.toggleAttribute("data-kitchen", look.kitchen);
  document.querySelector("meta[name=theme-color]").content = getComputedStyle(root).getPropertyValue("--page").trim();
}

function setLook(changes) {
  Object.assign(look, changes);
  localStorage.setItem("look", JSON.stringify(look));
  applyLook();
}

applyLook();
systemDark.addEventListener("change", applyLook);

// --- SUONI ---
// Generati dal browser, uno diverso per stile. slide: quanto sale o scende la nota mentre suona

const SOUNDS = {
  classico: { wave: "sine", volume: .2, length: .09, slide: 1, more: [660], less: [440], ok: [660, 880], no: [330, 247] },
  fumetto: { wave: "square", volume: .08, length: .07, slide: 2.5, more: [330], less: [196], ok: [330, 494], no: [196, 131] },
  barattoli: { wave: "sine", volume: .3, length: .12, slide: 2.6, more: [280], less: [170], ok: [240, 360], no: [150, 110] },
  "fumetto-barattoli": { wave: "triangle", volume: .3, length: .1, slide: 2.2, more: [300], less: [180], ok: [260, 420], no: [170, 120] },
  caramella: { wave: "sine", volume: .22, length: .14, slide: 1.02, more: [1047], less: [784], ok: [784, 988, 1175], no: [523, 440] },
  calamite: { wave: "triangle", volume: .4, length: .06, slide: .3, more: [1100], less: [700], ok: [900, 1200], no: [420, 300] },
  neon: { wave: "sawtooth", volume: .07, length: .15, slide: 2, more: [440], less: [220], ok: [330, 550], no: [160, 110] },
};
let audio = null;

function play(kind) {
  if (!look.sound) return;
  const { wave, volume, length, slide, [kind]: notes } = SOUNDS[styleName()];
  audio ??= new AudioContext();
  audio.resume();
  notes.forEach((note, i) => {
    const start = audio.currentTime + i * length;
    const tone = audio.createOscillator(), gain = audio.createGain();
    tone.type = wave;
    tone.frequency.setValueAtTime(note, start);
    tone.frequency.exponentialRampToValueAtTime(note * slide, start + length);
    gain.gain.setValueAtTime(volume, start);
    gain.gain.exponentialRampToValueAtTime(.001, start + length);
    tone.connect(gain).connect(audio.destination);
    tone.start(start);
    tone.stop(start + length);
  });
}
