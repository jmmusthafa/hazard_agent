FROM node:24-slim
ENV NEXT_TELEMETRY_DISABLED=1
WORKDIR /app
COPY package.json package-lock.json ./
RUN npm ci
COPY . .
# Empty means the API is on the same address as the page.
ENV NEXT_PUBLIC_API_URL=
RUN npm run build && npm prune --omit=dev && chown -R node:node .next
USER node
ENV NODE_ENV=production
CMD ["npm", "start"]
