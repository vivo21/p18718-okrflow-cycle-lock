// okrflow 前端 API 客户端。
//
// 认证与后端契约一致：Authorization: Bearer <api_token>。
// 令牌在 seed 时按 SEED 确定性派生（合成凭证，非真实密钥）：
//   token = sha256hex(`${SEED}|${empCode}`).slice(0, 32)
// 这里用浏览器 Web Crypto 复现同一派生，前端无需后端下发密钥。

export const SEED = Number(import.meta.env.OKRFLOW_SEED || 20261227);

const hex = (buf) =>
  Array.from(new Uint8Array(buf))
    .map((b) => b.toString(16).padStart(2, "0"))
    .join("");

export async function tokenFor(code) {
  const data = new TextEncoder().encode(`${SEED}|${code}`);
  const digest = await crypto.subtle.digest("SHA-256", data);
  return hex(digest).slice(0, 32);
}

// 统一请求：带 Bearer 令牌，解析 JSON；非 2xx 抛出带错误体的 Error。
export async function apiFetch(path, code) {
  const token = await tokenFor(code);
  const res = await fetch(path, {
    headers: { Authorization: `Bearer ${token}` },
  });
  const text = await res.text();
  let body = null;
  try {
    body = text ? JSON.parse(text) : null;
  } catch {
    body = { raw: text };
  }
  if (!res.ok) {
    const detail = body && (body.detail || body.code) ? `${body.code || ""} ${body.detail || ""}`.trim() : res.statusText;
    throw new Error(`HTTP ${res.status}: ${detail}`);
  }
  return body;
}