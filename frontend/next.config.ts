import type { NextConfig } from "next";

const useLocalDevelopmentOutput =
  process.env.NODE_ENV === "development" && process.env.VERCEL !== "1";

const nextConfig: NextConfig = {
  ...(useLocalDevelopmentOutput ? { distDir: ".next-genie-dev-v5" } : {}),
  async rewrites() {
    const backendUrl = process.env.BACKEND_API_URL ?? "http://127.0.0.1:8000";
    return [
      {
        source: "/mcp",
        destination: `${backendUrl}/mcp`,
      },
      {
        source: "/api/:path*",
        destination: `${backendUrl}/api/:path*`,
      },
    ];
  },
};

export default nextConfig;