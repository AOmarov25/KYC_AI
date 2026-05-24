# kyc-sandbox:latest — ephemeral per-session execution environment for the
# coder agent loop. Starts empty-ish; the agent installs whatever it needs
# (pip/apt/npm) during its session, with downloads cached via shared
# docker volumes mounted at /root/.cache/pip, /var/cache/apt/archives, and
# /root/.npm.
#
# Security model:
#   * Root inside container — by user policy ("внутри всё на запись").
#   * Runs with userns-remap on the host → host-uid is unprivileged.
#   * Launched with cap-drop=ALL, minimal cap-add, seccomp + apparmor
#     profiles, no-new-privileges, and on an isolated bridge network
#     that can only reach the squid proxy (10.42.53.184:3128) via ZT.

FROM ubuntu:24.04

ENV DEBIAN_FRONTEND=noninteractive \
    LC_ALL=C.UTF-8 \
    LANG=C.UTF-8 \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_ROOT_USER_ACTION=ignore \
    PIP_DISABLE_PIP_VERSION_CHECK=1

# Minimal toolchain for package installs + the most common language runtimes.
# The agent is free to `apt install` anything else via the shared apt cache.
RUN apt-get update && apt-get install -y --no-install-recommends \
        ca-certificates \
        curl \
        wget \
        git \
        sudo \
        build-essential \
        pkg-config \
        python3 \
        python3-pip \
        python3-venv \
        python3-dev \
        nodejs \
        npm \
        jq \
        unzip \
        xz-utils \
        vim-tiny \
        less \
        procps \
        net-tools \
        iputils-ping \
    && rm -rf /var/lib/apt/lists/*

# PEP 668 override — this image is disposable; allow pip --system installs.
RUN rm -f /usr/lib/python*/EXTERNALLY-MANAGED

# 2026-04-26 — preinstall the most common Python data-science /
# ML / web stack so a typical micro_run «pip install …» on the
# user's first turn finishes in seconds instead of minutes (the
# microsandbox runs at 0.25 CPU; 4-package installs from cold
# previously took 10–15 min wall-clock and looked like a hang).
# Anything not in this list still installs on demand via
# squid-proxied pypi. List kept ordered alphabetically; please add
# packages here when adding new agents/skills that lean on them.
ENV PIP_NO_CACHE_DIR=1
RUN pip install --break-system-packages --root-user-action=ignore \
        beautifulsoup4 \
        httpx \
        jinja2 \
        lxml \
        matplotlib \
        numpy \
        openpyxl \
        pandas \
        pillow \
        plotly \
        polars \
        pyarrow \
        pydantic \
        pytest \
        python-dateutil \
        pyyaml \
        requests \
        rich \
        scikit-learn \
        scipy \
        seaborn \
        sqlalchemy \
        statsmodels \
        sympy \
        tabulate \
        tqdm

WORKDIR /home/work
RUN mkdir -p /home/work && chmod 0777 /home/work

# The sandbox proxy is reachable at http://10.42.53.184:3128 (ZT).
# We set the env defaults so pip/apt/npm/curl all use it automatically.
ENV HTTP_PROXY=http://10.42.53.184:3128 \
    HTTPS_PROXY=http://10.42.53.184:3128 \
    http_proxy=http://10.42.53.184:3128 \
    https_proxy=http://10.42.53.184:3128 \
    NO_PROXY=localhost,127.0.0.1,.local

# apt via squid: Acquire::http::Proxy settings wired into apt.conf.
RUN printf 'Acquire::http::Proxy "http://10.42.53.184:3128";\nAcquire::https::Proxy "http://10.42.53.184:3128";\n' \
    > /etc/apt/apt.conf.d/99-sandbox-proxy

# Marker file so the agent can confirm the sandbox image is freshly-built.
RUN date -u +"kyc-sandbox built %Y-%m-%dT%H:%M:%SZ" > /etc/kyc-sandbox-build

# sleep forever — the agent_loop exec's commands via `docker exec`,
# never via the entrypoint.
CMD ["sleep", "infinity"]
