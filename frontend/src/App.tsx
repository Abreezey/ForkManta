import { useCallback, useEffect, useRef, useState } from 'react'
import { api } from './api/client'
import { InteractiveSandboxView } from './components/InteractiveSandboxView'
import { TaskTray } from './components/TaskTray'
import { WorkflowImportStudio } from './components/WorkflowImportStudio'
import type {
  ExperimentSummary,
  ExperienceMode,
  FeaturedCase,
  HeroRealStory,
  LiveJob,
  RuntimeDoctorReport,
  Sandbox5508Config,
  Sandbox8238Config,
} from './types/forkmanta'
import { HomeView } from './views/HomeView'
import { WorkspaceView } from './views/WorkspaceView'

type AppRoute =
  | { kind: 'home' }
  | { kind: 'import' }
  | { kind: 'sandbox'; tab: '8238' | '5508' | 'suite'; jobId?: string | null }
  | { kind: 'experiment'; experimentId: string }

function parseHashRoute(): AppRoute {
  try {
    const h = window.location.hash || ''
    const m = h.match(/^#\/experiment\/(.+)$/)
    if (m && m[1]) return { kind: 'experiment', experimentId: decodeURIComponent(m[1]) }
    if (h === '#/import') return { kind: 'import' }
  } catch {}
  return { kind: 'home' }
}

export default function App() {
  const [route, setRoute] = useState<AppRoute>(() => parseHashRoute())
  useEffect(() => {
    const onHash = () => setRoute(parseHashRoute())
    window.addEventListener('hashchange', onHash)
    return () => window.removeEventListener('hashchange', onHash)
  }, [])
  const [experienceMode, setExperienceMode] = useState<ExperienceMode>(() => {
    try {
      return (localStorage.getItem('forkmanta_exp_mode') as ExperienceMode) || 'demo'
    } catch {
      return 'demo'
    }
  })

  const [heroStory, setHeroStory] = useState<HeroRealStory | null>(null)
  const [cases, setCases] = useState<FeaturedCase[]>([])
  const [experiments, setExperiments] = useState<ExperimentSummary[]>([])
  const [liveAvailable, setLiveAvailable] = useState(false)
  const [doctor, setDoctor] = useState<RuntimeDoctorReport | null>(null)
  const [jobsById, setJobsById] = useState<Record<string, LiveJob>>({})
  const [trayOpen, setTrayOpen] = useState(false)

  const [lastExperimentId, setLastExperimentId] = useState<string | null>(() => {
    try {
      return localStorage.getItem('forkmanta_last_exp')
    } catch {
      return null
    }
  })

  const streamsRef = useRef<Record<string, EventSource>>({})

  const handleSetMode = (m: ExperienceMode) => {
    setExperienceMode(m)
    try {
      localStorage.setItem('forkmanta_exp_mode', m)
    } catch {}
  }

  const refreshCatalog = useCallback(async () => {
    try {
      const [h, c, e, lj, doc] = await Promise.all([
        api.hero(),
        api.cases(),
        api.experiments(),
        api.liveJobs(),
        api.runtimeDoctor().catch(() => null),
      ])
      setHeroStory(h)
      setCases(c.cases || [])
      setExperiments(e.experiments || [])
      setLiveAvailable(Boolean(lj.live_available))
      if (doc) setDoctor(doc)
      const map: Record<string, LiveJob> = {}
      for (const j of lj.jobs || []) {
        map[j.job_id] = j
      }
      setJobsById((prev) => ({ ...prev, ...map }))
      return lj.jobs || []
    } catch {
      return []
    }
  }, [])

  const attachJobStream = useCallback(
    (jobId: string) => {
      if (streamsRef.current[jobId]) return
      const es = new EventSource(`/api/live/${encodeURIComponent(jobId)}/stream`)
      streamsRef.current[jobId] = es

      es.onmessage = (msg) => {
        try {
          const ev = JSON.parse(msg.data)
          setJobsById((prev) => {
            const cur = prev[jobId]
            if (!cur) return prev
            const nextEvents = [...(cur.events || []), ev].slice(-400)
            const nextStruct =
              ev.type === 'struct'
                ? [...(cur.structured_events || []), ev].slice(-250)
                : cur.structured_events || []

            let nextStatus: LiveJob['status'] = cur.status
            let nextPausing = Boolean(cur.pausing)
            let nextPausedInfo = cur.paused_info
            if (ev.type === 'completed') {
              nextStatus = 'completed'
              nextPausing = false
              nextPausedInfo = null
            } else if (ev.type === 'error') {
              nextStatus = 'failed'
              nextPausing = false
            } else if (ev.type === 'paused' || ev.event_type === 'paused_at_boundary') {
              nextStatus = 'paused'
              nextPausing = false
              nextPausedInfo = ev
            } else if (ev.type === 'resumed' || ev.event_type === 'resumed_from_boundary') {
              nextStatus = 'running'
              nextPausing = false
              nextPausedInfo = null
            } else if (ev.type === 'control' && ev.action === 'pause') {
              nextPausing = true
            }

            return {
              ...prev,
              [jobId]: {
                ...cur,
                status: nextStatus,
                pausing: nextPausing,
                paused_info: nextPausedInfo,
                stage: ev.stage || cur.stage,
                progress: typeof ev.progress === 'number' ? ev.progress : nextStatus === 'completed' ? 100 : cur.progress,
                run_name: ev.run_name || cur.run_name,
                experiment_id: ev.experiment_id || cur.experiment_id,
                error: ev.error || cur.error,
                events: nextEvents,
                structured_events: nextStruct,
              },
            }
          })
          if (ev.type === 'completed' || ev.type === 'error') {
            es.close()
            delete streamsRef.current[jobId]
            refreshCatalog()
          }
        } catch {}
      }

      es.onerror = () => {
        es.close()
        delete streamsRef.current[jobId]
        api
          .liveStatus(jobId)
          .then((j) => {
            setJobsById((prev) => ({ ...prev, [jobId]: j }))
            if (j.status === 'completed' || j.status === 'failed') refreshCatalog()
          })
          .catch(() => {})
      }
    },
    [refreshCatalog],
  )

  useEffect(() => {
    refreshCatalog().then((jobs) => {
      for (const j of jobs) {
        if (j.status === 'running' || j.status === 'paused') {
          attachJobStream(j.job_id)
        }
      }
    })
    return () => {
      Object.values(streamsRef.current).forEach((es) => es.close())
      streamsRef.current = {}
    }
  }, [refreshCatalog, attachJobStream])

  const openExperiment = (expId: string) => {
    setTrayOpen(false)
    setRoute({ kind: 'experiment', experimentId: expId })
    setLastExperimentId(expId)
    try {
      localStorage.setItem('forkmanta_last_exp', expId)
    } catch {}
  }

  const openSandbox = (tab: '8238' | '5508' | 'suite', jobId?: string | null) => {
    setTrayOpen(false)
    setRoute({ kind: 'sandbox', tab, jobId: jobId || null })
  }

  const openLiveJob = (jobId: string) => {
    setTrayOpen(false)
    const j = jobsById[jobId]
    const tab: '8238' | '5508' | 'suite' = j?.template_id === 5508 ? '5508' : '8238'
    if (j?.status === 'running' || j?.status === 'paused') attachJobStream(jobId)
    setRoute({ kind: 'sandbox', tab, jobId })
  }

  const registerAndTrackJob = (job: LiveJob, navigateToMonitor = true) => {
    setJobsById((prev) => ({ ...prev, [job.job_id]: job }))
    attachJobStream(job.job_id)
    if (navigateToMonitor) {
      setTrayOpen(false)
      const tab: '8238' | '5508' | 'suite' = job.template_id === 5508 ? '5508' : '8238'
      setRoute({ kind: 'sandbox', tab, jobId: job.job_id })
    }
  }

  const handleStartSandbox = async (cfg: Sandbox8238Config | Sandbox5508Config) => {
    const res = await api.startSandbox(cfg)
    registerAndTrackJob(res.job, true)
  }

  const handleStartSuite = async (tid: number, restartMode: 'none' | 'n8n' | 'full') => {
    const res = await api.startLive(tid, restartMode)
    registerAndTrackJob(res.job, true)
  }

  const handleLiveControl = async (
    jobId: string,
    payload: {
      action: 'pause' | 'resume' | 'step' | 'stop' | 'update_policy' | 'inject_turn'
      strategy_id?: string | null
      resource_policy?: Record<string, any> | null
    },
  ) => {
    const res = await api.liveControl(jobId, {
      action: payload.action,
      policy_override: payload.strategy_id || payload.resource_policy ? { strategy_id: payload.strategy_id, ...(payload.resource_policy || {}) } : null,
    })
    if (res.job) {
      setJobsById((prev) => ({ ...prev, [jobId]: res.job }))
    }
  }

  const allJobs = Object.values(jobsById).sort((a, b) => String(b.started_at || '').localeCompare(String(a.started_at || '')))

  return (
    <>
      {route.kind === 'home' && (
        <HomeView
          heroStory={heroStory}
          cases={cases}
          experiments={experiments}
          jobs={allJobs}
          doctor={doctor}
          lastExperimentId={lastExperimentId}
          experienceMode={experienceMode}
          onExperienceModeChange={handleSetMode}
          onOpenTaskTray={() => setTrayOpen((v) => !v)}
          onOpenSandbox={(tab) => openSandbox(tab)}
          onOpenImportStudio={() => {
            setTrayOpen(false)
            setRoute({ kind: 'import' })
          }}
          onOpenExperiment={openExperiment}
          onRefresh={refreshCatalog}
        />
      )}

      {route.kind === 'import' && (
        <WorkflowImportStudio
          liveAvailable={liveAvailable}
          doctor={doctor}
          runningAnyJob={allJobs.some((j) => j.status === 'running' || j.status === 'paused')}
          onBackHome={() => {
            setRoute({ kind: 'home' })
            refreshCatalog()
          }}
          onLiveJobStarted={(job) => registerAndTrackJob(job, true)}
          onOpenExperiment={openExperiment}
        />
      )}

      {route.kind === 'sandbox' && (
        <InteractiveSandboxView
          initialTab={route.tab}
          liveAvailable={liveAvailable}
          doctor={doctor}
          activeJob={route.jobId ? jobsById[route.jobId] || null : null}
          allJobs={allJobs}
          experienceMode={experienceMode}
          onExperienceModeChange={handleSetMode}
          onOpenTaskTray={() => setTrayOpen((v) => !v)}
          onBackHome={() => {
            setRoute({ kind: 'home' })
            refreshCatalog()
          }}
          onStartSandbox={handleStartSandbox}
          onStartSuite={handleStartSuite}
          onLiveControl={handleLiveControl}
          onOpenExperiment={openExperiment}
          onStartNewConfig={() => setRoute({ kind: 'sandbox', tab: route.tab, jobId: null })}
        />
      )}

      {route.kind === 'experiment' && (
        <WorkspaceView
          experimentId={route.experimentId}
          experienceMode={experienceMode}
          onExperienceModeChange={handleSetMode}
          liveAvailable={liveAvailable}
          allJobs={allJobs}
          onOpenTaskTray={() => setTrayOpen((v) => !v)}
          onOpenSandbox={(tab) => openSandbox(tab)}
          onOpenImportStudio={() => {
            setTrayOpen(false)
            setRoute({ kind: 'import' })
          }}
          onOpenLiveJob={openLiveJob}
          onOpenExperiment={openExperiment}
          onBranchJobStarted={(job) => registerAndTrackJob(job, false)}
          onBackHome={() => {
            setRoute({ kind: 'home' })
            refreshCatalog()
          }}
        />
      )}

      <TaskTray
        open={trayOpen}
        jobs={allJobs}
        onClose={() => setTrayOpen(false)}
        onOpenLiveJob={openLiveJob}
        onOpenExperiment={openExperiment}
      />
    </>
  )
}
