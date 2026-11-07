// The backend sends naive UTC timestamps (no zone suffix); parse them as UTC.
export function parseUtc(iso: string): Date {
  return new Date(/[zZ]|[+-]\d\d:?\d\d$/.test(iso) ? iso : `${iso}Z`)
}

// Local date + time, or null if the timestamp can't be parsed.
export function formatDateTime(iso: string): string | null {
  const d = parseUtc(iso)
  return isNaN(d.getTime()) ? null : d.toLocaleString(undefined, { dateStyle: 'medium', timeStyle: 'short' })
}
