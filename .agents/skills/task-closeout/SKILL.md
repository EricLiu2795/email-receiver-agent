---
name: task-closeout
description: Standardize bounded engineering-task closeout and handoff across implementation, refactor, migration, testing, documentation, and read-only audit work. Use when a repository task is complete, partially complete, blocked, or ready for verification and handoff.
---
# Task Closeout

Use this skill at the end of every bounded repository task. It is a closeout
and handoff procedure, not an implementation plan and not a merge-approval
workflow.

## 1. Re-read the contract

Re-read the complete Task Contract before declaring a result. Extract and check:

- task ID and branch/base context;
- objective and intended deliverable;
- in-scope work;
- `must_not_change` and explicit prohibitions;
- acceptance criteria;
- required tests, commands, reports, and artifacts;
- live-system, secret, database, and deployment restrictions.

Do not infer that an unmentioned criterion passed. Mark it `not_verified` when
there is no evidence.

## 2. Verify the result

Use the smallest safe verification that proves the contract:

1. Inspect task-owned files and the actual diff, not only summaries.
2. Run every verification command required by the Task Contract.
3. Run relevant additional offline checks when they materially reduce risk.
4. Record the exact command, exit/result, and important output for every check.
5. Check for secrets, generated artifacts, accidental files, and unrelated edits.
6. Identify every scope deviation, failed criterion, skipped check, and
 unverified assumption. Never hide an incomplete or failed acceptance item.

If Git is available, run and report:

```text
git status --short
git diff --stat
git diff -- <task-owned paths>
```

Use an appropriate equivalent for untracked files (`git diff --no-index`, a
direct file read, or staged-diff inspection). Inspect the complete task-owned
diff, including staged and untracked changes when applicable. Do not reset,
checkout, clean, stash, delete, or overwrite unrelated user changes.

Distinguish changes already present before this task from changes made during
this task. If the worktree was dirty at task start and no baseline was
recorded, say so explicitly rather than attributing every change to the task.

## 3. Safety boundaries

Unless the Task Contract explicitly authorizes otherwise, do not:

- make live Gmail, Outlook, WeChat, iLink, or other provider calls;
- make live OpenAI, Kimi, Gemini, or other model calls;
- mutate the canonical SQLite database or production state;
- perform destructive infrastructure, filesystem, migration, or deployment
operations;
- merge, push, publish, or open a pull request;
- delete, revert, or hide unrelated user changes.

Use temporary databases, fake clients, mocks, fixtures, and offline commands
for verification. If the contract explicitly authorizes a live or destructive
operation, record the authorization, exact scope, and result without exposing
secrets.

## 4. Reason about the handoff

Before assigning status, record:

- architecture decisions and why they were made;
- observable behavior changes, separately from architecture-only changes;
- risks and residual failure modes;
- open questions requiring a human decision;
- dependencies created, upgraded, removed, or still missing;
- shared files, schema contracts, interfaces, or active-task conflicts;
- the safest recommended next task.

Do not call a design decision a behavior change unless runtime behavior changed.
Do not call a passing unit test proof of an untested live integration.

## 5. Assign exactly one status

Assign exactly one final status:

- `completed` — the objective and all required acceptance criteria are met,
with evidence, and no required work remains.
- `partial` — meaningful work is complete, but at least one required criterion
is failed, incomplete, or not verified; identify it explicitly.
- `blocked` — progress cannot defensibly continue because an external state,
missing authority, or repeated unresolved blocker prevents the required
outcome; identify the blocker and the unblock step.

Do not use `completed` because the code merely imports, the plan exists, the
budget is low, or most tests pass. Do not use `blocked` for ordinary uncertainty
or unfinished work that can still proceed safely. Do not report multiple final
statuses.

## 6. Completion Packet

End the closeout with exactly one structured Completion Packet. Keep the YAML
valid; quote values containing YAML punctuation when needed. Use empty lists
when there are no entries. Every acceptance criterion must appear, including
criteria that are `fail`, `partial`, or `not_verified`.

```yaml
task_id:
branch:
base_commit:
final_commit:

objective:

status: completed | partial | blocked

changed:
  - file:
    reason:

architecture_decisions:
  - ...

behavior_changes:
  - ...

tests:
  - command:
    result:

acceptance:
  - criterion:
    result: pass | fail | partial | not_verified
    evidence:

scope_deviations:
  - ...

risks:
  - ...

open_questions:
  - ...

dependencies_created:
  - ...

conflicts_or_shared_files:
  - ...

recommended_next_task:
```

After the YAML packet, include these concise sections in this order:

```text
What existed before

What changed

Why this design

What I should understand before merging

Anything that may affect another active task
```

Use concrete paths, commands, test counts, and evidence. Mention whether live
provider/model calls occurred. Mention secret handling when relevant, but never
print keys, tokens, credentials, or private message bodies.

## 7. Merge boundary

This skill does **not** determine whether the branch is safe to merge. Final
merge approval belongs to the human developer and the supervising workflow.
The Completion Packet is evidence for that decision, not approval to merge,
push, deploy, or delete anything.  
  
**8. REMOTE DURABILITY REQUIREMENT**

For this project, every coding session must end with durable remote state.

Before reporting a task or session as completed, partial, or paused:

1. Commit all intended durable work.

2. Push the current working branch to origin.

3. Verify that the remote branch contains the reported final commit.

4. Record both:

   - branch

   - final_commit

5. Do not report a commit SHA as a durable artifact unless it is reachable from

   a named remote ref.

If the session ends with incomplete but valuable work, create a clearly labeled

WIP commit and push it to the feature branch rather than leaving the only copy

on one machine.

Do not push secrets, credentials, private evaluation data, or unsafe artifacts

merely to satisfy this rule.

Do not force-push unless the task contract explicitly authorizes it.

Completion packet must include:

remote_push: true

remote_branch: origin/&lt;branch&gt;

remote_commit_verified: &lt;sha&gt;
