import type { Document, QueryRequest, QueryResult, UsageStats, Output, OutputDetail, Tag, Conversation, ConversationMessages, IntegrationStatus } from '@/types/api'

const API_URL = process.env.NEXT_PUBLIC_API_URL

export async function getToken(): Promise<string> {
  const res = await fetch('/api/auth/token')
  if (!res.ok) throw new Error('Not authenticated')
  const { token } = await res.json()
  return token
}

async function request<T>(path: string, options: RequestInit = {}): Promise<T> {
  const token = await getToken()
  const res = await fetch(`${API_URL}${path}`, {
    ...options,
    headers: {
      'Content-Type': 'application/json',
      Authorization: `Bearer ${token}`,
      ...(options.headers ?? {}),
    },
  })
  if (!res.ok) {
    const body = await res.text()
    throw new Error(`API ${res.status}: ${body}`)
  }
  // 204 No Content (e.g. delete) has no body to parse.
  if (res.status === 204) return undefined as T
  return res.json() as Promise<T>
}

// Current user - id is the internal database user ID (not the Auth0 sub)
export const me = {
  get: () => request<{ id: string; email: string | null; role: string }>('/me'),
}

// Documents
export const documents = {
  // The library, or with 'archived' the archive.
  list: (state: 'active' | 'archived' = 'active') =>
    request<Document[]>(state === 'archived' ? '/documents?state=archived' : '/documents'),

  // The backend requires an Idempotency-Key on upload and replays the cached
  // response for a repeated key (24h). One key per upload attempt: pass the
  // same key when retrying that attempt so it can't create a duplicate.
  upload: async (
    file: File,
    idempotencyKey: string = crypto.randomUUID(),
  ): Promise<{ id: string; status: string }> => {
    const token = await getToken()
    const form = new FormData()
    form.append('file', file)
    const res = await fetch(`${API_URL}/documents/upload`, {
      method: 'POST',
      headers: {
        Authorization: `Bearer ${token}`,
        'Idempotency-Key': idempotencyKey,
      },
      body: form,
    })
    if (!res.ok) {
      const body = await res.text()
      throw new Error(`Upload failed ${res.status}: ${body}`)
    }
    return res.json()
  },

  // Permanent: removes the content; past answers keep the citation label.
  delete: (id: string) =>
    request<void>(`/documents/${id}`, { method: 'DELETE' }),

  // Hidden from search and every action, content kept; restore brings it back.
  archive: (id: string) =>
    request<Document>(`/documents/${id}/archive`, { method: 'POST' }),

  restore: (id: string) =>
    request<Document>(`/documents/${id}/restore`, { method: 'POST' }),

  get: (id: string) =>
    request<Document>(`/documents/${id}`),
}

// Queries
export const queries = {
  ask: (body: QueryRequest) =>
    request<QueryResult>('/queries/ask', {
      method: 'POST',
      body: JSON.stringify(body),
    }),
}

// Conversations
export const conversations = {
  list: () => request<Conversation[]>('/conversations'),
  messages: (id: string) => request<ConversationMessages>(`/conversations/${id}/messages`),
}

// Usage
export const usage = {
  get: () => request<UsageStats>('/usage'),
}

// Tags
export const tags = {
  list: () => request<Tag[]>('/tags'),
  create: (name: string, color?: string) =>
    request<Tag>('/tags', { method: 'POST', body: JSON.stringify({ name, color }) }),
}

// Outputs
export const outputs = {
  list: () => request<Output[]>('/outputs'),
  get: (id: string) => request<OutputDetail>(`/outputs/${id}`),
  downloadUrl: (id: string) =>
    request<{ output_id: string; download_url: string; expires_in_seconds: number }>(
      `/outputs/${id}/download`,
    ),
}

// Integrations
export const integrations = {
  status: () => request<IntegrationStatus>('/integrations/status'),
  connect: (provider: 'gmail' | 'drive') =>
    request<{ oauth_url: string; provider: string }>(`/integrations/${provider}/connect`),
}
