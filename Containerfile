# Development and test environment. The host needs only Podman; see ./dev.
FROM registry.fedoraproject.org/fedora:45

RUN dnf -y --setopt=install_weak_deps=False install \
        acl attr dbus-daemon desktop-file-utils diffutils git-core glibc-langpack-en \
        gtk4 gtksourceview5 libadwaita mutter pipx procps-ng python3 python3-gobject \
        tmux util-linux uv adwaita-icon-theme adwaita-mono-fonts adwaita-sans-fonts google-noto-sans-fonts \
    && dnf clean all

# Environments and caches live in a named volume, never in the repository.
ENV LANG=en_US.UTF-8 \
    UV_CACHE_DIR=/cache/uv \
    UV_PYTHON_INSTALL_DIR=/cache/python \
    UV_PYTHON_DOWNLOADS=automatic \
    UV_LINK_MODE=copy \
    RUFF_CACHE_DIR=/cache/ruff \
    PYTHONDONTWRITEBYTECODE=1
WORKDIR /src
