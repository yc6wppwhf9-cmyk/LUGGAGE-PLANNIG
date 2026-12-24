// Thin client for the luggage API. The token lives in localStorage; a 401 signs the user out.
export const API = (import.meta.env.VITE_API_URL || '').replace(/\/$/, '')
const KEY = 'hs-luggage-token'

export const token = {
  get: () => localStorage.getItem(KEY),
  set: (t) => localStorage.setItem(KEY, t),
  clear: () => localStorage.removeItem(KEY),
}

let onSignedOut = () => {}
export function whenSignedOut(fn) { onSignedOut = fn }

export class ApiError extends Error {
  constructor(message, status) { super(message); this.status = status }
}

async function request(method, path, body, isForm) {
  const headers = {}
  const t = token.get()
  if (t) headers.Authorization = `Bearer ${t}`
  if (body !== undefined && !isForm) headers['Content-Type'] = 'application/json'
  let res
  try {
    res = await fetch(API + '/api' + path, {
      method, headers, body: body === undefined ? undefined : isForm ? body : JSON.stringify(body),
    })
  } catch {
    throw new ApiError('Cannot reach the server. Check your connection and try again.', 0)
  }
  let data = null
  const text = await res.text()
  try { data = text ? JSON.parse(text) : null } catch { data = { detail: text } }
  if (res.status === 401 && path !== '/auth/login') {
    token.clear()
    onSignedOut()
  }
  if (!res.ok) {
    let msg = data?.detail ?? `Request failed (${res.status})`
    if (Array.isArray(msg)) msg = msg.map((d) => `${(d.loc || []).slice(1).join('.')}: ${d.msg}`).join('\n')
    throw new ApiError(String(msg), res.status)
  }
  return data
}

export const api = {
  get: (p) => request('GET', p),
  post: (p, b = {}) => request('POST', p, b),
  put: (p, b = {}) => request('PUT', p, b),
  upload: (p, file) => { const f = new FormData(); f.append('file', file); return request('POST', p, f, true) },
}

/** Fetch a file with the signed-in token and save it. */
export async function download(path, filename) {
  const res = await fetch(API + '/api' + path, { headers: { Authorization: `Bearer ${token.get()}` } })
  if (!res.ok) throw new ApiError(`Download failed (${res.status})`, res.status)
  const url = URL.createObjectURL(await res.blob())
  const a = Object.assign(document.createElement('a'), { href: url, download: filename })
  document.body.appendChild(a); a.click(); a.remove()
  setTimeout(() => URL.revokeObjectURL(url), 1000)
}

export const templateUrl = (kind) => `${API}/api/templates/${kind}`
