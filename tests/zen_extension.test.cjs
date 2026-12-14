const assert = require("node:assert/strict");
const fs = require("node:fs");
const test = require("node:test");
const vm = require("node:vm");

function event() {
  return { addListener(listener) { this.emit = listener; } };
}

const youtube = "https://www.youtube.com/watch?v=123#t=20";
const reddit = "https://old.reddit.com/r/all";
const news = "https://www.nytimes.com/games/wordle";

function profile() {
  const updates = [];
  const port = { onMessage: event(), onDisconnect: event() };
  const navigation = event();
  const messages = event();
  const updated = event();
  const tabs = [{ id: 1, url: youtube }, { id: 2, url: news }, { id: 3, url: reddit }];
  const browser = {
    runtime: {
      connectNative: () => port,
      getURL: (path) => "moz-extension://focus/" + path,
      onMessage: messages,
    },
    tabs: {
      onUpdated: updated,
      query: async () => tabs,
      get: async (id) => tabs.find((tab) => tab.id === id),
      update: async (id, { url }) => updates.push({ id, url }),
    },
    webRequest: { onBeforeRequest: navigation },
  };
  const context = vm.createContext({
    browser, URL, URLSearchParams, setTimeout: () => 1, clearTimeout: () => {},
  });
  for (const file of ["sites.js", "background.js"]) {
    vm.runInContext(fs.readFileSync("browser/zen/" + file, "utf8"), context);
  }
  const set = async (blocked) => {
    port.onMessage.emit({ blocked });
    await new Promise(setImmediate);
  };
  const state = (url) => messages.emit({ type: "state", url });
  return { updates, port, navigation, updated, set, state };
}

const original = (update) => new URL(update.url).searchParams.get("url");

test("both profiles block every listed site and honor the override and disconnect", async () => {
  for (const name of ["Main", "Focus"]) {
    const { updates, port, navigation, set, state } = profile();
    await set(["youtube.com", "reddit.com"]);
    assert.deepEqual(updates.map((u) => u.id), [1, 3], name);
    assert.equal(original(updates[0]), youtube);
    assert.equal(await state(youtube), "blocked");
    assert.equal(await state(news), "allowed");
    assert.match(navigation.emit({ url: youtube }).redirectUrl, /blocked.html/);
    assert.match(navigation.emit({ url: "https://reddit.com/" }).redirectUrl, /blocked.html/);
    assert.equal(navigation.emit({ url: "https://youtube.com.example.com" }), undefined);
    assert.equal(navigation.emit({ url: "https://notreddit.com/" }), undefined);
    assert.equal(navigation.emit({ url: news }), undefined);

    // The YouTube override: only YouTube opens.
    await set(["reddit.com"]);
    assert.equal(navigation.emit({ url: youtube }), undefined);
    assert.equal(await state(youtube), "allowed");
    assert.equal(await state(reddit), "blocked");
    assert.equal(updates.length, 2, "heartbeats without new sites do not resweep");
    await set(["reddit.com"]);
    assert.equal(updates.length, 2);

    // The override ends: YouTube tabs are swept again.
    await set(["reddit.com", "youtube.com"]);
    assert.equal(updates.length, 4);

    await set([]);
    assert.equal(navigation.emit({ url: reddit }), undefined);
    port.onDisconnect.emit();
    assert.equal(await state(youtube), "unavailable");
    assert.equal(navigation.emit({ url: youtube }), undefined);
  }
});

test("a malformed message counts as unavailable", async () => {
  const { navigation, set, state } = profile();
  await set("youtube.com");
  assert.equal(await state(youtube), "unavailable");
  assert.equal(navigation.emit({ url: youtube }), undefined);
});

test("a restored tab is blocked even without a new network request", async () => {
  const { updates, updated, set } = profile();
  await set(["youtube.com"]);
  await updated.emit(1, { url: youtube });
  assert.equal(updates.length, 2);
  assert.equal(original(updates[1]), youtube);
});

async function blockPage(reply) {
  const elements = {};
  const document = {
    getElementById: (id) => (elements[id] ??= { textContent: "", hidden: true, addEventListener() {} }),
  };
  const location = { search: "?" + new URLSearchParams({ url: youtube }), replace() {} };
  const browser = { runtime: { sendMessage: async () => reply() } };
  const context = vm.createContext({
    browser, document, location, URL, URLSearchParams, setInterval: () => 1,
  });
  for (const file of ["sites.js", "blocked.js"]) {
    vm.runInContext(fs.readFileSync("browser/zen/" + file, "utf8"), context);
  }
  await new Promise((resolve) => setImmediate(resolve));
  return elements.reopen.hidden;
}

test("the block page offers Reopen only when the site is allowed", async () => {
  assert.equal(await blockPage(() => "allowed"), false);
  assert.equal(await blockPage(() => "blocked"), true);
  assert.equal(await blockPage(() => "unavailable"), true);
  assert.equal(await blockPage(() => { throw new Error("disconnected"); }), true);
});
