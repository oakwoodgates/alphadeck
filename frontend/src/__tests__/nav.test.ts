import { describe, expect, it } from "vitest";

import {
  adminPath,
  adminTabPath,
  buildPath,
  dashboardPath,
  dashboardsPath,
  homePath,
  newThesisPath,
  playbookPath,
  playbooksPath,
  scoreboardPath,
  settingsPath,
  thesisPath,
  thesisTabFrom,
  upgradeThesisPath,
  validAsof,
  workbenchPath,
} from "../nav";

describe("settingsPath", () => {
  it("builds /settings/<tab> with ?asof= riding only when set", () => {
    expect(settingsPath("profile", null)).toBe("/settings/profile");
    expect(settingsPath("notifications", "2026-06-01")).toBe("/settings/notifications?asof=2026-06-01");
  });
});

describe("validAsof — the ?asof= guard", () => {
  it("accepts a well-formed ISO date", () => {
    expect(validAsof("2026-06-01")).toBe("2026-06-01");
  });

  it("treats absent and malformed identically (null)", () => {
    expect(validAsof(null)).toBeNull();
    expect(validAsof("")).toBeNull();
    expect(validAsof("junk")).toBeNull();
    expect(validAsof("2026-6-1")).toBeNull();
    expect(validAsof("06/01/2026")).toBeNull();
    expect(validAsof("2026-06-01T12:00:00Z")).toBeNull();
  });

  it("rejects an impossible calendar date the shape-regex alone would pass", () => {
    expect(validAsof("2026-02-31")).toBeNull();
    expect(validAsof("2026-13-01")).toBeNull();
  });
});

describe("path builders", () => {
  it("omit params that are absent", () => {
    expect(homePath(null)).toBe("/");
    expect(scoreboardPath(null)).toBe("/scoreboard");
    expect(workbenchPath(null)).toBe("/workbench");
    expect(adminPath(null)).toBe("/admin");
    expect(adminTabPath("insiders", null)).toBe("/admin/insiders");
    expect(thesisPath("t-1")).toBe("/thesis/t-1");
    expect(thesisPath("t-1", { asof: null, name: null })).toBe("/thesis/t-1");
  });

  it("carry asof when set", () => {
    expect(homePath("2026-06-01")).toBe("/?asof=2026-06-01");
    expect(scoreboardPath("2026-06-01")).toBe("/scoreboard?asof=2026-06-01");
    expect(adminPath("2026-06-01")).toBe("/admin?asof=2026-06-01");
    expect(adminTabPath("prices-splits", "2026-06-01")).toBe("/admin/prices-splits?asof=2026-06-01");
    expect(thesisPath("t-1", { asof: "2026-06-01" })).toBe("/thesis/t-1?asof=2026-06-01");
  });

  it("the Dashboards builders: the index and one dashboard, asof carried exactly like the other paths", () => {
    expect(dashboardsPath(null)).toBe("/dashboards");
    expect(dashboardsPath("2026-06-01")).toBe("/dashboards?asof=2026-06-01");
    expect(dashboardPath("tape-breadth", null)).toBe("/dashboards/tape-breadth");
    expect(dashboardPath("tape-breadth", "2026-06-01")).toBe(
      "/dashboards/tape-breadth?asof=2026-06-01",
    );
  });

  it("dashboardPath URL-encodes the slug", () => {
    expect(dashboardPath("a b/c?d", "2026-06-01")).toBe("/dashboards/a%20b%2Fc%3Fd?asof=2026-06-01");
  });

  it("thesisPath combines asof + name and URL-encodes both the id and the name", () => {
    expect(thesisPath("t 1/x", { asof: "2026-06-01", name: "BRK.A&co" })).toBe(
      "/thesis/t%201%2Fx?asof=2026-06-01&name=BRK.A%26co",
    );
  });

  it("thesisPath writes ?tab=build only for build and omits monitor to keep default URLs clean", () => {
    expect(thesisPath("t-1", { tab: "build" })).toBe("/thesis/t-1?tab=build");
    expect(thesisPath("t-1", { asof: "2026-06-01", tab: "build" })).toBe(
      "/thesis/t-1?asof=2026-06-01&tab=build",
    );
    expect(thesisPath("t-1", { tab: "monitor" })).toBe("/thesis/t-1");
    expect(thesisPath("t-1", { tab: null })).toBe("/thesis/t-1");
  });

  it("thesisTabFrom returns build only for exact 'build' and monitor otherwise", () => {
    expect(thesisTabFrom("build")).toBe("build");
    expect(thesisTabFrom("monitor")).toBe("monitor");
    expect(thesisTabFrom(null)).toBe("monitor");
    expect(thesisTabFrom("")).toBe("monitor");
    expect(thesisTabFrom("BUILD")).toBe("monitor");
    expect(thesisTabFrom("junk")).toBe("monitor");
  });

  it("buildPath, newThesisPath, upgradeThesisPath, playbooksPath, and playbookPath build clean URLs and carry ?asof=", () => {
    expect(buildPath(null)).toBe("/dashboards/cockpit?tab=build");
    expect(buildPath("2026-06-01")).toBe("/dashboards/cockpit?asof=2026-06-01&tab=build");
    expect(buildPath(null, { newCard: true })).toBe("/thesis/new");
    expect(buildPath("2026-06-01", { newCard: true })).toBe("/thesis/new?asof=2026-06-01");
    expect(newThesisPath()).toBe("/thesis/new");
    expect(newThesisPath("2026-06-01")).toBe("/thesis/new?asof=2026-06-01");
    expect(upgradeThesisPath("t-1")).toBe("/thesis/t-1/upgrade");
    expect(upgradeThesisPath("t 1/x", "2026-06-01")).toBe(
      "/thesis/t%201%2Fx/upgrade?asof=2026-06-01",
    );
    expect(playbooksPath()).toBe("/playbooks");
    expect(playbooksPath("2026-06-01")).toBe("/playbooks?asof=2026-06-01");
    expect(playbookPath("pb-1")).toBe("/playbooks/pb-1");
    expect(playbookPath("pb 1/x", "2026-06-01")).toBe("/playbooks/pb%201%2Fx?asof=2026-06-01");
  });
});
