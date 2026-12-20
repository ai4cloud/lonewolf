import { readFileSync, readdirSync } from "node:fs";
import { createRequire } from "node:module";
import { compile } from "tailwindcss";

const require = createRequire(import.meta.url);
const css = (name) =>
  readFileSync(require.resolve("tailwindcss/" + name + ".css"), "utf8");
export default {
  envDir: false,
  server: { host: "127.0.0.1" },
  preview: { host: "127.0.0.1" },
  test: { environment: "jsdom", setupFiles: ["tests/offline.ts"] },
  plugins: [
    {
      name: "local-tailwind",
      enforce: "pre",
      async transform(source, id) {
        if (!id.endsWith("/desk.css")) return;
        const engine = await compile(
          css("theme") + "\n" + css("preflight") + "\n@tailwind utilities;"
        );
        const candidates = readdirSync("src")
          .filter((f) => f.endsWith(".tsx"))
          .flatMap(
            (f) =>
              readFileSync("src/" + f, "utf8").match(/[a-zA-Z0-9:-]+/g) ?? []
          );
        return engine.build(candidates) + "\n" + source;
      },
    },
  ],
};
