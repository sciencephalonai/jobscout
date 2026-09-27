import { createContext, useContext, useEffect, useState, type ReactNode } from 'react'
import { useProfiles } from './api/client'

/**
 * Active-profile context. The selected profile id is persisted in localStorage so
 * the whole app (Jobs verdicts/sort, Shortlist, Applied, job actions) follows one
 * profile across tabs and reloads. No auth — this is a single-user/local tool.
 */
interface ProfileCtx {
  activeProfileId: string | null
  setActiveProfileId: (id: string | null) => void
  // False only on a genuinely fresh session (empty localStorage) until
  // GET /api/profiles resolves and the first profile is picked. On a
  // returning visit activeProfileId is already known synchronously from
  // localStorage, so this is true from the first render — no wait there.
  // A consumer that fires a profile-scoped query (App.tsx's useJobs) should
  // gate on this, not on activeProfileId alone: activeProfileId===null is a
  // REAL value once resolved ("no profile"), indistinguishable from
  // "haven't figured it out yet" without this flag — that ambiguity is what
  // caused the abort-and-refire race on first visit (query fires once with
  // no profile, aborts, refires once the real profile lands).
  profileResolved: boolean
}

const Ctx = createContext<ProfileCtx>({
  activeProfileId: null,
  setActiveProfileId: () => {},
  profileResolved: false,
})

const KEY = 'jobscout.activeProfileId'
const EXPLICIT_NONE = '__none__'

export function ProfileProvider({ children }: { children: ReactNode }) {
  const [activeProfileId, setActive] = useState<string | null>(
    () => {
      const stored = localStorage.getItem(KEY)
      return stored && stored !== EXPLICIT_NONE ? stored : null
    },
  )
  const [explicitlyNone, setExplicitlyNone] = useState(
    () => localStorage.getItem(KEY) === EXPLICIT_NONE,
  )
  // Known synchronously (no async wait needed) whenever localStorage already
  // had a stored preference — the common returning-visit case. Only a truly
  // empty KEY (first-ever visit) needs to wait on profilesLoaded below.
  const [profileResolved, setProfileResolved] = useState(
    () => localStorage.getItem(KEY) !== null,
  )
  const { data: profiles, isSuccess: profilesLoaded } = useProfiles()

  // First run should be useful without another hidden setup step: select the first
  // saved profile when no preference has ever been stored. A sentinel preserves an
  // intentional "No active profile" choice, while stale ids repair to the first
  // available profile instead of sending every personalized endpoint a 404.
  useEffect(() => {
    if (!profilesLoaded) return
    const firstProfileId = profiles?.[0]?.id ?? null
    if (activeProfileId) {
      if (!(profiles ?? []).some((profile) => profile.id === activeProfileId)) {
        setActive(firstProfileId)
        setExplicitlyNone(false)
      }
      setProfileResolved(true)
      return
    }
    if (!explicitlyNone && firstProfileId) {
      setActive(firstProfileId)
    }
    setProfileResolved(true)
  }, [activeProfileId, explicitlyNone, profiles, profilesLoaded])

  useEffect(() => {
    if (activeProfileId) localStorage.setItem(KEY, activeProfileId)
    else if (explicitlyNone) localStorage.setItem(KEY, EXPLICIT_NONE)
    else localStorage.removeItem(KEY)
  }, [activeProfileId, explicitlyNone])

  const setActiveProfileId = (id: string | null) => {
    setExplicitlyNone(id === null)
    setActive(id)
  }

  return (
    <Ctx.Provider value={{ activeProfileId, setActiveProfileId, profileResolved }}>
      {children}
    </Ctx.Provider>
  )
}

export function useActiveProfile() {
  return useContext(Ctx)
}
