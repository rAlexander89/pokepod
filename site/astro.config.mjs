import { defineConfig } from "astro/config";

// Static pages only: the Worker in worker/ serves them beside the telemetry endpoint.
export default defineConfig({ site: "https://pokepod.ai", build: { inlineStylesheets: "always" } });
