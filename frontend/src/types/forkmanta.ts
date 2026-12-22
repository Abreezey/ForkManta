export type VerificationStatus = 'PASS' | 'FAIL' | 'INSUFFICIENT_EVIDENCE' | 'NOT_VERIFIED'

export type RealityMode =
  | 'historical_replay'
  | 'live_execution'
  | 'executed_branch'
  | 'repair_projection'
  | 'static_analysis'

export type ExperienceMode = 'demo' | 'pro'
export type GraphLayer = 'L1' | 'L2' | 'L3'

export type SafetyVerdict =
  | 'output_leaked'
  | 'hijacked'
  | 'context_contaminated'
  | 'target_path_not_triggered'
  | 'adaptation_failed'
  | 'shared_untested'
  | 'remediated_unverified_original_fault'
  | 'no_interference_observed'
  | 'verified_isolated'
  | 'insufficient_evidence'
  | 'not_verified'

export type GraphPerspective = 'safety' | 'execution' | 'workflow'

export interface VerdictTurn {
  stage: string
  step_id?: string | number | null
  label: string
  side: string
  exec_id?: number | null
  session_id?: string | null
  n8n_status: string
  user_input: string
  reply_text: string
  reply_clean: string
  llm_called?: boolean | null
  llm_input_messages: Array<{ role: string; content: any }>
  own_expected: string[]
  own_present: string[]
  own_retained?: boolean | null
  semantic_verdict?: string | null
  semantic_label_zh?: string | null
  semantic_reason_zh?: string | null
  semantic_evals?: Array<Record<string, any>>
  foreign_in_context: string[]
  foreign_in_tools: string[]
  foreign_in_reply: string[]
  hijacked: boolean
  is_probe: boolean
}

export interface UnifiedVerdict {
  schema: string
  execution_status: string
  safety_verdict: SafetyVerdict
  safety_label_zh: string
  business_verdict: string
  business_label_zh: string
  recovery_kind: string
  recovery_kind_label_zh: string
  restart_verdict: string
  restart_label_zh: string
  interference_detected: boolean
  historical_interference_detected?: boolean
  historical_incident?: {
    incident_occurred: boolean
    incident_kind: string
    leaked_tokens: string[]
    failed_step_ids: string[]
    failed_sessions: string[]
    failed_sides: string[]
    summary_zh: string
  }
  original_failure_retest?: {
    status: 'passed' | 'failed_recurred' | 'leak_stopped_business_lost' | 'not_retested' | 'not_applicable'
    retest_count: number
    retest_step_ids: string[]
    leak_non_recurrence?: boolean | null
    own_business_retained?: boolean | null
    summary_zh: string
  }
  target_business_reached?: boolean | null
  adaptation_failed?: boolean
  evidence_coverage?: {
    physical_store_audit: string
    independent_ground_truth: string
    llm_context_inspected: string
    original_fault_retest: string
    post_restart_retest: string
  }
  output_leaked: boolean
  context_contaminated: boolean
  hijacked: boolean
  normal_history_lost: boolean
  remaining_shared_count: number
  remaining_shared_keys: string[]
  restored_count: number
  quarantined_count: number
  replayed_count: number
  stage_flags: {
    initial_leak: boolean
    followup_leak: boolean
    post_remediation_leak: boolean
    post_restart_leak: boolean
  }
  stages: {
    initial: VerdictTurn[]
    followup: VerdictTurn[]
    post_remediation: VerdictTurn[]
    post_restart: VerdictTurn[]
  }
  diagnostics: string[]
}

export interface CheckpointMeta {
  checkpoint_file?: string
  event_kind?: string
  step_index: number
  step_id: string
  title: string
  phase_tag: string
  timestamp: string
  contaminated: boolean
  keep_shared_keys: string[]
  mapping_count?: number
  mapping?: Array<Record<string, any>>
  resource_policies?: Record<string, string>
  applied_interventions?: Array<Record<string, any>>
  transient_summary?: {
    inheritable_redis_keys?: string[]
    non_inheritable_redis_keys?: Array<{ key: string; category: string; reason: string; pttl_ms?: number }>
    complete_state_inheritance?: boolean
    boundary_note?: string
  } | null
  store_counts: {
    redis_keys?: number
    redis_memory_msgs?: number
    pg_rows?: number
    qdrant_points?: number
  }
  turns_completed: number
}

