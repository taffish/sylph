FROM rust:1.89.0-slim-bookworm@sha256:d7fc7de78bb8c1469933aeecbf801314d30d7d6e9f0578bba4cfa285bfa37fe6 AS builder

ARG SYLPH_VERSION=1.1.0
ARG SYLPH_COMMIT=fe372600e6b1e5b1c8fe5be5d03f5a5948b4869c
ARG SYLPH_SHA256=41216e57324f299910b0ed2999960f80ca4016d33a0c7b3be4c57069dd31715e
ENV DEBIAN_FRONTEND=noninteractive

# APT is an active Debian repository, not a fully frozen dependency snapshot.
# Transient mirror failures are retried; do not ignore installation errors.
# The base digest does not freeze APT. Diagnose TLS/index/mirror failures before
# changing dependencies; new packages need native builds and runtime validation.
RUN set -eux; \
    apt-get -o Acquire::Retries=5 update; \
    apt-get -o Acquire::Retries=5 install -y --no-install-recommends \
        ca-certificates \
        cmake \
        curl \
        g++ \
        gcc \
        make \
        pkg-config; \
    rm -rf /var/lib/apt/lists/*

WORKDIR /tmp/sylph-build

# Source SHA256 and Cargo.lock fix upstream identity. For download failures,
# retry this stage; never remove --locked or the source checksum to recover.
# Versioned archives and locked crates can disappear. Separate TLS/404/truncated
# responses from changed content, then check the official tag/commit and lock.
# Restore only trusted bytes matching the original SHA256/crate checksums; absent
# originals are a reproducibility gap. New material requires reviewed identity,
# architecture/dependency/license updates and full applicable release gates,
# not a new hash, regenerated lock, disabled TLS or a silent latest fallback.
RUN set -eux; \
    curl --retry 5 --retry-delay 2 --retry-all-errors -fsSL \
      "https://github.com/bluenote-1577/sylph/archive/refs/tags/v${SYLPH_VERSION}.tar.gz" \
      -o sylph.tar.gz; \
    echo "${SYLPH_SHA256}  sylph.tar.gz" | sha256sum -c -; \
    mkdir src; \
    tar -xzf sylph.tar.gz -C src --strip-components=1; \
    cd src; \
    cargo build --locked --release; \
    strip target/release/sylph; \
    install -Dm0755 target/release/sylph /opt/sylph/bin/sylph; \
    install -Dm0644 LICENSE /opt/sylph/share/licenses/sylph/LICENSE; \
    install -Dm0644 README.md /opt/sylph/share/doc/sylph/README.md; \
    install -Dm0644 CHANGELOG.md /opt/sylph/share/doc/sylph/CHANGELOG.md; \
    install -Dm0644 Cargo.lock /opt/sylph/share/doc/sylph/Cargo.lock; \
    { \
      echo "sylph ${SYLPH_VERSION}"; \
      echo "source=https://github.com/bluenote-1577/sylph/archive/refs/tags/v${SYLPH_VERSION}.tar.gz"; \
      echo "source_sha256=${SYLPH_SHA256}"; \
      echo "upstream_tag=v${SYLPH_VERSION}"; \
      echo "upstream_commit=${SYLPH_COMMIT}"; \
      echo "build=official Rust source with locked Cargo dependencies"; \
      echo "rustc=$(rustc --version)"; \
      echo "cargo=$(cargo --version)"; \
      echo "upstream_license=MIT OR Apache-2.0; source archive includes MIT text"; \
    } > /opt/sylph/share/doc/sylph/source.txt

# Preserve notices from downloaded locked crates, including nested C libraries.
# This is an inventory of fetched build dependencies, not a claim that every
# target-specific entry in Cargo.lock is linked into both Linux executables.
RUN set -eu; \
    for crate in /usr/local/cargo/registry/src/*/*; do \
      destination="/opt/sylph/share/licenses/cargo/$(basename "$crate")"; \
      mkdir -p "$destination"; \
      cp "$crate/Cargo.toml" "$destination/Cargo.toml"; \
      (cd "$crate" && find . -type f \( -iname '*license*' -o -iname 'copying*' -o -iname 'notice*' -o -iname 'copyright*' \) \
        -exec cp --parents '{}' "$destination" \;); \
    done; \
    cp /usr/local/cargo/registry/src/*/fxhash-0.2.1/lib.rs /opt/sylph/share/licenses/cargo/fxhash-0.2.1/source-with-notice.rs

FROM debian:12-slim@sha256:88200866dfff7ea7f5cbcb6ec7c8a701889efe6fe859fe64d6990e4b07ea4171

LABEL org.opencontainers.image.title="sylph" \
      org.opencontainers.image.description="TAFFISH wrapper for sylph metagenomic profiling and containment ANI queries" \
      org.opencontainers.image.source="https://github.com/bluenote-1577/sylph" \
      org.opencontainers.image.licenses="Apache-2.0"

ARG SYLPH_VERSION=1.1.0
ENV DEBIAN_FRONTEND=noninteractive \
    PYTHONDONTWRITEBYTECODE=1 \
    PATH=/opt/sylph/bin:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin

RUN set -eux; \
    apt-get -o Acquire::Retries=5 update; \
    apt-get -o Acquire::Retries=5 install -y --no-install-recommends \
        coreutils \
        ca-certificates \
        curl \
        python3 \
        gzip \
        grep \
        libc-bin \
        libgcc-s1 \
        mawk; \
    rm -rf /var/lib/apt/lists/* /var/cache/apt/archives/*

COPY --from=builder /opt/sylph /opt/sylph
COPY docker/sylph-smoke.sh /opt/sylph/share/testdata/sylph-smoke.sh
COPY src/sylph_resources.py /opt/sylph/bin/sylph-db
# Runtime downloads are explicit: catalog.json pins GCS generations, bytes and
# publisher checksums, not perpetual availability. A removed object must not be
# silently replaced; verify the official source/rights and create a new member
# identity when changing data. Cached/local recovery keeps the original checks.
COPY docker/sylph-db-catalog.json /opt/sylph/share/db/catalog.json
COPY docker/sylph-db-smoke.py /opt/sylph/share/testdata/sylph-db-smoke.py
COPY LICENSE /opt/sylph/share/licenses/packaging/LICENSE-APACHE-2.0

# Only a tiny CPU path is a build gate; comprehensive regressions run afterward
# on each final native image, never timing/architecture-sensitive benchmarks.
RUN set -eux; \
    find /opt/sylph -type d -exec chmod 0755 '{}' +; \
    find /opt/sylph -type f -exec chmod 0644 '{}' +; \
    chmod 0755 /opt/sylph/bin/sylph; \
    chmod 0755 /opt/sylph/share/testdata/sylph-smoke.sh /opt/sylph/bin/sylph-db; \
    grep -Fx "source_sha256=41216e57324f299910b0ed2999960f80ca4016d33a0c7b3be4c57069dd31715e" \
      /opt/sylph/share/doc/sylph/source.txt >/dev/null; \
    sylph --version 2>&1 | grep -Fx "sylph ${SYLPH_VERSION}" >/dev/null; \
    sylph --help 2>&1 | grep -F "Ultrafast genome ANI queries" >/dev/null; \
    sylph profile --help 2>&1 | grep -F -- "--estimate-read-counts" >/dev/null; \
    ldd "$(command -v sylph)" > /tmp/sylph-ldd.txt; \
    if grep -F "not found" /tmp/sylph-ldd.txt; then exit 1; fi; \
    /opt/sylph/share/testdata/sylph-smoke.sh \
      buildtime /tmp/taf-sylph-build-check; \
    rm -f /tmp/sylph-ldd.txt; \
    rmdir /tmp/taf-sylph-build-check

ENV TAFFISH_ENV=TAFFISH \
    TAFFISH_NAME=sylph \
    TAFFISH_VERSION=${SYLPH_VERSION} \
    TAFFISH_RELEASE=1

WORKDIR /work
