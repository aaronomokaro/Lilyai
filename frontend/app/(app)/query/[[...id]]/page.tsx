'use client'

import { useState, useRef, useEffect } from 'react'
import { useRouter, useParams } from 'next/navigation'
import { Icon } from '@/components/ui/Icon'
import { Seal } from '@/components/ui/Seal'
import { DocThumb } from '@/components/ui/DocThumb'
import { CitationMark, CitedText, SourceRow } from '@/components/ui/CitationMark'
import { SOURCES_DIFFER_NOTE, sourcesDiffer } from '@/lib/sourcesDiffer'
import { AttributionNote } from '@/components/ui/AttributionNote'
import type { AttributionFlag } from '@/lib/attribution'
import { useStreamStore, type ReadyOutput } from '@/stores/streamStore'
import { useProgressStore } from '@/stores/progressStore'
import { documents as docsApi, queries as queriesApi, outputs as outputsApi, conversations as conversationsApi } from '@/lib/api'
import { useConversationStore } from '@/stores/conversationStore'
import { formatDateTime } from '@/lib/datetime'
import { sourceAvailability, type DocsLoad } from '@/lib/sourcePicker'
import type { Document, Citation, ConversationTurn, SourceChoice } from '@/types/api'

// The source selector above the question box
const SOURCE_OPTIONS: { value: SourceChoice; label: string }[] = [
  { value: 'law',       label: 'UK tax law' },
  { value: 'documents', label: 'My documents' },
  { value: 'both',      label: 'Both' },
]

const STEP_LABELS: Record<string, string> = {
  classified:            'Intent classified',
  running_query:         'Retrieving sources…',
  running_risk_analysis: 'Analysing risks…',
  generating_output:     'Generating output…',
  formatting:            'Formatting output…',
  extracting_clauses:    'Extracting clauses…',
  comparing_versions:    'Comparing versions…',
  aggregating_data:      'Aggregating data…',
  generating_references: 'Building reference list…',
}

interface Message {
  role: 'user' | 'ai'
  text?: string
  citations?: Citation[]
  // Sentences the attribution post-check flagged for review
  attributionFlags?: AttributionFlag[]
  confirm?: boolean
  // Shown under the answer when the sources used differ from those chosen
  // (e.g. "Both" with no documents uploaded yet)
  note?: string
  // Set when the answer is a generated output (summary, briefing): its text is
  // the message text, and a copy is saved in Outputs under this id.
  output?: Omit<ReadyOutput, 'content' | 'citations' | 'attributionFlags'>
}

// An output's text, rendered as the chat answer, plus its saved-copy details.
function outputMessage(o: ReadyOutput): Message {
  return {
    role: 'ai',
    text: o.content,
    citations: o.citations,
    attributionFlags: o.attributionFlags,
    output: { id: o.id, label: o.label, isPermanent: o.isPermanent, expiresAt: o.expiresAt },
  }
}

// A saved turn as a chat message. Every path (query, output, risk analysis,
// extraction, comparison, aggregation, references) is stored the same way, so
// one mapping reopens them all: text + citations, plus the Outputs link for
// output turns.
function turnMessage(t: ConversationTurn): Message {
  if (t.role === 'user') return { role: 'user', text: t.content }
  return {
    role: 'ai',
    text: t.content,
    citations: t.citations ?? [],
    attributionFlags: t.attribution_flags ?? [],
    output: t.output && {
      id: t.output.id, label: t.output.label,
      isPermanent: t.output.is_permanent, expiresAt: t.output.expires_at,
    },
  }
}

const formatExpiry = formatDateTime

function errMsg(e: unknown) {
  return e instanceof Error ? e.message : 'Something went wrong'
}

function ContextDoc({ doc, active, onToggle, onClick }: { doc: Document; active: boolean; onToggle: () => void; onClick: () => void }) {
  return (
    <div className={`ctx-doc${active ? '' : ' off'}`}>
      <div className="cd-thumb" onClick={onClick} style={{ cursor: 'pointer' }}>
        <DocThumb kind={doc.doc_type ?? doc.file_type} status={doc.status} tall />
      </div>
      <div className="cd-main" onClick={onClick} style={{ cursor: 'pointer' }}>
        <div className="cd-title">{doc.filename}</div>
        <div className="cd-meta">{(doc.doc_type ?? doc.file_type).toUpperCase()} · {doc.page_count ? `${doc.page_count} pp` : '—'}</div>
      </div>
      <div className={`ctx-toggle${active ? ' on' : ''}`} onClick={onToggle} />
    </div>
  )
}