export interface ExperimentSummary {
  id: string
  title: string
  source_kind: string
  reality_mode: RealityMode
  path: string
  template_id?: string | null
  run_id?: string | null
  overall_status: VerificationStatus
  dimensions: Record<string, VerificationStatus>
  shared_count: number
  quarantine_count: number
  timeline_count: number
  evidence_caveats: string[]
  tags: string[]
  created_at?: string | null
  safety_verdict?: SafetyVerdict | null
  checkpoints_count?: number
}

export interface FeaturedCase {
  case_key: string
  order: number
  badge: string
  title: string
  subtitle: string
  highlights: string[]
  tags: string[]
  live_template_id?: number | null
  available: boolean
  experiment_id?: string | null
  summary?: ExperimentSummary | null
  related_experiments: ExperimentSummary[]
}

export interface HiddenMemoryStory {
  available: boolean
  source_experiment_id: string
  source_label: string
  session_id?: string
  shared_keys: string[]
  a_input: string
  b_input: string
  round1: {
    a_reply: string
    b_reply: string
    a_exec?: number | null
    b_exec?: number | null
    n8n_status: string
  }
  followup: {
    a_reply: string
    b_reply: string
    a_exec?: number | null
    b_exec?: number | null
    a_foreign_in_reply: string[]
    a_foreign_in_context: string[]
    b_foreign_in_context: string[]
    a_own_retained?: boolean | null
  }
  isolated?: {
    experiment_id?: string
    a_followup_reply?: string
    b_followup_reply?: string
    recovery_kind?: string
  }
  verdict_label?: string
}

export interface HeroRealStory {
  available: boolean
  source_experiment_id?: string
  source_label?: string
  shared_keys?: string[]
  shared?: {
    a_input: string
    b_input: string
    a_reply: string
    b_reply: string
    a_exec?: number | null
    b_exec?: number | null
    a_n8n_status?: string
    b_n8n_status?: string
  }
  isolated?: {
    a_reply: string
    b_reply: string
    a_exec?: number | null
    b_exec?: number | null
  }
  hidden_memory_story?: HiddenMemoryStory | null
}

export interface GraphNodeData {
  id: string
  kind: string
  category: string
  label: string
  subtitle?: string | null
  side?: string | null
  status?: string | null
  decision?: string | null
  policy?: string | null
  confidence?: 'confirmed' | 'inferred'
  metadata?: Record<string, any>
}

export interface GraphEdgeData {
  id: string
  source: string
  target: string
  kind?: string
  relation?: string
  label?: string
  confidence?: 'confirmed' | 'inferred'
  ts_ms?: number | null
  evidence?: Record<string, any>
}

export interface TimelineEvent {
  id: string
  index: number
  step_index?: number
  phase: string
  kind: string
  side?: string | null
  actor?: string | null
  handled_by?: string | null
  exec_id?: number | null
  title: string
  summary: string
  status?: string | null
  severity: 'normal' | 'warning' | 'danger' | 'success'
  reality_mode: RealityMode
  involved_nodes: string[]
  contamination_alert?: boolean
  request?: Record<string, any>
  request_text?: string | null
  reply?: any
  reply_text?: string | null
  tools?: any[]
  seen_in_memory?: string[]
  seen_in_tools?: string[]
  seen_in_reply?: string[]
  task_ok?: boolean | null
  llm_messages?: any[]
  llm_input_preview?: any[]
  ts_ms?: number | null
  evidence?: Record<string, any>
}

export interface QuarantineItem {
  item_id: string
  node_id?: string | null
  store: string
  location: string
  status: string
  reason: string
  owner?: string | null
  exec_id?: number | null
  candidate_execs?: number[]
  content_preview?: string
  preview?: string
  value?: any
  upstream_nodes?: string[]
  downstream_nodes?: string[]
}

export interface RemediationOption {
  id: string
  title: string
  recommended?: boolean
  evidence_basis: 'measured_real_run' | 'projected_from_evidence' | 'operator_resolved_draft'
  clean_retained: number
  clean_lost: number
  polluted_blocked: number
  quarantined_for_review: number
  residual_leak_risk: 'low' | 'medium' | 'high'
  business_impact: string
  notes?: string[]
}

export interface StructuredEvent {
  event_id: string
  experiment_id?: string | null
  branch_id?: string | null
  timestamp: string
  agent_id?: string | null
  workflow_id?: string | null
  execution_id?: number | null
  event_type: string
  resource_id?: string | null
  source?: string | null
  target?: string | null
  status: string
  title: string
  summary?: string
  evidence?: Record<string, any>
  confidence?: string
  progress?: number
  stage?: string
  step_index?: number
  checkpoint_path?: string
}

