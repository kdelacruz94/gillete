import os
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

from dataclasses import replace
from hashlib import sha256
from pathlib import Path

import pytest
from PySide6.QtCore import QBuffer, QByteArray, QIODevice
from PySide6.QtGui import QColor, QImage

from gillete import device_images
from gillete.device_images import (FILES, MARKER, SOURCES, DeviceImages, HttpsRedirects, ImageError, download, process,
                                   VIEWS, trimmed)
from gillete.model import MODELS

V2, V3 = MODELS


def stand_in_images(directory, marked=False):
    """Plain pictures with the processed sizes; no Razer photos in tests.

    marked adds the markers of crops this app made from the recorded downloads.
    """
    directory.mkdir(parents=True, exist_ok=True)
    for key, name in FILES.items():
        width, height = SOURCES[key].result
        image = QImage(width, height, QImage.Format.Format_ARGB32)
        image.fill(QColor('#444444'))
        image.save(str(directory / name))
        if marked:
            (directory / (name + MARKER)).write_text(SOURCES[key].sha256 + '\n')
    return directory


def test_pictures_come_from_the_override_then_the_cache(tmp_path):
    override, cache = stand_in_images(tmp_path / 'override'), tmp_path / 'cache'
    images = DeviceImages(fetch=lambda url: pytest.fail('downloaded'), override=override, cache=cache)
    assert images.available() and images.path(V2, 'top') == override / FILES[V2, 'top']
    (override / FILES[V2, 'top']).unlink()
    assert images.path(V2, 'top') is None and images.missing() == [(V2, 'top')]
    stand_in_images(cache, marked=True)
    assert images.path(V2, 'top') == cache / FILES[V2, 'top']
    # A picture with the wrong shape would put the hotspots in the wrong place.
    QImage(100, 100, QImage.Format.Format_ARGB32).save(str(cache / FILES[V2, 'top']))
    assert images.path(V2, 'top') is None


def test_cache_respects_xdg_cache_home(monkeypatch, tmp_path):
    monkeypatch.setenv('XDG_CACHE_HOME', str(tmp_path))
    monkeypatch.delenv('GILLETE_DEVICE_IMAGES', raising=False)
    assert device_images.cache_dir() == tmp_path / 'gillete/devices'
    assert device_images.override_dir() is None


def png(image, image_format='PNG'):
    data = QByteArray()
    buffer = QBuffer(data)
    buffer.open(QIODevice.OpenModeFlag.WriteOnly)
    assert image.save(buffer, image_format)
    return bytes(data)


def fake_source(source):
    """A download of the right size and format whose crop or trim gives the tuned size."""
    width, height = source.size
    image = QImage(width, height, QImage.Format.Format_ARGB32)
    if source.trim_alpha is None:
        image.fill(QColor('#555555'))
        return png(image, source.format.upper())
    image.fill(QColor(0, 0, 0, 0))
    result_width, result_height = source.result
    for y in range(7, 7 + result_height):
        for x in range(5, 5 + result_width, max(1, result_width - 1)):
            image.setPixelColor(x, y, QColor(200, 200, 200, 255))
    return png(image, source.format.upper())


@pytest.fixture
def fake_downloads(monkeypatch):
    """Stand-in downloads, by URL, recorded in SOURCES as the pictures the hotspots were tuned on."""
    downloads = {}
    for key, source in list(SOURCES.items()):
        data = fake_source(source)
        monkeypatch.setitem(SOURCES, key, replace(source, sha256=sha256(data).hexdigest()))
        downloads[source.url] = data
    return downloads


def test_missing_pictures_are_downloaded_and_cropped_into_the_cache(tmp_path, fake_downloads):
    fetched = []
    images = DeviceImages(fetch=lambda url: fetched.append(url) or fake_downloads[url],
                          override=tmp_path / 'none', cache=tmp_path / 'cache')
    assert not images.available()
    written = images.fetch_missing()
    assert sorted(fetched) == sorted(fake_downloads) and len(written) == 4
    for key, name in FILES.items():
        image = QImage(str(tmp_path / 'cache' / name))
        assert (image.width(), image.height()) == SOURCES[key].result
        assert (tmp_path / 'cache' / (name + MARKER)).read_text().strip() == SOURCES[key].sha256
    assert images.available() and images.fetch_missing() == []


def test_download_failures_and_changed_pictures_are_reported(tmp_path):
    def offline(url):
        raise OSError('Network is unreachable')
    with pytest.raises(ImageError, match='Network is unreachable'):
        DeviceImages(fetch=offline, override=tmp_path / 'a', cache=tmp_path / 'b').fetch_missing()
    small = png(QImage(10, 10, QImage.Format.Format_ARGB32))
    with pytest.raises(ImageError, match='changed size'):
        process(small, replace(SOURCES[V2, 'top'], sha256=sha256(small).hexdigest()))
    with pytest.raises(ImageError, match='not the picture'):
        process(small, SOURCES[V2, 'top'])
    with pytest.raises(ImageError):
        process(b'not a picture', SOURCES[V2, 'side'])


