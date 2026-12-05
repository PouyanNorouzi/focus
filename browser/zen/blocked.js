"use strict";

const original = webUrl(new URLSearchParams(location.search).get("url"));
const site = original ? new URL(original).hostname.replace(/^www\./, "") : "This site";
const statusText = document.getElementById("status");
const reopen = document.getElementById("reopen");

document.title = site + " · Focus";
document.getElementById("site").textContent = site;

async function refresh() {
  let state = "unavailable";
  try {
    state = await browser.runtime.sendMessage({ type: "state", url: original });
  } catch {
    // A disabled or disconnected companion should allow a retry.
  }
  if (state === "blocked") {
    statusText.textContent = "Blocked during your focus session.";
  } else if (state === "allowed") {
    statusText.textContent = site + " is available.";
  } else {
    statusText.textContent = "Focus status is unavailable.";
  }
  reopen.hidden = !original || state === "blocked";
}

reopen.addEventListener("click", async () => {
  await refresh();
  if (!reopen.hidden) {
    location.replace(original);
  }
});

refresh();
setInterval(refresh, 500);
