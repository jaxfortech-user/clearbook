import type { NextConfig } from "next";

const nextConfig: NextConfig = {
  /* config options here */
  cacheComponents: true,
  partialPrefetching: true,
  // Next's CSS pipeline and postcss.config.mjs handle Tailwind and CSS Modules.
  // A catch-all CSS loader turns .module.css files into global styles.
};

export default nextConfig;
