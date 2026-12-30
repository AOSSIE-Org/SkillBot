#!/bin/sh
# Runs a command in a desktop of its own: a screen nobody sees, a window manager and an unlocked keyring.
# sh installer/linux/desktop.sh python installer/linux/check.py skillbot
XDG_RUNTIME_DIR=$(mktemp -d)
export XDG_RUNTIME_DIR
exec xvfb-run -a -s "-screen 0 800x900x24" dbus-run-session -- sh -c '
  openbox >/dev/null 2>&1 &
  printf "\n" | gnome-keyring-daemon --unlock --components=secrets >/dev/null 2>&1
  sleep 0.5
  "$@"' - "$@"
