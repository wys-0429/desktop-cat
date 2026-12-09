"""Prepare three clean, close-mic real-cat meows for the desktop pet.

The app itself only needs the standard library. Regenerating these WAV files
from the credited Freesound preview MP3s additionally requires ``miniaudio``.
"""

from __future__ import annotations

import math
import sys
import wave
from array import array
from pathlib import Path

try:
    import miniaudio
except ImportError as exc:  # pragma: no cover - asset preparation only
    raise SystemExit(
        "Install miniaudio before regenerating the cat sounds: "
        "python -m pip install miniaudio"
    ) from exc


ROOT = Path(__file__).resolve().parents[1]
SOUNDS = ROOT / "assets" / "sounds"
SOURCES = {
    "meow_clean_short.wav": "meow_clean_short_source.mp3",
    "meow_clean_happy.wav": "meow_clean_happy_source.mp3",
    "meow_clean_food.wav": "meow_clean_food_source.mp3",
}
SAMPLE_RATE = 48_000


def remove_rumble(samples: array, rate: int) -> array:
    """Apply only a transparent 45 Hz high-pass, preserving the cat's timbre."""
    if not samples:
        return samples
    filtered = array("f", [0.0]) * len(samples)
    dt = 1.0 / rate
    rc = 1.0 / (2.0 * math.pi * 45.0)
    alpha = rc / (rc + dt)
    previous_input = float(samples[0])
    previous_output = 0.0
    for index, value in enumerate(samples):
        current = alpha * (previous_output + float(value) - previous_input)
        filtered[index] = current
        previous_input = float(value)
        previous_output = current
    return filtered


def trim_room_tone(samples: array, rate: int) -> array:
    """Remove only quiet lead-in/tail ambience, never gate through a meow."""
    if not samples:
        return samples
    block_size = max(1, round(rate * 0.010))
    peak = max(abs(value) for value in samples)
    threshold = max(180.0, peak * 0.012)
    active_blocks: list[int] = []
    for block_index, offset in enumerate(range(0, len(samples), block_size)):
        block = samples[offset : offset + block_size]
        rms = math.sqrt(sum(value * value for value in block) / max(1, len(block)))
        if rms >= threshold:
            active_blocks.append(block_index)
    if not active_blocks:
        return samples
    padding = round(rate * 0.025)
    first = max(0, active_blocks[0] * block_size - padding)
    last = min(len(samples), (active_blocks[-1] + 1) * block_size + padding)
    return samples[first:last]


def prepare_clip(source: Path, target: Path) -> float:
    # Decode from bytes because miniaudio's Windows file API cannot reliably
    # open an absolute path containing non-ASCII folder names.
    decoded = miniaudio.decode(
        source.read_bytes(),
        output_format=miniaudio.SampleFormat.SIGNED16,
        nchannels=1,
        sample_rate=SAMPLE_RATE,
    )
    samples = array("h", decoded.samples)
    mean = round(sum(samples) / max(1, len(samples)))
    centered = array("h", (max(-32768, min(32767, value - mean)) for value in samples))
    filtered = remove_rumble(centered, SAMPLE_RATE)
    trimmed = trim_room_tone(filtered, SAMPLE_RATE)

    # Keep the recording's natural dynamics and add only click-safe edge fades.
    peak = max((abs(value) for value in trimmed), default=1.0)
    gain = min(1.08, (32767 * 0.90) / max(1.0, peak))
    fade = max(1, round(SAMPLE_RATE * 0.010))
    output = array("h")
    for index, value in enumerate(trimmed):
        envelope = min(1.0, index / fade, (len(trimmed) - 1 - index) / fade)
        output.append(
            round(max(-32768.0, min(32767.0, value * gain * max(0.0, envelope))))
        )

    if sys.byteorder != "little":
        output.byteswap()
    with wave.open(str(target), "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(SAMPLE_RATE)
        wav.writeframes(output.tobytes())
    return len(output) / SAMPLE_RATE


def main() -> None:
    for output_name, source_name in SOURCES.items():
        duration = prepare_clip(SOUNDS / source_name, SOUNDS / output_name)
        print(f"Created {output_name}: {duration:.3f}s")


if __name__ == "__main__":
    main()
