// Fixed entry point. The repository supplies source files, never npm or compiler configuration.
const fs = require("node:fs");
const path = require("node:path");
const { execFileSync } = require("node:child_process");
const assert = require("node:assert/strict");
const root = "/tmp/build";
fs.mkdirSync(root);
process.chdir(root);
const load = require("node:module").createRequire(root + "/package.json");
const { entry, dependencies } = require("/fixture/.approval.json");
const lock = require("/tools/package-lock.json");
const catalog = lock.packages[""];
const has = (name) => Object.hasOwn(dependencies, name);

function install() {
  // Resolve only the controller's flat lock graph. Never read a project lock or run its scripts.
  for (const [name, version] of Object.entries(dependencies)) {
    assert(
      Object.hasOwn(catalog.dependencies, name) &&
        catalog.dependencies[name] === version,
    );
  }
  const tools = {
    typescript: catalog.dependencies.typescript,
    ...catalog.devDependencies,
  };
  const manifest = { name: catalog.name, dependencies, devDependencies: tools };
  if (has("typescript")) delete tools.typescript;
  const packages = { "": manifest };
  function include(name) {
    const key = "node_modules/" + name;
    if (packages[key]) return;
    const pkg = lock.packages[key];
    assert(pkg && !pkg.hasInstallScript && pkg.integrity.startsWith("sha512-"));
    const hash = Buffer.from(pkg.integrity.slice(7), "base64").toString("hex");
    packages[key] = { ...pkg, resolved: "file:/tools/" + hash + ".tgz" };
    for (const child of Object.keys(pkg.dependencies || {})) include(child);
  }
  Object.keys({ ...dependencies, ...tools }).forEach(include);
  fs.writeFileSync("package.json", JSON.stringify(manifest));
  fs.writeFileSync("package-lock.json", JSON.stringify({ ...lock, packages }));
  execFileSync(
    "npm",
    [
      "ci",
      "--offline",
      "--ignore-scripts",
      "--no-audit",
      "--no-fund",
      "--no-bin-links",
      "--cache=/tmp/cache",
    ],
    {
      env: {
        PATH: process.env.PATH,
        HOME: "/tmp",
        npm_config_update_notifier: "false",
      },
      stdio: "inherit",
    },
  );
  for (const [name, version] of Object.entries(dependencies)) {
    assert.equal(
      load("./node_modules/" + name + "/package.json").version,
      version,
    );
  }
}

function typecheck(files) {
  const vue = files.some((f) => f.endsWith(".vue"));
  const inputs = files.filter((f) => /\.(tsx?|vue)$/.test(f));
  if (!inputs.length) return;
  fs.writeFileSync(
    "tsconfig.json",
    JSON.stringify({
      files: inputs,
      compilerOptions: {
        target: "ES2022",
        module: "ESNext",
        moduleResolution: "Bundler",
        jsx: "react-jsx",
        strict: true,
        skipLibCheck: true,
        noEmit: true,
        allowJs: true,
        types: [],
      },
    }),
  );
  const cli = vue ? "vue-tsc/bin/vue-tsc.js" : "typescript/bin/tsc";
  execFileSync(
    process.execPath,
    ["node_modules/" + cli, "--project", "tsconfig.json"],
    { stdio: "inherit" },
  );
}

const plugin = {
  name: "approved-sources",
  setup(builder) {
    builder.onResolve({ filter: /.*/ }, (args) => {
      if (!args.importer || args.importer.startsWith(root + "/node_modules/"))
        return;
      if (args.path.startsWith("./") || args.path.startsWith("../")) {
        const target = path.resolve(args.resolveDir, args.path);
        assert(
          target.startsWith(root + "/app/") &&
            !target.includes("/node_modules/"),
        );
        return;
      }
      const pkg = args.path.split("/")[0];
      assert(
        has(pkg) && !args.path.includes("..") && !args.path.includes("\\"),
      );
    });
    builder.onLoad({ filter: /[.]vue$/ }, ({ path: filename }) => {
      assert(has("vue"));
      const compiler = load("@vue/compiler-sfc");
      const source = fs.readFileSync(filename, "utf8");
      const { descriptor: d, errors } = compiler.parse(source, { filename });
      assert(!errors.length && !d.customBlocks.length);
      const id = require("node:crypto")
        .createHash("sha256")
        .update(source)
        .digest("hex")
        .slice(0, 8);
      const script =
        d.script || d.scriptSetup
          ? compiler.compileScript(d, { id, genDefaultAs: "__component" })
          : null;
      let contents = script ? script.content : "const __component = {};";
      if (d.template) {
        const template = compiler.compileTemplate({
          source: d.template.content,
          filename,
          id,
          compilerOptions: { bindingMetadata: script?.bindings },
        });
        assert(!template.errors.length);
        contents += "\n" + template.code + "\n__component.render = render;";
      }
      for (const style of d.styles) {
        assert(!style.lang || style.lang === "css");
        const css = compiler.compileStyle({
          filename,
          id: "data-v-" + id,
          source: style.content,
          scoped: style.scoped,
        });
        assert(!css.errors.length);
        if (style.scoped)
          contents += '\n__component.__scopeId = "data-v-' + id + '";';
        contents +=
          "\ndocument.head.appendChild(document.createElement('style')).textContent = " +
          JSON.stringify(css.code) +
          ";";
      }
      return {
        contents: contents + "\nexport default __component;",
        loader: "ts",
      };
    });
  },
};

function validateManifest() {
  const manifest = JSON.parse(fs.readFileSync("/fixture/package.json", "utf8"));
  assert(manifest && typeof manifest === "object" && !Array.isArray(manifest));
  assert(
    Object.keys(manifest).length &&
      Object.keys(manifest).every((k) =>
        ["name", "version", "private", "type", "dependencies"].includes(k),
      ),
  );
  for (const field of ["name", "version"])
    if (field in manifest) assert(typeof manifest[field] === "string");
  if ("private" in manifest) assert(typeof manifest.private === "boolean");
  if ("type" in manifest)
    assert(["module", "commonjs"].includes(manifest.type));
  assert.deepEqual(
    "dependencies" in manifest ? manifest.dependencies : {},
    dependencies,
  );
}

async function main() {
  validateManifest();
  try {
    install();
  } catch (error) {
    console.error(error);
    process.exitCode = 125;
    return;
  }
  if (entry === "package.json") return;
  fs.mkdirSync("app");
  const files = [];
  for (const name of fs.readdirSync("/fixture", { recursive: true })) {
    if (name === ".approval.json" || name === "package.json") continue;
    const source = "/fixture/" + name;
    if (!fs.statSync(source).isFile()) continue;
    fs.mkdirSync(path.dirname("app/" + name), { recursive: true });
    fs.copyFileSync(source, "app/" + name);
    files.push("app/" + name);
  }
  assert(files.includes("app/" + entry));
  typecheck(files);
  const esbuild = load("esbuild-wasm");
  try {
    const result = await esbuild.build({
      entryPoints: ["./app/" + entry],
      bundle: true,
      format: "esm",
      platform: "browser",
      jsx: "automatic",
      outdir: "dist",
      write: false,
      plugins: [plugin],
      logLevel: "silent",
    });
    assert(
      result.outputFiles.some(
        (f) => f.path.endsWith(".js") && f.contents.length,
      ),
    );
  } finally {
    esbuild.stop();
  }
}
main().catch((error) => {
  console.error(error);
  process.exitCode = 1;
});
