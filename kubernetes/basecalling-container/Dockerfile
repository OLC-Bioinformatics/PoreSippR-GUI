FROM python:3.12-slim-bookworm

ARG TARGETARCH
ARG DORADO_VERSION=2.1.2
ARG DORADO_PLATFORM=linux-x64
ARG DORADO_SHA256=f4ed83acfb75cf07ffe8a0fc78e26828fc911fcfc8177920be6104e1d0e02485
ARG DORADO_MODEL=dna_r10.4.1_e8.2_400bps_fast@v5.2.0

ENV DORADO_HOME=/opt/ont/dorado/current \
    DORADO_MODELS_DIRECTORY=/opt/ont/models \
    DORADO_MODEL=${DORADO_MODEL} \
    DORADO_DEVICE=cuda:all \
    HOME=/tmp \
    PATH=/opt/ont/dorado/current/bin:${PATH} \
    LD_LIBRARY_PATH=/opt/ont/dorado/current/lib \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

RUN apt-get update \
    && test "${TARGETARCH}" = "amd64" \
    && apt-get install --no-install-recommends --yes \
        ca-certificates \
        curl \
        libgomp1 \
        libstdc++6 \
    && rm -rf /var/lib/apt/lists/*

RUN set -eux; \
    archive="dorado-${DORADO_VERSION}-${DORADO_PLATFORM}.tar.gz"; \
    archive_path="/tmp/${archive}"; \
    extract_directory="$(mktemp -d /tmp/dorado-extract.XXXXXX)"; \
    install_directory="/opt/ont/dorado/${DORADO_VERSION}"; \
    mkdir -p /opt/ont/dorado "${DORADO_MODELS_DIRECTORY}"; \
    curl \
        --fail \
        --location \
        --retry 5 \
        --retry-all-errors \
        --connect-timeout 30 \
        --output "${archive_path}" \
        "https://cdn.oxfordnanoportal.com/software/analysis/${archive}"; \
    echo "${DORADO_SHA256}  ${archive_path}" | sha256sum --check -; \
    tar -xzf "${archive_path}" -C "${extract_directory}"; \
    dorado_binary="$(find "${extract_directory}" -type f -path '*/bin/dorado' -print -quit)"; \
    test -n "${dorado_binary}"; \
    dorado_root="${dorado_binary%/bin/dorado}"; \
    test -d "${dorado_root}/lib"; \
    chmod 0755 "${dorado_binary}"; \
    mv "${dorado_root}" "${install_directory}"; \
    ln -s "${install_directory}" /opt/ont/dorado/current; \
    rm -rf "${extract_directory}" "${archive_path}"; \
    dorado --version | grep --fixed-strings "${DORADO_VERSION}"; \
    dorado download \
        --model "${DORADO_MODEL}" \
        --models-directory "${DORADO_MODELS_DIRECTORY}"; \
    test -n "$(find "${DORADO_MODELS_DIRECTORY}/${DORADO_MODEL}" -type f -print -quit)"

WORKDIR /opt/app
COPY basecall.py /opt/app/basecall.py

RUN chmod 0555 /opt/app/basecall.py

USER 10001:10001

ENTRYPOINT ["python", "/opt/app/basecall.py"]
