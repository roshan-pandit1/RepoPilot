import "server-only";

export function demoEnabled(): boolean {
  return process.env.APP_ENV === "development" && process.env.DEMO_AUTH_ENABLED === "true";
}

/** This control permits synthetic test responses only, and is disabled outside test. */
export function controlledReportEnabled(): boolean {
  return process.env.APP_ENV === "test" && process.env.INVESTIGATION_CONTROLLED_LOCAL_ENABLED === "true" &&
    (process.env.INVESTIGATION_PROVIDER ?? "mock") === "mock" &&
    process.env.INVESTIGATION_REAL_ENABLED !== "true" &&
    process.env.INVESTIGATION_PAID_BACKGROUND_ENABLED !== "true";
}

export async function apiFetch(path: string, cookie = ""): Promise<Response> {
  const headers: Record<string, string> = {};
  if (cookie) headers.Cookie = cookie;
  if (demoEnabled() && process.env.DEMO_API_TOKEN) {
    headers.Authorization = `Bearer ${process.env.DEMO_API_TOKEN}`;
  }
  if (!cookie && !headers.Authorization) {
    return Response.json({ detail: "Authentication required." }, { status: 401 });
  }
  return fetch(`${process.env.API_INTERNAL_URL ?? "http://api:8000"}${path}`, {
    headers, cache: "no-store", signal: AbortSignal.timeout(30000),
  });
}