def test_a_download_cut_short_raises_and_writes_nothing(tmp_path, fake_downloads):
    side = SOURCES[V2, 'side']
    assert side.format == 'jpg'
    whole = fake_downloads[side.url]
    override = stand_in_images(tmp_path / 'override')
    (override / FILES[V2, 'side']).unlink()  # Only the side picture of the Naga V2 is missing.
    cache = tmp_path / 'cache'
    images = DeviceImages(fetch=lambda url: whole[:len(whole) * 4 // 10], override=override, cache=cache)
    with pytest.raises(ImageError, match='Naga V2 side picture: The download is not the picture'):
        images.fetch_missing()
    assert not cache.exists() or not list(cache.iterdir())
    assert images.missing() == [(V2, 'side')]


class Opener:
    """Stands in for urllib's opener: every request gets these bytes and this Content-Length."""

    def __init__(self, data, length=None):
        self.data, self.length, self.sent = data, len(data) if length is None else length, []
        self.headers = {'Content-Length': str(self.length)}

    def open(self, request, timeout):
        self.sent.append(request.full_url)
        return self

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def read(self, limit):
        return self.data[:limit]


def test_download_checks_the_length_and_stays_on_https(monkeypatch):
    monkeypatch.delenv('GILLETE_DOWNLOAD_IMAGES')
    handlers = []

    def opener(answer):
        return lambda *given: handlers.append(given) or answer
    cut = Opener(b'x' * 40, length=100)
    monkeypatch.setattr(device_images, 'build_opener', opener(cut))
    with pytest.raises(ImageError, match='cut short'):
        download('https://example.invalid/picture.jpg')
    with pytest.raises(ImageError, match='https only'):
        download('http://example.invalid/picture.jpg')
    assert cut.sent == ['https://example.invalid/picture.jpg'] and handlers == [(HttpsRedirects,)]
    monkeypatch.setattr(device_images, 'build_opener', opener(Opener(b'y' * 30)))
    assert download('https://example.invalid/picture.jpg') == b'y' * 30
    redirects = HttpsRedirects()
    request = device_images.Request('https://example.invalid/a.jpg')
    with pytest.raises(ImageError, match='away from https'):
        redirects.redirect_request(request, None, 302, 'Found', {}, 'http://example.invalid/a.jpg')
    assert redirects.redirect_request(request, None, 302, 'Found', {}, 'https://cdn.example.invalid/a.jpg') is not None


def test_png_bytes_served_for_a_jpg_source_are_rejected():
    side = SOURCES[V2, 'side']
    data = png(QImage(*side.size, QImage.Format.Format_ARGB32))
    as_jpg = replace(side, sha256=sha256(data).hexdigest())  # Recorded as these bytes: only the format differs.
    with pytest.raises(ImageError, match='as JPG'):
        process(data, as_jpg)
    assert not process(data, replace(as_jpg, format='png')).isNull()


def test_one_failing_picture_still_saves_the_other_three(tmp_path, fake_downloads):
    broken = SOURCES[V3, 'side'].url

    def fetch(url):
        if url == broken:
            raise OSError('Connection reset')
        return fake_downloads[url]
    cache = tmp_path / 'cache'
    images = DeviceImages(fetch=fetch, override=None, cache=cache)
    with pytest.raises(ImageError, match='Naga V3 side picture: Connection reset'):
        images.fetch_missing()
    assert images.missing() == [(V3, 'side')]
    assert sorted(path.name for path in cache.iterdir()) == sorted(
        name + suffix for key, name in FILES.items() if key != (V3, 'side') for suffix in ('', MARKER))


def test_unmarked_cached_crops_are_made_again_but_user_pictures_are_used_as_they_are(tmp_path, fake_downloads):
    cache = stand_in_images(tmp_path / 'cache')  # Crops from a release before markers.
    images = DeviceImages(fetch=lambda url: fake_downloads[url], override=None, cache=cache)
    assert len(images.missing()) == 4
    assert len(images.fetch_missing()) == 4 and images.available()
    (cache / (FILES[V2, 'top'] + MARKER)).write_text('0' * 64 + '\n')  # Made from another download.
    assert images.missing() == [(V2, 'top')]
    override = stand_in_images(tmp_path / 'override')
    mine = DeviceImages(fetch=lambda url: pytest.fail('downloaded'), override=override, cache=tmp_path / 'empty')
    assert mine.available() and mine.path(V2, 'top') == override / FILES[V2, 'top']
    assert not Path(str(override / FILES[V2, 'top']) + MARKER).exists()


def test_trim_finds_the_bounding_box_of_visible_pixels():
    image = QImage(20, 10, QImage.Format.Format_ARGB32)
    image.fill(QColor(0, 0, 0, 0))
    image.setPixelColor(3, 2, QColor(0, 0, 0, 11))
    image.setPixelColor(15, 8, QColor(0, 0, 0, 255))
    image.setPixelColor(18, 9, QColor(0, 0, 0, 10))  # at the threshold: not part of the picture
    result = trimmed(image, 10)
    assert (result.width(), result.height()) == (13, 7)


def test_downloads_turned_off_fetch_nothing_and_leave_the_pictures_missing(tmp_path, monkeypatch):
    monkeypatch.setenv('GILLETE_DOWNLOAD_IMAGES', '0')
    monkeypatch.setattr(device_images, 'build_opener', lambda *_: pytest.fail('opened a connection'))
    with pytest.raises(ImageError, match='turned off'):
        download('https://example.invalid/picture.jpg')
    monkeypatch.setattr(device_images, 'download', download)  # The real one, not the test guard.
    images = DeviceImages(override=None, cache=tmp_path / 'cache')
    with pytest.raises(ImageError, match='turned off'):
        images.fetch_missing()
    assert images.missing() == [(m, v) for m in MODELS for v in VIEWS]
