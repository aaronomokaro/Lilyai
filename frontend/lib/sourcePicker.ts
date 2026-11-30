// What the "Answer from" picker can offer, given how loading the user's
// documents went. Kept free of React so it can be tested on its own.
//
// A failed load must not look like "no documents": the user may well have
// documents, so say the list couldn't be loaded instead of asking them to
// upload, and offer a retry.

export type DocsLoad = 'loading' | 'loaded' | 'error'

export const NO_DOCUMENTS_HINT = 'Upload documents to search them too'
export const DOCS_LOAD_ERROR = "Couldn't load your documents"

export interface SourceAvailability {
  // "My documents" and "Both" can be chosen.
  documentsSelectable: boolean
  // Shown next to the picker, if anything.
  hint: string | null
  // The hint is an error with a retry, not guidance.
  isError: boolean
}

export function sourceAvailability(load: DocsLoad, readyCount: number): SourceAvailability {
  if (load === 'error') {
    return { documentsSelectable: false, hint: DOCS_LOAD_ERROR, isError: true }
  }
  if (load === 'loading') {
    return { documentsSelectable: false, hint: null, isError: false }
  }
  const has = readyCount > 0
  return { documentsSelectable: has, hint: has ? null : NO_DOCUMENTS_HINT, isError: false }
}
