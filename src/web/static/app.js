// The browser screen. Hash routes pick a page; the server holds all state.

import { makeCrowd } from "./crowd.js";

const screen = document.getElementById("screen");
const notice = document.getElementById("notice");
let leavePage = () => {}; // stops whatever the current page left running

// --- Helpers ---------------------------------------------------------------

/** h("p", {class: "x", onclick: f}, "text", child): text is never parsed as HTML. */
function h(tag, props = {}, ...children) {
  const el = document.createElement(tag);
  for (const [key, value] of Object.entries(props)) {
    if (key.startsWith("on")) el.addEventListener(key.slice(2), value);
    else if (key in el && key !== "class" && key !== "list") el[key] = value;
    else if (value !== null && value !== undefined && value !== false) el.setAttribute(key, value);
  }
  return fill(el, children);
}

/** Replace an element's children, skipping null, undefined and false. */
function fill(el, ...children) {
  el.replaceChildren(...children.flat(Infinity).filter((c) => c !== null && c !== undefined && c !== false));
  return el;
}

async function api(path, method = "GET", body) {
  const response = await fetch(`/api/${path}`, {
    method,
    headers: body ? { "Content-Type": "application/json" } : {},
    body: body ? JSON.stringify(body) : undefined,
  });
  if (response.status === 204) return null;
  const data = await response.json().catch(() => ({}));
  if (!response.ok) {
    const error = new Error(typeof data.detail === "string" ? data.detail : "The server couldn't do that. Try again.");
    throw Object.assign(error, { status: response.status });
  }
  return data;
}

function warn(error) {
  notice.textContent = error instanceof TypeError ? "Can't reach the server. Check your connection and try again." : error.message;
  notice.hidden = false;
}

/** Wrap an event handler: one run at a time, errors shown at the top. */
function action(run) {
  let busy = false;
  return async (event) => {
    event?.preventDefault?.();
    if (busy) return;
    busy = true;
    notice.hidden = true;
    const button = event?.submitter ?? event?.currentTarget;
    const focused = button === document.activeElement;
    if (button instanceof HTMLButtonElement) button.disabled = true;
    try {
      await run(event);
    } catch (error) {
      warn(error);
    } finally {
      busy = false;
      if (button instanceof HTMLButtonElement) button.disabled = false;
      // Disabling a button drops the keyboard's place on the page: put it back.
      if (focused && document.activeElement === document.body) button.focus();
    }
  };
}

/** Small choices kept in this browser, where it allows that. */
function remember(name, value) {
  try { localStorage.setItem(name, value); } catch { /* blocked: forget it */ }
}
function remembered(name) {
  try { return localStorage.getItem(name); } catch { return null; }
}
/** Folded at first on a phone, where the open table would push the call off the screen. */
const chartOpen = () => (remembered("chart") ?? (matchMedia("(max-width: 600px)").matches ? "folded" : "open")) === "open";

const go = (hash) => { location.hash = hash; };
const field = (label, control) => h("label", { class: "field" }, h("span", {}, label), control);
const option = (value, text, selected = false) => h("option", { value, selected }, text);
const ordinal = (n) => {
  const tail = n % 100 >= 10 && n % 100 <= 20 ? "th" : { 1: "st", 2: "nd", 3: "rd" }[n % 10] ?? "th";
  return `${n}${tail}`;
};

/** columns: [heading, key, isNumber]; rowProps may add classes. */
function table(columns, rows, rowProps = () => ({})) {
  return h("div", { class: "scroll" }, h("table", {},
    h("thead", {}, h("tr", {}, columns.map(([name, , num]) => h("th", { class: num ? "num" : null, scope: "col" }, name)))),
    h("tbody", {}, rows.map((row) => h("tr", rowProps(row), columns.map(([, key, num]) =>
      h("td", { class: num ? "num" : null }, typeof key === "function" ? key(row) : String(row[key]))))))));
}

// --- Home ------------------------------------------------------------------

async function home() {
  const [games, seasons] = await Promise.all([api("games"), api("seasons")]);
  const removable = (kind, item, warning) => h("button", {
    class: "plain",
    "aria-label": `Delete ${item.label}`,
    onclick: action(async (event) => {
      const button = event.currentTarget;
      if (button.dataset.sure) {
        await api(`${kind}/${item.id}`, "DELETE");
        return render();
      }
      button.dataset.sure = "yes";
      button.textContent = warning;
    }),
  }, "Delete");
  const list = (kind, items, page, note, warning) => h("ul", { class: "list" }, items.map((item) =>
    h("li", {}, h("a", { href: `#/${page}/${item.id}` }, item.label), h("span", { class: "dim" }, note(item)), removable(kind, item, warning))));
  return [
    h("h1", {}, "Any team, any year, on the radio"),
    h("div", { class: "controls" },
      h("button", { class: "main", onclick: () => go("#/new-game") }, "Start a game"),
      h("button", { onclick: () => go("#/new-season") }, "Start a league"),
      h("button", { onclick: () => go("#/real") }, "Find a real game")),
    seasons.length > 0 && [h("h2", {}, "Leagues and series"),
      list("seasons", seasons, "season", (s) => s.status, "Delete with its games?")],
    games.length > 0 && [h("h2", {}, "Games"),
      list("games", games, "game", (g) => (g.finished ? "Final" : "In progress"), "Really delete?")],
  ];
}

// --- Choosing teams --------------------------------------------------------

/** A year and team picker. `value()` is {team_id, year}. */
function teamPicker(title, years, year, teamId, onchange = () => {}) {
  const yearBox = h("select", {}, years.map((y) => option(y, y, y === year)));
  const teamBox = h("select", {});
  let latest = 0;
  async function load(wanted) {
    const turn = ++latest;
    const teams = await api(`teams/${yearBox.value}`);
    if (turn !== latest) return; // the year changed again meanwhile
    fill(teamBox, ...teams.map((t) => option(t.team_id, t.name, t.team_id === wanted)));
    await onchange();
  }
  yearBox.addEventListener("change", () => load(teamBox.value).catch(warn));
  teamBox.addEventListener("change", () => Promise.resolve(onchange()).catch(warn));
  return {
    el: h("fieldset", {}, h("legend", {}, title), field("Year", yearBox), field("Team", teamBox)),
    load: () => load(teamId),
    value: () => ({ team_id: teamBox.value, year: Number(yearBox.value) }),
    name: () => `${yearBox.value} ${teamBox.selectedOptions[0]?.textContent ?? ""}`,
  };
}

const CANNED = "Canned lines, free";
const AI_COST = "An AI voice costs about a dollar for a whole game.";

/** A menu of announcers, starting on the canned one unless `current` is set. */
const voiceMenu = (voices, current, props = {}) => h("select", props,
  option("", CANNED, !current), voices.map((v) => option(v.key, `AI: ${v.name}`, v.key === current)));

async function newGame() {
  const { years, voices, series_lengths: lengths } = await api("options");
  const announcer = voiceMenu(voices);
  const announcerBox = h("div", {}, field("Announcer", announcer), h("p", { class: "dim" }, AI_COST));
  const seriesNote = h("p", { class: "dim" }, "The home team has the extra home game. A pitcher who worked lately may have to rest. You can choose an announcer in each game.");
  const length = h("select", { onchange: () => layout() },
    option("", "One game"), lengths.map((n) => option(n, `Best of ${n}`)));
  const start = h("button", { class: "main" });
  function layout() {
    announcerBox.hidden = !voices.length || length.value !== "";
    seriesNote.hidden = length.value === "";
    start.textContent = length.value ? "Start the series" : manage.value ? "Set your lineup" : "Play ball";
  }
  // "" is computer vs computer; otherwise the side the user manages.
  const manage = { value: "home" };
  const seat = (value, title, detail) => h("label", { class: "seat" },
    h("input", {
      type: "radio", name: "seat", checked: value === manage.value,
      onchange: () => { manage.value = value; layout(); },
    }), h("span", {}, h("strong", {}, title), h("span", { class: "dim" }, detail)));
  const away = teamPicker("Visitors", years, 1927, "NYA");
  const homeTeam = teamPicker("Home", years, 1975, "CIN");
  await Promise.all([away.load(), homeTeam.load()]);
  layout();

  return [
    h("h1", {}, "New game"),
    h("form", {
      onsubmit: action(async () => {
        const matchup = { away: away.value(), home: homeTeam.value(), manage: manage.value || null };
        if (length.value) {
          const series = await api("series", "POST", { ...matchup, best_of: Number(length.value) });
          return go(`#/season/${series.id}`);
        }
        const game = await api("games", "POST", {
          ...matchup,
          voice: announcer.value || null,
        });
        go(`#/game/${game.id}`);
      }),
    },
    h("fieldset", { class: "seats" }, h("legend", {}, "Who manages?"),
      seat("home", "You manage the home team", "You set the lineup, choose the pitchers and pinch hitters, and send your runners. The computer runs the visitors."),
      seat("away", "You manage the visitors", "You set the lineup, choose the pitchers and pinch hitters, and send your runners. The computer runs the home team."),
      seat("", "Computer vs computer", "The computer runs both teams and pulls pitchers as they tire. Sit back and listen.")),
    h("div", { class: "pickers" }, away.el, homeTeam.el),
    h("div", { class: "pickers" }, field("How many games?", length)),
    seriesNote, announcerBox,
    h("p", {}, start)),
  ];
}

