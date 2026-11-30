"""Product pictures for the photo view; fetched from Razer's CDN, never shipped.

Razer's photos are not part of this repository. They are looked up in
``$GILLETE_DEVICE_IMAGES`` first, then in the user cache
(``$XDG_CACHE_HOME/gillete/devices``). Missing pictures are downloaded from
Razer's CDN and cropped into the cache, the way Polychromatic fetches device
images. The hotspot percentages in ``photo_layout`` were tuned on exactly these
crops, so a picture is accepted only when its shape matches.
"""

from __future__ import annotations

from dataclasses import dataclass
import os
from pathlib import Path
import tempfile
from urllib.request import Request, urlopen

from PySide6.QtCore import QByteArray, QRect
from PySide6.QtGui import QImage, QImageReader

from .model import MODELS

VIEWS = ('top', 'side')
_RAZER = 'https%3A%2F%2Fmedias-p1.phoenix.razer.com%2Fsys-master-phoenix-images-container%2F'


@dataclass(frozen=True)
class Source:
    url: str
    size: tuple[int, int]            # the downloaded picture, checked before cropping
    result: tuple[int, int]          # the processed picture the hotspots were tuned on
    crop: tuple[int, int, int, int] | None = None   # left, top, right, bottom
    trim_alpha: int | None = None    # trim to the box of pixels with alpha above this


SOURCES = {
    (MODELS[0], 'top'): Source(
        'https://assets3.razerzone.com/pfDFoPHJLHg5qXTxITLH6_ZqTDc=/1500x1000/'
        + _RAZER + 'h68%2Fhac%2F9529652740126%2Fnaga-v2-hyperspeed-2-500x500.png',
        (1500, 1000), (647, 989), trim_alpha=10),
    (MODELS[0], 'side'): Source(
        'https://assets3.razerzone.com/VozyFOakg5LxfC5cOZlcNjy5eIg=/1500x1000/'
        + _RAZER + 'h5d%2Fh25%2F9451886477342%2F221110-naga-v2-hyperspeed-1500x1000-5.jpg',
        (1500, 1000), (665, 265), crop=(425, 340, 1090, 605)),
    (MODELS[1], 'top'): Source(
        'https://medias-p1.phoenix.razer.com/sys-master-phoenix-images-container/'
        'hf7/he7/10268566880286/naga-v3-pro-500x500.png',
        (500, 500), (218, 346), trim_alpha=10),
    (MODELS[1], 'side'): Source(
        'https://assets2.razerzone.com/images/pnx.assets/11aa0f3b7b58e46976a7f7ab2dcd48e7/'
        'naga-v3-pro-more-features_1920x700.webp',
        (1920, 700), (710, 275), crop=(600, 300, 1310, 575)),
}
FILES = {(MODELS[0], 'top'): 'p-v2-top.png', (MODELS[0], 'side'): 'p-v2-side.png',
         (MODELS[1], 'top'): 'p-v3-top.png', (MODELS[1], 'side'): 'p-v3-side.png'}


class ImageError(RuntimeError):
    pass


def cache_dir() -> Path:
    root = os.environ.get('XDG_CACHE_HOME') or str(Path.home() / '.cache')
    return Path(root) / 'gillete' / 'devices'


def override_dir() -> Path | None:
    value = os.environ.get('GILLETE_DEVICE_IMAGES', '').strip()
    return Path(value) if value else None


def fits(size, expected: tuple[int, int]) -> bool:
    """Same shape as the tuned crop; larger copies of it are fine."""
    if size.isEmpty():
        return False
    width, height = expected
    return abs(size.width() / size.height() - width / height) <= 0.01 * width / height


