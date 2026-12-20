"""Compare PNG consumer CPU and elapsed time on deterministic in-memory frames."""

import hashlib
import io
import json
import statistics
import sys
import time
from pathlib import Path

if __name__ == "__main__" and not sys.flags.isolated:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from runkeep_nas.replay import png_pixels


def reference(data):
    from PIL import Image

    with Image.open(io.BytesIO(data), formats=("PNG",)) as image:
        image.load()
        with image.convert("RGBA") as rgba:
            return image.width, image.height, hashlib.sha256(rgba.tobytes()).hexdigest()


def frames():
    from PIL import Image

    # Encode before timing. Exercise both direct modes and the transparency-key fallback.
    with Image.linear_gradient("L").resize((1280, 720)) as base:
        for mode, options in (("RGB", {}), ("RGBA", {}), ("RGB", {"transparency": (0, 0, 0)})):
            with base.convert(mode) as image, io.BytesIO() as output:
                image.save(output, format="PNG", **options)
                yield output.getvalue()


def evaluate():
    from PIL import __version__

    samples = tuple(frames())
    expected = tuple(map(reference, samples))
    if tuple(map(png_pixels, samples)) != expected:
        raise ValueError("Warm-up pixel mismatch")
    rounds = 8
    batch = samples * 4
    results = {"convert": [], "direct": []}
    variants = (("convert", reference), ("direct", png_pixels))
    for i in range(rounds):
        for name, process in variants if i % 2 == 0 else reversed(variants):
            start = time.perf_counter()
            cpu = time.process_time()
            actual = tuple(map(process, batch))
            cost = time.process_time() - cpu
            wall = time.perf_counter() - start
            if actual != expected * 4:
                raise ValueError("Replayed pixels changed")
            results[name].append((cost, wall))
    return {
        "pillow": __version__,
        "frames_per_batch": len(batch),
        "paired_rounds": rounds,
        "matching_frames_per_variant": rounds * len(batch),
        "median_batch_ms": {
            name: {
                "cpu": round(1000 * statistics.median(cpu for cpu, _ in times), 3),
                "elapsed": round(1000 * statistics.median(wall for _, wall in times), 3),
            }
            for name, times in results.items()
        },
    }


if __name__ == "__main__":
    print(json.dumps(evaluate(), indent=2))
