/** Only follow a return path on this site, so a crafted link cannot redirect elsewhere. */
export function safeNext(next: string | null): string {
  if (!next) return "/";
  try {
    const url = new URL(next, "http://internal.invalid");
    const local = url.origin === "http://internal.invalid" && next.startsWith("/");
    return local ? url.pathname + url.search + url.hash : "/";
  } catch {
    return "/";
  }
}
