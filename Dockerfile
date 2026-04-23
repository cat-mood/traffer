FROM ubuntu:24.04

WORKDIR /app

ENV DEBIAN_FRONTEND=noninteractive
ENV PYTHONDONTWRITEBYTECODE=1
ENV PYTHONUNBUFFERED=1
ENV PIP_DEFAULT_TIMEOUT=120
ENV PIP_RETRIES=10
ENV VALHALLA_BINDINGS_DIR=/opt/valhalla-build/valhalla/src/bindings/python

RUN apt-get update && apt-get install -y --no-install-recommends \
    ca-certificates \
    cmake \
    g++ \
    gcc \
    git \
    libboost-all-dev \
    libcurl4-openssl-dev \
    libczmq-dev \
    libgdal-dev \
    libgeos++-dev \
    libluajit-5.1-dev \
    liblz4-dev \
    libprotobuf-dev \
    libspatialite-dev \
    libsqlite3-dev \
    libsqlite3-mod-spatialite \
    libzmq3-dev \
    luajit \
    make \
    pkgconf \
    protobuf-compiler \
    python3 \
    python3-dev \
    python3-pip \
    zlib1g-dev \
    && rm -rf /var/lib/apt/lists/*

COPY . /app

RUN set -eux; \
    for idx in \
      "https://pypi.org/simple pypi.org files.pythonhosted.org" \
      "https://pypi.tuna.tsinghua.edu.cn/simple pypi.tuna.tsinghua.edu.cn" \
      "https://mirrors.aliyun.com/pypi/simple/ mirrors.aliyun.com"; do \
      set -- $idx; \
      index_url="$1"; \
      host1="$2"; \
      host2="${3:-}"; \
      if [ -n "$host2" ]; then \
        python3 -m pip install --no-cache-dir --break-system-packages \
          --disable-pip-version-check \
          --timeout 20 \
          --retries 1 \
          --index-url "$index_url" \
          --trusted-host "$host1" \
          --trusted-host "$host2" \
          -r requirements.txt && exit 0; \
      else \
        python3 -m pip install --no-cache-dir --break-system-packages \
          --disable-pip-version-check \
          --timeout 20 \
          --retries 1 \
          --index-url "$index_url" \
          --trusted-host "$host1" \
          -r requirements.txt && exit 0; \
      fi; \
      echo "pip install failed for index: $index_url"; \
    done; \
    exit 1

# Build Valhalla Python bindings in Linux image to avoid host/OS ABI mismatch.
RUN cmake -S /app -B /opt/valhalla-build -DCMAKE_BUILD_TYPE=Release -DENABLE_SERVICES=OFF -DENABLE_TESTS=OFF -DENABLE_NODE_BINDINGS=OFF -DENABLE_SINGLE_FILES_WERROR=OFF \
    && cmake --build /opt/valhalla-build --target _valhalla -j"$(nproc)"

EXPOSE 8002

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8002"]
