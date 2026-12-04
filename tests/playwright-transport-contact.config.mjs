import base from "./playwright-internal-transport.config.mjs";

export default {
  ...base,
  testMatch: "contact.spec.mjs",
  outputDir: "../.map-cache/playwright-transport-contact",
  webServer: {
    ...base.webServer,
    command: '"../.venv/bin/python" internal_transport_server.py --contact',
  },
};
