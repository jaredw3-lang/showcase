// pm2 process file for the demos: `pm2 start deploy/ecosystem.config.cjs`.
// Ports are local only; Caddy (Caddyfile) is what the internet talks to.
const path = require("path");
const root = path.resolve(__dirname, "..");
const apps = { "recipe-book": 6101, workouts: 6102, budget: 6103, shop: 6104, "chief-of-staff": 6105, "golf-caddie": 6106 };
module.exports = {
  apps: Object.entries(apps).map(([name, port]) => ({
    name: `demo-${name}`,
    script: path.join(root, "deploy/run-demo.sh"),
    args: [name, String(port)],
    interpreter: "bash",
    cwd: root,
    max_memory_restart: "250M",
    cron_restart: "0 4 * * *",   // 4am daily: fresh made-up data
    // The banner links back to the landing page and the setup kit, e.g.
    //   DEMO_HOME_URL=https://demo.example.com DEMO_SETUP_URL=https://github.com/you/showcase pm2 start ...
    env: { DEMO_HOME_URL: process.env.DEMO_HOME_URL || "", DEMO_SETUP_URL: process.env.DEMO_SETUP_URL || "" },
  })),
};