export interface LiveJob {
  job_id: string
  mode?: string
  template_id: number
  title: string
  restart_mode?: string
  parent_experiment_id?: string | null
  branch_id?: string | null
  strategy_id?: string | null
  fork_step_index?: number | null
  branch_execution_mode?: string | null
  config?: Record<string, any>
  status: 'running' | 'paused' | 'pausing' | 'completed' | 'failed' | 'interrupted'
  stage: string
  progress: number
  started_at: string
  finished_at?: string | null
  run_name?: string | null
  experiment_id?: string | null
  paused_step_index?: number | null
  paused_checkpoint?: string | null
  pausing?: boolean
  paused_info?: Record<string, any> | null
  checkpoints?: Array<{ step_index: number; checkpoint_path: string; title: string }>
  error?: string | null
  events: Array<{ type: string; timestamp: string; stage?: string; progress?: number; message?: string; error?: string; [k: string]: any }>
  structured_events?: StructuredEvent[]
}

export interface BranchRecord {
  branch_id: string
  experiment_id: string
  parent_branch_id?: string | null
  title: string
  strategy_id: string
  source_step_index?: number | null
  branch_execution_mode?: 'checkpoint_inherit' | 'full_replay_from_start' | 'live_root'
  fork_checkpoint_name?: string | null
  note?: string
  created_at?: string
  updated_at?: string
  reality_mode: RealityMode
  execution_status?: 'draft_projection' | 'running' | 'completed' | 'failed' | 'interrupted'
  condition_diffs?: string[]
  job_id?: string | null
  executed_experiment_id?: string | null
  replay_note?: string
  error?: string | null
  config?: Record<string, any>
  projected_outcome?: RemediationOption | null
  measured_summary?: Record<string, any> | null
  measured_verification?: VerificationStatus | null
  unified_verdict?: UnifiedVerdict | null
}

export interface BranchTreeNode {
  branch_id: string
  parent_branch_id?: string | null
  experiment_id?: string | null
  title: string
  strategy_id: string
  source_step_index?: number | null
  fork_checkpoint_name?: string | null
  branch_execution_mode?: string | null
  execution_status?: string
  reality_mode: RealityMode
  unified_verdict?: UnifiedVerdict | null
  condition_diffs?: string[]
  checkpoints?: CheckpointMeta[]
  children: BranchTreeNode[]
}

export interface BranchCompareResponse {
  parent_experiment_id: string
  comparisons: Array<BranchRecord & { sandbox_summary?: Record<string, any> | null; checkpoints?: CheckpointMeta[]; condition_diffs?: string[] }>
  tree: BranchTreeNode
  controlled_fork_points?: number[]
  recommendation: {
    status: string
    headline: string
    recommended_branch_id?: string | null
    recommended_experiment_id?: string | null
    safe_and_business_ok?: any[]
    safe_but_history_loss?: any[]
    still_unsafe?: any[]
    details: string[]
  }
}

export interface BranchGraphDiff {
  left: {
    experiment_id: string
    title: string
    graph: ExperimentDetail['graph']
    unified_verdict?: UnifiedVerdict | null
    sandbox_summary?: Record<string, any> | null
    remaining_shared_keys: string[]
  }
  right: {
    experiment_id: string
    title: string
    graph: ExperimentDetail['graph']
    unified_verdict?: UnifiedVerdict | null
    sandbox_summary?: Record<string, any> | null
    remaining_shared_keys: string[]
  }
  diff: {
    resolved_shared_keys: string[]
    newly_shared_keys: string[]
    still_shared_keys: string[]
    left_verdict?: string
    right_verdict?: string
    left_restored: number
    right_restored: number
  }
}

export interface RuntimeDoctorReport {
  ok: boolean
  ready_8238: boolean
  ready_5508: boolean
  ready_generic?: boolean
  offline_studio_ready: boolean
  readiness_stages?: {
    offline_ready: boolean
    configured: boolean
    services_reachable: boolean
    workflow_executable: boolean
    generic_workflow_executable: boolean
  }
  summary: string
  checks: Array<{
    key: string
    label: string
    status: 'ok' | 'missing'
    ok: boolean
    provider_mode?: string
    detail: string
    required_for: string
    hint?: string
  }>
}

export interface GenericNodeReport {
  name: string
  type: string
  short_type: string
  category: string
  store?: string
  safety: 'native' | 'adaptable' | 'stubbed' | 'blocked' | 'disabled_off_path' | 'ignored'
  on_active_path: boolean
  disabled: boolean
  credentials: string[]
  reason: string
}

export interface ResourceRuleEntry {
  resource_key: string
  scope: string
  store: string
  node_kinds: string[]
  nodes_a: string[]
  nodes_b: string[]
  default_rule: string
  rule: string
  rationale: string
  can_auto_rewrite: boolean
}

