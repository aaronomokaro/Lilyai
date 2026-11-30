// The file name for a downloaded output: its title and date, safe on every
// operating system, e.g. "Executive Briefing 2026-11-30.txt".
export function outputFilename(title: string, createdAt?: string | null): string {
  const safe = (title || 'Output')
    .replace(/[\\/:*?"<>|\u0000-\u001f]+/g, ' ')
    .replace(/\s+/g, ' ')
    .trim()
    .slice(0, 80) || 'Output'
  const date = createdAt && /^\d{4}-\d{2}-\d{2}/.test(createdAt) ? ` ${createdAt.slice(0, 10)}` : ''
  return `${safe}${date}.txt`
}
