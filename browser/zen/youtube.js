"use strict";

const youtubeDomains = ["youtube.com", "youtu.be", "youtube-nocookie.com"];

function youtubeUrl(value) {
  if (typeof value !== "string") {
    return null;
  }
  try {
    const url = new URL(value);
    const host = url.hostname.replace(/\.$/, "");
    if (
      (url.protocol === "https:" || url.protocol === "http:") &&
      youtubeDomains.some((domain) => host === domain || host.endsWith("." + domain))
    ) {
      return url.href;
    }
  } catch {
    // Some tabs have no accessible URL.
  }
  return null;
}
