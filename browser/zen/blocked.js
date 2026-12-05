"use strict";

const original = youtubeUrl(new URLSearchParams(location.search).get("url"));
const statusText = document.getElementById("status");
const reopen = document.getElementById("reopen");

async function refresh() {
  let state = "unavailable";
  try {
    state = await browser.runtime.sendMessage("state");
  } catch {
    // A disabled or disconnected companion should allow a retry.
  }
  if (state === "blocked") {
    statusText.textContent = "Blocked during your focus session.";
  } else if (state === "allowed") {
    statusText.textContent = "YouTube is available.";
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
