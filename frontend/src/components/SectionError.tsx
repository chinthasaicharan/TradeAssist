/**
 * Compact per-section error strip — shown only inside the section whose data
 * failed to load. Muted styling so one failed section doesn't dominate the
 * page; optional retry for transient failures (Yahoo rate-limits etc.).
 */
export function SectionError({ label, message, onRetry }: {
  label: string
  message: string
  onRetry?: () => void
}) {
  return (
    <div className="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-white/[0.07] bg-white/[0.03] px-4 py-2.5">
      <p className="text-xs text-zinc-500 min-w-0">
        <span className="font-medium text-zinc-300">{label}</span> — {message}
      </p>
      {onRetry && (
        <button
          onClick={onRetry}
          className="shrink-0 text-xs px-2.5 py-1 bg-white/[0.06] hover:bg-white/[0.1] text-zinc-300 rounded-lg transition-colors"
        >
          Retry
        </button>
      )}
    </div>
  )
}
