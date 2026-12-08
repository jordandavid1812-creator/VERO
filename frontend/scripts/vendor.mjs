// Copies the Mermaid bundle into public/vendor so it is served from Vero's own origin.
// It is only ever run inside the sandboxed artifact frame (see components/ArtifactFrame.tsx),
// never in the app's own page. Runs before `next build` and `next dev`.
import { copyFileSync, mkdirSync, readFileSync } from "node:fs";
import { createRequire } from "node:module";
import { dirname, join } from "node:path";

const require = createRequire(import.meta.url);
const pkg = require.resolve("mermaid/package.json");
const version = JSON.parse(readFileSync(pkg, "utf8")).version;
const out = join(process.cwd(), "public", "vendor");
mkdirSync(out, { recursive: true });
copyFileSync(join(dirname(pkg), "dist", "mermaid.min.js"), join(out, "mermaid.min.js"));
console.log(`vendor: mermaid ${version} -> public/vendor/mermaid.min.js`);
