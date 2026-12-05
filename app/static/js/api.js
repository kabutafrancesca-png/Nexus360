// Shared fetch helper. Usage: const data = await api('/cims/api/accounts');
async function api(url, { method = 'GET', body } = {}) {
  const res = await fetch(url, {
    method,
    headers: { 'Content-Type': 'application/json' },
    body: body ? JSON.stringify(body) : undefined,
  });
  
  // Handle non-JSON responses (like 403 HTML pages)
  const contentType = res.headers.get('content-type');
  if (!contentType || !contentType.includes('application/json')) {
    if (res.status === 403) {
      throw new Error('Access denied. You do not have permission to perform this action.');
    }
    throw new Error(`Request failed with status ${res.status}`);
  }
  
  const json = await res.json();
  if (!json.ok) throw new Error(json.error || 'Request failed');
  return json.data;
}
