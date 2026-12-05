"use strict";

let state = "unavailable";
let stateTimeout;

function blockPage(url) {
  return browser.runtime.getURL("blocked.html") + "?" + new URLSearchParams({ url });
}

async function blockTab(id, tabUrl) {
  const url = youtubeUrl(tabUrl);
  if (state !== "blocked" || !url || id === undefined) {
    return;
  }
  // A tab may have navigated or closed while the query was in flight.
  const current = await browser.tabs.get(id);
  if (state === "blocked" && current.url === tabUrl) {
    await browser.tabs.update(id, { url: blockPage(url) });
  }
}

async function blockOpenTabs() {
  const tabs = await browser.tabs.query({});
  await Promise.allSettled(tabs.map((tab) => blockTab(tab.id, tab.url)));
}

function connect() {
  let port;
  try {
    port = browser.runtime.connectNative("focus_browser");
  } catch {
    setTimeout(connect, 1000);
    return;
  }
  port.onMessage.addListener((message) => {
    const previous = state;
    state = ["blocked", "allowed"].includes(message?.state) ? message.state : "unavailable";
    clearTimeout(stateTimeout);
    stateTimeout = setTimeout(() => { state = "unavailable"; }, 5000);
    if (state === "blocked" && previous !== "blocked") {
      blockOpenTabs().catch(() => {});
    }
  });
  port.onDisconnect.addListener(() => {
    clearTimeout(stateTimeout);
    state = "unavailable";
    setTimeout(connect, 1000);
  });
}

browser.webRequest.onBeforeRequest.addListener(
  ({ url }) => {
    const original = youtubeUrl(url);
    if (state === "blocked" && original) {
      return { redirectUrl: blockPage(original) };
    }
  },
  { urls: youtubeDomains.map((domain) => "*://*." + domain + "/*"), types: ["main_frame"] },
  ["blocking"],
);

browser.tabs.onUpdated.addListener(
  (id, { url }) => blockTab(id, url).catch(() => {}),
  { properties: ["url"] },
);

browser.runtime.onMessage.addListener((message) => {
  if (message === "state") {
    return Promise.resolve(state);
  }
});

connect();
