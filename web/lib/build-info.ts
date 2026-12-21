/** Build metadata inlined at build time by next.config.mjs. */
export const APP_VERSION = process.env.NEXT_PUBLIC_APP_VERSION ?? "0.1.0";
export const BUILD_NUMBER = process.env.NEXT_PUBLIC_BUILD_NUMBER ?? "local";
export const BUILD_COMMIT = process.env.NEXT_PUBLIC_BUILD_COMMIT ?? "dev";
