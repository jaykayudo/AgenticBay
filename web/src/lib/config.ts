/** Where the backend lives. The browser calls it directly for data (with the
 * access token); the BFF route handlers call it server-side for sign-in. */
export const API_URL = (process.env.NEXT_PUBLIC_API_URL ?? "http://localhost:8080").replace(
  /\/$/,
  ""
);

/** Server-side base URL (inside Docker it differs from the browser's). */
export const SERVER_API_URL = (process.env.API_URL ?? API_URL).replace(/\/$/, "");

/** The httpOnly cookie holding the refresh token (set only by /bff/auth/*). */
export const REFRESH_COOKIE = "ab_rt";

/** The admin console's own httpOnly refresh cookie (set only by /bff/admin/*). */
export const ADMIN_REFRESH_COOKIE = "ab_admin_rt";

/** The socket base for live updates (notifications, the session chat). */
export const WS_URL = API_URL.replace(/^http/, "ws");

/** The public site's origin (absolute URLs in metadata, the sitemap and OG images). */
export const SITE_URL = (process.env.NEXT_PUBLIC_SITE_URL ?? "http://localhost:3000").replace(
  /\/$/,
  ""
);
