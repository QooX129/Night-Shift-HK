import base from "./playwright-internal-transport.config.mjs";

export default {
  ...base,
  testMatch: "population-full.spec.mjs",
  outputDir: "../.map-cache/playwright-transport-full",
  projects: [{
    name: "reference-desktop",
    use: { ...base.use, viewport: { width: 1397, height: 718 }, deviceScaleFactor: 1 },
  }],
  webServer: {
    ...base.webServer,
    command: '"../.venv/bin/python" internal_transport_server.py --population-full',
  },
};
