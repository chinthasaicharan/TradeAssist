import { useMemo, useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import {
  getFnoStatus, getFnoConfig, saveFnoConfig, deleteFnoConfig, connectFno, disconnectFno,
  getFnoExpiries, getFnoAnalysis, suggestFno, findFnoStrategies,
} from '../api'
import { useAuth } from '../AuthContext'
import type {
  FnoAnalysisResponse, FnoSuggestion, FnoStrikeRow, FnoFinderRow, FnoStrategy,
} from '../types'

// ── helpers ──────────────────────────────────────────────────────────────────
const fmtPrice = (v: number | null | undefined) =>
  v == null ? '—' : v.toLocaleString('en-IN', { maximumFractionDigits: 2 })

const fmtOI = (v: number | null | undefined) => {
  if (v == null) return '—'
  const a = Math.abs(v)
  const sign = v < 0 ? '-' : ''
  if (a >= 1e7) return `${sign}${(a / 1e7).toFixed(2)}Cr`
  if (a >= 1e5) return `${sign}${(a / 1e5).toFixed(1)}L`
  if (a >= 1e3) return `${sign}${(a / 1e3).toFixed(1)}K`
  return `${sign}${a}`
}

const SENTIMENT_STYLE: Record<string, string> = {
  'Strong Bullish': 'bg-emerald-500/15 text-emerald-300 ring-emerald-500/40',
  'Bullish':        'bg-emerald-500/10 text-emerald-400 ring-emerald-500/25',
  'Neutral':        'bg-white/[0.06] text-zinc-400 ring-white/[0.08]',
  'Bearish':        'bg-red-500/10 text-red-400 ring-red-500/25',
  'Strong Bearish': 'bg-red-500/15 text-red-300 ring-red-500/40',
}

const sentimentCls = (s: string | undefined) =>
  SENTIMENT_STYLE[s ?? ''] ?? SENTIMENT_STYLE['Neutral']

function apiError(e: unknown): string {
  const d = (e as { response?: { data?: { detail?: unknown } } })?.response?.data?.detail
  if (typeof d === 'string') return d
  return 'Something went wrong'
}

const OI_BAR_MAX = 24 // px bar length cap

function OiBar({ oi, change, maxOi }: { oi: number; change: number; maxOi: number }) {
  const w = Math.max(2, Math.min(OI_BAR_MAX, (oi / Math.max(1, maxOi)) * OI_BAR_MAX))
  const cw = Math.max(2, Math.min(OI_BAR_MAX, (Math.abs(change) / Math.max(1, maxOi)) * OI_BAR_MAX))
  return (
    <div className="flex flex-col items-end gap-0.5">
      <span className="text-[11px] tabular-nums text-zinc-300">{fmtOI(oi)}</span>
      <div className="flex items-center gap-1">
        <span className={`text-[10px] tabular-nums ${change > 0 ? 'text-emerald-400' : change < 0 ? 'text-red-400' : 'text-zinc-600'}`}>
          {change > 0 ? '+' : ''}{fmtOI(change)}
        </span>
        <div className={`h-1 rounded-full ${change > 0 ? 'bg-emerald-500/70' : change < 0 ? 'bg-red-500/70' : 'bg-zinc-600'}`}
             style={{ width: `${cw}px` }} />
      </div>
      <div className="h-0.5 w-full flex justify-end">
        <div className="h-0.5 rounded-full bg-zinc-600/60" style={{ width: `${w}px` }} />
      </div>
    </div>
  )
}

// ── chain table ──────────────────────────────────────────────────────────────
function ChainTable({ data }: { data: FnoAnalysisResponse }) {
  const rows: FnoStrikeRow[] = data.strikes
  const atmIdx = useMemo(() => {
    const ref = data.spot_est ?? data.max_pain
    if (ref == null) return Math.floor(rows.length / 2)
    let best = 0, bestD = Infinity
    rows.forEach((r, i) => {
      const d = Math.abs(r.strike - ref)
      if (d < bestD) { bestD = d; best = i }
    })
    return best
  }, [rows, data.spot_est, data.max_pain])

  const view = rows.slice(Math.max(0, atmIdx - 10), atmIdx + 11)
  const maxOi = Math.max(1, ...rows.map(r => Math.max(r.ce?.oi ?? 0, r.pe?.oi ?? 0)))

  if (!view.length) return <p className="text-xs text-zinc-600 py-6 text-center">No strikes in chain.</p>

  return (
    <div className="overflow-x-auto">
      <div className="min-w-[640px]">
        <div className="grid grid-cols-[1fr_5rem_6rem_5rem_1fr] gap-2 px-3 pb-1.5 text-[10px] font-semibold text-zinc-600 uppercase tracking-wider">
          <span className="text-right">Call OI (Δ OI)</span>
          <span className="text-right">CE LTP</span>
          <span className="text-center">Strike</span>
          <span className="text-left">PE LTP</span>
          <span>Put OI (Δ OI)</span>
        </div>
        <div className="space-y-0.5">
          {view.map(r => {
            const isAtm = r.strike === (data.spot_est ?? -1)
            return (
              <div key={r.strike}
                   className={`grid grid-cols-[1fr_5rem_6rem_5rem_1fr] gap-2 items-center px-3 py-1.5 rounded-lg text-xs ${
                     isAtm ? 'bg-brand-500/[0.08] ring-1 ring-inset ring-brand-500/25' : 'bg-white/[0.02]'
                   }`}>
                {/* calls — right aligned */}
                <div className="flex justify-end">
                  {r.ce ? <OiBar oi={r.ce.oi} change={r.ce.oi_change} maxOi={maxOi} /> : <span className="text-zinc-700">—</span>}
                </div>
                <span className="text-right tabular-nums text-zinc-200">{r.ce?.ltp != null ? fmtPrice(r.ce.ltp) : '—'}</span>
                <span className={`text-center font-mono font-semibold ${isAtm ? 'text-brand-300' : 'text-zinc-400'}`}>
                  {fmtPrice(r.strike)}
                </span>
                <span className="text-left tabular-nums text-zinc-200">{r.pe?.ltp != null ? fmtPrice(r.pe.ltp) : '—'}</span>
                {/* puts — left aligned */}
                {r.pe ? (
                  <div className="flex flex-col items-start gap-0.5">
                    <span className="text-[11px] tabular-nums text-zinc-300">{fmtOI(r.pe.oi)}</span>
                    <div className="flex items-center gap-1">
                      <div className={`h-1 rounded-full ${r.pe.oi_change > 0 ? 'bg-emerald-500/70' : r.pe.oi_change < 0 ? 'bg-red-500/70' : 'bg-zinc-600'}`}
                           style={{ width: `${Math.max(2, Math.min(OI_BAR_MAX, (Math.abs(r.pe.oi_change) / maxOi) * OI_BAR_MAX))}px` }} />
                      <span className={`text-[10px] tabular-nums ${r.pe.oi_change > 0 ? 'text-emerald-400' : r.pe.oi_change < 0 ? 'text-red-400' : 'text-zinc-600'}`}>
                        {r.pe.oi_change > 0 ? '+' : ''}{fmtOI(r.pe.oi_change)}
                      </span>
                    </div>
                    <div className="h-0.5">
                      <div className="h-0.5 rounded-full bg-zinc-600/60"
                           style={{ width: `${Math.max(2, Math.min(OI_BAR_MAX, (r.pe.oi / maxOi) * OI_BAR_MAX))}px` }} />
                    </div>
                  </div>
                ) : <span className="text-zinc-700">—</span>}
              </div>
            )
          })}
        </div>
      </div>
    </div>
  )
}

// ── per-account Kotak key config ─────────────────────────────────────────────
function AccountConfigCard() {
  const qc = useQueryClient()
  const { user } = useAuth()
  const [editing, setEditing] = useState(false)
  const [key, setKey] = useState('')
  const [env, setEnv] = useState('prod')
  const [showConnect, setShowConnect] = useState(false)
  const [mobile, setMobile] = useState('')
  const [ucc, setUcc] = useState('')
  const [totp, setTotp] = useState('')
  const [mpin, setMpin] = useState('')
  const [error, setError] = useState('')

  const { data: cfg } = useQuery({
    queryKey: ['fno-config'],
    queryFn: getFnoConfig,
    staleTime: 15_000,
  })

  const invalidate = () => {
    qc.invalidateQueries({ queryKey: ['fno-status'] })
    qc.invalidateQueries({ queryKey: ['fno-config'] })
  }

  const saveMut = useMutation({
    mutationFn: () => saveFnoConfig(key.trim(), env),
    onSuccess: () => {
      setError(''); setEditing(false); setKey(''); invalidate()
    },
    onError: (e) => setError(apiError(e)),
  })

  const delMut = useMutation({
    mutationFn: deleteFnoConfig,
    onSuccess: () => { setError(''); invalidate() },
    onError: (e) => setError(apiError(e)),
  })

  const connectMut = useMutation({
    mutationFn: () => connectFno(mobile, ucc, totp, mpin),
    onSuccess: () => { setError(''); setShowConnect(false); invalidate() },
    onError: (e) => setError(apiError(e)),
  })

  const discMut = useMutation({
    mutationFn: disconnectFno,
    onSuccess: () => { setError(''); invalidate() },
    onError: (e) => setError(apiError(e)),
  })

  const inputCls = 'w-full bg-zinc-950 border border-white/[0.1] rounded-lg px-3 py-2 text-sm text-white placeholder-zinc-600 focus:outline-none focus:border-brand-500/60'
  const selCls = 'bg-zinc-950 border border-white/[0.1] rounded-lg px-2.5 py-2 text-sm text-zinc-200 focus:outline-none focus:border-brand-500/60'

  // logged out — key is stored per account, so it needs a session
  if (!user) {
    return (
      <div className="panel p-5 space-y-3 max-w-2xl">
        <h2 className="text-sm font-semibold text-white">Kotak Neo — per-account setup</h2>
        <p className="text-xs text-zinc-500 leading-relaxed">
          Your Kotak Trade API consumer key is saved to <span className="text-zinc-300">your account</span> (not
          shared, not in code). Login with the <span className="text-zinc-300 font-semibold">Login button (top right)</span>,
          then come back here to paste your key.
        </p>
        <ol className="text-xs text-zinc-400 space-y-1.5 list-decimal list-inside leading-relaxed">
          <li>Open the <span className="text-zinc-200 font-semibold">NEO app → More → Trade API → Generate application</span> and copy the token.</li>
          <li>Login here, paste the token under <span className="text-zinc-200 font-semibold">Kotak API settings</span> — done.</li>
        </ol>
      </div>
    )
  }

  const hasKey = !!cfg?.has_key

  return (
    <div className="panel p-5 space-y-4 max-w-2xl">
      <div className="flex items-start justify-between gap-3 flex-wrap">
        <div>
          <h2 className="text-sm font-semibold text-white">Kotak API settings</h2>
          <p className="text-xs text-zinc-500 mt-1">
            Stored on your account ({user.username}) in the database — masked everywhere else.
          </p>
        </div>
        {hasKey && !editing && (
          <button className="text-xs font-semibold text-brand-400 hover:text-brand-300" onClick={() => setEditing(true)}>
            Replace key
          </button>
        )}
      </div>

      {hasKey && !editing && (
        <div className="bg-zinc-950/60 border border-white/[0.06] rounded-lg px-3.5 py-3 flex items-center justify-between gap-3 flex-wrap">
          <div className="text-xs space-y-0.5">
            <p className="text-zinc-300 font-mono">{cfg?.masked_key}</p>
            <p className="text-zinc-600">
              env: <span className="text-zinc-400">{cfg?.environment}</span>
              {cfg?.updated_at && <> · saved {new Date(cfg.updated_at).toLocaleDateString()}</>}
            </p>
          </div>
          <div className="flex items-center gap-2">
            {cfg?.logged_in && (
              <button onClick={() => delMut.mutate()}
                      className="text-[11px] text-zinc-500 hover:text-red-400 px-2 py-1 rounded-lg hover:bg-white/[0.06] transition-colors">
                Remove
              </button>
            )}
          </div>
        </div>
      )}

      {(editing || !hasKey) && (
        <div className="space-y-2.5">
          <div>
            <label className="block text-[11px] font-semibold text-zinc-500 uppercase tracking-wider mb-1.5">Consumer key</label>
            <input className={inputCls} placeholder="Token from NEO app → More → Trade API"
                   value={key} onChange={e => setKey(e.target.value)} spellCheck={false} />
          </div>
          <div>
            <label className="block text-[11px] font-semibold text-zinc-500 uppercase tracking-wider mb-1.5">Environment</label>
            <select className={selCls} value={env} onChange={e => setEnv(e.target.value)}>
              <option value="prod">prod</option>
              <option value="uat">uat</option>
            </select>
          </div>
          <div className="flex items-center gap-2">
            <button
              className="px-4 py-2 text-xs font-bold bg-brand-600 hover:bg-brand-500 text-white rounded-lg transition-colors disabled:opacity-50"
              disabled={key.trim().length < 8 || saveMut.isPending}
              onClick={() => saveMut.mutate()}
            >
              {saveMut.isPending ? 'Saving…' : hasKey ? 'Replace key' : 'Save key'}
            </button>
            {hasKey && editing && (
              <button className="text-xs text-zinc-400 hover:text-zinc-200 px-3 py-2 rounded-lg hover:bg-white/[0.06] transition-colors"
                      onClick={() => { setEditing(false); setKey(''); setError('') }}>
                Cancel
              </button>
            )}
          </div>
        </div>
      )}

      {hasKey && (
        <div className="border-t border-white/[0.06] pt-3.5 space-y-2.5">
          <div className="flex items-center justify-between gap-3 flex-wrap">
            <p className="text-xs text-zinc-400">
              Session: {cfg?.logged_in === false
                ? <span className="text-zinc-500">not connected</span>
                : <span className="text-zinc-300">status on the chip above</span>}
            </p>
            <button
              className="text-xs font-semibold text-brand-400 hover:text-brand-300"
              onClick={() => setShowConnect(v => !v)}
            >
              {showConnect ? 'Hide session login ▲' : 'Connect session (TOTP + MPIN) ▼'}
            </button>
          </div>
          {showConnect && (
            <div className="space-y-2.5">
              <div className="grid grid-cols-2 gap-2.5">
                <input className={inputCls} placeholder="Mobile (+91…)" value={mobile} onChange={e => setMobile(e.target.value)} />
                <input className={inputCls} placeholder="UCC (client code)" value={ucc} onChange={e => setUcc(e.target.value)} />
                <input className={inputCls} placeholder="TOTP (live 6-digit)" value={totp} onChange={e => setTotp(e.target.value)} />
                <input className={inputCls} placeholder="MPIN" type="password" value={mpin} onChange={e => setMpin(e.target.value)} />
              </div>
              <button
                className="px-4 py-2 text-xs font-bold bg-brand-600 hover:bg-brand-500 text-white rounded-lg transition-colors disabled:opacity-50"
                disabled={!mobile || !ucc || !totp || !mpin || connectMut.isPending}
                onClick={() => connectMut.mutate()}
              >
                {connectMut.isPending ? 'Connecting…' : 'Connect session'}
              </button>
              {connectMut.data && (
                <p className="text-xs text-emerald-400">Session connected — market data now runs through it.</p>
              )}
              {connectMut.isSuccess && (
                <button onClick={() => discMut.mutate()}
                        className="text-[11px] text-zinc-500 hover:text-zinc-300 px-2 py-1 rounded-lg hover:bg-white/[0.06] transition-colors">
                  Disconnect session
                </button>
              )}
              <p className="text-[10px] text-zinc-600">Credentials are used once for login and never stored.</p>
            </div>
          )}
        </div>
      )}

      {error && <p className="text-xs text-red-400 bg-red-950/60 border border-red-900/50 rounded-lg px-3 py-2">{error}</p>}
    </div>
  )
}

// ── AI suggestion cards ──────────────────────────────────────────────────────
function SuggestionCards({ s }: { s: FnoSuggestion }) {
  return (
    <div className="space-y-2.5">
      <div className="flex items-center gap-2 flex-wrap">
        <span className={`inline-flex items-center px-2 py-0.5 rounded-full text-xs font-semibold ring-1 ring-inset ${sentimentCls(s.bias)}`}>
          {s.bias === 'Bullish' || s.bias === 'Strong Bullish' ? '▲' : s.bias === 'Bearish' || s.bias === 'Strong Bearish' ? '▼' : '—'} {s.bias}
        </span>
        <span className="text-[11px] text-zinc-500">{s.confidence_pct}% confidence · via {s.provider}</span>
      </div>
      {s.summary && <p className="text-xs text-zinc-400 leading-relaxed">{s.summary}</p>}
      {s.trades.map((t, i) => (
        <div key={i} className="rounded-xl border border-white/[0.06] bg-zinc-950/60 p-3.5 space-y-2">
          <div className="flex items-center gap-2 flex-wrap">
            <span className={`text-xs font-bold px-2 py-0.5 rounded-md ring-1 ring-inset ${
              (t.action === 'BUY') === (t.option === 'CE')
                ? 'bg-emerald-500/10 text-emerald-400 ring-emerald-500/25'
                : 'bg-amber-500/10 text-amber-400 ring-amber-500/25'
            }`}>
              {t.action} {t.option}
            </span>
            <span className="text-sm font-semibold text-white tabular-nums">{typeof t.strike === 'number' ? fmtPrice(t.strike) : t.strike}</span>
            {t.horizon && <span className="text-[10px] text-zinc-600">{t.horizon}</span>}
          </div>
          <p className="text-xs text-zinc-300 leading-relaxed">{t.rationale}</p>
          <div className="grid grid-cols-1 sm:grid-cols-3 gap-1.5 text-[11px]">
            {t.target && <p className="text-emerald-400/90"><span className="text-zinc-600">Target:</span> {t.target}</p>}
            {t.invalidation && <p className="text-red-400/90"><span className="text-zinc-600">Invalidation:</span> {t.invalidation}</p>}
            {t.risk && <p className="text-amber-400/90"><span className="text-zinc-600">Risk:</span> {t.risk}</p>}
          </div>
        </div>
      ))}
      <p className="text-[10px] text-zinc-600">
        Educational analysis of option-chain positioning — not investment advice. Options carry unlimited risk; verify before trading.
      </p>
    </div>
  )
}

// ── strategy finder ──────────────────────────────────────────────────────────
function StrategyCard({ row }: { row: FnoFinderRow }) {
  const s: FnoStrategy | null = row.strategy ?? null
  return (
    <div className={`rounded-xl border p-3.5 space-y-2 ${
      row.error
        ? 'bg-white/[0.02] border-white/[0.06]'
        : s?.risk_level === 'unlimited'
          ? 'bg-amber-500/[0.04] border-amber-500/20'
          : 'bg-emerald-500/[0.04] border-emerald-500/15'
    }`}>
      <div className="flex items-center gap-2 flex-wrap">
        <span className="text-sm font-bold font-mono text-white">{row.underlying}</span>
        {row.sentiment && (
          <span className={`text-[11px] px-2 py-0.5 rounded-full ring-1 ring-inset font-semibold ${sentimentCls(row.sentiment)}`}>
            {row.sentiment} {(row.sentiment_score ?? 0) > 0 ? '+' : ''}{row.sentiment_score}
          </span>
        )}
        {row.spot != null && <span className="text-[11px] text-zinc-500 tabular-nums">spot {fmtPrice(row.spot)}</span>}
        <span className="ml-auto text-[10px] text-zinc-600 font-mono">{row.expiry}</span>
      </div>

      {row.error ? (
        <p className="text-xs text-red-400/90">{row.error}</p>
      ) : s ? (
        <>
          <div className="flex items-center gap-2 flex-wrap">
            <span className="text-sm font-semibold text-zinc-100">{s.name}</span>
            <span className="text-[10px] px-1.5 py-0.5 rounded bg-white/[0.06] text-zinc-400 font-semibold">{s.view}</span>
            {s.risk_level === 'unlimited' ? (
              <span className="text-[10px] px-1.5 py-0.5 rounded bg-amber-500/15 text-amber-300 ring-1 ring-inset ring-amber-500/30 font-bold">⚠ UNLIMITED RISK</span>
            ) : (
              <span className="text-[10px] px-1.5 py-0.5 rounded bg-emerald-500/10 text-emerald-400 ring-1 ring-inset ring-emerald-500/25 font-semibold">defined risk</span>
            )}
          </div>

          <div className="flex flex-wrap items-center gap-1.5 text-xs">
            {s.legs.map((l, i) => (
              <span key={i} className="inline-flex items-center gap-1">
                {i > 0 && <span className="text-zinc-600">+</span>}
                <span className={`px-1.5 py-0.5 rounded-md font-bold ring-1 ring-inset ${
                  l.action === 'BUY'
                    ? 'bg-emerald-500/10 text-emerald-400 ring-emerald-500/25'
                    : 'bg-amber-500/10 text-amber-400 ring-amber-500/25'
                }`}>
                  {l.action} {fmtPrice(l.strike)} {l.option} <span className="font-normal opacity-80">@ {l.ltp != null ? l.ltp.toFixed(2) : '—'}</span>
                </span>
              </span>
            ))}
          </div>

          <div className="grid grid-cols-2 sm:grid-cols-4 gap-1.5 text-[11px]">
            <p className="text-zinc-400">
              <span className="text-zinc-600">{(s.net_points ?? 0) >= 0 ? 'Credit' : 'Debit'}:</span>{' '}
              <span className="tabular-nums text-zinc-200">{Math.abs(s.net_points ?? 0).toFixed(2)} pts
                {s.net_rupees != null && <span className="text-zinc-500"> (₹{Math.abs(s.net_rupees).toLocaleString('en-IN')}/lot)</span>}
              </span>
            </p>
            <p className="text-zinc-400">
              <span className="text-zinc-600">Max profit:</span>{' '}
              <span className="tabular-nums text-emerald-400">{s.max_profit_points != null ? `${s.max_profit_points.toFixed(2)} pts` : 'unlimited'}</span>
            </p>
            <p className="text-zinc-400">
              <span className="text-zinc-600">Max loss:</span>{' '}
              <span className={`tabular-nums ${s.max_loss_points == null ? 'text-amber-400 font-bold' : 'text-red-400'}`}>
                {s.max_loss_points != null ? `${s.max_loss_points.toFixed(2)} pts` : 'UNLIMITED'}
              </span>
            </p>
            <p className="text-zinc-400">
              <span className="text-zinc-600">Breakeven:</span>{' '}
              <span className="tabular-nums text-zinc-200">
                {s.breakevens ? s.breakevens.map(b => fmtPrice(b)).join(' / ') : s.breakeven != null ? fmtPrice(s.breakeven) : '—'}
              </span>
            </p>
          </div>

          <p className="text-[11px] text-zinc-500 leading-relaxed">{s.rationale}</p>
          {row.lot_size != null && (
            <p className="text-[10px] text-zinc-600">lot size {row.lot_size} · PCR {row.pcr_oi?.toFixed(2) ?? '—'} · max pain {row.max_pain != null ? fmtPrice(row.max_pain) : '—'}</p>
          )}
        </>
      ) : (
        <p className="text-xs text-zinc-500">{row.note ?? 'No setup'}</p>
      )}
    </div>
  )
}

function StrategyFinder({ expiry }: { expiry: string }) {
  const { data: status } = useQuery({ queryKey: ['fno-status'], queryFn: getFnoStatus, staleTime: 30_000 })
  const [selected, setSelected] = useState<Set<string>>(new Set(['NIFTY', 'BANKNIFTY', 'FINNIFTY']))
  const [risk, setRisk] = useState('balanced')

  const findMut = useMutation({
    mutationFn: () => findFnoStrategies([...selected], expiry || null, risk),
  })

  const toggle = (u: string) => setSelected(prev => {
    const next = new Set(prev)
    if (next.has(u)) next.delete(u)
    else if (next.size < 6) next.add(u)
    return next
  })

  const chip = (u: string) => (
    <button key={u} onClick={() => toggle(u)}
            className={`px-2.5 py-1 rounded-full text-[11px] font-semibold border transition-all ${
              selected.has(u)
                ? 'bg-brand-500/10 text-brand-400 border-brand-500/30'
                : 'bg-white/[0.03] text-zinc-500 border-white/[0.06] hover:text-zinc-300'
            }`}>{u}</button>
  )

  return (
    <div className="panel p-4 space-y-3">
      <div className="flex items-center gap-2 flex-wrap">
        <h3 className="panel-title !mb-0">Strategy finder</h3>
        <span className="text-[11px] text-zinc-600">scan chains → best-fit option strategy per underlying</span>
        <div className="ml-auto flex items-center gap-2">
          <select
            className="bg-zinc-950 border border-white/[0.1] rounded-lg px-2 py-1.5 text-xs text-zinc-200 focus:outline-none focus:border-brand-500/60"
            value={risk}
            onChange={e => setRisk(e.target.value)}
          >
            <option value="conservative">Conservative</option>
            <option value="balanced">Balanced</option>
            <option value="aggressive">Aggressive</option>
          </select>
          <button
            className="px-4 py-1.5 rounded-lg text-xs font-bold bg-brand-600 hover:bg-brand-500 text-white transition-colors disabled:opacity-50"
            disabled={selected.size === 0 || findMut.isPending}
            onClick={() => findMut.mutate()}
          >
            {findMut.isPending ? 'Scanning…' : 'Find strategies'}
          </button>
        </div>
      </div>

      <div className="flex items-center gap-1.5 flex-wrap">
        {status?.index_underlyings.map(chip)}
        <span className="text-zinc-700 px-1">|</span>
        {status?.stock_underlyings.map(chip)}
        <span className="text-[10px] text-zinc-600 ml-1">{selected.size}/6 selected</span>
      </div>

      {findMut.isPending && (
        <div className="space-y-2">
          <p className="text-[11px] text-zinc-500">Pulling live chains per underlying — a few seconds each…</p>
          {[0, 1].map(i => <div key={i} className="h-20 bg-white/[0.04] rounded-xl animate-pulse" />)}
        </div>
      )}
      {findMut.isError && (
        <p className="text-xs text-red-400 bg-red-950/60 border border-red-900/50 rounded-lg px-3 py-2">{apiError(findMut.error)}</p>
      )}
      {findMut.data && (
        <div className="space-y-2">
          <p className="text-[11px] text-zinc-500">
            <span className="text-zinc-300 font-semibold">{findMut.data.results.filter(r => r.strategy).length}</span> of {findMut.data.scanned} underlyings have a setup · sorted by conviction
          </p>
          {findMut.data.results.map(r => <StrategyCard key={r.underlying} row={r} />)}
        </div>
      )}
      {!findMut.data && !findMut.isPending && !findMut.isError && (
        <p className="text-xs text-zinc-600">
          Reads PCR, max pain, OI buildup and support/resistance per underlying, then builds spreads/strangles at real strikes — Bull/Bear spreads for directional positioning, Short Strangle for ranges.
        </p>
      )}
    </div>
  )
}


// ── page ─────────────────────────────────────────────────────────────────────
export function FnOPage() {
  const qc = useQueryClient()
  const [underlying, setUnderlying] = useState('NIFTY')
  const [expiry, setExpiry] = useState<string>('')
  const [risk, setRisk] = useState('balanced')
  const [showSetup, setShowSetup] = useState(false)

  const { data: status } = useQuery({
    queryKey: ['fno-status'],
    queryFn: getFnoStatus,
    staleTime: 30_000,
  })

  const { data: expiries } = useQuery({
    queryKey: ['fno-expiries', underlying],
    queryFn: () => getFnoExpiries(underlying),
    enabled: !!status?.has_key,
    staleTime: 30 * 60_000,
    retry: 1,
  })

  const { data, isLoading, isError, error } = useQuery({
    queryKey: ['fno-analysis', underlying, expiry],
    queryFn: () => getFnoAnalysis(underlying, expiry || undefined),
    enabled: !!status?.has_key,
    staleTime: 60_000,
    retry: 0,
  })

  const sugMut = useMutation({
    mutationFn: () => suggestFno(underlying, expiry || data?.expiry || null, risk),
  })

  const ready = !!status?.has_key

  return (
    <div className="space-y-4">
      {/* header */}
      <div className="flex items-start justify-between gap-3 flex-wrap">
        <div>
          <h1 className="text-xl font-semibold tracking-tight text-white">FnO Desk</h1>
          <p className="text-xs text-zinc-500 mt-1">
            Option-chain positioning, analytics and AI trade suggestions — powered by your Kotak Neo key.
          </p>
        </div>
        <div className="flex items-center gap-2">
          {status && (
            <span className={`text-[11px] px-2 py-1 rounded-full ring-1 ring-inset font-semibold ${
              status.connected
                ? 'bg-emerald-500/10 text-emerald-400 ring-emerald-500/25'
                : status.has_key
                  ? 'bg-amber-500/10 text-amber-400 ring-amber-500/25'
                  : 'bg-white/[0.06] text-zinc-400 ring-white/[0.08]'
            }`}>
              {status.connected
                ? `● Session connected (${status.masked_key})`
                : status.has_key
                  ? `● Key saved (${status.masked_key})`
                  : status.logged_in ? '● No key saved' : '● Login to configure'}
            </span>
          )}
          {status?.connected && (
            <button
              onClick={() => {
                disconnectFno()
                  .then(() => qc.invalidateQueries({ queryKey: ['fno-status'] }))
                  .catch((e) => { console.error(e); qc.invalidateQueries({ queryKey: ['fno-status'] }) })
              }}
              className="text-[11px] text-zinc-500 hover:text-zinc-300 px-2 py-1 rounded-lg hover:bg-white/[0.06] transition-colors">
              Disconnect
            </button>
          )}
          {ready && (
            <button
              onClick={() => setShowSetup(v => !v)}
              className="text-[11px] text-zinc-500 hover:text-zinc-300 px-2 py-1 rounded-lg hover:bg-white/[0.06] transition-colors">
              {showSetup ? 'Hide settings' : 'Kotak settings'}
            </button>
          )}
        </div>
      </div>

      {(!ready || showSetup) && <AccountConfigCard />}

      {ready && (
        <>
          {/* controls */}
          <div className="panel p-3.5 space-y-2.5">
            <div className="flex items-center gap-1.5 flex-wrap">
              {status?.index_underlyings.map(u => (
                <button key={u} onClick={() => { setUnderlying(u); setExpiry(''); sugMut.reset() }}
                        className={`px-2.5 py-1 rounded-full text-[11px] font-semibold border transition-all ${
                          underlying === u
                            ? 'bg-brand-500/10 text-brand-400 border-brand-500/30'
                            : 'bg-white/[0.03] text-zinc-500 border-white/[0.06] hover:text-zinc-300'
                        }`}>{u}</button>
              ))}
              <span className="text-zinc-700 px-1">|</span>
              {status?.stock_underlyings.slice(0, 6).map(u => (
                <button key={u} onClick={() => { setUnderlying(u); setExpiry(''); sugMut.reset() }}
                        className={`px-2.5 py-1 rounded-full text-[11px] font-semibold border transition-all ${
                          underlying === u
                            ? 'bg-brand-500/10 text-brand-400 border-brand-500/30'
                            : 'bg-white/[0.03] text-zinc-500 border-white/[0.06] hover:text-zinc-300'
                        }`}>{u}</button>
              ))}
            </div>
            <div className="flex items-center gap-2 flex-wrap">
              <label className="text-[11px] text-zinc-600 font-semibold uppercase tracking-wider">Expiry</label>
              <select
                className="bg-zinc-950 border border-white/[0.1] rounded-lg px-2 py-1.5 text-xs text-zinc-200 focus:outline-none focus:border-brand-500/60"
                value={expiry}
                onChange={e => { setExpiry(e.target.value); sugMut.reset() }}
              >
                <option value="">Nearest</option>
                {expiries?.expiries.map(x => <option key={x} value={x}>{x}</option>)}
              </select>
              {isLoading && <span className="text-[11px] text-zinc-500">loading chain…</span>}
            </div>
          </div>

          {isError && (
            <div className="panel p-5">
              <p className="text-xs text-red-400">{apiError(error)}</p>
              <p className="text-[11px] text-zinc-600 mt-1.5">
                If your key was rejected, replace it under Kotak settings above.
              </p>
            </div>
          )}

          {isLoading && (
            <div className="space-y-2">
              {[0, 1, 2].map(i => <div key={i} className="h-20 bg-white/[0.04] rounded-xl animate-pulse" />)}
            </div>
          )}

          {data && (
            <>
              {/* metrics */}
              <div className="grid grid-cols-2 md:grid-cols-3 xl:grid-cols-6 gap-2.5">
                <div className="metric-card rounded-xl p-3.5">
                  <p className="text-[10px] font-semibold text-zinc-600 uppercase tracking-wider">PCR (OI)</p>
                  <p className={`text-lg font-semibold tabular-nums mt-1 ${(data.pcr_oi ?? 1) > 1.1 ? 'text-emerald-400' : (data.pcr_oi ?? 1) < 0.9 ? 'text-red-400' : 'text-zinc-200'}`}>
                    {data.pcr_oi?.toFixed(2) ?? '—'}
                  </p>
                </div>
                <div className="metric-card rounded-xl p-3.5">
                  <p className="text-[10px] font-semibold text-zinc-600 uppercase tracking-wider">Max pain</p>
                  <p className="text-lg font-semibold text-white tabular-nums mt-1">{fmtPrice(data.max_pain)}</p>
                </div>
                <div className="metric-card rounded-xl p-3.5">
                  <p className="text-[10px] font-semibold text-zinc-600 uppercase tracking-wider">Reference spot</p>
                  <p className="text-lg font-semibold text-white tabular-nums mt-1">{fmtPrice(data.spot_est)}</p>
                  <p className="text-[10px] text-zinc-600">ATM strike</p>
                </div>
                <div className="metric-card rounded-xl p-3.5">
                  <p className="text-[10px] font-semibold text-zinc-600 uppercase tracking-wider">Sentiment</p>
                  <span className={`inline-block mt-1.5 px-2 py-0.5 rounded-full text-xs font-semibold ring-1 ring-inset ${sentimentCls(data.sentiment)}`}>
                    {data.sentiment}
                  </span>
                  <p className="text-[10px] text-zinc-600 mt-1 tabular-nums">score {data.sentiment_score > 0 ? '+' : ''}{data.sentiment_score}</p>
                </div>
                <div className="metric-card rounded-xl p-3.5">
                  <p className="text-[10px] font-semibold text-zinc-600 uppercase tracking-wider">Lot size</p>
                  <p className="text-lg font-semibold text-white tabular-nums mt-1">{data.lot_size ?? '—'}</p>
                </div>
                <div className="metric-card rounded-xl p-3.5">
                  <p className="text-[10px] font-semibold text-zinc-600 uppercase tracking-wider">OI change</p>
                  <p className="text-lg font-semibold tabular-nums mt-1">
                    <span className="text-emerald-400">{fmtOI(data.total_pe_oi_change)}</span>
                    <span className="text-zinc-600 text-xs"> PE · </span>
                    <span className="text-red-400">{fmtOI(data.total_ce_oi_change)}</span>
                    <span className="text-zinc-600 text-xs"> CE</span>
                  </p>
                </div>
              </div>

              {/* buildup + S/R */}
              <div className="panel p-3.5 flex items-center gap-2 flex-wrap text-xs">
                <span className="text-zinc-600 font-semibold uppercase tracking-wider text-[10px]">Buildup</span>
                <span className="text-zinc-300">Calls: <span className="font-semibold">{data.call_buildup ?? '—'}</span></span>
                <span className="text-zinc-700">·</span>
                <span className="text-zinc-300">Puts: <span className="font-semibold">{data.put_buildup ?? '—'}</span></span>
                <span className="text-zinc-700 px-1">|</span>
                <span className="text-red-400/90">R: {data.resistances.map(r => fmtPrice(r.strike)).join(' / ') || '—'}</span>
                <span className="text-emerald-400/90">S: {data.supports.map(r => fmtPrice(r.strike)).join(' / ') || '—'}</span>
              </div>

              {/* chain */}
              <div className="panel p-4">
                <h3 className="panel-title !mb-3">Option chain — {data.underlying} {data.expiry ?? ''}</h3>
                <ChainTable data={data} />
              </div>

              {/* AI suggestions */}
              <div className="panel p-4 space-y-3">
                <div className="flex items-center gap-2 flex-wrap">
                  <h3 className="panel-title !mb-0">AI trade suggestions</h3>
                  <div className="ml-auto flex items-center gap-2">
                    <select
                      className="bg-zinc-950 border border-white/[0.1] rounded-lg px-2 py-1.5 text-xs text-zinc-200 focus:outline-none focus:border-brand-500/60"
                      value={risk}
                      onChange={e => { setRisk(e.target.value); sugMut.reset() }}
                    >
                      <option value="conservative">Conservative</option>
                      <option value="balanced">Balanced</option>
                      <option value="aggressive">Aggressive</option>
                    </select>
                    <button
                      className="px-4 py-1.5 rounded-lg text-xs font-bold bg-brand-600 hover:bg-brand-500 text-white transition-colors disabled:opacity-50 inline-flex items-center gap-1"
                      disabled={sugMut.isPending}
                      onClick={() => sugMut.mutate()}
                    >
                      {sugMut.isPending ? 'Analysing…' : '✨ Suggest trades'}
                    </button>
                  </div>
                </div>

                {sugMut.isPending && (
                  <div className="space-y-2">
                    {[0, 1].map(i => <div key={i} className="h-16 bg-white/[0.04] rounded-xl animate-pulse" />)}
                  </div>
                )}
                {sugMut.isError && (
                  <p className="text-xs text-red-400 bg-red-950/60 border border-red-900/50 rounded-lg px-3 py-2">{apiError(sugMut.error)}</p>
                )}
                {sugMut.data && <SuggestionCards s={sugMut.data} />}
                {!sugMut.data && !sugMut.isPending && !sugMut.isError && (
                  <p className="text-xs text-zinc-600">
                    Reads the live positioning snapshot (PCR, max pain, OI buildup, S/R) and proposes 1–3 trades with rationale and risk.
                  </p>
                )}
              </div>
            </>
          )}

          {/* cross-underlying strategy finder — works regardless of the viewed chain */}
          <StrategyFinder expiry={expiry} />
        </>
      )}
    </div>
  )
}