// --- Real games --------------------------------------------------------------

const realSearch = {}; // what was last looked for, so that Back returns to it

async function realGames() {
  const { seasons, problem, notice: credit } = await api("real-games/seasons");
  if (problem) {
    return [h("h1", {}, "Real games"),
      h("p", {}, problem),
      h("p", {}, "Everything else works without them. To add a season (6 to 14 MB), run this in the app's folder on the server, then reload this page:"),
      h("p", {}, h("code", {}, "python scripts/build_retro_db.py --year 1975"))];
  }
  const year = h("select", {}, seasons.map((s) => option(s.season, s.season, s.season === realSearch.season)));
  const team = h("select", {});
  const date = h("input", { type: "date", value: realSearch.date ?? "" });
  const scores = h("input", { type: "checkbox", checked: realSearch.scores ?? false, onchange: () => { realSearch.scores = scores.checked; draw(); } });
  const results = h("div", { "aria-live": "polite" });
  let found = [];
  let more = false;
  let latest = 0;

  function draw() {
    const cell = (side, i) => (g) => (scores.checked && g.score[i] !== null ? `${g[side]} ${g.score[i]}` : g[side]);
    const note = (g) => [g.occasion, !g.can_replay && "No play-by-play"].filter(Boolean).join(". ");
    fill(results, found.length === 0 ? h("p", { class: "dim" }, date.value && !date.value.startsWith(year.value)
      ? `The ${date.value.slice(0, 4)} season isn't installed.` : "No games match.") : [
      table([["Date", (g) => h("a", { href: `#/real-game/${g.gid}` }, g.date)],
        ["Visitors", cell("away", 0)], ["Home", cell("home", 1)], ["", note]], found),
      more && h("p", {}, h("button", { type: "button", onclick: action(() => search(found.length)) }, "More games"))]);
  }
  async function search(offset = 0) {
    const turn = ++latest;
    Object.assign(realSearch, { season: Number(year.value), team: team.value, date: date.value });
    const query = new URLSearchParams({ season: year.value, offset });
    if (team.value) query.set("team", team.value);
    if (date.value) query.set("date", date.value);
    const page = await api(`real-games?${query}`);
    if (turn !== latest) return; // they are looking for something else by now
    found = offset ? found.concat(page.games) : page.games;
    more = page.more;
    draw();
  }
  async function loadSeason() {
    const turn = ++latest;
    const teams = await api(`real-games/seasons/${year.value}/teams`);
    if (turn !== latest) return;
    const wanted = team.value || realSearch.team;
    fill(team, option("", "Any team"), teams.map((t) => option(t.team_id, t.name, t.team_id === wanted)));
    await search();
  }
  const again = (load) => () => { notice.hidden = true; load().catch(warn); };
  year.addEventListener("change", () => { date.value = ""; again(loadSeason)(); });
  team.addEventListener("change", again(search));
  date.addEventListener("change", () => {
    // A date picks its own season, if that one is here.
    const itsYear = Number(date.value.slice(0, 4));
    const moved = seasons.some((s) => s.season === itsYear) && itsYear !== Number(year.value);
    if (moved) year.value = itsYear;
    again(moved ? loadSeason : search)();
  });
  await loadSeason();

  return [
    h("h1", {}, "Real games"),
    h("p", {}, "Find a game that was really played. Hear it as it happened, or play it again with the same lineups."),
    h("div", { class: "pickers" }, field("Season", year), field("Team", team), field("Date, if you know it", date)),
    h("div", { class: "controls" }, h("label", {}, scores, "Show the final scores")),
    results,
    h("p", {}, credit),
  ];
}

async function realGame(gid) {
  const [real, { voices }] = await Promise.all([api(`real-games/${encodeURIComponent(gid)}`), api("options")]);
  const { home: hosts, away: visitors } = real.teams;
  const announcer = voiceMenu(voices);
  const voiceField = h("div", {}, field("Announcer", announcer), h("p", { class: "dim" }, AI_COST));
  const choices = [
    real.can_replay && { mode: "replay", title: "As it happened", detail: "Every real play, in order. Nothing is simulated." },
    ...(real.resim_problem ? [] : [
      { mode: "resim", title: "Play it again: computer vs computer", detail: "A new game from the real lineups. The computer runs both teams." },
      { mode: "resim", manage: "home", title: `Play it again: you manage the ${hosts.name}`, detail: "The real lineups. You choose the relievers and pinch hitters, and send your runners." },
      { mode: "resim", manage: "away", title: `Play it again: you manage the ${visitors.name}`, detail: "The real lineups. You choose the relievers and pinch hitters, and send your runners." },
    ]),
  ].filter(Boolean);
  let chosen;
  function choose(choice) {
    chosen = choice;
    voiceField.hidden = choice?.mode !== "resim" || !voices.length;
  }
  choose(choices[0]);
  const seat = (choice) => h("label", { class: "seat" },
    h("input", { type: "radio", name: "seat", checked: choice === chosen, onchange: () => choose(choice) }),
    h("span", {}, h("strong", {}, choice.title), h("span", { class: "dim" }, choice.detail)));
  const lineup = (team) => h("section", {}, h("h2", {}, team.name),
    h("p", {}, h("span", { class: "dim" }, "Pitching: "), team.starter),
    h("ol", {}, team.lineup.map((name) => h("li", {}, name))));
  return h("div", { class: "real" },
    h("h1", {}, real.title),
    real.occasion && h("p", {}, real.occasion),
    !real.can_replay && h("p", {}, "There is no play-by-play for this game, so it can't be heard as it happened."),
    real.caution && h("p", { class: "dim" }, real.caution),
    real.resim_problem && h("p", { class: "dim" }, `It can't be played again: ${real.resim_problem}.`),
    choices.length > 0 && h("form", {
      onsubmit: action(async () => {
        const game = await api(`real-games/${encodeURIComponent(gid)}/play`, "POST", {
          mode: chosen.mode, manage: chosen.manage ?? null,
          voice: (chosen.mode === "resim" && announcer.value) || null,
        });
        go(`#/game/${game.id}`);
      }),
    },
    h("fieldset", { class: "seats" }, h("legend", {}, "How do you want it?"), choices.map(seat)),
    voiceField,
    h("p", {}, h("button", { class: "main" }, "Play ball"))),
    h("div", { class: "pickers" }, lineup(visitors), lineup(hosts)),
    h("p", {}, h("a", { href: "#/real" }, "Find another real game")));
}

const FAMOUS = [["NYA", 1927], ["CIN", 1975], ["BRO", 1955], ["SLN", 1942], ["OAK", 1973], ["NYN", 1986], ["BOS", 2004], ["HOU", 2017]];

