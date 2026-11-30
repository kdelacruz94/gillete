import os
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

import pytest
from PySide6.QtCore import QBuffer, QByteArray, QIODevice
from PySide6.QtGui import QColor, QImage

from gillete import device_images
from gillete.device_images import FILES, SOURCES, DeviceImages, ImageError, process, trimmed
from gillete.model import MODELS

V2, V3 = MODELS


def stand_in_images(directory):
    """Plain pictures with the processed sizes; no Razer photos in tests."""
    directory.mkdir(parents=True, exist_ok=True)
    for key, name in FILES.items():
        width, height = SOURCES[key].result
        image = QImage(width, height, QImage.Format.Format_ARGB32)
        image.fill(QColor('#444444'))
        image.save(str(directory / name))
    return directory


def test_pictures_come_from_the_override_then_the_cache(tmp_path):
    override, cache = stand_in_images(tmp_path / 'override'), tmp_path / 'cache'
    images = DeviceImages(fetch=lambda url: pytest.fail('downloaded'), override=override, cache=cache)
    assert images.available() and images.path(V2, 'top') == override / FILES[V2, 'top']
    (override / FILES[V2, 'top']).unlink()
    assert images.path(V2, 'top') is None and images.missing() == [(V2, 'top')]
    stand_in_images(cache)
    assert images.path(V2, 'top') == cache / FILES[V2, 'top']
    # A picture with the wrong shape would put the hotspots in the wrong place.
    QImage(100, 100, QImage.Format.Format_ARGB32).save(str(cache / FILES[V2, 'top']))
    assert images.path(V2, 'top') is None


def test_cache_respects_xdg_cache_home(monkeypatch, tmp_path):
    monkeypatch.setenv('XDG_CACHE_HOME', str(tmp_path))
    monkeypatch.delenv('GILLETE_DEVICE_IMAGES', raising=False)
    assert device_images.cache_dir() == tmp_path / 'gillete/devices'
    assert device_images.override_dir() is None


def png(image):
    data = QByteArray()
    buffer = QBuffer(data)
    buffer.open(QIODevice.OpenModeFlag.WriteOnly)
    image.save(buffer, 'PNG')
    return bytes(data)


def fake_source(source):
    """A downloaded picture of the right size whose crop or trim gives the tuned size."""
    width, height = source.size
    image = QImage(width, height, QImage.Format.Format_ARGB32)
    if source.trim_alpha is None:
        image.fill(QColor('#555555'))
        return png(image)
    image.fill(QColor(0, 0, 0, 0))
    result_width, result_height = source.result
    for y in range(7, 7 + result_height):
        for x in range(5, 5 + result_width, max(1, result_width - 1)):
            image.setPixelColor(x, y, QColor(200, 200, 200, 255))
    return png(image)


def test_missing_pictures_are_downloaded_and_cropped_into_the_cache(tmp_path):
    urls = {source.url: source for source in SOURCES.values()}
    fetched = []
    images = DeviceImages(fetch=lambda url: fetched.append(url) or fake_source(urls[url]),
                          override=tmp_path / 'none', cache=tmp_path / 'cache')
    assert not images.available()
    written = images.fetch_missing()
    assert sorted(fetched) == sorted(urls) and len(written) == 4
    for key, name in FILES.items():
        image = QImage(str(tmp_path / 'cache' / name))
        assert (image.width(), image.height()) == SOURCES[key].result
    assert images.available() and images.fetch_missing() == []


def test_download_failures_and_changed_pictures_are_reported(tmp_path):
    def offline(url):
        raise OSError('Network is unreachable')
    with pytest.raises(ImageError, match='Network is unreachable'):
        DeviceImages(fetch=offline, override=tmp_path / 'a', cache=tmp_path / 'b').fetch_missing()
    with pytest.raises(ImageError, match='changed size'):
        process(png(QImage(10, 10, QImage.Format.Format_ARGB32)), SOURCES[V2, 'side'])
    with pytest.raises(ImageError):
        process(b'not a picture', SOURCES[V2, 'side'])


def test_trim_finds_the_bounding_box_of_visible_pixels():
    image = QImage(20, 10, QImage.Format.Format_ARGB32)
    image.fill(QColor(0, 0, 0, 0))
    image.setPixelColor(3, 2, QColor(0, 0, 0, 11))
    image.setPixelColor(15, 8, QColor(0, 0, 0, 255))
    image.setPixelColor(18, 9, QColor(0, 0, 0, 10))  # at the threshold: not part of the picture
    result = trimmed(image, 10)
    assert (result.width(), result.height()) == (13, 7)
