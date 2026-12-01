# Fleet Insight dashboard: static HTML/JS served by nginx, which also proxies /api to the server.
FROM nginx:1.27-alpine

ENV API_UPSTREAM=http://api:8080 \
    NGINX_RESOLVER=127.0.0.11 \
    DASHBOARD_API_BASE=/api/v1 \
    DASHBOARD_TITLE="Fleet Insight" \
    READ_API_KEY=""

COPY nginx/default.conf.template /etc/nginx/templates/default.conf.template
COPY nginx/40-dashboard-config.sh /docker-entrypoint.d/40-dashboard-config.sh
COPY html/ /usr/share/nginx/html/

RUN chmod +x /docker-entrypoint.d/40-dashboard-config.sh \
 && chown -R nginx:nginx /usr/share/nginx/html

EXPOSE 80
HEALTHCHECK --interval=30s --timeout=3s CMD wget -qO- http://127.0.0.1/ >/dev/null || exit 1
