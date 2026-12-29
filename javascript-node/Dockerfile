# javascript-node/Dockerfile
FROM node:24.24.0-bookworm-slim
WORKDIR /app

ENV NODE_ENV=production \
    HOST=0.0.0.0 \
    PORT=3000

COPY package.json package-lock.json ./
RUN npm ci --omit=dev --offline --ignore-scripts --no-audit --no-fund
COPY server.js ./

USER node
EXPOSE 3000
CMD ["node", "server.js"]
