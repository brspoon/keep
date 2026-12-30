# Vendor-fixed runtime packages; every native candidate must pass zero-finding gates.
FROM alpine:3.24@sha256:294b683cb724975bec92580e1e685676bd4b50bda910ddb8c51d4cabeaec77e6 AS package-manager

FROM dhi.io/python:3.14-alpine3.24-dev@sha256:b718c87cdd7bb7dc88d6bbe347f81123b9cf6f2dac6eec6d4828c2cd8262582d AS runtime-inputs
USER 0
WORKDIR /app
ENV KEEP_EXPAT_BUILD_IMAGE=dhi.io/python:3.14-alpine3.24-dev@sha256:b718c87cdd7bb7dc88d6bbe347f81123b9cf6f2dac6eec6d4828c2cd8262582d
ENV KEEP_SQLITE_BUILD_IMAGE=dhi.io/python:3.14-alpine3.24-dev@sha256:b718c87cdd7bb7dc88d6bbe347f81123b9cf6f2dac6eec6d4828c2cd8262582d
COPY scripts/alpine_expat_sources.py scripts/alpine_zlib_sources.py scripts/alpine_sqlite_sources.py scripts/alpine_musl_sources.py scripts/dhi_python_packages.py scripts/dhi_certificate_packages.py scripts/certificate_trust_checks.py scripts/hashlib_security_checks.py scripts/bootstrap_build_pip.py scripts/install_runtime_packages.py scripts/patch_python_runtime.py scripts/python_security_patches.json scripts/build_patched_expat.py scripts/expat_security_patches.json scripts/fortify_header_sources.py scripts/dhi_cpp_packages.py scripts/expat_build_tools.py /opt/runtime-build-tools/
COPY scripts/build_patched_expat.py scripts/expat_security_patches.json scripts/alpine_expat_sources.py scripts/fortify_header_sources.py scripts/dhi_cpp_packages.py scripts/expat_build_tools.py scripts/dhi_python_packages.py /opt/scripts/
COPY docs/expat-build.json /opt/docs/expat-build.json
COPY scripts/build_patched_sqlite.py scripts/sqlite_security_patches.json /opt/runtime-build-tools/
COPY scripts/build_patched_sqlite.py scripts/sqlite_security_patches.json /opt/scripts/
COPY docs/sqlite-build.json /opt/docs/sqlite-build.json
COPY docs/os-package-sources.json /opt/docs/os-package-sources.json
COPY scripts/http_framing_sources.json /opt/runtime-build-tools/
RUN ["python", "-B", "/opt/runtime-build-tools/install_runtime_packages.py", "--prepare"]
RUN --mount=from=package-manager,source=/sbin/apk,target=/sbin/apk \
    --mount=from=package-manager,source=/usr/lib/libapk.so.3.0.0,target=/usr/lib/libapk.so.3.0.0 \
    ["python", "-B", "/opt/runtime-build-tools/install_runtime_packages.py", "--install-build-musl"]
RUN --mount=from=package-manager,source=/sbin/apk,target=/sbin/apk \
    --mount=from=package-manager,source=/usr/lib/libapk.so.3.0.0,target=/usr/lib/libapk.so.3.0.0 \
    ["python", "-B", "/opt/runtime-build-tools/install_runtime_packages.py", "--install-certificates"]
RUN --mount=from=package-manager,source=/sbin/apk,target=/sbin/apk \
    --mount=from=package-manager,source=/usr/lib/libapk.so.3.0.0,target=/usr/lib/libapk.so.3.0.0 \
    ["python", "-B", "/opt/runtime-build-tools/install_runtime_packages.py", "--install-build-sqlite"]
RUN ["python", "-B", "/opt/scripts/dhi_cpp_packages.py", "--prepare", "--output", "/opt/build-cpp"]
RUN --mount=from=package-manager,source=/sbin/apk,target=/sbin/apk \
    --mount=from=package-manager,source=/usr/lib/libapk.so.3.0.0,target=/usr/lib/libapk.so.3.0.0 \
    ["python", "-B", "/opt/scripts/dhi_cpp_packages.py", "--install", "--output", "/opt/build-cpp"]
