/** @type {import('next').NextConfig} */
const nextConfig = {
  reactStrictMode: true,
  ...(process.env.MINDVISION_RELEASE === "1" ? {
    output: "standalone",
    experimental: { proxyTimeout: 180_000 },
    async rewrites() {
      return [{
        source: "/mindvision-api/:path*",
        destination: "http://api-server:8000/:path*",
      }];
    },
  } : {}),
};

export default nextConfig;
