import base from "../playwright.config.mjs";

export default {
  ...base,
  testDir: ".",
  testMatch: "transport-baseline.spec.mjs",
  timeout: 180000,
  workers: 1,
  outputDir: "../.map-cache/playwright-transport-baseline",
  projects: [{
    name: "reference-desktop",
    use: {
      ...base.use,
      viewport: { width: 1397, height: 718 },
      deviceScaleFactor: 1,
    },
  }],
  webServer: {
    ...base.webServer,
    command: 'cd .. && "./.venv/bin/python" -m uvicorn app:app --host 127.0.0.1 --port 8765',
  },
};