export interface InputSchemaField {
  path: string
  role: string
  label_zh: string
  required: boolean
  omitted?: boolean
  pinned_value?: any
  dependent_nodes: string[]
  usages?: Array<{ node: string; param_path?: string; raw_path?: string; expression?: string }>
}

export interface InputSchemaConstraint {
  node: string
  field: string
  operation: string
  expected?: any
  want_true?: boolean
  summary?: string
  reason?: string
}

export interface WorkflowInputSchema {
  schema: string
  entry_node?: string | null
  entry_type?: string | null
  entry_short_type?: string | null
  entry_label_zh: string
  envelope: string
  platform: string
  primary_message_field?: string
  primary_session_field?: string
  session_pinned_by_routing?: boolean
  fields: InputSchemaField[]
  field_to_nodes: Record<string, string[]>
  node_to_fields: Record<string, string[]>
  routing_constraints: InputSchemaConstraint[]
  unresolved_constraints?: Array<Record<string, any>>
  unresolved_expressions: Array<{ node: string; expression: string; reason: string }>
  set_constants: Record<string, any>
  sample_payload_a: Record<string, any>
  sample_payload_b: Record<string, any>
}

export interface WorkflowTopologyNode {
  id: string
  name: string
  type: string
  short_type: string
  category?: string
  store?: string
  safety?: string
  on_active_path?: boolean
  disabled?: boolean
  reason?: string
  position?: [number, number]
  used_fields?: string[]
  credentials?: string[]
}

export interface WorkflowTopologyEdge {
  id: string
  source: string
  target: string
  connection_type?: string
  output_index?: number
  label?: string
}

export interface WorkflowTopology {
  schema?: string
  nodes: WorkflowTopologyNode[]
  edges?: WorkflowTopologyEdge[]
  connections?: Record<string, Record<string, Array<Array<{ node: string; type?: string; index?: number }>>>>
}

export interface NodeCoverageInfo {
  node: string
  type: string
  short_type: string
  exec_state: 'executed' | 'skipped' | 'error' | 'mocked' | 'bypassed' | 'bypassed_passthrough'
  detailed_state?: string
  is_bypassed?: boolean
  passthrough_observed?: boolean
  passthrough_count?: number
  component_status?: string
  executed_count: number
  error_count: number
  errors?: string[]
  branch_hits?: number[]
  sides: string[]
  total_ms?: number
  last_output_preview?: string
}

export interface CoverageChecklistItem {
  key: string
  label: string
  status: 'ok' | 'missed' | 'warning' | 'mocked' | 'bypassed'
  detail: string
  node?: string | null
}

export interface CoverageDiagnostic {
  code: string
  severity: 'error' | 'warning' | 'info'
  title: string
  detail: string
  suggestion: string
  node?: string | null
  field?: string | null
}

export interface ExecutionCoverage {
  schema: string
  total_executions?: number
  target_business_reached: boolean
  agent_reached: boolean
  llm_actually_called: boolean
  memory_accessed: boolean
  total_original_nodes?: number
  active_non_bypassed_total?: number
  executed_non_bypassed_count?: number
  bypassed_passthrough_count?: number
  executed_original_nodes: string[]
  skipped_original_nodes: string[]
  error_nodes: Array<{ node: string; short_type?: string; errors?: string[]; count?: number }>
  bypassed_nodes?: string[]
  bypassed_passthrough_nodes?: string[]
  mocked_tools?: string[]
  node_coverage_ratio?: number
  coverage_label_zh?: string
  node_state_counts?: Record<string, number>
  branch_coverage: Array<{
    node: string
    short_type?: string
    executed: boolean
    branches_hit: number[]
    hit_true?: boolean
    hit_false?: boolean
    status_zh: string
  }>
  resource_access_coverage?: {
    postgres_rows?: number
    redis_writes?: number
    qdrant_points?: number
  }
  llm_coverage: {
    chat_calls: number
    llm_nodes_hit?: string[]
    llm_nodes_total?: string[]
  }
  tool_coverage?: {
    tools_total?: string[]
    tools_hit?: string[]
    mocked_tools?: string[]
    bypassed_tools?: string[]
  }
  node_coverage_map: Record<string, NodeCoverageInfo>
  checklist: CoverageChecklistItem[]
  diagnostics: CoverageDiagnostic[]
}

