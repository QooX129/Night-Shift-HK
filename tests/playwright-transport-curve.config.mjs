import base from "./playwright-internal-transport.config.mjs";

process.env.INTERNAL_CURVE = "1";
const scenario = process.env.INTERNAL_VAN_BEND === "1" ? "--van-bend" : "--curve";
export default {
  ...base,
  outputDir: "../.map-cache/playwright-transport-curve",
  webServer: {
    ...base.webServer,
    command: `"../.venv/bin/python" internal_transport_server.py ${scenario}`,
  },
};
