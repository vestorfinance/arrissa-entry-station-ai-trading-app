# EntryStation, in a container.
#
# A plain Python image. Nothing in the app drives a browser any more: the Exness
# login that needed Playwright, Edge and Xvfb was removed, and the Visuals module
# draws images in Python with WeasyPrint. So the image carries no browser, no
# virtual display and no Playwright, which is most of what used to make it large.
#
# Python 3.12, the same version the cloud instance runs.

FROM node:20-slim AS web

WORKDIR /build
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci
COPY frontend/ ./
RUN npm run build


FROM python:3.12-slim-bookworm

# Pango, for the Visuals module's renderer (WeasyPrint draws images without a
# browser), and one plain font as a fallback. The Visuals font itself is built
# into the module.
RUN apt-get update -qq \
 && apt-get install -y --no-install-recommends libpango-1.0-0 libpangoft2-1.0-0 fonts-dejavu-core \
 && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY backend/requirements.txt backend/requirements.txt
RUN pip install --no-cache-dir -r backend/requirements.txt

# What this build IS, stamped from the commit it was built from.
#
# The version used to be a constant somebody had to remember to raise, and twice
# it shipped unraised — so every instance compared the same number against
# itself and correctly concluded there was nothing to do. This cannot be
# forgotten: compose passes the commit in, and `git pull && compose up --build`
# therefore changes it by construction.
#
# Empty when built outside a checkout. build_info treats that as "cannot tell"
# rather than "current", because an instance that cannot prove what it runs
# should not claim to be up to date.
ARG BUILD_SHA=""
ARG BUILD_DATE=""
ARG BUILD_REF=""

COPY backend/   backend/
# The repo already carries backend/build.json, written when the code was
# published — so `git pull` brings a new stamp with the code it describes and
# nothing has to be remembered. These args only OVERRIDE it, for somebody
# building from a working tree that has moved past the last publish.
RUN if [ -n "$BUILD_SHA$BUILD_DATE" ]; then \
      printf '{"sha":"%s","date":"%s","ref":"%s"}\n' \
        "$BUILD_SHA" "$BUILD_DATE" "$BUILD_REF" > backend/build.json; \
    fi; cat backend/build.json 2>/dev/null || echo '(no build stamp)'
COPY templates/ templates/
COPY modules/   modules/
COPY --from=web /build/dist frontend/dist
# /api/licence and /api/disclaimer read these from /app: without them the pages
# showed "No such file or directory: '/app/LICENSE.md'" on every Docker install.
COPY LICENSE.md DISCLAIMER.md ./

# What must OUTLIVE the container: the modules you install. Written at runtime,
# so it lives on the /data volume rather than in the image.
ENV ENTRYSTATION_MODULES_DIR=/data/modules \
    HOME=/app

ENV ENTRYSTATION_EDITION=community

COPY docker/entrypoint.sh /entrypoint.sh
RUN chmod +x /entrypoint.sh

EXPOSE 8000
ENTRYPOINT ["/entrypoint.sh"]
CMD ["uvicorn", "main:app", "--host", "0.0.0.0", "--port", "8000"]
