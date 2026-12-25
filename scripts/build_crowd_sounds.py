"""Builds the crowd sounds in src/web/static/crowd/ from public-domain recordings.

    python scripts/build_crowd_sounds.py

Needs numpy, ffmpeg and a network connection. The results are in the repository,
so this only has to run again to change them. Every recording is CC0 (no rights
reserved) on Freesound and comes from the FSD50K collection, which kept a copy:
see src/web/static/crowd/SOURCES.md.

Most are of a few dozen to a few hundred people. Each sound here is several copies
laid over each other at different moments and slightly different pitches, spread
from left to right, which is what makes it a full ballpark.
"""

import subprocess
import tempfile
import urllib.request
from pathlib import Path

import numpy as np

RATE = 44100
OUT = Path(__file__).resolve().parents[1] / "src/web/static/crowd"
CLIPS = "https://huggingface.co/datasets/Fhrozen/FSD50k/resolve/main/clips"

BALLPARK_1, BALLPARK_2, BALLPARK_CHEER = "dev/354057", "dev/354058", "dev/18365"
STADIUM_CLAPS, SPORTS_CHEER, FOOTBALL = "eval/57587", "dev/397434", "eval/410866"
CONCERT, SIGHS, MOAN, OOH = "eval/130568", "eval/25281", "dev/124996", "dev/324890"

_loaded = {}


def clip(name, start=0.0, end=None):
    """Part of a recording, in seconds, at an even loudness."""
    if name not in _loaded:
        with tempfile.NamedTemporaryFile(suffix=".wav") as file:
            file.write(urllib.request.urlopen(f"{CLIPS}/{name}.wav", timeout=60).read())
            file.flush()
            raw = subprocess.run(
                ["ffmpeg", "-v", "error", "-i", file.name, "-ac", "1", "-ar", str(RATE), "-f", "f32le", "-"],
                capture_output=True, check=True).stdout
        _loaded[name] = np.frombuffer(raw, np.float32).astype(float)
    part = _loaded[name][int(start * RATE):None if end is None else int(end * RATE)]
    return part / np.sqrt(np.mean(part ** 2)) * 0.1


def pitched(sound, factor):
    """Played faster (above 1) or slower."""
    return np.interp(np.arange(0, len(sound) - 1, factor), np.arange(len(sound)), sound)


def filtered(sound, low, high):
    """Without the rumble below ``low`` Hz and the hiss above ``high``."""
    spectrum = np.fft.rfft(sound, axis=0)
    f = np.fft.rfftfreq(len(sound), 1 / RATE)
    f[0] = 1e-3
    gain = 1 / np.sqrt(1 + (low / f) ** 4) / np.sqrt(1 + (f / high) ** 4)
    return np.fft.irfft(spectrum * gain[:, None], len(sound), axis=0)


def curve(length, points):
    """A loudness curve through (seconds, level) points."""
    at, level = zip(*points)
    return np.interp(np.arange(length) / RATE, at, level)[:, None]


