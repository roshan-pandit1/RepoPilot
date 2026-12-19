import { NextRequest } from "next/server";
import { forwardInvestigation, validRepository } from "@/lib/investigation-proxy";
import { controlledReportEnabled } from "@/lib/server-api";

type Context = { params: Promise<{ repository: string; job: string }> };
async function forward(request: NextRequest, context: Context, body?: string) {
  const { repository, job } = await context.params;
  if (!validRepository(repository) || !/^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i.test(job)) {
    return Response.json({ detail: "Invalid request" }, { status: 422, headers: { "Cache-Control": "no-store" } });
  }
  return forwardInvestigation(request, `/v1/repositories/${repository}/investigations/${job}/report`, body);
}
export async function GET(request: NextRequest, context: Context) { return forward(request, context); }
export async function POST(request: NextRequest, context: Context) {
  if (!request.body) return forward(request, context);
  // Next can supply a readable stream even for a browser POST with zero bytes.
  const controlsEnabled = controlledReportEnabled();
  try {
    const reader = request.body.getReader();
    const chunks: Uint8Array[] = [];
    let length = 0;
    for (;;) {
      const item = await reader.read();
      if (item.done) break;
      if (item.value.length && !controlsEnabled) {
        await reader.cancel();
        return Response.json({ detail: "Not found" }, { status: 404 });
      }
      length += item.value.length;
      if (length > 512) { await reader.cancel(); return Response.json({ detail: "Invalid request" }, { status: 422 }); }
      chunks.push(item.value);
    }
    if (length === 0 && !request.headers.has("content-type")) return forward(request, context);
    if (!controlsEnabled) return Response.json({ detail: "Not found" }, { status: 404 });
    const bytes = new Uint8Array(length); let offset = 0;
    for (const chunk of chunks) { bytes.set(chunk, offset); offset += chunk.length; }
    const data: unknown = JSON.parse(new TextDecoder("utf-8", { fatal: true }).decode(bytes));
    if (!data || typeof data !== "object" || Array.isArray(data)) throw new Error();
    const value = data as Record<string, unknown>;
    const cases = ["exact_function", "ambiguous", "no_evidence"];
    const keys = Object.keys(value).sort().join(",");
    if (!cases.includes(value.case_id as string) ||
        !((["preview", "prepare_operator", "abandon_expired_operator"].includes(value.action as string) && keys === "action,case_id") ||
          (["confirm", "release_operator"].includes(value.action as string) && keys === "action,case_id,request_sha256" &&
            typeof value.request_sha256 === "string" && /^[0-9a-f]{64}$/.test(value.request_sha256)))) throw new Error();
    return forward(request, context, JSON.stringify(value));
  } catch { return Response.json({ detail: "Invalid request" }, { status: 422 }); }
}
