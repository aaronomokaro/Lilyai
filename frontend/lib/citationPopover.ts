// Open/close behaviour of an in-text citation preview, kept free of React and
// the DOM so it can be tested on its own (see citationPopover.test.ts).
//
//  - pointer over the mark or the preview, or keyboard focus: open
//  - pointer leaves / focus leaves: close after CLOSE_DELAY_MS, cancelled if
//    the pointer or focus comes back (e.g. moving from the number to the
//    preview, or tabbing to the link inside it)
//  - click on the number: pin it open; click again, click outside or Escape:
//    close and unpin

export const CLOSE_DELAY_MS = 300

export interface PopoverState {
  open: boolean
  pinned: boolean
}

export interface Timers {
  set: (fn: () => void, ms: number) => unknown
  clear: (handle: unknown) => void
}

const realTimers: Timers = {
  set: (fn, ms) => setTimeout(fn, ms),
  clear: handle => clearTimeout(handle as ReturnType<typeof setTimeout>),
}

export class PopoverController {
  state: PopoverState = { open: false, pinned: false }
  private timer: unknown = null
  private readonly onChange: (s: PopoverState) => void
  private readonly timers: Timers
  private readonly delayMs: number

  constructor(
    onChange: (s: PopoverState) => void,
    timers: Timers = realTimers,
    delayMs: number = CLOSE_DELAY_MS,
  ) {
    this.onChange = onChange
    this.timers = timers
    this.delayMs = delayMs
  }

  /** Pointer entered the mark or the preview, or the mark got focus. */
  enter(): void {
    this.cancelClose()
    this.set({ open: true })
  }

  /** Pointer or focus left. A pinned preview stays open. */
  leave(): void {
    if (this.state.pinned || !this.state.open) return
    this.cancelClose()
    this.timer = this.timers.set(() => {
      this.timer = null
      this.set({ open: false })
    }, this.delayMs)
  }

  /** Click (or Enter/Space) on the citation number: pin, or unpin and close. */
  toggle(): void {
    this.cancelClose()
    if (this.state.pinned) this.set({ open: false, pinned: false })
    else this.set({ open: true, pinned: true })
  }

  /** Escape, or a click outside: close now, pinned or not. */
  dismiss(): void {
    this.cancelClose()
    if (this.state.open || this.state.pinned) this.set({ open: false, pinned: false })
  }

  /** Unmounting: drop any pending close. */
  dispose(): void {
    this.cancelClose()
  }

  private cancelClose(): void {
    if (this.timer !== null) {
      this.timers.clear(this.timer)
      this.timer = null
    }
  }

  private set(patch: Partial<PopoverState>): void {
    const next = { ...this.state, ...patch }
    if (next.open === this.state.open && next.pinned === this.state.pinned) return
    this.state = next
    this.onChange(next)
  }
}