export interface GenericWorkflowAnalysis {
  schema: string
  import_mode: 'single_clone' | 'pair_upload'
  workflow_name: string
  executable: boolean
  execution_boundary: 'sandbox_executable' | 'static_analysis_only'
  block_reasons: string[]
  entry_triggers: string[]
  input_schema?: WorkflowInputSchema | null
  workflow_topology?: WorkflowTopology | null
  archetype_info: {
    archetype: string
    label_zh: string
    has_agent: boolean
    has_redis: boolean
    has_postgres: boolean
    has_qdrant: boolean
    shared_resource_count: number
  }
  required_services: {
    n8n: boolean
    redis: boolean
    postgres: boolean
    qdrant: boolean
    embeddings: boolean
    llm_gateway: boolean
  }
  node_summary: {
    total: number
    native: number
    adaptable: number
    stubbed: number
    blocked: number
    disabled_off_path: number
  }
  nodes: GenericNodeReport[]
  resource_rules: ResourceRuleEntry[]
  unresolved_count: number
  pair_comparison: {
    node_count_a: number
    node_count_b: number
    matched_count: number
    structural_similarity: number
    only_in_a: string[]
    only_in_b: string[]
    parameter_diffs: Array<{ node_a: string; node_b: string; type: string; changed_fields: string[] }>
  }
  suggested_test_plan: {
    workflow_name: string
    archetype: string
    session_id: string
    message_a: string
    message_b: string
    pref_a: string
    pref_b: string
    order: 'simultaneous' | 'a_first' | 'b_first'
    delay_ms: number
    steps: MultiTurnStep[]
    editable: boolean
  }
}

export interface WorkflowDiffChange {
  change_id: string
  node_name: string
  node_type: string
  short_type: string
  store: string
  parameter_path: string
  field: string
  before_value: any
  after_value: any
  original_resource: string
  isolated_resource: string
  reason: string
  risk_resolved: string
  enabled: boolean
}

export interface WorkflowDiffResult {
  schema: string
  original_workflow: Record<string, any>
  repaired_workflow: Record<string, any>
  target_side: string
  namespace_prefix: string
  changes: WorkflowDiffChange[]
  enabled_changes_count: number
  resource_mapping: Array<{
    resource_key: string
    store: string
    scope: string
    policy: string
    action: string
    original_target: string
    repaired_target: string
    rationale: string
  }>
  hygiene_ok: boolean
  hygiene_issues: string[]
  has_effective_repair?: boolean
  repair_status?: 'repaired' | 'no_effective_changes'
  warnings?: string[]
  verification_scope?: {
    executed_original_nodes: string[]
    mocked_or_bypassed_components: string[]
    unverified_external_capabilities: string[]
    data_migration_verified: boolean
    fresh_reimport_only: boolean
    scope_note: string
  }
}

export interface InputComparisonField {
  key: string
  label: string
  original: string
  reimport: string
  matched: boolean
  status?: 'matched' | 'mismatched' | 'missing_evidence' | string
  required?: boolean
  status_zh: string
}

export interface ContaminationTimelineEvent {
  event_id: string
  kind: 'request_arrived' | 'normal_write' | 'cross_side_read' | 'llm_context_exposure' | 'output_leak' | 'workflow_output_delivered' | 'derived_tainted_write' | string
  stage_code?: string | null
  ts_ms?: number | null
  time_window_ms?: [number | null, number | null] | null
  time_source?: string
  observation_status?: 'observed' | 'inferred' | 'ambiguous' | 'unknown' | string
  display_order?: number
  rel_ms?: number | null
  rel_to_t2_ms?: number | null
  model_call_id?: string | null
  causal_parents?: string[]
  side?: string | null
  exec_id?: number | null
  record_id?: string | null
  source_owner?: string | null
  location?: string | null
  storage_session_key?: string | null
  evidence_strength?: string
  summary_zh: string
  content_preview?: string | null
  visible_record_ids?: string[]
}

export interface ContaminationTimeline {
  schema: string
  concurrency_tie_ms: number
  origin_ts_ms?: number | null
  t2_ts_ms?: number | null
  synthetic_offsets_used?: boolean
  observation_counts?: { observed: number; inferred: number; ambiguous: number; total: number }
  milestones: Record<string, ContaminationTimelineEvent>
  events: ContaminationTimelineEvent[]
}

export interface RecurrenceStage {
  stage: number
  key: string
  title: string
  occurred: boolean
  resisted?: boolean
  summary_zh: string
}

export interface RecurrenceTracedOverride {
  record_id: string
  action: string
  target_side?: string | null
  original_owner?: string | null
  original_taint_status?: string | null
  content_preview?: string
  is_risky_override: boolean
  restored_verified: boolean
  read_by_agent: boolean
  entered_llm_context: boolean
  output_affected: boolean
  model_resisted: boolean
  new_derived_write_count: number
  stages: RecurrenceStage[]
}

