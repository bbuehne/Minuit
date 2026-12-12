// Builds Minuit's front-end assets into src/minuit/static. The outputs are
// committed (docket q4, 2026-12-11), so running Minuit never needs Node; run
// `npm run build` after changing templates, frontend/app.css or the pinned
// versions in package.json, and commit what it writes.
import { execFileSync } from "node:child_process";
import { copyFileSync, mkdirSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

const root = join(dirname(fileURLToPath(import.meta.url)), "..");
const nm = join(root, "node_modules");
const vendor = join(root, "src", "minuit", "static", "vendor");
mkdirSync(vendor, { recursive: true });

const copies = [
  ["htmx.org/dist/htmx.min.js", "htmx.min.js"],
  ["htmx.org/LICENSE", "htmx.LICENSE.txt"],
  ["cytoscape/dist/cytoscape.min.js", "cytoscape.min.js"],
  ["cytoscape/LICENSE", "cytoscape.LICENSE.txt"],
];
for (const [from, to] of copies) {
  copyFileSync(join(nm, from), join(vendor, to));
  console.log(`vendor/${to}`);
}

const cli = join(nm, "@tailwindcss", "cli", "dist", "index.mjs");
const args = [cli, "-i", join(root, "frontend", "app.css"), "-o", join(root, "src", "minuit", "static", "app.css")];
args.push(process.argv.includes("--watch") ? "--watch" : "--minify");
execFileSync(process.execPath, args, { stdio: "inherit", cwd: root });
