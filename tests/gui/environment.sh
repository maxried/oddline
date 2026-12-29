#!/bin/sh
# Run a command with a display that nobody sees, and with the Python and GTK of the system.
# Only for the development container. The command runs as an ordinary user, as the window demands.
set -eu
export UV_PROJECT_ENVIRONMENT="$UV_PROJECT_ENVIRONMENT-gui"
if [ ! -d "$UV_PROJECT_ENVIRONMENT" ]; then
    uv venv --quiet --system-site-packages --python /usr/bin/python3 "$UV_PROJECT_ENVIRONMENT"
fi
uv sync --quiet --frozen --python /usr/bin/python3
export PATH="$UV_PROJECT_ENVIRONMENT/bin:$PATH"
# D-Bus wants to know the user.
echo "tester:x:1000:1000::/tmp:/bin/sh" >> /etc/passwd
home=$(mktemp -d)
mkdir -m 700 "$home/run"
chown -R 1000:1000 "$home"
export HOME="$home" XDG_RUNTIME_DIR="$home/run" PYTHONPATH="$PWD" TMPDIR="$home"
export GIO_USE_VFS=local GSETTINGS_BACKEND=memory GTK_A11Y=none GSK_RENDERER=cairo
exec setpriv --reuid 1000 --regid 1000 --clear-groups \
    dbus-run-session -- mutter --headless --wayland --no-x11 --virtual-monitor 1600x1000 -- "$@"
