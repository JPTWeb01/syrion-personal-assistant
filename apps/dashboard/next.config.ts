import type { NextConfig } from "next";

const nextConfig: NextConfig = {
  // Static export: the dashboard is served by the local runtime and, later, as plain files on
  // Hostinger, which has no Node runtime (docs/ARCHITECTURE.md §4.2).
  output: "export",
  trailingSlash: true,
  poweredByHeader: false,
  reactStrictMode: true,
  images: { unoptimized: true },
  transpilePackages: ["@syrion/contracts"],
};

export default nextConfig;
