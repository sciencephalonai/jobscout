// Company registry tab: watchlist with ATS/tier/H-1B/cap-exempt flags and per-company refresh.
import { useEffect, useRef, useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { useQueryClient } from '@tanstack/react-query'
import {
  ArrowClockwise, ArrowSquareOut, Check, CloudArrowDown, CloudArrowUp, MagnifyingGlass,
  PencilSimple, Plus, X,
} from '@phosphor-icons/react'
import type { Company, CompanyFilters, DiscoveryResult } from '../types'
import {
  useCompanies, useDiscoverCompanies, useExportCompaniesToSeed, useRefreshCompanies,
  useSyncCompaniesFromSeed, useUpdateCompany,
} from '../api/client'

const TIER_OPTIONS = [
  'FAANG + Top Tech', 'Mid-Size Tech', 'Startups', 'Consulting',
  'Finance & Banks', 'Fintech & Payments', 'Healthcare',
]

function H1bBadge({ on }: { on: boolean }) {
  if (!on) return null
  return (
    <span className="tag bg-emerald-100 text-emerald-800">
      H-1B sponsor
    </span>
  )
}

// Must match COMPANY_FILTER_KEY in App.tsx exactly — a plain shared string
// literal instead of a cross-import, since App.tsx already imports this
// component and importing the constant back would be circular.
const COMPANY_FILTER_KEY = 'jobscout.applyCompanyFilter'

const CAP_EXEMPT = new Set(['university', 'hospital', 'nonprofit', 'government'])
function CapExemptBadge({ employerType }: { employerType: string }) {
  if (!CAP_EXEMPT.has(employerType)) return null
  return (
    <span
      title={`Cap-exempt employer (${employerType}); can sponsor H-1B off-lottery`}
      className="tag bg-signal-50 text-signal-800"
    >
      Cap-exempt
    </span>
  )
}

export default function CompaniesPanel() {
  const qc = useQueryClient()
  const navigate = useNavigate()

  const viewCompanyJobs = (name: string) => {
    localStorage.setItem(COMPANY_FILTER_KEY, name)
    navigate('/')
  }
  const [filters, setFilters] = useState<CompanyFilters>({ sort: 'open_roles' })
  const [capExemptOnly, setCapExemptOnly] = useState(false)
  const { data: rawCompanies, isLoading } = useCompanies(filters)
  const refresh = useRefreshCompanies()
  // Focused refresh — one or a few companies instead of the whole watchlist.
  const [selected, setSelected] = useState<Set<string>>(new Set())
  const toggleSelected = (key: string) =>
    setSelected((s) => {
      const next = new Set(s)
      next.has(key) ? next.delete(key) : next.add(key)
      return next
    })
  const refreshSelected = () => {
    const slugs = Array.from(selected).map((key) => key.split('/')[1])
    refresh.mutate({ keywords: [], companies: slugs })
    setSelected(new Set())
  }
  const discover = useDiscoverCompanies()
  const syncFromSeed = useSyncCompaniesFromSeed()
  const exportToSeed = useExportCompaniesToSeed()
  // Inline name editing — one row at a time. Persists via the same upsert
  // POST /api/companies "Add company" already uses, keyed by (ats, slug);
  // "Save to seed" (already in this panel) syncs it into
  // sources.discovered.yaml the same way any other registry edit does.
  const updateCompany = useUpdateCompany()
  const [editingKey, setEditingKey] = useState<string | null>(null)
  const [editingName, setEditingName] = useState('')
  const startEditingName = (c: Company) => {
    setEditingKey(`${c.ats}/${c.slug}`)
    setEditingName(c.name)
  }
  const saveEditingName = (c: Company) => {
    const trimmed = editingName.trim()
    setEditingKey(null)
    if (!trimmed || trimmed === c.name) return
    updateCompany.mutate({ ...c, name: trimmed })
  }
  // Per-row status instead of a plain "added" boolean — a failed Add (network
  // hiccup, backend busy) used to throw with no handling: the row just sat on
  // "Add" forever with zero feedback, and re-clicking Add-all kept re-hitting
  // it since nothing recorded the failure. Every outcome is now explicit and
  // shown, both per-row and in a summary banner after Add-all.
  type RowStatus = 'adding' | 'added' | 'already_existed' | { error: string }
  const [rowStatus, setRowStatus] = useState<Record<string, RowStatus>>({})
  const [showDiscovery, setShowDiscovery] = useState(false)
  const [addingAll, setAddingAll] = useState(false)
  const [addAllSummary, setAddAllSummary] = useState<string | null>(null)
  // One persistent visually-hidden live region announces per-row add outcomes
  // (a table cell is an unreliable live-region container).
  const [rowAnnouncement, setRowAnnouncement] = useState('')

  // A11y: the discovery panel appears/disappears — move focus into it on open
  // and back to the trigger on close, and expose the state on the button.
  // The focus target is the PERSISTENT status wrapper (not the swapping
  // Scanning/Found/Error <p>), so re-focusing on discover.status change lands
  // reliably and the SR isn't dumped to <body> when results arrive.
  const discoverBtnRef = useRef<HTMLButtonElement>(null)
  const discoveryStatusRef = useRef<HTMLDivElement>(null)
  useEffect(() => {
    if (showDiscovery) discoveryStatusRef.current?.focus()
  }, [showDiscovery, discover.status])
  const closeDiscovery = () => {
    setShowDiscovery(false)
    discoverBtnRef.current?.focus()
  }

  const set = (u: Partial<CompanyFilters>) => setFilters((f) => ({ ...f, ...u }))

  const handleDiscover = () => {
    setShowDiscovery(true)
    setRowStatus({})
    setAddAllSummary(null)
    discover.mutate()
  }

  /** POST one discovered company. Never throws — always resolves to an outcome
   * the caller can record and show, instead of a silent unhandled rejection. */
  const addOneDiscovered = async (r: DiscoveryResult): Promise<RowStatus> => {
    const body: Partial<Company> = {
      slug: r.slug, name: r.name, ats: r.ats as Company['ats'],
      employer_type: 'for_profit', enabled: true, cap_exempt_hint: 'unknown',
    }
    try {
      const res = await fetch('/api/companies', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(body),
      })
      if (!res.ok) return { error: await res.text().catch(() => res.statusText) }
      const data = await res.json().catch(() => ({}))
      return data.already_existed ? 'already_existed' : 'added'
    } catch (e) {
      return { error: e instanceof Error ? e.message : 'Network error' }
    }
  }

  const handleAddDiscovered = async (r: DiscoveryResult) => {
    const key = `${r.ats}/${r.slug}`
    setRowStatus((prev) => ({ ...prev, [key]: 'adding' }))
    const outcome = await addOneDiscovered(r)
    setRowStatus((prev) => ({ ...prev, [key]: outcome }))
    setRowAnnouncement(
      outcome === 'added' ? `${r.name} added to watchlist`
      : outcome === 'already_existed' ? `${r.name} was already in your watchlist`
      : `Adding ${r.name} failed${typeof outcome === 'object' ? `: ${outcome.error}` : ''}`,
    )
    if (outcome === 'added' || outcome === 'already_existed') {
      qc.invalidateQueries({ queryKey: ['companies'] })
    }
  }

  const handleAddAllDiscovered = async () => {
    const remaining = (discover.data ?? []).filter((r) => {
      const s = rowStatus[`${r.ats}/${r.slug}`]
      return s !== 'added' && s !== 'already_existed'
    })
    if (remaining.length === 0) return
    setAddingAll(true)
    setAddAllSummary(null)
    let added = 0, alreadyExisted = 0, failed = 0
    try {
      // Sequential, not Promise.all — each Add hits the same DuckDB writer;
      // a burst of concurrent writes just serializes behind its lock anyway,
      // so sequential is no slower and doesn't risk a connection-pool spike.
      // A failed item no longer aborts the rest of the batch (see addOneDiscovered).
      for (const r of remaining) {
        const key = `${r.ats}/${r.slug}`
        setRowStatus((prev) => ({ ...prev, [key]: 'adding' }))
        const outcome = await addOneDiscovered(r)
        setRowStatus((prev) => ({ ...prev, [key]: outcome }))
        if (outcome === 'added') added++
        else if (outcome === 'already_existed') alreadyExisted++
        else failed++
      }
    } finally {
      setAddingAll(false)
      qc.invalidateQueries({ queryKey: ['companies'] })
      const parts = [
        added > 0 && `${added} added`,
        alreadyExisted > 0 && `${alreadyExisted} already in watchlist`,
        failed > 0 && `${failed} failed`,
      ].filter(Boolean)
      setAddAllSummary(parts.length ? parts.join(', ') : null)
    }
  }

  // Client-side cap-exempt filter (280 companies — no round-trip needed).
  const companies = capExemptOnly
    ? rawCompanies?.filter((c) => CAP_EXEMPT.has(c.employer_type))
    : rawCompanies

  // "Select all" tri-state, derived once so the header checkbox + its
  // indeterminate effect agree.
  const visibleKeys = (companies ?? []).map((c) => `${c.ats}/${c.slug}`)
  const allVisibleSelected = visibleKeys.length > 0 && visibleKeys.every((k) => selected.has(k))
  const someVisibleSelected = visibleKeys.some((k) => selected.has(k))
  const selectAllRef = useRef<HTMLInputElement>(null)
  useEffect(() => {
    if (selectAllRef.current) {
      selectAllRef.current.indeterminate = someVisibleSelected && !allVisibleSelected
    }
  }, [someVisibleSelected, allVisibleSelected])

  return (
    <div className="flex h-[calc(100dvh-3.5rem)] min-h-0 flex-col overflow-hidden px-3 pb-3 pt-3 sm:px-4 xl:h-dvh xl:px-5 xl:pt-4">
      {/* Persistent visually-hidden live region for per-row add outcomes. */}
      <span className="sr-only" role="status" aria-live="polite">{rowAnnouncement}</span>
      <header className="flex-shrink-0 border-b border-slate-200 pb-3">
        <div className="flex flex-col gap-3 sm:flex-row sm:items-end sm:justify-between">
          <div>
            <h1 className="page-title">Company registry</h1>
            <p className="page-description">Watch verified employer boards, refresh direct ATS roles, and discover boards already present in the index.</p>
            {companies !== undefined && (
              <span className="mt-1 block font-mono text-[0.65rem] font-normal text-slate-400">
                {companies.length}{rawCompanies && companies.length !== rawCompanies.length ? ` of ${rawCompanies.length}` : ''} companies
              </span>
            )}
          </div>
          {/* nowrap + horizontal scroll, not flex-wrap: these labels change length
              on click (Discover boards -> Scanning..., etc), which with flex-wrap
              flipped the row between 1 and 2 lines every time a mutation started
              or finished. Fixed-width buttons + no wrapping keeps it stable. */}
          <div className="flex flex-nowrap items-center gap-1.5 overflow-x-auto">
            <button
              ref={discoverBtnRef}
              type="button"
              onClick={handleDiscover}
              disabled={discover.isPending}
              aria-expanded={showDiscovery}
              aria-controls="discovery-panel"
              title="Scan your job index to find companies with verified Greenhouse / Lever / Ashby boards not yet in your watchlist"
              className="control-focus inline-flex h-8 items-center gap-1.5 rounded-lg border border-slate-200 bg-white px-3 text-xs font-medium text-slate-600 hover:border-signal-200 hover:bg-signal-50 hover:text-signal-800 disabled:opacity-50"
            >
              <MagnifyingGlass size={14} />{discover.isPending ? 'Scanning…' : 'Discover boards'}
            </button>
            <button
              type="button"
              onClick={() => syncFromSeed.mutate()}
              disabled={syncFromSeed.isPending}
              title="Re-project sources.yaml + sources.discovered.yaml into the registry now, no restart needed (seed -> backend)"
              className="control-focus inline-flex h-8 items-center gap-1.5 rounded-lg border border-slate-200 bg-white px-3 text-xs font-medium text-slate-600 hover:border-signal-200 hover:bg-signal-50 hover:text-signal-800 disabled:opacity-50"
            >
              <CloudArrowDown size={14} />{syncFromSeed.isPending ? 'Syncing…' : 'Sync from seed'}
            </button>
            <button
              type="button"
              onClick={() => exportToSeed.mutate()}
              disabled={exportToSeed.isPending}
              title="Write every discovered/manually-added company into sources.discovered.yaml, so they survive a Weaviate/DuckDB wipe (backend -> seed)"
              className="control-focus inline-flex h-8 items-center gap-1.5 rounded-lg border border-slate-200 bg-white px-3 text-xs font-medium text-slate-600 hover:border-signal-200 hover:bg-signal-50 hover:text-signal-800 disabled:opacity-50"
            >
              <CloudArrowUp size={14} />{exportToSeed.isPending ? 'Saving…' : 'Save to seed'}
            </button>
            <button
              type="button"
              onClick={() => refresh.mutate({ keywords: [] })}
              disabled={refresh.isPending}
              className="control-focus inline-flex h-8 items-center gap-1.5 rounded-lg bg-ink px-3 text-xs font-semibold text-white hover:bg-ink-soft disabled:opacity-50"
            >
              <ArrowClockwise size={14} />{refresh.isPending ? 'Starting…' : 'Refresh watchlist'}
            </button>
          </div>
        </div>
        {/* One persistent live region for the seed-sync/save results — a
            region that mounts together with its text does not reliably
            announce (Safari/VoiceOver, older JAWS). */}
        <div role="status" aria-live="polite">
          {syncFromSeed.data && (
            <div className="mt-2 rounded-lg border border-blue-100 bg-blue-50 px-3 py-2 text-xs text-blue-800">
              Synced {syncFromSeed.data.synced} companies from sources.yaml into the registry.
            </div>
          )}
          {exportToSeed.data && (
            <div className="mt-2 rounded-lg border border-blue-100 bg-blue-50 px-3 py-2 text-xs text-blue-800">
              {exportToSeed.data.count === 0
                ? 'Nothing new — sources.discovered.yaml already covers the full registry.'
                : `Saved ${exportToSeed.data.count} new compan${exportToSeed.data.count === 1 ? 'y' : 'ies'} to sources.discovered.yaml.`}
            </div>
          )}
        </div>

        {/* Filters */}
        <div className="mt-3 flex flex-wrap items-center gap-1.5">
          <select
            value={filters.tier ?? ''}
            onChange={(e) => set({ tier: e.target.value || undefined })}
            aria-label="Filter by company tier"
            className="control-focus h-8 rounded-lg border border-slate-300 bg-white px-2.5 text-xs text-slate-700"
          >
            <option value="">All tiers</option>
            {TIER_OPTIONS.map((t) => <option key={t} value={t}>{t}</option>)}
          </select>
          <button
            type="button"
            onClick={() => set({ h1b_sponsor: filters.h1b_sponsor ? undefined : true })}
            aria-pressed={!!filters.h1b_sponsor}
            className={`control-focus h-8 rounded-lg border px-2.5 text-xs font-medium ${
              filters.h1b_sponsor ? 'border-signal-400 bg-signal-50 text-signal-800' : 'border-slate-300 bg-white text-slate-700'
            }`}
          >
            H-1B sponsors
          </button>
          <button
            type="button"
            onClick={() => setCapExemptOnly((v) => !v)}
            title="Universities, hospitals, nonprofits, and government can sponsor H-1B off-lottery"
            aria-pressed={capExemptOnly}
            className={`control-focus h-8 rounded-lg border px-2.5 text-xs font-medium ${
              capExemptOnly ? 'border-signal-400 bg-signal-50 text-signal-800' : 'border-slate-300 bg-white text-slate-700'
            }`}
          >
            Cap-exempt only
          </button>
          <button
            type="button"
            onClick={() => set({ direct_apply_only: filters.direct_apply_only === false ? undefined : false })}
            aria-pressed={filters.direct_apply_only === false}
            className={`control-focus h-8 rounded-lg border px-2.5 text-xs font-medium ${
              filters.direct_apply_only === false ? 'border-signal-400 bg-signal-50 text-signal-800' : 'border-slate-300 bg-white text-slate-700'
            }`}
          >
            Scrapable only
          </button>
        </div>
        <div role="status" aria-live="polite">
          {refresh.data && (
            <div className="mt-2 rounded-lg border border-emerald-100 bg-emerald-50 px-3 py-2 text-xs text-emerald-800">
              Refresh started for {refresh.data.companies} companies (budget {refresh.data.budget} embeds). New jobs will appear in the Jobs tab.
            </div>
          )}
        </div>
      </header>

      {/* Discovery results panel — max-h + overflow-y-auto so a large result
          set scrolls WITHIN this card instead of being clipped by the page's
          own overflow-hidden with no scrollbar anywhere to reach it. Capped at
          40vh (not 70vh) — at 70vh this card plus the header above it left
          near-zero room for the main registry table below, pushing it off
          screen entirely. 40vh always leaves the majority of the viewport for
          the table, which scrolls internally on its own (line ~371). */}
      {showDiscovery && (
        <div id="discovery-panel" role="region" aria-label="Discovered companies"
          className="workspace-surface mt-3 flex max-h-[40vh] flex-shrink-0 flex-col overflow-hidden px-4 py-3">
          <div className="flex flex-shrink-0 items-center justify-between mb-3">
            <div ref={discoveryStatusRef} tabIndex={-1} role="status" aria-live="polite"
              className="outline-none">
              {discover.isPending && (
                <p className="text-sm font-medium text-blue-800">
                  Scanning the index and probing ATS endpoints. This usually takes 15–30 seconds.
                </p>
              )}
              {discover.isSuccess && (
                <p className="text-sm font-medium text-blue-800">
                  {discover.data.length > 0
                    ? `Found ${discover.data.length} ${discover.data.length === 1 ? 'company' : 'companies'} with verified ATS boards. Add the ones you want to watch.`
                    : 'No new companies discovered. All companies in your job index appear to already be in your watchlist, or their ATS slugs could not be guessed.'}
                </p>
              )}
              {discover.isError && (
                <p className="text-sm text-red-700">Discovery failed: {discover.error?.message}</p>
              )}
              {addAllSummary && (
                <p className="mt-1 text-xs font-medium text-emerald-700">{addAllSummary}</p>
              )}
            </div>
            <div className="ml-4 flex flex-shrink-0 items-center gap-2">
              {discover.isSuccess && discover.data.length > 0 && (
                <button type="button" onClick={handleAddAllDiscovered}
                  disabled={addingAll || discover.data.every((r) => {
                    const s = rowStatus[`${r.ats}/${r.slug}`]
                    return s === 'added' || s === 'already_existed'
                  })}
                  className="control-focus inline-flex h-7 items-center gap-1 rounded-lg bg-ink px-2.5 text-xs font-medium text-white hover:bg-ink-soft disabled:opacity-50"
                >
                  {addingAll ? 'Adding…' : 'Add all'}
                </button>
              )}
              <button type="button" onClick={closeDiscovery} aria-label="Close discovered companies"
                className="control-focus flex h-7 w-7 items-center justify-center rounded-lg text-slate-400 hover:bg-slate-100 hover:text-ink"><X size={15} /></button>
            </div>
          </div>

          {discover.isSuccess && discover.data.length > 0 && (
            <div className="min-h-0 flex-1 overflow-auto">
              <table className="w-full border-collapse text-sm bg-white rounded-lg shadow-sm">
                <thead className="sticky top-0 z-10 bg-slate-50 text-left font-mono text-[0.62rem] uppercase tracking-[0.08em] text-slate-500">
                  <tr>
                    <th className="px-3 py-2">Company</th>
                    <th className="px-3 py-2">ATS</th>
                    <th className="px-3 py-2">Open roles</th>
                    <th className="px-3 py-2">Sample role</th>
                    <th className="px-3 py-2">Action</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-slate-100">
                  {discover.data.map((r) => {
                    const key = `${r.ats}/${r.slug}`
                    const status = rowStatus[key]
                    const isError = typeof status === 'object'
                    const isDone = status === 'added' || status === 'already_existed'
                    return (
                      <tr key={key} className="hover:bg-slate-50">
                        <td className="px-3 py-2 font-medium text-slate-800">{r.name}</td>
                        <td className="px-3 py-2">
                          <span className="rounded px-1.5 py-0.5 text-xs font-medium bg-slate-100 text-slate-600 capitalize">{r.ats}</span>
                        </td>
                        <td className="px-3 py-2 text-slate-600">{r.job_count}</td>
                        <td className="px-3 py-2 text-slate-500 text-xs max-w-xs truncate" title={r.sample_title ?? ''}>
                          {r.sample_title ?? '—'}
                        </td>
                        <td className="px-3 py-2">
                          <button type="button"
                            disabled={status === 'adding' || isDone}
                            title={isError ? status.error : undefined}
                            aria-label={
                              status === 'adding' ? `Adding ${r.name}`
                              : status === 'added' ? `${r.name} added`
                              : status === 'already_existed' ? `${r.name} already in watchlist`
                              : isError ? `Adding ${r.name} failed — retry`
                              : `Add ${r.name}`
                            }
                            onClick={() => handleAddDiscovered(r)}
                            className={`control-focus inline-flex h-7 items-center gap-1 rounded-lg px-2.5 text-xs font-medium ${
                              status === 'added' ? 'bg-emerald-100 text-emerald-700 cursor-default'
                              : status === 'already_existed' ? 'bg-slate-100 text-slate-500 cursor-default'
                              : isError ? 'bg-red-50 text-red-700 hover:bg-red-100'
                              : 'bg-ink text-white hover:bg-ink-soft'
                            }`}
                          >
                            {status === 'adding' ? 'Adding…'
                              : status === 'added' ? 'Added'
                              : status === 'already_existed' ? 'Already added'
                              : isError ? 'Failed — retry'
                              : <><Plus size={12} />Add</>}
                          </button>
                        </td>
                      </tr>
                    )
                  })}
                </tbody>
              </table>
              <p className="mt-2 text-xs text-blue-700 opacity-75">
                After adding, click <strong>Refresh watchlist</strong> to fetch their open jobs.
                Workday companies (Intel, NVIDIA) must be added manually via "+ Add to watchlist" in the top bar.
              </p>
            </div>
          )}
        </div>
      )}

      {/* Persistent region so the "N selected — Refresh selected" toolbar
          appearing/disappearing is announced (a region that mounts with its
          text does not reliably announce). */}
      <div role="region" aria-label="Bulk actions" aria-live="polite"
        className="mx-auto w-full max-w-7xl flex-shrink-0">
        {selected.size > 0 && (
          <div className="flex items-center gap-2 pt-2">
            <span className="text-xs text-slate-500">{selected.size} selected</span>
            <button type="button" onClick={refreshSelected} disabled={refresh.isPending}
              className="control-focus inline-flex h-7 items-center gap-1 rounded-lg bg-ink px-2.5 text-xs font-medium text-white hover:bg-ink-soft disabled:opacity-50">
              <ArrowClockwise size={13} />{refresh.isPending ? 'Refreshing…' : `Refresh selected (${selected.size})`}
            </button>
            <button type="button" onClick={() => setSelected(new Set())}
              className="control-focus text-xs text-slate-400 hover:text-slate-700">
              Clear
            </button>
          </div>
        )}
      </div>

      <div className="mx-auto w-full max-w-7xl flex-1 overflow-auto py-3 [scrollbar-gutter:stable]">
        {isLoading ? (
          <p className="text-sm text-slate-400">Loading registry…</p>
        ) : (
          <div className="workspace-surface min-w-[46rem] overflow-hidden">
          <table className="w-full border-collapse text-sm">
            <thead className="sticky top-0 z-10 bg-[#f7f8f6] text-left font-mono text-[0.62rem] uppercase tracking-[0.08em] text-slate-500">
              <tr>
                <th className="w-8 px-3 py-2">
                  {/* mixed state is conveyed by the DOM `.indeterminate` prop
                      (set in the effect above) — `aria-checked` is disallowed
                      on a native checkbox. */}
                  <input ref={selectAllRef} type="checkbox"
                    aria-label="Select all visible companies"
                    checked={allVisibleSelected}
                    onChange={(e) => {
                      const keys = (companies ?? []).map((c) => `${c.ats}/${c.slug}`)
                      setSelected(e.target.checked ? new Set(keys) : new Set())
                    }}
                  />
                </th>
                <th className="px-3 py-2">Company</th>
                <th className="px-3 py-2">Tier</th>
                <th className="px-3 py-2">ATS</th>
                <th className="px-3 py-2">Open roles</th>
                <th className="px-3 py-2">Signals</th>
                <th className="px-3 py-2">Action</th>
              </tr>
            </thead>
            <tbody>
              {(companies ?? []).map((c) => {
                const key = `${c.ats}/${c.slug}`
                return (
                <tr key={key} className="border-t border-slate-100 hover:bg-slate-50/80">
                  <td className="px-3 py-2">
                    <input type="checkbox" aria-label={`Select ${c.name}`}
                      checked={selected.has(key)} onChange={() => toggleSelected(key)} />
                  </td>
                  <td className="px-3 py-2 font-medium text-slate-800">
                    {editingKey === key ? (
                      <div className="flex items-center gap-1">
                        <input autoFocus value={editingName}
                          onChange={(e) => setEditingName(e.target.value)}
                          onKeyDown={(e) => {
                            if (e.key === 'Enter') saveEditingName(c)
                            if (e.key === 'Escape') setEditingKey(null)
                          }}
                          onBlur={() => saveEditingName(c)}
                          className="control-focus w-full rounded border border-slate-300 px-1.5 py-0.5 text-sm" />
                        <button type="button" aria-label="Save name" onMouseDown={(e) => e.preventDefault()}
                          onClick={() => saveEditingName(c)}
                          className="control-focus shrink-0 text-emerald-600 hover:text-emerald-700">
                          <Check size={14} weight="bold" />
                        </button>
                      </div>
                    ) : (
                      <button type="button" onClick={() => startEditingName(c)}
                        title="Click to rename"
                        className="control-focus group inline-flex items-center gap-1 rounded hover:bg-slate-100 px-1 -mx-1">
                        {c.name}
                        <PencilSimple size={11} className="text-slate-300 opacity-0 group-hover:opacity-100" />
                      </button>
                    )}
                  </td>
                  <td className="px-3 py-2 text-slate-500">{c.tier}</td>
                  <td className="px-3 py-2">
                    {c.direct_apply_only ? (
                      <span className="text-xs text-slate-400">direct-apply</span>
                    ) : (
                      <span className="capitalize text-slate-600">{c.ats}</span>
                    )}
                  </td>
                  <td className="px-3 py-2 font-mono text-slate-600">{c.open_roles || '–'}</td>
                  <td className="px-3 py-2">
                    <div className="flex flex-wrap gap-1">
                      <CapExemptBadge employerType={c.employer_type} />
                      <H1bBadge on={c.known_h1b_sponsor} />
                    </div>
                  </td>
                  <td className="px-3 py-2">
                    <div className="flex items-center gap-3">
                      <button type="button" onClick={() => viewCompanyJobs(c.name)}
                        title={`Show only ${c.name}'s jobs (composes with For You / Discover / every other filter)`}
                        className="control-focus inline-flex items-center gap-1 rounded text-xs font-medium text-slate-600 hover:underline">
                        View jobs
                      </button>
                      <button type="button" onClick={() => refresh.mutate({ keywords: [], companies: [c.slug] })}
                        disabled={refresh.isPending}
                        title={`Refresh only ${c.name}'s jobs`}
                        className="control-focus inline-flex items-center gap-1 rounded text-xs font-medium text-slate-600 hover:underline disabled:opacity-50">
                        <ArrowClockwise size={12} />Refresh
                      </button>
                      {c.careers_url && (
                        <a href={c.careers_url} target="_blank" rel="noopener noreferrer"
                          className="control-focus inline-flex items-center gap-1 rounded text-xs font-medium text-signal-700 hover:underline">
                          {c.direct_apply_only ? 'Apply directly' : 'Careers'}<ArrowSquareOut size={12} />
                        </a>
                      )}
                    </div>
                  </td>
                </tr>
                )
              })}
            </tbody>
          </table>
          </div>
        )}
        {companies && companies.length === 0 && (
          <p className="py-8 text-center text-sm text-slate-400">
            No companies in the registry yet. Run <code>scripts/build_company_registry.py</code>.
          </p>
        )}
      </div>
    </div>
  )
}
