'use client'

import { useState, useEffect } from 'react'
import { useRouter, useParams } from 'next/navigation'
import { Icon } from '@/components/ui/Icon'
import { CitedText } from '@/components/ui/CitationMark'
import { outputs as outputsApi } from '@/lib/api'
import { formatDateTime } from '@/lib/datetime'
import type { OutputDetail } from '@/types/api'

// lib/api errors read "API <status>: <body>"
function apiStatus(e: unknown): number | null {
  const m = e instanceof Error ? e.message.match(/^API (\d{3})/) : null
  return m ? Number(m[1]) : null
}

export default function OutputDetailPage() {
  const router = useRouter()
  const params = useParams<{ id: string }>()
  const id = params.id

  const [output, setOutput] = useState<OutputDetail | null>(null)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState<string | null>(null)
  const [downloading, setDownloading] = useState(false)

  useEffect(() => {
    if (!id) return
    outputsApi.get(id)
      .then(setOutput)
      .catch(e => {
        const status = apiStatus(e)
        setError(
          status === 410 ? 'This output has expired. Free, Starter and Beta plan outputs are available for 24 hours.'
          : status === 404 ? 'Output not found.'
          : 'Could not load this output. Please try again.'
        )
      })
      .finally(() => setLoading(false))
  }, [id])

  async function handleDownload() {
    if (!output) return
    setDownloading(true)
    try {
      const { download_url } = await outputsApi.downloadUrl(output.id)
      window.location.assign(download_url)
    } catch {
      setError('Could not create a download link. Please try again.')
    } finally {
      setDownloading(false)
    }
  }

  const back = (
    <span className="link" onClick={() => router.push('/outputs')} style={{ cursor: 'pointer' }}>
      ← All outputs
    </span>
  )

  if (loading) {
    return (
      <div className="screen">
        <div className="screen-pad">
          <div className="empty"><div style={{ fontFamily: 'var(--mono)', fontSize: 12, color: 'var(--ink-faint)' }}>Loading…</div></div>
        </div>
      </div>
    )
  }

  if (!output) {
    return (
      <div className="screen">
        <div className="screen-pad fade-in">
          {back}
          <div className="empty" style={{ marginTop: 24 }}>
            <Icon name="outputs" style={{ width: 32, height: 32, margin: '0 auto 14px', display: 'block' }} />
            <div className="e-title">{error ?? 'Output not found.'}</div>
          </div>
        </div>
      </div>
    )
  }

  const created = formatDateTime(output.created_at)
  const expires = output.expires_at ? formatDateTime(output.expires_at) : null

  return (
    <div className="screen">
      <div className="screen-pad fade-in">
        {back}

        <div className="lib-head" style={{ marginTop: 16 }}>
          <div>
            <div className="eyebrow" style={{ marginBottom: 8 }}>Output</div>
            <h1 className="h-page">{output.title}</h1>
            <div style={{ fontFamily: 'var(--mono)', fontSize: 11.5, color: 'var(--ink-faint)', marginTop: 6 }}>
              {output.output_type}{created ? ` · ${created}` : ''}
              {output.is_permanent ? ' · saved permanently' : expires ? ` · available until ${expires}` : ''}
            </div>
          </div>
          <button className="btn ghost sm" onClick={handleDownload} disabled={downloading}>
            <Icon name="arrowUR" /> {downloading ? 'Preparing…' : 'Download .txt'}
          </button>
        </div>

        {error && <div style={{ color: 'var(--danger, #b42318)', fontSize: 13, marginBottom: 12 }}>{error}</div>}

        <div className="card" style={{ padding: '24px 28px' }}>
          <div className="answer-text">
            <CitedText text={output.content} citations={output.citations} />
          </div>

          {output.citations.length > 0 && (
            <div className="sources">
              <div className="s-title">Sources</div>
              {output.citations.map((c, ci) => (
                <div key={ci} className="src-row" onClick={() => c.document_id && router.push(`/documents/${c.document_id}`)}>
                  <span className="src-num">[{ci + 1}]</span>
                  <span className="src-title">{c.filename}</span>
                  <span className="src-loc">p.{c.page_number} §{c.chunk_index}</span>
                </div>
              ))}
            </div>
          )}
        </div>
      </div>
    </div>
  )
}
