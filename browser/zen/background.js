"use strict";

// The sites focusd blocks right now; null while its status is unknown.
let blocked = null;
let stateTimeout;

function blockPage(url) {
  return browser.runtime.getURL("blocked.html") + "?" + new URLSearchParams({ url });
}

async function blockTab(id, tabUrl) {
  const url = blockedSiteUrl(tabUrl, blocked);
  if (!url || id === undefined) {
    return;
  }
  // A tab may have navigated or closed while the query was in flight.
  const current = await browser.tabs.get(id);
  if (current.url === tabUrl && blockedSiteUrl(tabUrl, blocked)) {
    await browser.tabs.update(id, { url: blockPage(url) });
  }
}

async function blockOpenTabs() {
  const tabs = await browser.tabs.query({});
  await Promise.allSettled(tabs.map((tab) => blockTab(tab.id, tab.url)));
}

function setBlocked(hosts) {
  const previous = blocked;
  blocked = hosts;
  // Sweep open tabs whenever a site is added, not on every heartbeat.
  if (hosts?.some((host) => !previous?.includes(host))) {
    blockOpenTabs().catch(() => {});
  }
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
    const hosts = message?.blocked;
    const valid = Array.isArray(hosts) && hosts.every((host) => typeof host === "string");
    setBlocked(valid ? hosts : null);
    clearTimeout(stateTimeout);
    stateTimeout = setTimeout(() => { blocked = null; }, 5000);
  });
  port.onDisconnect.addListener(() => {
    clearTimeout(stateTimeout);
    blocked = null;
    setTimeout(connect, 1000);
  });
}

browser.webRequest.onBeforeRequest.addListener(
  ({ url }) => {
    const original = blockedSiteUrl(url, blocked);
    if (original) {
      return { redirectUrl: blockPage(original) };
    }
  },
  { urls: ["http://*/*", "https://*/*"], types: ["main_frame"] },
  ["blocking"],
);

browser.tabs.onUpdated.addListener(
  (id, { url }) => blockTab(id, url).catch(() => {}),
  { properties: ["url"] },
);

// The block page asks whether its original address is still blocked.
browser.runtime.onMessage.addListener((message) => {
  if (message?.type === "state") {
    if (blocked === null) {
      return Promise.resolve("unavailable");
    }
    return Promise.resolve(blockedSiteUrl(message.url, blocked) ? "blocked" : "allowed");
  }
});

connect();
