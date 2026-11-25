import { devToken, supabase } from "./supabase";

// Same origin as the dashboard: Caddy proxies /api/* to the backend.
export class ApiError extends Error {
  constructor(status, detail) {
    super(typeof detail === "string" ? detail : detail?.message || `HTTP ${status}`);
    this.status = status;
    this.detail = detail;
  }
}

export async function api(path, { method = "GET", body } = {}) {
  let token = devToken;
  if (!token) {
    const { data } = await supabase.auth.getSession();
    token = data?.session?.access_token;
  }
  const response = await fetch(`/api/dashboard${path}`, {
    method,
    headers: {
      ...(token ? { Authorization: `Bearer ${token}` } : {}),
      ...(body ? { "Content-Type": "application/json" } : {}),
    },
    body: body ? JSON.stringify(body) : undefined,
  });
  const payload = await response.json().catch(() => ({}));
  if (!response.ok) throw new ApiError(response.status, payload.detail);
  return payload;
}
