import base from "./playwright-internal-transport.config.mjs";

const continuation = process.env.INTERNAL_POPULATION_CONTINUATION === "1";
const mixedQueue = process.env.INTERNAL_POPULATION_MIXED_QUEUE === "1";
const queueContinuation = process.env.INTERNAL_POPULATION_QUEUE_CONTINUATION === "1" || mixedQueue;
const scenario = mixedQueue ? "--population-mixed-queue"
  : queueContinuation ? "--population-queue-continuation"
  : continuation ? "--population-continuation"
  : process.env.INTERNAL_POPULATION_UNSAFE === "1" ? "--population-unsafe" : "--population";

export default {
  ...base,
  testMatch: queueContinuation ? "continuation-queue.spec.mjs"
    : continuation ? "continuation.spec.mjs" : "population.spec.mjs",
  outputDir: "../.map-cache/playwright-transport-population",
  webServer: {
    ...base.webServer,
    command: `"../.venv/bin/python" internal_transport_server.py ${scenario}`,
  },
};
