// ADR 0022 decision 11: a static export, served as files by Caddy on the same
// origin as the API, so no Node process runs in production and no CORS is
// needed.
const config = {
  output: "export",
  trailingSlash: true,
  images: { unoptimized: true },
};

export default config;
