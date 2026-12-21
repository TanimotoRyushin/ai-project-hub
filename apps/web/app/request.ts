export type Credential = string | { csrf: string };

export async function envelope<T>(token: Credential, path: string, options?: RequestInit): Promise<{data: T; next_cursor?: string | null}> {
  const headers = new Headers(options?.headers);
  if (typeof token === "object") headers.set("X-CSRF-Token", token.csrf);
  else headers.set("Authorization", `Bearer ${token}`);
  if (options?.body) headers.set("Content-Type", "application/json");
  const response = await fetch(`/api/v1${path}`, { ...options, headers, cache: "no-store" });
  if (response.status === 401 && typeof token === "object") {
    window.dispatchEvent(new Event("hub-session-expired"));
  }
  const result = await response.json().catch(() => null);
  if (!response.ok || !result || !("data" in result)) {
    throw new Error(result?.error?.message ?? "通信に失敗しました。もう一度お試しください。");
  }
  return result;
}

export async function request<T>(token: Credential, path: string, options?: RequestInit): Promise<T> {
  return (await envelope<T>(token, path, options)).data;
}
