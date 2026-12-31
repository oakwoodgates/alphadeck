// Setup for the `*.test.tsx` files, which render in jsdom: jest-dom matchers on vitest's expect, and RTL cleanup
// between tests. (The `*.test.ts` files run in Node: setup.node.ts.)
import "@testing-library/jest-dom/vitest";
import { cleanup } from "@testing-library/react";
import { afterEach } from "vitest";

afterEach(() => cleanup());