RUN ["python", "-B", "/opt/scripts/expat_build_tools.py", "--prepare", "--output", "/opt/expat-build-tools"]
RUN --mount=from=package-manager,source=/sbin/apk,target=/sbin/apk \
    --mount=from=package-manager,source=/usr/lib/libapk.so.3.0.0,target=/usr/lib/libapk.so.3.0.0 \
    ["python", "-B", "/opt/scripts/expat_build_tools.py", "--install", "--output", "/opt/expat-build-tools"]

# Preparatory output cannot pass the final library-hash gate or publish an image.
FROM runtime-inputs AS expat-preparation
RUN ["python", "-B", "/opt/scripts/build_patched_expat.py", "--preparation", "--output", "/opt/expat-preparation"]

# Source-review outputs have no authority to qualify a final runtime.
FROM runtime-inputs AS sqlite-preparation
RUN ["python", "-B", "/opt/scripts/build_patched_sqlite.py", "--preparation", "--output", "/opt/sqlite-preparation"]

FROM runtime-inputs AS openssl-build-inputs
ENV KEEP_OPENSSL_BUILD_IMAGE=dhi.io/python:3.14-alpine3.24-dev@sha256:b718c87cdd7bb7dc88d6bbe347f81123b9cf6f2dac6eec6d4828c2cd8262582d
COPY scripts/build_patched_openssl.py scripts/openssl_build_tools.py scripts/openssl_security_patches.json /opt/scripts/
COPY docs/openssl-build.json docs/openssl-build-tools.json /opt/docs/
RUN ["python", "-B", "/opt/scripts/openssl_build_tools.py", "--prepare"]
RUN --mount=from=package-manager,source=/sbin/apk,target=/sbin/apk \
    --mount=from=package-manager,source=/usr/lib/libapk.so.3.0.0,target=/usr/lib/libapk.so.3.0.0 \
    ["python", "-B", "/opt/scripts/openssl_build_tools.py", "--install"]

COPY scripts/dhi_openssl_packages.py /opt/runtime-build-tools/
RUN ["python", "-B", "-c", "import os, platform, sys; sys.path.insert(0, '/opt/runtime-build-tools'); from dhi_openssl_packages import prepare_packages; prepare_packages({'x86_64': 'amd64', 'aarch64': 'arm64'}[platform.machine()], '/opt/runtime-packages/openssl-vendor')"]

# OpenSSL package baseline for the ABI and file comparisons in both native builds.
FROM dhi.io/python:3.14-alpine3.24@sha256:b945ad65f9dcea58d20d119a7a7d650517cb9d27ad26031ac5a6d3ceeaa972f7 AS openssl-vendor
USER 0
RUN --mount=from=package-manager,source=/sbin/apk,target=/sbin/apk \
    --mount=from=package-manager,source=/usr/lib/libapk.so.3.0.0,target=/usr/lib/libapk.so.3.0.0 \
    --mount=from=openssl-build-inputs,source=/opt/runtime-packages/openssl-vendor,target=/opt/vendor \
    ["python", "-B", "-c", "import pathlib, subprocess; subprocess.run(['/sbin/apk', 'add', '--no-network', '--repositories-file', '/dev/null', '--keys-dir', '/opt/vendor/keys', '--no-cache', '--upgrade', *sorted(pathlib.Path('/opt/vendor').glob('*.apk'))], check=True)"]

FROM openssl-build-inputs AS openssl-preparation
RUN --mount=from=openssl-vendor,source=/usr,target=/opt/openssl-vendor-usr \
    ["python", "-B", "/opt/scripts/build_patched_openssl.py", "--preparation", "--output", "/opt/openssl-preparation"]

FROM openssl-build-inputs AS dependencies
ARG KEEP_VENDOR_OPENSSL=1
RUN --mount=from=openssl-vendor,source=/usr,target=/opt/openssl-vendor-usr \
    ["python", "-B", "-c", "import os, subprocess; os.environ['KEEP_VENDOR_OPENSSL'] != '1' and subprocess.run(['python', '-B', '/opt/scripts/build_patched_openssl.py', '--output', '/opt/runtime-packages/openssl-patched'], check=True)"]
