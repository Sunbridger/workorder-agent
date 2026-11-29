import {
  cpSync,
  existsSync,
  mkdirSync,
  rmSync,
  writeFileSync
} from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

const here = dirname(fileURLToPath(import.meta.url));
const frontend = join(here, "..");
const repo = join(frontend, "..");
const source = join(frontend, "dist-pages");
const docs = join(repo, "docs");

if (!existsSync(join(source, "index.html"))) {
  console.error("dist-pages/index.html 不存在，请先执行 npm run build:mock");
  process.exit(1);
}

mkdirSync(docs, { recursive: true });
rmSync(join(docs, "assets"), { recursive: true, force: true });
cpSync(join(source, "index.html"), join(docs, "index.html"));
cpSync(join(source, "assets"), join(docs, "assets"), { recursive: true });
writeFileSync(join(docs, ".nojekyll"), "");

console.log("已发布静态站到 docs/index.html 与 docs/assets/");
