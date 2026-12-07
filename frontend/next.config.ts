import type { NextConfig } from "next";

// The browser only ever talks to this origin; /api/* is proxied to FastAPI so
// session cookies stay first-party and the API needs no CORS at all.
// Note: with output "standalone" this value is fixed at build time.
const apiUrl = process.env.VERO_API_INTERNAL_URL ?? "http://127.0.0.1:8000";

const securityHeaders = [
  { key: "X-Content-Type-Options", value: "nosniff" },
  { key: "X-Frame-Options", value: "DENY" },
  { key: "Referrer-Policy", value: "no-referrer" },
  { key: "Permissions-Policy", value: "camera=(), microphone=(), geolocation=()" },
  { key: "Cross-Origin-Opener-Policy", value: "same-origin" },
  ...(process.env.VERO_HSTS === "false"
    ? []
    : [{ key: "Strict-Transport-Security", value: "max-age=63072000; includeSubDomains" }]),
];

const nextConfig: NextConfig = {
  output: "standalone",
  poweredByHeader: false,
  experimental: {
    // Next.js buffers request bodies and silently truncates them past this size
    // (default 10 MB), which would corrupt uploads. Keep it just above the API's own
    // upload limit (VERO_UPLOAD_MAX_BYTES, default 25 MB); the API enforces the real cap.
    proxyClientMaxBodySize: Number(process.env.VERO_UPLOAD_MAX_BYTES ?? 25_000_000) + 1_000_000,
  },
  reactStrictMode: true,
  async rewrites() {
    return [{ source: "/api/:path*", destination: `${apiUrl}/api/:path*` }];
  },
  async headers() {
    return [{ source: "/:path*", headers: securityHeaders }];
  },
  turbopack: {
    rules: {
      "*.css": {
        loaders: ["@tailwindcss/turbopack"],
        as: "*.css",
      },
    },
  },
};

export default nextConfig;
