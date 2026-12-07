# syntax=docker/dockerfile:1
FROM node:24-slim AS deps
WORKDIR /app
COPY package.json package-lock.json ./
# Exact versions from the lockfile; no dependency install scripts run.
RUN npm ci --ignore-scripts --no-audit --no-fund

FROM node:24-slim AS build
WORKDIR /app
ENV NEXT_TELEMETRY_DISABLED=1
# Rewrites are fixed at build time in standalone output: point /api at the api service.
ARG VERO_API_INTERNAL_URL=http://api:8000
ENV VERO_API_INTERNAL_URL=$VERO_API_INTERNAL_URL
# The proxy buffers uploads up to this size (fixed at build time); match the API limit.
ARG VERO_UPLOAD_MAX_BYTES=25000000
ENV VERO_UPLOAD_MAX_BYTES=$VERO_UPLOAD_MAX_BYTES
COPY --from=deps /app/node_modules ./node_modules
COPY . .
RUN npm run build

FROM node:24-slim
WORKDIR /app
ENV NODE_ENV=production NEXT_TELEMETRY_DISABLED=1 HOSTNAME=0.0.0.0 PORT=3000
COPY --from=build /app/.next/standalone ./
COPY --from=build /app/.next/static ./.next/static
COPY --from=build /app/public ./public
USER node
EXPOSE 3000
HEALTHCHECK --interval=15s --timeout=5s --start-period=20s --retries=3 \
  CMD ["node", "-e", "fetch('http://127.0.0.1:3000/').then(r=>process.exit(r.ok?0:1)).catch(()=>process.exit(1))"]
CMD ["node", "server.js"]
