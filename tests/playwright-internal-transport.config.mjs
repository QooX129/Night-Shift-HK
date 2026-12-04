import base from "../playwright.config.mjs";

export default {
  ...base,
  testDir: "./internal-transport-browser",
  testMatch: "internal-transport.spec.mjs",
  outputDir: "../.map-cache/playwright-internal-transport",
  workers: 1,
  use: { ...base.use, baseURL: "http://127.0.0.1:8766", trace: "off" },
  webServer: {
    command: '"../.venv/bin/python" internal_transport_server.py',
    url: "http://127.0.0.1:8766/api/health",
    reuseExistingServer: false,
    timeout: 60000,
  },
};
