# tools/build_arch.py stages this recipe and a source archive in a temporary
# directory, fills pkgver from pyproject.toml, pins the archive's SHA256, and
# runs makepkg with the hash-pinned tools of requirements-build.txt first on
# PATH. No service is enabled on install.
# It also bounds python to the minor version it builds with: the package installs
# into that version's site-packages, so pacman must refuse a Python minor upgrade
# until Gillete is rebuilt.
pkgname=gillete
pkgver=@VERSION@
pkgrel=23
pkgdesc='Native Naga profiles, macros and onboard programming for Linux'
arch=('any')
license=('custom')
depends=('python>=@PYTHON@' 'python<@PYTHON_NEXT@' 'python-evdev' 'pyside6' 'qt6-imageformats' 'qt6-wayland' 'python-gobject' 'glib2>=2.84' 'dbus' 'hyprland' 'libxkbcommon>=1.11' 'xkeyboard-config>=2.43' 'xdg-utils')
makedepends=('python-build' 'python-installer' 'python-setuptools' 'python-wheel')
source=("$pkgname-$pkgver.tar.gz")
sha256sums=('SKIP') # Replaced with the generated archive's SHA256 by the builder.

build() {
    cd "$srcdir/$pkgname-$pkgver"
    python -m build --wheel --no-isolation
}

package() {
    cd "$srcdir/$pkgname-$pkgver"
    python packaging/install_wheel.py "$pkgdir" "dist/$pkgname-$pkgver-py3-none-any.whl"
    install -Dm644 packaging/70-gillete.rules "$pkgdir/usr/lib/udev/rules.d/70-gillete.rules"
    install -Dm644 packaging/org.gillete.Gillete.desktop "$pkgdir/usr/share/applications/org.gillete.Gillete.desktop"
    install -Dm644 packaging/gillete.service "$pkgdir/usr/lib/systemd/user/gillete.service"
    install -Dm644 packaging/noctalia/gillete-battery/{plugin.toml,widget.luau} -t "$pkgdir/usr/share/gillete/noctalia/gillete-battery/"
}
