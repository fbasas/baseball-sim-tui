# 3. Work out left/right matchups from play-by-play and commit the result

**Date:** 2026-12-25 · **Status:** proposed

## Context

A hitter does better against pitchers of the opposite hand. Lahman says how
players bat and throw but has only season totals, so the engine gave a left-handed
hitter the same chances against every pitcher. Retrosheet's play-by-play names the
batter and pitcher of nearly every regular-season plate appearance since 1907, but
the imported file is about 1.1 GB and optional.

## Decision

- `scripts/build_platoon_splits.py` reads every season's Retrosheet archive and
  writes two small files in `src/simulation/data/`, which are committed. The app
  needs no new download and no setup step.
- The work happens in `SimulationEngine.get_expected_probabilities`, for every way
  of playing a game. `src/simulation/platoon.py` narrows three things to the hands
  involved before they are combined: the batter's season rates, the pitcher's, and
  the league rates they are measured against. An average batter against an average
  pitcher therefore gets what that pairing of hands really did, with nothing
  counted twice.
- Hands come from Lahman's `People` table, on `BattingStats.bats` and
  `PitchingStats.throws`. Switch hitters bat from the side opposite the pitcher's
  arm. If either hand is unknown, or a pitcher is listed as throwing with both,
  season rates are used as before.
- A player's season totals do not change. His two halves, weighted by how much he
  really faced each hand that season, add up to the season rate.

## How a player's split is found

1. **Typical split.** For left-handed, right-handed and switch hitters, and for
   left- and right-handed pitchers, the split that best fits players' own
   differences over the season and the three either side. Each player is compared
   only with himself, so it does not matter that weak left-handed hitters are kept
   away from left-handers.
2. **His own record.** How far his results differ from typical, over his whole
   career. One season has too few plate appearances to go by.
3. **Blending.** His difference is pulled toward zero according to how much chance
   alone would explain. The strength comes from the data: how much more players
   differ from each other than luck accounts for, separately for each kind of
   result.

Seasons before 1907 have no play-by-play. They use the 1907 row, with a player's
own record if he was still playing after that.

## Check against real results

Strikeouts per plate appearance in 1975, for batters with 50 or more plate
appearances against pitchers with 100 or more batters faced:

| Batter, pitcher | Before | Now | Real |
| --------------- | ------ | --- | ---- |
| Left, left | 11.7% | 14.8% | 14.9% |
| Left, right | 11.7% | 10.6% | 10.6% |
| Right, left | 13.8% | 12.3% | 12.4% |
| Right, right | 13.5% | 14.4% | 14.4% |

Predictions of 1.16 million real plate appearances (1927, 1955, 1975, 1985, 1999,
2008, 2019 and 2024) were better than before in all eight seasons. Log-likelihood
rose by 1,553 with typical splits alone and by 2,496 with players' own records,
taken only from their other seasons. Players' own records beat the typical split in
all eight as well. Fitting the typical splits without the tested season too gives
nearly the same gains.

League totals from `scripts/league_rates.py` for 1927, 1968, 1985 and 2019 moved by
no more than about 2% in runs, so earlier tuning still holds.

## Limits

- Hands are one per career, from Lahman. Retrosheet's `bathand` changes by season
  when a hitter took up or gave up switch-hitting, but that is not used, and it does
  not say which side a switch hitter chose in a given plate appearance.
- Only the chances of each result change. The computer manager already picks
  lineups by hand but does not yet consider it for pinch hitters or relievers.
- A season newer than the tables uses the last one. Re-run the script when adding a
  season to the player database.
