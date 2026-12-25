# 4. Work out stolen bases from play-by-play and commit the result

**Date:** 2026-12-25 · **Status:** proposed

## Context

The engine had no steals, so a base stealer was worth no more than any other hitter.
Lahman has each player's stolen bases, but his times caught are missing or partial
for much of 1907 to 1950 and all of the years before. It says nothing about who ran
when, or against whom. Retrosheet's play-by-play does, from 1907.

## Decision

- A steal is an event between plate appearances, with one roll of the dice on a
  two-row table. At most one is tried in each plate appearance, by the lead runner,
  for second or third. The same man is still at bat afterwards.
- `scripts/build_steal_tables.py` reads every season's Retrosheet archive and writes
  four small files in `src/simulation/data/`, which are committed. The app needs no
  new download. `src/simulation/steals.py` turns them into odds.
- A computer manager sends a runner at random, as often as his season says. A person
  managing a team sends the runners himself; the computer never does it for him.

## How the odds are found

A chance is a plate appearance that starts with a man who could steal, and it is
taken if he tries before it ends.

| What | From | Effect |
| ---- | ---- | ------ |
| Runner, how often | His season's tries per time on first, blended with 1.6 tries' worth of average running | goes |
| Runner, how good | His season's success rate, blended with 64 tries at the rate expected of men who run as often | safe |
| Season | League totals, separately for second and third | both |
| Outs, score, another runner | Six eras, because teams that trail stopped running over time | both, but the score only affects going |
| Pitcher, catcher | Career, against what the runners and situations predict; pulled toward typical by how much chance alone explains | both |

All factors are fitted together, each against what the others predict. Pitchers truly
differ by about 20% in how often men run on them, catchers by about 10%. Left-handed
pitchers face 0.83 times the tries that right-handers do.

Teams from two seasons: how often a man goes follows his own season. His chance of
being safe starts halfway between the two, as in at-bats.

Before 1907 nobody counted times caught, so the success rate of 1907 to 1911 is used
with each season's own steals. From 1876 to 1885 steals were not recorded at all; a
line is drawn across the gap, and every man of those seasons is taken as an average
runner.

## Check against real results

Steals per team and game, from `scripts/league_rates.py`:

| Season | Simulated | Real |
| ------ | ---- | ---- |
| 1890 | 2.48 | 2.14 |
| 1905 | 1.43 | 1.19 |
| 1915 | 1.28 | 1.10 |
| 1927 | 0.65 | 0.58 |
| 1955 | 0.27 | 0.28 |
| 1968 | 0.48 | 0.47 |
| 1985 | 0.75 | 0.74 |
| 2019 | 0.48 | 0.47 |
| 2024 | 0.77 | 0.74 |

What steals do to scoring is too small to see in one run of that script. The
independent review of this change played about 12,000 games with steals and 12,000
without, each figure good to about 0.06 runs per team and game:

| Season | Change in runs |
| ------ | ---- |
| 1905 | -0.27 |
| 1927 | -0.15 |
| 1955 | -0.08 |
| 1985 | -0.08 |
| 2019 | -0.02 |
| 2024 | 0.00 |

So steals cost runs where men were caught often, and are about even today.

The script's own count of steals agrees with Lahman's to within a few in the seasons
compared, such as 2,529 against 2,524 in 1975.

## Limits

- Early seasons run 10 to 20% high. The designated hitter that simulated games always
  use (pitchers rarely stole) explains only about 10% of the excess in 1905 and 30% in
  1915. The rest has not been traced.
- The greatest base stealers fall 25 to 40% short: in the review Henderson stole 84 in
  1982 (really 130), Brock 78 in 1974 (118) and Coleman 64 in 1985 (110). One rate
  covers both bases, nobody goes more than three times in four, and a season is
  blended with average running.
- Men are caught somewhat too often in 2019 and 2024.
- Before 1898 a "stolen base" could also be an extra base taken on a hit.
- There are no steals of home, double steals, pickoffs, throwing errors or pinch
  runners. The steals that are left are made a little more frequent, so that a
  season's total comes out right.
- The computer goes by what teams did, not by whether it is a good idea.
- A season newer than the tables uses the last one. When adding a season, rebuild the
  player database first, then run
  `python scripts/build_steal_tables.py --downloads downloads --end <year>`. It ends by
  printing the constants to compare with those in `steals.py`.
