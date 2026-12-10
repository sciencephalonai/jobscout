// Dialog to add a company (ATS + slug) to the watchlist, with live board probing.
import { useEffect, useRef, useState } from 'react'
import { useQueryClient } from '@tanstack/react-query'
import type { Company } from '../types'

const ATS_OPTIONS = [
  { value: 'ashby',           label: 'Ashby',           hint: 'e.g. anthropic, vercel, linear' },
  { value: 'greenhouse',      label: 'Greenhouse',       hint: 'e.g. mozilla, khanacademy' },
  { value: 'lever',           label: 'Lever',            hint: 'e.g. openai, stripe' },
  { value: 'workday',         label: 'Workday',          hint: 'e.g. nvidia  (from nvidia.wd5.myworkdayjobs.com)' },
  { value: 'workable',        label: 'Workable',         hint: 'e.g. company-slug' },
  { value: 'rippling',        label: 'Rippling',         hint: 'e.g. company-slug' },
  { value: 'smartrecruiters', label: 'SmartRecruiters',  hint: 'e.g. CompanyName' },
  { value: 'recruitee',       label: 'Recruitee',        hint: 'e.g. company-slug' },
  { value: 'breezy',          label: 'Breezy HR',        hint: 'e.g. company-slug  (from company.breezy.hr)' },
]

const EMPLOYER_TYPES = [
  { value: 'for_profit',  label: 'For-profit' },
  { value: 'university',  label: 'University (cap-exempt)' },
  { value: 'hospital',    label: 'Hospital / AMC (cap-exempt)' },
  { value: 'nonprofit',   label: 'Nonprofit (cap-exempt)' },
  { value: 'government',  label: 'Government (cap-exempt)' },
]

const CAP_EXEMPT_TYPES = new Set(['university', 'hospital', 'nonprofit', 'government'])

type ValidationState =
  | { status: 'idle' }
  | { status: 'checking' }
  | { status: 'valid'; jobCount: number; sampleTitle: string | null }
  | { status: 'invalid'; error: string }

interface Props {
  onClose: () => void
}

/**
 * A cheap, instant default name from an ATS slug — no LLM call. Most real
 * slugs (`mulliganfunding`, `data-robot`, `sentiLINK`) are already the
 * company's own name with the spaces/casing stripped for a URL, so a plain
 * de-slugify (split camelCase, split on separators, title-case each word)
 * recovers a genuinely readable name for the large majority of cases —
 * the same "smallest thing that actually works" reasoning as everywhere
 * else in this codebase that reaches for a heuristic before a model call.
 * The user can always edit the suggestion inline before adding.
 */
function humanizeSlug(slug: string): string {
  const spaced = slug
    .replace(/[-_.]+/g, ' ')
    .replace(/([a-z0-9])([A-Z])/g, '$1 $2')
    .trim()
  if (!spaced) return slug
  return spaced
    .split(/\s+/)
    .map((w) => (w.length <= 3 && w === w.toUpperCase() ? w : w[0].toUpperCase() + w.slice(1)))
    .join(' ')
}

interface BulkRow {
  url: string
  ats: string
  slug: string
  region?: string
  site?: string
  name: string
  valid: boolean
  jobCount?: number
  error?: string
  addStatus: 'idle' | 'adding' | 'added' | 'already_existed' | 'error'
  addError?: string
}