async function newSeason() {
  const { years, league_sizes: sizes, games_per_opponent: lengths, real_seasons: realYears } = await api("options");
  const name = h("input", { maxLength: 60, placeholder: "All-time league" });
  const size = h("select", { onchange: () => layout() }, sizes.map((n) => option(n, `${n} teams`)));
  const length = h("select", {});
  const manage = h("select", {});
  const nameTeams = () => {
    const chosen = manage.value;
    fill(manage, option("", "None: the computer runs every team"),
      ...pickers.slice(0, Number(size.value)).map((p, i) => option(i, p.name(), String(i) === chosen)));
  };
  const pickers = FAMOUS.map(([id, year], i) => teamPicker(`Team ${i + 1}`, years, year, id, () => nameTeams()));
  function layout() {
    const count = Number(size.value);
    pickers.forEach((p, i) => { p.el.hidden = i >= count; });
    const chosen = length.value || "4";
    fill(length, ...lengths.map((n) =>
      option(n, `${n} against each opponent (${n * (count - 1)} a team)`, String(n) === chosen)));
    nameTeams();
  }
  await Promise.all(pickers.map((p) => p.load()));
  layout();
  manage.value = "0";

  // A real season: every team of one year, on its own schedule.
  const realYear = h("select", { onchange: () => loadYear().catch(warn) }, realYears.map((y) => option(y, y, y === 1927)));
  const realTeam = h("select", {});
  const order = h("select", {}, option("", "As it was played"), option("shuffled", "Same games in a new order"));
  let latest = 0;
  async function loadYear() {
    const turn = ++latest;
    const teams = await api(`teams/${realYear.value}`);
    if (turn !== latest) return;
    const wanted = realTeam.value;
    fill(realTeam, option("", "None: the computer runs every team"),
      ...teams.map((t) => option(t.team_id, t.name, t.team_id === wanted)));
  }
  if (realYears.length) await loadYear();
  realTeam.value = "NYA";
  const real = h("form", {
    hidden: true,
    onsubmit: action(async () => {
      const season = await api("real-seasons", "POST", {
        year: Number(realYear.value), manage: realTeam.value || null, shuffled: order.value !== "",
      });
      go(`#/season/${season.id}`);
    }),
  },
  h("div", { class: "pickers" }, field("Season", realYear), field("Your team", realTeam), field("Schedule", order)),
  h("p", { class: "dim" }, "Every major-league team of that year, on its real schedule. There are no playoffs yet."),
  h("p", {}, h("button", { class: "main" }, "Start the season")));
  const kind = (form, title, detail) => h("label", { class: "seat" },
    h("input", { type: "radio", name: "kind", checked: form === custom, onchange: () => { real.hidden = form !== real; custom.hidden = form !== custom; } }),
    h("span", {}, h("strong", {}, title), h("span", { class: "dim" }, detail)));

  const custom = h("form", {
      onsubmit: action(async () => {
        const season = await api("seasons", "POST", {
          name: name.value,
          teams: pickers.slice(0, Number(size.value)).map((p) => p.value()),
          games_per_opponent: Number(length.value),
          manage: manage.value === "" ? null : Number(manage.value),
        });
        go(`#/season/${season.id}`);
      }),
    },
    h("div", { class: "pickers" }, field("League name", name), field("Size", size),
      field("Games", length), field("Your team", manage)),
    h("div", { class: "pickers" }, pickers.map((p) => p.el)),
    h("p", {}, h("button", { class: "main" }, "Start the season")));

  return [
    h("h1", {}, "New league"),
    realYears.length > 0 && h("fieldset", { class: "seats" }, h("legend", {}, "What kind?"),
      kind(custom, "Your own league", "Four to eight teams from any years."),
      kind(real, "A real season", "A whole year's teams and schedule, from 1877 on.")),
    custom, real,
  ];
}

// --- Before a game ----------------------------------------------------------

/** The user's lineup, changed here and sent only with "Play ball". */
function setLineup(id, { pregame, label }) {
  const { pitchers, batters, facing } = pregame;
  const men = new Map(batters.map((b) => [b.id, b]));
  let order = pregame.order.map((slot) => ({ ...slot }));
  const rows = h("tbody", {});
  const doubled = h("p", { role: "status" });
  const starter = h("select", { onchange: () => note() }, pitchers.map((p) =>
    h("option", { value: p.id, selected: p.id === pregame.starter, disabled: !p.rested },
      `${p.name}, ${p.record}, ${p.era} ERA${p.rested ? "" : " (needs rest)"}`)));

  /** Someone may pitch and bat, but should not also have to catch the ball. */
  function note() {
    const slot = order.find((s) => s.id === starter.value && s.position !== "DH");
    doubled.hidden = !slot;
    doubled.textContent = slot ? `${men.get(slot.id).name} is pitching and also listed at ${slot.position}. Replace him there, or make him the DH.` : "";
  }
  const about = (b) => `${b.name}, ${b.avg}, ${b.hr} HR${b.played.length ? ` (${b.played.join(", ")})` : ""}`;
  const HOW = { up: ["\u25b2", -1], down: ["\u25bc", 1] };
  function draw(focus) {
    const used = new Set(order.map((s) => s.id));
    const places = order.map((s) => s.position).sort((a, b) => PLACES.indexOf(a) - PLACES.indexOf(b));
    fill(rows, order.map((slot, i) => {
      const spot = ordinal(i + 1);
      const move = (way) => {
        const [sign, step] = HOW[way];
        const to = i + step;
        return h("button", {
          type: "button", class: "move", disabled: !order[to], "data-key": `${way}${i}`,
          "aria-label": `Move ${men.get(slot.id).name} ${way}`,
          onclick: () => {
            [order[i], order[to]] = [order[to], order[i]];
            draw(`${way}${to}`);
          },
        }, sign);
      };
      const man = h("select", { "aria-label": `Batting ${spot}`, "data-key": `man${i}`, onchange: () => { slot.id = man.value; draw(`man${i}`); } },
        batters.filter((b) => b.id === slot.id || !used.has(b.id)).map((b) => option(b.id, about(b), b.id === slot.id)));
      const place = h("select", {
        "aria-label": `Position of ${men.get(slot.id).name}`, "data-key": `place${i}`,
        onchange: () => {
          order.find((s) => s.position === place.value).position = slot.position; // they trade
          slot.position = place.value;
          draw(`place${i}`);
        },
      }, places.map((p) => option(p, p, p === slot.position)));
      return h("tr", {}, h("td", { class: "num" }, i + 1), h("td", {}, move("up"), move("down")), h("td", {}, man), h("td", {}, place));
    }));
    note();
    if (!focus) return;
    // Keep the keyboard's place; at the top or bottom only the other arrow is left.
    const other = focus.startsWith("up") ? focus.replace("up", "down") : focus.replace("down", "up");
    const at = (key) => rows.querySelector(`[data-key="${key}"]`);
    (at(focus).disabled ? at(other) : at(focus)).focus();
  }
  draw();

  document.title = label;
  const hand = { L: "left-hander ", R: "right-hander " }[facing.throws] ?? "";
  return h("form", {
    class: "lineup",
    onsubmit: action(async () => {
      try {
        await api(`games/${id}/play-ball`, "POST", { starter: starter.value, order });
      } catch (error) {
        if (error.status !== 409) throw error; // else another tab has started it: go there
      }
      await render();
    }),
  },
  h("h1", {}, label),
  h("p", {}, `You manage the ${pregame.team}. The ${facing.team} send out ${hand}${facing.name}.`),
  h("div", { class: "pickers" }, field("Your starting pitcher", starter)),
  h("div", { class: "scroll" }, h("table", {},
    h("thead", {}, h("tr", {}, h("th", { class: "num", scope: "col" }, "#"), h("th", { scope: "col" }, "Order"),
      h("th", { scope: "col" }, "Batter"), h("th", { scope: "col" }, "Pos"))), rows)),
  doubled,
  h("p", { class: "dim" }, "Your manager suggested this one. After each batter are his average, his home runs and where he played that season. A new position trades places with the man who had it."),
  h("div", { class: "controls" }, h("button", { class: "main" }, "Play ball"),
    h("button", { type: "button", onclick: () => { order = pregame.order.map((slot) => ({ ...slot })); starter.value = pregame.starter; draw(); } }, "Undo changes")));
}
const PLACES = ["C", "1B", "2B", "3B", "SS", "LF", "CF", "RF", "DH"];

