"""Product pictures for the photo view; fetched from Razer's CDN, never shipped.

Razer's photos are not part of this repository. They are looked up in
``$GILLETE_DEVICE_IMAGES`` first, then in the user cache
(``$XDG_CACHE_HOME/gillete/devices``). Missing pictures are downloaded from
Razer's CDN and cropped into the cache, the way Polychromatic fetches device
images. The hotspot percentages in ``photo_layout`` were tuned on exactly these
crops, so a picture is accepted only when its shape matches.

A download is used only when it is byte for byte the picture recorded in its
Source (SHA-256), read in the Source's own format. Each crop in the cache has a
sidecar marker naming that hash; a crop without a matching one is made again.
Pictures in ``$GILLETE_DEVICE_IMAGES`` are the user's own and are not checked.
"""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import os
from pathlib import Path
import tempfile
import threading
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

from PySide6.QtCore import QBuffer, QByteArray, QIODevice, QRect
from PySide6.QtGui import QImage, QImageReader

from .model import MODELS
from .photo_layout import SHORT_MODEL

VIEWS = ('top', 'side')
_RAZER = 'https%3A%2F%2Fmedias-p1.phoenix.razer.com%2Fsys-master-phoenix-images-container%2F'


@dataclass(frozen=True)
class Source:
    url: str
    size: tuple[int, int]            # the downloaded picture, checked before cropping
    result: tuple[int, int]          # the processed picture the hotspots were tuned on
    format: str                      # what the download is decoded as, never guessed from its bytes
    sha256: str                      # the download the hotspots were tuned on
    crop: tuple[int, int, int, int] | None = None   # left, top, right, bottom
    trim_alpha: int | None = None    # trim to the box of pixels with alpha above this


SOURCES = {
    (MODELS[0], 'top'): Source(
        'https://assets3.razerzone.com/pfDFoPHJLHg5qXTxITLH6_ZqTDc=/1500x1000/'
        + _RAZER + 'h68%2Fhac%2F9529652740126%2Fnaga-v2-hyperspeed-2-500x500.png',
        (1500, 1000), (647, 989), 'png', '2bba18933e1ad206ad627af151ba0b0b2b9b0fc5165b31e8ff14a862e77d2c4d',
        trim_alpha=10),
    (MODELS[0], 'side'): Source(
        'https://assets3.razerzone.com/VozyFOakg5LxfC5cOZlcNjy5eIg=/1500x1000/'
        + _RAZER + 'h5d%2Fh25%2F9451886477342%2F221110-naga-v2-hyperspeed-1500x1000-5.jpg',
        (1500, 1000), (665, 265), 'jpg', '592002baad3d48e012f7936bfe6847e0920830e2e5e02c1819afa7c5f9bb0828',
        crop=(425, 340, 1090, 605)),
    (MODELS[1], 'top'): Source(
        'https://medias-p1.phoenix.razer.com/sys-master-phoenix-images-container/'
        'hf7/he7/10268566880286/naga-v3-pro-500x500.png',
        (500, 500), (218, 346), 'png', '7cac0ed2aceed7b2b2687873f9e3e43488a1b962d414333b5ba7bfb221318d34',
        trim_alpha=10),
    (MODELS[1], 'side'): Source(
        'https://assets2.razerzone.com/images/pnx.assets/11aa0f3b7b58e46976a7f7ab2dcd48e7/'
        'naga-v3-pro-more-features_1920x700.webp',
        (1920, 700), (710, 275), 'webp', '9814a65a0eb87688a33379a800161ee481a17bc564cbfd72b230639a2f671aa5',
        crop=(600, 300, 1310, 575)),
}
FILES = {(MODELS[0], 'top'): 'p-v2-top.png', (MODELS[0], 'side'): 'p-v2-side.png',
         (MODELS[1], 'top'): 'p-v3-top.png', (MODELS[1], 'side'): 'p-v3-side.png'}
MARKER = '.source'   # beside each crop in the cache: the SHA-256 of the download it was made from
LIMIT = 8 * 1024 * 1024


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
    if top is None or bottom is None:
        raise ImageError('The picture is empty')
    return image.copy(QRect(left, top, right - left + 1, bottom - top + 1))


def decode(data: bytes, image_format: str) -> QImage:
    """Read the bytes as this format only; a picture in another format is not read."""
    buffer = QBuffer()
    buffer.setData(QByteArray(data))
    buffer.open(QIODevice.OpenModeFlag.ReadOnly)
    reader = QImageReader(buffer, image_format.encode())
    reader.setAutoDetectImageFormat(False)
    image = reader.read()
    buffer.close()
    if image.isNull():
        raise ImageError(f'Could not read the downloaded picture as {image_format.upper()} '
                         '(is Qt’s image-formats plugin installed?)')
    return image


def process(data: bytes, source: Source) -> QImage:
    if hashlib.sha256(data).hexdigest() != source.sha256:
        raise ImageError('The download is not the picture the button positions were tuned on '
                         '(cut short, or changed by Razer)')
    image = decode(data, source.format)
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