def trimmed(image: QImage, threshold: int) -> QImage:
    """Crop to the bounding box of pixels whose alpha is above the threshold."""
    alpha = image.convertToFormat(QImage.Format.Format_Alpha8)
    width, height, stride = alpha.width(), alpha.height(), alpha.bytesPerLine()
    data = bytes(alpha.constBits())[:stride * height]
    opaque = bytes(int(value > threshold) for value in range(256))
    left, right, top, bottom = width, -1, None, None
    for y in range(height):
        row = data[y * stride:y * stride + width].translate(opaque)
        first = row.find(1)
        if first < 0:
            continue
        top = y if top is None else top
        bottom = y
        left = min(left, first)
        right = max(right, row.rfind(1))
    if top is None:
        raise ImageError('The picture is empty')
    return image.copy(QRect(left, top, right - left + 1, bottom - top + 1))


def process(data: bytes, source: Source) -> QImage:
    image = QImage.fromData(QByteArray(data))
    if image.isNull():
        raise ImageError('Could not read the downloaded picture (is Qt’s image-formats plugin installed?)')
    if (image.width(), image.height()) != source.size:
        raise ImageError('Razer’s picture has changed size, so the button positions would not match')
    if source.crop:
        left, top, right, bottom = source.crop
        image = image.copy(QRect(left, top, right - left, bottom - top))
    if source.trim_alpha is not None:
        image = trimmed(image.convertToFormat(QImage.Format.Format_ARGB32), source.trim_alpha)
    if (image.width(), image.height()) != source.result:
        raise ImageError('The cropped picture does not match the button positions')
    return image


def download(url: str, timeout: float = 20) -> bytes:
    request = Request(url, headers={'User-Agent': 'Mozilla/5.0 (X11; Linux x86_64)'})
    with urlopen(request, timeout=timeout) as response:  # noqa: S310 - fixed https URLs above
        data = response.read(8 * 1024 * 1024 + 1)
    if len(data) > 8 * 1024 * 1024:
        raise ImageError('The downloaded picture is too large')
    return data


class DeviceImages:
    """Find, or fetch and crop, the four pictures. ``fetch`` is injectable for tests."""

    def __init__(self, fetch=download, override=None, cache=None):
        self.fetch = fetch
        self.override = override if override is not None else override_dir()
        self.cache = cache if cache is not None else cache_dir()
        self.loaded: dict[tuple[str, str], QImage] = {}
        self.error = ''

    def path(self, model: str, view: str) -> Path | None:
        name = FILES[model, view]
        for directory in (self.override, self.cache):
            if directory is not None and (directory / name).is_file():
                if fits(QImageReader(str(directory / name)).size(), SOURCES[model, view].result):
                    return directory / name
        return None

    def image(self, model: str, view: str) -> QImage | None:
        key = model, view
        if key not in self.loaded:
            path = self.path(model, view)
            if path is None:
                return None
            self.loaded[key] = QImage(str(path))
        return self.loaded[key]

    def available(self, model: str | None = None) -> bool:
        models = [model] if model else MODELS
        return all(self.path(m, v) is not None for m in models for v in VIEWS)

    def missing(self):
        return [(m, v) for m in MODELS for v in VIEWS if self.path(m, v) is None]

    def fetch_missing(self) -> list[Path]:
        """Download and crop every missing picture into the cache. Blocking."""
        written = []
        for model, view in self.missing():
            source = SOURCES[model, view]
            try:
                image = process(self.fetch(source.url), source)
            except ImageError:
                raise
            except Exception as error:
                raise ImageError(f'Could not download the mouse pictures: {error}') from error
            self.cache.mkdir(parents=True, exist_ok=True)
            fd, name = tempfile.mkstemp(prefix='.picture-', suffix='.png', dir=self.cache)
            os.close(fd)
            try:
                if not image.save(name, 'PNG'):
                    raise ImageError('Could not save the mouse picture to ' + str(self.cache))
                target = self.cache / FILES[model, view]
                os.replace(name, target)
                written.append(target)
            finally:
                Path(name).unlink(missing_ok=True)
        self.loaded.clear()
        return written
