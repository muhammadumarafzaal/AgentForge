/**
 * The largest request body the web server passes on. Next.js cuts longer bodies off, which would
 * leave the API waiting for the rest. Keep it above the API's UPLOAD_MAX_MB, which decides.
 */
export const PROXY_LIMIT_MB = 25;
