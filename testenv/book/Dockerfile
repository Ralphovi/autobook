# The test environment's runner image: Python 3.14 (Ubuntu 26.04) with pytest.
# Pinned so local runs, CI and the PDCA driver test against the same bits. Synthetic
# data only — see testenv/README.md.
FROM ubuntu:26.04@sha256:f144425ff09be612d6d9ad965196e9cdc23dae1f42110a8a11a3e9a8198759f7

ENV DEBIAN_FRONTEND=noninteractive \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

RUN apt-get update \
 && apt-get install -y --no-install-recommends \
      python3-pytest python3-pytest-cov python3-venv ca-certificates \
 && rm -rf /var/lib/apt/lists/*

# Autobook's own runtime dependencies ([project].dependencies), so the container can import
# every test module: pytest imports all of them before it filters by marker (#53). Only
# pyproject.toml comes in, from the `src` build context (the tree mounted at /src), so this
# layer rebuilds only when it changes. A venv, because Ubuntu blocks pip from writing to the
# system Python; --system-site-packages keeps the apt-installed pytest visible.
RUN python3 -m venv --system-site-packages /opt/autobook
ENV PATH=/opt/autobook/bin:$PATH
COPY --from=src pyproject.toml /tmp/autobook-pyproject.toml
RUN python3 -c 'import sys, tomllib; deps = tomllib.load(open(sys.argv[1], "rb"))["project"].get("dependencies", []); print("\n".join(deps))' \
      /tmp/autobook-pyproject.toml > /tmp/autobook-requirements.txt \
 && python3 -m pip install --no-cache-dir --disable-pip-version-check -r /tmp/autobook-requirements.txt \
 && rm /tmp/autobook-pyproject.toml /tmp/autobook-requirements.txt \
 && python3 -c "import pytest; print('pytest visible in the venv')"

# Ubuntu images ship user `ubuntu` with UID 1000; tests run as it, never as root.
USER ubuntu
WORKDIR /src
