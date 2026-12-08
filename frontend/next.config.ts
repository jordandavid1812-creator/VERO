import type { NextConfig } from "next";

// The browser only ever talks to this origin; /api/* is proxied to FastAPI so
// session cookies stay first-party and the API needs no CORS at all.
// Note: with output "standalone" this value is fixed at build time.
const apiUrl = process.env.VERO_API_INTERNAL_URL ?? "http://127.0.0.1:8000";

const securityHeaders = [
  { key: "X-Content-Type-Options", value: "nosniff" },
  { key: "X-Frame-Options", value: "DENY" },
  { key: "Referrer-Policy", value: "no-referrer" },
  // The microphone is for voice mode, on this origin only (never frames), opened only when
  // the user presses the mic button.
  { key: "Permissions-Policy", value: "camera=(), microphone=(self), geolocation=()" },
  { key: "Cross-Origin-Opener-Policy", value: "same-origin" },
  ...(process.env.VERO_HSTS === "false"
    ? []
    : [{ key: "Strict-Transport-Security", value: "max-age=63072000; includeSubDomains" }]),
];

const nextConfig: NextConfig = {
  output: "standalone",
  poweredByHeader: false,
  reactStrictMode: true,
  async rewrites() {
    return [{ source: "/api/:path*", destination: `${apiUrl}/api/:path*` }];
  },
  async headers() {
    // The artifact frame is the one page meant to be framed (by Vero itself): the API sets
    // its sandbox CSP and SAMEORIGIN; adding DENY here would block it.
    return [{ source: "/:path((?!api/artifact-frame$).*)", headers: securityHeaders }];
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
