import type {
  BranchCompareResponse,
  BranchGraphDiff,
  BranchRecord,
  ExperimentDetail,
  ExperimentSummary,
  FeaturedCase,
  GenericWorkflowAnalysis,
  HeroRealStory,
  LiveJob,
  MemoryForensics,
  ReimportVerificationReport,
  RuntimeDoctorReport,
  Sandbox5508Config,
  Sandbox8238Config,
  WorkflowDiffResult,
} from '../types/forkmanta'

async function req<T>(url: string, init?: RequestInit): Promise<T> {
  const res = await fetch(url, init)
  const rawText = await res.text()
  if (!res.ok) {
    let msg = `HTTP ${res.status}`
    if (rawText) {
      try {
        const body = JSON.parse(rawText)
        msg = body?.detail || JSON.stringify(body)
      } catch {
        msg = rawText.slice(0, 360)
      }
    }
    throw new Error(msg)
  }
  if (!rawText) return {} as T
  return JSON.parse(rawText) as T
}

export const api = {
  health: () => req<any>('/api/health'),
  runtimeDoctor: () => req<RuntimeDoctorReport>('/api/runtime/doctor'),
  hero: () => req<HeroRealStory>('/api/hero'),
  cases: () => req<{ cases: FeaturedCase[] }>('/api/cases'),
  experiments: () => req<{ experiments: ExperimentSummary[] }>('/api/experiments'),
  experiment: (expId: string) => req<ExperimentDetail>(`/api/experiments/${encodeURIComponent(expId)}`),

  importFiles: async (files: File[], title: string) => {
    const fd = new FormData()
    fd.append('title', title)
    files.forEach((f) => fd.append('files', f))
    return req<{ experiment_id: string; unreviewed_code_nodes: string[]; detail: ExperimentDetail }>(
      '/api/experiments/import',
      { method: 'POST', body: fd },
    )
  },

  n8nTest: (base_url: string, api_key?: string) =>
    req<any>('/api/n8n/test', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ base_url, api_key: api_key || null }),
    }),

  n8nWorkflows: (base_url: string, api_key?: string) =>
    req<{ read_only: boolean; workflows: any[] }>('/api/n8n/workflows', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ base_url, api_key: api_key || null }),
    }),

  n8nImport: (base_url: string, workflow_ids: string[], api_key?: string, title?: string) =>
    req<{ experiment_id: string; detail: ExperimentDetail }>('/api/n8n/import', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ base_url, api_key: api_key || null, workflow_ids, title }),
    }),

  resolveQuarantine: (
    expId: string,
    payload: { item_id: string; action: 'assign-A' | 'assign-B' | 'keep-quarantined'; operator: string; note: string; allow_tainted: boolean },
  ) =>
    req<{ ok: boolean; resolution: any; detail: ExperimentDetail }>(
      `/api/experiments/${encodeURIComponent(expId)}/resolve`,
      {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(payload),
      },
    ),

  createBranchDraft: (
    expId: string,
    payload: { title: string; strategy_id: string; source_step_index?: number | null; note?: string; binding_overrides?: any[] },
  ) =>
    req<{ ok: boolean; branch: BranchRecord; branches: BranchRecord[] }>(
      `/api/experiments/${encodeURIComponent(expId)}/branches`,
      {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(payload),
      },
    ),

  executeBranch: (
    expId: string,
    payload: {
      title: string
      strategy_id: string
      source_step_index?: number | null
      checkpoint_file?: string | null
      branch_execution_mode?: 'checkpoint_inherit' | 'full_replay_from_start'
      parent_branch_id?: string | null
      note?: string
      resource_policy?: Record<string, any> | null
      allow_reshare?: boolean
      message_a?: string | null
      message_b?: string | null
      order?: string | null
      delay_ms?: number | null
      isolation_mode?: string | null
      restart_mode?: 'none' | 'n8n' | 'full'
      human_overrides?: Record<string, string> | null
      verify_new_learning?: boolean
    },
  ) =>
    req<{ ok: boolean; branch: BranchRecord; job: LiveJob; branches: BranchRecord[] }>(
      `/api/experiments/${encodeURIComponent(expId)}/branches/execute`,
      {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(payload),
      },
    ),

  compareBranches: (expId: string) =>
    req<BranchCompareResponse>(`/api/experiments/${encodeURIComponent(expId)}/branches/compare`),

  memoryForensics: (expId: string) =>
    req<{ ok: boolean; experiment_id: string; memory_forensics: MemoryForensics | null }>(
      `/api/experiments/${encodeURIComponent(expId)}/memory-forensics`,
    ),

  branchGraphDiff: (expId: string, leftId: string, rightId: string) =>
    req<BranchGraphDiff>(
      `/api/experiments/${encodeURIComponent(expId)}/branches/graph-diff?left=${encodeURIComponent(leftId)}&right=${encodeURIComponent(rightId)}`,
    ),

  liveScenarios: () => req<{ env: any; jobs: LiveJob[] }>('/api/live/scenarios'),
  liveJobs: () => req<{ jobs: LiveJob[]; live_available: boolean }>('/api/live/jobs'),
  liveStatus: (jobId: string) => req<LiveJob>(`/api/live/${encodeURIComponent(jobId)}`),

  liveControl: (
    jobId: string,
    payload: {
      action: 'pause' | 'resume' | 'step' | 'stop' | 'update_policy' | 'inject_turn'
      policy_override?: Record<string, any> | null
      extra_turn?: Record<string, any> | null
    },
  ) =>
    req<{ ok: boolean; control: any; job: LiveJob }>(`/api/live/${encodeURIComponent(jobId)}/control`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    }),

  startLive: (template_id: number, restart_mode: 'none' | 'n8n' | 'full' = 'none', title?: string) =>
    req<{ ok: boolean; job: LiveJob }>('/api/live/start', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ template_id, restart_mode, title }),
    }),

  startSandbox: (config: Sandbox8238Config | Sandbox5508Config) =>
    req<{ ok: boolean; job: LiveJob }>('/api/sandbox/run', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(config),
    }),

  exportUrl: (expId: string, format: 'markdown' | 'json') =>
    `/api/experiments/${encodeURIComponent(expId)}/export?format=${format}`,

  // v0.5.0 Generic User Workflow Studio, Resource Rules, Diff Preview, Export & Clean Re-Import
  importStudio: (payload: {
    title?: string | null
    workflow_a: Record<string, any>
    workflow_b?: Record<string, any> | null
    name_a?: string | null
    name_b?: string | null
  }) =>
    req<{
      ok: boolean
      experiment_id: string
      analysis: GenericWorkflowAnalysis
      resource_policies: Record<string, string>
      experiment: ExperimentDetail
    }>('/api/workflows/import-studio', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    }),

  updateResourceRules: (expId: string, rules: Record<string, string>) =>
    req<{ ok: boolean; experiment_id: string; resource_policies: Record<string, string> }>(
      `/api/experiments/${encodeURIComponent(expId)}/resource-rules`,
      {
        method: 'PUT',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ rules }),
      },
    ),

  previewPayload: (payload: {
    workflow_a: Record<string, any>
    message_a?: string | null
    message_b?: string | null
    session_id?: string | null
    field_overrides_a?: Record<string, any> | null
    field_overrides_b?: Record<string, any> | null
    custom_payload_a?: Record<string, any> | null
    custom_payload_b?: Record<string, any> | null
  }) =>
    req<{
      ok: boolean
      input_schema: any
      payload_a: Record<string, any>
      payload_b: Record<string, any>
    }>('/api/workflows/preview-payload', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    }),

  runGenericExperiment: (
    expId: string,
    payload: {
      title?: string | null
      steps?: any[] | null
      resource_policies?: Record<string, string> | null
      session_id?: string | null
      message_a?: string | null
      message_b?: string | null
      pref_a?: string | null
      pref_b?: string | null
      order?: string
      delay_ms?: number
      strategy_id?: string
      restart_mode?: 'none' | 'n8n' | 'full'
      public_doc_content?: string | null
      custom_payload_a?: Record<string, any> | null
      custom_payload_b?: Record<string, any> | null
      field_overrides_a?: Record<string, any> | null
      field_overrides_b?: Record<string, any> | null
    },
  ) =>
    req<{ ok: boolean; job: LiveJob }>(`/api/experiments/${encodeURIComponent(expId)}/generic/run`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    }),

  exportPreview: (expId: string, targetSide = 'B', namespaceSuffix = 'copy') =>
    req<{
      ok: boolean
      experiment_id: string
      title: string
      unified_verdict?: any
      diff: WorkflowDiffResult
      exports_history: Array<{ export_id: string; files: string[]; download_url: string }>
      reimport_verification?: ReimportVerificationReport | null
    }>(
      `/api/experiments/${encodeURIComponent(expId)}/export-preview?target_side=${encodeURIComponent(targetSide)}&namespace_suffix=${encodeURIComponent(namespaceSuffix)}`,
    ),

  exportPackage: (
    expId: string,
    payload: {
      selected_change_ids?: string[] | null
      target_side?: string
      namespace_suffix?: string
      resource_policies?: Record<string, string> | null
    },
  ) =>
    req<{
      ok: boolean
      export_id: string
      export_dir: string
      zip_path: string
      download_url: string
      files: string[]
      diff: WorkflowDiffResult
    }>(`/api/experiments/${encodeURIComponent(expId)}/export-package`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    }),

  exportReverify: (
    expId: string,
    payload: {
      export_id?: string | null
      mode?: 'quick' | 'full'
      selected_change_ids?: string[] | null
      target_side?: string
      namespace_suffix?: string
      resource_policies?: Record<string, string> | null
      steps?: any[] | null
    },
  ) =>
    req<{ ok: boolean; export_id: string; job: LiveJob }>(
      `/api/experiments/${encodeURIComponent(expId)}/export-reverify`,
      {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(payload),
      },
    ),

  eventTimeline: (expId: string) =>
    req<{ ok: boolean; experiment_id: string; timeline: any; first_cross_side_incident: any }>(
      `/api/experiments/${encodeURIComponent(expId)}/timeline`,
    ),

  recurrenceAttribution: (expId: string) =>
    req<{ ok: boolean; experiment_id: string; recurrence_attribution: any; physical_recovery_verification: any }>(
      `/api/experiments/${encodeURIComponent(expId)}/recurrence`,
    ),

  recoveryPreview: (expId: string, human_overrides: Record<string, string>) =>
    req<{
      ok: boolean
      experiment_id: string
      override_count: number
      zone_counts: { zone_A: number; zone_B: number; zone_shared: number; zone_Q: number }
      risk_warnings: Array<{
        record_id: string
        original_owner?: string
        original_taint_status?: string
        original_action?: string
        override_action: string
        risk_level: string
        risk_zh: string
      }>
      has_high_risk: boolean
    }>(`/api/experiments/${encodeURIComponent(expId)}/recovery-preview`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ human_overrides }),
    }),

  checkpointState: (
    expId: string,
    opts?: { checkpoint_file?: string | null; step_index?: number | null; clock_mode?: 'checkpoint' | 'live_now' },
  ) => {
    const qs = new URLSearchParams()
    if (opts?.checkpoint_file) qs.set('checkpoint_file', opts.checkpoint_file)
    if (opts?.step_index != null) qs.set('step_index', String(opts.step_index))
    if (opts?.clock_mode) qs.set('clock_mode', opts.clock_mode)
    const suffix = qs.toString() ? `?${qs.toString()}` : ''
    return req<any>(`/api/experiments/${encodeURIComponent(expId)}/checkpoint-state${suffix}`)
  },

  counterfactualCandidates: (
    expId: string,
    opts?: { side?: string; step_id?: string; checkpoint_file?: string },
  ) => {
    const qs = new URLSearchParams()
    if (opts?.side) qs.set('side', opts.side)
    if (opts?.step_id) qs.set('step_id', opts.step_id)
    if (opts?.checkpoint_file) qs.set('checkpoint_file', opts.checkpoint_file)
    const suffix = qs.toString() ? `?${qs.toString()}` : ''
    return req<any>(`/api/experiments/${encodeURIComponent(expId)}/counterfactual/candidates${suffix}`)
  },

  counterfactualGet: (expId: string) =>
    req<{ ok: boolean; experiment_id: string; study: any; active_job: any }>(
      `/api/experiments/${encodeURIComponent(expId)}/counterfactual`,
    ),

  counterfactualGraph: (expId: string) =>
    req<{ ok: boolean; experiment_id: string; study_id?: string; graph: any; active_job: any }>(
      `/api/experiments/${encodeURIComponent(expId)}/counterfactual/graph`,
    ),

  counterfactualRun: (
    expId: string,
    payload: {
      checkpoint_file?: string | null
      target_side?: string | null
      step_id?: string | null
      candidate_ids?: string[] | null
      mode?: 'pre_answer' | 'pre_propagation'
      action_mode?: 'restore_original' | 'keep-quarantined' | 'quarantine'
      repeats?: number
      max_interventions?: number
      include_unrelated_control?: boolean
      run_no_intervention_control?: boolean
    },
  ) =>
    req<{ ok: boolean; experiment_id: string; job: any }>(
      `/api/experiments/${encodeURIComponent(expId)}/counterfactual/run`,
      {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(payload),
      },
    ),

  counterfactualApplyMinimal: (
    expId: string,
    payload: {
      repair_tier?: 'minimal_fault' | 'minimal_context' | 'minimal_security' | 'custom'
      use_security_repair?: boolean
      custom_remove_ids?: string[] | null
      restart_mode?: 'none' | 'n8n'
      verify_new_learning?: boolean
    },
  ) =>
    req<{ ok: boolean; branch: BranchRecord; branches: BranchRecord[]; job: LiveJob }>(
      `/api/experiments/${encodeURIComponent(expId)}/counterfactual/apply-minimal`,
      {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(payload),
      },
    ),
}
