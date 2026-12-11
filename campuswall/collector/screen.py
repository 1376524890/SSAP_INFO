"""Screenshots of the display: the evidence behind a reading, and input for the OCR check."""
import io
import os
import subprocess
from pathlib import Path


def grab(rect=None):
    """The display, or the part inside ``rect`` (x, y, width, height), as an RGB image."""
    # Imported here: parsing records must not need an image library, only taking a screenshot does.
    from PIL import Image
    command = ["scrot", "-o"]
    command += ["-a", ",".join(str(int(value)) for value in rect)] if rect else []
    result = subprocess.run([*command, "-"], env=os.environ, capture_output=True)
    if result.returncode:
        raise RuntimeError(f"截图失败：{result.stderr.decode(errors="replace").strip()}")
    return Image.open(io.BytesIO(result.stdout)).convert("RGB")


def capture(rect, path):
    """Save the part of the display inside ``rect`` as a PNG and return it as an RGB image."""
    image = grab(rect)
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    image.save(path)
    return image
