'use client'

import { useEffect, useState } from 'react'
import Link from 'next/link'
import { usePathname } from 'next/navigation'
import { Icon } from '@/components/ui/Icon'
import { Seal, Wordmark } from '@/components/ui/Seal'
import { conversations as conversationsApi } from '@/lib/api'
import { parseUtc } from '@/lib/datetime'
import { useConversationStore } from '@/stores/conversationStore'
import type { Conversation } from '@/types/api'

const RECENT_LIMIT = 30

// "Today", "Yesterday", else "3 Nov" (or "3 Nov 2025" in another year).
function relativeDay(iso: string): string {
  const d = parseUtc(iso)
  if (isNaN(d.getTime())) return ''
  const startOf = (x: Date) => new Date(x.getFullYear(), x.getMonth(), x.getDate()).getTime()
  const days = Math.round((startOf(new Date()) - startOf(d)) / 86_400_000)
  if (days <= 0) return 'Today'
  if (days === 1) return 'Yesterday'
  const sameYear = d.getFullYear() === new Date().getFullYear()
  return d.toLocaleDateString('en-GB', { day: 'numeric', month: 'short', ...(sameYear ? {} : { year: 'numeric' }) })
}

const MAIN_NAV = [
  { href: '/dashboard',     label: 'Dashboard',    icon: 'dashboard' },
  { href: '/documents',     label: 'Library',      icon: 'library'   },
  { href: '/query',         label: 'Ask LilyAI',   icon: 'ask'       },
]

const BOTTOM_NAV = [
  { href: '/outputs',       label: 'Outputs',      icon: 'outputs'      },
  { href: '/integrations',  label: 'Integrations', icon: 'integrations' },
  { href: '/settings',      label: 'Settings',     icon: 'settings'     },
]

interface SidebarProps {
  userName?: string
  orgName?: string
  initials?: string
}

export function Sidebar({ userName = 'User', orgName = '', initials = 'U' }: SidebarProps) {
  const pathname = usePathname()
  const version = useConversationStore(s => s.version)
  const [recent, setRecent] = useState<Conversation[]>([])

  // Refetch on mount and whenever a conversation is created or continued.
  useEffect(() => {
    let cancelled = false
    conversationsApi.list()
      .then(list => { if (!cancelled) setRecent(list.slice(0, RECENT_LIMIT)) })
      .catch(() => {})
    return () => { cancelled = true }
  }, [version])

  const isActive = (href: string) => pathname === href || pathname.startsWith(href + '/')
  // Ask LilyAI is active only for a new query; an open conversation highlights its Recent entry.
  const isNavActive = (href: string) => href === '/query' ? pathname === '/query' : isActive(href)

  return (
    <aside className="sidebar">
      <div className="brand">
        <Seal size={26} />
        <Wordmark />
      </div>

      <nav className="nav">
        <div className="nav-label">Workspace</div>
        {MAIN_NAV.map(item => (
          <Link
            key={item.href}
            href={item.href}
            className={`nav-item${isNavActive(item.href) ? ' active' : ''}`}
          >
            <Icon name={item.icon} />
            <span>{item.label}</span>
          </Link>
        ))}
      </nav>

      {recent.length > 0 && (
        <nav className="nav recent">
          <div className="nav-label">Recent</div>
          {recent.map(c => {
            const href = `/query/${c.id}`
            return (
              <Link
                key={c.id}
                href={href}
                className={`recent-item${pathname === href ? ' active' : ''}`}
                title={c.title}
              >
                <span className="ri-title">{c.title}</span>
                <span className="ri-date">{relativeDay(c.updated_at)}</span>
              </Link>
            )
          })}
        </nav>
      )}

      <div className="nav-foot">
        <nav className="nav">
          {BOTTOM_NAV.map(item => (
            <Link
              key={item.href}
              href={item.href}
              className={`nav-item${isActive(item.href) ? ' active' : ''}`}
            >
              <Icon name={item.icon} />
              <span>{item.label}</span>
            </Link>
          ))}
        </nav>
        <div className="nav-sep" />
        <div className="user-chip">
          <div className="avatar">{initials}</div>
          <div className="who">
            <div className="nm">{userName}</div>
            {orgName && <div className="pl">{orgName}</div>}
          </div>
        </div>
      </div>
    </aside>
  )
}
