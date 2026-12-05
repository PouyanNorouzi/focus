"use strict";

// The web address of a page on a blocked site, or null. A listed host also
// covers its subdomains, so "youtube.com" matches "m.youtube.com".
function blockedSiteUrl(value, hosts) {
  if (typeof value !== "string" || !Array.isArray(hosts)) {
    return null;
  }
  try {
    const url = new URL(value);
    const host = url.hostname.replace(/\.$/, "");
    if (
      (url.protocol === "https:" || url.protocol === "http:") &&
      hosts.some((site) => host === site || host.endsWith("." + site))
    ) {
      return url.href;
    }
  } catch {
    // Some tabs have no accessible URL.
  }
  return null;
}

// Only ever reopen a real web page from the block page.
function webUrl(value) {
  try {
    const url = new URL(value);
    if (url.protocol === "https:" || url.protocol === "http:") {
      return url.href;
    }
  } catch {
    // Not a URL.
  }
  return null;
}
