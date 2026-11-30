import type { AttributionFlag } from '@/lib/attribution'

export interface Document {
  id: string
  filename: string
  original_filename: string
  file_type: string
  file_size_bytes: number
  page_count: number | null
  status: 'pending' | 'processing' | 'ready' | 'failed'
  doc_type: string | null
  // active: usable everywhere; archived: hidden from search and actions,
  // restorable. Deleted documents are never returned.
  state?: 'active' | 'archived'
  archived_at?: string | null
  created_at: string
  updated_at: string
  tags?: Tag[]
}

export interface Tag {
  id: string
  name: string
  color: string | null
}

export interface Collection {
  id: string
  name: string
  description: string | null
  parent_id: string | null
  created_at: string
}

// GET /conversations list item (only conversations with saved turns)
export interface Conversation {
  id: string
  title: string
  status: string
  turn_count: number
  created_at: string
  updated_at: string // last activity
}

// Which path produced an exchange
export type TurnIntent =
  | 'query' | 'generate_output' | 'risk_analysis' | 'extract_clauses'
  | 'compare_versions' | 'aggregate_data' | 'generate_references'

// One turn from GET /conversations/{id}/messages
export interface ConversationTurn {
  id: string
  role: 'user' | 'assistant'
  content: string
  turn_index: number
  intent: TurnIntent | null
  is_summary: boolean
  created_at: string
  citations?: Citation[] // assistant turns
  attribution_flags?: AttributionFlag[] // assistant turns
  output?: {             // assistant turns that produced a saved Output
    id: string
    label: string
    is_permanent: boolean
    expires_at: string | null
  }
}

export interface ConversationMessages {
  conversation_id: string
  title: string | null
  sources?: SourceChoice | null // the conversation's saved source choice
  messages: ConversationTurn[]
}

export interface QueryRequest {
  question: string
  conversation_id?: string
  document_ids?: string[]
  sources?: SourceChoice
}

export interface QueryResult {
  status: string
  intent?: string
  conversation_id?: string // continue this conversation with follow-ups
  requires_confirmation?: boolean
  message?: string
  output_id?: string // set when the request generated an output
  // Set on the normal query path: the full answer, as a fallback for when the
  // WebSocket stream was missed.
  query_id?: string
  answer?: string
  citations?: Citation[]
  // Sentences the attribution post-check flagged for review
  attribution_flags?: AttributionFlag[]
  // The sources actually used, and a note if they differ from the request
  // (e.g. no documents uploaded yet).
  sources?: SourceChoice
  sources_note?: string | null
  has_documents?: boolean
}

// GET /outputs list item
export interface Output {
  id: string
  title: string
  output_type: string
  format: string
  status: string
  is_permanent: boolean
  expires_at: string | null
  is_expired: boolean
  created_at: string
}

// GET /outputs/{id} - adds the full text and its citations
export interface OutputDetail extends Output {
  content: string
  citations: Citation[]
  attribution_flags?: AttributionFlag[]
  // Sources searched: 'law' | 'documents' | 'both'; null for older outputs
  sources?: string | null
}

export interface UsageStats {
  queries_today: number
  queries_month: number
  documents_count: number
  storage_bytes: number
  plan: string
  limits: {
    queries_per_day: number
    queries_per_month: number
    max_documents: number | null // null: no defined limit (free plan)
    storage_limit_mb: number
  }
}

// Which sources a question is answered from
export type SourceChoice = 'law' | 'documents' | 'both'

export interface Citation {
  // Referenced answers cite by id: "L1" (law library) or "D1" (user document).
  // Older answers have no id and use [Document: ...] marks instead.
  id?: string
  source?: 'law' | 'documents'
  // Document citations. document_id is absent when the backend couldn't match
  // the mark to a retrieved chunk.
  document_id?: string | null
  filename?: string
  page_number?: number
  chunk_index?: number
  text?: string
  // Set when the cited document has since been archived or deleted: show the
  // label with this status and open nothing. A deleted one has no text.
  document_status?: 'archived' | 'deleted'
  // Law citations. url is null when the link isn't verified ok: show the
  // reference without a link, never a broken one.
  reference?: string
  url?: string | null
  publisher?: string
  title?: string
  heading?: string | null
  link_status?: string | null
}

export interface IntegrationState {
  connected: boolean
  available: boolean
}

export interface IntegrationStatus {
  gmail: IntegrationState
  drive: IntegrationState
}

export type WsEvent =
  | { event: 'orchestrator_progress'; step: string; intent?: string }
  | { event: 'query_token'; token: string; query_id: string }
  | { event: 'query_complete'; query_id: string; citations: Citation[]; answer?: string }
  // Output Generation Agent path (summaries, briefings): no token stream;
  // output_ready is its completion event instead of query_complete.
  | { event: 'output_progress'; step: string; output_type?: string }
  | {
      event: 'output_ready'
      output_id: string
      output_type_label: string
      is_permanent: boolean
      expires_at: string | null
      content: string
      citations: Citation[]
      attribution_flags?: AttributionFlag[]
    }
