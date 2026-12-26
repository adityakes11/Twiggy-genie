import { defineConfig, globalIgnores } from "eslint/config";
import nextVitals from "eslint-config-next/core-web-vitals";
import nextTs from "eslint-config-next/typescript";

const eslintConfig = defineConfig([
  ...nextVitals,
  ...nextTs,
  // Override default ignores of eslint-config-next.
  globalIgnores([
    // Default ignores of eslint-config-next:
    ".next/**",
    ".next-local/**",
    ".next-runtime/**",
    ".next-genie/**",
    ".next-genie-dev/**",
    ".next-genie-dev-v2/**",
    ".next-genie-dev-v3/**",
    ".next-genie-dev-v4/**",
    ".next-genie-dev-v5/**",
    ".next-genie-prod/**",
    ".next-genie-prod-v2/**",
    "out/**",
    "build/**",
    "next-env.d.ts",
  ]),
]);

export default eslintConfig;
