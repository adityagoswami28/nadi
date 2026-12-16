// Nadi: which device is this page open on, and what can it do with a network folder? Pure
// functions: everything they need comes in as an argument, so they can be tested without a browser.

/**
 * "mac", "iphone", "ipad", "windows", "android", "linux", or "other".
 * An iPad says it is a Macintosh. No Mac has a touch screen, so the touch points give it away.
 */
export function deviceOf({ userAgent = "", platform = "", maxTouchPoints = 0 } = {}) {
  const ua = String(userAgent || ""), pf = String(platform || "");
  if (/iPhone|iPod/.test(ua)) return "iphone";
  if (/iPad/.test(ua)) return "ipad";
  if (/Windows/.test(ua)) return "windows";
  if (/Android/.test(ua)) return "android";                // before Linux: Android names both
  const linux = /Linux|X11|CrOS/;
  if (/Macintosh/.test(ua) || (!linux.test(ua) && /^Mac/.test(pf))) return maxTouchPoints > 1 ? "ipad" : "mac";
  if (linux.test(ua) || /^Linux/.test(pf)) return "linux";
  return "other";
}

/**
 * An address from the API, only if it is a plain smb:// one: a server, perhaps a login name before
 * it and a folder after it. Anything else (another scheme, a password, a query) gives null.
 */
export function smbLink(link) {
  return typeof link === "string" && link.length <= 600 &&
    /^smb:\/\/(?:[\w.%+-]+@)?(?:[a-z0-9](?:[a-z0-9._-]*[a-z0-9])?|\[[0-9a-f:]+\])(?::\d{1,5})?(?:\/[\w.%$!'()+,;=~&-]*)*$/i.test(link) ? link : null;
}

/** The address Windows understands: \\server\folder. Null when a part is missing or is not plain. */
export function windowsPath(host, share) {
  if (typeof host !== "string" || !/^[a-z0-9._-]+$/i.test(host)) return null;
  if (typeof share !== "string" || !share.trim() || /[\\/:*?"<>|\u0000-\u001f]/.test(share)) return null;
  return `\\\\${host}\\${share}`;
}

/**
 * The one thing this device can do with a share: { open: href, app } where the browser hands
 * smb:// on to the system, { copy: address } where it does not, null when there is no usable address.
 */
export function offerFor(device, share) {
  const computer = smbLink(share?.links?.computer), phone = smbLink(share?.links?.phone);
  if (device === "mac") return computer && { open: computer, app: "Finder" };
  if (device === "iphone" || device === "ipad") return phone && { open: phone, app: "Files" };
  const address = device === "windows" ? windowsPath(share?.host, share?.share) : device === "android" ? phone : computer;
  return address && { copy: address };
}