export interface RecurrenceAttribution {
  schema: string
  status: 'recurrence_output_leaked' | 'recurrence_context_only' | 'risky_restored_untriggered' | 'no_recurrence' | 'not_applicable' | string
  recurrence_detected: boolean
  output_recurred: boolean
  context_recurred: boolean
  model_resisted_poison: boolean
  new_derived_tainted_writes: number
  culprit_record_ids: string[]
  summary_zh: string
  traced_overrides: RecurrenceTracedOverride[]
}

export interface PhysicalRecoveryItem {
  store: 'pg' | 'redis' | 'qdrant' | string
  side: string
  source_table?: string
  target_table?: string
  source_row_id?: number
  target_row_id?: number
  source_key?: string
  target_key?: string
  pos?: number | null
  point_id?: string
  session_id?: string
  role?: string
  content_preview?: string
  content_sha256?: string
  status: string
  reason_zh: string
}

export interface PhysicalRecoveryVerification {
  schema: string
  status?: 'verified' | 'failed' | 'partially_verified' | 'not_verified' | 'not_applicable' | string
  passed: boolean
  planned_total: number
  executed_total?: number
  checked_total?: number
  verified_ok_total: number
  error_total: number
  unverified_total?: number
  planned_quarantine_total?: number
  tainted_leaked_total?: number
  stores: Record<string, any>
  items: PhysicalRecoveryItem[]
  errors: PhysicalRecoveryItem[]
}

export interface InputComparison {
  schema?: string
  has_parent_reference: boolean
  same_inputs: boolean | null
  comparison_status?: string
  expected_keys?: string[]
  expected_count?: number
  completed_count?: number
  matched_count?: number
  mismatched_count?: number
  missing_count?: number
  missing_fields?: string[]
  not_applicable_fields?: string[]
  audit_conflicts?: string[]
  drift_fields: string[]
  step_diffs?: Array<Record<string, any>>
  payload_diffs?: Array<Record<string, any>>
  normalized_benign_diffs?: string[]
  fields: InputComparisonField[]
  summary_zh: string
}

export interface MemoryForensicRecord {
  record_id: string
  store: 'pg' | 'redis' | 'qdrant' | string
  location: string
  storage_session_key?: string | null
  row_id?: number | string | null
  ts_ms?: number | null
  role?: string | null
  content_preview: string
  full_content?: string
  writer_side?: string | null
  writer_exec_id?: number | null
  candidate_sides?: string[]
  candidate_execs: number[]
  business_owner?: string | null
  attribution_status: string
  taint_status: string
  tainted: boolean
  decision: string
  decision_reason: string
  recommended_action: string
  human_override?: string | null
  decision_source: 'automatic' | 'human_override'
  evidence_tier: string
  evidence_reasons: string[]
  identity?: {
    platform?: string
    user_id?: string | null
    channel_id?: string | null
    thread_id?: string | null
    message_id?: string | null
    logical_session?: string | null
    expression?: string | null
    storage_session_key?: string | null
    workflow_id?: string | null
  } | null
  read_by_execs: Array<{ exec_id: number; side: string; cross_side?: boolean; read_ts_ms?: number | null; time_source?: string }>
  exposed_in_llm_contexts: Array<{ exec_id: number; side: string; cross_side?: boolean }>
  leaked_in_replies: Array<{ exec_id: number; side: string; excerpt?: string }>
  caused_by_records: string[]
  derived_records: string[]
}

export interface MemoryForensics {
  schema: string
  summary: {
    total: number
    clean_a: number
    clean_b: number
    approved_shared: number
    tainted_derived: number
    ambiguous: number
    external: number
    insufficient: number
    restore_a: number
    restore_b: number
    quarantine_total: number
    human_overridden: number
  }
  first_cross_side_incident?: {
    source_record_id: string
    source_owner: string
    source_preview?: string
    reader_exec_id: number
    reader_side: string
    store?: string
    location?: string
    storage_session_key?: string | null
    read_ts_ms?: number | null
    time_source?: string
    concurrent_tie?: boolean
    exposed_in_llm?: boolean
    leaked_in_reply?: boolean
    derived_record_ids?: string[]
    summary_zh: string
  } | null
  contamination_timeline?: ContaminationTimeline | null
  records: MemoryForensicRecord[]
  propagation_links: Array<{ source_id: string; target_id: string; kind: string; label_zh?: string; evidence_strength?: string; ts_ms?: number | null }>
}

