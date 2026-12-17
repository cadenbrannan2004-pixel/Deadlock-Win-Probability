import { defineConfig } from "vite";

export default defineConfig({
  build: {
    rolldownOptions: {
      onwarn(warning, warn) {
        // This app is entirely client-side. Base UI's React Server Component directives are redundant.
        if (
          warning.code === "MODULE_LEVEL_DIRECTIVE" &&
          warning.message.includes("use client") &&
          warning.message.includes("@base-ui/")
        )
          return;
        warn(warning);
      },
    },
  },
});
