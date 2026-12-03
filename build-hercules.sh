#!/bin/sh
# Build and install SDL Hercules Hyperion into /opt/hercules (Debian/Ubuntu).
set -e
sudo apt-get install -y git build-essential autoconf automake libtool libtool-bin libltdl-dev \
     flex gawk m4 zlib1g-dev libbz2-dev
[ -d hyperion ] || git clone --depth 1 https://github.com/SDL-Hercules-390/hyperion.git
cd hyperion
./autogen.sh
./configure --prefix=/opt/hercules
make -j"$(nproc)"
sudo make install
/opt/hercules/bin/hercules --help=version || true