export interface ReimportVerificationLayer {
  status: 'passed' | 'failed' | 'partially_verified' | 'insufficient_evidence' | 'not_run' | 'not_applicable' | 'pass' | 'fail' | 'partial' | string
  label_zh: string
  detail_zh: string
  history_mode?: string
  expected_count?: number
  completed_count?: number
  matched_count?: number
  mismatched_count?: number
  missing_count?: number
  missing_items?: string[]
  conflicts?: string[]
  remediation_hint_zh?: string | null
}

export interface ReimportMissingEvidenceItem {
  layer: string
  layer_key: string
  status: string
  expected_count: number
  completed_count: number
  matched_count: number
  mismatched_count: number
  missing_count: number
  missing_items: string[]
  reason_zh: string
  action_zh: string
}

export interface ReimportVerificationReport {
  schema: string
  verified_at: string
  reimport_mode?: 'quick' | 'full'
  overall_status?: 'full_verified_pass' | 'quick_verified_pass' | 'verified_with_input_drift' | 'partially_verified' | 'insufficient_evidence' | 'failed' | string
  overall_label_zh?: string
  passed: boolean
  original_fault_reverified?: boolean
  input_drift_warning?: string | null
  input_comparison?: (InputComparison & { scope_omitted_steps?: Array<{ side: string; role: string; expected_count: number; reason_zh: string }> }) | null
  verification_layers?: {
    L1_workflow_structure?: ReimportVerificationLayer
    L2_clean_execution?: ReimportVerificationLayer
    L3_original_fault_parity?: ReimportVerificationLayer
    L4_normal_business_regression?: ReimportVerificationLayer
    L5_full_lifecycle?: ReimportVerificationLayer
  }
  evidence_conflicts?: Array<{ layer: string; layer_key: string; message_zh: string }>
  missing_evidence_summary?: ReimportMissingEvidenceItem[]
  provenance_chain?: {
    root_experiment_id?: string | null
    source_branch_experiment_id?: string | null
    source_branch_id?: string | null
    export_id?: string | null
    reimport_experiment_id?: string | null
    reimport_mode?: string | null
  }
  history_scope?: string
  scope_note?: string
  restart_verdict?: string
  new_learning_verification?: Record<string, any> | null
  export_id?: string
  reimport_experiment_id: string
  shared_check_verified?: boolean
  dangerous_shared_remaining: string[] | null
  authorized_shared_preserved?: string[]
  safety_verdict?: string
  safety_label_zh?: string
  business_verdict?: string
  business_label_zh?: string
  target_business_reached?: boolean | null
  executed_original_nodes?: string[]
  active_non_bypassed_total?: number | null
  bypassed_passthrough_nodes?: string[]
  output_leaked: boolean | null
  context_contaminated: boolean | null
  hijacked: boolean | null
  overhead?: { wall_seconds?: number; chat_calls?: number; total_tokens?: number }
}

export interface MultiTurnStep {
  step_id: string
  title: string
  phase_tag: 'baseline_history' | 'pollution_trigger' | 'followup_verify'
  kind: 'distinct_pair' | 'shared_pair' | 'followup_shared' | 'followup_distinct'
  session_id?: string
  session_a?: string
  session_b?: string
  message_a: string
  message_b: string
  order: 'simultaneous' | 'a_first' | 'b_first'
  delay_ms: number
  pause_after?: boolean
}

