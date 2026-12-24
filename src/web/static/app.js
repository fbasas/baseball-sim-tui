// The browser screen. Hash routes pick a page; the server holds all state.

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
    throw new Error(typeof data.detail === "string" ? data.detail : "The server couldn't do that. Try again.");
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
      h("button", { onclick: () => go("#/new-season") }, "Start a league")),
    seasons.length > 0 && [h("h2", {}, "Leagues"),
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

async function newGame() {
  const { years } = await api("options");
  const starter = h("select", {});
  const starterField = field("Your starting pitcher", starter);
  // "" is computer vs computer; otherwise the side the user manages.
  const manage = { value: "home" };
  const seat = (value, title, detail) => h("label", { class: "seat" },
    h("input", {
      type: "radio", name: "seat", checked: value === manage.value,
      onchange: () => { manage.value = value; refresh().catch(warn); },
    }), h("span", {}, h("strong", {}, title), h("span", { class: "dim" }, detail)));
  let latest = 0;
  async function refresh() {
    const turn = ++latest;
    starterField.hidden = !manage.value;
    if (!manage.value) return;
    const pick = (manage.value === "home" ? homeTeam : away).value();
    if (!pick.team_id) return;
    const pitchers = await api(`teams/${pick.year}/${encodeURIComponent(pick.team_id)}/starters`);
    if (turn !== latest) return;
    fill(starter, option("", "Let the manager decide"),
      ...pitchers.map((p) => option(p.id, `${p.name}, ${p.record}, ${p.era} ERA`)));
  }
  const away = teamPicker("Visitors", years, 1927, "NYA", refresh);
  const homeTeam = teamPicker("Home", years, 1975, "CIN", refresh);
  await Promise.all([away.load(), homeTeam.load()]);

  return [
    h("h1", {}, "New game"),
    h("form", {
      onsubmit: action(async () => {
        const game = await api("games", "POST", {
          away: away.value(), home: homeTeam.value(),
          manage: manage.value || null,
          starter_id: (manage.value && starter.value) || null,
        });
        go(`#/game/${game.id}`);
      }),
    },
    h("fieldset", { class: "seats" }, h("legend", {}, "Who manages?"),
      seat("home", "You manage the home team", "You choose the pitchers and pinch hitters. The computer runs the visitors."),
      seat("away", "You manage the visitors", "You choose the pitchers and pinch hitters. The computer runs the home team."),
      seat("", "Computer vs computer", "The computer runs both teams and pulls pitchers as they tire. Sit back and listen.")),
    h("div", { class: "pickers" }, away.el, homeTeam.el),
    starterField,
    h("p", {}, h("button", { class: "main" }, "Play ball"))),
  ];
}

const FAMOUS = [["NYA", 1927], ["CIN", 1975], ["BRO", 1955], ["SLN", 1942], ["OAK", 1973], ["NYN", 1986], ["BOS", 2004], ["HOU", 2017]];

async function newSeason() {
  const { years, league_sizes: sizes, games_per_opponent: lengths } = await api("options");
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

  return [
    h("h1", {}, "New league"),
    h("form", {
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
    h("p", {}, h("button", { class: "main" }, "Start the season"))),
  ];
}

// --- A game ----------------------------------------------------------------

const PACE_MS = 3500; // between plays when listening without the voice

async function game(id, onLeave) {
  let view = await api(`games/${id}`);
  const log = view.log;
  let playing = false;
  let timer = null;

  const board = h("div", { class: "scroll" });
  const situation = h("section", { class: "situation", "aria-label": "Situation" });
  const cards = { away: h("section", {}), home: h("section", {}) };
  const call = h("div", { class: "call", role: "log", tabIndex: 0, "aria-label": "Play by play" });
  const bench = h("form", { class: "bench" });
  const after = h("p", {});

  const voice = h("input", { type: "checkbox", onchange: () => { if (!voice.checked) speechSynthesis.cancel(); } });
  const listen = h("button", { type: "button", "aria-pressed": "false", onclick: () => setPlaying(!playing) }, "Listen");
  const next = h("button", { type: "button", class: "main", title: "Space", onclick: action(() => advance("play")) }, "Next play");
  const half = h("button", { type: "button", onclick: action(() => advance("half")) }, "Finish half");
  const end = h("button", { type: "button", onclick: action(() => { setPlaying(false); return advance("end"); }) }, "Finish game");
  const controls = h("div", { class: "controls" }, next, listen, half, end,
    "speechSynthesis" in window && h("label", {}, voice, "Read aloud"));

  // One request at a time, whichever button, key or timer asked for it.
  let pending = Promise.resolve();
  function show(fresh, whole) {
    if (whole) {
      log.length = 0;
      fill(call);
    }
    log.push(...fresh.log);
    view = fresh;
    draw(fresh.log);
    return fresh.log;
  }
  function change(path, body) {
    const run = pending.then(async () => {
      if (view.finished) return [];
      let fresh;
      try {
        fresh = await api(`games/${id}/${path}`, "POST", body);
      } catch (error) {
        // Refused, perhaps because another tab moved this game on: catch up.
        if (!(error instanceof TypeError)) {
          const now = await api(`games/${id}`).catch(() => null);
          if (now && now.log_size !== log.length) show(now, true);
        }
        throw error;
      }
      if (fresh.log_size === log.length + fresh.log.length) return show(fresh, false);
      show(await api(`games/${id}`), true); // another tab played some of it
      return fresh.log;
    });
    pending = run.catch(() => {});
    return run;
  }

  async function advance(until) {
    const heard = await change("advance", { until });
    if (!playing && voice.checked) speak(heard.slice(-2));
  }

  function speak(entries) {
    speechSynthesis.cancel();
    return new Promise((done) => {
      const words = new SpeechSynthesisUtterance(entries.map((e) => `${e.text} ${changeNote(e)}`).join(" "));
      words.onend = words.onerror = done;
      speechSynthesis.speak(words);
    });
  }

  function setPlaying(on) {
    playing = on && !view.finished;
    clearTimeout(timer);
    listen.textContent = playing ? "Pause" : "Listen";
    listen.setAttribute("aria-pressed", String(playing));
    if (!playing && "speechSynthesis" in window) speechSynthesis.cancel();
    if (playing) keepPlaying();
  }

  async function keepPlaying() {
    try {
      const heard = await change("advance", { until: "play" });
      if (!playing) return;
      if (voice.checked) await speak(heard);
      if (!playing) return;
      if (view.finished) return setPlaying(false);
      timer = setTimeout(keepPlaying, voice.checked ? 400 : PACE_MS);
    } catch (error) {
      setPlaying(false);
      warn(error);
    }
  }

  function drawBoard() {
    const shown = Math.max(9, view.inning);
    const row = (side) => {
      const team = view.teams[side];
      const cells = Array.from({ length: shown }, (_, i) => {
        const runs = team.innings[i];
        const now = !view.finished && side === view.batting && i === view.inning - 1;
        return h("td", { class: now ? "now" : null }, runs === null ? "X" : runs ?? "");
      });
      return h("tr", {}, h("th", { scope: "row" }, h("span", { class: "long" }, `${team.year} ${team.name}`),
        h("span", { class: "short" }, `${team.year} ${team.team_id}`)), cells,
        h("td", { class: "total gap" }, team.runs), h("td", {}, team.hits), h("td", {}, team.errors));
    };
    fill(board, h("table", { class: "linescore" },
      h("thead", {}, h("tr", {}, h("th", {}), Array.from({ length: shown }, (_, i) => h("th", { scope: "col" }, i + 1)),
        h("th", { class: "gap", scope: "col" }, "R"), h("th", { scope: "col" }, "H"), h("th", { scope: "col" }, "E"))),
      h("tbody", {}, row("away"), row("home"))));
  }

  function diamond() {
    const names = ["first", "second", "third"];
    const on = view.bases.map((name, i) => name && `${name} on ${names[i]}`).filter(Boolean);
    const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
    svg.setAttribute("viewBox", "0 0 54 44");
    svg.setAttribute("class", "diamond");
    svg.setAttribute("role", "img");
    svg.setAttribute("aria-label", on.join(", ") || "Bases empty");
    [[36, 22], [21, 7], [6, 22]].forEach(([x, y], i) => {
      const base = document.createElementNS("http://www.w3.org/2000/svg", "rect");
      Object.entries({ x, y, width: 12, height: 12, transform: `rotate(45 ${x + 6} ${y + 6})` })
        .forEach(([k, v]) => base.setAttribute(k, v));
      if (view.bases[i]) base.setAttribute("class", "on");
      svg.append(base);
    });
    return { svg, words: on.join(", ") || "Bases empty" };
  }

  function drawSituation() {
    situation.hidden = view.finished;
    if (view.finished) return;
    const { batter, pitcher } = view.at_bat;
    const { svg, words } = diamond();
    fill(situation,
      h("div", { class: "count" }, svg, h("div", {},
        h("strong", {}, `${view.half === "top" ? "Top" : "Bottom"} of the ${ordinal(view.inning)}`),
        h("span", { class: "dim" }, `${view.outs} out`))),
      h("div", {}, h("span", { class: "dim" }, "At bat"), h("strong", {}, batter.name),
        h("span", { class: "dim" }, `${batter.today} today. Season: ${batter.avg}, ${batter.hr} HR, ${batter.rbi} RBI`)),
      h("div", {}, h("span", { class: "dim" }, "Pitching"), h("strong", {}, pitcher.name),
        h("span", { class: `condition ${pitcher.condition}` }, pitcher.condition),
        h("span", { class: "dim" }, `${pitcher.faced} faced${pitcher.near_limit ? ", near his usual limit" : ""}. Season: ${pitcher.record}, ${pitcher.era} ERA`)),
      h("div", { style: "grid-column: 1 / -1" }, words));
  }

  function drawCard(side) {
    const team = view.teams[side];
    const upNow = (b) => !view.finished && side === view.batting && b.active && b.slot === team.up;
    fill(cards[side],
      h("h2", {}, `${team.year} ${team.name}`, h("span", { class: "dim" }, view.user_side === side ? " (you)" : " (computer)")),
      h("div", { class: "card" },
        table([["Pos", "position"], ["Batter", "name"], ["AB", "AB", 1], ["R", "R", 1], ["H", "H", 1], ["BI", "RBI", 1]],
          team.batters, (b) => ({ class: [upNow(b) && "up", !b.active && "out", b.position === "PH" && "sub"].filter(Boolean).join(" ") || null })),
        h("p", {}),
        table([["IP", "IP"], ["Pitcher", "name"], ["H", "H", 1], ["R", "R", 1], ["BB", "BB", 1], ["K", "K", 1]],
          team.pitchers, (p) => ({ class: p.active ? null : "out" }))));
  }

  let benchShown = "";
  let benchKind = null;
  function drawBench() {
    const { kind, players } = view.options;
    bench.hidden = !kind;
    // Leave the menu alone while it is still right: the user may be choosing.
    const wanted = JSON.stringify(view.options);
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
    bench.onsubmit = action(async () => {
      const heard = await change("substitute", { player_in: choice.value });
      if (voice.checked && !playing) speak(heard);
    });
  }

  /** Who made a pitching change and why, under the announcer's line. */
  function changeNote({ type, facts }) {
    if (type !== "change" || !facts.by_computer) return "";
    const plural = (n, word) => `${n} ${word}${n === 1 ? "" : "s"}`;
    return `Computer manager: ${facts.player_out} was ${facts.why}. `
      + `${plural(facts.batters_faced, "batter")} faced, ${plural(facts.runs_allowed, "run")} allowed.`;
  }

  function draw(entries) {
    drawBoard();
    drawSituation();
    drawCard("away");
    drawCard("home");
    drawBench();
    call.append(...entries.map((e) => h("p", { class: `${e.type} ${e.tone}`.trim() }, e.text,
      e.type === "play" && e.facts.runs > 0 && h("span", { class: "tally" }, `${e.score[0]}-${e.score[1]}`), changeNote(e) && h("span", { class: "why" }, changeNote(e)))));
    call.scrollTop = call.scrollHeight;
    if (view.finished) {
      playing = false;
      controls.hidden = true;
      fill(after, h("a", { href: view.season_id ? `#/season/${view.season_id}` : "#/new-game" },
        view.season_id ? "Back to the league" : "Play another game"));
    }
  }

  const onKey = (event) => {
    if (event.code !== "Space" || event.target.closest("button, select, input, a")) return;
    event.preventDefault();
    if (!view.finished && !event.repeat) next.click();
  };
  document.addEventListener("keydown", onKey);
  onLeave(() => {
    setPlaying(false);
    document.removeEventListener("keydown", onKey);
  });

  document.title = view.label;
  draw(log);
  requestAnimationFrame(() => { call.scrollTop = call.scrollHeight; });
  return [
    board, situation,
    h("div", { class: "booth" }, cards.away,
      h("section", { class: "radio" }, controls, bench, after, call), cards.home),
  ];
}

// --- A league --------------------------------------------------------------

async function season(id) {
  const page = h("div", { class: "league" });
  const teamPage = h("section", { "aria-live": "polite" });

  const showTeam = (key) => action(async () => {
    const team = await api(`seasons/${id}/teams/${encodeURIComponent(key)}`);
    fill(teamPage, h("h2", {}, team.name),
      team.batting.length === 0 ? h("p", { class: "dim" }, "No games played yet.") : [
        table([["Batter", "name"], ...["AVG", "AB", "R", "H", "2B", "3B", "HR", "RBI", "BB", "K"].map((k) => [k, k, 1])], team.batting),
        h("p", {}),
        table([["Pitcher", "name"], ...["ERA", "IP", "H", "R", "ER", "BB", "K"].map((k) => [k, k, 1])], team.pitching)]);
    teamPage.scrollIntoView({ behavior: "smooth", block: "start" });
  });

  function draw(s) {
    const sim = (through) => action(async () => {
      fill(teamPage);
      draw(await api(`seasons/${id}/sim`, "POST", { through }));
    });
    const play = action(async () => go(`#/game/${(await api(`seasons/${id}/play`, "POST")).id}`));
    const buttons = s.open_game
      ? [h("button", { class: "main", onclick: play }, "Return to your game")]
      : [
        s.next_game && h("button", { class: "main", onclick: play }, "Play your next game"),
        h("button", { onclick: sim("day") }, "Sim one day"),
        s.next_game && h("button", { onclick: sim("my_game") }, "Sim up to your game"),
        h("button", { onclick: sim("end") }, "Sim the rest"),
      ];
    const leaderTitles = { AVG: "Batting average", HR: "Home runs", RBI: "Runs batted in", ERA: "Earned run average", SO: "Strikeouts" };
    fill(page,
      h("h1", {}, s.label),
      s.finished
        ? h("p", {}, `The ${s.champion} win the league.`)
        : h("p", {}, `Day ${s.day + 1} of ${s.days}. `,
          s.next_game && h("span", { class: "dim" }, `Your next game: ${s.next_game.away} at ${s.next_game.home}, day ${s.next_game.day + 1}.`)),
      !s.finished && h("div", { class: "controls" }, buttons),
      s.next_game && h("p", { class: "dim" }, "If you simulate one of your team's games, the computer manages your team in it, pitchers included. "
        + "\"Sim up to your game\" leaves the next one for you."),
      h("h2", {}, "Standings"),
      table([["Team", (r) => h("button", { class: "plain", onclick: showTeam(r.key) }, r.team)],
        ...["W", "L", "PCT", "GB", "RS", "RA"].map((k) => [k, k, 1])],
      s.standings, (r) => ({ class: r.mine ? "mine" : null })),
      teamPage,
      s.results.length > 0 && [
        h("h2", {}, "Leaders"),
        h("div", { class: "leaders" }, Object.entries(leaderTitles).map(([key, title]) =>
          h("div", {}, table([[title, (r) => h("span", {}, r.name, h("span", { class: "dim" }, ` ${r.team}`))],
            ["", "value", 1]], s.leaders[key].slice(0, 5))))),
        h("h2", {}, "Latest results"),
        table([["Day", (r) => String(r.day + 1)], ["Visitors", "away"], ["", "away_score", 1], ["Home", "home"], ["", "home_score", 1],
          ["Innings", "innings", 1]], s.results)],
      s.my_games.length > 0 && [
        h("h2", {}, "Games you played"),
        h("ul", { class: "list" }, s.my_games.map((g) => h("li", {}, h("a", { href: `#/game/${g.id}` }, g.label))))]);
  }
  draw(await api(`seasons/${id}`));
  return [page];
}

// --- Routing ---------------------------------------------------------------

const routes = { "": home, "new-game": newGame, "new-season": newSeason, game, season };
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
