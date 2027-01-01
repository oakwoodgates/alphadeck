// Setup for the `*.test.ts` files, which run in Node with no DOM. App code may ask `typeof window` and take a
// no-browser branch, so a test that needs a DOM could pass here without testing anything. Reading `window` or
// `document` from our own source therefore throws, `typeof` included. A package under node_modules may still ask.
const NEEDS_DOM = "needs a DOM: name the test file *.test.tsx (src/test/setup.node.ts)";

for (const name of ["window", "document"]) {
  Object.defineProperty(globalThis, name, {
    configurable: true,
    get() {
      const caller = new Error().stack?.split("\n")[2] ?? "";
      if (/[\\/]src[\\/]/.test(caller) && !caller.includes("node_modules")) throw new Error(`${name} ${NEEDS_DOM}`);
      return undefined;
    },
    set(value: unknown) {
      Object.defineProperty(globalThis, name, { configurable: true, writable: true, value });
    },
  });
}
