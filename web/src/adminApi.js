import { useEffect, useState } from "react";

export async function adminRequest(url, { method = "GET", body, signal } = {}) {
  const response = await fetch(url, {
    method, signal,
    headers: body ? { "Content-Type": "application/json", "X-Requested-With": "admin-console" } : {},
    body: body ? JSON.stringify(body) : undefined,
  });
  const data = await response.json().catch(() => ({}));
  if (!response.ok) {
    const error = new Error(typeof data.detail === "string" ? data.detail : "请求失败，请检查输入后重试。");
    error.status = response.status;
    throw error;
  }
  return data;
}

export function useAdminResource(url, revision, onAuthExpired) {
  const [state, setState] = useState({ url: "", data: null, error: "", loading: true });
  useEffect(() => {
    if (!url) return undefined;
    const controller = new AbortController();
    setState({ url, data: null, error: "", loading: true });
    adminRequest(url, { signal: controller.signal }).then((data) => {
      if (!controller.signal.aborted) setState({ url, data, error: "", loading: false });
    }).catch((error) => {
      if (controller.signal.aborted) return;
      if (error.status === 401) onAuthExpired();
      else setState({ url, data: null, error: error.message, loading: false });
    });
    return () => controller.abort();
  }, [url, revision, onAuthExpired]);
  // Do not render the previous account under a new title before effects run.
  return state.url === url ? state : { data: null, error: "", loading: true };
}