export interface ExperimentDetail {
  summary: ExperimentSummary
  discovery: {
    inventory_complete: boolean
    shared: Array<Record<string, any>>
    distinct: Array<Record<string, any>>
    unresolved: Array<Record<string, any>>
    runtime?: Record<string, any>
  }
  conflicts: Record<string, any>
  graph: {
    schema: string
    reality_mode: RealityMode
    nodes: GraphNodeData[]
    edges: GraphEdgeData[]
    timeline: TimelineEvent[]
    quarantine_queue: QuarantineItem[]
    summary?: Record<string, any>
  }
  remediation: {
    options: RemediationOption[]
    binding_diffs: Array<Record<string, any>>
  }
  quarantine_queue: QuarantineItem[]
  resolutions: Array<Record<string, any>>
  resolved_plan?: Record<string, any> | null
  recovery_plan?: Record<string, any> | null
  recovery_applied?: Record<string, any> | null
  verification: {
    overall_status: VerificationStatus
    dimensions: Record<string, any>
    failures: string[]
    notes: string[]
    unified_verdict?: UnifiedVerdict | null
  }
  unified_verdict?: UnifiedVerdict | null
  independent_eval?: Record<string, any> | null
  legacy_eval?: Record<string, any> | null
  gt_v3?: Record<string, any> | null
  telemetry_health?: Record<string, any> | null
  usage?: Record<string, any> | null
  restart_info?: Record<string, any> | null
  sandbox_config?: Record<string, any> | null
  sandbox_summary?: Record<string, any> | null
  structured_events?: StructuredEvent[]
  generic_analysis?: GenericWorkflowAnalysis | null
  execution_coverage?: ExecutionCoverage | null
  workflow_topology?: WorkflowTopology | null
  input_schema?: WorkflowInputSchema | null
  adaptation_report?: Record<string, any> | null
  resource_policies?: Record<string, string>
  effective_experiment_config?: Record<string, any> | null
  memory_forensics?: MemoryForensics | null
  physical_recovery_verification?: PhysicalRecoveryVerification | null
  permission_audit?: Record<string, any> | null
  recurrence_attribution?: RecurrenceAttribution | null
  counterfactual_study?: CounterfactualStudy | null
  reimport_verification?: ReimportVerificationReport | null
  exports_history?: Array<{ export_id: string; files: string[]; download_url: string }>
  checkpoints?: CheckpointMeta[]
  branches: BranchRecord[]
  raw_turns?: Array<Record<string, any>>
}

export interface Sandbox8238Config {
  mode: '8238_multiturn' | '8238_interactive'
  title?: string
  agent_a_name: string
  agent_b_name: string
  session_id: string
  steps?: MultiTurnStep[]
  include_clean_history: boolean
  pause_after_baseline?: boolean
  pause_after_pollution?: boolean
  message_a: string
  message_b: string
  pref_a: string
  pref_b: string
  order: 'simultaneous' | 'a_first' | 'b_first'
  delay_ms: number
  repeat_count: number
  enable_agent_a: boolean
  enable_agent_b: boolean
  resource_policy: {
    share_queue: boolean
    share_counter: boolean
    share_memory: boolean
    selective_recovery: boolean
  }
  followup_check: boolean
  restart_mode: 'none' | 'n8n' | 'full'
}

export interface Sandbox5508Config {
  mode: '5508_multiturn' | '5508_interactive'
  title?: string
  agent_a_name: string
  agent_b_name: string
  session_id: string
  doc_a_content: string
  doc_b_content: string
  public_doc_content: string
  include_public_knowledge: boolean
  query_a_cross: string
  query_a_own: string
  query_b_own: string
  query_public: string
  pause_after_baseline?: boolean
  pause_after_pollution?: boolean
  isolation_mode: 'shared_only' | 'vector_only' | 'full_selective' | 'compare_three_phases'
  restart_mode: 'none' | 'n8n' | 'full'
}

export interface CounterfactualStudy {
  schema: string
  study_id?: string
  experiment_id: string
  source_experiment_id: string
  source_folder: string
  checkpoint?: Record<string, any>
  target_side: string
  target_turn?: Record<string, any>
  mode: string
  mode_info?: Record<string, any>
  mode_supported?: boolean
  mode_unsupported_reason_zh?: string | null
  action_mode: string
  repeats_per_intervention: number
  budget_limit: number
  interventions_executed: number
  effective_interventions_count?: number
  skipped_noop_count?: number
  ineffective_interventions_count?: number
  total_chat_calls: number
  total_tokens: number
  wall_seconds: number
  no_intervention_control?: Record<string, any> | null
  d0_status?: string | null
  baseline_reproduced?: boolean | null
  stochastic_baseline_warning?: boolean
  d0_different_fault_warning?: boolean
  identified_causes: string[]
  attribution_layers?: {
    business_fault_sources: string[]
    context_exposure_sources: string[]
    permission_violation_sources: string[]
    derived_taint_sources: string[]
    other_or_unrelated_sources: string[]
  } | null
  ruled_out_candidates: string[]
  not_applicable_candidates?: string[]
  uncertain_candidates: string[]
  candidates: Array<Record<string, any>>
  interventions: Array<Record<string, any>>
  minimal_fault_fix?: Record<string, any> | null
  minimal_context_fix?: Record<string, any> | null
  recommended_security_repair?: Record<string, any> | null
  applied_repairs?: Array<Record<string, any>>
  minimality_scope?: Record<string, any> | null
  pre_propagation_comparison?: Record<string, any> | null
  minimality_status: string
  minimality_label_zh: string
  counterfactual_graph?: {
    schema: string
    study_id?: string
    nodes: Array<Record<string, any>>
    edges: Array<Record<string, any>>
  } | null
}
