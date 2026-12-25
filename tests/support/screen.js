// Runs the browser screen without a browser, on a pretend page and clock.
// Reads {game, options, replies, press} from stdin, opens the game, presses the
// button named `press` (or the main one, "Next play") once for each reply and
// prints {opened, plays, crowd}: the screen once open, then every state on the way,
// and what the crowd was told. `crowd` turns its noise on, `aloud` the browser's
// voice, and `then` ends with "untick" or "leave"; `after` is what the crowd heard of it.
// With `again`, it presses once more that many milliseconds after a roll comes out.

const fs = require("fs");
const path = require("path");
const vm = require("vm");

const input = JSON.parse(fs.readFileSync(0, "utf8"));
const realTurn = () => new Promise((done) => { setImmediate(done); });

class Node_ {
  constructor(tag) {
    Object.assign(this, { tag, children: [], parent: null, listeners: {}, className: "", hidden: false, disabled: false, value: "", checked: false, title: "", type: "", tabIndex: 0 });
  }
  get textContent() { return this.children.map((c) => (typeof c === "string" ? c : c.textContent)).join(""); }
  set textContent(text) { this.children = [String(text)]; }
  get firstChild() { return this.children[0] ?? null; }
  setAttribute(name, value) { if (name === "class") this.className = value; }
  addEventListener(name, run) { this.listeners[name] = run; }
  remove() { if (this.parent) this.parent.children = this.parent.children.filter((c) => c !== this); this.parent = null; }
  adopt(items) { return items.map((c) => { if (c instanceof Node_) { c.remove(); c.parent = this; return c; } return String(c); }); }
  append(...items) { this.children.push(...this.adopt(items)); }
  prepend(...items) { this.children.unshift(...this.adopt(items)); }
  replaceChildren(...items) { this.children = []; this.append(...items); }
  replaceWith(other) { const at = this.parent.children.indexOf(this); other.parent = this.parent; this.parent.children[at] = other; this.parent = null; }
  all(test) { return this.children.flatMap((c) => (c instanceof Node_ ? [...(test(c) ? [c] : []), ...c.all(test)] : [])); }
  querySelector(tag) { return this.all((c) => c.tag === tag)[0] ?? null; }
  focus() {}
}

let clock = 0;
let timers = [];
let nextId = 1;
const screen = new Node_("main");
const notice = new Node_("p");
const document = {
  title: "", body: new Node_("body"), activeElement: null,
  getElementById: (id) => (id === "screen" ? screen : notice),
  createElement: (tag) => new Node_(tag), createElementNS: (_, tag) => new Node_(tag),
  addEventListener() {}, removeEventListener() {},
};
const answer = (data) => ({ ok: true, status: 200, json: async () => structuredClone(data) });
const context = vm.createContext({
  document, console, structuredClone,
  location: { hash: `#/game/${input.game.id}` },
  HTMLButtonElement: Node_,
  Date: { now: () => clock }, performance: { now: () => clock },
  setTimeout: (run, ms) => { timers.push({ at: clock + ms, id: nextId, run }); return nextId++; },
  clearTimeout: (id) => { timers = timers.filter((t) => t.id !== id); },
  fetch: async (url, { method } = {}) => {
    if (!url.startsWith("/api/")) return files.push(url), { ok: true, arrayBuffer: async () => null };
    return answer(url.endsWith("/options") ? input.options : method === "POST" ? input.replies.shift() : input.game);
  },
});
const files = []; // what was fetched besides the API
context.window = { addEventListener: (name, run) => { if (name === "hashchange") context.leavePage_ = run; }, scrollTo() {} };
if (input.aloud) { // a browser voice that talks for three seconds
  context.SpeechSynthesisUtterance = class {};
  context.speechSynthesis = context.window.speechSynthesis = {
    speaking: false, cancel() { this.speaking = false; },
    speak(words) {
      this.speaking = true;
      words.onstart();
      timers.push({ at: clock + 3000, id: nextId++, run: () => { this.speaking = false; words.onend(); } });
    },
  };
}
// A pretend crowd, which writes down what it is shown and when.
const crowd = [];
let presses = 0;
context.AudioContext = context.window.AudioContext = class { state = "running"; };
context.makeCrowd = (audio, load) => {
  load("murmur");
  const note = (what) => (...given) => {
    const [onair] = screen.all((c) => c.className === "onair");
    const said = onair.children.map((line) => line.children.filter((c) => c.tag === "span" && c.className === "").length);
    crowd.push({ what, press: presses, given: structuredClone(given), said: said.at(-1) ?? 0 });
  };
  note("made")();
  return { ready: Promise.resolve(), ...Object.fromEntries(["see", "react", "under", "leave"].map((what) => [what, note(what)])) };
};
const kept = {};
context.localStorage = { getItem: (k) => kept[k] ?? null, setItem: (k, v) => { kept[k] = v; } };
context.matchMedia = () => ({ matches: false });

