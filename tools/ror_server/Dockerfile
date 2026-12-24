# A Rigs of Rods server for live checks, built without scripting support.

FROM debian:trixie-slim AS build

RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        cmake g++ libjsoncpp-dev make

# SocketW's own CMake build downloads an unpinned module, so compile its few
# sources directly. The server doesn't need its SSL support.
ADD https://github.com/RigsOfRods/socketw.git#813375e47ddcf1a4a74f6150da2c6680a56aac93 /socketw
WORKDIR /socketw/src
RUN touch sw_config.h \
    && g++ -O2 -c sw_base.cxx sw_inet.cxx sw_unix.cxx \
    && ar rcs /usr/local/lib/libSocketW.a sw_base.o sw_inet.o sw_unix.o \
    && cp *.h /usr/local/include/

# RoRnet 2.45
ADD https://github.com/RigsOfRods/ror-server.git#c47a0c38048666b1b2497a84980ae5b81ce42ff2 /ror-server
RUN cmake -S /ror-server -B /ror-server/build -DCMAKE_BUILD_TYPE=Release \
    && cmake --build /ror-server/build --parallel


FROM debian:trixie-slim

RUN apt-get update \
    && apt-get install -y --no-install-recommends libjsoncpp26 \
    && rm -rf /var/lib/apt/lists/*

COPY --from=build /ror-server/build/bin/rorserver /usr/local/bin/

WORKDIR /data
ENTRYPOINT ["rorserver"]