// --- A game ----------------------------------------------------------------

const CALL_WAIT_MS = 9000; // then the canned line will have to do
const LINE_GAP_MS = 900; // between two lines about the same play
const ROLL_MS = 2500; // the roll stays up, once a play has been told
const DOUBLE_PRESS_MS = 400;
const PLAY_GAP_MS = 1700; // between plays when listening
const VOICE_START_MS = { browser: 4000, announcer: 12000 }; // for a voice to say something
const VOICE_GAP_S = 6; // the longest wait for more sound in the middle of a line
const SPEECH_COST = "about $2 a game";

/** How long a word takes to say, with the breath after it: about 170 words a minute. */
function wordMs(word) {
  const breath = /(\.\.\.|\u2026|-|\u2014)$/.test(word) ? 600 : /[.!?]["')]*$/.test(word) ? 420 : /[,;:]$/.test(word) ? 160 : 0;
  return 180 + 28 * Math.min(word.length, 12) + breath;
}
const sleep = (ms) => new Promise((done) => { setTimeout(done, ms); });

// Both voices look the same to the screen: {started, failed, ended, speaking, timed,
// word, problem, lost, stop}. `word` is how many words have been begun, if it is `timed`.
// `problem` is why it failed; `lost` is what to say if it just goes quiet.

/** The browser's own voice. */
function browserVoice(text) {
  const words = new SpeechSynthesisUtterance(text);
  const speech = {
    started: false, ended: false, failed: false, word: 0,
    get timed() { return this.word > 0; }, // some browser voices never report a word
    get speaking() { return speechSynthesis.speaking; },
    stop: () => speechSynthesis.cancel(),
  };
  words.onstart = () => { speech.started = true; };
  words.onend = () => { speech.ended = true; };
  words.onerror = () => { speech.failed = true; };
  words.onboundary = (event) => {
    if (event.name !== "sentence") speech.word = text.slice(0, event.charIndex).split(/\s+/).filter(Boolean).length + 1;
  };
  speechSynthesis.cancel();
  speechSynthesis.speak(words);
  return speech;
}

let sound = null; // the AudioContext, made when a listener first asks for the voice or the crowd
function openSound() {
  if (!sound) {
    sound = new AudioContext();
    // A phone call or a locked screen stops it, and some browsers need a tap to go on.
    document.addEventListener("click", wakeSound);
  }
  wakeSound();
}
function wakeSound() {
  if (sound.state !== "running") sound.resume().catch(() => {});
}
/** Whether sound can be heard now, after a moment to wake it. */
async function soundRuns() {
  wakeSound();
  for (const until = Date.now() + 1000; sound.state !== "running" && Date.now() < until;) await sleep(50);
  return sound.state === "running";
}

/** The announcer's voice, played as the server sends it. */
function announcerVoice(gameId, entry, text) {
  const RATE = 24000;
  const cut = new AbortController();
  const pieces = []; // {at, from, source}: when a piece plays, and its place in the line
  const begins = []; // when each word begins, in seconds from the start of the line
  let length = 0; // seconds of sound so far
  let free = 0; // when the last piece ends
  let whole = false; // the server has sent everything
  let stopped = false;
  /** How far into the line the listener is, in seconds. */
  const place = () => {
    const piece = pieces.findLast((p) => p.at <= sound.currentTime);
    return piece ? piece.from + Math.min(sound.currentTime - piece.at, piece.source.buffer.duration) : -1;
  };
  function play(base64) {
    const bytes = Uint8Array.from(atob(base64), (c) => c.charCodeAt(0));
    const samples = new DataView(bytes.buffer);
    const buffer = sound.createBuffer(1, bytes.length / 2, RATE);
    const channel = buffer.getChannelData(0);
    for (let i = 0; i < channel.length; i++) channel[i] = samples.getInt16(i * 2, true) / 32768;
    const source = sound.createBufferSource();
    source.buffer = buffer;
    source.connect(sound.destination);
    // A little slack at the start, and again if the sound ran out.
    const at = free > sound.currentTime ? free : sound.currentTime + 0.15;
    source.start(at);
    pieces.push({ at, from: length, source });
    length += buffer.duration;
    free = at + buffer.duration;
  }
  function take(line) {
    const { audio, words = [], done } = JSON.parse(line);
    if (audio) play(audio);
    begins.push(...words);
    if (done) whole = true;
  }
  const speech = {
    failed: false,
    problem: null,
    get lost() {
      return new Error(sound.state === "running" ? "The announcer's voice stopped answering."
        : "This browser has stopped the sound. Press any button to bring the announcer back.");
    },
    get started() { return place() >= 0; },
    get ended() { return whole && sound.currentTime >= free; },
    get timed() { return begins.length > 0 || !whole; }, // else the service gave no times
    get word() { const now = place(); return begins.filter((at) => at <= now).length; },
    get speaking() { return sound.state === "running" && sound.currentTime < free + VOICE_GAP_S; },
    stop() {
      stopped = true;
      cut.abort();
      for (const { source } of pieces) source.stop();
    },
  };
  (async () => {
    try {
      if (!await soundRuns()) throw speech.lost; // don't pay for what nobody can hear
      if (stopped) return;
      const response = await fetch(`/api/games/${gameId}/speech`, {
        method: "POST", signal: cut.signal,
        headers: { "Content-Type": "application/json" }, body: JSON.stringify({ entry, text }),
      });
      if (!response.ok) {
        const { detail } = await response.json().catch(() => ({}));
        // 409: the AI's words came just too late, so the line on the screen stays unsaid.
        if (response.status === 409) return void (speech.failed = true);
        throw new Error(typeof detail === "string" ? detail : "The announcer's voice can't be reached.");
      }
      const reader = response.body.getReader();
      const decoder = new TextDecoder();
      let rest = "";
      for (;;) {
        const { value, done } = await reader.read();
        if (stopped) return;
        if (done) break;
        const lines = (rest + decoder.decode(value, { stream: true })).split("\n");
        rest = lines.pop();
        lines.filter(Boolean).forEach(take);
      }
      if (!whole) throw new Error("The announcer's voice was cut off.");
    } catch (error) {
      if (stopped) return;
      speech.problem = error;
      speech.failed = true;
    }
  })();
  return speech;
}

async function game(id, onLeave) {
  let [view, { voices, speech: canSpeak }] = await Promise.all([api(`games/${id}`), api("options")]);
  if (view.pregame) return [setLineup(id, view)];
  // The server is always a play ahead. `shown` is the board as the announcer has
  // told it so far, and `matchup` is the board at the start of the present play:
  // its batter and pitcher stay up until the call is over.
  let shown = view;
  let matchup = view;
  let lastPlay = null; // the last play or steal told: {roll, landed}, and a steal's own chart
  let landed = false; // whether that roll was made on the outcome table now showing
  const log = view.log;
  const lines = []; // the element showing each log entry
  let nowFrom = 0; // the first entry of the play in front; older ones are in the log
  let playing = false;
  let timer = null;

  const board = h("div", { class: "scroll" });
  const situation = h("section", { class: "situation", "aria-label": "Situation" });
  const chart = h("ul", {});
  const dice = h("span", { class: "dice" });
  const rolled = h("span", { class: "dim" });
  const key = h("span", { class: "key", "aria-hidden": "true" });
  const chartBox = h("details", { class: "chart", open: chartOpen() },
    h("summary", { onclick: () => remember("chart", chartBox.open ? "folded" : "open") }, h("span", {}, "Outcome table"), dice, rolled, key), chart);
  const three = (n) => String(n).padStart(3, "0");
  const SIZES = { bigger: ["\u25b2", "bigger than normal"], smaller: ["\u25bc", "smaller than normal"], same: ["=", "about normal"] };
  const mark = (size, extreme) => h("span", { class: `mark ${size}`, role: "img", "aria-label": (extreme ? "extremely " : "") + SIZES[size][1] },
    SIZES[size][0].repeat(extreme ? 2 : 1));
  const cards = { away: h("section", {}), home: h("section", {}) };
  const now = h("div", { class: "onair" });
  const heard = h("p", { class: "unseen", role: "status" }); // for screen readers: whole lines, not words
  const call = h("div", { class: "call", tabIndex: 0, role: "region", "aria-label": "Earlier plays, latest first" });
  const bench = h("form", { class: "bench" });
  const steal = h("div", { class: "bench" });
  const mustChange = h("p", { role: "status", hidden: true }, "Your pitcher left the game for a pinch hitter. Choose a new one to go on.");
  const after = h("div", {});
  const earlier = h("h2", { hidden: true }, "Earlier");

  // Off for every game opened, because the announcer's voice costs money.
  const reader = h("select", { "aria-label": "Read aloud", onchange: () => { hush(); if (reader.value === "announcer") openSound(); } },
    option("", "Off", true),
    "speechSynthesis" in window && option("browser", "Browser voice, free"),
    canSpeak && option("announcer", `Computer-made announcer, ${SPEECH_COST}`));
  let talking = null; // the voice now speaking
  const hush = () => { talking?.stop(); talking = null; crowd?.under(false); };
  /** The summary of a half-inning, right after the AI has given the score itself. */
  const summedUp = (entry, index) => entry.type === "half" && log[index - 1]?.state === "ai";
  /** Start saying a log entry, in whichever voice is chosen. */
  function say(entry, index) {
    hush();
    talking = reader.value === "announcer" ? announcerVoice(id, index, entry.text)
      : browserVoice(`${entry.text} ${changeNote(entry)}`);
    crowd?.under(true);
    return talking;
  }

  // The crowd is off for every game opened, too. It is shown `shown`, never `view`:
  // it must not cheer before the announcer has told the listener why.
  let crowd = null;
  const crowdBox = h("input", { type: "checkbox", onchange: () => {
    crowd?.leave();
    crowd = null;
    if (!crowdBox.checked) return;
    openSound();
    const mine = crowd = makeCrowd(sound, async (name) => {
      const file = await fetch(`crowd/${name}.mp3`);
      if (!file.ok) throw new Error("No such sound.");
      return file.arrayBuffer();
    });
    mine.see(shown);
    mine.under(Boolean(talking && !talking.ended && !talking.failed));
    mine.ready.catch(() => {
      if (crowd !== mine) return;
      crowd = null;
      crowdBox.checked = false;
      warn(new Error("The crowd noise couldn't be loaded. Try it again."));
    });
  } });
  const crowdLabel = h("label", {}, crowdBox, "Crowd noise");
  const listen = h("button", { type: "button", "aria-pressed": "false", onclick: () => setPlaying(!playing) }, "Listen");
  const next = h("button", { type: "button", class: "main", title: "Space", onclick: action(() => {
    if (calling()) return skip();
    // A second press meant for "Skip ahead" would throw the roll away unseen.
    if (speaking && Date.now() - speaking.overAt < DOUBLE_PRESS_MS) return;
    return advance("play");
  }) }, "Next play");
  const half = h("button", { type: "button", onclick: action(() => advance("half")) }, "Finish half");
  const end = h("button", { type: "button", onclick: action(() => { setPlaying(false); return advance("end"); }) }, "Finish game");
  const announcer = voiceMenu(voices, view.voice, { "aria-label": "Announcer", onchange: () => chooseVoice() });
  const booth = h("div", { class: "announcer" }, h("label", {}, "Announcer", announcer));
  const boothNote = h("p", { class: "dim", role: "status" });
  const controls = h("div", { class: "controls" }, next, listen, half, end,
    (canSpeak || "speechSynthesis" in window) && h("label", {}, "Read aloud", reader),
    "AudioContext" in window && crowdLabel);

  // One request at a time, whichever button, key or timer asked for it.
  let pending = Promise.resolve();
  function show(fresh, how) {
    if (how === "whole") {
      log.length = 0;
      lines.length = 0;
      nowFrom = 0;
      fill(now);
      fill(call);
    }
    log.push(...fresh.log);
    view = fresh;
    if (how === "spoken") telling = tell(fresh.log).catch(warn);
    else showAtOnce(fresh.log);
    collectCalls();
    return fresh.log;
  }

  // The AI announcer's words arrive a second or two after the canned line and
  // take its place, in order.
  const waiting = (entry) => entry.state === "waiting";
  let collecting = false;
  let left = false;
  async function collectCalls() {
    if (collecting) return;
    collecting = true;
    while (!left && log.some(waiting)) {
      await sleep(600);
      try {
        const { calls } = await api(`games/${id}/calls?since=${Math.max(0, log.findIndex(waiting))}`);
        calls.forEach(putCall);
      } catch (error) {
        if (error.status === 404) break; // deleted in another tab
        await sleep(3000);
      }
    }
    collecting = false;
  }
  function putCall({ entry, text, state, told }) {
    const line = log[entry];
    if (!line || !waiting(line) || state === "waiting") return;
    Object.assign(line, { text, state, told });
    if (lines[entry] && entry !== speaking?.entry) redraw(entry); // else when it has been said
    drawBooth();
  }
  async function called(entries, turn = {}) {
    for (const give = Date.now() + CALL_WAIT_MS; entries.some(waiting) && !left && !turn.skip && Date.now() < give;) await sleep(100);
  }

  // --- Telling a play: the words come at the pace of speech, and the board
  // changes only when the announcer has given the result away.

  // While a play is being told: {skip, entry, over, overAt, hurry}. `over`
  // is when its description has ended and only the roll is being shown; `hurry` ends that too.
  let speaking = null;
  const calling = () => speaking && !speaking.over;
  let telling = Promise.resolve();
  const skip = () => { if (speaking) speaking.skip = true; };

  async function tell(entries) {
    const turn = speaking = { skip: false, entry: -1 };
    const first = log.length - entries.length;
    latest++; // whatever was being read aloud is old news
    moveDown();
    drawControls();
    mustChange.hidden = true; // until this has been told
    steal.className = "bench told"; // his odds are old news: out of sight, but keep his place
    try {
      for (const [i, entry] of entries.entries()) {
        if (left) return;
        if (i > 0) await rest(LINE_GAP_MS, turn);
        await sayLine(entry, first + i, turn, entry.board ?? (i === entries.length - 1 ? view : null));
      }
    } finally {
      speaking = null;
      if (!left) caughtUp();
    }
  }

  /** Wait, unless the listener skips ahead. */
  async function rest(ms, turn) {
    for (const until = Date.now() + ms; !turn.skip && !left && Date.now() < until;) await sleep(50);
  }

  async function sayLine(entry, index, turn, board) {
    if (waiting(entry)) {
      const pause = h("p", { class: "dim" }, "\u2026");
      now.append(pause);
      await called([entry], turn);
      pause.remove();
    }
    turn.entry = index;
    const words = entry.text.split(/\s+/).filter(Boolean);
    const spans = words.map((word) => h("span", { class: "unsaid" }, `${word} `));
    lines[index] = h("p", { class: entry.type, "aria-hidden": "true" }, spans);
    now.append(lines[index]);
    const told = Math.min(entry.told ?? words.length, words.length);
    let said = 0;
    let open = false;
    const sayTo = (count) => {
      while (said < count) spans[said++].className = "";
      if (open || said < told || !board) return;
      open = true;
      // While the sound is interrupted, reactions would wait and then come all at once.
      if (rolls(entry) && sound?.state === "running") {
        crowd?.react(shown, board, entry.facts.outcome, view.finished && index === log.findLastIndex(rolls));
      }
      // The man at bat stays up while the announcer is still talking about him.
      showBoard(board, rolls(entry));
    };

    const unsaid = reader.value && summedUp(entry, index); // shown at once, so nothing is heard twice
    let speech = reader.value && !turn.skip && !unsaid ? say(entry, index) : null;
    const patience = VOICE_START_MS[reader.value];
    const begun = performance.now();
    const giveUp = begun + (patience ?? 0) + 3 * words.reduce((sum, word) => sum + wordMs(word), 0);
    let due = begun + 300;
    let quiet = 0; // since when the voice has said nothing
    while (!turn.skip && !left && !unsaid && !speech?.ended && (said < words.length || speech)) {
      const time = performance.now();
      quiet = speech?.started && !speech.speaking ? quiet || time : 0;
      if (speech && (speech.failed || speech !== talking || time > giveUp || (quiet && time - quiet > 500)
          || (!speech.started && time - begun > patience))) {
        const why = speech.problem ?? (speech === talking && !speech.failed && speech.lost);
        if (why) warn(why);
        if (speech === talking) hush();
        speech = null; // turned off, stuck, or no voice after all: go on in silence
        due = time;
      } else if (speech?.started && speech.timed) {
        sayTo(Math.min(speech.word, words.length)); // the voice says where it is
      } else if (speech && !speech.started) {
        due = time;
      } else {
        // A voice that doesn't say where it is may be behind: the news waits for its end.
        const limit = speech ? Math.max(0, told - 1) : words.length;
        while (said < limit && time >= due) {
          due += wordMs(words[said]);
          sayTo(said + 1);
        }
      }
      await sleep(40);
    }
    if (left) return;
    if (speech && !speech.ended) hush();
    crowd?.under(false);
    sayTo(words.length);
    turn.entry = -1;
    redraw(index);
    const roll = rolls(entry) && !chartBox.hidden ? ` Roll ${three(entry.facts.roll)}, ${entry.facts.landed.toLowerCase()}.` : "";
    heard.textContent = `${entry.text} ${changeNote(entry)}${roll}`;
    if (rolls(entry)) await showRoll(entry, turn);
    if (left) return;
    // Bring up the next batter, unless the inning or the game is over.
    if (board && shown.outs < 3 && !view.finished) showBoard(shown, false);
  }

  /** The dice come out only when the whole description is over, even if it was
      skipped. They stay for a moment, unless the listener has already moved on. */
  async function showRoll(entry, turn) {
    lastPlay = entry.facts;
    landed = true;
    drawChart();
    if (chartBox.hidden) return;
    turn.over = true;
    turn.overAt = Date.now();
    drawControls();
    for (const until = Date.now() + ROLL_MS; !turn.hurry && !left && Date.now() < until;) await sleep(50);
    turn.over = false;
    drawControls();
  }

  /** A play or a steal: something the dice decided, unless it really happened. */
  const rolls = (entry) => entry.type === "play" || entry.type === "steal";

  /** Clear the front for the next play. */
  function moveDown() {
    for (; nowFrom < lines.length; nowFrom++) call.prepend(lines[nowFrom]);
    fill(now);
    earlier.hidden = !call.firstChild;
  }
  function redraw(index) {
    lines[index].replaceWith(lines[index] = drawLine(log[index]));
  }
  /** Show lines without telling them: a jump ahead, or a game just opened. */
  function showAtOnce(entries) {
    moveDown();
    lines.push(...entries.map(drawLine));
    const last = Math.max(0, log.findLastIndex((e) => rolls(e) || e.type === "opening"));
    for (; nowFrom < last; nowFrom++) call.prepend(lines[nowFrom]);
    now.append(...lines.slice(nowFrom));
    lastPlay = entries.findLast(rolls)?.facts ?? lastPlay;
    showBoard(view, false);
    caughtUp();
  }
  const chooseVoice = action(async () => {
    try {
      await change("voice", { voice: announcer.value || null });
    } finally {
      announcer.value = view.voice ?? "";
    }
  });
  function drawBooth() {
    // Another tab may have changed it. Don't move it under someone choosing.
    if (document.activeElement !== announcer) announcer.value = view.voice ?? "";
    // It goes when the game is over, so not before the last play has been told.
    if (!speaking) booth.hidden = !voices.length || !view.can_announce;
    const last = log.findLast((e) => e.state && !waiting(e));
    boothNote.hidden = booth.hidden || !view.voice;
    const trouble = {
      over_budget: "The AI announcer has reached its spending limit, so these are canned lines.",
      trouble: "The AI announcer can't be reached, so these are canned lines. It will keep trying.",
    }[last?.state];
    const about = voices.find((v) => v.key === view.voice)?.about ?? "";
    const text = trouble ?? `${about} ${AI_COST} If you finish a half or a game at once, it calls only the last play.`;
    if (boothNote.textContent !== text) boothNote.textContent = text;
  }
  /** Change the game and tell what happened. A call still going on is cut short,
      unless `polite`. */
  function change(path, body, { polite = false, spoken = true } = {}) {
    const run = pending.then(async () => {
      if (!polite && speaking) speaking.skip = speaking.hurry = true;
      await telling;
      if (view.finished) return [];
      let fresh;
      try {
        fresh = await api(`games/${id}/${path}`, "POST", body);
      } catch (error) {
        // Refused, perhaps because another tab moved this game on: catch up.
        if (!(error instanceof TypeError)) {
          const current = await api(`games/${id}`).catch(() => null);
          if (current && current.log_size !== log.length) show(current, "whole");
        }
        throw error;
      }
      if (fresh.log_size === log.length + fresh.log.length) return show(fresh, spoken ? "spoken" : "at once");
      show(await api(`games/${id}`), "whole"); // another tab played some of it
      return log.slice(-fresh.log.length || log.length);
    });
    pending = run.catch(() => {});
    return run;
  }

  async function advance(until) {
    const jump = until !== "play";
    const lately = await change("advance", { until }, { spoken: !jump });
    if (jump && reader.value) readOut(lately.slice(-2));
  }

  /** Read out the end of a jump, which is on the screen already. */
  let latest = 0;
  async function readOut(entries) {
    const turn = ++latest;
    await called(entries);
    for (const entry of entries) {
      if (turn !== latest || left || !reader.value) return;
      if (summedUp(entry, log.indexOf(entry))) continue;
      const speech = say(entry, log.indexOf(entry));
      const giveUp = Date.now() + VOICE_START_MS[reader.value];
      while (speech === talking && !speech.ended && !speech.failed && (speech.started ? speech.speaking : Date.now() < giveUp)) await sleep(100);
      if (speech === talking) crowd?.under(false);
      if (speech.problem) return warn(speech.problem);
    }
  }

  function setPlaying(on) {
    playing = on && !view.finished;
    clearTimeout(timer);
    drawControls();
    if (playing) keepPlaying(++listening);
  }

  let listening = 0; // which press of Listen is running
  async function keepPlaying(turn) {
    const stopped = () => !playing || turn !== listening;
    try {
      await telling;
      if (stopped()) return;
      await change("advance", { until: "play" }, { polite: true });
      await telling;
      if (stopped()) return;
      timer = setTimeout(() => keepPlaying(turn), PLAY_GAP_MS);
    } catch (error) {
      setPlaying(false);
      warn(error);
    }
  }

  function drawControls() {
    next.textContent = calling() ? "Skip ahead" : "Next play";
    listen.textContent = playing ? "Pause" : "Listen";
    listen.setAttribute("aria-pressed", String(playing));
  }

  /** `during` a play, its batter and pitcher stay up. */
  function showBoard(board, during) {
    shown = board;
    crowd?.see(board);
    if (!during) {
      matchup = board;
      landed = false;
    }
    drawBoard();
    drawSituation();
    drawChart();
    drawCard("away");
    drawCard("home");
  }

  function drawBoard() {
    const columns = Math.max(9, shown.inning);
    const row = (side) => {
      const team = shown.teams[side];
      const cells = Array.from({ length: columns }, (_, i) => {
        const runs = team.innings[i];
        const now = !shown.finished && side === shown.batting && i === shown.inning - 1;
        return h("td", { class: now ? "now" : null }, runs === null ? "X" : runs ?? "");
      });
      return h("tr", {}, h("th", { scope: "row" }, h("span", { class: "long" }, `${team.year} ${team.name}`),
        h("span", { class: "short" }, `${team.year} ${team.team_id}`)), cells,
        h("td", { class: "total gap" }, team.runs), h("td", {}, team.hits), h("td", {}, team.errors));
    };
    fill(board, h("table", { class: "linescore" },
      h("thead", {}, h("tr", {}, h("th", {}), Array.from({ length: columns }, (_, i) => h("th", { scope: "col" }, i + 1)),
        h("th", { class: "gap", scope: "col" }, "R"), h("th", { scope: "col" }, "H"), h("th", { scope: "col" }, "E"))),
      h("tbody", {}, row("away"), row("home"))));
  }

  function diamond() {
    const names = ["first", "second", "third"];
    const on = shown.bases.map((name, i) => name && `${name} on ${names[i]}`).filter(Boolean);
    const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
    svg.setAttribute("viewBox", "0 0 54 44");
    svg.setAttribute("class", "diamond");
    svg.setAttribute("role", "img");
    svg.setAttribute("aria-label", on.join(", ") || "Bases empty");
    [[36, 22], [21, 7], [6, 22]].forEach(([x, y], i) => {
      const base = document.createElementNS("http://www.w3.org/2000/svg", "rect");
      Object.entries({ x, y, width: 12, height: 12, transform: `rotate(45 ${x + 6} ${y + 6})` })
        .forEach(([k, v]) => base.setAttribute(k, v));
      if (shown.bases[i]) base.setAttribute("class", "on");
      svg.append(base);
    });
    return { svg, words: on.join(", ") || "Bases empty" };
  }

  function drawSituation() {
    situation.hidden = shown.finished;
    if (shown.finished) return;
    const { batter, pitcher } = matchup.at_bat;
    const { svg, words } = diamond();
    fill(situation,
      h("div", { class: "count" }, svg, h("div", {},
        h("strong", {}, `${shown.half === "top" ? "Top" : "Bottom"} of the ${ordinal(shown.inning)}`),
        h("span", { class: "dim" }, `${shown.outs} out`))),
      h("div", {}, h("span", { class: "dim" }, "At bat"), h("strong", {}, batter.name),
        h("span", { class: "dim" }, `${batter.today} today.`,
          batter.avg && ` Season: ${batter.avg}, ${batter.hr} HR, ${batter.rbi} RBI`)),
      h("div", {}, h("span", { class: "dim" }, "Pitching"), h("strong", {}, pitcher.name),
        pitcher.condition && h("span", { class: `condition ${pitcher.condition}` }, pitcher.condition),
        h("span", { class: "dim" }, `${pitcher.faced} faced${pitcher.near_limit ? ", near his usual limit" : ""}.`,
          pitcher.record && ` Season: ${pitcher.record}, ${pitcher.era} ERA`)),
      h("div", { style: "grid-column: 1 / -1" }, words));
  }

  /** Every result this batter can have against this pitcher, by the numbers that
      give it, as on a tabletop card, each marked against an average at-bat of the
      era. The roll shows once the call is over, and a steal's odds with it. */
  function drawChart() {
    const table = matchup.at_bat?.chart; // a replay of a real game has none
    // A steal's two rows, and blanks to keep the page from moving.
    const rows = table && landed && lastPlay.chart
      ? [...lastPlay.chart, ...table.slice(lastPlay.chart.length).map(() => null)] : table;
    chartBox.hidden = shown.finished || !rows;
    if (chartBox.hidden) return;
    const range = ({ low, high }) => (high === low ? "\u2014" : high === low + 1 ? three(low) : `${three(low)}\u2013${three(high - 1)}`);
    fill(chart, rows.map((row) => {
      if (!row) return h("li", { class: "blank" }, h("span", {}, "\u00a0"), " ", h("strong", {}, "\u00a0"));
      const hit = landed && lastPlay.roll >= row.low && lastPlay.roll < row.high;
      return h("li", { class: [hit && "hit", row.high === row.low && "never", row.extreme && `extreme ${row.size}`].filter(Boolean).join(" ") || null }, h("span", {}, row.name), " ", h("strong", {}, range(row),
        // Nothing to compare when it can't happen to anyone here.
        (row.high > row.low || row.normal > 0) && [" ", mark(row.size, row.extreme)]));
    }));
    fill(key, ["bigger", "smaller", "same"].map((size) => h("span", {}, mark(size), ` ${SIZES[size][1]}`)), h("span", {}, `for ${matchup.at_bat.chart_era}`), h("span", {}, "\u25b2\u25b2 \u25bc\u25bc extreme"));
    fill(dice, [...(landed ? three(lastPlay.roll) : "   ")].map((digit) => h("span", {}, digit)));
    // A game saved before there were outcome tables has plays without a roll.
    rolled.textContent = lastPlay?.roll === undefined ? "" : landed ? lastPlay.landed : `Last roll ${three(lastPlay.roll)}, ${lastPlay.landed.toLowerCase()}`;
  }

  function drawCard(side) {
    const team = shown.teams[side];
    const ran = (key, title) => {
      const men = team.batters.filter((b) => b[key]).map((b) => (b[key] > 1 ? `${b.name} ${b[key]}` : b.name));
      return men.length > 0 && h("p", { class: "ran" }, h("span", { class: "dim" }, `${title}: `), men.join(", "));
    };
    const upNow = (b) => !shown.finished && side === matchup.batting && b.active && b.slot === matchup.teams[side].up;
    fill(cards[side],
      h("h2", {}, `${team.year} ${team.name}`, !view.real?.replay && h("span", { class: "dim" }, view.user_side === side ? " (you)" : " (computer)")),
      h("div", { class: "card" },
        table([["Pos", "position"], ["Batter", "name"], ["AB", "AB", 1], ["R", "R", 1], ["H", "H", 1], ["BI", "RBI", 1]],
          team.batters, (b) => ({ class: [upNow(b) && "up", !b.active && "out", b.sub && "sub"].filter(Boolean).join(" ") || null })),
        ran("SB", "Stolen bases"), ran("CS", "Caught stealing"),
        h("p", {}),
        table([["IP", "IP"], ["Pitcher", "name"], ["H", "H", 1], ["R", "R", 1], ["BB", "BB", 1], ["K", "K", 1]],
          team.pitchers, (p) => ({ class: p.active ? null : "out" }))));
  }

  let benchShown = "";
  let benchKind = null;
  let benchFor = null; // the man the choice would replace
  function drawBench() {
    const { kind, players, replaces } = view.options;
    bench.hidden = !kind;
    mustChange.hidden = !view.needs_pitcher;
    benchFor = replaces;
    // Leave the menu alone while it is still right: the user may be choosing.
    const wanted = JSON.stringify([kind, players]);
    if (!kind || wanted === benchShown) return;
    benchShown = wanted;
    // A choice holds only for the same job: a chosen reliever isn't a pinch hitter.
    const chosen = kind === benchKind ? bench.querySelector("select")?.value : "";
    benchKind = kind;
    // Nobody is chosen until the user chooses, so no one goes in by accident.
    const choice = h("select", { required: true, "aria-label": kind === "pitcher" ? "Reliever" : "Pinch hitter" },
      option("", kind === "pitcher" ? "Choose a reliever" : "Choose a pinch hitter"), players.map((p) =>
        option(p.id, kind === "pitcher" ? `${p.name}, ${p.record}, ${p.era} ERA` : `${p.name}, ${p.avg}, ${p.hr} HR`, p.id === chosen)));
    fill(bench, choice, h("button", { disabled: players.length === 0 },
      kind === "pitcher" ? "Change pitcher" : "Send up to hit"));
    bench.onsubmit = action(() => change("substitute", { player_in: choice.value, replaces: benchFor, kind }));
  }

  /** The user's own runner, if one could go now, with his chances. */
  function drawSteal() {
    const option = view.steal;
    steal.className = "bench";
    steal.hidden = !option;
    if (!option) return fill(steal);
    const [safe] = option.chart;
    fill(steal, h("button", { type: "button", onclick: action(() => change("steal", { runner: option.runner, base: option.base })) },
      `Send ${option.name} to steal ${option.base}`),
    h("span", { class: "dim" }, `Safe on ${three(0)}\u2013${three(safe.high - 1)}`, " ", mark(safe.size),
      `, normal for ${view.at_bat.chart_era} ${three(0)}\u2013${three(safe.normal - 1)}`));
  }

  /** Who made a pitching change and why, under the announcer's line. */
  function changeNote({ type, facts }) {
    if (type !== "change" || !facts.by_computer) return "";
    const plural = (n, word) => `${n} ${word}${n === 1 ? "" : "s"}`;
    return `Computer manager: ${facts.player_out} was ${facts.why}. `
      + `${plural(facts.batters_faced, "batter")} faced, ${plural(facts.runs_allowed, "run")} allowed.`;
  }

  const drawLine = (e) => h("p", { class: `${e.type} ${e.tone} ${waiting(e) ? "waiting" : ""}`.trim() }, e.text,
    e.type === "play" && e.facts.runs > 0 && h("span", { class: "tally" }, `${e.score[0]}-${e.score[1]}`),
    changeNote(e) && h("span", { class: "why" }, changeNote(e)));

  /** The announcer has told everything the server has. */
  function caughtUp() {
    if (view.finished) playing = false;
    drawBooth();
    drawBench();
    drawSteal();
    drawControls();
    controls.hidden = view.finished;
    if (view.finished) {
      crowd?.leave(5, 12); // time to enjoy it, and then home
      const [href, text] = view.season_id ? [`#/season/${view.season_id}`, "Back to the standings"]
        : view.real ? ["#/real", "Find another real game"] : ["#/new-game", "Play another game"];
      // The other controls go, so the way to turn the crowd off comes along here.
      fill(after, crowd && h("div", { class: "controls" }, crowdLabel), view.real?.result && h("p", {}, view.real.result), h("p", {}, h("a", { href }, text)));
    }
  }

  const onKey = (event) => {
    if (event.code !== "Space" || event.target.closest("button, select, input, a, summary")) return;
    event.preventDefault();
    if (!controls.hidden && !event.repeat) next.click();
  };
  document.addEventListener("keydown", onKey);
  onLeave(() => {
    left = true;
    setPlaying(false);
    hush();
    crowd?.leave();
    document.removeEventListener("keydown", onKey);
  });

  document.title = view.label;
  showBoard(view, false);
  drawBooth();
  if (log.length === 1 && !view.finished) telling = tell(log).catch(warn); // a new game: say hello
  else showAtOnce(log);
  collectCalls();
  return [
    board, situation, chartBox,
    h("div", { class: "booth" }, cards.away,
      h("section", { class: "radio" }, view.real?.caution && h("p", { class: "dim" }, view.real.caution),
        controls, mustChange, bench, now, steal, heard, after, earlier, call, booth, boothNote), cards.home),
  ];
}

// --- A league, a series or a real season -------------------------------------

async function season(id, onLeave) {
  const page = h("div", { class: "league" });
  const teamPage = h("section", { "aria-live": "polite" });
  let halt = false; // the user has pressed Stop

  const showTeam = (key) => action(async () => {
    const team = await api(`seasons/${id}/teams/${encodeURIComponent(key)}`);
    fill(teamPage, h("h2", {}, team.name),
      team.batting.length === 0 ? h("p", { class: "dim" }, "No games played yet.") : [
        table([["Batter", "name"], ...["AVG", "AB", "R", "H", "2B", "3B", "HR", "RBI", "BB", "K", "SB", "CS"].map((k) => [k, k, 1])], team.batting),
        h("p", {}),
        table([["Pitcher", "name"], ...["ERA", "IP", "H", "R", "ER", "BB", "K"].map((k) => [k, k, 1])], team.pitching)]);
    teamPage.scrollIntoView({ behavior: "smooth", block: "start" });
  });

  let left = false;
  onLeave(() => { left = true; });

  /** Ask for something the server does one at a time, and wait our turn. */
  async function inTurn(what, body) {
    for (let tries = 0; ; tries++) {
      try {
        return await api(`seasons/${id}/${what}`, "POST", body);
      } catch (error) {
        if (error.status !== 429 || tries === 5 || left) throw error;
        await sleep(1000);
      }
    }
  }

  function draw(s, simulating = false) {
    // The server works a few seconds at a time, so that a long season can be watched and stopped.
    const sim = (through) => action(async () => {
      fill(teamPage);
      halt = false;
      let now = s;
      try {
        do {
          draw(now, true);
          now = await inTurn("sim", { through });
        } while (now.more && !halt && !left);
      } finally {
        draw(now);
      }
    });
    const play = action(async () => go(`#/game/${(await inTurn("play")).id}`));
    const buttons = simulating
      ? [h("button", { onclick: (event) => { halt = true; event.currentTarget.disabled = true; } }, "Stop"),
        h("span", { role: "status" }, "Simulating...")]
      : s.open_game ? [h("button", { class: "main", onclick: play }, "Return to your game")]
      : [
        s.next_game && h("button", { class: "main", onclick: play }, s.user_team ? "Play your next game" : "Listen to the next game"),
        h("button", { onclick: sim("day") }, s.best_of ? "Sim one game" : "Sim one day"),
        s.next_game && !s.best_of && h("button", { onclick: sim("my_game") }, "Sim up to your game"),
        h("button", { onclick: sim("end") }, "Sim the rest"),
      ];
    const leaderTitles = { AVG: "Batting average", HR: "Home runs", RBI: "Runs batted in", SB: "Stolen bases", ERA: "Earned run average", SO: "Strikeouts" };
    fill(page,
      h("h1", {}, s.label),
      s.finished
        ? h("p", {}, s.outcome)
        : s.best_of ? h("p", {}, `${s.status}. `,
          h("span", { class: "dim" }, `Game ${s.day + 1}: ${s.next_game.away} at ${s.next_game.home}.`))
          : h("p", {}, `Day ${s.day + 1} of ${s.days}. `,
            s.next_game && h("span", { class: "dim" }, `Your next game: ${s.next_game.away} at ${s.next_game.home}, day ${s.next_game.day + 1}.`)),
      !s.finished && h("div", { class: "controls" }, buttons),
      s.next_game && s.user_team && h("p", { class: "dim" }, "If you simulate one of your team's games, the computer manages your team in it, pitchers included.",
        !s.best_of && " \"Sim up to your game\" leaves the next one for you."),
      (s.groups.length ? s.groups : [{ name: s.best_of ? "The series" : "Standings", rows: s.standings }]).map((group) => [h("h2", {}, group.name), table([["Team", (r) => h("button", { class: "plain", onclick: showTeam(r.key) }, r.team)],
        ...["W", "L", "PCT", "GB", "RS", "RA"].map((k) => [k, k, 1])],
      group.rows, (r) => ({ class: r.mine ? "mine" : null }))]),
      teamPage,
      s.results.length > 0 && [
        h("h2", {}, "Leaders"),
        h("div", { class: "leaders" }, Object.entries(leaderTitles).map(([key, title]) =>
          h("div", {}, table([[title, (r) => h("span", {}, r.name, h("span", { class: "dim" }, ` ${r.team}`))],
            ["", "value", 1]], s.leaders[key].slice(0, 5))))),
        h("h2", {}, "Latest results"),
        table([[s.best_of ? "Game" : "Day", (r) => String(r.day + 1)], ["Visitors", "away"], ["", "away_score", 1], ["Home", "home"], ["", "home_score", 1],
          ["Innings", "innings", 1]], s.results)],
      s.my_games.length > 0 && [
        h("h2", {}, s.user_team ? "Games you played" : "Games you heard"),
        h("ul", { class: "list" }, s.my_games.map((g) => h("li", {}, h("a", { href: `#/game/${g.id}` }, g.label))))]);
  }
  draw(await api(`seasons/${id}`));
  return [page];
}

// --- Routing ---------------------------------------------------------------

const routes = { "": home, "new-game": newGame, "new-season": newSeason, real: realGames, "real-game": realGame, game, season };
let visit = 0;

async function render() {
  leavePage();
  let stop = () => {};
  leavePage = () => stop();
  notice.hidden = true;
  document.title = "Baseball Radio";
  const turn = ++visit;
  const [, name = "", id] = location.hash.split("/");
  try {
    const content = await (routes[name] ?? home)(id, (fn) => { stop = fn; });
    if (turn !== visit) return stop(); // they moved on while this loaded
    fill(screen, content);
    window.scrollTo(0, 0);
  } catch (error) {
    if (turn !== visit) return;
    fill(screen, h("p", {}, h("a", { href: "#/" }, "Back to the front page")));
    warn(error);
  }
}

window.addEventListener("hashchange", render);
render();
