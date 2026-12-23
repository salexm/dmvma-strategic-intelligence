# The dashboard as static files. MODE is "demo" or "internal"; each gets its own build and server
# settings, so neither image contains the other one's addresses.
FROM node:24-alpine AS build
ARG MODE
ARG WEB_API_URL
WORKDIR /web
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY frontend/ ./
RUN case "$MODE" in demo|internal) ;; *) echo "MODE must be demo or internal"; exit 1 ;; esac \
  && if [ -n "$WEB_API_URL" ]; then export WEB_API_URL; else unset WEB_API_URL; fi \
  && npx tsc --noEmit && npx vite build --mode "$MODE" && mv "dist/$MODE" /site

FROM nginxinc/nginx-unprivileged:1.29-alpine
ARG MODE
COPY docker/nginx/${MODE}.conf /etc/nginx/nginx.conf
COPY docker/nginx/site.inc docker/nginx/headers.inc /etc/nginx/
COPY --from=build /site /usr/share/nginx/html
HEALTHCHECK --interval=10s --timeout=5s --retries=6 CMD wget -q -O /dev/null http://127.0.0.1:5170/ || exit 1
