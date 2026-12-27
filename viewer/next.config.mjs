/** @type {import('next').NextConfig} */
const nextConfig = {
  // A static export: no Node server, no route handlers, no middleware. The
  // Python engine serves these files and the read-only /api JSON beside them.
  output: "export",
  reactStrictMode: true,
  poweredByHeader: false,
  images: { unoptimized: true },
  // `app/app/page.tsx` becomes `app/index.html`, the shell the engine serves
  // for every extensionless /app/... route.
  trailingSlash: true,
};

export default nextConfig;
