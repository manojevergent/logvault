import { execSync } from "node:child_process";
import { readFileSync } from "node:fs";
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";

const root = dirname(fileURLToPath(import.meta.url));
const pkg = JSON.parse(readFileSync(resolve(root, "package.json"), "utf8"));

function git(args) {
  try {
    return execSync(`git ${args}`, {
      cwd: root,
      stdio: ["ignore", "pipe", "ignore"],
    })
      .toString()
      .trim();
  } catch {
    return "";
  }
}

// Explicit build env wins (the install script / deploy passes the release
// checkout's values because a synced web tree has no .git). Otherwise derive
// from the local checkout so development builds show the real commit too.
const buildNumber =
  process.env.NEXT_PUBLIC_BUILD_NUMBER || git("rev-list --count HEAD") || "local";
const buildCommit =
  process.env.NEXT_PUBLIC_BUILD_COMMIT || git("rev-parse --short HEAD") || "dev";

/** @type {import('next').NextConfig} */
const nextConfig = {
  reactStrictMode: true,
  // Enables `next build` to produce a lean standalone server for production images.
  output: "standalone",
  env: {
    NEXT_PUBLIC_APP_VERSION: pkg.version,
    NEXT_PUBLIC_BUILD_NUMBER: buildNumber,
    NEXT_PUBLIC_BUILD_COMMIT: buildCommit,
  },
};

export default nextConfig;
