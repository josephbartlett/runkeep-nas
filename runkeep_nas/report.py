"""Generate a standalone, read-only snapshot. No file contents unless explicitly requested."""

import base64
import io
import json
import time
from importlib.resources import files

from .receipts import new_output
from .records import kind, retention
from .store import record


def thumbnail(path):
    from PIL import Image, ImageOps

    try:
        with Image.open(path, formats=("JPEG", "PNG", "WEBP")) as im:
            if im.width * im.height > 32_000_000:
                return None
            im.thumbnail((600, 500))
            clean = ImageOps.exif_transpose(im).convert("RGB")
            output = io.BytesIO()
            clean.save(output, format="JPEG", quality=82, exif=b"")
            return base64.b64encode(output.getvalue()).decode("ascii")
    except (OSError, ValueError, Image.DecompressionBombError):
        return None


def report(client, destination, previews=False, *, example=None):
    output = new_output(destination)
    client.outside(output)
    store = client.store
    if not store or destination.suffix.lower() != ".html":
        raise ValueError("Create a local .html snapshot on the archive host")
    now = int(time.time())
    with store.session() as con:
        audit = store.audit(con)
        if not audit["ok"]:
            raise ValueError(
                "Audit found problems. Inspect them with the audit command before exporting"
            )
        stats = store.stats(con)
        records = [record(row) for row in con.execute("SELECT * FROM evidence ORDER BY rowid DESC")]
        plan = retention(records, now)
        images = {}
        for r in records:
            r["kind"] = kind(r["name"])
            r["hold"] = plan["held"].get(r["id"], "Review")
            if previews and r["kind"] == "Image" and r["sha256"] not in images and len(images) < 60:
                images[r["sha256"]] = thumbnail(store.path(r["sha256"]))
    payload = {
        "records": records,
        "stats": stats,
        "time": now,
        "images": images,
        "potential": plan["potential_unique_bytes"],
    }
    if example is not None:
        payload["example"] = example
        # The fictional walkthrough never needs host capacity or free space.
        stats.pop("free_bytes", None)
    data = json.dumps(payload, ensure_ascii=True, separators=(",", ":")).replace("<", r"\u003c")
    page = (
        files("runkeep_nas")
        .joinpath("explorer.html")
        .read_text("utf-8")
        .replace('"__ARCHIVE_DATA__"', data)
    )
    with output.open("x", encoding="utf-8") as f:
        f.write(page)
    return {
        "path": str(destination),
        "verified_objects": audit["verified_objects"],
        "previews": sum(bool(i) for i in images.values()),
    }
