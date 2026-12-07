# Vero web

Next.js (App Router) + TypeScript + Tailwind. All `/api/*` requests are rewritten
to the FastAPI backend, so the browser only ever talks to one origin.

```bash
npm ci --ignore-scripts
npm run dev                  # http://localhost:3000 (backend must run on :8000)
npm run lint && npm run build
npx playwright test          # E2E: starts the backend (fake model) + `next start`
```

`VERO_API_INTERNAL_URL` sets the backend URL (default `http://127.0.0.1:8000`);
with `output: "standalone"` it is fixed at build time.
