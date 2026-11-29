// All calls go to our own backend only: same-origin, relative /api/ paths.
// The custom header lets the backend reject cross-site (CSRF) requests, which cannot set it.
const HEADERS = { 'X-Fraudster-Request': '1' }

function checkPath(path: string): string {
  if (!path.startsWith('/api/') || path.includes('://') || path.startsWith('//')) {
    throw new Error(`refusing non-API path: ${path}`)
  }
  return path
}

export async function get<T>(path: string): Promise<T> {
  const r = await fetch(checkPath(path), { headers: HEADERS, credentials: 'same-origin' })
  if (!r.ok) throw new Error(`${r.status} ${await r.text()}`)
  return r.json()
}
export async function post<T>(path: string, body: unknown): Promise<T> {
  const r = await fetch(checkPath(path), {
    method: 'POST', credentials: 'same-origin',
    headers: { ...HEADERS, 'Content-Type': 'application/json' }, body: JSON.stringify(body),
  })
  if (!r.ok) throw new Error(`${r.status} ${await r.text()}`)
  return r.json()
}

/** Send a recording (voice question) and get JSON back. */
export async function postBlob<T>(path: string, blob: Blob): Promise<T> {
  const r = await fetch(checkPath(path), {
    method: 'POST', credentials: 'same-origin',
    headers: { ...HEADERS, 'Content-Type': blob.type || 'application/octet-stream' }, body: blob,
  })
  if (!r.ok) throw new Error(`${r.status} ${await r.text()}`)
  return r.json()
}
/** Post JSON and get a file back (spoken answer). */
export async function postForBlob(path: string, body: unknown): Promise<Blob> {
  const r = await fetch(checkPath(path), {
    method: 'POST', credentials: 'same-origin',
    headers: { ...HEADERS, 'Content-Type': 'application/json' }, body: JSON.stringify(body),
  })
  if (!r.ok) throw new Error(`${r.status} ${await r.text()}`)
  return r.blob()
}