let again = input.again;
const states = [];
const text = (el) => el.textContent.replace(/\s+/g, " ").trim();
function look() {
  const [onair] = screen.all((c) => c.className === "onair");
  if (!onair) return;
  const [board] = screen.all((c) => c.className === "linescore");
  const [situation] = screen.all((c) => c.className === "situation");
  const cards = screen.all((c) => c.className === "card").map(text);
  const lines = onair.children.map((line) => {
    const words = line.children.filter((c) => c.tag === "span" && (c.className === "unsaid" || c.className === ""));
    return words.length ? words.filter((w) => w.className === "").length : -1; // -1: told in full
  });
  const [chart] = screen.all((c) => c.className === "chart");
  const roll = chart.hidden ? null : text(chart.all((c) => c.className === "dice")[0]);
  const hit = chart.hidden ? null : chart.all((c) => c.className.split(" ").includes("hit")).map(text);
  const problem = notice.hidden ? "" : notice.textContent;
  const last = chart.hidden ? "" : text(chart.all((c) => c.tag === "summary")[0]);
  if (roll && again !== undefined) {
    timers.push({ at: clock + again, id: nextId++, run: () => screen.all((c) => c.className === "main")[0].listeners.click() });
    again = undefined;
  }
  // What the user is offered now: nothing when the offer is hidden or out of sight.
  const [offer] = screen.all((c) => c.tag === "div" && c.className === "bench" && !c.hidden);
  const table = chart.all((c) => c.tag === "li").map((c) => ({ text: text(c), class: c.className }));
  const state = { clock, table, offer: offer ? text(offer) : "", heard: text(screen.all((c) => c.className === "unseen")[0]), problem, last, lines, roll, hit, board: text(board), situation: text(situation), cards, button: text(screen.all((c) => c.className === "main")[0]) };
  const same = (other) => JSON.stringify({ ...other, clock: 0 }) === JSON.stringify({ ...state, clock: 0 });
  if (!states.length || !same(states.at(-1))) states.push(state);
}

async function settle() {
  for (let quiet = 0; quiet < 3;) {
    for (let i = 0; i < 4; i++) await realTurn();
    look();
    if (!timers.length) { quiet++; continue; }
    quiet = 0;
    timers.sort((a, b) => a.at - b.at || a.id - b.id);
    const timer = timers.shift();
    clock = Math.max(clock, timer.at);
    timer.run();
  }
}

(async () => {
  const source = fs.readFileSync(path.join(__dirname, "../../src/web/static/app.js"), "utf8");
  vm.runInContext(source.replace(/^import .*$/m, ""), context); // makeCrowd is the pretend one above
  await settle();
  const [box] = screen.all((c) => c.tag === "input" && c.type === "checkbox");
  const tick = (on) => { box.checked = on; box.listeners.change(); };
  const ticked = box?.checked;
  if (input.crowd) tick(true);
  if (input.aloud) screen.all((c) => c.tag === "select").find((c) => text(c).includes("Browser voice")).value = "browser";
  const opened = states.at(-1) ?? { problem: notice.textContent };
  const plays = [];
  while (input.replies.length && plays.length < (input.presses ?? Infinity)) {
    states.length = 0;
    look();
    const button = input.press ? screen.all((c) => c.tag === "button" && text(c) === input.press)[0]
      : screen.all((c) => c.className === "main")[0];
    presses++;
    button.listeners.click();
    await settle();
    plays.push([...states]);
  }
  const offered = screen.all((c) => c === box).length > 0 && !screen.all((c) => c.hidden && c.all((d) => d === box).length).length;
  const before = crowd.length;
  if (input.then === "untick") tick(false);
  if (input.then === "leave") { context.location.hash = "#/new-season"; context.leavePage_(); }
  process.stdout.write(JSON.stringify({ opened, plays, crowd: crowd.slice(0, before), after: crowd.slice(before), ticked, offered, files }));
})();
