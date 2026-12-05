const assert = require("node:assert/strict");
const fs = require("node:fs");
const test = require("node:test");
const vm = require("node:vm");

function event() {
  return { addListener(listener) { this.emit = listener; } };
}

function profile() {
  const updates = [];
  const port = { onMessage: event(), onDisconnect: event() };
  const navigation = event();
  const messages = event();
  const updated = event();
  const url = "https://www.youtube.com/watch?v=123#t=20";
  const browser = {
    runtime: {
      connectNative: () => port,
      getURL: (path) => "moz-extension://focus/" + path,
      onMessage: messages,
    },
    tabs: {
      onUpdated: updated,
      query: async () => [{ id: 1, url }, { id: 2, url: "https://nytimes.com/games" }],
      get: async () => ({ id: 1, url }),
      update: async (id, { url }) => updates.push({ id, url }),
    },
    webRequest: { onBeforeRequest: navigation },
  };
  const context = vm.createContext({
    browser, URL, URLSearchParams, setTimeout: () => 1, clearTimeout: () => {},
  });
  for (const file of ["youtube.js", "background.js"]) {
    vm.runInContext(fs.readFileSync("browser/zen/" + file, "utf8"), context);
  }
  return { updates, port, navigation, messages, updated, url };
}

test("both profiles block current tabs and honor the override and disconnect", async () => {
  for (const name of ["Main", "Focus"]) {
    const { updates, port, navigation, messages, url } = profile();
    const set = async (state) => {
      port.onMessage.emit({ state });
      await new Promise(setImmediate);
    };
    await set("blocked");
    assert.equal(updates.length, 1, name);
    assert.equal(updates[0].id, 1);
    assert.equal(new URL(updates[0].url).searchParams.get("url"), url);
    assert.equal(await messages.emit("state"), "blocked");
    assert.match(navigation.emit({ url }).redirectUrl, /blocked.html/);
    assert.equal(navigation.emit({ url: "https://youtube.com.example.com" }), undefined);
    await set("allowed");
    assert.equal(navigation.emit({ url }), undefined);
    assert.equal(await messages.emit("state"), "allowed");
    assert.equal(updates.length, 1);
    await set("blocked");
    assert.equal(updates.length, 2);
    port.onDisconnect.emit();
    assert.equal(await messages.emit("state"), "unavailable");
    assert.equal(navigation.emit({ url }), undefined);
  }
});

test("a restored YouTube tab is blocked even without a new network request", async () => {
  const { port, updates, updated, url } = profile();
  port.onMessage.emit({ state: "blocked" });
  await new Promise(setImmediate);
  await updated.emit(1, { url });
  assert.equal(updates.length, 2);
  assert.equal(new URL(updates[1].url).searchParams.get("url"), url);
});