RUN ["python", "-B", "/opt/scripts/build_patched_expat.py", "--output", "/opt/runtime-packages/expat-patched"]
RUN ["python", "-B", "/opt/scripts/build_patched_sqlite.py", "--output", "/opt/runtime-packages/sqlite-patched"]
# Keep the original cp314 compiler environment with matching updated libc headers;
# final native gates verify its wheels, including CFFI and Argon2.
COPY requirements.txt .
COPY scripts/patch_python_runtime.py scripts/patch_urllib3_runtime.py scripts/urllib3_security_patches.json /opt/runtime-build-tools/
RUN python -m venv --without-pip /venv \
    && python -B /opt/runtime-build-tools/bootstrap_build_pip.py --python /venv/bin/python \
    && /venv/bin/python -m pip install --no-cache-dir -r requirements.txt \
    && /venv/bin/python -m pip check \
    && /venv/bin/python -B /opt/runtime-build-tools/patch_urllib3_runtime.py \
    && /venv/bin/python -m pip uninstall --yes pip \
    && python -c "from pathlib import Path; [p.unlink() for p in Path('/venv').rglob('*.pyc')]" \
    && mkdir -p /app/data && chmod 700 /app/data && chown 10001:10001 /app/data

# Rebuild only the native socket extension; the interpreter remains vendor-signed.
FROM dependencies AS socket-build-inputs
COPY scripts/build_patched_socket.py scripts/python_socket_patches.json scripts/socket_security_checks.py /opt/runtime-build-tools/
COPY docs/python-socket-build.json /opt/docs/python-socket-build.json
RUN --mount=from=package-manager,source=/sbin/apk,target=/sbin/apk \
    --mount=from=package-manager,source=/usr/lib/libapk.so.3.0.0,target=/usr/lib/libapk.so.3.0.0 \
    ["python", "-B", "/opt/runtime-build-tools/install_runtime_packages.py", "--install-build-python"]

# Preparatory artifacts never qualify a runtime.
# Only the compiler needs the matching decimal headers and linker inputs.
RUN ["python", "-B", "/opt/runtime-build-tools/build_patched_socket.py", "--prepare-mpdecimal", "--output", "/opt/socket-mpdecimal"]
RUN --network=none --mount=from=package-manager,source=/sbin/apk,target=/sbin/apk \
    --mount=from=package-manager,source=/usr/lib/libapk.so.3.0.0,target=/usr/lib/libapk.so.3.0.0 \
    /sbin/apk add --no-network --repositories-file /dev/null --keys-dir /opt/runtime-packages/keys \
      --no-cache --no-scripts /opt/socket-mpdecimal/mpdecimal-dev-*.apk

FROM socket-build-inputs AS socket-preparation
RUN ["/usr/bin/python3.14", "-B", "/opt/runtime-build-tools/build_patched_socket.py", "--preparation", "--output", "/opt/socket-preparation"]

FROM socket-build-inputs AS socket-builder
RUN ["/usr/bin/python3.14", "-B", "/opt/runtime-build-tools/build_patched_socket.py", "--build", "--output", "/opt/runtime-packages/socket-patched"]

FROM dhi.io/python:3.14-alpine3.24@sha256:b945ad65f9dcea58d20d119a7a7d650517cb9d27ad26031ac5a6d3ceeaa972f7 AS runtime
ARG KEEP_VENDOR_OPENSSL=1
USER 0
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PATH="/venv/bin:$PATH"
WORKDIR /app
# Installation tools and packages are read-only inputs, absent from final layers.
# Install and remove new ensurepip/cache bytes before the layer is captured.
RUN --mount=from=package-manager,source=/sbin/apk,target=/sbin/apk \
    --mount=from=package-manager,source=/usr/lib/libapk.so.3.0.0,target=/usr/lib/libapk.so.3.0.0 \
    --mount=from=socket-builder,source=/opt/runtime-packages,target=/opt/runtime-packages \
    --mount=from=socket-builder,source=/opt/runtime-build-tools,target=/opt/runtime-build-tools \
    --mount=from=socket-builder,source=/opt/scripts,target=/opt/scripts \
    --mount=from=socket-builder,source=/opt/docs,target=/opt/docs \
    ["python", "-B", "/opt/runtime-build-tools/install_runtime_packages.py", "--install"]
