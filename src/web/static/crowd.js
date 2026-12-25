// The crowd at a game: a murmur that rises in tight spots, and a reaction when the
// board opens. Nothing here knows more than the listener has been told: it is only
// ever given boards that are already on the screen.

/** Runs a team can expect in the rest of its half, by the bases taken (first 1,
    second 2, third 4) and the outs. Rounded, about the average of modern seasons. */
const TO_COME = [
  [0.5, 0.27, 0.1], [0.88, 0.53, 0.22], [1.12, 0.68, 0.32], [1.47, 0.91, 0.43],
  [1.36, 0.95, 0.36], [1.75, 1.15, 0.48], [1.97, 1.38, 0.57], [2.3, 1.55, 0.75],
];
const toCome = ({ bases, outs }) =>
  (outs > 2 ? 0 : TO_COME[bases.reduce((sum, man, i) => sum + (man ? 1 << i : 0), 0)][outs]);

/** How far the home team is ahead. */
const lead = ({ teams }) => teams.home.runs - teams.away.runs;

/** How much the next play matters: 1 on an ordinary day, more when it is late and close. */
function weight(board) {
  const gap = Math.abs(lead(board));
  if (gap > 5) return 0.6;
  return board.inning >= 7 && gap <= 2 ? 1.7 : 1;
}

/** What the crowd does about a play: {sound, level, hush}, or null if it hardly looks
    up. `hush` is what is left of the murmur after bad news, from 1 (all) to 0. `over`
    is whether that play ended the game. */
export function reaction(before, after, outcome = "", over = false) {
  if (before.outs > 2) return null; // a half-inning that was over already
  const side = before.batting;
  const runs = after.teams[side].runs - before.teams[side].runs;
  const sameHalf = after.batting === side && after.inning === before.inning;
  const gain = runs + (sameHalf ? toCome(after) : 0) - toCome(before);
  // A run is a run, even if an out was a high price for it.
  const forBatters = Math.max((gain + 0.4 * runs) * weight(before), runs > 0 ? 0.35 : -Infinity);
  const strikeout = outcome.startsWith("STRIKEOUT") ? 0.08 : 0;
  const good = side === "home" ? forBatters : strikeout - forBatters;
  if (over && lead(after) !== 0) {
    return lead(after) > 0 ? { sound: "roar", level: side === "home" ? 1.3 : 1.1, hush: 1 } : { sound: "groan", level: 1, hush: 0.3 };
  }
  if (outcome === "HOME_RUN" && side === "home") return { sound: "roar", level: Math.min(1.2, 0.85 + good / 10), hush: 1 };
  if (good >= 1) return { sound: "roar", level: Math.min(1.1, 0.6 + good / 6), hush: 1 };
  if (good >= 0.34) return { sound: "cheer", level: Math.min(1, 0.6 + good / 2.5), hush: 1 };
  if (good >= 0.09) return { sound: "applause", level: 0.25 + good * 1.4, hush: 1 };
  if (good <= -0.28) return { sound: "groan", level: Math.min(1, 0.45 - good / 3), hush: Math.max(0.35, 0.8 + good / 3) };
  return null;
}

/** How tight a spot is, from 0 (people are talking) to 1 (everyone is on edge). */
export function tension(board) {
  if (board.finished || board.outs > 2) return 0;
  const threat = (toCome(board) - TO_COME[0][board.outs]) / 2.6; // what the runners add
  const late = Math.max(0, Math.min(board.inning, 9) - 5) / 4; // 0 to the 5th, 1 from the 9th
  const close = Math.max(0, 1 - Math.abs(lead(board)) / 5);
  return close * Math.min(1, threat + 0.5 * late);
}

const SOUNDS = ["murmur", "buzz", "applause", "cheer", "roar", "groan"];
const LOOPS = { murmur: 23, buzz: 19 }; // seconds; see scripts/build_crowd_sounds.py
const UNDER_VOICE = 0.5; // how much of the crowd is left while the announcer speaks

/** A crowd that plays into `out`. `load(name)` gives the
    bytes of a sound file. */
export function makeCrowd(audio, load, out = audio.destination) {
  const all = audio.createGain(); // turned down under the voice, and to nothing at the end
  all.gain.value = 0;
  all.connect(out);
  const levels = {}; // the gain of each loop
  const loops = [];
  let buffers = null;
  let board = null;
  let hush = 1;
  let voice = false;
  let last = null; // the reaction now sounding: {source, gain}
  let gone = false;

  /** Move a level smoothly: about two thirds of the way in `seconds`. */
  const ease = (param, value, seconds, at = audio.currentTime) => {
    param.cancelScheduledValues(at);
    param.setTargetAtTime(value, at, seconds);
  };
  function settle(at = audio.currentTime, seconds = 1.2) {
    if (!buffers || !board) return;
    const edge = Math.sqrt(tension(board)); // so that one man on base is heard already
    ease(levels.murmur.gain, 0.5 * hush * (1 - 0.3 * edge), seconds, at);
    ease(levels.buzz.gain, 0.8 * hush * edge, seconds, at);
  }

  const ready = Promise.all(SOUNDS.map(async (name) => [name, await audio.decodeAudioData(await load(name))])).then((loaded) => {
    if (gone) return;
    buffers = Object.fromEntries(loaded);
    for (const [name, length] of Object.entries(LOOPS)) {
      const source = audio.createBufferSource();
      source.buffer = buffers[name];
      source.loop = true;
      // Clear of the silence that MP3 puts at the ends.
      source.loopStart = 0.2;
      source.loopEnd = 0.2 + length;
      levels[name] = audio.createGain();
      levels[name].gain.value = 0;
      source.connect(levels[name]).connect(all);
      source.start(0, 0.2);
      loops.push(source);
    }
    settle();
    ease(all.gain, voice ? UNDER_VOICE : 1, 0.8);
  });

  return {
    ready,
    /** The board now on the screen. */
    see(shown, at) {
      board = shown;
      settle(at);
    },
    /** The announcer has just told a play. Call it before `see`. */
    react(before, after, outcome, over, at = audio.currentTime) {
      const heard = reaction(before, after, outcome, over);
      hush = heard?.hush ?? 1;
      if (!heard || !buffers || gone) return;
      if (last) ease(last.gain.gain, 0, 0.5, at); // one thing at a time
      const source = audio.createBufferSource();
      source.buffer = buffers[heard.sound];
      // Never quite the same crowd twice.
      source.playbackRate.value = 0.96 + Math.random() * 0.08;
      const gain = audio.createGain();
      gain.gain.value = heard.level;
      source.connect(gain).connect(all);
      source.start(at);
      last = { source, gain };
    },
    /** Whether the announcer is speaking. */
    under(speaking, at) {
      voice = speaking;
      if (buffers && !gone) ease(all.gain, voice ? UNDER_VOICE : 1, voice ? 0.15 : 0.7, at);
    },
    /** Go home: at once, or bit by bit after `wait` seconds more. Asked again, a
        crowd that was taking its time leaves at the new pace. */
    leave(seconds = 0.15, wait = 0) {
      gone = true;
      ease(all.gain, 0, seconds, audio.currentTime + wait);
      // A loop that isn't stopped keeps its sound in memory for good.
      for (const source of loops) source.stop(audio.currentTime + wait + seconds * 6);
      setTimeout(() => all.disconnect(), (wait + seconds * 6) * 1000);
    },
  };
}
