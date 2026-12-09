"""Generate small, dependency-free cat-like vocalisations as WAV assets."""

from __future__ import annotations

import math
import random
import struct
import wave
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
OUTPUT = ROOT / "assets" / "sounds"
SAMPLE_RATE = 44_100


def smoothstep(value: float) -> float:
    value = min(1.0, max(0.0, value))
    return value * value * (3.0 - 2.0 * value)


def synthesize_meow(
    path: Path,
    duration: float,
    start_pitch: float,
    peak_pitch: float,
    end_pitch: float,
    seed: int,
    second_syllable: bool = False,
) -> None:
    rng = random.Random(seed)
    phase = 0.0
    samples: list[float] = []
    total = round(duration * SAMPLE_RATE)
    for index in range(total):
        t = index / SAMPLE_RATE
        progress = t / duration
        if progress < 0.38:
            curve = smoothstep(progress / 0.38)
            pitch = start_pitch + (peak_pitch - start_pitch) * curve
        else:
            curve = smoothstep((progress - 0.38) / 0.62)
            pitch = peak_pitch + (end_pitch - peak_pitch) * curve
        pitch *= 1.0 + 0.022 * math.sin(2.0 * math.pi * (8.2 + seed * 0.07) * t)
        phase += 2.0 * math.pi * pitch / SAMPLE_RATE

        voice = (
            math.sin(phase)
            + 0.42 * math.sin(2.0 * phase + 0.35)
            + 0.20 * math.sin(3.0 * phase + 1.1)
            + 0.08 * math.sin(5.0 * phase + 0.8)
        )
        # Slowly shifting resonances make the tone less like a plain electronic beep.
        mouth_shape = 0.74 + 0.26 * math.sin(math.pi * progress) ** 2
        voice *= mouth_shape

        attack = smoothstep(progress / 0.07)
        release = smoothstep((1.0 - progress) / 0.28)
        envelope = attack * release
        if second_syllable:
            dip = 1.0 - 0.82 * math.exp(-((progress - 0.53) / 0.055) ** 2)
            envelope *= dip
        breath = (rng.random() * 2.0 - 1.0) * 0.055 * (
            math.exp(-progress * 18.0) + math.exp(-(1.0 - progress) * 15.0)
        )
        samples.append((voice * 0.50 + breath) * envelope)

    peak = max(abs(sample) for sample in samples) or 1.0
    pcm = b"".join(
        struct.pack("<h", round(max(-1.0, min(1.0, sample / peak * 0.82)) * 32767))
        for sample in samples
    )
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(SAMPLE_RATE)
        wav.writeframes(pcm)


def main() -> None:
    OUTPUT.mkdir(parents=True, exist_ok=True)
    synthesize_meow(OUTPUT / "meow_short.wav", 0.72, 410, 690, 430, 11)
    synthesize_meow(OUTPUT / "meow_happy.wav", 0.92, 360, 770, 390, 29, True)
    synthesize_meow(OUTPUT / "meow_food.wav", 1.05, 330, 610, 350, 47, True)
    for sound in sorted(OUTPUT.glob("*.wav")):
        print(f"Created {sound.name} ({sound.stat().st_size:,} bytes)")


if __name__ == "__main__":
    main()