RUN --mount=from=dependencies,source=/opt/runtime-packages,target=/opt/runtime-packages \
    --mount=from=dependencies,source=/opt/docs,target=/opt/docs \
    ["python", "-B", "-c", "import os, shutil; os.environ['KEEP_VENDOR_OPENSSL'] != '1' and (shutil.copyfile('/opt/runtime-packages/openssl-patched/OPENSSL_SECURITY.json', '/app/OPENSSL_SECURITY.json'), shutil.copyfile('/opt/docs/openssl-build.json', '/app/OPENSSL_BUILD.json'))"]
COPY --from=socket-builder /opt/runtime-packages/socket-patched/SOCKET_SECURITY.json /app/SOCKET_SECURITY.json
COPY --from=socket-builder /opt/runtime-packages/socket-patched/PYTHON_SOCKET_BUILD.json /app/PYTHON_SOCKET_BUILD.json
COPY --from=socket-builder /opt/runtime-packages/socket-patched/pyconfig.h /app/PYTHON_SOCKET_PYCONFIG.h
COPY --from=dependencies /opt/runtime-packages/expat/EXPAT_SECURITY.json /app/EXPAT_SECURITY.json
COPY --from=dependencies /opt/runtime-packages/expat-patched/EXPAT_PATCHED_SECURITY.json /app/EXPAT_PATCHED_SECURITY.json
COPY docs/expat-build.json /app/EXPAT_BUILD.json
COPY --from=dependencies /opt/runtime-packages/sqlite-patched/SQLITE_PATCHED_SECURITY.json /app/SQLITE_PATCHED_SECURITY.json
COPY docs/sqlite-build.json /app/SQLITE_BUILD.json
COPY --from=dependencies /opt/runtime-packages/zlib/ZLIB_SECURITY.json /app/ZLIB_SECURITY.json
COPY --from=dependencies /opt/runtime-packages/sqlite/SQLITE_SECURITY.json /app/SQLITE_SECURITY.json
COPY --from=dependencies /opt/runtime-packages/python/PYTHON_SECURITY.json /app/PYTHON_SECURITY.json
COPY --from=dependencies /opt/runtime-packages/certificates/CA_CERTIFICATES_SECURITY.json /app/CA_CERTIFICATES_SECURITY.json
COPY --from=dependencies /opt/runtime-packages/musl/MUSL_SECURITY.json /app/MUSL_SECURITY.json
COPY --from=dependencies /venv /venv
COPY --from=dependencies --chown=10001:10001 /app/data /app/data
RUN ["python", "-c", "import os; os.chmod('/app/data', 0o700)"]
COPY app.py healthcheck.py api_v1.py email_templates.py artwork_cache.py background_jobs.py release_updates.py notifications.py notification_settings.py notifications_app.py notifications_routes.py pushover.py discord_webhook.py outgoing_webhook.py gotify.py telegram_bot.py ntfy.py connection_settings.py connection_monitor.py deployment_transport.py media_services.py service_discovery.py onboarding.py seerr.py title_details.py leaving_forecast.py plex_watch_history.py portable_backup.py helper_retirement.py plex_library_access.py plex_user_defaults.py plex_defaults_email.py VERSION ./
COPY static ./static
COPY templates ./templates
COPY LICENSE ./LICENSE
COPY THIRD_PARTY.md ./THIRD_PARTY.md
COPY docs/PYTHON_LICENSE.txt /app/PYTHON_LICENSE.txt
COPY docs/licenses /app/licenses
USER 10001:10001
EXPOSE 5000
HEALTHCHECK --interval=30s --timeout=5s --start-period=60s --retries=3 CMD ["python", "/app/healthcheck.py"]
ENTRYPOINT []
CMD ["gunicorn", "--no-control-socket", "--bind", "0.0.0.0:5000", "--workers", "1", "--threads", "4", "--timeout", "60", "app:app"]
