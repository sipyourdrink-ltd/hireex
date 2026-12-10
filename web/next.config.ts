import path from "node:path";
import type { NextConfig } from "next";

const nextConfig: NextConfig = {
  output: process.env.NEXT_OUTPUT === "export" ? "export" : undefined,
  turbopack: {
    root: path.resolve(__dirname, "../../.."),
  },
  experimental: {
    globalNotFound: true,
  },
  images: {
    unoptimized: true,
  },
  async rewrites() {
    const origin = process.env.HIREEX_API_ORIGIN ?? "http://127.0.0.1:8081";
    return [
      {
        source: "/api/:path*",
        destination: `${origin}/api/:path*`,
      },
    ];
  },
};

export default nextConfig;
