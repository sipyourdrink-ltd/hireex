import type { NextConfig } from "next";
import createNextIntlPlugin from "next-intl/plugin";

// MT-18: next-intl plugin reads `web/src/i18n/request.ts` (default
// path) and wires `getRequestConfig` into the App Router so server
// components can call `getTranslations()` without manual locale piping.
const withNextIntl = createNextIntlPlugin("./src/i18n/request.ts");

const nextConfig: NextConfig = {
  reactStrictMode: true,
};

export default withNextIntl(nextConfig);
