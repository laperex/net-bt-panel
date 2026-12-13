# Maintainer: laperex
pkgname=net-bt-panel
pkgver=0.4.0
pkgrel=1
pkgdesc="GTK4 Network, LAN Discovery, Hotspot, and Bluetooth manager synced with theme-switch"
arch=('any')
license=('MIT')
depends=(
  'python'
  'python-gobject'
  'gtk4'
  'networkmanager'
  'bluez-utils'
  'iproute2'
  'nmap'
  'qrencode'
  'libnotify'
  'libpulse'
)
optdepends=(
  'nm-connection-editor: edit full NetworkManager connection profiles'
)
makedepends=(
  'python-build'
  'python-installer'
  'python-setuptools'
  'python-wheel'
)

build() {
  cd "$startdir"
  python -m build --wheel --no-isolation --outdir "$srcdir/dist"
}

package() {
  python -m installer --destdir="$pkgdir" "$srcdir/dist"/*.whl
  install -Dm644 "$startdir/data/org.laperex.netbtpanel.desktop" \
    "$pkgdir/usr/share/applications/org.laperex.netbtpanel.desktop"
  install -Dm644 "$startdir/data/net-bt-notifyd.service" \
    "$pkgdir/usr/lib/systemd/user/net-bt-notifyd.service"
  install -Dm644 "$startdir/README.md" \
    "$pkgdir/usr/share/doc/$pkgname/README.md"
}
