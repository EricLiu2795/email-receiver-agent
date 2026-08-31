/**
 * Synthetic, anonymized demo fixtures inspired by validated product patterns.
 *
 * No real private email text, names, addresses, credentials, message IDs, or
 * other private application data are used. Parties and subjects are generic.
 *
 * Timestamps are computed relative to "now" so the demo always reads as live:
 * the "approaching deadline" and "waiting since" signals stay realistic.
 */
import type { ActionView, LifecycleHistoryEntry } from '../domain/actionView'

/** ISO-8601 datetime for `daysAgo` days before now (fractional days allowed). */
function daysAgo(days: number): string {
  return new Date(Date.now() - days * 24 * 60 * 60 * 1000).toISOString()
}

/** ISO date (yyyy-mm-dd) for `daysFromNow` days ahead. */
function daysFromNow(days: number): string {
  return new Date(Date.now() + days * 24 * 60 * 60 * 1000).toISOString().slice(0, 10)
}

/** Synthetic lifecycle history mirroring the backend append-only event shape. */
function history(entries: LifecycleHistoryEntry[]): LifecycleHistoryEntry[] {
  return entries
}

export const demoActions: ActionView[] = [
  // ---------------------------------------------------------------- NEEDS USER ACTION
  {
    id: 'act-cloud-workspace',
    goal: 'Preserve uncommitted cloud development work',
    resolutionCondition:
      'Work is committed, pushed, exported, or otherwise preserved before scheduled deletion.',
    status: 'needs_user_action',
    deadline: daysFromNow(2),
    dueAtPrecision: 'date',
    createdAt: daysAgo(3),
    updatedAt: daysAgo(1),
    lifecycleHistory: history([
      { eventType: 'created', occurredAt: daysAgo(3), origin: 'model_plus_application_policy', resultingState: 'needs_user_action', reason: 'Detected from inbound message', evidenceCount: 3 },
      { eventType: 'due_date_updated', occurredAt: daysAgo(1), origin: 'model_plus_application_policy', dueDateUpdate: { operation: 'set', value: daysFromNow(2) }, reason: 'Deadline confirmed by provider', evidenceCount: 0 },
    ]),
    recommended: true,
    recommendationReason: 'Approaching deadline with explicit asset-loss risk',
    rationale:
      'Explicit asset-loss risk: the cloud workspace is scheduled for deletion while uncommitted work remains.',
    evidence: [
      {
        id: 'ev-cloud-1',
        direction: 'inbound',
        party: 'Cloud provider',
        subject: 'Workspace cleanup scheduled',
        timestamp: daysAgo(3),
        excerpt:
          'Your cloud workspace is scheduled for automatic deletion in a few days. Uncommitted files have not been backed up.',
      },
      {
        id: 'ev-cloud-2',
        direction: 'outbound',
        party: 'Cloud provider',
        subject: 'Cleanup: confirmation requested',
        timestamp: daysAgo(2.5),
        excerpt:
          'Asked which files would be deleted and whether an export is available before the deadline.',
      },
      {
        id: 'ev-cloud-3',
        direction: 'inbound',
        party: 'Cloud provider',
        subject: 'Cleanup: no export extension',
        timestamp: daysAgo(1),
        excerpt:
          'Export window cannot be extended. Commit, push, or export before the scheduled deletion.',
      },
    ],
  },
  {
    id: 'act-backup-sync',
    goal: 'Restore reliable cloud backup and synchronization',
    resolutionCondition:
      'Storage returns within available capacity and backup/synchronization resumes.',
    status: 'needs_user_action',
    createdAt: daysAgo(4),
    updatedAt: daysAgo(4),
    lifecycleHistory: history([
      { eventType: 'created', occurredAt: daysAgo(4), origin: 'model_plus_application_policy', resultingState: 'needs_user_action', reason: 'Detected from inbound message', evidenceCount: 2 },
    ]),
    recommended: true,
    recommendationReason: 'Material data-protection risk',
    rationale:
      'Current data/service risk: backups stopped when storage reached capacity, so recent work is not protected.',
    evidence: [
      {
        id: 'ev-backup-1',
        direction: 'inbound',
        party: 'Backup service',
        subject: 'Backup sync stopped',
        timestamp: daysAgo(4),
        excerpt:
          'Synchronization paused: destination storage is at capacity. Last successful backup several days ago.',
      },
      {
        id: 'ev-backup-2',
        direction: 'outbound',
        party: 'Backup service',
        subject: 'Storage capacity question',
        timestamp: daysAgo(3),
        excerpt:
          'Asked which files can be archived or removed to bring storage back within available capacity.',
      },
    ],
  },

  // -------------------------------------------------------- WAITING FOR OTHER PARTY
  {
    id: 'act-light-control',
    goal: 'Restore normal control of a first-floor light',
    resolutionCondition:
      'The light can be switched normally and no longer remains continuously on.',
    status: 'waiting_for_other_party',
    waitingSince: daysAgo(2),
    createdAt: daysAgo(2.2),
    updatedAt: daysAgo(2),
    lifecycleHistory: history([
      { eventType: 'created', occurredAt: daysAgo(2.2), origin: 'model_plus_application_policy', resultingState: 'needs_user_action', reason: 'Repair need detected from outbound report', evidenceCount: 1 },
      { eventType: 'state_transitioned', occurredAt: daysAgo(2), origin: 'model_plus_application_policy', previousState: 'needs_user_action', resultingState: 'waiting_for_other_party', reason: 'Maintenance confirmed receipt', evidenceCount: 1 },
    ]),
    rationale:
      'A repair request was already submitted; the outcome now depends on maintenance.',
    evidence: [
      {
        id: 'ev-light-1',
        direction: 'outbound',
        party: 'Maintenance',
        subject: 'First-floor light repair request',
        timestamp: daysAgo(2.2),
        excerpt:
          'Reported that a first-floor light remains continuously on and cannot be switched normally; requested repair.',
      },
      {
        id: 'ev-light-2',
        direction: 'inbound',
        party: 'Maintenance',
        subject: 'Repair request received',
        timestamp: daysAgo(2),
        excerpt:
          'Maintenance confirmed receipt. The ticket is queued; no ETA provided.',
      },
    ],
  },
  {
    id: 'act-room-lock-password',
    goal: 'Establish a unique secure room-lock password',
    resolutionCondition: 'The new password is successfully applied.',
    status: 'waiting_for_other_party',
    waitingSince: daysAgo(5),
    createdAt: daysAgo(5),
    updatedAt: daysAgo(4.5),
    lifecycleHistory: history([
      { eventType: 'created', occurredAt: daysAgo(5), origin: 'model_plus_application_policy', resultingState: 'needs_user_action', reason: 'Password request detected', evidenceCount: 1 },
      { eventType: 'state_transitioned', occurredAt: daysAgo(4.5), origin: 'model_plus_application_policy', previousState: 'needs_user_action', resultingState: 'waiting_for_other_party', reason: 'Management replied; assistance pending', evidenceCount: 1 },
    ]),
    recommended: true,
    recommendationReason: 'Long waiting duration',
    rationale:
      'The request was initiated by the user; applying the unique password awaits management assistance.',
    evidence: [
      {
        id: 'ev-lock-1',
        direction: 'outbound',
        party: 'Building management',
        subject: 'Room lock password request',
        timestamp: daysAgo(5),
        excerpt:
          'Requested a unique secure password for the room lock and asked how it can be applied.',
      },
      {
        id: 'ev-lock-2',
        direction: 'inbound',
        party: 'Building management',
        subject: 'Lock access: temporary code',
        timestamp: daysAgo(4.5),
        excerpt:
          'Management replied that a temporary code is active and a unique password must still be set; further assistance is pending.',
      },
    ],
  },
  {
    id: 'act-ceiling-repair',
    goal: 'Complete a damaged ceiling repair',
    resolutionCondition: 'Drywall closure, finishing, and painting are complete.',
    status: 'waiting_for_other_party',
    waitingSince: daysAgo(3),
    createdAt: daysAgo(4),
    updatedAt: daysAgo(3),
    lifecycleHistory: history([
      { eventType: 'created', occurredAt: daysAgo(4), origin: 'model_plus_application_policy', resultingState: 'needs_user_action', reason: 'Ceiling damage detected from report', evidenceCount: 1 },
      { eventType: 'state_transitioned', occurredAt: daysAgo(3), origin: 'model_plus_application_policy', previousState: 'needs_user_action', resultingState: 'waiting_for_other_party', reason: 'Repair scheduled by maintenance', evidenceCount: 1 },
    ]),
    rationale: 'Repair is underway and currently owned by maintenance.',
    evidence: [
      {
        id: 'ev-ceiling-1',
        direction: 'outbound',
        party: 'Maintenance',
        subject: 'Ceiling damage report',
        timestamp: daysAgo(4),
        excerpt:
          'Reported a water-damaged ceiling in the common area and requested assessment and repair.',
      },
      {
        id: 'ev-ceiling-2',
        direction: 'inbound',
        party: 'Maintenance',
        subject: 'Ceiling repair scheduled',
        timestamp: daysAgo(3),
        excerpt:
          'Maintenance confirmed the repair is underway: drywall closure, finishing, and painting are in progress.',
      },
    ],
  },
]