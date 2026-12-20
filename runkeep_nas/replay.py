"""Optional pixel checks for consumers replaying already verified PNG bytes."""

import hashlib
import io

from .receipts import require


def png_pixels(data: bytes) -> tuple[int, int, str]:
    """Return width, height and SHA-256 of the stored raster decoded as 8-bit RGBA.

    Call after each exact reader lookup. This consumer check cannot authenticate
    a file or replace its receipt, role, path or original byte digest.
    """
    require(type(data) is bytes and 0 < len(data) <= 16 * 1024**2, "Expected bounded PNG bytes")
    from PIL import Image, ImageFile

    require(not ImageFile.LOAD_TRUNCATED_IMAGES, "Strict image decoding required")
    try:
        with Image.open(io.BytesIO(data), formats=("PNG",)) as image:
            width, height = image.size
            require(
                1 <= width <= 10_000
                and 1 <= height <= 10_000
                and width * height <= 16_000_000
                and not image.is_animated,
                "Expected one bounded PNG image",
            )
            image.load()
            # RGB with a transparency key needs conversion to preserve opacity.
            if image.mode in ("RGB", "RGBA") and "transparency" not in image.info:
                rgba = image.tobytes("raw", "RGBA")
            else:
                with image.convert("RGBA") as converted:
                    rgba = converted.tobytes()
            require(len(rgba) == width * height * 4, "Unexpected RGBA length")
            return width, height, hashlib.sha256(rgba).hexdigest()
    except (OSError, SyntaxError, Image.DecompressionBombError) as exc:
        raise ValueError("Cannot decode PNG") from exc
