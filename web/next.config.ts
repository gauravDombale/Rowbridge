import type { NextConfig } from "next";

// An IP address, not "localhost", because the API listens on IPv4 only
const API_ORIGIN = "http://127.0.0.1:8000";

const nextConfig: NextConfig = {
  output: "standalone",
  // The project has its own AGENTS.md in the repository root, so Next.js must not add one here
  agentRules: false,
  experimental: { agentUpgrade: false },
  // Stops Next.js from picking a parent folder that happens to hold a lockfile
  turbopack: { root: import.meta.dirname },
  // In production Caddy sends /api to the API, so this is for development only
  async rewrites() {
    if (process.env.NODE_ENV !== "development") return [];
    return [{ source: "/api/:path*", destination: `${API_ORIGIN}/api/:path*` }];
  },
};

export default nextConfig;
