# Stage 1: Build the conda environment
FROM condaforge/miniforge3:26.9.4-2@sha256:dfb274710eee2bb062c87b15c10fde6ea91f71b763796b5de489df87b08cf678 AS builder

WORKDIR /build
ENV PIP_ROOT_USER_ACTION=ignore

COPY environment-prod.yml requirements.txt ./
RUN conda install -y mamba && \
    mamba env create -f environment-prod.yml && \
    mamba clean --all --force-pkgs-dirs -y && \
    # ---- Aggressively strip the conda env for production ----
    # 1. Google API discovery cache (93 MB of JSON, fetched at runtime anyway)
    rm -rf /opt/conda/envs/moirai/lib/python3.*/site-packages/googleapiclient/discovery_cache/documents && \
    # 2. pip and setuptools (not needed at runtime)
    rm -rf /opt/conda/envs/moirai/lib/python3.*/site-packages/pip \
           /opt/conda/envs/moirai/lib/python3.*/site-packages/setuptools \
           /opt/conda/envs/moirai/lib/python3.*/site-packages/pkg_resources \
           /opt/conda/envs/moirai/lib/python3.*/ensurepip && \
    # 3. Tkinter / tcl / tk (not needed for a web server)
    rm -rf /opt/conda/envs/moirai/lib/libtcl* \
           /opt/conda/envs/moirai/lib/libtk* \
           /opt/conda/envs/moirai/lib/tcl8* \
           /opt/conda/envs/moirai/lib/tk8* \
           /opt/conda/envs/moirai/lib/python3.*/tkinter \
           /opt/conda/envs/moirai/lib/python3.*/lib-tk && \
    # 4. C headers and static libraries (only needed for compiling)
    rm -rf /opt/conda/envs/moirai/include \
           /opt/conda/envs/moirai/lib/*.a && \
    # 5. Share directory (man pages, docs, terminfo, etc.)
    rm -rf /opt/conda/envs/moirai/share/man \
           /opt/conda/envs/moirai/share/doc \
           /opt/conda/envs/moirai/share/terminfo \
           /opt/conda/envs/moirai/share/gtk-doc && \
    # 6. Python bytecache, test suites, dist-info overhead
    find /opt/conda/envs/moirai -name '*.pyc' -delete && \
    find /opt/conda/envs/moirai -name '__pycache__' -type d -exec rm -rf {} + 2>/dev/null; \
    find /opt/conda/envs/moirai -name 'tests' -type d -exec rm -rf {} + 2>/dev/null; \
    find /opt/conda/envs/moirai -name 'test' -type d -exec rm -rf {} + 2>/dev/null; \
    # 7. Strip debug symbols from shared libraries
    find /opt/conda/envs/moirai -name '*.so*' -exec strip --strip-unneeded {} + 2>/dev/null; \
    true

# Stage 2: Slim runtime image
FROM debian:bookworm-slim@sha256:99c0b25c46d0214d5a2091092e7908907dcaecd6a962cde0ac700acee222b6f3 AS final-stage

# Install only curl (health probes) and CA certs (HTTPS).
# libffi, libssl, libgomp are already inside the conda env.
RUN apt-get update && \
    apt-get install -y --no-install-recommends \
        curl \
        ca-certificates && \
    rm -rf /var/lib/apt/lists/* && \
    useradd -ms /bin/bash appuser && \
    mkdir -p /app/feeds /app/ui/dist /run/gunicorn /data/models && \
    chown -R appuser:appuser /app/feeds /app/ui/dist /run/gunicorn /data/models

# Copy the conda environment from builder (cached unless environment-prod.yml or requirements.txt changes)
COPY --from=builder /opt/conda/envs/moirai /opt/conda/envs/moirai

# Set the PATH to include the conda environment's bin directory
ENV PATH="/opt/conda/envs/moirai/bin:$PATH"

WORKDIR /app
# Make the app root importable for `python -m scripts.<name>` and any script
# run by path (sys.path[0] would otherwise be its own directory, not /app).
ENV PYTHONPATH=/app

# Copy application code (this layer changes on every code commit)
COPY . .

# Build arguments placed late so they don't bust earlier layer caches
ARG APP_VERSION=dev
ARG BUILD_NUMBER=unknown

# Create build info file with version and build number
RUN mkdir -p /etc/moirai && \
    printf "APP_VERSION=%s\nBUILD_NUMBER=%s\n" "${APP_VERSION}" "${BUILD_NUMBER}" > /etc/moirai/build-info

# Final permission lockdown
RUN chown -R root:appuser /app && \
    chmod -R 550 /app && \
    chmod -R 700 /app/feeds && \
    chmod -R 770 /app/ui/dist && \
    chmod +x /app/create_dbs.sh && \
    # /tmp must stay world-writable with the sticky bit for the non-root user;
    # the base image ships it that way, so assert it instead of re-granting it.
    test "$(stat -c %a /tmp)" = "1777" && \
    chmod 644 /etc/moirai/build-info

USER appuser

# Expose port 8088 for the Flask app
EXPOSE 8088

# Run the application using Gunicorn directly (no conda run wrapper needed)
CMD ["gunicorn", "--config", "gunicorn.conf.py", "main:app"]
