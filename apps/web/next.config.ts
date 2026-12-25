import type { NextConfig } from "next";

import { PROXY_LIMIT_MB } from "./src/lib/limits";

const apiUrl = process.env.API_INTERNAL_URL ?? "http://127.0.0.1:8000";

const isDevelopment = process.env.NODE_ENV === "development";

/**
 * Pages are prerendered, so scripts cannot carry a per-request nonce and inline scripts have to be
 * allowed. The policy still stops foreign scripts, framing, and sending data to other origins.
 */
const contentSecurityPolicy = [
  "default-src 'self'",
  `script-src 'self' 'unsafe-inline'${isDevelopment ? " 'unsafe-eval'" : ""}`,
  "style-src 'self' 'unsafe-inline'",
  "img-src 'self' data: blob:",
  "object-src 'none'",
  "base-uri 'self'",
  "form-action 'self'",
  "frame-ancestors 'none'",
].join("; ");

const nextConfig: NextConfig = {
  // Set by the Dockerfile. `next start` does not support standalone output.
  output: process.env.NEXT_OUTPUT === "standalone" ? "standalone" : undefined,
  // Compression would buffer the run event stream. Compress at the edge proxy instead.
  compress: false,
  poweredByHeader: false,
  // Document uploads may be larger than the default of 10 MB.
  experimental: { proxyClientMaxBodySize: `${PROXY_LIMIT_MB}mb` },
  turbopack: {
    rules: {
      "*.css": { loaders: ["@tailwindcss/turbopack"], as: "*.css" },
    },
  },
  // The browser only talks to this origin, so session cookies stay first-party.
  async rewrites() {
    return [{ source: "/api/v1/:path*", destination: `${apiUrl}/api/v1/:path*` }];
  },
  async headers() {
    return [
      {
        source: "/:path*",
        headers: [
          { key: "Content-Security-Policy", value: contentSecurityPolicy },
          { key: "X-Content-Type-Options", value: "nosniff" },
          { key: "X-Frame-Options", value: "DENY" },
          { key: "Referrer-Policy", value: "strict-origin-when-cross-origin" },
          { key: "Permissions-Policy", value: "camera=(), microphone=(), geolocation=()" },
        ],
      },
    ];
  },
};

export default nextConfig;
