FROM node:22-alpine AS build
WORKDIR /app
COPY apps/web-admin/package.json apps/web-admin/package-lock.json ./
RUN --mount=type=cache,target=/root/.npm npm ci
COPY apps/web-admin ./
ENV NEXT_TELEMETRY_DISABLED=1 \
    MINDVISION_RELEASE=1 \
    NEXT_PUBLIC_API_BASE_URL=/mindvision-api \
    NEXT_PUBLIC_ENABLE_ANNOTATIONS=false \
    NEXT_PUBLIC_USE_MOCK=false \
    API_INTERNAL_URL=http://api-server:8000
RUN npm run build

FROM node:22-alpine
WORKDIR /app
ENV NODE_ENV=production \
    NEXT_TELEMETRY_DISABLED=1 \
    HOSTNAME=0.0.0.0 \
    PORT=3000 \
    API_INTERNAL_URL=http://api-server:8000
COPY --from=build --chown=node:node /app/.next/standalone ./
COPY --from=build --chown=node:node /app/.next/static ./.next/static
COPY --from=build --chown=node:node /app/public ./public
USER node
CMD ["node", "server.js"]
