FROM ubuntu:22.04
ENV DEBIAN_FRONTEND=noninteractive
RUN apt-get update && apt-get install -y --no-install-recommends clang cmake ninja-build pkg-config libgtk-3-dev liblzma-dev libstdc++-12-dev \
  libasound2-dev libsecret-1-dev libjsoncpp-dev libgstreamer1.0-dev libgstreamer-plugins-base1.0-dev gstreamer1.0-plugins-good gstreamer1.0-plugins-bad gstreamer1.0-libav \
  xvfb xdotool imagemagick pulseaudio pulseaudio-utils ffmpeg dbus-x11 gnome-keyring libgl1-mesa-dri libegl1 git curl unzip xz-utils zip ca-certificates file patchelf fonts-dejavu fonts-noto-color-emoji \
  && rm -rf /var/lib/apt/lists/*