def crowd(seconds, layers):
    """One-off sound. ``layers``: (sound, seconds in, pitch, level, left 0 to right 1)."""
    mix = np.zeros((int(seconds * RATE), 2))
    for sound, at, pitch, level, pan in layers:
        part = pitched(sound, pitch)
        start = int(at * RATE)
        part = part[:max(0, len(mix) - start)].copy()
        edge = min(len(part) // 4, int(0.08 * RATE))
        part[:edge] *= np.linspace(0, 1, edge)
        part[-edge:] *= np.linspace(1, 0, edge)
        mix[start:start + len(part)] += part[:, None] * level * np.sqrt([1 - pan, pan])
    return mix


def loop(seconds, layers):
    """A sound with no beginning: what runs over the end comes in at the start."""
    size = int(seconds * RATE)
    mix = np.zeros((size, 2))
    fade = int(1.5 * RATE)
    for sound, at, pitch, level, pan in layers:
        part = pitched(sound, pitch)
        step = len(part) - fade  # each repeat fades into the next
        repeats = max(1, round(size / step))
        part = part.copy()
        part[:fade] *= np.sqrt(np.linspace(0, 1, fade))
        part[-fade:] *= np.sqrt(np.linspace(1, 0, fade))
        for turn in range(repeats):
            where = (int(at * RATE) + turn * size // repeats + np.arange(len(part))) % size
            np.add.at(mix, where, part[:, None] * level * np.sqrt([1 - pan, pan]))
    return mix


def save(name, mix, loudness, is_loop=False):
    """``loudness`` is the average of the loudest second, in dB below full scale."""
    if is_loop:  # a second more on the end hides the silence that MP3 adds
        mix = np.concatenate([mix, mix[:RATE]])
    blocks = [np.sqrt(np.mean(mix[i:i + RATE] ** 2)) for i in range(0, max(1, len(mix) - RATE), RATE // 4)]
    mix = mix * 10 ** (loudness / 20) / max(blocks)
    mix = np.tanh(mix / 0.9) * 0.9  # round off the odd clap that sticks out
    OUT.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        ["ffmpeg", "-v", "error", "-y", "-f", "f32le", "-ar", str(RATE), "-ac", "2", "-i", "-",
         "-map_metadata", "-1", "-c:a", "libmp3lame", "-b:a", "96k", str(OUT / f"{name}.mp3")],
        input=mix.astype(np.float32).tobytes(), check=True)


def main():
    a, b = clip(BALLPARK_1, 0.4), clip(BALLPARK_2, 0.4)
    # People talking, all around the park.
    murmur = loop(23, [
        (a, 0.0, 1.00, 1.0, 0.2), (b, 3.1, 1.00, 1.0, 0.8), (a, 5.3, 0.94, 0.9, 0.9), (b, 8.9, 0.95, 0.9, 0.1),
        (a, 2.2, 1.05, 0.7, 0.5), (b, 6.4, 1.06, 0.7, 0.4), (clip(BALLPARK_CHEER, 0, 9), 1.0, 0.97, 0.6, 0.6)])
    save("murmur", filtered(murmur, 120, 4200), -24, is_loop=True)

    # The same people when something may be about to happen.
    c, d = clip(FOOTBALL, 0, 15), clip(SPORTS_CHEER, 7, 17)
    buzz = loop(19, [
        (c, 0.0, 1.00, 1.0, 0.2), (c, 6.0, 0.95, 1.0, 0.8), (d, 2.0, 0.97, 0.5, 0.6), (d, 5.0, 0.92, 0.5, 0.3),
        (b, 1.0, 1.04, 0.8, 0.5)])
    save("buzz", filtered(buzz, 150, 5000), -24, is_loop=True)

    claps, swell = clip(STADIUM_CLAPS), clip(BALLPARK_CHEER, 9.5, 16)
    applause = crowd(6.5, [
        (claps, 0.0, 1.00, 1.0, 0.2), (claps, 0.35, 0.95, 1.0, 0.8), (claps, 0.7, 1.06, 0.7, 0.5), (swell, 0.0, 1.00, 0.9, 0.4)])
    applause *= curve(len(applause), [(0, 0), (0.7, 1), (2.6, 0.9), (6.5, 0)])
    save("applause", filtered(applause, 150, 7000), -20)

    shout, clapping = clip(SPORTS_CHEER, 0.3, 11), clip(SPORTS_CHEER, 9, 19.5)
    cheer = crowd(9, [
        (shout, 0.0, 1.00, 1.0, 0.3), (shout, 0.25, 0.94, 1.0, 0.8), (swell, 0.2, 1.05, 0.8, 0.1), (claps, 1.2, 1.00, 0.6, 0.6)])
    cheer *= curve(len(cheer), [(0, 0), (0.45, 1), (3.2, 0.9), (9, 0)])
    save("cheer", filtered(cheer, 130, 7500), -17)

    concert = clip(CONCERT, 9, 19)
    roar = crowd(16, [
        (shout, 0.0, 1.00, 1.0, 0.2), (shout, 0.18, 0.93, 1.0, 0.8), (shout, 0.5, 1.07, 0.7, 0.5), (shout, 3.3, 0.96, 0.9, 0.4),
        (concert, 0.3, 1.00, 1.1, 0.7), (concert, 0.9, 0.94, 1.0, 0.3), (concert, 5.4, 0.97, 0.9, 0.6), (clip(FOOTBALL, 0, 12), 1.5, 1.0, 0.8, 0.5),
        (clapping, 5.6, 1.00, 0.8, 0.2), (clapping, 6.2, 0.95, 0.8, 0.8)])
    roar *= curve(len(roar), [(0, 0), (0.35, 0.8), (1.3, 1), (6, 0.85), (16, 0)])
    save("roar", filtered(roar, 110, 8000), -15)

    sigh, moan, ooh = clip(SIGHS), clip(MOAN), clip(OOH, 5.8, 9)
    groan = crowd(3.4, [
        (sigh, 0.0, 1.00, 1.0, 0.3), (sigh, 0.12, 0.88, 1.0, 0.8), (sigh, 0.25, 0.8, 0.9, 0.5), (moan, 0.05, 0.92, 0.8, 0.2), (moan, 0.2, 0.84, 0.8, 0.7),
        (ooh, 0.0, 0.86, 0.5, 0.6), (ooh, 0.15, 0.8, 0.5, 0.35), (a, 0.0, 1.0, 0.3, 0.5)])
    groan *= curve(len(groan), [(0, 0), (0.25, 1), (1.3, 0.8), (3.4, 0)])
    save("groan", filtered(groan, 110, 3800), -20)


if __name__ == "__main__":
    main()
