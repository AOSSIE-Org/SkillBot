#!/bin/sh
# Installs a package on this computer and checks it as a normal person: sh installer/linux/check.sh dist/SkillBot.deb
# Only for a computer you can throw away, like the ones in .github/workflows/linux-app.yml. Needs uv.
set -eu
PATH=$PATH:/usr/sbin:/usr/bin:/sbin:/bin
package=$(realpath "$1")
tools="xdotool openbox xclip gnome-keyring desktop-file-utils"
root() { if [ "$(id -u)" = 0 ]; then "$@"; else sudo "$@"; fi; }

if command -v apt-get >/dev/null; then
  root apt-get update -qq
  root env DEBIAN_FRONTEND=noninteractive apt-get install -y -qq --no-install-recommends $tools xvfb xauth dbus \
    libsecret-tools imagemagick fonts-dejavu-core >/dev/null
elif command -v dnf >/dev/null; then
  root dnf install -y -q --setopt=install_weak_deps=False $tools xorg-x11-server-Xvfb dbus-daemon libsecret ImageMagick \
    dejavu-sans-fonts util-linux >/dev/null
elif command -v zypper >/dev/null; then
  root zypper -q install -y --no-recommends $tools xvfb-run dbus-1-daemon libsecret-tools ImageMagick dejavu-fonts \
    util-linux >/dev/null
else
  root pacman -Syu --noconfirm --needed $tools xorg-server-xvfb dbus libsecret imagemagick ttf-dejavu fuse3 fontconfig \
    xdg-utils libglvnd >/dev/null
fi

case $package in  # only now, so it has to bring everything it needs itself
  *.AppImage)  # it can't bring these, but every desktop has them
    if command -v apt-get >/dev/null; then root apt-get install -y -qq --no-install-recommends libegl1 libgl1 libdrm2 \
      libwayland-cursor0 libwayland-egl1 libwayland-server0 libxcb-dri3-0 >/dev/null; fi ;;
  *.deb) root apt-get install -y -qq --no-install-recommends "$package" ;;
  *.rpm) if command -v dnf >/dev/null; then root dnf install -y -q "$package"
         else root zypper -q install -y --allow-unsigned-rpm "$package"; fi ;;
esac
if [ "${package##*.}" = AppImage ]; then
  mkdir -p "/tmp/My Apps"  # the space is on purpose
  cp "$package" "/tmp/My Apps/SkillBot.AppImage"
  chmod -R a+rx "/tmp/My Apps"
  set -- "/tmp/My Apps/SkillBot.AppImage"
else
  set -- skillbot
fi

root env UV_PYTHON_INSTALL_DIR=/opt/python "$(command -v uv)" venv -q --clear --python 3.12 /opt/check
root env UV_PYTHON_INSTALL_DIR=/opt/python "$(command -v uv)" pip install -q --python /opt/check/bin/python \
  -r relay/requirements.txt
mkdir -p dist/check
if [ "$(id -u)" = 0 ]; then
  useradd -m person
  chown -R person dist/check
  exec runuser -u person -- env HOME=/home/person sh installer/linux/desktop.sh \
    /opt/check/bin/python installer/linux/check.py "$@"
fi
exec sh installer/linux/desktop.sh /opt/check/bin/python installer/linux/check.py "$@"