export default function QueryPage() {
  const router = useRouter()
  // /query is a new conversation; /query/<id> reopens one.
  const params = useParams<{ id?: string[] }>()
  const routeId = params.id?.[0]
  const [availableDocs, setAvailableDocs] = useState<Document[]>([])
  const [activeDocs, setActiveDocs] = useState<Set<string>>(new Set())
  const [messages, setMessages] = useState<Message[]>([])
  const [draft, setDraft] = useState('')
  const [submitting, setSubmitting] = useState(false)
  const [conversationId, setConversationId] = useState<string | undefined>()
  const [loadingHistory, setLoadingHistory] = useState(false)
  const [historyError, setHistoryError] = useState<string | null>(null)
  // The user's source choice; null = not chosen, so the default applies
  // ("Both" with documents, "UK tax law" without). Restored from the
  // conversation when one is reopened, so follow-ups keep it.
  const [sources, setSources] = useState<SourceChoice | null>(null)
  const [docsLoad, setDocsLoad] = useState<DocsLoad>('loading')
  // Bumped by "Retry" to load the documents list again.
  const [docsAttempt, setDocsAttempt] = useState(0)
  // The conversation whose messages are on screen (undefined = new). Lets the
  // route effect tell "URL caught up with the conversation we just started"
  // apart from "user opened a different conversation".
  const shownIdRef = useRef<string | undefined>(undefined)
  // Bumped on every conversation switch, so a request still in flight for the
  // previous conversation doesn't write into the new one.
  const epochRef = useRef(0)
  const conversationsChanged = useConversationStore(s => s.changed)
  const taRef = useRef<HTMLTextAreaElement>(null)
  const convRef = useRef<HTMLDivElement>(null)

  const { tokens, isStreaming, citations, output, clear: clearStream, settle: settleStream } = useStreamStore()
  const { step, clear: clearProgress } = useProgressStore()

  // Load ready documents for context panel
  // A failure is kept as 'error', not treated as "no documents".
  useEffect(() => {
    let cancelled = false
    setDocsLoad('loading')
    docsApi.list().then(all => {
      if (cancelled) return
      const ready = all.filter(d => d.status === 'ready')
      setAvailableDocs(ready)
      setActiveDocs(new Set(ready.map(d => d.id)))
      setDocsLoad('loaded')
    }).catch(() => {
      if (!cancelled) setDocsLoad('error')
    })
    return () => { cancelled = true }
  }, [docsAttempt])

  // Load the conversation in the URL, or reset for a new one ("New query").
  useEffect(() => {
    if (routeId === shownIdRef.current) return
    shownIdRef.current = routeId
    const epoch = ++epochRef.current

    clearStream()
    clearProgress()
    setSubmitting(false)
    setDraft('')
    setHistoryError(null)
    setConversationId(routeId)
    setMessages([])
    setSources(null)

    if (!routeId) { setLoadingHistory(false); return }

    setLoadingHistory(true)
    conversationsApi.messages(routeId)
      .then(r => {
        if (epoch !== epochRef.current) return
        setMessages(r.messages.map(turnMessage))
        setSources(r.sources ?? null)
      })
      .catch(e => {
        if (epoch !== epochRef.current) return
        setHistoryError(/^API 404/.test(errMsg(e)) ? 'This conversation could not be found.' : 'Could not load this conversation. Please try again.')
      })
      .finally(() => { if (epoch === epochRef.current) setLoadingHistory(false) })
  }, [routeId, clearStream, clearProgress])

  // Scroll to bottom when new content arrives
  useEffect(() => {
    if (convRef.current) convRef.current.scrollTop = convRef.current.scrollHeight
  }, [messages, tokens])

  // When streaming completes, commit the AI message
  useEffect(() => {
    if (!isStreaming && tokens) {
      setMessages(prev => {
        const last = prev[prev.length - 1]
        if (last?.role === 'ai' && !last.text) {
          return [...prev.slice(0, -1), { role: 'ai', text: tokens, citations }]
        }
        return prev
      })
      clearStream()
      clearProgress()
      setSubmitting(false)
    }
  }, [isStreaming, tokens, citations, clearStream, clearProgress])

  // Output path (summary/briefing): output_ready carries the full text, which
  // replaces the placeholder as the answer; then re-enable the input.
  useEffect(() => {
    if (!output) return
    setMessages(prev => {
      const last = prev[prev.length - 1]
      if (last?.role === 'ai' && !last.text) {
        return [...prev.slice(0, -1), outputMessage(output)]
      }
      return prev
    })
    clearStream()
    clearProgress()
    setSubmitting(false)
  }, [output, clearStream, clearProgress])

  async function send() {
    const text = draft.trim()
    if (!text || composerLocked) return
    const epoch = epochRef.current

    clearStream()
    clearProgress()
    setDraft('')
    if (taRef.current) taRef.current.style.height = 'auto'

    setMessages(prev => [
      ...prev,
      { role: 'user', text },
      { role: 'ai' }, // placeholder while streaming
    ])
    setSubmitting(true)

    try {
      const result = await queriesApi.ask({
        question: text,
        conversation_id: conversationId,
        document_ids: Array.from(activeDocs),
        sources: selectedSources,
      })
      // The user opened another conversation while this was running.
      if (epoch !== epochRef.current) return

      // First answer of a new conversation: keep its id so follow-ups continue
      // it, and move the URL to /query/<id> without remounting the page.
      if (result.conversation_id && result.conversation_id !== conversationId) {
        setConversationId(result.conversation_id)
        shownIdRef.current = result.conversation_id
        window.history.replaceState(null, '', `/query/${result.conversation_id}`)
      }
      // New title / last-activity order for the sidebar's Recent list.
      conversationsChanged()

      // The backend may answer from different sources than chosen (no
      // documents yet): show its note under the answer once it is in.
      const note = result.sources_note ?? undefined
      if (note) {
        setMessages(prev => {
          const last = prev[prev.length - 1]
          return last?.role === 'ai' && last.text ? [...prev.slice(0, -1), { ...last, note }] : prev
        })
      }

      if (result.requires_confirmation) {
        setMessages(prev => [
          ...prev.slice(0, -1),
          { role: 'ai', text: result.message, confirm: true },
        ])
        setSubmitting(false)
        return
      }

      // Output path: the backend responds only after the output is stored. If
      // output_ready already filled the answer this is a no-op; if it was
      // missed (socket down), fetch the stored output and show it instead.
      if (result.intent === 'generate_output') {
        let fallback: Message = { role: 'ai', text: 'The output was generated and saved to Outputs.' }
        if (result.output_id) {
          try {
            const o = await outputsApi.get(result.output_id)
            fallback = outputMessage({
              id: o.id, label: o.title, isPermanent: o.is_permanent,
              expiresAt: o.expires_at, content: o.content, citations: o.citations,
              attributionFlags: o.attribution_flags ?? [],
            })
          } catch {}
        }
        if (epoch !== epochRef.current) return
        setMessages(prev => {
          const last = prev[prev.length - 1]
          return last?.role === 'ai' && !last.text ? [...prev.slice(0, -1), fallback] : prev
        })
        clearProgress()
        setSubmitting(false)
        return
      }

      // Normal answers stream via WebSocket (handled in the effect above). The
      // backend responds only after the answer is complete, so if the stream
      // hasn't already filled the placeholder, show the answer from the response.
      if (result.answer !== undefined) {
        const attributionFlags = result.attribution_flags ?? []
        const answer: Message = { role: 'ai', text: result.answer, citations: result.citations ?? [], note, attributionFlags }
        setMessages(prev => {
          const last = prev[prev.length - 1]
          if (last?.role !== 'ai') return prev
          // Streamed already: add the post-check result to it.
          return [...prev.slice(0, -1), last.text ? { ...last, attributionFlags } : answer]
        })
        if (result.query_id) settleStream(result.query_id)
        else clearStream()
        clearProgress()
        setSubmitting(false)
      }
    } catch (e) {
      if (epoch !== epochRef.current) return
      setMessages(prev => [
        ...prev.slice(0, -1),
        { role: 'ai', text: `Error: ${errMsg(e)}` },
      ])
      setSubmitting(false)
    }
  }

  function onKey(e: React.KeyboardEvent<HTMLTextAreaElement>) {
    if (e.key === 'Enter' && !e.shiftKey) { e.preventDefault(); send() }
  }

  function onInput(e: React.FormEvent<HTMLTextAreaElement>) {
    const el = e.currentTarget
    setDraft(el.value)
    el.style.height = 'auto'
    el.style.height = Math.min(el.scrollHeight, 140) + 'px'
  }

  function toggleDoc(id: string) {
    setActiveDocs(prev => {
      const next = new Set(prev)
      if (next.has(id)) next.delete(id)
      else next.add(id)
      return next
    })
  }

  // No asking while a conversation is loading, or into one that failed to load.
  const composerLocked = submitting || loadingHistory || !!historyError

  const activeCount = activeDocs.size
  const readyDocs = availableDocs.filter(d => d.status === 'ready')
  // Without documents (or if they couldn't be loaded) only "UK tax law" is
  // available, whatever was saved.
  const availability = sourceAvailability(docsLoad, readyDocs.length)
  const hasDocs = availability.documentsSelectable
  const selectedSources: SourceChoice = !hasDocs ? 'law' : (sources ?? 'both')

  return (
    <div className="query-wrap">
      {/* context panel */}
      <div className="ctx-panel">
        <div className="ctx-head">
          <div className="eyebrow">In context</div>
          <div className="ctx-coll" style={{ marginTop: 10 }}>
            <Icon name="collections" style={{ width: 18, height: 18, color: 'var(--accent)' }} />
            All documents
          </div>
          <div className="ctx-sub">{activeCount} of {readyDocs.length} document{readyDocs.length !== 1 ? 's' : ''} active</div>
        </div>

        <div className="ctx-scroll">
          {readyDocs.length === 0 ? (
            <div style={{ padding: '20px 12px', textAlign: 'center' }}>
              <Icon name="library" style={{ width: 22, height: 22, color: 'var(--ink-ghost)', margin: '0 auto 10px', display: 'block' }} />
              <div style={{ fontSize: 12, color: 'var(--ink-faint)' }}>No ready documents.<br />Upload files in the Library.</div>
            </div>
          ) : readyDocs.map(doc => (
            <ContextDoc
              key={doc.id}
              doc={doc}
              active={activeDocs.has(doc.id)}
              onToggle={() => toggleDoc(doc.id)}
              onClick={() => router.push(`/documents/${doc.id}`)}
            />
          ))}
        </div>

        <div className="ctx-foot">
          <button className="btn ghost sm" onClick={() => router.push('/documents')}>
            <Icon name="plus" /> Add documents
          </button>
        </div>
      </div>

      {/* answer panel */}
      <div className="answer-panel">
        <div className="conv" ref={convRef}>
          <div className="conv-inner">
            {loadingHistory ? (
              <div style={{ textAlign: 'center', paddingTop: 72, fontFamily: 'var(--mono)', fontSize: 12, color: 'var(--ink-faint)' }}>
                Loading conversation…
              </div>
            ) : historyError ? (
              <div style={{ textAlign: 'center', paddingTop: 72, color: 'var(--ink-faint)' }}>
                <p style={{ fontSize: 15, fontWeight: 600, color: 'var(--ink)' }}>{historyError}</p>
                <p style={{ fontSize: 13.5, marginTop: 8 }}>
                  <span className="link" style={{ cursor: 'pointer' }} onClick={() => router.push('/query')}>Start a new query →</span>
                </p>
              </div>
            ) : messages.length === 0 ? (
              <div style={{ textAlign: 'center', paddingTop: 72, color: 'var(--ink-faint)' }}>
                <div style={{ display: 'inline-flex' }}><Seal size={44} /></div>
                <p style={{ fontSize: 17, marginTop: 20, fontWeight: 600, color: 'var(--ink)' }}>
                  {selectedSources === 'law' ? 'Ask a question about UK tax law'
                    : selectedSources === 'documents' ? 'Ask a question about your documents'
                    : 'Ask about UK tax law and your documents'}
                </p>
                <p style={{ fontSize: 13.5, marginTop: 6 }}>
                  Every answer cites the passages it draws from.
                </p>
              </div>
            ) : messages.map((m, i) => (
              m.role === 'user' ? (
                <div key={i} className="msg-user">
                  <div className="ulabel">You asked</div>
                  <div className="utext">{m.text}</div>
                </div>
              ) : (
                <div key={i} className="msg-ai">
                  <div className="ai-label">
                    <Seal size={22} />
                    <span className="ai-name">LilyAI</span>
                    {i === messages.length - 1 && (isStreaming || submitting) ? (
                      <span className="ai-state">
                        <span className="dot busy" />
                        {step ? (STEP_LABELS[step] ?? step) : 'Thinking…'}
                      </span>
                    ) : m.output ? (
                      <span className="ai-state" style={{ color: 'var(--ink-faint)' }}>{m.output.label}</span>
                    ) : m.text && !m.confirm ? (
                      <span className="ai-state" style={{ color: 'var(--ink-faint)' }}>
                        {m.citations?.length ? `Answered from ${m.citations.length} passage${m.citations.length !== 1 ? 's' : ''}` : 'Answered'}
                      </span>
                    ) : null}
                  </div>

                  {m.confirm ? (
                    <div className="confirm-callout">
                      <div className="cc-title"><Icon name="bolt" /> Confirmation required</div>
                      <div className="cc-body">{m.text}</div>
                    </div>
                  ) : (
                    <>
                      <div className="answer-text">
                        {i === messages.length - 1 && (isStreaming || (!m.text && submitting)) ? (
                          <p>
                            <CitationMark text={tokens} citations={[]} />
                            {isStreaming && <span className="stream-cur" />}
                          </p>
                        ) : m.text ? (
                          <CitedText text={m.text} citations={m.citations ?? []} />
                        ) : (
                          <p><span className="stream-cur" /></p>
                        )}
                      </div>

                      {m.text && sourcesDiffer(m.text) && !(i === messages.length - 1 && isStreaming) && (
                        <div className="sources-differ" role="note">{SOURCES_DIFFER_NOTE}</div>
                      )}

                      {m.text && !(i === messages.length - 1 && isStreaming) && (
                        <AttributionNote flags={m.attributionFlags} citations={m.citations ?? []} />
                      )}

                      {m.text && m.citations && m.citations.length > 0 && (
                        <div className="sources">
                          <div className="s-title">Sources</div>
                          {m.citations.map((c, ci) => (
                            <SourceRow key={ci} c={c} n={ci + 1} onOpen={id => router.push(`/documents/${id}`)} />
                          ))}
                        </div>
                      )}

                      {m.note && <div className="answer-note">{m.note}</div>}

                      {m.output && (
                        <div style={{ marginTop: 14, display: 'flex', alignItems: 'center', gap: 8, fontSize: 12.5, color: 'var(--ink-faint)' }}>
                          <Icon name="outputs" style={{ width: 14, height: 14 }} />
                          <span>
                            Saved to Outputs
                            {m.output.isPermanent
                              ? ' permanently'
                              : m.output.expiresAt && formatExpiry(m.output.expiresAt)
                                ? ` · available until ${formatExpiry(m.output.expiresAt)}`
                                : ''}
                            {' · '}
                          </span>
                          <a
                            href={`/outputs/${m.output.id}`}
                            style={{ color: 'var(--accent)' }}
                            onClick={(e) => { e.preventDefault(); router.push(`/outputs/${m.output!.id}`) }}
                          >
                            Open in Outputs →
                          </a>
                        </div>
                      )}
                    </>
                  )}
                </div>
              )
            ))}
          </div>
        </div>

        <div className="composer-wrap">
          <div className="composer">
            <div className="source-picker">
              <span className="sp-label">Answer from</span>
              <div className="seg sources-seg" role="radiogroup" aria-label="Answer from">
                {SOURCE_OPTIONS.map(o => {
                  const unavailable = o.value !== 'law' && !hasDocs
                  return (
                    <button
                      key={o.value}
                      type="button"
                      role="radio"
                      aria-checked={selectedSources === o.value}
                      className={selectedSources === o.value ? 'on' : ''}
                      disabled={unavailable || composerLocked}
                      title={unavailable ? availability.hint ?? undefined : undefined}
                      onClick={() => setSources(o.value)}
                    >
                      {o.label}
                    </button>
                  )
                })}
              </div>
              {availability.hint && (
                availability.isError ? (
                  <span className="sp-hint sp-error" role="alert">
                    {availability.hint}.{' '}
                    <button type="button" className="sp-retry" onClick={() => setDocsAttempt(n => n + 1)}>
                      Retry
                    </button>
                  </span>
                ) : (
                  <span className="sp-hint">{availability.hint}</span>
                )
              )}
            </div>
            <div className="composer-box">
              <textarea
                ref={taRef}
                rows={1}
                placeholder={selectedSources === 'law' ? 'Ask a question about UK tax law…'
                  : selectedSources === 'documents' ? 'Ask a question about your documents…'
                  : 'Ask about UK tax law or your documents…'}
                value={draft}
                onInput={onInput}
                onKeyDown={onKey}
                disabled={composerLocked}
              />
              <button className="send-btn" disabled={!draft.trim() || composerLocked} onClick={send}>
                <Icon name="send" />
              </button>
            </div>
            <div className="composer-hint">
              <span>Answers cite the passages they draw from.</span>
              <span>
                <span className="kbd">↵</span> to send · <span className="kbd">⇧↵</span> new line
              </span>
            </div>
          </div>
        </div>
      </div>
    </div>
  )
}