class HttpsRedirects(HTTPRedirectHandler):
    """Follow a redirect only to another https address."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if urlsplit(newurl).scheme.lower() != 'https':
            raise ImageError('Refused a redirect away from https')
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def downloads_enabled() -> bool:
    """False when GILLETE_DOWNLOAD_IMAGES=0 (tests, CI): nothing is fetched and missing pictures stay missing."""
    return os.environ.get('GILLETE_DOWNLOAD_IMAGES', '').strip() != '0'


def download(url: str, timeout: float = 20) -> bytes:
    if not downloads_enabled():
        raise ImageError('Picture downloads are turned off (GILLETE_DOWNLOAD_IMAGES=0)')
    if urlsplit(url).scheme.lower() != 'https':
        raise ImageError('Pictures are downloaded over https only')
    request = Request(url, headers={'User-Agent': 'Mozilla/5.0 (X11; Linux x86_64)'})
    with build_opener(HttpsRedirects).open(request, timeout=timeout) as response:  # fixed https URLs above
        length = (response.headers.get('Content-Length') or '').strip()
        data = response.read(LIMIT + 1)
    if len(data) > LIMIT:
        raise ImageError('The downloaded picture is too large')
    if length.isdigit() and int(length) != len(data):
        raise ImageError('The download was cut short')
    return data


def marked(path: Path, source: Source) -> bool:
    """Whether a cached crop was made from this Source's download."""
    try:
        with open(str(path) + MARKER, 'rb') as file:
            return file.read(200).decode('ascii', 'replace').strip() == source.sha256
    except OSError:
        return False


def failures(problems) -> str:
    """One line naming each picture that failed, with pictures that failed the same way together."""
    reasons: dict[str, list[str]] = {}
    for (model, view), reason in problems:
        reasons.setdefault(reason, []).append(f'{SHORT_MODEL[model]} {view}')
    return 'Could not get ' + '; '.join(f'{", ".join(pictures)} picture{"s" if len(pictures) > 1 else ""}: {reason}'
                                        for reason, pictures in reasons.items())


class DeviceImages:
    """Find, or fetch and crop, the four pictures. ``fetch`` is injectable for tests."""

    def __init__(self, fetch=None, override=None, cache=None):
        self.fetch = fetch  # None: the module's download, looked up when used
        self.override = override if override is not None else override_dir()
        self.cache = cache if cache is not None else cache_dir()
        self.loaded: dict[tuple[str, str], QImage] = {}
        self._lock = threading.Lock()
        self.cancel = threading.Event()
        self.error = ''

    def path(self, model: str, view: str) -> Path | None:
        name, source = FILES[model, view], SOURCES[model, view]
        # The user's own pictures are used as they are; the cache holds only crops this app made.
        for directory, checked in ((self.override, False), (self.cache, True)):
            if directory is None or not (directory / name).is_file():
                continue
            if checked and not marked(directory / name, source):
                continue
            if fits(QImageReader(str(directory / name)).size(), source.result):
                return directory / name
        return None

    def image(self, model: str, view: str) -> QImage | None:
        key = model, view
        with self._lock:
            cached = self.loaded.get(key)
        if cached is not None:
            return cached
        path = self.path(model, view)
        if path is None:
            return None
        loaded = QImage(str(path))
        with self._lock:
            self.loaded[key] = loaded
        return loaded

    def clear_cache(self):
        with self._lock:
            self.loaded.clear()

    def available(self, model: str | None = None) -> bool:
        models = [model] if model else MODELS
        return all(self.path(m, v) is not None for m in models for v in VIEWS)

    def missing(self):
        return [(m, v) for m in MODELS for v in VIEWS if self.path(m, v) is None]

    def fetch_missing(self) -> list[Path]:
        """Download and crop every missing picture into the cache. Blocking.

        Each picture is tried on its own, so one that fails keeps none of the others from being
        saved; ImageError then names every picture that failed and why.
        """
        written, problems = [], []
        for key in self.missing():
            if self.cancel.is_set():
                break
            source = SOURCES[key]
            try:
                data = (self.fetch or download)(source.url)
                if self.cancel.is_set():
                    break
                written.append(self.save(key, process(data, source), source))
            except Exception as error:  # noqa: BLE001 - reported per picture below
                problems.append((key, str(error) or type(error).__name__))
        if problems and not self.cancel.is_set():
            raise ImageError(failures(problems))
        return written

    def save(self, key, image: QImage, source: Source) -> Path:
        """Write a crop into the cache, then the marker naming the download it was made from."""
        self.cache.mkdir(parents=True, exist_ok=True)
        target = self.cache / FILES[key]
        self.replace(target, lambda name: image.save(name, 'PNG'))  # ty: ignore[no-matching-overload]
        self.replace(Path(str(target) + MARKER), lambda name: Path(name).write_text(source.sha256 + '\n') > 0)
        return target

    def replace(self, target: Path, write):
        fd, name = tempfile.mkstemp(prefix='.picture-', suffix=target.suffix, dir=self.cache)
        os.close(fd)
        try:
            if not write(name):
                raise ImageError('Could not save the mouse picture to ' + str(self.cache))
            os.replace(name, target)
        finally:
            Path(name).unlink(missing_ok=True)
