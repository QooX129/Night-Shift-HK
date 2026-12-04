import base from "./playwright-transport-contact.config.mjs";

process.env.INTERNAL_CURVE = "1";
export default {
  ...base,
  outputDir: "../.map-cache/playwright-transport-curve-contact",
  webServer: {
    ...base.webServer,
    command: '"../.venv/bin/python" internal_transport_server.py --curve --contact',
  },
};