export default function AddToWatchlistModal({ onClose }: Props) {
  const qc = useQueryClient()
  const [name, setName]               = useState('')
  const [ats, setAts]                 = useState('ashby')
  const [slug, setSlug]               = useState('')
  const [employerType, setEmployerType] = useState('for_profit')
  const [region, setRegion]           = useState('wd1')
  const [site, setSite]               = useState('External')
  const [validation, setValidation]   = useState<ValidationState>({ status: 'idle' })
  const [addStatus, setAddStatus]     = useState<'idle' | 'adding' | 'done' | 'error'>('idle')
  const [addError, setAddError]       = useState('')
  const [alreadyExisted, setAlreadyExisted] = useState(false)
  const [pastedUrl, setPastedUrl]     = useState('')
  const [detectStatus, setDetectStatus] = useState<'idle' | 'detecting' | 'error'>('idle')
  const [detectError, setDetectError] = useState('')

  // Bulk-add mode: paste many links at once, auto-detect + suggest a name
  // for each, edit any suggestion inline, add them all in one go.
  const [bulkMode, setBulkMode]       = useState(false)
  const [bulkText, setBulkText]       = useState('')
  const [bulkRows, setBulkRows]       = useState<BulkRow[]>([])
  const [bulkDetecting, setBulkDetecting] = useState(false)
  const [bulkAdding, setBulkAdding]   = useState(false)
  const [bulkSummary, setBulkSummary] = useState<string | null>(null)

  // A11y: capture the opener, move focus INTO the dialog on mount, restore on
  // unmount. Full focus-trap is APG-nice-to-have, not an AA requirement; the
  // Escape handler + X + Cancel satisfy keyboard close (2.1.1).
  const openerRef = useRef<HTMLElement | null>(null)
  const dialogRef = useRef<HTMLDivElement>(null)
  const closeBtnRef = useRef<HTMLButtonElement>(null)
  useEffect(() => {
    openerRef.current = document.activeElement as HTMLElement | null
    dialogRef.current?.focus()
    return () => openerRef.current?.focus?.()
  }, [])
  // On success, move focus to the (now primary) close button so the
  // role="status" banner is reachable and the modal isn't a focus dead-end.
  useEffect(() => {
    if (addStatus === 'done') closeBtnRef.current?.focus()
  }, [addStatus])

  const hintText = ATS_OPTIONS.find((o) => o.value === ats)?.hint ?? ''
  const canValidate = !!slug.trim()
  const isValidated = validation.status === 'valid'

  // Reset validation whenever the form changes
  const resetValidation = () => setValidation({ status: 'idle' })
  // Bug fix: `addStatus` used to only ever be set, never reset, so after
  // adding one company the Add button stayed permanently disabled
  // (`addStatus === 'done'` in its disabled= check) even after pasting a
  // fresh link and successfully re-validating it — the form looked ready
  // but silently couldn't submit again without closing and reopening the
  // whole modal. Call this everywhere a NEW attempt starts (detect, or any
  // manual field edit), same places `resetValidation` already fires.
  const resetForNewAttempt = () => {
    resetValidation()
    setAddStatus('idle')
    setAddError('')
    setAlreadyExisted(false)
  }

  const handleValidate = async () => {
    if (!slug.trim()) return
    setValidation({ status: 'checking' })
    try {
      const res = await fetch('/api/companies/validate', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ ats, slug: slug.trim(), region: region.trim(), site: site.trim() }),
      })
      const data = await res.json()
      if (data.valid) {
        setValidation({ status: 'valid', jobCount: data.job_count, sampleTitle: data.sample_title })
      } else {
        setValidation({ status: 'invalid', error: data.error || 'Could not find jobs at this ATS slug.' })
      }
    } catch (e) {
      setValidation({ status: 'invalid', error: e instanceof Error ? e.message : 'Network error' })
    }
  }

  const handleDetect = async () => {
    if (!pastedUrl.trim()) return
    setDetectStatus('detecting')
    setDetectError('')
    // Starting a fresh detect means a fresh company — clear the previous
    // one's name too (left in the field, it would silently carry over
    // onto whatever this new link turns out to be) and any leftover
    // added/validated state from the last add.
    setName('')
    resetForNewAttempt()
    try {
      const res = await fetch('/api/companies/parse-url', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ url: pastedUrl.trim() }),
      })
      const data = await res.json()
      if (!data.parsed) {
        setDetectStatus('error')
        setDetectError(data.error || 'Could not auto-detect — fill in manually below.')
        return
      }
      setAts(data.ats)
      setSlug(data.slug)
      if (data.ats === 'workday') {
        setRegion(data.region || 'wd1')
        setSite(data.site || 'External')
      }
      setDetectStatus('idle')
      if (data.valid) {
        setValidation({ status: 'valid', jobCount: data.job_count, sampleTitle: data.sample_title })
      } else {
        setValidation({ status: 'invalid', error: data.error || 'Could not find jobs at this ATS slug.' })
      }
    } catch (e) {
      setDetectStatus('error')
      setDetectError(e instanceof Error ? e.message : 'Network error')
    }
  }

  const handleAdd = async () => {
    if (!name.trim() || !slug.trim() || !isValidated) return
    setAddStatus('adding')
    setAddError('')
    setAlreadyExisted(false)
    try {
      const body: Partial<Company> = {
        slug: slug.trim(),
        name: name.trim(),
        ats: ats as Company['ats'],
        employer_type: employerType,
        enabled: true,
        cap_exempt_hint: CAP_EXEMPT_TYPES.has(employerType) ? 'likely' : 'unknown',
        ...(ats === 'workday' ? { region: region.trim() || 'wd1', site: site.trim() || 'External' } : {}),
      }
      const res = await fetch('/api/companies', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(body),
      })
      if (!res.ok) throw new Error(await res.text().catch(() => res.statusText))
      const data = await res.json()
      setAlreadyExisted(!!data.already_existed)
      setAddStatus('done')
      qc.invalidateQueries({ queryKey: ['companies'] })
      // No auto-close: a timed dismiss (WCAG 2.2.1) can vanish before a
      // screen-reader user perceives the result. The success banner is a
      // role="status" and the Close button is focused — the user dismisses.
    } catch (e) {
      setAddStatus('error')
      setAddError(e instanceof Error ? e.message : String(e))
    }
  }

  // --- Bulk-add mode ---------------------------------------------------

  const handleBulkDetect = async () => {
    const urls = Array.from(new Set(
      bulkText.split('\n').map((l) => l.trim()).filter(Boolean),
    ))
    if (urls.length === 0) return
    setBulkDetecting(true)
    setBulkSummary(null)
    const rows: BulkRow[] = []
    // Sequential, not Promise.all — each is a live network probe against a
    // real external ATS; a burst of N simultaneous outbound requests to N
    // different hosts has no shared-writer reason to serialize, but keeping
    // it sequential matches this codebase's existing "Add all" pattern
    // (CompaniesPanel's discovery flow) and avoids surprising a slow link
    // in the middle of the paste by racing it against the others.
    for (const url of urls) {
      try {
        const res = await fetch('/api/companies/parse-url', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ url }),
        })
        const data = await res.json()
        if (!data.parsed) {
          rows.push({
            url, ats: '', slug: '', name: '', valid: false,
            error: data.error || 'Not a recognized ATS link.',
            addStatus: 'idle',
          })
          continue
        }
        rows.push({
          url, ats: data.ats, slug: data.slug,
          region: data.region, site: data.site,
          name: humanizeSlug(data.slug),
          valid: !!data.valid,
          jobCount: data.job_count,
          error: data.valid ? undefined : (data.error || 'Could not find jobs at this ATS slug.'),
          addStatus: 'idle',
        })
      } catch (e) {
        rows.push({
          url, ats: '', slug: '', name: '', valid: false,
          error: e instanceof Error ? e.message : 'Network error',
          addStatus: 'idle',
        })
      }
    }
    setBulkRows(rows)
    setBulkDetecting(false)
  }

  const updateBulkRow = (i: number, patch: Partial<BulkRow>) =>
    setBulkRows((prev) => prev.map((r, j) => (j === i ? { ...r, ...patch } : r)))

  const addOneBulkRow = async (row: BulkRow): Promise<BulkRow['addStatus']> => {
    try {
      const body: Partial<Company> = {
        slug: row.slug,
        name: row.name.trim() || humanizeSlug(row.slug),
        ats: row.ats as Company['ats'],
        employer_type: 'for_profit',
        enabled: true,
        cap_exempt_hint: 'unknown',
        ...(row.ats === 'workday' ? { region: row.region || 'wd1', site: row.site || 'External' } : {}),
      }
      const res = await fetch('/api/companies', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(body),
      })
      if (!res.ok) return 'error'
      const data = await res.json()
      return data.already_existed ? 'already_existed' : 'added'
    } catch {
      return 'error'
    }
  }

  const handleBulkAddAll = async () => {
    setBulkAdding(true)
    setBulkSummary(null)
    let added = 0, alreadyExisted = 0, failed = 0
    try {
      for (let i = 0; i < bulkRows.length; i++) {
        const row = bulkRows[i]
        if (!row.valid || row.addStatus === 'added' || row.addStatus === 'already_existed') continue
        updateBulkRow(i, { addStatus: 'adding' })
        const outcome = await addOneBulkRow(row)
        updateBulkRow(i, { addStatus: outcome })
        if (outcome === 'added') added++
        else if (outcome === 'already_existed') alreadyExisted++
        else failed++
      }
    } finally {
      setBulkAdding(false)
      qc.invalidateQueries({ queryKey: ['companies'] })
      const parts = [
        added > 0 && `${added} added`,
        alreadyExisted > 0 && `${alreadyExisted} already in watchlist`,
        failed > 0 && `${failed} failed`,
      ].filter(Boolean)
      setBulkSummary(parts.length ? parts.join(', ') : null)
    }
  }

  const bulkAddableCount = bulkRows.filter(
    (r) => r.valid && r.addStatus !== 'added' && r.addStatus !== 'already_existed',
  ).length

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/40 p-4" onClick={onClose}>
      <div ref={dialogRef} role="dialog" aria-modal="true" aria-labelledby="add-watchlist-title"
        tabIndex={-1}
        onKeyDown={(e) => { if (e.key === 'Escape') onClose() }}
        className={`w-full rounded-2xl bg-white p-6 shadow-2xl outline-none ${bulkMode ? 'max-w-2xl' : 'max-w-md'}`}
        onClick={(e) => e.stopPropagation()}>

        {/* Header */}
        <div className="flex items-center justify-between mb-4">
          <h2 id="add-watchlist-title" className="text-base font-semibold text-slate-900">
            {bulkMode ? 'Add multiple companies' : 'Add company to watchlist'}
          </h2>
          <button type="button" onClick={onClose} aria-label="Close dialog"
            className="text-slate-400 hover:text-slate-600 text-xl leading-none">×</button>
        </div>

        {!bulkMode && (
          <p className="mb-2 text-xs text-slate-500 leading-relaxed">
            Enter the company's ATS info, then <strong>Validate</strong> to confirm it works, then <strong>Add</strong>.
            After adding, click <strong>Refresh watchlist</strong> to fetch their open jobs.
          </p>
        )}
        <button type="button" onClick={() => setBulkMode((v) => !v)}
          className="control-focus mb-4 text-xs font-medium text-blue-600 hover:underline">
          {bulkMode ? '← Back to single add' : 'Add multiple at once →'}
        </button>

        {bulkMode ? (
          <div>
            <label className="block text-xs font-medium text-slate-600 mb-1">
              Paste job postings or careers page links, one per line
            </label>
            <textarea value={bulkText} onChange={(e) => { setBulkText(e.target.value); setBulkSummary(null) }}
              rows={4} placeholder={'https://jobs.ashbyhq.com/...\nhttps://sandbox.breezy.hr/...\nhttps://jobs.lever.co/...'}
              className="w-full rounded-lg border border-slate-300 px-3 py-2 text-sm font-mono focus:outline-none focus:ring-2 focus:ring-blue-500" />
            <button type="button" onClick={handleBulkDetect}
              disabled={!bulkText.trim() || bulkDetecting}
              className="control-focus mt-2 rounded-lg bg-slate-700 px-3 py-2 text-sm font-medium text-white hover:bg-slate-800 disabled:opacity-50">
              {bulkDetecting ? 'Detecting…' : 'Detect all'}
            </button>

            {bulkRows.length > 0 && (
              <div className="mt-4 max-h-72 overflow-y-auto rounded-lg border border-slate-200">
                <table className="w-full text-left text-xs">
                  <thead className="bg-slate-50 text-slate-500">
                    <tr>
                      <th className="px-2 py-1.5 font-medium">Name</th>
                      <th className="px-2 py-1.5 font-medium">ATS</th>
                      <th className="px-2 py-1.5 font-medium">Status</th>
                    </tr>
                  </thead>
                  <tbody>
                    {bulkRows.map((row, i) => (
                      <tr key={row.url} className="border-t border-slate-100">
                        <td className="px-2 py-1.5">
                          {row.valid ? (
                            <input value={row.name}
                              onChange={(e) => updateBulkRow(i, { name: e.target.value })}
                              disabled={row.addStatus === 'added' || row.addStatus === 'already_existed'}
                              className="control-focus w-full rounded border border-slate-200 px-1.5 py-0.5 disabled:bg-slate-50 disabled:text-slate-400" />
                          ) : (
                            <span className="text-slate-400">—</span>
                          )}
                        </td>
                        <td className="px-2 py-1.5 capitalize text-slate-600">{row.ats || '?'}</td>
                        <td className="px-2 py-1.5">
                          {row.addStatus === 'added' && <span className="text-emerald-700">✓ Added</span>}
                          {row.addStatus === 'already_existed' && <span className="text-amber-700">Already in watchlist</span>}
                          {row.addStatus === 'error' && <span className="text-red-600">Failed</span>}
                          {row.addStatus === 'adding' && <span className="text-slate-400">Adding…</span>}
                          {row.addStatus === 'idle' && row.valid && (
                            <span className="text-emerald-600">✓ {row.jobCount} roles</span>
                          )}
                          {row.addStatus === 'idle' && !row.valid && (
                            <span title={row.error} className="text-red-500">✗ {row.error}</span>
                          )}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
            {bulkSummary && <p className="mt-2 text-xs font-medium text-emerald-700">{bulkSummary}</p>}

            <div className="mt-4 flex justify-end gap-2">
              <button type="button" onClick={onClose}
                className="rounded-lg border border-slate-300 px-4 py-2 text-sm font-medium text-slate-600 hover:bg-slate-50">
                Close
              </button>
              <button type="button" onClick={handleBulkAddAll}
                disabled={bulkAddableCount === 0 || bulkAdding}
                className="rounded-lg bg-blue-600 px-4 py-2 text-sm font-medium text-white hover:bg-blue-700 disabled:opacity-50">
                {bulkAdding ? 'Adding…' : `Add all (${bulkAddableCount})`}
              </button>
            </div>
          </div>
        ) : (<>

        {/* Paste a job or careers-page link — auto-detect */}
        <div className="mb-4 rounded-lg border border-slate-200 bg-slate-50 p-3">
          <label className="block text-xs font-medium text-slate-600 mb-1">
            Paste a job posting or careers page link
          </label>
          <div className="flex gap-2">
            <input type="text" value={pastedUrl}
              onChange={(e) => { setPastedUrl(e.target.value); setDetectStatus('idle'); resetForNewAttempt() }}
              placeholder="https://company.wd5.myworkdayjobs.com/2/job/..."
              className="flex-1 rounded-lg border border-slate-300 px-3 py-2 text-sm focus:outline-none focus:ring-2 focus:ring-blue-500"
            />
            <button type="button" onClick={handleDetect}
              disabled={!pastedUrl.trim() || detectStatus === 'detecting'}
              className="rounded-lg bg-slate-700 px-3 py-2 text-sm font-medium text-white hover:bg-slate-800 disabled:opacity-50 whitespace-nowrap"
            >
              {detectStatus === 'detecting' ? 'Detecting…' : 'Auto-detect'}
            </button>
          </div>
          {detectStatus === 'error' && (
            <div role="alert" className="mt-2 text-xs text-red-600">{detectError}</div>
          )}
          <p className="mt-1.5 text-[11px] text-slate-400">
            Or fill in the fields below manually.
          </p>
        </div>

        <div className="space-y-3">

          {/* Name */}
          <div>
            <label className="block text-xs font-medium text-slate-600 mb-1">Company name</label>
            <input type="text" value={name} onChange={(e) => setName(e.target.value)}
              placeholder="e.g. NVIDIA" autoFocus
              className="w-full rounded-lg border border-slate-300 px-3 py-2 text-sm focus:outline-none focus:ring-2 focus:ring-blue-500"
            />
          </div>

          {/* ATS + Employer type */}
          <div className="grid grid-cols-2 gap-3">
            <div>
              <label className="block text-xs font-medium text-slate-600 mb-1">ATS type</label>
              <select value={ats} onChange={(e) => { setAts(e.target.value); resetForNewAttempt() }}
                className="w-full rounded-lg border border-slate-300 px-3 py-2 text-sm focus:outline-none focus:ring-2 focus:ring-blue-500"
              >
                {ATS_OPTIONS.map((o) => <option key={o.value} value={o.value}>{o.label}</option>)}
              </select>
            </div>
            <div>
              <label className="block text-xs font-medium text-slate-600 mb-1">Employer type</label>
              <select value={employerType} onChange={(e) => setEmployerType(e.target.value)}
                className="w-full rounded-lg border border-slate-300 px-3 py-2 text-sm focus:outline-none focus:ring-2 focus:ring-blue-500"
              >
                {EMPLOYER_TYPES.map((o) => <option key={o.value} value={o.value}>{o.label}</option>)}
              </select>
            </div>
          </div>

          {/* Slug */}
          <div>
            <label className="block text-xs font-medium text-slate-600 mb-1">
              {ats === 'workday' ? 'Workday tenant slug' : 'ATS slug / token'}
            </label>
            <input type="text" value={slug}
              onChange={(e) => { setSlug(e.target.value); resetForNewAttempt() }}
              placeholder={hintText}
              className="w-full rounded-lg border border-slate-300 px-3 py-2 text-sm focus:outline-none focus:ring-2 focus:ring-blue-500"
            />
          </div>

          {/* Workday region + site */}
          {ats === 'workday' && (
            <div className="grid grid-cols-2 gap-3">
              <div>
                <label className="block text-xs font-medium text-slate-600 mb-1">Region</label>
                <input type="text" value={region}
                  onChange={(e) => { setRegion(e.target.value); resetForNewAttempt() }}
                  placeholder="wd1, wd5, wd3…"
                  className="w-full rounded-lg border border-slate-300 px-3 py-2 text-sm focus:outline-none focus:ring-2 focus:ring-blue-500"
                />
              </div>
              <div>
                <label className="block text-xs font-medium text-slate-600 mb-1">Career site path</label>
                <input type="text" value={site}
                  onChange={(e) => { setSite(e.target.value); resetForNewAttempt() }}
                  placeholder="External"
                  className="w-full rounded-lg border border-slate-300 px-3 py-2 text-sm focus:outline-none focus:ring-2 focus:ring-blue-500"
                />
              </div>
            </div>
          )}
        </div>

        {/* Validation result */}
        {validation.status === 'checking' && (
          <div className="mt-3 text-xs text-slate-500 bg-slate-50 rounded px-3 py-2">
            Probing {ats} endpoint…
          </div>
        )}
        {validation.status === 'valid' && (
          <div className="mt-3 text-xs text-emerald-700 bg-emerald-50 rounded px-3 py-2">
            ✓ Found <strong>{validation.jobCount} open roles</strong>
            {validation.sampleTitle ? ` — e.g. "${validation.sampleTitle}"` : ''}.
            Enter a name above and click Add.
          </div>
        )}
        {validation.status === 'invalid' && (
          <div className="mt-3 text-xs text-red-600 bg-red-50 rounded px-3 py-2">
            ✗ {validation.error}
          </div>
        )}
        {addStatus === 'error' && (
          <div role="alert" className="mt-3 text-xs text-red-600 bg-red-50 rounded px-3 py-2">{addError}</div>
        )}
        {addStatus === 'done' && alreadyExisted && (
          <div role="status" className="mt-3 text-xs text-amber-700 bg-amber-50 rounded px-3 py-2">
            Already in your watchlist — its info was updated with what you entered here.
          </div>
        )}
        {addStatus === 'done' && !alreadyExisted && (
          <div role="status" className="mt-3 text-xs text-emerald-700 bg-emerald-50 rounded px-3 py-2">
            ✓ Added to watchlist — click <strong>Refresh watchlist</strong> to fetch their jobs.
          </div>
        )}

        {/* Action buttons */}
        <div className="mt-5 flex justify-end gap-2">
          <button ref={closeBtnRef} type="button" onClick={onClose}
            className="rounded-lg border border-slate-300 px-4 py-2 text-sm font-medium text-slate-600 hover:bg-slate-50"
          >
            {addStatus === 'done' ? 'Close' : 'Cancel'}
          </button>

          {/* Step 1: Validate */}
          {!isValidated && (
            <button type="button" onClick={handleValidate}
              disabled={!canValidate || validation.status === 'checking'}
              className="rounded-lg bg-slate-700 px-4 py-2 text-sm font-medium text-white hover:bg-slate-800 disabled:opacity-50"
            >
              {validation.status === 'checking' ? 'Checking…' : 'Validate'}
            </button>
          )}

          {/* Step 2: Add (only after validation passes) */}
          {isValidated && (
            <button type="button" onClick={handleAdd}
              disabled={!name.trim() || addStatus === 'adding' || addStatus === 'done'}
              className="rounded-lg bg-blue-600 px-4 py-2 text-sm font-medium text-white hover:bg-blue-700 disabled:opacity-50"
            >
              {addStatus === 'adding' ? 'Adding…' : 'Add to watchlist'}
            </button>
          )}
        </div>
        </>)}
      </div>
    </div>
  )
}
