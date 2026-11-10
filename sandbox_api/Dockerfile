FROM node:24-alpine
WORKDIR /app
COPY package.json package-lock.json ./
RUN npm ci --omit=dev --ignore-scripts
COPY server.mjs opensandbox.ts types.ts ./
USER node
EXPOSE 8090
CMD ["node", "server.mjs"]
