// Haven's read-only ceiling-fan chip: what it says for each state the public
// /api/room-dashboard allowlist can carry. Extracts the pure helper from
// frontend/room.js so no DOM is needed.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

const source = fs.readFileSync(path.join(__dirname, "..", "frontend", "room.js"), "utf8");
const match = source.match(/function fanStatusText\(fan\) \{[\s\S]*?\n\}/);
assert.ok(match, "fanStatusText not found in room.js");
const ctx = {};
vm.runInNewContext(`${match[0]}; this.fanStatusText = fanStatusText;`, ctx);
const f = ctx.fanStatusText;

assert.equal(f(undefined), null);
assert.equal(f({ configured: false }), null);
assert.equal(f({ configured: true, online: false, speed: 3 }), "🌀 Fan service offline");
assert.equal(f({ configured: true, online: true, speed: 3, light: true, direction: "forward" }),
  "🌀 Fan speed 3 · light on · forward");
assert.equal(f({ configured: true, online: true, speed: 0, light: false, direction: "reverse" }),
  "🌀 Fan off · light off");
assert.equal(f({ configured: true, online: true, speed: null, light: null, direction: null }),
  "🌀 Ceiling fan ready");

assert.equal(f({ configured: true, online: true, speed: 2, light: true, direction: "forward", auto: true }),
  "🌀 Auto fan speed 2 · light on · forward");
assert.equal(f({ configured: true, online: true, speed: 0, light: false, direction: "forward", auto: true }),
  "🌀 Auto fan off · light off");

const html = fs.readFileSync(path.join(__dirname, "..", "frontend", "room.html"), "utf8");
assert.match(html, /id="fan-status"[^>]*hidden/, "the chip must start hidden");
console.log("room fan chip tests passed");
